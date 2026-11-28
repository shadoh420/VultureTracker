"""Score commands: placement, duration fit/repair, retune, transpose, voice cleanup, and insert-rest."""
import copy
from fractions import Fraction
import json
import unittest

import yaml

from vulturetracker import tablature as tab
from vulturetracker.model import Cell, Pattern, Module, NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell
from tests.test_tablature import beat, fixture, note, plan_fixture


class TestPlaceScoreCommand(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('rest', [0, 1], [], 1)]
        return song, raw

    def placed(self, at=Fraction(1, 2), length=Fraction(1, 2), identity='placed'):
        result = beat(identity, [at.numerator, at.denominator], [note('new', 64, 1, 0)])
        result['written'] = dict(value=4, dots=0, tuplet=[length.denominator, length.numerator])
        return result

    def checked(self, song, raw, placed, error=None, occurrence='oa'):
        edit = dict(action='place', occurrence=occurrence, beat=placed)
        before = copy.deepcopy((song, raw, edit))
        if error:
            with self.assertRaisesRegex(ValueError, error):
                tab.score_command(song, raw, edit)
            result = None
        else:
            result = tab.score_command(song, raw, edit)
        self.assertEqual((song, raw, edit), before)
        return result

    def test_exact_interior_remainders_and_identity_at_rest_onset(self):
        for at in (Fraction(0), Fraction(1, 2), Fraction(1, 13)):
            song, raw = self.fixture()
            song['score']['patterns']['A']['beats'][0].update(stem='auto', text='')
            after, result = self.checked(song, raw, self.placed(at))
            parts = sorted(after['score']['patterns']['A']['beats'], key=lambda b: Fraction(*b['at']))
            cursor = Fraction(0)
            for part in parts:
                self.assertEqual(Fraction(*part['at']), cursor)
                cursor += tab.duration_quarters(part['written'])
            self.assertEqual(cursor, 4)
            self.assertEqual(parts[0]['id'], 'rest')
            selected = next(b for b in parts if b['notes'])
            self.assertEqual(Fraction(*selected['at']), at)
            self.assertEqual(selected['written'], self.placed(at)['written'])
            self.assertEqual(result['selection']['beats'], [selected['id']])
            self.assertEqual(result['selection']['at'], [at.numerator, at.denominator])
            self.assertNotIn('clipboard', result)
            self.assertEqual(after['patterns'], song['patterns'])
            self.assertEqual(after['score']['patterns']['B'], song['score']['patterns']['B'])

    def test_growth_consumes_only_rests_and_shrink_fills_only_vacated_tail(self):
        song, raw = self.fixture()
        beats = [beat('head', [0, 1], [note('head-note', 64, 1, 0)]),
                 beat('r1', [1, 1], []), beat('r2', [2, 1], []),
                 beat('later', [3, 1], [note('later-note', 65, 1, 1)])]
        song['score']['patterns']['A']['beats'] = beats
        placed = copy.deepcopy(beats[0])
        placed['written'] = dict(value=2, dots=0, tuplet=[4, 5])
        after, _ = self.checked(song, raw, placed)
        actual = {b['id']: b for b in after['score']['patterns']['A']['beats']}
        self.assertNotIn('r1', actual)
        self.assertEqual(actual['r2']['at'], [5, 2])
        self.assertEqual(tab.duration_quarters(actual['r2']['written']), Fraction(1, 2))
        self.assertEqual(actual['later'], beats[-1])
        self.assertEqual(actual['head']['notes'], beats[0]['notes'])
        smaller = copy.deepcopy(actual['head'])
        smaller['written'] = dict(value=4, dots=0, tuplet=[1, 1])
        shrunk, _ = self.checked(after, raw, smaller)
        unchanged = {b['id']: b for b in shrunk['score']['patterns']['A']['beats']}
        self.assertEqual(unchanged['r2'], actual['r2'])
        self.assertEqual(unchanged['later'], actual['later'])
        fill = [b for b in unchanged.values() if b['id'] not in actual]
        self.assertEqual(sum((tab.duration_quarters(b['written']) for b in fill), Fraction(0)), Fraction(3, 2))
        placed['written'] = dict(value=2, dots=1, tuplet=[6, 7])
        self.checked(song, raw, placed, 'overlaps sounding beat later')

    def test_other_voice_is_preserved_and_occupied_lane_refuses(self):
        song, raw = self.fixture()
        other = beat('peer', [1, 2], [note('peer-note', 59, 2, 0)], 2, voice=1)
        song['score']['patterns']['A']['beats'].append(other)
        after, _ = self.checked(song, raw, self.placed())
        self.assertEqual(next(b for b in after['score']['patterns']['A']['beats'] if b['id'] == 'peer'), other)
        other['notes'][0] = note('peer-note', 64, 1, 0)
        self.checked(song, raw, self.placed(), 'occupied by the other voice')

    def test_annotated_rest_and_peer_cohort_refusals(self):
        patches = [dict(text='keep'), dict(stem='up'), dict(duration_source='tracker_boundary'),
                   dict(chord=dict(name='E', first_fret=0, frets=[0, 0, 0, 0, 0, 0])),
                   dict(stroke=dict(direction='down', value=4)), dict(pick_stroke='up')]
        for patch in patches:
            song, raw = self.fixture()
            song['score']['patterns']['A']['beats'][0].update(patch)
            with self.subTest(patch=patch):
                self.checked(song, raw, self.placed(), 'annotated rest')
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'].append(dict(
            beat('peer', [0, 1], [], 1, voice=1), text='shared onset'))
        self.checked(song, raw, self.placed(), 'annotated cohort peer')

    def test_measure_pattern_and_unspellable_boundaries_refuse(self):
        song, raw = self.fixture()
        self.checked(song, raw, self.placed(Fraction(1, 17)), 'unsupported written subdivision')
        self.checked(song, raw, self.placed(Fraction(7, 2), Fraction(1)), 'pattern boundary')
        song['score']['measures'] = [
            dict(id='m', meter=[2, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                         'to': dict(occurrence='oa', at=[2, 1])})]
        self.checked(song, raw, self.placed(), 'affected rest crosses a measure')
        song['score']['patterns']['A']['beats'][0]['written']['value'] = 2
        after, _ = self.checked(song, raw, self.placed())
        self.assertEqual(sum(tab.duration_quarters(b['written'])
                             for b in after['score']['patterns']['A']['beats']), 2)

    def test_shared_pattern_bounds_and_ties_are_checked_in_every_occurrence(self):
        song, raw = self.fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        song['score']['patterns']['A']['beats'][0]['written']['value'] = 4
        after, _ = self.checked(song, raw, self.placed())
        self.assertEqual(after['orders'], song['orders'])
        song['score']['measures'] = [
            dict(id='first', meter=[2, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                             'to': dict(occurrence='oa', at=[2, 1])}),
            dict(id='last', meter=[3, 4], **{'from': dict(occurrence='oa2', at=[0, 1]),
                                            'to': dict(occurrence='oa2', at=[3, 1])})]
        self.checked(song, raw, self.placed(), 'different measure bounds')
        song['score']['measures'] = []
        source = beat('head', [0, 1], [note('head-note', 64, 1, 0)])
        tail = beat('tail', [1, 1], [note('tail-note', 64, 1, 0)])
        song['score']['patterns']['A']['beats'] = [source, tail]
        song['score']['ties'] = [dict(**{'from': dict(occurrence='oa2', note='head-note'),
                                        'to': dict(occurrence='oa2', note='tail-note')})]
        shorter = copy.deepcopy(source)
        shorter['written']['value'] = 8
        after, result = self.checked(song, raw, shorter)
        self.assertEqual(after['score']['ties'], [])
        self.assertEqual(result['removed_ties'], song['score']['ties'])
        same = copy.deepcopy(source)
        same['notes'].append(note('extra', 59, 2, 0))
        after, _ = self.checked(song, raw, same)
        self.assertEqual(after['score']['ties'], song['score']['ties'])

    def test_raw_collision_identity_and_note_mutation_refuse(self):
        song, raw = self.fixture()
        raw[0].rows[6][0] = Cell(note=64, instrument=1)
        self.checked(song, raw, self.placed(), 'raw note/release conflicts')
        raw[0].rows[6][0] = Cell()
        moved = self.placed(identity='rest')
        self.checked(song, raw, moved, 'cannot relocate')
        target = beat('head', [0, 1], [note('n', 64, 1, 0)])
        song['score']['patterns']['A']['beats'] = [target]
        changed = copy.deepcopy(target)
        changed['notes'][0]['velocity'] = 90
        self.checked(song, raw, changed, 'preserve existing notes')
        changed = copy.deepcopy(target)
        changed['notes'] = []
        self.checked(song, raw, changed, 'preserve existing notes')
        self.checked(song, raw, self.placed(Fraction(0)), 'overlaps sounding beat head')

    def test_implicit_gap_and_percussion_share_exact_interval_behavior(self):
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'] = []
        placed = self.placed(Fraction(1, 17))
        after, result = self.checked(song, raw, placed)
        self.assertEqual(result['selection']['at'], [1, 17])
        self.assertEqual(after['score']['patterns']['A']['beats'], [placed])
        song, raw = self.fixture()
        track = song['score']['tracks']['guitar']
        track.update(tuning=[0] * 6, midi=dict(program=0, bank=128))
        song['score']['patterns']['B']['beats'] = []
        placed = self.placed()
        placed['notes'] = [note('kick', 36, 1, 36)]
        after, _ = self.checked(song, raw, placed)
        actual = next(b for b in after['score']['patterns']['A']['beats'] if b['notes'])
        self.assertEqual(actual['notes'], placed['notes'])
        self.assertEqual(actual['at'], [1, 2])

    def test_generated_ids_do_not_collide_and_new_ids_cannot_reuse_note_identity(self):
        song, raw = self.fixture()
        untouched = beat('rest_rest', [0, 1], [], 1, track='bass')
        song['score']['patterns']['A']['beats'].append(untouched)
        after, _ = self.checked(song, raw, self.placed())
        actual = {b['id']: b for b in after['score']['patterns']['A']['beats']}
        self.assertEqual(actual['rest_rest'], untouched)
        self.assertIn('rest_rest_2', actual)
        song['score']['patterns']['A']['beats'].append(
            beat('elsewhere', [0, 1], [note('new', 40, 1, 0)], track='bass'))
        # Remove the bass rest so the source is valid; only the new note ID clashes.
        song['score']['patterns']['A']['beats'].remove(untouched)
        self.checked(song, raw, self.placed(), 'duplicate note')

    def test_sounding_target_metadata_stays_and_changed_provenance_is_cleared(self):
        song, raw = self.fixture()
        target = dict(beat('head', [0, 1], [note('n', 64, 1, 0)], 2),
                      text='retain', stem='up', duration_source='tracker_boundary')
        song['score']['patterns']['A']['beats'] = [target]
        smaller = copy.deepcopy(target)
        smaller['written']['value'] = 4
        after, _ = self.checked(song, raw, smaller)
        actual = next(b for b in after['score']['patterns']['A']['beats'] if b['id'] == 'head')
        self.assertEqual((actual['text'], actual['stem'], actual['notes']),
                         (target['text'], target['stem'], target['notes']))
        self.assertNotIn('duration_source', actual)
        self.assertTrue(all(not any(k in b for k in ('text', 'stem', 'duration_source'))
                            for b in after['score']['patterns']['A']['beats'] if not b['notes']))


