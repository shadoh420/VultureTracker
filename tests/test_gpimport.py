"""Guitar Pro import (gpimport.py): the tab written with PyGuitarPro's own writer, imported, compiled and rendered.
The timing helpers run everywhere; the rest is skipped without PyGuitarPro (pip install pyguitarpro)."""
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


def tab(path):
    """Three measures of guitar (measure 2 repeated once) and a drum track: a tied note, a hammer-on, a full bend, a
    shift slide, vibrato, a dead note, a palm mute, a let-ring chord with a tempo change to 140, a natural harmonic,
    eighth triplets."""
    song = M.Song()
    song.tempo, song.title = 100, "gp test"
    hdrs = [M.MeasureHeader(number=i + 1, start=960 * (1 + 4 * i)) for i in range(3)]
    hdrs[1].isRepeatOpen, hdrs[1].repeatClose = True, 1
    song.measureHeaders = hdrs
    g = song.tracks[0]
    g.name = "Gtr"
    g.measures = [M.Measure(g, h) for h in hdrs]
    N, T, D = M.NoteType.normal, M.NoteType.tie, M.NoteType.dead

    def beat(m, q, value, notes, tuplet=None):
        v = m.voices[0]
        b = M.Beat(v, duration=M.Duration(value=value, tuplet=tuplet or M.Tuplet()), start=m.start + int(q * 960),
                   status=M.BeatStatus.normal)
        for string, fret, kind, eff in notes:
            n = M.Note(b, value=fret, string=string, type=kind, velocity=M.Velocities.forte)
            for k, val in eff.items():
                setattr(n.effect, k, val)
            b.notes.append(n)
        v.beats.append(b)
        return b
    m1, m2, m3 = g.measures
    beat(m1, 0, 4, [(5, 3, N, {})])
    beat(m1, 1, 4, [(5, 3, T, {})])
    beat(m1, 2, 8, [(3, 5, N, {"hammer": True})])
    beat(m1, 2.5, 8, [(3, 7, N, {})])
    bend = M.BendEffect(type=M.BendType.bend, value=4, points=[M.BendPoint(0, 0), M.BendPoint(6, 4), M.BendPoint(12, 4)])
    beat(m1, 3, 4, [(2, 8, N, {"bend": bend})])
    beat(m2, 0, 4, [(1, 5, N, {"slides": [M.SlideType.shiftSlideTo]})])
    beat(m2, 1, 4, [(1, 9, N, {"vibrato": True})])
    beat(m2, 2, 4, [(6, 0, D, {})])
    beat(m2, 3, 4, [(6, 3, N, {"palmMute": True})])
    b = beat(m3, 0, 2, [(6, 0, N, {"letRing": True}), (5, 2, N, {"letRing": True}), (4, 2, N, {"letRing": True})])
    b.effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(value=140))
    beat(m3, 2, 8, [(1, 12, N, {"harmonic": M.NaturalHarmonic()})])
    beat(m3, 2.5, 8, [])
    for k in range(3):
        beat(m3, 3 + k / 3, 8, [(1, k, N, {})], tuplet=M.Tuplet(3, 2))
    dr = M.Track(song, number=2, name="Drums", isPercussionTrack=True, strings=[M.GuitarString(n, 0) for n in range(1, 7)])
    dr.channel.channel = 9
    dr.channel.volume, dr.channel.balance = 128, 128  # the mixer's top: 0-16 steps read as 0-128
    dr.measures = [M.Measure(dr, h) for h in hdrs]
    for m in dr.measures:
        for q in range(4):
            v = m.voices[0]
            bb = M.Beat(v, duration=M.Duration(value=4), start=m.start + q * 960, status=M.BeatStatus.normal)
            bb.notes.append(M.Note(bb, value=36 if q % 2 == 0 else 38, string=1, type=N))
            bb.notes.append(M.Note(bb, value=42, string=2, type=N))
            v.beats.append(bb)
    song.tracks.append(dr)
    guitarpro.write(song, str(path))


class TestTiming(unittest.TestCase):
    def test_grid_and_speed(self):
        self.assertEqual(gpimport.grid_for({0, 960, 240, 480}), 4)          # sixteenths
        self.assertEqual(gpimport.grid_for({0, 320, 240}), 12)              # triplet eighths and sixteenths
        self.assertEqual(gpimport.speed_tempo(120, 4)[:2], (6, 120))         # 24 ticks a quarter: tempo = BPM
        self.assertEqual(gpimport.speed_tempo(100, 6)[:2], (4, 100))
        s, t, exact = gpimport.speed_tempo(200, 16)                         # 16 rows a quarter: more ticks per row
        self.assertTrue(32 <= t <= 255 and abs(t - exact) / exact < 0.005, (s, t, exact))

    def test_repeats_and_alternate_endings(self):
        h = lambda o=False, c=-1, alt=0: types.SimpleNamespace(isRepeatOpen=o, repeatClose=c, repeatAlternative=alt)  # noqa: E731
        # |: 0 1 [1. 2 :| [2. 3 | 4
        hs = [h(o=True), h(), h(c=1, alt=1), h(alt=2), h()]
        self.assertEqual(gpimport.play_order(hs), [0, 1, 2, 0, 1, 3, 4])
        self.assertEqual(gpimport.play_order([h(), h(o=True), h(c=2)]), [0, 1, 2, 1, 2, 1, 2])  # played three times


def repeat_gp_tab(configs):
    """Whole-measure notes with explicit GP repeat headers, no performance expansion."""
    song = M.Song()
    song.title, song.tempo = 'Repeat fixture', 120
    song.measureHeaders = [M.MeasureHeader(number=i + 1, start=960 + i * 3840) for i in range(len(configs))]
    track = song.tracks[0]
    track.strings, track.channel.volume = [M.GuitarString(1, 64)], 128
    track.channel.instrument = 25
    track.measures = [M.Measure(track, header) for header in song.measureHeaders]
    for i, (header, config) in enumerate(zip(song.measureHeaders, configs)):
        for key, value in config.items():
            setattr(header, key, value)
        voice = track.measures[i].voices[0]
        beat = M.Beat(voice, start=header.start, duration=M.Duration(value=1), status=M.BeatStatus.normal)
        beat.notes.append(M.Note(beat, value=5 + i, string=1, velocity=95, type=M.NoteType.normal))
        voice.beats.append(beat)
    return song


def write_repeat_gp(song, version):
    """TG-source GP5 header order, scoped fixture writer; production never monkeypatches."""
    import io
    from guitarpro.gp5 import GP5File

    def header_values(writer, header, flags):
        writer.writeU8(flags)
        if flags & 1:
            writer.writeI8(header.timeSignature.numerator)
        if flags & 2:
            writer.writeI8(header.timeSignature.denominator.value)
        if flags & 8:
            writer.writeU8(header.repeatClose + 1)
        if flags & 0x20:
            writer.writeMarker(header.marker)
        if flags & 0x40:
            writer.writeI8(header.keySignature.value[0])
            writer.writeI8(header.keySignature.value[1])
        if flags & 3:
            for beam in header.timeSignature.beams:
                writer.writeU8(beam)
        if flags & 0x10:
            writer.writeRepeatAlternative(header.repeatAlternative)
        else:
            writer.placeholder(1)
        writer.writeU8(header.tripletFeel.value)

    output = io.BytesIO()
    with patch.object(GP5File, 'writeMeasureHeaderValues', header_values):
        guitarpro.write(song, output, version={3: (3, 0, 0), 4: (4, 0, 6), 5: (5, 1, 0)}[version])
    return output.getvalue()


