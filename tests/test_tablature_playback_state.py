"""Native score playback preparation, selection transforms, backend state, and LoadedModule tests."""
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
from tests.test_tablature_sync import score_song


class TestNativePlaybackPreparation(unittest.TestCase):
    def test_sampled_it_timing_preserves_audio_source_and_strict_guards(self):
        import numpy as np
        from vulturetracker.openmpt import LoadedModule
        from tests.test_tablature import beat, note
        song = score_song()
        song['module'].update(tempo=125, global_volume=128, mix_volume=128)
        song['patterns']['a']['data'] = ''
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = [
            beat('before', [0,1], [note('before',64,1,0)]),
            dict(beat('strum', [2,1], [note('high',64,1,0), note('low',59,2,0)]), stroke=dict(direction='down',value=64))]
        song['score']['patterns']['b']['beats'] = [beat('after', [1,1], [note('after',64,1,0)])]
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(SongError, 'IT tick grid'):
            api.compile_song(song, self.base)
        data, module, warnings = api.compile_song(song, self.base, render_timing=True)
        self.assertTrue(any('IT timing:' in w for w in warnings))
        self.assertEqual(len(module.samples), 2)  # Only the delayed string needs a sample.
        self.assertIsNone(module.native_score)
        self.assertEqual(song, before)
        native = api.prepare_playback(song, self.base, sample_rate=88200)
        with LoadedModule(native['backing_it'],88200,1,plan=native['plan']) as player:
            expected = np.frombuffer(player.render(88200,oversample=1,floats=True,max_seconds=3.8),'<f4')
        with LoadedModule(data,88200,1) as player:
            actual = np.frombuffer(player.render(88200,oversample=1,floats=True,max_seconds=3.8),'<f4')
        size=min(len(actual),len(expected))
        error = np.sqrt(np.mean((actual[:size]-expected[:size])**2))
        self.assertLess(error, .0001)
        # A failed fallback cannot replace an existing destination or rewrite its source.
        bad=copy.deepcopy(song);bad['patterns']['a']['data']='00: ... .. v32 ...\n'
        path=self.base/'atomic.yaml';path.write_bytes(api.to_yaml(bad).encode())
        original=path.read_bytes();out=self.base/'keep.it';out.write_bytes(b'owner output')
        with self.assertRaisesRegex(SongError, 'raw notes, mix controls') as refused:
            api.build(path,out)
        self.assertIn('IT tick grid', str(refused.exception))
        self.assertIn('sampled export also refused', str(refused.exception))
        self.assertEqual(path.read_bytes(),original);self.assertEqual(out.read_bytes(),b'owner output')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        write_wav(self.base / 'tone.wav', RATE, [sine(220)])

    def native_song(self):
        song = score_song()
        song['patterns']['a']['data'] = ''
        song['score']['ties'] = []
        first = song['score']['patterns']['a']['beats'][0]
        first['at'], first['notes'] = [1, 13], first['notes'][:1]
        first['written'] = {'value': 64, 'dots': 2, 'tuplet': [13, 8]}
        song['score']['patterns']['a']['beats'] = [first]
        song['score']['patterns']['b']['beats'][0]['at'] = [7, 2]
        return song

    def test_exact_preparation_is_rate_specific_single_compile_and_strict_stays_strict(self):
        from vulturetracker import song as compiler
        song = self.native_song()
        before = copy.deepcopy(song)
        for rate in (44100, 48000, 88200, 96000):
            with self.subTest(rate=rate), patch.object(compiler, 'compile_tree', wraps=compiler.compile_tree) as compile:
                result = api.prepare_playback(song, self.base, rate)
                self.assertEqual(compile.call_count, 1)
            self.assertEqual(set(result), {'backing_it', 'plan', 'view', 'module', 'warnings'})
            plan = result['plan']
            self.assertEqual(plan['sample_rate'], rate)
            exact = Fraction(rate, 26)
            nearest = exact.numerator // exact.denominator + (2 * (exact.numerator % exact.denominator) >= exact.denominator)
            self.assertEqual(plan['events'][0]['frame'], nearest)
            self.assertEqual(plan['events'][-1]['type'], 'note_off')
            self.assertEqual(plan['events'][-1]['frame'], plan['duration']['frames'])
            self.assertEqual(plan['duration']['frames'], 4 * rate)
            self.assertEqual(result['view']['positions'][0]['duration'], [7, 104])
            self.assertIs(result['module'].native_score['plan'], plan)
            self.assertIsNone(result['module'].score_projection)
            self.assertTrue(all(c.note is None for p in result['module'].patterns for row in p.rows for c in row))
        with self.assertRaisesRegex(SongError, 'not representable'):
            api.compile_song(song, self.base)
        with self.assertRaisesRegex(SongError, 'not representable'):
            compiler.load_song_text(api.to_yaml(song), self.base)
        self.assertEqual(song, before)

    def test_backing_cannot_be_exported_by_ordinary_writer(self):
        from vulturetracker.itwriter import write_it
        result = api.prepare_playback(self.native_song(), self.base)
        for module in (result['module'], copy.deepcopy(result['module'])):
            with self.assertRaisesRegex(ValueError, 'not a standalone IT export'):
                write_it(module)
        stripped = self.native_song()
        stripped.pop('score')
        self.assertEqual(result['backing_it'], api.compile_song(stripped, self.base)[0])

    def test_compiled_global_volume_lane_stays_in_backing_not_score_events(self):
        from vulturetracker.openmpt import LoadedModule
        song = self.native_song()
        plain = api.prepare_playback(song, self.base)
        lane = {'target': 'V', 'channel': 1, 'rows': [0, 4], 'from': 0, 'to': 128}
        song['patterns']['a']['automation'] = [lane]
        handwritten = copy.deepcopy(song)
        del handwritten['patterns']['a']['automation']
        handwritten['patterns']['a']['data'] = ''.join(
            f'{row:02d}: ... .. ... V{value:02X}\n' for row, value in enumerate((0, 32, 64, 96, 128)))
        before = copy.deepcopy(song), copy.deepcopy(handwritten)
        automated = api.prepare_playback(song, self.base)
        written = api.prepare_playback(handwritten, self.base)
        self.assertEqual(automated['backing_it'], written['backing_it'])
        self.assertEqual(automated['plan']['events'], plain['plan']['events'])
        self.assertEqual(written['plan']['events'], plain['plan']['events'])
        controls = [(row, ch, cell.effect, cell.param) for row, cells in
                    enumerate(automated['module'].patterns[0].rows) for ch, cell in enumerate(cells) if cell.effect]
        self.assertEqual(controls, [(row, 0, 22, value) for row, value in enumerate((0, 32, 64, 96, 128))])
        with LoadedModule(automated['backing_it']) as module:
            self.assertEqual([module.cell(0, row, 0)['effect_text'] for row in range(5)],
                             ['V00', 'V20', 'V40', 'V60', 'V80'])
        self.assertEqual((song, handwritten), before)
        for mode, effect in [('data', 'X40'), ('data', 'M40'), ('data', 'D07'), ('data', 'T78'),
                             ('lane', 'X'), ('lane', 'M'), ('lane', 'T')]:
            refused = self.native_song()
            if mode == 'data':
                refused['patterns']['a']['data'] = f'00: ... .. ... {effect}\n'
            else:
                refused['patterns']['a']['automation'] = [dict(lane, target=effect, **{'from': 32, 'to': 64})]
            original = copy.deepcopy(refused)
            with self.subTest(mode=mode, effect=effect):
                result = api.prepare_playback(refused, self.base)
                if effect == 'T':
                    self.assertEqual(result['plan']['tempos'][0], {'at': [0, 1], 'bpm': 32})
                    self.assertNotEqual(result['plan']['events'], plain['plan']['events'])
                else:
                    self.assertEqual(result['plan']['events'], plain['plan']['events'])
                self.assertTrue(any(c.effect for row in result['module'].patterns[0].rows for c in row))
            self.assertEqual(refused, original)

    def test_residual_cells_and_inherited_instrument_command_are_preserved(self):
        song = self.native_song()
        song['patterns']['a']['data'] = 'E-5 01 ... ...\n' + '... .. ... ...\n' * 5 + '=== .. ... ...\n'
        first = song['score']['patterns']['a']['beats'][0]
        first['at'] = [1, 1]
        first['notes'][0]['instrument'] = 0
        before = copy.deepcopy(song)
        result = api.prepare_playback(song, self.base)
        on = result['plan']['events'][0]
        self.assertEqual((on['instrument'], on['source_instrument'], on['instrument_inherited']), (1, 0, True))
        self.assertIsNone(on['volume'])
        pattern = result['module'].patterns[0]
        self.assertEqual((pattern.rows[0][0].note, pattern.rows[0][0].instrument), (64, 1))
        self.assertEqual(pattern.rows[6][0].note, NOTE_OFF)
        self.assertIsNone(pattern.rows[12][0].note)
        self.assertEqual(song, before)

    def test_backing_keeps_unnamed_score_only_channels_when_loaded(self):
        from vulturetracker.openmpt import LoadedModule
        for count in (6, 64):
            with self.subTest(channels=count):
                song = self.native_song()
                song['module']['channels'] = [{} for _ in range(count)]
                song['score']['tracks']['guitar']['channels'] = list(range(count - 6, count))
                song['score']['patterns']['a']['beats'][0]['notes'][0]['channel'] = count - 1
                result = api.prepare_playback(song, self.base)
                self.assertIn(count - 1, [e['ch'] for e in result['plan']['events']])
                with LoadedModule(result['backing_it']) as module:
                    self.assertEqual(module.info()['channels'], count)
                self.assertTrue(all(not c.name for c in result['module'].channels))
                self.assertTrue(all(c.note is None for p in result['module'].patterns for row in p.rows for c in row))

    def test_legacy_dict_text_and_path_bytes_are_identical(self):
        from vulturetracker.itwriter import write_it
        song = score_song()
        song.pop('score')
        song['patterns']['a']['data'] = '00: C-5 01 v32 X40\n'
        text = api.to_yaml(song)
        path = self.base / 'legacy.yaml'
        path.write_bytes(text.encode('utf-8'))
        expected, _, warnings = api.compile_song(song, self.base)
        for source in (song, text, path):
            result = api.prepare_playback(source, self.base, 96000)
            self.assertEqual(result['backing_it'], expected)
            self.assertEqual(write_it(result['module']), expected)
            self.assertEqual(result['warnings'], warnings if source is not path else
                             api.compile_song(path, self.base)[2])
            self.assertIsNone(result['plan'])
            self.assertIsNone(result['view'])
            self.assertIsNone(result['module'].native_score)

    def test_native_rejections_do_not_fall_back_to_strict_projection(self):
        for change, message in [('sample', 'no declared instrument/sample'),
                                ('instrument', 'no declared instrument/sample'),
                                ('keymap', 'not defined'), ('effect', 'raw effect/volume')]:
            song = score_song()  # ordinarily strict-projectable
            song['patterns']['a']['data'] = ''
            if change == 'effect':
                song['patterns']['a']['data'] = '00: ... .. ... H40\n'
                api.compile_song(song, self.base)  # legacy strict playback supports this
            elif change == 'keymap':
                song['instruments'] = {1: {'keymap': [{'notes': 'C-0..B-9', 'sample': 2}]}}
            else:
                if change == 'instrument':
                    song['instruments'] = {1: {'sample': 1}}
                song['score']['tracks']['guitar']['instrument'] = 2
            before = copy.deepcopy(song)
            with self.subTest(change=change), self.assertRaisesRegex(SongError, message):
                api.prepare_playback(song, self.base)
            self.assertEqual(song, before)
        for rate in (None, True, 0, 44100.0):
            with self.subTest(rate=rate), self.assertRaisesRegex(ValueError, 'mixer rate'):
                api.prepare_playback(self.native_song(), self.base, rate)

    def test_score_pitches_use_existing_mapped_sample_bandwidth_checks(self):
        from vulturetracker import song as compiler
        from vulturetracker import resample
        song = self.native_song()
        song['instruments'] = {1: {'name': 'Mapped', 'keymap': [
            {'notes': 'C-0..B-9', 'sample': 1, 'play_note': 'C-6'}]}}
        with patch.dict(compiler._IMAGES, clear=True), patch.dict(compiler._EDGES, clear=True), \
             patch.object(resample, 'image_level', return_value=-20) as images, \
             patch.object(resample, 'spectral_edge', return_value=0.49) as edges:
            result = api.prepare_playback(song, self.base)
        sample = result['module'].samples[0]
        self.assertEqual(images.call_args.args[1], sample.c5_speed * 2)
        self.assertTrue(edges.called)
        self.assertTrue(any('score first/e' in w and 'interpolation images' in w for w in result['warnings']))
        self.assertTrue(any('score first/e' in w and 'over the ceiling' in w for w in result['warnings']))
        # Empty keymap entries keep the same audible-silence warning as strict cells.
        song['instruments'][1]['keymap'] = [{'notes': 'C-0', 'sample': 1}]
        result = api.prepare_playback(song, self.base)
        self.assertTrue(any('no sample in instrument' in w for w in result['warnings']))