class TestPlaceFitCommand(unittest.TestCase):
    def fixture(self, insufficient=False):
        song, raw = TestPlaceScoreCommand().fixture()
        notes = [beat('a', [0, 1], [note('a-note', 64, 1, 0)]),
                 beat('b', [1, 1], [note('b-note', 66, 1, 2)]),
                 beat('c', [2 if insufficient else 3, 1], [note('c-note', 68, 1, 4)])]
        notes.append(beat('r', [3 if insufficient else 2, 1], []))
        song['score']['patterns']['A']['beats'] = sorted(notes, key=lambda b: Fraction(*b['at']))
        return song, raw

    def request(self, song, mode='tg_duration', length=Fraction(2)):
        placed = copy.deepcopy(song['score']['patterns']['A']['beats'][0])
        placed['written'] = dict(value=4, dots=0, tuplet=[length.denominator, length.numerator])
        if mode == 'tg_insert':
            placed['notes'].append(note('added', 59, 2, 0))
        return dict(action='place', occurrence='oa', fit=mode, beat=placed)

    def checked(self, song, raw, request, error=None):
        before = copy.deepcopy((song, raw, request))
        if error:
            with self.assertRaisesRegex(ValueError, error):
                tab.score_command(song, raw, request)
            result = None
        else:
            result = tab.score_command(song, raw, request)
        self.assertEqual((song, raw, request), before)
        return result

    def test_measured_manager_cases_exact_and_fallback(self):
        for case, length in (('exact', Fraction(2)), ('insufficient', Fraction(5, 2))):
            for mode in ('tg_duration', 'tg_insert'):
                song, raw = self.fixture(case == 'insufficient')
                request = self.request(song, mode, length)
                with self.subTest(case=case, mode=mode):
                    candidate, result = self.checked(song, raw, request)
                    self.assertEqual(result['fit']['requested'], request['beat']['written'])
                    self.assertEqual(result['fit']['outcome'], 'shifted' if case == 'exact' else
                                     'old_duration' if mode == 'tg_insert' else 'unchanged')
                    self.assertEqual(tab.duration_quarters(result['fit']['applied']), 2 if case == 'exact' else 1)
                    expected = {64: (0, 1920), 66: (1920, 2880), 68: (2880, 3840)} if case == 'exact' else {
                        64: (0, 960), 66: (960, 1920), 68: (1920, 2880)}
                    if mode == 'tg_insert':
                        expected[59] = expected[64]
                    events = [e for e in tab.playback_plan(candidate, raw)['events']
                              if e['id'].startswith('oa/') and e['type'] in ('note_on', 'note_off')]
                    actual = {}
                    for event in events:
                        actual.setdefault(event['pitch'], {})[event['type']] = Fraction(*event['at']) * 960
                    self.assertEqual({key: (g['note_on'], g['note_off']) for key, g in actual.items()}, expected)
                    original = {b['id']: b for b in song['score']['patterns']['A']['beats']}
                    after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
                    self.assertEqual(after['b']['notes'], original['b']['notes'])
                    self.assertEqual(after['b']['written'], original['b']['written'])
                    self.assertEqual(after['c'], original['c'])
                    if case == 'insufficient':
                        self.assertEqual(after['r'], original['r'])
                        if mode == 'tg_duration':
                            self.assertEqual(candidate, song)
                    else:
                        self.assertNotIn('r', after)
                    self.assertEqual(candidate['patterns'], song['patterns'])
                    self.assertEqual(candidate['score']['patterns']['B'], song['score']['patterns']['B'])

    def test_default_is_still_strict_and_no_shift_exact_edit_uses_existing_path(self):
        song, raw = self.fixture()
        request = self.request(song)
        strict = {k: v for k, v in request.items() if k != 'fit'}
        self.checked(song, raw, strict, 'overlaps sounding beat b')
        request['beat']['written']['tuplet'] = [2, 1]
        candidate, result = self.checked(song, raw, request)
        self.assertEqual(result['fit']['outcome'], 'exact')
        self.assertEqual(next(b['at'] for b in candidate['score']['patterns']['A']['beats'] if b['id'] == 'b'), [1, 1])
        request = self.request(song, length=Fraction(1))
        candidate, result = self.checked(song, raw, request)
        self.assertEqual(candidate, song)
        self.assertEqual(result['fit']['outcome'], 'unchanged')

    def test_annotations_techniques_ties_and_gaps_do_not_trigger_fallback(self):
        for case, reason in (('text', 'annotated cohort'), ('ghost', None),
                             ('tie', 'incident tied'), ('gap', 'continuous explicit'),
                             ('velocity', None)):
            song, raw = self.fixture(insufficient=True)
            beats = song['score']['patterns']['A']['beats']
            if case == 'text':
                beats[-1]['text'] = 'retain'
            elif case == 'ghost':
                beats[1]['notes'][0]['ghost'] = True
            elif case == 'tie':
                beats[2]['notes'][0].update(pitch=66, fret=2)
                song['score']['ties'] = [dict(**{'from': dict(occurrence='oa', note='b-note'),
                                                'to': dict(occurrence='oa', note='c-note')})]
            elif case == 'gap':
                beats.pop()
            else:
                beats[1]['notes'][0]['velocity'] = 79
            with self.subTest(case=case):
                self.checked(song, raw, self.request(song, 'tg_insert', Fraction(5, 2)), reason)

    def test_peer_lane_raw_conflicts_and_destination_metadata_refuse(self):
        for case, reason in (('lane', 'occupied by the other voice'),
                             ('annotation', 'annotated cohort'), ('raw', 'raw note/release conflicts')):
            song, raw = self.fixture()
            if case == 'raw':
                raw[0].rows[24][0] = Cell(note=70, instrument=1)
            else:
                peer = beat('peer', [2, 1], [note('peer-note', 66, 1, 2)] if case == 'lane' else [], voice=1)
                if case == 'annotation':
                    peer['text'] = 'stay'
                song['score']['patterns']['A']['beats'].append(peer)
            with self.subTest(case=case):
                self.checked(song, raw, self.request(song), reason)
        song, raw = self.fixture(insufficient=True)
        raw[0].rows[0][1] = Cell(note=59, instrument=1)
        self.checked(song, raw, self.request(song, 'tg_insert', Fraction(5, 2)), 'raw note/release conflicts')

    def test_shared_uses_require_equivalent_bounds_and_validate_later_ties(self):
        song, raw = self.fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        candidate, result = self.checked(song, raw, self.request(song))
        self.assertEqual(candidate['orders'], song['orders'])
        song['score']['measures'] = [
            dict(id='first', meter=[4, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                             'to': dict(occurrence='oa', at=[4, 1])}),
            dict(id='later', meter=[3, 4], **{'from': dict(occurrence='oa2', at=[0, 1]),
                                             'to': dict(occurrence='oa2', at=[3, 1])})]
        self.checked(song, raw, self.request(song), 'different measure bounds')
        song, raw = self.fixture(insufficient=True)
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        song['score']['patterns']['A']['beats'][2]['notes'][0].update(pitch=66, fret=2)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='oa2', note='b-note'),
                                        'to': dict(occurrence='oa2', note='c-note')})]
        self.checked(song, raw, self.request(song, 'tg_insert', Fraction(5, 2)), 'incident tied')

    def test_fit_intents_reject_note_replacement_and_invalid_modes(self):
        song, raw = self.fixture()
        for mode in ('bad', None, [], True):
            request = self.request(song)
            request['fit'] = mode
            with self.subTest(mode=mode):
                self.checked(song, raw, request, 'fit must be')
        request = self.request(song)
        request['beat']['notes'][0]['pitch'] = 65
        self.checked(song, raw, request, 'complete note list unchanged')
        request = self.request(song)
        request['fit'] = 'tg_insert'
        self.checked(song, raw, request, 'append exactly one')


