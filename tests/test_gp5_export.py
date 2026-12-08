"""Guitar Pro 5 pitched effects, bends, slides, vibrato, tremolo bar, beat flags, clef, and harmonics export tests."""
import tempfile
import types
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from vulturetracker import gpimport

try:
    import guitarpro
    from guitarpro import models as M
except ImportError:  # pragma: no cover
    guitarpro = None
from tests import test_gpimport_percussion as _percussion
from tests.test_gpimport import harmonic_tab, write_repeat_gp


@unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
class TestGp5PitchedEffectExport(unittest.TestCase):
    @staticmethod
    def fixture():
        """The qualified chord/tie/voice case, built with existing GP fixtures."""
        gp = harmonic_tab([None, None], fret=5, tuning=64)
        gp.tempo = 120
        track = gp.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(i + 1, pitch) for i, pitch in enumerate((64, 59, 55, 50, 45))]
        first, second = track.measures[0].voices
        for bi, beat in enumerate(first.beats):
            beat.notes = []
            for lane in (1, 2, 3, 4):
                kind = M.NoteType.tie if bi == 1 and lane in (1, 2) else (
                    M.NoteType.dead if bi == 0 and lane == 3 else M.NoteType.normal)
                note = M.Note(beat, string=lane, value=5, velocity=95, type=kind)
                natural = (lane in (1, 3)) == (bi == 0)
                note.effect.harmonic = M.NaturalHarmonic() if natural else M.ArtificialHarmonic(
                    M.PitchClass(note.realValue % 12), M.Octave.ottava)
                if lane == 1:
                    note.effect.trill = M.TrillEffect(fret=7 if bi == 0 else 9,
                                                     duration=M.Duration(16 if bi == 0 else 32))
                if lane == 2:
                    note.effect.tremoloPicking = M.TremoloPickingEffect(duration=M.Duration(16 if bi == 0 else 32))
                beat.notes.append(note)
        second.beats = []
        for bi in (0, 1):
            beat = M.Beat(second, start=960 + bi * 960, duration=M.Duration(4), status=M.BeatStatus.normal)
            note = M.Note(beat, string=5, value=5, velocity=95, type=M.NoteType.normal)
            if bi:
                note.effect.harmonic = M.NaturalHarmonic()
            beat.notes = [note]
            second.beats.append(beat)
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), 'Pitched effects')
        # Imported source diagnostics are not part of this bounded metadata
        # fixture; the exporter retains its existing 255-byte message guard.
        song['module']['message'] = 'Pitched-effect export fixture'
        song['score']['metadata']['comments'] = song['module']['message']
        return song

    @staticmethod
    def convert(song):
        from vulturetracker import gpexport, tgimport
        return gpexport.native_to_gp5(song, tgimport._raw(song), channels={
            tid: dict(program=track['midi']['program'], bank=track['midi']['bank'])
            for tid, track in song['score']['tracks'].items()})

    def test_combined_written_effects_ties_voices_and_artificial_warning(self):
        import copy
        from vulturetracker import tablature, tgimport
        song = self.fixture()
        before = copy.deepcopy(song)
        data, report = self.convert(song)
        decoded = gpimport._read_native_gp(data)
        restored = gpimport._native_gp_song(decoded, decoded.title)
        self.assertEqual(restored['score'], song['score'])
        self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'],
                         tablature.playback_plan(song, tgimport._raw(song))['events'])
        for track in decoded.tracks:
            for measure in track.measures:
                for voice in measure.voices:
                    for beat in voice.beats:
                        for note in beat.notes:
                            if isinstance(note.effect.harmonic, M.ArtificialHarmonic):
                                self.assertEqual(note.effect.harmonic.pitch.value, note.realValue % 12)
                                self.assertEqual(note.effect.harmonic.octave, M.Octave.ottava)
        self.assertEqual(sum('Artificial harmonics use canonical GP5' in w for w in report['warnings']), 1)
        self.assertEqual(song, before)

    def test_qualified_rates_and_default_harmonic_data(self):
        for field, rates in (('trill', (16, 32, 64)), ('tremolo_picking', (8, 16, 32))):
            for rate in rates:
                song = self.fixture()
                note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                note.pop('trill')
                note['harmonic'] = dict(type='natural')  # absent data means0
                note[field] = dict(value=rate, **({'fret': 7} if field == 'trill' else {}))
                with self.subTest(field=field, rate=rate):
                    data, _ = self.convert(song)
                    restored = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Rates')
                    actual = restored['score']['patterns']['m1']['beats'][0]['notes'][0]
                    self.assertEqual(actual[field], note[field])
                    self.assertEqual(actual['harmonic'], dict(type='natural', data=0))

    def test_unrepresentable_fields_and_existing_guards_refuse_without_mutation(self):
        import copy
        from vulturetracker import gpexport, tgimport
        cases = [
            ('natural data', dict(harmonic=dict(type='natural', data=1)), 'harmonic data0'),
            ('artificial data', dict(harmonic=dict(type='artificial', data=5)), 'harmonic data0'),
            ('pinch data', dict(harmonic=dict(type='pinch', data=1)), 'harmonic data0'),
            ('semi data', dict(harmonic=dict(type='semi', data=1)), 'harmonic data0'),
            ('trill4', dict(trill=dict(value=4, fret=7)), 'trill rate'),
            ('trill8', dict(trill=dict(value=8, fret=7)), 'trill rate'),
            ('trill fret', dict(trill=dict(value=16, fret=37)), 'trill fret'),
            ('picking64', dict(tremolo_picking=dict(value=64)), 'repetition value'),
            ('two repetitions', dict(trill=dict(value=16, fret=7),
                                     tremolo_picking=dict(value=16)), 'repetition conflicts'),
            ('dead repetition', dict(dead=True, trill=dict(value=16, fret=7)), 'repetition conflicts'),
            ('multiple dynamics', dict(ghost=True, accent=True), 'multiple dynamics'),
            ('two gates', dict(palm_mute=True, staccato=True), 'normalized by GP'),
            ('ring gate', dict(let_ring=True, palm_mute=True), 'let_ring conflicts'),
            ('inexact grace velocity', dict(grace=dict(fret=3, value=16, velocity=48,
                                                 transition='none', on_beat=False, dead=False)), 'GP grace velocity'),
        ]
        for name, change, reason in cases:
            song = self.fixture()
            note = song['score']['patterns']['m1']['beats'][0]['notes'][3]
            note.update(change)
            before, raw = copy.deepcopy(song), tgimport._raw(song)
            raw_before = copy.deepcopy(raw)
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, reason):
                gpexport.native_to_gp5(song, raw, channels={'t1': dict(program=25, bank=0)})
            self.assertEqual(song, before)
            self.assertEqual(raw, raw_before)
        song = self.fixture()
        # A silent tied continuation must still reject lost harmonic data.
        continuation = song['score']['patterns']['m1']['beats'][1]['notes'][0]
        continuation['harmonic']['data'] = 1
        with self.assertRaisesRegex(ValueError, 'harmonic data0'):
            self.convert(song)
        continuation['harmonic']['data'] = 0
        continuation.pop('trill')
        continuation['dead'] = True
        with self.assertRaisesRegex(ValueError, 'incoming tie and dead'):
            self.convert(song)

    def test_pitched_effects_remain_refused_on_percussion(self):
        from vulturetracker import gpexport, tgimport
        for effect in (dict(harmonic=dict(type='natural', data=0)),
                       dict(trill=dict(value=16, fret=7))):
            source = _percussion.TestPercussionInterchange.gp_ring()
            song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(source, 5)), 'Drums')
            song['score']['patterns']['m1']['beats'][0]['notes'][0].update(effect)
            with self.subTest(effect=effect), self.assertRaisesRegex(ValueError, 'unsupported percussion technique'):
                gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=0, bank=128)})


