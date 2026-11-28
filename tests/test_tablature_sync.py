"""The native score, tracker edits and existing persistent history share one song."""
import copy
import math
import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from vulturetracker import agent, api, gui
from vulturetracker.model import NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell
from vulturetracker.song import SongError
from vulturetracker.wavload import write_wav
from tests.test_gui import RATE, sine


def score_song():
    def beat(identity, at, value, notes, tuplet=(1, 1)):
        return dict(id=identity, track='guitar', voice=0, at=at,
                    written=dict(value=value, dots=0, tuplet=list(tuplet)), notes=notes)

    def note(identity, string, fret):
        return dict(id=identity, string=string, fret=fret, pitch=[64, 59, 55, 50, 45, 40][string - 1] + fret)

    return {
        'module': {'title': 'Native TAB integration', 'tempo': 120, 'speed': 2,
                   'channels': [{'name': f'String {i + 1}'} for i in range(6)]},
        'samples': {1: {'file': 'tone.wav', 'name': 'Tone'}},
        'patterns': {'a': {'rows': 48, 'data': '00: ... .. ... X40\n'},
                     'b': {'rows': 48, 'data': ''}},
        'orders': ['a', 'b'],
        'score': {'version': 1, 'tracks': {'guitar': {'tuning': [64, 59, 55, 50, 45, 40],
                  'capo': 0, 'instrument': 1, 'channels': list(range(6))}},
                  'order_ids': ['first', 'second'],
                  'patterns': {
                      'a': {'row_step': [1, 12], 'beats': [
                          beat('chord', [0, 1], 4, [note('e', 1, 0), note('c', 2, 1)]),
                          *[beat(f'triplet{i}', [3 + i, 3], 8, [note(f't{i}', 2, i + 1)], (3, 2))
                            for i in range(3)],
                          beat('tail', [7, 2], 8, [note('tie_a', 1, 0)])]},
                      'b': {'row_step': [1, 12], 'beats': [beat('head', [0, 1], 8, [note('tie_b', 1, 0)])]}},
                  'measures': [],
                  'ties': [{'from': {'occurrence': 'first', 'note': 'tie_a'},
                            'to': {'occurrence': 'second', 'note': 'tie_b'}}]}}


def let_ring_song():
    """One ringing string held through a second string, then an explicit rest."""
    from tests.test_tablature import beat, note
    song = score_song()
    song['module']['tempo'] = 137
    song['patterns']['a']['data'] = ''.join(
        f"{row:02d}: ... .. ... {'T53' if row == 12 else '...'}\n" for row in range(48))
    song['samples'][1]['loop'] = {'start': 0, 'end': 1024}
    song['instruments'] = {1: {'sample': 1}}
    song['score']['ties'] = []
    song['score']['patterns']['a']['beats'] = [
        beat('ring', [0, 1], [dict(note('ring', 64, 1, 0), let_ring=True)]),
        beat('next', [1, 1], [note('next', 59, 2, 0)]),
        beat('rest', [2, 1], [])]
    song['score']['patterns']['b']['beats'] = []
    return song