def native_tab(version=5):
    """Exact 13:8 rhythm, a cross-measure tie, rests, curves and GP5's second voice."""
    song = M.Song()
    song.title, song.artist, song.tempo = 'Native café', 'Writer', 137
    song.measureHeaders = [M.MeasureHeader(number=i + 1, start=960 + i * 3840) for i in range(2)]
    track = song.tracks[0]
    track.offset, track.name = 2, 'Lead'
    track.measures = [M.Measure(track, h) for h in song.measureHeaders]

    def add(mi, vi, duration, fret=None, kind=None):
        voice = track.measures[mi].voices[vi]
        start = track.measures[mi].start + sum(b.duration.time for b in voice.beats)
        beat = M.Beat(voice, start=start, duration=duration,
                      status=M.BeatStatus.rest if fret is None else M.BeatStatus.normal)
        if fret is not None:
            beat.notes.append(M.Note(beat, value=fret, string=vi + 1, velocity=95,
                                     type=kind or M.NoteType.normal))
        voice.beats.append(beat)
        return beat
    for i in range(13):
        add(0, 0, M.Duration(value=8, tuplet=M.Tuplet(13, 8)), None if i == 2 else 5)
    track.measures[0].voices[0].beats[0].notes[0].effect.slides = [M.SlideType.shiftSlideTo]
    add(1, 0, M.Duration(value=4), 5, M.NoteType.tie)
    add(1, 0, M.Duration(value=4))
    bend = add(1, 0, M.Duration(value=4), 7)
    bend.notes[0].velocity = 79
    bend.notes[0].effect.bend = M.BendEffect(type=M.BendType.bend, value=100,
                                           points=[M.BendPoint(0, 0), M.BendPoint(6, 4), M.BendPoint(12, 0)])
    bar = add(1, 0, M.Duration(value=4), 8)
    bar.effect.tremoloBar = M.BendEffect(type=M.BendType.dip, value=100,
                                       points=[M.BendPoint(0, 0), M.BendPoint(6, -4), M.BendPoint(12, 0)])
    if version == 5:
        add(0, 1, M.Duration(value=1))
        add(1, 1, M.Duration(value=1), 0)
    return song