@unittest.skipIf(guitarpro is None, "PyGuitarPro not installed (pip install pyguitarpro)")
class TestGp5BendSlideExport(unittest.TestCase):
    @staticmethod
    def fixture():
        """The installed-oracle fixture: bend/tie, up/down/no-target slides, two voices."""
        gp = harmonic_tab([None] * 4, fret=5, tuning=64)
        gp.title, gp.tempo = 'Bend slide qualification', 120
        track = gp.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(i + 1, p) for i, p in enumerate((64, 59, 55, 50))]
        first, second = track.measures[0].voices
        for i, beat in enumerate(first.beats):
            head = beat.notes[0]
            if i in (0, 1):
                points = [(0, 0), (3, 4), (6, 4), (6, 8), (9, 4), (12, 0)] if i == 0 else [(0, 12), (12, 0)]
                head.effect.bend = M.BendEffect(type=M.BendType.bend, value=0,
                    points=[M.BendPoint(p, v, False) for p, v in points])
                if i == 1:
                    head.type = M.NoteType.tie
            if i != 3:
                slide = M.Note(beat, string=2, value=(5, 9, 3)[i], velocity=95, type=M.NoteType.normal)
                slide.effect.slides = [M.SlideType.shiftSlideTo]
                beat.notes.append(slide)
            else:
                head.effect.slides = [M.SlideType.shiftSlideTo]
            beat.notes.append(M.Note(beat, string=3, value=5, velocity=95, type=M.NoteType.normal))
            other = M.Beat(second, start=960 + i * 960, duration=M.Duration(4), status=M.BeatStatus.normal)
            other.notes = [M.Note(other, string=4, value=5, velocity=95, type=M.NoteType.normal)]
            second.beats.append(other)
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), gp.title)
        song['module']['message'] = 'Scratch bend slide qualification'
        song['score']['metadata']['comments'] = song['module']['message']
        return song

    def test_written_curves_slides_ties_voices_and_pitch_plan_roundtrip(self):
        import copy
        from vulturetracker import tablature, tgimport
        song = self.fixture()
        before = copy.deepcopy(song)
        data, report = TestGp5PitchedEffectExport.convert(song)
        decoded = gpimport._read_native_gp(data)
        restored = gpimport._native_gp_song(decoded, decoded.title)
        self.assertEqual(restored['score'], song['score'])
        plan = tablature.playback_plan(song, tgimport._raw(song))
        self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], plan['events'])
        self.assertEqual(sum(e['type'] == 'pitch' for e in plan['events']), 69)
        self.assertEqual(report['notes'], 15)
        for voice in decoded.tracks[0].measures[0].voices:
            for beat in voice.beats:
                for note in beat.notes:
                    if note.effect.bend is not None:
                        self.assertEqual((note.effect.bend.type, note.effect.bend.value), (M.BendType.bend, 0))
                        self.assertFalse(any(p.vibrato for p in note.effect.bend.points))
                    if note.effect.slides:
                        self.assertEqual(note.effect.slides, [M.SlideType.shiftSlideTo])
        self.assertEqual(song, before)

    def test_curve_limits_preserve_point_order(self):
        for points in (
            [(0, 0)], [(12, 12)], [(0, 12), (12, 0)],
            [(0, 0), (6, 4), (6, 8), (6, 8), (12, 0)],
            [(i * 12 // 128, i % 13) for i in range(129)],
        ):
            song = self.fixture()
            note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
            note['bend'] = dict(points=[dict(position=p, value=v) for p, v in points])
            with self.subTest(points=len(points)):
                data, _ = TestGp5PitchedEffectExport.convert(song)
                restored = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Curve limits')
                self.assertEqual(restored['score'], song['score'])

    def test_lossy_or_invalid_effects_refuse_without_mutation(self):
        import copy
        from vulturetracker import gpexport, tgimport
        curve = lambda points: dict(bend=dict(points=[dict(position=p, value=v) for p, v in points]))
        cases = [
            (curve([]), 'at least one point'),
            (curve([(6, 0), (5, 4)]), 'nondecreasing'),
            (curve([(13, 0)]), 'position'),
            (curve([(0, -1)]), 'value'),
            (curve([(0, 13)]), 'value'),
            (curve([(0, 0)] * 130), '129'),
            (dict(dead=True), 'pitch/dead effect combination'),
            (dict(slide=True), 'pitch/dead effect combination'),
            (dict(bend=None, dead=True, slide=True), 'pitch/dead effect combination'),
            (dict(ghost=True, accent=True), 'multiple dynamics'),
            (dict(palm_mute=True, staccato=True), 'normalized by GP'),
            (dict(trill=dict(value=16, fret=7)), 'repetition conflicts'),
            (dict(hammer=True), 'pitch/dead effect combination'),
            (dict(tremolo_bar=dict(points=[dict(position=0, value=0)])), 'identical curves'),
        ]
        for change, reason in cases:
            song = self.fixture()
            song['score']['patterns']['m1']['beats'][0]['notes'][0].update(change)
            raw = tgimport._raw(song)
            channels = {'t1': dict(program=25, bank=0)}
            before = copy.deepcopy((song, raw, channels))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, reason):
                gpexport.native_to_gp5(song, raw, channels=channels)
            self.assertEqual((song, raw, channels), before)
        # Inaudible continuation metadata must still survive or explicitly refuse.
        song = self.fixture()
        continuation = song['score']['patterns']['m1']['beats'][1]['notes'][0]
        continuation['bend'] = dict(points=[])
        with self.assertRaisesRegex(ValueError, 'at least one point'):
            TestGp5PitchedEffectExport.convert(song)
        continuation.pop('bend')
        continuation['dead'] = True
        with self.assertRaisesRegex(ValueError, 'incoming tie and dead'):
            TestGp5PitchedEffectExport.convert(song)

    def test_bend_and_slide_remain_refused_on_percussion(self):
        from vulturetracker import gpexport, tgimport
        for effect in (dict(bend=dict(points=[dict(position=0, value=0)])), dict(slide=True)):
            source = _percussion.TestPercussionInterchange.gp_ring()
            song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(source, 5)), 'Drums')
            song['score']['patterns']['m1']['beats'][0]['notes'][0].update(effect)
            with self.subTest(effect=effect), self.assertRaisesRegex(ValueError, 'unsupported percussion technique'):
                gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=0, bank=128)})