def swing_song(mode='eighth'):
    """A written straight pair around a tempo change, with measure-local swing."""
    song = let_ring_song()
    first, second, _ = song['score']['patterns']['a']['beats']
    value = 8 if mode in ('eighth', 'none') else 16
    first['notes'][0].pop('let_ring')
    first['written']['value'] = second['written']['value'] = value
    second['at'] = [1, value // 4]
    song['score']['measures'] = [dict(id='bar', meter=[4, 4], swing=mode,
        **{'from': dict(occurrence='first', at=[0, 1]), 'to': dict(occurrence='first', at=[4, 1])})]
    song['patterns']['a']['data'] = song['patterns']['a']['data'].replace(
        '12: ... .. ... T53', '12: ... .. ... ...').replace('06: ... .. ... ...', '06: ... .. ... T53')
    return song


def repeat_song():
    """Three authored bars, A/B repeated then C, restoring A's entry tempo."""
    from tests.test_tablature import beat, note
    song = let_ring_song()
    song['patterns']['c'] = {'rows': 48, 'data': ''}
    song['orders'] = ['a', 'b', 'c']
    song['score']['order_ids'] = ['first', 'second', 'third']
    song['score']['patterns'] = {name: {'row_step': [1, 12], 'beats': [
        beat('head', [0, 1], [dict(note('head', pitch, 1, pitch - 64), velocity=90)])]}
        for name, pitch in zip(song['orders'], (64, 66, 67))}
    song['score']['measures'] = [dict(id=name, meter=[4, 4],
        **{'from': dict(occurrence=oid, at=[0, 1]), 'to': dict(occurrence=oid, at=[4, 1])}, **flow)
        for name, oid, flow in zip(song['orders'], song['score']['order_ids'],
                                   ({'repeat_open': True}, {'repeat_close': 1}, {}))]
    song['sections'] = {'first': [0, 1], 'outro': [2, 3]}
    return song


def repeat_fragment_song():
    """Two repeated half-pattern measures share one authored pattern."""
    from tests.test_tablature import beat, note
    song = let_ring_song()
    song['orders'] = ['a']
    song['patterns'].pop('b')
    song['score']['order_ids'] = ['first']
    song['score']['patterns'] = {'a': {'row_step': [1, 12], 'beats': [
        beat('head', [0, 1], [note('head', 64, 1, 0)]),
        beat('later', [2, 1], [note('later', 66, 1, 2)])]}}
    song['score']['measures'] = [dict(id=f'half{i}', meter=[2, 4],
        **{'from': dict(occurrence='first', at=[i * 2, 1]),
           'to': dict(occurrence='first', at=[(i + 1) * 2, 1])},
        **({'repeat_open': True} if i == 0 else {'repeat_close': 1})) for i in range(2)]
    return song


def stroke_song():
    """A three-string chord and a short second-voice rest share stroke metadata."""
    from tests.test_tablature import beat, note
    song = let_ring_song()
    song['score']['patterns']['a']['beats'] = [
        dict(beat('chord', [0, 1], [dict(note(f's{s}', pitch, s, 0), velocity=95)
                                  for s, pitch in ((1, 64), (3, 55), (6, 40))]),
             stroke={'direction': 'down', 'value': 4}, pick_stroke='up'),
        dict(beat('rest', [0, 1], [], value=16), voice=1)]
    return song


def written_voice_song():
    """Independent written voices use one string and parent with unequal gates."""
    from tests.test_tablature import beat, note
    song = let_ring_song()
    song['score']['patterns']['a']['beats'] = [
        beat('long', [0, 1], [dict(note('long', 65, 1, 1), velocity=95)]),
        dict(beat('short', [0, 1], [dict(note('short', 66, 1, 2), velocity=77)], value=16), voice=1)]
    return song


class TestChordLibrary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'custom-chords.json'
        self.shape = dict(name='C', first_fret=0, frets=[0, 1, 0, 2, 3, -1])

    def test_store_lifecycle_clone_isolation_names_and_stale_revision(self):
        from vulturetracker.chord_library import read_library, edit_library
        empty = read_library(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(empty, dict(version=1, revision=0, chords=[]))
        first = edit_library(dict(op='add', revision=0, chord=self.shape), self.path)
        self.shape['frets'][0] = 3
        first['chords'][0]['name'] = 'Changed returned copy'
        self.assertEqual(read_library(self.path)['chords'][0]['name'], 'C')
        self.assertEqual(read_library(self.path)['chords'][0]['frets'][0], 0)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'changed'):
            edit_library(dict(op='remove', revision=0, name='C'), self.path)
        with self.assertRaisesRegex(ValueError, 'already'):
            edit_library(dict(op='add', revision=1, chord=dict(self.shape, name='C')), self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(edit_library(dict(op='rename', revision=1, name='C', new_name='C'), self.path)['revision'], 1)
        self.assertEqual(self.path.read_bytes(), before)
        renamed = edit_library(dict(op='rename', revision=1, name='C', new_name='C shape'), self.path)
        self.assertEqual(renamed['revision'], 2)
        self.assertEqual(read_library(self.path)['chords'][0]['name'], 'C shape')
        removed = edit_library(dict(op='remove', revision=2, name='C shape'), self.path)
        self.assertEqual(removed, dict(version=1, revision=3, chords=[]))

    def test_malformed_store_invalid_shapes_and_atomic_failure_preserve_data(self):
        from vulturetracker.chord_library import read_library, edit_library
        for bad in (b'{', b'{"version":1,"version":1,"revision":0,"chords":[]}',
                    b'{"version":1,"revision":0,"chords":[null]}'):
            self.path.write_bytes(bad)
            with self.assertRaisesRegex(ValueError, 'not changed'):
                edit_library(dict(op='add', revision=0, chord=self.shape), self.path)
            self.assertEqual(self.path.read_bytes(), bad)
        self.path.unlink()  # This test's own malformed temporary fixture.
        edit_library(dict(op='add', revision=0, chord=self.shape), self.path)
        before = self.path.read_bytes()
        for chord in (dict(self.shape, name=' '), dict(self.shape, name='Bad', frets=[]),
                      dict(self.shape, name='Bad', frets=[True] * 6),
                      dict(self.shape, name='Bad', frets=[1, 12, -1, -1, -1, -1])):
            with self.assertRaises(ValueError):
                edit_library(dict(op='add', revision=1, chord=chord), self.path)
            self.assertEqual(self.path.read_bytes(), before)
        with patch('vulturetracker.chord_library.atomic_write', side_effect=OSError('write failed')):
            with self.assertRaisesRegex(OSError, 'write failed'):
                edit_library(dict(op='rename', revision=1, name='C', new_name='Renamed'), self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(read_library(self.path)['revision'], 1)
        self.assertEqual(edit_library(dict(op='rename', revision=1, name='C', new_name='Renamed'), self.path)['revision'], 2)

    def test_existing_os_lock_refuses_parallel_writer_and_releases_after_failure(self):
        from vulturetracker.chord_library import edit_library
        from vulturetracker.fileio import lock_file, unlock_file
        held = lock_file(self.path.with_suffix('.lock'))
        self.assertIsNotNone(held)
        try:
            with self.assertRaisesRegex(ValueError, 'another app'):
                edit_library(dict(op='add', revision=0, chord=self.shape), self.path)
            self.assertFalse(self.path.exists())
        finally:
            unlock_file(held)
        self.assertEqual(edit_library(dict(op='add', revision=0, chord=self.shape), self.path)['revision'], 1)


class TestTablatureSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        write_wav(self.base / 'tone.wav', RATE, [sine(220)])
        self.path = self.base / 'song.yaml'
        self.path.write_bytes(('# Keep this source comment.\n' + api.to_yaml(score_song())).encode())
        self.st = gui.State(self.path, headless=True)
        self.addCleanup(lambda: self.st.close())

    def edit(self, **edit):
        self.st.score_edit(dict(edit, revision=self.st.text_sha()))

    def cell(self, pattern, row, ch):
        occurrence = next(o['occurrence'] for o in self.st.facts['orders'] if o['index'] == pattern)
        return parse_cell(self.st.pattern_rows(pattern, occurrence)['display_rows'][row][ch])

    def test_lyrics_state_preserves_raw_text_reopen_history_and_atomic_refusals(self):
        before = self.path.read_bytes()
        track = copy.deepcopy(self.st.song['score']['tracks']['guitar'])
        track['lyrics'] = {'from_measure': 2, 'text': '  one\r\ntwo\rthree\n\tfour\u00a0five  '}
        revision, history = self.st.text_sha(), len(self.st.history)
        self.edit(op='track_set', track='guitar', value=track)
        changed = self.path.read_bytes()
        self.assertTrue(changed.startswith(b'# Keep this source comment.\n'))
        self.assertEqual(len(self.st.history), history + 1)
        self.assertEqual(self.st.score_view()['score']['tracks']['guitar'], track)
        filtered = agent.run(self.st, 'read_score', {'pattern': 'b'})
        self.assertEqual(filtered['lyrics']['anchors'], [])
        self.assertEqual(filtered['lyrics']['errors'][0]['code'], 'lyrics_measure_map')
        self.edit(op='track_set', track='guitar', value=track)
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), (changed, history + 1))
        for payload in (
                dict(op='track_set', track='guitar', value=track, revision=revision),
                dict(op='track_set', track='guitar', value=dict(track, lyrics=None), revision=self.st.text_sha())):
            with self.assertRaises(ValueError):
                self.st.score_edit(payload)
            self.assertEqual((self.path.read_bytes(), len(self.st.history)), (changed, history + 1))
        self.st.close()
        self.st = gui.State(self.path, headless=True)
        self.assertEqual(self.st.song['score']['tracks']['guitar'], track)
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        self.st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), changed)
        clear = copy.deepcopy(track)
        del clear['lyrics']
        self.edit(op='track_set', track='guitar', value=clear)
        self.assertNotIn('lyrics', self.st.song['score']['tracks']['guitar'])
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), changed)

    def test_lyrics_agent_history_filtering_and_approved_channel_guard(self):
        for number, occurrence in enumerate(('first', 'second'), 1):
            self.edit(op='measure_set', measure=dict(id=f'bar{number}', meter=[4, 4],
                **{'from': dict(occurrence=occurrence, at=[0, 1]),
                   'to': dict(occurrence=occurrence, at=[4, 1])}))
        before = self.path.read_bytes()
        track = copy.deepcopy(self.st.song['score']['tracks']['guitar'])
        track['lyrics'] = {'from_measure': 1, 'text': 'one  two\r\nthree\tfour five six seven  '}
        result = agent.run(self.st, 'edit_score', dict(revision=self.st.text_sha(),
            edit=dict(op='track_set', track='guitar', value=track)))
        self.assertTrue(result.get('ok'), result)
        changed = self.path.read_bytes()
        full = agent.run(self.st, 'read_score', {})
        self.assertEqual(full['score']['tracks']['guitar']['lyrics'], track['lyrics'])
        self.assertEqual({p['pattern'] for p in full['lyrics']['anchors']}, {'a', 'b'})
        for pattern in ('a', 'b'):
            view = agent.run(self.st, 'read_score', {'pattern': pattern})
            self.assertEqual(view['lyrics']['anchors'],
                             [p for p in full['lyrics']['anchors'] if p['pattern'] == pattern])
            self.assertEqual(view['lyrics']['errors'], full['lyrics']['errors'])
            self.assertEqual(view['score']['tracks']['guitar']['lyrics'], track['lyrics'])
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        self.st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), changed)
        self.st.close()
        self.st = gui.State(self.path, headless=True)
        self.assertEqual(self.st.song['score']['tracks']['guitar']['lyrics'], track['lyrics'])
        protected = copy.deepcopy(self.st.song)
        protected['module']['channels'][1]['approved'] = True
        self.st.close()
        self.path.write_bytes(api.to_yaml(protected).encode())
        self.st = gui.State(self.path, headless=True)
        before = self.path.read_bytes(), len(self.st.history)
        track['lyrics']['text'] = 'changed'
        result = agent.run(self.st, 'edit_score', dict(revision=self.st.text_sha(),
            edit=dict(op='track_set', track='guitar', value=track)))
        self.assertIn('approved', result.get('error', ''))
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)

    def test_lyrics_export_preserves_audio_inputs_and_reports_midi_loss(self):
        from vulturetracker import export
        source = score_song()
        source['patterns']['a']['data'] = ''
        baseline = export.snapshot(source, self.base, tail=0)
        midi, report = export.native_to_midi(baseline)
        for lyrics in ({'from_measure': 1, 'text': '  exact\r\nlyrics\ttext  '},
                       {'from_measure': 123, 'text': ''}):
            with self.subTest(lyrics=lyrics):
                source['score']['tracks']['guitar']['lyrics'] = lyrics
                marked = export.snapshot(source, self.base, tail=0)
                for key in ('plan', 'render_it', 'seek', 'end', 'tail', 'range_at', 'seconds', 'frames'):
                    self.assertEqual(marked[key], baseline[key], key)
                actual_midi, actual_report = export.native_to_midi(marked)
                self.assertEqual(actual_midi, midi)
                self.assertEqual(marked['midi_metadata']['lyrics_tracks'], ['guitar'])
                losses = actual_report.pop('losses')
                self.assertEqual(actual_report, {k: v for k, v in report.items() if k != 'losses'})
                self.assertEqual([s for s in losses if s not in report['losses']],
                    ['Track lyrics and their starting measures are omitted from MIDI: guitar.'])

    def test_tap_slap_pop_share_history_clipboard_and_leave_native_midi_unchanged(self):
        from vulturetracker import export
        source = score_song()
        source['patterns']['a']['data'] = ''
        path = self.base / 'tap-slap-pop.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        baseline = export.snapshot(st.song, self.base, tail=0)
        midi, report = export.native_to_midi(baseline)
        before = path.read_bytes()
        for flag in ('tapping', 'slapping', 'popping'):
            with self.subTest(flag=flag):
                result = agent.run(st, 'edit_score', dict(revision=st.text_sha(), edit=dict(
                    op='note_set', pattern='a', beat='chord', note={'id': 'e', flag: True})))
                self.assertTrue(result.get('ok'), result)
                note = st.song['score']['patterns']['a']['beats'][0]['notes'][0]
                self.assertEqual([k for k in ('tapping', 'slapping', 'popping') if note.get(k)], [flag])
                marked = export.snapshot(st.song, self.base, tail=0)
                self.assertEqual(marked['plan']['events'], baseline['plan']['events'])
                self.assertEqual(marked['render_it'], baseline['render_it'])
                self.assertEqual(export.native_to_midi(marked), (midi, report))
                position = next(p for p in marked['plan']['positions'] if p['id'] == 'first/e')
                self.assertTrue(position[flag])
                clip = st.score_clipboard(dict(revision=st.text_sha(), pattern='a', beats=['chord'],
                                               occurrence='first'))['clipboard']
                self.assertTrue(clip['beats'][0]['notes'][0][flag])
                rows = st.pattern_rows(0, 'first')['display_rows']
                self.assertEqual(parse_cell(rows[0][0]).note, 64)
        changed = path.read_bytes()
        for _ in range(3):
            st.undo()
        self.assertEqual(path.read_bytes(), before)
        for _ in range(3):
            st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.song['score'], st.song['score'])

    def test_tap_slap_pop_validate_conflicts_ties_and_strict_it_without_mutation(self):
        from vulturetracker.tablature import apply_score_edit, project_score, playback_plan
        source = score_song()
        source['patterns']['a']['data'] = ''
        for fields in ({'tapping': 1}, {'slapping': None}, {'popping': 'yes'},
                       {'tapping': True, 'slapping': True}):
            with self.subTest(fields=fields):
                before = copy.deepcopy(source)
                with self.assertRaises(ValueError):
                    apply_score_edit(source, dict(op='note_set', pattern='a', beat='chord', note=dict(id='e', **fields)))
                self.assertEqual(source, before)
        changed = apply_score_edit(source, dict(op='note_set', pattern='b', beat='head', note=dict(id='tie_b', tapping=True)))
        mod = api.prepare_playback(source, self.base)['module']
        original = playback_plan(source, mod.patterns)
        marked = playback_plan(changed, mod.patterns)
        self.assertEqual(marked['events'], original['events'])
        position = next(p for p in marked['positions'] if p['id'] == 'second/tie_b')
        self.assertTrue(position['tapping'])
        self.assertTrue(position['tied_in'])
        projected = project_score(changed, mod.patterns)
        self.assertEqual(projected.patterns, project_score(source, mod.patterns).patterns)
        self.assertTrue(any('IT notation: tapping markings omitted' in d for d in projected.diagnostics))
        cleared = apply_score_edit(changed, dict(op='note_set', pattern='b', beat='head', note=dict(id='tie_b', tapping=False)))
        self.assertFalse(cleared['score']['patterns']['b']['beats'][0]['notes'][0]['tapping'])

    def test_chord_recognition_agent_is_read_only_and_guards_stale_track_context(self):
        diagram = dict(name='My authored label', first_fret=1, frets=[0, 1, 0, 2, 3, -1])
        before = self.path.read_bytes()
        history, future = len(self.st.history), len(self.st.future)
        result = agent.run(self.st, 'recognize_chord', dict(revision=self.st.text_sha(), track='guitar', chord=diagram))
        self.assertIn('proposals', result, result)
        self.assertEqual(result['proposals'][0]['name'], 'C')
        self.assertEqual(diagram['name'], 'My authored label')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((len(self.st.history), len(self.st.future)), (history, future))
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.st.chord_suggestions(dict(revision='stale', track='guitar', chord=diagram))
        with self.assertRaisesRegex(ValueError, 'existing TAB track'):
            self.st.chord_suggestions(dict(revision=self.st.text_sha(), track='missing', chord=diagram))
        with self.assertRaises(ValueError):
            self.st.chord_suggestions(dict(revision=self.st.text_sha(), track='guitar', chord=diagram, sharp='yes'))
        self.assertEqual(self.path.read_bytes(), before)

    def test_percussion_shared_edits_clipboard_and_chord_refusal(self):
        source = score_song()
        track = source['score']['tracks']['guitar']
        track.update(tuning=[0] * 6, midi=dict(bank=128, program=0))
        source['score']['ties'] = []
        for pattern in source['score']['patterns'].values():
            for beat in pattern['beats']:
                for note in beat['notes']:
                    note.update(pitch=38 if note['string'] == 1 else 42,
                                fret=38 if note['string'] == 1 else 42)
        path = self.base / 'drums.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before, history = path.read_bytes(), len(st.history)
        for tool, payload in (('recognize_chord', dict(chord=dict(name='', first_fret=1, frets=[0] * 6))),
                              ('generate_chords', dict(spec=dict(root=0)))):
            result = agent.run(st, tool, dict(revision=st.text_sha(), track='guitar', **payload))
            self.assertIn('percussion', result.get('error', ''), result)
        self.assertEqual((path.read_bytes(), len(st.history)), (before, history))
        clip = st.score_clipboard(dict(revision=st.text_sha(), pattern='a', beats=['chord'],
                                       occurrence='first'))['clipboard']
        self.assertEqual(clip['track_kinds'], {'guitar': 'percussion'})
        st.score_edit(dict(revision=st.text_sha(), op='beats_paste', pattern=1, row=12,
                           occurrence='second', clipboard=clip))
        pasted = st.song['score']['patterns']['b']['beats'][-1]
        self.assertEqual([(n['pitch'], n['fret'], n['string']) for n in pasted['notes']],
                         [(38, 38, 1), (42, 42, 2)])
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.score_edit(dict(revision=st.text_sha(), op='note_set', pattern='a', beat='chord',
                           note=dict(id='c', pitch=46)))
        edited = st.song['score']['patterns']['a']['beats'][0]['notes'][1]
        self.assertEqual((edited['pitch'], edited['fret'], edited['string']), (46, 46, 2))
        st.undo()
        self.assertEqual(path.read_bytes(), before)

    def test_chord_generation_agent_stays_read_only_until_explicit_apply(self):
        from vulturetracker.chord_tools import generate_chords
        request = dict(revision=self.st.text_sha(), track='guitar', spec=dict(root=0),
                       profile='inversions', min_fret=0, max_fret=5, open_strings=True, count=3)
        before = self.path.read_bytes()
        history, future = len(self.st.history), len(self.st.future)
        result = agent.run(self.st, 'generate_chords', request)
        expected = generate_chords(self.st.song['score']['tracks']['guitar'], request['spec'],
                                   profile='inversions', min_fret=0, max_fret=5, open_strings=True, count=3)
        self.assertEqual(result['chords'], expected['chords'])
        self.assertEqual(result['settings'], expected['settings'])
        self.assertEqual(result['revision'], request['revision'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((len(self.st.history), len(self.st.future)), (history, future))
        for changes, message in ((dict(revision='stale'), 'changed'),
                                 (dict(track='absent'), 'existing TAB track'),
                                 (dict(profile='unknown'), 'profile'),
                                 (dict(count=True), 'count')):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                self.st.chord_suggestions(dict(request, **changes), generate=True)
        self.assertEqual(self.path.read_bytes(), before)
        self.st.score_edit(dict(op='chord_notes', pattern='a', beat='chord', chord=result['chords'][0],
                                revision=self.st.text_sha()))
        self.assertEqual(len(self.st.history), history + 1)
        self.assertEqual(self.st.song['score']['patterns']['a']['beats'][0]['chord'], result['chords'][0])
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), before)

    def pattern_edit(self, pattern, cells):
        occurrence = next(o['occurrence'] for o in self.st.facts['orders'] if o['index'] == pattern)
        self.st.edit_patterns([(pattern, cells)], occurrences={pattern: occurrence}, revision=self.st.text_sha())

    def test_repeats_keep_source_patterns_history_and_played_facts(self):
        source = repeat_song()
        path = self.base / 'repeats.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        self.assertEqual(st.mod.orders, [0, 1, 2])
        self.assertEqual(len(st.mod.patterns), 3)
        self.assertEqual([o['source_order'] for o in st.facts['playback_orders']], [0, 1, 0, 1, 2])
        self.assertEqual([o['occurrence'] for o in st.facts['orders']], ['first', 'second', 'third'])
        self.assertTrue(all(o['start'] is None for o in st.facts['orders']))
        self.assertEqual(len(st.mod.native_score['view']['occurrences']), 3)
        overview = agent.song_overview(st, {})
        self.assertEqual(len(overview['orders']), 3)
        self.assertEqual(len(overview['playback_orders']), 5)
        self.assertEqual(agent.read_pattern(st, {'pattern': 2})['occurrence'], 'third')
        before = path.read_bytes()
        st.edit_patterns([(0, [dict(row=0, ch=0, cell='F-5 01 ... ...')])],
                         occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual([e['pitch'] for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on'],
                         [65, 66, 65, 66, 67])
        self.assertEqual(st.song['orders'], source['orders'])
        self.assertEqual(st.song['score']['order_ids'], source['score']['order_ids'])
        after = path.read_bytes()
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), after)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])

    def test_repeats_ranges_and_listening_notes_keep_pass_identity(self):
        from vulturetracker import export
        path = self.base / 'repeat_ranges.yaml'
        path.write_bytes(api.to_yaml(repeat_song()).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before = copy.deepcopy(st.meta)
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            st.set_loop({'from': [0, 0], 'to': [0, 47]})
        self.assertEqual(st.meta, before)
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            agent.set_audition(st, {'loop': {'from': [0, 0], 'to': [0, 47]}})
        self.assertEqual(st.meta, before)
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            st.section_edit({'action': 'select', 'name': 'first'})
        st.section_edit({'action': 'delete', 'name': 'first'})
        st.section_edit({'action': 'save', 'name': 'body', 'start': 0, 'end': 2})
        st.section_edit({'action': 'select', 'name': 'body'})
        st.set_loop({'from': [0, 0], 'to': [1, 47]})
        resolved = st._playback_selection()
        self.assertEqual(resolved['playback_region']['to'], [3, 47])
        self.assertEqual(resolved['playback_loop']['to'], [3, 47])
        snap = export.snapshot(st.song, self.base, region=st._order_region(st.orders), tail=0)
        self.assertEqual(snap['range_at'], [[0, 1], [16, 1]])
        bundle = st.prepared_playback(48000)
        self.assertEqual(bundle['snapshot']['range_at'], snap['range_at'])
        measured = agent.run(st, 'measure', {'orders': [0, 2]})
        self.assertNotIn('error', measured)
        self.assertEqual([v['order'] for v in measured['per_order']], [0, 1, 0, 1])
        self.assertEqual([v['pass'] for v in measured['per_order']], [1, 1, 2, 2])
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            api.measure(st.song, orders=[0, 1], base_dir=self.base, rate=8000)
        with self.assertRaisesRegex(ValueError, 'pass'):
            st.add_note(dict(order=0, row=0, text='ambiguous'))
        for i in (0, 2):
            visit = st.facts['playback_orders'][i]
            item = st.add_note(dict(order=0, row=0, text=f'pass {visit["pass"]}',
                play_id=visit['id'], revision=st.text_sha()))
            self.assertEqual((item['order'], item['play_order'], item['source_occurrence']), (0, i, 'first'))
            self.assertEqual(item['time'], round(visit['start'], 2))
        self.assertIn('pass 2 (played 2)', st.report())
        with self.assertRaisesRegex(ValueError, 'revision'):
            st.sounding_rows(0, play_id='play_3', revision='stale')

    def test_repeat_fragments_source_rows_notes_and_shared_ranges(self):
        from vulturetracker import export
        path = self.base / 'fragments.yaml'
        path.write_bytes(api.to_yaml(repeat_fragment_song()).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        self.assertEqual(len(st.facts['orders']), 1)
        self.assertEqual([o['rows'] for o in st.facts['playback_orders']], [24] * 4)
        self.assertEqual(st.facts['orders'][0]['playback_loop'], {'from': [0, 0], 'to': [3, 23]})
        for i in (1, 3):
            visit = st.facts['playback_orders'][i]
            revision = st.text_sha()
            self.assertEqual(st._played_position(0, 30, visit['id'], revision), (i, 6))
            rows = st.sounding_rows(0, play_id=visit['id'], revision=revision)
            self.assertEqual(len(rows), 24)
            sounding = st.sounding(0, 30, play_id=visit['id'], revision=revision)
            self.assertTrue(sounding)
            item = st.add_note(dict(order=0, row=30, play_id=visit['id'], revision=revision, text='later fragment'))
            self.assertEqual((item['row'], item['play_row'], item['play_order']), (30, 6, i))
            self.assertEqual(item['time'], round(visit['start'] + visit['row_times'][6], 2))
            item['sounding'] = []
            st._rescan_notes()
            self.assertEqual(item['sounding'], sounding)
            with self.assertRaisesRegex(ValueError, 'reachable'):
                st.sounding(0, 6, play_id=visit['id'], revision=revision)
        before = copy.deepcopy(st.meta)
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            st.set_loop({'from': [0, 18], 'to': [0, 29]})
        self.assertEqual(st.meta, before)
        st.set_loop({'from': [0, 0], 'to': [0, 47]})
        self.assertEqual(st._playback_selection()['playback_loop']['to'], [3, 23])
        self.assertEqual(export.snapshot(st.song, self.base, region=(0, 0, 0, 47), tail=0)['range_at'], [[0, 1], [8, 1]])
        st.edit_patterns([(0, [dict(row=24, ch=0, cell='G-5 01 ... ...')])],
                         occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual([e['pitch'] for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on'],
                         [64, 67, 64, 67])
        st.undo()
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])

    def test_stroke_shared_voice_edit_pattern_agent_history_and_reopen(self):
        source = stroke_song()
        source['score']['patterns']['a']['beats'][0].pop('stroke')
        source['score']['patterns']['a']['beats'][0].pop('pick_stroke')
        path = self.base / 'stroke.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before = path.read_bytes()
        chord = copy.deepcopy(st.song['score']['patterns']['a']['beats'][0])
        chord.update(stroke={'direction': 'down', 'value': 4}, pick_stroke='up')
        result = agent.run(st, 'edit_score', {'revision': st.text_sha(), 'edit': {
            'op': 'beat_set', 'pattern': 'a', 'beat': chord}})
        self.assertTrue(result.get('ok'), result)
        beats = st.song['score']['patterns']['a']['beats']
        self.assertTrue(all(b['stroke'] == chord['stroke'] and b['pick_stroke'] == 'up' for b in beats))
        ons = [e for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on']
        self.assertEqual({e['pitch']: Fraction(*e['at']) for e in ons}, {64: Fraction(1, 16), 55: Fraction(1, 32), 40: 0})
        rows = st.pattern_rows(0, 'first')
        self.assertEqual([parse_cell(rows['display_rows'][0][ch]).note for ch in (0, 2, 5)], [64, 55, 40])
        self.assertTrue(all(p['row'] == [0, 1] for p in st.score_view()['positions'] if p['kind'] == 'note'))
        changed = path.read_bytes()
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])

    def test_written_voices_pattern_identity_agent_ranges_history_and_reopen(self):
        path = self.base / 'voices.yaml'
        path.write_bytes(api.to_yaml(written_voice_song()).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before = path.read_bytes()
        view = st.pattern_rows(0, 'first')
        collision = next(c for c in view['collisions'] if (c['row'], c['ch']) == (0, 0))
        self.assertEqual({o['id'] for o in collision['owners']}, {'first/long', 'first/short'})
        read = agent.read_pattern(st, dict(pattern='a', occurrence='first', from_row=0, to_row=0))
        self.assertEqual(read['collisions'], view['collisions'])
        st.selection = dict(pattern='a', order=0, rows=[0, 0], channels=[0, 0], occurrence='first',
                            source_note=dict(id='first/short', beat='short', note='short', voice=1, occurrence='first'))
        selected = agent.get_selection(st, {})
        self.assertEqual(selected['source_note']['id'], 'first/short')
        self.assertEqual(selected['collisions'], [collision])
        self.assertIsNone(parse_cell(view['display_rows'][0][0]).note)
        self.assertIsNone(parse_cell(view['display_rows'][3][0]).note)
        self.assertTrue(next(b for b in view['bindings'] if b['row'] == 3 and b['role'] == 'release')['sounding_overlap'])
        sounding = gui.native_sounding_table(st.mod)[0]
        self.assertEqual(len(sounding[0]), 2)
        self.assertEqual(len(sounding[3]), 1)
        self.assertEqual(sounding[3][0]['note'], 'F-5')
        for cell in ('G-5 01 ... ...', '... 02 ... ...', '... .. v20 ...'):
            with self.subTest(cell=cell), self.assertRaises((ValueError, SongError)):
                st.edit_patterns([(0, [dict(row=0, ch=0, cell=cell)])],
                                 occurrences={0: 'first'}, revision=st.text_sha())
            self.assertEqual(path.read_bytes(), before)
        selection = dict(pattern=0, occurrence='first', r0=0, r1=0,
                         cols=[[0, ['note', 'instrument', 'volume']]])
        with self.assertRaises((ValueError, SongError)):
            st.pattern_clipboard(dict(revision=st.text_sha(), selection=selection, cut=True))
        self.assertEqual(path.read_bytes(), before)
        st.score_edit(dict(op='note_set', pattern='a', beat='short', note=dict(id='short', pitch=67, fret=3),
                           revision=st.text_sha()))
        self.assertEqual([b['notes'][0]['pitch'] for b in st.song['score']['patterns']['a']['beats']], [65, 67])
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        result = agent.run(st, 'transform_patterns', dict(action='transpose', semitones=1,
            revision=st.text_sha(), selections=[dict(pattern='a', from_row=0, to_row=0, channels=[1])]))
        self.assertTrue(result.get('ok'), result)
        self.assertEqual([b['notes'][0]['pitch'] for b in st.song['score']['patterns']['a']['beats']], [66, 67])
        changed = path.read_bytes()
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])
        both = st.pattern_clipboard(dict(revision=st.text_sha(), selection=dict(selection, all_heads=True)))['clipboard']
        st.paste_pattern_clipboard(dict(revision=st.text_sha(), pattern=1, occurrence='second',
                                       row=0, channel=0, clipboard=both))
        pasted = st.song['score']['patterns']['b']['beats']
        self.assertEqual({b['voice'] for b in pasted}, {0, 1})
        self.assertEqual(sum(len(b['notes']) for b in pasted), 2)
        self.assertEqual(len({b['notes'][0]['id'] for b in pasted}), 2)
        current = path.read_bytes()
        with self.assertRaises((ValueError, SongError)):
            st.paste_pattern_clipboard(dict(revision=st.text_sha(), pattern=1, occurrence='second',
                                           row=0, channel=0, clipboard=both))
        self.assertEqual(path.read_bytes(), current)

    def test_chord_annotation_shared_history_copy_and_playback_identity(self):
        source = stroke_song()
        # Use a tick-exact stroke for the subsequent strict-IT clipboard edit.
        source['score']['patterns']['a']['beats'][1]['written']['value'] = 4
        path = self.base / 'chord-diagram.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before = path.read_bytes()
        events = copy.deepcopy(st.mod.native_score['plan']['events'])
        diagram = dict(name='C / chosen voicing', first_fret=1, frets=[0, 1, 0, 2, 3, -1])
        edited = copy.deepcopy(st.song['score']['patterns']['a']['beats'][0])
        edited['chord'] = diagram
        result = agent.run(st, 'edit_score', {'revision': st.text_sha(), 'edit': {
            'op': 'beat_set', 'pattern': 'a', 'beat': edited}})
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(st.mod.native_score['plan']['events'], events)
        self.assertTrue(all(b['chord'] == diagram for b in st.song['score']['patterns']['a']['beats']))
        self.assertEqual({name: {k: v for k, v in spec.items() if k != 'by'}
                          for name, spec in st.song['patterns'].items()}, source['patterns'])
        changed = path.read_bytes()
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song['score'], st.song['score'])
        clip = st.score_clipboard(dict(revision=st.text_sha(), pattern='a', beats=['chord', 'rest'],
                                       occurrence='first'))['clipboard']
        st.score_edit(dict(op='beats_paste', pattern=1, row=0, occurrence='second', clipboard=clip,
                           revision=st.text_sha()))
        self.assertTrue(all(b['chord'] == diagram for b in st.song['score']['patterns']['b']['beats']))
        notes = st.pattern_clipboard(dict(revision=st.text_sha(), selection=dict(pattern=0,
            occurrence='first', r0=0, r1=0, cols=[[0, ['note', 'instrument', 'volume']]], notes=['s1'])))['clipboard']
        self.assertTrue(all('chord' not in b for b in notes['score']['beats']))

    def test_chord_notes_agent_pattern_midi_history_and_reopen(self):
        from tests.test_tablature import note
        from vulturetracker import export
        import io
        import mido

        source = written_voice_song()
        source['instruments'][2] = {'sample': 1}
        selected, other = source['score']['patterns']['a']['beats']
        selected['notes'][0].update(instrument=2, fade_in=True)
        other['notes'].append(dict(note('keep', 59, 2, 0), velocity=77))
        path = self.base / 'chord-notes.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before, history = path.read_bytes(), len(st.history)
        diagram = dict(name='Chosen notes', first_fret=1, frets=[3, -1, 2, -1, -1, -1])
        result = agent.run(st, 'edit_score', dict(revision=st.text_sha(), edit=dict(
            op='chord_notes', pattern='a', beat='long', chord=diagram, velocity=80)))
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(len(st.history), history + 1)
        selected, other = st.song['score']['patterns']['a']['beats']
        self.assertEqual({(n['string'], n['pitch'], n['velocity']) for n in selected['notes']},
                         {(1, 67, 80), (3, 57, 80)})
        self.assertTrue(all(n['id'] not in {'long', 'short', 'keep'} for n in selected['notes']))
        self.assertTrue(all('instrument' not in n and 'fade_in' not in n for n in selected['notes']))
        self.assertEqual([n['id'] for n in other['notes']], ['keep'])
        self.assertEqual(selected['written'], source['score']['patterns']['a']['beats'][0]['written'])
        self.assertEqual((selected['chord'], other['chord']), (diagram, diagram))
        self.assertEqual(st.song['patterns']['a']['data'], source['patterns']['a']['data'])
        rows = st.pattern_rows(0, 'first')['display_rows']
        self.assertEqual([parse_cell(rows[0][ch]).note for ch in (0, 1, 2)], [67, 59, 57])
        self.assertEqual([parse_cell(rows[0][ch]).instrument for ch in (0, 2)], [1, 1])
        midi, report = export.native_to_midi(export.snapshot(st.song, self.base, tail=0))
        mid = mido.MidiFile(file=io.BytesIO(midi))
        ons, offs = [], []
        for track in mid.tracks:
            at = 0
            for msg in track:
                at += msg.time
                if msg.type == 'note_on' and msg.velocity:
                    ons.append((Fraction(at, mid.ticks_per_beat), msg.note, msg.velocity))
                elif msg.type == 'note_off':
                    offs.append((Fraction(at, mid.ticks_per_beat), msg.note))
        self.assertEqual(sorted(ons), [(0, 57, 80), (0, 59, 77), (0, 67, 80)])
        self.assertEqual(sorted(offs), [(Fraction(1, 4), 59), (1, 57), (1, 67)])
        self.assertEqual(report['note_count'], 3)
        changed = path.read_bytes()
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])

    def test_chord_notes_tie_refusal_is_atomic_and_explicit_removal_is_one_step(self):
        st = self.st
        before, history = self.path.read_bytes(), len(st.history)
        edit = dict(op='chord_notes', pattern='a', beat='tail',
                    chord=dict(name='F', first_fret=1, frets=[1, -1, -1, -1, -1, -1]))
        with self.assertRaises((ValueError, SongError)):
            st.score_edit(dict(edit, revision=st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(st.history)), (before, history))
        st.score_edit(dict(edit, remove_ties=True, revision=st.text_sha()))
        self.assertEqual(st.song['score']['ties'], [])
        self.assertEqual(len(st.history), history + 1)
        self.assertEqual(len([e for e in st.mod.native_score['plan']['events']
                              if e['type'] == 'note_on' and e['id'] == 'second/tie_b']), 1)
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)

    def test_chord_notes_whole_rest_noop_keeps_source_text_and_history(self):
        from tests.test_tablature import beat
        source = score_song()
        source['patterns']['a']['data'] = ''
        source['score']['ties'] = []
        source['score']['patterns']['a']['beats'] = [beat('rest', [0, 1], [])]
        source['score']['patterns']['b']['beats'] = []
        path = self.base / 'chord-noop.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        before, history = path.read_bytes(), len(st.history)
        st.score_edit(dict(op='chord_notes', pattern='a', beat='rest',
                           chord=dict(name='No change', first_fret=0, frets=[-1] * 6), revision=st.text_sha()))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(st.history), history)

    def test_write_mix_clears_exact_source_pan_only_for_explicit_pan_and_undo_restores(self):
        source = score_song()
        source['score']['tracks']['guitar']['midi'] = dict(program=25, source_pan=dict(value=63, mixer_pan=32))
        path = self.base / 'source-pan.yaml'
        path.write_bytes(('# Keep this comment.\n' + api.to_yaml(source)).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before = path.read_bytes()
        binding = source['score']['tracks']['guitar']['midi']['source_pan']
        self.assertEqual(st.snapshot()['source_pan_channels'], list(range(6)))
        st.set_mix({'volume': {'0': 32}})
        self.assertEqual(path.read_bytes(), before)
        st.apply_mix()
        self.assertEqual(st.song['score']['tracks']['guitar']['midi']['source_pan'], binding)
        self.assertEqual(st.song['module']['channels'][0]['volume'], 32)
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        history = len(st.history)
        st.set_mix({'pan': {'5': 32}})  # Explicit center, even though the audio value is unchanged.
        self.assertEqual(path.read_bytes(), before)
        st.apply_mix()
        self.assertNotIn('source_pan', st.song['score']['tracks']['guitar']['midi'])
        self.assertEqual(st.snapshot()['source_pan_channels'], [])
        self.assertEqual(len(st.history), history + 1)
        self.assertTrue(path.read_text().startswith('# Keep this comment.'))
        changed = path.read_bytes()
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertNotIn('source_pan', reopened.song['score']['tracks']['guitar']['midi'])
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(st.song['score']['tracks']['guitar']['midi']['source_pan'], binding)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)

    def test_let_ring_shares_pattern_release_history_and_conflict_guard(self):
        source = let_ring_song()
        source['score']['patterns']['a']['beats'][0]['notes'][0].pop('let_ring')
        path = self.base / 'ring.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before = path.read_bytes()
        st.score_edit(dict(op='note_set', pattern='a', beat='ring', note=dict(id='ring', let_ring=True),
                           revision=st.text_sha()))
        rows = st.pattern_rows(0, 'first')['display_rows']
        self.assertIsNone(parse_cell(rows[12][0]).note)
        self.assertEqual(parse_cell(rows[12][0]).param, 83)
        self.assertEqual(parse_cell(rows[24][0]).note, NOTE_OFF)
        position = next(p for p in st.mod.native_score['plan']['positions'] if p['id'] == 'first/ring')
        self.assertEqual((position['end'], position['sounding_end']), ([1, 1], [2, 1]))
        changed, history = path.read_bytes(), len(st.history)
        with self.assertRaises((ValueError, SongError)):
            st.edit_patterns([(0, [dict(row=18, ch=0, cell='E-5 01 ... ...')])],
                             occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual((path.read_bytes(), len(st.history)), (changed, history))
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])

    def test_swing_measure_keeps_written_pattern_and_shared_history(self):
        source = swing_song('none')
        path = self.base / 'swing.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        before = path.read_bytes()
        measure = copy.deepcopy(source['score']['measures'][0])
        measure['swing'] = 'eighth'
        st.score_edit(dict(op='measure_set', measure=measure, revision=st.text_sha()))
        plan = st.mod.native_score['plan']
        ons = [e for e in plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['at'] for e in ons], [[0, 1], [2, 3]])
        self.assertEqual(parse_cell(st.pattern_rows(0, 'first')['display_rows'][6][1]).note, 59)
        self.assertEqual(st.song['patterns'], source['patterns'])
        changed, history = path.read_bytes(), len(st.history)
        with self.assertRaises((ValueError, SongError)):
            st.edit_patterns([(0, [dict(row=7, ch=1, cell='C-5 01 ... ...')])],
                             occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual((path.read_bytes(), len(st.history)), (changed, history))
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), changed)
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], plan)

    def test_held_coincident_releases_share_read_only_pattern_marker(self):
        source = let_ring_song()
        source['score']['patterns']['a']['beats'][1]['notes'][0].update(pitch=66, string=1, fret=2)
        path = self.base / 'held.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        view = st.pattern_rows(0, 'first')
        self.assertEqual(parse_cell(view['display_rows'][24][0]).note, NOTE_OFF)
        self.assertEqual(len([b for b in view['bindings'] if b['row'] == 24 and b['ch'] == 0]), 1)
        plan = st.mod.native_score['plan']
        self.assertEqual({e['id'] for e in plan['events'] if e['type'] == 'note_off' and e['at'] == [2, 1]},
                         {'first/ring', 'first/next'})
        before, history = path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'generated release'):
            st.edit_patterns([(0, [dict(row=24, ch=0, cell='... .. ... ...')])],
                             occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual((path.read_bytes(), len(st.history)), (before, history))
        st.edit_patterns([(0, [dict(row=12, ch=0, cell='G-5 01 ... T53')])],
                         occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual(st.song['score']['patterns']['a']['beats'][1]['notes'][0]['pitch'], 67)
        self.assertTrue(st.song['score']['patterns']['a']['beats'][0]['notes'][0]['let_ring'])
        self.assertEqual(parse_cell(st.pattern_rows(0, 'first')['display_rows'][24][0]).note, NOTE_OFF)

    def test_grace_edit_keeps_written_anchor_and_atomic_history_through_reopen(self):
        st = self.st
        self.assertIsNone(st.error)
        before, history = self.path.read_bytes(), len(st.history)
        written = copy.deepcopy(st.song['score']['patterns']['a']['beats'][1])
        self.edit(op='note_set', pattern='a', beat='triplet0',
                  note=dict(id='t0', grace=dict(fret=0, value=16, velocity=47,
                                               transition='hammer', on_beat=True)))
        self.assertIsNone(st.error)
        self.assertEqual(len(st.history), history + 1)
        authored = st.song['score']['patterns']['a']['beats'][1]
        self.assertEqual((authored['id'], authored['at'], authored['written']),
                         (written['id'], written['at'], written['written']))
        self.assertEqual(self.cell(0, 12, 1).note, 60)  # Pattern entry remains at written quarter 1.
        self.assertIsNone(self.cell(0, 15, 1).note)     # No materialized entry at performed quarter 5/4.
        view = st.score_view()
        position = next(p for p in view['positions'] if p.get('id') == 'first/t0')
        self.assertEqual((position['at'], position['end'], position['sounding_start'], position['attack_id']),
                         ([1, 1], [4, 3], [5, 4], 'first/t0'))
        plan = copy.deepcopy(st.mod.native_score['plan'])
        main = next(e for e in plan['events'] if e['id'] == 'first/t0' and e['type'] == 'note_on')
        grace = next(e for e in plan['events'] if e['id'] == 'first/t0/grace' and e['type'] == 'note_on')
        self.assertEqual((main['at'], grace['at'], grace['source_id'], grace['role'], grace['velocity']),
                         ([5, 4], [1, 1], 'first/t0', 'grace', 47))
        self.assertIsNone(main['velocity'])  # Grace did not invent a main dynamic.
        self.assertTrue(all(c.note is None for p in st.mod.patterns for row in p.rows for c in row))
        changed, history = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex((ValueError, SongError), 'grace delayed attack'):
            self.pattern_edit(0, [dict(row=13, ch=1, cell='... .. v32 ...')])
        self.assertEqual((self.path.read_bytes(), len(st.history)), (changed, history))
        self.assertEqual(st.mod.native_score['plan'], plan)
        self.assertIsNone(st.error)
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertEqual(st.mod.native_score['plan'], plan)
        st.close()
        self.st = gui.State(self.path, headless=True)
        self.assertIsNone(self.st.error)
        self.assertEqual(self.st.mod.native_score['plan'], plan)
        self.assertEqual(self.cell(0, 12, 1).note, 60)
        self.assertIsNone(self.cell(0, 15, 1).note)
        self.st.undo()  # History also survives reopening, not only the authored mapping.
        self.assertEqual(self.path.read_bytes(), before)
        self.st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertEqual(self.st.mod.native_score['plan'], plan)

    def test_before_grace_crosses_occurrence_without_moving_source_or_raw_backing(self):
        source = score_song()
        source['score']['ties'] = []
        source['score']['patterns']['a']['beats'] = [
            b for b in source['score']['patterns']['a']['beats'] if b['id'] != 'tail']
        path = self.base / 'grace-crossing.yaml'
        path.write_bytes(api.to_yaml(source).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        backing = copy.deepcopy(st.song['patterns'])
        st.score_edit(dict(op='note_set', pattern='b', beat='head',
                           note=dict(id='tie_b', grace=dict(fret=2, value=16, velocity=47, on_beat=False)),
                           revision=st.text_sha()))
        plan = copy.deepcopy(st.mod.native_score['plan'])
        grace = next(e for e in plan['events'] if e['id'] == 'second/tie_b/grace' and e['type'] == 'note_on')
        main = next(e for e in plan['events'] if e['id'] == 'second/tie_b' and e['type'] == 'note_on')
        self.assertEqual((grace['at'], grace['occurrence'], grace['pattern'], main['at']),
                         ([15, 4], 'second', 'b', [4, 1]))
        position = next(p for p in plan['positions'] if p['id'] == 'second/tie_b')
        self.assertEqual((position['local_at'], position['at'], position['grace_start']),
                         ([0, 1], [4, 1], [15, 4]))
        actions = gui.native_actions(st.mod)
        self.assertEqual(next(a['order'] for a in actions if a['id'] == grace['id'] and a['type'] == 'note_on'), 0)
        self.assertEqual(next(a['order'] for a in actions if a['id'] == main['id'] and a['type'] == 'note_on'), 1)
        self.assertIsNone(parse_cell(st.pattern_rows(0, 'first')['display_rows'][45][0]).note)
        self.assertEqual(parse_cell(st.pattern_rows(1, 'second')['display_rows'][0][0]).note, 64)
        self.assertEqual(st.song['patterns'], backing)
        changed, history = path.read_bytes(), len(st.history)
        with self.assertRaisesRegex((ValueError, SongError), 'grace before-beat prefix'):
            st.edit_patterns([(0, [dict(row=46, ch=0, cell='C-5 01 ... ...')])],
                             occurrences={0: 'first'}, revision=st.text_sha())
        self.assertEqual((path.read_bytes(), len(st.history)), (changed, history))
        self.assertEqual(st.mod.native_score['plan'], plan)
        self.assertEqual(st.song['patterns'], backing)
        st.close()
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.mod.native_score['plan'], plan)
        self.assertEqual(reopened.song['patterns'], backing)

    def test_tempo_edit_pattern_history_and_reopen_share_one_command(self):
        st = self.st
        before, count = self.path.read_bytes(), len(st.history)
        score = copy.deepcopy(st.song['score'])
        request = dict(op='tempo_set', occurrence='first', at=[0, 1], bpm=83, scope='occurrence')
        self.edit(**request)
        self.assertEqual(len(st.history), count + 1)
        self.assertEqual(st.song['score'], score)
        self.assertEqual(st.mod.patterns[0].rows[0][0].effect, 24)  # unrelated pan retained
        self.assertEqual((self.cell(0, 0, 1).effect, self.cell(0, 0, 1).param), (20, 83))
        self.assertEqual(st.score_view()['tempos'][0], {'at': [0, 1], 'bpm': 83})
        saved = self.path.read_bytes()
        self.edit(**request)
        self.assertEqual((self.path.read_bytes(), len(st.history)), (saved, count + 1))
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), saved)
        reopened = gui.State(self.path, headless=True)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.score_view()['tempos'], st.score_view()['tempos'])
        self.pattern_edit(0, [{'row': 0, 'ch': 1, 'cell': 'C-5 01 ... T89'}])
        self.assertEqual(st.score_view()['tempo_commands'][0]['bpm'], 137)
        self.edit(**dict(request, bpm=None))
        self.assertEqual((self.cell(0, 0, 1).effect, self.cell(0, 0, 1).param), (0, 0))
        self.assertEqual(self.cell(0, 0, 1).note, 60)
        self.assertNotIn('tempos', st.score_view())
        self.assertEqual(st.mod.tempo, 120)

    def test_tempo_edit_refusals_leave_source_and_history_unchanged(self):
        st = self.st
        request = dict(op='tempo_set', occurrence='first', at=[1, 1], bpm=83, scope='occurrence')
        before = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'changed'):
            st.score_edit(dict(request, revision='stale'))
        with self.assertRaisesRegex(RuntimeError, 'guard refused'):
            st.score_edit(dict(request, revision=st.text_sha()),
                          guard=lambda *_: (_ for _ in ()).throw(RuntimeError('guard refused')))
        with patch.object(st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                self.edit(**request)
        self.assertEqual((self.path.read_bytes(), len(st.history)), before)
        st.song_edit([dict(op='mark', what='pattern', key='a', approved=True)])
        before = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.edit(**request)
        self.assertEqual((self.path.read_bytes(), len(st.history)), before)

    def test_agent_tempo_edit_uses_existing_approval_and_history_guard(self):
        st = self.st
        request = dict(op='tempo_set', occurrence='first', at=[1, 1], bpm=83, scope='pattern')
        before, count = self.path.read_bytes(), len(st.history)
        result = agent.run(st, 'edit_score', {'revision': st.text_sha(), 'edit': request})
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(len(st.history), count + 1)
        self.assertEqual(self.cell(0, 12, 0).param, 83)
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        song = copy.deepcopy(st.song)
        song['module']['channels'][0]['approved'] = True
        st._commit(api.to_yaml(song))
        before = self.path.read_bytes(), len(st.history)
        result = agent.run(st, 'edit_score', {'revision': st.text_sha(), 'edit': request})
        self.assertIn('approved', result.get('error', ''))
        self.assertEqual((self.path.read_bytes(), len(st.history)), before)

    def test_cut_command_one_history_entry_and_atomic_guards(self):
        st = self.st
        before, history = self.path.read_bytes(), len(st.history)
        request = dict(action='cut', occurrence='first', track='guitar', voice=0, beats=['chord'], notes=['e'])
        result = st.score_command(dict(request, revision=st.text_sha()))
        self.assertEqual(result['revision'], st.text_sha())
        self.assertEqual(len(st.history), history + 1)
        self.assertEqual([n['id'] for n in st.song['score']['patterns']['a']['beats'][0]['notes']], ['c'])
        self.assertEqual(len(result['clipboard']['beats'][0]['notes']), 2)
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        unchanged = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'changed'):
            st.score_command(dict(request, revision='stale'))
        with self.assertRaisesRegex(RuntimeError, 'guard refused'):
            st.score_command(dict(request, revision=st.text_sha()),
                             guard=lambda *_: (_ for _ in ()).throw(RuntimeError('guard refused')))
        self.assertEqual((self.path.read_bytes(), len(st.history)), unchanged)
        with patch.object(st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                st.score_command(dict(request, revision=st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(st.history)), unchanged)
        self.assertTrue(self.path.read_text().startswith('# Keep this source comment.'))

    def test_retune_command_one_undo_keeps_playback_pitch_and_refusal_writes_nothing(self):
        st = self.st
        before, history = self.path.read_bytes(), len(st.history)
        pitches = [e['pitch'] for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on']
        result = st.score_command(dict(action='retune', track='guitar', tuning=[63, 58, 54, 49, 44, 39],
                                       revision=st.text_sha()))
        self.assertEqual(len(st.history), history + 1)
        self.assertEqual(st.song['score']['tracks']['guitar']['tuning'], [63, 58, 54, 49, 44, 39])
        self.assertEqual([e['pitch'] for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on'], pitches)
        self.assertEqual(st.song['patterns'], score_song()['patterns'])
        self.assertIn('a/e', result['moved'])
        changed = self.path.read_bytes()
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), changed)
        st.undo()
        unchanged = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'cannot place'):
            st.score_command(dict(action='retune', track='guitar', tuning=[64, 59, 55, 50, 45, 40], max_fret=0,
                                  revision=st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(st.history)), unchanged)
        self.assertTrue(self.path.read_text().startswith('# Keep this source comment.'))

    def test_transpose_command_one_undo_moves_playback_pitch(self):
        st = self.st
        before, history = self.path.read_bytes(), len(st.history)
        pitches = [e['pitch'] for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on']
        st.score_command(dict(action='transpose', semitones=-3, track='guitar', revision=st.text_sha()))
        self.assertEqual(len(st.history), history + 1)
        self.assertEqual([e['pitch'] for e in st.mod.native_score['plan']['events'] if e['type'] == 'note_on'],
                         [p - 3 for p in pitches])
        self.assertEqual(st.song['patterns'], score_song()['patterns'])
        changed = self.path.read_bytes()
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), changed)
        unchanged = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'cuts the tie'):
            st.score_command(dict(action='transpose', semitones=1, track='guitar', scope='measure',
                                  occurrence='first', at=[0, 1], revision=st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(st.history)), unchanged)

    def test_repeat_command_approval_and_extension_one_undo(self):
        st = self.st
        source = score_song()
        source['score']['ties'] = []
        source['score']['patterns']['a']['beats'] = []
        source['score']['patterns']['b']['beats'][0]['at'] = [7, 2]
        st._commit('# Retain source.\n' + api.to_yaml(source))
        before, history = self.path.read_bytes(), len(st.history)
        request = dict(action='repeat', occurrence='second', track='guitar', voice=0, beats=['head'])
        result = st.score_command(dict(request, revision=st.text_sha()))
        self.assertEqual(len(st.song['orders']), 3)
        self.assertEqual(result['selection']['occurrence'], st.song['score']['order_ids'][2])
        self.assertEqual(len(st.history), history + 1)
        self.assertTrue(self.path.read_text().startswith('# Retain source.'))
        st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        st.song_edit([{'op': 'mark', 'what': 'pattern', 'key': 'b', 'approved': True}])
        unchanged = self.path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'approved'):
            st.score_command(dict(action='cut', occurrence='second', track='guitar', voice=0,
                                  beats=['head'], revision=st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(st.history)), unchanged)

    def test_fret_pattern_undo_and_reopen_share_content(self):
        st = self.st
        self.assertIsNone(st.error)
        self.assertEqual(st.facts['bpm'], 120)  # score quarter notes, independent of tracker highlight spacing
        self.assertEqual(self.cell(0, 0, 1).note, 60)
        self.assertEqual(self.cell(0, 16, 1).note, 61)
        self.assertIsNone(self.cell(1, 0, 0).note)  # tied, not retriggered
        self.assertEqual(self.cell(1, 6, 0).note, NOTE_OFF)
        self.edit(op='note_set', pattern='a', beat='chord', note={'id': 'c', 'fret': 3})
        self.assertEqual(self.cell(0, 0, 1).note, 62)
        self.assertEqual(st.mod.patterns[0].rows[0][0].effect, 24)
        cell = self.cell(0, 0, 1)
        cell.note = 60
        self.pattern_edit(0, [{'row': 0, 'ch': 1, 'cell': format_cell(cell)}])
        note = st.song['score']['patterns']['a']['beats'][0]['notes'][1]
        self.assertEqual((note['pitch'], note['string'], note['fret']), (60, 2, 1))
        st.undo()
        self.assertEqual(self.cell(0, 0, 1).note, 62)
        st.undo(redo=True)
        self.assertEqual(self.cell(0, 0, 1).note, 60)
        st.close()
        self.st = gui.State(self.path, headless=True)
        self.assertIsNone(self.st.error)
        self.assertEqual(self.cell(0, 0, 1).note, 60)
        self.assertTrue(all(c.note is None for p in self.st.mod.patterns for row in p.rows for c in row))
        self.assertTrue(self.path.read_text().startswith('# Keep this source comment.'))
        self.assertNotIn('C-5', self.st.song['patterns']['a']['data'])  # no duplicate authored attack

    def test_stale_edit_and_timing_conflict_leave_history_and_file_unchanged(self):
        before = self.path.read_bytes(), len(self.st.history)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.st.score_edit({'op': 'note_delete', 'pattern': 'a', 'beat': 'chord', 'note': 'c', 'revision': 'old'})
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)
        beat = copy.deepcopy(self.st.song['score']['patterns']['a']['beats'][0])
        beat['written'] = {'value': 64, 'dots': 2, 'tuplet': [13, 8]}
        beat['at'] = [7, 6]  # Valid fractional duration, but overlaps triplet0 on channel 1.
        with self.assertRaises((ValueError, SongError)):
            self.edit(op='beat_set', pattern='a', beat=beat)
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)

    def test_rename_and_channel_move_retain_event_identity(self):
        self.st.song_edit([{'op': 'pattern_rename', 'old': 'a', 'new': 'intro'}])
        self.assertIn('intro', self.st.song['score']['patterns'])
        self.assertEqual(self.st.song['score']['order_ids'], ['first', 'second'])
        self.st.song_edit([{'op': 'channel_move', 'ch': 0, 'to': 2}])
        self.assertEqual(self.st.song['score']['tracks']['guitar']['channels'], [2, 0, 1, 3, 4, 5])
        self.assertEqual(self.cell(0, 0, 2).note, 64)
        self.assertEqual(self.st.mod.patterns[0].rows[0][2].effect, 24)

    def test_track_change_cannot_bypass_approved_pattern(self):
        song = score_song()
        song['patterns']['a']['approved'] = True
        self.st.close()
        self.path.write_bytes(api.to_yaml(song).encode())
        self.st = gui.State(self.path, headless=True)
        track = copy.deepcopy(song['score']['tracks']['guitar'])
        track['capo'] = 1
        before = self.path.read_bytes(), len(self.st.history)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.edit(op='track_set', track='guitar', value=track)
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)

    def test_materialize_keeps_generated_notes_out_of_raw_source(self):
        self.st.materialize_pattern(0)
        self.assertEqual(self.cell(0, 0, 1).note, 60)
        self.assertNotIn('C-5', self.st.song['patterns']['a']['data'])
        self.assertIn('X40', self.st.song['patterns']['a']['data'])

    def test_pattern_note_preview_adoption_and_edit_preserve_playback(self):
        self.pattern_edit(0, [{'row': 24, 'ch': 2, 'cell': 'G-5 01 v48 X20'},
                             {'row': 30, 'ch': 2, 'cell': '=== .. ... ...'}])
        preview = next(p for p in self.st.score_view()['raw_positions'] if p['row'] == 24 and p['ch'] == 2)
        self.assertEqual(preview['pitch'], 67)
        self.assertFalse(preview['editable'])
        before = api.compile_song(self.st.song, self.base)[0]
        self.edit(op='promote_pattern', pattern='a', track='guitar', cells=[{'row': 24, 'ch': 2}])
        self.assertEqual(api.compile_song(self.st.song, self.base)[0], before)
        position = next(p for p in self.st.score_view()['positions'] if p.get('row') == [24, 1] and p.get('ch') == 2)
        self.edit(op='note_set', pattern='a', beat=position['beat'], note={'id': position['note'], 'pitch': 68})
        self.assertEqual(self.cell(0, 24, 2).note, 68)
        self.assertEqual(self.st.mod.patterns[0].rows[24][2].effect, 24)
        self.st.undo()
        self.st.undo()
        self.assertEqual(api.compile_song(self.st.song, self.base)[0], before)
        self.assertTrue(any(p['row'] == 24 and p['ch'] == 2 for p in self.st.score_view()['raw_positions']))

    def test_agent_score_edit_shares_history_and_protects_approved_channels(self):
        view = agent.run(self.st, 'read_score', {'pattern': 'a'})
        payload = {'revision': view['revision'], 'edit': {'op': 'note_set', 'pattern': 'a', 'beat': 'chord',
                                                        'note': {'id': 'c', 'fret': 3}}}
        result = agent.run(self.st, 'edit_score', payload)
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(self.cell(0, 0, 1).note, 62)
        self.assertEqual(self.st.song['patterns']['a']['by'], 'you and agent')
        self.st.undo()
        self.assertEqual(self.cell(0, 0, 1).note, 60)
        song = copy.deepcopy(self.st.song)
        song['module']['channels'][1]['approved'] = True
        self.st.close()
        self.path.write_bytes(api.to_yaml(song).encode())
        self.st = gui.State(self.path, headless=True)
        payload['revision'] = self.st.text_sha()
        before = self.path.read_bytes(), len(self.st.history)
        result = agent.run(self.st, 'edit_score', payload)
        self.assertIn('approved', result.get('error', ''))
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)

    def test_roll_resizes_authored_chord_as_one_history_step(self):
        before = len(self.st.history)
        self.edit(op='beat_resize', pattern=0, beat='chord', end_row=6)
        self.assertEqual(len(self.st.history), before + 1)
        self.assertEqual(self.st.song['score']['patterns']['a']['beats'][0]['written']['value'], 8)
        for ch in (0, 1):
            self.assertEqual(self.cell(0, 6, ch).note, NOTE_OFF)
        self.assertEqual(self.st.mod.patterns[0].rows[0][0].effect, 24)
        self.st.undo()
        self.assertEqual(self.st.song['score']['patterns']['a']['beats'][0]['written']['value'], 4)

    def test_tryout_and_export_keep_native_backing_paired_and_refuse_flattening(self):
        from vulturetracker import export
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            api.tryout_song(self.st.song, (0, 1), compiled=self.st.mod)
        self.st.meta['orders'] = [0, 1]
        with self.assertRaises(ValueError):
            self.st.compiled_it()
        result = export.snapshot(self.st.song, self.base, tail=0)
        self.assertGreater(result['frames'], 0)
        self.assertIsNone(result['it'])
        self.assertTrue(result['plan']['events'])
        self.assertEqual(self.path.read_bytes(), before)

    def test_roll_move_preserves_identity_effect_and_history(self):
        self.edit(op='note_move', pattern=0, note='t0', to_row=25, pitch=62)
        moved = next(b for b in self.st.song['score']['patterns']['a']['beats'] if b['id'] == 'triplet0')
        self.assertEqual(moved['notes'][0]['id'], 't0')
        self.assertEqual(moved['at'], [25, 12])
        self.assertEqual(self.cell(0, 25, 1).note, 62)
        self.assertEqual(self.st.mod.patterns[0].rows[0][0].effect, 24)
        self.st.undo()
        self.assertEqual(self.cell(0, 12, 1).note, 60)

    def test_roll_chord_move_preserves_all_notes(self):
        self.edit(op='beat_move', pattern=0, beat='chord', to_row=24)
        moved = next(b for b in self.st.song['score']['patterns']['a']['beats'] if b['id'] == 'chord')
        self.assertEqual([n['id'] for n in moved['notes']], ['e', 'c'])
        self.assertEqual([self.cell(0, 24, ch).note for ch in (0, 1)], [64, 60])
        self.assertEqual(self.st.mod.patterns[0].rows[0][0].effect, 24)
        self.st.undo()
        self.assertEqual(self.cell(0, 0, 1).note, 60)

    def test_native_clipboard_uses_same_transaction(self):
        clipboard = self.st.score_clipboard({'pattern': 'a', 'beats': ['chord'], 'occurrence': 'first',
                                             'revision': self.st.text_sha()})['clipboard']
        self.edit(op='beats_paste', pattern=0, row=24, clipboard=clipboard, occurrence='first')
        beats = self.st.song['score']['patterns']['a']['beats']
        copied = next(b for b in beats if b['at'] == [2, 1])
        self.assertNotEqual(copied['id'], 'chord')
        self.assertEqual([self.cell(0, 24, ch).note for ch in (0, 1)], [64, 60])
        self.assertEqual(self.st.mod.patterns[0].rows[0][0].effect, 24)
        self.st.undo()
        self.assertFalse(any(b['at'] == [2, 1] for b in self.st.song['score']['patterns']['a']['beats']))

    def test_replacement_clipboard_atomic_history_raw_playback_it_and_reopen(self):
        self.test_cross_measure_clipboard_atomic_history_raw_playback_it_and_reopen(replace=True)

    def test_cross_measure_clipboard_atomic_history_raw_playback_it_and_reopen(self, replace=False):
        from vulturetracker import tablature, itreader
        source = score_song()
        for name in ('c', 'd'):
            source['patterns'][name] = dict(rows=48, data='')
            source['orders'].append(name)
            source['score']['order_ids'].append(name)
            source['score']['patterns'][name] = dict(row_step=[1, 12], beats=[])
        if replace:
            source['score']['patterns']['c']['beats'] = [dict(id='old', track='guitar', voice=0,
                at=[7, 2], written=dict(value=8, dots=0, tuplet=[1, 1]), notes=[])]
            source['score']['patterns']['d']['beats'] = [dict(id='old', track='guitar', voice=0,
                at=[0, 1], written=dict(value=8, dots=0, tuplet=[1, 1]), notes=[])]
        self.st.close()
        self.path.write_text('# Preserved comment\n' + api.to_yaml(source), encoding='utf-8')
        self.st = gui.State(self.path, headless=True)
        before = self.path.read_bytes()
        clip = self.st.score_clipboard(dict(revision=self.st.text_sha(), selection=[
            dict(occurrence='first', beats=['tail']), dict(occurrence='second', beats=['head'])]))['clipboard']
        frozen = copy.deepcopy(clip)
        edit = dict(op='beats_paste', pattern=2, row=42, occurrence='c', across=True, clipboard=clip, replace=replace)
        self.edit(**edit)
        saved = self.path.read_bytes()
        self.assertNotEqual(saved, before)
        self.assertEqual(self.st.song['patterns'], source['patterns'])
        self.assertEqual(self.st.song['score']['patterns']['a'], source['score']['patterns']['a'])
        plan = self.st.mod.native_score['plan']
        performed = [e for e in plan['events'] if e['type'] == 'note_on' and e['occurrence'] == 'c']
        self.assertEqual([(e['at'], e['pitch']) for e in performed], [([23, 2], 64)])
        release = next(e for e in plan['events'] if e['type'] == 'note_off' and e['id'] == performed[0]['id'])
        self.assertEqual(release['at'], [25, 2])
        compiled = api.compile_song(self.path)[0]
        reopened_it = itreader.read_it(compiled)[0]
        self.assertEqual(reopened_it.patterns[2].rows[42][0].note, 64)
        self.assertIsNone(reopened_it.patterns[3].rows[0][0].note)
        self.assertEqual(reopened_it.patterns[3].rows[6][0].note, NOTE_OFF)
        reopened = gui.State(self.path, headless=True)
        try:
            self.assertEqual(reopened.mod.native_score['plan'], plan)
        finally:
            reopened.close()
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        self.st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(clip, frozen)

    def test_replacement_later_raw_conflict_refuses_without_history_or_source_change(self):
        self.test_cross_measure_later_raw_conflict_refuses_without_history_or_source_change(replace=True)

    def test_cross_measure_later_raw_conflict_refuses_without_history_or_source_change(self, replace=False):
        source = score_song()
        for name in ('c', 'd'):
            source['patterns'][name] = dict(rows=48, data='')
            source['orders'].append(name); source['score']['order_ids'].append(name)
            source['score']['patterns'][name] = dict(row_step=[1, 12], beats=[])
        if replace:
            source['score']['patterns']['c']['beats'] = [dict(id='old', track='guitar', voice=0,
                at=[7, 2], written=dict(value=8, dots=0, tuplet=[1, 1]), notes=[])]
        source['patterns']['d']['data'] = '00: E-5 01 ... ...\n'
        self.st.close(); self.path.write_text(api.to_yaml(source), encoding='utf-8')
        self.st = gui.State(self.path, headless=True)
        clip = self.st.score_clipboard(dict(revision=self.st.text_sha(), selection=[
            dict(occurrence='first', beats=['tail']), dict(occurrence='second', beats=['head'])]))['clipboard']
        before = (self.path.read_bytes(), list(self.st.history), list(self.st.future), copy.deepcopy(clip))
        with self.assertRaisesRegex((SongError, ValueError), 'raw note/release conflicts'):
            self.edit(op='beats_paste', pattern=2, row=42, occurrence='c', across=True, clipboard=clip, replace=replace)
        self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future), clip), before)

    def test_range_duration_history_native_it_and_atomic_failure(self):
        import numpy as np
        from tests.test_tablature import TestCrossRangeCommands
        from vulturetracker.itreader import read_it
        from vulturetracker.openmpt import LoadedModule
        source,_,groups=TestCrossRangeCommands().fixture();source['score']['ties']=[]
        source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Keep duration comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        request=dict(action='set_duration',track='guitar',voice=0,selection=groups,written=dict(value=8,dots=0,tuplet=[1,1]))
        self.st.score_command(dict(request,revision=self.st.text_sha()))
        saved=self.path.read_bytes();count=len(self.st.history);plan=self.st.mod.native_score['plan']
        self.st.score_command(dict(request,revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),len(self.st.history)),(saved,count))
        data=api.compile_song(self.path)[0];decoded=read_it(data)[0]
        attacks=[e for e in plan['events'] if e['type']=='note_on' and e['occurrence'] in ('oa','ob')]
        for e in attacks:
            off=next(x for x in plan['events'] if x['type']=='note_off' and x['id']==e['id'])
            self.assertEqual(Fraction(*off['at'])-Fraction(*e['at']),1 if e['note']=='low' else Fraction(1,2))
        for p in decoded.patterns[:2]:
            self.assertEqual([r for r,row in enumerate(p.rows) if row[0].note is not None and row[0].note<120],[0,12,24,36])
            self.assertEqual([r for r,row in enumerate(p.rows) if row[0].note==NOTE_OFF],[6,18,30,42])
        for rate in (44100,48000):
            pair=self.st.prepared_playback(rate,whole=True)
            with LoadedModule(pair['backing_it'],rate,1,plan=pair['plan']) as native, LoadedModule(data,rate,1) as it:
                a=np.frombuffer(native.render(rate,oversample=1,max_seconds=4,floats=True),dtype='<f4')
                b=np.frombuffer(it.render(rate,oversample=1,max_seconds=4,floats=True),dtype='<f4')
            # Independent decoder, no native plan: compare settled on/off windows, away from ramp boundaries.
            for start,end in ((.05,.15),(.32,.42),(1.05,1.15),(1.32,1.42),(2.05,2.15),(2.32,2.42)):
                aa=a[int(start*rate)*2:int(end*rate)*2];bb=b[int(start*rate)*2:int(end*rate)*2]
                energy=float(np.mean(aa*aa));actual=float(np.mean(bb*bb))
                self.assertLess(abs(actual-energy),max(energy*.06,1e-9))
            print(f'range duration {rate}: standalone attacks 0/12/24/36, keyoffs6/18/30/42; settled gate windows agree')
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.mod.native_score['plan'],plan)
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        # Off-grid tuplets never publish a partly changed range.
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with self.assertRaises((ValueError,SongError)):
            self.st.score_command(dict(request,written=dict(value=8,dots=0,tuplet=[7,4]),revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        # A late residual collision rolls back after the first pattern's candidate was shortened.
        from vulturetracker.model import Cell
        cell=self.st.mod.patterns[1].rows[6][0]
        self.st.mod.patterns[1].rows[6][0]=Cell(note=70,instrument=1)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        try:
            with self.assertRaises((ValueError,SongError)):
                self.st.score_command(dict(request,revision=self.st.text_sha()))
            self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)
        finally:self.st.mod.patterns[1].rows[6][0]=cell
        self.assertEqual(self.st.song['patterns'],source['patterns'])
        self.assertEqual(self.st.song['score']['patterns']['C'],source['score']['patterns']['C'])

    def test_range_duration_boundary_rest_tick_playback_it_history_and_refusal(self):
        import numpy as np
        from tests.test_tablature_page import TestTablaturePage
        from vulturetracker.itreader import read_it
        from vulturetracker.openmpt import LoadedModule
        source = TestTablaturePage.duration_boundary_song()
        source['samples'][1]['file'] = 'tone.wav'
        source['patterns']['C']['data'] = '00: ... .. ... X40\n'
        selection = [dict(occurrence='bar3', beats=['rest_copy_visit0_beat3']),
                     dict(occurrence='bar4', beats=['copy_visit1_beat0'])]
        for fit in (False, True):
            for value in (32, 8):
                with self.subTest(fit=fit, value=value):
                    self.st.close()
                    self.path.write_bytes(('# Preserve boundary source comment\n' + api.to_yaml(source)).encode())
                    self.st = gui.State(self.path, headless=True)
                    self.assertFalse(self.st.error, self.st.error)
                    original = self.path.read_bytes()
                    count = len(self.st.history)
                    request = dict(action='set_duration', track='guitar', voice=0, selection=selection,
                                   written=dict(value=value, dots=0, tuplet=[1, 1]),
                                   **({'fit': 'tg_duration'} if fit else {}))
                    result = self.st.score_command(dict(request, revision=self.st.text_sha()))
                    saved = self.path.read_bytes()
                    self.assertEqual(len(self.st.history), count + 1)
                    self.assertEqual(self.st.song['patterns'], source['patterns'])
                    self.assertEqual(self.st.song['score']['patterns']['C'], source['score']['patterns']['C'])
                    self.assertEqual(self.st.song['score']['patterns']['F'], source['score']['patterns']['F'])
                    rest = next(b for b in self.st.song['score']['patterns']['G']['beats'] if b['id'] == selection[0]['beats'][0])
                    self.assertEqual(rest['written']['value'], 16 if value == 8 else 32)
                    self.assertEqual(result['kept_durations'], [dict(occurrence='bar3', beat=rest['id'],
                        written=dict(value=16, dots=0, tuplet=[1, 1]), reason='bar_end')] if value == 8 else [])
                    plan = self.st.mod.native_score['plan']
                    onset = next(e for e in plan['events'] if e['type'] == 'note_on' and e['occurrence'] == 'bar4'
                                 and e['note'] == 'copy_visit1_note0')
                    release = next(e for e in plan['events'] if e['type'] == 'note_off' and e['id'] == onset['id'])
                    self.assertEqual(onset['at'], [12, 1])
                    self.assertEqual(Fraction(*release['at']) - Fraction(*onset['at']), Fraction(4, value))
                    data = api.compile_song(self.path)[0]
                    decoded = read_it(data)[0]
                    self.assertEqual(decoded.patterns[3].rows[0][3].note, 55)
                    if value == 32:
                        # Three ticks from the bar start is row 1 + tick 1 at speed 2, without regridding.
                        self.assertEqual([len(p.rows) for p in decoded.patterns], [48] * 4)
                        off = decoded.patterns[3].rows[1][3]
                        self.assertEqual((off.note, off.effect, off.param), (NOTE_OFF, 19, 0xD1))
                    if value == 32 and not fit:
                        for rate in (44100, 48000):
                            pair = self.st.prepared_playback(rate, whole=True)
                            with LoadedModule(pair['backing_it'], rate, 1, plan=pair['plan']) as native, LoadedModule(data, rate, 1) as it:
                                a = np.frombuffer(native.render(rate, oversample=1, max_seconds=8.3, floats=True), dtype='<f4')
                                b = np.frombuffer(it.render(rate, oversample=1, max_seconds=8.3, floats=True), dtype='<f4')
                            for start, end in ((8.02, 8.05), (8.14, 8.20)):
                                aa = a[int(start * rate) * 2:int(end * rate) * 2]
                                bb = b[int(start * rate) * 2:int(end * rate) * 2]
                                energy, actual = float(np.mean(aa * aa)), float(np.mean(bb * bb))
                                self.assertLess(abs(actual - energy), max(energy * .06, 1e-9))
                            print(f'boundary duration {rate}: standalone bar4 attack 0, keyoff row1 SD1; settled gate windows agree')
                    reopened = gui.State(self.path, headless=True)
                    try:
                        self.assertEqual(reopened.mod.native_score['plan'], plan)
                    finally:
                        reopened.close()
                    self.st.undo()
                    self.assertEqual(self.path.read_bytes(), original)
                    self.st.undo(redo=True)
                    self.assertEqual(self.path.read_bytes(), saved)
                    # A sixty-fourth needs 1.5 ticks here: never round it or publish a partial edit.
                    before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
                    with self.assertRaises((ValueError, SongError)):
                        self.st.score_command(dict(request, written=dict(value=64, dots=0, tuplet=[1, 1]),
                                                   revision=self.st.text_sha()))
                    self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)

        # Row-dependent slides cannot be preserved by the exact export subdivision used for pan.
        self.st.close()
        source['patterns']['C2']['data'] = '00: ... .. ... ...\n01: ' + '... .. ... ... | ' * 3 + '... .. ... D01\n'
        self.path.write_bytes(api.to_yaml(source).encode())
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
        with self.assertRaisesRegex((ValueError, SongError), 'conflicting effect'):
            self.st.score_command(dict(action='set_duration', track='guitar', voice=0, selection=selection,
                written=dict(value=32, dots=0, tuplet=[1, 1]), revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)

    def test_tied_duration_history_native_it_and_atomic_failure(self):
        import numpy as np
        from tests.test_tablature_page import TestTablaturePage
        from vulturetracker.itreader import read_it
        from vulturetracker.openmpt import LoadedModule
        source = TestTablaturePage.tied_duration_song()
        source['samples'][1]['file'] = 'tone.wav'
        source['samples'][1]['loop'] = dict(start=0, end=1024)
        source['patterns']['C']['data'] = '00: ... .. ... X40\n'
        peer = source['score']['patterns']['F']['beats'][-1]
        cases = [('tail shorter', 'tail', 8, 0, [1, 1], Fraction(1, 2)),
                 ('tail tick', 'tail', 32, 0, [1, 1], Fraction(1, 8)),
                 ('tail longer', 'tail', 2, 0, [1, 1], Fraction(2)),
                 ('tail dotted', 'tail', 4, 1, [1, 1], Fraction(3, 2)),
                 ('tail triplet', 'tail', 4, 0, [3, 2], Fraction(2, 3)),
                 ('head shorter', 'head', 8, 0, [1, 1], Fraction(1, 2)),
                 ('range shorter', 'range', 8, 0, [1, 1], Fraction(1, 2))]
        for fit in (False, True):
            for label, target, value, dots, tuplet, duration in cases:
                with self.subTest(case=label, fit=fit):
                    self.st.close()
                    self.path.write_bytes(('# Keep tied source comment\n' + api.to_yaml(source)).encode())
                    self.st = gui.State(self.path, headless=True)
                    self.assertFalse(self.st.error, self.st.error)
                    original, count = self.path.read_bytes(), len(self.st.history)
                    written = dict(value=value, dots=dots, tuplet=tuplet)
                    if target == 'range':
                        request = dict(action='set_duration', track='guitar', voice=0, written=written,
                            selection=[dict(occurrence='bar1', beats=['beat3']),
                                       dict(occurrence='bar2', beats=['beat0', 'lower'])])
                    else:
                        pattern, index, occurrence = ('F', 0, 'bar2') if target == 'tail' else ('C', 3, 'bar1')
                        beat = copy.deepcopy(source['score']['patterns'][pattern]['beats'][index])
                        beat['written'] = written
                        request = dict(action='place', occurrence=occurrence, beat=beat)
                    if fit:
                        request['fit'] = 'tg_duration'
                    result = self.st.score_command(dict(request, revision=self.st.text_sha()))
                    saved = self.path.read_bytes()
                    self.assertEqual(len(self.st.history), count + 1)
                    self.assertEqual(self.st.song['patterns'], source['patterns'])
                    self.assertEqual(next(b for b in self.st.song['score']['patterns']['F']['beats'] if b['id'] == 'lower'), peer)
                    self.assertEqual(self.st.song['score']['patterns']['G'], source['score']['patterns']['G'])
                    self.assertEqual(self.st.song['score']['patterns']['C2'], source['score']['patterns']['C2'])
                    self.assertEqual(self.st.song['score']['ties'], source['score']['ties'] if target == 'tail' else [])
                    events = self.st.mod.native_score['plan']['events']
                    attacks = [e for e in events if e['type'] == 'note_on']
                    self.assertEqual(len(attacks), 15 if target == 'tail' else 16)
                    head = next(e for e in attacks if e['note'] == 'tie_C')
                    release = next(e for e in events if e['type'] == 'note_off' and e['id'] == head['id'])
                    self.assertEqual(head['at'], [3, 1])
                    self.assertEqual(Fraction(*release['at']), 4 + duration if target == 'tail' else 3 + duration)
                    data = api.compile_song(self.path)[0]
                    decoded = read_it(data)[0]
                    self.assertEqual(sum(c.note is not None and c.note < 120 for p in decoded.patterns for row in p.rows for c in row), len(attacks))
                    self.assertEqual(decoded.patterns[0].rows[36][0].note, 64)
                    self.assertEqual(decoded.patterns[1].rows[0][0].note, None if target == 'tail' else 64)
                    if value == 32:
                        off = decoded.patterns[1].rows[1][0]
                        self.assertEqual((off.note, off.effect, off.param), (NOTE_OFF, 19, 0xD1))
                    for rate in (44100, 48000):
                        prepared = self.st.prepared_playback(rate, whole=True)
                        self.assertEqual([{k: v for k, v in e.items() if k != 'frame'} for e in prepared['plan']['events']],
                                         [{k: v for k, v in e.items() if k != 'frame'} for e in events])
                        if label == 'tail shorter' and not fit:
                            with LoadedModule(prepared['backing_it'], rate, 1, plan=prepared['plan']) as native, LoadedModule(data, rate, 1) as it:
                                a = np.frombuffer(native.render(rate, oversample=1, max_seconds=3.2, floats=True), dtype='<f4')
                                b = np.frombuffer(it.render(rate, oversample=1, max_seconds=3.2, floats=True), dtype='<f4')
                            for start, end in ((2.60, 2.64), (2.70, 2.74), (3.08, 3.12)):
                                aa, bb = a[int(start * rate) * 2:int(end * rate) * 2], b[int(start * rate) * 2:int(end * rate) * 2]
                                energy, actual = float(np.mean(aa * aa)), float(np.mean(bb * bb))
                                self.assertLess(abs(actual - energy), max(energy * .06, 1e-9))
                            print(f'tied duration {rate}: one sustained attack across bar; native/standalone gate windows agree')
                    reopened = gui.State(self.path, headless=True)
                    try:
                        self.assertEqual(reopened.mod.native_score['plan'], self.st.mod.native_score['plan'])
                    finally:
                        reopened.close()
                    self.st.undo()
                    self.assertEqual(self.path.read_bytes(), original)
                    self.st.undo(redo=True)
                    self.assertEqual(self.path.read_bytes(), saved)
                    # Unsupported sub-tick sounding endpoints must not partially change a tie or history.
                    invalid = copy.deepcopy(next(b for b in self.st.song['score']['patterns']['F']['beats'] if b['id'] == 'beat0'))
                    invalid['written'] = dict(value=64, dots=0, tuplet=[1, 1])
                    before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
                    with self.assertRaises((ValueError, SongError)):
                        self.st.score_command(dict(action='place', occurrence='bar2', beat=invalid, revision=self.st.text_sha()))
                    self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)

    def test_tied_duration_fit_moves_continuations_without_reattack(self):
        from tests.test_tablature_page import TestTablaturePage
        from vulturetracker.itreader import read_it
        source = TestTablaturePage.four_bar_song()
        source['samples'][1]['file'] = 'tone.wav'
        beats = source['score']['patterns']['C']['beats']
        for i in range(3):
            beats[i]['notes'] = [dict(id=f'sustain{i}', pitch=64, string=1, fret=0, velocity=95)]
        beats[3]['notes'] = []
        source['score']['ties'] = [dict(**{'from': dict(occurrence='bar1', note=f'sustain{i}')},
                                       to=dict(occurrence='bar1', note=f'sustain{i + 1}')) for i in range(2)]
        self.st.close()
        self.path.write_bytes(('# Keep Fit source comment\n' + api.to_yaml(source)).encode())
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        original = self.path.read_bytes()
        requested = copy.deepcopy(beats[0])
        requested['written']['value'] = 2
        result = self.st.score_command(dict(action='place', occurrence='bar1', beat=requested,
                                            fit='tg_duration', revision=self.st.text_sha()))
        self.assertEqual(result['removed_ties'], [])
        actual = {b['id']: b for b in self.st.song['score']['patterns']['C']['beats']}
        self.assertEqual([actual[f'beat{i}']['at'] for i in range(3)], [[0, 1], [2, 1], [3, 1]])
        self.assertEqual(self.st.song['score']['ties'], source['score']['ties'])
        events = self.st.mod.native_score['plan']['events']
        attacks = [e for e in events if e['type'] == 'note_on' and e['occurrence'] == 'bar1']
        self.assertEqual(len(attacks), 1)
        release = next(e for e in events if e['type'] == 'note_off' and e['id'] == attacks[0]['id'])
        self.assertEqual(release['at'], [4, 1])
        decoded = read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note is not None and c.note < 120 for row in decoded.patterns[0].rows for c in row), 1)
        self.assertEqual(len(self.st.history), 1)
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), original)

    def test_everyday_rhythm_sequence_selection_history_playback_and_it(self):
        from tests.test_tablature_page import TestTablaturePage
        from vulturetracker.itreader import read_it
        source = TestTablaturePage.everyday_rhythm_song()
        source['samples'][1]['file'] = 'tone.wav'
        peer = source['score']['patterns']['C']['beats'][-1]
        for fit in (False, True):
            with self.subTest(fit=fit):
                self.st.close()
                self.path.write_bytes(('# Keep rhythm source comment\n' + api.to_yaml(source)).encode())
                self.st = gui.State(self.path, headless=True)
                self.assertFalse(self.st.error, self.st.error)
                original = self.path.read_bytes()
                selection = [dict(occurrence=occurrence, beats=[b['id'] for b in source['score']['patterns'][pattern]['beats']])
                             for occurrence, pattern in (('bar1', 'C'), ('bar2', 'F'))]
                checkpoints = []
                for value, dots, tuplet, duration, selected_count in (
                        (4, 0, [1, 1], Fraction(1), 9), (8, 0, [1, 1], Fraction(1, 2), 17),
                        (8, 1, [1, 1], Fraction(3, 4), None), (8, 1, [3, 2], Fraction(1, 2), None)):
                    request = dict(action='set_duration', track='guitar', voice=0, selection=selection,
                                   written=dict(value=value, dots=dots, tuplet=tuplet))
                    if fit:
                        request['fit'] = 'tg_duration'
                    count = len(self.st.history)
                    result = self.st.score_command(dict(request, revision=self.st.text_sha()))
                    self.assertEqual(len(self.st.history), count + 1)
                    selection = result['selection']['range']
                    if selected_count:
                        self.assertEqual(sum(len(group['beats']) for group in selection), selected_count)
                    if value == 4:
                        self.assertEqual(len(result['consumed_rests']), 8)
                    self.assertEqual(next(b for b in self.st.song['score']['patterns']['C']['beats'] if b['id'] == 'lower'), peer)
                    self.assertEqual(self.st.song['patterns'], source['patterns'])
                    for name in ('G', 'C2'):
                        self.assertEqual(self.st.song['score']['patterns'][name], source['score']['patterns'][name])
                    events = self.st.mod.native_score['plan']['events']
                    attacks = [e for e in events if e['type'] == 'note_on']
                    self.assertEqual(len(attacks), 16)
                    for onset in attacks:
                        if onset['occurrence'] not in ('bar1', 'bar2') or onset['voice'] != 0:
                            continue
                        release = next(e for e in events if e['type'] == 'note_off' and e['id'] == onset['id'])
                        self.assertEqual(Fraction(*release['at']) - Fraction(*onset['at']), duration)
                    decoded = read_it(api.compile_song(self.path)[0])[0]
                    self.assertEqual(sum(c.note is not None and c.note < 120 for p in decoded.patterns for row in p.rows for c in row), 16)
                    clip = self.st.score_clipboard(dict(selection=selection, revision=self.st.text_sha()))['clipboard']
                    self.assertEqual(sum(len(b['notes']) for b in clip['beats']), 9)
                    checkpoints.append(self.path.read_bytes())
                result = self.st.score_command(dict(action='set_expression', track='guitar', voice=0,
                    selection=selection, changes=dict(velocity=63), revision=self.st.text_sha()))
                selection = result['selection']['range']
                clip = self.st.score_clipboard(dict(selection=selection, revision=self.st.text_sha()))['clipboard']
                self.assertTrue(all(n['velocity'] == (63 if b.get('voice', 0) == 0 else 95)
                                    for b in clip['beats'] for n in b['notes']))
                self.assertEqual(next(b for b in self.st.song['score']['patterns']['C']['beats'] if b['id'] == 'lower'), peer)
                plan = self.st.mod.native_score['plan']
                for rate in (44100, 48000):
                    events = self.st.prepared_playback(rate, whole=True)['plan']['events']
                    self.assertEqual([(e['type'], e['id'], e['at']) for e in events],
                                     [(e['type'], e['id'], e['at']) for e in plan['events']])
                reopened = gui.State(self.path, headless=True)
                try:
                    self.assertEqual(reopened.mod.native_score['plan'], plan)
                finally:
                    reopened.close()
                saved = self.path.read_bytes()
                self.st.undo()
                self.assertEqual(self.path.read_bytes(), checkpoints[-1])
                self.st.undo(redo=True)
                self.assertEqual(self.path.read_bytes(), saved)
                for expected in [*reversed(checkpoints), original]:
                    self.st.undo()
                    self.assertEqual(self.path.read_bytes(), expected)
                # A full bar and its final note cannot fit the requested growth; both modes preserve history/redo.
                for occurrence, beat, reason in (('bar4', 'beat0', 'no_space'), ('bar4', 'beat3', 'bar_end')):
                    for bounded_fit in (False, True):
                        request = dict(action='set_duration', occurrence=occurrence, track='guitar', voice=0,
                            beats=[beat], written=dict(value=2, dots=0, tuplet=[1, 1]))
                        if bounded_fit:
                            request['fit'] = 'tg_duration'
                        before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
                        result = self.st.score_command(dict(request, revision=self.st.text_sha()))
                        self.assertEqual(result['kept_durations'][0]['reason'], reason)
                        self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)

    def test_everyday_rhythm_late_raw_collision_stays_atomic(self):
        from tests.test_tablature_page import TestTablaturePage
        source = TestTablaturePage.everyday_rhythm_song()
        source['samples'][1]['file'] = 'tone.wav'
        # This raw attack lies in the original rest after bar2's first note, but inside its requested longer span.
        source['patterns']['F']['data'] = ''.join(f'{row:02d}: ... .. ... ...\n' for row in range(9)) + \
            '09: ' + '... .. ... ... | ' * 3 + 'C-5 01 ... ...\n'
        self.st.close()
        self.path.write_bytes(('# Preserve collision source\n' + api.to_yaml(source)).encode())
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        selection = [dict(occurrence=occurrence, beats=[b['id'] for b in source['score']['patterns'][pattern]['beats']])
                     for occurrence, pattern in (('bar1', 'C'), ('bar2', 'F'))]
        for fit in (False, True):
            request = dict(action='set_duration', track='guitar', voice=0, selection=selection,
                written=dict(value=4, dots=0, tuplet=[1, 1]))
            if fit:
                request['fit'] = 'tg_duration'
            before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
            with self.assertRaisesRegex((ValueError, SongError), 'raw|residual'):
                self.st.score_command(dict(request, revision=self.st.text_sha()))
            self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)

    def test_everyday_rhythm_automatic_free_gap_peer_history_and_it(self):
        from tests.test_tablature_page import TestTablaturePage
        from vulturetracker.itreader import read_it
        source = TestTablaturePage.everyday_rhythm_song()
        source['samples'][1]['file'] = 'tone.wav'
        self.st.close()
        self.path.write_bytes(('# Keep implicit gap source\n' + api.to_yaml(source)).encode())
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        original = self.path.read_bytes()
        result = self.st.score_command(dict(action='set_duration', occurrence='bar3', track='guitar', voice=0,
            beats=['beat0'], written=dict(value=4, dots=2, tuplet=[1, 1]), fit='tg_duration', revision=self.st.text_sha()))
        self.assertEqual(result['selection']['beats'], ['beat0'])
        self.assertTrue(result['automatic_free'])
        self.assertEqual(self.st.song['patterns'], source['patterns'])
        for pattern in ('C', 'F', 'C2'):
            self.assertEqual(self.st.song['score']['patterns'][pattern], source['score']['patterns'][pattern])
        beats = {b['id']: b for b in self.st.song['score']['patterns']['G']['beats']}
        self.assertEqual(beats['peer-rest'], source['score']['patterns']['G']['beats'][-1])
        self.assertEqual(beats['beat1']['at'], [7, 4])
        self.assertEqual(beats['beat1']['written'], dict(value=4, dots=0, tuplet=[1, 1]))
        self.assertEqual(beats['beat3']['at'], [11, 4])
        self.assertEqual(len(self.st.history), 1)
        events = self.st.mod.native_score['plan']['events']
        attacks = [e for e in events if e['type'] == 'note_on' and e['occurrence'] == 'bar3']
        self.assertEqual([(e['at'], e['pitch']) for e in attacks], [([8, 1], 55), ([39, 4], 59), ([43, 4], 59)])
        self.assertEqual([next(e['at'] for e in events if e['type'] == 'note_off' and e['id'] == onset['id'])
                          for onset in attacks], [[39, 4], [43, 4], [47, 4]])
        decoded = read_it(api.compile_song(self.path)[0])[0]
        actual = [(r, ch, c.note) for r, row in enumerate(decoded.patterns[2].rows) for ch, c in enumerate(row)
                  if c.note is not None and c.note < 120]
        self.assertEqual(actual, [(0, 2, 55), (21, 1, 59), (33, 1, 59)])
        self.assertEqual(decoded.patterns[2].rows[45][1].note, NOTE_OFF)
        saved = self.path.read_bytes()
        reopened = gui.State(self.path, headless=True)
        try:
            self.assertEqual(reopened.mod.native_score['plan'], self.st.mod.native_score['plan'])
        finally:
            reopened.close()
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), original)
        self.st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_range_expression_history_native_it_and_atomic_failure(self):
        from tests.test_tablature import TestCrossRangeCommands
        from vulturetracker.itreader import read_it
        source,_,groups=TestCrossRangeCommands().fixture()
        source['samples'][1]['file']='tone.wav'
        source['score']['ties']=[]
        self.st.close();self.path.write_text('# Keep comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        request=dict(action='set_expression',track='guitar',selection=groups)
        peer_before=[e for e in self.st.mod.native_score['plan']['events'] if e.get('id')=='oa/low']
        peer_cell=read_it(api.compile_song(self.path)[0])[0].patterns[0].rows[0][1]
        self.st.score_command(dict(request,changes=dict(velocity=63,palm_mute=True,ghost=True),revision=self.st.text_sha()))
        saved=self.path.read_bytes();history=len(self.st.history)
        self.assertEqual(self.st.song['patterns'],source['patterns'])
        self.assertEqual(self.st.song['score']['patterns']['C'],source['score']['patterns']['C'])
        plan=self.st.mod.native_score['plan'];events=plan['events']
        attacks=[e for e in events if e['type']=='note_on' and e['occurrence'] in ('oa','ob')]
        self.assertEqual([e['velocity'] for e in attacks if e['id']!='oa/low'],[63-16]*8)
        self.assertEqual([e for e in events if e.get('id')=='oa/low'],peer_before)
        module=read_it(api.compile_song(self.path)[0])[0]
        cells=[c for p in module.patterns[:2] for row in p.rows for c in row if c.note is not None and c.note<120]
        self.assertEqual(len(cells),9)
        self.assertEqual({c.volcmd for p in module.patterns[:2] for row in p.rows for c in row[:1] if c.note is not None and c.note<120},{round(47*64/127)})
        self.assertEqual(module.patterns[0].rows[0][1],peer_cell)
        for e in (e for e in attacks if e['id']!='oa/low'):
            off=next(x for x in events if x['type']=='note_off' and x['id']==e['id'])
            self.assertLess(Fraction(*off['at'])-Fraction(*e['at']),1)
        self.st.score_command(dict(request,changes=dict(velocity=63,palm_mute=True,ghost=True),revision=self.st.text_sha()))
        self.assertEqual(len(self.st.history),history);self.assertEqual(self.path.read_bytes(),saved)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with self.assertRaisesRegex((ValueError,SongError),'velocity'):
            self.st.score_command(dict(request,changes=dict(velocity=None),revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.mod.native_score['plan'],plan)
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        # A missing velocity in the later pattern makes a whole-range dynamic fail, not default to95.
        source['score']['patterns']['B']['beats'][2]['notes'][0].pop('velocity')
        source['score']['patterns']['B']['beats'][2]['notes'][0].pop('accent')
        self.st.close();self.path.write_text(api.to_yaml(source),encoding='utf-8');self.st=gui.State(self.path,headless=True)
        before=self.path.read_bytes(),list(self.st.history)
        with self.assertRaisesRegex((ValueError,SongError),'velocity'):
            self.st.score_command(dict(request,changes=dict(heavy_accent=True),revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history)),before)

        tied,_,groups=TestCrossRangeCommands().fixture();tied['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text(api.to_yaml(tied),encoding='utf-8');self.st=gui.State(self.path,headless=True)
        self.st.score_command(dict(request,changes=dict(velocity=47,staccato=True),revision=self.st.text_sha()))
        self.assertEqual(self.st.song['score']['ties'],tied['score']['ties'])
        self.assertEqual(len([e for e in self.st.mod.native_score['plan']['events']
                             if e['type']=='note_on' and e['occurrence'] in ('oa','ob')]),8)
        self.assertEqual(len([c for p in read_it(api.compile_song(self.path)[0])[0].patterns[:2]
                             for row in p.rows for c in row if c.note is not None and c.note<120]),8)

    def test_range_pitch_history_audio_it_and_reopen(self):
        from tests.test_tablature import TestCrossRangeCommands
        from vulturetracker.itreader import read_it
        from vulturetracker.openmpt import LoadedModule
        source, _, groups = TestCrossRangeCommands().fixture()
        source['score']['patterns']['A']['beats'][-1]['notes'][0].update(string=3,fret=4)
        source['samples'][1]['file'] = 'tone.wav'
        self.st.close(); self.path.write_text('# Keep comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True)
        self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        request=dict(action='transpose',scope='selection',track='guitar',selection=groups,semitones=2)
        self.st.score_command(dict(request,revision=self.st.text_sha()))
        pitched=self.path.read_bytes()
        plan=copy.deepcopy(self.st.mod.native_score['plan'])
        standalone=api.compile_song(self.path)[0]
        pairs={rate:self.st.prepared_playback(rate,whole=True) for rate in (44100,48000)}
        module=read_it(standalone)[0]
        attacks=[(pi,ri,ci,c.note) for pi,p in enumerate(module.patterns) for ri,row in enumerate(p.rows)
                 for ci,c in enumerate(row) if c.note is not None and c.note<120]
        self.assertEqual(len(attacks),16)
        self.assertEqual([p for pi,ri,ci,p in attacks if pi==0],[66,61,67,68,66])
        self.st.score_command(dict(action='shift_strings',track='guitar',selection=groups,direction=1,revision=self.st.text_sha()))
        shifted=self.path.read_bytes()
        # Existing gain/pitch/timing and owned audio channels are byte-for-byte unchanged.
        self.assertEqual(self.st.mod.native_score['plan']['events'],plan['events'])
        self.assertEqual(api.compile_song(self.path)[0],standalone)
        for rate in (44100,48000):
            prepared=pairs[rate]
            actual=self.st.prepared_playback(rate,whole=True)
            with LoadedModule(prepared['backing_it'],rate,1,plan=prepared['plan']) as before, LoadedModule(actual['backing_it'],rate,1,plan=actual['plan']) as after:
                self.assertEqual(before.render(rate,oversample=1,max_seconds=8),after.render(rate,oversample=1,max_seconds=8))
            # Standalone decoder intentionally receives no native plan.
            with LoadedModule(standalone,rate,1) as decoded:
                self.assertGreater(len(decoded.render(rate,oversample=1,max_seconds=8)),rate)
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.mod.native_score['plan']['events'],plan['events'])
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),pitched)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),shifted)
        self.st.undo();self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        source['patterns']['B']['approved']=True
        self.st.close();self.path.write_text(api.to_yaml(source),encoding='utf-8');self.st=gui.State(self.path,headless=True)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with self.assertRaisesRegex(ValueError,'approved'):self.st.score_command(dict(request,revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_semitone_range_history_pattern_and_standalone_it(self):
        from tests.test_tablature import TestCrossRangeCommands
        from vulturetracker.itreader import read_it
        source,_,groups=TestCrossRangeCommands().fixture()
        source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Keep comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        request=dict(action='shift_pitch',track='guitar',voice=0,selection=groups,direction=1)
        self.st.score_command(dict(request,revision=self.st.text_sha()));saved=self.path.read_bytes()
        standalone=api.compile_song(self.path)[0];module=read_it(standalone)[0]
        self.assertEqual([c.note for row in module.patterns[0].rows for c in row if c.note is not None and c.note<120],
                         [65,59,66,67,65])
        self.assertEqual(self.st.song['score']['patterns']['A']['beats'][-1],source['score']['patterns']['A']['beats'][-1])
        plan=copy.deepcopy(self.st.mod.native_score['plan'])
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.mod.native_score['plan'],plan)
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with self.assertRaisesRegex(ValueError,'fret range'):
            self.st.score_command(dict(request,direction=-1,revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_cohort_annotation_transfer_history_it_and_unsafe_stroke(self):
        from tests.test_advanced_rhythm import cohort_rest_song
        from vulturetracker.itreader import read_it
        source=cohort_rest_song(True);source['samples'][1]['file']='tone.wav'
        next(b for b in source['score']['patterns']['A']['beats'] if b['id']=='c').update(
            text='Keep this text',stroke=dict(direction='up',value=4),pick_stroke='up',
            chord=dict(name='Em',first_fret=1,frets=[0,0,0,2,2,0]))
        self.st.close();self.path.write_text('# Preserve transferred metadata\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes();request=dict(action='cut',occurrence='oa',track='guitar',voice=0,beats=['b'])
        self.st.score_command(dict(request,revision=self.st.text_sha()));saved=self.path.read_bytes()
        events={e['id']:e for e in self.st.mod.native_score['plan']['events'] if e['type']=='note_on'}
        self.assertEqual(Fraction(*events['oa/pn1']['at'])-Fraction(*events['oa/c-note']['at']),Fraction(1,8))
        standalone=read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note is not None and c.note<120 for row in standalone.patterns[0].rows for c in row),4)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        b=copy.deepcopy(next(b for b in self.st.song['score']['patterns']['A']['beats'] if b['id']=='c'))
        b['stroke']['value']=16
        self.st.score_edit(dict(op='beat_set',pattern='A',beat=b,revision=self.st.text_sha()))
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with self.assertRaisesRegex(SongError,'stroke attack.*IT tick grid'):
            self.st.score_command(dict(request,revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_annotated_fit_exact_history_pattern_it_and_atomic_rest_guard(self):
        from tests.test_advanced_rhythm import cohort_rest_song
        from vulturetracker.itreader import read_it
        source=cohort_rest_song();source['samples'][1]['file']='tone.wav'
        next(b for b in source['score']['patterns']['A']['beats'] if b['id']=='b').update(
            text='Follow the phrase',stroke=dict(direction='up',value=4),pick_stroke='up',
            chord=dict(name='Em',first_fret=1,frets=[0,0,0,2,2,0]))
        self.st.close();self.path.write_text('# Annotated Fit\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        request=dict(action='set_duration',occurrence='oa',track='guitar',voice=0,beats=['a'],fit='tg_duration')
        for value,dots,row in ((2,0,24),(4,1,18)):
            self.st.score_command(dict(request,written=dict(value=value,dots=dots,tuplet=[1,1]),revision=self.st.text_sha()))
            saved=self.path.read_bytes()
            standalone=read_it(api.compile_song(self.path)[0])[0]
            self.assertEqual(standalone.patterns[0].rows[row][0].note,66)
            position=next(p for p in self.st.pattern_rows(0,'oa')['score_positions'] if p.get('note')=='b-note')
            self.assertEqual(Fraction(*position['local_at'])*12,row);self.assertEqual(position['pitch'],66)
            self.st.undo();self.assertEqual(self.path.read_bytes(),original)
            self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
            self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        rest=copy.deepcopy(next(b for b in self.st.song['score']['patterns']['A']['beats'] if b['id']=='r'))
        rest['text']='Do not discard'
        self.st.score_edit(dict(op='beat_set',pattern='A',beat=rest,revision=self.st.text_sha()))
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with self.assertRaisesRegex(ValueError,'annotated cohort'):
            self.st.score_command(dict(request,written=dict(value=2),revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_cohort_rest_fit_history_pattern_and_it(self):
        from tests.test_advanced_rhythm import cohort_rest_song
        from vulturetracker.itreader import read_it
        source=cohort_rest_song();source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Preserve voice moves\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        cases=[(dict(action='insert_rest',at=[1,1],rest_id='inserted'),[(0,59),(0,64),(12,60),(24,66),(36,68)]),
               (dict(action='set_duration',beats=['a'],fit='tg_duration',written=dict(value=4,dots=1,tuplet=[1,1])),
                [(0,59),(0,64),(12,60),(18,66),(30,68)])]
        for request,expected in cases:
            self.st.score_command(dict(request,occurrence='oa',track='guitar',voice=0,revision=self.st.text_sha()))
            saved=self.path.read_bytes();standalone=read_it(api.compile_song(self.path)[0])[0]
            attacks=sorted((i,c.note) for i,row in enumerate(standalone.patterns[0].rows) for c in row
                           if c.note is not None and c.note<120)
            self.assertEqual(attacks,expected)
            positions=sorted((int(Fraction(*p['local_at'])*12),p['pitch'])
                for p in self.st.pattern_rows(0,'oa')['score_positions'] if p['kind']=='note')
            self.assertEqual(positions,expected)
            self.st.undo();self.assertEqual(self.path.read_bytes(),original)
            self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
            self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        b=copy.deepcopy(next(b for b in self.st.song['score']['patterns']['A']['beats'] if b['id']=='b'));b['notes']=[]
        self.st.score_edit(dict(op='beat_set',pattern='A',beat=b,revision=self.st.text_sha()));rested=self.path.read_bytes()
        self.st.score_command(dict(action='cut',occurrence='oa',track='guitar',voice=0,beats=['b'],revision=self.st.text_sha()))
        cut=self.path.read_bytes();standalone=read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sorted((i,c.note) for i,row in enumerate(standalone.patterns[0].rows) for c in row
                         if c.note is not None and c.note<120),[(0,59),(0,64),(12,60),(12,68)])
        for saved in (rested,original):self.st.undo();self.assertEqual(self.path.read_bytes(),saved)
        for saved in (rested,cut):self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)

    def test_coincident_groups_reopen_history_pattern_playback_it(self):
        from tests.test_advanced_rhythm import free_cohort_song
        from vulturetracker.itreader import read_it
        source=free_cohort_song();source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Keep cohort history\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        edit=dict(action='set_duration',occurrence='oa',track='guitar',voice=1,beats=['peer'],free=True,
                  written=dict(value=4,dots=0,tuplet=[1,1]))
        self.st.score_command(dict(edit,revision=self.st.text_sha()));aligned=self.path.read_bytes()
        self.st.close();self.st=gui.State(self.path,headless=True)
        self.assertFalse(self.st.error,self.st.error)
        self.st.score_command(dict(edit,voice=0,beats=['a'],written=dict(value=8,dots=0,tuplet=[1,1]),
                                  revision=self.st.text_sha()));saved=self.path.read_bytes()
        positions={p['note']:p['local_at'] for p in self.st.pattern_rows(0,'oa')['score_positions'] if p['kind']=='note'}
        self.assertEqual({n:positions[n] for n in ('a-note','b-note','c-note','pn0','pn1')},
                         {'a-note':[0,1],'b-note':[1,2],'c-note':[3,2],'pn0':[0,1],'pn1':[1,1]})
        standalone=read_it(api.compile_song(self.path)[0])[0]
        attacks=sorted((i,c.note) for i,row in enumerate(standalone.patterns[0].rows) for c in row
                       if c.note is not None and c.note<120)
        self.assertEqual(attacks,[(0,59),(0,64),(6,66),(12,60),(18,68)])
        self.assertEqual(sorted(Fraction(*e['at']) for e in self.st.mod.native_score['plan']['events']
                                if e['type']=='note_on' and e['id'].startswith('oa/')),
                         [Fraction(0),Fraction(0),Fraction(1,2),Fraction(1),Fraction(3,2)])
        self.st.undo();self.assertEqual(self.path.read_bytes(),aligned)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),aligned)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with patch.object(api,'compile_song',side_effect=ValueError('cohort atomic refusal')):
            with self.assertRaisesRegex(ValueError,'cohort atomic refusal'):
                self.st.score_command(dict(edit,written=dict(value=2),revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_free_duration_repack_history_pattern_it_and_compile_failure(self):
        from tests.test_tablature import TestPlaceFitCommand
        from vulturetracker.itreader import read_it
        source,_=TestPlaceFitCommand().fixture();source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Preserve Free duration comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        edit=dict(action='set_duration',occurrence='oa',track='guitar',voice=0,beats=['a'],free=True,
                  written=dict(value=8,dots=0,tuplet=[1,1]))
        self.st.score_command(dict(edit,revision=self.st.text_sha()));saved=self.path.read_bytes()
        self.assertEqual(len(self.st.history),1)
        positions={p['note']:p['local_at'] for p in self.st.pattern_rows(0,'oa')['score_positions'] if p['kind']=='note'}
        self.assertEqual({n:positions[n] for n in ('a-note','b-note','c-note')},
                         {'a-note':[0,1],'b-note':[1,2],'c-note':[5,2]})
        standalone=read_it(api.compile_song(self.path)[0])[0]
        attacks=[(i,c.note) for i,row in enumerate(standalone.patterns[0].rows) for c in row if c.note is not None and c.note<120]
        self.assertEqual(attacks,[(0,64),(6,66),(30,68)])
        self.assertEqual([e['at'] for e in self.st.mod.native_score['plan']['events']
                          if e['type']=='note_on' and e['id'].startswith('oa/')],[[0,1],[1,2],[5,2]])
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with patch.object(api,'compile_song',side_effect=ValueError('strict IT Free refusal')):
            with self.assertRaisesRegex(ValueError,'strict IT Free refusal'):
                self.st.score_command(dict(edit,written=dict(value=2),revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_matrix_free_growth_exact_history_pattern_and_standalone_it(self):
        from tests.test_tablature import TestMatrixEntry,beat
        from vulturetracker.itreader import read_it
        source,_=TestMatrixEntry().fixture();source['samples'][1]['file']='tone.wav'
        source['score']['patterns']['A']['beats']=[beat('tail',[3,1],[])]
        self.st.close();self.path.write_text('# Keep free Matrix comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        result=self.st.score_command(dict(action='matrix_entry',occurrence='oa',track='guitar',voice=0,
            at=[37,10],pitch=67,written=dict(value=2),free=True,fit=True,revision=self.st.text_sha()))
        self.assertEqual(self.st.song['patterns']['A']['rows'],60)
        self.assertEqual(result['selection']['at'],[3,1]);self.assertEqual(result['audition'][0]['pitch'],67)
        positions=self.st.pattern_rows(0,'oa')['score_positions']
        self.assertEqual([p['local_at'] for p in positions if p['kind']=='note'],[[3,1]])
        standalone=read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note==67 for p in standalone.patterns for row in p.rows for c in row),1)
        self.assertEqual(len([e for e in self.st.mod.native_score['plan']['events'] if e['type']=='note_on']),1)
        saved=self.path.read_bytes();self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)

    def test_whole_beat_paste_history_pattern_playback_it_and_atomic_failure(self):
        from tests.test_tablature import TestWholeBeatPaste
        from vulturetracker import tablature
        from vulturetracker.itreader import read_it
        source,_=TestWholeBeatPaste().fixture();source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Preserve whole-beat source comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        clip=tablature.capture_score_clipboard(self.st.song,'A',['0b0'],'oa')
        request=dict(op='beats_paste',pattern=1,row=0,occurrence='ob',clipboard=clip,across=True,mode='tg_replace')
        report=self.st.score_edit(dict(request,revision=self.st.text_sha()));saved=self.path.read_bytes()
        self.assertEqual(len(self.st.history),1);self.assertEqual(len(report['selection']['beats']),1)
        plan=self.st.mod.native_score['plan'];attacks=[e for e in plan['events'] if e['type']=='note_on']
        self.assertEqual(len(attacks),15)
        standalone=read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note is not None and c.note<120 for p in standalone.patterns for row in p.rows for c in row),15)
        positions=self.st.pattern_rows(1,'ob')['score_positions']
        at_zero=[p for p in positions if p['kind']=='note' and p['local_at']==[0,1]]
        self.assertEqual(len(at_zero),1);self.assertEqual(at_zero[0]['voice'],0)
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.mod.native_score['plan'],plan)
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with patch.object(api,'compile_song',side_effect=ValueError('strict IT paste refusal')):
            with self.assertRaisesRegex(ValueError,'strict IT paste refusal'):
                self.st.score_edit(dict(request,row=12,revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)

    def test_implicit_clipboard_silence_history_pattern_playback_it_and_atomic_failure(self):
        from tests.test_tablature import TestWholeBeatPaste
        from vulturetracker.itreader import read_it
        source, _ = TestWholeBeatPaste().fixture()
        source['samples'][1]['file'] = 'tone.wav'
        beats = source['score']['patterns']['A']['beats']
        beats[:] = [b for b in beats if b['voice'] == 0 and b['at'] in ([0, 1], [2, 1])]
        beats[-1]['written']['value'] = 2
        self.st.close()
        self.path.write_text('# Preserve implicit silence\n' + api.to_yaml(source), encoding='utf-8')
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        original = self.path.read_bytes()
        copied = self.st.score_clipboard(dict(revision=self.st.text_sha(),
            selection=[dict(occurrence='oa', beats=['0b0', '0b2'])]))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.st.history)
        clip = copied['clipboard']; frozen = copy.deepcopy(clip)
        self.assertEqual(sorted((b['at'], bool(b['notes'])) for b in clip['beats'] + clip['implicit_rests']),
                         [([0, 1], True), ([1, 1], False), ([2, 1], True)])
        request = dict(op='beats_paste', pattern=1, row=0, occurrence='ob',
                       clipboard=clip, across=True, mode='tg_replace')
        self.st.score_edit(dict(request, revision=self.st.text_sha()))
        saved = self.path.read_bytes()
        self.assertEqual(clip, frozen)
        positions = self.st.pattern_rows(1, 'ob')['score_positions']
        self.assertEqual([p['local_at'] for p in positions if p['kind'] == 'note'], [[0, 1], [2, 1]])
        plan = self.st.mod.native_score['plan']
        self.assertEqual(sum(e['type'] == 'note_on' for e in plan['events']), 4)
        standalone = read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note is not None and c.note < 120 for p in standalone.patterns
                             for row in p.rows for c in row), 4)
        reopened = gui.State(self.path, headless=True)
        try: self.assertEqual(reopened.mod.native_score['plan'], plan)
        finally: reopened.close()
        self.st.undo(); self.assertEqual(self.path.read_bytes(), original)
        self.st.undo(redo=True); self.assertEqual(self.path.read_bytes(), saved)
        before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
        with self.assertRaisesRegex(ValueError, 'insufficient room'):
            self.st.score_edit(dict(request, row=36, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)
        self.assertEqual(clip, frozen)

    def test_repeated_pattern_clean_history_playback_pattern_and_standalone_it(self):
        from tests.test_tablature_page import TestTablaturePage
        from vulturetracker.itreader import read_it
        source = TestTablaturePage.fit_song()
        source['samples'][1]['file'] = 'tone.wav'
        self.st.close()
        self.path.write_bytes(('# Preserve repeated pattern\n' + api.to_yaml(source)).encode())
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        original = self.path.read_bytes()
        self.st.score_command(dict(action='clean_beat', track='guitar',
            occurrence='pass-1', beats=['a'], revision=self.st.text_sha()))
        saved = self.path.read_bytes()
        self.assertEqual(len(self.st.history), 1)
        plan = self.st.mod.native_score['plan']
        self.assertEqual([(e['at'], e['pitch']) for e in plan['events'] if e['type']=='note_on'],
                         [([1,1],66),([3,1],68),([5,1],66),([7,1],68),([9,1],66),([11,1],68)])
        self.assertEqual([p['local_at'] for p in self.st.pattern_rows(0, 'pass-1')['score_positions']
                          if p['kind']=='note'], [[1,1],[3,1]])
        standalone = read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note is not None and c.note < 120 for pi in standalone.orders
            if pi < len(standalone.patterns) for row in standalone.patterns[pi].rows for c in row), 6)
        reopened = gui.State(self.path, headless=True)
        try: self.assertEqual(reopened.mod.native_score['plan'], plan)
        finally: reopened.close()
        self.st.undo(); self.assertEqual(self.path.read_bytes(), original)
        self.st.undo(redo=True); self.assertEqual(self.path.read_bytes(), saved)

    def test_matrix_entry_shared_history_pattern_playback_and_it(self):
        from tests.test_tablature import TestMatrixEntry
        from vulturetracker.itreader import read_it
        source,_=TestMatrixEntry().fixture();source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Preserve matrix source comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        original=self.path.read_bytes()
        edit=dict(action='matrix_entry',occurrence='oa',track='guitar',voice=0,at=[27,10],pitch=67,written=dict(value=4))
        self.st.score_command(dict(edit,revision=self.st.text_sha()));saved=self.path.read_bytes()
        plan=self.st.mod.native_score['plan'];attacks=[e for e in plan['events'] if e['type']=='note_on']
        self.assertEqual(len(attacks),1)
        standalone=read_it(api.compile_song(self.path)[0])[0]
        self.assertEqual(sum(c.note==67 for p in standalone.patterns for row in p.rows for c in row),1)
        positions=self.st.pattern_rows(0,'oa')['score_positions']
        self.assertEqual([p['local_at'] for p in positions if p['kind']=='note'],[[2,1]])
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.mod.native_score['plan'],plan)
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        before=self.path.read_bytes(),list(self.st.history),list(self.st.future)
        with patch.object(api,'compile_song',side_effect=ValueError('strict IT test refusal')):
            with self.assertRaisesRegex(ValueError,'strict IT test refusal'):
                self.st.score_command(dict(edit,pitch=69,revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(),list(self.st.history),list(self.st.future)),before)
        self.st.score_command(dict(edit,revision=self.st.text_sha()))
        self.assertFalse([e for e in self.st.mod.native_score['plan']['events'] if e['type']=='note_on'])
        self.st.undo();self.assertEqual(self.path.read_bytes(),saved)
        self.st.undo();self.assertEqual(self.path.read_bytes(),original)
        absent=dict(edit,voice=1,revision=self.st.text_sha())
        self.st.score_command(absent);self.assertEqual(self.path.read_bytes(),original);self.assertFalse(self.st.history)

    def test_stem_group_exact_history_audio_pattern_and_it(self):
        from tests.test_tablature import TestStemGroups
        source,_=TestStemGroups().fixture();source['samples'][1]['file']='tone.wav'
        self.st.close();self.path.write_text('# Preserve comment\n'+api.to_yaml(source),encoding='utf-8')
        self.st=gui.State(self.path,headless=True);self.assertFalse(self.st.error,self.st.error)
        before=self.path.read_bytes();audio=copy.deepcopy(self.st.mod.native_score['plan'])
        standalone=api.compile_song(self.path)[0];pattern=copy.deepcopy(self.st.pattern_rows(0,'oa')['display_rows'])
        edit=dict(action='set_stem',occurrence='oa',track='guitar',beat='b1',stem='down')
        self.st.score_command(dict(edit,revision=self.st.text_sha()));saved=self.path.read_bytes()
        self.assertEqual(api.compile_song(self.path)[0],standalone)
        self.assertEqual(self.st.mod.native_score['plan'],audio)
        self.assertEqual(self.st.pattern_rows(0,'oa')['display_rows'],pattern)
        self.st.score_command(dict(edit,revision=self.st.text_sha()));self.assertEqual(len(self.st.history),1)
        reopened=gui.State(self.path,headless=True)
        try:self.assertEqual(reopened.song,self.st.song)
        finally:reopened.close()
        self.st.undo();self.assertEqual(self.path.read_bytes(),before)
        self.st.undo(redo=True);self.assertEqual(self.path.read_bytes(),saved)
        self.st.undo();self.assertEqual(self.path.read_bytes(),before)

    def test_cross_cut_repeat_history_reopen_plan_it_and_late_failure(self):
        from tests.test_tablature import TestCrossRangeCommands
        from vulturetracker.itreader import read_it
        source, _, groups = TestCrossRangeCommands().fixture()
        source['samples'][1]['file'] = 'tone.wav'
        self.st.close(); self.path.write_text('# Keep this comment\n' + api.to_yaml(source), encoding='utf-8')
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        original = self.path.read_bytes()
        for action in ('cut', 'delete', 'rest', 'repeat'):
            with self.subTest(action=action):
                report = self.st.score_command(dict(action=action, track='guitar', selection=groups, revision=self.st.text_sha()))
                saved = self.path.read_bytes()
                self.assertNotEqual(saved, original)
                self.assertEqual(self.st.song['patterns'], source['patterns'])
                plan = self.st.mod.native_score['plan']
                compiled = read_it(api.compile_song(self.path)[0])[0]
                expected = 16 if action == 'repeat' else 9
                self.assertEqual(len([e for e in plan['events'] if e['type']=='note_on']), expected)
                self.assertEqual(sum(c.note is not None and c.note < 120 for p in compiled.patterns for row in p.rows for c in row), expected)
                reopened = gui.State(self.path, headless=True)
                try: self.assertEqual(reopened.mod.native_score['plan'], plan)
                finally: reopened.close()
                frozen = copy.deepcopy(report.get('clipboard'))
                self.st.undo(); self.assertEqual(self.path.read_bytes(), original)
                self.st.undo(redo=True); self.assertEqual(self.path.read_bytes(), saved)
                self.assertEqual(report.get('clipboard'), frozen)
                self.st.undo(); self.assertEqual(self.path.read_bytes(), original)
        # Native backing accepts this raw note, but the final Repeat overlaps it.
        source['patterns']['D']['data'] = '\n'.join(['... .. ... ...'] * 12 + ['G-5 01 ... ...'])
        source['score']['patterns']['D']['beats'] = []
        self.st.close(); self.path.write_text(api.to_yaml(source), encoding='utf-8')
        self.st = gui.State(self.path, headless=True)
        self.assertFalse(self.st.error, self.st.error)
        before = self.path.read_bytes(), list(self.st.history), list(self.st.future)
        with self.assertRaisesRegex(ValueError, 'raw note'):
            self.st.score_command(dict(action='repeat', track='guitar', selection=groups, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), list(self.st.history), list(self.st.future)), before)

    def test_agent_new_pattern_retains_occurrences_and_score_history(self):
        result = agent.run(self.st, 'new_pattern', {'name': 'c', 'rows': 48, 'insert_at': 2})
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(self.st.song['orders'], ['a', 'b', 'c'])
        self.assertEqual(self.st.song['score']['order_ids'][:2], ['first', 'second'])
        self.assertEqual(self.st.pattern_entry('c')['by'], 'agent')
        result = agent.run(self.st, 'set_orders', {'orders': ['c', 'a', 'b'], 'origins': [2, 0, 1]})
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(self.st.song['score']['order_ids'][1:], ['first', 'second'])
        self.st.undo()
        self.st.undo()
        self.assertEqual(self.st.song['orders'], ['a', 'b'])
        self.assertNotIn('c', self.st.song['patterns'])

    def test_clone_and_channel_move_remap_residual_cells_and_automation(self):
        song = copy.deepcopy(self.st.song)
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = song['score']['patterns']['a']['beats'][:-1]
        song['patterns']['b']['automation'] = [{'target': 'X', 'rows': [0, 4], 'from': 0, 'to': 64}]
        self.st.close()
        self.path.write_bytes(api.to_yaml(song).encode())
        self.st = gui.State(self.path, headless=True)
        self.st.song_edit([{'op': 'pattern_clone', 'src': 'a', 'name': 'a2'},
                           {'op': 'channel_move', 'ch': 0, 'to': 2}])
        for name in ('a', 'a2'):
            pattern = next(p for p in self.st.mod.patterns if p.name == name)
            self.assertEqual((pattern.rows[0][2].note, pattern.rows[0][2].effect), (None, 24))
            self.assertEqual(self.st.song['score']['patterns'][name]['beats'][0]['notes'][0]['pitch'], 64)
            self.assertEqual(pattern.rows[0][0].effect, 0)
        self.assertEqual(self.st.song['patterns']['b']['automation'][0]['channel'], 3)
        self.assertEqual(self.st.mod.patterns[1].rows[0][2].effect, 24)
        self.st.undo()
        self.assertNotIn('a2', self.st.song['patterns'])
        self.assertNotIn('channel', self.st.song['patterns']['b']['automation'][0])

    def test_section_move_keeps_measure_on_its_occurrence(self):
        song = score_song()
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = song['score']['patterns']['a']['beats'][:-1]
        song['score']['measures'] = [{'id': 'bar_a', 'from': {'occurrence': 'first', 'at': [0, 1]},
                                    'to': {'occurrence': 'first', 'at': [4, 1]}, 'meter': [4, 4]}]
        song['sections'] = {'intro': [0, 1]}
        self.st.close()
        self.path.write_bytes(api.to_yaml(song).encode())
        self.st = gui.State(self.path, headless=True)
        self.st.section_edit({'name': 'intro', 'action': 'move', 'to': 2})
        self.assertEqual(self.st.song['orders'], ['b', 'a'])
        self.assertEqual(self.st.song['score']['order_ids'], ['second', 'first'])
        self.assertEqual(self.st.song['score']['measures'][0]['from']['occurrence'], 'first')
        self.st.undo()
        self.assertEqual(self.st.song['score']['order_ids'], ['first', 'second'])

    def test_measure_edit_protects_approved_pattern_and_uses_shared_history(self):
        measure = {'id': 'bar_a', 'from': {'occurrence': 'first', 'at': [0, 1]},
                   'to': {'occurrence': 'first', 'at': [4, 1]}, 'meter': [4, 4]}
        before = len(self.st.history)
        result = agent.run(self.st, 'edit_score', {'revision': self.st.text_sha(),
                           'edit': {'op': 'measure_set', 'measure': measure}})
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(len(self.st.history), before + 1)
        self.assertEqual(self.st.pattern_entry('a')['by'], 'you and agent')
        self.assertNotIn('by', self.st.pattern_entry('b'))
        self.st.undo()
        self.assertEqual(self.st.song['score']['measures'], [])
        song = copy.deepcopy(self.st.song)
        song['patterns']['a']['approved'] = True
        self.st.close()
        self.path.write_bytes(api.to_yaml(song).encode())
        self.st = gui.State(self.path, headless=True)
        before = self.path.read_bytes(), len(self.st.history)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.edit(op='measure_set', measure=measure)
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)

    def test_section_duplicate_clones_score_and_measure(self):
        self.test_section_move_keeps_measure_on_its_occurrence()
        self.st.section_edit({'name': 'intro', 'action': 'duplicate', 'to': 2, 'independent': True})
        clone = self.st.song['orders'][2]
        self.assertIn(clone, self.st.song['score']['patterns'])
        self.assertEqual(len(self.st.song['score']['measures']), 2)
        self.assertEqual(self.st.song['score']['measures'][1]['from']['occurrence'], self.st.song['score']['order_ids'][2])
        pi = self.st.mod.orders[2]
        display = self.st.pattern_rows(pi, self.st.facts['orders'][2]['occurrence'])['display_rows']
        self.assertEqual(parse_cell(display[0][1]).note, 60)


