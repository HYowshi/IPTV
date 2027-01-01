"""Conservative matching and decisions using declared catalog metadata only."""

import importlib
import unittest

from iptv_updater.playlist import Entry
from iptv_updater.network import HealthResult


try:
    selection = importlib.import_module('iptv_updater.selection')
except ModuleNotFoundError as error:
    if error.name != 'iptv_updater.selection':
        raise
    selection = None


def entry(name, identifier='', metadata='', url='https://example.invalid/live', directives=()):
    attributes = f' tvg-id="{identifier}"' if identifier else ''
    return Entry((f'#EXTINF:-1{attributes} {metadata},{name}', *directives, url))


class ChannelMatchingTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(selection, 'Conservative channel selection is not implemented')

    def test_quality_variants_case_accents_and_spacing_have_same_key(self):
        for name in ('Đài VTV 1 HD', 'dai vtv1 FHD', 'DAI VTV1 (1080p)', 'dai vtv1 [4K]'):
            with self.subTest(name=name):
                self.assertEqual(selection.channel_key(entry(name)), 'daivtv1')

    def test_quality_tokens_inside_a_channel_word_are_preserved(self):
        self.assertEqual(selection.channel_key(entry('Shadow News')), 'shadownews')
        self.assertEqual(selection.channel_key(entry('UHDome')), 'uhdome')

    def test_quality_suffixes_in_ids_can_agree(self):
        self.assertTrue(selection.same_channel(entry('VTV 1 HD', 'VTV1'), entry('VTV1', 'vtv1hd')))
        self.assertTrue(selection.same_channel(entry('HTVC+ HD', 'htvcplus'), entry('HTVC+ FHD', 'htvcplushd')))
        self.assertTrue(selection.same_channel(entry('VTV5 Tây Nguyên HD', 'vtv5tn'), entry('VTV5TayNguyen', 'vtv5hdtn')))

    def test_missing_id_falls_back_to_exact_nonempty_canonical_name(self):
        self.assertTrue(selection.same_channel(entry('VTV 1 HD'), entry('VTV1', 'vtv1hd')))
        self.assertFalse(selection.same_channel(entry(''), entry('')))
        self.assertFalse(selection.same_channel(entry('HD'), entry('FHD')))

    def test_stable_id_conflicts_are_rejected(self):
        for first, second in (('one.us', 'one.uk'), ('news-east', 'news-west'), ('one', 'other')):
            with self.subTest(first=first, second=second):
                self.assertFalse(selection.same_channel(entry('News HD', first), entry('News FHD', second)))

    def test_shared_id_does_not_override_different_channel_names(self):
        for first, second in (
            ('VTV1', 'VTV2'), ('Quảng Ngãi 1', 'Quảng Ngãi 2'),
            ('News East', 'News West'), ('News VN', 'News US'),
            ('News English', 'News Vietnamese'), ('HTVC', 'HTVC+'),
            ('Sky+1', 'Sky1'), ('Sky-1', 'Sky1'), ('Sky+1', 'Sky+2'),
            ('VTV6', 'Vietnam Today'), ('Hanoi TV1', 'Hanoi1'), ('Sky ①', 'Sky1'),
        ):
            with self.subTest(first=first, second=second):
                self.assertFalse(selection.same_channel(entry(first, 'shared'), entry(second, 'shared')))

    def test_regions_punctuation_and_timeshift_are_preserved_in_key(self):
        self.assertEqual(selection.channel_key(entry('HTVC+ HD')), 'htvc+')
        self.assertEqual(selection.channel_key(entry('Sky +1 HD')), 'sky+1')
        self.assertEqual(selection.channel_key(entry('VTV5 Tây Nguyên FHD')), 'vtv5taynguyen')

    def test_resolution_with_frame_rate_is_a_quality_label(self):
        self.assertEqual(selection.channel_key(entry('VTV1 (1080p50)')), 'vtv1')


class DeclaredQualityTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(selection, 'Conservative channel selection is not implemented')
        self.assertIsNotNone(getattr(selection, 'declared_quality', None), 'Declared quality parsing is missing')

    def test_resolution_frame_rate_bitrate_and_codec_are_catalog_declarations(self):
        quality = selection.declared_quality(entry(
            'News HD', metadata='resolution="1920x1080" fps="50" bitrate="6 Mbps" codec="avc1.640028"',
        ))
        self.assertEqual((quality.height, quality.fps, quality.bitrate, quality.codec), (1080, 50.0, 6000000, 'h264'))
        self.assertEqual((quality.label, quality.evidence), ('1080p', 'catalog_metadata'))

    def test_explicit_attribute_names_and_bitrate_units(self):
        for metadata, height, fps, bitrate, codec in (
            ('video-height="720" frame-rate="30000/1001" bandwidth="4000000" video-codec="H.265"', 720, 30000 / 1001, 4000000, 'hevc'),
            ('tvg-resolution="3840x2160" framerate="59.94" bitrate="12000 kbps" codecs="hvc1.1.6.L153"', 2160, 59.94, 12000000, 'hevc'),
            ('quality="FHD" tvg-fps="25" bitrate-kbps="5500" codec="AV1"', 1080, 25.0, 5500000, 'av1'),
        ):
            with self.subTest(metadata=metadata):
                quality = selection.declared_quality(entry('News', metadata=metadata))
                self.assertEqual((quality.height, quality.bitrate, quality.codec), (height, bitrate, codec))
                self.assertAlmostEqual(quality.fps, fps)

    def test_name_labels_are_reported_as_unverified_name_evidence(self):
        for name, height, label in (
            ('News SD', 480, 'SD'), ('News HD', 720, 'HD'), ('News FHD', 1080, 'FHD'),
            ('News UHD', 2160, 'UHD'), ('News 4K', 2160, '4K'), ('News 8K', 4320, '8K'),
            ('News (720p)', 720, '720p'), ('News 1080p50', 1080, '1080p'),
        ):
            with self.subTest(name=name):
                quality = selection.declared_quality(entry(name))
                self.assertEqual((quality.height, quality.label, quality.evidence), (height, label, 'name_label'))
        self.assertEqual(selection.declared_quality(entry('News 1080p50')).fps, 50.0)

    def test_url_ids_other_directives_and_group_numbers_do_not_describe_quality(self):
        quality = selection.declared_quality(entry(
            'News 24', 'channel1080phd', metadata='group-title="4K" tvg-logo="https://example.invalid/2160p.png"',
            url='https://example.invalid/1080p/50fps/8000000?codec=hevc',
            directives=('#EXTVLCOPT:resolution=3840x2160', '# A 4K comment'),
        ))
        self.assertEqual((quality.height, quality.fps, quality.bitrate, quality.codec), (None, None, None, None))
        self.assertEqual((quality.label, quality.evidence), ('unknown', 'unknown'))

    def test_invalid_or_absurd_numbers_remain_unknown(self):
        for metadata in (
            'resolution="999999x1" fps="999" bitrate="9000000000000"',
            'height="-1080" fps="nan" bitrate="-10 Mbps"',
            'height="0" fps="1/0" bitrate="8 elephants"',
            'height="1080oops" fps="50oops" bitrate="1" codec="unknown-format"',
        ):
            with self.subTest(metadata=metadata):
                quality = selection.declared_quality(entry('News', metadata=metadata))
                self.assertEqual((quality.height, quality.fps, quality.bitrate, quality.codec), (None, None, None, None))

    def test_conflicting_metadata_heights_do_not_establish_comparable_resolution(self):
        quality = selection.declared_quality(entry('News HD', metadata='height="1080" resolution="1280x720"'))
        self.assertIsNone(quality.height)

    def test_higher_height_and_then_known_frame_rate_can_improve_quality(self):
        self.assertTrue(selection.quality_better(entry('News FHD'), entry('News HD')))
        self.assertFalse(selection.quality_better(entry('News SD'), entry('News HD')))
        self.assertTrue(selection.quality_better(entry('News 1080p50'), entry('News 1080p25')))
        self.assertFalse(selection.quality_better(entry('News 1080p50'), entry('News FHD')))

    def test_higher_bitrate_requires_equal_known_height_frame_rate_and_codec(self):
        current = entry('News FHD', metadata='fps="25" bitrate="4 Mbps" codec="h264"')
        better = entry('News FHD', metadata='fps="25" bitrate="6 Mbps" codec="avc1"')
        self.assertTrue(selection.quality_better(better, current))
        self.assertTrue(selection.quality_better(selection.declared_quality(better), selection.declared_quality(current)))
        for candidate in (
            entry('News FHD', metadata='fps="25" bitrate="6 Mbps" codec="hevc"'),
            entry('News FHD', metadata='bitrate="6 Mbps" codec="h264"'),
            entry('News FHD', metadata='fps="25" bitrate="6 Mbps"'),
            entry('News', metadata='fps="25" bitrate="6 Mbps" codec="h264"'),
        ):
            with self.subTest(candidate=candidate.name):
                self.assertFalse(selection.quality_better(candidate, current))

    def test_unknown_quality_never_proves_an_upgrade(self):
        unknown = entry('News', url='https://example.invalid/4K/8000000')
        self.assertFalse(selection.quality_better(unknown, unknown))
        self.assertFalse(selection.quality_better(entry('News 4K'), unknown))
        self.assertFalse(selection.quality_better(unknown, entry('News HD')))


class CandidateChoiceTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(selection, 'Conservative channel selection is not implemented')
        self.assertIsNotNone(getattr(selection, 'choose_candidate', None), 'Candidate choice is missing')
        self.old = entry('News HD', url='https://old.invalid/live')
        self.new = entry('News FHD', url='https://new.invalid/live')

    def choose(self, current, candidates, states):
        return selection.choose_candidate(current, candidates, lambda row: HealthResult(states[row], 'fixture'))

    def test_definitely_unreachable_current_is_replaced_with_reachable_match(self):
        choice = self.choose(self.old, [self.new], {self.old: 'unreachable', self.new: 'reachable'})
        self.assertIs(choice.entry, self.new)
        self.assertEqual(choice.reason, 'replace_unreachable')

    def test_unreachable_candidate_cannot_replace_reachable_current(self):
        choice = self.choose(self.old, [self.new], {self.old: 'reachable', self.new: 'unreachable'})
        self.assertIs(choice.entry, self.old)

    def test_reachable_current_only_upgrades_for_strictly_better_declared_quality(self):
        choice = self.choose(self.old, [self.new], {self.old: 'reachable', self.new: 'reachable'})
        self.assertIs(choice.entry, self.new)
        self.assertEqual(choice.reason, 'upgrade_declared_quality')

    def test_quality_ties_keep_current_and_candidate_ties_use_input_priority(self):
        equivalent = entry('News HD', url='https://same.invalid/live')
        tie = self.choose(self.old, [equivalent], {self.old: 'reachable', equivalent: 'reachable'})
        self.assertIs(tie.entry, self.old)
        second = entry('News FHD', url='https://second.invalid/live')
        upgrade = self.choose(self.old, [self.new, second], {self.old: 'reachable', self.new: 'reachable', second: 'reachable'})
        self.assertIs(upgrade.entry, self.new)

    def test_unknown_current_health_never_gets_replaced(self):
        choice = self.choose(self.old, [self.new], {self.old: 'unknown'})
        self.assertIs(choice.entry, self.old)
        self.assertEqual(choice.reason, 'current_unknown')

    def test_unknown_candidate_health_cannot_replace_definitely_dead_current(self):
        choice = self.choose(self.old, [self.new], {self.old: 'unreachable', self.new: 'unknown'})
        self.assertIs(choice.entry, self.old)
        self.assertEqual(choice.reason, 'no_reachable_candidate')

    def test_reachable_current_with_unknown_quality_is_preserved(self):
        old = entry('News', url='https://old.invalid/live')
        choice = self.choose(old, [self.new], {old: 'reachable', self.new: 'reachable'})
        self.assertIs(choice.entry, old)

    def test_higher_known_resolution_ranks_reachable_dead_link_replacements(self):
        unknown = entry('News', url='https://unknown.invalid/live')
        uhd = entry('News 4K', url='https://uhd.invalid/live')
        choice = self.choose(self.old, [unknown, self.new, uhd], {
            self.old: 'unreachable', unknown: 'reachable', self.new: 'reachable', uhd: 'reachable',
        })
        self.assertIs(choice.entry, uhd)

    def test_wrong_channel_is_never_probed_or_selected(self):
        unrelated = entry('News East 4K', url='https://wrong.invalid/live')
        choice = self.choose(self.old, [unrelated, self.new], {self.old: 'unreachable', self.new: 'reachable'})
        self.assertIs(choice.entry, self.new)

    def test_protected_current_remains_opaque_without_a_health_probe(self):
        protected = entry('News HD', directives=('#KODIPROP:opaque resolution=3840x2160',))
        choice = self.choose(protected, [self.new], {})
        self.assertIs(choice.entry, protected)
        self.assertEqual(choice.reason, 'protected_current')
        self.assertEqual(protected.lines[-2], '#KODIPROP:opaque resolution=3840x2160')

    def test_protected_candidate_is_not_probed_or_selected(self):
        protected = entry('News 4K', directives=('#EXTDRM:opaque payload',))
        choice = self.choose(self.old, [protected], {self.old: 'unreachable'})
        self.assertIs(choice.entry, self.old)

    def test_injected_manifest_declarations_can_prove_an_upgrade_without_name_labels(self):
        old = entry('News', url='https://old.invalid/live')
        new = entry('News', url='https://new.invalid/live')
        qualities = {
            old: selection.Quality(720, 25.0, None, None, '720p', 'manifest_metadata'),
            new: selection.Quality(1080, 25.0, None, None, '1080p', 'manifest_metadata'),
        }
        choice = selection.choose_candidate(
            old, [new], lambda row: HealthResult('reachable', 'fixture'), quality_callback=qualities.__getitem__,
        )
        self.assertIs(choice.entry, new)
        self.assertEqual(choice.reason, 'upgrade_declared_quality')

    def test_injected_declarations_also_rank_dead_link_replacements(self):
        first = entry('News', url='https://first.invalid/live')
        second = entry('News', url='https://second.invalid/live')
        qualities = {
            first: selection.Quality(720, None, None, None, '720p', 'manifest_metadata'),
            second: selection.Quality(1080, None, None, None, '1080p', 'manifest_metadata'),
        }
        choice = selection.choose_candidate(
            self.old, [first, second],
            lambda row: HealthResult('unreachable' if row == self.old else 'reachable', 'fixture'),
            quality_callback=qualities.__getitem__,
        )
        self.assertIs(choice.entry, second)


if __name__ == '__main__':
    unittest.main()
