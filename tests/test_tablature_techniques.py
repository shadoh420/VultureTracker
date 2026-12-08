"""Score techniques: strokes, voices, fade-in, chords, swing, grace, let-ring, repetition, harmonics, and dynamics."""
import copy
from fractions import Fraction
import json
import unittest

import yaml

from vulturetracker import tablature as tab
from vulturetracker.model import Cell, Pattern, Module, NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell
from tests import test_tablature_structure as _structure
from tests.test_tablature import beat, note, plan_fixture


class TestBeatStrokes(unittest.TestCase):
    def fixture(self, direction='down', value=4):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        chord = beat('chord', [0, 1], [
            dict(note(f's{s}', pitch, s, fret), velocity=95)
            for s, pitch, fret in ((1, 65, 1), (3, 58, 3), (6, 46, 6))])
        if direction:
            chord['stroke'] = dict(direction=direction, value=value)
        song['score']['patterns']['P0']['beats'] = [chord]
        return song, raw

    def ticks(self, song, raw):
        plan = tab.repeat_projection(song, raw)
        plan = plan.plan if plan else tab.playback_plan(song, raw)
        return {e['id']: (int(Fraction(*e['at']) * 960),
                          next(int(Fraction(*off['at']) * 960) for off in plan['events']
                               if off['type'] == 'note_off' and off['id'] == e['id']))
                for e in plan['events'] if e['type'] == 'note_on'}

    def test_direction_values_and_written_anchors(self):
        for direction in ('up', 'down'):
            for value in (4, 8, 16, 32, 64):
                song, raw = self.fixture(direction, value)
                before = copy.deepcopy(song)
                increment = (960 + value) // (2 * value)
                expected = dict(zip(('o0/s1', 'o0/s3', 'o0/s6'),
                    [(i * increment, 960) for i in (range(3) if direction == 'up' else (2, 1, 0))]))
                with self.subTest(direction=direction, value=value):
                    self.assertEqual(self.ticks(song, raw), expected)
                view = tab.authoring_view(song, raw)
                positions = [p for p in view['positions'] if p['kind'] == 'note']
                self.assertTrue(all(p['at'] == [0, 1] and p['end'] == [1, 1] for p in positions))
                self.assertEqual([int(Fraction(*p['sounding_start']) * 960) for p in positions],
                                 [expected[p['id']][0] for p in positions])
                self.assertEqual(song, before)
        with self.assertRaisesRegex(ValueError, 'stroke attack is not representable'):
            tab.project_score(song, raw)

    def test_shortest_voice_rest_dots_tuplet_and_sparse_normalization(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats.append(beat('rest', [0, 1], [], value=16, voice=1))
        before = copy.deepcopy(song)
        self.assertEqual(self.ticks(song, raw), {'o0/s1': (60, 960), 'o0/s3': (30, 960), 'o0/s6': (0, 960)})
        rests = [p for p in tab.authoring_view(song, raw)['positions'] if p['kind'] == 'beat' and p['rest']]
        self.assertEqual(rests[0]['stroke'], {'direction': 'down', 'value': 4})
        self.assertEqual(song, before)
        beats[1]['notes'] = [dict(note('other', 61, 2, 2), velocity=77)]
        self.assertEqual(self.ticks(song, raw), {
            'o0/s1': (90, 960), 'o0/s3': (30, 960), 'o0/s6': (0, 960), 'o0/other': (60, 240)})
        beats.pop()
        for written, expected in (
                (dict(value=4, dots=1), [(240, 1440), (120, 1440), (0, 1440)]),
                (dict(value=8, tuplet=[13, 8]), [(74, 295), (37, 295), (0, 295)])):
            beats[0]['written'] = written
            self.assertEqual(self.ticks(song, raw), dict(zip(('o0/s1', 'o0/s3', 'o0/s6'), expected)))

    def test_same_string_voices_share_delay_and_keep_distinct_contexts(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        other = beat('other', [0, 1], [dict(note('other', 66, 1, 2), velocity=77)], value=16, voice=1)
        beats.append(other)
        self.assertEqual(self.ticks(song, raw), {
            'o0/s1': (60, 960), 'o0/s3': (30, 960), 'o0/s6': (0, 960), 'o0/other': (60, 240)})
        on = [e for e in tab.playback_plan(song, raw)['events'] if e['type'] == 'note_on' and e['at'] == [1, 16]]
        self.assertEqual([e['id'] for e in on], ['o0/s1', 'o0/other'])
        self.assertEqual([e['ch'] for e in on], [0, 0])
        self.assertEqual([e['context'] for e in on], [1, 2])

    def test_tie_heads_only_consume_string_steps_and_rest_resets(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        later = copy.deepcopy(beats[0])
        later.update(id='later', at=[1, 1])
        for n in later['notes']:
            n['id'] += 'later'
        beats.append(later)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='s1')},
                                    to=dict(occurrence='o0', note='s1later'))]
        self.assertEqual(self.ticks(song, raw), {
            'o0/s1': (240, 1920), 'o0/s3': (120, 960), 'o0/s6': (0, 960),
            'o0/s3later': (1080, 1920), 'o0/s6later': (960, 1920)})
        song['score']['ties'] = []
        later.pop('stroke')
        later['at'] = [2, 1]
        beats.insert(1, beat('rest', [1, 1], []))
        ticks = self.ticks(song, raw)
        self.assertTrue(all(ticks[f'o0/s{s}later'] == (1920, 2880) for s in (1, 3, 6)))

    def test_dead_gate_exhaustion_and_staccato_precede_stroke(self):
        for effect, expected in (
                ('dead', [(240, 300), (120, 180), (0, 60)]),
                ('staccato', [(240, 480), (120, 480), (0, 480)])):
            song, raw = self.fixture()
            for n in song['score']['patterns']['P0']['beats'][0]['notes']:
                n[effect] = True
            self.assertEqual(self.ticks(song, raw), dict(zip(('o0/s1', 'o0/s3', 'o0/s6'), expected)))
        # The admitted value8 has delay60 on string3: equality retains all60 ticks.
        song, raw = self.fixture(value=8)
        for n in song['score']['patterns']['P0']['beats'][0]['notes']:
            n['dead'] = True
        self.assertEqual(self.ticks(song, raw)['o0/s3'], (60, 120))

    def test_grace_repetition_harmonics_and_context_preserve_delayed_head(self):
        song, raw = self.fixture()
        chord = song['score']['patterns']['P0']['beats'][0]
        for n in chord['notes']:
            n['grace'] = dict(fret=2, value=16, velocity=47, on_beat=True)
        ticks = self.ticks(song, raw)
        self.assertEqual([ticks[f'o0/s{s}/grace'] for s in (1, 3, 6)],
                         [(240, 480), (120, 360), (0, 240)])
        self.assertEqual([ticks[f'o0/s{s}'] for s in (1, 3, 6)], [(480, 960), (360, 960), (240, 960)])
        for n in chord['notes']:
            n['grace']['on_beat'] = False
            n['harmonic'] = dict(type='semi', data=0)
        chord['at'] = [1, 1]
        song['score']['patterns']['P0']['beats'].insert(0,
            beat('prior', [1, 2], [dict(note('prior3', 58, 3, 3), velocity=95),
                                  dict(note('prior6', 46, 6, 6), velocity=95)], value=8))
        plan = tab.playback_plan(song, raw)
        mains = [e for e in plan['events'] if e['type'] == 'note_on' and e['id'] == 'o0/s6']
        self.assertEqual(mains[0]['at'], [1, 1])
        self.assertEqual(len(mains[0]['layers']), 3)
        self.assertIn('context', mains[0])
        grace = next(e for e in plan['events'] if e['type'] == 'note_on' and e['id'] == 'o0/s6/grace')
        self.assertEqual(grace['source_id'], mains[0]['id'])
        self.assertEqual(grace['context'], mains[0]['context'])
        opened = [e for e in plan['events'] if e.get('context_open')]
        self.assertEqual([e['id'] for e in opened],
                         ['o0/prior3', 'o0/prior6', 'o0/s6/grace', 'o0/s3/grace'])
        self.assertEqual([e['context'] for e in opened], [1, 2, 3, 4])
        song, raw = self.fixture()
        for n in song['score']['patterns']['P0']['beats'][0]['notes']:
            n['tremolo_picking'] = dict(value=16)
        ticks = self.ticks(song, raw)
        self.assertEqual(ticks['o0/s1/pulse/0'], (240, 480))
        self.assertEqual(max(end for identity, (_, end) in ticks.items() if identity.startswith('o0/s1/')), 959)

    def test_swing_repeat_and_pick_are_independent(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats[0]['written']['value'] = 8
        later = copy.deepcopy(beats[0])
        later.update(id='second', at=[1, 2])
        for n in later['notes']:
            n['id'] += 'b'
        beats.append(later)
        song['score']['measures'][0].update(swing='eighth', repeat_close=1)
        result = self.ticks(song, raw)
        self.assertEqual([result[f'play_1/s{s}'] for s in (1, 3, 6)],
                         [(120, 640), (60, 640), (0, 640)])
        self.assertEqual([result[f'play_1/s{s}b'] for s in (1, 3, 6)],
                         [(760, 960), (700, 960), (640, 960)])
        self.assertEqual(result['play_2/s1'], (3960, 4480))
        for b in beats:
            b['pick_stroke'] = 'up'
        self.assertEqual(self.ticks(song, raw), result)
        song, raw = self.fixture(direction=None)
        plain = self.ticks(song, raw)
        song['score']['patterns']['P0']['beats'][0]['pick_stroke'] = 'down'
        self.assertEqual(self.ticks(song, raw), plain)

    def test_cohort_edits_clear_mirror_validate_and_remain_atomic(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats.append(beat('rest', [0, 1], [], value=16, voice=1))
        before = copy.deepcopy(song)
        changed = tab.apply_score_edit(song, dict(op='beat_set', pattern='P0',
            beat=dict(beats[1], stroke=dict(direction='up', value=32), pick_stroke='down')))
        altered = changed['score']['patterns']['P0']['beats']
        self.assertTrue(all(b['stroke'] == dict(direction='up', value=32) and b['pick_stroke'] == 'down' for b in altered))
        changed = tab.apply_score_edit(changed, dict(op='beat_set', pattern='P0',
            beat=dict(altered[1], stroke=None, pick_stroke=None)))
        self.assertTrue(all('stroke' not in b and 'pick_stroke' not in b for b in changed['score']['patterns']['P0']['beats']))
        # A normal edit of the sparse rest retains the shared metadata.
        changed = tab.apply_score_edit(song, dict(op='beat_set', pattern='P0',
            beat=dict(beats[1], written=dict(value=8))))
        self.assertTrue(all(b['stroke'] == beats[0]['stroke'] for b in changed['score']['patterns']['P0']['beats']))
        for field, value in (
                ('stroke', dict(direction='sideways', value=4)), ('stroke', dict(direction='up', value=2)),
                ('stroke', dict(direction='up', value=True)), ('pick_stroke', False)):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='beat_set', pattern='P0', beat=dict(beats[0], **{field: value})))
        beats[1]['stroke'] = dict(direction='up', value=4)
        with self.assertRaisesRegex(ValueError, 'conflicting stroke'):
            tab.validate_score(song)
        beats[1].pop('stroke')
        self.assertEqual(song, before)

    def test_copy_move_and_commands_preserve_sparse_cohort_metadata(self):
        from types import SimpleNamespace
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats[0]['pick_stroke'] = 'up'
        beats.append(beat('rest', [0, 1], [], value=16, voice=1))
        clip = tab.capture_score_clipboard(song, 'P0', ['rest'], 'o0')
        self.assertEqual(clip['beats'][0]['stroke'], beats[0]['stroke'])
        copied = tab.paste_score_clipboard(song, SimpleNamespace(patterns=raw), 0, 24, clip)
        self.assertEqual(copied['score']['patterns']['P0']['beats'][-1]['pick_stroke'], 'up')
        moved = tab.move_beat(song, SimpleNamespace(patterns=raw), 0, 'rest', 24)
        self.assertEqual(moved['score']['patterns']['P0']['beats'][1]['stroke'], beats[0]['stroke'])
        moved['score']['patterns']['P0']['beats'][1]['stroke']['direction'] = 'up'
        with self.assertRaisesRegex(ValueError, 'conflicting stroke/pick_stroke'):
            tab.move_beat(moved, SimpleNamespace(patterns=raw), 0, 'rest', 0)
        repeated, _ = tab.score_command(song, raw, dict(action='repeat', occurrence='o0',
            track='guitar', voice=0, beats=['chord']))
        new = [b for b in repeated['score']['patterns']['P0']['beats'] if b['id'] not in ('chord', 'rest')]
        self.assertTrue(new)
        self.assertTrue(all(b['stroke'] == beats[0]['stroke'] and b['pick_stroke'] == 'up' for b in new))

    def test_delayed_raw_and_inherited_source_refusals(self):
        song, raw = self.fixture()
        raw[0].rows[1][0] = Cell(effect=24, param=64)
        with self.assertRaisesRegex(ValueError, 'stroke delayed attack'):
            tab.playback_plan(song, raw)
        raw[0].rows[1][0] = Cell()
        song['score']['patterns']['P0']['beats'][0]['notes'][0]['instrument'] = 0
        with self.assertRaisesRegex(ValueError, 'delayed stroke.*explicit source'):
            tab.playback_plan(song, raw)
        song, raw = self.fixture()
        song['score']['patterns']['P0']['beats'][0]['notes'][0] = dict(id='bad', pitch=0)
        with self.assertRaisesRegex(ValueError, 'stroke needs resolved strings'):
            tab.playback_plan(song, raw)