class TestPlaceScoreState(unittest.TestCase):
    setUp = TestTablatureSync.setUp

    def prepare(self):
        from tests.test_tablature import beat, note
        song = copy.deepcopy(self.st.song)
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = [beat('rest', [0, 1], [], 1)]
        self.st._commit('# Keep this source comment.\n' + api.to_yaml(song))
        return dict(action='place', occurrence='first',
                    beat=beat('new-beat', [1, 2], [note('new-note', 64, 1, 0)], 8))

    def test_place_is_one_history_entry_with_exact_undo_redo_and_reopen(self):
        request = self.prepare()
        before, history = self.path.read_bytes(), len(self.st.history)
        result = self.st.score_command(dict(request, revision=self.st.text_sha()))
        after = self.path.read_bytes()
        self.assertEqual(len(self.st.history), history + 1)
        self.assertEqual(result['selection']['at'], [1, 2])
        self.assertNotIn('clipboard', result)
        self.assertTrue(after.startswith(b'# Keep this source comment.\n'))
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), before)
        self.st.undo(redo=True)
        self.assertEqual(self.path.read_bytes(), after)
        self.st.close()
        reopened = gui.State(self.path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song['score'], self.st.song['score'])

    def test_place_stale_approved_guard_write_and_model_failures_are_atomic(self):
        request = self.prepare()
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.st.score_command(dict(request, revision='stale'))
        with self.assertRaisesRegex(RuntimeError, 'guard refused'):
            self.st.score_command(dict(request, revision=self.st.text_sha()),
                                  guard=lambda *_: (_ for _ in ()).throw(RuntimeError('guard refused')))
        with patch.object(self.st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                self.st.score_command(dict(request, revision=self.st.text_sha()))
        bad = copy.deepcopy(request)
        bad['beat']['at'] = [1, 17]
        with self.assertRaisesRegex(ValueError, 'unsupported written subdivision'):
            self.st.score_command(dict(bad, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)
        self.st.song_edit([{'op': 'mark', 'what': 'pattern', 'key': 'a', 'approved': True}])
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)


class TestPlaceFitState(unittest.TestCase):
    setUp = TestTablatureSync.setUp

    def prepare(self, insufficient=False, mode='tg_duration', length=Fraction(2)):
        from tests.test_tablature import TestPlaceFitCommand
        helper = TestPlaceFitCommand()
        source, _ = helper.fixture(insufficient)
        song = copy.deepcopy(self.st.song)
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = source['score']['patterns']['A']['beats']
        self.st._commit('# Preserve block YAML and comments.\n' + api.to_yaml(song))
        request = helper.request(source, mode, length)
        request['occurrence'] = 'first'
        return request

    def test_shift_and_insertion_fallback_have_one_exact_undo(self):
        for insufficient in (False, True):
            request = self.prepare(insufficient, 'tg_insert', Fraction(5, 2) if insufficient else Fraction(2))
            before, count = self.path.read_bytes(), len(self.st.history)
            result = self.st.score_command(dict(request, revision=self.st.text_sha()))
            self.assertEqual(result['fit']['outcome'], 'old_duration' if insufficient else 'shifted')
            self.assertEqual(len(self.st.history), count + 1)
            after = self.path.read_bytes()
            self.st.undo()
            self.assertEqual(self.path.read_bytes(), before)
            self.st.undo(redo=True)
            self.assertEqual(self.path.read_bytes(), after)

    def test_duration_noop_preserves_block_yaml_history_and_redo(self):
        request = self.prepare(True, 'tg_duration', Fraction(5, 2))
        # Leave a redo branch, while restoring the hand-written block layout.
        prior = self.path.read_bytes()
        modified = copy.deepcopy(self.st.song)
        modified['module']['title'] = 'temporary'
        self.st._commit(api.to_yaml(modified))
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), prior)
        before = self.path.read_bytes(), copy.deepcopy(self.st.history), copy.deepcopy(self.st.future), self.st.text_sha()
        with patch.object(self.st, '_write_step', side_effect=AssertionError('no-op must not write')):
            result = self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual(result['fit']['outcome'], 'unchanged')
        self.assertEqual(result['revision'], before[-1])
        self.assertEqual((self.path.read_bytes(), self.st.history, self.st.future, self.st.text_sha()), before)

    def test_fit_stale_guard_write_and_approval_failures_are_atomic(self):
        request = self.prepare()
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.st.score_command(dict(request, revision='stale'))
        with self.assertRaisesRegex(RuntimeError, 'guard refused'):
            self.st.score_command(dict(request, revision=self.st.text_sha()),
                                  guard=lambda *_: (_ for _ in ()).throw(RuntimeError('guard refused')))
        with patch.object(self.st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)
        self.st.song_edit([dict(op='mark', what='pattern', key='a', approved=True)])
        before = self.path.read_bytes(), len(self.st.history)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history)), before)