class TestPlacePartialFitCommand(unittest.TestCase):
    fixture = TestPlaceFitCommand.fixture
    request = TestPlaceFitCommand.request
    checked = TestPlaceFitCommand.checked

    def test_middle_and_trailing_rest_rebuilds_match_retained_spans_and_gates(self):
        for trailing in (False, True):
            for mode in ('tg_duration', 'tg_insert'):
                with self.subTest(trailing=trailing, mode=mode):
                    song, raw = self.fixture(trailing)
                    request = self.request(song, mode, Fraction(3, 2))
                    candidate, result = self.checked(song, raw, request)
                    self.assertEqual(result['fit'], dict(requested=request['beat']['written'],
                                                        applied=request['beat']['written'], outcome='shifted'))
                    original = {b['id']: b for b in song['score']['patterns']['A']['beats']}
                    after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
                    self.assertEqual(set(after), {'a', 'b', 'c'})
                    expected = {'a': (0, Fraction(3, 2)),
                                'b': (Fraction(3, 2), 1 if trailing else Fraction(3, 2)),
                                'c': (Fraction(5, 2) if trailing else 3, 1)}
                    for identity, (at, duration) in expected.items():
                        self.assertEqual(Fraction(*after[identity]['at']), at)
                        self.assertEqual(tab.duration_quarters(after[identity]['written']), duration)
                        self.assertEqual(after[identity]['notes'][:len(original[identity]['notes'])],
                                         original[identity]['notes'])
                    events = [e for e in tab.playback_plan(candidate, raw)['events']
                              if e['id'].startswith('oa/') and e['type'] in ('note_on', 'note_off')]
                    gates = {}
                    for event in events:
                        gates.setdefault(event['pitch'], {})[event['type']] = Fraction(*event['at']) * 960
                    wanted = {64: (0, 1440), 66: (1440, 2400 if trailing else 2880),
                              68: (2400, 3360) if trailing else (2880, 3840)}
                    if mode == 'tg_insert':
                        wanted[59] = (0, 1440)
                    self.assertEqual({key: (g['note_on'], g['note_off']) for key, g in gates.items()}, wanted)
                    self.assertEqual(candidate['patterns'], song['patterns'])
                    self.assertEqual(candidate['score']['patterns']['B'], song['score']['patterns']['B'])
                    strict = {k: v for k, v in request.items() if k != 'fit'}
                    self.checked(song, raw, strict, 'overlaps sounding beat b')

    def test_partial_refuses_peer_annotation_tie_technique_raw_and_shared_conflicts(self):
        for case, reason in (('peer', 'single active voice'), ('rest-text', 'annotated cohort'),
                             ('moved-text', None), ('tie', 'incident tied'),
                             ('ghost', None), ('raw', 'raw note/release conflicts'),
                             ('shared', 'different measure bounds')):
            with self.subTest(case=case):
                song, raw = self.fixture(case == 'tie')
                beats = song['score']['patterns']['A']['beats']
                if case == 'peer':
                    beats.append(beat('peer', [3, 2], [note('peer-note', 59, 2, 0)], 8, voice=1))
                elif case.endswith('text'):
                    beats[2 if case == 'rest-text' else 1]['text'] = 'must survive'
                elif case == 'tie':
                    beats[2]['notes'][0].update(pitch=66, fret=2)
                    song['score']['ties'] = [{'from': dict(occurrence='oa', note='b-note'),
                                              'to': dict(occurrence='oa', note='c-note')}]
                elif case == 'ghost':
                    beats[1]['notes'][0]['ghost'] = True
                elif case == 'raw':
                    raw[0].rows[30][0] = Cell(note=70, instrument=1)
                else:
                    song['orders'].append('A')
                    song['score']['order_ids'].append('oa2')
                    song['score']['measures'] = [
                        dict(id='first', meter=[4, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                                        'to': dict(occurrence='oa', at=[4, 1])}),
                        dict(id='later', meter=[3, 4], **{'from': dict(occurrence='oa2', at=[0, 1]),
                                                        'to': dict(occurrence='oa2', at=[3, 1])})]
                if case == 'peer':
                    after,_ = self.checked(song, raw, self.request(song, length=Fraction(3, 2)))
                    self.assertEqual(tab._beat(after['score'], 'A', 'peer'), beats[-1])
                elif case == 'moved-text':
                    after,_ = self.checked(song, raw, self.request(song, length=Fraction(3, 2)))
                    self.assertEqual(tab._beat(after['score'], 'A', 'b')['text'], 'must survive')
                else:
                    self.checked(song, raw, self.request(song, 'tg_insert' if case == 'tie' else 'tg_duration',
                                                        length=Fraction(3, 2)), reason)

    def test_partial_checks_later_removed_rests_and_all_shared_tie_uses(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['A']['beats']
        beats[3]['written'] = dict(value=8, dots=0, tuplet=[1, 1])
        beats.append(beat('tail', [7, 2], [], 8))
        beats[-1]['text'] = 'later rest'
        self.checked(song, raw, self.request(song, length=Fraction(3, 2)), 'annotated cohort tail')
        song, raw = self.fixture(True)
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        beats = song['score']['patterns']['A']['beats']
        beats[2]['notes'][0].update(pitch=66, fret=2)
        song['score']['ties'] = [{'from': dict(occurrence='oa2', note='b-note'),
                                  'to': dict(occurrence='oa2', note='c-note')}]
        self.checked(song, raw, self.request(song, 'tg_insert', length=Fraction(3, 2)), 'incident tied')

    def test_record_order_and_multirest_fill_work_but_sounding_replacement_refuses(self):
        song, raw = self.fixture()
        request = self.request(song, length=Fraction(3, 2))
        expected,_ = self.checked(song, raw, request)
        song['score']['patterns']['A']['beats'].reverse()
        after,_ = self.checked(song, raw, request)
        self.assertEqual(tab.project_score(after, raw).patterns, tab.project_score(expected, raw).patterns)
        song, raw = self.fixture()
        # Splitting B at the prospective destination would require occupied
        # destination reuse, beyond the fresh-cohort measurements.
        beats = song['score']['patterns']['A']['beats']
        beats[1]['written'] = dict(value=8, dots=0, tuplet=[1, 1])
        beats.insert(2, beat('b2', [3, 2], [note('b2-note', 67, 1, 3)], 8))
        self.checked(song, raw, self.request(song, length=Fraction(3, 2)), 'sounding move destination')
        song, raw = self.fixture()
        after,_ = self.checked(song, raw, self.request(song, length=Fraction(5, 4)))
        self.assertEqual(Fraction(*tab._beat(after['score'], 'A', 'b')['at']), Fraction(5, 4))
        self.assertEqual(tab.duration_quarters(tab._beat(after['score'], 'A', 'b')['written']), Fraction(5, 4))
        tab.project_score(after, raw)


class TestPlacePeerFitCommand(unittest.TestCase):
    request = TestPlaceFitCommand.request
    checked = TestPlaceFitCommand.checked

    def fixture(self, alternate=False, voice=0):
        song, raw = TestPlaceFitCommand().fixture()
        active = song['score']['patterns']['A']['beats']
        lengths = [Fraction(1, 2), Fraction(1, 2), Fraction(1), Fraction(2)] if alternate else [Fraction(1)] * 4
        at = Fraction(0)
        for record, length in zip(active, lengths):
            record.update(at=tab._pair(at), written=tab._written_for(length), voice=voice)
            at += length
        requested = lengths[0] + lengths[1] / 2
        rest_start = lengths[0] + lengths[1]
        peers = []
        for identity, at, length, notes in (
                ('prefix', Fraction(0), requested, []),
                ('peer', requested, rest_start - requested, [note('peer-note', 59, 2, 0)]),
                ('suffix', rest_start, 4 - rest_start, [])):
            record = beat(identity, tab._pair(at), notes, voice=1 - voice)
            record['written'] = tab._written_for(length)
            peers.append(record)
        active.extend(peers)
        return song, raw, requested

    def test_retained_peer_callbacks_and_all_original_peer_records(self):
        for mode in ('tg_duration', 'tg_insert'):
            with self.subTest(mode=mode):
                song, raw, length = self.fixture()
                candidate, result = self.checked(song, raw, self.request(song, mode, length))
                before = {b['id']: b for b in song['score']['patterns']['A']['beats']}
                after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
                self.assertEqual(set(after), set(before) - {'r'})
                for identity in ('prefix', 'peer', 'suffix'):
                    self.assertEqual(after[identity], before[identity])
                for identity in ('b', 'c'):
                    self.assertEqual(after[identity]['notes'], before[identity]['notes'])
                    self.assertEqual(after[identity]['written'], before[identity]['written'])
                self.assertEqual(after['b']['at'], [3, 2])
                self.assertEqual(after['c']['at'], [5, 2] if mode == 'tg_duration' else [3, 1])
                self.assertEqual(result['fit']['outcome'], 'shifted')
                self.assertEqual(result['selection']['beats'], ['a'])
                events = [(e['type'], Fraction(*e['at']) * 960, e['pitch'])
                          for e in tab.playback_plan(candidate, raw)['events']
                          if e['id'].startswith('oa/') and e['type'] in ('note_on', 'note_off')]
                gates = [(64, 0, 1440), (66, 1440, 2400), (59, 1440, 1920),
                         (68, 2400, 3360) if mode == 'tg_duration' else (68, 2880, 3840)]
                if mode == 'tg_insert':
                    gates.append((59, 0, 1440))
                expected = [(kind, at, pitch) for pitch, start, end in gates
                            for kind, at in (('note_on', start), ('note_off', end))]
                self.assertEqual(sorted(events), sorted(expected))
                self.assertEqual(candidate['patterns'], song['patterns'])
                self.assertEqual(candidate['score']['patterns']['B'], song['score']['patterns']['B'])

    def test_relationships_support_other_lengths_voice_and_flat_record_order(self):
        for voice in (0, 1):
            for mode in ('tg_duration', 'tg_insert'):
                with self.subTest(voice=voice, mode=mode):
                    song, raw, length = self.fixture(True, voice)
                    request = self.request(song, mode, length)
                    expected, _ = self.checked(song, raw, request)
                    song['score']['patterns']['A']['beats'].reverse()
                    candidate, _ = self.checked(song, raw, request)
                    after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
                    self.assertEqual(after, {b['id']: b for b in expected['score']['patterns']['A']['beats']})
                    self.assertEqual(after['b']['at'], [3, 4])
                    self.assertEqual(after['c']['at'], [5, 4] if mode == 'tg_duration' else [2, 1])
                    for peer in song['score']['patterns']['A']['beats']:
                        if peer.get('voice', 0) != voice:
                            self.assertEqual(after[peer['id']], peer)

    def test_unsupported_topology_annotations_lane_technique_and_raw_refuse(self):
        for case, reason in (('incomplete', 'supported peer-only topology'),
                             ('occupied', 'sounding move destination'),
                             ('peer-move', 'supported peer-only topology'),
                             ('prefix', 'annotated cohort'), ('peer', None),
                             ('suffix', 'annotated cohort'), ('lane', 'occupied by the other voice'),
                             ('technique', None), ('raw', 'raw note/release conflicts'),
                             ('normalization', 'change another beat or shared annotation')):
            with self.subTest(case=case):
                song, raw, length = self.fixture()
                beats = song['score']['patterns']['A']['beats']
                by_id = {b['id']: b for b in beats}
                if case == 'incomplete':
                    beats.remove(by_id['prefix'])
                elif case == 'occupied':
                    by_id['b']['written'] = tab._written_for(Fraction(1, 2))
                    beats.append(beat('extra', [3, 2], [note('extra-note', 67, 1, 3)], 8))
                elif case == 'peer-move':
                    by_id['prefix']['written'] = tab._written_for(Fraction(7, 4))
                    by_id['peer']['at'] = [7, 4]
                    by_id['peer']['written'] = tab._written_for(Fraction(1, 4))
                elif case in ('prefix', 'peer', 'suffix'):
                    by_id[case]['text'] = 'retain this'
                elif case == 'lane':
                    by_id['peer']['notes'][0].update(pitch=66, string=1, fret=2)
                elif case == 'technique':
                    by_id['peer']['notes'][0]['ghost'] = True
                elif case == 'normalization':
                    by_id['prefix']['chord'] = None
                else:
                    raw[0].rows[30][0] = Cell(note=70, instrument=1)
                if case in ('incomplete', 'peer-move', 'peer'):
                    after,_ = self.checked(song, raw, self.request(song, length=length))
                    comparable=lambda b:{k:v for k,v in b.items() if case!='peer' or k!='text'}
                    self.assertEqual([comparable(b) for b in after['score']['patterns']['A']['beats'] if b['voice'] == 1],
                                     [comparable(b) for b in beats if b['voice'] == 1])
                    if case=='peer':
                        group=[b for b in after['score']['patterns']['A']['beats'] if b['at']==by_id['peer']['at']]
                        self.assertEqual([b['text'] for b in group if b.get('text')],['retain this'])
                    tab.project_score(after, raw)
                else:
                    self.checked(song, raw, self.request(song, length=length), reason)

    def test_later_shared_tie_and_unequal_bounds_refuse(self):
        for case in ('tie', 'bounds'):
            song, raw, length = self.fixture()
            song['orders'].append('A')
            song['score']['order_ids'].append('oa2')
            if case == 'tie':
                beats = song['score']['patterns']['A']['beats']
                beats[1]['notes'][0].update(pitch=64, fret=0)
                song['score']['ties'] = [{'from': dict(occurrence='oa2', note='a-note'),
                                          'to': dict(occurrence='oa2', note='b-note')}]
                reason = 'incident tied'
            else:
                song['score']['measures'] = [
                    dict(id='first', meter=[4, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                                    'to': dict(occurrence='oa', at=[4, 1])}),
                    dict(id='later', meter=[3, 4], **{'from': dict(occurrence='oa2', at=[0, 1]),
                                                    'to': dict(occurrence='oa2', at=[3, 1])})]
                reason = 'different measure bounds'
            with self.subTest(case=case):
                self.checked(song, raw, self.request(song, 'tg_insert' if case == 'tie' else 'tg_duration',
                                                    length=length), reason)


class TestTiedDurationCommand(unittest.TestCase):
    checked = TestPlaceFitCommand.checked

    def request(self, song, pattern, identity, written, fit=False):
        placed = copy.deepcopy(tab._beat(song['score'], pattern, identity))
        placed['written'] = written
        return dict(action='place', occurrence='o' + pattern.lower(), beat=placed,
                    **({'fit': 'tg_duration'} if fit else {}))

    def test_cross_bar_continuation_values_dots_tuplets_keep_one_attack(self):
        for value, dots, tuplet in ((4, 0, [1, 1]), (16, 0, [1, 1]), (32, 0, [1, 1]),
                                    (8, 1, [1, 1]), (8, 0, [3, 2])):
            for fit in (False, True):
                with self.subTest(value=value, dots=dots, tuplet=tuplet, fit=fit):
                    song, raw = fixture()
                    written = dict(value=value, dots=dots, tuplet=tuplet)
                    after, result = self.checked(song, raw, self.request(song, 'B', 'head', written, fit))
                    self.assertEqual(after['score']['ties'], song['score']['ties'])
                    self.assertEqual(result['removed_ties'], [])
                    self.assertEqual(result['selection']['beats'], ['head'])
                    self.assertEqual(after['score']['patterns']['A'], song['score']['patterns']['A'])
                    self.assertEqual(after['patterns'], song['patterns'])
                    events = [e for e in tab.playback_plan(after, raw)['events']
                              if e['type'] in ('note_on', 'note_off') and e['id'] == 'oa/tailn']
                    self.assertEqual([(e['type'], Fraction(*e['at'])) for e in events],
                                     [('note_on', Fraction(7, 2)),
                                      ('note_off', 4 + tab.duration_quarters(written))])
                    projected = tab.project_score(after, raw).patterns
                    self.assertIsNone(projected[1].rows[0][0].note)
                    if value == 32:
                        off = projected[1].rows[1][0]
                        self.assertEqual((off.note, off.effect, off.param), (NOTE_OFF, 19, 0xD1))

    def test_shortened_cross_bar_head_detaches_only_the_broken_edge(self):
        song, raw = fixture()
        after, result = self.checked(song, raw, self.request(song, 'A', 'tail',
                                      dict(value=16, dots=0, tuplet=[1, 1])))
        self.assertEqual(result['removed_ties'], song['score']['ties'])
        self.assertEqual(after['score']['ties'], [])
        self.assertEqual(after['score']['patterns']['B'], song['score']['patterns']['B'])
        projected = tab.project_score(after, raw).patterns
        self.assertEqual(projected[0].rows[45][0].note, NOTE_OFF)
        self.assertEqual(projected[1].rows[0][0].note, 64)
        self.assertEqual(projected[0].rows[0][1].effect, 24)

    def test_middle_segment_keeps_incoming_edge_and_detaches_outgoing(self):
        song, raw = TestPlaceFitCommand().fixture(True)
        beats = song['score']['patterns']['A']['beats']
        for b in beats[:3]:
            b['notes'][0].update(pitch=64, fret=0)
        edges = [{'from': dict(occurrence='oa', note=a + '-note'),
                  'to': dict(occurrence='oa', note=b + '-note')} for a, b in (('a', 'b'), ('b', 'c'))]
        song['score']['ties'] = edges
        after, result = self.checked(song, raw, self.request(song, 'A', 'b',
                                      dict(value=8, dots=0, tuplet=[1, 1])))
        self.assertEqual(after['score']['ties'], edges[:1])
        self.assertEqual(result['removed_ties'], edges[1:])
        projection = tab.project_score(after, raw)
        self.assertIsNone(projection.patterns[0].rows[12][0].note)
        self.assertEqual(projection.patterns[0].rows[18][0].note, NOTE_OFF)
        self.assertEqual(projection.patterns[0].rows[24][0].note, 64)

    def test_fit_moves_tied_continuation_with_head_and_keeps_boundary_edge(self):
        for dots in (0, 1):
            song, raw = TestPlaceFitCommand().fixture()
            beats = song['score']['patterns']['A']['beats']
            beats[1]['notes'][0].update(pitch=64, fret=0)
            song['score']['patterns']['B']['beats'] = [beat('tail', [0, 1], [note('tail-note', 68, 1, 4)])]
            song['score']['ties'] = [
                {'from': dict(occurrence='oa', note='a-note'), 'to': dict(occurrence='oa', note='b-note')},
                {'from': dict(occurrence='oa', note='c-note'), 'to': dict(occurrence='ob', note='tail-note')}]
            written = dict(value=4 if dots else 2, dots=dots, tuplet=[1, 1])
            after, result = self.checked(song, raw, self.request(song, 'A', 'a', written, True))
            self.assertEqual(result['fit']['outcome'], 'shifted')
            self.assertEqual(result['removed_ties'], [])
            self.assertEqual(after['score']['ties'], song['score']['ties'])
            self.assertEqual(Fraction(*tab._beat(after['score'], 'A', 'b')['at']),
                             tab.duration_quarters(written))
            projection = tab.project_score(after, raw)
            attacks = [(p, row) for p, pattern in enumerate(projection.patterns)
                       for row, cells in enumerate(pattern.rows) if cells[0].note in (64, 68)]
            self.assertEqual(attacks, [(0, 0), (0, 36)])

    def test_range_retains_original_ids_and_detaches_only_changed_edges(self):
        song, raw = fixture()
        selection = [dict(occurrence='oa', beats=['tail']), dict(occurrence='ob', beats=['head'])]
        request = dict(action='set_duration', track='guitar', voice=0, selection=selection,
                       written=dict(value=16, dots=0, tuplet=[1, 1]))
        after, result = self.checked(song, raw, request)
        for original, selected in zip(selection, result['selection']['range']):
            self.assertTrue(set(original['beats']) <= set(selected['beats']))
        self.assertEqual(result['removed_ties'], song['score']['ties'])
        for name, identity in (('A', 'tail'), ('B', 'head')):
            self.assertEqual(tab._beat(after['score'], name, identity)['written'], request['written'])
        self.assertEqual([b for b in after['score']['patterns']['A']['beats'] if b['track'] == 'bass'],
                         [b for b in song['score']['patterns']['A']['beats'] if b['track'] == 'bass'])
        tab.project_score(after, raw)

    def test_overflow_raw_collision_and_unsupported_tick_remain_atomic(self):
        song, raw = fixture()
        self.checked(song, raw, self.request(song, 'A', 'tail', dict(value=4)), 'pattern boundary')
        raw[1].rows[9][0] = Cell(note=66, instrument=1)
        self.checked(song, raw, self.request(song, 'B', 'head', dict(value=4)), 'raw note/release conflicts')
        raw[1].rows[9][0] = Cell()
        before = copy.deepcopy((song, raw))
        after, _ = self.checked(song, raw, self.request(song, 'B', 'head', dict(value=64)))
        with self.assertRaisesRegex(ValueError, 'not representable'):
            tab.project_score(after, raw)
        self.assertEqual((song, raw), before)

    def test_no_space_fit_keeps_tied_source_and_insert_still_refuses(self):
        song, raw = TestPlaceFitCommand().fixture(True)
        beats = song['score']['patterns']['A']['beats']
        beats[1]['notes'][0].update(pitch=64, fret=0)
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='a-note'),
                                  'to': dict(occurrence='oa', note='b-note')}]
        request = TestPlaceFitCommand().request(song, length=Fraction(5, 2))
        after, result = self.checked(song, raw, request)
        self.assertEqual(after, song)
        self.assertEqual(result['fit']['outcome'], 'unchanged')
        self.assertEqual(result['removed_ties'], [])
        self.checked(song, raw, TestPlaceFitCommand().request(song, 'tg_insert'), 'incident tied')


