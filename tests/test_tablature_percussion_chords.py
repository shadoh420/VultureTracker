"""Score chord tools, chord generation, lyrics, and percussion tests."""
import copy
from fractions import Fraction
import json
import unittest

import yaml

from vulturetracker import tablature as tab
from vulturetracker.model import Cell, Pattern, Module, NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell
from tests import test_tablature_structure as _structure
from tests import test_tablature_techniques as _techniques
from tests.test_tablature import beat, fixture, note, plan_fixture


class TestChordTools(unittest.TestCase):
    # Expected vectors are from the installed pinned TG original methods,
    # including its ordering/rounding quirks. No Java or scratch files in CI.
    def recognize(self, tuning, frets, **options):
        from vulturetracker.chord_tools import recognize_chord
        track = dict(tuning=tuning, capo=7, max_fret=36)
        chord = dict(name='Keep my authored name', first_fret=0, frets=frets)
        before = copy.deepcopy((track, chord))
        result = recognize_chord(track, chord, **options)
        self.assertEqual((track, chord), before)
        return [(p['name'], p['completeness'], p['unusualness'], p['score_percent'],
                 p['source_parameters']) for p in result]

    def test_all_source_qualities_and_spellings(self):
        from vulturetracker.chord_tools import QUALITIES, chord_spec
        bases = [(0, 4, 7), (0, 4, 7, 10), (0, 4, 7, 11), (0, 4, 7, 9),
                 (0, 3, 7), (0, 3, 7, 10), (0, 3, 7, 11), (0, 3, 7, 9),
                 (0, 2, 7), (0, 5, 7), (0, 2, 7, 10), (0, 5, 7, 10),
                 (0, 3, 6), (0, 3, 6, 9), (0, 4, 8), (0, 7)]
        self.assertEqual(QUALITIES, ('M', '7', 'maj7', '6', 'm', 'm7', 'm/maj7', 'm6',
                                    'sus2', 'sus4', '7sus2', '7sus4', 'dim', 'dim7', 'aug', '5'))
        for i, (quality, base) in enumerate(zip(QUALITIES, bases)):
            for sharp, name in ((True, 'C#'), (False, 'Db')):
                with self.subTest(quality=quality, sharp=sharp):
                    spec = dict(root=1, quality=quality, sharp=sharp)
                    result = chord_spec(spec)
                    self.assertEqual(spec, dict(root=1, quality=quality, sharp=sharp))
                    self.assertEqual(result['base'], list(base))
                    self.assertEqual(result['extensions'], [])
                    self.assertEqual(result['name'], name + (quality if i else ''))
                    self.assertEqual(result['pitch_classes'], sorted((n + 1) % 12 for n in base))
                    self.assertEqual(result['source_parameters'], [1, i, 0, 0, 1, 0, 0, 0, 0])
                    self.assertEqual(chord_spec(result['spec']), result)

    def test_extensions_add_alterations_and_source_seventh_overlap(self):
        from vulturetracker.chord_tools import chord_spec
        vectors = [
            (dict(quality='maj7', extension=9), 'Cmaj7/9', [0, 4, 7, 11], [10, 2]),
            (dict(quality='7', extension=11), 'C7/11', [0, 4, 7], [10, 5, 2]),
            (dict(quality='6', extension=13), 'C6/13', [0, 4, 7], [10, 9, 2, 5]),
            (dict(quality='sus2', extension=9, add=True), 'Csus2add9', [0, 7], [2]),
            (dict(extension=13, extension_shift=-1, fifth_shift=1,
                  ninth_shift=-1, eleventh_shift=1, bass=1, sharp=False),
             'C13-/5+/9-/11+ \\Db', [0, 4], [10, 8, 1, 6]),
            (dict(extension=13, extension_shift=1), 'C13+', [0, 4, 7], [10, 10, 2, 5]),
            (dict(quality='5', fifth_shift=-1), 'C5/5-', [0, 6], []),
        ]
        for fields, name, base, extensions in vectors:
            with self.subTest(fields=fields):
                result = chord_spec(dict(root=0, **fields))
                self.assertEqual((result['name'], result['base'], result['extensions']),
                                 (name, base, extensions))
        self.assertEqual(chord_spec(dict(root=0, bass=1))['pitch_classes'], [0, 1, 4, 7])

    def test_theory_refuses_malformed_and_disabled_source_controls(self):
        from vulturetracker.chord_tools import chord_spec
        bad = [dict(root=True), dict(root=-1), dict(root=12), dict(bass=False),
               dict(quality='major'), dict(quality=[]), dict(extension=True),
               dict(extension=7), dict(extension_shift=2), dict(fifth_shift=False),
               dict(add=1), dict(sharp=0), dict(extra=1), dict(extension_shift=1),
               dict(add=True), dict(ninth_shift=1), dict(eleventh_shift=-1),
               dict(quality='dim', fifth_shift=1), dict(quality='dim7', extension=9),
               dict(quality='aug', extension=9), dict(quality='5', extension=9),
               dict(extension=9, ninth_shift=1), dict(extension=11, eleventh_shift=1),
               dict(extension=13, add=True, ninth_shift=1),
               dict(extension=13, add=True, eleventh_shift=-1)]
        for fields in bad:
            value = dict(root=0, **{k: v for k, v in fields.items() if k != 'root'})
            if 'root' in fields:
                value['root'] = fields['root']
            before = copy.deepcopy(value)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                chord_spec(value)
            self.assertEqual(value, before)
        for value in (None, [], {}, 'C'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                chord_spec(value)

    def test_recognition_complete_and_incomplete_proposal_order(self):
        tuning, frets = [64, 59, 55, 50, 45, 40], [0, 1, 0, 2, 3, -1]
        complete = [('C', 0, 0, 100, [0, 0, 0, 0, 0, 0, 0, 0, 0]),
                    ('Em/5+ \\C', 0, -55, 100, [4, 4, 0, 0, 0, 0, 1, 0, 0])]
        self.assertEqual(self.recognize(tuning, frets, incomplete=0), complete)
        self.assertEqual(self.recognize(tuning, frets), [
            complete[0],
            ('C7', -50, -2, 65, [0, 1, 0, 0, 0, 0, 0, 0, 0]),
            ('Cmaj7', -50, -4, 65, [0, 2, 0, 0, 0, 0, 0, 0, 0]),
            ('C6', -50, -6, 65, [0, 3, 0, 0, 0, 0, 0, 0, 0]),
            ('Gsus4add13 \\C', -20, -48, 86, [7, 9, 3, 0, 0, 1, 0, 0, 0]),
            complete[1]])
        # Source cut==0 leaves the first incomplete proposal instead of hiding it.
        self.assertEqual(self.recognize([64], [0], incomplete=0),
                         [('E5', -20, -30, 86, [4, 15, 0, 0, 4, 0, 0, 0, 0])])
        self.assertEqual(self.recognize(tuning, [-1] * 6), [])

    def test_recognition_reentrant_bass_tied_grades_and_integer_rounding(self):
        self.assertEqual(self.recognize([61, 55, 42, 78, 59, 37, 60],
                                       [10, 7, 7, 10, -1, 7, 10]), [
            ('C#m6/9- \\A#', 0, -59, 100, [1, 7, 1, 2, 10, 0, 0, 0, 0]),
            ('A#m11-/5-/9-', 0, -75, 100, [10, 4, 2, 2, 10, 0, 2, 2, 0]),
            ('C#m13/9- \\A#', -10, -75, 93, [1, 4, 3, 0, 10, 0, 0, 2, 0]),
            ('E13/11+ \\A#', -10, -75, 93, [4, 0, 3, 0, 10, 0, 0, 0, 1]),
            ('E6/11+ \\A#', -10, -81, 93, [4, 3, 2, 1, 10, 0, 0, 0, 0]),
            ('A#m7/11-/5-/9-', -25, -85, 83, [10, 5, 2, 2, 10, 0, 2, 2, 0])])
        self.assertEqual(self.recognize([49, 50, 53, 56, 58], [0] * 5, sharp=False), [
            ('Bb9+', 0, -25, 100, [10, 0, 1, 1, 10, 0, 0, 0, 0]),
            ('Bb7add9+', 0, -27, 100, [10, 1, 1, 1, 10, 1, 0, 0, 0]),
            ('Bbm7add11-', 0, -35, 100, [10, 5, 2, 2, 10, 1, 0, 0, 0]),
            ('Db6add9- \\Bb', 0, -51, 100, [1, 3, 1, 2, 10, 1, 0, 0, 0]),
            ('Bbm11-', -10, -55, 93, [10, 4, 2, 2, 10, 0, 0, 0, 0]),
            ('Db13/9- \\Bb', -35, -75, 76, [1, 0, 3, 0, 10, 0, 0, 2, 0]),
            ('Fm6add11/5+ \\Bb', 0, -79, 100, [5, 7, 2, 0, 10, 1, 1, 0, 0])])

    def test_recognition_native_validation_and_result_isolation(self):
        from vulturetracker.chord_tools import recognize_chord
        track = dict(tuning=[64, 59, 55, 50, 45, 40])
        chord = dict(name='', first_fret=0, frets=[0, 1, 0, 2, 3, -1])
        result = recognize_chord(track, chord)
        before = copy.deepcopy(result)
        result[0]['source_parameters'][0] = 9
        result[0]['spec']['root'] = 9
        self.assertEqual(recognize_chord(track, chord), before)
        for fields in (dict(tuning=[]), dict(tuning=[True]), dict(tuning=[120]),
                       dict(tuning=[0] * 26), dict(max_fret=True), dict(capo=25)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                recognize_chord(dict(track, **fields), chord)
        for fields in (dict(name=0), dict(first_fret=False), dict(frets=[0]),
                       dict(frets=[0, 1, 0, 2, 7, -1]), dict(extra=True)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                recognize_chord(track, dict(chord, **fields))
        for options in (dict(sharp=1), dict(incomplete=True), dict(incomplete=-1), dict(incomplete=101)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                recognize_chord(track, chord, **options)
        with self.assertRaises(ValueError):
            recognize_chord(track, None)


class TestChordGeneration(unittest.TestCase):
    def generate(self, tuning=None, spec=None, **settings):
        from vulturetracker.chord_tools import generate_chords
        track = dict(tuning=tuning or [64, 59, 55, 50, 45, 40], max_fret=36)
        spec = dict(root=0) if spec is None else spec
        before = copy.deepcopy((track, spec, settings))
        try:
            result = generate_chords(track, spec, **settings)
        finally:
            self.assertEqual((track, spec, settings), before)
        for chord in result['chords']:
            tab._validate_chord(chord, track)
            self.assertEqual(chord['first_fret'], 0)
        return result

    def test_default_complete_order_and_source_suppression(self):
        result = self.generate()
        # Entire original-Java retained list, not just its highest-scoring item.
        self.assertEqual([c['frets'] for c in result['chords']], [
            [8, 8, 9, 10, 10, 8], [0, 1, 0, 2, 3, -1], [3, 1, 0, 2, 3, -1],
            [-1, 5, 5, 5, 7, 8], [3, 5, 5, 5, 3, -1], [12, 13, 12, 14, 15, -1],
            [-1, 8, 5, 5, 7, 8], [12, 13, 12, 10, -1, -1], [-1, 5, 9, 5, 7, 8],
            [12, 8, 9, 10, -1, -1], [12, 8, 12, 10, -1, -1], [8, 8, 9, 10, 7, 8],
            [15, 13, 12, 14, 15, -1], [8, 8, 9, 5, 7, 8], [3, 5, 5, 2, 3, -1],
            [3, 1, 5, 2, 3, -1], [8, 8, 12, 10, 10, 8], [12, 13, 9, 10, -1, -1],
            [-1, 13, 12, 14, 10, -1], [-1, -1, 5, 5, 7, 3], [-1, 1, 5, 5, 3, -1],
            [8, 8, 9, 10, 10, 12], [8, 8, 12, 10, 10, 12]])
        self.assertTrue(all(c['name'] == 'C' for c in result['chords']))
        self.assertEqual(result['settings'], dict(profile='normal', min_fret=0, max_fret=15,
                                                  open_strings=False, count=30))
        self.assertEqual(self.generate(count=3)['chords'], result['chords'][:3])

    def test_remaining_profiles_and_duplicate_extension_roles(self):
        for root, profile, expected in [
            (3, 'inversions', [[-1, 8, 8, 8, -1, -1], [3, 4, 3, -1, -1, -1], [11, 11, 12, -1, -1, -1]]),
            (6, 'close-voiced', [[-1, 11, 11, 11, -1, -1], [-1, 2, 3, 4, -1, -1], [6, 7, 6, -1, -1, -1]]),
            (9, 'open-voiced', [[-1, 2, -1, 2, 0, -1], [-1, 5, 6, -1, -1, 5], [12, 14, -1, -1, 12, -1]])]:
            with self.subTest(profile=profile):
                result = self.generate(spec=dict(root=root), profile=profile, count=3)
                self.assertEqual([c['frets'] for c in result['chords']], expected)
        result = self.generate(spec=dict(root=1, extension=13, extension_shift=1),
                               min_fret=3, max_fret=12, open_strings=True, count=5)
        self.assertEqual([c['frets'] for c in result['chords']], [
            [11, 9, 10, 9, 9, 9], [7, 6, 6, 6, 8, 9], [9, 9, 10, 9, 11, 9],
            [9, 9, 10, 9, 9, 9], [11, 9, 10, 9, 11, 9]])
        self.assertTrue(all(c['name'] == 'C#13+' for c in result['chords']))

    def test_first_open_string_source_edge_and_zero_not_banned(self):
        self.assertEqual(self.generate([54, 60], min_fret=6, max_fret=6,
                                       open_strings=True)['chords'], [])
        self.assertEqual(self.generate([60, 54], min_fret=6, max_fret=6,
                                       open_strings=True)['chords'],
                         [dict(name='C', first_fret=0, frets=[0, 6])])
        self.assertEqual(self.generate([60, 54], min_fret=6, max_fret=6,
                                       open_strings=False)['chords'], [])
        self.assertEqual(self.generate([64, 60], max_fret=0, open_strings=False)['chords'],
                         [dict(name='C', first_fret=0, frets=[0, 0])])

    def test_java_merge_order_for_nontransitive_near_ties(self):
        result = self.generate([40, 37, 46, 79, 72, 36, 42],
            spec=dict(root=3, quality='sus4', bass=2, extension=9, fifth_shift=-1, extension_shift=-1),
            profile='close-voiced', min_fret=2, max_fret=9, count=100)
        self.assertEqual(len(result['chords']), 100)
        # Python's built-in sort gave different positions68..71 despite the
        # exact same candidates and float scores. Pinned installed Java output:
        self.assertEqual([c['frets'] for c in result['chords'][66:74]], [
            [5, 7, 5, 6, 8, -1, -1], [-1, 7, 5, 6, 3, 3, 3],
            [4, 3, 3, 6, 3, 3, 7], [9, 7, 6, 8, 9, 9, 8],
            [-1, -1, 6, 6, 4, 4, -1], [-1, -1, 5, 2, 3, 4, 2],
            [-1, -1, -1, 6, 3, 4, 7], [-1, -1, -1, 9, 8, 8, 8]])

    def test_native_fret_pitch_bounds_and_capo_shape_semantics(self):
        from vulturetracker.chord_tools import generate_chords
        track = dict(tuning=[64, 60], max_fret=0)
        original = generate_chords(track, dict(root=0))
        self.assertEqual(original['settings']['max_fret'], 0)
        self.assertEqual(generate_chords(dict(track, capo=7), dict(root=0)), original)
        self.assertEqual(generate_chords(dict(tuning=[119, 119], capo=1), dict(root=11),
                                         max_fret=0)['chords'], [])
        self.assertEqual(generate_chords(dict(tuning=[0, 0], capo=-1), dict(root=0),
                                         max_fret=0)['chords'], [])
        result = generate_chords(dict(tuning=[119, 116, 112], max_fret=36), dict(root=11))
        for chord in result['chords']:
            self.assertTrue(all(p + f <= 119 for p, f in zip([119, 116, 112], chord['frets']) if f >= 0))
        with self.assertRaisesRegex(ValueError, 'track max_fret'):
            generate_chords(track, dict(root=0), max_fret=1)
        original['chords'][0]['frets'][0] = 9
        self.assertEqual(generate_chords(track, dict(root=0))['chords'][0]['frets'], [0, 0])

    def test_all_native_string_counts_with_sparse_work(self):
        self.assertEqual(self.generate([60], max_fret=0)['chords'], [])
        self.assertEqual(self.generate([61] * 25, max_fret=0)['chords'], [])
        for strings in (2, 7, 9, 25):
            with self.subTest(strings=strings):
                result = self.generate([61] * (strings - 2) + [64, 60], max_fret=0)
                self.assertEqual(result['chords'], [
                    dict(name='C', first_fret=0, frets=[-1] * (strings - 2) + [0, 0])])

    def test_bounded_requests_refuse_without_partial_results_or_mutation(self):
        # Real bounds, not lowered mocked thresholds: display count1 must
        # still enumerate and grade the complete admitted search.
        with self.assertRaisesRegex(ValueError, 'candidate limit'):
            self.generate([60] * 25, max_fret=0, count=1)
        with self.assertRaisesRegex(ValueError, 'work limit'):
            self.generate([54] * 13 + [60] * 12, min_fret=6, max_fret=6,
                          open_strings=True, count=1)

    def test_malformed_settings_refuse(self):
        for settings in (dict(profile='close'), dict(profile=[]), dict(min_fret=True),
                         dict(min_fret=-1), dict(min_fret=16), dict(max_fret=True),
                         dict(max_fret=-1), dict(max_fret=26), dict(min_fret=5, max_fret=4),
                         dict(open_strings=1), dict(count=True), dict(count=0), dict(count=101)):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.generate(**settings)


class TestLyrics(unittest.TestCase):
    def fixture(self, text='one two three four five six', start=1):
        song, raw = plan_fixture()
        song['score']['tracks']['guitar']['lyrics'] = dict(from_measure=start, text=text)
        song['score']['measures'] = [
            dict(id='m1', meter=[4, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                         'to': dict(occurrence='oa', at=[4, 1])}),
            dict(id='m2', meter=[4, 4], **{'from': dict(occurrence='ob', at=[0, 1]),
                                         'to': dict(occurrence='ob', at=[4, 1])})]
        return song, raw

    def view(self, song, raw):
        before = copy.deepcopy((song, raw))
        try:
            return tab.authoring_view(song, raw)['lyrics']
        finally:
            self.assertEqual((song, raw), before)

    def test_track_set_validation_exact_text_clearing_and_roundtrip(self):
        song, raw = self.fixture(' \tÎ±\r\nÎ²\rgamma\nçµ‚  ', 2147483647)
        track = song['score']['tracks']['guitar']
        value = copy.deepcopy(track)
        value['lyrics']['from_measure'] = 2
        before = copy.deepcopy((song, value))
        changed = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=value))
        self.assertEqual((song, value), before)
        self.assertEqual(changed['score']['tracks']['guitar'], value)
        self.assertEqual(changed['score']['patterns'], song['score']['patterns'])
        self.assertEqual(yaml.safe_load(yaml.safe_dump(changed)), changed)
        changed['score']['tracks']['guitar']['lyrics']['text'] = 'isolated'
        self.assertEqual(song['score']['tracks']['guitar'], track)
        for lyrics in (None, {}, dict(from_measure=1), dict(text='a'), dict(from_measure=True, text='a'),
                       dict(from_measure=0, text='a'), dict(from_measure=2147483648, text='a'),
                       dict(from_measure=1, text=7), dict(from_measure=1, text='x' * 65537),
                       dict(from_measure=1, text='a', verse=1)):
            with self.subTest(lyrics=lyrics), self.assertRaisesRegex(ValueError, 'lyrics'):
                tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=dict(track, lyrics=lyrics)))
            self.assertEqual((song, value), before)
        large = tab.apply_score_edit(song, dict(op='track_set', track='guitar',
            value=dict(track, lyrics=dict(from_measure=1, text='\U0001f3b5' * 65536))))
        self.assertEqual(len(large['score']['tracks']['guitar']['lyrics']['text']), 65536)
        cleared_track = {k: v for k, v in track.items() if k != 'lyrics'}
        cleared = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=cleared_track))
        self.assertNotIn('lyrics', cleared['score']['tracks']['guitar'])
        self.assertNotIn('lyrics', tab.authoring_view(cleared, raw))
        empty = tab.apply_score_edit(song, dict(op='track_set', track='guitar',
            value=dict(track, lyrics=dict(from_measure=9, text=''))))
        self.assertEqual(empty['score']['tracks']['guitar']['lyrics'], dict(from_measure=9, text=''))

    def test_java_space_split_and_trim_slots(self):
        vectors = [('', ['']), (' ', []), (' a  b ', ['', 'a', '', 'b']),
                   ('a\r\nb', ['a', '', 'b']), ('a\tb', ['a\tb']),
                   ('hy-phen + _ [literal]', ['hy-phen', '+', '_', '[literal]']),
                   ('\u00a0a\u00a0', ['\u00a0a\u00a0'])]
        for text, tokens in vectors:
            with self.subTest(text=text):
                self.assertEqual(tab._lyric_tokens(text), tokens)
        song, raw = self.fixture(' \x00\tone\t\r\n\u00a0two\u00a0 ')
        anchors = self.view(song, raw)['anchors']
        self.assertEqual([(a['slot'], a['text'], a['display_text']) for a in anchors],
                         [(0, '', ''), (1, '\x00\tone\t', 'one'),
                          (2, '', ''), (3, '\u00a0two\u00a0', '\u00a0two\u00a0')])
        self.assertEqual([a['beat'] for a in anchors], ['chord', 't1', 't2', 't3'])

    def test_written_cohorts_ties_rests_and_technique_expansion(self):
        song, raw = self.fixture('a b c d e f g h i')
        beats = song['score']['patterns']['A']['beats']
        beats.extend([beat('v1same', [0, 1], [note('v1n', 50, 4, 0)], voice=1),
                      beat('v1rest', [1, 1], [], voice=1),
                      beat('v1only', [2, 1], [note('v1onlyn', 45, 5, 0)], value=8, voice=1),
                      beat('long', [5, 2], [note('longn', 50, 4, 0)], voice=1),
                      beat('silent', [3, 1], [], value=8)])
        beats[4]['chord'] = dict(name='Rest label', first_fret=0, frets=[-1] * 6)
        beats[1]['notes'][0].update(velocity=95, grace=dict(fret=1, value=32, velocity=70))
        beats[2]['notes'][0].update(velocity=95, trill=dict(fret=2, value=32))
        beats[3]['notes'][0].update(velocity=0, dead=True)
        view = self.view(song, raw)
        self.assertEqual(view['errors'], [])
        self.assertEqual([(a['beat'], a['voice'], a['text']) for a in view['anchors']],
                         [('chord', 0, 'a'), ('t1', 0, 'b'), ('t2', 0, 'c'), ('t3', 0, 'd'),
                          ('v1only', 1, 'e'), ('long', 1, 'f'), ('tail', 0, 'g'), ('head', 0, 'h')])
        # Tied continuation still consumes; rests and an earlier sounding
        # sustain do not invent lyric slots. Principal beats own technique labels.
        self.assertEqual(view['anchors'][-1], dict(track='guitar', occurrence='ob', pattern='B',
            beat='head', voice=0, measure='m2', measure_number=2, slot=7,
            at=[4, 1], local_at=[0, 1], text='h', display_text='h'))

    def test_rational_onsets_and_half_open_measure_boundaries(self):
        song, raw = self.fixture('first second third fourth')
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('a', [0, 1], [note('an', 64, 1, 0)], value=64),
            beat('b', [1, 16], [note('bn', 65, 1, 1)], value=64),
            beat('c', [2, 13], [note('cn', 67, 1, 3)], tuplet=[13, 1])]
        m2 = song['score']['measures'][1]
        song['score']['measures'] = [
            dict(id='remainder', meter=[63, 64], **{'from': dict(occurrence='oa', at=[1, 16]),
                                                   'to': dict(occurrence='oa', at=[4, 1])}),
            m2, dict(id='tiny', meter=[1, 64], **{'from': dict(occurrence='oa', at=[0, 1]),
                                                 'to': dict(occurrence='oa', at=[1, 16])})]
        anchors = self.view(song, raw)['anchors']
        self.assertEqual([(a['at'], a['measure'], a['measure_number']) for a in anchors],
                         [([0, 1], 'tiny', 1), ([1, 16], 'remainder', 2),
                          ([2, 13], 'remainder', 2), ([4, 1], 'm2', 3)])

    def test_cross_pattern_measure_and_reused_occurrence_identity(self):
        song, raw = self.fixture()
        song['score']['measures'] = [
            dict(id='cross', meter=[6, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                             'to': dict(occurrence='ob', at=[2, 1])}),
            dict(id='end', meter=[2, 4], **{'from': dict(occurrence='ob', at=[2, 1]),
                                           'to': dict(occurrence='ob', at=[4, 1])})]
        self.assertTrue(all(a['measure'] == 'cross' for a in self.view(song, raw)['anchors']))
        song, raw = self.fixture('a b c d e f g h i j')
        song['orders'], song['score']['order_ids'], song['score']['ties'] = ['A', 'A'], ['oa', 'oa2'], []
        song['score']['measures'][1]['from']['occurrence'] = 'oa2'
        song['score']['measures'][1]['to']['occurrence'] = 'oa2'
        anchors = self.view(song, raw)['anchors']
        self.assertEqual([(a['occurrence'], a['beat'], a['text']) for a in anchors if a['beat'] == 'chord'],
                         [('oa', 'chord', 'a'), ('oa2', 'chord', 'f')])
        self.assertEqual(anchors[5]['at'], [4, 1])
        self.assertEqual(anchors[5]['local_at'], [0, 1])

    def test_missing_gapped_maps_preserve_text_and_valid_audio(self):
        for missing in (True, False):
            song, raw = self.fixture()
            if missing:
                song['score'].pop('measures')
            else:
                song['score']['measures'].pop(0)
            baseline = copy.deepcopy(song)
            baseline['score']['tracks']['guitar'].pop('lyrics')
            view = tab.authoring_view(song, raw)
            self.assertEqual(view['lyrics']['anchors'], [])
            self.assertEqual(view['lyrics']['errors'][0]['code'], 'lyrics_measure_map')
            self.assertIn(view['lyrics']['errors'][0]['message'], view['diagnostics'])
            self.assertEqual(tab.playback_plan(song, raw), tab.playback_plan(baseline, raw))
            self.assertEqual(song['score']['tracks']['guitar']['lyrics']['text'], 'one two three four five six')
        song, raw = self.fixture()
        song['score']['measures'][1] = dict(song['score']['measures'][0], id='overlap')
        with self.assertRaisesRegex(ValueError, 'overlapping measures'):
            self.view(song, raw)

    def test_empty_dormant_and_unconsumed_streams(self):
        for text in ('', ' ', '\r\n'):
            song, raw = self.fixture(text, 9)
            song['score'].pop('measures')
            self.assertEqual(self.view(song, raw), dict(anchors=[], errors=[]))
        song, raw = self.fixture('dormant', 3)
        self.assertEqual(self.view(song, raw), dict(anchors=[], errors=[]))
        song['score']['tracks']['guitar']['lyrics']['from_measure'] = 2
        self.assertEqual([(a['text'], a['occurrence'], a['slot']) for a in self.view(song, raw)['anchors']],
                         [('dormant', 'ob', 0)])
        song['score']['tracks']['bass']['lyrics'] = dict(from_measure=2, text='unconsumed')
        self.assertEqual(len(self.view(song, raw)['anchors']), 1)
        # Raw-only Pattern notes do not become written lyric anchors.
        raw[1].rows[12][6] = Cell(note=40, instrument=1)
        self.assertEqual(len(self.view(song, raw)['anchors']), 1)

    def test_structure_preserves_raw_stream_and_reflows_without_remapping_start(self):
        song, raw = self.fixture('raw\r\nwords', 2)
        song['score']['ties'] = []
        lyrics = copy.deepcopy(song['score']['tracks']['guitar']['lyrics'])
        for operation in (dict(op='pattern_rename', old='A', new='Verse'),
                          dict(op='pattern_clone', src='A', name='A2'),
                          dict(op='pattern_rows', name='A', rows=48),
                          dict(op='channel_move', ch=0, to=6)):
            candidate = tab.apply_structure_edit(song, operation)
            self.assertEqual(candidate['score']['tracks']['guitar']['lyrics'], lyrics)
        candidate = tab.apply_structure_edit(song, dict(op='orders', orders=['B', 'A'], origins=[1, 0]))
        candidate['orders'] = ['B', 'A']  # Complete the corresponding raw-side operation.
        self.assertEqual(candidate['score']['tracks']['guitar']['lyrics'], lyrics)
        self.assertEqual(self.view(candidate, raw)['anchors'][0]['beat'], 'chord')
        shortened = copy.deepcopy(song)
        shortened['score']['measures'].pop(1)
        shortened = tab.apply_structure_edit(shortened, dict(op='orders', orders=['A'], origins=[0]))
        shortened['orders'] = ['A']
        self.assertEqual(shortened['score']['tracks']['guitar']['lyrics'], lyrics)
        self.assertEqual(self.view(shortened, raw), dict(anchors=[], errors=[]))
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'orphan a measure'):
            tab.apply_structure_edit(song, dict(op='orders', orders=['A'], origins=[0]))
        self.assertEqual(song, before)
        copied = tab.capture_score_clipboard(song, 'A', ['chord'], 'oa')
        self.assertNotIn('lyrics', json.dumps(copied))
        cut, _ = tab.score_command(song, raw, dict(action='cut', occurrence='oa', track='guitar',
                                                   voice=0, beats=['chord']))
        self.assertEqual(cut['score']['tracks']['guitar']['lyrics'], lyrics)

    def test_complete_playback_plan_unchanged_and_repeat_mapping_written_once(self):
        song, raw = self.fixture('a b c d e f')
        baseline = copy.deepcopy(song)
        baseline['score']['tracks']['guitar'].pop('lyrics')
        for rate in (44100, 48000):
            self.assertEqual(tab.playback_plan(song, raw, rate), tab.playback_plan(baseline, raw, rate))
        repeated, raw = _structure.TestNativeRepeats().fixture([{'repeat_open': True}, {'repeat_close': 1}])
        baseline = copy.deepcopy(repeated)
        repeated['score']['tracks']['guitar']['lyrics'] = dict(from_measure=1, text='once twice unused')
        for rate in (44100, 48000):
            projection = tab.repeat_projection(repeated, raw, rate)
            original = tab.repeat_projection(baseline, raw, rate)
            self.assertEqual(projection.plan, original.plan)
            self.assertEqual(projection.patterns, original.patterns)
            self.assertEqual([(a['occurrence'], a['text']) for a in projection.source_view['lyrics']['anchors']],
                             [('o0', 'once'), ('o1', 'twice')])

    def test_strict_it_warns_only_for_nonempty_lyrics_metadata(self):
        for text in ('word', ''):
            song, raw = self.fixture(text, 9)
            before = copy.deepcopy((song, raw))
            result = tab.project_score(song, raw)
            self.assertEqual(sum('IT notation: lyrics omitted' in d for d in result.diagnostics),int(bool(text)))
            self.assertEqual((song, raw), before)