class TestPlacePartialFitState(unittest.TestCase):
    setUp = TestTablatureSync.setUp
    prepare = TestPlaceFitState.prepare

    def test_partial_fit_has_one_history_entry_exact_undo_redo_and_reopen(self):
        from vulturetracker import tablature as tab
        for trailing in (False, True):
            for mode in ('tg_duration', 'tg_insert'):
                with self.subTest(trailing=trailing, mode=mode):
                    request = self.prepare(trailing, mode, Fraction(3, 2))
                    before, count = self.path.read_bytes(), len(self.st.history)
                    result = self.st.score_command(dict(request, revision=self.st.text_sha()))
                    self.assertEqual(result['fit']['outcome'], 'shifted')
                    self.assertEqual(len(self.st.history), count + 1)
                    after = self.path.read_bytes()
                    self.assertTrue(after.startswith(b'# Preserve block YAML and comments.\n'))
                    beats = {b['id']: b for b in self.st.song['score']['patterns']['a']['beats']}
                    self.assertNotIn('r', beats)
                    self.assertEqual(tab.duration_quarters(beats['b']['written']),
                                     1 if trailing else Fraction(3, 2))
                    self.assertEqual(beats['c']['at'], [5, 2] if trailing else [3, 1])
                    self.st.undo()
                    self.assertEqual(self.path.read_bytes(), before)
                    self.st.undo(redo=True)
                    self.assertEqual(self.path.read_bytes(), after)
        expected = copy.deepcopy(self.st.song)
        self.st.close()
        reopened = gui.State(self.path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song, expected)

    def test_partial_stale_peer_guard_write_and_approval_failures_are_atomic(self):
        from tests.test_tablature import beat, note
        request = self.prepare(length=Fraction(3, 2))
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.st.score_command(dict(request, revision='stale'))
        with self.assertRaisesRegex(RuntimeError, 'guard refused'):
            self.st.score_command(dict(request, revision=self.st.text_sha()),
                                  guard=lambda *_: (_ for _ in ()).throw(RuntimeError('guard refused')))
        with patch.object(self.st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)
        peer_song = copy.deepcopy(self.st.song)
        peer_song['score']['patterns']['a']['beats'].append(
            beat('peer', [3, 2], [note('peer-note', 59, 2, 0)], 8, voice=1))
        self.st._commit(api.to_yaml(peer_song))
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        peer = copy.deepcopy(peer_song['score']['patterns']['a']['beats'][-1])
        result = self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual(result['fit']['outcome'], 'shifted')
        self.assertEqual(next(b for b in self.st.song['score']['patterns']['a']['beats'] if b['id'] == 'peer'), peer)
        saved = self.path.read_bytes()
        self.assertEqual(len(self.st.history), before[1] + 1)
        self.st.undo()
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)
        self.st.undo(redo=True); self.assertEqual(self.path.read_bytes(), saved)
        request = self.prepare(length=Fraction(3, 2))
        self.st.song_edit([dict(op='mark', what='pattern', key='a', approved=True)])
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)