class TestEverydayRhythmCommand(unittest.TestCase):
    checked = TestPlaceFitCommand.checked

    def fixture(self):
        song, raw = fixture()
        song['score']['ties'] = []
        for name in ('A', 'B'):
            song['score']['patterns'][name]['beats'] = [
                beat('a', [0, 1], [note('an', 64, 1, 0)]), beat('r1', [1, 1], []),
                beat('b', [2, 1], [note('bn', 66, 1, 2)]), beat('r3', [3, 1], [])]
        song['score']['patterns']['A']['beats'].append(beat('peer', [0, 1], [note('pn', 59, 2, 0)], 1, voice=1))
        selection = [dict(occurrence='o' + name.lower(), beats=[b['id'] for b in song['score']['patterns'][name]['beats']])
                     for name in ('A', 'B')]
        return song, raw, dict(action='set_duration', track='guitar', voice=0, selection=selection,
                               written=dict(value=2, dots=0, tuplet=[1, 1]))

    def test_selected_rests_consumed_and_sequence_remains_a_qualified_phrase(self):
        for fit in (None, 'tg_duration'):
            song, raw, request = self.fixture()
            if fit:
                request['fit'] = fit
            first, report = self.checked(song, raw, request)
            self.assertEqual(len(report['consumed_rests']), 4)
            self.assertEqual(report['selection']['range'], [dict(occurrence='oa', beats=['a', 'peer', 'b']),
                                                           dict(occurrence='ob', beats=['a', 'b'])])
            source = first
            for value, dots, tuplet in ((4, 0, [1, 1]), (4, 1, [1, 1]), (4, 0, [3, 2]), (4, 0, [1, 1])):
                request.update(selection=report['selection']['range'], written=dict(value=value, dots=dots, tuplet=tuplet))
                source, report = self.checked(source, raw, request)
                # Every next command can use the returned phrase as-is.
                tab._score_range(source, raw, dict(request, action='transpose', selection=report['selection']['range']))
                tab.project_score(source, raw)
                self.assertEqual(tab._beat(source['score'], 'A', 'peer'), tab._beat(song['score'], 'A', 'peer'))

    def test_rebuilt_selected_rest_is_not_edited_twice_in_one_command(self):
        song, raw, request = self.fixture()
        request.update(fit='tg_duration', written=dict(value=4, dots=1, tuplet=[1, 1]))
        after, report = self.checked(song, raw, request)
        self.assertEqual(report['outcomes'], ['exact', 'rebuilt', 'exact', 'rebuilt'] * 2)
        self.assertEqual(report['consumed_rests'], [])
        for name in ('A', 'B'):
            beats = {b['id']: b for b in after['score']['patterns'][name]['beats']}
            self.assertEqual([beats[b]['at'] for b in ('a', 'b')], [[0, 1], [2, 1]])
            self.assertEqual([beats[b]['written'] for b in ('a', 'b')], [request['written']] * 2)
            self.assertEqual([beats[b]['at'] for b in ('r1', 'r3')], [[3, 2], [7, 2]])
            self.assertTrue(all(beats[b]['written']['value'] == 8 for b in ('r1', 'r3')))

    def test_partial_fit_multirest_fill_and_unaffected_peer_topologies(self):
        for kind in ('whole-note', 'whole-rest', 'split', 'none'):
            song, raw = TestPlaceFitCommand().fixture()
            beats = song['score']['patterns']['A']['beats']
            peers = []
            if kind.startswith('whole'):
                peers = [beat('peer', [0, 1], [note('pn', 40, 6, 0)] if kind == 'whole-note' else [], 1, voice=1)]
            elif kind == 'split':
                peers = [beat('pr1', [0, 1], [], 2, voice=1),
                         beat('peer', [2, 1], [note('pn', 40, 6, 0)], voice=1),
                         beat('pr2', [3, 1], [], voice=1)]
            beats.extend(peers)
            request = TestPlaceFitCommand().request(song)
            request['beat']['written'] = dict(value=4, dots=2, tuplet=[1, 1])
            after, report = self.checked(song, raw, request)
            self.assertEqual(report['fit']['outcome'], 'shifted')
            final = after['score']['patterns']['A']['beats']
            self.assertEqual([b for b in final if b['voice'] == 1], peers)
            self.assertEqual(tab._beat(after['score'], 'A', 'b')['at'], [7, 4])
            self.assertEqual(tab._beat(after['score'], 'A', 'b')['written']['value'], 16)
            self.assertEqual(sorted(Fraction(*b['at']) for b in final if b['voice'] == 0 and not b['notes']),
                             [Fraction(2), Fraction(9, 4), Fraction(5, 2), Fraction(11, 4)])
            tab.project_score(after, raw)

    def test_single_caret_and_mixed_bar_fallback_are_consistent(self):
        song, raw, request = self.fixture()
        song['score']['patterns']['B']['beats'] = [beat(f'b{i}', [i, 1], [note(f'n{i}', 64 + i, 1, i)])
                                                  for i in range(4)]
        request['selection'][1]['beats'] = [f'b{i}' for i in range(4)]
        for fit in (None, 'tg_duration'):
            trial = dict(request, **({'fit': fit} if fit else {}))
            after, report = self.checked(song, raw, trial)
            self.assertEqual(after['score']['patterns']['B'], song['score']['patterns']['B'])
            self.assertEqual(len(report['kept_durations']), 4)
            self.assertEqual(report['kept_durations'][-1]['reason'], 'bar_end')
            local = dict(action='set_duration', occurrence='ob', track='guitar', voice=0, beats=['b3'], written=trial['written'])
            same, result = self.checked(song, raw, local)
            self.assertEqual(same, song)
            self.assertEqual(result['selection']['beats'], ['b3'])
            self.assertEqual(result['kept_durations'][0]['reason'], 'bar_end')

    def test_moved_range_endpoint_includes_new_intervening_peer(self):
        song, raw = TestPlaceFitCommand().fixture()
        beats = song['score']['patterns']['A']['beats']
        beats.append(beat('peer', [3, 2], [note('pn', 59, 2, 0)], 8, voice=1))
        request = dict(action='set_duration', track='guitar', voice=0, selection=[dict(occurrence='oa', beats=['a', 'b'])],
                       written=dict(value=2, dots=0, tuplet=[1, 1]), fit='tg_duration')
        after, report = self.checked(song, raw, request)
        self.assertEqual(tab._beat(after['score'], 'A', 'b')['at'], [2, 1])
        self.assertIn('peer', report['selection']['range'][0]['beats'])
        tab._score_range(after, raw, dict(request, action='transpose', selection=report['selection']['range']))

    def test_real_conflicts_still_refuse_without_partial_phrase_mutation(self):
        for kind in ('annotation', 'raw'):
            song, raw, request = self.fixture()
            if kind == 'annotation':
                tab._beat(song['score'], 'B', 'r1')['text'] = 'retain this rest'
                reason = 'annotated rest'
            else:
                raw[1].rows[18][0] = Cell(note=70, instrument=1)
                reason = 'raw note/release conflicts'
            self.checked(song, raw, request, reason)

    def test_local_multi_selection_never_adopts_another_voice_rest(self):
        song, raw = TestPlaceFitCommand().fixture()
        song['score']['patterns']['A']['beats'].append(beat('peer', [0, 1], [], 1, voice=1))
        request = dict(action='set_duration', occurrence='oa', track='guitar', voice=0, beats=['a', 'b'],
                       written=dict(value=8, dots=0, tuplet=[1, 1]))
        after, report = self.checked(song, raw, request)
        self.assertNotIn('peer', report['selection']['beats'])
        self.checked(after, raw, dict(request, beats=report['selection']['beats'],
                                    written=dict(value=4, dots=0, tuplet=[1, 1])))

    def test_fit_implicit_gaps_equal_explicit_silence_and_noop_preserves_source(self):
        for trailing in (False, True):
            for length in (Fraction(3, 2), Fraction(2)):
                explicit, raw = TestPlaceFitCommand().fixture(trailing)
                request = TestPlaceFitCommand().request(explicit, length=length)
                expected, _ = self.checked(explicit, raw, request)
                implicit = copy.deepcopy(explicit)
                implicit['score']['patterns']['A']['beats'] = [b for b in implicit['score']['patterns']['A']['beats'] if b['notes']]
                after, _ = self.checked(implicit, raw, request)
                self.assertEqual(tab.project_score(after, raw).patterns, tab.project_score(expected, raw).patterns)
        # A half-quarter gap cannot absorb a whole quarter of growth. The
        # temporary explicit silence must not turn this no-op into a save.
        song, raw = TestPlaceFitCommand().fixture(True)
        song['score']['patterns']['A']['beats'] = [b for b in song['score']['patterns']['A']['beats'] if b['notes']]
        tab._beat(song['score'], 'A', 'c')['written'] = dict(value=4, dots=1, tuplet=[1, 1])
        after, result = self.checked(song, raw, TestPlaceFitCommand().request(song))
        self.assertEqual(after, song)
        self.assertEqual(result['fit']['outcome'], 'unchanged')
        # The gap may contain unrelated tracker material: moving through it
        # still cannot overwrite a raw attack or command.
        song, raw = TestPlaceFitCommand().fixture()
        song['score']['patterns']['A']['beats'] = [b for b in song['score']['patterns']['A']['beats'] if b['notes']]
        raw[0].rows[24][0] = Cell(note=70, instrument=1)
        self.checked(song, raw, TestPlaceFitCommand().request(song), 'raw note/release conflicts')


