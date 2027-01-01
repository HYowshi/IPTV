"""HLS metadata inspection against synthetic text on loopback only."""

from contextlib import contextmanager
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from iptv_updater.hls_metadata import ManifestMetadata, inspect_hls_metadata
from tests.test_network import TEST_CERT, TEST_KEY


MIME = 'application/vnd.apple.mpegurl'
MASTER = ('#EXTM3U\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=2800000,RESOLUTION=1280x720,FRAME-RATE=60.000\n'
          'variants/720.m3u8?token=HIDDEN_VARIANT\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,FRAME-RATE=29.970,'
          'CODECS="avc1.640028,mp4a.40.2"\n'
          'https://example.invalid/1080.m3u8?token=HIDDEN_VARIANT\n')
MEDIA = ('#EXTM3U\n#EXT-X-TARGETDURATION:6\n'
         '#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/key?token=HIDDEN_KEY"\n'
         '#EXTINF:6,\nhttps://example.invalid/segment.ts?token=HIDDEN_SEGMENT\n')


@contextmanager
def manifest_server(routes, *, tls=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            calls.append((self.command, self.path, dict(self.headers)))
            route = routes.get(self.path, (404, {}, b''))
            try:
                if callable(route):
                    route(self)
                    return
                status, headers, body = route
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, str(value))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, ssl.SSLError):
                pass

        def do_HEAD(self):
            calls.append((self.command, self.path, dict(self.headers)))
            self.send_response(405)
            self.end_headers()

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


def reply(text=MASTER, **headers):
    body = text.encode('utf-8') if isinstance(text, str) else text
    return 200, {'Content-Type': MIME, **headers}, body


