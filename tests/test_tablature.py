"""Exact score source, ownership, and rejected transactions; no browser/audio needed."""
import copy
from fractions import Fraction
import json
import unittest

import yaml

from vulturetracker import tablature as tab
from vulturetracker.model import Cell, Pattern, Module, NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell


def beat(identity, at, notes, value=4, tuplet=None, track='guitar', voice=0):
    return {'id': identity, 'track': track, 'voice': voice, 'at': at,
            'written': {'value': value, 'dots': 0, 'tuplet': tuplet or [1, 1]}, 'notes': notes}


def note(identity, pitch, string=None, fret=None):
    out = {'id': identity, 'pitch': pitch}
    if string is not None:
        out.update(string=string, fret=fret)
    return out


def fixture():
    song = {'module': {'speed': 2, 'tempo': 120, 'channels': 7},
            'patterns': {'A': {'rows': 48, 'data': ''}, 'B': {'rows': 48, 'data': ''}},
            'orders': ['A', 'B'], 'samples': {1: {'file': 'original.wav'}},
            'score': {'version': 1, 'tracks': {
                'guitar': {'tuning': [64, 59, 55, 50, 45, 40], 'channels': list(range(6)), 'instrument': 1},
                'bass': {'tuning': [40], 'channels': [6], 'instrument': 1}},
                'order_ids': ['oa', 'ob'], 'patterns': {
                    'A': {'row_step': [1, 12], 'beats': [
                        beat('chord', [0, 1], [note('c', 60, 2, 1), note('e', 64, 1, 0), note('g', 67, 3, 12)]),
                        beat('t1', [1, 1], [note('t1n', 64, 1, 0)], 8, [3, 2]),
                        beat('t2', [4, 3], [note('t2n', 65, 1, 1)], 8, [3, 2]),
                        beat('t3', [5, 3], [note('t3n', 67, 1, 3)], 8, [3, 2]),
                        beat('rest', [2, 1], []),
                        beat('tail', [7, 2], [note('tailn', 64, 1, 0)], 8),
                        beat('bass', [0, 1], [note('bassn', 40, 1, 0)], 2, track='bass')]},
                    'B': {'row_step': [1, 12], 'beats': [beat('head', [0, 1], [note('headn', 64, 1, 0)], 8)]}},
                'ties': [{'from': {'occurrence': 'oa', 'note': 'tailn'},
                          'to': {'occurrence': 'ob', 'note': 'headn'}}]}}
    raw = [Pattern(name, [[Cell() for _ in range(7)] for _ in range(48)]) for name in ('A', 'B')]
    raw[0].rows[0][1].effect, raw[0].rows[0][1].param = 24, 64  # X40: unrelated panning
    return song, raw


def plan_fixture():
    song, raw = fixture()
    raw[0].rows[0][1].effect = raw[0].rows[0][1].param = 0
    return song, raw


