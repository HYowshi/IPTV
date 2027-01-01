"""Exercise the real command, real HTTP client and real file publication."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / 'UpdateIPTV.py'


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.requests = []
        self.catalog_status = 200
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append(('GET', self.path))
                if self.path == '/start':
                    self.send_response(302)
                    self.send_header('Location', '/nested/catalog.m3u')
                    self.end_headers()
                    return
                if self.path not in ('/catalog', '/nested/catalog.m3u'):
                    self.send_error(500, 'A stream body must never be requested')
                    return
                body = owner.source.encode('utf-8')
                self.send_response(owner.catalog_status)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_HEAD(self):
                owner.requests.append(('HEAD', self.path))
                self.send_response(404 if self.path == '/old' else 200)
                self.send_header('Content-Type', 'application/vnd.apple.mpegurl')
                self.end_headers()

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.base = f'#EXTM3U\n#EXTINF:-1 tvg-id="one",Tin tức 1\n{self.origin}/old\n'
        self.source = (f'#EXTM3U\n#EXTINF:-1 tvg-id="one",Tin tức 1\n{self.origin}/new\n'
                       f'#EXTINF:-1 tvg-id="two",Địa phương\n{self.origin}/local\n')
        for name in ['IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u']:
            (self.root / name).write_bytes(self.base.encode('utf-8'))
        config = {'version': 1, 'legacy_enabled': False, 'sources': [
            {'id': 'loopback', 'url': self.origin + '/catalog', 'allow_new': True}]}
        (self.root / 'sources.json').write_text(json.dumps(config), encoding='utf-8')

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def command(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), '--root', str(self.root),
                               '--config', 'sources.json', '--report-dir', 'report',
                               '--timeout', '1', '--workers', '2', '--probe-limit', '10', *args],
                              capture_output=True, text=True, encoding='utf-8', timeout=15)

    def test_command_publishes_verified_transport_and_new_channel_without_media_get(self):
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stderr)
        master = (self.root / 'IPTV_Master.m3u').read_text(encoding='utf-8')
        supplement = (self.root / 'Vietnam_HBO_Final.m3u').read_text(encoding='utf-8')
        self.assertIn(self.origin + '/new', master)
        self.assertNotIn(self.origin + '/old', master)
        self.assertNotIn('Địa phương', master)
        self.assertIn('Địa phương', supplement)
        self.assertEqual([path for method, path in self.requests if method == 'GET'], ['/catalog'])
        report = json.loads((self.root / 'report/report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(report['outputs']['Vietnam_HBO_Final.m3u']['added'], 1)

    def test_command_dry_run_plans_changes_but_leaves_original_bytes(self):
        result = self.command('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ['IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u']:
            self.assertEqual((self.root / name).read_bytes(), self.base.encode('utf-8'))
        report = json.loads((self.root / 'report/report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['status'], 'dry_run')
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['replaced'], 1)

    def test_catalog_only_dry_run_never_probes_stream_endpoints(self):
        result = self.command('--dry-run', '--check', 'none')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.requests, [('GET', '/catalog')])

    def test_command_failure_returns_nonzero_and_retains_published_bytes(self):
        self.catalog_status = 503
        result = self.command()
        self.assertEqual(result.returncode, 2, result.stderr)
        for name in ['IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u']:
            self.assertEqual((self.root / name).read_bytes(), self.base.encode('utf-8'))
        self.assertTrue((self.root / 'report/summary.md').is_file())
        self.assertNotIn(self.origin, result.stdout + result.stderr)

    def test_relative_stream_is_resolved_against_final_catalog_redirect(self):
        config_path = self.root / 'sources.json'
        config = json.loads(config_path.read_text(encoding='utf-8'))
        config['sources'][0]['url'] = self.origin + '/start'
        config_path.write_text(json.dumps(config), encoding='utf-8')
        self.source = '#EXTM3U\n#EXTINF:-1 tvg-id="one",Tin tức 1\nlive/new\n'
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = (self.root / 'IPTV_Master.m3u').read_text(encoding='utf-8')
        self.assertIn(self.origin + '/nested/live/new', output)
        self.assertIn(('HEAD', '/nested/live/new'), self.requests)
        self.assertNotIn(('HEAD', '/live/new'), self.requests)


if __name__ == '__main__':
    unittest.main()