class TestNativeSelectionTransforms(unittest.TestCase):
    setUp = TestNativePlaybackPreparation.setUp
    native_song = TestNativePlaybackPreparation.native_song

    def state(self, song):
        return TestPreparedPlaybackBundle.state(self, song)

    def transform(self, st, action, selections=None, **params):
        st.edit_patterns([], revision=st.text_sha(), transform=dict(action=action,
            selections=selections or [dict(pattern=0, r0=0, r1=0,
                cols=[[0, ['note', 'instrument', 'volume']]])], **params))

    def test_fractional_transpose_preserves_identity_timing_controls_and_reopen_undo(self):
        song = self.native_song()
        song['patterns']['a']['data'] = '00: ... .. ... X40\n'
        st = self.state(song)
        original = copy.deepcopy(st.song)
        before = copy.deepcopy(st.mod.native_score['view']['positions'])
        self.transform(st, 'transpose', semitones=2)
        beat = st.song['score']['patterns']['a']['beats'][0]
        expected = copy.deepcopy(original['score']['patterns']['a']['beats'][0])
        expected['notes'][0].update(pitch=66, fret=2)
        self.assertEqual(beat, expected)
        self.assertEqual(st.mod.patterns[0].rows[0][0].effect, 24)
        after = st.mod.native_score['view']['positions']
        for a, b in zip(before, after):
            for field in ('id', 'row', 'end_row', 'at', 'end', 'voice', 'track'):
                self.assertEqual(a[field], b[field])
        st.close()
        reopened = gui.State(st.song_path, headless=True)
        self.addCleanup(reopened.close)
        reopened.undo()
        self.assertEqual(reopened.song, original)

    def test_tied_chain_batch_transpose_cut_and_partial_refusal(self):
        st = self.state(score_song())
        first = dict(pattern=0, r0=42, r1=47, cols=[[0, ['note']]])
        second = dict(pattern=1, r0=0, r1=5, cols=[[0, ['note']]])
        before = st.song_path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'complete tied chain'):
            self.transform(st, 'transpose', [first], semitones=1)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)
        self.transform(st, 'transpose', [first, second], semitones=1)
        self.assertEqual(st.song['score']['ties'], score_song()['score']['ties'])
        events = [e for e in st.mod.native_score['plan']['events'] if e.get('note') == 'tie_a']
        self.assertTrue(events)
        self.assertTrue(all(e['pitch'] == 65 for e in events))
        self.transform(st, 'cut', [first, second])
        self.assertEqual(st.song['score']['ties'], [])
        self.assertEqual(st.song['score']['patterns']['a']['beats'][-1]['notes'], [])
        self.assertEqual(len(st.history), 2)
        st.undo()
        self.assertTrue(st.song['score']['ties'])

    def test_volumes_humanize_and_clear_preserve_fractional_timing_and_raw_effects(self):
        song = self.native_song()
        song['patterns']['a']['data'] = ('00: ... .. ... X40 | G-4 01 v40 M20\n'
                                       '01: ... .. ... ...\n02: ... .. ... ... | === .. ... D07\n')
        st = self.state(song)
        selection = [dict(pattern=0, r0=0, r1=2, cols=[[0, ['volume']], [1, ['volume']]])]
        self.transform(st, 'amplify', selection, percent=50)
        note = st.song['score']['patterns']['a']['beats'][0]['notes'][0]
        self.assertEqual(note['volume'], 32)
        self.assertEqual(st.mod.patterns[0].rows[0][1].volcmd, 20)
        raw_effects = [(c.effect, c.param) for row in st.mod.patterns[0].rows for c in row]
        timing = st.song['score']['patterns']['a']['beats'][0]['at']
        self.transform(st, 'humanize', selection, amount=6, seed=42)
        humanized = copy.deepcopy(st.song)
        st.undo()
        self.transform(st, 'humanize', selection, amount=6, seed=42)
        self.assertEqual(st.song, humanized)
        self.assertEqual(raw_effects, [(c.effect, c.param) for row in st.mod.patterns[0].rows for c in row])
        self.transform(st, 'clear', selection)
        self.assertNotIn('volume', st.song['score']['patterns']['a']['beats'][0]['notes'][0])
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['at'], timing)
        self.assertEqual(raw_effects, [(c.effect, c.param) for row in st.mod.patterns[0].rows for c in row])

    def test_tied_humanize_is_one_delta_and_keeps_ties(self):
        st = self.state(score_song())
        selections = [dict(pattern=0, r0=42, r1=47, cols=[[0, ['volume']]]),
                      dict(pattern=1, r0=0, r1=5, cols=[[0, ['volume']]])]
        self.transform(st, 'humanize', selections, seed=4, amount=32)
        notes = [st.song['score']['patterns']['a']['beats'][-1]['notes'][0],
                 st.song['score']['patterns']['b']['beats'][0]['notes'][0]]
        self.assertEqual(notes[0]['volume'], notes[1]['volume'])
        self.assertEqual(st.song['score']['ties'], score_song()['score']['ties'])

    def test_exact_cursor_target_does_not_change_neighbor_or_raw_cells(self):
        song = self.native_song()
        song['patterns']['a']['data'] = '00: ... .. ... X40\n'
        chord = song['score']['patterns']['a']['beats'][0]
        chord['notes'].append(dict(id='neighbor', string=2, fret=1, pitch=60))
        st = self.state(song)
        raw = copy.deepcopy(st.mod.patterns)
        self.transform(st, 'clear', [dict(pattern=0, notes=['e'],
            cols=[[0, ['note']], [1, ['note']]])])
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['notes'], [chord['notes'][1]])
        self.assertEqual(st.mod.patterns, raw)

    def test_stale_approved_readonly_invalid_fingering_and_write_failure_are_atomic(self):
        st = self.state(self.native_song())
        edit = dict(action='transpose', semitones=1,
                    selections=[dict(pattern=0, cols=[[0, ['note']]])])
        before = st.song_path.read_bytes(), copy.deepcopy(st.song), len(st.history)
        with self.assertRaisesRegex(ValueError, 'changed'):
            st.edit_patterns([], transform=edit, revision='old')
        with self.assertRaisesRegex(ValueError, 'fingering'):
            self.transform(st, 'transpose', semitones=-1)
        with patch.object(st, 'write_song', side_effect=OSError('write failed')):
            with self.assertRaisesRegex(OSError, 'write failed'):
                self.transform(st, 'transpose', semitones=1)
        st.read_only = 'owner holds the song'
        with self.assertRaisesRegex(ValueError, 'owner holds'):
            self.transform(st, 'transpose', semitones=1)
        st.read_only = None
        self.assertEqual((st.song_path.read_bytes(), st.song, len(st.history)), before)
        st.song['patterns']['a']['approved'] = True
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.transform(st, 'transpose', semitones=1)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), (before[0], before[2]))

    def test_aligned_raw_volume_keeps_ownership_and_unused_repeated_patterns(self):
        song = self.native_song()
        song['score']['patterns']['a']['beats'][0]['at'] = [0, 1]
        song['patterns']['a']['data'] = '00: ... .. v40 X40\n'
        song['orders'] = ['a', 'a']
        song['score']['order_ids'] = ['first', 'again']
        st = self.state(song)
        self.transform(st, 'humanize', amount=32, seed=4)
        self.assertNotIn('volume', st.song['score']['patterns']['a']['beats'][0]['notes'][0])
        self.assertNotEqual(st.mod.patterns[0].rows[0][0].volcmd, 40)
        self.assertEqual(st.mod.patterns[0].rows[0][0].param, 0x40)
        self.transform(st, 'transpose', [dict(pattern=1, cols=[[0, ['note']]])], semitones=2)
        self.assertEqual(st.song['score']['patterns']['b']['beats'][0]['notes'][0]['pitch'], 66)

    def test_http_and_agent_share_transaction_revision_and_approved_channel_guard(self):
        import json
        from tests.test_gui import TestGui
        st = self.state(self.native_song())
        port, stop = TestGui.serve(self, st)
        self.addCleanup(stop)
        body = dict(action='volume', volume=21, revision=st.text_sha(),
                    selections=[dict(pattern=0, r0=0, r1=0, cols=[[0, ['volume']]])])
        status, _, payload = TestGui.fetch(port, '/api/transform', json.dumps(body).encode(),
                                           **{'Content-Type': 'application/json'})
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)['revision'], st.text_sha())
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['notes'][0]['volume'], 21)
        result = agent.run(st, 'transform_patterns', dict(action='amplify', percent=200,
            revision=st.text_sha(), selections=[dict(pattern='a', from_row=0, to_row=0, channels=[1])]))
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['notes'][0]['volume'], 42)
        self.assertEqual(len(st.history), 2)
        st.song['module']['channels'][0]['approved'] = True
        before = st.song_path.read_bytes(), len(st.history)
        result = agent.run(st, 'transform_patterns', dict(action='transpose', semitones=1,
            revision=st.text_sha(), selections=[dict(pattern='a')]))
        self.assertIn('approved', result['error'])
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)


