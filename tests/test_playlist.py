"""Observable parsing, safe replacement, and exact identity contracts."""

import importlib
import unittest


try:
    playlist_module = importlib.import_module("iptv_updater.playlist")
except ModuleNotFoundError as error:
    if error.name not in {"iptv_updater", "iptv_updater.playlist"}:
        raise
    playlist_module = None


class PlaylistTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(playlist_module, "Playlist parser is not implemented")
        self.parse = playlist_module.parse_playlist

    def test_roundtrip_preserves_unicode_quoted_commas_and_directives(self):
        source = (
            '\ufeff#EXTM3U url-tvg="https://example.invalid/epg.xml"\n'
            '# Catalog note\n'
            '#EXTINF:-1 tvg-id="cafe.fr" tvg-name="Café, Info" '
            'tvg-logo="https://example.invalid/cafe.png" '
            'group-title="Actualités, FR",Café, Info HD\n'
            '#EXTGRP:French news\n'
            '#EXTVLCOPT:http-user-agent=Example/1.0\n'
            '# A channel note\n'
            'https://example.invalid/live/cafe.m3u8\n'
        )
        parsed = self.parse(source)
        self.assertEqual(len(parsed.entries), 1)
        entry = parsed.entries[0]
        self.assertEqual(entry.name, "Café, Info HD")
        self.assertEqual(entry.tvg_id, "cafe.fr")
        self.assertEqual(entry.group, "Actualités, FR")
        self.assertEqual(entry.logo, "https://example.invalid/cafe.png")
        self.assertEqual(entry.normalized_name, "cafe, info hd")
        self.assertEqual(playlist_module.render_playlist(parsed), source[1:])
        self.assertEqual(self.parse(playlist_module.render_playlist(parsed)), parsed)

    def test_group_directive_is_used_without_group_attribute(self):
        parsed = self.parse(
            "#EXTM3U\n#EXTINF:-1,Channel\n#EXTGRP:Regional\n"
            "https://example.invalid/channel\n"
        )
        self.assertEqual(parsed.entries[0].group, "Regional")

    def test_empty_catalog_is_valid(self):
        parsed = self.parse("#EXTM3U\n")
        self.assertEqual(parsed.entries, ())
        self.assertEqual(playlist_module.render_playlist(parsed), "#EXTM3U\n")

    def test_repair_removes_only_redundant_plain_headers(self):
        source = (
            '\ufeff#EXTM3U url-tvg="https://example.invalid/epg.xml"\r\n'
            '#EXTM3U\r\n#EXTINF:-1,One\r\nhttps://example.invalid/one\r\n'
            '#EXTM3U\r\n#EXTINF:-1,Two\r\nhttps://example.invalid/two'
        )
        expected = (
            '\ufeff#EXTM3U url-tvg="https://example.invalid/epg.xml"\r\n'
            '#EXTINF:-1,One\r\nhttps://example.invalid/one\r\n'
            '#EXTINF:-1,Two\r\nhttps://example.invalid/two'
        )
        repair = getattr(playlist_module, "repair_redundant_headers", None)
        self.assertIsNotNone(repair, "Narrow legacy-header repair is missing")
        self.assertEqual(repair(source), expected)
        self.assertEqual(len(self.parse(repair(source)).entries), 2)

    def test_repair_refuses_later_header_metadata_and_missing_first_header(self):
        repair = getattr(playlist_module, "repair_redundant_headers", None)
        self.assertIsNotNone(repair, "Narrow legacy-header repair is missing")
        for source in (
            '#EXTM3U\n#EXTM3U url-tvg="https://example.invalid/other.xml"\n',
            '#EXTM3U\n#EXTM3U \n',
            '#EXTINF:-1,One\nhttps://example.invalid/one\n#EXTM3U\n',
        ):
            with self.subTest(case=source.count("#EXTM3U")), self.assertRaises(ValueError):
                repair(source)

    def test_header_is_required(self):
        with self.assertRaises(ValueError):
            self.parse("#EXTINF:-1,Channel\nhttps://example.invalid/live\n")

    def test_hls_manifests_are_rejected(self):
        for directive in (
            "#EXT-X-TARGETDURATION:6",
            "#EXT-X-STREAM-INF:BANDWIDTH=1000",
            "#ext-x-key:METHOD=NONE",
        ):
            with self.subTest(directive=directive), self.assertRaises(ValueError):
                self.parse("#EXTM3U\n" + directive + "\nsegment.ts\n")

    def test_orphan_missing_and_multiple_urls_are_rejected(self):
        cases = (
            "#EXTM3U\nhttps://example.invalid/orphan\n",
            "#EXTM3U\n#EXTINF:-1,Missing\n",
            "#EXTM3U\n#EXTINF:-1,Missing\n#EXTINF:-1,Next\nhttps://example.invalid/next\n",
            "#EXTM3U\n#EXTINF:-1,Two\nhttps://example.invalid/one\nhttps://example.invalid/two\n",
            "#EXTM3U\n#EXTM3U\n",
            "#EXTM3U\n#EXTINF:-1 tvg-id=\"broken,Name\nhttps://example.invalid/live\n",
            "#EXTM3U\n#EXTINF:-1 tvg-id=\"id\"\nhttps://example.invalid/live\n",
        )
        for source in cases:
            with self.subTest(case=cases.index(source)), self.assertRaises(ValueError):
                self.parse(source)

    def test_relative_url_resolves_against_download_location(self):
        parsed = self.parse(
            "#EXTM3U\n#EXTINF:-1,Relative\n../live/one.m3u8?quality=hd\n",
            base_url="https://example.invalid/catalogs/daily/channels.m3u",
        )
        self.assertEqual(
            parsed.entries[0].url,
            "https://example.invalid/catalogs/live/one.m3u8?quality=hd",
        )
        self.assertIn(
            "https://example.invalid/catalogs/live/one.m3u8?quality=hd\n",
            playlist_module.render_playlist(parsed),
        )

    def test_unresolved_relative_url_is_rejected(self):
        with self.assertRaises(ValueError):
            self.parse("#EXTM3U\n#EXTINF:-1,Relative\nlive/one.m3u8\n")

    def test_transport_replacement_keeps_display_and_copies_all_candidate_headers(self):
        original = self.parse(
            '#EXTM3U\n#EXTINF:-1 tvg-id="one" tvg-logo="old-logo.png" '
            'group-title="Favorites",My One\n'
            '#EXTGRP:My group\n#EXTIMG:old-poster.png\n'
            '#EXTVLCOPT:http-user-agent=Obsolete\n'
            '#EXTHTTP:{"Referer":"https://old.invalid/"}\n'
            '#EXTHEADERS:Obsolete=header\n'
            'https://old.invalid/live\n'
        ).entries[0]
        candidate = self.parse(
            '#EXTM3U\n#EXTINF:-1 tvg-id="one" tvg-logo="new-logo.png",Provider One\n'
            '#EXTGRP:Provider group\n#EXTIMG:new-poster.png\n'
            '#EXTVLCOPT:http-user-agent=Current Agent\n'
            '#EXTVLCOPT:http-referrer=https://new.invalid/\n'
            '#EXTHTTP:{"Origin":"https://new.invalid"}\n'
            '#EXTHEADERS:X-Request=one\n'
            'https://new.invalid/live|X-Token=synthetic\n'
        ).entries[0]
        updated = original.with_transport(candidate)
        self.assertEqual(updated.name, "My One")
        self.assertEqual(updated.group, "Favorites")
        self.assertEqual(updated.logo, "old-logo.png")
        self.assertEqual(updated.url, "https://new.invalid/live|X-Token=synthetic")
        self.assertIn("#EXTGRP:My group", updated.lines)
        self.assertIn("#EXTIMG:old-poster.png", updated.lines)
        self.assertIn("#EXTVLCOPT:http-user-agent=Current Agent", updated.lines)
        self.assertIn("#EXTVLCOPT:http-referrer=https://new.invalid/", updated.lines)
        self.assertIn('#EXTHTTP:{"Origin":"https://new.invalid"}', updated.lines)
        self.assertIn("#EXTHEADERS:X-Request=one", updated.lines)
        self.assertFalse(any("Obsolete" in line for line in updated.lines))
        self.assertFalse(any("Provider" in line for line in updated.lines))
        self.assertEqual(original.url, "https://old.invalid/live")

    def test_candidate_without_headers_removes_obsolete_transport(self):
        original = self.parse(
            "#EXTM3U\n#EXTINF:-1,One\n#EXTVLCOPT:http-user-agent=Old\n"
            "https://old.invalid/live\n"
        ).entries[0]
        candidate = self.parse(
            "#EXTM3U\n#EXTINF:-1,One\nhttps://new.invalid/live\n"
        ).entries[0]
        self.assertEqual(
            original.with_transport(candidate).lines,
            ("#EXTINF:-1,One", "https://new.invalid/live"),
        )

    def test_protected_directives_stay_opaque_and_cannot_be_replaced(self):
        ordinary = self.parse(
            "#EXTM3U\n#EXTINF:-1,One\nhttps://example.invalid/one\n"
        ).entries[0]
        for directive in (
            "#KODIPROP:opaque synthetic payload",
            "#EXTDRM:opaque synthetic payload",
            "#EXTLICENSE:opaque synthetic payload",
        ):
            with self.subTest(directive=directive):
                text = "#EXTM3U\n#EXTINF:-1,One\n" + directive + "\nhttps://example.invalid/one\n"
                parsed = self.parse(text)
                protected = parsed.entries[0]
                self.assertTrue(protected.protected)
                self.assertEqual(playlist_module.render_playlist(parsed), text)
                with self.assertRaises(ValueError):
                    protected.with_transport(ordinary)
                with self.assertRaises(ValueError):
                    ordinary.with_transport(protected)

    def test_protection_detection_never_uses_names_urls_or_payloads(self):
        entry = self.parse(
            '#EXTM3U\n#EXTINF:-1 tvg-id="drm-license",DRM License News\n'
            '#EXTHTTP:{"X-Token":"drm-license-widevine"}\n'
            'https://example.invalid/license/drm?token=synthetic\n'
        ).entries[0]
        self.assertFalse(entry.protected)

    def test_identity_normalizes_case_spacing_and_accents(self):
        left, right = self.parse(
            '#EXTM3U\n#EXTINF:-1 tvg-id="CAFE.FR",  Café   Info HD  \nhttps://example.invalid/one\n'
            '#EXTINF:-1 tvg-id="cafe.fr",cafe info hd\nhttps://example.invalid/two\n'
        ).entries
        self.assertEqual(playlist_module.identity_key(left), playlist_module.identity_key(right))
        self.assertTrue(playlist_module.compatible_entries(left, right))

    def test_number_region_and_quality_variants_never_share_identity(self):
        for left_name, right_name in (
            ("Sky 1", "Sky 2"),
            ("Sky1", "Sky2"),
            ("News US", "News UK"),
            ("News East", "News West"),
            ("News HD", "News FHD"),
            ("News", "News HD"),
            ("Sky ①", "Sky 1"),
            ("Sky+1", "Sky1"),
        ):
            with self.subTest(left=left_name, right=right_name):
                left, right = self.parse(
                    '#EXTM3U\n#EXTINF:-1 tvg-id="shared",' + left_name + '\nhttps://example.invalid/one\n'
                    '#EXTINF:-1 tvg-id="shared",' + right_name + '\nhttps://example.invalid/two\n'
                ).entries
                self.assertNotEqual(playlist_module.identity_key(left), playlist_module.identity_key(right))
                self.assertFalse(playlist_module.compatible_entries(left, right))

    def test_distinct_explicit_ids_do_not_match_even_when_names_match(self):
        left, right = self.parse(
            '#EXTM3U\n#EXTINF:-1 tvg-id="one.us",News\nhttps://example.invalid/one\n'
            '#EXTINF:-1 tvg-id="one.uk",News\nhttps://example.invalid/two\n'
        ).entries
        self.assertFalse(playlist_module.compatible_entries(left, right))

    def test_missing_id_can_match_an_exact_nonempty_name(self):
        left, right = self.parse(
            '#EXTM3U\n#EXTINF:-1 tvg-id="one",News HD\nhttps://example.invalid/one\n'
            '#EXTINF:-1,news hd\nhttps://example.invalid/two\n'
        ).entries
        self.assertTrue(playlist_module.compatible_entries(left, right))


if __name__ == "__main__":
    unittest.main()