class TestWrittenVoiceContexts(unittest.TestCase):
    def fixture(self, same_pitch=False):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        song['score']['patterns']['P0']['beats'] = [
            beat('long', [0, 1], [note('long', 64, 1, 0)], value=4),
            beat('short', [0, 1], [note('short', 64 if same_pitch else 66, 1, 0 if same_pitch else 2)],
                 value=16, voice=1)]
        return song, raw

    def selection(self, **extra):
        selected = dict(pattern=0, r0=0, r1=0, cols=[[0, ['note', 'instrument', 'volume']]],
                        occurrence='o0')
        selected.update(extra)
        return selected

    def test_plain_and_identical_heads_get_independent_contexts_and_gates(self):
        for same in (False, True):
            song, raw = self.fixture(same)
            before = copy.deepcopy((song, raw))
            plan = tab.playback_plan(song, raw)
            ons = [e for e in plan['events'] if e['type'] == 'note_on']
            self.assertEqual([e['id'] for e in ons], ['o0/long', 'o0/short'])
            self.assertEqual([e['context'] for e in ons], [1, 2])
            self.assertTrue(all(e['context_open'] and e['context_close'] and e['ch'] == 0 for e in ons))
            self.assertEqual([(e['id'], e['at']) for e in plan['events'] if e['type'] == 'note_off'],
                             [('o0/short', [1, 4]), ('o0/long', [1, 1])])
            self.assertEqual(len(tab.authoring_view(song, raw)['ownership']), 2)
            self.assertEqual((song, raw), before)
            with self.assertRaisesRegex(ValueError, 'overlapping notes require independent channels'):
                tab.project_score(song, raw)

    def test_staggered_overlap_and_same_voice_or_chord_refusal(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats[1]['at'] = [1, 2]
        plan = tab.playback_plan(song, raw)
        self.assertEqual([e['at'] for e in plan['events'] if e['type'] == 'note_on'], [[0, 1], [1, 2]])
        self.assertTrue(all('context' in e for e in plan['events'] if e['type'] == 'note_on'))
        beats[1]['voice'] = 0
        with self.assertRaisesRegex(ValueError, 'overlapping beats in the same voice'):
            tab.playback_plan(song, raw)
        beats.pop()
        beats[0]['notes'].append(dict(note('other_string', 60, 2, 1), channel=0))
        with self.assertRaisesRegex(ValueError, 'same voice require independent channels'):
            tab.playback_plan(song, raw)

    def test_sources_all_heads_after_off_and_unused_raw_are_guarded(self):
        song, raw = self.fixture()
        song['samples'][2] = dict(file='second.wav')
        beats = song['score']['patterns']['P0']['beats']
        beats[1]['notes'][0]['instrument'] = 2
        beats.append(beat('later', [2, 1], [note('later', 64, 1, 0)]))
        plan = tab.playback_plan(song, raw)
        self.assertEqual([e['source_instrument'] for e in plan['events'] if e['type'] == 'note_on'], [1, 2, 1])
        self.assertTrue(all('context' in e for e in plan['events'] if e['type'] == 'note_on'))
        for b in beats:
            original = b['notes'][0].get('instrument')
            b['notes'][0]['instrument'] = 0
            with self.assertRaisesRegex(ValueError, 'context parent requires explicit source'):
                tab.playback_plan(song, raw)
            if original is None:
                b['notes'][0].pop('instrument')
            else:
                b['notes'][0]['instrument'] = original
        for spec in (dict(vibrato=dict(type='random')),):
            song['samples'][1].update(spec)
            with self.assertRaisesRegex(ValueError, 'random sample auto-vibrato'):
                tab.playback_plan(song, raw)
            song['samples'][1].pop('vibrato')
        for row in (0, 18, 47):
            for cell in (Cell(note=NOTE_OFF), Cell(instrument=1), Cell(volcmd=20),
                         Cell(effect=24, param=64), Cell(effect=4, param=1), Cell(effect=13, param=32)):
                raw[0].rows[row][0] = cell
                with self.subTest(row=row, cell=cell), self.assertRaises(ValueError):
                    tab.playback_plan(song, raw)
        raw[0].rows[0][0] = Cell(effect=20, param=120)
        raw[0].rows[18][0] = Cell(effect=22, param=80)
        raw[0].rows[47][0] = Cell()
        raw[0].rows[18][2] = Cell(effect=24, param=64)
        tab.playback_plan(song, raw)
        raw.append(Pattern('unused', [[Cell(instrument=1)] + [Cell() for _ in range(6)]]))
        with self.assertRaisesRegex(ValueError, 'context overlap cannot share raw instrument'):
            tab.playback_plan(song, raw)

    def test_shortened_performed_gates_do_not_drop_written_context_admission(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats[0]['notes'][0]['dead'] = True
        beats[1]['at'] = [1, 2]
        plan = tab.playback_plan(song, raw)
        self.assertEqual([e['at'] for e in plan['events'] if e['type'] == 'note_off'], [[1, 16], [3, 4]])
        self.assertTrue(all('context' in e for e in plan['events'] if e['type'] == 'note_on'))

    def test_pattern_collision_keeps_all_owners_and_raw_display(self):
        for same in (False, True):
            song, raw = self.fixture(same)
            for b in song['score']['patterns']['P0']['beats']:
                b['notes'][0]['volume'] = 35
            view = tab.pattern_authoring_view(song, raw, 0, 'o0')
            collision = view['collisions'][0]
            self.assertEqual((collision['row'], collision['ch']), (0, 0))
            self.assertEqual([(o['id'], o['voice'], o['role']) for o in collision['owners']],
                             [('o0/long', 0, 'attack'), ('o0/short', 1, 'attack')])
            self.assertTrue(all(set(o['fields']) == {'note', 'instrument', 'volcmd'} for o in collision['owners']))
            self.assertEqual(view['display_rows'][0][0], view['rows'][0][0])
            self.assertFalse(any(b['row'] == 0 and b['ch'] == 0 for b in view['bindings']))
            releases = [b for b in view['bindings'] if b['role'] == 'release']
            self.assertEqual([b['row'] for b in releases], [3, 12])
            self.assertTrue(all(b['readonly'] for b in releases))
        beats = song['score']['patterns']['P0']['beats']
        beats[1]['written']['value'] = 4
        view = tab.pattern_authoring_view(song, raw, 0, 'o0')
        release = next(c for c in view['collisions'] if c['row'] == 12)
        self.assertEqual({o['id'] for o in release['owners']}, {'o0/long', 'o0/short'})
        self.assertTrue(all(o['role'] == 'release' and o['values'] == {'note': NOTE_OFF} for o in release['owners']))
        beats[1]['at'] = [1, 1]
        view = tab.pattern_authoring_view(song, raw, 0, 'o0')
        boundary = next(c for c in view['collisions'] if c['row'] == 12)
        self.assertEqual({o['role'] for o in boundary['owners']}, {'attack', 'release'})

    def test_direct_collision_edits_and_mixed_batch_refuse_atomically(self):
        song, raw = self.fixture()
        before = copy.deepcopy((song, raw))
        for cell in ('C-5 01 ... ...', '... 02 ... ...', '... .. v20 ...'):
            with self.assertRaisesRegex(ValueError, 'multiple source owners'):
                tab.translate_native_pattern_edits(song, raw, [(0, [
                    dict(row=30, ch=2, cell='... .. ... X40'), dict(row=0, ch=0, cell=cell)])])
        score, residual = tab.translate_native_pattern_edits(song, raw,
            [(0, [dict(row=0, ch=0, cell='... .. ... T78')])])
        self.assertIsNone(score)
        self.assertEqual(len(residual), 1)
        self.assertEqual((song, raw), before)

    def test_explicit_note_subset_vs_all_heads_transform_and_tie_guard(self):
        song, raw = self.fixture()
        for action in ('clear', 'transpose', 'volume'):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'multiple source heads'):
                tab.transform_native_selections(song, raw, dict(action=action, semitones=1, volume=30,
                    selections=[self.selection()]))
        score, _ = tab.transform_native_selections(song, raw, dict(action='clear',
            selections=[self.selection(notes=['short'])]))
        self.assertEqual([n['id'] for b in score['patterns']['P0']['beats'] for n in b['notes']], ['long'])
        score, _ = tab.transform_native_selections(song, raw, dict(action='transpose', semitones=1,
            selections=[self.selection(all_heads=True)]))
        self.assertEqual([b['notes'][0]['pitch'] for b in score['patterns']['P0']['beats']], [65, 67])
        with self.assertRaisesRegex(ValueError, 'explicit source'):
            tab.transform_native_selections(song, raw, dict(action='clear', selections=[
                self.selection(notes=['short'], cols=[[0, ['instrument']]])]))
        continued = beat('cont', [1, 1], [note('cont', 64, 1, 0)])
        song['score']['patterns']['P0']['beats'].append(continued)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='long')},
                                    to=dict(occurrence='o0', note='cont'))]
        with self.assertRaisesRegex(ValueError, 'complete tied chain'):
            tab.transform_native_selections(song, raw, dict(action='clear',
                selections=[self.selection(notes=['long'])]))

    def test_clipboard_preserves_two_heads_and_refuses_ambiguous_partial_paste(self):
        song, raw = self.fixture()
        with self.assertRaisesRegex(ValueError, 'multiple source heads'):
            tab.capture_native_clipboard(song, raw, self.selection())
        clip = tab.capture_native_clipboard(song, raw, self.selection(all_heads=True))
        self.assertEqual([b['voice'] for b in clip['score']['beats']], [0, 1])
        score, _ = tab.paste_native_clipboard(song, raw, dict(pattern=0, row=24, channel=0, clipboard=clip))
        self.assertEqual(len(score['patterns']['P0']['beats']), 4)
        played = tab.playback_plan(dict(song, score=score), raw)
        self.assertEqual(len([e for e in played['events'] if e['type'] == 'note_on']), 4)
        one = tab.capture_native_clipboard(song, raw, self.selection(notes=['short']))
        self.assertEqual([n['id'] for b in one['score']['beats'] for n in b['notes']], ['short'])
        with self.assertRaisesRegex(ValueError, 'destination is occupied'):
            tab.paste_native_clipboard(song, raw, dict(pattern=0, row=0, channel=0, clipboard=one))
        one['masks']['short'] = ['instrument']
        with self.assertRaisesRegex(ValueError, 'exact destination note'):
            tab.paste_native_clipboard(song, raw, dict(pattern=0, row=0, channel=0, clipboard=one))

    def test_ties_repeats_and_fragment_provenance_remain_separate(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats[0]['written']['value'] = 2
        beats.append(beat('cont', [2, 1], [note('cont', 64, 1, 0)], value=2))
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='long')},
                                    to=dict(occurrence='o0', note='cont'))]
        song['score']['measures'] = [
            dict(id='first', meter=[2, 4], repeat_open=True,
                 **{'from': dict(occurrence='o0', at=[0, 1])}, to=dict(occurrence='o0', at=[2, 1])),
            dict(id='second', meter=[2, 4], repeat_close=1,
                 **{'from': dict(occurrence='o0', at=[2, 1])}, to=dict(occurrence='o0', at=[4, 1]))]
        plan = tab.repeat_projection(song, raw).plan
        ons = [e for e in plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['source_note_id'] for e in ons], ['o0/long', 'o0/short'] * 2)
        self.assertEqual([e['context'] for e in ons], [1, 2, 3, 4])
        continuations = [p for p in plan['positions'] if p['source_note_id'] == 'o0/cont']
        self.assertEqual([p['attack_id'] for p in continuations], ['play_1/long', 'play_3/long'])
        self.assertTrue(all(p['tied_in'] for p in continuations))


class TestFadeInMetadata(unittest.TestCase):
    def test_gain_preserves_context_source_order_and_reclock_order(self):
        from vulturetracker.export import _plan_at_rate
        song,raw=TestWrittenVoiceContexts().fixture()
        beats=song['score']['patterns']['P0']['beats']
        beats[0]['notes'][0]['id']='zzz'
        beats[1]['notes'][0]['id']='aaa'
        beats[0]['stroke']=dict(direction='up',value=4)  # One used string, zero offset across voices.
        plain=tab.playback_plan(song,raw)
        beats[0]['notes'][0]['fade_in']=True
        faded=tab.playback_plan(song,raw)
        for plan in (faded,_plan_at_rate(faded,48000)):
            attacks=[e for e in plan['events'] if e['type']=='note_on']
            self.assertEqual([e['id'] for e in attacks],['o0/zzz','o0/aaa'])
            self.assertEqual([e['context'] for e in attacks],[1,2])
        self.assertEqual([e for e in faded['events'] if e['type']!='gain'],plain['events'])
        self.assertTrue(any(e['type']=='gain' and e['id']=='o0/aaa' and Fraction(*e['at'])>Fraction(1,4) for e in faded['events']))

    def test_shared_expression_validation_and_event_caps(self):
        for fades in (None,[{}],[dict(id='a',track='t',ordinal=0,ticks=-1,at=[0,1])]):
            with self.assertRaises(ValueError):tab.fade_expression_streams(fades,['t'],Fraction(4))
        fades=[dict(id=str(i),track='t',ordinal=i,ticks=960,at=[0,1]) for i in range(2100)]
        with self.assertRaisesRegex(ValueError,'200000'):tab.fade_expression_streams(fades,['t'],Fraction(4))

    @staticmethod
    def expression(plan):
        """TG's source callbacks in insertion order; expansion belongs to MIDI."""
        events = [(Fraction(0), 127)]
        for fade in plan['midi_fades']:
            start, ticks = Fraction(*fade['at']), fade['ticks']
            if ticks > 0:
                events.extend((start + Fraction(i * (ticks // 96), 960), 31 + i) for i in range(96))
            events.append((start + Fraction(ticks, 960), 127))
        return events

    def test_boolean_validation_positions_and_strict_it_guard(self):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        original = copy.deepcopy(song)
        plain = tab.playback_plan(song, raw)
        self.assertEqual(plain['midi_fades'], [])
        for invalid in (None, 0, 1, 'true', {}, []):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'fade_in must be boolean'):
                tab.apply_score_edit(song, dict(op='note_set', pattern='P0', beat='b',
                    note=dict(id='n', fade_in=invalid)))
        changed = tab.apply_score_edit(song, dict(op='note_set', pattern='P0', beat='b',
            note=dict(id='n', fade_in=True)))
        plan = tab.playback_plan(changed, raw)
        self.assertEqual([e for e in plan['events'] if e['type'] != 'gain'], plain['events'])
        self.assertTrue(any(e['type'] == 'gain' for e in plan['events']))
        self.assertEqual(plan['duration'], plain['duration'])
        self.assertEqual(plan['midi_fades'], [dict(id='o0/n', track='guitar', at=[0, 1], ticks=960, ordinal=0)])
        self.assertTrue(plan['positions'][0]['fade_in'])
        self.assertTrue(next(p for p in tab.authoring_view(changed, raw)['positions'] if p['kind'] == 'note')['fade_in'])
        self.assertTrue(any('IT fade_in:' in d for d in tab.project_score(changed, raw).diagnostics))
        cleared = tab.apply_score_edit(changed, dict(op='note_set', pattern='P0', beat='b',
            note=dict(id='n', fade_in=False)))
        self.assertEqual(tab.playback_plan(cleared, raw)['midi_fades'], [])
        self.assertFalse(tab.playback_plan(cleared, raw)['positions'][0]['fade_in'])
        tab.project_score(cleared, raw)
        self.assertEqual(song, original)

    def test_note_events_unchanged_and_gain_added_for_qualified_combinations(self):
        for mode in ('plain', 'dead', 'staccato', 'on_grace', 'before_grace', 'picking', 'harmonic'):
            song, raw = TestBeatStrokes().fixture()
            head = song['score']['patterns']['P0']['beats'][0]
            if mode == 'before_grace':
                head['at'] = [1, 1]
            for n in head['notes']:
                if mode in ('dead', 'staccato'):
                    n[mode] = True
                elif mode in ('on_grace', 'before_grace'):
                    n['grace'] = dict(fret=2, value=16, velocity=47, on_beat=mode == 'on_grace')
                elif mode == 'picking':
                    n['tremolo_picking'] = dict(value=16)
                elif mode == 'harmonic':
                    n['harmonic'] = dict(type='semi', data=0)
            before = tab.playback_plan(song, raw)
            for n in head['notes']:
                n['fade_in'] = True
            after = tab.playback_plan(song, raw)
            with self.subTest(mode=mode):
                self.assertEqual(before['events'], [e for e in after['events'] if e['type'] != 'gain'])
                self.assertTrue(any(e['type'] == 'gain' for e in after['events']))
                self.assertEqual(before['duration'], after['duration'])
                self.assertEqual(len(after['midi_fades']), 3)

    def test_plain_short_and_stroke_callback_vectors(self):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        head = song['score']['patterns']['P0']['beats'][0]
        head['notes'][0]['fade_in'] = True
        self.assertEqual(self.expression(tab.playback_plan(song, raw)),
            [(Fraction(0), 127)] + [(Fraction(i * 10, 960), 31 + i) for i in range(96)] + [(Fraction(1), 127)])
        head['written']['value'] = 64
        self.assertEqual(self.expression(tab.playback_plan(song, raw)),
            [(Fraction(0), 127)] + [(Fraction(0), 31 + i) for i in range(96)] + [(Fraction(1, 16), 127)])
        song, raw = TestBeatStrokes().fixture()
        for n in song['score']['patterns']['P0']['beats'][0]['notes']:
            n['fade_in'] = True
        plan = tab.playback_plan(song, raw)
        self.assertEqual([(f['id'], f['at'], f['ticks']) for f in plan['midi_fades']],
                         [('o0/s1', [1, 4], 720), ('o0/s3', [1, 8], 840), ('o0/s6', [0, 1], 960)])
        callbacks = self.expression(plan)
        self.assertEqual(len(callbacks), 292)
        self.assertEqual(callbacks[1:3], [(Fraction(1, 4), 31), (Fraction(247, 960), 32)])
        self.assertEqual(callbacks[98:100], [(Fraction(1, 8), 31), (Fraction(128, 960), 32)])

    def test_grace_uses_pre_grace_gate_and_anchor(self):
        for on_beat in (False, True):
            song, raw, _, head = TestNativeGrace().fixture(at=(1, 1), on_beat=on_beat)
            head['fade_in'] = True
            plan = tab.playback_plan(song, raw)
            fade = plan['midi_fades'][0]
            self.assertEqual((fade['at'], fade['ticks']), ([1, 1], 960))
            main = next(e for e in plan['events'] if e['type'] == 'note_on' and e.get('role') != 'grace')
            self.assertEqual(main['at'], [5, 4] if on_beat else [1, 1])
            grace = next(e for e in plan['events'] if e['type'] == 'note_on' and e.get('role') == 'grace')
            self.assertEqual(grace['at'], [1, 1] if on_beat else [3, 4])

    def test_tie_head_and_continuation_metadata_are_distinct(self):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        beats = song['score']['patterns']['P0']['beats']
        beats[0]['notes'][0]['fade_in'] = True
        beats.append(beat('continued', [1, 1], [dict(note('continued', 69, 1, 5), fade_in=True)]))
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='n')},
                                    to=dict(occurrence='o0', note='continued'))]
        plan = tab.playback_plan(song, raw)
        self.assertEqual(plan['midi_fades'], [dict(id='o0/n', track='guitar', at=[0, 1], ticks=1920, ordinal=0)])
        self.assertTrue(all(p['fade_in'] for p in plan['positions']))
        beats[0]['notes'][0]['fade_in'] = False
        self.assertEqual(tab.playback_plan(song, raw)['midi_fades'], [])

    def test_repeat_fragments_swing_and_source_insertion_ordinals(self):
        song, raw = _structure.TestRepeatFragments().fixture()
        for b in song['score']['patterns']['P0']['beats']:
            b['notes'][0]['fade_in'] = True
        result = tab.repeat_projection(song, raw)
        self.assertEqual([f['id'] for f in result.plan['midi_fades']],
                         [f'play_{i // 2 + 1}/n{i % 4}' for i in range(8)])
        self.assertEqual([f['ordinal'] for f in result.plan['midi_fades']], list(range(8)))
        self.assertEqual([f['at'] for f in result.plan['midi_fades']], [[i, 1] for i in range(8)])
        song, raw = TestBeatStrokes().fixture()
        chord = song['score']['patterns']['P0']['beats'][0]
        chord['notes'].reverse()
        other = beat('voice1', [0, 1], [dict(note('aaa', 61, 2, 2), fade_in=True)], value=16, voice=1)
        song['score']['patterns']['P0']['beats'].insert(0, other)
        for n in chord['notes']:
            n['fade_in'] = True
        self.assertEqual([f['id'] for f in tab.playback_plan(song, raw)['midi_fades']],
                         ['o0/s6', 'o0/s3', 'o0/s1', 'o0/aaa'])
        song, raw, _ = TestNativeSwing().fixture('eighth')
        for b in song['score']['patterns']['A']['beats']:
            for n in b['notes']:
                n['fade_in'] = True
        fades = tab.playback_plan(song, raw)['midi_fades']
        self.assertEqual([(f['at'], f['ticks']) for f in fades[:2]], [([0, 1], 640), ([2, 3], 320)])

    def test_fractional_anchor_and_zero_legacy_ticks_gain_schedule(self):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        head = song['score']['patterns']['P0']['beats'][0]
        head['at'] = [1, 13]
        plain = tab.playback_plan(song, raw)
        head['notes'][0]['fade_in'] = True
        plan = tab.playback_plan(song, raw)
        self.assertEqual([e for e in plan['events'] if e['type'] != 'gain'], plain['events'])
        self.assertTrue(any(e['type'] == 'gain' for e in plan['events']))
        self.assertEqual(plan['midi_fades'][0]['at'], [1, 13])
        head['written'] = dict(value=64, tuplet=[1000, 1])
        plan = tab.playback_plan(song, raw)
        self.assertEqual(plan['midi_fades'][0]['ticks'], 0)
        self.assertEqual(self.expression(plan), [(Fraction(0), 127), (Fraction(1, 13), 127)])

    def test_source_copy_move_and_command_preserve_flag(self):
        from types import SimpleNamespace
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        song['score']['patterns']['P0']['beats'][0]['notes'][0]['fade_in'] = True
        clip = tab.capture_score_clipboard(song, 'P0', ['b'], 'o0')
        pasted = tab.paste_score_clipboard(song, SimpleNamespace(patterns=raw), 0, 24, clip)
        self.assertTrue(all(b['notes'][0]['fade_in'] for b in pasted['score']['patterns']['P0']['beats']))
        moved = tab.move_note(song, SimpleNamespace(patterns=raw), 0, 'n', 12)
        self.assertEqual(tab.playback_plan(moved, raw)['midi_fades'][0]['at'], [1, 1])
        repeated, _ = tab.score_command(song, raw, dict(action='repeat', occurrence='o0',
            track='guitar', voice=0, beats=['b']))
        self.assertEqual(len(tab.playback_plan(repeated, raw)['midi_fades']), 2)
        restored = yaml.safe_load(yaml.safe_dump(repeated))
        self.assertEqual(tab.playback_plan(restored, raw)['midi_fades'],
                         tab.playback_plan(repeated, raw)['midi_fades'])


