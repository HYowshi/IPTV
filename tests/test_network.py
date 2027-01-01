"""Network contracts exercised only against synthetic loopback servers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from iptv_updater.network import CatalogClient, CatalogError


CATALOG = '#EXTM3U\n#EXTINF:-1,Test channel\nhttps://example.invalid/stream\n'


@contextmanager
def server(routes, *, tls=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def handle_request(self):
            calls.append((self.command, self.path, dict(self.headers)))
            route = routes.get(self.path, (404, {}, b''))
            if callable(route):
                route = route(self)
            status, headers, body = route
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, str(value))
            self.end_headers()
            if self.command != 'HEAD':
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                    pass

        do_GET = handle_request
        do_HEAD = handle_request

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    httpd.daemon_threads = True
    if tls is not None:
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    worker = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    worker.start()
    try:
        scheme = 'https' if tls is not None else 'http'
        yield f'{scheme}://127.0.0.1:{httpd.server_port}', calls
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(timeout=2)


def catalog_reply(text=CATALOG, **headers):
    return 200, {'Content-Type': 'audio/x-mpegurl; charset=utf-8', **headers}, text.encode('utf-8')


class CatalogClientTests(unittest.TestCase):
    def test_fetches_only_the_explicit_catalog_and_preserves_utf8(self):
        text = CATALOG.replace('Test channel', 'Kênh thử nghiệm')
        with server({'/catalog?token=private': catalog_reply(text)}) as (base, calls):
            self.assertEqual(CatalogClient().fetch_catalog(base + '/catalog?token=private'), text)
            self.assertEqual([(method, path) for method, path, _ in calls], [('GET', '/catalog?token=private')])

    def test_head_classifies_status_without_get_fallback(self):
        cases = [(200, 'reachable', 'ok'), (204, 'reachable', 'ok'),
                 (404, 'unreachable', 'not_found'), (410, 'unreachable', 'gone'),
                 (401, 'unknown', 'unauthorized'), (403, 'unknown', 'forbidden'),
                 (405, 'unknown', 'method_not_allowed'), (429, 'unknown', 'rate_limited'),
                 (500, 'unknown', 'server_error'), (503, 'unknown', 'server_error')]
        routes = {f'/{status}': (status, {}, b'') for status, _, _ in cases}
        with server(routes) as (base, calls):
            client = CatalogClient(retries=0)
            for status, state, reason in cases:
                with self.subTest(status=status):
                    result = client.head(base + f'/{status}')
                    self.assertEqual((result.state, result.reason, result.status), (state, reason, status))
            self.assertTrue(all(method == 'HEAD' for method, _, _ in calls))

    def test_head_does_not_read_advertised_response_body(self):
        with server({'/stream': (200, {'Content-Length': '999999999'}, b'')}) as (base, _):
            self.assertEqual(CatalogClient(timeout=0.1).head(base + '/stream').state, 'reachable')

    def test_head_treats_html_and_error_documents_as_unknown(self):
        for mime in ('text/html', 'application/xhtml+xml', 'application/json', 'application/problem+json'):
            with self.subTest(mime=mime), server({'/stream': (200, {'Content-Type': mime}, b'')}) as (base, _):
                result = CatalogClient().head(base + '/stream')
                self.assertEqual((result.state, result.reason), ('unknown', 'error_content'))

    def test_head_does_not_follow_redirect_or_request_destination(self):
        routes = {'/start': (302, {'Location': '/media'}, b''), '/media': catalog_reply()}
        with server(routes) as (base, calls):
            result = CatalogClient().head(base + '/start')
            self.assertEqual((result.state, result.reason, result.status), ('unknown', 'redirect', 302))
            self.assertEqual([(method, path) for method, path, _ in calls], [('HEAD', '/start')])

    def test_opted_in_redirects_keep_head_and_never_fetch_media(self):
        routes = {'/start': (302, {'Location': '/final'}, b''), '/final': catalog_reply()}
        with server(routes) as (base, calls):
            result = CatalogClient(head_redirects=5, retries=0).head(base + '/start')
            self.assertEqual((result.state, result.status), ('reachable', 200))
            self.assertEqual([(method, path) for method, path, _ in calls], [('HEAD', '/start'), ('HEAD', '/final')])

    def test_opted_in_redirect_loop_and_unsafe_scheme_are_bounded(self):
        routes = {'/loop': (302, {'Location': '/loop'}, b''),
                  '/unsafe': (301, {'Location': 'file:///private'}, b'')}
        with server(routes) as (base, calls):
            client = CatalogClient(head_redirects=2, retries=0)
            self.assertEqual(client.head(base + '/loop').reason, 'redirect_limit')
            self.assertEqual(client.head(base + '/unsafe').reason, 'unsafe_redirect')
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(method == 'HEAD' for method, _, _ in calls))

    def test_head_redirect_with_sensitive_headers_to_other_origin_stays_unknown(self):
        with server({'/target': catalog_reply()}) as (other, target_calls):
            with server({'/start': (302, {'Location': other + '/target'}, b'')}) as (base, _):
                result = CatalogClient(head_redirects=5).head(base + '/start', headers={'X-Access': 'PRIVATE'})
                self.assertEqual((result.state, result.reason), ('unknown', 'unsafe_redirect'))
                self.assertEqual(target_calls, [])

    def test_unsupported_probe_scheme_is_inconclusive(self):
        result = CatalogClient().head('udp://239.1.1.1:1234')
        self.assertEqual((result.state, result.reason, result.status), ('unknown', 'unsupported_scheme', None))

    def test_rejects_catalog_content_type_and_disguised_html(self):
        routes = {'/html': (200, {'Content-Type': 'text/html'}, CATALOG.encode()),
                  '/disguised': (200, {'Content-Type': 'text/plain'}, b'<html>Login required</html>'),
                  '/nonsense': (200, {}, b'hello world')}
        with server(routes) as (base, _):
            for path, reason in [('/html', 'invalid_content_type'), ('/disguised', 'not_catalog'), ('/nonsense', 'not_catalog')]:
                with self.subTest(path=path), self.assertRaises(CatalogError) as raised:
                    CatalogClient().fetch_catalog(base + path)
                self.assertEqual(raised.exception.reason, reason)

    def test_rejects_hls_before_waiting_for_a_complete_media_manifest(self):
        routes = {'/hls': (200, {'Content-Type': 'application/vnd.apple.mpegurl', 'Content-Length': '1000000'},
                            b'#EXTM3U\n#EXT-X-VERSION:3\n')}
        with server(routes) as (base, _), self.assertRaises(CatalogError) as raised:
            CatalogClient(timeout=0.1).fetch_catalog(base + '/hls')
        self.assertEqual(raised.exception.reason, 'hls_manifest')

    def test_rejects_oversized_catalog_by_length_header(self):
        with server({'/large': catalog_reply(**{'Content-Length': '4096'})}) as (base, _):
            with self.assertRaises(CatalogError) as raised:
                CatalogClient(max_bytes=128).fetch_catalog(base + '/large')
        self.assertEqual(raised.exception.reason, 'size_limit')

    def test_bounds_catalog_without_content_length(self):
        with server({'/large': catalog_reply(CATALOG + 'x' * 4096)}) as (base, _):
            with self.assertRaises(CatalogError) as raised:
                CatalogClient(max_bytes=128).fetch_catalog(base + '/large')
        self.assertEqual(raised.exception.reason, 'size_limit')

    def test_rejects_compressed_catalog_instead_of_inflating_it(self):
        with server({'/gzip': catalog_reply(**{'Content-Encoding': 'gzip'})}) as (base, calls):
            with self.assertRaises(CatalogError) as raised:
                CatalogClient().fetch_catalog(base + '/gzip')
        self.assertEqual(raised.exception.reason, 'unsupported_content_encoding')
        self.assertEqual(calls[0][2]['Accept-Encoding'], 'identity')

    def test_decodes_declared_legacy_text_encoding(self):
        text = CATALOG.replace('Test channel', 'Café')
        with server({'/latin': (200, {'Content-Type': 'text/plain; charset=iso-8859-1'}, text.encode('iso-8859-1'))}) as (base, _):
            self.assertEqual(CatalogClient().fetch_catalog(base + '/latin'), text)

    def test_rejects_unsupported_or_invalid_encoding(self):
        routes = {'/codec': (200, {'Content-Type': 'text/plain; charset=utf-7'}, CATALOG.encode()),
                  '/invalid': (200, {'Content-Type': 'text/plain; charset=utf-8'}, CATALOG.encode() + b'\xff')}
        with server(routes) as (base, _):
            for path, reason in [('/codec', 'unsupported_encoding'), ('/invalid', 'invalid_encoding')]:
                with self.subTest(path=path), self.assertRaises(CatalogError) as raised:
                    CatalogClient().fetch_catalog(base + path)
                self.assertEqual(raised.exception.reason, reason)

    def test_catalog_redirects_are_bounded_and_http_only(self):
        routes = {f'/{i}': (302, {'Location': f'/{i + 1}'}, b'') for i in range(6)}
        routes['/5'] = catalog_reply()
        routes['/unsafe'] = (302, {'Location': 'file:///private?token=secret'}, b'')
        with server(routes) as (base, calls):
            self.assertEqual(CatalogClient().fetch_catalog(base + '/0'), CATALOG)
            self.assertEqual(len(calls), 6)
            routes['/5'] = (302, {'Location': '/6'}, b'')
            with self.assertRaises(CatalogError) as raised:
                CatalogClient().fetch_catalog(base + '/0')
            self.assertEqual(raised.exception.reason, 'redirect_limit')
            with self.assertRaises(CatalogError) as raised:
                CatalogClient().fetch_catalog(base + '/unsafe')
            self.assertEqual(raised.exception.reason, 'unsafe_redirect')

    def test_catalog_does_not_forward_credentials_to_another_origin(self):
        with server({'/catalog': catalog_reply()}) as (target, received):
            with server({'/start': (302, {'Location': target + '/catalog'}, b'')}) as (source, sent):
                authenticated = source.replace('://', '://user:password@')
                self.assertEqual(CatalogClient().fetch_catalog(authenticated + '/start'), CATALOG)
        self.assertIn('Authorization', sent[0][2])
        self.assertNotIn('Authorization', received[0][2])

    def test_transient_catalog_response_is_retried(self):
        attempts = []
        def route(_handler):
            attempts.append(1)
            return (503, {'Retry-After': '0'}, b'') if len(attempts) == 1 else catalog_reply()
        with server({'/catalog': route}) as (base, _):
            self.assertEqual(CatalogClient(retries=1).fetch_catalog(base + '/catalog'), CATALOG)
        self.assertEqual(len(attempts), 2)

    def test_head_retries_transient_errors_but_not_forbidden(self):
        routes = {'/transient': (503, {'Retry-After': '0'}, b''), '/forbidden': (403, {}, b'')}
        with server(routes) as (base, calls):
            client = CatalogClient(retries=2)
            self.assertEqual(client.head(base + '/transient').state, 'unknown')
            self.assertEqual(client.head(base + '/forbidden').reason, 'forbidden')
            self.assertEqual([path for _, path, _ in calls], ['/transient', '/transient', '/transient', '/forbidden'])

    def test_retries_and_retry_after_delay_are_capped(self):
        with server({'/busy': (429, {'Retry-After': '1000000'}, b'')}) as (base, calls):
            with patch('iptv_updater.network.time.sleep') as sleep:
                result = CatalogClient(retries=99).head(base + '/busy')
            self.assertEqual((result.state, result.reason), ('unknown', 'rate_limited'))
            self.assertEqual(len(calls), 3)
            self.assertEqual([args[0][0] for args in sleep.call_args_list], [2.0, 2.0])

    def test_errors_never_include_credentials_or_query_tokens(self):
        with server({'/missing?token=TOPSECRET': (404, {}, b'')}) as (base, _):
            url = base.replace('://', '://PRIVATEUSER:PRIVATEPASS@') + '/missing?token=TOPSECRET'
            with self.assertRaises(CatalogError) as raised:
                CatalogClient().fetch_catalog(url)
            result = CatalogClient().head(url)
        self.assertEqual(raised.exception.reason, 'not_found')
        for value in (str(raised.exception), repr(raised.exception), repr(result)):
            for secret in ('PRIVATEUSER', 'PRIVATEPASS', 'TOPSECRET', '127.0.0.1'):
                self.assertNotIn(secret, value)

    def test_invalid_urls_and_injected_headers_fail_without_requests(self):
        client = CatalogClient(retries=0)
        for url in ('file:///secret?token=TOPSECRET', 'http://', 'http://localhost:bad/a', 'http://localhost/\nsecret'):
            with self.subTest(url=url), self.assertRaises(CatalogError):
                client.fetch_catalog(url)
        with server({'/stream': (200, {}, b'')}) as (base, calls):
            result = client.head(base + '/stream', {'User-Agent': 'test\r\nAuthorization: secret'})
            self.assertEqual((result.state, result.reason), ('unknown', 'invalid_headers'))
            self.assertEqual(calls, [])

    def test_network_timeout_is_sanitized_and_inconclusive(self):
        def slow(_handler):
            time.sleep(0.1)
            return 200, {}, b''
        with server({'/slow?token=TOPSECRET': slow}) as (base, _):
            result = CatalogClient(timeout=0.01, retries=0).head(base + '/slow?token=TOPSECRET')
        self.assertEqual((result.state, result.reason, result.status), ('unknown', 'timeout', None))

    def test_malformed_http_response_is_sanitized(self):
        def malformed(handler):
            handler.wfile.write(b'HTTP/1.1 TOPSECRET\r\n\r\n')
            return 200, {}, b''
        with server({'/bad?token=TOPSECRET': malformed}) as (base, _):
            client = CatalogClient(retries=0)
            result = client.head(base + '/bad?token=TOPSECRET')
            self.assertEqual((result.state, result.reason), ('unknown', 'network_error'))
            with self.assertRaises(CatalogError) as raised:
                client.fetch_catalog(base + '/bad?token=TOPSECRET')
            self.assertNotIn('TOPSECRET', str(raised.exception))

    def test_truncated_catalog_is_not_accepted_as_complete(self):
        with server({'/short': catalog_reply(**{'Content-Length': '1000'})}) as (base, _):
            with self.assertRaises(CatalogError) as raised:
                CatalogClient(retries=0).fetch_catalog(base + '/short')
        self.assertEqual(raised.exception.reason, 'network_error')

    def test_per_host_limit_covers_concurrent_requests(self):
        lock = threading.Lock()
        counts = {'active': 0, 'maximum': 0}
        def slow(_handler):
            with lock:
                counts['active'] += 1
                counts['maximum'] = max(counts['maximum'], counts['active'])
            time.sleep(0.025)
            with lock:
                counts['active'] -= 1
            return 200, {}, b''
        with server({'/stream': slow}) as (base, calls):
            client = CatalogClient(per_host=2)
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(lambda _index: client.head(base + '/stream'), range(6)))
        self.assertEqual(len(calls), 6)
        self.assertTrue(all(result.state == 'reachable' for result in results))
        self.assertLessEqual(counts['maximum'], 2)

    def test_tls_rejects_an_untrusted_certificate_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / 'cert.pem'
            key = Path(directory) / 'key.pem'
            cert.write_text(TEST_CERT, encoding='ascii')
            key.write_text(TEST_KEY, encoding='ascii')
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            with server({'/catalog': catalog_reply()}, tls=context) as (base, calls):
                client = CatalogClient(retries=0)
                self.assertEqual(client.head(base + '/catalog').reason, 'tls_error')
                with self.assertRaises(CatalogError) as raised:
                    client.fetch_catalog(base + '/catalog')
                self.assertEqual(raised.exception.reason, 'tls_error')
                self.assertEqual(calls, [])


# Deliberately untrusted certificate for a synthetic loopback TLS server.
TEST_CERT = '''-----BEGIN CERTIFICATE-----
MIIDJTCCAg2gAwIBAgIUOhntsnUreIxODzKBjJEpBDN9wlkwDQYJKoZIhvcNAQEL
BQAwFDESMBAGA1UEAwwJbG9jYWxob3N0MB4XDTI3MDEwMTA3MDEyMloXDTM2MTIy
OTA3MDEyMlowFDESMBAGA1UEAwwJbG9jYWxob3N0MIIBIjANBgkqhkiG9w0BAQEF
AAOCAQ8AMIIBCgKCAQEA0IKOYgiSOtB/HsSxBVav1fCh89k+rpE1C0bgT0o0GmqT
DwX4WneAzU0NfeugNfA/hTcYCf5JJy2lgK06vDRvhkApqmvAb4Ij4XTlhqq4XH4E
wWn902YvA315ChvAe3Qv+8dbS7lEI+nWyF2rYM7rGfhAkZTjQlz7gvlGtM73QIGP
xFQvFJcGzWLqiWTpzu3CbZzf5SSw11bdiTq6jamuO7dENJgMkDSlymfTkstKPIUm
MG+mmdHDtmSdeds25vKsi8oPBGaR2+Gj40xgCEpb9EU8VTA3B/IoTHmjdaFS5GJ6
LR27r9etCHnGIgYedBk4uMBifH4P9TdE9aaiFjBPZQIDAQABo28wbTAdBgNVHQ4E
FgQUOEskcXXF+bpbeUGZWGnSzdE/RiIwHwYDVR0jBBgwFoAUOEskcXXF+bpbeUGZ
WGnSzdE/RiIwDwYDVR0TAQH/BAUwAwEB/zAaBgNVHREEEzARgglsb2NhbGhvc3SH
BH8AAAEwDQYJKoZIhvcNAQELBQADggEBADXM/rQjH3LXNJ2CTGJrJRXQifd3bwur
L0TwtIyMt1irtqhzD9JE6N6TdBWsszF83oYrB/8Rb6J199UzYbHip2gF41n+Il7c
OuAKV/whuj0QnxxSsM+9Q4rm1pBC38PzDPIYyNShbbDa+SS/QNEqmYdVeWwiD70w
wA3BAo/tlcWzQd406CuFcax1uUEuS7nM+0x3EmMYYpQeIFwhBvDgvg3prkkTqak8
TJJvsDxzXfYSaqcYQkzuMX+Y4PHuxQWSoftfnDzzXDUn3MD3ga1c7/ojobUWWXZ9
h635CtsnVUM9JXt5YSQGAUFqlHKj0Hr9CpJHTBLN9Gm90frBUQB43o8=
-----END CERTIFICATE-----
'''
TEST_KEY = '''-----BEGIN PRIVATE KEY-----
MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQDQgo5iCJI60H8e
xLEFVq/V8KHz2T6ukTULRuBPSjQaapMPBfhad4DNTQ1966A18D+FNxgJ/kknLaWA
rTq8NG+GQCmqa8BvgiPhdOWGqrhcfgTBaf3TZi8DfXkKG8B7dC/7x1tLuUQj6dbI
XatgzusZ+ECRlONCXPuC+Ua0zvdAgY/EVC8UlwbNYuqJZOnO7cJtnN/lJLDXVt2J
OrqNqa47t0Q0mAyQNKXKZ9OSy0o8hSYwb6aZ0cO2ZJ152zbm8qyLyg8EZpHb4aPj
TGAISlv0RTxVMDcH8ihMeaN1oVLkYnotHbuv160IecYiBh50GTi4wGJ8fg/1N0T1
pqIWME9lAgMBAAECggEALTIXZcWA2NHHtCYjTspu+7sYh7Avx4v/CO44gcdOSumN
7cQ4BHgByb5pbcFsrTRhuGDsS4I8XgslZCJoaFIfWGTBA0ku4Zy+ZUi+1bVcl+PS
6Q+t7qwoBaQlX90LGFdjbTpVnjDOxdASd8Th+G5xhGQMruGsbv6Tn9yjiF6SNn9a
XuM7IOilv3z8IV/KWx4jq8SyXDo14pcod225LhJcPr9BPtfC8rzKTINgJ9WDSY6C
BjmPFwSAcKvMyr/x4Y/qLDj+afFchZ5VgVWJ5C3SqMVbr2pS4qR9gg06+fzXwh19
0MNo1nDsAX2xgqv5+J4k2IHmVkHB1o97fbLX+Hpy4QKBgQD78ENu4uyKYbu38VeV
eGbNzHavi0dOenvbYZiXYxGukIdYFouY8JmsDx+7sOpY1d97+nOLw/782yEPKBxG
foRi+5jFvRldPwPoSt0LuL3fD01p4V3LmWDgylddCvFErw3ZP9OD7qDqW6xDjdyf
UtH6hW1RS6Gn2QKWViFGNabJEQKBgQDT3xDHCh9cD5+r8TH/mFKW/jjUWGBzR3j7
K4gRWNzHpdyn0wa700t7v70cX/X9UhtORYbMmphVt2NtVKSbl1ENgVJxWYsHIKz7
tjkeFw64jUbRmbq3ZE6CE5HRE6z4LZzuTiikerE7wH8QVfrvsErZDcgr8MRUIxDr
C390MyzBFQKBgCVjjL5iEvSeeHtd57+Y9LjKBTscEmMFLmhqXXjqDO+5Jzzda64w
1r2AKRdzs/OnGdmOW6N8XNUtuARF0Zxsnj0KVavS2nbKKUxJ//ADZLo7zSNPfNoA
Uy5JGRoHy7KDwCxjmoJT4bGmFTSZUwqaAeuJ7aVI8h60x/uDoMCIqc3hAoGBAI8a
+hAWrDvYabcPgP/s+Mv4BpaW4v66ZeLw8kUVSnqnczT/+mpfO3rodWl2/4YNMVha
6cPFH+O1rLiqFUzqldqTYQYivx8fWPfjiwzh8hWBhzYHqfA5FjYR1cnsikZPONJV
hGokXRXI3YpBKO9Ami2le3ECfPl/fevkpj/sWOxJAoGAZxh8wiDEGRahsc7iv6wT
EuLdSyQ7Spb03A/PObtQqMjBeNty+me+SfMtoD+kxCKc20B4hN3jAwxsWXlANMPo
GtqnuuTouhi2NCqt9McmvHU+hzDzibzWe+Y1sNQHLRz9/DwaC5libAg4Y+okMo6U
e7pxtRsd5gp8AVQ7h4b8v5I=
-----END PRIVATE KEY-----
'''


if __name__ == '__main__':
    unittest.main()