def harmonic_tab(harmonics, *, fret=12, tuning=52, capo=0):
    """Small real GP fixture; harmonic objects occupy consecutive quarter notes."""
    song = M.Song()
    song.title, song.tempo = 'Harmonic fixture', 137
    count = (len(harmonics) + 3) // 4
    song.measureHeaders = [M.MeasureHeader(number=i + 1, start=960 + i * 3840) for i in range(count)]
    track = song.tracks[0]
    track.offset, track.fretCount = capo, 36
    track.clefTranspose = track.clefTransposeSecondary = 0
    track.strings = [M.GuitarString(1, tuning)]
    track.channel.instrument = 25
    track.measures = [M.Measure(track, header) for header in song.measureHeaders]
    for index, effect in enumerate(harmonics):
        voice = track.measures[index // 4].voices[0]
        beat = M.Beat(voice, start=voice.measure.start + (index % 4) * 960,
                      duration=M.Duration(value=4), status=M.BeatStatus.normal)
        note = M.Note(beat, value=fret, string=1, velocity=95, type=M.NoteType.normal)
        note.effect.harmonic = effect
        beat.notes.append(note)
        voice.beats.append(beat)
    return song


def let_ring_tab(kind='other', *, gates=(), reverse=False):
    """Real GP fixture: separate strings, an adjacent tie, or an overlap."""
    song = harmonic_tab([None] * (3 if kind == 'tie' else 2), fret=5, tuning=64)
    song.tempo = 120
    track = song.tracks[0]
    track.strings = [M.GuitarString(1, 64), M.GuitarString(2, 59)]
    track.channel.volume = 128
    beats = track.measures[0].voices[0].beats
    beats[0].notes[0].effect.letRing = True
    for gate in gates:
        setattr(beats[0].notes[0].effect, gate, True)
    for beat in beats[1:]:
        beat.notes[0].string, beat.notes[0].value = 2, 3
        beat.notes[0].effect.letRing = True
    if kind == 'tie':
        note = beats[1].notes[0]
        note.string, note.value, note.type, note.velocity = 1, 5, M.NoteType.tie, 31
    elif kind == 'overlap':
        note = beats[1].notes[0]
        note.string, note.value, note.effect.letRing = 1, 7, False
    elif kind == 'chord':
        other = beats[1].notes[0]
        other.effect.letRing = False
        same = M.Note(beats[1], string=1, value=5, velocity=95, type=M.NoteType.normal)
        same.effect.letRing = True
        beats[1].notes = [other, same] if reverse else [same, other]
    return song


@unittest.skipIf(guitarpro is None, 'PyGuitarPro not installed')
class TestNativeGpImport(unittest.TestCase):
    def test_swing_gp_versions_preserve_source_feel_and_performed_timing(self):
        from vulturetracker import tgimport, tablature
        for version in (3, 4, 5):
            for mode in (('eighth', 'sixteenth') if version == 5 else ('eighth',)):
                with self.subTest(version=version, mode=mode), tempfile.TemporaryDirectory() as tmp:
                    fixture = let_ring_tab()
                    fixture.measureHeaders[0].tripletFeel = getattr(M.TripletFeel, mode)
                    value = 8 if mode == 'eighth' else 16
                    for beat in fixture.tracks[0].measures[0].voices[0].beats:
                        beat.duration = M.Duration(value=value)
                        beat.notes[0].effect.letRing = False
                    source = self.write(Path(tmp), fixture, version)
                    song = gpimport._native_gp_song(gpimport._read_native_gp(source.read_bytes()), 'Swing')
                    self.assertEqual(song['score']['measures'][0]['swing'], mode)
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    boundary, end = (Fraction(2, 3), Fraction(1)) if value == 8 else (Fraction(1, 3), Fraction(1, 2))
                    self.assertEqual([Fraction(*e['at']) for e in events], [0, boundary, boundary, end])

    def write(self, folder, song, version=5):
        source = folder / f'source.gp{version}'
        guitarpro.write(song, str(source), version={3: (3, 0, 0), 4: (4, 0, 6), 5: (5, 1, 0)}[version])
        return source

    def assert_refused(self, song, expected, version=5):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, song, version)
            original = source.read_bytes()
            with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('preflight wrote samples')):
                with self.assertRaisesRegex(ValueError, expected):
                    gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertEqual(list(folder.iterdir()), [source])
            self.assertEqual(source.read_bytes(), original)

    def test_grace_gp_reader_uses_tuxguitar_byte_order_and_dead_fret_rules(self):
        from guitarpro import gp3
        from vulturetracker import tgimport, tablature
        def write_grace(writer, grace):
            # GP3/4 source bytes per TG's reader: transition before duration.
            writer.writeU8(255 if grace.isDead else grace.fret)
            writer.writeU8(writer.packVelocity(grace.velocity))
            writer.writeU8(grace.transition.value)
            writer.writeU8({64: 1, 32: 2, 16: 3}[grace.duration])
        for version in (3, 4, 5):
            for dead in (False, True):
                with self.subTest(version=version, dead=dead), tempfile.TemporaryDirectory() as tmp:
                    fixture = let_ring_tab('other')
                    source_note = fixture.tracks[0].measures[0].voices[0].beats[0].notes[0]
                    source_note.effect.letRing = False
                    source_note.effect.grace = M.GraceEffect(fret=2, duration=16, velocity=47,
                        transition=M.GraceEffectTransition.bend, isOnBeat=version == 5, isDead=dead)
                    with patch.object(gp3.GP3File, 'writeGrace', write_grace):
                        source = self.write(Path(tmp), fixture, version)
                    decoded = gpimport._read_native_gp(source.read_bytes())
                    song = gpimport._native_gp_song(decoded, 'Grace')
                    grace = song['score']['patterns']['m1']['beats'][0]['notes'][0]['grace']
                    self.assertEqual(grace, dict(fret=0 if dead and version < 5 else 2, value=16,
                        velocity=47, transition='bend', on_beat=version == 5, dead=dead))
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    self.assertEqual(sum(e.get('role') == 'grace' and e['type'] == 'note_on' for e in events), 1)
                    data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                    restored, _ = tgimport.read_tg(data)
                    musical = lambda values: [{k: v for k, v in e.items() if k not in ('id', 'beat', 'note', 'source_id')}
                                               for e in values]
                    self.assertEqual(musical(tablature.playback_plan(restored, tgimport._raw(restored))['events']), musical(events))

    def test_gp3_gp4_gp5_exact_written_native_roundtrip(self):
        import yaml
        from vulturetracker import api
        for version in (3, 4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                fixture = native_tab(version)
                fixture.measureHeaders[0].marker = M.Marker(title='Verse café', color=M.Color(23, 45, 67))
                fixture.tracks[0].measures[0].voices[0].beats[0].text = 'Let it breathe <softly>'
                source = self.write(folder, fixture, version)
                before = source.read_bytes()
                song, warnings = gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual(yaml.safe_load((folder / 'song.yaml').read_text(encoding='utf-8')), song)
                self.assertEqual(len(list((folder / 'samples').glob('*.wav'))), 7)
                self.assertIn('placeholder', warnings[0])
                self.assertEqual(song['module']['tempo'], 137)
                self.assertIn('Writer', song['module']['message'])
                self.assertIn('program 25, bank 0', song['module']['message'])
                score = song['score']
                self.assertEqual(score['measures'][0]['marker'], dict(title='Verse café', color='#172d43'))
                self.assertEqual(score['patterns']['m1']['beats'][0]['text'], 'Let it breathe <softly>')
                self.assertEqual(score['tracks']['t1']['capo'], 2)
                beats = score['patterns']['m1']['beats'][:13]
                self.assertEqual([Fraction(*b['at']) for b in beats], [Fraction(4 * i, 13) for i in range(13)])
                self.assertTrue(all(b['written'] == dict(value=8, dots=0, tuplet=[13, 8]) for b in beats))
                self.assertEqual(beats[2]['notes'], [])
                self.assertEqual(beats[0]['notes'][0]['pitch'], 71)
                self.assertEqual(beats[0]['notes'][0]['velocity'], 95)
                self.assertTrue(beats[0]['notes'][0]['slide'])
                self.assertNotIn('volume', beats[0]['notes'][0])
                self.assertEqual(score['ties'], [{'from': {'occurrence': 'o1', 'note': 't1_v1_b13_s1'},
                                                  'to': {'occurrence': 'o2', 'note': 't1_v1_b1_s1'}}])
                later = score['patterns']['m2']['beats']
                self.assertEqual(later[2]['notes'][0]['bend']['points'][1], dict(position=6, value=4))
                self.assertEqual(later[3]['notes'][0]['tremolo_bar']['points'][1], dict(position=6, value=-2))
                self.assertEqual(later[2]['notes'][0]['velocity'], 79)
                self.assertEqual({b['voice'] for b in later}, {0, 1} if version == 5 else {0})
                self.assertTrue(all(p['data'] == '' for p in song['patterns'].values()))
                self.assertEqual(api.load(folder / 'song.yaml'), song)
                prepared = api.prepare_playback(folder / 'song.yaml')
                self.assertEqual(prepared['plan']['duration']['quarters'], [8, 1])
                attacks = [e for e in prepared['plan']['events'] if e['type'] == 'note_on']
                self.assertTrue(attacks)
                self.assertIn(79, [e['velocity'] for e in attacks])

    def test_gates_vibrato_shift_slide_and_dotted_rest(self):
        for version in (4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                song = native_tab(version)
                beats = song.tracks[0].measures[1].voices[0].beats
                beats[2].notes[0].effect.bend = None
                beats[2].notes[0].effect.slides = [M.SlideType.shiftSlideTo]
                beats[2].notes[0].effect.palmMute = True
                beats[2].notes[0].effect.staccato = True
                beats[3].effect.tremoloBar = None
                beats[3].notes[0].effect.vibrato = True
                beats[3].notes[0].type = M.NoteType.dead
                # Shorten the rest and make the following quarter dotted: still four quarters.
                beats[1].duration = M.Duration(value=8)
                beats[2].duration.isDotted = True
                source = self.write(folder, song, version)
                converted, _ = gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
                result = converted['score']['patterns']['m2']['beats']
                note = result[2]['notes'][0]
                self.assertTrue(note['palm_mute'] and note['staccato'] and note['slide'])
                self.assertEqual(result[2]['written']['dots'], 1)
                self.assertEqual(result[2]['at'], [3, 2])
                self.assertTrue(result[3]['notes'][0]['dead'] and result[3]['notes'][0]['vibrato'])

    def test_native_dynamics_preserve_source_flags_and_velocity(self):
        from vulturetracker import api
        for version in (3, 4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                original = native_tab(version)
                notes = original.tracks[0].measures[0].voices[0].beats
                notes[0].notes[0].effect.slides = []
                notes[0].notes[0].effect.hammer = True
                notes[1].notes[0].effect.ghostNote = True
                if version == 5:
                    notes[3].notes[0].effect.accentuatedNote = True
                    notes[4].notes[0].effect.heavyAccentuatedNote = True
                source = self.write(folder, original, version)
                song, _ = gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
                beats = song['score']['patterns']['m1']['beats']
                self.assertTrue(beats[0]['notes'][0]['hammer'])
                self.assertTrue(beats[1]['notes'][0]['ghost'])
                self.assertEqual(beats[1]['notes'][0]['velocity'], 95)
                self.assertNotIn('volume', beats[1]['notes'][0])
                plan = api.prepare_playback(folder / 'song.yaml')['plan']
                attacks = {e['id']: e for e in plan['events'] if e['type'] == 'note_on'}
                self.assertEqual(attacks['o1/t1_v1_b2_s1']['velocity'], 54)
                self.assertEqual(attacks['o1/t1_v1_b2_s1']['authored_velocity'], 95)
                if version == 5:
                    self.assertTrue(beats[3]['notes'][0]['accent'])
                    self.assertTrue(beats[4]['notes'][0]['heavy_accent'])
                    self.assertEqual(attacks['o1/t1_v1_b4_s1']['velocity'], 111)
                    self.assertEqual(attacks['o1/t1_v1_b5_s1']['velocity'], 127)

    def test_native_harmonics_from_actual_gp_versions(self):
        from vulturetracker import tablature, tgimport
        groups = {
            3: [(M.NaturalHarmonic(), 'natural', 0), (M.ArtificialHarmonic(), 'artificial', 0)],
            4: [(M.NaturalHarmonic(), 'natural', 0), (M.TappedHarmonic(), 'tapped', 0),
                (M.PinchHarmonic(), 'pinch', 0), (M.SemiHarmonic(), 'semi', 0),
                (M.ArtificialHarmonic(M.PitchClass(11), M.Octave.ottava), 'artificial', 2),
                (M.ArtificialHarmonic(M.PitchClass(4), M.Octave.quindicesima), 'artificial', 3),
                (M.ArtificialHarmonic(M.PitchClass(4), M.Octave.ottava), 'artificial', 0)],
            5: [(M.NaturalHarmonic(), 'natural', 0),
                (M.ArtificialHarmonic(M.PitchClass(3), M.Octave.quindicesima), 'artificial', 0),
                (M.PinchHarmonic(), 'pinch', 0), (M.SemiHarmonic(), 'semi', 0)] +
               [(M.TappedHarmonic(12 + interval), 'tapped', i) for i, interval in enumerate((12, 9, 5, 7, 4, 3))] +
               [(M.TappedHarmonic(13), 'tapped', 0), (M.TappedHarmonic(255), 'tapped', 0)]}
        for version, cases in groups.items():
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                source = self.write(Path(tmp), harmonic_tab([h for h, _, _ in cases]), version)
                parsed = gpimport._read_native_gp(source.read_bytes())
                self.assertEqual(parsed.versionTuple[0], version)
                warnings = []
                song = gpimport._native_gp_song(parsed, parsed.title, warnings=warnings)
                notes = [n for pattern in song['score']['patterns'].values() for beat in pattern['beats'] for n in beat['notes']]
                self.assertEqual([n['harmonic'] for n in notes], [dict(type=kind, data=data) for _, kind, data in cases])
                attacks = [e for e in tablature.playback_plan(song, tgimport._raw(song))['events'] if e['type'] == 'note_on']
                self.assertEqual(len(attacks), len(cases))
                self.assertTrue(all(e.get('layers') for e in attacks))
                if version == 4:
                    decoded = [n.effect.harmonic for m in parsed.tracks[0].measures for b in m.voices[0].beats for n in b.notes][-3:]
                    self.assertEqual([(h.pitch.value, h.octave) for h in decoded],
                                     [(11, M.Octave.ottava), (4, M.Octave.quindicesima), (4, M.Octave.ottava)])
                    self.assertEqual([e['layers'][-1]['pitch'] for e in attacks[-3:]], [88, 83, 76])
                if version == 5:
                    self.assertEqual(len(warnings), 3)
                    self.assertIn('TuxGuitar 2.1.0 ignores these fields', warnings[0])
                    self.assertTrue(all(w in song['module']['message'] for w in warnings))
                else:
                    self.assertFalse(warnings)

    def test_native_repetition_actual_gp_rates_and_tg_roundtrip(self):
        from vulturetracker import tgimport, tablature
        for version in (4, 5):
            for field, cls, rates in (('trill', M.TrillEffect, (16, 32, 64)),
                                      ('tremoloPicking', M.TremoloPickingEffect, (8, 16, 32))):
                for rate in rates:
                    with self.subTest(version=version, effect=field, rate=rate), tempfile.TemporaryDirectory() as tmp:
                        source_song = harmonic_tab([M.NaturalHarmonic()], fret=5, tuning=64)
                        source_song.tracks[0].channel.volume = 128  # Neutral native mixer required by TG export.
                        effect = cls(duration=M.Duration(value=rate), **({'fret': 7} if field == 'trill' else {}))
                        setattr(source_song.tracks[0].measures[0].voices[0].beats[0].notes[0].effect, field, effect)
                        source = self.write(Path(tmp), source_song, version)
                        warnings = []
                        song = gpimport._native_gp_song(gpimport._read_native_gp(source.read_bytes()), 'repetition', warnings=warnings)
                        note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                        native_field = 'trill' if field == 'trill' else 'tremolo_picking'
                        self.assertEqual(note[native_field]['value'], rate)
                        self.assertFalse(warnings)
                        events = tablature.playback_plan(song, tgimport._raw(song))['events']
                        ons = [e for e in events if e['type'] == 'note_on']
                        self.assertEqual(len(ons), rate // 4)
                        self.assertEqual([e['pitch'] for e in ons],
                                         [69 + (2 if field == 'trill' and i % 2 else 0) for i in range(rate // 4)])
                        self.assertTrue(all('layers' not in e for e in ons))
                        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                        restored, _ = tgimport.read_tg(data)
                        # TG materializes the GP track's implicit treble clef;
                        # compare measures, written beats and note semantics.
                        self.assertEqual(_interchange.TestTgInterchange.semantics(restored)[2:], _interchange.TestTgInterchange.semantics(song)[2:])

    def test_native_repetition_gp_conflict_precedence_and_preserved_source_notice(self):
        for version in (4, 5):
            for field in ('trill', 'tremoloPicking'):
                for conflict in ('hammer', 'vibrato', 'slide', 'both'):
                    with self.subTest(version=version, effect=field, conflict=conflict), tempfile.TemporaryDirectory() as tmp:
                        source_song = harmonic_tab([None], fret=5, tuning=64)
                        eff = source_song.tracks[0].measures[0].voices[0].beats[0].notes[0].effect
                        if field == 'trill' or conflict == 'both':
                            eff.trill = M.TrillEffect(fret=7, duration=M.Duration(value=16))
                        if field == 'tremoloPicking' or conflict == 'both':
                            eff.tremoloPicking = M.TremoloPickingEffect(duration=M.Duration(value=16))
                        if conflict == 'slide':
                            eff.slides = [M.SlideType.shiftSlideTo]
                        elif conflict != 'both':
                            setattr(eff, conflict, True)
                        source = self.write(Path(tmp), source_song, version)
                        warnings = []
                        song = gpimport._native_gp_song(gpimport._read_native_gp(source.read_bytes()), 'conflict', warnings=warnings)
                        note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                        winner = ('trill' if conflict == 'both' else conflict if
                                  version == 5 and conflict in ('hammer', 'vibrato') or
                                  field == 'tremoloPicking' and conflict == 'slide' else
                                  'trill' if field == 'trill' else 'tremolo_picking')
                        for key in ('trill', 'tremolo_picking', 'slide', 'hammer', 'vibrato'):
                            self.assertEqual(key in note, key == winner)
                        self.assertEqual(len(warnings), 1)
                        self.assertIn(f'GP{version} reader normalized repetition conflicts', warnings[0])
                        self.assertIn(warnings[0], song['module']['message'])

    def test_native_repetition_invalid_gp_information_refuses(self):
        for field, effect in (
                ('trill', M.TrillEffect(fret=7, duration=M.Duration(value=8))),
                ('trill', M.TrillEffect(fret=-1, duration=M.Duration(value=16))),
                ('trill', M.TrillEffect(fret=37, duration=M.Duration(value=16))),
                ('trill', M.TrillEffect(fret=7, duration=M.Duration(value=16, isDotted=True))),
                ('tremoloPicking', M.TremoloPickingEffect(duration=M.Duration(value=64))),
                ('tremoloPicking', M.TremoloPickingEffect(duration=M.Duration(value=16, tuplet=M.Tuplet(3, 2))))):
            with self.subTest(field=field, effect=effect), tempfile.TemporaryDirectory() as tmp:
                source = self.write(Path(tmp), harmonic_tab([None], fret=5, tuning=64))
                parsed = gpimport._read_native_gp(source.read_bytes())
                setattr(parsed.tracks[0].measures[0].voices[0].beats[0].notes[0].effect, field, effect)
                with patch.object(gpimport, '_read_native_gp', return_value=parsed):
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaisesRegex(ValueError, 'trill|tremolo picking'):
                            gpimport.import_gp(source, Path(tmp) / 'out.yaml', Path(tmp) / 'samples', native=True)
                self.assertEqual(list(Path(tmp).iterdir()), [source])

    def test_native_repetition_invalid_gp_bytes_refuse_before_publication(self):
        for version in (4, 5):
            for field, method, effect in (
                    ('trill', 'toTrillPeriod', M.TrillEffect(fret=7, duration=M.Duration(value=16))),
                    ('tremoloPicking', 'toTremoloValue', M.TremoloPickingEffect(duration=M.Duration(value=16)))):
                with self.subTest(version=version, effect=field), tempfile.TemporaryDirectory() as tmp:
                    source_song = harmonic_tab([None], fret=5, tuning=64)
                    setattr(source_song.tracks[0].measures[0].voices[0].beats[0].notes[0].effect, field, effect)
                    with patch('guitarpro.gp4.GP4File.' + method, return_value=4):
                        source = self.write(Path(tmp), source_song, version)
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaisesRegex(ValueError, 'unsupported GP .* byte 4'):
                            gpimport.import_gp(source, Path(tmp) / 'out.yaml', Path(tmp) / 'samples', native=True)
                    self.assertEqual(list(Path(tmp).iterdir()), [source])

    def test_native_let_ring_gp_versions_ties_and_serialized_chord_order(self):
        from vulturetracker import tgimport, tablature
        for version in (3, 4, 5):
            for kind, end in (('other', 2), ('tie', 3), ('chord', 1)):
                with self.subTest(version=version, kind=kind), tempfile.TemporaryDirectory() as tmp:
                    # GP writes strings in numbered order even if the input list
                    # is reversed. Native import must follow the actual file.
                    source = self.write(Path(tmp), let_ring_tab(kind, reverse=True), version)
                    warnings = []
                    song = gpimport._native_gp_song(gpimport._read_native_gp(source.read_bytes()), 'ring', warnings=warnings)
                    self.assertFalse(warnings)
                    notes = song['score']['patterns']['m1']['beats'][0]['notes']
                    self.assertTrue(notes[0]['let_ring'])
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    head = next(e for e in events if e['type'] == 'note_on')
                    self.assertEqual(next(e['at'] for e in events if e['id'] == head['id'] and e['type'] == 'note_off'), [end, 1])
                    if kind == 'chord':
                        self.assertEqual([n['string'] for n in song['score']['patterns']['m1']['beats'][1]['notes']], [1, 2])
                    data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                    restored, _ = tgimport.read_tg(data)
                    self.assertEqual(_interchange.TestTgInterchange.semantics(restored)[2:], _interchange.TestTgInterchange.semantics(song)[2:])

    def test_native_let_ring_gp_gate_order_and_source_notices(self):
        from vulturetracker import tgimport, tablature
        for version in (4, 5):
            for gates, winner, at in ((('palmMute',), 'palm_mute', [1, 8]),
                                       (('staccato',), 'staccato', [1, 2]),
                                       (('palmMute', 'staccato'), 'staccato', [1, 2])):
                with self.subTest(version=version, gates=gates), tempfile.TemporaryDirectory() as tmp:
                    source = self.write(Path(tmp), let_ring_tab(gates=gates), version)
                    warnings = []
                    song = gpimport._native_gp_song(gpimport._read_native_gp(source.read_bytes()), 'ring', warnings=warnings)
                    note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                    self.assertTrue(note[winner])
                    self.assertNotIn('let_ring', note)
                    self.assertFalse(note.get('palm_mute' if winner == 'staccato' else 'staccato'))
                    self.assertEqual(len(warnings), 1)
                    self.assertIn("'let_ring': True", warnings[0])
                    self.assertIn(warnings[0], song['module']['message'])
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    self.assertEqual(next(e['at'] for e in events if e['type'] == 'note_off' and e['note'] == note['id']), at)

    def test_native_let_ring_gp_overlap_preserves_held_gate(self):
        from vulturetracker import tgimport, tablature
        for version in (3, 4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                source = self.write(Path(tmp), let_ring_tab('overlap'), version)
                song = gpimport._native_gp_song(gpimport._read_native_gp(source.read_bytes()), 'held')
                plan = tablature.playback_plan(song, tgimport._raw(song))
                held = [e for e in plan['events'] if e.get('hold')]
                self.assertEqual(len(held), 1)
                self.assertEqual(next(e['at'] for e in plan['events'] if e['type'] == 'note_off' and e['id'] == held[0]['id']), [2, 1])

    def test_ambiguous_gp4_harmonic_refuses_with_location_before_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, harmonic_tab([M.ArtificialHarmonic()]), 4)
            parsed = gpimport._read_native_gp(source.read_bytes())
            parsed.tracks[0].measures[0].voices[0].beats[0].notes[0].effect.harmonic = M.ArtificialHarmonic(
                M.PitchClass(1), M.Octave.ottava)
            with patch.object(gpimport, '_read_native_gp', return_value=parsed):
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('preflight wrote samples')):
                    with self.assertRaisesRegex(ValueError, 'measure 1.*beat 1.*string 1: ambiguous GP4 artificial harmonic'):
                        gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertEqual(list(folder.iterdir()), [source])

    def test_harmonic_publication_keeps_warning_and_native_layers(self):
        import yaml
        from vulturetracker import api
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, harmonic_tab([M.ArtificialHarmonic(M.PitchClass(3), M.Octave.quindicesima)]))
            song, warnings = gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertEqual(yaml.safe_load((folder / 'song.yaml').read_text(encoding='utf-8')), song)
            self.assertEqual(len(list((folder / 'samples').glob('*.wav'))), 7)
            self.assertTrue(any('GP5 artificial harmonic' in w for w in warnings))
            prepared = api.prepare_playback(folder / 'song.yaml')
            attack = next(e for e in prepared['plan']['events'] if e['type'] == 'note_on')
            self.assertEqual(attack['layers'], [dict(pitch=64, velocity=31), dict(pitch=76, velocity=95)])

    def test_gp_measure_tempo_normalization_and_source_metadata(self):
        from vulturetracker import tablature, tgimport, api
        for version in (3, 4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = harmonic_tab([None] * 12)
                source.tempo = 120
                beats = source.tracks[0].measures[1].voices[0].beats
                beats[0].effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(180))
                beats[2].effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(240, duration=4))
                beats[3].effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(60))
                path = self.write(folder, source, version)
                parsed = gpimport._read_native_gp(path.read_bytes())
                warnings = []
                song = gpimport._native_gp_song(parsed, parsed.title, warnings=warnings)
                self.assertEqual(song['patterns']['m2']['data'], '00: ... .. ... T3C\n')
                self.assertEqual(song['patterns']['m3']['data'], '')  # tempo inherits
                plan = tablature.playback_plan(song, tgimport._raw(song))
                self.assertEqual(plan['tempos'], [{'at': [0, 1], 'bpm': 120}, {'at': [4, 1], 'bpm': 60}])
                self.assertEqual(plan['duration']['seconds'], [10, 1])
                self.assertTrue(any('quarter 2, transition duration 4' in w for w in warnings))
                self.assertTrue(any('last traversed tempo (60 BPM)' in w for w in warnings))
                self.assertIn('voice 1, beat 3: source tempo 240 BPM at quarter 2, transition duration 4', song['module']['message'])
                if version == 5:
                    saved, notices = gpimport.import_gp(path, folder / 'song.yaml', folder / 'samples', native=True)
                    self.assertEqual(saved['score'], song['score'])
                    self.assertEqual(saved['patterns'], song['patterns'])
                    self.assertEqual(len(list((folder / 'samples').glob('*.wav'))), 7)
                    self.assertTrue(any('discards transition durations' in w for w in notices))
                    self.assertEqual(api.prepare_playback(folder / 'song.yaml')['plan']['tempos'], plan['tempos'])

    def test_gp_tempo_first_measure_override_voice_traversal_and_bounds(self):
        from vulturetracker import tablature, tgimport
        source = harmonic_tab([None] * 4)
        source.tempo = 120
        measure = source.tracks[0].measures[0]
        measure.voices[0].beats[2].effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(240))
        later_voice = measure.voices[1]
        rest = M.Beat(later_voice, start=measure.start, duration=M.Duration(value=4), status=M.BeatStatus.rest)
        rest.effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(60))
        later_voice.beats.append(rest)
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(Path(tmp), source)
            parsed = gpimport._read_native_gp(path.read_bytes())
            song = gpimport._native_gp_song(parsed, parsed.title)
            self.assertEqual(song['module']['tempo'], 120)
            self.assertEqual(song['patterns']['m1']['data'], '00: ... .. ... T3C\n')
            self.assertEqual(tablature.playback_plan(song, tgimport._raw(song))['tempos'],
                             [{'at': [0, 1], 'bpm': 60}])
            self.assertIn('voice 2, beat 1: source tempo 60 BPM', song['module']['message'])
        for version in (3, 4, 5):
            for value in (31, 256):
                invalid = harmonic_tab([None] * 4)
                invalid.tracks[0].measures[0].voices[0].beats[2].effect.mixTableChange = M.MixTableChange(
                    tempo=M.MixTableItem(value))
                with self.subTest(version=version, value=value):
                    self.assert_refused(invalid, 'tempo change must be 32..255', version)

    def test_unsupported_source_refuses_before_output(self):
        for field, value, error in (
                ('slides', [M.SlideType.legatoSlideTo], 'only shift slide'),):
            with self.subTest(field=field):
                song = native_tab()
                setattr(song.tracks[0].measures[0].voices[0].beats[0].notes[0].effect, field, value)
                self.assert_refused(song, error)
        song = native_tab()
        song.measureHeaders[0].repeatClose = 101
        self.assert_refused(song, 'measure 1: repeat open/count')
        song = native_tab()
        song.tracks[0].isPercussionTrack = True
        self.assert_refused(song, 'percussion flag contradicts primary MIDI route')
        song = native_tab()
        song.tracks[0].measures[0].voices[0].beats[0].effect.hasRasgueado = True
        self.assert_refused(song, 'track 1, measure 1, voice 1, beat 1: unsupported hasRasgueado')
        song = native_tab(3)
        song.tracks[0].measures[1].voices[0].beats[3].effect.tremoloBar.value = 75
        self.assert_refused(song, 'GP3 tremolo-bar depth cannot be represented exactly', 3)
        song = native_tab()
        song.tracks[0].measures[1].voices[0].beats[0].duration = M.Duration(value=1)
        self.assert_refused(song, 'outside pattern')
        song = native_tab()
        song.tracks[0].measures[0].voices[0].beats[0].notes[0].type = M.NoteType.tie
        self.assert_refused(song, 'tie has no adjacent')

    def test_full_bundle_validation_precedes_publication(self):
        from vulturetracker.song import SongError
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, native_tab())
            with patch('vulturetracker.api.prepare_playback', side_effect=SongError(['compiler rejected candidate'], [])):
                with self.assertRaisesRegex(SongError, 'compiler rejected candidate'):
                    gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertEqual(list(folder.iterdir()), [source])

    def test_gp5_common_display_mix_and_header_fields_are_retained(self):
        from vulturetracker import gpexport, tgimport
        fixture = harmonic_tab([None] * 9, fret=25)
        track = fixture.tracks[0]
        track.fretCount, track.clefTranspose = 24, 12
        track.channel.chorus = 16
        fixture.measureHeaders[1].hasDoubleBar = True
        fixture.measureHeaders[1].keySignature = fixture.measureHeaders[2].keySignature = M.KeySignature.DMajor
        first = track.measures[0].voices[0].beats[0]
        first.notes[0].durationPercent = .75
        first.notes[0].swapAccidentals = True
        first.effect.mixTableChange = M.MixTableChange(volume=M.MixTableItem(120))
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(Path(tmp), fixture)
            original = path.read_bytes()
            warnings = []
            song = gpimport._native_gp_song(gpimport._read_native_gp(original), 'Metadata', warnings=warnings)
            self.assertEqual(song['score']['tracks']['t1']['max_fret'], 25)
            self.assertTrue(song['score']['measures'][1]['double_bar'])
            self.assertEqual(song['score']['measures'][1]['staff']['t1']['key'], dict(fifths=2, mode='major'))
            self.assertNotIn('staff', song['score']['measures'][2])
            self.assertEqual(song['score']['patterns']['m1']['beats'][0]['written']['value'], 4)
            for field in ('durationPercent', 'swapAccidentals', 'clefTranspose', 'chorus', 'volume'):
                self.assertIn(field, song['module']['message'])
            self.assertTrue(any('not emulated' in w for w in warnings))
            song['score'].setdefault('metadata', {})['comments'] = 'Header round-trip fixture'
            for version in (3, 4, 5):
                data, _ = gpexport.native_to_gp(song, tgimport._raw(song), channels={'t1': dict(program=25, bank=0)}, version=version)
                decoded = gpimport._read_native_gp(data)
                self.assertEqual([h.keySignature for h in decoded.measureHeaders],
                                 [M.KeySignature.CMajor, M.KeySignature.DMajor, M.KeySignature.DMajor])
                self.assertEqual([h.hasDoubleBar for h in decoded.measureHeaders], [False, True, False])
            with self.assertRaisesRegex(ValueError, 'double-barline'):
                tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': dict(program=25, bank=0)})
            self.assertEqual(path.read_bytes(), original)

    def test_tied_note_lookup_uses_beat_identity(self):
        # Two otherwise equal tie beats must resolve their own preceding notes.
        fixture = harmonic_tab([None] * 4, fret=0)
        beats = fixture.tracks[0].measures[0].voices[0].beats
        for i, beat in enumerate(beats):
            beat.notes[0].value = 0 if i < 2 else 7
            if i % 2:
                beat.notes[0].type = M.NoteType.tie
        for version in (3, 4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                path = self.write(Path(tmp), fixture, version)
                parsed = gpimport._read_native_gp(path.read_bytes())
                self.assertEqual([b.notes[0].value for b in parsed.tracks[0].measures[0].voices[0].beats], [0, 0, 7, 7])
                song = gpimport._native_gp_song(parsed, 'Ties')
                self.assertEqual(len(song['score']['ties']), 2)

    def test_gp5_declared_drum_frets_do_not_limit_keys_or_relax_guitar_bounds(self):
        fixture = harmonic_tab([None], fret=42, tuning=0)
        track = fixture.tracks[0]
        track.isPercussionTrack, track.fretCount = True, 87
        track.channel.channel = track.channel.effectChannel = 9
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(Path(tmp), fixture)
            song = gpimport._native_gp_song(gpimport._read_native_gp(path.read_bytes()), 'Drums')
            self.assertEqual(song['score']['patterns']['m1']['beats'][0]['notes'][0]['pitch'], 42)
            self.assertIn("'source': 87", song['module']['message'])
        invalid = harmonic_tab([None], fret=37)
        invalid.tracks[0].fretCount = 24
        self.assert_refused(invalid, 'fret count outside native range')

    def test_publication_races_preserve_existing_user_files(self):
        for destination in ('song', 'samples'):
            with self.subTest(destination=destination), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = self.write(folder, native_tab())
                output, samples = folder / 'song.yaml', folder / 'samples'

                def create_competing_destination(*args, **kwargs):
                    if destination == 'song':
                        output.write_bytes(b'user song')
                    else:
                        samples.mkdir()
                        (samples / 'keep.wav').write_bytes(b'user sample')
                    return {}

                with patch('vulturetracker.api.prepare_playback', side_effect=create_competing_destination):
                    with self.assertRaises(FileExistsError):
                        gpimport.import_gp(source, output, samples, native=True)
                if destination == 'song':
                    self.assertEqual(output.read_bytes(), b'user song')
                else:
                    self.assertEqual((samples / 'keep.wav').read_bytes(), b'user sample')
                    self.assertFalse(output.exists())
                self.assertFalse(list(folder.glob('.gp-native-*')))

    def test_raw_reader_rounds_like_tg_but_refuses_vibrato_and_unknown_tuplets(self):
        import struct
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, native_tab())
            data = source.read_bytes()
            point = struct.pack('<ii?', 30, 100, False)
            self.assertEqual(data.count(point), 1)
            for position, value, expected in ((9, 100, (2, 4)), (30, 101, (6, 4))):
                with self.subTest(position=position, value=value):
                    changed = data.replace(point, struct.pack('<ii?', position, value, False))
                    warnings = []
                    song = gpimport._native_gp_song(gpimport._read_native_gp(changed), 'Rounded', warnings=warnings)
                    points = [p for pattern in song['score']['patterns'].values() for beat in pattern['beats']
                              for note in beat['notes'] for p in note.get('bend', {}).get('points', [])]
                    self.assertIn(dict(position=expected[0], value=expected[1]), points)
                    self.assertIn(str((position, value)), song['module']['message'])
                    self.assertTrue(any('TuxGuitar 2.1.0 rounded' in w for w in warnings))
            source.write_bytes(data.replace(point, struct.pack('<ii?', 30, 100, True)))
            with self.assertRaisesRegex(ValueError, 'per-point bend/bar vibrato'):
                gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertFalse((folder / 'samples').exists())
            end = struct.pack('<ii?', 60, 0, False)
            self.assertIn(end, data)
            source.write_bytes(data.replace(end, struct.pack('<ii?', 29, 0, False)))
            with self.assertRaisesRegex(ValueError, 'points are out of order'):
                gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertFalse((folder / 'samples').exists())
            # A serialized 13:8 tuplet with an unsupported count must not become 1:1.
            # Locate the duration encoding after the beat's 0x20 flag.
            marker = b'\x20\x01' + struct.pack('<i', 13)
            self.assertGreater(data.count(marker), 0)
            source.write_bytes(data.replace(marker, b'\x20\x01' + struct.pack('<i', 14), 1))
            with self.assertRaisesRegex(ValueError, 'measure 1.*unsupported written tuplet 14'):
                gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertFalse((folder / 'samples').exists())

    def test_invalid_destinations_are_checked_before_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, native_tab())
            output = folder / 'song.yaml'
            samples = folder / 'samples'
            output.write_text('keep', encoding='utf-8')
            with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('preflight wrote samples')):
                for destination in (output, folder / 'missing' / 'song.yaml', folder / 'NUL.yaml', source):
                    with self.subTest(destination=destination), self.assertRaises(ValueError):
                        gpimport.import_gp(source, destination, samples, native=True)
                with self.assertRaises(ValueError):
                    gpimport.import_gp(source, folder / 'new.yaml', output / 'samples', native=True)
            self.assertEqual(output.read_text(encoding='utf-8'), 'keep')
            self.assertFalse(samples.exists())

    def test_actual_cli_native_opt_in_and_legacy_default(self):
        import os
        import subprocess
        import sys
        from vulturetracker import api
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = self.write(folder, native_tab())
            for native in (True, False):
                output = folder / ('native.yaml' if native else 'legacy.yaml')
                command = [sys.executable, '-m', 'vulturetracker', 'import', str(source), '-o', str(output)]
                if native:
                    command.append('--native-tab')
                result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                        text=True, timeout=60,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                song = api.load(output)
                self.assertEqual(len(list(folder.glob(output.stem + '_samples/*.wav'))), 7)
                if native:
                    beats = [b for p in song['score']['patterns'].values() for b in p['beats']]
                    notes = [n for b in beats for n in b['notes']]
                    self.assertEqual((len(beats), len(notes), len(song['score']['ties'])), (19, 16, 1))
                    self.assertEqual(sorted(set(n['velocity'] for n in notes)), [79, 95])
                    self.assertTrue(all('volume' not in n for n in notes))
                    self.assertIn('placeholder', result.stdout)
                else:
                    self.assertNotIn('score', song)
                    self.assertTrue(any(p['data'] for p in song['patterns'].values()))