class TestTablature(unittest.TestCase):
    def test_text_and_stem_edits_do_not_materialize_implicit_fingering(self):
        song, raw = plan_fixture()
        original = song['score']['patterns']['A']['beats'][0]
        for n in original['notes']:
            n.pop('string')
            n.pop('fret')
        notes_before = json.dumps(original['notes'])
        plan_before = tab.playback_plan(song, raw)
        changed = copy.deepcopy(original)
        changed.update(text='A new annotation', stem='down')
        candidate = tab.apply_score_edit(song, dict(op='beat_set', pattern='A', beat=changed))
        self.assertEqual(json.dumps(candidate['score']['patterns']['A']['beats'][0]['notes']), notes_before)
        self.assertEqual(tab.playback_plan(candidate, raw)['events'], plan_before['events'])
        # A pitch change still repairs genuinely changed note geometry.
        changed['notes'][0]['pitch'] = 62
        pitched = tab.apply_score_edit(song, dict(op='beat_set', pattern='A', beat=changed))
        self.assertIn('string', pitched['score']['patterns']['A']['beats'][0]['notes'][0])
        # Track tuning changes still repair existing explicit assignments.
        track = copy.deepcopy(song['score']['tracks']['guitar'])
        track['tuning'] = [63, 58, 54, 49, 44, 39]
        tuned = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=track))
        self.assertTrue(all(n.get('string') is not None for n in tuned['score']['patterns']['A']['beats'][0]['notes']))

    def test_anchored_text_and_markers_preserve_playback_clipboard_and_structure(self):
        song, raw = plan_fixture()
        before = tab.playback_plan(song, raw, 48000)
        source = copy.deepcopy(song)
        chord = copy.deepcopy(song['score']['patterns']['A']['beats'][0])
        chord['text'] = 'Verse <one> & cafÃ©\nFingerstyle'
        song = tab.apply_score_edit(song, dict(op='beat_set', pattern='A', beat=chord))
        marker = dict(title='Chorus Î©', color='#123abc')
        song = tab.apply_score_edit(song, dict(op='measure_set', measure=dict(
            id='m1', meter=[4, 4], marker=marker, **{
                'from': dict(occurrence='oa', at=[0, 1]), 'to': dict(occurrence='oa', at=[4, 1])})))
        self.assertEqual(tab.playback_plan(song, raw, 48000), before)
        clipboard = tab.capture_score_clipboard(song, 'A', ['chord'], 'oa')
        pasted = tab.paste_score_clipboard(song, tab.project_score(song, raw), 1, 12, clipboard)
        self.assertEqual(pasted['score']['patterns']['B']['beats'][-1]['text'], chord['text'])
        reopened = yaml.safe_load(yaml.safe_dump(pasted, allow_unicode=True))
        self.assertEqual(reopened, pasted)
        self.assertEqual(reopened['score']['measures'][0]['marker'], marker)
        self.assertNotIn('text', source['score']['patterns']['A']['beats'][0])
        for invalid in (None, 12, 'x' * 4097):
            with self.subTest(text=type(invalid).__name__), self.assertRaisesRegex(ValueError, 'text must'):
                tab.apply_score_edit(song, dict(op='beat_set', pattern='A', beat={**chord, 'text': invalid}))
        for invalid in ({'title': ''}, {'title': 'A', 'color': 'red'}, {'title': 'A', 'extra': True}):
            with self.subTest(marker=invalid), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='measure_set', measure={**song['score']['measures'][0], 'marker': invalid}))

    def test_midi_velocity_is_authored_separately_from_tracker_volume(self):
        song, raw = plan_fixture()
        original = copy.deepcopy(song)
        for value in (0, 1, 15, 95, 127):
            candidate = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord',
                                                       note=dict(id='e', velocity=value)))
            attack = next(e for e in tab.playback_plan(candidate, raw, 48000)['events']
                          if e['type'] == 'note_on' and e['id'] == 'oa/e')
            self.assertEqual(attack['velocity'], value)
            self.assertIsNone(attack['volume'])
            clip = tab.capture_score_clipboard(candidate, 'A', ['chord'], 'oa')
            self.assertEqual(next(n for n in clip['beats'][0]['notes'] if n['pitch'] == 64)['velocity'], value)
            # The standalone IT: the attack's volume column carries round(64 * velocity / 127), half up.
            projected = tab.project_score(candidate, raw)
            rec = next(r for r in projected.positions if r.get('note') == 'e' and r['kind'] == 'note')
            self.assertEqual(projected.patterns[rec['pattern']].rows[rec['row']][rec['ch']].volcmd, (64 * value * 2 + 127) // 254)
        cleared = tab.apply_score_edit(candidate, dict(op='note_set', pattern='A', beat='chord',
                                                       note=dict(id='e', velocity=None)))
        self.assertNotIn('velocity', cleared['score']['patterns']['A']['beats'][0]['notes'][1])
        for value in (-1, 128, True, 95.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord', note=dict(id='e', velocity=value)))
        self.assertEqual(song, original)

    def test_slide_source_steps_and_owned_release_tail(self):
        self.assertEqual(list(tab._slide_controls(960, 2)),
                         [(120, 65), (240, 66), (360, 68), (480, 69), (600, 70),
                          (720, 72), (840, 73), (960, 75), (960, 64)])
        self.assertEqual(list(tab._slide_controls(1001, 2))[-2:], [(1000, 74), (1001, 64)])
        self.assertEqual(list(tab._slide_controls(119, -2)), [(119, 64)])
        self.assertEqual(list(tab._slide_controls(960, -2))[-2:], [(960, 53), (960, 64)])
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('a', [0, 1], [dict(note('n', 64, 1, 0), slide=True, staccato=True, vibrato=True)]),
            beat('b', [1, 1], [note('m', 66, 1, 2)])]
        song['score']['patterns']['B']['beats'] = []
        plan = tab.playback_plan(song, raw, 48000)
        old = [e for e in plan['events'] if e['id'] == 'oa/n']
        self.assertEqual(next(e['at'] for e in old if e['type'] == 'note_off'), [1, 2])
        self.assertEqual([(e['at'], e['bend_value']) for e in old if e['type'] == 'pitch'][-2:],
                         [([1, 1], 75), ([1, 1], 64)])
        self.assertEqual([e['type'] for e in plan['events'] if e['frame'] == 24000],
                         ['note_on', 'pitch', 'pitch'])
        # An explicit rest or another-string chord interrupts lookup; vibrato
        # remains suppressed because slide selected the parser branch.
        for notes in ([], [note('block', 59, 2, 0)]):
            candidate = copy.deepcopy(song)
            candidate['score']['patterns']['A']['beats'].insert(1, beat('block', [1, 2], notes, value=8, voice=0))
            candidate['score']['patterns']['A']['beats'][0]['written'] = {'value': 8}
            self.assertFalse(any(e['type'] == 'pitch' for e in tab.playback_plan(candidate, raw, 48000)['events']))
        after = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='a',
                                              note=dict(id='n', bend={'points': [{'position': 6, 'value': 4}]})))
        self.assertNotIn('slide', after['score']['patterns']['A']['beats'][0]['notes'][0])

    def test_pitch_source_vectors_and_exact_plan_reclock(self):
        from vulturetracker.export import _plan_at_rate
        curve = {'points': [{'position': p, 'value': v} for p, v in ((0, 0), (6, 4), (12, 0))]}
        expected = [(0, 64), *[(43*i, 64+i) for i in range(1, 12)],
                    (480, 75), *[(480+43*i, 75-i) for i in range(1, 12)], (960, 64), (960, 64)]
        self.assertEqual(list(tab._pitch_controls({'bend': curve, 'vibrato': True}, 960)), expected)
        self.assertEqual(list(tab._pitch_controls({'vibrato': True}, 500)),
                         [(160, 64), (320, 65), (480, 64), (500, 65), (500, 64)])
        self.assertEqual(list(tab._pitch_controls({'vibrato': True}, 100)), [(100, 64), (100, 65), (100, 64)])
        self.assertEqual(list(tab._pitch_controls({'tremolo_bar': {'points': [
            {'position': 0, 'value': -12}, {'position': 12, 'value': 12}]}}, 960))[-2:],
                         [(960, 127), (960, 64)])
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][1]['bend'] = curve
        before = copy.deepcopy(song)
        plan = tab.playback_plan(song, raw, 48000)
        controls = [e for e in plan['events'] if e['id'] == 'oa/e' and e['type'] == 'pitch']
        self.assertEqual([(Fraction(*e['at'])*960, e['bend_value']) for e in controls], expected)
        self.assertEqual(controls[11]['semitones'], 33/16)
        self.assertEqual(song, before)
        reclocked = _plan_at_rate(plan, 44100)
        first = [e['type'] for e in reclocked['events'] if e['id'] == 'oa/e' and e['frame'] == 0]
        self.assertEqual(first, ['note_on', 'pitch'])
        self.assertEqual([e['at'] for e in reclocked['events']], [e['at'] for e in plan['events']])
        self.assertEqual([p['end'] for p in plan['positions']], [p['end'] for p in reclocked['positions']])

    def test_pitch_gate_duration_head_precedence_and_validation(self):
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][1].update(vibrato=True, staccato=True)
        events = tab.playback_plan(song, raw, 48000)['events']
        controls = [e for e in events if e['id'] == 'oa/e' and e['type'] == 'pitch']
        self.assertEqual(controls[-1]['at'], [1, 2])
        self.assertEqual(controls[-1]['semitones'], 0)
        tail = next(b for b in song['score']['patterns']['A']['beats'] if b['id'] == 'tail')
        song['score']['patterns']['B']['beats'][0]['notes'][0]['vibrato'] = True
        self.assertFalse(any(e['type'] == 'pitch' and e['id'] == 'oa/tailn'
                             for e in tab.playback_plan(song, raw, 48000)['events']))
        tail['notes'][0]['vibrato'] = True
        self.assertEqual([e for e in tab.playback_plan(song, raw, 48000)['events']
                          if e['type'] == 'pitch' and e['id'] == 'oa/tailn'][-1]['at'], [9, 2])
        for curve in (True, [], {'points': [{'position': 13, 'value': 0}]},
                      {'points': [{'position': 1, 'value': 0}, {'position': 0, 'value': 0}]}):
            with self.subTest(curve=curve), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord', note=dict(id='e', bend=curve)))
        after = tab.apply_score_edit(song, dict(op='note_set', pattern='A', beat='chord',
                                              note=dict(id='e', bend={'points': [{'position': 6, 'value': 4}]})))
        after = tab.apply_score_edit(after, dict(op='note_set', pattern='A', beat='chord', note=dict(id='e', dead=True)))
        self.assertNotIn('bend', after['score']['patterns']['A']['beats'][0]['notes'][1])

    def test_command_repeat_splits_destination_rest_with_unique_ids(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('a', [0, 1], [note('n', 64)]),
            beat('next', [1, 1], [note('nextn', 64)]), beat('longrest', [1, 2], [], value=2, voice=1)]
        before = copy.deepcopy(song)
        after, _ = tab.score_command(song, raw, dict(action='repeat', occurrence='oa', track='guitar', voice=0, beats=['a']))
        rests = [b for b in after['score']['patterns']['A']['beats'] if b['voice'] == 1]
        self.assertEqual([(b['at'], tab.duration_quarters(b['written'])) for b in rests],
                         [([1, 2], Fraction(1, 2)), ([2, 1], Fraction(1, 2))])
        self.assertEqual(len({b['id'] for b in rests}), 2)
        self.assertEqual(song, before)

    def test_technique_gates_preserve_written_time_and_source_tick_truncation(self):
        song, raw = plan_fixture()
        first = song['score']['patterns']['A']['beats'][0]
        first['notes'] = [first['notes'][1]]
        first['written'] = {'value': 64, 'dots': 0, 'tuplet': [7, 4]}
        first['notes'][0]['staccato'] = True
        before = copy.deepcopy(song)
        plan = tab.playback_plan(song, raw, 48000)
        events = [e for e in plan['events'] if e['id'] == 'oa/e']
        self.assertEqual([(e['type'], e['frame']) for e in events], [('note_on', 0), ('note_off', 425)])
        self.assertEqual(events[1]['at'], [17, 960])
        self.assertIsNone(events[0]['volume'])
        position = next(p for p in plan['positions'] if p['id'] == 'oa/e')
        self.assertEqual(position['end'], [1, 28])
        self.assertEqual(position['sounding_end'], [17, 960])
        self.assertEqual(song, before)
        with self.assertRaisesRegex(ValueError, 'not representable on row_step'):
            tab.project_score(song, raw)
        for tempo, dead, palm in ((60, 30, 60), (120, 60, 120), (137, 68, 137), (240, 120, 240)):
            for flag, ticks in (('dead', dead), ('palm_mute', palm)):
                with self.subTest(tempo=tempo, effect=flag):
                    candidate = copy.deepcopy(song)
                    candidate['module']['tempo'] = tempo
                    b = candidate['score']['patterns']['A']['beats'][0]
                    b['written'] = {'value': 4}
                    b['notes'][0].update(dead=flag == 'dead', palm_mute=flag == 'palm_mute')
                    events = tab.playback_plan(candidate, raw, 48000)['events']
                    release = next(e for e in events if e['id'] == 'oa/e' and e['type'] == 'note_off')
                    self.assertEqual(Fraction(*release['at']), Fraction(ticks, 960))

    def test_technique_head_controls_tie_and_pattern_release_binding(self):
        song, raw = plan_fixture()
        tail = next(b for b in song['score']['patterns']['A']['beats'] if b['id'] == 'tail')
        continuation = song['score']['patterns']['B']['beats'][0]
        continuation['notes'][0]['staccato'] = True
        plan = tab.playback_plan(song, raw, 48000)
        release = next(e for e in plan['events'] if e['id'] == 'oa/tailn' and e['type'] == 'note_off')
        self.assertEqual(release['at'], [9, 2])
        tail['notes'][0]['staccato'] = True
        plan = tab.playback_plan(song, raw, 48000)
        events = [e for e in plan['events'] if e['id'] == 'oa/tailn']
        self.assertEqual([(e['type'], e['at']) for e in events], [('note_on', [7, 2]), ('note_off', [4, 1])])
        view = tab.authoring_view(song, raw)
        positions = [p for p in view['positions'] if p.get('attack_id') == 'oa/tailn']
        self.assertEqual([p['end'] for p in positions], [[4, 1], [9, 2]])
        self.assertTrue(all(p['sounding_end'] == [4, 1] for p in positions))
        pattern = tab.pattern_authoring_view(song, raw, 1, 'ob', view=view)
        self.assertEqual([(b['row'], b['note']) for b in pattern['bindings'] if b['role'] == 'release'], [(0, 'tailn')])
        self.assertEqual(parse_cell(pattern['display_rows'][0][0]).note, NOTE_OFF)
        with self.assertRaisesRegex(ValueError, 'generated release'):
            tab.translate_native_pattern_edits(song, raw, [(1, [{'row': 0, 'ch': 0, 'cell': '... .. ... ...'}])],
                                               occurrences={1: 'ob'})

    def test_technique_note_edit_exclusion_and_boolean_validation(self):
        song, raw = plan_fixture()
        original = copy.deepcopy(song)
        edit = dict(op='note_set', pattern='A', beat='chord', note=dict(id='e', staccato=True))
        song = tab.apply_score_edit(song, edit)
        edit['note'] = dict(id='e', palm_mute=True)
        song = tab.apply_score_edit(song, edit)
        n = next(n for n in song['score']['patterns']['A']['beats'][0]['notes'] if n['id'] == 'e')
        self.assertTrue(n['palm_mute'])
        self.assertNotIn('staccato', n)
        self.assertEqual({k: v for k, v in n.items() if k != 'palm_mute'}, original['score']['patterns']['A']['beats'][0]['notes'][1])
        for value in (1, 'true', None):
            edit['note'] = dict(id='e', dead=value)
            with self.assertRaisesRegex(ValueError, 'must be boolean'):
                tab.apply_score_edit(song, edit)

    def test_technique_tie_accounts_for_rounded_beat_start_gaps(self):
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'] = [
            beat(f'b{i}', [i, 28], [dict(id=f'n{i}', pitch=64, string=1, fret=0,
                                         staccato=i == 0)], value=64, tuplet=[7, 4]) for i in range(8)]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = [{'from': dict(occurrence='oa', note=f'n{i}'),
                                 'to': dict(occurrence='oa', note=f'n{i+1}')} for i in range(7)]
        plan = tab.playback_plan(song, raw, 48000)
        # Last start=240 ticks, last duration=34: D274 / 2 =137.
        # Summing eight independently truncated 34-tick notes would give136.
        self.assertEqual([(e['type'], e['frame']) for e in plan['events']],
                         [('note_on', 0), ('note_off', 3425)])
        self.assertEqual(plan['events'][1]['at'], [137, 960])

    def test_command_cut_note_keeps_chord_and_written_duration(self):
        song, raw = fixture()
        before = copy.deepcopy(song)
        after, result = tab.score_command(song, raw, dict(action='cut', occurrence='oa', track='guitar',
                                                        voice=0, beats=['chord'], notes=['c']))
        chord = next(b for b in after['score']['patterns']['A']['beats'] if b['id'] == 'chord')
        self.assertEqual([n['id'] for n in chord['notes']], ['e', 'g'])
        self.assertEqual(chord['written'], song['score']['patterns']['A']['beats'][0]['written'])
        self.assertEqual(len(result['clipboard']['beats'][0]['notes']), 3)
        self.assertEqual(song, before)
        after, _ = tab.score_command(after, raw, dict(action='cut', occurrence='oa', track='guitar',
                                                     voice=0, beats=['chord']))
        self.assertEqual(next(b for b in after['score']['patterns']['A']['beats'] if b['id'] == 'chord')['notes'], [])

    def test_command_cut_rest_moves_same_voice_only_inside_authored_measure(self):
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('rest', [0, 1], []),
            beat('move', [1, 1], [note('n', 64)]),
            beat('other-voice', [1, 1], [note('v', 59, 2, 0)], voice=1),
            beat('stay', [2, 1], [note('s', 64)])]
        song['score']['measures'] = [
            dict(id='m', meter=[2, 4], **{'from': dict(occurrence='oa', at=[0, 1]),
                                         'to': dict(occurrence='oa', at=[2, 1])})]
        after, _ = tab.score_command(song, raw, dict(action='cut', occurrence='oa', track='guitar',
                                                    voice=0, beats=['rest'], notes=[]))
        self.assertEqual({b['id']: b['at'] for b in after['score']['patterns']['A']['beats']},
                         {'move': [0, 1], 'rest_rest': [1, 1], 'other-voice': [1, 1], 'stay': [2, 1]})
        self.assertEqual(tab._beat(after['score'], 'A', 'rest_rest')['notes'], [])

    def test_command_cut_current_voice_vs_explicit_note_range(self):
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('a', [0, 1], [note('n', 64, 1, 0)]),
            beat('v', [0, 1], [note('v', 59, 2, 0)], voice=1)]
        request = dict(action='cut', occurrence='oa', track='guitar', voice=0, beats=['a', 'v'])
        after, _ = tab.score_command(song, raw, request)
        self.assertEqual([b['notes'] for b in after['score']['patterns']['A']['beats']],
                         [[], song['score']['patterns']['A']['beats'][1]['notes']])
        after, _ = tab.score_command(song, raw, dict(request, notes=['n', 'v']))
        self.assertTrue(all(not b['notes'] for b in after['score']['patterns']['A']['beats']))

    def test_command_repeat_replaces_contiguous_beats_both_voices_and_fresh_ids(self):
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('a', [0, 1], [note('n', 64)]),
            beat('b', [1, 1], [note('o', 66)]),
            beat('v', [1, 1], [note('v', 59, 2, 0)], voice=1),
            beat('erase', [2, 1], [note('x', 67)], value=2)]
        after, result = tab.score_command(song, raw, dict(action='repeat', occurrence='oa', track='guitar',
                                                        voice=0, beats=['a', 'b']))
        values = after['score']['patterns']['A']['beats']
        self.assertNotIn('erase', [b['id'] for b in values])
        copied = [b for b in values if b['id'] in result['selection']['beats']]
        self.assertEqual([(b['at'], b['voice'], b['notes'][0]['pitch']) for b in copied],
                         [([2, 1], 0, 64), ([3, 1], 0, 66), ([3, 1], 1, 59)])
        self.assertTrue(all(b['id'].startswith('copy_') for b in copied))
        self.assertEqual(result['selection']['at'], [2, 1])

    def test_command_repeat_overflow_splits_exactly_with_ties_and_appends_measure(self):
        song, raw = fixture()
        song['orders'] = ['A']
        song['score']['order_ids'] = ['oa']
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('a', [5, 2], [note('n', 64)]),
            beat('rest', [7, 2], [], value=8)]
        song['score']['patterns']['A']['beats'][0]['text'] = 'Once at the attack'
        song['score']['measures'] = [dict(id='m', meter=[4, 4], **{
            'from': dict(occurrence='oa', at=[0, 1]), 'to': dict(occurrence='oa', at=[4, 1])})]
        after, result = tab.score_command(song, raw, dict(action='repeat', occurrence='oa', track='guitar',
                                                        voice=0, beats=['a']))
        self.assertEqual(len(after['orders']), 2)
        new_name = after['orders'][-1]
        self.assertEqual(after['score']['patterns'][new_name]['beats'][0]['at'], [0, 1])
        self.assertEqual(len(after['score']['ties']), 1)
        self.assertEqual(result['selection']['at'], [7, 2])
        self.assertEqual(after['score']['measures'][-1]['meter'], [4, 4])
        self.assertEqual(sum(b.get('text') == 'Once at the attack'
                             for p in after['score']['patterns'].values() for b in p['beats']), 2)
        self.assertNotIn('text', after['score']['patterns'][new_name]['beats'][0])
        self.assertEqual(song['orders'], ['A'])

    def test_command_internal_ties_and_external_guard(self):
        song, raw = fixture()
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'external tie'):
            tab.score_command(song, raw, dict(action='cut', occurrence='oa', track='guitar',
                                             voice=0, beats=['tail']))
        self.assertEqual(song, before)
        song['score']['patterns']['A']['beats'] = [
            beat('a', [0, 1], [note('n', 64)]),
            beat('b', [1, 1], [note('o', 64)])]
        song['score']['ties'] = [dict(**{'from': dict(occurrence='oa', note='n'),
                                        'to': dict(occurrence='oa', note='o')})]
        after, _ = tab.score_command(song, raw, dict(action='repeat', occurrence='oa', track='guitar',
                                                    voice=0, beats=['a', 'b']))
        self.assertEqual(len(after['score']['ties']), 2)
        self.assertEqual(after['score']['ties'][1]['from']['note'], 'copy_n')

    def test_command_repeat_shared_patterns_and_raw_conflict_refusal(self):
        song, raw = fixture()
        song['orders'] = ['A', 'A']
        song['score']['order_ids'] = ['oa', 'again']
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('a', [0, 1], [note('n', 64)])]
        after, _ = tab.score_command(song, raw, dict(action='repeat', occurrence='oa', track='guitar',
                                                    voice=0, beats=['a']))
        self.assertEqual(len(tab.authoring_view(after, raw)['positions']), 8)
        raw[0].rows[12][0].note = 65
        with self.assertRaisesRegex(ValueError, 'raw note'):
            tab.score_command(song, raw, dict(action='repeat', occurrence='oa', track='guitar',
                                             voice=0, beats=['a']))

    def test_exact_rhythm_chord_independent_sustain_and_tie(self):
        song, raw = fixture()
        original_song, original_raw = copy.deepcopy(song), copy.deepcopy(raw)
        result = tab.project_score(song, raw)
        a, b = result.patterns
        self.assertEqual([a.rows[0][ch].note for ch in (1, 0, 2)], [60, 64, 67])
        self.assertEqual([a.rows[r][0].note for r in (12, 16, 20)], [64, 65, 67])
        self.assertEqual(a.rows[24][0].note, NOTE_OFF)
        self.assertEqual(a.rows[0][6].note, 40)
        self.assertEqual(a.rows[24][6].note, NOTE_OFF)
        self.assertEqual(a.rows[42][0].note, 64)
        self.assertIsNone(b.rows[0][0].note)  # continuation is not restruck
        self.assertEqual(b.rows[6][0].note, NOTE_OFF)
        self.assertEqual((a.rows[0][1].effect, a.rows[0][1].param), (24, 64))
        self.assertEqual(result.owners[0, 0, 1, 'note']['note'], 'c')
        self.assertNotIn((0, 0, 1, 'effect'), result.owners)
        self.assertIs(result.raw_patterns, raw)
        self.assertEqual(song, original_song)
        self.assertEqual(raw, original_raw)
        self.assertIsNot(result.patterns[0].rows[0][0], raw[0].rows[0][0])
        json.dumps(tab.score_view(song, result))

    def test_written_spelling_and_exact_non_triplet_fraction(self):
        self.assertEqual(tab.duration_quarters({'value': 64, 'dots': 2, 'tuplet': [13, 8]}), Fraction(7, 104))
        self.assertEqual(tab.duration_quarters({'value': 8, 'dots': 1}), Fraction(3, 4))
        self.assertEqual(tab.duration_quarters({'value': 4, 'tuplet': [3, 2]}), Fraction(2, 3))

    def test_fret_to_pattern_to_pitch_roundtrip_preserves_raw_effect(self):
        song, raw = fixture()
        source = copy.deepcopy(song)
        changed = tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
                                            'note': {'id': 'c', 'fret': 3}})
        projected = tab.project_score(changed, raw)
        self.assertEqual(projected.patterns[0].rows[0][1].note, 62)
        edit = copy.copy(projected.patterns[0].rows[0][1])
        edit.note = 60
        score, residual = tab.translate_pattern_edits(changed, projected, [(0, [{'row': 0, 'ch': 1, 'cell': format_cell(edit)}])])
        changed['score'] = score
        self.assertEqual(changed['score']['patterns']['A']['beats'][0]['notes'][0]['fret'], 1)
        self.assertEqual(residual, [])  # Only score changes; no raw block rewrite needed.
        self.assertEqual(tab.project_score(changed, raw).patterns, tab.project_score(song, raw).patterns)
        self.assertEqual(song, source)

    def test_save_reopen_and_sample_swap_keep_events(self):
        song, raw = fixture()
        reopened = yaml.safe_load(yaml.safe_dump(song, sort_keys=False))
        self.assertEqual(reopened['score'], song['score'])
        expected = tab.project_score(song, raw)
        reopened['samples'][1]['file'] = 'replacement.wav'
        self.assertEqual(tab.project_score(reopened, raw).patterns, expected.patterns)

    def test_rest_and_unplayable_notes_are_not_transposed(self):
        song, raw = fixture()
        change = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B',
            'beat': beat('low', [1, 1], [note('low-note', 1)])})
        result = tab.project_score(change, raw)
        position = next(p for p in result.positions if p.get('note') == 'low-note')
        self.assertIsNone(position['string'])
        self.assertEqual(result.patterns[1].rows[12][position['ch']].note, 1)
        self.assertTrue(result.diagnostics)
        self.assertTrue(any(p['kind'] == 'beat' and p['beat'] == 'rest' for p in result.positions))

    def test_pitch_edit_keeps_valid_fingering_and_repairs_invalid_one(self):
        song, _ = fixture()
        changed = tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
            'note': {'id': 'g', 'pitch': 67}})
        self.assertEqual(changed['score']['patterns']['A']['beats'][0]['notes'][2]['string'], 3)
        changed = tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
            'note': {'id': 'c', 'pitch': 62}})
        self.assertEqual(changed['score']['patterns']['A']['beats'][0]['notes'][0]['fret'], 3)

    def test_unrepresentable_grid_refusal_is_lossless(self):
        song, raw = fixture()
        changed = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B',
            'beat': beat('quint', [1, 1], [note('q', 64)], 8, [5, 4])})
        before = copy.deepcopy(changed)
        with self.assertRaisesRegex(ValueError, 'not representable'):
            tab.project_score(changed, raw)
        self.assertEqual(changed, before)
        self.assertEqual(changed['score']['patterns']['B']['beats'][1]['written']['tuplet'], [5, 4])

    def test_collisions_and_overlap_are_refused_without_mutating_source(self):
        song, raw = fixture()
        for attribute, value in [('note', 50), ('instrument', 2)]:
            broken = copy.deepcopy(raw)
            setattr(broken[0].rows[1][1], attribute, value)
            with self.assertRaisesRegex(ValueError, 'interrupts'):
                tab.project_score(song, broken)
        broken = copy.deepcopy(song)
        broken['score']['patterns']['A']['beats'].append(beat('overlap', [0, 1], [note('other', 64, 1, 0)], voice=1))
        with self.assertRaisesRegex(ValueError, 'independent channels'):
            tab.project_score(broken, raw)
        broken = copy.deepcopy(raw)
        broken[1].rows[7][6].effect = 1
        broken[1].rows[7][6].param = 6
        with self.assertRaisesRegex(ValueError, 'exact timing map'):
            tab.project_score(song, broken)

    def test_reused_pattern_context_requires_make_unique(self):
        song, raw = fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        with self.assertRaisesRegex(ValueError, 'make this pattern unique'):
            tab.project_score(song, raw)

    def test_reused_untied_pattern_projects_once(self):
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [song['score']['patterns']['A']['beats'][0]]
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        result = tab.project_score(song, raw)
        self.assertEqual(result.patterns[0].rows[0][1].note, 60)

    def test_delete_and_release_edit_are_atomic(self):
        song, raw = fixture()
        before = copy.deepcopy(song)
        projected = tab.project_score(song, raw)
        with self.assertRaisesRegex(ValueError, 'generated note-off'):
            tab.translate_pattern_edits(song, projected, [(1, [{'row': 6, 'ch': 0, 'cell': '...'}])])
        with self.assertRaisesRegex(ValueError, 'tied note/beat'):
            tab.apply_score_edit(song, {'op': 'note_delete', 'pattern': 'A', 'beat': 'tail', 'note': 'tailn'})
        self.assertEqual(song, before)
        score, residual = tab.translate_pattern_edits(song, projected, [(0, [{'row': 0, 'ch': 1, 'cell': '... .. ... X40'}])])
        self.assertEqual([n['id'] for n in score['patterns']['A']['beats'][0]['notes']], ['e', 'g'])
        self.assertEqual(residual, [])
        score, residual = tab.translate_pattern_edits(song, projected, [(0, [
            {'row': 0, 'ch': 1, 'cell': '... .. ... X40'}, {'row': 12, 'ch': 1, 'cell': '...'}])])
        self.assertEqual([n['id'] for n in score['patterns']['A']['beats'][0]['notes']], ['e', 'g'])
        self.assertEqual(residual, [])

    def test_legacy_projection_and_reverse_edit_are_unchanged(self):
        song, raw = fixture()
        del song['score']
        projected = tab.project_score(song, raw)
        self.assertEqual(projected.patterns, raw)
        self.assertFalse(projected.owners)
        groups = [(0, [{'row': 1, 'ch': 1, 'cell': 'C-5 01 ... X40'}])]
        score, residual = tab.translate_pattern_edits(song, projected, groups)
        self.assertIsNone(score)
        self.assertEqual(residual, groups)

    def test_structural_mappings_are_explicit(self):
        song, raw = fixture()
        renamed = tab.apply_structure_edit(song, {'op': 'pattern_rename', 'old': 'A', 'new': 'Verse'})
        self.assertIn('Verse', renamed['score']['patterns'])
        self.assertNotIn('A', renamed['score']['patterns'])
        clone = tab.apply_structure_edit(song, {'op': 'pattern_clone', 'src': 'A', 'name': 'A2'})
        self.assertEqual(clone['score']['patterns']['A2'], song['score']['patterns']['A'])
        self.assertIsNot(clone['score']['patterns']['A2'], song['score']['patterns']['A'])
        moved = tab.apply_structure_edit(song, {'op': 'channel_move', 'ch': 0, 'to': 6})
        self.assertEqual(moved['score']['tracks']['guitar']['channels'], [6, 0, 1, 2, 3, 4])
        self.assertEqual(moved['score']['tracks']['bass']['channels'], [5])
        with self.assertRaisesRegex(ValueError, 'assigned to a score track'):
            tab.apply_structure_edit(song, {'op': 'channel_remove', 'ch': 0})
        with self.assertRaisesRegex(ValueError, 'explicit origins'):
            tab.apply_structure_edit(song, {'op': 'orders', 'orders': ['B', 'A']})
        reordered = tab.apply_structure_edit(song, {'op': 'orders', 'orders': ['B', 'A'], 'origins': [1, 0]})
        self.assertEqual(reordered['score']['order_ids'], ['ob', 'oa'])
        reordered['orders'] = ['B', 'A']
        with self.assertRaisesRegex(ValueError, 'endpoints must be adjacent'):
            tab.project_score(reordered, raw)

    def test_split_preserves_exact_positions_and_ids(self):
        song, _ = fixture()
        song['score']['ties'] = []
        result = tab.apply_structure_edit(song, {'op': 'pattern_split', 'name': 'A', 'new': 'A2', 'row': 24})
        self.assertEqual(result['score']['patterns']['A2']['beats'][0]['at'], [0, 1])
        self.assertEqual(result['score']['patterns']['A2']['beats'][1]['at'], [3, 2])
        self.assertEqual(result['score']['patterns']['A2']['beats'][1]['notes'][0]['id'], 'tailn')
        self.assertEqual(len(result['score']['order_ids']), 3)
        with self.assertRaisesRegex(ValueError, 'crosses beat'):
            tab.apply_structure_edit(song, {'op': 'pattern_split', 'name': 'A', 'new': 'A2', 'row': 6})

    def test_bounds_unknown_fields_and_bad_fingering(self):
        song, _ = fixture()
        bad = [({'value': True}, 'integer'), ({'value': 3}, 'power of two'),
               ({'value': 8, 'tuplet': [3, 0]}, 'integer'), ({'value': 8, 'foo': 1}, 'unsupported')]
        for duration, message in bad:
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, message):
                tab.duration_quarters(duration)
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
                                      'note': {'id': 'c', 'pitch': 62, 'string': 2, 'fret': 1}})
        broken = copy.deepcopy(song)
        broken['score']['patterns']['A']['beats'][0]['notes'][0]['techniques'] = {'bend': True}
        with self.assertRaisesRegex(ValueError, 'unsupported'):
            tab.validate_score(broken)

    def test_roll_release_batch_resizes_whole_chord_and_keeps_raw_effect(self):
        song, raw = fixture()
        # Keep only the chord, so its releases are explicit on all three lanes.
        song['score']['patterns']['A']['beats'] = [song['score']['patterns']['A']['beats'][0]]
        song['score']['ties'] = []
        projected = tab.project_score(song, raw)
        changes = []
        for ch in (0, 1, 2):
            changes.extend([{'row': 12, 'ch': ch, 'cell': '...'},
                            {'row': 18, 'ch': ch, 'cell': '=== .. ... ...'}])
        score, residual = tab.translate_pattern_edits(song, projected, [(0, changes)])
        candidate = copy.deepcopy(song)
        candidate['score'] = score
        result = tab.project_score(candidate, raw)
        self.assertEqual(score['patterns']['A']['beats'][0]['written'], {'value': 4, 'dots': 1, 'tuplet': [1, 1]})
        for ch in (0, 1, 2):
            self.assertIsNone(result.patterns[0].rows[12][ch].note)
            self.assertEqual(result.patterns[0].rows[18][ch].note, NOTE_OFF)
        self.assertEqual(result.patterns[0].rows[0][1].effect, 24)
        self.assertEqual(residual, [])
        with self.assertRaisesRegex(ValueError, 'all generated note-offs'):
            tab.translate_pattern_edits(song, projected, [(0, changes[:2])])

    def test_resize_helper_refuses_tie_and_unspellable_length(self):
        song, raw = fixture()
        projected = tab.project_score(song, raw)
        with self.assertRaisesRegex(ValueError, 'tied beat'):
            tab.resize_beat(song, projected, 0, 'tail', 47)
        with self.assertRaisesRegex(ValueError, 'multiple tied written values'):
            tab.resize_beat(song, projected, 0, 'chord', 17)

    def test_measures_validate_exact_meter_bounds_overlap_and_identity(self):
        song, raw = fixture()
        song['score']['measures'] = [
            {'id': 'm1', 'from': {'occurrence': 'oa', 'at': [0, 1]},
             'to': {'occurrence': 'ob', 'at': [0, 1]}, 'meter': [4, 4]},
            {'id': 'm2', 'from': {'occurrence': 'ob', 'at': [0, 1]},
             'to': {'occurrence': 'ob', 'at': [4, 1]}, 'meter': [4, 4]}]
        tab.project_score(song, raw)
        for field, value, message in [('meter', [5, 4], 'does not match'),
                                       ('meter', [4, 3], 'power of two'),
                                       ('to', {'occurrence': 'ob', 'at': [5, 1]}, 'outside pattern')]:
            broken = copy.deepcopy(song)
            broken['score']['measures'][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, message):
                tab.project_score(broken, raw)
        broken = copy.deepcopy(song)
        broken['score']['measures'][1] = copy.deepcopy(broken['score']['measures'][0])
        broken['score']['measures'][1]['id'] = 'm2'
        with self.assertRaisesRegex(ValueError, 'overlapping measures'):
            tab.project_score(broken, raw)

    def test_reverse_edits_return_only_changed_residual_fields(self):
        song, raw = fixture()
        projected = tab.project_score(song, raw)
        score, residual = tab.translate_pattern_edits(song, projected, [(0, [
            {'row': 0, 'ch': 1, 'cell': 'D-5 01 ... X20'},
            {'row': 30, 'ch': 4, 'cell': '...'}])])
        self.assertEqual(score['patterns']['A']['beats'][0]['notes'][0]['pitch'], 62)
        self.assertEqual(residual, [(0, [{'row': 0, 'ch': 1, 'cell': '... .. ... X20'}])])
        self.assertEqual(raw[0].rows[0][1].param, 64)

    def test_old_generic_roll_move_cannot_demote_score_note_to_raw(self):
        song, raw = fixture()
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B',
            'beat': beat('movable', [1, 1], [note('move-me', 60, 2, 1)])})
        projection = tab.project_score(song, raw)
        before = copy.deepcopy(song)
        groups = [(1, [
            {'row': 12, 'ch': 1, 'cell': '...'},
            {'row': 18, 'ch': 1, 'cell': 'C-5 01 ... ...'},
            {'row': 24, 'ch': 1, 'cell': '...'},
            {'row': 30, 'ch': 1, 'cell': '==='}])]
        with self.assertRaisesRegex(ValueError, 'use note_move to preserve identity'):
            tab.translate_pattern_edits(song, projection, groups)
        self.assertEqual(song, before)
        self.assertEqual(projection.patterns[1].rows[12][1].note, 60)
        self.assertIsNone(raw[1].rows[12][1].note)

    def test_explicit_note_move_retains_identity_duration_and_reopens(self):
        song, raw = fixture()
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B',
            'beat': beat('movable', [1, 1], [note('move-me', 60, 2, 1)])})
        projection = tab.project_score(song, raw)
        before = copy.deepcopy(song)
        moved = tab.move_note(song, projection, 1, 'move-me', 18, pitch=62)
        reopened = yaml.safe_load(yaml.safe_dump(moved))
        b = next(b for b in reopened['score']['patterns']['B']['beats'] if b['id'] == 'movable')
        self.assertEqual(b['at'], [3, 2])
        self.assertEqual(b['written'], before['score']['patterns']['B']['beats'][1]['written'])
        self.assertEqual(b['notes'][0], {'id': 'move-me', 'pitch': 62, 'string': 2, 'fret': 3})
        after = tab.project_score(reopened, raw)
        self.assertIsNone(after.patterns[1].rows[12][1].note)
        self.assertEqual(after.patterns[1].rows[18][1].note, 62)
        self.assertIsNone(after.patterns[1].rows[24][1].note)
        self.assertEqual(after.patterns[1].rows[30][1].note, NOTE_OFF)
        self.assertEqual(after.owners[1, 18, 1, 'note']['note'], 'move-me')
        self.assertEqual(song, before)

    def test_note_move_refuses_partial_chords_ties_bounds_and_conflicts(self):
        song, raw = fixture()
        projection = tab.project_score(song, raw)
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'one chord note'):
            tab.move_note(song, projection, 0, 'c', 30)
        with self.assertRaisesRegex(ValueError, 'tied note'):
            tab.move_note(song, projection, 0, 'tailn', 30)
        with self.assertRaisesRegex(ValueError, 'boundary'):
            tab.move_note(song, projection, 0, 't1n', 47)
        for row in (-1, 48, True, 1.5):
            with self.subTest(row=row), self.assertRaises(ValueError):
                tab.move_note(song, projection, 0, 't1n', row)
        candidate = tab.move_note(song, projection, 0, 't1n', 16)
        with self.assertRaisesRegex(ValueError, 'overlapping beats'):
            tab.project_score(candidate, raw)
        self.assertEqual(song, before)

    @staticmethod
    def apply_residual(raw, groups):
        output = copy.deepcopy(raw)
        for pi, cells in groups:
            for cell in cells:
                output[pi].rows[cell['row']][cell['ch']] = parse_cell(cell['cell'])
        return output

    def test_promotion_preserves_all_cells_effects_automation_and_channel_identity(self):
        song, raw = fixture()
        # Tracker channel 0 cannot play this pitch on string 1. Fingering may
        # change strings, but the original playback channel must remain zero.
        raw[1].rows[12][0] = parse_cell('C-5 01 v37 X40')
        raw[1].rows[24][0] = parse_cell('=== .. ... H34')
        raw[1].lanes[(12, 0)] = ('e', 1)
        before = tab.project_score(song, raw)
        original_song, original_raw = copy.deepcopy(song), copy.deepcopy(raw)
        adopted, residual = tab.promote_pattern(song, before, 1, 'guitar', [{'row': 12, 'ch': 0}])
        combined_raw = self.apply_residual(raw, residual)
        after = tab.project_score(adopted, combined_raw)
        self.assertEqual(after.patterns, before.patterns)
        self.assertEqual(combined_raw[1].lanes, raw[1].lanes)
        self.assertEqual(combined_raw[1].rows[12][0], parse_cell('... .. v37 X40'))
        self.assertEqual(combined_raw[1].rows[24][0], parse_cell('... .. ... H34'))
        newbeat = adopted['score']['patterns']['B']['beats'][-1]
        newnote = newbeat['notes'][0]
        self.assertEqual(newbeat['duration_source'], 'tracker_boundary')
        self.assertEqual((newnote['pitch'], newnote['channel'], newnote['string'], newnote['fret']), (60, 0, 2, 1))
        edited = tab.apply_score_edit(adopted, {'op': 'note_set', 'pattern': 'B', 'beat': newbeat['id'],
            'note': {'id': newnote['id'], 'fret': 3}})
        self.assertEqual(tab.project_score(edited, combined_raw).patterns[1].rows[12][0].note, 62)
        self.assertEqual(song, original_song)
        self.assertEqual(raw, original_raw)

    def test_new_pattern_attack_is_visible_editable_and_stable_after_adoption(self):
        song, raw = fixture()
        raw[1].rows[12][0] = parse_cell('C-5 01 ... ...')
        raw[1].rows[12][1] = parse_cell('E-5 .. ... ...')  # retain instrument inheritance
        raw[1].rows[24][0] = parse_cell('===')
        raw[1].rows[24][1] = parse_cell('===')
        projected = tab.project_score(song, raw)
        adopted, residual = tab.promote_pattern(song, projected, 1, 'guitar')
        combined_raw = self.apply_residual(raw, residual)
        reopened = yaml.safe_load(yaml.safe_dump(adopted))
        after = tab.project_score(reopened, combined_raw)
        self.assertEqual(after.patterns, projected.patterns)
        notes = reopened['score']['patterns']['B']['beats'][-1]['notes']
        self.assertEqual([n['instrument'] for n in notes], [1, 0])
        self.assertEqual(len({n['id'] for n in notes}), 2)
        self.assertEqual({p['note'] for p in after.positions if p['pattern'] == 1 and p.get('row') == 12 and p['kind'] == 'note'},
                         {n['id'] for n in notes})
        with self.assertRaisesRegex(ValueError, 'no raw pitched attacks'):
            tab.promote_pattern(reopened, after, 1, 'guitar')

    def test_partial_promotion_ends_at_next_raw_attack_without_added_noteoff(self):
        song, raw = fixture()
        raw[1].rows[12][0] = parse_cell('C-5 01 ... X40')
        raw[1].rows[24][0] = parse_cell('D-5 01 ... ...')
        # The second attack has unknown final duration; selective adoption can
        # still retain it as the boundary of the first note without inventing off.
        projected = tab.project_score(song, raw)
        adopted, residual = tab.promote_pattern(song, projected, 1, 'guitar', [{'row': 12, 'ch': 0}])
        after = tab.project_score(adopted, self.apply_residual(raw, residual))
        self.assertEqual(after.patterns, projected.patterns)
        self.assertNotIn((1, 24, 0, 'note'), after.owners)
        with self.assertRaisesRegex(ValueError, 'unknown duration'):
            tab.promote_pattern(song, projected, 1, 'guitar')

    def test_promotion_unknown_or_cut_ending_refuses_entire_selection(self):
        song, raw = fixture()
        for ending, message in [(None, 'unknown duration'), (254, 'cut/fade')]:
            raw[1].rows[12][0] = parse_cell('C-5 01 ... ...')
            raw[1].rows[24][0] = Cell(note=ending)
            projected = tab.project_score(song, raw)
            original_song, original_raw = copy.deepcopy(song), copy.deepcopy(raw)
            with self.subTest(ending=ending), self.assertRaisesRegex(ValueError, message):
                tab.promote_pattern(song, projected, 1, 'guitar')
            self.assertEqual(song, original_song)
            self.assertEqual(raw, original_raw)

    def test_twenty_five_strings_signed_capo_and_channel_mapping(self):
        song = {'module': {'channels': 25, 'speed': 6}, 'patterns': {'A': {'rows': 16}}, 'orders': ['A']}
        song = tab.apply_score_edit(song, {'op': 'track_set', 'track': 'wide', 'value': {
            'tuning': list(range(64, 39, -1)), 'channels': list(range(25)), 'instrument': 1, 'capo': -24}})
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'A',
            'beat': beat('n', [0, 1], [dict(note('n1', 40, 1, 0), channel=24)], track='wide')})
        raw = [Pattern('A', [[Cell() for _ in range(25)] for _ in range(16)])]
        self.assertEqual(tab.project_score(song, raw).patterns[0].rows[0][24].note, 40)
        moved = tab.apply_structure_edit(song, {'op': 'channel_move', 'ch': 24, 'to': 0})
        self.assertEqual(moved['score']['patterns']['A']['beats'][0]['notes'][0]['channel'], 0)
        for capo in (-25, 25):
            invalid = copy.deepcopy(song)
            invalid['score']['tracks']['wide']['capo'] = capo
            with self.assertRaises(ValueError):
                tab.validate_score(invalid)

    def test_explicit_tie_set_delete_preserves_endpoints_and_validation(self):
        song, raw = fixture()
        tie = copy.deepcopy(song['score']['ties'][0])
        removed = tab.apply_score_edit(song, {'op': 'tie_delete', 'from': tie['from'], 'to': tie['to']})
        self.assertEqual(removed['score']['ties'], [])
        restored = tab.apply_score_edit(removed, {'op': 'tie_set', **tie})
        self.assertEqual(tab.project_score(restored, raw).patterns, tab.project_score(song, raw).patterns)
        self.assertEqual(tab.apply_score_edit(restored, {'op': 'tie_set', **tie})['score']['ties'], [tie])
        with self.assertRaisesRegex(ValueError, 'no matching tie'):
            tab.apply_score_edit(removed, {'op': 'tie_delete', 'from': tie['from']})
        bad = dict(tie, to={'occurrence': 'ob', 'note': 'missing'})
        with self.assertRaisesRegex(ValueError, 'unknown note'):
            tab.apply_score_edit(removed, {'op': 'tie_set', **bad})

    def test_tracker_staff_groups_follow_sound_memory_and_keep_ambiguous_parts(self):
        from vulturetracker.model import Channel, Sample, Instrument
        rows = [[Cell() for _ in range(6)] for _ in range(2)]
        for ch, slot in enumerate([1, 0, 2, 0, 1, 0]):
            rows[0][ch] = Cell(note=60 + ch, instrument=slot)
        rows[0][1] = Cell(instrument=1)  # Instrument-only event, then a remembered note.
        rows[1][1] = Cell(note=67)
        rows[1][4] = Cell(note=68, instrument=2)  # Mixed sounds must not merge.
        next_rows = [[Cell(note=70), Cell(note=72), Cell(), Cell(note=72, instrument=1), Cell(), Cell()]]
        mod = Module(channels=[Channel(name=str(i)) for i in range(6)], samples=[Sample(), Sample()],
                     patterns=[Pattern('first', rows), Pattern('next', next_rows), Pattern('unused', [[Cell(note=60, instrument=2)]])],
                     orders=[0, 254, 1, 1, 255, 2])
        for instruments in (None, [Instrument(name='same'), Instrument(name='same')]):
            with self.subTest(instruments=instruments is not None):
                mod.instruments = instruments
                before = copy.deepcopy(mod)
                groups = tab.tracker_staff_groups(mod)
                self.assertEqual([g['channels'] for g in groups], [[0, 1], [2], [3], [4], [5]])
                self.assertEqual([g['slot'] for g in groups], [1, 2, None, None, None])
                self.assertEqual(groups[0]['name'], 'Sample 01' if instruments is None else 'Instrument 01')
                self.assertEqual(mod, before)

    def test_raw_preview_is_visible_without_adoption_or_fake_note_identity(self):
        song, raw = fixture()
        raw[1].rows[12][0] = parse_cell('C-5 01 v37 X40')
        raw[1].rows[24][0] = parse_cell('D-5 01 ... ...')
        projection = tab.project_score(song, raw)
        source = copy.deepcopy(song)
        entries = tab.raw_note_view(song, projection)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['pitch'], 60)
        self.assertEqual(entries[0]['duration'], [1, 1])
        self.assertEqual(entries[0]['source'], 'raw')
        self.assertFalse(entries[0]['editable'])
        self.assertNotIn('note', entries[0])
        self.assertEqual(entries[0]['string'], 2)
        self.assertIsNone(entries[1]['duration'])
        self.assertIn('unknown duration', entries[1]['reason'])
        json.dumps(tab.score_view(song, projection))
        self.assertEqual(song, source)

    def test_tied_note_and_beat_deletion_require_explicit_incident_cleanup(self):
        song, raw = fixture()
        original = copy.deepcopy(song)
        for edit in ({'op': 'note_delete', 'pattern': 'A', 'beat': 'tail', 'note': 'tailn'},
                     {'op': 'beat_delete', 'pattern': 'A', 'beat': 'tail'}):
            with self.subTest(op=edit['op']), self.assertRaisesRegex(ValueError, 'remove_ties: true'):
                tab.apply_score_edit(song, edit)
            candidate = tab.apply_score_edit(song, dict(edit, remove_ties=True))
            self.assertEqual(candidate['score']['ties'], [])
            result = tab.project_score(candidate, raw)
            self.assertIsNone(result.patterns[0].rows[42][0].note)
            self.assertEqual(result.patterns[1].rows[0][0].note, 64)  # surviving continuation attacks
            self.assertEqual(result.patterns[1].rows[6][0].note, NOTE_OFF)
        self.assertEqual(song, original)
        with self.assertRaisesRegex(ValueError, 'must be a boolean'):
            tab.apply_score_edit(song, {'op': 'beat_delete', 'pattern': 'A', 'beat': 'tail', 'remove_ties': 1})

    def test_tie_cleanup_keeps_unrelated_edges_and_chain_endpoints(self):
        song, raw = fixture()
        a = beat('a2', [7, 2], [note('a2n', 45, 1, 5)], 8, track='bass')
        b = beat('b2', [0, 1], [note('b2n', 45, 1, 5)], 8, track='bass')
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'A', 'beat': a})
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B', 'beat': b})
        other_tie = {'from': {'occurrence': 'oa', 'note': 'a2n'}, 'to': {'occurrence': 'ob', 'note': 'b2n'}}
        song = tab.apply_score_edit(song, {'op': 'tie_set', **other_tie})
        tab.project_score(song, raw)
        candidate = tab.apply_score_edit(song, {'op': 'note_delete', 'pattern': 'A', 'beat': 'tail',
                                              'note': 'tailn', 'remove_ties': True})
        self.assertEqual(candidate['score']['ties'], [other_tie])
        result = tab.project_score(candidate, raw)
        self.assertEqual(result.patterns[1].rows[0][0].note, 64)
        self.assertIsNone(result.patterns[1].rows[0][6].note)
        self.assertEqual(result.patterns[1].rows[6][6].note, NOTE_OFF)
        detached = tab.apply_score_edit(song, {'op': 'tie_delete', **other_tie})
        self.assertEqual(detached['score']['ties'], [song['score']['ties'][0]])

    def test_tied_pitch_fret_channel_and_instrument_changes_refuse_atomically(self):
        song, raw = fixture()
        before = copy.deepcopy(song)
        for patch in ({'pitch': 65}, {'fret': 1}, {'channel': 1}, {'instrument': 2}, {'volume': 30}):
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, 'tie continuity would change'):
                tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'tail',
                                          'note': dict(id='tailn', **patch)})
            self.assertEqual(song, before)
        projected = tab.project_score(song, raw)
        with self.assertRaisesRegex(ValueError, 'tie continuity would change'):
            tab.translate_pattern_edits(song, projected, [(0, [{'row': 42, 'ch': 0, 'cell': 'F-5 01 ... ...'}])])
        self.assertEqual(song, before)

    def test_retuning_and_channel_moves_preserve_tie_continuity(self):
        song, raw = fixture()
        track = copy.deepcopy(song['score']['tracks']['guitar'])
        track['capo'] = -1
        tuned = tab.apply_score_edit(song, {'op': 'track_set', 'track': 'guitar', 'value': track})
        self.assertEqual(tuned['score']['patterns']['A']['beats'][-2]['notes'][0]['pitch'], 64)
        self.assertEqual(tuned['score']['patterns']['A']['beats'][-2]['notes'][0]['fret'], 1)
        self.assertEqual(tab.project_score(tuned, raw).patterns, tab.project_score(song, raw).patterns)
        moved = tab.apply_structure_edit(tuned, {'op': 'channel_move', 'ch': 0, 'to': 2})
        moved_raw = copy.deepcopy(raw)
        for p in moved_raw:
            for row in p.rows:
                row.insert(2, row.pop(0))
        projected = tab.project_score(moved, moved_raw)
        self.assertEqual(projected.patterns[0].rows[42][2].note, 64)
        self.assertIsNone(projected.patterns[1].rows[0][2].note)
        self.assertEqual(projected.patterns[1].rows[6][2].note, NOTE_OFF)

    def test_whole_beat_move_preserves_chord_ids_channels_duration_and_raw_fields(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'] = [song['score']['patterns']['A']['beats'][0]]
        song['score']['ties'] = []
        raw[0].rows[18][1].effect, raw[0].rows[18][1].param = 8, 52
        raw[0].lanes[(18, 1)] = ('e', 1)
        before = copy.deepcopy(song)
        original_raw = copy.deepcopy(raw)
        projected = tab.project_score(song, raw)
        candidate = tab.move_beat(song, projected, 0, 'chord', 18)
        reopened = yaml.safe_load(yaml.safe_dump(candidate))
        moved = reopened['score']['patterns']['A']['beats'][0]
        self.assertEqual(moved['id'], 'chord')
        self.assertEqual(moved['notes'], before['score']['patterns']['A']['beats'][0]['notes'])
        self.assertEqual(moved['written'], before['score']['patterns']['A']['beats'][0]['written'])
        self.assertEqual(moved['at'], [3, 2])
        result = tab.project_score(reopened, raw)
        for ch, pitch in ((0, 64), (1, 60), (2, 67)):
            self.assertIsNone(result.patterns[0].rows[0][ch].note)
            self.assertEqual(result.patterns[0].rows[18][ch].note, pitch)
            self.assertEqual(result.patterns[0].rows[30][ch].note, NOTE_OFF)
        self.assertEqual(result.patterns[0].rows[0][1].effect, 24)
        self.assertEqual(result.patterns[0].rows[18][1].effect, 8)
        self.assertEqual(result.patterns[0].lanes, raw[0].lanes)
        self.assertEqual(song, before)
        self.assertEqual(raw, original_raw)

    def test_beat_move_refuses_tied_member_or_destination_conflicts(self):
        song, raw = fixture()
        projected = tab.project_score(song, raw)
        with self.assertRaisesRegex(ValueError, 'tied note'):
            tab.move_beat(song, projected, 0, 'tail', 30)
        candidate = tab.move_beat(song, projected, 0, 'chord', 12)
        with self.assertRaisesRegex(ValueError, 'overlapping beats'):
            tab.project_score(candidate, raw)
        with self.assertRaisesRegex(ValueError, 'pattern boundary'):
            tab.move_beat(song, projected, 0, 'chord', 47)

    def test_deleting_middle_of_tie_chain_removes_both_incident_edges(self):
        song, raw = fixture()
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B',
            'beat': beat('third', [1, 2], [note('thirdn', 64, 1, 0)], 8)})
        song = tab.apply_score_edit(song, {'op': 'tie_set',
            'from': {'occurrence': 'ob', 'note': 'headn'}, 'to': {'occurrence': 'ob', 'note': 'thirdn'}})
        before = tab.project_score(song, raw)
        self.assertIsNone(before.patterns[1].rows[6][0].note)
        candidate = tab.apply_score_edit(song, {'op': 'beat_delete', 'pattern': 'B', 'beat': 'head', 'remove_ties': True})
        self.assertEqual(candidate['score']['ties'], [])
        after = tab.project_score(candidate, raw)
        self.assertEqual(after.patterns[0].rows[42][0].note, 64)
        self.assertEqual(after.patterns[1].rows[0][0].note, NOTE_OFF)
        self.assertEqual(after.patterns[1].rows[6][0].note, 64)
        self.assertEqual(after.patterns[1].rows[12][0].note, NOTE_OFF)
        self.assertEqual(len(song['score']['ties']), 2)

    def test_clipboard_chord_rest_two_voices_preserve_properties_not_raw_effects(self):
        song, raw = fixture()
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'A',
            'beat': beat('lower_voice', [0, 1], [note('lower', 40, 6, 0)], 2, voice=1)})
        chord = song['score']['patterns']['A']['beats'][0]
        chord['notes'][0].update(volume=37, spelling={'step': 'C', 'alter': 0}, channel=1)
        raw[1].rows[6][1] = parse_cell('... .. ... X20')
        projected = tab.project_score(song, raw)
        original, original_raw = copy.deepcopy(song), copy.deepcopy(raw)
        clipboard = tab.capture_score_clipboard(song, 'A', ['rest', 'lower_voice', 'chord'])
        frozen_clipboard = copy.deepcopy(clipboard)
        json.dumps(clipboard)
        candidate = tab.paste_score_clipboard(song, projected, 1, 6, clipboard)
        result = tab.project_score(candidate, raw)
        pasted = {b['id']: b for b in candidate['score']['patterns']['B']['beats']}
        self.assertEqual(pasted['copy_chord']['at'], [1, 2])
        self.assertEqual(pasted['copy_lower_voice']['voice'], 1)
        self.assertEqual(pasted['copy_rest']['at'], [5, 2])
        self.assertEqual(pasted['copy_rest']['notes'], [])
        copied_note = pasted['copy_chord']['notes'][0]
        self.assertEqual({k: v for k, v in copied_note.items() if k != 'id'},
                         {k: v for k, v in chord['notes'][0].items() if k != 'id'})
        self.assertEqual(result.patterns[1].rows[6][1].note, 60)
        self.assertEqual(result.patterns[1].rows[6][1].param, 32)
        self.assertEqual(result.patterns[0].rows[0][1].param, 64)
        self.assertEqual(song, original)
        self.assertEqual(raw, original_raw)
        self.assertEqual(clipboard, frozen_clipboard)

    def test_clipboard_paste_twice_gets_fresh_ids_and_roundtrips(self):
        song, raw = fixture()
        long_id = 'n' * 80
        song['score']['patterns']['A']['beats'][0]['notes'][0]['id'] = long_id
        projection = tab.project_score(song, raw)
        clipboard = tab.capture_score_clipboard(song, 'A', ['chord'])
        first = tab.paste_score_clipboard(song, projection, 1, 12, clipboard)
        first_projection = tab.project_score(first, raw)
        second = tab.paste_score_clipboard(first, first_projection, 1, 24, clipboard)
        reopened = yaml.safe_load(yaml.safe_dump(second))
        self.assertEqual(tab.project_score(reopened, raw).patterns, tab.project_score(second, raw).patterns)
        beats = reopened['score']['patterns']['B']['beats']
        self.assertEqual([b['id'] for b in beats], ['head', 'copy_chord', 'copy_chord_2'])
        ids = [n['id'] for b in beats for n in b['notes']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(len(i) <= 80 for i in ids))
        self.assertNotEqual(beats[1]['notes'][0]['id'], beats[2]['notes'][0]['id'])
        self.assertEqual(len(song['score']['patterns']['B']['beats']), 1)

    def test_clipboard_internal_tie_uses_fresh_destination_note_ids(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'] = [
            beat('first', [0, 1], [note('one', 60, 2, 1)]),
            beat('second', [1, 1], [note('two', 60, 2, 1)])]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = [{'from': {'occurrence': 'oa', 'note': 'one'},
                                 'to': {'occurrence': 'oa', 'note': 'two'}}]
        projected = tab.project_score(song, raw)
        clipboard = tab.capture_score_clipboard(song, 'A', ['second', 'first'])
        self.assertEqual(clipboard['ties'], [{'from': 'one', 'to': 'two'}])
        candidate = tab.paste_score_clipboard(song, projected, 1, 12, clipboard)
        self.assertEqual(candidate['score']['ties'][-1], {'from': {'occurrence': 'ob', 'note': 'copy_one'},
                                                       'to': {'occurrence': 'ob', 'note': 'copy_two'}})
        result = tab.project_score(candidate, raw)
        self.assertEqual(result.patterns[1].rows[12][1].note, 60)
        self.assertIsNone(result.patterns[1].rows[24][1].note)
        self.assertEqual(result.patterns[1].rows[36][1].note, NOTE_OFF)
        self.assertEqual(tab.capture_score_clipboard(song, 'A', ['first'])['ties'], [])
        # An exact end at the final pattern boundary: the standalone IT ends there, so no release cell is
        # invented; every other release stays.
        boundary = tab.paste_score_clipboard(song, projected, 1, 24, clipboard)
        ended = tab.project_score(boundary, raw)
        self.assertFalse(any(o['role'] == 'release' and o['note'] == 'first' for o in ended.owners.values()))

    def test_clipboard_external_ties_and_ambiguous_occurrences_are_refused(self):
        song, raw = fixture()
        self.assertEqual(tab.capture_score_clipboard(song, 'A', ['tail'])['ties'], [])
        song['score']['patterns']['A']['beats'] = [
            beat('first', [0, 1], [note('one', 60, 2, 1)]),
            beat('second', [1, 1], [note('two', 60, 2, 1)])]
        song['score']['patterns']['B']['beats'] = []
        song['orders'] = ['A', 'A', 'B']
        song['score']['order_ids'] = ['oa', 'oa2', 'ob']
        song['score']['ties'] = [{'from': {'occurrence': oid, 'note': 'one'},
                                 'to': {'occurrence': oid, 'note': 'two'}} for oid in ('oa', 'oa2')]
        projected = tab.project_score(song, raw)
        with self.assertRaisesRegex(ValueError, 'source occurrence explicitly'):
            tab.capture_score_clipboard(song, 'A', ['first', 'second'])
        clipboard = tab.capture_score_clipboard(song, 'A', ['first', 'second'], 'oa2')
        self.assertEqual(len(clipboard['ties']), 1)
        with self.assertRaisesRegex(ValueError, 'make the pattern unique'):
            tab.paste_score_clipboard(song, projected, 0, 24, clipboard, 'oa')
        bad = copy.deepcopy(clipboard)
        bad['ties'][0]['to'] = 'not-selected'
        with self.assertRaisesRegex(ValueError, 'dangling/external tie'):
            tab.paste_score_clipboard(song, projected, 1, 12, bad)

    def test_clipboard_collision_and_unrepresentable_timing_leave_source_immutable(self):
        song, raw = fixture()
        projected = tab.project_score(song, raw)
        source = copy.deepcopy(song)
        clipboard = tab.capture_score_clipboard(song, 'A', ['chord'])
        candidate = tab.paste_score_clipboard(song, projected, 0, 12, clipboard)
        with self.assertRaisesRegex(ValueError, 'overlapping beats'):
            tab.project_score(candidate, raw)
        bad = copy.deepcopy(clipboard)
        bad['beats'][0]['at'] = [1, 5]
        with self.assertRaisesRegex(ValueError, 'not representable'):
            tab.paste_score_clipboard(song, projected, 1, 12, bad)
        with self.assertRaisesRegex(ValueError, 'pattern boundary'):
            tab.paste_score_clipboard(song, projected, 1, 47, clipboard)
        self.assertEqual(song, source)

    def test_clipboard_rejects_duplicate_selection_and_malformed_local_ids(self):
        song, raw = fixture()
        projected = tab.project_score(song, raw)
        with self.assertRaisesRegex(ValueError, 'duplicate beat IDs'):
            tab.capture_score_clipboard(song, 'A', ['chord', 'chord'])
        with self.assertRaisesRegex(ValueError, '1..1024'):
            tab.capture_score_clipboard(song, 'A', [])
        clipboard = tab.capture_score_clipboard(song, 'A', ['chord'])
        clipboard['beats'][0]['notes'][1]['id'] = clipboard['beats'][0]['notes'][0]['id']
        with self.assertRaisesRegex(ValueError, 'duplicate note IDs'):
            tab.paste_score_clipboard(song, projected, 1, 12, clipboard)

    def test_measure_set_updates_exact_meter_without_retiming_notes(self):
        song, raw = fixture()
        original = copy.deepcopy(song)
        expected = tab.project_score(song, raw).patterns
        measure = {'id': 'bar_a', 'from': {'occurrence': 'oa', 'at': [0, 1]},
                   'to': {'occurrence': 'oa', 'at': [4, 1]}, 'meter': [4, 4]}
        added = tab.apply_score_edit(song, {'op': 'measure_set', 'measure': measure})
        self.assertEqual(tab.project_score(added, raw).patterns, expected)
        shorter = copy.deepcopy(measure)
        shorter.update(to={'occurrence': 'oa', 'at': [3, 1]}, meter=[3, 4])
        changed = tab.apply_score_edit(added, {'op': 'measure_set', 'measure': shorter})
        self.assertEqual(changed['score']['measures'], [shorter])
        self.assertEqual(tab.project_score(changed, raw).patterns, expected)
        deleted = tab.apply_score_edit(changed, {'op': 'measure_delete', 'measure': 'bar_a'})
        self.assertEqual(deleted['score']['measures'], [])
        self.assertEqual(deleted['score']['patterns'], original['score']['patterns'])
        self.assertEqual(deleted['score']['ties'], original['score']['ties'])
        # The original immutable candidate remains a complete undo snapshot.
        self.assertEqual(song, original)
        self.assertEqual(yaml.safe_load(yaml.safe_dump(added))['score']['measures'], [measure])
        with self.assertRaisesRegex(ValueError, 'unknown measure'):
            tab.apply_score_edit(deleted, {'op': 'measure_delete', 'measure': 'bar_a'})

    def test_measure_operations_refuse_bounds_overlap_and_unsupported_playback_headers(self):
        song, raw = fixture()
        measure = {'id': 'm', 'from': {'occurrence': 'oa', 'at': [0, 1]},
                   'to': {'occurrence': 'oa', 'at': [4, 1]}, 'meter': [4, 4]}
        candidate = tab.apply_score_edit(song, {'op': 'measure_set', 'measure': measure})
        overlap = tab.apply_score_edit(candidate, {'op': 'measure_set', 'measure': dict(measure, id='overlap')})
        with self.assertRaisesRegex(ValueError, 'overlapping measures'):
            tab.project_score(overlap, raw)
        for change, message in [({'to': {'occurrence': 'oa', 'at': [5, 1]}, 'meter': [5, 4]}, 'outside pattern'),
                                ({'meter': [5, 4]}, 'does not match its meter')]:
            invalid = tab.apply_score_edit(song, {'op': 'measure_set', 'measure': dict(measure, **change)})
            with self.assertRaisesRegex(ValueError, message):
                tab.project_score(invalid, raw)
        for change, message in [({'from': {'occurrence': 'missing', 'at': [0, 1]}}, 'unknown occurrence'),
                                ({'meter': [4, 3]}, 'power of two'),
                                ({'tempo': 90}, 'unsupported by shared playback'),
                                ({'key_change': {'fifths': 1}}, 'unsupported fields')]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                tab.apply_score_edit(song, {'op': 'measure_set', 'measure': dict(measure, **change)})

    def test_measure_identity_distinguishes_reused_pattern_occurrences(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'] = [song['score']['patterns']['A']['beats'][0]]
        song['score']['ties'] = []
        song['orders'] = ['A', 'A', 'B']
        song['score']['order_ids'] = ['oa', 'oa2', 'ob']
        for identity, occurrence in [('m_first', 'oa'), ('m_second', 'oa2')]:
            song = tab.apply_score_edit(song, {'op': 'measure_set', 'measure': {
                'id': identity, 'from': {'occurrence': occurrence, 'at': [0, 1]},
                'to': {'occurrence': occurrence, 'at': [4, 1]}, 'meter': [4, 4]}})
        expected = tab.project_score(song, raw).patterns
        deleted = tab.apply_score_edit(song, {'op': 'measure_delete', 'measure': 'm_first'})
        self.assertEqual([m['id'] for m in deleted['score']['measures']], ['m_second'])
        self.assertEqual(deleted['score']['measures'][0]['from']['occurrence'], 'oa2')
        self.assertEqual(tab.project_score(deleted, raw).patterns, expected)

    def test_track_delete_explicitly_removes_only_its_beats_and_incident_ties(self):
        song, raw = fixture()
        song = tab.apply_score_edit(song, {'op': 'measure_set', 'measure': {
            'id': 'm', 'from': {'occurrence': 'oa', 'at': [0, 1]},
            'to': {'occurrence': 'oa', 'at': [4, 1]}, 'meter': [4, 4]}})
        original = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'remove_notes: true'):
            tab.apply_score_edit(song, {'op': 'track_delete', 'track': 'guitar'})
        deleted = tab.apply_score_edit(song, {'op': 'track_delete', 'track': 'guitar', 'remove_notes': True})
        self.assertEqual(set(deleted['score']['tracks']), {'bass'})
        self.assertEqual([b['id'] for b in deleted['score']['patterns']['A']['beats']], ['bass'])
        self.assertEqual(deleted['score']['patterns']['B']['beats'], [])
        self.assertEqual(deleted['score']['ties'], [])
        self.assertEqual(deleted['score']['measures'], original['score']['measures'])
        self.assertEqual(deleted['module'], original['module'])
        self.assertEqual(deleted['samples'], original['samples'])
        self.assertEqual(deleted['patterns'], original['patterns'])
        result = tab.project_score(deleted, raw)
        self.assertEqual(result.patterns[0].rows[0][1], parse_cell('... .. ... X40'))
        self.assertEqual(result.patterns[0].rows[0][6].note, 40)
        self.assertEqual(song, original)
        self.assertEqual(tab.project_score(yaml.safe_load(yaml.safe_dump(deleted)), raw).patterns, result.patterns)

    def test_unused_track_delete_and_strict_removal_flag(self):
        song, _ = fixture()
        song['score']['patterns']['A']['beats'] = [b for b in song['score']['patterns']['A']['beats'] if b['track'] != 'bass']
        removed = tab.apply_score_edit(song, {'op': 'track_delete', 'track': 'bass'})
        self.assertNotIn('bass', removed['score']['tracks'])
        self.assertEqual(removed['score']['patterns'], song['score']['patterns'])
        for flag in (1, 'yes', None):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, 'must be a boolean'):
                tab.apply_score_edit(song, {'op': 'track_delete', 'track': 'guitar', 'remove_notes': flag})

    def test_track_midi_metadata_preserves_implicit_fingering_and_playback(self):
        song, raw = plan_fixture()
        for spec in song['score']['patterns'].values():
            for entry in spec['beats']:
                for item in entry['notes']:
                    item.pop('string', None)
                    item.pop('fret', None)
        original = copy.deepcopy(song)
        before = tab.playback_plan(song, raw, 48000)['events']
        track = dict(song['score']['tracks']['guitar'], name='Export guitar',
                     midi={'program': 24, 'bank': 129})
        changed = tab.apply_score_edit(song, {'op': 'track_set', 'track': 'guitar', 'value': track})
        self.assertEqual(changed['score']['patterns'], song['score']['patterns'])
        self.assertEqual(tab.playback_plan(changed, raw, 48000)['events'], before)
        reopened = yaml.safe_load(yaml.safe_dump(changed))
        self.assertEqual(reopened, changed)
        self.assertEqual(song, original)
        for midi in ({'program': 0}, {'program': 127, 'bank': 16383}):
            tab.apply_score_edit(song, {'op': 'track_set', 'track': 'guitar', 'value': dict(track, midi=midi)})
        for midi in (None, {}, {'program': True}, {'program': -1}, {'program': 128},
                     {'program': 0, 'bank': -1}, {'program': 0, 'bank': 16384},
                     {'program': 0, 'bank': True}, {'program': 0, 'channel': 1}):
            with self.subTest(midi=midi), self.assertRaises(ValueError):
                tab.apply_score_edit(song, {'op': 'track_set', 'track': 'guitar', 'value': dict(track, midi=midi)})

    def test_midi_source_pan_exact_schema_and_required_program(self):
        song, _ = plan_fixture()
        track = song['score']['tracks']['guitar']
        for value, anchor in ((0, 0), (63, 32), (127, 64), (63, 0)):
            binding = dict(value=value, mixer_pan=anchor)
            changed = tab.apply_score_edit(song, dict(op='track_set', track='guitar',
                value=dict(track, midi=dict(program=25, source_pan=binding))))
            self.assertEqual(changed['score']['tracks']['guitar']['midi']['source_pan'], binding)
            self.assertEqual(yaml.safe_load(yaml.safe_dump(changed)), changed)
        invalid = [None, {}, [], dict(value=63), dict(mixer_pan=32),
                   dict(value=True, mixer_pan=32), dict(value=63, mixer_pan=False),
                   dict(value=-1, mixer_pan=32), dict(value=128, mixer_pan=32),
                   dict(value=63, mixer_pan=-1), dict(value=63, mixer_pan=65),
                   dict(value=63.0, mixer_pan=32), dict(value=63, mixer_pan=32.0),
                   dict(value='63', mixer_pan=32), dict(value=63, mixer_pan=32, extra=0)]
        before = copy.deepcopy(song)
        for binding in invalid:
            with self.subTest(binding=binding), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='track_set', track='guitar',
                    value=dict(track, midi=dict(program=25, source_pan=binding))))
            self.assertEqual(song, before)
        with self.assertRaisesRegex(ValueError, 'MIDI program'):
            tab.apply_score_edit(song, dict(op='track_set', track='guitar',
                value=dict(track, midi=dict(source_pan=dict(value=63, mixer_pan=32)))))

    def test_midi_source_pan_track_edits_preserve_or_clear_ownership(self):
        song, _ = plan_fixture()
        track = song['score']['tracks']['guitar']
        track['midi'] = dict(program=25, bank=0, source_pan=dict(value=63, mixer_pan=32))
        before = copy.deepcopy(song)
        for field, value in (('name', 'New name'), ('program', 26), ('bank', 129)):
            edited = copy.deepcopy(track)
            (edited['midi'] if field in ('program', 'bank') else edited)[field] = value
            changed = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=edited))
            self.assertEqual(changed['score']['tracks']['guitar']['midi']['source_pan'],
                             track['midi']['source_pan'])
            self.assertEqual(song, before)
            self.assertEqual(edited['midi']['source_pan'], track['midi']['source_pan'])
        reassigned = copy.deepcopy(track)
        reassigned['channels'] = list(reversed(track['channels']))
        changed = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=reassigned))
        self.assertEqual(changed['score']['tracks']['guitar']['midi'], dict(program=25, bank=0))
        self.assertEqual(reassigned['midi'], track['midi'])
        removed = copy.deepcopy(track)
        removed.pop('midi')  # Clearing the program removes its entire optional MIDI mapping.
        cleared = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=removed))
        self.assertNotIn('midi', cleared['score']['tracks']['guitar'])
        self.assertEqual(song, before)

    def test_midi_source_pan_is_audio_neutral_and_keeps_implicit_fingering(self):
        song, raw = plan_fixture()
        for spec in song['score']['patterns'].values():
            for b in spec['beats']:
                for n in b['notes']:
                    n.pop('string', None)
                    n.pop('fret', None)
        track = copy.deepcopy(song['score']['tracks']['guitar'])
        track['midi'] = dict(program=25, source_pan=dict(value=63, mixer_pan=32))
        changed = tab.apply_score_edit(song, dict(op='track_set', track='guitar', value=track))
        self.assertEqual(changed['module'], song['module'])
        self.assertEqual(changed['score']['patterns'], song['score']['patterns'])
        self.assertEqual(tab.project_score(changed, raw).patterns, tab.project_score(song, raw).patterns)
        for rate in (44100, 48000):
            self.assertEqual(tab.playback_plan(changed, raw, rate), tab.playback_plan(song, raw, rate))

    def test_track_notation_metadata_stem_override_and_auto_spelling_do_not_change_audio_cells(self):
        song, raw = fixture()
        before = tab.project_score(song, raw).patterns
        track = copy.deepcopy(song['score']['tracks']['guitar'])
        track.update(name='Rhythm Guitar', color='#12aBcF', clef='treble', key={'fifths': -3, 'mode': 'minor'}, stem='up')
        changed = tab.apply_score_edit(song, {'op': 'track_set', 'track': 'guitar', 'value': track})
        chord = copy.deepcopy(changed['score']['patterns']['A']['beats'][0])
        chord['stem'] = 'down'
        chord['notes'][0]['spelling'] = None
        changed = tab.apply_score_edit(changed, {'op': 'beat_set', 'pattern': 'A', 'beat': chord})
        projection = tab.project_score(changed, raw)
        self.assertEqual(projection.patterns, before)
        positions = [p for p in projection.positions if p['kind'] == 'beat']
        self.assertEqual(next(p['stem'] for p in positions if p['beat'] == 'chord'), 'down')
        self.assertEqual(next(p['stem'] for p in positions if p['beat'] == 't1'), 'up')
        reopened = yaml.safe_load(yaml.safe_dump(changed))
        self.assertEqual(reopened['score']['tracks']['guitar'], track)
        self.assertIsNone(reopened['score']['patterns']['A']['beats'][0]['notes'][0]['spelling'])
        with self.assertRaisesRegex(ValueError, 'spelling does not match pitch'):
            tab.apply_score_edit(changed, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
                'note': {'id': 'c', 'spelling': {'step': 'D', 'alter': 0}}})

    def test_track_and_beat_metadata_validation(self):
        song, _ = fixture()
        for patch, message in [({'color': 'red'}, '#rrggbb'), ({'clef': 'other'}, 'unsupported clef'),
                               ({'key': {'fifths': 8}}, 'integer -7..7'),
                               ({'key': {'fifths': 1, 'mode': 'dorian'}}, 'major or minor'),
                               ({'stem': 'sideways'}, 'auto, up or down')]:
            track = dict(song['score']['tracks']['guitar'], **patch)
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, message):
                tab.apply_score_edit(song, {'op': 'track_set', 'track': 'guitar', 'value': track})
        invalid = copy.deepcopy(song['score']['patterns']['A']['beats'][0])
        invalid['stem'] = 1
        with self.assertRaisesRegex(ValueError, 'stem must be'):
            tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'A', 'beat': invalid})

    def test_exact_plan_arbitrary_tuplet_double_dots_and_fractional_overlay(self):
        song, raw = plan_fixture()
        tiny = beat('thirteen', [1, 13], [note('n13', 60, 2, 1)], 64, [13, 8])
        tiny['written']['dots'] = 2
        song['score']['patterns']['A']['beats'] = [tiny]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        source, source_raw = copy.deepcopy(song), copy.deepcopy(raw)
        with self.assertRaisesRegex(ValueError, 'not representable'):
            tab.project_score(song, raw)
        plan = tab.playback_plan(song, raw, 48000)
        on, off = plan['events']
        self.assertEqual(on['at'], [1, 13])
        self.assertEqual(off['at'], [15, 104])
        self.assertEqual(on['seconds'], [1, 26])
        self.assertEqual(plan['positions'][0]['row'], [12, 13])
        self.assertEqual(plan['positions'][0]['end_row'], [45, 26])
        self.assertEqual(on['frame'], round(Fraction(48000, 26)))
        self.assertEqual(off['frame'], round(Fraction(15, 208) * 48000))
        self.assertEqual(on['id'], 'oa/n13')
        self.assertEqual(on['instrument'], 1)
        json.dumps(plan)
        self.assertEqual(song, source)
        self.assertEqual(raw, source_raw)

    def test_exact_plan_long_run_rounds_absolute_time_without_accumulating_drift(self):
        song, _ = plan_fixture()
        song['module'].update(speed=6, tempo=137)
        song['patterns'] = {'A': {'rows': 200, 'data': ''}}
        song['orders'] = ['A'] * 255
        song['score']['order_ids'] = [f'occ_{i}' for i in range(255)]
        song['score']['ties'] = []
        song['score']['patterns'] = {'A': {'row_step': [1, 4], 'beats': [
            beat('pulse', [1, 13], [note('pulse_n', 60, 2, 1)], 8, [13, 8])]}}
        raw = [Pattern('A', [[Cell() for _ in range(7)] for _ in range(200)])]
        plan = tab.playback_plan(song, raw)
        attacks = [event for event in plan['events'] if event['type'] == 'note_on']
        self.assertEqual(len(attacks), 255)
        def nearest(value):
            return value.numerator // value.denominator + (2 * (value.numerator % value.denominator) >= value.denominator)
        for i, event in enumerate(attacks):
            exact = (50 * i + Fraction(1, 13)) * Fraction(60, 137) * 44100
            self.assertEqual(event['frame'], nearest(exact))
            self.assertLessEqual(abs(Fraction(event['frame']) - exact), Fraction(1, 2))
        accumulated = attacks[0]['frame'] + 254 * nearest(Fraction(50 * 60 * 44100, 137))
        self.assertGreater(abs(accumulated - attacks[-1]['frame']), 1)

    def test_exact_plan_ties_are_occurrence_specific_and_final_release_is_explicit(self):
        song, raw = plan_fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        with self.assertRaisesRegex(ValueError, 'occurrence-dependent tie'):
            tab.project_score(song, raw)
        plan = tab.playback_plan(song, raw, 48000)
        tails = [e for e in plan['events'] if e['note'] == 'tailn']
        self.assertEqual([(e['id'], e['type'], e['at']) for e in tails], [
            ('oa/tailn', 'note_on', [7, 2]), ('oa/tailn', 'note_off', [9, 2]),
            ('oa2/tailn', 'note_on', [23, 2]), ('oa2/tailn', 'note_off', [12, 1])])
        head = next(p for p in plan['positions'] if p['id'] == 'ob/headn')
        self.assertTrue(head['tied_in'])
        self.assertEqual(head['attack_id'], 'oa/tailn')
        self.assertFalse(any(e['id'] == 'ob/headn' for e in plan['events']))
        self.assertEqual(plan['duration']['frames'], 288000)
        self.assertEqual(tails[-1]['frame'], plan['duration']['frames'])

    def test_exact_plan_chords_and_equal_frame_noteoffs_precede_noteons(self):
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][0]['volume'] = 37
        plan = tab.playback_plan(song, raw, 48000)
        first = [e for e in plan['events'] if e['frame'] == 0 and e['type'] == 'note_on']
        self.assertEqual({e['pitch'] for e in first}, {40, 60, 64, 67})
        self.assertEqual(next(e['volume'] for e in first if e['note'] == 'c'), 37)
        at_boundary = [e['type'] for e in plan['events'] if e['frame'] == 24000]
        self.assertEqual(at_boundary, ['note_off', 'note_off', 'note_off', 'note_on'])
        # The same rule applies when distinct rational times round to one frame.
        song['score']['patterns']['A']['beats'] = [
            beat('early', [0, 1], [note('early_n', 60, 2, 1)]),
            beat('late', [1000001, 1000000], [note('late_n', 60, 2, 1)])]
        # Fraction input bound is 1,000,000; use an equivalent bounded onset.
        song['score']['patterns']['A']['beats'][1]['at'] = [1000000, 999999]
        song['score']['ties'] = []
        later = tab.playback_plan(song, raw, 48000)
        boundary = [e for e in later['events'] if e['frame'] == 24000]
        self.assertEqual([e['type'] for e in boundary], ['note_off', 'note_on'])

    def test_exact_plan_instrument_inheritance_resolves_prior_raw_state_or_refuses(self):
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'] = [beat('inherit', [1, 1], [dict(note('in', 64, 1, 0), instrument=0)])]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        with self.assertRaisesRegex(ValueError, 'inheritance 0 has no preceding'):
            tab.playback_plan(song, raw)
        raw[0].rows[0][0].instrument = 1
        plan = tab.playback_plan(song, raw)
        attack = next(e for e in plan['events'] if e['type'] == 'note_on')
        self.assertEqual(attack['instrument'], 1)
        self.assertEqual(attack['source_instrument'], 0)
        self.assertTrue(attack['instrument_inherited'])
        self.assertIsNone(attack['volume'])
        self.assertTrue(plan['diagnostics'])
        raw[0].rows[0][0].instrument = 2
        with self.assertRaisesRegex(ValueError, 'no declared instrument/sample'):
            tab.playback_plan(song, raw)

    def test_exact_plan_rejects_raw_controls_and_same_channel_sustain_conflicts(self):
        song, raw = plan_fixture()
        for effect, param in [(1, 6), (20, 0x1f), (2, 0), (3, 1), (19, 0xB0), (19, 0xE1)]:
            changed = copy.deepcopy(raw)
            changed[0].rows[30][6].effect, changed[0].rows[30][6].param = effect, param
            with self.subTest(effect=effect, param=param), self.assertRaisesRegex(ValueError, 'tempo/speed/flow'):
                tab.playback_plan(song, changed)
        changed = copy.deepcopy(raw)
        changed[0].rows[30][6] = parse_cell('... .. ... X40')
        self.assertEqual(tab.playback_plan(song, changed)['events'], tab.playback_plan(song, raw)['events'])
        for cell in (Cell(note=60), Cell(note=NOTE_OFF), Cell(instrument=1)):
            changed = copy.deepcopy(raw)
            changed[0].rows[1][1] = cell
            with self.subTest(cell=cell), self.assertRaisesRegex(ValueError, 'conflicts with score sustain'):
                tab.playback_plan(song, changed)
        # A residual attack outside the sustain remains backing material, not a
        # duplicate scheduled attack, and does not mutate its source.
        changed = copy.deepcopy(raw)
        changed[0].rows[30][1] = Cell(note=62, instrument=1)
        result = tab.playback_plan(song, changed)
        self.assertTrue(result['diagnostics'])
        self.assertFalse(any(e['pitch'] == 62 for e in result['events']))
        self.assertEqual(changed[0].rows[30][1].note, 62)

    def test_exact_plan_keeps_absolute_global_volume_in_backing_only(self):
        song, raw = plan_fixture()
        expected = tab.playback_plan(song, raw, 48000)
        for row, channel, value in ((0, 0, 0), (1, 1, 64), (30, 6, 128)):
            raw[0].rows[row][channel].effect = 22
            raw[0].rows[row][channel].param = value
        before = copy.deepcopy(raw)
        actual = tab.playback_plan(song, raw, 48000)
        self.assertEqual(actual['events'], expected['events'])
        self.assertEqual(actual['duration'], expected['duration'])
        self.assertEqual(raw, before)
        for cell in (Cell(effect=22, param=129), Cell(effect=22, param=255),
                     Cell(effect=13, param=65), Cell(volcmd=65), Cell(volcmd=128),
                     Cell(effect=8, param=64)):
            changed = copy.deepcopy(raw)
            changed[0].rows[30][6] = cell
            with self.subTest(cell=cell), self.assertRaisesRegex(ValueError, 'raw effect/volume'):
                tab.playback_plan(song, changed, 48000)

    def test_exact_plan_admits_qualified_parent_batch_commands_without_rewriting_source(self):
        song, raw = plan_fixture()
        expected = tab.playback_plan(song, raw, 48000)
        for cell in (Cell(effect=24, param=0), Cell(effect=24, param=255),
                     Cell(effect=13, param=0), Cell(effect=13, param=64),
                     Cell(effect=4, param=0), Cell(effect=4, param=7), Cell(effect=4, param=255),
                     Cell(volcmd=0), Cell(volcmd=64), Cell(effect=22, param=64, volcmd=32)):
            changed = copy.deepcopy(raw)
            changed[0].rows[30][6] = cell
            before = copy.deepcopy(changed)
            with self.subTest(cell=cell):
                self.assertEqual(tab.playback_plan(song, changed, 48000)['events'], expected['events'])
                self.assertEqual(changed, before)

    def test_qualified_volume_does_not_override_score_owned_attack_volume(self):
        song, raw = plan_fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][0]['volume'] = 37
        for volume in (23, 37):
            raw[0].rows[0][1].volcmd = volume
            with self.subTest(volume=volume), self.assertRaisesRegex(ValueError, 'score-owned attack volume'):
                tab.playback_plan(song, raw)
        raw[0].rows[0][1].volcmd = None
        raw[0].rows[1][1].volcmd = 23
        self.assertTrue(tab.playback_plan(song, raw)['events'])  # Later residual volume commands remain allowed.

    def test_exact_plan_reuses_measure_checks_and_refuses_zero_frame_notes(self):
        song, raw = plan_fixture()
        song['score']['measures'] = [{'id': 'm', 'from': {'occurrence': 'oa', 'at': [0, 1]},
                                    'to': {'occurrence': 'oa', 'at': [4, 1]}, 'meter': [5, 4]}]
        with self.assertRaisesRegex(ValueError, 'does not match its meter'):
            tab.playback_plan(song, raw)
        song['score']['measures'] = []
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('tiny', [0, 1], [note('tiny_n', 60, 2, 1)], 64, [1000000, 1])]
        song['score']['patterns']['B']['beats'] = []
        with self.assertRaisesRegex(ValueError, 'zero sample frames'):
            tab.playback_plan(song, raw, 8000)

    def test_exact_plan_half_frame_rounding_is_explicit_half_up(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('half_frame', [1, 48000], [note('half_n', 60, 2, 1)], 8)]
        song['score']['patterns']['B']['beats'] = []
        plan = tab.playback_plan(song, raw, 48000)
        self.assertEqual([event['frame'] for event in plan['events']], [1, 12001])

    def test_pattern_authoring_aligned_fields_preserve_raw_source_and_inheritance(self):
        song, raw = fixture()
        chord = song['score']['patterns']['A']['beats'][0]
        chord['notes'][0].update(instrument=0, volume=37)
        raw[0].rows[0][0].volcmd = 23  # This note has no authored volume; the raw field remains raw.
        view = tab.authoring_view(song, raw)
        before = copy.deepcopy((song, raw, view))
        result = tab.pattern_authoring_view(song, raw, 0, 'oa', view=view)
        fields = {(b['row'], b['ch'], b['field']): b for b in result['bindings']}
        self.assertEqual(fields[0, 1, 'instrument']['value'], 0)
        self.assertEqual(fields[0, 1, 'volcmd']['value'], 37)
        self.assertNotIn((0, 0, 'volcmd'), fields)
        self.assertEqual(fields[0, 1, 'note'], dict(row=0, ch=1, field='note', role='attack',
            occurrence='oa', pattern='A', beat='chord', note='c', value=60))
        self.assertEqual(len(fields), len(result['bindings']))
        cell = parse_cell(result['display_rows'][0][1])
        self.assertEqual((cell.note, cell.instrument, cell.volcmd, cell.effect, cell.param), (60, 0, 37, 24, 64))
        self.assertEqual(parse_cell(result['display_rows'][0][0]).volcmd, 23)
        self.assertEqual(result['rows'], [[format_cell(c) for c in row] for row in raw[0].rows])
        self.assertEqual({p['occurrence'] for p in result['positions'] + result['ownership']}, {'oa'})
        self.assertEqual(json.loads(json.dumps(result)), result)
        result['positions'][0]['written']['dots'] = 2
        result['ownership'][0]['fields'].append('effect')
        result['display_rows'][0][0] = 'changed'
        self.assertEqual((song, raw, view), before)

    def test_pattern_authoring_fractional_attacks_and_releases_never_round(self):
        for at, expected_fields in (([1, 13], []), ([0, 1], ['instrument', 'note'])):
            song, raw = fixture()
            song['score']['ties'] = []
            song['score']['patterns']['A']['beats'] = [
                beat('thirteen', at, [note('n13', 60, 2, 1)], 8, [13, 8])]
            result = tab.pattern_authoring_view(song, raw, 0, 'oa')
            position = next(p for p in result['positions'] if p['kind'] == 'note')
            self.assertEqual(position['row'], tab._pair(Fraction(*at) * 12))
            self.assertEqual(position['end_row'], tab._pair((Fraction(*at) + Fraction(4, 13)) * 12))
            self.assertEqual([b['field'] for b in result['bindings']], expected_fields)
            self.assertFalse(any(b['role'] == 'release' for b in result['bindings']))
            if at[0]:
                self.assertEqual(result['display_rows'], result['rows'])
            self.assertEqual(raw[0].rows[0][1].note, None)

    def test_pattern_authoring_repeated_occurrences_keep_different_tie_bindings(self):
        song, raw = fixture()
        song['orders'].append('B')
        song['score']['order_ids'].append('ob2')
        tied = tab.pattern_authoring_view(song, raw, 1, 'ob')
        restruck = tab.pattern_authoring_view(song, raw, 1, 'ob2')
        self.assertEqual([(b['row'], b['role'], b['occurrence']) for b in tied['bindings']], [(6, 'release', 'ob')])
        self.assertEqual([(b['row'], b['role']) for b in restruck['bindings']],
                         [(0, 'attack'), (0, 'attack'), (6, 'release')])
        left = next(p for p in tied['positions'] if p['kind'] == 'note')
        right = next(p for p in restruck['positions'] if p['kind'] == 'note')
        self.assertEqual((left['id'], left['attack_id'], left['tied_in']), ('ob/headn', 'oa/tailn', True))
        self.assertEqual((right['id'], right['attack_id'], right['tied_in']), ('ob2/headn', 'ob2/headn', False))
        self.assertEqual(parse_cell(tied['display_rows'][0][0]).note, None)
        self.assertEqual(parse_cell(restruck['display_rows'][0][0]).note, 64)

    def test_pattern_authoring_boundary_release_retains_source_and_yields_to_attacks(self):
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [song['score']['patterns']['A']['beats'][-2]]
        head = copy.deepcopy(song['score']['patterns']['B']['beats'])
        song['score']['patterns']['B']['beats'] = []
        result = tab.pattern_authoring_view(song, raw, 1, 'ob')
        self.assertEqual(result['bindings'], [dict(row=0, ch=0, field='note', role='release',
            occurrence='oa', pattern='A', beat='tail', note='tailn', value=NOTE_OFF, readonly=True)])
        self.assertEqual(result['positions'], [])
        self.assertEqual(result['ownership'], [])
        self.assertEqual(parse_cell(result['display_rows'][0][0]).note, NOTE_OFF)
        self.assertIsNone(raw[1].rows[0][0].note)
        song['score']['patterns']['B']['beats'] = head
        replaced = tab.pattern_authoring_view(song, raw, 1, 'ob')
        self.assertEqual({b['role'] for b in replaced['bindings'] if b['row'] == 0}, {'attack'})
        self.assertTrue(all(b['occurrence'] == 'ob' for b in replaced['bindings']))
        song['score']['patterns']['B']['beats'] = []
        raw[1].rows[0][0] = Cell(note=64, instrument=1)
        replaced = tab.pattern_authoring_view(song, raw, 1, 'ob')
        self.assertEqual(replaced['bindings'], [])
        self.assertEqual(replaced['display_rows'], replaced['rows'])
        song['orders'], song['score']['order_ids'] = ['A'], ['oa']
        final = tab.pattern_authoring_view(song, raw, 0, 'oa')
        self.assertFalse(any(b['role'] == 'release' for b in final['bindings']))
        self.assertEqual(final['ownership'][0]['end_row'], [48, 1])

    def test_pattern_authoring_conflicts_do_not_overwrite_or_claim_raw_fields(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][0]['volume'] = 37
        raw[0].rows[0][1] = Cell(note=61, instrument=2, volcmd=9, effect=24, param=64)
        raw[0].rows[12][1] = Cell(note=NOTE_OFF)
        before = copy.deepcopy((song, raw))
        result = tab.pattern_authoring_view(song, raw, 0, 'oa')
        for row in (0, 12):
            self.assertEqual(result['display_rows'][row][1], result['rows'][row][1])
            self.assertFalse(any(b['row'] == row and b['ch'] == 1 for b in result['bindings']))
        fields = {f for c in result['conflicts'] if c['row'] == [0, 1] and c['ch'] == 1 for f in c['fields']}
        self.assertEqual(fields, {'note', 'instrument', 'volcmd'})
        self.assertTrue(any(c['row'] == [12, 1] and c['fields'] == ['note'] for c in result['conflicts']))
        self.assertEqual((song, raw), before)

    def test_pattern_authoring_requires_matching_played_occurrence(self):
        song, raw = fixture()
        for index, occurrence, message in [(0, None, 'explicit played'), (0, 'missing', 'unknown occurrence'),
                                           (0, 'ob', 'does not match'), (2, 'oa', 'pattern index'),
                                           (True, 'oa', 'pattern index')]:
            with self.subTest(index=index, occurrence=occurrence), self.assertRaisesRegex(ValueError, message):
                tab.pattern_authoring_view(song, raw, index, occurrence)
        view = tab.authoring_view(song, raw)
        view['occurrences'][0]['pattern'] = 'B'
        with self.assertRaisesRegex(ValueError, 'view does not match'):
            tab.pattern_authoring_view(song, raw, 0, 'oa', view=view)
        song['orders'], song['score']['order_ids'], song['score']['ties'] = ['A'], ['oa'], []
        with self.assertRaisesRegex(ValueError, 'explicit played'):
            tab.pattern_authoring_view(song, raw, 1, None)

    def test_native_pattern_edits_aligned_fields_leave_fractional_notes_and_raw_cells_untouched(self):
        song, raw = fixture()
        beats = song['score']['patterns']['A']['beats']
        beats[1:4] = [beat('thirteen', [14, 13], [note('n13', 64, 1, 0)], 8, [13, 8])]
        beats[0]['notes'][0]['volume'] = 37
        view = tab.authoring_view(song, raw)
        shown = tab.pattern_authoring_view(song, raw, 0, 'oa', view=view)
        cell = parse_cell(shown['display_rows'][0][1])
        cell.note, cell.instrument, cell.volcmd = 62, 0, 19
        groups = [(0, [dict(row=0, ch=1, cell=format_cell(cell))])]
        before = copy.deepcopy((song, raw, groups, view))
        score, residual = tab.translate_native_pattern_edits(song, raw, groups, view=view)
        changed = score['patterns']['A']['beats'][0]['notes'][0]
        self.assertEqual((changed['pitch'], changed['instrument'], changed['volume']), (62, 0, 19))
        self.assertEqual(score['patterns']['A']['beats'][1], beats[1])
        self.assertEqual(residual, [])
        self.assertEqual((song, raw, groups, view), before)

    def test_native_pattern_edits_strip_untouched_bindings_from_residual_effect_changes(self):
        song, raw = fixture()
        shown = tab.pattern_authoring_view(song, raw, 0, 'oa')
        cell = parse_cell(shown['display_rows'][0][1])
        cell.effect, cell.param = 8, 33
        score, residual = tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=0, ch=1, cell=format_cell(cell))])])
        self.assertIsNone(score)
        self.assertEqual(len(residual), 1)
        stored = parse_cell(residual[0][1][0]['cell'])
        self.assertEqual(stored, Cell(effect=8, param=33))
        # A truly raw insertion remains raw and creates no score identity.
        score, residual = tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=30, ch=6, cell='C-3 01 ... ...')])])
        self.assertIsNone(score)
        self.assertEqual(parse_cell(residual[0][1][0]['cell']), Cell(note=36, instrument=1))

    def test_native_pattern_edits_delete_owned_attack_and_preserve_tie_protection(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][0]['volume'] = 37
        score, residual = tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=0, ch=1, cell='... .. ... X40')])])
        self.assertEqual(residual, [])
        self.assertEqual([n['id'] for n in score['patterns']['A']['beats'][0]['notes']], ['e', 'g'])
        before = copy.deepcopy((song, raw))
        with self.assertRaisesRegex(ValueError, 'tie'):
            tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=42, ch=0, cell='... .. ... ...')])])
        self.assertEqual((song, raw), before)

    def test_native_pattern_edits_boundary_release_identity_and_occurrence_context(self):
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [song['score']['patterns']['A']['beats'][-2]]
        song['score']['patterns']['B']['beats'] = []
        score, residual = tab.translate_native_pattern_edits(song, raw, [(1, [dict(row=0, ch=0, cell='=== .. ... V40')])])
        self.assertIsNone(score)
        self.assertEqual(parse_cell(residual[0][1][0]['cell']), Cell(effect=22, param=64))
        with self.assertRaisesRegex(ValueError, 'generated release'):
            tab.translate_native_pattern_edits(song, raw, [(1, [dict(row=0, ch=0, cell='... .. ... ...')])])
        song['orders'].append('B')
        song['score']['order_ids'].append('ob2')
        groups = [(1, [dict(row=0, ch=0, cell='... .. ... V40')])]
        with self.assertRaisesRegex(ValueError, 'explicit occurrence'):
            tab.translate_native_pattern_edits(song, raw, groups)
        with self.assertRaisesRegex(ValueError, 'generated release'):
            tab.translate_native_pattern_edits(song, raw, groups, occurrences={1: 'ob'})
        score, residual = tab.translate_native_pattern_edits(song, raw, groups, occurrences={1: 'ob2'})
        self.assertIsNone(score)
        self.assertEqual(parse_cell(residual[0][1][0]['cell']), Cell(effect=22, param=64))
        with self.assertRaisesRegex(ValueError, 'does not match'):
            tab.translate_native_pattern_edits(song, raw, groups, occurrences={1: 'oa'})

    def test_native_pattern_edits_repeated_pattern_changes_shared_source_only_with_context(self):
        song, raw = fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        cell = parse_cell(tab.pattern_authoring_view(song, raw, 0, 'oa2')['display_rows'][0][1])
        cell.note = 62
        groups = [(0, [dict(row=0, ch=1, cell=format_cell(cell))])]
        with self.assertRaisesRegex(ValueError, 'explicit occurrence'):
            tab.translate_native_pattern_edits(song, raw, groups)
        score, residual = tab.translate_native_pattern_edits(song, raw, groups, occurrences={0: 'oa2'})
        self.assertEqual(residual, [])
        candidate = dict(song, score=score)
        self.assertEqual([p['pitch'] for p in tab.authoring_view(candidate, raw)['positions']
                          if p['kind'] == 'note' and p['note'] == 'c'], [62, 62])
        with self.assertRaisesRegex(ValueError, 'tie'):
            tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=42, ch=0, cell='... .. ... ...')])],
                                               occurrences={0: 'oa2'})

    def test_native_pattern_edits_refuse_sustain_conflicts_and_ambiguous_moves_atomically(self):
        song, raw = fixture()
        cell = parse_cell(tab.pattern_authoring_view(song, raw, 0, 'oa')['display_rows'][0][1])
        cell.note = 62
        for conflicting in ('C-5 01 ... ...', '... 01 ... ...'):
            groups = [(0, [dict(row=0, ch=1, cell=format_cell(cell)), dict(row=1, ch=1, cell=conflicting)])]
            before = copy.deepcopy((song, raw, groups))
            with self.subTest(conflicting=conflicting), self.assertRaisesRegex(ValueError, 'conflicts with score sustain'):
                tab.translate_native_pattern_edits(song, raw, groups)
            self.assertEqual((song, raw, groups), before)
        with self.assertRaisesRegex(ValueError, 'ambiguous score-note deletion'):
            tab.translate_native_pattern_edits(song, raw, [(0, [
                dict(row=0, ch=1, cell='... .. ... X40'), dict(row=30, ch=1, cell='C-5 01 ... ...')])])
        with self.assertRaisesRegex(ValueError, 'generated release'):
            tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=12, ch=1, cell='... .. ... ...')])])
        with self.assertRaisesRegex(ValueError, 'duplicate cell'):
            tab.translate_native_pattern_edits(song, raw, [(0, [dict(row=30, ch=1, cell='... .. ... ...')])] * 2)

    def test_native_gestures_move_and_resize_exact_rows_using_backing_module(self):
        song, raw = fixture()
        song['score']['ties'] = []
        source = beat('thirteen', [1, 13], [note('n13', 64, 1, 0)], 8, [13, 8])
        song['score']['patterns']['A']['beats'] = [source]
        backing = Module(patterns=raw)
        before = copy.deepcopy((song, raw))
        moved = tab.move_beat(song, backing, 0, 'thirteen', [25, 13])  # Original row 12/13 plus one.
        moved_beat = moved['score']['patterns']['A']['beats'][0]
        self.assertEqual(moved_beat, dict(source, at=[25, 156]))
        moved_note = tab.move_note(song, backing, 0, 'n13', [25, 13], pitch=65)
        changed = moved_note['score']['patterns']['A']['beats'][0]
        self.assertEqual((changed['id'], changed['at'], changed['notes'][0]['id']), ('thirteen', [25, 156], 'n13'))
        self.assertEqual((changed['notes'][0]['pitch'], changed['notes'][0]['fret']), (65, 1))
        resized = tab.resize_beat(song, backing, 0, 'thirteen', [36, 13])
        resized_beat = resized['score']['patterns']['A']['beats'][0]
        self.assertEqual(resized_beat['at'], [1, 13])
        self.assertEqual(tab.duration_quarters(resized_beat['written']), Fraction(2, 13))
        self.assertEqual(resized_beat['notes'], source['notes'])
        for candidate in (moved, moved_note, resized):
            self.assertFalse(tab.authoring_view(candidate, raw)['conflicts'])
        self.assertEqual((song, raw), before)

    def test_native_gestures_paste_fractional_clipboard_without_projected_cells(self):
        from types import SimpleNamespace
        song, raw = fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('thirteen', [1, 13], [note('n13', 64, 1, 0)], 8, [13, 8])]
        song['score']['patterns']['B']['beats'] = []
        clipboard = tab.capture_score_clipboard(song, 'A', ['thirteen'])
        before = copy.deepcopy((song, raw, clipboard))
        for row, at in (([25, 13], [25, 156]), (12, [1, 1])):
            candidate = tab.paste_score_clipboard(song, SimpleNamespace(patterns=raw), 1, row, clipboard, 'ob')
            pasted = candidate['score']['patterns']['B']['beats'][0]
            self.assertEqual(pasted['at'], at)
            self.assertEqual(pasted['written'], clipboard['beats'][0]['written'])
            self.assertEqual((pasted['id'], pasted['notes'][0]['id']), ('copy_thirteen', 'copy_n13'))
            self.assertFalse(tab.authoring_view(candidate, raw)['conflicts'])
        self.assertEqual((song, raw, clipboard), before)

    def test_native_gestures_fractional_bounds_and_existing_refusals(self):
        song, raw = fixture()
        backing = Module(patterns=raw)
        with self.assertRaisesRegex(ValueError, 'one chord note'):
            tab.move_note(song, backing, 0, 'c', [25, 13])
        with self.assertRaisesRegex(ValueError, 'tied note'):
            tab.move_beat(song, backing, 0, 'tail', [25, 13])
        with self.assertRaisesRegex(ValueError, 'tied beat'):
            tab.resize_beat(song, backing, 0, 'tail', [47, 1])
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('tiny', [0, 1], [note('tiny_n', 64, 1, 0)], 64, [13, 8])]
        clipboard = tab.capture_score_clipboard(song, 'A', ['tiny'])
        before = copy.deepcopy((song, raw))
        moved = tab.move_note(song, backing, 0, 'tiny_n', [95, 2])
        resized = tab.resize_beat(moved, backing, 0, 'tiny', [48, 1])
        position = next(p for p in tab.authoring_view(resized, raw)['positions'] if p['kind'] == 'note' and p['note'] == 'tiny_n')
        self.assertEqual((position['row'], position['end_row']), ([95, 2], [48, 1]))
        for value in (True, 1.5, [-1, 2], [1, 0], [1.5, 2], [48, 1], [97, 2]):
            for operation in (lambda: tab.move_beat(song, backing, 0, 'tiny', value),
                              lambda: tab.move_note(song, backing, 0, 'tiny_n', value),
                              lambda: tab.paste_score_clipboard(song, backing, 0, value, clipboard)):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    operation()
        for value in ([0, 1], [97, 2], [1, 0], 1.5):
            with self.subTest(end=value), self.assertRaises(ValueError):
                tab.resize_beat(song, backing, 0, 'tiny', value)
        with self.assertRaisesRegex(ValueError, 'without rounding'):
            tab.resize_beat(song, backing, 0, 'tiny', [1, 17])
        self.assertEqual((song, raw), before)

    def test_native_gestures_fractional_paste_preserves_internal_ties(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'] = [
            beat('one', [0, 1], [note('n1', 64, 1, 0)], 8, [13, 8]),
            beat('two', [4, 13], [note('n2', 64, 1, 0)], 8, [13, 8])]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = [{'from': {'occurrence': 'oa', 'note': 'n1'},
                                  'to': {'occurrence': 'oa', 'note': 'n2'}}]
        clipboard = tab.capture_score_clipboard(song, 'A', ['one', 'two'], 'oa')
        candidate = tab.paste_score_clipboard(song, Module(patterns=raw), 1, [25, 13], clipboard, 'ob')
        notes = [p for p in tab.authoring_view(candidate, raw)['positions']
                 if p['kind'] == 'note' and p['occurrence'] == 'ob']
        self.assertEqual([p['row'] for p in notes], [[25, 13], [73, 13]])
        self.assertEqual([p['attack_id'] for p in notes], ['ob/copy_n1', 'ob/copy_n1'])
        self.assertEqual([p['tied_in'] for p in notes], [False, True])

    def test_authoring_view_exact_tuplet_rest_and_no_generated_cells(self):
        song, raw = fixture()
        song['score']['ties'] = []
        tiny = beat('thirteen', [1, 13], [note('n13', 60, 2, 1)], 64, [13, 8])
        tiny['written']['dots'] = 2
        song['score']['patterns']['A']['beats'] = [tiny, beat('silence', [2, 1], [], 8, [13, 8])]
        before = copy.deepcopy((song, raw))
        view = tab.authoring_view(song, raw)
        position = next(p for p in view['positions'] if p['kind'] == 'note' and p['note'] == 'n13')
        self.assertEqual((position['at'], position['duration'], position['end']), ([1, 13], [7, 104], [15, 104]))
        self.assertEqual((position['row'], position['end_row']), ([12, 13], [45, 26]))
        self.assertEqual((position['id'], position['attack_id']), ('oa/n13', 'oa/n13'))
        rest = next(p for p in view['positions'] if p['kind'] == 'beat' and p['rest'])
        self.assertEqual((rest['id'], rest['duration']), ('oa/silence', [4, 13]))
        self.assertFalse(any(o['beat'] == 'silence' for o in view['ownership']))
        self.assertNotIn('patterns', view)
        self.assertNotIn('events', view)
        self.assertEqual(json.loads(json.dumps(view)), view)
        view['positions'][0]['written']['dots'] = 0
        self.assertEqual((song, raw), before)
        with self.assertRaisesRegex(ValueError, 'not representable'):
            tab.project_score(song, raw)
        self.assertTrue(tab.playback_plan(song, raw)['events'])  # X40 is now qualified; exact timing stays native.

    def test_authoring_view_occurrence_ties_and_final_release_match_plan(self):
        song, raw = plan_fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        view, plan = tab.authoring_view(song, raw), tab.playback_plan(song, raw)
        positions = {p['id']: p for p in view['positions'] if p['kind'] == 'note'}
        for planned in plan['positions']:
            for key in ('occurrence', 'pattern', 'beat', 'note', 'ch', 'at', 'end', 'row', 'end_row',
                        'local_at', 'attack_id', 'tied_in', 'tied_out', 'source_instrument', 'volume'):
                self.assertEqual(positions[planned['id']][key], planned[key], (planned['id'], key))
        owners = {o['id']: o for o in view['ownership']}
        self.assertFalse(owners['oa/tailn']['release'])
        self.assertFalse(owners['ob/headn']['attack'])
        self.assertEqual(owners['ob/headn']['attack_id'], 'oa/tailn')
        self.assertTrue(owners['oa2/tailn']['release'])
        self.assertEqual(owners['oa2/tailn']['end'], view['duration'])
        self.assertEqual(view['duration'], [12, 1])
        with self.assertRaisesRegex(ValueError, 'occurrence-dependent tie'):
            tab.project_score(song, raw)
        # A final release alone is also authorable without an extra tracker row.
        song['orders'], song['score']['order_ids'] = ['A'], ['oa']
        song['score']['ties'] = []
        self.assertEqual(tab.authoring_view(song, raw)['duration'], [4, 1])
        # The standalone IT ends there, so the release needs no note-off row (the module's end releases it).
        final = tab.project_score(song, raw)
        self.assertTrue(final.patterns)   # projects instead of refusing

    def test_authoring_view_rejects_invalid_timeline_semantics(self):
        for case, message in [('voice', 'overlapping beats'), ('channel', 'independent channels'),
                              ('bounds', 'outside pattern'), ('tie_gap', 'adjacent'),
                              ('tie_identity', 'unknown note'), ('tie_pitch', 'tie continuity'),
                              ('measure', 'does not match its meter')]:
            song, raw = plan_fixture()
            beats = song['score']['patterns']['A']['beats']
            if case == 'voice':
                beats.append(beat('overlapping_rest', [0, 1], []))
            elif case == 'channel':
                beats[0]['notes'][2]['channel'] = 0
            elif case == 'bounds':
                beats[-2]['at'] = [4, 1]
            elif case == 'tie_gap':
                song['score']['patterns']['B']['beats'][0]['at'] = [1, 1]
            elif case == 'tie_identity':
                song['score']['ties'][0]['to']['note'] = 'missing'
            elif case == 'tie_pitch':
                song['score']['patterns']['B']['beats'][0]['notes'][0].update(pitch=65, fret=1)
            else:
                song['score']['measures'] = [{'id': 'm', 'from': {'occurrence': 'oa', 'at': [0, 1]},
                    'to': {'occurrence': 'oa', 'at': [4, 1]}, 'meter': [5, 4]}]
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, message):
                tab.authoring_view(song, raw)

    def test_authoring_conflicts_are_occurrence_addressed_but_planner_still_refuses(self):
        song, raw = plan_fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa2')
        raw[0].rows[1][1] = Cell(note=61, instrument=1)
        before = copy.deepcopy(raw)
        view = tab.authoring_view(song, raw)
        self.assertEqual([(c['id'], c['at'], c['row'], c['fields']) for c in view['conflicts']], [
            ('oa/c', [1, 12], [1, 1], ['note', 'instrument']),
            ('oa2/c', [97, 12], [1, 1], ['note', 'instrument'])])
        self.assertEqual(raw, before)
        self.assertTrue(view['diagnostics'])
        with self.assertRaisesRegex(ValueError, 'conflicts with score sustain'):
            tab.playback_plan(song, raw)

    def test_authoring_checks_unused_pattern_bounds_and_channel_overlap(self):
        for problem in ('bounds', 'channel'):
            song, raw = plan_fixture()
            song['orders'], song['score']['order_ids'], song['score']['ties'] = ['A'], ['oa'], []
            if problem == 'bounds':
                song['score']['patterns']['B']['beats'][0]['at'] = [4, 1]
            else:
                song['score']['patterns']['B']['beats'][0]['notes'].append(
                    dict(note('other_n', 60, 2, 1), channel=0))
            with self.subTest(problem=problem), self.assertRaises(ValueError):
                tab.authoring_view(song, raw)

    def test_authoring_is_not_subject_to_sample_frame_quantization(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('tiny', [0, 1], [note('tiny_n', 60, 2, 1)], 64, [1000000, 1])]
        song['score']['patterns']['B']['beats'] = []
        view = tab.authoring_view(song, raw)
        self.assertEqual(view['positions'][0]['duration'], [1, 16000000])
        with self.assertRaisesRegex(ValueError, 'zero sample frames'):
            tab.playback_plan(song, raw, 8000)

    def test_authoring_view_does_not_interpret_controls_or_invent_instrument_memory(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('inherit', [0, 1],
            [dict(note('inherited', 64, 1, 0), instrument=0)])]
        song['score']['patterns']['B']['beats'] = []
        inherited = next(p for p in tab.authoring_view(song, raw)['positions'] if p['kind'] == 'note')
        self.assertEqual(inherited['source_instrument'], 0)
        self.assertNotIn('instrument', inherited)
        self.assertIsNone(inherited['volume'])
        with self.assertRaisesRegex(ValueError, 'inheritance 0 has no preceding'):
            tab.playback_plan(song, raw)
        for cell in (Cell(effect=20, param=90), Cell(effect=2, param=0), Cell(volcmd=32)):
            raw[0].rows[30][6] = cell
            view = tab.authoring_view(song, raw)
            self.assertEqual(any('not a playback timing map' in d for d in view['diagnostics']), cell.effect != 20)
            with self.assertRaises(ValueError):
                tab.playback_plan(song, raw)

    def test_note_set_preserves_explicit_spelling_for_pitch_and_computed_fret_changes(self):
        song, _ = fixture()
        for patch in ({'pitch': 61, 'spelling': {'step': 'D', 'alter': -1}},
                      {'fret': 2, 'spelling': {'step': 'D', 'alter': -1}},
                      {'pitch': 61, 'spelling': None}):
            with self.subTest(patch=patch):
                candidate = tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
                    'note': dict(id='c', **patch)})
                result = candidate['score']['patterns']['A']['beats'][0]['notes'][0]
                self.assertEqual(result['pitch'], 61)
                self.assertIn('spelling', result)
                self.assertEqual(result['spelling'], patch['spelling'])

    def test_invalid_explicit_spelling_is_rejected_instead_of_discarded(self):
        song, _ = fixture()
        original = copy.deepcopy(song)
        for patch in ({'pitch': 61, 'spelling': {'step': 'D', 'alter': 0}},
                      {'fret': 2, 'spelling': {'step': 'D', 'alter': 0}}):
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, 'spelling does not match pitch'):
                tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'A', 'beat': 'chord',
                    'note': dict(id='c', **patch)})
            self.assertEqual(song, original)

    def test_same_pitch_and_refingering_keep_spelling_but_actual_pitch_change_clears_it(self):
        song, raw = fixture()
        named = note('spelled_n', 61, 2, 2)
        named['spelling'] = {'step': 'D', 'alter': -1}
        song = tab.apply_score_edit(song, {'op': 'beat_set', 'pattern': 'B',
            'beat': beat('spelled_b', [1, 1], [named])})
        for patch in ({'pitch': 61}, {'string': 3, 'fret': 6}, {'pitch': 61, 'string': 3, 'fret': 6}):
            candidate = tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'B', 'beat': 'spelled_b',
                'note': dict(id='spelled_n', **patch)})
            result = candidate['score']['patterns']['B']['beats'][-1]['notes'][0]
            self.assertEqual(result['spelling'], named['spelling'])
        for patch in ({'pitch': 62}, {'fret': 3}):
            candidate = tab.apply_score_edit(song, {'op': 'note_set', 'pattern': 'B', 'beat': 'spelled_b',
                'note': dict(id='spelled_n', **patch)})
            result = candidate['score']['patterns']['B']['beats'][-1]['notes'][0]
            self.assertEqual(result['pitch'], 62)
            self.assertNotIn('spelling', result)
        projection = tab.project_score(song, raw)
        for pitch in (None, 61):
            moved = tab.move_note(song, projection, 1, 'spelled_n', 18, pitch=pitch)
            self.assertEqual(moved['score']['patterns']['B']['beats'][-1]['notes'][0]['spelling'], named['spelling'])
        shifted = tab.move_note(song, projection, 1, 'spelled_n', 18, pitch=62)
        self.assertNotIn('spelling', shifted['score']['patterns']['B']['beats'][-1]['notes'][0])
        moved_beat = tab.move_beat(song, projection, 1, 'spelled_b', 18)
        self.assertEqual(moved_beat['score']['patterns']['B']['beats'][-1]['notes'][0]['spelling'], named['spelling'])


