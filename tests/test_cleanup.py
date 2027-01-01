import unittest

from iptv_updater.playlist import parse_playlist
try:
    from iptv_updater.cleanup import deduplicate_transports, coverage_preserved
except ModuleNotFoundError:
    deduplicate_transports = coverage_preserved = None


def entries(*rows):
    return parse_playlist('#EXTM3U\n' + ''.join(
        f'#EXTINF:-1 tvg-id="{identity}",{name}\n{options}{url}\n'
        for identity, name, url, options in rows)).entries


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(deduplicate_transports, 'Safe duplicate cleanup is missing')

    def test_same_channel_and_transport_is_removed_without_losing_coverage(self):
        original = entries(('one', 'VTV1 HD', 'https://channel.invalid/one', ''),
                           ('one', 'VTV 1', 'https://channel.invalid/one', ''))
        kept, removed = deduplicate_transports(original)
        self.assertEqual(len(kept), 1)
        self.assertEqual(removed, 1)
        self.assertTrue(coverage_preserved(original, kept))

    def test_distinct_channels_or_headers_are_never_collapsed(self):
        original = entries(('one', 'VTV1', 'https://channel.invalid/same', ''),
                           ('two', 'VTV2', 'https://channel.invalid/same', ''),
                           ('one', 'VTV1', 'https://channel.invalid/same', '#EXTVLCOPT:http-user-agent=Other\n'))
        kept, removed = deduplicate_transports(original)
        self.assertEqual(kept, original)
        self.assertEqual(removed, 0)
        self.assertFalse(coverage_preserved(original, (original[0],)))

    def test_conflicting_ids_are_not_deduplicated(self):
        original = entries(('news.us', 'News', 'https://channel.invalid/same', ''),
                           ('news.gb', 'News', 'https://channel.invalid/same', ''))
        self.assertEqual(deduplicate_transports(original), (original, 0))

    def test_protected_duplicate_blocks_and_their_counts_stay_opaque(self):
        original = entries(('one', 'Protected', 'https://channel.invalid/same', '#EXTDRM:OPAQUE\n'),
                           ('one', 'Protected', 'https://channel.invalid/same', '#EXTDRM:OPAQUE\n'))
        self.assertEqual(deduplicate_transports(original), (original, 0))
        self.assertFalse(coverage_preserved(original, (original[0],)))