@unittest.skipIf(guitarpro is None, "PyGuitarPro not installed (pip install pyguitarpro)")
class TestGp5VibratoHammerExport(unittest.TestCase):
    @staticmethod
    def gp_fixture():
        gp = harmonic_tab([None] * 8, fret=5, tuning=64)
        gp.title, gp.tempo = 'Vibrato hammer qualification', 120
        track = gp.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(i + 1, p) for i, p in enumerate((64, 59, 55, 50))]
        for mi, measure in enumerate(track.measures):
            first, second = measure.voices
            for bi, beat in enumerate(first.beats):
                i = mi * 4 + bi
                head = beat.notes[0]
                head.value = (5, 5, 7, 2, 5, 7, 3, 5)[i]
                head.effect.vibrato = i in (0, 6)
                head.effect.hammer = i in (1, 2, 3, 6)
                if i == 1:
                    head.type = M.NoteType.tie
                if i == 3:
                    head.effect.accentuatedNote = True
                peer = M.Note(beat, string=2, value=5 + i % 3, velocity=95, type=M.NoteType.normal)
                peer.effect.vibrato = i in (0, 1)
                if i == 0:
                    peer.effect.bend = M.BendEffect(type=M.BendType.bend, value=0,
                        points=[M.BendPoint(0, 0), M.BendPoint(6, 4), M.BendPoint(12, 0)])
                if i == 1:
                    peer.effect.slides = [M.SlideType.shiftSlideTo]
                beat.notes.append(peer)
                plain = M.Note(beat, string=3, value=5, velocity=95,
                               type=M.NoteType.dead if i == 0 else M.NoteType.normal)
                plain.effect.vibrato = i == 0
                beat.notes.append(plain)
                if i == 4:
                    beat.notes = []
                    beat.status = M.BeatStatus.rest
                other = M.Beat(second, start=960 + i * 960, duration=M.Duration(4), status=M.BeatStatus.normal)
                other.notes = [M.Note(other, string=4, value=5, velocity=95, type=M.NoteType.normal)]
                second.beats.append(other)
        return gp

    @staticmethod
    def fixture():
        gp = TestGp5VibratoHammerExport.gp_fixture()
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), gp.title)
        song['module']['message'] = 'Vibrato hammer export fixture'
        song['score']['metadata']['comments'] = song['module']['message']
        return song

    def test_flags_and_performed_pitch_velocity_roundtrip(self):
        import copy
        from vulturetracker import tablature, tgimport
        song = self.fixture()
        before = copy.deepcopy(song)
        data, report = TestGp5PitchedEffectExport.convert(song)
        decoded = gpimport._read_native_gp(data)
        restored = gpimport._native_gp_song(decoded, decoded.title)
        self.assertEqual(restored['score'], song['score'])
        plan = tablature.playback_plan(song, tgimport._raw(song))
        self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], plan['events'])
        velocities = {tuple(e['at']): e['velocity'] for e in plan['events']
                      if e['type'] == 'note_on' and e['ch'] == 0}
        self.assertEqual(velocities, {(0, 1): 95, (2, 1): 70, (3, 1): 86,
                                      (5, 1): 70, (6, 1): 95, (7, 1): 70})
        self.assertEqual(report['notes'], 29)
        self.assertTrue(all(not beat.effect.vibrato for track in decoded.tracks
                            for measure in track.measures for voice in measure.voices for beat in voice.beats))
        self.assertEqual(song, before)

    def test_destructive_combinations_and_remaining_effects_refuse_atomically(self):
        import copy
        from vulturetracker import gpexport, tgimport
        for fields, reason in (
            (dict(hammer=True, dead=True), 'pitch/dead effect combination'),
            (dict(hammer=True, slide=True), 'pitch/dead effect combination'),
            (dict(hammer=True, bend=dict(points=[dict(position=0, value=0)])), 'pitch/dead effect combination'),
            (dict(hammer=True, trill=dict(value=16, fret=7)), 'repetition conflicts'),
            (dict(vibrato=True, tremolo_picking=dict(value=16)), 'repetition conflicts'),
            (dict(tremolo_bar=dict(points=[dict(position=0, value=0)])), 'identical curves'),
            (dict(fade_in=True), 'fade-in requires identical flags'),
            (dict(tapping=True), 'tap/slap/pop requires identical techniques'),
            (dict(hammer='yes'), 'boolean'),
            (dict(vibrato=1), 'boolean'),
        ):
            song = self.fixture()
            # Plain third-string note, away from the fixture's dead/vibrato head.
            song['score']['patterns']['m1']['beats'][2]['notes'][2].update(fields)
            raw, channels = tgimport._raw(song), {'t1': dict(program=25, bank=0)}
            before = copy.deepcopy((song, raw, channels))
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, reason):
                gpexport.native_to_gp5(song, raw, channels=channels)
            self.assertEqual((song, raw, channels), before)

    def test_percussion_stays_refused(self):
        from vulturetracker import gpexport, tgimport
        for flag in ('vibrato', 'hammer'):
            gp = _percussion.TestPercussionInterchange.gp_ring()
            song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), 'Drums')
            song['score']['patterns']['m1']['beats'][0]['notes'][0][flag] = True
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, 'unsupported percussion technique'):
                gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=0, bank=128)})