class TestSubrowDurationProjection(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [
            beat('tail-rest', [15, 4], [], 16)]
        song['score']['patterns']['B']['beats'] = [
            beat('head', [0, 1], [note('head-note', 64, 1, 0)], 16),
            beat('following', [1, 1], [note('following-note', 67, 1, 3)])]
        return song, raw

    def test_cross_range_32nd_keeps_grid_and_exact_delayed_keyoff(self):
        song, raw = self.fixture()
        raw[0].rows[2][6].effect, raw[0].rows[2][6].param = 24, 64
        before = copy.deepcopy((song, raw))
        changed, _ = tab.score_command(song, raw, dict(action='set_duration', track='guitar', voice=0,
            selection=[dict(occurrence='oa', beats=['tail-rest']), dict(occurrence='ob', beats=['head'])],
            written=dict(value=32, dots=0, tuplet=[1, 1])))
        projection = tab.project_score(changed, raw)
        self.assertEqual(changed['module']['speed'], 2)
        self.assertEqual(changed['patterns'], song['patterns'])
        self.assertEqual([len(p.rows) for p in projection.patterns], [48, 48])
        self.assertEqual(projection.patterns[0].rows[2][6], raw[0].rows[2][6])
        release = projection.patterns[1].rows[1][0]
        self.assertEqual((release.note, release.effect, release.param), (NOTE_OFF, 19, 0xD1))
        events = [e for e in tab.playback_plan(changed, raw)['events'] if e['id'] == 'ob/head-note']
        self.assertEqual([e['at'] for e in events], [[4, 1], [33, 8]])
        json.dumps(tab.score_view(changed, projection))
        self.assertEqual((song, raw), before)

    def test_delayed_attack_and_exact_tie_use_existing_tick_projection(self):
        song, raw = self.fixture()
        song['score']['patterns']['B']['beats'] = [
            beat('head', [0, 1], [note('head-note', 64, 1, 0)], 32),
            beat('next', [1, 8], [note('next-note', 64, 1, 0)], 32)]
        projected = tab.project_score(song, raw)
        delayed = projected.patterns[1].rows[1][0]
        self.assertEqual((delayed.note, delayed.effect, delayed.param), (64, 19, 0xD1))
        self.assertEqual(projected.patterns[1].rows[3][0].note, NOTE_OFF)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='ob', note='head-note'),
                                       'to': dict(occurrence='ob', note='next-note')})]
        tied = tab.project_score(song, raw)
        self.assertIsNone(tied.patterns[1].rows[1][0].note)
        self.assertEqual(tied.patterns[1].rows[3][0].note, NOTE_OFF)

    def test_non_tick_notes_and_raw_collisions_refuse_without_mutation(self):
        for failure in ('non-tick', 'effect', 'instrument'):
            with self.subTest(failure=failure):
                song, raw = self.fixture()
                song['score']['patterns']['B']['beats'][0]['written']['value'] = 64 if failure == 'non-tick' else 32
                if failure == 'effect':
                    # Row-dependent volume slides cannot use exact export subdivision.
                    raw[1].rows[1][0].effect, raw[1].rows[1][0].param = 4, 1
                if failure == 'instrument':
                    raw[1].rows[1][0].instrument = 1
                before = copy.deepcopy((song, raw))
                with self.assertRaisesRegex(ValueError, 'not representable|conflicting effect|conflicts with score sustain'):
                    tab.project_score(song, raw)
                self.assertEqual((song, raw), before)

    def test_pan_collision_preserves_raw_effect_with_exact_export_subdivision(self):
        song, raw = self.fixture()
        song['score']['patterns']['B']['beats'][0]['written']['value'] = 32
        raw[1].rows[1][0].effect, raw[1].rows[1][0].param = 24, 64
        before = copy.deepcopy((song, raw))
        projection = tab.project_score(song, raw)
        self.assertEqual(len(projection.patterns[1].rows), 96)
        self.assertEqual((projection.patterns[1].rows[2][0].effect, projection.patterns[1].rows[2][0].param), (24, 64))
        self.assertEqual(projection.patterns[1].rows[3][0].note, NOTE_OFF)
        self.assertEqual((song, raw), before)

    def test_non_tick_rest_needs_no_tracker_cells(self):
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'][0].update(at=[31, 8], written=dict(value=64))
        projection = tab.project_score(song, raw)
        self.assertEqual(projection.patterns[0], raw[0])
        rest = next(p for p in projection.positions if p['beat'] == 'tail-rest')
        self.assertEqual((rest['at'], rest['duration']), ([31, 8], [1, 16]))