class TestNativePatternClipboard(unittest.TestCase):
    setUp = TestNativePlaybackPreparation.setUp
    native_song = TestNativePlaybackPreparation.native_song

    def state(self, song):
        return TestPreparedPlaybackBundle.state(self, song)

    def capture(self, st, selection=None, cut=False, **kwargs):
        return st.pattern_clipboard(dict(revision=st.text_sha(), cut=cut,
            selection=selection or dict(pattern=0, r0=0, r1=2,
                cols=[[0, ['note', 'instrument', 'volume', 'effect']]], occurrence='first')), **kwargs)

    def paste(self, st, clip, row=12, channel=0, **kwargs):
        return st.paste_pattern_clipboard(dict(revision=st.text_sha(), pattern=1,
            row=row, channel=channel, occurrence='second', clipboard=clip), **kwargs)

    def test_mixed_partial_chord_cut_paste_fresh_ids_immutable_clipboard_and_reopen(self):
        song = self.native_song()
        song['patterns']['a']['data'] = '00: ... .. ... X40\n'
        beat = song['score']['patterns']['a']['beats'][0]
        beat['notes'].append(dict(id='neighbor', pitch=60, string=2, fret=1))
        st = self.state(song)
        original = copy.deepcopy(st.song)
        clip = self.capture(st, cut=True)['clipboard']
        frozen = copy.deepcopy(clip)
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['notes'], [beat['notes'][1]])
        self.assertFalse(st.mod.patterns[0].rows[0][0].effect)
        self.assertEqual(len(st.history), 1)
        self.paste(st, clip)
        first = st.song['score']['patterns']['b']['beats'][-1]
        self.assertEqual(first['at'], [14, 13])
        self.assertEqual(first['written'], beat['written'])
        self.assertEqual(first['notes'][0]['string'], 1)
        self.assertEqual(first['notes'][0]['instrument'], 1)
        self.assertEqual(st.mod.patterns[1].rows[12][0].param, 0x40)
        self.paste(st, clip, row=24)
        second = st.song['score']['patterns']['b']['beats'][-1]
        self.assertNotEqual(first['id'], second['id'])
        self.assertNotEqual(first['notes'][0]['id'], second['notes'][0]['id'])
        st.score_edit(dict(op='note_set', pattern='b', beat=first['id'],
                          note=dict(id=first['notes'][0]['id'], fret=2), revision=st.text_sha()))
        self.assertEqual(clip, frozen)
        self.assertEqual(second['notes'][0]['pitch'], 64)
        st.close()
        reopened = gui.State(st.song_path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        for _ in range(4):
            reopened.undo()
        self.assertEqual(reopened.song, original)

    def test_exact_cursor_copy_can_paste_fractionally_without_copying_neighbor_controls(self):
        song = self.native_song()
        song['patterns']['a']['data'] = '00: ... .. ... X40\n'
        st = self.state(song)
        clip = self.capture(st, dict(pattern=0, notes=['e'], cols=[[0, ['note', 'instrument']]]))['clipboard']
        self.assertEqual(clip['origin'], [12, 13])
        self.assertEqual(clip['raw'], [])
        self.paste(st, clip, row=[120, 13], channel=1)
        note = st.song['score']['patterns']['b']['beats'][-1]['notes'][0]
        self.assertEqual(note['channel'], 1)
        self.assertEqual(note['string'], 1)
        self.assertEqual(st.song['score']['patterns']['b']['beats'][-1]['at'], [10, 13])
        self.assertFalse(any(c.effect for row in st.mod.patterns[1].rows for c in row))

    def test_partial_chord_paste_joins_matching_beat_and_field_masks_do_not_copy_note(self):
        song = self.native_song()
        source = song['score']['patterns']['a']['beats'][0]
        destination = copy.deepcopy(source)
        destination.update(id='target', at=[14, 13])
        destination['notes'] = [dict(id='neighbor', pitch=60, string=2, fret=1)]
        song['score']['patterns']['b']['beats'] = [destination]
        st = self.state(song)
        clip = self.capture(st)['clipboard']
        self.paste(st, clip)
        self.assertEqual(len(st.song['score']['patterns']['b']['beats']), 1)
        self.assertEqual(len(st.song['score']['patterns']['b']['beats'][0]['notes']), 2)
        st.undo()
        st.score_edit(dict(op='note_set', pattern='a', beat='chord', note=dict(id='e', volume=25),
                          revision=st.text_sha()))
        volume = self.capture(st, dict(pattern=0, notes=['e'], cols=[[0, ['volume']]]))['clipboard']
        self.paste(st, volume, row=[168, 13], channel=1)
        actual = st.song['score']['patterns']['b']['beats'][0]['notes'][0]
        self.assertEqual(actual['pitch'], 60)
        self.assertEqual(actual['volume'], 25)
        self.assertEqual(len(st.song['score']['patterns']['b']['beats'][0]['notes']), 1)

    def test_internal_ties_copy_but_external_ties_and_occupied_paste_refuse(self):
        song = self.native_song()
        a = song['score']['patterns']['a']['beats'][0]
        a['at'], a['written'] = [0, 1], dict(value=8, dots=0, tuplet=[1, 1])
        b = copy.deepcopy(a)
        b['id'], b['at'], b['notes'][0]['id'] = 'next', [1, 2], 'f'
        song['score']['patterns']['a']['beats'].append(b)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='first', note='e')},
                                    to=dict(occurrence='first', note='f'))]
        st = self.state(song)
        before = st.song_path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'tie'):
            self.capture(st, cut=True)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)
        clip = self.capture(st, dict(pattern=0, r0=0, r1=11,
            cols=[[0, ['note', 'instrument', 'volume']]], occurrence='first'))['clipboard']
        self.paste(st, clip)
        self.assertEqual(len(st.song['score']['ties']), 2)
        self.assertEqual(st.song['score']['ties'][-1]['from']['occurrence'], 'second')
        before = st.song_path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'occupied'):
            self.paste(st, clip)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)

    def test_cut_stale_write_failure_and_approval_refuse_without_clipboard_publication(self):
        st = self.state(self.native_song())
        before = st.song_path.read_bytes(), len(st.history)
        with patch.object(st, 'write_song', side_effect=OSError('cut write failed')):
            with self.assertRaisesRegex(OSError, 'cut write failed'):
                self.capture(st, cut=True)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)
        with self.assertRaisesRegex(ValueError, 'changed'):
            st.pattern_clipboard(dict(revision='stale', cut=True,
                selection=dict(pattern=0, cols=[[0, ['note']]])))
        st.song['patterns']['a']['approved'] = True
        self.assertTrue(self.capture(st)['clipboard'])
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.capture(st, cut=True)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)

    def test_raw_fractional_destination_and_agent_approved_channel_guard(self):
        song = self.native_song()
        song['patterns']['a']['data'] = '00: ... .. ... X40\n'
        st = self.state(song)
        clip = self.capture(st)['clipboard']
        before = st.song_path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'integral'):
            self.paste(st, clip, row=[120, 13])
        st.song['module']['channels'][0]['approved'] = True
        with self.assertRaisesRegex(ValueError, 'approved'):
            self.paste(st, clip, who='agent', guard=agent._edit_guard(st))
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)

    def test_http_copy_cut_paste_revision_and_failed_paste_leave_one_history_step(self):
        import json
        from tests.test_gui import TestGui
        st = self.state(self.native_song())
        port, stop = TestGui.serve(self, st)
        self.addCleanup(stop)
        def post(action, body):
            status, _, data = TestGui.fetch(port, '/api/' + action, json.dumps(body).encode(),
                                            **{'Content-Type': 'application/json'})
            return status, json.loads(data)
        status, copied = post('pattern_copy', dict(revision=st.text_sha(), cut=True,
            selection=dict(pattern=0, notes=['e'], cols=[[0, ['note', 'instrument', 'volume']]])))
        self.assertEqual(status, 200, copied)
        self.assertEqual(copied['revision'], st.text_sha())
        self.assertEqual(len(st.history), 1)
        payload = dict(revision=copied['revision'], pattern=1, row=[120, 13], channel=0,
                       clipboard=copied['clipboard'])
        with patch.object(st, 'write_song', side_effect=OSError('paste write failed')):
            with self.assertRaisesRegex(OSError, 'paste write failed'):
                st.paste_pattern_clipboard(payload)
        self.assertEqual(len(st.history), 1)
        status, pasted = post('pattern_paste', payload)
        self.assertEqual(status, 200, pasted)
        self.assertEqual(pasted['revision'], st.text_sha())
        self.assertEqual(len(st.history), 2)
        status, stale = post('pattern_paste', payload)
        self.assertEqual(status, 400, stale)
        self.assertEqual(len(st.history), 2)


