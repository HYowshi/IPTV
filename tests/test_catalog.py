import unittest

try:
    from iptv_updater.catalog import parse_source_catalog
except ModuleNotFoundError:
    parse_source_catalog = None


class SourceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(parse_source_catalog, 'Explicit source-header adapter is missing')

    def test_merge_preamble_keeps_both_epg_attributes_and_channel_lines(self):
        text = ('#EXTM3U url-tvg="https://catalog.invalid/one.xml"\n'
                '#EXTM3U x-tvg-url="https://catalog.invalid/two.xml"\n'
                '#EXTM3U-SOURCE:Community\n'
                '#EXTINF:-1 tvg-id="one",VTV1\nhttps://channel.invalid/one\n')
        playlist = parse_source_catalog(text, header_mode='merge_preamble')
        self.assertEqual(len(playlist.entries), 1)
        self.assertIn('url-tvg="https://catalog.invalid/one.xml"', playlist.header)
        self.assertIn('x-tvg-url="https://catalog.invalid/two.xml"', playlist.header)
        self.assertIn('#EXTM3U-SOURCE:Community', playlist.header)
        self.assertEqual(playlist.entries[0].name, 'VTV1')

    def test_strict_mode_still_rejects_repeated_attributed_headers(self):
        with self.assertRaises(ValueError):
            parse_source_catalog('#EXTM3U url-tvg="one"\n#EXTM3U x-tvg-url="two"\n')

    def test_headers_inside_channel_blocks_cannot_be_silently_merged(self):
        with self.assertRaises(ValueError):
            parse_source_catalog('#EXTM3U\n#EXTINF:-1,One\nhttps://channel.invalid/one\n'
                                 '#EXTM3U url-tvg="second"\n', header_mode='merge_preamble')

    def test_conflicting_non_epg_header_attributes_are_rejected(self):
        with self.assertRaises(ValueError):
            parse_source_catalog('#EXTM3U catchup="one"\n#EXTM3U catchup="two"\n',
                                 header_mode='merge_preamble')

    def test_repeated_epg_urls_are_merged_without_dropping_either(self):
        playlist = parse_source_catalog('#EXTM3U url-tvg="one.xml"\n#EXTM3U url-tvg="two.xml"\n',
                                        header_mode='merge_preamble')
        self.assertIn('url-tvg="one.xml,two.xml"', playlist.header)

    def test_unknown_mode_and_missing_first_header_are_rejected(self):
        for text, mode in [('#EXTM3U\n', 'ignore'), ('# comment\n#EXTM3U\n', 'merge_preamble')]:
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                parse_source_catalog(text, header_mode=mode)