@unittest.skipIf(guitarpro is None, "PyGuitarPro not installed (pip install pyguitarpro)")
class TestPlaceholders(unittest.TestCase):
    def test_pluck_pitch(self):
        import numpy as np
        for hz in (65.406, 261.626, 2093.005, 4186.009):
            y = gpimport.pluck(hz, seconds=1.0)
            s = np.abs(np.fft.rfft(y * np.hanning(len(y)), 1 << 20))
            f = np.fft.rfftfreq(1 << 20, 1 / 44100)
            m = (f > hz * 0.9) & (f < hz * 1.1)
            self.assertLess(abs(1200 * np.log2(f[m][s[m].argmax()] / hz)), 2, hz)  # measured, in cents


@unittest.skipIf(guitarpro is None, "PyGuitarPro not installed (pip install pyguitarpro)")
class TestGpImport(unittest.TestCase):
    def test_a_tab_becomes_a_song(self):
        import numpy as np
        from vulturetracker import api, dsp
        from vulturetracker.library import read_audio
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            tab(d / "t.gp5")
            song, warnings = gpimport.import_gp(d / "t.gp5", d / "t.yaml", d / "t_samples")
            self.assertEqual(warnings, ['Guitar Pro text decoded with cp1252.'])
            m = song["module"]
            self.assertEqual((m["tempo"], m["speed"]), (100, 4))              # triplets: 6 rows a quarter
            self.assertEqual(song["orders"], ["m1", "m2", "m2_2", "m3"])       # the repeat played out
            names = [c["name"] for c in m["channels"]]
            self.assertEqual(names, ["Gtr str 1", "Gtr str 2", "Gtr str 3", "Gtr str 4", "Gtr str 5", "Gtr str 6",
                                     "Drums drum 1", "Drums drum 2", "Tempo"])
            self.assertEqual([(c.get("volume"), c.get("pan")) for c in m["channels"][5:7]], [(52, None), (None, 64)])  # 64 is the default, left out
            cell = {}
            for name, pat in song["patterns"].items():
                for line in pat["data"].splitlines():
                    row, _, rest = line.partition(": ")
                    for ch, c in enumerate(rest.split(" | ")):
                        cell[(name, int(row), ch)] = c
            self.assertEqual(cell[("m1", 0, 4)], "C-4 01 v48 ...")           # A string, fret 3
            self.assertEqual(cell[("m1", 12, 4)], "=== .. ... ...")          # tied on for a quarter, then off
            self.assertEqual(cell[("m1", 15, 2)], "D-5 01 v48 GFF")          # hammer-on: not struck again
            self.assertEqual([cell[("m1", r, 1)][-3:] for r in range(18, 21)], ["F04", "F03", "F04"])  # the full bend
            self.assertEqual(cell[("m2", 0, 1)], "=== .. ... ...")           # the bent note ends: first pass only
            self.assertEqual(cell[("m2_2", 0, 1)], "... .. ... ...")
            self.assertEqual(cell[("m2", 6, 0)], "C#6 01 v48 H44")           # after the slide, with vibrato
            self.assertEqual(cell[("m2", 12, 5)], "E-3 01 v16 SC1")          # dead note
            self.assertEqual(cell[("m2", 21, 5)], "=== .. ... ...")          # palm mute: half its length
            self.assertEqual(cell[("m3", 0, 8)], "... .. ... T8C")           # tempo 140
            self.assertEqual(cell[("m3", 12, 0)], "E-6 01 v48 ...")          # natural harmonic at 12
            self.assertEqual([cell[("m3", r, 0)][:3] for r in (18, 20, 22)], ["E-5", "F-5", "F#5"])  # triplets
            self.assertEqual(cell[("m1", 0, 6)][:6], "C-3 02")               # kick (36) on the kit instrument
            kit = song["instruments"][2]["keymap"]
            self.assertEqual(song["samples"][next(k for k in kit if k["notes"] == "F#3")["sample"]]["name"], "kit_hat")  # 42
            res = api.check(str(d / "t.yaml"))
            self.assertEqual((res["errors"], [w for w in res["warnings"] if " rings at " not in w]), ([], []))  # no
            # anti-aliasing warnings either (the kit's kick rings at 53 Hz, G#1 +45 cents: its ring warning is expected)
            solo = api.load(d / "t.yaml")  # the guitar alone, for its pitches
            for c in solo["module"]["channels"]:
                c["muted"] = c["name"].startswith("Drums")
            api.render(solo, str(d / "t.wav"), base_dir=d)
            x, r, _ = read_audio(d / "t.wav")

            def hz(a, b):
                return dsp.pitch_of(x[int(a * r):int(b * r)][None], r)
            cents = lambda got, want: 1200 * np.log2(got / want)  # noqa: E731
            self.assertLess(abs(cents(hz(0.05, 0.5), 130.81)), 10)         # C-4
            self.assertLess(abs(cents(hz(1.53, 1.75), 293.66)), 10)        # the hammered D-5
            self.assertLess(abs(cents(hz(1.80, 1.87), 392.00)), 10)        # G-5 bent...
            self.assertLess(abs(cents(hz(2.12, 2.35), 440.00)), 10)        # ... a whole tone up

    def test_the_app_imports_a_tab_beside_it(self):
        from vulturetracker import gui
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            tab(d / "riff.gp5")
            out, warnings = gui.import_beside(d / "riff.gp5")
            self.assertEqual((out.name, warnings), ("riff.yaml", ['Guitar Pro text decoded with cp1252.']))
            self.assertTrue((d / "riff_samples" / "kit_kick.wav").exists())
            out2, _ = gui.import_beside(d / "riff.gp5")
            self.assertEqual(out2.name, "riff-2.yaml")                        # nothing replaced

    # ---- the 0.9.0 audit (scratch/audit-100, agentC)

    def one_beat(self, d, name="Gtr", capo=0, notes=((5, 3),), harmonic=False):
        """A one-measure tab: a whole note of `notes` ((string, fret), ...) on a track called `name` with a capo at `capo`;
        imported, it returns the song."""
        song = M.Song()
        h = M.MeasureHeader(number=1, start=960)
        song.measureHeaders = [h]
        g = song.tracks[0]
        g.name, g.offset = name, capo
        g.measures = [M.Measure(g, h)]
        v = g.measures[0].voices[0]
        b = M.Beat(v, duration=M.Duration(value=1), start=960, status=M.BeatStatus.normal)
        for string, fret in notes:
            n = M.Note(b, value=fret, string=string, type=M.NoteType.normal, velocity=M.Velocities.forte)
            if harmonic:
                n.effect.harmonic = M.NaturalHarmonic()
            b.notes.append(n)
        v.beats.append(b)
        guitarpro.write(song, str(d / "t.gp5"))
        return gpimport.import_gp(d / "t.gp5", d / "t.yaml", d / "t_samples")[0]

    def test_a_capo_raises_the_pitch(self):
        # Guitar Pro writes frets from the capo; TuxGuitar sounds track offset + fret + string (MidiSequenceParser)
        with tempfile.TemporaryDirectory() as tmp:
            for capo, harmonic, want in ((0, False, "C-4"), (2, False, "D-4"), (2, True, "B-4")):
                song = self.one_beat(Path(tmp), capo=capo, notes=((5, 12 if harmonic else 3),), harmonic=harmonic)
                with self.subTest(capo=capo, harmonic=harmonic):
                    self.assertEqual(song["patterns"]["m1"]["data"].split()[1], want)  # A string (A-3): fret 3, or the octave harmonic

    def test_a_long_track_name_keeps_its_string_numbers(self):
        # "Großgroß..." grows by two letters when transliterated: the cut fell on " str N" and every string had one name
        with tempfile.TemporaryDirectory() as tmp:
            song = self.one_beat(Path(tmp), name="Großgroßgitarre", notes=((1, 0), (2, 0), (3, 0)))
            names = [c["name"] for c in song["module"]["channels"]]
            self.assertEqual([n[-5:] for n in names], ["str 1", "str 2", "str 3"])
            self.assertTrue(all(len(n) <= 20 and n.isascii() for n in names), names)