@unittest.skipIf(guitarpro is None, "PyGuitarPro not installed (pip install pyguitarpro)")
class TestGp5TremoloBarExport(unittest.TestCase):
    @staticmethod
    def gp_fixture():
        gp = harmonic_tab([None] * 4, fret=5, tuning=64)
        gp.title, gp.tempo = 'Tremolo bar ownership', 120
        track = gp.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(i + 1, p) for i, p in enumerate((64, 59, 55))]
        first, second = track.measures[0].voices
        curves = {0: [(0, 0), (3, -12), (6, -12), (6, 12), (12, 0)],
                  1: [(0, 0), (12, -2)], 3: [(0, 12), (12, -12)]}
        def curve(points):
            return M.BendEffect(type=M.BendType.bend, value=0,
                points=[M.BendPoint(p, v * 2, False) for p, v in points])
        for i, beat in enumerate(first.beats):
            beat.notes.append(M.Note(beat, string=2, value=5, velocity=95, type=M.NoteType.normal))
            if i in curves:
                beat.effect.tremoloBar = curve(curves[i])
            if i == 1:
                for n in beat.notes:
                    n.type = M.NoteType.tie
            beat.notes[0].effect.vibrato = i == 0
            beat.notes[0].effect.staccato = i == 3
            other = M.Beat(second, start=960 + i * 960, duration=M.Duration(4), status=M.BeatStatus.normal)
            other.notes = [M.Note(other, string=3, value=5, velocity=95, type=M.NoteType.normal)]
            if i in (1, 2):
                other.effect.tremoloBar = curve([(0, 0), (6, -4 if i == 1 else 4), (12, 0)])
                other.notes[0].effect.vibrato = True
            second.beats.append(other)
        return gp

    @staticmethod
    def fixture():
        gp = TestGp5TremoloBarExport.gp_fixture()
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), gp.title)
        song['module']['message'] = 'Scratch bar ownership qualification'
        song['score']['metadata']['comments'] = song['module']['message']
        return song

    def test_signed_curves_ties_and_independent_voice_ownership_roundtrip(self):
        import copy
        from vulturetracker import tablature, tgimport
        song = self.fixture()
        before = copy.deepcopy(song)
        data, report = TestGp5PitchedEffectExport.convert(song)
        decoded = gpimport._read_native_gp(data)
        restored = gpimport._native_gp_song(decoded, decoded.title)
        self.assertEqual(restored['score'], song['score'])
        events = tablature.playback_plan(song, tgimport._raw(song))['events']
        self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], events)
        self.assertEqual(sum(e['type'] == 'pitch' for e in events), 894)
        self.assertEqual(report['notes'], 12)
        voices = decoded.tracks[0].measures[0].voices
        self.assertIsNone(voices[1].beats[0].effect.tremoloBar)
        curve = voices[0].beats[0].effect.tremoloBar
        self.assertEqual((curve.type, curve.value), (M.BendType.bend, 0))
        self.assertEqual([(p.position, p.value, p.vibrato) for p in curve.points],
                         [(0, 0, False), (3, -24, False), (6, -24, False),
                          (6, 24, False), (12, 0, False)])
        self.assertEqual(song, before)

    def test_one_and_129_points_and_equal_distinct_curves(self):
        import copy
        for points in ([(0, -12)], [(12, 12)],
                       [(i * 12 // 128, i % 25 - 12) for i in range(129)]):
            song = self.fixture()
            curve = dict(points=[dict(position=p, value=v) for p, v in points])
            for note in song['score']['patterns']['m1']['beats'][0]['notes']:
                note['tremolo_bar'] = copy.deepcopy(curve)  # equality is by value, not object identity
            with self.subTest(count=len(points)):
                data, _ = TestGp5PitchedEffectExport.convert(song)
                restored = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Curve limits')
                self.assertEqual(restored['score'], song['score'])

    def test_partial_empty_invalid_and_conflicting_curves_refuse_atomically(self):
        import copy
        from vulturetracker import gpexport, tgimport
        for case, reason in (
            ('missing', 'identical curves'), ('null', 'identical curves'),
            ('different', 'identical curves'), ('extra-point', 'identical curves'),
            ('empty', 'at least one point'), ('descending', 'nondecreasing'),
            ('range', 'value'), ('too-many', '129'),
            ('dead', 'pitch/dead effect combination'), ('bend', 'pitch/dead effect combination'),
            ('slide', 'pitch/dead effect combination'), ('hammer', 'pitch/dead effect combination'),
            ('trill', 'repetition conflicts'), ('tremolo_picking', 'repetition conflicts'),
        ):
            song = self.fixture()
            notes = song['score']['patterns']['m1']['beats'][0]['notes']
            notes[1]['tremolo_bar'] = copy.deepcopy(notes[1]['tremolo_bar'])
            if case == 'missing':
                notes[1].pop('tremolo_bar')
            elif case == 'null':
                notes[1]['tremolo_bar'] = None
            elif case == 'different':
                notes[1]['tremolo_bar']['points'][1]['value'] = -11
            elif case == 'extra-point':
                notes[1]['tremolo_bar']['points'].insert(0, dict(position=0, value=0))
            elif case in ('empty', 'descending', 'range', 'too-many'):
                points = {'empty': [], 'descending': [(6, 0), (5, 0)],
                          'range': [(0, -13)], 'too-many': [(0, 0)] * 130}[case]
                for n in notes:
                    n['tremolo_bar'] = dict(points=[dict(position=p, value=v) for p, v in points])
            else:
                notes[0][case] = (dict(points=[dict(position=0, value=0)]) if case == 'bend' else
                                 dict(value=16, **({'fret': 7} if case == 'trill' else {}))
                                 if case in ('trill', 'tremolo_picking') else True)
            raw, channels = tgimport._raw(song), {'t1': dict(program=25, bank=0)}
            before = copy.deepcopy((song, raw, channels))
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, reason):
                gpexport.native_to_gp5(song, raw, channels=channels)
            self.assertEqual((song, raw, channels), before)

    def test_tied_metadata_and_percussion_do_not_bypass_refusal(self):
        from vulturetracker import gpexport, tgimport
        song = self.fixture()
        song['score']['patterns']['m1']['beats'][1]['notes'][1].pop('tremolo_bar')
        with self.assertRaisesRegex(ValueError, 'identical curves'):
            TestGp5PitchedEffectExport.convert(song)
        gp = _percussion.TestPercussionInterchange.gp_ring()
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), 'Drums')
        song['score']['patterns']['m1']['beats'][0]['notes'][0]['tremolo_bar'] = dict(
            points=[dict(position=0, value=0)])
        with self.assertRaisesRegex(ValueError, 'unsupported percussion technique'):
            gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=0, bank=128)})