class TestPlacePeerFitState(unittest.TestCase):
    setUp = TestTablatureSync.setUp

    def prepare(self, mode='tg_duration'):
        from tests.test_tablature import TestPlacePeerFitCommand
        helper = TestPlacePeerFitCommand()
        source, _, length = helper.fixture()
        song = copy.deepcopy(self.st.song)
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = source['score']['patterns']['A']['beats']
        self.st._commit('# Peer identities must survive.\n' + api.to_yaml(song))
        request = helper.request(source, mode, length)
        request['occurrence'] = 'first'
        return request

    def test_both_peer_modes_preserve_records_with_exact_undo_redo_and_reopen(self):
        for mode in ('tg_duration', 'tg_insert'):
            with self.subTest(mode=mode):
                request = self.prepare(mode)
                before, count = self.path.read_bytes(), len(self.st.history)
                peers = {b['id']: copy.deepcopy(b) for b in self.st.song['score']['patterns']['a']['beats']
                         if b.get('voice', 0) == 1}
                result = self.st.score_command(dict(request, revision=self.st.text_sha()))
                self.assertEqual(result['fit']['outcome'], 'shifted')
                self.assertEqual(len(self.st.history), count + 1)
                after = self.path.read_bytes()
                self.assertTrue(after.startswith(b'# Peer identities must survive.\n'))
                records = {b['id']: b for b in self.st.song['score']['patterns']['a']['beats']}
                self.assertEqual({key: records[key] for key in peers}, peers)
                self.assertEqual(records['c']['at'], [5, 2] if mode == 'tg_duration' else [3, 1])
                self.st.undo()
                self.assertEqual(self.path.read_bytes(), before)
                self.st.undo(redo=True)
                self.assertEqual(self.path.read_bytes(), after)
        expected = copy.deepcopy(self.st.song)
        self.st.close()
        reopened = gui.State(self.path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song, expected)

    def test_peer_stale_annotation_guard_write_and_approval_failures_are_atomic(self):
        request = self.prepare()
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.st.score_command(dict(request, revision='stale'))
        with self.assertRaisesRegex(RuntimeError, 'guard refused'):
            self.st.score_command(dict(request, revision=self.st.text_sha()),
                                  guard=lambda *_: (_ for _ in ()).throw(RuntimeError('guard refused')))
        with patch.object(self.st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)
        annotated = copy.deepcopy(self.st.song)
        next(b for b in annotated['score']['patterns']['a']['beats'] if b['id'] == 'suffix')['text'] = 'keep'
        self.st._commit(api.to_yaml(annotated))
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'annotated cohort'):
            self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)
        request = self.prepare()
        self.st.song_edit([dict(op='mark', what='pattern', key='a', approved=True)])
        before = self.path.read_bytes(), len(self.st.history), copy.deepcopy(self.st.song)
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.st.score_command(dict(request, revision=self.st.text_sha()))
        self.assertEqual((self.path.read_bytes(), len(self.st.history), self.st.song), before)