class TestGuitarProEncoding(unittest.TestCase):
    @staticmethod
    def fixture(text, version=5):
        gp = harmonic_tab([None] * 4, fret=5, tuning=64)
        gp.tempo = 120
        gp.tracks[0].channel.volume = 128
        song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(gp, 5)), 'Encoding')
        score = song['score']
        score['metadata'] = {key: text for key in ('title', 'artist', 'album', 'author', 'copyright', 'transcriber', 'comments')}
        # GP3/4 share one author/writer field; equal credits round-trip there.
        score['metadata']['writer'] = text
        song['module']['title'], song['module']['message'] = text, text
        track = score['tracks']['t1']
        track['name'] = text
        if version != 3:
            track['lyrics'] = dict(from_measure=1, text=text)
        score['measures'][0]['marker'] = dict(title=text, color='#000000')
        beat = score['patterns']['m1']['beats'][0]
        beat['text'] = text
        beat['chord'] = dict(name=text, first_fret=1, frets=[0])
        return song

    @staticmethod
    def convert(song, encoding, version=5):
        from vulturetracker import gpexport, tgimport
        return gpexport.native_to_gp(song, tgimport._raw(song), version=version, encoding=encoding,
                                    channels={'t1': dict(program=25, bank=0)})

    def test_canonical_names_and_unsafe_codecs(self):
        for value, expected in ((None, 'cp1252'), ('Windows-1251', 'cp1251'), (' UTF8 ', 'utf-8'),
                                ('Shift-JIS', 'shift_jis'), ('ascii', 'ascii'), ('iso2022_jp', 'iso2022_jp')):
            self.assertEqual(gpimport.guitar_pro_encoding(value), expected)
        for value in ('', 1252, {}, 'unknown-charset', 'utf-16', 'utf-16-le', 'utf-32', 'utf-8-sig',
                      'utf-7', 'base64_codec', 'hex_codec', 'rot_13', 'unicode_escape', 'raw_unicode_escape'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'ASCII-compatible text codec'):
                gpimport.guitar_pro_encoding(value)

    def test_utf8_cyrillic_japanese_all_authored_text_and_versions(self):
        import copy
        for encoding, text in (('cp1252', 'café'), ('utf-8', '音楽'), ('cp1251', 'Песня'), ('shift_jis', '音楽')):
            for version in (3, 4, 5):
                with self.subTest(encoding=encoding, version=version):
                    song = self.fixture(text, version)
                    before = copy.deepcopy(song)
                    data, report = self.convert(song, encoding, version)
                    self.assertEqual(data[1:25], f'FICHIER GUITAR PRO v{version}.00'.encode('ascii'))
                    self.assertEqual(report['encoding'], gpimport.guitar_pro_encoding(encoding))
                    parsed = gpimport._read_native_gp(data, encoding)
                    restored = gpimport._native_gp_song(parsed, text)
                    self.assertEqual(restored['score'], song['score'])
                    self.assertEqual(song, before)
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        src = root / f'source.gp{version}'
                        src.write_bytes(data)
                        imported, warnings = gpimport.import_gp(src, root / 'song.yaml', root / 'samples',
                                                               native=True, encoding=encoding)
                        self.assertEqual(imported['score'], song['score'])
                        self.assertIn(f'Guitar Pro text decoded with {report["encoding"]}.', warnings)
                        self.assertEqual(src.read_bytes(), data)

    def test_unrepresentable_ambiguous_and_byte_limit_failures_preserve_input(self):
        import copy
        for encoding, text, expected in (('cp1252', 'Песня', 'not representable'),
                                         ('shift_jis', '\u00a5', 'does not round-trip'),
                                         ('utf-8', '音' * 8, 'chord name: text exceeds 21 encoded bytes')):
            song = self.fixture(text)
            before = copy.deepcopy(song)
            with self.subTest(encoding=encoding, text=text), self.assertRaisesRegex(ValueError, expected):
                self.convert(song, encoding)
            self.assertEqual(song, before)
        for field, text in (('title', '音' * 86), ('track', '音' * 14), ('text', '音' * 86),
                            ('lyrics', '音' * 21846)):
            song = self.fixture('音')
            if field == 'track':
                song['score']['tracks']['t1']['name'] = text
            elif field == 'lyrics':
                song['score']['tracks']['t1']['lyrics']['text'] = text
            elif field == 'text':
                song['score']['patterns']['m1']['beats'][0]['text'] = text
            else:
                song['score']['metadata'][field] = text
            before = copy.deepcopy(song)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'encoded bytes'):
                self.convert(song, 'utf-8')
            self.assertEqual(song, before)

    def test_malformed_input_refuses_before_publication(self):
        data, _ = self.convert(self.fixture('Песня'), 'cp1251')
        for native in (False, True):
            with self.subTest(native=native), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = root / 'source.gp5'
                src.write_bytes(data)
                with self.assertRaisesRegex(ValueError, 'UnicodeDecodeError'):
                    gpimport.import_gp(src, root / 'song.yaml', root / 'samples', native=native, encoding='utf-8')
                self.assertEqual(list(root.iterdir()), [src])
                self.assertEqual(src.read_bytes(), data)

    def test_combined_legacy_credit_byte_limit_cannot_truncate(self):
        import copy
        for version in (3, 4):
            song = self.fixture('音', version)
            song['score']['metadata']['author'] = '音' * 43
            song['score']['metadata']['writer'] = '楽' * 43
            before = copy.deepcopy(song)
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'combined author/writer.*255 encoded bytes'):
                self.convert(song, 'utf-8', version)
            self.assertEqual(song, before)

    def test_gpx_xml_keeps_its_declared_encoding(self):
        from tests.test_gpx import rhythm_clef_fixture, bcfs, gp7
        for version in (6, 7):
            xml = rhythm_clef_fixture(version).replace(b'GP rhythm and clefs', '音楽'.encode('utf-8'))
            data = b'BCFS' + bcfs({'score.gpif': xml}) if version == 6 else gp7(xml)
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = root / 'source.gp'
                src.write_bytes(data)
                song, warnings = gpimport.import_gp(src, root / 'song.yaml', root / 'samples', native=True,
                                                   encoding='cp1251')
                self.assertEqual(song['score']['metadata']['title'], '音楽')
                self.assertTrue(any('XML declares its own text encoding' in w for w in warnings))
                self.assertEqual(src.read_bytes(), data)


