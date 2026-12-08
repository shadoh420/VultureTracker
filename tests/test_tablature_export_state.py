"""Percussion MIDI and native GP5 export state tests."""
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
from tests.test_tablature_sync import score_song, repeat_song


class TestPercussionMidi(unittest.TestCase):
    """Drum keys use the shared State/plan but one fixed MIDI percussion route."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        write_wav(self.base / 'tone.wav', RATE, [sine(440)])

    def song(self, source=None):
        song = copy.deepcopy(source or score_song())
        song['samples'] = {1: dict(file='tone.wav'), 2: dict(file='tone.wav')}
        song['instruments'] = {1: dict(name='Kit', keymap=[
            dict(notes='C-0..B-9', sample=1, play_note='C-5'),
            dict(notes='F#3', sample=2, play_note='C-5')])}
        song['score']['tracks']['guitar'].update(
            tuning=[0] * 6, midi=dict(bank=128, program=0, source_pan=dict(value=63, mixer_pan=32)))
        for ch in song['module']['channels']:
            ch.update(pan=32, volume=64)
        for pattern in song['patterns'].values():
            pattern['data'] = ''
        for pattern in song['score']['patterns'].values():
            for beat in pattern['beats']:
                for note in beat['notes']:
                    key = 36 if note['string'] == 1 else 42
                    note.update(pitch=key, fret=key, velocity=95)
                    note.pop('let_ring', None)
        return song

    def converted(self, song, **options):
        from vulturetracker import export
        from tests.test_workflow import TestNativeMidi
        snap = export.snapshot(song, self.base, tail=0, **options)
        data, report = export.native_to_midi(snap)
        mid, events = TestNativeMidi.read(self, data)
        return snap, report, mid, events

    def second_track(self, song, percussion=True):
        track = song['score']['tracks']['guitar']
        track['channels'], track['tuning'] = [0, 1, 2], [0] * 3
        other = copy.deepcopy(track)
        other['channels'] = [3, 4, 5]
        if not percussion:
            other.update(tuning=[64, 59, 55], midi=dict(program=25))
        song['score']['tracks']['other'] = other
        beat = copy.deepcopy(song['score']['patterns']['a']['beats'][0])
        beat.update(id='other', track='other')
        beat['notes'] = [dict(id='other', string=1, pitch=38 if percussion else 64,
                              fret=38 if percussion else 0, velocity=95)]
        song['score']['patterns']['a']['beats'].append(beat)
        return other, beat

    def test_authored_keys_keymap_ties_and_single_fixed_initialization(self):
        from vulturetracker.itreader import read_it
        snap, report, mid, events = self.converted(self.song())
        mod, _ = read_it(snap['render_it'])
        self.assertEqual(mod.instruments[0].keymap[36], (60, 1))
        self.assertEqual(mod.instruments[0].keymap[42], (60, 2))
        attacks = [(Fraction(at, mid.ticks_per_beat), m.note, m.velocity)
                   for _, at, m in events if m.type == 'note_on']
        expected = [(Fraction(*e['at']), e['pitch'], e['velocity'])
                    for e in snap['plan']['events'] if e['type'] == 'note_on']
        self.assertEqual(sorted(attacks), sorted(expected))
        releases = [(Fraction(at, mid.ticks_per_beat), m.note)
                    for _, at, m in events if m.type == 'note_off']
        self.assertEqual(sorted(releases), sorted((Fraction(*v['release']), v['pitch']) for v in report['voices']))
        self.assertTrue(all(m.channel == 9 for _, _, m in events if hasattr(m, 'channel')))
        self.assertEqual([m.program for _, _, m in events if m.type == 'program_change'], [0])
        self.assertEqual(sorted((m.control, m.value) for _, _, m in events if m.type == 'control_change'),
                         sorted([(7, 127), (10, 63), (11, 127), (93, 0), (91, 0), (95, 0), (92, 0)]))
        self.assertFalse(any(m.type == 'pitchwheel' for _, _, m in events))

    def test_ghost_staccato_preserves_drum_key_and_performed_velocity_gate(self):
        song = self.song()
        song['score']['ties'] = []
        first = song['score']['patterns']['a']['beats'][0]
        first['notes'] = [dict(first['notes'][0], pitch=38, fret=38, ghost=True, staccato=True)]
        song['score']['patterns']['a']['beats'] = [first]
        song['score']['patterns']['b']['beats'] = []
        _, _, mid, events = self.converted(song)
        self.assertEqual([(Fraction(at, mid.ticks_per_beat), m.type, m.channel, m.note, m.velocity)
                          for _, at, m in events if m.type in ('note_on', 'note_off')],
                         [(Fraction(0), 'note_on', 9, 38, 79),
                          (Fraction(1, 2), 'note_off', 9, 38, 0)])
        self.assertEqual(first['notes'][0]['velocity'], 95)

    def test_compatible_tracks_share_drums_and_melodic_sibling_keeps_other_route(self):
        for percussion in (True, False):
            with self.subTest(percussion=percussion):
                song = self.song()
                self.second_track(song, percussion)
                _, report, _, events = self.converted(song)
                other = next(v for v in report['voices'] if v['source_channel'] == 3)
                self.assertEqual(other['midi_channel'] == 9, percussion)
                self.assertEqual(other['pitch'], 38 if percussion else 60)
                self.assertTrue(all(v['midi_channel'] == 9 for v in report['voices'] if v['source_channel'] < 3))
                self.assertFalse(any(m.type == 'control_change' and m.channel == 9 and m.control in (0, 32, 6, 38, 100, 101)
                                     for _, _, m in events))

    def test_same_key_overlap_refused_across_lanes_voices_and_tracks(self):
        for kind in ('lane', 'voice', 'track'):
            song = self.song()
            first = song['score']['patterns']['a']['beats'][0]
            if kind == 'lane':
                first['notes'][1].update(pitch=36, fret=36)
            elif kind == 'voice':
                other = copy.deepcopy(first)
                other.update(id='voice', voice=1)
                other['notes'] = [dict(first['notes'][0], id='voice')]
                song['score']['patterns']['a']['beats'].append(other)
            else:
                _, other = self.second_track(song)
                other['notes'][0].update(pitch=36, fret=36)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'percussion key 36 overlaps'):
                self.converted(song)

    def test_fixed_program_pan_volume_expression_conflicts_are_atomic(self):
        from vulturetracker import export
        for kind in ('program', 'pan', 'volume', 'expression'):
            song = self.song()
            other, beat = self.second_track(song)
            # Even non-overlapping drum tracks cannot switch fixed channel state.
            beat['at'] = [2, 1]
            if kind == 'program':
                other['midi']['program'] = 1
            elif kind == 'pan':
                other['midi']['source_pan']['value'] = 64
            elif kind == 'volume':
                song['module']['channels'][3]['volume'] = 32
            else:
                song['samples'][2]['global_volume'] = 32
            snap = export.snapshot(song, self.base, tail=0)
            before = copy.deepcopy(snap)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'identical fixed'):
                export.native_to_midi(snap)
            self.assertEqual(snap, before)
            self.assertEqual(list(self.base.iterdir()), [self.base / 'tone.wav'])

    def test_raw_controls_attacks_and_forged_pitch_or_fade_refused(self):
        from vulturetracker import export
        from tests.test_workflow import TestNativeMidi
        for raw, reason in (('06: ... .. ... X80', 'volume/pan changes'),
                            ('06: ... .. ... M20', 'volume/pan changes'),
                            ('24: C-3 01 ... ...\n30: === .. ... ...', 'raw percussion attacks')):
            song = self.song()
            TestNativeMidi.raw(self, song, raw)
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, reason):
                self.converted(song)
        snap, _, _, _ = self.converted(self.song())
        first = next(e for e in snap['plan']['events'] if e['type'] == 'note_on')
        for kind in ('pitch', 'fade'):
            altered = copy.deepcopy(snap)
            if kind == 'pitch':
                altered['plan']['events'].append(dict(first, type='pitch', semitones=1))
            else:
                altered['plan']['midi_fades'] = [dict(id='fade', track='guitar', ticks=0, ordinal=0, at=[0, 1])]
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'percussion .* (controls|fades)'):
                export.native_to_midi(altered)

    def test_repeated_keys_boundaries_range_and_muting(self):
        song = self.song(repeat_song())
        for i, pattern in enumerate(song['score']['patterns'].values()):
            pattern['beats'][0]['notes'][0].update(pitch=(1, 100, 38)[i], fret=(1, 100, 38)[i])
        _, _, mid, events = self.converted(song)
        self.assertEqual([(Fraction(at, mid.ticks_per_beat), m.note) for _, at, m in events if m.type == 'note_on'],
                         [(Fraction(q), k) for q, k in ((0, 1), (4, 100), (8, 1), (12, 100), (16, 38))])
        song = self.song()
        song['score']['ties'] = []
        song['score']['patterns']['a']['beats'] = song['score']['patterns']['a']['beats'][:1]
        first = song['score']['patterns']['a']['beats'][0]
        first['notes'] = first['notes'][:1]
        second = copy.deepcopy(first)
        second.update(id='second', at=[1, 1])
        second['notes'][0]['id'] = 'second'
        song['score']['patterns']['a']['beats'].append(second)
        _, _, mid, events = self.converted(song)
        self.assertEqual([m.type for _, at, m in events if at == mid.ticks_per_beat and m.type.startswith('note_')],
                         ['note_off', 'note_on'])
        song['patterns']['a']['data'] = '00: ... .. ... X40\n'
        _, _, _, events = self.converted(song, region=(0, 12, 0, 17))
        self.assertEqual([m.value for _, _, m in events if m.type == 'control_change' and m.control == 10], [32])
        self.assertEqual([m.note for _, _, m in events if m.type == 'note_on'], [36])
        self.assertEqual(self.converted(song, muted=list(range(6)))[1]['note_count'], 0)

    def test_actual_imported_kit_state_edit_undo_reopen_and_export(self):
        from tests.test_gpimport import TestPercussionInterchange, TestTgInterchange
        from vulturetracker import export, tgimport
        source = self.base / 'drums.tg'
        source.write_bytes(TestTgInterchange.archive(TestPercussionInterchange.xml()))
        path = self.base / 'drums.yaml'
        song, _ = tgimport.import_tg(source, path, self.base / 'samples')
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        snap, report, _, _ = self.converted(st.song)
        ons = [e for e in snap['plan']['events'] if e['type'] == 'note_on']
        self.assertTrue(all(e['instrument'] == e['source_instrument'] ==
                            song['score']['tracks']['t1']['instrument'] for e in ons))
        first_pattern = next(iter(st.song['score']['patterns']))
        first = st.song['score']['patterns'][first_pattern]['beats'][0]
        before = path.read_bytes()
        st.score_edit(dict(revision=st.text_sha(), op='note_set', pattern=first_pattern,
                           beat=first['id'], note=dict(id=first['notes'][0]['id'], pitch=38)))
        self.assertEqual(st.song['score']['patterns'][first_pattern]['beats'][0]['notes'][0]['pitch'], 38)
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.close()
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        again = export.snapshot(reopened.song, self.base, tail=0)
        self.assertEqual(export.native_to_midi(again)[1]['voices'], report['voices'])
        destination = self.base / 'export'
        job = export.prepare(reopened, dict(fmt='mid', destination=str(destination)))
        self.assertFalse(destination.exists())
        result = export.run(job, lambda *args: self.fail('MIDI must not render audio'))
        self.assertEqual(result['status'], 'done')
        self.assertEqual(len(list(destination.glob('*.mid'))), 1)

    def test_actual_mixed_import_preserves_instrument_assignment_in_both_orders(self):
        import xml.etree.ElementTree as ET
        from tests.test_gpimport import TestPercussionInterchange, TestTgInterchange
        from vulturetracker import export, tgimport
        from vulturetracker.itreader import read_it
        for drum_first in (True, False):
            root = ET.fromstring(TestPercussionInterchange.xml())
            target = root.find('TGSong')
            channel = copy.deepcopy(target.find('TGChannel'))
            channel.find('id').text = '2'
            channel.find('bank').text = '0'
            target.append(channel)
            guitar = copy.deepcopy(target.find('TGTrack'))
            guitar.find('channelId').text = '2'
            for string in guitar.findall('TGString'):
                string.text = '64'
            for note in guitar.findall('.//note'):
                note.set('value', '0')
            target.insert(len(target) if drum_first else list(target).index(target.find('TGTrack')), guitar)
            folder = self.base / str(drum_first)
            folder.mkdir()
            source = folder / 'mixed.tg'
            source.write_bytes(TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
            song, _ = tgimport.import_tg(source, folder / 'song.yaml', folder / 'samples')
            snap = export.snapshot(song, folder, tail=0)
            mod, _ = read_it(snap['render_it'])
            _, report = export.native_to_midi(snap)
            notes = {e['id']: e for e in snap['plan']['events'] if e['type'] == 'note_on'}
            with self.subTest(drum_first=drum_first):
                for voice in report['voices']:
                    event = notes[voice['id']]
                    track = next(t for t in song['score']['tracks'].values() if event['ch'] in t['channels'])
                    self.assertEqual(event['instrument'], track['instrument'])
                    self.assertEqual(event['source_instrument'], track['instrument'])
                    drum = track['midi']['bank'] == 128
                    instrument = mod.instruments[track['instrument'] - 1]
                    mapped, sample = instrument.keymap[event['pitch']]
                    self.assertGreater(mod.samples[sample - 1].length, 0)
                    self.assertEqual(voice['pitch'], event['pitch'] if drum else mapped)
                    self.assertEqual(voice['midi_channel'] == 9, drum)
                    if drum:
                        self.assertEqual(mapped, 60)
                drum_track = next(t for t in song['score']['tracks'].values() if t['midi']['bank'] == 128)
                keymap = mod.instruments[drum_track['instrument'] - 1].keymap
                self.assertNotEqual(keymap[36][1], keymap[38][1])

    def test_conflict_prepare_never_creates_destination_or_changes_state(self):
        from vulturetracker import export
        song = self.song()
        other, _ = self.second_track(song)
        other['midi']['program'] = 8
        path = self.base / 'conflict.yaml'
        path.write_bytes(api.to_yaml(song).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        before = path.read_bytes(), len(st.history)
        destination = self.base / 'refused'
        with self.assertRaisesRegex(ValueError, 'identical fixed'):
            export.prepare(st, dict(fmt='mid', destination=str(destination)))
        self.assertFalse(destination.exists())
        self.assertEqual((path.read_bytes(), len(st.history)), before)

    def ring_song(self):
        song = self.song()
        song['score']['ties'] = []
        first = song['score']['patterns']['a']['beats'][0]
        first['notes'] = first['notes'][:1]
        second = copy.deepcopy(first)
        second.update(id='second', at=[1, 1])
        second['notes'][0].update(id='second', pitch=38, fret=38)
        song['score']['patterns']['a']['beats'] = [first, second]
        song['score']['patterns']['b']['beats'] = []
        return song

    def test_let_ring_state_edit_undo_redo_reopen_and_distinct_key_midi(self):
        song = self.ring_song()
        path = self.base / 'ring.yaml'
        path.write_bytes(api.to_yaml(song).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)
        before, history = path.read_bytes(), len(st.history)
        st.score_edit(dict(revision=st.text_sha(), op='note_set', pattern='a', beat='chord',
                           note=dict(id='e', let_ring=True)))
        self.assertEqual(len(st.history), history + 1)
        saved = path.read_bytes()
        st.undo()
        self.assertEqual(path.read_bytes(), before)
        st.undo(redo=True)
        self.assertEqual(path.read_bytes(), saved)
        st.close()
        reopened = gui.State(path, headless=True)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.error)
        self.assertTrue(reopened.song['score']['patterns']['a']['beats'][0]['notes'][0]['let_ring'])
        snap, _, mid, events = self.converted(reopened.song)
        self.assertTrue(next(e for e in snap['plan']['events'] if e['id'] == 'first/e' and e['type'] == 'note_on')['hold'])
        self.assertEqual([(Fraction(at, mid.ticks_per_beat), m.type, m.channel, m.note)
                          for _, at, m in events if m.type in ('note_on', 'note_off')],
                         [(Fraction(0), 'note_on', 9, 36), (Fraction(1), 'note_on', 9, 38),
                          (Fraction(2), 'note_off', 9, 36), (Fraction(2), 'note_off', 9, 38)])

    def test_let_ring_same_key_overlap_refuses_midi_publication_atomically(self):
        from vulturetracker import export
        song = self.ring_song()
        first, second = song['score']['patterns']['a']['beats']
        first['notes'][0]['let_ring'] = True
        second['notes'][0].update(pitch=36, fret=36)
        path = self.base / 'same-key.yaml'
        path.write_bytes(api.to_yaml(song).encode())
        st = gui.State(path, headless=True)
        self.addCleanup(st.close)
        self.assertIsNone(st.error)  # Native identities remain independently representable.
        before = path.read_bytes(), len(st.history)
        destination = self.base / 'refused-ring'
        with self.assertRaisesRegex(ValueError, 'percussion key 36 overlaps'):
            export.prepare(st, dict(fmt='mid', destination=str(destination)))
        self.assertFalse(destination.exists())
        self.assertEqual((path.read_bytes(), len(st.history)), before)


class TestNativeGp5Export(unittest.TestCase):
    """Pure GP5 bytes, checked through the existing strict native importer."""

    flags = ('ghost', 'accent', 'heavy_accent', 'staccato', 'dead', 'palm_mute', 'let_ring')

    @staticmethod
    def fixture():
        from tests.test_tablature import beat, note
        song = score_song()
        song['module'].update(title='GP5 caf\u00e9', message='Literal source notes')
        song['patterns']['a']['data'] = ''
        track = song['score']['tracks']['guitar']
        track.update(name='Guitar caf\u00e9', color='#123456', midi=dict(program=25, bank=0),
                     key=dict(fifths=-1, mode='minor'),
                     lyrics=dict(from_measure=2, text='one  caf\u00e9\r\nthree\tfour'))
        def n(identity, pitch=64, lane=1, fret=0):
            return dict(note(identity, pitch, lane, fret), velocity=95)
        song['score']['patterns']['a']['beats'] = [
            beat('chord', [0, 1], [n('e'), n('c', 60, 2, 1)]),
            dict(beat('dot', [1, 1], [n('dot', 65, 1, 1)]), written=dict(value=4, dots=1, tuplet=[1, 1])),
            beat('eighth', [5, 2], [], 8),
            beat('tail', [3, 1], [n('tail')]),
            beat('voice2', [0, 1], [n('low', 55, 3, 0)], 2, voice=1),
            beat('voice2rest', [2, 1], [], 2, voice=1)]
        song['score']['patterns']['b']['beats'] = [
            beat('head', [0, 1], [n('head')]),
            beat('triplet1', [1, 1], [n('t1', 65, 1, 1)], 8, [3, 2]),
            beat('triplet2', [4, 3], [n('t2', 67, 1, 3)], 8, [3, 2]),
            beat('triplet3', [5, 3], [n('t3', 69, 1, 5)], 8, [3, 2]),
            beat('rest', [2, 1], [], 2)]
        song['orders'] = ['a', 'b', 'a']
        song['score']['order_ids'] = ['first', 'second', 'third']
        song['score']['ties'] = [dict(**{'from': dict(occurrence='first', note='tail'),
                                       'to': dict(occurrence='second', note='head')})]
        song['score']['measures'] = [
            dict(id=oid, meter=[4, 4], **{'from': dict(occurrence=oid, at=[0, 1]),
                                         'to': dict(occurrence=oid, at=[4, 1])})
            for oid in song['score']['order_ids']]
        song['score']['measures'][0]['marker'] = dict(title='Verse caf\u00e9', color='#abcdef')
        song['score']['patterns']['a']['beats'][0]['text'] = 'Play softly'
        return song

    @staticmethod
    def convert(song):
        from vulturetracker import gpexport, tgimport, gpimport
        raw = tgimport._raw(song)
        mappings = {tid: dict(program=t['midi']['program'], bank=t['midi'].get('bank', 0))
                    for tid, t in song['score']['tracks'].items()}
        data, report = gpexport.native_to_gp5(song, raw, channels=mappings)
        decoded = gpimport._read_native_gp(data)
        restored = gpimport._native_gp_song(decoded, decoded.title)
        return data, report, decoded, restored

    @staticmethod
    def written(song):
        from vulturetracker import tablature, tgimport
        view = tablature.authoring_view(song, tgimport._raw(song))
        tids = list(song['score']['tracks'])
        result, at = [], Fraction(0)
        for name in song['orders']:
            pattern = song['score']['patterns'][name]
            for b in pattern['beats']:
                result.append((tids.index(b['track']), b['voice'], at + Fraction(*b['at']), b['written'],
                               b.get('text', ''), [(n['pitch'], n['string'], n['fret'], n['velocity'],
                                   tuple(bool(n.get(k)) for k in TestNativeGp5Export.flags)) for n in b['notes']]))
            at += song['patterns'][name]['rows'] * Fraction(*pattern['row_step'])
        ties = sorted((Fraction(*p['at']), p['pitch'], p['string'], p['tied_in'], p['tied_out'])
                      for p in view['positions'] if p['kind'] == 'note')
        return sorted(result, key=lambda b: b[:3]), ties

    def test_written_two_voices_ties_tuplets_text_and_shared_pattern_roundtrip(self):
        song = self.fixture()
        before = copy.deepcopy(song)
        data, report, decoded, restored = self.convert(song)
        self.assertEqual(decoded.versionTuple, (5, 0, 0))
        self.assertEqual(decoded.title, song['module']['title'])
        self.assertEqual(decoded.notice, [song['module']['message']])
        self.assertEqual(self.written(restored), self.written(song))
        original, actual = song['score']['tracks']['guitar'], restored['score']['tracks']['t1']
        for field in ('name', 'color', 'key', 'lyrics', 'tuning', 'capo'):
            self.assertEqual(actual.get(field, 0), original.get(field, 0), field)
        self.assertEqual(actual['midi']['source_pan'], dict(value=63, mixer_pan=32))
        self.assertEqual(restored['score']['measures'][0]['marker'], song['score']['measures'][0]['marker'])
        self.assertEqual((report['tracks'], report['measures']), (1, 3))
        self.assertEqual(report['format'], 'Guitar Pro 5.00')
        self.assertTrue(data.startswith(b'\x18FICHIER GUITAR PRO v5.00'))
        self.assertEqual(song, before)

    @staticmethod
    def header_fixture():
        from tests.test_gpimport import repeat_gp_tab, write_repeat_gp
        from guitarpro import models as M
        from vulturetracker import gpimport
        source = repeat_gp_tab([dict(isRepeatOpen=True), dict(repeatAlternative=1, repeatClose=1),
                                dict(repeatAlternative=2)])
        source.measureHeaders[1].timeSignature = M.TimeSignature(3, M.Duration(4))
        for track in source.tracks:
            track.measures[1].voices[0].beats[0].duration = M.Duration(2, True)
        source.measureHeaders[2].tripletFeel = M.TripletFeel.eighth
        source.tracks[0].measures[2].voices[0].beats[0].effect.mixTableChange = M.MixTableChange(
            tempo=M.MixTableItem(90, duration=0))
        return gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(source, 5)), 'Repeats')

    def test_repeat_alternate_meter_swing_and_boundary_tempo_roundtrip(self):
        from tests.test_gpimport import TestRepeatInterchange
        from guitarpro import models as M
        song = self.header_fixture()
        _, _, decoded, restored = self.convert(song)
        self.assertEqual([(h.timeSignature.numerator, h.repeatAlternative, h.repeatClose) for h in decoded.measureHeaders],
                         [(4, 0, -1), (3, 1, 1), (4, 2, -1)])
        self.assertEqual(decoded.measureHeaders[2].tripletFeel, M.TripletFeel.eighth)
        def gates(s):
            return [(e['type'], e['at'], e['pitch'], e['velocity'])
                    for e in TestRepeatInterchange.plan(self, s)['events'] if e['type'] in ('note_on', 'note_off')]
        self.assertEqual(gates(restored), gates(song))
        self.assertEqual([m.get('endings') for m in restored['score']['measures']], [None, [1], [2]])

    @staticmethod
    def mixed_fixture():
        song = TestNativeGp5Export.fixture()
        track = copy.deepcopy(song['score']['tracks']['guitar'])
        track.pop('lyrics')
        track.update(name='Drums', tuning=[0, 0], channels=[6, 7], midi=dict(program=0, bank=128))
        song['module']['channels'] += [dict(name='kick'), dict(name='snare')]
        song['score']['tracks']['drums'] = track
        from tests.test_tablature import beat, note
        song['score']['patterns']['a']['beats'].append(beat('drums', [0, 1], [
            dict(note('kick', 1, 1, 1), velocity=95), dict(note('snare', 99, 2, 99), velocity=79)], 1, track='drums'))
        return song

    def test_melodic_drum_program_routes_and_key_bounds(self):
        song = self.mixed_fixture()
        _, report, decoded, restored = self.convert(song)
        self.assertEqual(self.written(restored), self.written(song))
        self.assertEqual([(t.isPercussionTrack, t.channel.channel, t.channel.effectChannel) for t in decoded.tracks],
                         [(False, 0, 1), (True, 9, 9)])
        self.assertEqual([r['program'] for r in report['channels']], [25, 0])
        song['score']['patterns']['a']['beats'][-1]['notes'][1].update(pitch=100, fret=100)
        with self.assertRaisesRegex(ValueError, 'key must be1..99'):
            self.convert(song)

    def test_exactness_and_metadata_refusals_leave_source_unchanged(self):
        changes = [
            ('lane order', lambda s: s['score']['patterns']['a']['beats'][0]['notes'].reverse(), 'lane order'),
            ('velocity', lambda s: s['score']['patterns']['a']['beats'][0]['notes'][0].update(velocity=94), 'GP grid'),
            ('effect', lambda s: s['score']['patterns']['a']['beats'][0]['notes'][0].update(
                grace=dict(fret=0, value=16, velocity=80)), 'grace velocity'),
            ('encoding', lambda s: s['score']['tracks']['guitar'].update(name='Guitar \u03a9'), 'cp1252'),
            ('name length', lambda s: s['score']['tracks']['guitar'].update(name='x' * 41), '40 encoded'),
            ('pan', lambda s: s['score']['tracks']['guitar']['midi'].update(source_pan=dict(value=64, mixer_pan=32)), 'source pan'),
            ('bank', lambda s: s['score']['tracks']['guitar']['midi'].update(bank=1), 'bank0'),
            ('clef', lambda s: s['score']['tracks']['guitar'].update(clef='alto'), 'clef'),
            ('shared text', lambda s: s['score']['patterns']['a']['beats'][4].update(text='Other voice'), 'beat text'),
        ]
        for name, change, reason in changes:
            song = self.fixture()
            change(song)
            before = copy.deepcopy(song)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, reason):
                self.convert(song)
            self.assertEqual(song, before)

    def test_eighth_ending_mask_is_unsigned_and_preserves_performed_visits(self):
        from tests.test_gpimport import TestRepeatInterchange
        song = self.header_fixture()
        song['score']['measures'][1].update(endings=list(range(1, 8)), repeat_close=7)
        song['score']['measures'][2]['endings'] = [8]
        _, _, decoded, restored = self.convert(song)
        self.assertEqual([h.repeatAlternative for h in decoded.measureHeaders], [0, 127, 128])
        def events(s):
            return [(e['type'], e['at'], e['pitch']) for e in TestRepeatInterchange.plan(self, s)['events']]
        self.assertEqual(events(restored), events(song))

    def test_inferred_clef_boundary_and_percussion_exception(self):
        # Include a later string: GP5InputStream.getClef checks every string.
        for lane in (0, 5):
            for pitch in (34, 35):
                song = self.fixture()
                track = song['score']['tracks']['guitar']
                track.update(clef='treble', max_fret=36)
                track['tuning'][lane] = pitch
                for pattern in song['score']['patterns'].values():
                    for beat in pattern['beats']:
                        for note in beat['notes']:
                            if note['string'] == lane + 1:
                                note['fret'] = note['pitch'] - pitch
                before = copy.deepcopy(song)
                with self.subTest(lane=lane, pitch=pitch):
                    if pitch == 34:
                        with self.assertRaisesRegex(ValueError, 'infers bass clef'):
                            self.convert(song)
                    else:
                        _, _, decoded, _ = self.convert(song)
                        self.assertEqual(decoded.tracks[0].strings[lane].value, 35)
                self.assertEqual(song, before)
        song = self.mixed_fixture()
        drums = song['score']['tracks']['drums']
        self.assertEqual(drums['tuning'], [0, 0])
        drums['clef'] = 'treble'
        _, _, decoded, _ = self.convert(song)
        self.assertTrue(decoded.tracks[1].isPercussionTrack)
        for clef in ('bass', 'percussion'):
            drums['clef'] = clef
            with self.subTest(clef=clef), self.assertRaisesRegex(ValueError, 'clef'):
                self.convert(song)

    def test_unarranged_authored_material_refuses_without_mutation(self):
        from tests.test_tablature import beat, note
        song = self.fixture()
        song['patterns']['unused'] = dict(rows=16, data='')
        song['score']['patterns']['unused'] = dict(
            row_step=copy.deepcopy(song['score']['patterns']['a']['row_step']), beats=[])
        self.convert(song)  # An empty unused backing pattern has no notation to lose.
        for notes in ([], [dict(note('unused-note', 64, 1, 0), velocity=95, vibrato=True)]):
            song['score']['patterns']['unused']['beats'] = [beat('unused-beat', [0, 1], notes)]
            before = copy.deepcopy(song)
            with self.subTest(notes=bool(notes)), self.assertRaisesRegex(
                    ValueError, 'unused: unarranged authored beats'):
                self.convert(song)
            self.assertEqual(song, before)

    @staticmethod
    def flags_fixture(drums=False):
        from guitarpro import models as M
        from tests.test_gpimport import harmonic_tab, write_repeat_gp
        from vulturetracker import gpimport
        source = harmonic_tab([None, None], fret=5, tuning=64)
        track = source.tracks[0]
        track.channel.volume = 128
        track.channel.balance = 64
        track.strings = [M.GuitarString(i + 1, pitch) for i, pitch in enumerate(
            [0] * 7 if drums else [64, 59, 55, 50, 45, 40, 35])]
        if drums:
            track.isPercussionTrack = True
            track.channel.channel = track.channel.effectChannel = 9
            track.channel.instrument = 0
        fields = ('ghostNote', 'accentuatedNote', 'heavyAccentuatedNote', 'staccato', None, 'palmMute', 'letRing')
        for bi, beat in enumerate(track.measures[0].voices[0].beats):
            beat.notes = []
            for i, field in enumerate(fields):
                note = M.Note(beat, value=36 + i if drums else 5, string=i + 1,
                              velocity=95, type=M.NoteType.dead if bi == 0 and field is None else M.NoteType.normal)
                if bi == 0 and field:
                    setattr(note.effect, field, True)
                beat.notes.append(note)
        return gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(source, 5)), 'Seven flags')

    @staticmethod
    def gates(song):
        from vulturetracker import tablature, tgimport
        return sorted([(e['type'], e['at'], e['ch'], e['pitch'], e['velocity'])
                for e in tablature.playback_plan(song, tgimport._raw(song))['events']
                if e['type'] in ('note_on', 'note_off')],
                key=lambda e: (Fraction(*e[1]), e[0], e[2:]))

    def test_seven_flags_are_note_local_and_preserve_written_velocity(self):
        for drums in (False, True):
            song = self.flags_fixture(drums)
            beats = song['score']['patterns']['m1']['beats']
            for note in beats[1]['notes']:
                note.update({key: False for key in self.flags})
            before = copy.deepcopy(song)
            with self.subTest(drums=drums):
                _, _, decoded, restored = self.convert(song)
                self.assertEqual(self.written(restored), self.written(song))
                self.assertEqual(self.gates(restored), self.gates(song))
                notes = restored['score']['patterns']['m1']['beats'][0]['notes']
                self.assertEqual([{key for key in self.flags if n.get(key)} for n in notes],
                                 [{key} for key in self.flags])
                self.assertTrue(all(n.velocity == 95 for b in decoded.tracks[0].measures[0].voices[0].beats for n in b.notes))
                self.assertTrue(all(not any(n.get(k) for k in self.flags)
                                    for n in restored['score']['patterns']['m1']['beats'][1]['notes']))
                self.assertEqual(song, before)

    def test_flags_stay_in_their_written_voice(self):
        song = self.fixture()
        beats = song['score']['patterns']['a']['beats']
        beats[0]['notes'][0]['ghost'] = True
        beats[4]['notes'][0]['accent'] = True
        _, _, _, restored = self.convert(song)
        self.assertEqual(self.written(restored), self.written(song))
        self.assertEqual(self.gates(restored), self.gates(song))

    def test_dead_head_ring_continuation_and_incoming_dead_refusal(self):
        from guitarpro import models as M
        from tests.test_gpimport import let_ring_tab, TestPercussionInterchange, write_repeat_gp
        from vulturetracker import gpimport
        for drums in (False, True):
            for continuation_ring in (False, True):
                source = TestPercussionInterchange.gp_ring('tie') if drums else let_ring_tab('tie')
                beats = source.tracks[0].measures[0].voices[0].beats
                beats[0].notes[0].type = M.NoteType.dead
                beats[1].notes[0].effect.letRing = continuation_ring
                song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(source, 5)), 'Dead tie')
                with self.subTest(drums=drums, continuation_ring=continuation_ring):
                    _, _, decoded, restored = self.convert(song)
                    actual = decoded.tracks[0].measures[0].voices[0].beats
                    self.assertEqual([b.notes[0].type for b in actual[:2]], [M.NoteType.dead, M.NoteType.tie])
                    self.assertEqual(actual[1].notes[0].effect.letRing, continuation_ring)
                    self.assertEqual(self.written(restored), self.written(song))
                    self.assertEqual(self.gates(restored), self.gates(song))
                    self.assertEqual(Fraction(*next(e[1] for e in self.gates(restored) if e[0] == 'note_off')) * 960, 60)
                    incoming = song['score']['patterns']['m1']['beats'][1]['notes'][0]
                    incoming['dead'] = True
                    before = copy.deepcopy(song)
                    with self.assertRaisesRegex(ValueError, incoming['id'] + ': incoming tie and dead'):
                        self.convert(song)
                    self.assertEqual(song, before)

    def test_flag_conflicts_refuse_without_normalizing_or_mutating(self):
        cases = [(('ghost', 'accent'), 'multiple dynamics'), (('ghost', 'heavy_accent'), 'multiple dynamics'),
                 (('accent', 'heavy_accent'), 'multiple dynamics'), (('palm_mute', 'staccato'), 'palm_mute and staccato'),
                 (('let_ring', 'palm_mute'), 'let_ring conflicts'), (('let_ring', 'staccato'), 'let_ring conflicts')]
        for drums in (False, True):
            for fields, reason in cases + ([(('vibrato',), 'unsupported .*vibrato')] if drums else []):
                song = self.flags_fixture(drums)
                note = song['score']['patterns']['m1']['beats'][1]['notes'][0]
                note.update({field: True for field in fields})
                before = copy.deepcopy(song)
                with self.subTest(drums=drums, fields=fields), self.assertRaisesRegex(ValueError, reason):
                    self.convert(song)
                self.assertEqual(song, before)
            song = self.flags_fixture(drums)
            song['score']['patterns']['m1']['beats'][1]['notes'][0]['ghost'] = 1
            with self.assertRaisesRegex(ValueError, 'ghost.*boolean'):
                self.convert(song)

    def test_duration_lane_lyric_and_route_capacity_refusals(self):
        for written in (dict(value=8, dots=2, tuplet=[1, 1]),
                        dict(value=4, dots=0, tuplet=[7, 4]),
                        dict(value=4, dots=0, tuplet=[2, 1])):
            song = self.fixture()
            song['score']['patterns']['a']['beats'][0]['written'] = written
            with self.subTest(written=written), self.assertRaisesRegex(ValueError, 'duration needs'):
                self.convert(song)
        song = self.fixture()
        track = song['score']['tracks']['guitar']
        track['tuning'] += [36, 31]
        track['channels'] += [6, 7]
        song['module']['channels'] += [{}, {}]
        with self.assertRaisesRegex(ValueError, 'seven lanes'):
            self.convert(song)
        for copies, lyrics, reason in ((2, True, 'one target track'), (8, False, 'seven independent')):
            song = self.fixture()
            for i in range(1, copies):
                track = copy.deepcopy(song['score']['tracks']['guitar'])
                track['channels'] = list(range(i * 6, (i + 1) * 6))
                if not lyrics:
                    track.pop('lyrics')
                song['score']['tracks'][f'track{i}'] = track
                song['module']['channels'] += [{} for _ in range(6)]
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.convert(song)


if __name__ == '__main__':
    unittest.main()