def complete_section_song():
    """Original four-bar seed: melody, an independent bass voice and a tied reply."""
    from tests.test_tablature_page import TestTablaturePage
    song = TestTablaturePage.four_bar_song()
    song['module'].update(title='Section composition', sample_rate=44100)
    song['samples'][1]['file'] = 'tone.wav'
    melodies = ((60, 64, 67, 65), (64, 62, 60, 60), (60, 64, 62), (67, 64, 62, 60))
    for name, pitches, bass in zip(song['orders'], melodies, (48, 45, 43, 48)):
        beats = []
        for i, pitch in enumerate(pitches):
            at = (0, 2, 3)[i] if name == 'G' else i
            value = 2 if name == 'G' and i == 0 else 4
            beats.append(dict(id=f'n{i}', track='guitar', voice=0, at=[at, 1],
                written=dict(value=value, dots=0, tuplet=[1, 1]),
                notes=[dict(id=f'pitch{i}', pitch=pitch, string=2, fret=pitch-59, velocity=88)]))
        beats.append(dict(id='bass', track='guitar', voice=1, at=[0, 1],
            written=dict(value=1, dots=0, tuplet=[1, 1]),
            notes=[dict(id='bass-note', pitch=bass, string=6, fret=bass-40, velocity=68)]))
        song['score']['patterns'][name]['beats'] = beats
    song['score']['ties'] = [{'from': dict(occurrence='bar2', note='pitch3'),
                              'to': dict(occurrence='bar3', note='pitch0')}]
    return song