class TestSetDurationRangeCommand(unittest.TestCase):
    """TGSetDurationAction on a beat range: each beat in time order, as one candidate."""
    checked = TestPlaceFitCommand.checked

    def request(self, ids, value, fit=False, track='guitar', voice=0):
        return dict(action='set_duration', occurrence='oa', track=track, voice=voice, beats=ids,
                    written=dict(value=value, dots=0, tuplet=[1, 1]), **({'fit': 'tg_duration'} if fit else {}))

    def sequential(self, song, raw, ids, value, fit):
        """The same edits as separate single-beat commands, in time order."""
        candidate = song
        for identity in ids:
            placed = copy.deepcopy(tab._beat(candidate['score'], 'A', identity))
            placed['written'] = dict(value=value, dots=0, tuplet=[1, 1])
            candidate, _ = tab.score_command(candidate, raw, dict(
                action='place', occurrence='oa', beat=placed, **({'fit': 'tg_duration'} if fit else {})))
        return candidate

    def test_range_equals_single_beat_commands_in_time_order(self):
        for ids, value, fit in ((['b', 'a'], 8, False), (['a', 'b'], 2, True), (['a', 'b', 'c'], 8, True)):
            with self.subTest(ids=ids, value=value, fit=fit):
                song, raw = TestPlaceFitCommand().fixture()
                candidate, result = self.checked(song, raw, self.request(ids, value, fit))
                order = sorted(ids, key=lambda i: Fraction(*tab._beat(song['score'], 'A', i)['at']))
                self.assertEqual(candidate, self.sequential(song, raw, order, value, fit))
                self.assertNotEqual(candidate, song)
                self.assertEqual(len(result['outcomes']), len(ids))
                self.assertTrue(set(ids) <= set(result['selection']['beats']))
                after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
                for identity in ids:
                    self.assertEqual(after[identity]['notes'], tab._beat(song['score'], 'A', identity)['notes'])
                self.assertEqual(candidate['patterns'], song['patterns'])

    def test_strict_shrink_keeps_onsets_and_any_refusal_writes_nothing(self):
        song, raw = TestPlaceFitCommand().fixture()
        candidate, _ = self.checked(song, raw, self.request(['a', 'b'], 8))
        after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
        self.assertEqual([(after[i]['at'], after[i]['written']['value']) for i in ('a', 'b')], [([0, 1], 8), ([1, 1], 8)])
        self.assertEqual(after['c'], tab._beat(song['score'], 'A', 'c'))
        # A cannot grow without Fit, but B consumes the following rest in the same transaction.
        after,result = self.checked(song, raw, self.request(['a', 'b'], 2))
        self.assertEqual(tab._beat(after['score'], 'A', 'a')['written']['value'], 4)
        self.assertEqual(tab._beat(after['score'], 'A', 'b')['written']['value'], 2)
        self.assertEqual([r['reason'] for r in result['kept_durations']], ['no_space'])

    def test_selection_must_be_one_track_and_voice(self):
        song, raw = TestPlaceFitCommand().fixture()
        song['score']['patterns']['A']['beats'].append(beat('v1', [0, 1], [note('v1-note', 59, 2, 0)], voice=1))
        for request, error in (
                (self.request(['a', 'v1'], 8), 'selected track and voice'),
                (self.request(['a', 'a'], 8), 'distinct'),
                (self.request([], 8), 'distinct'),
                (dict(self.request(['a'], 8), fit='tg_insert'), 'fit'),
                (dict(self.request(['a'], 8), extra=1), 'unsupported'),
                (self.request(['a'], 3), 'power of two')):
            with self.subTest(error=error):
                self.checked(song, raw, request, error)

    def test_unchanged_range_returns_the_same_song(self):
        song, raw = TestPlaceFitCommand().fixture()
        candidate, result = self.checked(song, raw, self.request(['a', 'b'], 4, True))
        self.assertEqual(candidate, song)
        self.assertEqual(result['outcomes'], ['unchanged', 'unchanged'])


