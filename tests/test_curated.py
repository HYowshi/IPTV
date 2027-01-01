import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from iptv_updater.curated import (build_feed, health_records, json_bytes, load_health,
    previous_entries, request_key, settings, update_health)
from iptv_updater.network import HealthResult
from iptv_updater.pipeline import _headers, _probeable
from iptv_updater.playlist import parse_playlist
from iptv_updater.selection import Quality


NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)


def entry(name='News HD', url='https://example.invalid/live?token=PRIVATE', extra=''):
    return parse_playlist(f'#EXTM3U\n#EXTINF:-1,{name}\n{extra}{url}\n').entries[0]


class CuratedTests(unittest.TestCase):
    def setUp(self):
        self.config = settings({'enabled': True})

    def records(self, row, state='reachable', age=0, last_good=None):
        when = NOW - timedelta(days=age)
        item = {'state': state, 'reason': 'ok', 'status': 200 if state == 'reachable' else 404 if state == 'unreachable' else None,
                'checked_at_utc': when.isoformat()}
        if last_good is not None:
            item['last_reachable_utc'] = (NOW - timedelta(days=last_good)).isoformat()
        return {request_key(row, _headers): item}

    def feed(self, rows, prior=(), records=None, **kwargs):
        return build_feed(rows, prior, records or {}, supported=_probeable, headers=_headers,
                          now=NOW, config=self.config, **kwargs)

    def test_initial_catalog_includes_only_recent_reachable_transports(self):
        live, unknown, dead = entry(), entry('Other', 'https://example.invalid/other'), entry('Dead', 'https://example.invalid/dead')
        records = {**self.records(live), **self.records(dead, 'unreachable')}
        raw, status = self.feed([live, unknown, dead], records=records)
        self.assertEqual([e.name for e in parse_playlist(raw.decode()).entries], ['News HD'])
        self.assertEqual(status['fresh_channels'], 1)
        self.assertEqual(status['suppressed_transports']['never_confirmed'], 1)

    def test_recent_healthy_prior_channel_survives_inconclusive_head(self):
        row = entry()
        records = self.records(row, 'unknown', last_good=2)
        raw, status = self.feed([row], [row], records)
        self.assertEqual(len(parse_playlist(raw.decode()).entries), 1)
        self.assertEqual(status['stale_channels'], 1)
        self.assertEqual(len(parse_playlist(self.feed([row], records=records)[0].decode()).entries), 0)

    def test_confirmed_unreachable_always_disappears_despite_previous_success(self):
        row = entry()
        raw, status = self.feed([row], [row], self.records(row, 'unreachable', last_good=1))
        self.assertEqual(len(parse_playlist(raw.decode()).entries), 0)
        self.assertEqual(status['suppressed_transports']['confirmed_unreachable'], 1)

    def test_stale_freshness_is_bounded_even_if_next_window_has_not_checked_it(self):
        row = entry()
        raw, status = self.feed([row], [row], self.records(row, age=10))
        self.assertEqual(len(parse_playlist(raw.decode()).entries), 0)
        self.assertEqual(status['drop_guard_retained'], 0)

    def test_drop_guard_caps_uncertain_removals_within_hard_grace_only(self):
        rows = [entry(f'News {i}', f'https://example.invalid/{i}') for i in range(8)]
        records = {}
        for row in rows:
            records.update(self.records(row, 'unknown', last_good=8))
        raw, status = self.feed(rows, rows, records)
        self.assertEqual(len(parse_playlist(raw.decode()).entries), 6)
        self.assertEqual(status['drop_guard_retained'], 6)
        for value in records.values():
            value['last_reachable_utc'] = (NOW - timedelta(days=10)).isoformat()
        self.assertEqual(len(parse_playlist(self.feed(rows, rows, records)[0].decode()).entries), 0)

    def test_unsupported_and_protected_transports_never_enter_feed(self):
        rows = [entry('UDP', 'udp://239.0.0.1:1234'),
                entry('DRM', extra='#EXTDRM:PRIVATE\n'),
                entry('Cookie', extra='#EXTVLCOPT:http-cookie=PRIVATE\n')]
        records = {}
        for row in rows:
            records.update(self.records(row))
        raw, status = self.feed(rows, rows, records)
        self.assertEqual(len(parse_playlist(raw.decode()).entries), 0)
        self.assertEqual(status['suppressed_transports']['protected_or_unsupported'], 3)

    def test_best_healthy_quality_wins_and_equal_quality_respects_priority_order(self):
        sd, hd, equal = entry('News SD', 'https://example.invalid/sd'), entry('News HD', 'https://example.invalid/hd'), entry('News HD', 'https://example.invalid/equal')
        records = {**self.records(sd), **self.records(hd), **self.records(equal)}
        raw, _ = self.feed([sd, hd, equal], records=records)
        self.assertEqual(parse_playlist(raw.decode()).entries[0].url, hd.url)

    def test_fresh_healthy_source_wins_over_stale_higher_quality(self):
        old, new = entry('News FHD'), entry('News HD', 'https://example.invalid/new')
        raw, _ = self.feed([old, new], [old], {**self.records(old, 'unknown', last_good=2), **self.records(new)})
        self.assertEqual(parse_playlist(raw.decode()).entries[0].url, new.url)

    def test_optional_quality_callback_supplies_bounded_publisher_declarations(self):
        old, new = entry('News', 'https://example.invalid/old'), entry('News', 'https://example.invalid/new')
        qualities = {old.url: Quality(720, 25, None, 'h264', '720p', 'manifest_metadata'),
                     new.url: Quality(1080, 25, None, 'h264', '1080p', 'manifest_metadata')}
        raw, _ = self.feed([old, new], records={**self.records(old), **self.records(new)}, quality=lambda row: qualities[row.url])
        self.assertEqual(parse_playlist(raw.decode()).entries[0].url, new.url)

    def test_state_key_covers_required_http_headers(self):
        plain = entry()
        header = entry(extra='#EXTVLCOPT:http-user-agent=PRIVATE\n')
        self.assertNotEqual(request_key(plain, _headers), request_key(header, _headers))
        self.assertEqual(len(parse_playlist(self.feed([header], records=self.records(plain))[0].decode()).entries), 0)

    def test_safe_state_roundtrip_preserves_last_success_but_never_secret_fields(self):
        row = entry(extra='#EXTVLCOPT:http-user-agent=PRIVATE\n')
        records = update_health({}, [(row, HealthResult('reachable', 'ok', 200))], headers=_headers, now=NOW - timedelta(days=1))
        records = update_health(records, [(row, HealthResult('unknown', 'forbidden', 403))], headers=_headers, now=NOW)
        key = request_key(row, _headers)
        records[key]['url'] = row.url
        records[key]['reason'] = 'PRIVATE https://example.invalid'
        records = health_records(records, now=NOW)
        data = json_bytes({'version': 1, 'entries': records})
        self.assertNotIn(b'PRIVATE', data)
        self.assertNotIn(b'example.invalid', data)
        self.assertEqual(records[key]['last_reachable_utc'], (NOW - timedelta(days=1)).isoformat(timespec='seconds'))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'health.json'
            path.write_bytes(data)
            self.assertEqual(load_health(path, now=NOW), records)

    def test_invalid_future_or_false_success_evidence_is_rejected(self):
        row = entry()
        records = self.records(row, age=-1)
        self.assertEqual(health_records(records, now=NOW), {})
        records = self.records(row)
        records[request_key(row, _headers)]['status'] = 403
        self.assertEqual(health_records(records, now=NOW), {})

    def test_public_status_contains_no_names_urls_headers_or_private_keys(self):
        row = entry('PRIVATE channel', extra='#EXTVLCOPT:http-user-agent=PRIVATE\n')
        _, status = self.feed([row], records=self.records(row))
        rendered = json.dumps(status)
        for secret in ('PRIVATE', 'example.invalid', row.url, request_key(row, _headers)):
            self.assertNotIn(secret, rendered)

    def test_invalid_settings_are_rejected_and_missing_previous_is_safe(self):
        for value in ({'enabled': 'yes'}, {'stale_days': 2}, {'max_drop_ratio': float('nan')}, {'hard_stale_days': 31}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                settings(value)
        self.assertEqual(previous_entries(b'<html>error</html>'), ())


if __name__ == '__main__':
    unittest.main()