class TestNativeRawAdoption(unittest.TestCase):
    def fixture(self):
        from types import SimpleNamespace
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('fractional', [1, 13], [note('n', 64, 1, 0)], 64, [13, 8])]
        song['score']['patterns']['B']['beats'] = []
        raw[0].rows[0][6] = Cell(note=40, instrument=1, effect=22, param=64)
        raw[0].rows[4][6] = Cell(note=NOTE_OFF)
        native = {'view': tab.authoring_view(song, raw), 'plan': tab.playback_plan(song, raw, 48000)}
        return song, SimpleNamespace(patterns=raw, native_score=native)

    def test_raw_preview_stops_at_fractional_score_boundary_without_projection(self):
        song, module = self.fixture()
        raw = module.patterns
        raw[0].rows[0][0] = Cell(note=60, instrument=1)
        raw[0].rows[12][0] = Cell(note=NOTE_OFF)
        before = copy.deepcopy((song, raw))
        from unittest.mock import patch
        with patch.object(tab, 'project_score', side_effect=AssertionError('must not project')):
            preview = tab.native_raw_note_view(song, raw)
        first = next(p for p in preview if p['ch'] == 0)
        self.assertEqual((first['row'], first['end_row'], first['duration']), (0, [12, 13], [1, 13]))
        self.assertEqual(first['boundary'], 'score_attack')
        self.assertFalse(first['adoptable'])
        self.assertEqual(tab.duration_quarters(first['written']), Fraction(1, 13))
        self.assertEqual(first['occurrence'], 'oa')
        self.assertEqual((song, raw), before)

    def test_native_adoption_keeps_explicit_instrument_inheritance(self):
        song, module = self.fixture()
        raw = module.patterns
        raw[0].rows[0][6] = Cell(instrument=1)
        raw[0].rows[1][6] = Cell(note=40)
        module.native_score = {'view': tab.authoring_view(song, raw), 'plan': tab.playback_plan(song, raw, 48000)}
        candidate, groups = tab.promote_pattern(song, module, 0, 'bass', [{'row': 1, 'ch': 6}], occurrence='oa')
        self.assertEqual(candidate['score']['patterns']['A']['beats'][-1]['notes'][0]['instrument'], 0)
        self.assertNotIn(0, [c['row'] for _, cells in groups for c in cells])
        self.assertEqual(raw[0].rows[0][6].instrument, 1)

    def test_native_adoption_preserves_raw_controls_and_existing_score_events(self):
        song, module = self.fixture()
        before = copy.deepcopy((song, module.patterns))
        from unittest.mock import patch
        with patch.object(tab, 'project_score', side_effect=AssertionError('must not project')):
            candidate, groups = tab.promote_pattern(song, module, 0, 'bass', [{'row': 0, 'ch': 6}], occurrence='oa')
        self.assertEqual((song, module.patterns), before)
        adopted = candidate['score']['patterns']['A']['beats'][-1]
        self.assertEqual(adopted['at'], [0, 1])
        self.assertEqual(tab.duration_quarters(adopted['written']), Fraction(1, 3))
        self.assertEqual(adopted['notes'][0]['instrument'], 1)
        raw = copy.deepcopy(module.patterns)
        for pi, cells in groups:
            for cell in cells:
                raw[pi].rows[cell['row']][cell['ch']] = parse_cell(cell['cell'])
        self.assertIsNone(raw[0].rows[0][6].note)
        self.assertEqual(raw[0].rows[0][6].instrument, 0)
        self.assertEqual((raw[0].rows[0][6].effect, raw[0].rows[0][6].param), (22, 64))
        self.assertIsNone(raw[0].rows[4][6].note)
        plan = tab.playback_plan(candidate, raw, 48000)
        self.assertTrue(all(e in plan['events'] for e in module.native_score['plan']['events']))

    def test_native_reused_occurrences_are_explicit_and_previewed_separately(self):
        song, module = self.fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('oa_again')
        module.native_score = {'view': tab.authoring_view(song, module.patterns),
                               'plan': tab.playback_plan(song, module.patterns, 48000)}
        records = tab.native_raw_note_view(song, module.patterns, view=module.native_score['view'])
        self.assertEqual([p['occurrence'] for p in records], ['oa', 'oa_again'])
        self.assertEqual(len(tab.native_raw_note_view(song, module.patterns, occurrence='oa_again')), 1)
        with self.assertRaisesRegex(ValueError, 'explicit played occurrence'):
            tab.promote_pattern(song, module, 0, 'bass')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            tab.promote_pattern(song, module, 0, 'bass', occurrence='ob')
        result, _ = tab.promote_pattern(song, module, 0, 'bass', occurrence='oa_again')
        self.assertEqual(len(result['score']['patterns']['A']['beats']), 2)

    def test_native_adoption_refuses_unknown_cut_fade_and_attack_endings_atomically(self):
        from vulturetracker.model import NOTE_CUT, NOTE_FADE
        for ending in (None, NOTE_CUT, NOTE_FADE, 42):
            song, module = self.fixture()
            module.patterns[0].rows[4][6] = Cell(note=ending)
            module.native_score = {'view': tab.authoring_view(song, module.patterns),
                                   'plan': tab.playback_plan(song, module.patterns, 48000)}
            before = copy.deepcopy((song, module.patterns))
            with self.subTest(ending=ending), self.assertRaisesRegex(ValueError, 'explicit raw note-off'):
                tab.promote_pattern(song, module, 0, 'bass', [{'row': 0, 'ch': 6}], occurrence='oa')
            self.assertEqual((song, module.patterns), before)