class TestPreparedPlaybackBundle(unittest.TestCase):
    setUp = TestNativePlaybackPreparation.setUp
    native_song = TestNativePlaybackPreparation.native_song

    def state(self, song):
        path = self.base / 'song.yaml'
        path.write_bytes(api.to_yaml(song).encode())
        state = gui.State(path, headless=True)
        self.addCleanup(state.close)
        return state

    def legacy_song(self):
        song = score_song()
        del song['score']
        song['patterns']['a']['data'] = '00: C-5 01 v32 X40\n'
        song['patterns']['b']['data'] = '00: D-5 01 v24 ...\n'
        song['instruments'] = {1: {'sample': 1}}
        return song

    def test_exact_pair_and_requested_rate_keep_standalone_compile_strict(self):
        song = self.native_song()
        state = self.state(song)
        self.assertIsNone(state.error)
        original = state.song_path.read_bytes()
        for rate in (48000, 96000):
            expected = api.prepare_playback(song, self.base, rate)
            bundle = state.prepared_playback(rate, whole=True)
            self.assertEqual(bundle['sample_rate'], rate)
            self.assertEqual(bundle['plan']['sample_rate'], rate)
            self.assertEqual(bundle['plan'], expected['plan'])
            self.assertEqual(bundle['backing_it'], expected['backing_it'])
            self.assertEqual(bundle['revision'], state.text_sha())
            self.assertEqual(bundle['song'], str(state.song_path))
            self.assertEqual(bundle['gain'], 1)
        self.assertIsNone(state.error)
        self.assertIsNotNone(state.mod.native_score)
        self.assertIsNone(state.it)
        self.assertEqual(state.song_path.read_bytes(), original)
        with self.assertRaises(SongError):
            state.compiled_it(whole=True)
        state.meta['orders'] = [0, 1]
        bundle = state.prepared_playback(48000)
        self.assertEqual(bundle['snapshot']['seek'], (0, 0))
        self.assertEqual(bundle['snapshot']['end'], (1, 0))
        self.assertEqual(bundle['plan']['sample_rate'], 48000)

    def test_legacy_mix_candidate_selection_and_match_gain_are_preserved(self):
        from vulturetracker import measure
        from vulturetracker.openmpt import LoadedModule
        state = self.state(self.legacy_song())
        state.set_mix({'volume': {'0': 31}, 'pan': {'0': 8}, 'mix_volume': 80,
                       'sample_volume': {'1': 40}, 'instrument': {'1': {'cutoff': 12, 'attack': 4}}})
        state.meta['muted'] = [1]
        live = state.live_it()
        bundle = state.prepared_playback(48000, whole=True)
        self.assertIsNone(bundle['plan'])
        self.assertEqual(bundle['backing_it'], live)
        with LoadedModule(live, 48000, 1) as old, LoadedModule(bundle['backing_it'], 48000, 1) as new:
            self.assertEqual(old.render(48000, oversample=1, max_seconds=.05),
                             new.render(48000, oversample=1, max_seconds=.05))
        candidate = self.base / 'candidate.wav'
        write_wav(candidate, RATE, [sine(330, amp=1000)])
        state.meta['orders'], state.meta['match_level'] = [1, 2], True
        original = state.song_path.read_bytes()
        with patch.object(state, 'match_db', return_value=6):
            candidate_bundle = state.prepared_playback(88200, str(candidate))
        expected = measure.patch_it(state.compiled_it(str(candidate)), state.silenced(), state.mix())
        expected, gain = measure.match_level(expected, state.slot, 6)
        self.assertEqual(candidate_bundle['backing_it'], expected)
        self.assertEqual(candidate_bundle['gain'], gain)
        self.assertGreater(gain, 1)
        self.assertEqual(state.song_path.read_bytes(), original)

    def test_cache_tracks_revision_mix_rate_and_fresh_sample_stamps(self):
        state = self.state(self.legacy_song())
        with patch.object(api, 'prepare_playback', wraps=api.prepare_playback) as prepare:
            first = state.prepared_playback(48000, whole=True)
            self.assertEqual(state.prepared_playback(48000, whole=True), first)
            self.assertEqual(prepare.call_count, 1)
            second = state.prepared_playback(96000, whole=True)
            self.assertNotEqual(second['key'], first['key'])
            state.meta['mix'] = {'volume': {'0': 17}}
            mixed = state.prepared_playback(48000, whole=True)
            self.assertEqual(mixed['backing_it'][0x80], 17)
            self.assertNotEqual(mixed['key'], first['key'])
            self.assertEqual(mixed['revision'], first['revision'])
            state._stamps = 'obsolete snapshot stamps'
            write_wav(self.base / 'tone.wav', RATE, [sine(440, seconds=.2)])
            changed_sample = state.prepared_playback(48000, whole=True)
            self.assertNotEqual(changed_sample['key'], mixed['key'])
            self.assertNotEqual(changed_sample['backing_it'], mixed['backing_it'])
            state._stamps = None
            state.song_path.write_bytes(('# New source revision\n' + state.text).encode())
            state.reload()
            revised = state.prepared_playback(48000, whole=True)
            self.assertNotEqual(revised['revision'], first['revision'])
            self.assertNotEqual(revised['key'], changed_sample['key'])
        native = self.state(self.native_song())
        bundle = native.prepared_playback(48000, whole=True)
        bundle['plan']['events'][0]['frame'] = -1
        self.assertGreaterEqual(native.prepared_playback(48000, whole=True)['plan']['events'][0]['frame'], 0)

    def test_changes_during_preparation_are_rejected_without_caching_partial_pair(self):
        state = self.state(self.legacy_song())
        prepare = api.prepare_playback
        for change in ('mix', 'sample'):
            def during(*args, **kwargs):
                result = prepare(*args, **kwargs)
                if change == 'mix':
                    state.meta['mix'] = {'volume': {'0': 19}}
                else:
                    write_wav(self.base / 'tone.wav', RATE, [sine(550, seconds=.25)])
                return result
            with self.subTest(change=change), patch.object(api, 'prepare_playback', side_effect=during):
                with self.assertRaisesRegex(ValueError, 'changed during preparation'):
                    state.prepared_playback(48000, whole=True)
            self.assertFalse(state.prepared)
        self.assertEqual(state.prepared_playback(48000, whole=True)['backing_it'][0x80], 19)

    def test_playback_endpoint_is_authenticated_and_returns_one_rate_bound_pair(self):
        import base64
        import json
        from tests.test_gui import TestGui
        state = self.state(self.native_song())
        port, stop = TestGui.serve(self, state)
        self.addCleanup(stop)
        path = '/api/playback?sample_rate=96000'
        self.assertEqual(TestGui.fetch(port, path, **{'X-VT-Token': ''})[0], 401)
        self.assertEqual(TestGui.fetch(port, path, Origin='http://foreign.example')[0], 403)
        for query in ('', '?sample_rate=0', '?sample_rate=48000.0', '?sample_rate=48000&sample_rate=96000'):
            self.assertEqual(TestGui.fetch(port, '/api/playback' + query)[0], 400)
        status, headers, body = TestGui.fetch(port, path)
        self.assertEqual(status, 200)
        self.assertIn('application/json', headers['Content-Type'])
        wire = json.loads(body)
        bundle = state.prepared_playback(96000, whole=True)
        self.assertEqual(base64.b64decode(wire.pop('backing_it')), bundle.pop('backing_it'))
        self.assertEqual(wire, bundle)
        self.assertEqual(wire['sample_rate'], wire['plan']['sample_rate'])