class TestChordDiagrams(unittest.TestCase):
    def fixture(self, second=False):
        song, raw = _structure.TestNativeRepeats().fixture([{}])
        beats = song['score']['patterns']['P0']['beats']
        beats[0]['chord'] = dict(name='C', first_fret=1, frets=[0, 1, 0, 2, 3, -1])
        if second:
            beats.append(beat('other', [0, 1], [note('other', 60, 2, 1)], voice=1))
        return song, raw

    def edit(self, song, **patch):
        value = copy.deepcopy(song['score']['patterns']['P0']['beats'][0])
        value.update(patch)
        return tab.apply_score_edit(song, dict(op='beat_set', pattern='P0', beat=value))

    def test_schema_bounds_auto_window_and_literal_muted(self):
        song, _ = self.fixture()
        valid = song['score']['patterns']['P0']['beats'][0]['chord']
        cases = [dict(name=1), dict(name='x' * 4097), dict(first_fret=True),
                 dict(first_fret=-1), dict(first_fret=30), dict(frets=[0]),
                 dict(frets=[False, 1, 0, 2, 3, -1]), dict(frets=[-2, 1, 0, 2, 3, -1]),
                 dict(frets=[30, 1, 0, 2, 3, -1]), dict(extra=True),
                 dict(first_fret=2), dict(frets=[6, 1, 0, 2, 3, -1]),
                 dict(first_fret=0, frets=[1, 6, 0, -1, -1, -1])]
        for patch in cases:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.edit(song, chord=dict(valid, **patch))
        for chord in (dict(name='', first_fret=0, frets=[-1] * 6),
                      dict(name='auto', first_fret=0, frets=[5, 9, 0, -1, -1, -1]),
                      dict(name='top', first_fret=29, frets=[29, 0, -1, -1, -1, -1]),
                      dict(name='x' * 4096, first_fret=1, frets=[0] * 6)):
            changed = self.edit(song, chord=chord)
            self.assertEqual(changed['score']['patterns']['P0']['beats'][0]['chord'], chord)
            self.assertEqual(yaml.safe_load(yaml.safe_dump(changed)), changed)
        for chord in ({}, [], True):
            with self.subTest(chord=chord), self.assertRaises(ValueError):
                self.edit(song, chord=chord)
        with self.assertRaises(ValueError):
            self.edit(song, notes=[], chord=dict(valid, first_fret=True))

    def test_sparse_cohort_set_clear_and_conflicts_are_atomic(self):
        song, raw = self.fixture(True)
        before = copy.deepcopy(song)
        view = tab.authoring_view(song, raw)
        self.assertEqual([p['chord'] for p in view['positions'] if p['kind'] == 'beat'],
                         [song['score']['patterns']['P0']['beats'][0]['chord']] * 2)
        self.assertEqual(song, before)
        changed = self.edit(song, chord=dict(name='label', first_fret=0, frets=[-1] * 6))
        beats = changed['score']['patterns']['P0']['beats']
        self.assertEqual(beats[0]['chord'], beats[1]['chord'])
        self.assertIsNot(beats[0]['chord'], beats[1]['chord'])
        patch = copy.deepcopy(beats[1])
        patch.pop('chord')
        inherited = tab.apply_score_edit(changed, dict(op='beat_set', pattern='P0', beat=patch))
        self.assertEqual(inherited['score']['patterns']['P0']['beats'][1]['chord'], beats[0]['chord'])
        cleared = self.edit(changed, chord=None)
        self.assertTrue(all('chord' not in b for b in cleared['score']['patterns']['P0']['beats']))
        bad = copy.deepcopy(changed)
        bad['score']['patterns']['P0']['beats'][1]['chord']['name'] = 'conflict'
        with self.assertRaisesRegex(ValueError, 'conflicting chord'):
            tab.validate_score(bad)
        self.assertEqual(song, before)

    def test_annotation_leaves_events_and_backing_unchanged(self):
        for decorated in (False, True):
            song, raw = self.fixture(True)
            if decorated:
                b = song['score']['patterns']['P0']['beats'][0]
                b['stroke'] = dict(direction='down', value=4)
                b['notes'][0].update(fade_in=True, staccato=True)
            plain = copy.deepcopy(song)
            plain['score']['patterns']['P0']['beats'][0].pop('chord')
            before = copy.deepcopy((song, raw))
            for rate in (44100, 48000):
                a, b = [tab.playback_plan(s, raw, sample_rate=rate) for s in (plain, song)]
                self.assertEqual(a['events'], b['events'])
                self.assertEqual(a['midi_fades'], b['midi_fades'])
                self.assertEqual(a['duration'], b['duration'])
            tab.authoring_view(song, raw)
            self.assertEqual((song, raw), before)
        song, raw = self.fixture(True)  # Isolate the notation guard from decorated fade timing.
        plain = copy.deepcopy(song)
        for beat in plain['score']['patterns']['P0']['beats']:
            beat.pop('chord', None)
        self.assertEqual(tab.project_score(song, raw).patterns, tab.project_score(plain, raw).patterns)

    def test_unique_voice_move_transfers_past_rests_and_refuses_conflict(self):
        from types import SimpleNamespace
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        beats.append(beat('rest', [0, 1], [], voice=1))
        beats[1]['chord'] = copy.deepcopy(beats[0]['chord'])
        before = copy.deepcopy(song)
        moved = tab.move_beat(song, SimpleNamespace(patterns=raw), 0, 'b', 12)
        self.assertEqual(moved['score']['patterns']['P0']['beats'][0]['chord'], beats[0]['chord'])
        self.assertNotIn('chord', moved['score']['patterns']['P0']['beats'][1])
        self.assertEqual(song, before)
        beats.append(beat('destination', [1, 1], [], voice=1))
        beats[-1]['chord'] = dict(name='different', first_fret=0, frets=[-1] * 6)
        with self.assertRaisesRegex(ValueError, 'conflicting chord'):
            tab.move_beat(song, SimpleNamespace(patterns=raw), 0, 'b', 12)
        # A same-onset complete beat edit uses the same transfer path.
        with self.assertRaisesRegex(ValueError, 'conflicting chord'):
            self.edit(song, at=[1, 1])

    def test_partial_voice_move_retains_sparse_source_and_inherits_destination(self):
        from types import SimpleNamespace
        song, raw = self.fixture(True)
        beats = song['score']['patterns']['P0']['beats']
        beats.append(beat('destination', [1, 1], [], voice=1))
        destination = dict(name='destination', first_fret=0, frets=[-1] * 6)
        beats[-1]['chord'] = destination
        moved = tab.move_beat(song, SimpleNamespace(patterns=raw), 0, 'b', 12)
        after = moved['score']['patterns']['P0']['beats']
        self.assertEqual(after[1]['chord'], beats[0]['chord'])
        self.assertEqual(after[0]['chord'], destination)
        # Without a destination annotation the moved voice has none.
        beats.pop()
        moved = self.edit(song, at=[1, 1])
        self.assertNotIn('chord', moved['score']['patterns']['P0']['beats'][0])
        self.assertEqual(moved['score']['patterns']['P0']['beats'][1]['chord'], beats[0]['chord'])

    def test_final_note_deletion_replacement_and_explicit_rest_attachment(self):
        song, _ = self.fixture(True)
        first = tab.apply_score_edit(song, dict(op='note_delete', pattern='P0', beat='b', note='n'))
        self.assertIn('chord', first['score']['patterns']['P0']['beats'][0])
        final = tab.apply_score_edit(first, dict(op='note_delete', pattern='P0', beat='other', note='other'))
        self.assertTrue(all('chord' not in b for b in final['score']['patterns']['P0']['beats']))
        chord = song['score']['patterns']['P0']['beats'][0]['chord']
        attached = self.edit(final, chord=chord)
        self.assertTrue(all(b['chord'] == chord for b in attached['score']['patterns']['P0']['beats']))
        self.assertTrue(all(not b['notes'] for b in attached['score']['patterns']['P0']['beats']))
        # Deleting the sparse carrier preserves the other sounding voice's chord.
        deleted = tab.apply_score_edit(song, dict(op='beat_delete', pattern='P0', beat='b'))
        self.assertEqual(deleted['score']['patterns']['P0']['beats'][0]['chord'], chord)
        song, _ = self.fixture()
        replaced = self.edit(song, notes=[])
        self.assertNotIn('chord', replaced['score']['patterns']['P0']['beats'][0])

    def test_whole_copy_and_note_clipboard_transpose_clear(self):
        from types import SimpleNamespace
        song, raw = self.fixture(True)
        clip = tab.capture_score_clipboard(song, 'P0', ['other'])
        self.assertEqual(clip['beats'][0]['chord'], song['score']['patterns']['P0']['beats'][0]['chord'])
        pasted = tab.paste_score_clipboard(song, SimpleNamespace(patterns=raw), 0, 24, clip)
        self.assertEqual(pasted['score']['patterns']['P0']['beats'][-1]['chord'], clip['beats'][0]['chord'])
        selection = dict(pattern=0, r0=0, r1=0, cols=[[0, ['note']], [1, ['note']]],
                         occurrence='o0', notes=['n', 'other'])
        note_clip = tab.capture_native_clipboard(song, raw, selection)
        self.assertTrue(all('chord' not in b for b in note_clip['score']['beats']))
        invalid_clip = copy.deepcopy(note_clip)
        invalid_clip['score']['beats'][0]['chord'] = clip['beats'][0]['chord']
        with self.assertRaisesRegex(ValueError, 'Pattern clipboard cannot carry chord'):
            tab.paste_native_clipboard(song, raw, dict(pattern=0, row=24, channel=0, clipboard=invalid_clip))
        transposed, _ = tab.transform_native_selections(song, raw,
            dict(action='transpose', semitones=1, selections=[selection]))
        self.assertEqual(transposed['patterns']['P0']['beats'][0]['chord'],
                         song['score']['patterns']['P0']['beats'][0]['chord'])
        cleared, _ = tab.transform_native_selections(song, raw,
            dict(action='clear', selections=[selection]))
        self.assertTrue(all('chord' not in b for b in cleared['patterns']['P0']['beats']))

    def test_cut_and_repeat_continuation_ownership(self):
        song, raw = self.fixture(True)
        cut, _ = tab.score_command(song, raw, dict(action='cut', occurrence='o0',
            track='guitar', voice=0, beats=['b', 'other'], notes=['n', 'other']))
        self.assertTrue(all('chord' not in b for b in cut['score']['patterns']['P0']['beats']))
        song, raw = self.fixture()
        # A three-quarter source copied at quarter 3 crosses the order boundary.
        source = song['score']['patterns']['P0']['beats'][0]
        source['written'] = dict(value=2, dots=1)
        repeated, _ = tab.score_command(song, raw, dict(action='repeat', occurrence='o0',
            track='guitar', voice=0, beats=['b']))
        copied = [b for p in repeated['score']['patterns'].values() for b in p['beats'] if b['id'] != 'b']
        self.assertGreater(len(copied), 1)
        self.assertEqual(sum('chord' in b for b in copied), 1)
        self.assertEqual(next(b for b in copied if 'chord' in b)['at'], [3, 1])

    def test_cut_rest_moves_only_uniquely_owned_annotations(self):
        for other_sounding in (False, True):
            song, raw = self.fixture()
            beats = song['score']['patterns']['P0']['beats']
            beats[0]['at'] = [1, 1]
            chord = copy.deepcopy(beats[0]['chord'])
            beats.append(beat('gap', [0, 1], []))
            beats.append(beat('other', [1, 1],
                [note('other', 60, 2, 1)] if other_sounding else [], voice=1))
            cut, _ = tab.score_command(song, raw, dict(action='cut', occurrence='o0',
                track='guitar', voice=0, beats=['gap']))
            after = {b['id']: b for b in cut['score']['patterns']['P0']['beats']}
            self.assertEqual(after['b']['at'], [0, 1])
            carrier, empty = ('other', 'b') if other_sounding else ('b', 'other')
            self.assertEqual(after[carrier]['chord'], chord)
            self.assertNotIn('chord', after[empty])

    def test_repeated_playback_does_not_change_events_or_source_annotation(self):
        song, raw = self.fixture()
        song['score']['measures'][0]['repeat_close'] = 1
        plain = copy.deepcopy(song)
        plain['score']['patterns']['P0']['beats'][0].pop('chord')
        before = copy.deepcopy(song)
        left, right = [tab.repeat_projection(s, raw) for s in (plain, song)]
        self.assertEqual(left.plan['events'], right.plan['events'])
        self.assertEqual(left.patterns, right.patterns)
        self.assertEqual([p['chord'] for p in right.plan['positions']],
                         [song['score']['patterns']['P0']['beats'][0]['chord']] * 2)
        self.assertEqual(song, before)

    def test_track_geometry_changes_validate_diagram(self):
        song, _ = self.fixture()
        track = song['score']['tracks']['guitar']
        for patch in (dict(tuning=track['tuning'][:-1], channels=track['channels'][:-1]), dict(max_fret=2)):
            changed = copy.deepcopy(song)
            changed['score']['tracks']['guitar'].update(patch)
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, 'chord'):
                tab.validate_score(changed)