@unittest.skipIf(guitarpro is None, "PyGuitarPro not installed (pip install pyguitarpro)")
class TestGp5BeatFlagsExport(unittest.TestCase):
    @staticmethod
    def gp_fixture():
        gp = harmonic_tab([None] * 4, fret=5, tuning=64)
        gp.title, gp.tempo = 'Beat flags ownership', 120
        track = gp.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(i + 1, p) for i, p in enumerate((64, 59, 55))]
        first, second = track.measures[0].voices
        for i, beat in enumerate(first.beats):
            beat.notes.append(M.Note(beat, string=2, value=5, velocity=95, type=M.NoteType.normal))
            beat.effect.slapEffect = M.SlapEffect((1, 2, 3, 0)[i])
            beat.effect.fadeIn = i != 2
            if i == 1:
                for n in beat.notes:
                    n.type = M.NoteType.tie
            beat.notes[0].effect.staccato = i == 3
            if i == 3:
                beat.notes[1].type = M.NoteType.dead
            other = M.Beat(second, start=960 + i * 960, duration=M.Duration(4), status=M.BeatStatus.normal)
            other.notes = [M.Note(other, string=3, value=5, velocity=95, type=M.NoteType.normal)]
            other.effect.slapEffect = M.SlapEffect((3, 1, 0, 2)[i])
            other.effect.fadeIn = i in (1, 2)
            second.beats.append(other)
        return gp

    @staticmethod
    def fixture():
        gp = TestGp5BeatFlagsExport.gp_fixture()
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), gp.title)
        song['module']['message'] = 'Scratch beat flag ownership qualification'
        song['score']['metadata']['comments'] = song['module']['message']
        return song

    def test_independent_voice_flags_ties_and_fades_roundtrip(self):
        import copy
        from vulturetracker import tablature, tgimport
        song = self.fixture()
        before = copy.deepcopy(song)
        data, report = TestGp5PitchedEffectExport.convert(song)
        decoded = gpimport._read_native_gp(data)
        restored = gpimport._native_gp_song(decoded, decoded.title)
        self.assertEqual(restored['score'], song['score'])
        plan = tablature.playback_plan(song, tgimport._raw(song))
        after = tablature.playback_plan(restored, tgimport._raw(restored))
        self.assertEqual(after['events'], plan['events'])
        self.assertEqual(after['midi_fades'], plan['midi_fades'])
        self.assertEqual([f['ticks'] for f in plan['midi_fades']], [1920, 1920, 960, 960, 480, 60])
        voices = decoded.tracks[0].measures[0].voices
        self.assertEqual([[b.effect.slapEffect.value for b in v.beats] for v in voices],
                         [[1, 2, 3, 0], [3, 1, 0, 2]])
        self.assertEqual([[b.effect.fadeIn for b in v.beats] for v in voices],
                         [[True, True, False, True], [False, True, True, False]])
        self.assertEqual(sum('track-wide MIDI expression' in w for w in report['warnings']), 1)
        self.assertEqual(song, before)

    def test_absent_false_and_rest_do_not_acquire_flags(self):
        song = self.fixture()
        song['score']['ties'] = []
        for p in song['score']['patterns'].values():
            for beat in p['beats']:
                for n in beat['notes']:
                    for key in ('fade_in', 'tapping', 'slapping', 'popping'):
                        n[key] = False
        song['score']['patterns']['m1']['beats'][0]['notes'] = []
        data, report = TestGp5PitchedEffectExport.convert(song)
        decoded = gpimport._read_native_gp(data)
        first = decoded.tracks[0].measures[0].voices[0].beats[0]
        self.assertEqual(first.status, M.BeatStatus.rest)
        self.assertFalse(first.notes)
        for t in decoded.tracks:
            for m in t.measures:
                for v in m.voices:
                    for b in v.beats:
                        self.assertFalse(b.effect.fadeIn)
                        self.assertEqual(b.effect.slapEffect, M.SlapEffect.none)
        self.assertFalse(any('native live/audio playback' in w for w in report['warnings']))

    def test_mixed_ownership_invalid_flags_and_tied_metadata_refuse_atomically(self):
        import copy
        from vulturetracker import gpexport, tgimport
        for case, reason in (
            ('fade-false', 'fade-in requires identical flags'),
            ('fade-missing', 'fade-in requires identical flags'),
            ('tech-none', 'tap/slap/pop requires identical techniques'),
            ('tech-other', 'tap/slap/pop requires identical techniques'),
            ('tied-fade', 'fade-in requires identical flags'),
            ('tied-tech', 'tap/slap/pop requires identical techniques'),
            ('multiple', 'mutually exclusive'),
            ('bad-fade', 'boolean'), ('bad-tech', 'boolean'),
            ('inexact-grace-velocity', 'GP grace velocity'),
        ):
            song = self.fixture()
            notes = song['score']['patterns']['m1']['beats'][1 if case.startswith('tied') else 0]['notes']
            n = notes[1]
            if case in ('fade-missing', 'tied-fade'):
                n.pop('fade_in')
            elif case == 'fade-false':
                n['fade_in'] = False
            elif case in ('tech-none', 'tied-tech'):
                n.pop('slapping' if case == 'tied-tech' else 'tapping')
            elif case == 'tech-other':
                n.pop('tapping')
                n['popping'] = True
            elif case == 'multiple':
                n['popping'] = True
            elif case == 'bad-fade':
                n['fade_in'] = 1
            elif case == 'bad-tech':
                n['tapping'] = 'yes'
            else:
                n['grace'] = dict(fret=3, value=16, velocity=48, transition='none', on_beat=False, dead=False)
            raw, channels = tgimport._raw(song), {'t1': dict(program=25, bank=0)}
            before = copy.deepcopy((song, raw, channels))
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, reason):
                gpexport.native_to_gp5(song, raw, channels=channels)
            self.assertEqual((song, raw, channels), before)

    def test_percussion_flags_remain_refused(self):
        from vulturetracker import gpexport, tgimport
        for flag in ('fade_in', 'tapping', 'slapping', 'popping'):
            gp = _percussion.TestPercussionInterchange.gp_ring()
            song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), 'Drums')
            song['score']['patterns']['m1']['beats'][0]['notes'][0][flag] = True
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, 'unsupported percussion technique'):
                gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=0, bank=128)})