def percussion_ornaments_song(*, roll=16, grace=16, on_beat=True, dead=False, repeat=False):
    """Two-bar mapped-kit study; a.wav/b.wav are ordinary C5-root test samples.

    Drum 38 uses sample 1/C5; its grace drum 42 uses sample 2/G5. The trailing
    empty bar keeps standalone release placement explicit. No source audio.
    """
    roll_note = dict(note('roll', 38, 1, 38), velocity=95)
    flam_note = dict(note('flam', 38, 1, 38), velocity=95)
    if roll is not None:
        roll_note['tremolo_picking'] = dict(value=roll)
    if grace is not None:
        flam_note['grace'] = dict(fret=42, value=grace, velocity=47, on_beat=on_beat, dead=dead)
    song = dict(module=dict(title='Drum rolls and flams', speed=1, tempo=160,
                            sample_rate=44100, channels=[dict(name='Kit')]),
                samples={1: dict(file='a.wav', name='Main drum'), 2: dict(file='b.wav', name='Grace drum')},
                instruments={1: dict(name='Mapped kit', keymap=[
                    dict(notes='D-3', sample=1, play_note='C-5'),
                    dict(notes='F#3', sample=2, play_note='G-5')])},
                patterns={p: dict(rows=96, data='') for p in ('a', 'b')}, orders=['a', 'b'])
    song['score'] = dict(version=1, tracks=dict(drums=dict(tuning=[0], channels=[0], instrument=1,
                        max_fret=0, capo=0, name='Kit', clef='percussion', midi=dict(program=0, bank=128))),
                        order_ids=['first', 'second'], patterns={
                            'a': dict(row_step=[1, 24], beats=[
                                beat('roll', [0, 1], [roll_note], track='drums'),
                                beat('gap', [1, 1], [], track='drums'),
                                beat('flam', [2, 1], [flam_note], track='drums'),
                                beat('rest', [3, 1], [], track='drums')]),
                            'b': dict(row_step=[1, 24], beats=[beat('tail', [0, 1], [], value=1, track='drums')])},
                        ties=[], measures=[dict(id=f'm{i+1}', meter=[4, 4], **{
                            'from': dict(occurrence=o, at=[0, 1]), 'to': dict(occurrence=o, at=[4, 1])})
                            for i, o in enumerate(('first', 'second'))])
    if repeat:
        song['score']['measures'][0]['repeat_open'] = True
        song['score']['measures'][1]['repeat_close'] = 1
    return song