class TestChordNoteEntry(unittest.TestCase):
    def fixture(self, second=False):
        return TestChordDiagrams().fixture(second)

    def request(self, song, **extra):
        edit = dict(op='chord_notes', pattern='P0', beat='b',
                    chord=copy.deepcopy(song['score']['patterns']['P0']['beats'][0]['chord']))
        edit.update(extra)
        return edit

    def apply(self, song, **extra):
        edit = self.request(song, **extra)
        before = copy.deepcopy((song, edit))
        result = tab.apply_score_edit(song, edit)
        self.assertEqual((song, edit), before)
        return result

    def test_fresh_notes_preserve_beat_defaults_and_exact_played_strings(self):
        song, raw = self.fixture()
        song['samples'][2] = dict(file='old-override.wav')
        b = song['score']['patterns']['P0']['beats'][0]
        b.update(text='keep', stem='down', pick_stroke='up',
                 written=dict(value=8, dots=1, tuplet=[3, 2]))
        b['notes'][0].update(instrument=2, volume=17, velocity=47, ghost=True, fade_in=True,
                            spelling=dict(step='A', alter=0))
        original = copy.deepcopy(b)
        changed = self.apply(song)
        after = changed['score']['patterns']['P0']['beats'][0]
        self.assertEqual({k: v for k, v in after.items() if k != 'notes'},
                         {k: v for k, v in original.items() if k != 'notes'})
        self.assertEqual([(n['string'], n['fret'], n['pitch'], n['velocity']) for n in after['notes']],
                         [(1, 0, 64, 95), (2, 1, 60, 95), (3, 0, 55, 95),
                          (4, 2, 52, 95), (5, 3, 48, 95)])
        self.assertTrue(all(set(n) == {'id', 'string', 'fret', 'pitch', 'velocity'} for n in after['notes']))
        self.assertNotIn('n', {n['id'] for n in after['notes']})
        plan = tab.playback_plan(changed, raw)
        attacks = [e for e in plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['ch'] for e in attacks], list(range(5)))
        self.assertTrue(all(e['source_instrument'] == 1 and e['velocity'] == 95 for e in attacks))
        self.assertEqual(plan['midi_fades'], [])
        self.assertTrue(all(p['end'] == [1, 2] for p in plan['positions']))
        again = self.apply(changed)
        self.assertFalse({n['id'] for n in again['score']['patterns']['P0']['beats'][0]['notes']} &
                         {n['id'] for n in after['notes']})

    def test_crossvoice_same_string_only_and_other_onsets_unchanged(self):
        song, raw = self.fixture(True)
        beats = song['score']['patterns']['P0']['beats']
        beats[1]['notes'] = [note('same', 64, 1, 0), note('muted', 60, 2, 1)]
        beats.append(beat('later', [1, 1], [note('later', 64, 1, 0)], voice=1))
        diagram = dict(name='one string', first_fret=0, frets=[0, -1, -1, -1, -1, -1])
        changed = self.apply(song, chord=diagram)
        after = changed['score']['patterns']['P0']['beats']
        self.assertEqual(after[1]['notes'], [beats[1]['notes'][1]])
        self.assertEqual(after[2], beats[2])
        self.assertEqual(after[0]['chord'], after[1]['chord'])
        self.assertEqual(after[0]['chord'], diagram)
        self.assertEqual([e['pitch'] for e in tab.playback_plan(changed, raw)['events']
                          if e['type'] == 'note_on'], [64, 60, 64])

    def test_sparse_shared_fields_and_implicit_other_voice_fingering(self):
        song, _ = self.fixture(True)
        beats = song['score']['patterns']['P0']['beats']
        beats[1]['notes'] = [note('implicit', 64)]
        beats[1]['stroke'] = dict(direction='down', value=8)
        changed = self.apply(song)
        after = changed['score']['patterns']['P0']['beats']
        self.assertEqual(after[1]['notes'], [])
        self.assertTrue(all(b['stroke'] == beats[1]['stroke'] for b in after))
        beats[1]['notes'] = [note('unresolved', 0)]
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'unresolved.*no resolved string'):
            self.apply(song)
        self.assertEqual(song, before)

    def test_all_muted_branches_preserve_literal_diagram_and_source_noop(self):
        muted = dict(name='literal muted', first_fret=0, frets=[-1] * 6)
        for selected_sounds, other_sounds in ((True, False), (True, True), (False, True), (False, False)):
            song, _ = self.fixture(True)
            beats = song['score']['patterns']['P0']['beats']
            if not selected_sounds:
                beats[0]['notes'] = []
            if not other_sounds:
                beats[1]['notes'] = []
            with self.subTest(selected=selected_sounds, other=other_sounds):
                changed = self.apply(song, chord=muted)
                after = changed['score']['patterns']['P0']['beats']
                if not selected_sounds and not other_sounds:
                    self.assertEqual(changed, song)
                else:
                    self.assertEqual(after[0]['notes'], [])
                    self.assertEqual(after[1]['notes'], beats[1]['notes'])
                    self.assertTrue(all(b['chord'] == muted for b in after))

    def test_rest_voice_becomes_played_and_custom_tuning_capo_velocity(self):
        song, raw = self.fixture()
        song['score']['patterns']['P0']['beats'][0]['notes'] = []
        song['score']['tracks']['guitar'].update(tuning=[62, 57, 53, 48, 43, 38], capo=2)
        for velocity in (0, 47, 127):
            changed = self.apply(song, velocity=velocity)
            notes = changed['score']['patterns']['P0']['beats'][0]['notes']
            self.assertEqual([n['pitch'] for n in notes], [64, 60, 55, 52, 48])
            self.assertTrue(all(n['velocity'] == velocity for n in notes))
            self.assertEqual([e['velocity'] for e in tab.playback_plan(changed, raw)['events']
                              if e['type'] == 'note_on'], [velocity] * 5)

    def test_reused_pattern_ties_across_both_removed_voices_require_explicit_removal(self):
        song, raw = self.fixture()
        song['orders'] = ['P0', 'P0']
        score = song['score']
        score.update(order_ids=['o0', 'o1'], measures=[])
        diagram = dict(name='two', first_fret=1, frets=[0, 1, -1, -1, -1, -1])
        score['patterns']['P0']['beats'] = [
            beat('before', [0, 1], [note('before', 64, 1, 0)]),
            dict(beat('b', [1, 1], [note('n', 64, 1, 0)]), chord=diagram),
            beat('after', [2, 1], [note('after', 64, 1, 0)]),
            beat('peer', [1, 1], [note('peer', 60, 2, 1)], voice=1),
            beat('peer_after', [2, 1], [note('peer_after', 60, 2, 1)], voice=1),
            beat('bass0', [0, 1], [note('bass0', 40, 1, 0)], track='bass'),
            beat('bass1', [1, 1], [note('bass1', 40, 1, 0)], track='bass')]
        score['ties'] = [dict(**{'from': dict(occurrence=oid, note=a)}, to=dict(occurrence=oid, note=b))
                         for oid in score['order_ids'] for a, b in
                         [('before', 'n'), ('n', 'after'), ('peer', 'peer_after'), ('bass0', 'bass1')]]
        request = dict(op='chord_notes', pattern='P0', beat='b', chord=diagram)
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'remove_ties: true'):
            tab.apply_score_edit(song, request)
        self.assertEqual(song, before)
        changed = tab.apply_score_edit(song, dict(request, remove_ties=True))
        self.assertEqual(changed['score']['ties'], [t for t in score['ties'] if t['from']['note'] == 'bass0'])
        self.assertEqual(changed['orders'], song['orders'])
        attacks = [e['id'] for e in tab.playback_plan(changed, raw)['events'] if e['type'] == 'note_on']
        for oid in score['order_ids']:
            self.assertIn(f'{oid}/after', attacks)
            self.assertIn(f'{oid}/peer_after', attacks)
        self.assertEqual(song, before)

    def test_validation_is_atomic_and_no_defaults_from_invalid_requests(self):
        song, _ = self.fixture()
        before = copy.deepcopy(song)
        invalid = [dict(chord=None), dict(chord={}), dict(chord=dict(name='bad', first_fret=True, frets=[0] * 6)),
                   dict(velocity=None), dict(velocity=True), dict(velocity=-1), dict(velocity=128),
                   dict(remove_ties=1), dict(remove_ties=None), dict(beat='missing'),
                   dict(pattern='missing'), dict(instrument=2), dict(voice=1)]
        for patch in invalid:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                tab.apply_score_edit(song, self.request(song, **patch))
            self.assertEqual(song, before)
        changed = copy.deepcopy(song)
        changed['score']['tracks']['guitar']['capo'] = 24
        changed['score']['tracks']['guitar']['tuning'][0] = 119
        changed['score']['patterns']['P0']['beats'][0]['notes'] = []
        with self.assertRaisesRegex(ValueError, 'string 1 pitch'):
            self.apply(changed)


class TestNativeSwing(unittest.TestCase):
    def fixture(self, mode='eighth'):
        song, raw = plan_fixture()
        value = 16 if mode == 'sixteenth' else 8
        head = note('n', 69, 1, 5)
        song['score']['patterns']['A']['beats'] = [
            beat('first', [0, 1], [head], value),
            beat('second', [4, value], [note('n2', 71, 1, 7)], value)]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        song['score']['measures'] = [dict(id='m', meter=[4, 4], swing=mode,
            **{'from': dict(occurrence='oa', at=[0, 1])}, to=dict(occurrence='oa', at=[4, 1]))]
        return song, raw, head

    def ticks(self, plan):
        return [Fraction(*e['at']) * 960 for e in plan['events'] if e['type'] != 'pitch']

    def test_source_pairs_exact_positions_and_no_mutation(self):
        for mode, expected in [('eighth', [0, 640, 640, 960]), ('sixteenth', [0, 320, 320, 480])]:
            song, raw, _ = self.fixture(mode)
            before = copy.deepcopy((song, raw))
            plan = tab.playback_plan(song, raw)
            self.assertEqual(self.ticks(plan), expected)
            second = plan['positions'][1]
            self.assertEqual(second['at'], [1, 2] if mode == 'eighth' else [1, 4])
            self.assertEqual(Fraction(*second['sounding_start']) * 960, expected[2])
            self.assertEqual(second['attack_id'], 'oa/n2')
            self.assertEqual(second['swing'], mode)
            self.assertEqual(second['sounding_start_frame'], plan['events'][2]['frame'])
            view = tab.authoring_view(song, raw)
            self.assertEqual([p['end'] for p in view['ownership']],
                             [[1, 2], [1, 1]] if mode == 'eighth' else [[1, 4], [1, 2]])
            self.assertEqual((song, raw), before)
            self.assertEqual(tab.playback_plan(yaml.safe_load(yaml.safe_dump(song)), raw), plan)
            projected = tab.project_score(song, raw)
            self.assertEqual(sum(c.note is not None and c.note < 120 for p in projected.patterns for row in p.rows for c in row),2)

    def test_isolated_halves_rests_other_voice_and_duration_spelling(self):
        for case, expected in [
                ('first', [0, 640]), ('second', [640, 960]),
                ('rest8', [0, 640]), ('rest16', [0, 480]),
                ('next16', [0, 480, 480, 720]), ('other_voice', [0, 480, 640, 720]),
                ('dotted', [0, 720]), ('tuplet', [0, 320]), ('equal_ratio_tuplet', [0, 480])]:
            song, raw, _ = self.fixture()
            beats = song['score']['patterns']['A']['beats']
            if case in ('first', 'dotted', 'tuplet', 'equal_ratio_tuplet'):
                beats.pop()
            elif case == 'second':
                beats.pop(0)
            elif case.startswith('rest'):
                beats[1]['notes'] = []
                beats[1]['written']['value'] = int(case[4:])
            elif case == 'next16':
                beats[1]['written']['value'] = 16
            elif case == 'other_voice':
                beats[1].update(voice=1, notes=[note('n2', 62, 2, 3)])
                beats[1]['written']['value'] = 16
            if case == 'dotted':
                beats[0]['written']['dots'] = 1
            elif case in ('tuplet', 'equal_ratio_tuplet'):
                beats[0]['written']['tuplet'] = [3, 2] if case == 'tuplet' else [2, 2]
            with self.subTest(case=case):
                self.assertEqual(self.ticks(tab.playback_plan(song, raw)), expected)

    def test_fractional_floor_phase_and_subtick_neighbor_rule(self):
        delta = Fraction(1, 12480)
        for mode, value, second in [('eighth', 8, Fraction(1, 2)), ('sixteenth', 16, Fraction(1, 4))]:
            unit = 960 if mode == 'eighth' else 480
            for center in (Fraction(1), second):
                for offset in (-delta, Fraction(0), delta):
                    song, raw, head = self.fixture(mode)
                    at = center + offset
                    song['score']['patterns']['A']['beats'] = [
                        beat('first', [at.numerator, at.denominator], [head], value)]
                    tick = int(at * 960)
                    shift, length = ((0, unit * 2 // 3) if tick % unit == 0 else
                                     (unit // 6, unit // 3) if tick % (unit // 2) == 0 else (0, unit // 2))
                    self.assertEqual(self.ticks(tab.playback_plan(song, raw)),
                                     [at * 960 + shift, at * 960 + shift + length])
        song, raw, _ = self.fixture()
        beats = song['score']['patterns']['A']['beats']
        beats[1]['written']['value'] = 16
        beats[1]['at'] = [6241, 12480]  # .5 + 1/13 tick: still adjacent after flooring.
        self.assertEqual(self.ticks(tab.playback_plan(song, raw))[:2], [0, 480])
        beats[1]['at'] = [6254, 12480]  # .5 + 14/13 ticks: first note now extends through it.
        plan = tab.playback_plan(song, raw)
        self.assertFalse(tab.authoring_view(song, raw)['conflicts'])
        self.assertEqual([e['id'] for e in plan['events'] if e.get('hold')], ['oa/n'])
        self.assertEqual(self.ticks(plan), [0, Fraction(6254, 13), 640, Fraction(9374, 13)])
        beats[1]['notes'][0]['channel'] = 2
        self.assertEqual(next(e['at'] for e in tab.playback_plan(song, raw)['events']
                              if e['type'] == 'note_off' and e['id'] == 'oa/n'), [2, 3])

    def test_held_swing_keeps_whole_parent_guards(self):
        for kind in ('inherited', 'harmonic', 'later_harmonic', 'raw_volume', 'unused_raw', 'tempo', 'global_volume'):
            song, raw, head = self.fixture()
            beats = song['score']['patterns']['A']['beats']
            beats[1]['at'], beats[1]['written']['value'] = [6254, 12480], 16
            if kind == 'inherited':
                head['instrument'] = 0
            elif kind == 'harmonic':
                beats[1]['notes'][0].update(harmonic=dict(type='semi', data=0), velocity=95)
            elif kind == 'later_harmonic':
                beats.append(beat('late', [2, 1], [
                    dict(note('late', 69, 1, 5), harmonic=dict(type='semi', data=0), velocity=95)]))
            elif kind == 'unused_raw':
                raw.append(Pattern('Unused', [[parse_cell('... .. ... X40')] + [Cell() for _ in range(6)]]))
            else:
                raw[1].rows[24][0] = parse_cell({
                    'raw_volume': '... .. v32 ...', 'tempo': '... .. ... T53',
                    'global_volume': '... .. ... V40'}[kind])
            with self.subTest(kind=kind):
                if kind in ('tempo', 'global_volume'):
                    self.assertEqual([e['id'] for e in tab.playback_plan(song, raw)['events'] if e.get('hold')], ['oa/n'])
                elif kind in ('harmonic', 'later_harmonic'):
                    plan = tab.playback_plan(song, raw)
                    self.assertTrue(all('context' in e for e in plan['events'] if e['type'] == 'note_on'))
                    self.assertFalse(any(e.get('hold') for e in plan['events']))
                else:
                    with self.assertRaisesRegex(ValueError, 'unsupported swing overlap|held swing'):
                        tab.playback_plan(song, raw)

    def test_tie_and_ring_duration_keep_written_compensation(self):
        for half, expected in [(0, [0, 1120]), (1, [640, 1440])]:
            song, raw, _ = self.fixture()
            beats = song['score']['patterns']['A']['beats']
            beats[0]['at'], beats[1]['at'] = [half, 2], [half + 1, 2]
            beats[1]['notes'][0].update(pitch=69, fret=5)
            song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                     'to': dict(occurrence='oa', note='n2')}]
            plan = tab.playback_plan(song, raw)
            self.assertEqual(self.ticks(plan), expected)
            self.assertTrue(all(p['attack_id'] == 'oa/n' for p in plan['positions']))
        song, raw, head = self.fixture()
        head['let_ring'] = True
        song['score']['patterns']['A']['beats'][1]['notes'] = [dict(note('n2', 62, 2, 3), let_ring=True)]
        plan = tab.playback_plan(song, raw)
        self.assertEqual(self.ticks(plan), [0, 640, 960, 1120])
        self.assertEqual(next(e['at'] for e in plan['events'] if e['id'] == 'oa/n' and e['type'] == 'note_off'), [7, 6])

    def test_effects_follow_swung_head_duration(self):
        for effect, end in [('staccato', 320), ('palm_mute', 120), ('dead', 60),
                             ('bend', 640), ('vibrato', 640), ('grace', 640), ('tremolo_picking', 639)]:
            song, raw, head = self.fixture()
            song['score']['patterns']['A']['beats'].pop()
            if effect == 'bend':
                head[effect] = dict(points=[dict(position=0, value=0), dict(position=12, value=4)])
            elif effect == 'grace':
                head[effect] = dict(fret=2, value=16, velocity=47, on_beat=True)
            elif effect == 'tremolo_picking':
                head.update(tremolo_picking=dict(value=16), velocity=95)
            else:
                head[effect] = True
            plan = tab.playback_plan(song, raw)
            self.assertEqual(max(self.ticks(plan)), end)
            if effect == 'grace':
                self.assertEqual(self.ticks(plan), [0, 240, 240, 640])
            elif effect == 'tremolo_picking':
                self.assertEqual(self.ticks(plan), [0, 240, 240, 480, 480, 639])
            elif effect in ('bend', 'vibrato'):
                self.assertEqual(Fraction(*[e for e in plan['events'] if e['type'] == 'pitch'][-1]['at']) * 960, 640)

    def test_source_measure_phase_and_neighbors_do_not_reset_at_bar(self):
        song, raw, _ = self.fixture()
        song['score']['patterns']['A']['beats'][1]['at'] = [3, 2]
        song['score']['measures'] = [
            dict(id='one', meter=[3, 8], swing='eighth',
                 **{'from': dict(occurrence='oa', at=[0, 1])}, to=dict(occurrence='oa', at=[3, 2])),
            dict(id='two', meter=[3, 8], swing='eighth',
                 **{'from': dict(occurrence='oa', at=[3, 2])}, to=dict(occurrence='oa', at=[3, 1]))]
        self.assertEqual(self.ticks(tab.playback_plan(song, raw)), [0, 640, 1600, 1920])
        # The previous measure's mismatching duration cannot block a new measure's isolated second half.
        song['score']['patterns']['A']['beats'][0]['at'] = [5, 4]
        song['score']['patterns']['A']['beats'][0]['written']['value'] = 16
        self.assertEqual(self.ticks(tab.playback_plan(song, raw))[-2:], [1600, 1920])

    def test_clock_uses_authored_tempo_commands_and_written_source_stays(self):
        song, raw, _ = self.fixture()
        raw[0].rows[7][0] = parse_cell('... .. ... T3C')
        before = copy.deepcopy(raw)
        plan = tab.playback_plan(song, raw)
        self.assertEqual([e['seconds'] for e in plan['events']], [[0, 1], [3, 8], [3, 8], [17, 24]])
        self.assertEqual(raw, before)
        song, raw, head = self.fixture()
        song['score']['patterns']['A']['beats'] = [beat('first', [7, 2], [head], 8)]
        song['score']['patterns']['B']['beats'] = [beat('tail', [0, 1], [note('tail', 69, 1, 5)], 8)]
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                 'to': dict(occurrence='ob', note='tail')}]
        raw[1].rows[0][6] = parse_cell('... .. ... T3C')
        self.assertEqual(self.ticks(tab.playback_plan(song, raw)), [3520, 4320])

    def test_raw_local_extension_delay_and_inherited_state_refuse(self):
        for command in ('C-5 01 ... ...', '=== .. ... ...', '... 01 ... ...',
                        '... .. v32 ...', '... .. ... X40', '... .. ... M20'):
            song, raw, _ = self.fixture()
            raw[0].rows[7][0] = parse_cell(command)
            self.assertTrue(any('swing' in c['message'] for c in tab.authoring_view(song, raw)['conflicts']))
            with self.assertRaises(ValueError):
                tab.playback_plan(song, raw)
            raw[0].rows[7][0] = Cell()
            raw[0].rows[7][6] = parse_cell(command)
            tab.playback_plan(song, raw)
        song, raw, _ = self.fixture()
        song['score']['patterns']['A']['beats'][1]['notes'][0]['instrument'] = 0
        with self.assertRaisesRegex(ValueError, 'delayed swing requires an explicit source instrument'):
            tab.playback_plan(song, raw)
        song, raw, head = self.fixture()
        song['score']['patterns']['A']['beats'] = [beat('first', [1, 1], [head], 8)]
        head['instrument'] = 0
        raw[0].rows[0][0] = parse_cell('... 01 ... ...')
        self.assertTrue(tab.playback_plan(song, raw)['events'][0]['instrument_inherited'])

    def test_measure_coverage_and_arrangement_bounds_refuse_without_clipping(self):
        song, raw, _ = self.fixture()
        measure = song['score']['measures'][0]
        measure.update(meter=[1, 4], **{'from': dict(occurrence='oa', at=[1, 4])},
                       to=dict(occurrence='oa', at=[5, 4]))
        with self.assertRaisesRegex(ValueError, 'swing measure boundary'):
            tab.playback_plan(song, raw)
        song, raw, _ = self.fixture()
        song['orders'], song['score']['order_ids'] = ['A'], ['oa']
        beats = song['score']['patterns']['A']['beats']
        beats[0]['at'], beats[1]['at'] = [3, 1], [7, 2]
        beats[1]['notes'][0].update(pitch=69, fret=5)
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                 'to': dict(occurrence='oa', note='n2')}]
        view = tab.authoring_view(song, raw)
        self.assertIn('swing sounding end', view['conflicts'][0]['message'])
        with self.assertRaisesRegex(ValueError, 'exceeds arrangement end'):
            tab.playback_plan(song, raw)

    def test_delayed_slide_preserves_written_curve_or_refuses_pre_attack_controls(self):
        song, raw, head = self.fixture()
        beats = song['score']['patterns']['A']['beats']
        beats[0]['at'], beats[1]['at'] = [1, 2], [1, 1]
        head['slide'] = True
        with self.assertRaisesRegex(ValueError, 'swing with slide controls before the main attack'):
            tab.playback_plan(song, raw)
        song, raw, head = self.fixture('sixteenth')
        beats = song['score']['patterns']['A']['beats']
        beats[0]['at'], beats[1]['at'] = [1, 4], [1, 2]
        head['slide'] = True
        plan = tab.playback_plan(song, raw)
        self.assertEqual(next(e['at'] for e in plan['events'] if e['type'] == 'pitch'), [3, 8])

    def test_measure_set_toggles_swing_without_changing_notes_or_backing(self):
        song, raw, _ = self.fixture('none')
        before = copy.deepcopy(song)
        measure = dict(song['score']['measures'][0], swing='eighth')
        changed = tab.apply_score_edit(song, dict(op='measure_set', measure=measure))
        self.assertEqual(changed['score']['patterns'], song['score']['patterns'])
        self.assertEqual(self.ticks(tab.playback_plan(changed, raw)), [0, 640, 640, 960])
        plain = tab.apply_score_edit(changed, dict(op='measure_set', measure=dict(measure, swing='none')))
        self.assertEqual(plain, before)
        self.assertEqual(self.ticks(tab.playback_plan(plain, raw)), [0, 480, 480, 960])
        self.assertEqual(song, before)
        for bad in (None, True, 'triplet', 'eighth '):
            with self.assertRaisesRegex(ValueError, 'measure swing'):
                tab.apply_score_edit(song, dict(op='measure_set', measure=dict(measure, swing=bad)))