def section_groups(song, first, last):
    return [dict(occurrence=song['score']['order_ids'][i],
                 beats=[b['id'] for b in song['score']['patterns'][str(song['orders'][i])]['beats']
                        if b['track'] == 'guitar']) for i in range(first, last + 1)]


def compose_complete_section(st):
    """The same authoring transactions used by controls; leaves a complete16-bar section."""
    snapshots = [st.song_path.read_bytes()]
    def command(**edit):
        result = st.score_command(dict(edit, revision=st.text_sha()))
        snapshots.append(st.song_path.read_bytes())
        return result
    groups = section_groups(st.song, 0, 3)
    for expected in (8, 12, 16):
        result = command(action='repeat', track='guitar', voice=0, selection=groups)
        assert len(st.song['orders']) == expected
        groups = result['selection']['range']
    command(action='measure_move', **{'from':12, 'to':15, 'at':4})
    # Vary the complete tied phrase before moving barlines through its bass notes.
    groups = section_groups(st.song, 12, 15)
    command(action='transpose', scope='selection', track='guitar', voice=0, selection=groups, semitones=2)
    result = command(action='set_duration', track='guitar', voice=0, selection=groups,
                     written=dict(value=8, dots=0, tuplet=[1, 1]))
    command(action='set_expression', track='guitar', voice=0, selection=result['selection']['range'],
            changes=dict(velocity=78))
    sounding = lambda: sorted(((e['type'], e['frame'], e.get('pitch'), e.get('ch'))
                               for e in st.mod.native_score['plan']['events']), key=repr)
    before = sounding()
    command(action='measure_meter', at=1, meter=[5, 4])
    assert sounding() == before  # Equal-time ordering may change when source IDs split; sounding events do not.
    # Insert and remove a passage in the middle; existing headers and both voices survive.
    command(action='measure_add', at=8, count=2)
    command(action='measure_remove', **{'from':8, 'to':9})
    assert len(st.song['orders']) == 16
    return snapshots


def complete_song_seed():
    """Four original bars for two guitars, bass and a mapped drum kit."""
    song = complete_section_song()
    song['module'].update(title='Complete song authoring', tempo=96,
        channels=[dict(name=f'String {i+1}', pan=32, volume=64) for i in range(19)])
    tracks = song['score']['tracks']
    tracks['guitar'].update(name='Lead guitar', midi=dict(program=25, bank=0), instrument=1)
    tracks['guitar2'] = dict(name='Drop D guitar', tuning=[64, 59, 55, 50, 45, 38],
        channels=list(range(6, 12)), capo=0, max_fret=24, instrument=2, midi=dict(program=27, bank=0))
    tracks['bass'] = dict(name='Bass', tuning=[43, 38, 33, 28], channels=list(range(12, 16)),
        capo=0, max_fret=24, instrument=3, clef='bass', midi=dict(program=33, bank=0))
    tracks['drums'] = dict(name='Drums', tuning=[0, 0, 0], channels=[16, 17, 18],
        capo=0, max_fret=24, instrument=4, midi=dict(program=0, bank=128))
    song['samples'] = {i: dict(file='tone.wav', name=f'Voice {i}', base_note='C-5') for i in range(1, 7)}
    song['instruments'] = {i: dict(name=tracks[t]['name'], sample=i) for i, t in enumerate(('guitar', 'guitar2', 'bass'), 1)}
    song['instruments'][4] = dict(name='Study kit', keymap=[dict(notes='C-0..B-9', sample=6, play_note='C-5'),
        dict(notes='C-3', sample=4, play_note='C-5'), dict(notes='D-3', sample=5, play_note='C-5')])
    for bar, (name, root_pitch) in enumerate(zip(song['orders'], (48, 45, 43, 48))):
        beats = song['score']['patterns'][name]['beats']
        for slot in (0, 2):
            beats.append(dict(id=f'rhythm{slot}', track='guitar2', voice=0, at=[slot, 1],
                written=dict(value=2, dots=0, tuplet=[1, 1]), notes=[
                    dict(id=f'rhythm-low{slot}', pitch=root_pitch, string=6, fret=root_pitch-38, velocity=79),
                    dict(id=f'rhythm-high{slot}', pitch=root_pitch+12, string=3, fret=root_pitch+12-55, velocity=79)]))
            pitch = root_pitch - 12 if slot == 0 else root_pitch - 5
            beats.append(dict(id=f'low{slot}', track='bass', voice=0, at=[slot, 1],
                written=dict(value=2, dots=0, tuplet=[1, 1]), notes=[
                    dict(id=f'low-note{slot}', pitch=pitch, string=4, fret=pitch-28, velocity=80)]))
        for slot in range(4):
            notes = [dict(id=f'hat{slot}', pitch=42, string=3, fret=42, velocity=62)]
            key, lane = (36, 1) if slot % 2 == 0 else (38, 2)
            notes.append(dict(id=f'drum{slot}', pitch=key, string=lane, fret=key, velocity=85))
            beats.append(dict(id=f'kit{slot}', track='drums', voice=0, at=[slot, 1],
                written=dict(value=4, dots=0, tuplet=[1, 1]), notes=notes))
    song['score']['measures'][0]['marker'] = dict(title='Opening', color='#4ca3dd')
    for pattern in song['score']['patterns'].values():
        for beat in pattern['beats']:
            beat['notes'].sort(key=lambda n: n['string'])
            for note in beat['notes']:
                note['velocity'] = min(range(15, 128, 16), key=lambda v: abs(v-note['velocity']))
    return song


def compose_complete_song(st):
    from vulturetracker import tablature
    snapshots = [st.text]
    def command(**body):
        result = st.score_command(dict(body, revision=st.text_sha()))
        snapshots.append(st.text)
        return result
    clip = tablature.measure_segment(st.song, 0, 3)
    command(action='measure_paste', mode='insert', at=4, count=7, segment=clip,
        copy_headers=True, copy_markers=False, track_map={t: t for t in st.song['score']['tracks']})
    for tid in ('guitar', 'guitar2', 'bass'):
        groups = [dict(occurrence=st.song['score']['order_ids'][i],
            beats=[b['id'] for b in st.song['score']['patterns'][st.song['orders'][i]]['beats'] if b['track'] == tid])
            for i in range(24, 32)]
        command(action='transpose', track=tid, selection=groups, scope='selection', semitones=2)
    command(action='measure_meter', at=16, meter=[5, 4], to_end=False)
    # Rebar keeps performed time; explicitly write the final silent quarter in every used voice.
    for tid, voices in [('guitar', (0, 1)), ('guitar2', (0,)), ('bass', (0,)), ('drums', (0,))]:
        for voice in voices:
            command(action='place', occurrence=st.song['score']['order_ids'][-1],
                beat=dict(id=f'closing-{tid}-{voice}', track=tid, voice=voice, at=[3, 1],
                    written=dict(value=4, dots=0, tuplet=[1, 1]), notes=[]))
    headers = {0: dict(marker=dict(title='Opening', color='#4ca3dd'), repeat_open=True),
        3: dict(endings=[1], repeat_close=1), 4: dict(endings=[2]),
        8: dict(marker=dict(title='Response', color='#74bf76')),
        16: dict(marker=dict(title='Bridge', color='#c6a661')),
        24: dict(marker=dict(title='Lift', color='#b58bd5'))}
    for index, fields in headers.items():
        measure = dict(st.song['score']['measures'][index], **fields)
        st.score_edit(dict(op='measure_set', measure=measure, revision=st.text_sha()))
        snapshots.append(st.text)
    return snapshots


class TestCompleteSongArrangementState(unittest.TestCase):
    def test_32_bar_four_track_composition_history_and_it(self):
        from vulturetracker import tablature
        from vulturetracker.itreader import read_it
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'song.yaml'
            write_wav(path.parent / 'tone.wav', RATE, [sine(440)])
            path.write_text(api.to_yaml(complete_song_seed()), encoding='utf-8', newline='\n')
            st = gui.State(path, headless=True)
            try:
                self.assertFalse(st.error, st.error)
                snapshots = compose_complete_song(st)
                self.assertEqual(len(st.song['orders']), 32)
                self.assertEqual(len(st.song['score']['tracks']), 4)
                self.assertFalse(tablature.measure_errors(st.song, {p.name: len(p.rows) for p in st.mod.patterns}))
                data, _, _ = api.compile_song(path)
                it, _ = read_it(data)
                self.assertEqual(sum(c.note is not None and c.note < 120 for p in it.patterns for row in p.rows for c in row),
                    sum(e['type'] == 'note_on' for e in st.mod.native_score['plan']['events']))
                from vulturetracker import tgimport, gpexport, gpimport
                def notes(song):
                    tracks, rows, at = list(song['score']['tracks']), [], Fraction(0)
                    for name in song['orders']:
                        pattern = song['score']['patterns'][name]
                        for beat in pattern['beats']:
                            for note in beat['notes']:
                                rows.append((tracks.index(beat['track']), beat['voice'], at+Fraction(*beat['at']),
                                    tablature.duration_quarters(beat['written']), note['pitch'], note['velocity']))
                        at += song['patterns'][name]['rows'] * Fraction(*pattern['row_step'])
                    return sorted(rows)
                routing = {tid: dict(program=t['midi']['program'], bank=t['midi'].get('bank', 0))
                    for tid, t in st.song['score']['tracks'].items()}
                raw = tgimport._raw(st.song)
                tg, _ = tgimport.native_to_tg(st.song, raw, channels=routing)
                gp, _ = gpexport.native_to_gp5(st.song, raw, channels=routing)
                reopened_tg, _ = tgimport.read_tg(tg)
                reopened_gp = gpimport._native_gp_song(gpimport._read_native_gp(gp), 'Roundtrip')
                for reopened in (reopened_tg, reopened_gp):
                    self.assertEqual(notes(reopened), notes(st.song))
                    self.assertEqual(len(reopened['score']['ties']), len(st.song['score']['ties']))
                    self.assertEqual([m.get('meter') for m in reopened['score']['measures']],
                        [m.get('meter') for m in st.song['score']['measures']])
                    self.assertEqual([m.get('endings', []) for m in reopened['score']['measures']],
                        [m.get('endings', []) for m in st.song['score']['measures']])
                for expected in reversed(snapshots[:-1]):
                    st.undo()
                    self.assertEqual(st.text, expected)
                for expected in snapshots[1:]:
                    st.undo(redo=True)
                    self.assertEqual(st.text, expected)
            finally:
                st.close()


class TestCompleteSectionState(unittest.TestCase):
    def open(self, song):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'song.yaml'
        write_wav(path.parent / 'tone.wav', RATE, [sine(440)])
        path.write_text('# Section session\n' + api.to_yaml(song), encoding='utf-8', newline='\n')
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertFalse(st.error, st.error)
        return st

    def test_sixteen_bar_session_history_native_it_and_reopen(self):
        from vulturetracker.itreader import read_it
        st = self.open(complete_section_song())
        snapshots = compose_complete_section(st)
        self.assertEqual(len(st.song['orders']), 16)
        self.assertEqual(st.song['score']['measures'][1]['meter'], [5, 4])
        it, _, _ = api.compile_song(st.song_path)
        module, _ = read_it(it)
        attacks = sum(c.note is not None and c.note < 120 for p in module.patterns for row in p.rows for c in row)
        self.assertEqual(attacks, sum(e['type'] == 'note_on' for e in st.mod.native_score['plan']['events']))
        reopened = gui.State(st.song_path, headless=True)
        try:
            self.assertEqual(reopened.mod.native_score['plan'], st.mod.native_score['plan'])
        finally:
            reopened.close()
        for expected in reversed(snapshots[:-1]):
            st.undo()
            self.assertEqual(st.song_path.read_bytes(), expected)
        for expected in snapshots[1:]:
            st.undo(redo=True)
            self.assertEqual(st.song_path.read_bytes(), expected)

    def test_phrase_rest_delete_boundary_ties_and_exact_undo(self):
        st = self.open(complete_section_song())
        original = st.song_path.read_bytes()
        groups = section_groups(st.song, 2, 3)  # incoming tie originates outside this selection
        for action in ('rest', 'delete', 'delete_beats', 'clean_beat', 'cut'):
            with self.subTest(action=action):
                result = st.score_command(dict(action=action, track='guitar', voice=0,
                                                selection=groups, revision=st.text_sha()))
                self.assertFalse(st.song['score']['ties'])
                self.assertEqual(len(result['removed_ties']), 1)
                if action == 'rest':
                    self.assertTrue(next(b for b in st.song['score']['patterns']['G']['beats'] if b['voice'] == 1)['notes'])
                if action != 'cut':
                    self.assertNotIn('clipboard', result)
                st.undo()
                self.assertEqual(st.song_path.read_bytes(), original)
        # A duration edit may now select the continuation without selecting its predecessor.
        st.score_command(dict(action='set_duration', track='guitar', voice=0, selection=groups,
            written=dict(value=8, dots=0, tuplet=[1, 1]), revision=st.text_sha()))
        st.undo()
        self.assertEqual(st.song_path.read_bytes(), original)

    def test_phrase_paste_extension_boundary_replacement_and_strict_history(self):
        from vulturetracker import tablature
        st = self.open(complete_section_song())
        original = st.song_path.read_bytes()
        clip = tablature.capture_score_clipboard(st.song, 'G', ['n0'], 'bar3')
        self.assertFalse(clip['ties'])  # Independent copy of an incoming continuation.
        for pattern, row, occurrence, replace in ((3, 48, 'bar4', False), (1, 42, 'bar2', True)):
            with self.subTest(replace=replace):
                result = st.score_edit(dict(op='beats_paste', pattern=pattern, row=row, occurrence=occurrence,
                    clipboard=clip, across=True, replace=replace, revision=st.text_sha()))
                self.assertEqual(len(st.song['orders']), 4 if replace else 5)
                self.assertTrue(result['selection']['range'])
                copied = tablature.capture_score_clipboard(st.song, selection=result['selection']['range'], raw_patterns=st.mod.patterns)
                self.assertTrue(copied['beats'])
                api.compile_song(st.song_path)
                if replace:
                    bass = next(b for b in st.song['score']['patterns']['F']['beats'] if b['voice'] == 1)
                    self.assertEqual(bass, next(b for b in complete_section_song()['score']['patterns']['F']['beats'] if b['voice'] == 1))
                saved = st.song_path.read_bytes()
                st.undo(); self.assertEqual(st.song_path.read_bytes(), original)
                st.undo(redo=True); self.assertEqual(st.song_path.read_bytes(), saved)
                st.undo(); self.assertEqual(st.song_path.read_bytes(), original)


