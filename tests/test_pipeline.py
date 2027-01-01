import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from iptv_updater.network import CatalogError, HealthResult
from iptv_updater.pipeline import run_update
from iptv_updater.playlist import parse_playlist
from iptv_updater.selection import Quality
from iptv_updater.curated import request_key
from iptv_updater.pipeline import _headers


def catalog(*entries):
    return '#EXTM3U\n' + ''.join(
        f'#EXTINF:-1 tvg-id="{identity}" group-title="Tin tức",{name}\n{url}\n'
        for identity, name, url in entries
    )


class FixtureClient:
    def __init__(self, catalogs, health=None):
        self.catalogs = catalogs
        self.health = health or {}
        self.probed = []

    def fetch_catalog(self, url):
        value = self.catalogs[url]
        if isinstance(value, Exception):
            raise value
        return value

    def head(self, url, headers=None):
        self.probed.append((url, headers))
        return self.health.get(url, HealthResult('unknown', 'timeout', None))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.old = 'https://channel.invalid/old?token=PRIVATE'
        self.new = 'https://channel.invalid/new?token=SECRET'
        self.source = 'https://catalog.invalid/list'
        self.base = catalog(('news.vn', 'Tin tức 1', self.old))
        for name in ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u'):
            (self.root / name).write_text(self.base, encoding='utf-8')
        self.settings = {
            'version': 1, 'legacy_enabled': False,
            'min_success_ratio': 0.5, 'max_added_channels': 10,
            'sources': [{'id': 'test', 'url': self.source, 'enabled': True,
                         'priority': 10, 'allow_new': True}],
        }

    def run_pipeline(self, text=None, health=None, **kwargs):
        (self.root / 'sources.json').write_text(json.dumps(self.settings), encoding='utf-8')
        client = FixtureClient({self.source: text if text is not None else self.base}, health)
        report = run_update(self.root, self.root / 'sources.json',
                            self.root / 'report', client=client, **kwargs)
        return report, client

    def output(self, filename='IPTV_Master.m3u'):
        return (self.root / filename).read_text(encoding='utf-8')

    def test_all_sources_failing_keeps_both_published_files(self):
        report, _ = self.run_pipeline(CatalogError('network'))
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(self.output(), self.base)
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_partial_source_failure_below_threshold_cannot_publish(self):
        self.settings['sources'].append({'id': 'bad', 'url': 'https://catalog.invalid/bad'})
        self.settings['min_success_ratio'] = 0.75
        (self.root / 'sources.json').write_text(json.dumps(self.settings), encoding='utf-8')
        client = FixtureClient({self.source: self.base, 'https://catalog.invalid/bad': CatalogError('timeout')})
        report = run_update(self.root, self.root / 'sources.json', self.root / 'report', client=client)
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(self.output(), self.base)

    def test_only_definitely_missing_stream_is_replaced_and_metadata_stays(self):
        report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertEqual(report['status'], 'updated')
        output = self.output()
        self.assertIn(self.new, output)
        self.assertNotIn(self.old, output)
        self.assertIn('Tin tức 1', output)
        self.assertEqual(len(parse_playlist(output).entries), 1)

    def test_403_405_and_network_unknown_never_discard_existing_stream(self):
        for reason, status in [('forbidden', 403), ('method_not_allowed', 405), ('timeout', None)]:
            with self.subTest(reason=reason):
                report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
                    self.old: HealthResult('unknown', reason, status),
                    self.new: HealthResult('reachable', 'http_success', 200),
                })
                self.assertEqual(report['status'], 'unchanged')
                self.assertEqual(self.output(), self.base)

    def test_same_id_with_different_channel_number_cannot_replace(self):
        report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 2', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertIn(self.old, self.output())
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['replaced'], 0)

    def test_new_channels_go_to_supplement_without_changing_master_lineup(self):
        text = catalog(('news.vn', 'Tin tức 1', self.old), ('local.vn', 'Địa phương', self.new))
        report, _ = self.run_pipeline(text, {self.new: HealthResult('reachable', 'http_success', 200)})
        self.assertEqual(self.output(), self.base)
        supplement = parse_playlist(self.output('Vietnam_HBO_Final.m3u'))
        self.assertEqual([e.name for e in supplement.entries], ['Tin tức 1', 'Địa phương'])
        self.assertEqual(report['outputs']['Vietnam_HBO_Final.m3u']['added'], 1)

    def test_unknown_new_stream_is_not_published_as_healthy(self):
        report, _ = self.run_pipeline(catalog(('local.vn', 'Địa phương', self.new)))
        self.assertEqual(report['status'], 'unchanged')
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_legacy_replacement_only_source_cannot_add_unrelated_channels(self):
        self.settings['sources'][0]['allow_new'] = False
        report, _ = self.run_pipeline(catalog(('foreign', 'Unrelated', self.new)), {
            self.new: HealthResult('reachable', 'http_success', 200)})
        self.assertEqual(report['status'], 'unchanged')
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_probe_budget_exhaustion_preserves_baseline(self):
        report, client = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        }, probe_limit=1)
        self.assertEqual(len(client.probed), 1)
        self.assertEqual(report['status'], 'unchanged')
        self.assertIn(self.old, self.output())

    def test_protected_entries_are_retained_opaque_and_never_probed(self):
        opaque = '#EXTM3U\n#EXTINF:-1 tvg-id="opaque",Opaque\n#EXTDRM:PRIVATE_PAYLOAD\nhttps://channel.invalid/opaque\n'
        (self.root / 'IPTV_Master.m3u').write_text(opaque, encoding='utf-8')
        report, client = self.run_pipeline()
        self.assertEqual(self.output(), opaque)
        self.assertFalse(any(url.endswith('/opaque') for url, _ in client.probed))
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['protected_retained'], 1)

    def test_dry_run_never_writes_even_when_replacement_available(self):
        report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        }, dry_run=True)
        self.assertEqual(report['status'], 'dry_run')
        self.assertEqual(self.output(), self.base)
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['replaced'], 1)

    def test_reports_contain_counts_but_no_urls_tokens_or_names(self):
        self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        report_text = ''.join(p.read_text(encoding='utf-8') for p in (self.root / 'report').iterdir())
        for private in ['PRIVATE', 'SECRET', 'channel.invalid', 'catalog.invalid', 'Tin tức 1']:
            self.assertNotIn(private, report_text)
        self.assertIn('replaced', report_text)

    def test_metadata_only_mode_requires_dry_run(self):
        report, client = self.run_pipeline(check='none')
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(client.probed, [])

    def test_second_file_write_failure_restores_first_file(self):
        import os
        real_replace = os.replace
        calls = []

        def fail_second(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError('synthetic disk failure')
            return real_replace(src, dst)

        with patch('iptv_updater.pipeline.os.replace', side_effect=fail_second):
            report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
                self.old: HealthResult('unreachable', 'not_found', 404),
                self.new: HealthResult('reachable', 'http_success', 200),
            })
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(self.output(), self.base)
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_corrupt_baseline_blocks_both_outputs(self):
        (self.root / 'IPTV_Master.m3u').write_text('<html>error</html>', encoding='utf-8')
        report, _ = self.run_pipeline()
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_addition_limit_blocks_an_unexpected_catalog_expansion(self):
        self.settings['max_added_channels'] = 0
        report, _ = self.run_pipeline(catalog(('new', 'New channel', self.new)), {
            self.new: HealthResult('reachable', 'http_success', 200)})
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_daily_probe_rotation_eventually_reaches_tail_of_new_catalog(self):
        rows = [(f'new-{i}', f'New channel {i}', f'https://channel.invalid/new-{i}')
                for i in range(7)]
        health = {rows[-1][2]: HealthResult('reachable', 'http_success', 200)}
        for day in range(3):
            with patch('iptv_updater.pipeline.time.time', return_value=day * 86400):
                report, client = self.run_pipeline(catalog(*rows), health, probe_limit=4)
            self.assertLessEqual(len(client.probed), 4)
        self.assertIn(rows[-1][2], self.output('Vietnam_HBO_Final.m3u'))
        self.assertEqual(report['outputs']['Vietnam_HBO_Final.m3u']['added'], 1)

    def test_unmodeled_http_headers_cannot_borrow_a_false_404_from_same_url(self):
        opaque = self.base.replace(self.old, '#EXTHTTP:{"X-Access":"PRIVATE"}\n' + self.old)
        (self.root / 'IPTV_Master.m3u').write_text(opaque, encoding='utf-8')
        report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertEqual(self.output(), opaque)
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['replaced'], 0)

    def test_unsupported_http_option_is_inconclusive_without_a_probe(self):
        opaque = self.base.replace(self.old, '#EXTVLCOPT:http-cookie=PRIVATE\n' + self.old)
        for name in ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u'):
            (self.root / name).write_text(opaque, encoding='utf-8')
        report, client = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertEqual(self.output(), opaque)
        self.assertEqual(client.probed, [])

    def test_malformed_supported_header_cannot_be_silently_omitted(self):
        opaque = self.base.replace(self.old, '#EXTVLCOPT:http-user-agent\n' + self.old)
        for name in ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u'):
            (self.root / name).write_text(opaque, encoding='utf-8')
        report, client = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertEqual(self.output(), opaque)
        self.assertEqual(client.probed, [])

    def test_external_edit_during_fetch_is_never_overwritten(self):
        original_runner = FixtureClient.fetch_catalog
        external = self.base + '# External edit\n'

        def edit_during_fetch(client, url):
            (self.root / 'IPTV_Master.m3u').write_text(external, encoding='utf-8')
            return original_runner(client, url)

        with patch.object(FixtureClient, 'fetch_catalog', new=edit_during_fetch):
            report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
                self.old: HealthResult('unreachable', 'not_found', 404),
                self.new: HealthResult('reachable', 'http_success', 200),
            })
        self.assertEqual(report['status'], 'blocked')
        self.assertIn('baseline_changed_during_update', report['reasons'])
        self.assertEqual(self.output(), external)
        self.assertEqual(self.output('Vietnam_HBO_Final.m3u'), self.base)

    def test_same_channel_quality_labels_can_match_and_upgrade_when_both_reachable(self):
        old = catalog(('news.vn', 'Tin tức 1 HD', self.old))
        for name in ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u'):
            (self.root / name).write_text(old, encoding='utf-8')
        report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1 FHD', self.new)), {
            self.old: HealthResult('reachable', 'http_success', 200),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertIn(self.new, self.output())
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['quality_upgraded'], 1)
        self.assertEqual(report['outputs']['Vietnam_HBO_Final.m3u']['added'], 0)

    def test_exact_transport_duplicates_are_removed_with_channel_coverage_preserved(self):
        duplicate = self.base + self.base.split('\n', 1)[1]
        (self.root / 'Vietnam_HBO_Final.m3u').write_text(duplicate, encoding='utf-8')
        report, _ = self.run_pipeline()
        counts = report['outputs']['Vietnam_HBO_Final.m3u']
        self.assertEqual(counts['before'], 2)
        self.assertEqual(counts['after'], 1)
        self.assertEqual(counts['duplicates_removed'], 1)

    def test_existing_working_alternate_can_rescue_a_dead_primary(self):
        alternate = catalog(('news.vn', 'Tin tức 1', self.new))
        (self.root / 'Vietnam_HBO_Final.m3u').write_text(alternate, encoding='utf-8')
        report, _ = self.run_pipeline(self.base, {
            self.old: HealthResult('unreachable', 'not_found', 404),
            self.new: HealthResult('reachable', 'http_success', 200),
        })
        self.assertIn(self.new, self.output())

    def test_curated_feed_persists_hashed_health_and_removes_confirmed_dead(self):
        self.settings['app_feed'] = {'enabled': True}
        live = HealthResult('reachable', 'ok', 200)
        report, _ = self.run_pipeline(health={self.old: live})
        self.assertEqual(report['status'], 'updated')
        feed = self.output('app_channels.m3u')
        self.assertEqual(len(parse_playlist(feed).entries), 1)
        safe = (self.root / '.iptv-state/health.json').read_text()
        for private in ('PRIVATE', 'channel.invalid', 'Tin tức 1'):
            self.assertNotIn(private, safe)
        report, _ = self.run_pipeline(health={self.old: HealthResult('unknown', 'forbidden', 403)})
        self.assertEqual(len(parse_playlist(self.output('app_channels.m3u')).entries), 1)
        self.assertEqual(report['app_feed']['stale_channels'], 1)
        report, _ = self.run_pipeline(health={self.old: HealthResult('unreachable', 'gone', 410)})
        self.assertEqual(len(parse_playlist(self.output('app_channels.m3u')).entries), 0)
        self.assertIn(self.old, self.output())

    def test_curated_feed_dry_run_never_creates_publication_or_health_state(self):
        self.settings['app_feed'] = {'enabled': True}
        report, _ = self.run_pipeline(health={self.old: HealthResult('reachable', 'ok', 200)}, dry_run=True)
        self.assertEqual(report['app_feed']['channel_count'], 1)
        for path in ('app_channels.m3u', 'catalog-status.json', '.iptv-state/health.json'):
            self.assertFalse((self.root / path).exists())

    def test_quality_callback_is_used_by_archive_and_curated_selection(self):
        self.settings['app_feed'] = {'enabled': True}
        def quality(row):
            height = 1080 if row.url == self.new else 720
            return Quality(height, 25, None, 'h264', f'{height}p', 'manifest_metadata')
        report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
            self.old: HealthResult('reachable', 'ok', 200),
            self.new: HealthResult('reachable', 'ok', 200),
        }, quality_callback=quality)
        self.assertIn(self.new, self.output())
        self.assertIn(self.new, self.output('app_channels.m3u'))
        self.assertEqual(report['outputs']['IPTV_Master.m3u']['quality_upgraded'], 1)

    def test_curated_publication_failure_rolls_back_archives_and_new_files(self):
        import os
        self.settings['app_feed'] = {'enabled': True}
        replace = os.replace
        def fail_status(src, dst):
            if Path(dst).name == 'catalog-status.json':
                raise OSError('synthetic write failure')
            return replace(src, dst)
        with patch('iptv_updater.pipeline.os.replace', side_effect=fail_status):
            report, _ = self.run_pipeline(catalog(('news.vn', 'Tin tức 1', self.new)), {
                self.old: HealthResult('unreachable', 'not_found', 404),
                self.new: HealthResult('reachable', 'ok', 200),
            })
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(self.output(), self.base)
        self.assertFalse((self.root / 'app_channels.m3u').exists())
        self.assertFalse((self.root / '.iptv-state/health.json').exists())

    def seed_app_health(self, rows, now, ages):
        raw = catalog(*rows)
        (self.root / 'app_channels.m3u').write_text(raw, encoding='utf-8')
        records = {}
        for row, age in zip(parse_playlist(raw).entries, ages):
            stamp = (now - timedelta(days=age)).isoformat()
            records[request_key(row, _headers)] = {
                'state': 'reachable', 'reason': 'ok', 'status': 200,
                'checked_at_utc': stamp, 'last_reachable_utc': stamp,
            }
        state = self.root / '.iptv-state/health.json'
        state.parent.mkdir(exist_ok=True)
        state.write_text(json.dumps({'version': 1, 'entries': records}), encoding='utf-8')

    def test_published_app_transport_is_checked_before_a_large_legacy_baseline(self):
        self.settings['app_feed'] = {'enabled': True}
        rows = [(f'old-{i}', f'Archive {i}', f'https://channel.invalid/archive-{i}') for i in range(1000)]
        for name in ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u'):
            (self.root / name).write_text(catalog(*rows), encoding='utf-8')
        now = datetime.now(timezone.utc)
        self.seed_app_health([('app.vn', 'App channel', self.new)], now, [6.9])
        with patch('iptv_updater.pipeline.time.time', return_value=0):
            report, client = self.run_pipeline(health={self.new: HealthResult('reachable', 'ok', 200)})
        self.assertEqual(client.probed[0][0], self.new)
        self.assertLessEqual(len(client.probed), 400)
        self.assertEqual(report['probes']['app_deferred'], 0)
        self.assertEqual(report['app_feed']['channel_count'], 1)
        self.assertEqual(report['app_feed']['fresh_channels'], 1)
        self.assertIn(self.new, self.output('app_channels.m3u'))

    def test_app_reserve_checks_oldest_first_and_still_checks_new_candidates(self):
        self.settings['app_feed'] = {'enabled': True}
        now = datetime.now(timezone.utc)
        rows = [('recent', 'Recent', 'https://channel.invalid/recent'),
                ('oldest', 'Oldest', 'https://channel.invalid/oldest'),
                ('older', 'Older', 'https://channel.invalid/older')]
        self.seed_app_health(rows, now, [1, 6, 5])
        fresh = 'https://channel.invalid/brand-new'
        report, client = self.run_pipeline(catalog(('brand-new', 'Brand new', fresh)),
            {fresh: HealthResult('reachable', 'ok', 200)}, probe_limit=4)
        self.assertEqual([url for url, _ in client.probed[:2]], [rows[1][2], rows[2][2]])
        self.assertIn(fresh, [url for url, _ in client.probed])
        self.assertLessEqual(len(client.probed), 4)
        self.assertEqual(report['probes']['app_deferred'], 1)

    def test_persisted_oldest_first_rotation_checks_every_large_app_entry(self):
        self.settings['app_feed'] = {'enabled': True}
        now = datetime.now(timezone.utc)
        rows = [(f'app-{i}', f'App {i}', f'https://channel.invalid/app-{i}') for i in range(6)]
        self.seed_app_health(rows, now, [5.9, 5.8, 5.7, 5.6, 5.5, 5.4])
        checked = set()
        for day in range(3):
            with patch('iptv_updater.pipeline.datetime') as clock:
                clock.now.return_value = now + timedelta(days=day)
                report, client = self.run_pipeline(
                    health={row[2]: HealthResult('reachable', 'ok', 200) for row in rows}, probe_limit=4)
            checked.update(url for url, _ in client.probed)
            self.assertLessEqual(len(client.probed), 4)
        self.assertTrue({row[2] for row in rows}.issubset(checked))
        self.assertEqual(report['app_feed']['channel_count'], 6)

    def test_failed_optional_legacy_sources_do_not_block_a_healthy_primary(self):
        self.settings['legacy_enabled'] = True
        legacy_urls = [f'https://legacy.invalid/catalog-{i}' for i in range(10)]
        (self.root / 'M3U_list.txt').write_text('\n'.join(legacy_urls), encoding='utf-8')
        self.settings['min_success_ratio'] = 0.75
        (self.root / 'sources.json').write_text(json.dumps(self.settings), encoding='utf-8')
        client = FixtureClient({self.source: self.base, **{url: CatalogError('timeout') for url in legacy_urls}})
        report = run_update(self.root, self.root / 'sources.json', self.root / 'report', client=client)
        self.assertEqual(report['status'], 'unchanged')
        self.assertEqual(report['sources_ok'], 1)
        self.assertEqual(report['sources_total'], 11)
        self.assertEqual(report['required_sources_ok'], 1)
        self.assertEqual(report['required_sources_total'], 1)

    def test_legacy_successes_cannot_mask_all_primary_sources_failing(self):
        self.settings['legacy_enabled'] = True
        legacy = 'https://legacy.invalid/catalog'
        (self.root / 'M3U_list.txt').write_text(legacy, encoding='utf-8')
        (self.root / 'sources.json').write_text(json.dumps(self.settings), encoding='utf-8')
        client = FixtureClient({self.source: CatalogError('timeout'), legacy: self.base})
        report = run_update(self.root, self.root / 'sources.json', self.root / 'report', client=client)
        self.assertEqual(report['status'], 'blocked')
        self.assertIn('source_success_below_threshold', report['reasons'])
        self.assertEqual(report['required_sources_ok'], 0)

    def test_legacy_only_configuration_still_has_a_success_gate(self):
        self.settings['legacy_enabled'] = True
        self.settings['sources'] = []
        legacy = 'https://legacy.invalid/catalog'
        (self.root / 'M3U_list.txt').write_text(legacy, encoding='utf-8')
        (self.root / 'sources.json').write_text(json.dumps(self.settings), encoding='utf-8')
        client = FixtureClient({legacy: self.base})
        report = run_update(self.root, self.root / 'sources.json', self.root / 'report', client=client)
        self.assertEqual(report['status'], 'unchanged')
        self.assertEqual(report['required_sources_ok'], 1)
        self.assertEqual(report['required_sources_total'], 1)


if __name__ == '__main__':
    unittest.main()