class TestNativeGrace(unittest.TestCase):
    def fixture(self, at=(1, 1), value=16, on_beat=False):
        song, raw = plan_fixture()
        head = dict(note('n', 69, 1, 5), grace=dict(fret=2, value=value, velocity=47, on_beat=on_beat))
        source = beat('head', list(at), [head])
        song['score']['patterns']['A']['beats'] = [source]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        return song, raw, source, head

    def notes(self, plan):
        return [(e['type'], Fraction(*e['at']) * 960, e['pitch'], e['velocity'])
                for e in plan['events'] if e['type'] in ('note_on', 'note_off')]

    def test_installed_duration_origin_vectors_and_ownership(self):
        for value in (16, 32, 64):
            for on in (False, True):
                for at in (0, 1):
                    with self.subTest(value=value, on=on, at=at):
                        song, raw, _, head = self.fixture((at, 1), value, on)
                        head['velocity'] = 95
                        before = copy.deepcopy(song)
                        plan = tab.playback_plan(song, raw, 48000)
                        length, start = 3840 // value, at * 960
                        shifted = on or start < length
                        g = start if shifted else start - length
                        m = start + length if shifted else start
                        self.assertEqual(self.notes(plan), [
                            ('note_on', g, 66, 47), ('note_off', g + length, 66, 47),
                            ('note_on', m, 69, 95), ('note_off', start + 960, 69, 95)])
                        grace = [e for e in plan['events'] if e.get('role') == 'grace']
                        self.assertEqual(len(grace), 2)
                        self.assertTrue(all(e['id'] == 'oa/n/grace' and e['source_id'] == 'oa/n'
                                            and e['note'] == 'n' for e in grace))
                        position = plan['positions'][0]
                        self.assertEqual((position['id'], position['attack_id'], position['at']),
                                         ('oa/n', 'oa/n', [at, 1]))
                        self.assertEqual(Fraction(*position['sounding_start']) * 960, m)
                        self.assertEqual(position['sounding_start_frame'],
                                         next(e['frame'] for e in plan['events'] if e['id'] == 'oa/n'))
                        self.assertEqual(song, before)
                        self.assertEqual(tab.playback_plan(yaml.safe_load(yaml.safe_dump(song)), raw, 48000), plan)

    def test_near_origin_dead_gap_and_fractional_onset(self):
        song, raw, _, head = self.fixture((1, 8))
        plan = tab.playback_plan(song, raw)
        self.assertEqual([t for _, t, _, _ in self.notes(plan)], [120, 360, 360, 1080])
        head['grace']['value'] = 32
        self.assertEqual([t for _, t, _, _ in self.notes(tab.playback_plan(song, raw))], [0, 120, 120, 1080])
        for on in (False, True):
            song, raw, _, head = self.fixture(on_beat=on)
            head['grace']['dead'] = True
            self.assertEqual([t for _, t, _, _ in self.notes(tab.playback_plan(song, raw))],
                             [960, 1020, 1200, 1920] if on else [720, 780, 960, 1920])
            song, raw, source, _ = self.fixture((4, 13), on_beat=on)
            source['written'].update(value=8, tuplet=[13, 8])
            plan = tab.playback_plan(song, raw)
            origin = Fraction(4, 13) * 960
            self.assertEqual([t - origin for _, t, _, _ in self.notes(plan)],
                             [0, 240, 240, 295] if on else [-240, 0, 0, 295])

    def test_velocity_volume_transitions_and_pitch_resolution(self):
        song, raw, _, head = self.fixture()
        head['volume'] = 32
        baseline = tab.playback_plan(song, raw)
        self.assertIsNone(next(e['velocity'] for e in baseline['events'] if e['id'] == 'oa/n'))
        self.assertTrue(all(e['volume'] == 32 for e in baseline['events']))
        for transition in ('none', 'slide', 'bend', 'hammer'):
            head['grace']['transition'] = transition
            self.assertEqual(tab.playback_plan(song, raw), baseline)
        for velocity in (0, 1, 127):
            head['grace']['velocity'] = velocity
            plan = tab.playback_plan(song, raw)
            self.assertEqual([e['velocity'] for e in plan['events'] if e.get('role') == 'grace'],
                             [velocity, velocity])
        head.update(velocity=95, ghost=True)
        self.assertEqual(next(e['velocity'] for e in tab.playback_plan(song, raw)['events']
                              if e['id'] == 'oa/n' and e['type'] == 'note_on'), 79)
        song['score']['tracks']['guitar']['capo'] = 2
        head['pitch'] = 71
        self.assertEqual(tab.playback_plan(song, raw)['events'][0]['pitch'], 68)
        projected = tab.project_score(song, raw)
        self.assertEqual(sum(c.note is not None and c.note < 120 for p in projected.patterns for row in p.rows for c in row), 2)

    def test_ties_ignore_continuation_grace_and_keep_logical_heads(self):
        song, raw, _, head = self.fixture(on_beat=True)
        head['velocity'] = 95
        continuation = dict(note('tail', 69, 1, 5), velocity=31, grace=dict(head['grace']))
        song['score']['patterns']['A']['beats'].append(beat('tail', [2, 1], [continuation]))
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                 'to': dict(occurrence='oa', note='tail')}]
        plan = tab.playback_plan(song, raw)
        self.assertEqual([t for _, t, _, _ in self.notes(plan)], [960, 1200, 1200, 2880])
        self.assertTrue(all(p['attack_id'] == 'oa/n' for p in plan['positions']))
        del head['grace']
        self.assertEqual(self.notes(tab.playback_plan(song, raw)),
                         [('note_on', 960, 69, 95), ('note_off', 2880, 69, 95)])

    def test_tempo_boundary_uses_head_tempo_for_dead_grace(self):
        song, raw, source, head = self.fixture((0, 1))
        head['grace']['dead'] = True
        song['module']['tempo'] = 60
        song['score']['patterns']['A']['beats'] = []
        song['score']['patterns']['B']['beats'] = [source]
        raw[1].rows[0][6] = parse_cell('... .. ... TF0')
        plan = tab.playback_plan(song, raw, 48000)
        self.assertEqual([t for _, t, _, _ in self.notes(plan)], [3600, 3720, 3840, 4800])
        self.assertEqual([e['seconds'] for e in plan['events']], [[15, 4], [31, 8], [4, 1], [17, 4]])
        self.assertTrue(all(e['occurrence'] == 'ob' for e in plan['events']))
        self.assertLess(Fraction(*plan['events'][0]['at']), Fraction(*plan['occurrences'][1]['at']))

    def test_chord_independent_durations_and_source_order(self):
        song, raw, source, _ = self.fixture(on_beat=True)
        source['notes'].append(dict(note('n2', 62, 2, 3),
                                    grace=dict(fret=1, value=64, velocity=47, on_beat=True)))
        plan = tab.playback_plan(song, raw)
        self.assertEqual([(e['id'], e['at']) for e in plan['events'] if e['type'] == 'note_on'],
                         [('oa/n/grace', [1, 1]), ('oa/n2/grace', [1, 1]),
                          ('oa/n2', [17, 16]), ('oa/n', [5, 4])])

    def test_effects_follow_main_delay_and_keep_grace_ordinary(self):
        for effect in ('bend', 'tremolo_bar', 'vibrato', 'harmonic', 'trill', 'tremolo_picking', 'let_ring'):
            song, raw, _, head = self.fixture(on_beat=True)
            head['velocity'] = 95
            if effect in ('bend', 'tremolo_bar'):
                head[effect] = dict(points=[dict(position=0, value=0), dict(position=12, value=4)])
            elif effect == 'harmonic':
                head[effect] = dict(type='semi')
            elif effect in ('trill', 'tremolo_picking'):
                head[effect] = dict(value=16, **({'fret': 7} if effect == 'trill' else {}))
            else:
                head[effect] = True
            if effect == 'let_ring':
                song['score']['patterns']['A']['beats'].append(beat('other', [2, 1], [note('other', 62, 2, 3)]))
            plan = tab.playback_plan(song, raw)
            grace = [e for e in plan['events'] if e.get('role') == 'grace']
            self.assertTrue(all(e['pitch'] == 66 and e['velocity'] == 47 and 'layers' not in e for e in grace))
            if effect in ('trill', 'tremolo_picking'):
                pulses = [e for e in plan['events'] if 'pulse' in e]
                self.assertEqual(len(pulses), 6)
                self.assertEqual((pulses[0]['at'], pulses[-1]['at']), ([5, 4], [1919, 960]))
            elif effect in ('bend', 'tremolo_bar', 'vibrato'):
                pitches = [e for e in plan['events'] if e['type'] == 'pitch']
                self.assertGreaterEqual(Fraction(*pitches[0]['at']), Fraction(5, 4))
                self.assertEqual(pitches[-1]['at'], [2, 1])
            else:
                self.assertEqual(next(e['at'] for e in plan['events'] if e['id'] == 'oa/n' and e['type'] == 'note_off'),
                                 [3 if effect == 'let_ring' else 2, 1])

    def test_exhausted_main_bounds_and_inherited_instrument_refusals(self):
        for value in (16, 32):
            song, raw, source, head = self.fixture((0, 1), on_beat=True)
            source['written']['value'] = value
            for repeat in (False, True):
                if repeat:
                    head.update(tremolo_picking=dict(value=16), velocity=95)
                with self.assertRaisesRegex(ValueError, 'grace delay exhausts'):
                    tab.playback_plan(song, raw)
        for gate in ('palm_mute', 'dead'):
            song, raw, _, head = self.fixture(on_beat=True)
            head[gate] = True
            with self.assertRaisesRegex(ValueError, 'grace delay exhausts'):
                tab.playback_plan(song, raw)
        song, raw, _, head = self.fixture()
        head['instrument'] = 0
        raw[0].rows[0][0] = parse_cell('... 01 ... ...')
        with self.assertRaisesRegex(ValueError, 'grace requires an explicit source instrument'):
            tab.playback_plan(song, raw)
        song, raw, source, head = self.fixture((2, 1), on_beat=True)
        song['orders'], song['score']['order_ids'] = ['A'], ['oa']
        head['let_ring'] = True
        song['score']['patterns']['A']['beats'].append(beat('last', [3, 1], [
            dict(note('tie', 69, 1, 5), let_ring=True), note('other', 62, 2, 3)]))
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                 'to': dict(occurrence='oa', note='tie')}]
        with self.assertRaisesRegex(ValueError, 'grace/main duration exceeds arrangement bounds'):
            tab.playback_plan(song, raw)

    def test_short_remaining_repetition_keeps_grace_and_written_position(self):
        song, raw, source, head = self.fixture((0, 1), on_beat=True)
        source['written']['tuplet'] = [192, 49]  # 245 ticks; five remain after grace.
        head.update(tremolo_picking=dict(value=16), velocity=95)
        plan = tab.playback_plan(song, raw)
        self.assertEqual(len(plan['events']), 2)
        self.assertTrue(all(e.get('role') == 'grace' for e in plan['events']))
        self.assertEqual((plan['positions'][0]['attack_id'], plan['positions'][0]['sounding_start']),
                         ('oa/n', [1, 4]))

    def test_before_grace_overlap_uses_context_but_dead_gap_and_other_channel_do_not(self):
        song, raw, _, head = self.fixture()
        previous = beat('before', [0, 1], [note('before', 67, 1, 3)])
        song['score']['patterns']['A']['beats'].insert(0, previous)
        plan = tab.playback_plan(song, raw)
        self.assertTrue(all('context' in e for e in plan['events'] if e['type'] == 'note_on'))
        self.assertEqual(next(e['at'] for e in plan['events'] if e['id'] == 'oa/before' and e['type'] == 'note_off'), [1, 1])
        previous['notes'][0]['channel'] = 2
        self.assertFalse(any('context' in e for e in tab.playback_plan(song, raw)['events']))
        previous['notes'][0].pop('channel')
        previous['at'], previous['written']['value'] = [7, 8], 32
        head['grace']['dead'] = True  # Grace .75..8125; predecessor .875..1.
        tab.playback_plan(song, raw)

    def test_backing_prefix_and_delayed_attack_local_controls_refuse_at_original_time(self):
        for on in (False, True):
            for command in ('C-5 01 ... ...', '=== .. ... ...', '... 01 ... ...',
                            '... .. v32 ...', '... .. ... X40', '... .. ... D01', '... .. ... M20'):
                song, raw, _, _ = self.fixture(on_beat=on)
                row = 13 if on else 10
                raw[0].rows[row][0] = parse_cell(command)
                view = tab.authoring_view(song, raw)
                self.assertTrue(any('grace' in c['message'] for c in view['conflicts']))
                with self.assertRaises(ValueError):
                    tab.playback_plan(song, raw)
                raw[0].rows[row][0] = Cell()
                raw[0].rows[row][6] = parse_cell(command)
                tab.playback_plan(song, raw)
            for command in ('... .. ... T53', '... .. ... V40'):
                song, raw, _, _ = self.fixture(on_beat=on)
                raw[0].rows[13 if on else 10][0] = parse_cell(command)
                tab.playback_plan(song, raw)
        song, raw, _, _ = self.fixture(on_beat=True)
        raw[0].rows[15][0] = parse_cell('... .. v32 ...')  # Exactly the delayed attack.
        with self.assertRaisesRegex(ValueError, 'grace delayed attack'):
            tab.playback_plan(song, raw)

    def test_held_parent_upgrades_for_grace_but_other_channels_keep_hold(self):
        song, raw, _, head = self.fixture((3, 1))
        song['score']['patterns']['A']['beats'][:0] = [
            beat('ring', [0, 1], [dict(note('ring', 69, 1, 5), let_ring=True)]),
            beat('next', [1, 1], [note('next', 71, 1, 7)])]
        self.assertTrue(all('context' in e for e in tab.playback_plan(song, raw)['events'] if e['type'] == 'note_on'))
        head['channel'] = 2
        self.assertTrue(any(e.get('hold') for e in tab.playback_plan(song, raw)['events']))

    def test_schema_edit_clear_and_slide_control_boundary(self):
        song, raw, _, head = self.fixture(on_beat=True)
        before = copy.deepcopy(song)
        cleared = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='head',
                                                  note=dict(id='n', grace=None)))
        self.assertNotIn('grace', cleared['score']['patterns']['A']['beats'][0]['notes'][0])
        self.assertEqual(song, before)
        for field, value in [('fret', True), ('fret', 30), ('value', 8), ('value', True),
                             ('velocity', None), ('velocity', 128), ('on_beat', 1),
                             ('dead', None), ('transition', 'legato'), ('unknown', 1)]:
            bad = copy.deepcopy(song)
            bad['score']['patterns']['A']['beats'][0]['notes'][0]['grace'][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                tab.validate_score(bad)
        for grace in ({}, 'bad', dict(fret=2, value=16)):
            with self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='head',
                                                note=dict(id='n', pitch=70, grace=grace)))
        invalid = copy.deepcopy(song)
        invalid['score']['tracks']['guitar']['tuning'][0] = 119
        invalid['score']['patterns']['A']['beats'][0]['notes'][0].update(pitch=119, fret=0)
        with self.assertRaisesRegex(ValueError, 'grace exceeds native pitch'):
            tab.validate_score(invalid)
        head['slide'] = True
        song['score']['patterns']['A']['beats'].append(beat('target', [2, 1], [note('target', 71, 1, 7)]))
        with self.assertRaisesRegex(ValueError, 'slide controls before the main attack'):
            tab.playback_plan(song, raw)
        head['grace']['value'] = 64
        pitches = [e for e in tab.playback_plan(song, raw)['events'] if e['type'] == 'pitch']
        self.assertEqual(pitches[0]['at'], [9, 8])  # Written-origin +120 ticks, not delayed-origin +120.