class TestGuitarProGroupIdentity(unittest.TestCase):
    def test_redundant_group_labels_export_without_changing_bytes_or_source(self):
        import copy
        for version in (3,4,5):
            for rank in (0,7):
                with self.subTest(version=version,rank=rank):
                    song=TestGuitarProEncoding.fixture('Groups',version)
                    expected=TestGuitarProEncoding.convert(song,None,version)[0]
                    for pattern in song['score']['patterns'].values():
                        for beat in pattern['beats']:beat['cohort']=rank
                    before=copy.deepcopy(song)
                    self.assertEqual(TestGuitarProEncoding.convert(song,None,version)[0],expected)
                    self.assertEqual(song,before)
        song=_gp5.TestGp5BeatFlagsExport.fixture()
        from vulturetracker import gpexport,tgimport
        convert=lambda s:gpexport.native_to_gp5(s,tgimport._raw(s),channels={'t1':dict(program=25,bank=0)})[0]
        expected=convert(song)
        for pattern in song['score']['patterns'].values():
            for beat in pattern['beats']:beat['cohort']=7
        before=copy.deepcopy(song);self.assertEqual(convert(song),expected);self.assertEqual(song,before)

    def test_distinct_groups_refuse_even_without_annotations(self):
        import copy
        from vulturetracker import gpexport,tgimport
        song=_gp5.TestGp5BeatFlagsExport.fixture()
        for pattern in song['score']['patterns'].values():
            for beat in pattern['beats']:
                for key in ('text','chord','stroke','pick_stroke'):beat.pop(key,None)
                if beat.get('voice',0)==1:beat['cohort']=1
        before=copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError,'GP reimport merges independent beat groups'):
            gpexport.native_to_gp5(song,tgimport._raw(song),channels={'t1':dict(program=25,bank=0)})
        self.assertEqual(song,before)