class TestPercussionOrnaments(unittest.TestCase):
    def plan(self, song):
        raw = [Pattern(p, [[Cell()] for _ in range(96)]) for p in ('a', 'b')]
        repeated = tab.repeat_projection(song, raw)
        return repeated.plan if repeated else tab.playback_plan(song, raw)

    def test_roll_rates_and_dynamics_use_tg_ticks_and_source_identity(self):
        for rate in (8, 16, 32):
            for flag, velocity in ((None, 95), ('ghost', 79), ('accent', 111), ('heavy_accent', 127)):
                song = percussion_ornaments_song(roll=rate, grace=None)
                head = song['score']['patterns']['a']['beats'][0]['notes'][0]
                if flag:
                    head[flag] = True
                before = copy.deepcopy(song)
                plan = self.plan(song)
                ons = [e for e in plan['events'] if e['type'] == 'note_on' and e['note'] == 'roll']
                offs = {e['id']: e for e in plan['events'] if e['type'] == 'note_off'}
                length = 3840 // rate
                self.assertEqual([(Fraction(*e['at']) * 960, Fraction(*offs[e['id']]['at']) * 960,
                                   e['pitch'], e['velocity']) for e in ons],
                                 [(i * length, min((i + 1) * length, 959), 38, velocity) for i in range(rate // 4)])
                self.assertTrue(all(e['source_id'] == 'first/roll' and e['instrument'] == 1 for e in ons))
                self.assertEqual(song, before)

    def test_grace_duration_dead_gate_origin_and_independent_drum_key(self):
        for value in (16, 32, 64):
            for on in (False, True):
                for at in (0, 2):
                    for dead in (False, True):
                        song = percussion_ornaments_song(roll=None, grace=value, on_beat=on, dead=dead)
                        beats = song['score']['patterns']['a']['beats']
                        source = beats[2]
                        source['at'] = [at, 1]
                        song['score']['patterns']['a']['beats'] = [source]
                        length, origin = 3840 // value, at * 960
                        shift = on or origin < length
                        g = origin if shift else origin - length
                        plan = self.plan(song)
                        self.assertEqual([(e['type'], Fraction(*e['at']) * 960, e['pitch'], e['velocity'])
                                          for e in plan['events']], [
                            ('note_on', g, 42, 47), ('note_off', g + min(length, 80) if dead else g + length, 42, 47),
                            ('note_on', origin + length if shift else origin, 38, 95), ('note_off', origin + 960, 38, 95)])
                        self.assertEqual(plan['positions'][0]['at'], [at, 1])
        for key in (1, 100):
            song = percussion_ornaments_song()
            song['score']['patterns']['a']['beats'][2]['notes'][0]['grace']['fret'] = key
            self.assertEqual(next(e['pitch'] for e in self.plan(song)['events'] if e.get('role') == 'grace'), key)

    def test_ties_repeat_and_grace_then_roll_keep_one_written_head(self):
        song = percussion_ornaments_song(repeat=True)
        beats = song['score']['patterns']['a']['beats']
        beats[1]['notes'] = [dict(note('continuation', 38, 1, 38), velocity=31,
                                 grace=dict(fret=42, value=16, velocity=15))]
        song['score']['ties'] = [{'from': dict(occurrence='first', note='roll'),
                                 'to': dict(occurrence='first', note='continuation')}]
        beats[2]['notes'][0]['tremolo_picking'] = dict(value=16)
        plan = self.plan(song)
        ons = [e for e in plan['events'] if e['type'] == 'note_on']
        self.assertFalse(any(e['note'] == 'continuation' for e in ons))
        self.assertEqual(sum(e['note'] == 'roll' for e in ons), 16)
        self.assertEqual(sum(e.get('role') == 'grace' for e in ons), 2)
        self.assertEqual(sum(e['note'] == 'flam' and 'pulse' in e for e in ons), 6)
        self.assertEqual([e['at'] for e in ons if e.get('role') == 'grace'], [[2, 1], [10, 1]])

    def test_invalid_keys_techniques_and_combinations_refuse_atomically(self):
        song = percussion_ornaments_song()
        before = copy.deepcopy(song)
        patches = [dict(grace=dict(fret=k, value=16, velocity=47)) for k in (0, 101, True)]
        patches += [dict(tremolo_picking=dict(value=v)) for v in (4, 64, True)]
        patches += [dict(trill=dict(fret=42, value=16)), dict(bend=dict(points=[])),
                    dict(harmonic=dict(type='natural')), dict(vibrato=True),
                    dict(dead=True, tremolo_picking=dict(value=16))]
        for patch in patches:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='note_set', pattern='a', beat='roll', note=dict(id='roll', **patch)))
            self.assertEqual(song, before)


class TestPercussion(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        track = song['score']['tracks']['guitar']
        track.update(tuning=[0] * 6, capo=0, max_fret=0, midi=dict(bank=128, program=0))
        keys = [36, 38, 42, 46, 49, 51]
        for spec in song['score']['patterns'].values():
            for b in spec['beats']:
                if b['track'] == 'guitar':
                    for n in b['notes']:
                        n.update(pitch=keys[n['string'] - 1], fret=keys[n['string'] - 1], velocity=95)
        return song, raw

    def test_bank_authority_keys_and_guitar_bounds(self):
        song, raw = self.fixture()
        before = copy.deepcopy((song, raw))
        tab.validate_score(song)
        plan = tab.playback_plan(song, raw)
        self.assertEqual({e['pitch'] for e in plan['events'] if e['type'] == 'note_on' and e['track'] == 'guitar'},
                         {36, 38, 42})
        for key in (1, 100):
            changed = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord',
                                                    note=dict(id='c', pitch=key)))
            actual = changed['score']['patterns']['A']['beats'][0]['notes'][0]
            self.assertEqual((actual['pitch'], actual['fret'], actual['string']), (key, key, 2))
            tab.playback_plan(changed, raw)
        for patch in (dict(pitch=0), dict(pitch=101), dict(pitch=True),
                      dict(string=2, fret=0), dict(string=2, fret=101), dict(string=7, fret=38),
                      dict(string=2, fret=38, pitch=42)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord', note=dict(id='c', **patch)))
        for patch in (dict(tuning=[1, 0, 0, 0, 0, 0]), dict(capo=1), dict(capo=-1)):
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, 'zero tuning and capo'):
                tab.apply_score_edit(song, dict(op='track_set', track='guitar',
                    value=dict(song['score']['tracks']['guitar'], **patch)))
        pitched, _ = plan_fixture()
        pitched['score']['tracks']['guitar']['clef'] = 'percussion'
        tab.validate_score(pitched)
        self.assertFalse(tab.is_percussion(pitched['score']['tracks']['guitar']))
        pitched['score']['tracks']['guitar']['midi'] = dict(bank=128, program=0)
        with self.assertRaisesRegex(ValueError, 'zero tuning and capo'):
            tab.validate_score(pitched)
        self.assertEqual((song, raw), before)

    def test_null_resolution_preserves_parent_and_reserves_explicit_lanes(self):
        song, raw = self.fixture()
        notes = song['score']['patterns']['A']['beats'][0]['notes']
        notes[0].update(string=None, fret=None, channel=4)
        view = tab.authoring_view(song, raw)
        c = next(p for p in view['positions'] if p['kind'] == 'note' and p['note'] == 'c')
        self.assertEqual((c['string'], c['fret'], c['ch']), (5, 38, 4))
        changed = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord',
                                                note=dict(id='c', pitch=46)))
        actual = changed['score']['patterns']['A']['beats'][0]['notes'][0]
        self.assertEqual((actual['string'], actual['fret'], actual['channel']), (5, 46, 4))
        changed = tab.apply_score_edit(changed, dict(op='note_set', pattern='A', beat='chord',
                                                   note=dict(id='c', fret=100)))
        self.assertEqual(changed['score']['patterns']['A']['beats'][0]['notes'][0]['pitch'], 100)
        with self.assertRaisesRegex(ValueError, 'share string/channel'):
            duplicate = copy.deepcopy(song)
            duplicate['score']['patterns']['A']['beats'][0]['notes'][0].update(string=1, fret=38)
            tab.validate_score(duplicate)

    def test_pattern_pitch_edit_and_roll_move_keep_source_identity(self):
        from types import SimpleNamespace
        song, raw = self.fixture()
        before = copy.deepcopy((song, raw))
        display = tab.pattern_authoring_view(song, raw, 0, 'oa')
        cell = parse_cell(display['display_rows'][0][1])
        cell.note = 46
        score, residual = tab.translate_native_pattern_edits(song, raw,
            [(0, [dict(row=0, ch=1, cell=format_cell(cell))])], occurrences={0: 'oa'})
        self.assertFalse(residual)
        actual = score['patterns']['A']['beats'][0]['notes'][0]
        self.assertEqual((actual['id'], actual['pitch'], actual['string'], actual['fret']), ('c', 46, 2, 46))
        moved = tab.move_note(song, SimpleNamespace(patterns=raw), 0, 't1n', 13, pitch=42)
        n = next(n for b in moved['score']['patterns']['A']['beats'] for n in b['notes'] if n['id'] == 't1n')
        self.assertEqual((n['string'], n['pitch'], n['fret']), (1, 42, 42))
        self.assertEqual((song, raw), before)

    def test_track_conversion_and_transpose_are_atomic_but_metadata_is_preserved(self):
        song, raw = self.fixture()
        track = song['score']['tracks']['guitar']
        track['lyrics'] = dict(from_measure=3, text=' raw\r\ntext ')
        track['midi']['source_pan'] = dict(value=63, mixer_pan=32)
        before = copy.deepcopy(song)
        changed = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=dict(track, name='Kit')))
        self.assertEqual(changed['score']['patterns'], song['score']['patterns'])
        self.assertEqual(changed['score']['tracks']['guitar']['lyrics'], track['lyrics'])
        self.assertEqual(changed['score']['tracks']['guitar']['midi'], track['midi'])
        with self.assertRaisesRegex(ValueError, 'populated pitched/percussion'):
            tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=dict(track, midi=dict(program=0))))
        pitched, _ = plan_fixture()
        with self.assertRaisesRegex(ValueError, 'populated pitched/percussion'):
            tab.apply_score_edit(pitched, dict(op='track_set', track='guitar', value=track))
        selection = dict(pattern=0, r0=0, r1=0, cols=[[1, ['note']]], occurrence='oa')
        with self.assertRaisesRegex(ValueError, 'musical transpose'):
            tab.transform_native_selections(song, raw, dict(action='transpose', semitones=1, selections=[selection]))
        tab.capture_native_clipboard(song, raw, selection)  # Its transpose0 validator must remain usable.
        converted = dict(song['score']['patterns']['A']['beats'][0], track='bass',
                         notes=[note('c', 40, 1, 0)])
        with self.assertRaisesRegex(ValueError, 'populated pitched/percussion beat'):
            tab.apply_score_edit(song, dict(op='beat_set', pattern='A', beat=converted))
        self.assertEqual(song, before)
        empty = copy.deepcopy(song)
        empty['score']['ties'] = []
        for p in empty['score']['patterns'].values():
            p['beats'] = [b for b in p['beats'] if b['track'] != 'guitar']
        tab.apply_score_edit(empty, dict(op='track_set', track='guitar', value=dict(track, midi=dict(program=0))))
        raw[1].rows[12][4] = Cell(note=46, instrument=1)
        raw[1].rows[18][4] = Cell(note=NOTE_OFF)
        with self.assertRaisesRegex(ValueError, 'musical transpose'):
            tab.transform_native_selections(song, raw, dict(action='transpose', semitones=1,
                selections=[dict(pattern=1, r0=12, r1=12, cols=[[4, ['note']]])]))

    def test_unqualified_techniques_refuse_instead_of_running_pitched_semantics(self):
        song, _ = self.fixture()
        flags = ('vibrato', 'slide', 'hammer', 'fade_in', 'tapping', 'slapping', 'popping')
        values = dict.fromkeys(flags, True)
        values.update(spelling=dict(step='C', alter=0), bend=dict(points=[]), tremolo_bar=dict(points=[]),
                      harmonic=dict(type='natural'), trill=dict(fret=38, value=16))
        before = copy.deepcopy(song)
        for key, value in values.items():
            changed = copy.deepcopy(song)
            changed['score']['patterns']['A']['beats'][0]['notes'][0][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'unsupported percussion technique'):
                tab.validate_score(changed)
        for field, value in (('stroke', dict(direction='down', value=8)), ('pick_stroke', 'up'),
                             ('chord', dict(name='shape', first_fret=0, frets=[0]*6))):
            b = dict(song['score']['patterns']['A']['beats'][0], **{field: value})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'percussion'):
                tab.apply_score_edit(song, dict(op='beat_set', pattern='A', beat=b))
        with self.assertRaisesRegex(ValueError, 'percussion chord'):
            tab.apply_score_edit(song, dict(op='chord_notes', pattern='A', beat='chord',
                                           chord=dict(name='shape', first_fret=0, frets=[0]*6)))
        self.assertEqual(song, before)

    def test_drum_dynamics_and_gates_match_qualified_tg_callbacks(self):
        song, raw = self.fixture()
        song['score']['ties'] = []
        song['score']['patterns']['B']['beats'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('hit', [0, 1], [dict(note('hit', 38, 2, 38), velocity=95)], value=2),
            beat('next', [2, 1], [dict(note('next', 38, 2, 38), velocity=95)], value=2)]
        for flag, velocity, expected in (('ghost', 95, 79), ('ghost', 15, 15),
                                         ('accent', 95, 111), ('accent', 120, 127),
                                         ('heavy_accent', 15, 47), ('heavy_accent', 95, 127)):
            changed = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='hit',
                note=dict(id='hit', velocity=velocity, **{flag: True})))
            before = copy.deepcopy(changed)
            attack = next(e for e in tab.playback_plan(changed, raw)['events']
                          if e['id'] == 'oa/hit' and e['type'] == 'note_on')
            with self.subTest(flag=flag, velocity=velocity):
                self.assertEqual((attack['pitch'], attack['velocity']), (38, expected))
                self.assertEqual(changed, before)
                self.assertEqual(changed['score']['patterns']['A']['beats'][0]['notes'][0]['velocity'], velocity)
        for bpm in (60, 137):
            for flag, ticks in (('staccato', 960), ('dead', bpm // 2), ('palm_mute', bpm)):
                changed = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='hit',
                                                         note=dict(id='hit', **{flag: True})))
                changed['module']['tempo'] = bpm
                release = next(e for e in tab.playback_plan(changed, raw)['events']
                               if e['id'] == 'oa/hit' and e['type'] == 'note_off')
                with self.subTest(flag=flag, bpm=bpm):
                    self.assertEqual(Fraction(*release['at']), Fraction(ticks, 960))
        song['score']['ties'] = [dict(
            **{'from': dict(occurrence='oa', note='hit'), 'to': dict(occurrence='oa', note='next')})]
        for target, release_at in (('hit', 2), ('next', 4)):
            changed = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat=target,
                                                     note=dict(id=target, staccato=True)))
            events = tab.playback_plan(changed, raw)['events']
            with self.subTest(tied_flag=target):
                self.assertEqual(sum(e['type'] == 'note_on' for e in events), 1)
                self.assertEqual(next(e['at'] for e in events if e['type'] == 'note_off'), [release_at, 1])

    def test_let_ring_reuses_held_gates_and_preserves_existing_guards(self):
        def fixture():
            song, raw, head = _techniques.TestNativeLetRing.fixture(self)
            song['score']['tracks']['guitar'].update(tuning=[0] * 6, midi=dict(bank=128, program=0))
            for b in song['score']['patterns']['A']['beats']:
                for n in b['notes']:
                    key = 36 if n['string'] == 1 else 42
                    n.update(pitch=key, fret=key, velocity=95)
            return song, raw, head

        for same_lane in (False, True):
            song, raw, head = fixture()
            if same_lane:
                song['score']['patterns']['A']['beats'][1]['notes'][0].update(string=1, pitch=38, fret=38)
            before = copy.deepcopy((song, raw))
            plan = tab.playback_plan(song, raw)
            release = next(e for e in plan['events'] if e['type'] == 'note_off' and e['id'] == 'oa/n')
            attack = next(e for e in plan['events'] if e['type'] == 'note_on' and e['id'] == 'oa/n')
            self.assertEqual((attack['pitch'], release['at']), (36, [2, 1]))
            self.assertEqual(bool(attack.get('hold')), same_lane)
            self.assertEqual((song, raw), before)
        for gate in ('staccato', 'palm_mute'):
            song, raw, head = fixture()
            head[gate] = True
            with self.subTest(gate=gate), self.assertRaisesRegex(ValueError, 'let_ring conflicts'):
                tab.playback_plan(song, raw)
        song, raw, head = fixture()
        head['let_ring'] = 1
        with self.assertRaisesRegex(ValueError, 'let_ring must be boolean'):
            tab.validate_score(song)
        song, raw, head = fixture()
        song['score']['patterns']['A']['beats'][1]['notes'][0].update(string=1, pitch=38, fret=38)
        raw[0].rows[18][0] = parse_cell('... .. v32 ...')
        with self.assertRaisesRegex(ValueError, 'held let_ring overlap cannot share raw'):
            tab.playback_plan(song, raw)
        raw[0].rows[18][0] = Cell()
        head['instrument'] = 0
        with self.assertRaisesRegex(ValueError, 'unsupported let_ring overlap'):
            tab.playback_plan(song, raw)

    def test_plain_two_voices_velocity_zero_ties_repeats_and_lyrics(self):
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'].append(
            beat('other', [1, 2], [dict(note('othern', 46, 1, 46), velocity=0, instrument=1)], voice=1))
        song['score']['tracks']['guitar']['lyrics'] = dict(from_measure=1, text='one two three four five six seven')
        song['score']['measures'] = [
            dict(id='m1', meter=[4, 4], **{'from': dict(occurrence='oa', at=[0, 1]), 'to': dict(occurrence='oa', at=[4, 1])}),
            dict(id='m2', meter=[4, 4], **{'from': dict(occurrence='ob', at=[0, 1]), 'to': dict(occurrence='ob', at=[4, 1])})]
        plan = tab.playback_plan(song, raw)
        self.assertFalse(any(e['id'] == 'ob/headn' for e in plan['events']))
        other = next(e for e in plan['events'] if e['type'] == 'note_on' and e['note'] == 'othern')
        self.assertEqual((other['pitch'], other['velocity']), (46, 0))
        lyrics = tab.authoring_view(song, raw)['lyrics']
        song['score']['measures'][0]['repeat_open'] = True
        song['score']['measures'][1]['repeat_close'] = 1
        repeated = tab.repeat_projection(song, raw)
        self.assertEqual(repeated.source_view['lyrics'], lyrics)
        self.assertEqual(sum(e['type'] == 'note_on' for e in repeated.plan['events']),
                         2 * sum(e['type'] == 'note_on' for e in plan['events']))
        self.assertEqual(yaml.safe_load(yaml.safe_dump(song)), song)

    def test_score_clipboard_kind_guard_and_same_kind_fresh_ids(self):
        from types import SimpleNamespace
        song, raw = self.fixture()
        clip = tab.capture_score_clipboard(song, 'A', ['chord'], 'oa')
        self.assertEqual(clip['track_kinds'], {'guitar': 'percussion'})
        pasted = tab.paste_score_clipboard(song, SimpleNamespace(patterns=raw), 1, 12, clip, 'ob')
        copied = pasted['score']['patterns']['B']['beats'][-1]
        self.assertEqual([(n['pitch'], n['string'], n['fret']) for n in copied['notes']],
                         [(38, 2, 38), (36, 1, 36), (42, 3, 42)])
        self.assertTrue(all(n['id'].startswith('copy_') for n in copied['notes']))
        tab.playback_plan(pasted, raw)
        untyped = copy.deepcopy(clip)
        del untyped['track_kinds']
        for invalid in (untyped, dict(clip, track_kinds={'guitar': 'pitched'}), dict(clip, track_kinds=None)):
            with self.assertRaisesRegex(ValueError, 'clipboard'):
                tab.paste_score_clipboard(song, SimpleNamespace(patterns=raw), 1, 12, invalid, 'ob')
        pitched, pitched_raw = plan_fixture()
        with self.assertRaisesRegex(ValueError, 'clipboard track conversion'):
            tab.paste_score_clipboard(pitched, SimpleNamespace(patterns=pitched_raw), 1, 12, clip, 'ob')
        ordinary = tab.capture_score_clipboard(pitched, 'A', ['chord'], 'oa')
        del ordinary['track_kinds']
        tab.paste_score_clipboard(pitched, SimpleNamespace(patterns=pitched_raw), 1, 12, ordinary, 'ob')

    def test_native_clipboard_kind_guard_and_raw_preview_lane(self):
        song, raw = self.fixture()
        selection = dict(pattern=0, r0=0, r1=0, cols=[[1, ['note']]], occurrence='oa', notes=['c'])
        clip = tab.capture_native_clipboard(song, raw, selection)
        score, _ = tab.paste_native_clipboard(song, raw, dict(pattern=1, row=12, channel=1,
                                                            clipboard=clip, occurrence='ob'))
        copied = score['patterns']['B']['beats'][-1]['notes'][0]
        self.assertEqual((copied['pitch'], copied['string'], copied['channel']), (38, 2, 1))
        pitched, pitched_raw = plan_fixture()
        with self.assertRaisesRegex(ValueError, 'clipboard track conversion'):
            tab.paste_native_clipboard(pitched, pitched_raw, dict(pattern=1, row=12, channel=1,
                                                                  clipboard=clip, occurrence='ob'))
        raw[1].rows[12][4] = Cell(note=46, instrument=1)
        raw[1].rows[18][4] = Cell(note=NOTE_OFF)
        preview = next(p for p in tab.native_raw_note_view(song, raw) if p['pitch'] == 46)
        self.assertEqual((preview['string'], preview['fret'], preview['ch']), (5, 46, 4))
        self.assertTrue(preview['adoptable'])
        raw[1].rows[12][4].note = 101
        preview = next(p for p in tab.native_raw_note_view(song, raw) if p['pitch'] == 101)
        self.assertFalse(preview['adoptable'])
        self.assertIn('1..100', preview['reason'])

    def test_strict_it_preserves_drum_keys_in_tracker_notes(self):
        song, raw = self.fixture()
        song['score']['ties'] = []
        for pattern in raw:
            pattern.rows = [[Cell() for cell in row] for row in pattern.rows]
        for spec in song['score']['patterns'].values():
            spec['beats'] = spec['beats'][:1]
            spec['beats'][0].update(at=[0, 1], written=dict(value=4))
        projected = tab.project_score(song, raw)
        self.assertTrue(any(cell.note in (36, 38, 42) for p in projected.patterns for row in p.rows for cell in row))

    def test_repeat_command_and_raw_adoption_reuse_existing_paths(self):
        song, raw = self.fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = song['score']['patterns']['A']['beats'][:1]
        song['score']['patterns']['B']['beats'] = []
        repeated, report = tab.score_command(song, raw, dict(action='repeat', occurrence='oa',
            track='guitar', voice=0, beats=['chord']))
        tab.playback_plan(repeated, raw)
        self.assertEqual(report['clipboard']['track_kinds'], {'guitar': 'percussion'})
        copies = repeated['score']['patterns']['A']['beats']
        self.assertEqual(len(copies), 2)
        self.assertEqual([n['pitch'] for n in copies[0]['notes']], [n['pitch'] for n in copies[1]['notes']])
        from types import SimpleNamespace
        raw[1].rows[12][4] = Cell(note=46, instrument=1)
        raw[1].rows[18][4] = Cell(note=NOTE_OFF)
        module = SimpleNamespace(patterns=raw, native_score={'view': tab.authoring_view(song, raw),
                                                            'plan': tab.playback_plan(song, raw)})
        promoted, _ = tab.promote_pattern(song, module, 1, 'guitar', [dict(row=12, ch=4)], occurrence='ob')
        n = promoted['score']['patterns']['B']['beats'][0]['notes'][0]
        self.assertEqual((n['pitch'], n['string'], n['fret'], n['channel']), (46, 5, 46, 4))

    def test_repeat_reset_skips_lane_stroke_overflow_refused_and_unresolved_tie_disambiguated(self):
        # 1. _performed_releases refuses stroke release that overflows arrangement bounds.
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'] = []
        song['score']['patterns']['B']['beats'] = [
            {'id': 's1', 'track': 'guitar', 'voice': 0, 'at': [31, 8],
             'written': {'value': 32, 'dots': 0, 'tuplet': [1, 1]},
             'stroke': {'direction': 'down', 'value': 4},
             'notes': [{**note(f'sn{s}', p, s, 0), 'staccato': True}
                       for s, p in zip(range(1, 7), (64, 59, 55, 50, 45, 40))]},
        ]
        song['score']['ties'] = []
        with self.assertRaisesRegex(ValueError, 'stroke release exceeds arrangement bounds'):
            tab.playback_plan(song, raw)

        # 2. _repeat_backing skips automation-owned row-0 cells when placing repeat tempo reset.
        song, raw = plan_fixture()
        song['score']['measures'] = [
            {'id': 'm1', 'from': {'occurrence': 'oa', 'at': [0, 1]}, 'to': {'occurrence': 'oa', 'at': [4, 1]},
             'meter': [4, 4], 'repeat_open': True},
            {'id': 'm2', 'from': {'occurrence': 'ob', 'at': [0, 1]}, 'to': {'occurrence': 'ob', 'at': [4, 1]},
             'meter': [4, 4], 'repeat_close': 1},
        ]
        raw[1].rows[12][0].effect, raw[1].rows[12][0].param = 20, 140
        for ch in range(6):
            raw[0].lanes[(0, ch)] = ('e', 'vol', None)
        source_tl = tab._score_timeline(song, raw)
        visits = tab._repeat_visits(source_tl)
        patterns, _ = tab._repeat_backing(song, raw, source_tl, visits)
        reset_pat = next(p for p in patterns if p.name.startswith('repeat_backing_'))
        self.assertEqual((reset_pat.rows[0][6].effect, reset_pat.rows[0][6].param), (20, 120))
        self.assertEqual((reset_pat.rows[0][0].effect, reset_pat.rows[0][0].param), (0, 0))

        # 3. _repeat_timeline disambiguates tied chords whose notes have string=None by channel.
        source = {
            'step': Fraction(1, 12),
            'occurrences': [{'id': 'oa', 'pattern': 'A', 'at': [0, 1]}],
            'measures': [],
            'beats': [],
            'records': [
                {'id': 'oa/n1', 'note': 'n1', 'beat': 'b1', 'occurrence': 'oa', 'track': 'guitar', 'voice': 0,
                 'string': None, 'ch': 0, 'start': Fraction(0), 'end': Fraction(1), 'local_at': Fraction(0),
                 'row': Fraction(0), 'end_row': Fraction(12)},
                {'id': 'oa/n2', 'note': 'n2', 'beat': 'b1', 'occurrence': 'oa', 'track': 'guitar', 'voice': 0,
                 'string': None, 'ch': 1, 'start': Fraction(0), 'end': Fraction(1), 'local_at': Fraction(0),
                 'row': Fraction(0), 'end_row': Fraction(12)},
                {'id': 'oa/m1', 'note': 'm1', 'beat': 'b2', 'occurrence': 'oa', 'track': 'guitar', 'voice': 0,
                 'string': None, 'ch': 0, 'start': Fraction(1), 'end': Fraction(2), 'local_at': Fraction(1),
                 'row': Fraction(12), 'end_row': Fraction(24)},
                {'id': 'oa/m2', 'note': 'm2', 'beat': 'b2', 'occurrence': 'oa', 'track': 'guitar', 'voice': 0,
                 'string': None, 'ch': 1, 'start': Fraction(1), 'end': Fraction(2), 'local_at': Fraction(1),
                 'row': Fraction(12), 'end_row': Fraction(24)},
            ],
            'track_order': ['guitar'],
            'incoming': {'oa/m1': 'oa/n1', 'oa/m2': 'oa/n2'},
            'outgoing': {'oa/n1': 'oa/m1', 'oa/n2': 'oa/m2'},
        }
        visits = [{'id': 'p1', 'source_occurrence': 'oa', 'pattern': 'A', 'at': [0, 1], 'source_at': [0, 1],
                   'source_from': [0, 1], 'source_to': [4, 1], 'duration': [4, 1], 'measure_play_id': 'mp1',
                   'source_order': 0, 'source_measure': 'm1', 'source_pattern': 'A', 'repeat_close': 0}]
        rep = tab._repeat_timeline(source, visits, [Pattern('A', [[Cell() for _ in range(7)] for _ in range(48)])])
        self.assertEqual(rep['incoming'], {'p1/m1': 'p1/n1', 'p1/m2': 'p1/n2'})


if __name__ == '__main__':
    unittest.main()