class HlsMetadataTests(unittest.TestCase):
    def setUp(self):
        self.inspect = inspect_hls_metadata

    def test_master_declares_quality_without_requesting_variant_targets(self):
        with manifest_server({'/master.m3u8?token=PRIVATE_REQUEST': reply()}) as (base, calls):
            result = self.inspect(base + '/master.m3u8?token=PRIVATE_REQUEST',
                                  {'User-Agent': 'Synthetic metadata test', 'Referer': base + '/guide'})
        self.assertIsInstance(result, ManifestMetadata)
        self.assertEqual((result.state, result.reason, result.width, result.height, result.fps,
                          result.bandwidth, result.codecs, result.variants),
                         ('reachable', 'master_playlist', 1920, 1080, 29.97, 5000000,
                          'avc1.640028,mp4a.40.2', 2))
        self.assertEqual([(method, path) for method, path, _ in calls],
                         [('GET', '/master.m3u8?token=PRIVATE_REQUEST')])
        self.assertEqual(calls[0][2]['User-Agent'], 'Synthetic metadata test')
        self.assertEqual(calls[0][2]['Accept-Encoding'], 'identity')
        for secret in ('PRIVATE_REQUEST', 'HIDDEN_VARIANT', base, 'example.invalid'):
            self.assertNotIn(secret, repr(result))

    def test_summary_prefers_height_then_fps_then_bandwidth(self):
        master = ('#EXTM3U\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=1920x1080,FRAME-RATE=25\n/a\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1920x1080,FRAME-RATE=50\n/b\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,FRAME-RATE=50\n/c\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=20000000,RESOLUTION=1280x720,FRAME-RATE=120\n/d\n')
        with manifest_server({'/master.m3u8': reply(master)}) as (base, _):
            result = self.inspect(base + '/master.m3u8')
        self.assertEqual((result.height, result.fps, result.bandwidth, result.variants),
                         (1080, 50.0, 6000000, 4))

    def test_media_manifest_never_requests_segments_or_keys_or_guesses_quality(self):
        with manifest_server({'/media.m3u8': reply(MEDIA)}) as (base, calls):
            result = self.inspect(base + '/media.m3u8')
        self.assertEqual((result.state, result.reason, result.variants), ('reachable', 'media_playlist', 0))
        self.assertEqual((result.height, result.width, result.fps, result.bandwidth, result.codecs),
                         (None, None, None, None, None))
        self.assertEqual([(method, path) for method, path, _ in calls], [('GET', '/media.m3u8')])
        for secret in ('HIDDEN_KEY', 'HIDDEN_SEGMENT', 'example.invalid'):
            self.assertNotIn(secret, repr(result))

    def test_media_tag_prevents_master_quality_guess_in_a_mixed_document(self):
        with manifest_server({'/mixed.m3u8': reply(MASTER + MEDIA.removeprefix('#EXTM3U\n'))}) as (base, _):
            result = self.inspect(base + '/mixed.m3u8')
        self.assertEqual((result.reason, result.height, result.variants), ('media_playlist', None, 0))

    def test_each_accepted_mime_is_case_insensitive_and_accepts_parameters(self):
        for mime in ('application/vnd.apple.mpegurl', 'audio/mpegurl', 'audio/x-mpegurl',
                     'application/x-mpegurl'):
            with self.subTest(mime=mime), manifest_server(
                    {'/master.m3u8': reply(**{'Content-Type': mime.upper() + '; charset=utf-8'})}) as (base, _):
                self.assertEqual(self.inspect(base + '/master.m3u8').reason, 'master_playlist')

    def test_non_manifest_mime_is_rejected_before_reading_body(self):
        for mime in ('video/mp2t', 'audio/mpeg', 'application/octet-stream', 'text/html',
                     'image/png', 'text/plain', ''):
            with self.subTest(mime=mime), manifest_server(
                    {'/master.m3u8': reply(**{'Content-Type': mime})}) as (base, calls):
                with patch.object(HTTPResponse, 'read1', side_effect=AssertionError('body was read')):
                    result = self.inspect(base + '/master.m3u8')
            self.assertEqual((result.state, result.reason), ('unknown', 'invalid_content_type'))
            self.assertEqual(len(calls), 1)

    def test_only_explicit_http_manifest_paths_are_eligible(self):
        with manifest_server({}) as (base, calls):
            cases = [(base + '/stream.ts', 'unsupported_extension'),
                     (base + '/stream.mp3?next=master.m3u8', 'unsupported_extension'),
                     (base + '/master?file=.m3u8', 'unsupported_extension'),
                     (base.replace('://', '://PRIVATE_USER:PRIVATE_PASSWORD@') + '/master.m3u8', 'invalid_url'),
                     ('udp://127.0.0.1/master.m3u8', 'unsupported_scheme'),
                     ('file:///master.m3u8', 'unsupported_scheme'),
                     ('http://', 'invalid_url'),
                     ('http://127.0.0.1:bad/master.m3u8', 'invalid_url'),
                     (base + '/master.m3u8\nInjected: secret', 'invalid_url')]
            for url, reason in cases:
                with self.subTest(reason=reason, url=url):
                    result = self.inspect(url)
                    self.assertEqual((result.state, result.reason), ('unknown', reason))
                    self.assertNotIn('PRIVATE_', repr(result))
            self.assertEqual(calls, [])

    def test_invalid_headers_fail_before_request(self):
        headers = [{'User-Agent': 'safe\r\nAuthorization: SECRET'},
                   {'Bad Name': 'safe'}, {'User-Agent': 'secret\x00'},
                   {'User-Agent': 'secret\x7f'}, {'Host': 'another.invalid'},
                   {'Content-Length': '99'}, {'User-Agent': 12}, ['bad']]
        with manifest_server({}) as (base, calls):
            for values in headers:
                with self.subTest(headers=values):
                    result = self.inspect(base + '/master.m3u8', values)
                    self.assertEqual((result.state, result.reason), ('unknown', 'invalid_headers'))
            self.assertEqual(calls, [])

    def test_redirects_and_error_statuses_are_not_followed_or_retried(self):
        cases = [(302, 'unknown', 'redirect'), (307, 'unknown', 'redirect'),
                 (404, 'unreachable', 'not_found'), (410, 'unreachable', 'gone'),
                 (401, 'unknown', 'unauthorized'), (403, 'unknown', 'forbidden'),
                 (405, 'unknown', 'method_not_allowed'), (429, 'unknown', 'rate_limited'),
                 (503, 'unknown', 'server_error')]
        routes = {f'/{status}.m3u8': (status, {'Location': '/target.m3u8?token=HIDDEN'}, b'')
                  for status, _, _ in cases}
        routes['/target.m3u8?token=HIDDEN'] = reply()
        with manifest_server(routes) as (base, calls):
            for status, state, reason in cases:
                with self.subTest(status=status):
                    result = self.inspect(base + f'/{status}.m3u8')
                    self.assertEqual((result.state, result.reason), (state, reason))
                    self.assertNotIn('HIDDEN', repr(result))
        self.assertEqual([path for _, path, _ in calls], [f'/{status}.m3u8' for status, _, _ in cases])

    def test_declared_and_undeclared_oversize_are_rejected(self):
        routes = {'/declared.m3u8': reply(**{'Content-Length': '1000000'}),
                  '/chunked.m3u8': reply(MASTER + '#' * 4096)}
        with manifest_server(routes) as (base, _):
            for path in routes:
                with self.subTest(path=path):
                    self.assertEqual(self.inspect(base + path, max_bytes=512).reason, 'size_limit')

    def test_exact_byte_limit_allows_a_complete_manifest(self):
        with manifest_server({'/master.m3u8': reply(**{'Content-Length': len(MASTER.encode('utf-8'))})}) as (base, _):
            result = self.inspect(base + '/master.m3u8', max_bytes=len(MASTER.encode('utf-8')))
        self.assertEqual(result.reason, 'master_playlist')

    def test_compression_invalid_lengths_and_truncation_are_sanitized(self):
        cases = [('/gzip.m3u8', reply(**{'Content-Encoding': 'gzip'}), 'unsupported_content_encoding'),
                 ('/bad-length.m3u8', reply(**{'Content-Length': 'SECRET'}), 'invalid_content_length'),
                 ('/negative.m3u8', reply(**{'Content-Length': '-1'}), 'invalid_content_length'),
                 ('/truncated.m3u8', reply(**{'Content-Length': 1000}), 'network_error')]
        with manifest_server({path: response for path, response, _ in cases}) as (base, _):
            for path, _, reason in cases:
                with self.subTest(path=path):
                    result = self.inspect(base + path)
                    self.assertEqual((result.state, result.reason), ('unknown', reason))
                    self.assertNotIn('SECRET', repr(result))

    def test_utf8_and_first_line_are_strict(self):
        cases = [(b'#EXTM3U\n#EXT-X-TARGETDURATION:6\n#\xff', 'invalid_encoding'),
                 ('\ufeff' + MASTER, 'invalid_manifest'), ('\n' + MASTER, 'invalid_manifest'),
                 ('<html>SECRET</html>', 'invalid_manifest'), ('#EXTM3U\n#EXT-X-VERSION:3\n', 'invalid_manifest')]
        with manifest_server({f'/{i}.m3u8': reply(text) for i, (text, _) in enumerate(cases)}) as (base, _):
            for i, (_, reason) in enumerate(cases):
                with self.subTest(case=i):
                    result = self.inspect(base + f'/{i}.m3u8')
                    self.assertEqual((result.state, result.reason), ('unknown', reason))

    def test_variant_requires_a_following_uri_and_invalid_variants_are_independent(self):
        master = ('#EXTM3U\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=9999999,RESOLUTION=3840x2160\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=99999x99999\n/bad.m3u8\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080\n'
                  '#ignored:comment\n/good.m3u8\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=9999999,RESOLUTION=3840x2160\n')
        with manifest_server({'/master.m3u8': reply(master)}) as (base, calls):
            result = self.inspect(base + '/master.m3u8')
        self.assertEqual((result.reason, result.height, result.variants), ('master_playlist', 1080, 1))
        self.assertEqual(len(calls), 1)

    def test_malformed_numeric_or_quoted_attributes_do_not_claim_quality(self):
        attrs = ['BANDWIDTH=0,RESOLUTION=1920x1080',
                 'BANDWIDTH=100,RESOLUTION=0x1080',
                 'BANDWIDTH=100,RESOLUTION=1920x16385',
                 'BANDWIDTH=100,FRAME-RATE=nan',
                 'BANDWIDTH=100,FRAME-RATE=-30',
                 'BANDWIDTH=100,CODECS="avc1.640028,mp4a.40.2',
                 'BANDWIDTH=100,RESOLUTION=1920x1080,RESOLUTION=3840x2160']
        with manifest_server({f'/{i}.m3u8': reply('#EXTM3U\n#EXT-X-STREAM-INF:' + value + '\n/a.m3u8\n')
                              for i, value in enumerate(attrs)}) as (base, _):
            for i in range(len(attrs)):
                with self.subTest(case=i):
                    result = self.inspect(base + f'/{i}.m3u8')
                    self.assertEqual((result.state, result.reason, result.height, result.variants),
                                     ('unknown', 'invalid_manifest', None, 0))

    def test_audio_only_master_does_not_invent_resolution(self):
        text = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"\naudio.m3u8\n'
        with manifest_server({'/audio.m3u8': reply(text)}) as (base, _):
            result = self.inspect(base + '/audio.m3u8')
        self.assertEqual((result.reason, result.height, result.fps, result.bandwidth, result.variants),
                         ('master_playlist', None, None, 128000, 1))

    def test_invalid_variant_reference_does_not_complete_a_declaration(self):
        for reference in ('http://', 'https://[broken', 'file:///private.m3u8', 'bad reference.m3u8'):
            text = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=1920x1080\n' + reference + '\n'
            with self.subTest(reference=reference), manifest_server({'/master.m3u8': reply(text)}) as (base, calls):
                result = self.inspect(base + '/master.m3u8')
            self.assertEqual((result.state, result.reason, result.variants), ('unknown', 'invalid_manifest', 0))
            self.assertEqual(len(calls), 1)

    def test_slow_response_times_out_without_retry_and_redacts_url(self):
        def slow(handler):
            time.sleep(0.15)
            handler.send_response(200)
            handler.send_header('Content-Type', MIME)
            handler.end_headers()
            handler.wfile.write(MASTER.encode('utf-8'))
        with manifest_server({'/slow.m3u8?token=TOPSECRET': slow}) as (base, calls):
            result = self.inspect(base + '/slow.m3u8?token=TOPSECRET', timeout=0.025)
        self.assertEqual((result.state, result.reason), ('unknown', 'timeout'))
        self.assertEqual(len(calls), 1)
        for value in ('TOPSECRET', base):
            self.assertNotIn(value, repr(result))

    def test_body_deadline_is_not_extended_by_dripping_bytes(self):
        def drip(handler):
            handler.send_response(200)
            handler.send_header('Content-Type', MIME)
            handler.end_headers()
            for byte in MASTER.encode('utf-8'):
                handler.wfile.write(bytes([byte]))
                handler.wfile.flush()
                time.sleep(0.01)
        with manifest_server({'/drip.m3u8': drip}) as (base, _):
            start = time.monotonic()
            result = self.inspect(base + '/drip.m3u8', timeout=0.06)
            elapsed = time.monotonic() - start
        self.assertEqual((result.state, result.reason), ('unknown', 'timeout'))
        self.assertLess(elapsed, 0.2)

    def test_untrusted_tls_certificate_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / 'cert.pem'
            key = Path(directory) / 'key.pem'
            cert.write_text(TEST_CERT, encoding='ascii')
            key.write_text(TEST_KEY, encoding='ascii')
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            with manifest_server({'/master.m3u8': reply()}, tls=context) as (base, calls):
                result = self.inspect(base + '/master.m3u8')
        self.assertEqual((result.state, result.reason), ('unknown', 'tls_error'))
        self.assertEqual(calls, [])

    def test_malformed_http_response_returns_a_fixed_reason(self):
        def malformed(handler):
            handler.wfile.write(b'HTTP/1.1 PRIVATE_RESPONSE\r\n\r\n')
        with manifest_server({'/bad.m3u8?token=TOPSECRET': malformed}) as (base, calls):
            result = self.inspect(base + '/bad.m3u8?token=TOPSECRET')
        self.assertEqual((result.state, result.reason), ('unknown', 'network_error'))
        self.assertEqual(len(calls), 1)
        self.assertNotIn('PRIVATE_RESPONSE', repr(result))
        self.assertNotIn('TOPSECRET', repr(result))


if __name__ == '__main__':
    unittest.main()