class TestRemoveUnusedVoiceCommand(unittest.TestCase):
    """TGRemoveUnusedVoiceAction: the last voice that is empty or a rest at every selected onset loses its
    rests in each selected measure where it has no note."""
    checked = TestPlaceFitCommand.checked

    def fixture(self, voice1=('rest', 'rest')):
        song, raw = TestPlaceFitCommand().fixture()
        beats = song['score']['patterns']['A']['beats']
        for i, kind in enumerate(voice1):
            notes = [note(f'v1n{i}', 59, 2, 0)] if kind == 'note' else []
            beats.append(beat(f'v1-{i}', [2 * i, 1], notes, value=2, voice=1))
        return song, raw

    def request(self, ids, track='guitar'):
        return dict(action='remove_unused_voice', occurrence='oa', track=track, beats=ids)

    def ids(self, song):
        return {b['id'] for b in song['score']['patterns']['A']['beats']}

    def test_rest_only_second_voice_is_removed_and_first_voice_kept(self):
        for selection in (['a'], ['a', 'c'], ['r']):
            with self.subTest(selection=selection):
                song, raw = self.fixture()
                candidate, result = self.checked(song, raw, self.request(selection))
                self.assertEqual((result['voice'], sorted(result['removed'])), (1, ['v1-0', 'v1-1']))
                self.assertEqual(self.ids(candidate), self.ids(song) - {'v1-0', 'v1-1'})
                voice0 = [b for b in song['score']['patterns']['A']['beats'] if b['voice'] == 0]
                self.assertEqual([b for b in candidate['score']['patterns']['A']['beats']], voice0)
                self.assertEqual(candidate['patterns'], song['patterns'])

    def test_a_note_anywhere_in_the_measure_keeps_the_voice(self):
        song, raw = self.fixture(('rest', 'note'))
        candidate, result = self.checked(song, raw, self.request(['a']))
        self.assertEqual((candidate, result['voice'], result['removed']), (song, 1, []))

    def test_both_voices_used_at_the_selection_changes_nothing(self):
        song, raw = self.fixture(('note', 'rest'))
        candidate, result = self.checked(song, raw, self.request(['a']))
        self.assertEqual((candidate, result['voice'], result['removed']), (song, None, []))

    def test_refusals(self):
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'][-1]['text'] = 'keep me'
        self.checked(song, raw, self.request(['a']), 'annotation')
        song, raw = self.fixture()
        for request, error in ((self.request([]), 'distinct'), (self.request(['a', 'a']), 'distinct'),
                               (dict(self.request(['a']), occurrence='nope'), 'occurrence'),
                               (dict(self.request(['a']), extra=1), 'unsupported'),
                               (self.request(['a'], track='other'), 'selected track')):
            with self.subTest(error=error):
                self.checked(song, raw, request, error)