class TestNativeLetRing(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        head = dict(note('n', 69, 1, 5), let_ring=True)
        song['score']['patterns']['A']['beats'] = [
            beat('head', [0, 1], [head]),
            beat('other', [1, 1], [note('other', 62, 2, 3)]),
            beat('rest', [2, 1], [])]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        return song, raw, head

    def release(self, song, raw):
        return next(e for e in tab.playback_plan(song, raw)['events']
                    if e['type'] == 'note_off' and e['id'] == 'oa/n')

    def test_extension_without_velocity_preserves_source_and_written_ownership(self):
        song, raw, _ = self.fixture()
        before = copy.deepcopy(song)
        plan = tab.playback_plan(song, raw)
        self.assertEqual(self.release(song, raw)['at'], [2, 1])
        head = plan['positions'][0]
        self.assertEqual((head['id'], head['attack_id'], head['end'], head['sounding_end']),
                         ('oa/n', 'oa/n', [1, 1], [2, 1]))
        self.assertIsNone(next(e for e in plan['events'] if e['id'] == 'oa/n')['velocity'])
        self.assertNotIn('gate_effect', head)
        view = tab.authoring_view(song, raw)
        owner = next(o for o in view['ownership'] if o['id'] == 'oa/n')
        self.assertEqual((owner['at'], owner['end']), ([0, 1], [1, 1]))
        self.assertFalse(view['conflicts'])
        self.assertEqual(song, before)
        self.assertEqual(tab.playback_plan(yaml.safe_load(yaml.safe_dump(song)), raw), plan)
        projected = tab.project_score(song, raw)
        self.assertEqual(projected.patterns[0].rows[24][0].note, NOTE_OFF)
        self.assertEqual(song, before)

    def test_rest_absence_other_voice_and_other_string_order(self):
        for case, end in [('alone', 1), ('rest', 1), ('gap', 2), ('other-voice', 1),
                          ('chain', 3)]:
            with self.subTest(case=case):
                song, raw, _ = self.fixture()
                beats = song['score']['patterns']['A']['beats']
                if case == 'alone':
                    beats[1:] = []
                elif case == 'rest':
                    beats[1]['notes'] = []
                    beats[2] = beat('late', [2, 1], [dict(note('late', 62, 2, 3), let_ring=True)])
                elif case == 'gap':
                    beats[1]['at'] = [3, 1]
                    beats[1]['notes'][0]['let_ring'] = True
                    beats.pop()
                elif case == 'other-voice':
                    beats[1]['voice'] = 1
                else:
                    beats[1]['notes'][0]['let_ring'] = True
                    beats[2] = beat('last', [2, 1], [note('last', 64, 2, 5)])
                    # That unmarked same-string replacement overlaps "other";
                    # give its new attack an independent parent for this scan test.
                    beats[2]['notes'][0]['channel'] = 2
                self.assertEqual(self.release(song, raw)['at'], [end, 1])

    def test_ties_enable_or_end_ring_and_head_gates_apply_after_scan(self):
        for head_ring, continuation_ring, gate, end in [
                (True, True, None, [3, 1]), (True, False, None, [2, 1]),
                (False, True, None, [3, 1]), (False, True, 'staccato', [3, 2]),
                (False, True, 'palm_mute', [1, 8]), (False, True, 'dead', [1, 16])]:
            with self.subTest(head_ring=head_ring, continuation_ring=continuation_ring, gate=gate):
                song, raw, head = self.fixture()
                head['let_ring'] = head_ring
                if gate:
                    head[gate] = True
                beats = song['score']['patterns']['A']['beats']
                beats[1] = beat('tie', [1, 1], [dict(note('tie', 69, 1, 5),
                                                   let_ring=continuation_ring)])
                beats[2] = beat('other', [2, 1], [dict(note('other', 62, 2, 3), let_ring=True)])
                song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                         'to': dict(occurrence='oa', note='tie')}]
                self.assertEqual(self.release(song, raw)['at'], end)
                positions = tab.playback_plan(song, raw)['positions'][:2]
                self.assertTrue(all(p['attack_id'] == 'oa/n' and p['sounding_end'] == end for p in positions))

    def test_fractional_ticks_keep_exact_head_onset_and_tie_carry(self):
        for enters, times in ((7, 4), (13, 8)):
            for kind in ('other', 'ties', 'unmarked', 'gate'):
                with self.subTest(enters=enters, kind=kind):
                    song, raw, head = self.fixture()
                    step = Fraction(times, 2 * enters)
                    beats = [beat('head', [step.numerator, step.denominator], [head], 8, [enters, times])]
                    head['let_ring'] = kind != 'gate'
                    if kind == 'gate':
                        head['staccato'] = True
                    for i in (2, 3):
                        at = step * i
                        item = dict(note(f'n{i}', 62 if kind == 'other' else 69,
                                         2 if kind == 'other' else 1, 3 if kind == 'other' else 5),
                                    let_ring=not (kind == 'unmarked' and i == 3))
                        beats.append(beat(f'b{i}', [at.numerator, at.denominator], [item], 8, [enters, times]))
                        if kind != 'other':
                            song['score']['ties'].append({
                                'from': dict(occurrence='oa', note='n' if i == 2 else 'n2'),
                                'to': dict(occurrence='oa', note=f'n{i}')})
                    song['score']['patterns']['A']['beats'] = beats
                    expected = (822 if enters == 7 else 886 if kind in ('ties', 'gate') else 885)
                    if kind == 'gate':
                        expected //= 2
                    release = Fraction(*self.release(song, raw)['at'])
                    self.assertEqual(release, step + Fraction(expected, 960))
                    attack = next(e for e in tab.playback_plan(song, raw)['events'] if e['type'] == 'note_on')
                    self.assertEqual(Fraction(*attack['at']), step)

    def test_measure_boundary_tempo_and_reused_occurrences_are_linear(self):
        song, raw, head = self.fixture()
        song['score']['patterns']['A']['beats'] = [beat('head', [0, 1], [head], 1)]
        song['score']['patterns']['B']['beats'] = [
            beat('other', [0, 1], [dict(note('other', 62, 2, 3), let_ring=True)])]
        raw[1].rows[0][6] = parse_cell('... .. ... T3C')
        release = self.release(song, raw)
        self.assertEqual((release['at'], release['seconds']), ([5, 1], [3, 1]))
        song['orders'] = ['A', 'B', 'A', 'B']
        song['score']['order_ids'] = ['oa', 'ob', 'oc', 'od']
        plan = tab.playback_plan(song, raw)
        self.assertEqual([e['at'] for e in plan['events'] if e['type'] == 'note_off' and e['note'] == 'n'],
                         [[5, 1], [13, 1]])

    def test_tied_chord_double_duration_beyond_arrangement_is_visible_but_refused(self):
        song, raw, head = self.fixture()
        song['orders'], song['score']['order_ids'] = ['A'], ['oa']
        song['score']['patterns']['A']['beats'] = [
            beat('head', [2, 1], [head]),
            beat('last', [3, 1], [dict(note('tie', 69, 1, 5), let_ring=True), note('other', 62, 2, 3)])]
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                 'to': dict(occurrence='oa', note='tie')}]
        view = tab.authoring_view(song, raw)
        position = next(p for p in view['positions'] if p['kind'] == 'note' and p['id'] == 'oa/n')
        self.assertEqual(position['sounding_end'], [5, 1])
        self.assertIn('exceeds arrangement end', view['conflicts'][0]['message'])
        with self.assertRaisesRegex(ValueError, 'let_ring sounding end 5 exceeds arrangement end 4'):
            tab.playback_plan(song, raw)

    def test_pitch_harmonic_and_repetition_consume_extended_duration(self):
        for technique in ('bend', 'tremolo_bar', 'vibrato', 'harmonic', 'trill', 'tremolo_picking'):
            song, raw, head = self.fixture()
            if technique in ('bend', 'tremolo_bar'):
                head[technique] = dict(points=[dict(position=0, value=0), dict(position=12, value=4)])
            elif technique == 'vibrato':
                head[technique] = True
            elif technique == 'harmonic':
                head.update(harmonic=dict(type='semi'), velocity=95)
            else:
                head[technique] = dict(value=16, **({'fret': 7} if technique == 'trill' else {}))
                head['velocity'] = 95
            plan = tab.playback_plan(song, raw)
            if technique in ('trill', 'tremolo_picking'):
                pulses = [e for e in plan['events'] if e.get('source_id') == 'oa/n']
                self.assertEqual(len(pulses), 16)
                self.assertEqual(pulses[-1]['at'], [1919, 960])
            else:
                self.assertEqual(self.release(song, raw)['at'], [2, 1])
                if technique != 'harmonic':
                    pitches = [e for e in plan['events'] if e['type'] == 'pitch']
                    self.assertEqual((pitches[-1]['at'], pitches[-1]['bend_value']), ([2, 1], 64))

    def test_same_parent_hold_admission_and_chord_order_preserve_release(self):
        for repetition in (False, True):
            song, raw, head = self.fixture()
            song['score']['patterns']['A']['beats'][1]['notes'] = [note('next', 71, 1, 7)]
            if repetition:
                head.update(trill=dict(fret=7, value=16), velocity=95)
            view = tab.authoring_view(song, raw)
            position = next(p for p in view['positions'] if p['kind'] == 'note' and p['id'] == 'oa/n')
            self.assertEqual(position['sounding_end'], [2, 1])
            if repetition:
                self.assertFalse(view['conflicts'])
                self.assertTrue(all('context' in e for e in tab.playback_plan(song, raw)['events'] if e['type'] == 'note_on'))
            else:
                self.assertFalse(view['conflicts'])
                plan = tab.playback_plan(song, raw)
                self.assertEqual([e['id'] for e in plan['events'] if e.get('hold')], ['oa/n'])
                self.assertEqual(self.release(song, raw)['at'], [2, 1])
        for reverse, end in ((False, [1, 1]), (True, [2, 1])):
            song, raw, _ = self.fixture()
            chord = [dict(note('same', 69, 1, 5), let_ring=True), note('other', 62, 2, 3)]
            song['score']['patterns']['A']['beats'][1]['notes'] = chord[::-1] if reverse else chord
            view = tab.authoring_view(song, raw)
            p = next(p for p in view['positions'] if p['kind'] == 'note' and p['id'] == 'oa/n')
            self.assertEqual(p['sounding_end'], end)
            self.assertFalse(view['conflicts'])
            self.assertEqual(any(e.get('hold') for e in tab.playback_plan(song, raw)['events']), reverse)

    def test_held_overlap_refuses_inheritance_layers_and_parent_local_controls(self):
        for kind in ('inherited', 'harmonic', 'later_harmonic'):
            song, raw, head = self.fixture()
            later = note('next', 71, 1, 7)
            song['score']['patterns']['A']['beats'][1]['notes'] = [later]
            if kind == 'inherited':
                head['instrument'] = 0
            else:
                target = later if kind == 'later_harmonic' else head
                target.update(harmonic=dict(type='semi', data=0), velocity=95)
            if kind == 'inherited':
                with self.assertRaisesRegex(ValueError, 'unsupported let_ring overlap'):
                    tab.playback_plan(song, raw)
            else:
                self.assertTrue(all('context' in e for e in tab.playback_plan(song, raw)['events'] if e['type'] == 'note_on'))
        for command in ('... .. v32 ...', '... .. ... X40', '... .. ... D01', '... .. ... M20'):
            song, raw, _ = self.fixture()
            song['score']['patterns']['A']['beats'][1]['notes'] = [note('next', 71, 1, 7)]
            raw[0].rows[18][0] = parse_cell(command)
            view = tab.authoring_view(song, raw)
            self.assertIn('held let_ring overlap cannot share raw', view['conflicts'][0]['message'])
            with self.assertRaisesRegex(ValueError, 'held let_ring overlap cannot share raw'):
                tab.playback_plan(song, raw)
            raw[0].rows[18][0] = Cell()
            raw[0].rows[24][0] = parse_cell(command)
            self.assertIn('entire backing', tab.authoring_view(song, raw)['conflicts'][0]['message'])
        for command in ('... .. ... T53', '... .. ... V40'):
            song, raw, _ = self.fixture()
            song['score']['patterns']['A']['beats'][1]['notes'] = [note('next', 71, 1, 7)]
            raw[0].rows[18][0] = parse_cell(command)
            self.assertTrue(any(e.get('hold') for e in tab.playback_plan(song, raw)['events']))

    def test_raw_extended_conflicts_are_shared_and_end_boundary_is_allowed(self):
        for cell in ('C-5 01 ... ...', '=== .. ... ...', '... 01 ... ...'):
            song, raw, _ = self.fixture()
            raw[0].rows[18][0] = parse_cell(cell)
            view = tab.authoring_view(song, raw)
            conflict = view['conflicts'][0]
            self.assertEqual((conflict['id'], conflict['row'], conflict['at']), ('oa/n', [18, 1], [3, 2]))
            with self.assertRaisesRegex(ValueError, 'raw .* conflicts with extended let_ring sustain'):
                tab.playback_plan(song, raw)
            raw[0].rows[18][0] = Cell()
            raw[0].rows[24][0] = parse_cell(cell)
            self.assertFalse(tab.authoring_view(song, raw)['conflicts'])
            tab.playback_plan(song, raw)
        song, raw, head = self.fixture()
        song['score']['patterns']['A']['beats'] = [beat('head', [0, 1], [head], 1)]
        song['score']['patterns']['B']['beats'] = [beat('other', [0, 1], [note('other', 62, 2, 3)])]
        raw[1].rows[6][0] = parse_cell('... 01 ... ...')
        conflict = tab.authoring_view(song, raw)['conflicts'][0]
        self.assertEqual((conflict['occurrence'], conflict['pattern'], conflict['row']), ('ob', 'B', [6, 1]))

    def test_repetition_tail_does_not_create_false_overlap(self):
        song, raw, head = self.fixture()
        head.update(trill=dict(fret=7, value=16), velocity=95)
        song['score']['patterns']['A']['beats'].append(
            beat('tail', [1919, 960], [note('tail', 71, 1, 7)], 64, voice=1))
        plan = tab.playback_plan(song, raw)
        self.assertEqual(next(e['at'] for e in plan['events'] if e['id'] == 'oa/tail'), [1919, 960])

    def test_schema_setter_exclusions_and_unresolved_string_refusal(self):
        song, raw, head = self.fixture()
        for bad in (None, 1, 'true'):
            head['let_ring'] = bad
            with self.assertRaisesRegex(ValueError, 'let_ring must be boolean'):
                tab.validate_score(song)
        head['let_ring'] = True
        for gate in ('palm_mute', 'staccato'):
            head[gate] = True
            with self.assertRaisesRegex(ValueError, 'let_ring conflicts'):
                tab.validate_score(song)
            del head[gate]
            edit = dict(op='note_set', pattern='A', beat='head', note=dict(id='n', **{gate: True}))
            gated = tab.apply_score_edit(song, edit)
            self.assertNotIn('let_ring', gated['score']['patterns']['A']['beats'][0]['notes'][0])
            ringed = tab.apply_score_edit(gated, dict(op='note_set', pattern='A', beat='head',
                                                     note=dict(id='n', let_ring=True)))
            self.assertNotIn(gate, ringed['score']['patterns']['A']['beats'][0]['notes'][0])
            edit['note']['let_ring'] = True
            with self.assertRaisesRegex(ValueError, 'choose let_ring'):
                tab.apply_score_edit(song, edit)
        cleared = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='head',
                                                  note=dict(id='n', let_ring=False)))
        self.assertEqual(self.release(cleared, raw)['at'], [1, 1])
        head.update(pitch=0, string=None, fret=None)
        with self.assertRaisesRegex(ValueError, 'let_ring needs resolved string/fret'):
            tab.playback_plan(song, raw)