class TestNativeStateBackend(unittest.TestCase):
    setUp = TestNativePlaybackPreparation.setUp
    native_song = TestNativePlaybackPreparation.native_song
    state = TestPreparedPlaybackBundle.state

    def test_pitch_controls_do_not_retrigger_sounding_or_instrument_memory(self):
        song = self.native_song()
        beat = song['score']['patterns']['a']['beats'][0]
        beat['at'], beat['written'] = [0, 1], {'value': 4}
        beat['notes'][0].update(staccato=True, vibrato=True,
                               bend={'points': [{'position': 0, 'value': 0}, {'position': 12, 'value': 4}]})
        song['score']['patterns']['b']['beats'] = []
        song['patterns']['a']['data'] = ''.join(
            f"{r:02d}: {'C-5 .. ... ...' if r == 18 else '... .. ... ...'}\n" for r in range(48))
        st = self.state(song)
        self.assertIsNone(st.error)
        mod = st.mod
        mod.samples[0].loop = (0, mod.samples[0].length)
        self.assertTrue(any(e['type'] == 'pitch' for e in mod.native_score['plan']['events']))
        # A late pitch reset must not resurrect a released note, even when it
        # carries the note's identity and follows the release at the same time.
        control = copy.deepcopy(next(e for e in mod.native_score['plan']['events'] if e['type'] == 'pitch'))
        control['at'] = [3, 4]
        mod.native_score['plan']['events'].append(control)
        baseline = copy.deepcopy(mod)
        baseline.native_score['plan']['events'] = [
            e for e in baseline.native_score['plan']['events'] if e['type'] != 'pitch']
        self.assertEqual(gui.native_actions(mod), gui.native_actions(baseline))
        table = gui.native_sounding_table(mod)
        self.assertEqual(table, gui.native_sounding_table(baseline))
        self.assertEqual(next(s['ago'] for s in table[0][4] if s['ch'] == 0), 4)
        self.assertFalse(any(s['ch'] == 0 for s in table[0][9]))
        inherited = next(s for s in table[0][18] if s['ch'] == 0)
        self.assertEqual((inherited['sample'], inherited['ago']), (1, 0))

    def test_gate_edit_preserves_written_score_clipboard_undo_and_reopen(self):
        from vulturetracker import tablature
        st = self.state(self.native_song())
        before = copy.deepcopy(st.song)
        st.score_edit(dict(op='note_set', pattern='a', beat='chord', note=dict(id='e', staccato=True),
                           revision=st.text_sha()))
        after = copy.deepcopy(st.song)
        beat = after['score']['patterns']['a']['beats'][0]
        self.assertEqual(beat['written'], before['score']['patterns']['a']['beats'][0]['written'])
        view = st.score_view()
        position = next(p for p in view['positions'] if p.get('note') == 'e')
        self.assertEqual(position['gate_effect'], 'staccato')
        self.assertLess(Fraction(*position['sounding_end']), Fraction(*position['end']))
        clipboard = tablature.capture_score_clipboard(st.song, 'a', ['chord'], 'first')
        self.assertTrue(clipboard['beats'][0]['notes'][0]['staccato'])
        self.assertEqual(len(st.history), 1)
        st.undo()
        self.assertEqual(st.song['score'], before['score'])
        st.undo(redo=True)
        self.assertEqual(st.song['score'], after['score'])
        path = st.song_path
        st.close()
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song['score'], after['score'])

    def test_offgrid_state_fret_undo_reopen_and_exact_views(self):
        st = self.state(self.native_song())
        self.assertIsNone(st.error)
        self.assertIsNone(st.it)
        self.assertTrue(st.facts['native_score'])
        self.assertEqual(st.facts['duration'], 4)
        self.assertEqual(st.facts['orders'][0]['occurrence'], 'first')
        self.assertEqual(st.facts['use'][0][0], [1])
        self.assertEqual(st.unused()['samples'], [])
        view = st.pattern_rows(0, 'first')
        note = next(p for p in view['positions'] if p['kind'] == 'note')
        self.assertEqual(note['row'], [12, 13])
        self.assertEqual(note['duration'], [7, 104])
        self.assertTrue(all(c.note is None for row in st.mod.patterns[0].rows for c in row))
        with self.assertRaisesRegex(ValueError, 'occurrence'):
            st.pattern_rows(0)
        original = copy.deepcopy(st.song)
        st.score_edit({'op': 'note_set', 'pattern': 'a', 'beat': 'chord', 'note': {'id': 'e', 'fret': 3},
                       'revision': st.text_sha()})
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['notes'][0]['pitch'], 67)
        self.assertEqual(len(st.history), 1)
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['at'], [1, 13])
        st.undo()
        self.assertEqual(st.song, original)
        st.undo(redo=True)
        saved = copy.deepcopy(st.song)
        st.close()
        reopened = gui.State(st.song_path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song, saved)
        self.assertIsNone(reopened.it)

    def test_native_edit_failures_preserve_file_history_mix_and_model(self):
        st = self.state(self.native_song())
        st.meta['mix'] = {'volume': {'0': 23}}
        before = (st.song_path.read_bytes(), copy.deepcopy(st.history), copy.deepcopy(st.meta), st.mod)
        edit = {'op': 'note_set', 'pattern': 'a', 'beat': 'chord', 'note': {'id': 'e', 'fret': 3},
                'revision': st.text_sha()}
        with patch.object(st, '_write_step', side_effect=OSError('write refused')):
            with self.assertRaisesRegex(OSError, 'write refused'):
                st.score_edit(edit)
        invalid = copy.deepcopy(st.song['score']['patterns']['a']['beats'][0])
        invalid['at'] = [999, 1]
        with self.assertRaises((SongError, ValueError)):
            st.score_edit({'op': 'beat_set', 'pattern': 'a', 'beat': invalid, 'revision': st.text_sha()})
        with self.assertRaisesRegex(ValueError, 'changed'):
            st.score_edit({**edit, 'revision': 'stale'})
        self.assertEqual((st.song_path.read_bytes(), st.history, st.meta, st.mod), before)

    def test_unsupported_pattern_selection_operations_refuse_before_mutation(self):
        st = self.state(self.native_song())
        before = st.song_path.read_bytes(), copy.deepcopy(st.history), copy.deepcopy(st.meta)
        operations = [
            lambda: st.edit_patterns([(0, [{'row': 1, 'ch': 0, 'cell': 'C-5 01 ... ...'}])],
                                     revision=st.text_sha(), occurrences={0: 'first'}),
            lambda: st.score_edit({'op': 'promote_pattern', 'pattern': 0, 'track': 'guitar',
                                  'revision': st.text_sha()}),
            lambda: st.compose_cells(0, {'op': 'grow'}),
        ]
        for operation in operations:
            with self.assertRaises(ValueError):
                operation()
            self.assertEqual((st.song_path.read_bytes(), st.history, st.meta), before)

    def test_exact_move_resize_and_clipboard_share_native_transaction(self):
        st = self.state(self.native_song())
        def edit(**operation):
            st.score_edit({**operation, 'revision': st.text_sha()})
        edit(op='beat_move', pattern=0, beat='chord', to_row=[24, 13])
        beat = st.song['score']['patterns']['a']['beats'][0]
        self.assertEqual(beat['at'], [2, 13])
        edit(op='beat_resize', pattern=0, beat='chord', end_row=[45, 13])
        from vulturetracker.tablature import duration_quarters
        self.assertEqual(duration_quarters(st.song['score']['patterns']['a']['beats'][0]['written']), Fraction(7, 52))
        edit(op='note_move', pattern=0, note='e', to_row=[36, 13], pitch=65)
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['at'], [3, 13])
        clipboard = st.score_clipboard({'pattern': 'a', 'beats': ['chord'], 'occurrence': 'first',
                                       'revision': st.text_sha()})['clipboard']
        before = st.song_path.read_bytes(), list(st.history), list(st.future)
        # Exact native edits remain possible; Copy/Paste promises standalone IT
        # and must refuse this existing nonintegral-tick song without rounding.
        with self.assertRaisesRegex(SongError, 'not representable'):
            edit(op='beats_paste', pattern=0, row=[120, 13], clipboard=clipboard, occurrence='first')
        self.assertEqual((st.song_path.read_bytes(), list(st.history), list(st.future)), before)
        self.assertEqual(len(st.history), 3)
        st.undo()
        self.assertEqual(st.song['score']['patterns']['a']['beats'][0]['at'], [2, 13])

    def test_pattern_http_context_edits_and_revision_lineage(self):
        import json
        from tests.test_gui import TestGui
        st = self.state(self.native_song())
        port, stop = TestGui.serve(self, st)
        self.addCleanup(stop)
        status, _, data = TestGui.fetch(port, '/api/pattern/1?occurrence=second')
        self.assertEqual(status, 200)
        view = json.loads(data)
        self.assertEqual(view['occurrence'], 'second')
        self.assertTrue(view['positions'])
        self.assertNotEqual(view['rows'][42][0], view['display_rows'][42][0])
        old = st.text_sha()
        def post(revision, cell):
            body = json.dumps({'pattern': 1, 'occurrence': 'second', 'revision': revision,
                               'cells': [{'row': 42, 'ch': 0, 'cell': cell}]}).encode()
            status, _, payload = TestGui.fetch(port, '/api/edit', body, **{'Content-Type': 'application/json'})
            return status, json.loads(payload)
        status, response = post(old, 'F-5 01 ... V40')
        self.assertEqual(status, 200, response)
        self.assertEqual(response['revision'], st.text_sha())
        self.assertNotEqual(response['revision'], old)
        self.assertEqual(st.song['score']['patterns']['b']['beats'][0]['notes'][0]['pitch'], 65)
        self.assertIsNone(st.mod.patterns[1].rows[42][0].note)
        self.assertEqual(st.mod.patterns[1].rows[42][0].effect, 22)
        before = st.song_path.read_bytes(), len(st.history)
        self.assertEqual(post(old, 'G-5 01 ... V40')[0], 400)
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)
        status, response = post(response['revision'], 'G-5 01 ... V40')
        self.assertEqual(status, 200, response)
        self.assertEqual(response['revision'], st.text_sha())

    def test_whole_tryout_worker_and_meters_render_the_native_pair(self):
        import queue
        import wave
        from vulturetracker import measure
        from vulturetracker.openmpt import LoadedModule
        st = self.state(self.native_song())
        st.meta['mix'] = {'volume': {'0': 23}, 'pan': {'0': 8}}
        st.cache_dir.mkdir(exist_ok=True)
        st.jobs = queue.PriorityQueue()
        key = st.key()
        st.renders = {key: {'status': 'queued'}}
        st._put(1, (key, None))
        st._put(9, ('close',))
        st._worker()
        self.assertEqual(st.renders[key]['status'], 'ready', st.renders[key])
        with wave.open(st.renders[key]['file'], 'rb') as rendered:
            actual = rendered.readframes(rendered.getnframes())
        bundle = st.prepared_playback(measure.RATE * 2)
        with LoadedModule(bundle['backing_it'], rate=measure.RATE, oversample=2, plan=bundle['plan']) as lm:
            expected = lm.render(measure.RATE)
        self.assertEqual(actual, expected)
        self.assertTrue(any(actual))
        mk = st.meter_key()
        st.meters = {'key': mk, 'status': 'queued', 'mix': st.mix()}
        st._meters(mk)
        self.assertEqual(st.meters['status'], 'ready', st.meters)
        self.assertGreater(st.meters['levels'][0]['db'], -100)
        self.assertEqual(st.meters['levels'][1]['db'], -120)

    def test_selected_tryout_meter_rows_and_agent_measure_reuse_export_snapshot(self):
        import queue
        import wave
        from vulturetracker import export, measure
        write_wav(self.base / 'tone.wav', RATE, [sine(220, seconds=1)])
        song = score_song()
        song['patterns']['a']['data'] = ''
        st = self.state(song)
        original = st.song_path.read_bytes()
        st.meta['orders'] = [1, 2]  # Starts during the cross-pattern tie.
        st.meta['mix'] = {'volume': {'0': 27}, 'pan': {'0': 8}}
        bundle = st.prepared_playback(48000)
        expected = export.render(export.snapshot(st.song, st.base_dir, region=(1, 0, 1, 47),
                                                 mix=st.mix(), tail=0))
        self.assertEqual(export.render(bundle['snapshot']), expected)
        self.assertTrue(any(expected[:44100]))  # The inherited tied voice plays at the selected start.
        st.cache_dir.mkdir(exist_ok=True)
        st.jobs = queue.PriorityQueue()
        key = st.key()
        st.renders = {key: {'status': 'queued'}}
        st._put(1, (key, None))
        st._put(9, ('close',))
        st._worker()
        self.assertEqual(st.renders[key]['status'], 'ready', st.renders[key])
        with wave.open(st.renders[key]['file'], 'rb') as rendered:
            self.assertEqual(rendered.readframes(rendered.getnframes()), expected)
        pcm, seconds = st.render_rows(1, 0, 47, tail=0)
        self.assertEqual(pcm, expected)
        self.assertEqual(seconds, 2)
        mk = st.meter_key()
        st.meters = {'key': mk, 'status': 'queued', 'mix': st.mix()}
        st._meters(mk)
        self.assertEqual(st.meters['status'], 'ready', st.meters)
        self.assertGreater(st.meters['levels'][0]['db'], -100)
        self.assertEqual(st.meters['levels'][1]['db'], -120)
        result = agent.run(st, 'measure', {'orders': [1, 2]})
        self.assertNotIn('error', result)
        self.assertEqual([o['order'] for o in result['per_order']], [1])
        self.assertEqual(st.song_path.read_bytes(), original)
        st.set_loop({'from': [1, 0], 'to': [1, 5]})
        self.assertEqual(st.meta['loop'], {'from': [1, 0], 'to': [1, 5]})

    def test_selected_render_to_slot_is_one_undo_and_retains_score(self):
        st = self.state(self.native_song())
        original = copy.deepcopy(st.song['score'])
        st.song_edit([dict(op='render_sample', order=0, r0=0, r1=4, chans=[0], tail=0)])
        self.assertEqual(st.song['score'], original)
        self.assertEqual(len(st.history), 1)
        self.assertEqual(len(st.song['samples']), 2)
        rendered = st.base_dir / st.song['samples'][2]['file']
        self.assertTrue(rendered.is_file())
        st.undo()
        self.assertEqual(st.song['score'], original)
        self.assertEqual(len(st.song['samples']), 1)

    def test_raw_inheritance_after_score_and_unused_authored_voice_references(self):
        song = self.native_song()
        song['samples'][2] = dict(song['samples'][1], name='Raw inherited')
        song['samples'][3] = dict(song['samples'][1], name='Unused score')
        song['score']['patterns']['a']['beats'][0]['notes'][0]['instrument'] = 2
        song['patterns']['a']['data'] = ''.join(f'{r:02d}: ... .. ... ...\n' for r in range(12)) + '12: C-5 .. ... ...\n'
        song['patterns']['unused'] = {'rows': 48, 'data': ''}
        unused = copy.deepcopy(song['score']['patterns']['a'])
        unused['beats'][0]['notes'][0]['instrument'] = 3
        song['score']['patterns']['unused'] = unused
        st = self.state(song)
        self.assertIsNone(st.error)
        self.assertEqual(st.facts['use'][0][0], [2])
        sounding = st.sounding(0, 12)
        self.assertEqual(next(s['sample'] for s in sounding if s['ch'] == 0), 2)
        self.assertIn(3, st.unused()['samples'])
        self.assertEqual(gui.voice_references(st.song, st.mod), {1, 2, 3})
        bad = copy.deepcopy(song)
        del bad['samples'][3]
        with self.assertRaisesRegex(SongError, 'missing samples'):
            gui.load_for_state(api.to_yaml(bad), self.base)