class TestCleanBeatCommand(unittest.TestCase):
    """TGCleanBeatAction: both voices at each selected onset become rests and lose text/chord/strokes."""
    checked = TestPlaceFitCommand.checked

    def fixture(self):
        song, raw = TestPlaceFitCommand().fixture()
        beats = song['score']['patterns']['A']['beats']
        next(b for b in beats if b['id'] == 'a')['text'] = 'clean me'
        beats.append(beat('v1', [0, 1], [note('v1-note', 59, 2, 0)], voice=1))
        return song, raw

    def request(self, ids, track='guitar'):
        return dict(action='clean_beat', occurrence='oa', track=track, beats=ids)

    def test_both_voices_at_the_onset_become_plain_rests(self):
        for ids in (['a'], ['v1'], ['a', 'c']):
            with self.subTest(ids=ids):
                song, raw = self.fixture()
                candidate, result = self.checked(song, raw, self.request(ids))
                before = {b['id']: b for b in song['score']['patterns']['A']['beats']}
                after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
                expected = {'a', 'v1'} | ({'c'} if 'c' in ids else set())
                self.assertEqual(set(result['cleaned']), expected)
                self.assertEqual(set(after), set(before))
                for identity, record in after.items():
                    if identity in expected:
                        self.assertEqual(record, {k: v for k, v in before[identity].items() if k != 'text'} | {'notes': []})
                    else:
                        self.assertEqual(record, before[identity])
                self.assertEqual(candidate['patterns'], song['patterns'])

    def test_rests_already_clean_change_nothing_and_ties_refuse(self):
        song, raw = TestPlaceFitCommand().fixture()
        candidate, result = self.checked(song, raw, self.request(['r']))
        self.assertEqual((candidate, result['cleaned']), (song, ['r']))
        song, raw = self.fixture()
        b = next(x for x in song['score']['patterns']['A']['beats'] if x['id'] == 'b')
        b['notes'][0].update(pitch=64, fret=0)
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='a-note'), 'to': dict(occurrence='oa', note='b-note')}]
        self.checked(song, raw, self.request(['a']), 'tied')
        for request, error in ((self.request([]), 'distinct'), (self.request(['a'], track='other'), 'selected track'),
                               (dict(self.request(['a']), extra=1), 'unsupported')):
            with self.subTest(error=error):
                self.checked(song, raw, request, error)


class TestRetuneCommand(unittest.TestCase):
    """TGChangeTrackTuningAction: a uniform change keeps strings, any other reallocates; pitch is kept unless
    keep='frets' asks for a transposition; what TG would drop refuses."""
    checked = TestPlaceFitCommand.checked

    def fixture(self, low=True):
        song, raw = fixture()
        beats = song['score']['patterns']['A']['beats']
        next(b for b in beats if b['id'] == 't1')['chord'] = dict(name='E', first_fret=0, frets=[0, -1, -1, -1, -1, -1])
        if low:
            beats.append(beat('low', [3, 1], [dict(note('lown', 41, 6, 1), spelling=dict(step='F', alter=0))], 8))
        return song, raw

    def request(self, tuning, **extra):
        return dict(action='retune', track='guitar', tuning=tuning, **extra)

    def positions(self, song):
        return {n['id']: (n['string'], n['fret'], n['pitch']) for p in song['score']['patterns'].values()
                for b in p['beats'] if b['track'] == 'guitar' for n in b['notes']}

    def test_capo_keeps_frets_and_raises_the_sound_as_tuxguitars_offset(self):
        song, raw = self.fixture()
        tuning = song['score']['tracks']['guitar']['tuning']
        candidate, result = self.checked(song, raw, self.request(tuning, capo=2))   # default keep='pitch'
        before, after = self.positions(song), self.positions(candidate)
        self.assertEqual(after, {k: (s, f, p + 2) for k, (s, f, p) in before.items()})
        self.assertEqual(result['moved'], [])
        self.assertEqual(len(result['repitched']), len(before))
        guitar = set(before)
        pitches = lambda s: sorted(e['pitch'] for e in tab.playback_plan(s, raw)['events']
                                   if e['type'] == 'note_on' and e['id'].rsplit('/', 1)[-1] in guitar)
        self.assertEqual(pitches(candidate), [p + 2 for p in pitches(song)])

    def test_uniform_change_keeps_strings_and_pitch_and_transposes_the_diagram(self):
        song, raw = self.fixture()
        candidate, result = self.checked(song, raw, self.request([63, 58, 54, 49, 44, 39]))
        before, after = self.positions(song), self.positions(candidate)
        self.assertEqual(after, {k: (s, f + 1, p) for k, (s, f, p) in before.items()})
        self.assertEqual(sorted(result['moved']), sorted(f'{n}/{k}' for n, p in song['score']['patterns'].items()
                                                        for b in p['beats'] if b['track'] == 'guitar'
                                                        for k in [x['id'] for x in b['notes']]))
        self.assertEqual((result['repitched'], result['chords_transposed']), ([], ['A/t1']))
        self.assertEqual(tab._beat(candidate['score'], 'A', 't1')['chord'],
                         dict(name='', first_fret=0, frets=[1, -1, -1, -1, -1, -1]))
        self.assertEqual(candidate['score']['tracks']['bass'], song['score']['tracks']['bass'])
        self.assertEqual((candidate['patterns'], candidate['score']['ties']), (song['patterns'], song['score']['ties']))

    def test_drop_d_reallocates_to_the_closest_string_and_removes_diagrams(self):
        song, raw = self.fixture()
        candidate, result = self.checked(song, raw, self.request([64, 59, 55, 50, 45, 38]))
        self.assertEqual(self.positions(candidate)['lown'], (6, 3, 41))
        self.assertEqual((result['moved'], result['repitched'], result['chords_removed']), (['A/lown'], [], ['A/t1']))
        self.assertNotIn('chord', tab._beat(candidate['score'], 'A', 't1'))
        self.assertEqual(tab._beat(candidate['score'], 'A', 'low')['notes'][0]['spelling'], dict(step='F', alter=0))

    def test_keep_frets_is_an_explicit_transposition(self):
        song, raw = self.fixture()
        candidate, result = self.checked(song, raw, self.request([64, 59, 55, 50, 45, 38], keep='frets'))
        self.assertEqual(self.positions(candidate)['lown'], (6, 1, 39))
        self.assertEqual((result['moved'], result['repitched'], result['spellings_cleared']), ([], ['A/lown'], ['A/lown']))
        self.assertNotIn('spelling', tab._beat(candidate['score'], 'A', 'low')['notes'][0])
        self.assertEqual(tab._beat(candidate['score'], 'A', 't1')['chord'], tab._beat(song['score'], 'A', 't1')['chord'])

    def test_string_count_changes_take_channels_and_unplaceable_notes_refuse(self):
        song, raw = self.fixture()
        del song['score']['tracks']['bass']
        song['score']['patterns']['A']['beats'] = [b for b in song['score']['patterns']['A']['beats'] if b['track'] != 'bass']
        candidate, result = self.checked(song, raw, self.request([64, 59, 55, 50, 45, 40, 35], channels=list(range(7))))
        self.assertEqual((self.positions(candidate), result['moved'], result['chords_removed']),
                         (self.positions(song), [], ['A/t1']))
        five = self.request([64, 59, 55, 50, 45], channels=list(range(5)))
        self.checked(song, raw, five, 'cannot place 1 note.*A/lown')
        self.checked(song, raw, self.request([64, 59, 55, 50, 45]), 'one module channel per string')
        song, raw = self.fixture(low=False)
        song['score']['patterns']['A']['beats'] = [b for b in song['score']['patterns']['A']['beats'] if b['track'] != 'bass']
        del song['score']['tracks']['bass']
        candidate, _ = self.checked(song, raw, five)
        self.assertEqual(self.positions(candidate), self.positions(song))
        self.assertEqual(candidate['score']['tracks']['guitar']['channels'], list(range(5)))

    def tie_fixture(self, blocked=False):
        song, raw = self.fixture(low=False)
        tail = tab._beat(song['score'], 'A', 'tail')
        tail['notes'] += [note('c1', 67, 2, 8), note('c2', 66, 3, 11)]
        if blocked:
            tab._beat(song['score'], 'B', 'head')['notes'].append(note('hz', 60, 2, 1))
        return song, raw

    def test_a_tie_keeps_one_string_or_refuses(self):
        song, raw = self.tie_fixture()
        candidate, result = self.checked(song, raw, self.request([65, 59, 55, 50, 45, 40]))
        after = self.positions(candidate)
        self.assertEqual([after[k][:2] for k in ('tailn', 'headn', 'c1', 'c2')], [(3, 9), (3, 9), (1, 2), (2, 7)])
        song, raw = self.tie_fixture(blocked=True)
        self.checked(song, raw, self.request([65, 59, 55, 50, 45, 40]), 'tied note B/headn off its string')

    def test_bounds_refusals_and_no_change(self):
        song, raw = self.fixture()
        candidate, result = self.checked(song, raw, self.request([64, 59, 55, 50, 45, 40]))
        self.assertIs(candidate, song)
        self.checked(song, raw, self.request([63, 58, 54, 49, 44, 39], max_fret=3), 'cannot place')
        for request, error in ((dict(self.request([64]), track='nope'), 'existing track'),
                               (self.request([64] * 6, keep='both'), 'keep'),
                               (self.request([64] * 26, channels=list(range(26))), '1..25'),
                               (self.request([64, 59, 55, 50, 45, 40], capo=25), 'capo'),
                               (dict(self.request([64]), extra=1), 'unsupported')):
            with self.subTest(error=error):
                self.checked(song, raw, request, error)
        song['score']['tracks']['bass'] = dict(tuning=[0], channels=[6], instrument=1, midi=dict(program=0, bank=128))
        song['score']['patterns']['A']['beats'] = [b for b in song['score']['patterns']['A']['beats'] if b['track'] != 'bass']
        self.checked(song, raw, dict(self.request([0, 0], channels=[6, 5]), track='bass'), 'drum-map')