_MOVED_TEST_CASES = {
    'TestChordInterchange': 'tests.test_gpimport_interchange',
    'TestFadeInterchange': 'tests.test_gpimport_interchange',
    'TestGp5BeatFlagsExport': 'tests.test_gp5_export',
    'TestGp5BendSlideExport': 'tests.test_gp5_export',
    'TestGp5ExtendedHarmonicExport': 'tests.test_gp5_export',
    'TestGp5PitchedEffectExport': 'tests.test_gp5_export',
    'TestGp5TremoloBarExport': 'tests.test_gp5_export',
    'TestGp5VibratoHammerExport': 'tests.test_gp5_export',
    'TestGpInferredClef': 'tests.test_gp5_export',
    'TestLyricsInterchange': 'tests.test_gpimport_interchange',
    'TestPercussionInterchange': 'tests.test_gpimport_percussion',
    'TestPercussionOrnamentInterchange': 'tests.test_gpimport_percussion',
    'TestRepeatInterchange': 'tests.test_gpimport_interchange',
    'TestSourcePanInterchange': 'tests.test_gpimport_interchange',
    'TestStrokeInterchange': 'tests.test_gpimport_interchange',
    'TestTapSlapPopInterchange': 'tests.test_gpimport_interchange',
    'TestTgInterchange': 'tests.test_gpimport_interchange',
    'TestWrittenVoiceInterchange': 'tests.test_gpimport_interchange',
}


def __getattr__(name):
    mod_name = _MOVED_TEST_CASES.get(name)
    if mod_name is not None:
        import importlib
        return getattr(importlib.import_module(mod_name), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


from tests import test_gp5_export as _gp5
from tests import test_gpimport_interchange as _interchange


if __name__ == '__main__':
    unittest.main()