class TestMeasureMenuState(unittest.TestCase):
    """TuxGuitar's Measure menu (Add, Remove, Clean, Copy/Paste) on whole-order measures, one Undo each."""

    def open(self, song):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        write_wav(base / 'tone.wav', RATE, [sine(220)])
        self.path = base / 'song.yaml'
        self.path.write_bytes(('# Keep this source comment.\n' + api.to_yaml(song)).encode())
        self.st = gui.State(self.path, headless=True)
        self.addCleanup(lambda: self.st.close())
        self.before = self.path.read_bytes()
        return self.st

    def run_command(self, **edit):
        return self.st.score_command(dict(edit, revision=self.st.text_sha()))

    def undone(self):
        self.st.undo()
        self.assertEqual(self.path.read_bytes(), self.before)

    def segment(self, a, b, tracks=('guitar',)):
        """What the page's Copy measures holds: the measures' beats of `tracks`, their ties, meters without markers."""
        score, orders = self.st.song['score'], [str(o) for o in self.st.song['orders']]
        ids = score['order_ids']
        units = [dict(pattern=orders[i], rows=self.st.song['patterns'][orders[i]]['rows'],
                      row_step=score['patterns'][orders[i]]['row_step'],
                      beats=[b for b in score['patterns'][orders[i]]['beats'] if b['track'] in tracks],
                      measure=next(({k: v for k, v in m.items() if k not in ('id', 'from', 'to', 'marker')}
                                    for m in score['measures'] if m['from']['occurrence'] == ids[i]), None))
                 for i in range(a, b + 1)]
        ties = [{side: dict(unit=ids.index(t[side]['occurrence']) - a, note=t[side]['note']) for side in ('from', 'to')}
                for t in score['ties'] if all(a <= ids.index(t[s]['occurrence']) <= b for s in ('from', 'to'))]
        return dict(tracks=list(tracks), units=units, ties=ties)

    def test_add_measure_clones_the_previous_meter_keeps_raw_cells_and_widens_the_section(self):
        st = self.open(repeat_song())
        result = self.run_command(action='measure_add', at=1, count=2)
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'bar1', 'bar2', 'b', 'c'])
        self.assertEqual(st.song['patterns']['bar1']['rows'], 48)
        self.assertIn('T53', self.path.read_text())   # pattern a's raw tempo cell stays
        added = [m for m in st.song['score']['measures'] if m['from']['occurrence'] not in ('first', 'second', 'third')]
        self.assertEqual([{k: m[k] for k in m if k not in ('id', 'from', 'to')} for m in added], [{'meter': [4, 4]}] * 2)
        self.assertEqual(st.song['sections'], {'first': [0, 3], 'outro': [4, 5]})
        self.assertEqual(len(st.history), 1)
        self.assertTrue(result['report'].startswith('Added 2 measures at 2'))
        self.undone()

    def test_remove_measure_drops_its_time_pattern_and_entry_and_refuses_ties_and_removing_all(self):
        st = self.open(repeat_song())
        self.run_command(action='measure_remove', **{'from': 1, 'to': 1})
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'c'])
        self.assertNotIn('b', st.song['patterns'])
        self.assertEqual([m['id'] for m in st.song['score']['measures']], ['a', 'c'])
        self.assertEqual(st.song['sections'], {'first': [0, 1], 'outro': [1, 2]})
        self.undone()
        with self.assertRaisesRegex(ValueError, 'keep at least one'):
            self.run_command(action='measure_remove', **{'from': 0, 'to': 2})
        self.open(score_song())   # tie_a in bar 1 continues into bar 2
        result = self.run_command(action='measure_remove', **{'from': 1, 'to': 1})
        self.assertFalse(self.st.song['score']['ties'])
        self.assertIn('tie', result['report'])
        self.undone()

    def test_clean_measure_removes_the_tracks_beats_and_refuses_a_crossing_tie(self):
        st = self.open(score_song())
        self.run_command(action='measure_clean', track='guitar', **{'from': 0, 'to': 0})
        self.assertFalse(st.song['score']['patterns']['a']['beats'])
        self.assertTrue(st.song['score']['patterns']['b']['beats'])
        self.assertFalse(st.song['score']['ties'])
        self.undone()
        self.run_command(action='measure_clean', track='guitar', **{'from': 0, 'to': 1})
        self.assertEqual([p['beats'] for p in st.song['score']['patterns'].values()], [[], []])
        self.assertEqual(st.song['score']['ties'], [])
        self.assertIn('X40', self.path.read_text())   # raw tracker cells are not the track's beats
        self.assertEqual(len(st.history), 1)
        self.undone()

    def test_paste_replace_and_insert_copy_beats_ties_and_meters_with_fresh_ids(self):
        st = self.open(score_song())
        segment = self.segment(0, 1)
        self.run_command(action='measure_paste', mode='insert', at=2, count=2, segment=segment, track='guitar')
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'b', 'bar1', 'bar2', 'bar3', 'bar4'])
        score = st.song['score']
        pitches = lambda name: sorted(n['pitch'] for b in score['patterns'][name]['beats'] for n in b['notes'])
        self.assertEqual([pitches(n) for n in ('bar1', 'bar2', 'bar3', 'bar4')], [pitches('a'), pitches('b')] * 2)
        self.assertEqual(len(score['ties']), 3)   # the source tie and one per pasted copy
        pasted = score['ties'][1]
        self.assertEqual((pasted['from']['occurrence'], pasted['to']['occurrence']), tuple(score['order_ids'][2:4]))
        self.assertNotIn('X40', st.song['patterns']['bar1'].get('data', ''))   # one track copied: no raw cells
        self.undone()
        self.run_command(action='measure_paste', mode='insert', at=0, segment=dict(segment, all_tracks=True), track='guitar')
        self.assertIn('X40', st.song['patterns']['bar1']['data'])   # all tracks: the raw cells come too
        self.undone()
        st = self.open(repeat_song())
        self.run_command(action='measure_paste', mode='replace', at=2, count=1, segment=self.segment(0, 0), track='guitar')
        heads = {name: [n['pitch'] for b in st.song['score']['patterns'][name]['beats'] for n in b['notes']] for name in 'abc'}
        self.assertEqual(heads, {'a': [64], 'b': [66], 'c': [64]})
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'b', 'c'])
        self.undone()
        # Past the end, TG adds the measures it needs.
        self.run_command(action='measure_paste', mode='replace', at=2, count=2, segment=self.segment(0, 0), track='guitar')
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'b', 'c', 'bar1'])
        self.undone()

    @staticmethod
    def full_bar_song(shared=False):
        """repeat_song with bar 3 (pattern c, the last order) full of four quarter notes; `shared` plays c twice."""
        from tests.test_tablature import beat, note
        song = repeat_song()
        song['score']['patterns']['c']['beats'] = [beat(f'q{i}', [i, 1], [dict(note(f'n{i}', 67, 1, 3), velocity=90)])
                                                   for i in range(4)]
        if shared:
            song['orders'].append('c')
            song['score']['order_ids'].append('fourth')
            song['score']['measures'].append(dict(id='d', meter=[4, 4], **{'from': dict(occurrence='fourth', at=[0, 1]),
                                                                          'to': dict(occurrence='fourth', at=[4, 1])}))
        return song

    def insert_rest(self, free):
        return self.run_command(action='insert_rest', occurrence='third', track='guitar', voice=0, at=[0, 1],
                                written=dict(value=4, dots=0, tuplet=[1, 1]), rest_id='r1', free=free)

    def test_free_edit_insert_rest_overfills_the_bar_grows_its_pattern_and_is_flagged_long(self):
        from vulturetracker.tablature import measure_errors
        st = self.open(self.full_bar_song())
        with self.assertRaisesRegex(ValueError, 'needs room in this measure'):   # strict, TG's default
            self.insert_rest(False)
        result = self.insert_rest(True)
        self.assertTrue(result['overfull'])
        self.assertEqual(st.song['patterns']['c']['rows'], 60)   # five quarters at 12 rows each
        self.assertEqual(st.song['score']['measures'][2]['meter'], [4, 4])
        self.assertEqual(st.song['score']['measures'][2]['to'], {'occurrence': 'third', 'at': [5, 1]})
        ats = sorted(Fraction(*b['at']) for b in st.song['score']['patterns']['c']['beats'])
        self.assertEqual(ats, [0, 1, 2, 3, 4])
        rows = {p.name: len(p.rows) for p in st.mod.patterns}
        self.assertIn((3, ['long']), [(e['bar'], e['errors']) for e in measure_errors(st.song, rows)])
        self.assertEqual(len(st.history), 1)
        from vulturetracker import export
        with self.assertRaisesRegex(ValueError, 'bar 3 is overfull'):   # notation files place bars by their meter
            export.prepare(st, {'destination': 'out', 'fmt': 'tg', 'name': 'x'})
        # Repair, as in TG: remove what overflows, then the bar's own meter shrinks it back.
        st.score_edit(dict(op='beat_delete', pattern='c', beat='q3', revision=st.text_sha()))
        self.run_command(action='measure_meter', at=2, meter=[4, 4])
        self.assertEqual(st.song['patterns']['c']['rows'], 48)
        self.assertEqual(st.song['score']['measures'][2]['to'], {'occurrence': 'third', 'at': [4, 1]})
        rows = {p.name: len(p.rows) for p in st.mod.patterns}
        self.assertNotIn(3, [e['bar'] for e in measure_errors(st.song, rows)])
        st.undo(); st.undo(); self.undone()
        self.open(self.full_bar_song(shared=True))
        with self.assertRaisesRegex(ValueError, 'make this measure unique'):
            self.insert_rest(True)
        self.assertEqual(self.path.read_bytes(), self.before)

    def move(self, direction, occurrence='first', at=(0, 1)):
        return self.run_command(action='move_beats', occurrence=occurrence, track='guitar', voice=0, at=list(at),
                                direction=direction)

    def placed(self):
        """Each guitar note as (occurrence, quarter offset) by note id, through the order list."""
        st = self.st
        out = {}
        for oid, name in zip(st.song['score']['order_ids'], map(str, st.song['orders'])):
            for b in st.song['score']['patterns'][name]['beats']:
                for n in b['notes']:
                    out.setdefault(n['id'], (oid, Fraction(*b['at'])))
        return out

    def test_move_beats_right_and_left_cross_bar_lines_keep_ties_and_undo(self):
        # score_song: bar 1 holds the chord (0), triplets (1..2) and tie_a (3.5, an eighth); bar 2 starts with tie_b.
        st = self.open(score_song())
        before = self.placed()
        self.move('right')   # by the chord's quarter: tie_a crosses into bar 2 at 0.5, tie_b moves to 1
        after = self.placed()
        self.assertEqual(after['e'], ('first', 1))
        self.assertEqual(after['tie_a'], ('second', Fraction(1, 2)))
        self.assertEqual(after['tie_b'], ('second', 1))
        self.assertEqual(st.song['score']['ties'], [{'from': {'occurrence': 'second', 'note': 'tie_a'},
                                                     'to': {'occurrence': 'second', 'note': 'tie_b'}}])
        self.assertEqual(len(st.history), 1)
        self.undone()
        self.move('left')    # removes the chord's span, pulls the rest left: tie_b comes back into bar 1 at 3
        after = self.placed()
        self.assertNotIn('e', after)
        self.assertEqual(after['t0'], ('first', 0))
        self.assertEqual(after['tie_a'], ('first', Fraction(5, 2)))
        self.assertEqual(after['tie_b'], ('first', 3))
        self.assertEqual(st.song['score']['ties'], [{'from': {'occurrence': 'first', 'note': 'tie_a'},
                                                     'to': {'occurrence': 'first', 'note': 'tie_b'}}])
        self.undone()
        self.assertEqual(self.placed(), before)

    def test_move_beats_refuses_a_pattern_played_at_another_order(self):
        song = score_song()
        song['orders'] = ['a', 'b', 'a']
        song['score']['order_ids'] = ['first', 'second', 'third']
        self.open(song)
        with self.assertRaisesRegex(ValueError, 'pattern a also plays at order 3.*unique'):
            self.move('right')
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_measure_errors_are_tuxguitars_gap_and_short_voice_checks(self):
        from vulturetracker.tablature import measure_errors
        rows = {'a': 48, 'b': 48, 'c': 48}
        # score_song has no measure entries: each order is a bar. Bar 1 rests between beat 2 and 3.5; bar 2 ends at 0.5.
        self.assertEqual([(e['bar'], e['errors']) for e in measure_errors(score_song(), rows)], [(1, ['gap']), (2, ['short'])])
        self.assertEqual([(e['bar'], e['errors']) for e in measure_errors(repeat_song(), rows)], [(1, ['short']), (2, ['short']), (3, ['short'])])
        st = self.open(score_song())
        self.assertEqual(len(st.score_view()['measure_errors']), 2)

    def onsets(self):
        """What the live engine plays: each note-on's frame and pitch."""
        return sorted((e['frame'], e['pitch']) for e in self.st.mod.native_score['plan']['events'] if e['type'] == 'note_on')

    def test_time_signature_reflows_like_tuxguitar_notes_keep_their_times(self):
        song = repeat_song()   # bars a b c, one quarter note each at their start; a holds a T53 tempo cell
        for m in song['score']['measures']:   # without its repeat, so performed times equal written times
            m.pop('repeat_open', None), m.pop('repeat_close', None)
        st = self.open(song)
        result = self.run_command(action='measure_meter', at=2, meter=[3, 4])
        self.assertEqual(st.song['patterns']['c']['rows'], 36)
        self.assertEqual({k: st.song['score']['measures'][2][k] for k in ('meter', 'to')},
                         {'meter': [3, 4], 'to': {'occurrence': 'third', 'at': [3, 1]}})
        self.assertEqual(result['report'], 'Time signature 3/4 from measure 3; notes keep their times.')
        self.undone()
        # 6/8 from bar 2 to the end: b and c become three quarters long and c's note, still at quarter 8 of the
        # song, now falls a quarter into c. The live engine plays every note at the same frame as before.
        from vulturetracker.openmpt import LoadedModule

        def seconds():   # the length libopenmpt plays the backing IT with its score plan for (what IT/WAV exports use)
            pair = st.prepared_playback(48000, whole=True)
            with LoadedModule(pair['backing_it'], 48000, 1, plan=pair['plan']) as module:
                return module.duration()
        played, before = self.onsets(), seconds()
        self.run_command(action='measure_meter', at=1, meter=[6, 8], to_end=True)
        self.assertEqual([st.song['patterns'][n]['rows'] for n in 'abc'], [48, 36, 36])
        self.assertEqual([m['meter'] for m in st.song['score']['measures']], [[4, 4], [6, 8], [6, 8]])
        self.assertEqual([b['at'] for b in st.song['score']['patterns']['c']['beats']], [[1, 1]])
        self.assertEqual(self.onsets(), played)
        # The tracker side: Pattern shows c's note on row 12 of its bar, and the backing IT with its plan plays two
        # quarters shorter, at bar 1's tempo from row 12 on (T53 = 83 BPM).
        self.assertEqual(parse_cell(st.pattern_rows(2, occurrence='third')['display_rows'][12][0]).note, 67)
        self.assertAlmostEqual(before - seconds(), 2 * 60 / 83, delta=0.01)
        self.assertIn('T53', self.path.read_text())   # bar 1's tracker tempo cell is untouched
        self.assertEqual(len(st.history), 1)
        self.undone()
        with self.assertRaisesRegex(ValueError, 'has tracker commands'):
            self.run_command(action='measure_meter', at=0, meter=[3, 4])   # pattern a's T53 would move
        with self.assertRaisesRegex(ValueError, 'whole number of rows'):
            self.run_command(action='measure_meter', at=1, meter=[1, 64])
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_time_signature_reflow_standalone_it_build_keeps_note_rows_and_export_writes_the_same_it(self):
        """The standalone .it, as `python -m vulturetracker build` writes it (no native plan beside it), before and after
        a re-flow: reopened with the IT reader and libopenmpt, every note attack sits on the same absolute row and the
        module is a bar's worth shorter. RENDER & EXPORT's IT writes the same standalone module."""
        import subprocess
        import sys
        from vulturetracker import export
        from vulturetracker.itreader import read_it
        from vulturetracker.openmpt import LoadedModule
        song = score_song()
        song['patterns']['a']['data'] = ''   # no tracker commands in the re-barred range
        st = self.open(song)

        def build(name):
            out = self.path.parent / name
            run = subprocess.run([sys.executable, '-m', 'vulturetracker', 'build', str(self.path), '-o', str(out)],
                                 cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            data = out.read_bytes()
            module, _ = read_it(data)
            attacks, origin = [], 0
            for index in module.orders:
                if index >= 254:
                    continue
                rows = module.patterns[index].rows
                attacks += [(origin + r, ch, cell.note) for r, cells in enumerate(rows) for ch, cell in enumerate(cells)
                            if cell.note is not None and cell.note < 120]
                origin += len(rows)
            with LoadedModule(data) as played:
                return sorted(attacks), origin, played.duration()
        attacks, rows, seconds = build('before.it')
        self.assertEqual(len(attacks), 6, attacks)   # the chord's two notes, three triplets, tie_a (tie_b continues it)
        self.run_command(action='measure_meter', at=0, meter=[2, 4], to_end=True)
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'b', 'bar1'])
        after, after_rows, after_seconds = build('after.it')
        self.assertEqual(after, attacks)   # every attack on the same absolute row, channel and note
        self.assertEqual((rows, after_rows), (96, 72))   # two 4/4 bars became three 2/4 bars
        self.assertAlmostEqual(seconds - after_seconds, 24 * 2 * 2.5 / 120, delta=0.01)   # 24 rows of speed 2 at 120 BPM
        result = export.run(export.prepare(st, {'fmt': 'it', 'name': 'reflowed'}), gui._encode)
        self.assertEqual(result['status'], 'done', result)
        self.assertEqual((self.path.parent / 'reflowed.it').read_bytes(), (self.path.parent / 'after.it').read_bytes())

    def test_time_signature_reflow_adds_bars_carries_ties_and_refuses_a_straddling_note(self):
        song = score_song()
        song['patterns']['a']['data'] = ''   # no tracker commands in the re-barred range
        st = self.open(song)
        played = self.onsets()
        # 2/4 to the end: the four quarters of bar 1 and bar 2's opening eighth need three 2/4 bars; tie_a (quarter
        # 3.5) and tie_b (quarter 4) now meet inside bar 2, keeping their tie.
        result = self.run_command(action='measure_meter', at=0, meter=[2, 4], to_end=True)
        self.assertEqual([str(o) for o in st.song['orders']], ['a', 'b', 'bar1'])
        self.assertEqual([st.song['patterns'][n]['rows'] for n in ('a', 'b', 'bar1')], [24, 24, 24])
        self.assertTrue(result['report'].endswith('1 measure added.'))
        tie = st.song['score']['ties'][0]
        self.assertEqual((tie['from']['occurrence'], tie['to']['occurrence']), ('second', st.song['score']['order_ids'][2]))
        self.assertEqual(self.onsets(), played)
        self.undone()
        self.run_command(action='measure_meter', at=0, meter=[1, 8])   # opening chord splits into tied eighths
        self.assertEqual(self.onsets(), played)
        self.assertGreater(len(st.song['score']['ties']), 1)
        self.undone()


class TestCompleteSongClipboardState(unittest.TestCase):
    """Portable phrases outlive their source and follow the receiving instrument."""

    @staticmethod
    def song_pair():
        source = complete_section_song()
        source['module']['title'] = 'Portable phrase source'
        source['module']['channels'] = [dict(name=f'Lane {i + 1}') for i in range(12)]
        source['samples'] = {1: dict(file='a.wav', name='Source'), 2: dict(file='a.wav', name='Reply')}
        source.pop('instruments', None)
        source['score']['tracks']['guitar']['name'] = 'Standard guitar'
        source['score']['tracks']['reply'] = dict(name='Drop D reply', tuning=[64, 59, 55, 50, 45, 38],
            channels=list(range(6, 12)), instrument=2, capo=0, max_fret=29)
        source['score']['patterns']['C']['beats'][0]['notes'][0].update(instrument=1, channel=1)
        destination = copy.deepcopy(source)
        destination['module']['title'] = 'Portable destination'
        destination['samples'] = {7: dict(file='a.wav', name='Destination only')}
        destination['score']['tracks'] = {'part': dict(source['score']['tracks']['reply'], instrument=7, name='Destination guitar')}
        destination['score']['ties'] = []
        for pattern in destination['score']['patterns'].values():
            pattern['beats'] = []
        return source, destination

    def open(self, song):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'song.yaml'
        write_wav(path.parent / 'a.wav', RATE, [sine(440)])
        path.write_text('# Portable phrase\n' + api.to_yaml(song), encoding='utf-8', newline='\n')
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertFalse(st.error, st.error)
        return st

    def test_cross_song_closed_source_destination_routing_ties_and_exact_history(self):
        source, destination = self.song_pair()
        st = self.open(source)
        source_bytes = st.song_path.read_bytes()
        clip = st.score_clipboard(dict(selection=section_groups(source, 0, 3), revision=st.text_sha()))['clipboard']
        original_clip = copy.deepcopy(clip)
        source_events = [(e['type'], e['at'], e['pitch']) for e in st.mod.native_score['plan']['events']]
        st.close()
        target = self.open(destination)
        before = target.song_path.read_bytes()
        result = target.score_edit(dict(op='beats_paste', pattern=0, row=0, occurrence='bar1',
            clipboard=clip, track_map={'guitar': 'part'}, across=True, revision=target.text_sha()))
        self.assertEqual(result['selection']['track'], 'part')
        self.assertEqual(len(result['selection']['range']), 4)
        self.assertEqual(len(target.song['score']['ties']), 1)
        self.assertEqual({b['voice'] for p in target.song['score']['patterns'].values() for b in p['beats']}, {0, 1})
        events = target.mod.native_score['plan']['events']
        self.assertEqual([(e['type'], e['at'], e['pitch']) for e in events], source_events)
        self.assertTrue(all(e['instrument'] == 7 and 6 <= e['ch'] < 12 for e in events if e['type'] == 'note_on'))
        self.assertTrue(all('instrument' not in n and 'channel' not in n for p in target.song['score']['patterns'].values()
                            for b in p['beats'] for n in b['notes']))
        saved = target.song_path.read_bytes()
        target.undo(); self.assertEqual(target.song_path.read_bytes(), before)
        target.undo(redo=True); self.assertEqual(target.song_path.read_bytes(), saved)
        reopened = gui.State(target.song_path, headless=True)
        try:
            self.assertEqual(reopened.mod.native_score['plan'], target.mod.native_score['plan'])
        finally:
            reopened.close()
        self.assertEqual(st.song_path.read_bytes(), source_bytes)
        self.assertEqual(clip, original_clip)

    def test_cross_track_selection_copy_and_stale_or_impossible_map_are_atomic(self):
        source, _ = self.song_pair()
        st = self.open(source)
        before, revision = st.song_path.read_bytes(), st.text_sha()
        clip = st.score_clipboard(dict(selection=section_groups(source, 0, 3), revision=revision))['clipboard']
        result = st.score_edit(dict(op='beats_paste', pattern=0, row=0, occurrence='bar1',
            clipboard=clip, track_map={'guitar': 'reply'}, across=True, revision=revision))
        self.assertEqual(result['selection']['track'], 'reply')
        self.assertEqual(st.score_clipboard(dict(selection=result['selection']['range'],
            revision=st.text_sha()))['clipboard']['track_kinds'], {'reply': 'pitched'})
        saved, history = st.song_path.read_bytes(), list(st.history)
        with self.assertRaisesRegex(ValueError, 'changed|revision|stale'):
            st.score_edit(dict(op='beats_paste', pattern=0, row=0, occurrence='bar1',
                clipboard=clip, track_map={'guitar': 'reply'}, across=True, revision=revision))
        self.assertEqual((st.song_path.read_bytes(), st.history), (saved, history))
        st.undo(); self.assertEqual(st.song_path.read_bytes(), before)
        bad = copy.deepcopy(clip); bad['beats'][0]['notes'][0].update(pitch=119, string=None, fret=None)
        for mapping, payload in (({'guitar': 'missing'}, clip), ({'guitar': 'reply'}, bad)):
            history, future = list(st.history), list(st.future)
            with self.assertRaises(ValueError):
                st.score_edit(dict(op='beats_paste', pattern=0, row=0, occurrence='bar1',
                    clipboard=payload, track_map=mapping, across=True, revision=st.text_sha()))
            self.assertEqual(st.song_path.read_bytes(), before)
            self.assertEqual((st.history, st.future), (history, future))


_MOVED_TEST_CASES = {
    'native_it_song': 'tests.test_tablature_standalone_it',
    'native_percussion_it_song': 'tests.test_tablature_standalone_it',
    'native_technique_it_song': 'tests.test_tablature_standalone_it',
    'native_pitch_it_song': 'tests.test_tablature_standalone_it',
    'native_articulations_it_song': 'tests.test_tablature_standalone_it',
    'native_fade_it_song': 'tests.test_tablature_standalone_it',
    'fade_render_metrics': 'tests.test_tablature_standalone_it',
    'native_swing_it_song': 'tests.test_tablature_standalone_it',
    'swing_render_metrics': 'tests.test_tablature_standalone_it',
    'native_stroke_it_song': 'tests.test_tablature_standalone_it',
    'stroke_render_metrics': 'tests.test_tablature_standalone_it',
    'native_grace_it_song': 'tests.test_tablature_standalone_it',
    'native_harmonic_it_song': 'tests.test_tablature_standalone_it',
    'harmonic_render_metrics': 'tests.test_tablature_standalone_it',
    'native_repetition_it_song': 'tests.test_tablature_standalone_it',
    'repetition_render_metrics': 'tests.test_tablature_standalone_it',
    'native_whammy_it_song': 'tests.test_tablature_standalone_it',
    'pitch_render_metrics': 'tests.test_tablature_standalone_it',
    'it_cells': 'tests.test_tablature_standalone_it',
    'TestNativeAdoptionState': 'tests.test_tablature_playback_state',
    'TestNativeGp5Export': 'tests.test_tablature_export_state',
    'TestNativeLoadedModule': 'tests.test_tablature_playback_state',
    'TestNativePatternClipboard': 'tests.test_tablature_playback_state',
    'TestNativePlaybackPreparation': 'tests.test_tablature_playback_state',
    'TestNativeSelectionTransforms': 'tests.test_tablature_playback_state',
    'TestNativeStandaloneIt': 'tests.test_tablature_standalone_it',
    'TestNativeStateBackend': 'tests.test_tablature_playback_state',
    'TestNativeTempoSeekFrames': 'tests.test_tablature_playback_state',
    'TestPercussionMidi': 'tests.test_tablature_export_state',
    'TestPreparedPlaybackBundle': 'tests.test_tablature_playback_state',
}


def __getattr__(name):
    mod_name = _MOVED_TEST_CASES.get(name)
    if mod_name is not None:
        import importlib
        return getattr(importlib.import_module(mod_name), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


if __name__ == '__main__':
    unittest.main()