class TestTransposeCommand(unittest.TestCase):
    """TGTransposeAction: semitones on a track or all tracks, whole track or one measure, transposeNote fingering."""
    checked = TestPlaceFitCommand.checked
    positions = TestRetuneCommand.positions

    def fixture(self):
        song, raw = TestRetuneCommand().fixture(low=False)
        tab._beat(song['score'], 'A', 'chord')['notes'][0]['spelling'] = dict(step='C', alter=0)
        return song, raw

    def request(self, semitones, **extra):
        return dict(action='transpose', semitones=semitones, track='guitar', **extra)

    def test_track_scope_keeps_strings_moves_pitch_and_diagram(self):
        song, raw = self.fixture()
        candidate, result = self.checked(song, raw, self.request(2))
        before = self.positions(song)
        self.assertEqual(self.positions(candidate), {k: (s, f + 2, p + 2) for k, (s, f, p) in before.items()})
        self.assertEqual((sorted(result['transposed']), result['moved']), (sorted(
            f"{'B' if k == 'headn' else 'A'}/{k}" for k in before), []))
        self.assertEqual(result['spellings_cleared'], ['A/c'])
        self.assertEqual(tab._beat(candidate['score'], 'A', 't1')['chord'], dict(name='', first_fret=0, frets=[2, -1, -1, -1, -1, -1]))
        self.assertEqual(tab._beat(candidate['score'], 'A', 'bass'), tab._beat(song['score'], 'A', 'bass'))
        self.assertEqual((candidate['patterns'], candidate['score']['ties']), (song['patterns'], song['score']['ties']))
        unchanged, _ = self.checked(song, raw, self.request(2, apply_to_chords=False))
        self.assertEqual(tab._beat(unchanged['score'], 'A', 't1')['chord'], tab._beat(song['score'], 'A', 't1')['chord'])

    def test_transpose_note_moves_strings_as_tuxguitar(self):
        song, raw = self.fixture()
        rest = tab._beat(song['score'], 'A', 'rest')
        rest['notes'] = [note('low', 57, 3, 2)]
        rest['notes'].append(note('high', 87, 2, 28))
        candidate, result = self.checked(song, raw, self.request(5, try_keep_strings=False))
        after = self.positions(candidate)
        self.assertEqual((after['low'], after['high']), ((2, 3, 62), (1, 28, 92)))
        candidate, result = self.checked(song, raw, self.request(5))
        after = self.positions(candidate)
        self.assertEqual((after['low'], after['high']), ((3, 7, 62), (1, 28, 92)))
        self.assertEqual(result['moved'], ['A/high'])
        rest['notes'] = [note('top', 92, 1, 28)]
        self.checked(song, raw, self.request(2), 'cannot place 1 note.*A/top')

    def test_measure_scope_all_tracks_shared_uses_and_ties(self):
        song, raw = self.fixture()
        self.checked(song, raw, self.request(1, scope='measure', occurrence='oa', at=[0, 1]), 'cuts the tie')
        song['score']['ties'] = []
        song['orders'].append('A')
        song['score']['order_ids'].append('oc')
        song['score']['tracks']['drums'] = dict(tuning=[0], channels=[5], instrument=1, midi=dict(program=0, bank=128))
        song['score']['tracks']['guitar']['channels'] = [0, 1, 2, 3, 4, 7]
        song['module']['channels'] = 8
        raw = [Pattern(p.name, [[Cell() for _ in range(8)] for _ in range(48)]) for p in raw]
        candidate, result = self.checked(song, raw, self.request(1, scope='measure', occurrence='oc', at=[1, 2],
                                                                all_tracks=True))
        self.assertEqual((result['tracks'], result['occurrences']), (['guitar', 'bass'], ['oa', 'oc']))
        self.assertEqual(tab._beat(candidate['score'], 'A', 'bass')['notes'][0]['pitch'], 41)
        self.assertEqual(candidate['score']['patterns']['B'], song['score']['patterns']['B'])

    def test_refusals_and_no_change(self):
        song, raw = self.fixture()
        candidate, _ = self.checked(song, raw, self.request(0))
        self.assertIs(candidate, song)
        for request, error in ((self.request(13), 'semitones'), (self.request(1, scope='song'), 'scope'),
                               (dict(self.request(1), track='nope'), 'context track'),
                               (self.request(1, all_tracks=1), 'boolean'),
                               (self.request(1, scope='measure', occurrence='zz', at=[0, 1]), 'played occurrence'),
                               (dict(self.request(1), extra=1), 'unsupported')):
            with self.subTest(error=error):
                self.checked(song, raw, request, error)


class TestInsertRestCommand(unittest.TestCase):
    """TGInsertRestBeatAction: moveVoicesPrecise inside the measure, or addSilence where the voice is empty."""
    checked = TestPlaceFitCommand.checked

    def request(self, at, voice=0, written=None):
        return dict(action='insert_rest', occurrence='oa', track='guitar', voice=voice, at=at, rest_id='inserted',
                    written=written or dict(value=4, dots=0, tuplet=[1, 1]))

    def test_moves_later_beats_and_drops_the_trailing_rest(self):
        song, raw = TestPlaceFitCommand().fixture(True)   # a 0, b 1, c 2, rest r 3 (quarters)
        candidate, result = self.checked(song, raw, self.request([1, 1]))
        after = {b['id']: b for b in candidate['score']['patterns']['A']['beats']}
        self.assertEqual({k: after[k]['at'] for k in ('a', 'b', 'c', 'inserted')},
                         {'a': [0, 1], 'b': [2, 1], 'c': [3, 1], 'inserted': [1, 1]})
        self.assertNotIn('r', after)
        self.assertEqual((after['inserted']['notes'], after['inserted']['written']), ([], after['b']['written']))
        self.assertEqual((result['moved'], result['dropped']), (['b', 'c'], ['r']))
        for identity in ('b', 'c'):
            self.assertEqual(after[identity]['notes'], tab._beat(song['score'], 'A', identity)['notes'])

    def test_a_note_that_would_leave_the_measure_refuses(self):
        song, raw = TestPlaceFitCommand().fixture()   # a 0, b 1, rest r 2, c 3: c would move past the bar
        self.checked(song, raw, self.request([1, 1]), 'full measure unchanged')

    def test_an_empty_voice_gets_a_rest_of_the_selected_duration(self):
        song, raw = TestPlaceFitCommand().fixture()
        candidate, _ = self.checked(song, raw, self.request([0, 1], voice=1, written=dict(value=8, dots=0, tuplet=[1, 1])))
        rest = next(b for b in candidate['score']['patterns']['A']['beats'] if b['id'] == 'inserted')
        self.assertEqual((rest['voice'], rest['at'], rest['written']['value'], rest['notes']), (1, [0, 1], 8, []))

    def test_refusals(self):
        song, raw = TestPlaceFitCommand().fixture(True)
        for request, error in ((dict(self.request([1, 1]), track='other'), 'existing track'),
                               (dict(self.request([1, 1]), occurrence='nope'), 'occurrence'),
                               (dict(self.request([1, 1]), extra=1), 'unsupported')):
            with self.subTest(error=error):
                self.checked(song, raw, request, error)


if __name__ == '__main__':
    unittest.main()