class TestNativeAdoptionState(unittest.TestCase):
    setUp = TestNativePlaybackPreparation.setUp
    native_song = TestNativePlaybackPreparation.native_song
    state = TestPreparedPlaybackBundle.state

    def adoption_song(self):
        song = self.native_song()
        song['patterns']['a']['data'] = (
            '00: ... .. ... ... | C-5 01 ... V40\n' +
            ''.join(f'{r:02d}: ... .. ... ...\n' for r in range(1, 4)) +
            '04: ... .. ... ... | === .. ... ...\n')
        return song

    def test_native_adoption_preserves_paired_audio_source_mix_and_undo(self):
        from vulturetracker.openmpt import LoadedModule
        write_wav(self.base / 'tone.wav', RATE, [sine(220, seconds=.5)])
        for instrument_mode, inherited in ((False, False), (True, False), (True, True)):
            song = self.adoption_song()
            if inherited:
                song['patterns']['a']['data'] = (
                    '00: ... .. ... ... | ... 01 ... V40\n'
                    '01: ... .. ... ... | C-5 .. ... ...\n'
                    '02: ... .. ... ...\n03: ... .. ... ...\n'
                    '04: ... .. ... ... | === .. ... ...\n')
            song['samples'][1]['loop'] = {'start': 0, 'end': RATE // 2}
            if instrument_mode:
                song['instruments'] = {1: {'sample': 1, 'nna': 'continue', 'fadeout': 128,
                                          'volume_envelope': {'nodes': [[0, 64], [5, 48], [20, 0]],
                                                              'sustain': [1, 1]}}}
            st = self.state(song)
            self.assertIsNone(st.error)
            st.meta['mix'] = {'volume': {'1': 27}, 'pan': {'1': 8}}
            original, mix = st.song_path.read_bytes(), copy.deepcopy(st.meta['mix'])
            pairs = {rate: st.prepared_playback(rate, whole=True) for rate in (44100, 48000, 88200, 96000)}
            preview = next(p for p in st.score_view()['raw_positions'] if p['ch'] == 1)
            self.assertEqual((preview['occurrence'], preview['end_row']), ('first', [4, 1]))
            st.score_edit({'op': 'promote_pattern', 'pattern': 0, 'track': 'guitar',
                           'cells': [{'row': 1 if inherited else 0, 'ch': 1}], 'occurrence': 'first',
                           'revision': st.text_sha()})
            self.assertFalse(st.score_view()['raw_positions'])
            self.assertEqual(st.meta['mix'], mix)
            self.assertIsNone(st.mod.patterns[0].rows[0][1].note)
            self.assertEqual(st.mod.patterns[0].rows[0][1].effect, 22)
            for rate, before in pairs.items():
                after = st.prepared_playback(rate, whole=True)
                with self.subTest(instruments=instrument_mode, inherited=inherited, rate=rate):
                    with LoadedModule(before['backing_it'], rate, 1, plan=before['plan']) as left:
                        a = left.render(rate, oversample=1, max_seconds=.6)
                    with LoadedModule(after['backing_it'], rate, 1, plan=after['plan']) as right:
                        b = right.render(rate, oversample=1, max_seconds=.6)
                    self.assertEqual(a, b)
                    self.assertTrue(any(a))
            self.assertEqual(len(st.history), 1)
            st.undo()
            self.assertEqual(st.song_path.read_bytes(), original)
            self.assertEqual(st.meta['mix'], mix)
            st.close()

    def test_native_adoption_write_failure_and_approved_source_are_atomic(self):
        st = self.state(self.adoption_song())
        edit = {'op': 'promote_pattern', 'pattern': 0, 'track': 'guitar', 'cells': [{'row': 0, 'ch': 1}],
                'occurrence': 'first', 'revision': st.text_sha()}
        before = st.song_path.read_bytes(), copy.deepcopy(st.history), copy.deepcopy(st.song)
        with patch.object(st, '_write_step', side_effect=OSError('adoption write failed')):
            with self.assertRaisesRegex(OSError, 'adoption write failed'):
                st.score_edit(edit)
        self.assertEqual((st.song_path.read_bytes(), st.history, st.song), before)
        st.song_edit([{'op': 'mark', 'what': 'pattern', 'key': 'a', 'approved': True}])
        before = st.song_path.read_bytes(), len(st.history)
        with self.assertRaisesRegex(ValueError, 'approved'):
            st.score_edit({**edit, 'revision': st.text_sha()})
        self.assertEqual((st.song_path.read_bytes(), len(st.history)), before)

    def test_native_adoption_preserves_qualified_attack_controls_in_parent_batch(self):
        from vulturetracker.openmpt import LoadedModule
        write_wav(self.base / 'tone.wav', RATE, [sine(220, seconds=.5)])
        for command in ('v48 X20', 'v32 M20', 'v64 D07'):
            song = self.adoption_song()
            song['patterns']['a']['data'] = song['patterns']['a']['data'].replace('... V40', command)
            song['samples'][1]['loop'] = {'start': 0, 'end': RATE // 2}
            song['instruments'] = {1: {'sample': 1, 'nna': 'continue', 'fadeout': 128}}
            st = self.state(song)
            self.assertIsNone(st.error)
            before = {rate: st.prepared_playback(rate, whole=True) for rate in (44100, 48000, 88200, 96000)}
            source = copy.copy(st.mod.patterns[0].rows[0][1])
            st.score_edit({'op': 'promote_pattern', 'pattern': 0, 'track': 'guitar', 'occurrence': 'first',
                           'cells': [{'row': 0, 'ch': 1}], 'revision': st.text_sha()})
            retained = st.mod.patterns[0].rows[0][1]
            self.assertEqual((retained.volcmd, retained.effect, retained.param),
                             (source.volcmd, source.effect, source.param))
            self.assertIsNone(retained.note)
            self.assertEqual(retained.instrument, 0)
            for rate, original in before.items():
                after = st.prepared_playback(rate, whole=True)
                with self.subTest(command=command, rate=rate):
                    with LoadedModule(original['backing_it'], rate, 1, plan=original['plan']) as lm:
                        expected = lm.render(rate, oversample=1, max_seconds=.6)
                    with LoadedModule(after['backing_it'], rate, 1, plan=after['plan']) as lm:
                        self.assertEqual(lm.render(rate, oversample=1, max_seconds=.6), expected)
            st.close()

    def test_native_structural_rename_clone_split_channel_move_and_reopen(self):
        st = self.state(self.native_song())
        original = st.song_path.read_bytes()
        st.song_edit([{'op': 'pattern_rename', 'old': 'a', 'new': 'intro'}])
        st.song_edit([{'op': 'channel_move', 'ch': 0, 'to': 2}])
        self.assertEqual(st.mod.native_score['plan']['events'][0]['ch'], 2)
        st.song_edit([{'op': 'pattern_clone', 'src': 'intro', 'name': 'copy'}])
        self.assertEqual(st.song['score']['patterns']['copy'], st.song['score']['patterns']['intro'])
        st.song_edit([{'op': 'pattern_rows', 'name': 'copy', 'rows': 12}])
        self.assertEqual(len(next(p for p in st.mod.patterns if p.name == 'copy').rows), 12)
        st.song_edit([{'op': 'pattern_split', 'pattern': 0, 'row': 12}])
        self.assertEqual(st.song['orders'], ['intro', 'intro_2', 'b'])
        self.assertEqual(st.song['score']['patterns']['intro']['beats'][0]['at'], [1, 13])
        self.assertEqual(len(set(st.song['score']['order_ids'])), 3)
        saved = copy.deepcopy(st.song)
        st.close()
        reopened = gui.State(st.song_path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertEqual(reopened.song, saved)
        for _ in range(5):
            reopened.undo()
        self.assertEqual(reopened.song_path.read_bytes(), original)

    def test_native_section_duplicate_select_loop_and_undo_are_atomic(self):
        song = self.native_song()
        song['sections'] = {'intro': [0, 1]}
        st = self.state(song)
        st.meta['loop'] = None
        before = st.song_path.read_bytes(), copy.deepcopy(st.meta), len(st.history)
        for action in ('select', 'loop'):
            st.section_edit({'name': 'intro', 'action': action})
            self.assertEqual(st.orders, (0, 1))
            self.assertEqual(st.prepared_playback(88200)['snapshot']['seek'], (0, 0))
            if action == 'loop':
                self.assertEqual(st.meta['loop'], {'from': [0, 0], 'to': [0, 47]})
            st.undo()
            self.assertEqual((st.song_path.read_bytes(), st.meta, len(st.history)), before)
        st.section_edit({'name': 'intro', 'action': 'duplicate', 'to': 2})
        self.assertEqual(st.song['score']['patterns']['a_copy1'], st.song['score']['patterns']['a'])
        self.assertEqual(len(set(st.song['score']['order_ids'])), 3)
        st.undo()
        self.assertEqual((st.song_path.read_bytes(), st.meta, len(st.history)), before)

    def test_native_structural_truncation_and_crossing_split_preserve_source(self):
        st = self.state(self.native_song())
        before = st.song_path.read_bytes(), copy.deepcopy(st.meta), len(st.history)
        for op in ({'op': 'pattern_rows', 'name': 'a', 'rows': 1},
                   {'op': 'pattern_split', 'pattern': 0, 'row': 1},
                   {'op': 'channel_remove', 'ch': 0}):
            with self.subTest(op=op), self.assertRaises(ValueError):
                st.song_edit([op])
            self.assertEqual((st.song_path.read_bytes(), st.meta, len(st.history)), before)

    def test_native_section_copy_preserves_internal_ties_and_measure_anchors(self):
        song = score_song()
        song['patterns']['a']['data'] = ''
        song['sections'] = {'both': [0, 2]}
        song['score']['measures'] = [
            {'id': 'bar', 'from': {'occurrence': 'first', 'at': [0, 1]},
             'to': {'occurrence': 'second', 'at': [0, 1]}, 'meter': [4, 4]}]
        st = self.state(song)
        self.assertIsNone(st.error)
        original = st.song_path.read_bytes()
        st.section_edit({'name': 'both', 'action': 'duplicate', 'to': 2})
        score = st.song['score']
        self.assertEqual(len(score['ties']), 2)
        self.assertEqual(len(score['measures']), 2)
        self.assertEqual(score['ties'][1]['from']['occurrence'], score['order_ids'][2])
        self.assertEqual(score['ties'][1]['to']['occurrence'], score['order_ids'][3])
        self.assertEqual(score['measures'][1]['from']['occurrence'], score['order_ids'][2])
        self.assertEqual(score['measures'][1]['to']['occurrence'], score['order_ids'][3])
        self.assertNotEqual(score['measures'][0]['id'], score['measures'][1]['id'])
        st.undo()
        self.assertEqual(st.song_path.read_bytes(), original)


class TestNativeTempoSeekFrames(unittest.TestCase):
    def test_plan_copies_map_and_seek_rounds_global_piecewise_seconds_without_engine(self):
        from vulturetracker import openmpt as om, tablature as tab
        from tests.test_tablature import plan_fixture
        song, raw = plan_fixture()
        raw[0].rows[12][6].effect, raw[0].rows[12][6].param = 20, 137
        raw[1].rows[0][6].effect, raw[1].rows[0][6].param = 20, 60
        for rate in (44100, 48000, 88200, 96000):
            plan = tab.playback_plan(song, raw, rate)
            module = om.LoadedModule.__new__(om.LoadedModule)
            module._has_groups = False
            module._set_plan(plan, rate)
            clock = tab.TempoClock(plan['tempo'], plan['tempos'])
            for order, row in ((0, 12), (0, Fraction(239, 13)), (1, 0), (1, Fraction(17, 3))):
                at = Fraction(*plan['occurrences'][order]['at']) + row * Fraction(1, 12)
                frames = clock.seconds_at(at) * rate
                expected = (2 * frames.numerator + frames.denominator) // (2 * frames.denominator)
                self.assertEqual(module._native_order_frame(order, row), expected)
            plan['tempos'][1]['bpm'] = 255
            self.assertEqual(module._native_plan['tempos'][1]['bpm'], 137)
            self.assertEqual(module._native_order_frame(2, 0), module._native_end)
            # __del__ must not attempt a native destroy for this scheduler-only object.
            module._mod = module._ext = None


class TestNativeLoadedModule(unittest.TestCase):
    setUp = TestNativePlaybackPreparation.setUp
    native_song = TestNativePlaybackPreparation.native_song

    def test_technique_gates_match_explicit_reference_releases_at_four_rates(self):
        song = self.native_song()
        first = song['score']['patterns']['a']['beats'][0]
        first['at'], first['written'] = [0, 1], {'value': 4}
        song['module']['tempo'] = 120
        song['samples'][1]['sustain_loop'] = {'start': 0, 'end': 512}
        for effect, value in (('staccato', 8), ('palm_mute', 32), ('dead', 64)):
            for rate in (44100, 48000, 88200, 96000):
                with self.subTest(effect=effect, rate=rate):
                    gated, reference = copy.deepcopy(song), copy.deepcopy(song)
                    gated['score']['patterns']['a']['beats'][0]['notes'][0][effect] = True
                    reference['score']['patterns']['a']['beats'][0]['written'] = {'value': value}
                    outputs = []
                    for source in (gated, reference):
                        prepared = api.prepare_playback(source, self.base, rate)
                        with self.native(prepared, rate) as module:
                            outputs.append(module.render(rate, oversample=1, floats=True, max_seconds=1))
                    self.assertEqual(outputs[0], outputs[1])

    def prepared(self, rate=48000):
        return api.prepare_playback(self.native_song(), self.base, rate)

    def native(self, prepared, rate, oversample=1):
        from vulturetracker.openmpt import LoadedModule, OpenMPTError
        try:
            return LoadedModule(prepared['backing_it'], rate, oversample, plan=prepared['plan'])
        except OpenMPTError as exc:
            if 'requires' not in str(exc):
                raise
            # Promotion CI must set VT_REQUIRE_NATIVE_SCORE=1: missing patched binaries then fail, never skip.
            if os.environ.get('VT_REQUIRE_NATIVE_SCORE') == '1':
                self.fail(str(exc))
            self.skipTest(str(exc))

    def test_missing_capability_destroys_extension_and_rate_mismatch_never_allocates(self):
        from vulturetracker import openmpt as om
        prepared = self.prepared()
        module = om.LoadedModule.__new__(om.LoadedModule)
        with patch.object(om.LoadedModule, '_interface', side_effect=om.OpenMPTError('requires vt_tail')):
            with self.assertRaisesRegex(om.OpenMPTError, 'requires vt_tail'):
                module.__init__(prepared['backing_it'], 48000, 1, plan=prepared['plan'])
        self.assertIsNone(module._ext)
        self.assertIsNone(module._mod)
        module.close()  # No double destroy after partial initialization.
        with patch.object(om._lib, 'openmpt_module_ext_create_from_memory') as create:
            with self.assertRaisesRegex(ValueError, 'actual mixer rate'):
                om.LoadedModule(prepared['backing_it'], 48000, 2, plan=prepared['plan'])
        create.assert_not_called()

    def test_missing_context_capability_refuses_before_mixer_initialization(self):
        from vulturetracker import openmpt as om
        prepared = self.prepared()
        plan = copy.deepcopy(prepared['plan'])
        for key, event in enumerate((e for e in plan['events'] if e['type'] == 'note_on'), 1):
            event.update(context=key, context_open=True, context_close=True)
        original = om.LoadedModule._interface
        def interface(module, name, structure):
            if name == b'vt_score_contexts':
                raise om.OpenMPTError('requires vt_score_contexts')
            return original(module, name, structure)
        module = om.LoadedModule.__new__(om.LoadedModule)
        with patch.object(om.LoadedModule, '_interface', interface), patch.object(
                om._lib, 'openmpt_module_read_interleaved_stereo') as read:
            with self.assertRaisesRegex(om.OpenMPTError, 'vt_score_contexts'):
                module.__init__(prepared['backing_it'], 48000, 1, plan=plan)
        read.assert_not_called()
        self.assertIsNone(module._ext)

    def test_consumer_order_identity_inheritance_rate_guards_and_cancellation(self):
        from vulturetracker import openmpt as om
        prepared = self.prepared()
        plan = copy.deepcopy(prepared['plan'])
        # Tighten the consumer schedule only; engine correctness is exercised with actual preparation below.
        for event, frame in zip(plan['events'], (0, 2, 2, 4)):
            event['frame'] = frame
            event['source_instrument'] = 0
            event['volume'] = None
        plan['duration']['frames'] = 4
        calls, serial = [], iter((2**60 + 1, 2**60 + 2))
        def dispatch(ext, rate, off_count, offs, note_count, notes, identities):
            calls.append(('batch', off_count, note_count))
            for i in range(off_count):
                calls.append(('off', offs[i]))
            for i in range(note_count):
                handle = next(serial)
                calls.append(('on', notes[i * 4 + 2], notes[i * 4 + 3], handle))
                identities[i] = handle
            return 1
        interfaces = [SimpleNamespace(configure=lambda *args: 1),
                      SimpleNamespace(dispatch=dispatch),
                      SimpleNamespace(begin=lambda *args: calls.append(('tail',)) or 1)]
        with patch.object(om.LoadedModule, '_interface', side_effect=interfaces):
            with om.LoadedModule(prepared['backing_it'], 48000, 1, plan=plan) as module:
                plan['events'][0]['source_instrument'] = 99  # The paired schedule was captured at creation.
                with self.assertRaisesRegex(ValueError, 'actual mixer rate'):
                    module.render(44100, oversample=1)
                with self.assertRaisesRegex(ValueError, 'repeat'):
                    module.render(48000, repeat=-2, oversample=1)
                with self.assertRaisesRegex(ValueError, 'seek'):
                    module.order_start(999)
                with self.assertRaisesRegex(ValueError, 'row scanning'):
                    module.row_starts()
                out = module.render(48000, oversample=1, max_seconds=4 / 48000)
                self.assertEqual(len(out), 4 * 4)
                self.assertEqual(module._handles, {})
                self.assertEqual(len(module.render(48000, oversample=1, max_seconds=2 / 48000)), 2 * 4)
        self.assertEqual(calls, [('batch', 0, 1), ('on', 0, -1, 2**60 + 1),
                                ('batch', 1, 1), ('off', 2**60 + 1), ('on', 0, -1, 2**60 + 2),
                                ('tail',), ('batch', 1, 0), ('off', 2**60 + 2)])
        for answers in ((True,), (False, True)):
            serial = iter((2**60 + 3,))
            cancelled = iter(answers)
            with patch.object(om.LoadedModule, '_interface', side_effect=interfaces):
                with om.LoadedModule(prepared['backing_it'], 48000, 1, plan=prepared['plan']) as module:
                    with self.assertRaisesRegex(ValueError, 'Export cancelled'):
                        module.render(48000, oversample=1, cancel=lambda: next(cancelled))
                    self.assertEqual(module._native_frame, 0 if len(answers) == 1 else prepared['plan']['events'][0]['frame'])
            self.assertIsNone(module._ext)

    def test_actual_prepared_fractional_onsets_releases_float_and_int_tail(self):
        import numpy as np
        # A sustained DC sample makes both releases observable without confusing a finished one-shot with key-off.
        write_wav(self.base / 'tone.wav', 48000, [[10000] * 128 + [0] * 128])
        song = self.native_song()
        song['module']['tempo'] = 137
        song['samples'][1]['sustain_loop'] = {'start': 0, 'end': 128}
        with self.native(api.prepare_playback(song, self.base, 48000), 48000):
            pass  # Refuse/skip once, outside the per-rate subtests, when the loaded library is unpatched.
        for rate in (44100, 48000, 88200, 96000):
            prepared = api.prepare_playback(song, self.base, rate)
            events = prepared['plan']['events']
            end = prepared['plan']['duration']['frames']
            for floats in (False, True):
                with self.subTest(rate=rate, floats=floats), self.native(prepared, rate) as module:
                    pcm = module.render(rate, oversample=1, floats=floats, max_seconds=(end + 2048) / rate)
                    x = np.frombuffer(pcm, '<f4' if floats else '<i2').reshape(-1, 2)
                    self.assertEqual(len(x), end + 2048)
                    on, off, second, final = (event['frame'] for event in events)
                    self.assertFalse(np.any(x[:on]))
                    self.assertTrue(np.any(x[on:on + 512]))
                    self.assertFalse(np.any(x[off + 1024:second]))
                    self.assertTrue(np.any(x[second:final]))
                    self.assertFalse(np.any(x[final + 1024:]))
                    self.assertTrue(module._in_tail)
                    self.assertEqual(module._event_index, len(events))
                    self.assertEqual(module._handles, {})

    def test_actual_oversampling_uses_plan_mixer_rate_and_existing_decimator(self):
        prepared = self.prepared(96000)
        with self.native(prepared, 48000, 2) as module:
            pcm = module.render(48000, oversample=2, max_seconds=0.25, floats=True)
        self.assertEqual(len(pcm), 12000 * 8)

    def test_native_repeat_restarts_both_streams_at_the_exact_arrangement_boundary(self):
        prepared = self.prepared(48000)
        end = prepared['plan']['duration']['frames']
        with self.native(prepared, 48000) as reference:
            first = reference.render(48000, oversample=1, floats=True, max_seconds=(end + 0.25) / 48000)
            tail = reference.render(48000, oversample=1, floats=True, max_seconds=2048 / 48000)
        for repeat in (1, 2, -1):
            passes = 3 if repeat == -1 else repeat + 1
            frames = passes * end + (0 if repeat == -1 else 2048)
            with self.subTest(repeat=repeat), self.native(prepared, 48000) as module:
                actual = module.render(48000, repeat=repeat, oversample=1, floats=True,
                                       max_seconds=(frames + 0.25) / 48000)
                self.assertEqual(actual, first * passes + (b'' if repeat == -1 else tail))
                self.assertEqual(module._native_frame, end if repeat == -1 else end + 2048)


    def seek_song(self):
        song = score_song()
        song['module']['tempo'] = 137
        song['samples'][1]['loop'] = {'start': 0, 'end': 1000}
        song['instruments'] = {1: {'sample': 1, 'nna': 'continue', 'fadeout': 128,
                                   'volume_envelope': {'nodes': [[0, 64], [30, 32], [60, 0]], 'sustain': 0}}}
        song['patterns']['a']['data'] = (
            '00: ... 01 ... V40 | ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... ... | C-3 01 ... ...\n'
            + '... .. ... ...\n' * 5 + '06: ... .. ... V20\n')
        song['patterns']['b']['data'] = '00: ... .. ... V60\n'
        beats = song['score']['patterns']['a']['beats']
        first = copy.deepcopy(beats[0])
        first.update(id='first', at=[1, 1], notes=[dict(first['notes'][0], instrument=0)])
        second = copy.deepcopy(first)
        second.update(id='second', at=[2, 1])
        second['notes'][0].update(id='second_note', fret=3, pitch=67)
        beats[-1]['notes'][0]['instrument'] = 0
        song['score']['patterns']['a']['beats'] = [first, second, beats[-1]]
        song['score']['patterns']['b']['beats'][0]['notes'][0]['instrument'] = 0
        song['orders'].append('a')
        song['score']['order_ids'].append('third')
        return song

    @staticmethod
    def seek_frame(rate, order, row):
        exact = (4 * order + Fraction(row, 12)) * 60 * rate / 137
        return exact.numerator // exact.denominator + (2 * (exact.numerator % exact.denominator) >= exact.denominator)

    def test_native_order_seek_matches_fresh_paired_replay_with_memory_ties_nna_and_v(self):
        song = self.seek_song()
        with self.native(api.prepare_playback(song, self.base, 48000), 48000):
            pass
        for rate in (48000, 96000):
            prepared = api.prepare_playback(song, self.base, rate)
            for floats in (False, True):
                with self.native(prepared, rate) as module:
                    module.render(rate, oversample=1, floats=floats, max_seconds=0.1)
                    for order, row in ((0, 24), (1, 0), (1, 3), (2, 12), (3, 0), (0, 0)):
                        target = self.seek_frame(rate, order, row)
                        with self.subTest(rate=rate, floats=floats, order=order, row=row), self.native(prepared, rate) as reference:
                            # Matching partitions avoid ordinary OpenMPT's block-dependent rounding under Vxx.
                            reference.render(rate, oversample=1, floats=floats, max_seconds=(target + 0.25) / rate)
                            expected = reference.render(rate, oversample=1, floats=floats, max_seconds=2048 / rate)
                            self.assertEqual(module.order_start(order, row), target / rate)
                            self.assertEqual(module._native_frame, target)
                            self.assertEqual(module._in_tail, order == 3)
                            self.assertEqual(module._event_index, sum(e['frame'] <= target for e in prepared['plan']['events']))
                            actual = module.render(rate, oversample=1, floats=floats, max_seconds=2048 / rate)
                            self.assertEqual(actual, expected)

    def test_native_seek_cancellation_is_bounded_transactional_and_retryable(self):
        import ctypes as C
        from vulturetracker import openmpt as om
        prepared = api.prepare_playback(self.seek_song(), self.base, 96000)
        with self.native(prepared, 48000, 2) as module:
            module.render(48000, oversample=2, max_seconds=0.2)
            original = module._ext, module._native_frame, module._event_index, dict(module._handles)
            read = om.LoadedModule._native_read
            answers = iter((False, False, False, True))
            with patch.object(om.LoadedModule, '_native_read', autospec=True, side_effect=read) as reads, \
                 patch.object(om._lib, 'openmpt_module_ext_destroy', wraps=om._lib.openmpt_module_ext_destroy) as destroy:
                with self.assertRaisesRegex(ValueError, 'Export cancelled'):
                    module.order_start(1, 3, cancel=lambda: next(answers))
                self.assertEqual(reads.call_count, 2)
                self.assertTrue(all(call.args[2] <= 4096 and C.sizeof(call.args[3]) == 4096 * 2 * 4
                                    for call in reads.call_args_list))
                destroy.assert_called_once()
            self.assertEqual((module._ext, module._native_frame, module._event_index, module._handles), original)
            for order, row in ((-1, 0), (0, 48), (3, 1), (4, 0), (True, 0)):
                with self.subTest(order=order, row=row), self.assertRaises(ValueError):
                    module.order_start(order, row)
            self.assertEqual(module._native_frame, original[1])
            target = self.seek_frame(96000, 1, 3)
            self.assertEqual(module.order_start(1, 3), target / 96000)
            self.assertFalse(module._in_tail)
            with self.native(prepared, 96000) as reference:
                reference.render(96000, oversample=1, floats=True, max_seconds=(target + 0.25) / 96000)
                raw = reference.render(96000, oversample=1, floats=True, max_seconds=4096 / 96000)
            import numpy as np
            from vulturetracker.resample import decimate, lowpass_fir
            expected = decimate(np.frombuffer(raw, '<f4').reshape(-1, 2), 2, lowpass_fir(0.45 / 2)).astype('<f4').tobytes()
            self.assertEqual(module.render(48000, oversample=2, floats=True, max_seconds=4096 / 96000), expected)


if __name__ == '__main__':
    unittest.main()