@unittest.skipIf(guitarpro is None, 'PyGuitarPro not installed')
class TestGpInferredClef(unittest.TestCase):
    @staticmethod
    def fixture(tuning=(43, 38, 33, 28), program=33, version=5):
        gp = harmonic_tab([None], fret=5, tuning=tuning[0])
        gp.tracks[0].strings = [M.GuitarString(i + 1, pitch) for i, pitch in enumerate(tuning)]
        gp.tracks[0].channel.instrument = program
        gp.tracks[0].channel.volume = 128
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, version)), 'Bass clef')
        song['module']['message'] = 'Clef roundtrip'
        return song

    def test_inferred_bass_and_treble_roundtrip_actual_gp_formats_and_events(self):
        from vulturetracker import gpexport, tgimport, tablature
        for version in (3, 4, 5):
            for tuning, program, clef in (((43, 38, 33, 28), 33, 'bass'), ((64, 59), 33, 'treble'), ((43, 34), 25, 'bass')):
                with self.subTest(version=version, tuning=tuning, program=program):
                    song = self.fixture(tuning, program, version)
                    self.assertEqual(song['score']['tracks']['t1'].get('clef', 'treble'), clef)
                    data, _ = gpexport.native_to_gp(song, tgimport._raw(song),
                        channels={'t1': dict(program=program, bank=0)}, version=version)
                    restored = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Restored')
                    expected = dict(song['score'], metadata=dict(song['score']['metadata'], comments='Clef roundtrip'))
                    self.assertEqual(restored['score'], expected)
                    self.assertEqual(restored['module']['title'], 'Restored')
                    self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'],
                                     tablature.playback_plan(song, tgimport._raw(song))['events'])

    def test_mismatched_and_unsupported_clefs_still_refuse_without_mutation(self):
        import copy
        from vulturetracker import gpexport, tgimport
        for tuning, clef in (((43, 28), 'treble'), ((64, 59), 'bass'), ((43, 28), 'alto'), ((64,), 'tenor')):
            with self.subTest(tuning=tuning, clef=clef):
                song = self.fixture(tuning)
                song['score']['tracks']['t1']['clef'] = clef
                original = copy.deepcopy(song)
                with self.assertRaisesRegex(ValueError, 'infers .* clef'):
                    gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=33, bank=0)})
                self.assertEqual(song, original)

    def test_percussion_zero_tuning_keeps_implicit_treble(self):
        from vulturetracker import gpexport, tgimport
        gp = _percussion.TestPercussionInterchange.gp_ring()
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), 'Drums')
        song['module']['message'] = 'Percussion clef'
        self.assertNotIn('clef', song['score']['tracks']['t1'])
        data, _ = gpexport.native_to_gp5(song, tgimport._raw(song), channels={'t1': dict(program=0, bank=128)})
        restored = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Restored')
        self.assertNotIn('clef', restored['score']['tracks']['t1'])


