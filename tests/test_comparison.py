"""Offline comparison: decisions, complete coverage, and private reports."""
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from iptv_updater.network import HealthResult
from iptv_updater.playlist import Entry, Playlist

try:
    comparison = importlib.import_module('iptv_updater.comparison')
except ModuleNotFoundError as error:
    if error.name != 'iptv_updater.comparison':
        raise
    comparison = None


def entry(name, suffix, directives=(), metadata=''):
    return Entry((f'#EXTINF:-1 {metadata},{name}', *directives, f'https://fixture.invalid/{suffix}'))


def playlist(*entries):
    return Playlist('#EXTM3U', entries)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(comparison, 'Offline comparison is missing')

    def test_every_baseline_row_has_an_identity_and_original_order(self):
        old = [entry('News 1 HD', 'one'), entry('News 2 HD', 'two')]
        report = comparison.compare_catalogs({'a.m3u': playlist(*old), 'b.m3u': playlist(old[0])}, {},
                                             lambda row: HealthResult('unknown', 'not_checked'))
        self.assertEqual([(r['file'], r['index'], r['channel'], r['canonical_key']) for r in report['rows']],
                         [('a.m3u', 1, 'News 1 HD', 'news1'), ('a.m3u', 2, 'News 2 HD', 'news2'),
                          ('b.m3u', 1, 'News 1 HD', 'news1')])

    def test_dead_current_selects_live_external_match_and_respects_number(self):
        old, new, wrong = entry('News 1 HD', 'old'), entry('News 1 FHD', 'new'), entry('News 2 4K', 'wrong')
        report = comparison.compare_catalogs({'a': playlist(old)}, {'external': playlist(wrong, new)},
            lambda row: HealthResult('unreachable' if row is old else 'reachable', 'not_found' if row is old else 'ok', 404 if row is old else 200))
        row = report['rows'][0]
        self.assertEqual((row['decision'], row['selected_source'], row['selected_index']), ('replace_unreachable', 'external', 2))
        self.assertEqual((row['quality_before']['height'], row['quality_after']['height']), (720, 1080))

    def test_other_baseline_supplies_working_alternate_when_source_is_empty(self):
        old, alternate = entry('News HD', 'old'), entry('News HD', 'alternate')
        rows = comparison.compare_catalogs({'a': playlist(old), 'b': playlist(alternate)}, {},
            lambda row: HealthResult('unreachable' if row is old else 'reachable', 'fixture'))['rows']
        self.assertEqual((rows[0]['decision'], rows[0]['selected_source']), ('replace_unreachable', 'b'))
        self.assertEqual(rows[1]['decision'], 'keep_current')

    def test_live_equal_quality_and_unknown_current_keep_original(self):
        old, equivalent = entry('News HD', 'old'), entry('News HD', 'new')
        for state, decision in [('reachable', 'keep_current'), ('unknown', 'current_unknown')]:
            with self.subTest(state=state):
                row = comparison.compare_catalogs({'a': playlist(old)}, {'external': playlist(equivalent)},
                    lambda row: HealthResult(state if row is old else 'reachable', 'fixture'))['rows'][0]
                self.assertEqual((row['decision'], row['selected_source']), (decision, 'a'))

    def test_protected_and_unmodeled_transports_never_reach_callback(self):
        protected = entry('Secret HD', 'protected', ('#KODIPROP:license_key=SECRET',))
        unsupported = entry('Other HD', 'headers', ('#EXTHTTP:{"Authorization":"SECRET"}',))
        def forbidden(row):
            raise AssertionError('Unsafe transport reached callback')
        report = comparison.compare_catalogs({'a': playlist(protected, unsupported)}, {}, forbidden)
        self.assertEqual([r['health'] for r in report['rows']], ['unknown', 'unknown'])
        self.assertTrue(report['rows'][0]['protected'])

    def test_duplicate_counts_do_not_collapse_channels_sharing_url(self):
        first = entry('News HD', 'shared')
        duplicate = entry('News FHD', 'shared', metadata='tvg-logo="private"')
        other = entry('Sport HD', 'shared')
        report = comparison.compare_catalogs({'a': playlist(first, duplicate, other)}, {},
                                             lambda row: HealthResult('unknown', 'not_checked'))
        self.assertEqual(len(report['rows']), 3)
        self.assertEqual(report['diagnostics']['exact_duplicates']['extra_entries'], 1)
        self.assertEqual(report['diagnostics']['shared_url_conflicts']['groups'], 1)
        self.assertEqual(report['diagnostics']['shared_url_conflicts']['conflicting_pairs'], 2)

    def test_shared_url_conflicts_are_visible_even_with_different_headers(self):
        first = entry('News HD', 'shared', ('#EXTVLCOPT:http-user-agent=First',))
        other = entry('Sport HD', 'shared', ('#EXTVLCOPT:http-user-agent=Second',))
        report = comparison.compare_catalogs({'a': playlist(first, other)}, {},
                                             lambda row: HealthResult('unknown', 'not_checked'))
        self.assertEqual(report['diagnostics']['shared_url_conflicts'], {'groups': 1, 'conflicting_pairs': 1})
        self.assertEqual(report['diagnostics']['exact_duplicates']['extra_entries'], 0)

    def test_cached_invalid_or_contradictory_health_cannot_establish_reachability(self):
        row = entry('News HD', 'one')
        checked = datetime.now(timezone.utc).isoformat()
        for fields in ({'state': [], 'reason': 'ok', 'status': 200},
                       {'state': 'reachable', 'reason': 'ok', 'status': 404},
                       {'state': 'unreachable', 'reason': 'timeout', 'status': 500},
                       {'state': 'reachable', 'reason': ['ok'], 'status': 200}):
            with self.subTest(fields=fields):
                value = dict(fields, checked_at_utc=checked)
                health = comparison.cached_health({comparison.request_key(row): value})(row)
                self.assertEqual(health.state, 'unknown')

    def test_output_redacts_transport_secrets_and_escapes_csv_and_markdown(self):
        old = entry('=News|[HD]', 'private?token=SECRET', ('#EXTVLCOPT:http-user-agent=SECRET',))
        report = comparison.compare_catalogs({'a': playlist(old)}, {},
                    lambda row: HealthResult('unknown', 'https://private.invalid/SECRET'))
        with tempfile.TemporaryDirectory() as directory:
            paths = comparison.write_report(report, Path(directory))
            text = '\n'.join(Path(path).read_text(encoding='utf-8') for path in paths.values())
            self.assertNotIn('SECRET', text)
            self.assertNotIn('private.invalid', text)
            csv_rows = list(csv.DictReader(io.StringIO(Path(paths['csv']).read_text(encoding='utf-8-sig'))))
            self.assertEqual(csv_rows[0]['channel'], "'=News|[HD]")
            self.assertIn(r'\|', Path(paths['markdown']).read_text(encoding='utf-8'))

    def test_cached_health_requires_full_request_key_and_fresh_aware_time(self):
        row = entry('News HD', 'one', ('#EXTVLCOPT:http-user-agent=Example',))
        now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        key = hashlib.sha256(json.dumps([row.url, [('User-Agent', 'Example')]], ensure_ascii=True, separators=(',', ':')).encode('utf8')).hexdigest()
        fresh = {'state': 'unreachable', 'reason': 'not_found', 'status': 404, 'checked_at_utc': now.isoformat()}
        self.assertEqual(comparison.cached_health({key: fresh}, now=now)(row), HealthResult('unreachable', 'not_found', 404))
        for checked in [(now - timedelta(hours=13)).isoformat(), '2027-01-01T11:00:00', 'invalid', (now + timedelta(hours=1)).isoformat()]:
            with self.subTest(checked=checked):
                stale = dict(fresh, checked_at_utc=checked)
                self.assertEqual(comparison.cached_health({key: stale}, now=now)(row).state, 'unknown')
        self.assertEqual(comparison.cached_health({}, now=now)(row).reason, 'cache_missing')

    def test_cache_cannot_override_protection_guard(self):
        row = entry('News HD', 'one', ('#EXTDRM:SECRET',))
        key = comparison.request_key(row)
        cache = {key: {'state': 'reachable', 'reason': 'ok', 'status': 200, 'checked_at_utc': datetime.now(timezone.utc).isoformat()}}
        self.assertEqual(comparison.cached_health(cache)(row).state, 'unknown')

    def test_cli_reads_only_local_catalogs_and_does_not_mutate_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = '#EXTM3U\n#EXTINF:-1,News HD\nhttps://fixture.invalid/base\n'
            for filename in ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u'):
                (root / filename).write_text(baseline, encoding='utf-8')
            source = root / 'source.m3u'
            source.write_text('#EXTM3U\n#EXTM3U url-tvg="https://fixture.invalid/guide"\n#EXTINF:-1,News FHD\nhttps://fixture.invalid/source\n', encoding='utf-8')
            result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'CompareIPTV.py'),
                '--root', str(root), '--source-path', str(source), '--source-id', 'external',
                '--health-cache', str(root / 'missing.json'), '--report-dir', str(root / 'reports')],
                capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('https://', result.stdout + result.stderr)
            report = json.loads((root / 'reports' / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(len(report['rows']), 2)
            self.assertEqual(report['summary']['health']['unknown'], 2)
            self.assertEqual((root / 'IPTV_Master.m3u').read_text(encoding='utf-8'), baseline)


if __name__ == '__main__':
    unittest.main()