def percussion_ornaments_song(*args, **kwargs):
    from tests.test_tablature_percussion_chords import percussion_ornaments_song as _fn
    return _fn(*args, **kwargs)


_MOVED_TEST_CASES = {
    'TestBeatStrokes': 'tests.test_tablature_techniques',
    'TestChordDiagrams': 'tests.test_tablature_techniques',
    'TestChordGeneration': 'tests.test_tablature_percussion_chords',
    'TestChordNoteEntry': 'tests.test_tablature_techniques',
    'TestChordTools': 'tests.test_tablature_percussion_chords',
    'TestCleanBeatCommand': 'tests.test_tablature_commands',
    'TestCompleteSongStructure': 'tests.test_tablature_structure',
    'TestCrossMeasureClipboard': 'tests.test_tablature_structure',
    'TestCrossRangeCommands': 'tests.test_tablature_structure',
    'TestEverydayRhythmCommand': 'tests.test_tablature_commands',
    'TestFadeInMetadata': 'tests.test_tablature_techniques',
    'TestInsertRestCommand': 'tests.test_tablature_commands',
    'TestLyrics': 'tests.test_tablature_percussion_chords',
    'TestMatrixEntry': 'tests.test_tablature_structure',
    'TestNativeContexts': 'tests.test_tablature_structure',
    'TestNativeDynamics': 'tests.test_tablature_techniques',
    'TestNativeGrace': 'tests.test_tablature_techniques',
    'TestNativeHarmonics': 'tests.test_tablature_techniques',
    'TestNativeLetRing': 'tests.test_tablature_techniques',
    'TestNativeRepeats': 'tests.test_tablature_structure',
    'TestNativeRepetition': 'tests.test_tablature_techniques',
    'TestNativeSwing': 'tests.test_tablature_techniques',
    'TestNativeTempoMap': 'tests.test_tablature_structure',
    'TestPercussion': 'tests.test_tablature_percussion_chords',
    'TestPercussionOrnaments': 'tests.test_tablature_percussion_chords',
    'TestPlaceFitCommand': 'tests.test_tablature_commands',
    'TestPlacePartialFitCommand': 'tests.test_tablature_commands',
    'TestPlacePeerFitCommand': 'tests.test_tablature_commands',
    'TestPlaceScoreCommand': 'tests.test_tablature_commands',
    'TestPortableScoreClipboard': 'tests.test_tablature_structure',
    'TestRemoveUnusedVoiceCommand': 'tests.test_tablature_commands',
    'TestRepeatFragments': 'tests.test_tablature_structure',
    'TestRepeatedBoundaryRelease': 'tests.test_tablature_structure',
    'TestReplacementClipboard': 'tests.test_tablature_structure',
    'TestRetuneCommand': 'tests.test_tablature_commands',
    'TestSectionClipboard': 'tests.test_tablature_structure',
    'TestSectionStructure': 'tests.test_tablature_structure',
    'TestSetDurationRangeCommand': 'tests.test_tablature_commands',
    'TestStemGroups': 'tests.test_tablature_structure',
    'TestTempoAuthoring': 'tests.test_tablature_structure',
    'TestTiedDurationCommand': 'tests.test_tablature_commands',
    'TestTransposeCommand': 'tests.test_tablature_commands',
    'TestWholeBeatPaste': 'tests.test_tablature_structure',
    'TestWrittenVoiceContexts': 'tests.test_tablature_techniques',
}


def __getattr__(name):
    mod_name = _MOVED_TEST_CASES.get(name)
    if mod_name is not None:
        import importlib
        return getattr(importlib.import_module(mod_name), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


if __name__ == '__main__':
    unittest.main()