@unittest.skipIf(guitarpro is None,'PyGuitarPro is optional')
class TestGp5ExtendedHarmonicExport(unittest.TestCase):
    @staticmethod
    def fixture(kind='tapped',data=0,fret=5):
        gp=harmonic_tab([None]*4,fret=fret,tuning=40)
        gp.title='GP5 harmonic export';gp.tempo=120
        gp.tracks[0].channel.volume=128
        gp.measureHeaders[0].isRepeatOpen=True;gp.measureHeaders[0].repeatClose=1
        gp.tracks[0].measures[0].voices[0].beats[1].notes[0].type=M.NoteType.tie
        song=gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp,5)),gp.title)
        song['module']['message']='Harmonic export fixture'
        song['score']['metadata']['comments']=song['module']['message']
        for b in song['score']['patterns']['m1']['beats']:
            for n in b['notes']:n['harmonic']=dict(type=kind,data=data)
        return song

    def test_tapped_intervals_pinch_semi_ties_repeats_and_fret_bounds(self):
        import copy
        from tests.test_gpexport_legacy import export,plan
        for kind,data in [('tapped',i) for i in range(6)]+[('pinch',0),('semi',0)]:
            for fret in (0,36):
                with self.subTest(kind=kind,data=data,fret=fret):
                    song=self.fixture(kind,data,fret);before=copy.deepcopy(song)
                    raw,_=export(song,5)
                    parsed=gpimport._read_native_gp(raw)
                    restored=gpimport._native_gp_song(parsed,song['module']['title'])
                    self.assertEqual(restored['score'],song['score'])
                    self.assertEqual(plan(restored),plan(song))
                    self.assertEqual(song,before)
                    if kind=='tapped':
                        self.assertEqual(parsed.tracks[0].measures[0].voices[0].beats[0].notes[0].effect.harmonic.fret,
                                         fret+(12,9,5,7,4,3)[data])

    def test_older_formats_and_nonrepresentable_data_still_refuse(self):
        import copy
        from tests.test_gpexport_legacy import export
        for version in (3,):
            for kind in ('tapped','pinch','semi'):
                song=self.fixture(kind);before=copy.deepcopy(song)
                with self.subTest(version=version,kind=kind),self.assertRaisesRegex(ValueError,'harmonic data0'):
                    export(song,version)
                self.assertEqual(song,before)
        for kind,data in [('tapped',1),('artificial',1),('artificial',4),('artificial',5)]:
            song=self.fixture(kind,data);before=copy.deepcopy(song)
            with self.subTest(version=4,kind=kind,data=data),self.assertRaisesRegex(ValueError,'harmonic data'):
                export(song,4)
            self.assertEqual(song,before)
        for kind in ('pinch','semi'):
            song=self.fixture(kind,1);before=copy.deepcopy(song)
            with self.subTest(kind=kind),self.assertRaisesRegex(ValueError,'harmonic data0'):
                export(song,5)
            self.assertEqual(song,before)

    def test_gp4_extended_harmonics_preserve_source_reader_data(self):
        from tests.test_gpexport_legacy import export,plan
        for kind,data in [('tapped',0),('pinch',0),('semi',0),('artificial',0),('artificial',2),('artificial',3)]:
            for fret in (0,36):
                with self.subTest(kind=kind,data=data,fret=fret):
                    song=self.fixture(kind,data,fret)
                    restored=gpimport._native_gp_song(gpimport._read_native_gp(export(song,4)[0]),song['module']['title'])
                    self.assertEqual(restored['score'],song['score'])
                    self.assertEqual(plan(restored),plan(song))


if __name__ == '__main__':
    unittest.main()