class TestNativeRepetition(unittest.TestCase):
    def fixture(self, effect='trill', value=16):
        song, raw = plan_fixture()
        item = dict(note('n', 69, 1, 5), velocity=95)
        item[effect] = dict(value=value, **({'fret': 7} if effect == 'trill' else {}))
        source = beat('b', [0, 1], [item])
        song['score']['patterns']['A']['beats'] = [source]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        return song, raw, source, item

    def vector(self, plan, origin=Fraction(0)):
        ons = [e for e in plan['events'] if e['type'] == 'note_on']
        offs = {e['id']: e for e in plan['events'] if e['type'] == 'note_off'}
        return [((Fraction(*e['at']) - origin) * 960,
                 (Fraction(*offs[e['id']]['at']) - origin) * 960, e['pitch']) for e in ons]

    def test_rates_pulse_identity_and_logical_ownership(self):
        for effect, rates in [('trill', (4, 8, 16, 32, 64)), ('tremolo_picking', (8, 16, 32))]:
            for rate in rates:
                with self.subTest(effect=effect, rate=rate):
                    song, raw, _, item = self.fixture(effect, rate)
                    before = copy.deepcopy(song)
                    plan = tab.playback_plan(song, raw, 48000)
                    length, count = 3840 // rate, rate // 4
                    self.assertEqual(self.vector(plan), [
                        (i * length, min((i + 1) * length, 959),
                         71 if effect == 'trill' and i % 2 else 69) for i in range(count)])
                    self.assertEqual(plan['positions'][0]['attack_id'], 'oa/n')
                    self.assertEqual(plan['positions'][0]['pitch'], item['pitch'])
                    self.assertEqual(plan['positions'][0]['instrument'], 1)
                    for event in plan['events']:
                        self.assertEqual(event['id'], f"oa/n/pulse/{event['pulse']}")
                        self.assertEqual(event['source_id'], 'oa/n')
                        self.assertEqual((event['occurrence'], event['pattern'], event['beat'], event['note']),
                                         ('oa', 'A', 'b', 'n'))
                        self.assertEqual((event['authored_velocity'], event['velocity']), (95, 95))
                    self.assertEqual(song, before)
                    self.assertEqual(tab.playback_plan(yaml.safe_load(yaml.safe_dump(song)), raw, 48000), plan)
                    # Equal-frame retriggers release the previous pulse first.
                    for left, right in zip(plan['events'], plan['events'][1:]):
                        if left['frame'] == right['frame']:
                            self.assertEqual((left['type'], right['type']), ('note_off', 'note_on'))

    def test_dots_tuplets_clipping_and_short_tail(self):
        for value, dots, division, rate, expected in [
                (4, 1, [1, 1], 16, [(i * 240, min((i + 1) * 240, 1439)) for i in range(6)]),
                (4, 0, [13, 8], 16, [(0, 240), (240, 480), (480, 589)]),
                (4, 0, [7, 4], 64, [(i * 60, (i + 1) * 60) for i in range(9)])]:
            with self.subTest(division=division, dots=dots):
                song, raw, source, _ = self.fixture(value=rate)
                source['written'] = dict(value=value, dots=dots, tuplet=division)
                vector = self.vector(tab.playback_plan(song, raw))
                self.assertEqual([(a, b) for a, b, _ in vector], expected)

    def test_fractional_tie_carry_and_head_gate(self):
        for gate, expected in [
                (None, [(0, 240), (240, 480), (480, 720), (720, 885)]),
                ('staccato', [(0, 240), (240, 442)]),
                ('palm_mute', [(0, 119)])]:
            with self.subTest(gate=gate):
                song, raw, source, item = self.fixture()
                source['at'] = [4, 13]
                source['written'].update(value=8, tuplet=[13, 8])
                if gate:
                    item[gate] = True
                for index in (2, 3):
                    continuation = beat(f'b{index}', [4 * index, 13],
                                        [dict(note(f'n{index}', 69, 1, 5), velocity=31)], 8, [13, 8])
                    song['score']['patterns']['A']['beats'].append(continuation)
                    song['score']['ties'].append(dict(
                        **{'from': dict(occurrence='oa', note='n' if index == 2 else 'n2')},
                        to=dict(occurrence='oa', note=f'n{index}')))
                plan = tab.playback_plan(song, raw)
                self.assertEqual([(a, b) for a, b, _ in self.vector(plan, Fraction(4, 13))], expected)
                self.assertTrue(all(e['velocity'] == 95 for e in plan['events']))
                self.assertEqual([p['attack_id'] for p in plan['positions']], ['oa/n'] * 3)
                self.assertEqual(plan['events'][0]['at'], [4, 13])
                if gate is None:
                    self.assertEqual(plan['events'][-1]['at'], [1023, 832])

    def test_zero_pulses_keep_resolved_written_position(self):
        song, raw, source, item = self.fixture()
        # 60/6 = 10 ticks: TG's strict tick+10 < duration test emits nothing.
        source['written'].update(value=64, tuplet=[6, 1])
        plan = tab.playback_plan(song, raw)
        self.assertEqual(plan['events'], [])
        self.assertEqual(len(plan['positions']), 1)
        self.assertEqual((plan['positions'][0]['attack_id'], plan['positions'][0]['instrument']),
                         ('oa/n', 1))
        # A one-tick chain gated by staccato becomes zero ticks, still notation.
        source['written']['tuplet'] = [60, 1]
        item['staccato'] = True
        gated = tab.playback_plan(song, raw)
        self.assertEqual(gated['events'], [])
        self.assertEqual(gated['positions'][0]['sounding_end'], [0, 1])
        del item['velocity']
        with self.assertRaisesRegex(ValueError, 'explicit authored MIDI velocity'):
            tab.playback_plan(song, raw)

    def test_untied_heads_restart_and_continuation_effect_does_not_start(self):
        song, raw, source, item = self.fixture(value=8)
        source['written']['value'] = 8
        second = beat('b2', [1, 2], [dict(item, id='n2')], 8)
        song['score']['patterns']['A']['beats'].append(second)
        self.assertEqual(self.vector(tab.playback_plan(song, raw)), [(0, 479, 69), (480, 959, 69)])
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                 'to': dict(occurrence='oa', note='n2')}]
        self.assertEqual(self.vector(tab.playback_plan(song, raw)), [(0, 480, 69), (480, 959, 71)])
        del item['trill']
        del item['velocity']
        self.assertEqual(self.vector(tab.playback_plan(song, raw)), [(0, 960, 69)])

    def test_tempo_boundary_and_head_owned_cross_occurrence_pulses(self):
        for effect in ('trill', 'tremolo_picking'):
            song, raw, source, item = self.fixture(effect, 8)
            song['module']['tempo'] = 240
            source['at'] = [15, 4]
            source['written']['value'] = 16
            song['score']['patterns']['B']['beats'] = [
                beat('last', [0, 1], [dict(note('lastn', 69, 1, 5), velocity=31)])]
            song['score']['ties'] = [{'from': dict(occurrence='oa', note='n'),
                                     'to': dict(occurrence='ob', note='lastn')}]
            raw[1].rows[0][6] = parse_cell('... .. ... T3C')
            plan = tab.playback_plan(song, raw, 48000)
            self.assertEqual(self.vector(plan), [(3600, 4080, 69),
                             (4080, 4560, 71 if effect == 'trill' else 69), (4560, 4799, 69)])
            middle = next(e for e in plan['events'] if e['type'] == 'note_on' and e['pulse'] == 1)
            self.assertEqual((middle['at'], middle['seconds'], middle['frame'], middle['occurrence']),
                             ([17, 4], [5, 4], 60000, 'oa'))
            item['palm_mute'] = True
            item[effect]['value'] = 32
            gated = tab.playback_plan(song, raw, 48000)
            self.assertEqual(self.vector(gated), [(3600, 3720, 69),
                             (3720, 3839, 71 if effect == 'trill' else 69)])

    def test_velocity_dynamics_hammer_and_harmonic_bypass(self):
        for flag, velocity, expected in [('ghost', 95, 79), ('ghost', 16, 15),
                                          ('accent', 120, 127), ('heavy_accent', 63, 95)]:
            song, raw, _, item = self.fixture()
            item.update(velocity=velocity, **{flag: True})
            self.assertTrue(all(e['velocity'] == expected for e in tab.playback_plan(song, raw)['events']))
        song, raw, source, item = self.fixture()
        source['at'] = [1, 1]
        song['score']['patterns']['A']['beats'].insert(
            0, beat('before', [0, 1], [dict(note('before', 69, 1, 5), velocity=95, hammer=True)]))
        self.assertTrue(all(e['velocity'] == 70 for e in tab.playback_plan(song, raw)['events']
                            if e.get('source_id') == 'oa/n'))
        for kind in ('natural', 'artificial', 'tapped', 'pinch', 'semi'):
            song, raw, _, item = self.fixture()
            # Without repetition the harmonic would exceed the native pitch range.
            song['score']['tracks']['guitar']['tuning'][0] = 100
            item.update(pitch=105, harmonic=dict(type=kind, data=5))
            plan = tab.playback_plan(song, raw)
            self.assertTrue(all('layers' not in e for e in plan['events']))
            self.assertEqual([p for _, _, p in self.vector(plan)], [105, 107, 105, 107])

    def test_trill_capo_automatic_string_and_native_pitch_bounds(self):
        song, raw, _, item = self.fixture()
        song['score']['tracks']['guitar']['capo'] = 2
        item.update(pitch=71)
        self.assertEqual([p for _, _, p in self.vector(tab.playback_plan(song, raw))], [71, 73, 71, 73])
        item.pop('string')
        item.pop('fret')
        self.assertEqual(tab.playback_plan(song, raw)['positions'][0]['string'], 1)
        item.update(pitch=0)
        with self.assertRaisesRegex(ValueError, 'resolved string/fret'):
            tab.validate_score(song)
        item.update(pitch=119, string=1, fret=19)
        song['score']['tracks']['guitar'].update(tuning=[100, 59, 55, 50, 45, 40], capo=0)
        item['trill']['fret'] = 20
        with self.assertRaisesRegex(ValueError, 'alternate exceeds native pitch'):
            tab.validate_score(song)

    def test_validation_requires_exact_rate_and_fret_shapes(self):
        for effect, bad in [('trill', {}), ('trill', dict(value=8)), ('trill', dict(value=True, fret=7)),
                            ('trill', dict(value=2, fret=7)), ('trill', dict(value=16, fret=30)),
                            ('trill', dict(value=16, fret=True)), ('trill', dict(value=16, fret=7, extra=1)),
                            ('tremolo_picking', dict(value=4)), ('tremolo_picking', dict(value=64)),
                            ('tremolo_picking', dict(value=16, fret=7)), ('tremolo_picking', [])]:
            song, _, _, item = self.fixture(effect)
            item[effect] = bad
            with self.subTest(effect=effect, bad=bad), self.assertRaises(ValueError):
                tab.validate_score(song)
        song, raw, _, item = self.fixture()
        del item['velocity']
        with self.assertRaisesRegex(ValueError, 'explicit authored MIDI velocity'):
            tab.playback_plan(song, raw)
        with self.assertRaisesRegex(ValueError, 'explicit authored MIDI velocity'):
            tab.project_score(song, raw)

    def test_conflicting_raw_effects_refuse_and_edits_clear_both_directions(self):
        conflicts = dict(bend={'points': []}, tremolo_bar={'points': []},
                         dead=True, slide=True, hammer=True, vibrato=True,
                         tremolo_picking={'value': 8})
        for key, value in conflicts.items():
            song, _, _, item = self.fixture()
            item[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'repetition conflicts'):
                tab.validate_score(song)
            del item[key]
            item.update(harmonic=dict(type='semi'), ghost=True, staccato=True)
            enabled = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='b',
                                                      note=dict(id='n', **{key: value})))
            edited = enabled['score']['patterns']['A']['beats'][0]['notes'][0]
            self.assertNotIn('trill', edited)
            restored = tab.apply_score_edit(enabled, dict(op='note_set', pattern='A', beat='b',
                                                          note=dict(id='n', trill=dict(value=4, fret=7))))
            edited = restored['score']['patterns']['A']['beats'][0]['notes'][0]
            self.assertNotIn(key, edited)
            self.assertTrue(all(k in edited for k in ('harmonic', 'ghost', 'staccato')))
            with self.assertRaisesRegex(ValueError, 'choose one repetition'):
                tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='b',
                    note=dict(id='n', trill=dict(value=4, fret=7), **{key: value})))
        for effect in ('trill', 'tremolo_picking'):
            song, _, _, _ = self.fixture(effect)
            before = copy.deepcopy(song)
            cleared = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='b',
                                                      note=dict(id='n', **{effect: None})))
            self.assertNotIn(effect, cleared['score']['patterns']['A']['beats'][0]['notes'][0])
            self.assertEqual(song, before)

    def test_event_cap_during_expansion(self):
        song, raw, source, _ = self.fixture(value=64)
        source['written']['value'] = 1
        song['orders'] = ['A'] * 1563  # 128 events per occurrence exceeds 200000.
        song['score']['order_ids'] = [f'o{i}' for i in range(1563)]
        with self.assertRaisesRegex(ValueError, 'exceeds 200000 events'):
            tab.playback_plan(song, raw)


class TestNativeHarmonics(unittest.TestCase):
    def fixture(self, kind='semi', data=0, pitch=52, fret=12, velocity=95):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['B']['beats'] = []
        item = dict(note('harmonic', pitch, 6, fret), harmonic=dict(type=kind, data=data))
        if velocity is not None:
            item['velocity'] = velocity
        song['score']['patterns']['A']['beats'] = [beat('h', [0, 1], [item])]
        return song, raw

    def test_source_layers_are_distinct_ordered_and_authored_pitch_survives(self):
        for kind, pitches, velocities in [('semi', [52, 52, 64], [47, 31, 95]),
                                          ('artificial', [52, 64], [31, 95]),
                                          ('tapped', [52, 64], [31, 95]),
                                          ('pinch', [52, 64], [31, 95]),
                                          ('natural', [40, 52], [31, 95])]:
            with self.subTest(kind=kind):
                song, raw = self.fixture(kind)
                before = copy.deepcopy(song)
                plan = tab.playback_plan(song, raw, 48000)
                attack, release = plan['events']
                self.assertEqual([v['pitch'] for v in attack['layers']], pitches)
                self.assertEqual([v['velocity'] for v in attack['layers']], velocities)
                self.assertEqual((attack['pitch'], release['frame'], plan['positions'][0]['pitch']), (52, 24000, 52))
                self.assertEqual(song, before)
                self.assertEqual(tab.playback_plan(yaml.safe_load(yaml.safe_dump(song)), raw, 48000), plan)

    def test_offsets_natural_modulo_dynamics_and_refusals(self):
        for data, offset in enumerate((12, 28, 24, 19, 28, 31)):
            song, raw = self.fixture('artificial', data)
            item = song['score']['patterns']['A']['beats'][0]['notes'][0]
            item['ghost'] = True
            layers = tab.playback_plan(song, raw, 48000)['events'][0]['layers']
            self.assertEqual(layers, [dict(pitch=40 + offset, velocity=15), dict(pitch=52 + offset, velocity=79)])
        song, raw = self.fixture('natural', pitch=64, fret=24)
        self.assertEqual([n['pitch'] for n in tab.playback_plan(song, raw, 48000)['events'][0]['layers']], [40, 52])
        song, raw = self.fixture('natural', pitch=0, fret=24)
        song['score']['tracks']['guitar']['tuning'][5] = 0
        song['score']['tracks']['guitar']['capo'] = -24
        self.assertEqual(tab.playback_plan(song, raw, 48000)['events'][0]['layers'], [dict(pitch=0, velocity=95)])
        song, raw = self.fixture(velocity=None)
        with self.assertRaisesRegex(ValueError, 'requires explicit'):
            tab.playback_plan(song, raw, 48000)
        song, raw = self.fixture()
        song['score']['tracks']['guitar']['tuning'][5] = 100
        item = song['score']['patterns']['A']['beats'][0]['notes'][0]
        item.update(pitch=112)
        with self.assertRaisesRegex(ValueError, 'exceeds native pitch range'):
            tab.playback_plan(song, raw, 48000)
        for value in ({'type': 'wrong'}, {'type': 'semi', 'data': 6}, {'type': 'semi', 'data': True}):
            song, raw = self.fixture()
            song['score']['patterns']['A']['beats'][0]['notes'][0]['harmonic'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                tab.playback_plan(song, raw, 48000)

    def test_harmonic_edit_clear_and_tie_head_ownership(self):
        song, raw = self.fixture()
        original = copy.deepcopy(song)
        cleared = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='h',
                                                note=dict(id='harmonic', harmonic=None)))
        self.assertNotIn('harmonic', cleared['score']['patterns']['A']['beats'][0]['notes'][0])
        self.assertNotIn('layers', tab.playback_plan(cleared, raw, 48000)['events'][0])
        song['score']['patterns']['A']['beats'][0]['written']['value'] = 1
        song['score']['patterns']['B']['beats'] = [beat('continuation', [0, 1], [note('continued', 52, 6, 12)])]
        song['score']['ties'] = [{'from': {'occurrence': 'oa', 'note': 'harmonic'},
                                 'to': {'occurrence': 'ob', 'note': 'continued'}}]
        plan = tab.playback_plan(song, raw, 48000)
        self.assertEqual(len(plan['events']), 2)
        self.assertEqual(plan['events'][0]['layers'], [dict(pitch=52, velocity=47), dict(pitch=52, velocity=31), dict(pitch=64, velocity=95)])
        self.assertEqual(plan['events'][1]['frame'], 120000)
        self.assertEqual(original['score']['patterns']['A']['beats'][0]['notes'][0]['harmonic']['type'], 'semi')


class TestNativeDynamics(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('prior', [0, 1], [dict(note('prior', 64, 1, 0), hammer=True)]),
            beat('rest', [1, 1], []),
            beat('other_string', [2, 1], [note('other', 60, 2, 1)])]
        song['score']['patterns']['B']['beats'] = [
            beat('target', [0, 1], [dict(note('target', 65, 1, 1), velocity=95)])]
        return song, raw

    def attack(self, song, raw, identity='ob/target'):
        return next(e for e in tab.playback_plan(song, raw, 48000)['events']
                    if e['type'] == 'note_on' and e['id'] == identity)

    def test_source_numeric_vectors_and_authored_velocity_preservation(self):
        vectors = [(0, 15, 16, 32, 15, 15, 31), (15, 15, 31, 47, 15, 15, 31),
                   (31, 15, 47, 63, 15, 15, 31), (95, 79, 111, 127, 70, 54, 86),
                   (127, 111, 127, 127, 102, 86, 118)]
        modes = [(False, 'ghost'), (False, 'accent'), (False, 'heavy_accent'),
                 (True, None), (True, 'ghost'), (True, 'accent')]
        for velocity, *expected in vectors:
            for (hammer, dynamic), want in zip(modes, expected):
                with self.subTest(velocity=velocity, hammer=hammer, dynamic=dynamic):
                    song, raw = self.fixture()
                    song['score']['patterns']['A']['beats'][0]['notes'][0]['hammer'] = hammer
                    target = song['score']['patterns']['B']['beats'][0]['notes'][0]
                    target['velocity'] = velocity
                    if dynamic:
                        target[dynamic] = True
                    original = copy.deepcopy(song)
                    attack = self.attack(song, raw)
                    self.assertEqual((attack['velocity'], attack['authored_velocity']), (want, velocity))
                    self.assertIsNone(attack['volume'])
                    position = next(p for p in tab.authoring_view(song, raw)['positions'] if p['id'] == 'ob/target' and p['kind'] == 'note')
                    self.assertEqual(position['velocity'], velocity)
                    position = next(p for p in tab.playback_plan(song, raw)['positions'] if p['id'] == 'ob/target')
                    self.assertEqual(position['velocity'], velocity)
                    self.assertEqual(song, original)
        song, raw = self.fixture()
        target = song['score']['patterns']['B']['beats'][0]['notes'][0]
        target.update(ghost=True, accent=True, heavy_accent=True)
        self.assertEqual(self.attack(song, raw)['velocity'], 54)
        target['ghost'] = False
        self.assertEqual(self.attack(song, raw)['velocity'], 86)

    def test_missing_velocity_only_refuses_consumed_dynamics(self):
        song, raw = self.fixture()
        # The hammer predecessor itself and the unrelated other-string attack inherit.
        self.assertIsNone(self.attack(song, raw, 'oa/prior')['velocity'])
        self.assertIsNone(self.attack(song, raw, 'oa/other')['velocity'])
        target = song['score']['patterns']['B']['beats'][0]['notes'][0]
        target.pop('velocity')
        with self.assertRaisesRegex(ValueError, 'ob/target: hammer predecessor oa/prior requires explicit'):
            tab.playback_plan(song, raw)
        song['score']['patterns']['A']['beats'][0]['notes'][0]['hammer'] = False
        self.assertIsNone(self.attack(song, raw)['velocity'])
        for flag in ('ghost', 'accent', 'heavy_accent'):
            target[flag] = True
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, f'ob/target: {flag} requires explicit'):
                tab.playback_plan(song, raw)
            target.pop(flag)

    def test_tied_written_predecessor_masks_head_and_can_own_next_hammer(self):
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'] = [
            beat('head', [3, 1], [dict(note('head', 64, 1, 0), hammer=True)])]
        song['score']['patterns']['B']['beats'] = [
            beat('cont', [0, 1], [dict(note('cont', 64, 1, 0), ghost=True)]),
            beat('target', [1, 1], [dict(note('target', 65, 1, 1), velocity=95)])]
        song['score']['ties'] = [{'from': dict(occurrence='oa', note='head'),
                                 'to': dict(occurrence='ob', note='cont')}]
        self.assertEqual(self.attack(song, raw)['velocity'], 95)
        self.assertIsNone(self.attack(song, raw, 'oa/head')['velocity'])
        self.assertFalse(any(e['id'] == 'ob/cont' for e in tab.playback_plan(song, raw)['events']))
        song['score']['patterns']['B']['beats'][0]['notes'][0]['hammer'] = True
        self.assertEqual(self.attack(song, raw)['velocity'], 70)
        # A new unmarked same-string attack now masks the continuation.
        song['score']['patterns']['B']['beats'].append(
            beat('later', [2, 1], [dict(note('later', 64, 1, 0), velocity=95)]))
        self.assertEqual(self.attack(song, raw, 'ob/later')['velocity'], 95)

    def test_voice_occurrence_and_ambiguous_raw_boundaries(self):
        song, raw = self.fixture()
        # Cross-occurrence lookup passes the rest and the other-string note.
        self.assertEqual(self.attack(song, raw)['velocity'], 70)
        raw[0].rows[18][0] = Cell(note=64, instrument=1)
        with self.assertRaisesRegex(ValueError, 'ob/target: raw attack makes hammer predecessor oa/prior ambiguous'):
            tab.playback_plan(song, raw)
        # Unrelated raw channel and raw key-off do not invalidate the lookup.
        raw[0].rows[18][0] = Cell(note=NOTE_OFF)
        raw[0].rows[18][5] = Cell(note=40, instrument=1)
        self.assertEqual(self.attack(song, raw)['velocity'], 70)
        # Moving the predecessor to the other voice removes the modifier.
        song['score']['patterns']['A']['beats'][0]['voice'] = 1
        self.assertEqual(self.attack(song, raw)['velocity'], 95)
        # Raw attacks alone do not block an independent authored ghost.
        raw[0].rows[18][0] = Cell(note=64, instrument=1)
        song['score']['patterns']['B']['beats'][0]['notes'][0]['ghost'] = True
        self.assertEqual(self.attack(song, raw)['velocity'], 79)
        song, raw = self.fixture()
        song['score']['patterns']['B']['beats'][0]['notes'][0] = dict(id='target', pitch=0, velocity=95)
        with self.assertRaisesRegex(ValueError, 'hammer predecessor lookup needs resolved'):
            tab.playback_plan(song, raw)

    def test_setters_clipboard_reload_and_history_snapshots_recompute(self):
        from types import SimpleNamespace
        from vulturetracker import history
        song, raw = self.fixture()
        original = copy.deepcopy(song)
        edit = dict(op='note_set', pattern='B', beat='target', note=dict(id='target', ghost=True))
        changed = tab.apply_score_edit(song, edit)
        self.assertEqual(self.attack(changed, raw)['velocity'], 54)
        for flag in ('accent', 'heavy_accent'):
            edit['note'] = dict(id='target', **{flag: True})
            changed = tab.apply_score_edit(changed, edit)
            n = changed['score']['patterns']['B']['beats'][0]['notes'][0]
            self.assertEqual([k for k in ('ghost', 'accent', 'heavy_accent') if n.get(k)], [flag])
        self.assertEqual(self.attack(changed, raw)['velocity'], 102)
        undo = history.pack_step({'text': yaml.safe_dump(original)})
        redo = history.pack_step({'text': yaml.safe_dump(changed)})
        restored = yaml.safe_load(history.unpack_step(undo)['text'])
        replayed = yaml.safe_load(history.unpack_step(redo)['text'])
        self.assertEqual(self.attack(restored, raw)['velocity'], 70)
        self.assertEqual(self.attack(replayed, raw)['velocity'], 102)
        clip = tab.capture_score_clipboard(changed, 'B', ['target'], 'ob')
        pasted = tab.paste_score_clipboard(changed, SimpleNamespace(patterns=raw), 1, 24, clip)
        copied = pasted['score']['patterns']['B']['beats'][-1]['notes'][0]
        self.assertTrue(copied['heavy_accent'])
        self.assertEqual(copied['velocity'], 95)
        self.assertEqual(self.attack(pasted, raw, 'ob/' + copied['id'])['velocity'], 127)
        self.assertEqual(song, original)
        for field in ('ghost', 'accent', 'heavy_accent', 'hammer'):
            candidate = copy.deepcopy(original)
            candidate['score']['patterns']['A']['beats'][0]['notes'][0] = dict(note('prior', 64, 1, 0), **{field: True})
            candidate['score']['patterns']['B']['beats'][0]['notes'][0].pop('velocity')
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'requires explicit authored MIDI velocity'):
                tab.project_score(candidate, raw)
            for invalid in (1, None, 'true'):
                with self.assertRaisesRegex(ValueError, 'must be boolean'):
                    tab.apply_score_edit(original, dict(op='note_set', pattern='A', beat='prior',
                                                       note={'id': 'prior', field: invalid}))
        with self.assertRaisesRegex(ValueError, 'choose one ghost'):
            tab.apply_score_edit(song, dict(op='note_set', pattern='B', beat='target',
                                           note=dict(id='target', ghost=True, accent=True)))
        for flag, value in (('dead', True), ('slide', True), ('bend', {'points': [{'position': 0, 'value': 2}]}),
                            ('tremolo_bar', {'points': []})):
            with self.subTest(flag=flag):
                changed = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='prior',
                                                         note={'id': 'prior', flag: value}))
                self.assertNotIn('hammer', changed['score']['patterns']['A']['beats'][0]['notes'][0])
                changed = tab.apply_score_edit(changed, dict(op='note_set', pattern='A', beat='prior',
                                                            note=dict(id='prior', hammer=True)))
                self.assertNotIn(flag, changed['score']['patterns']['A']['beats'][0]['notes'][0])
                self.assertEqual(self.attack(changed, raw)['velocity'], 70)


if __name__ == '__main__':
    unittest.main()
