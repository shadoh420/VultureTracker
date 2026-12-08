"""Guitar Pro percussion and ornament interchange tests."""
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
from tests import test_gpimport_interchange as _interchange
from tests.test_gpimport import let_ring_tab, write_repeat_gp


class TestPercussionInterchange(unittest.TestCase):
    @staticmethod
    def written_notes(song):
        endpoints = {}
        notes = []
        for oid, name in zip(song['score']['order_ids'], song['orders']):
            for beat in song['score']['patterns'][name]['beats']:
                for note in beat['notes']:
                    identity = (oid, beat['voice'], tuple(beat['at']), note['string'],
                                note['fret'], note['pitch'], note['velocity'])
                    notes.append(identity)
                    endpoints[oid, note['id']] = identity
        ties = [(endpoints[t['from']['occurrence'], t['from']['note']],
                 endpoints[t['to']['occurrence'], t['to']['note']]) for t in song['score']['ties']]
        return sorted(notes), sorted(ties)

    @staticmethod
    def xml():
        import xml.etree.ElementTree as ET
        root = ET.fromstring(_interchange.TestTgInterchange.xml())
        root.find('.//TGChannel/bank').text = '128'
        root.find('.//TGChannel/program').text = '0'
        root.find('.//TGTrack/offset').text = '0'
        for string in root.findall('.//TGString'):
            string.text = '0'
        for note, key in zip(root.findall('.//note'), (36, 42, 38, 38, 42, 1, 100)):
            for child in list(note):
                note.remove(child)
            note.set('value', str(key))
        root.find('.//TGLyric').text = 'kick  snare\r\nhat'
        headers = root.findall('.//TGMeasureHeader')
        ET.SubElement(headers[0], 'repeatOpen')
        ET.SubElement(headers[1], 'repeatClose').text = '1'
        return ET.tostring(root, encoding='unicode').replace('\r', '&#13;')

    @staticmethod
    def gp_song(key=99, version=5):
        song = _interchange.TestLyricsInterchange.gp_song('drum  words' if version != 3 else '')
        track = song.tracks[0]
        track.isPercussionTrack = True
        track.channel.channel = track.channel.effectChannel = 9
        track.channel.instrument = 0
        track.strings = [M.GuitarString(1, 0), M.GuitarString(2, 0)]
        voice = track.measures[0].voices[0]
        voice.beats[0].notes[0].value = key
        tied = M.Beat(voice, start=1920, duration=M.Duration(value=4), status=M.BeatStatus.normal)
        tied.notes.append(M.Note(tied, value=key, string=1, velocity=95, type=M.NoteType.tie))
        voice.beats.append(tied)
        if version == 5:
            other = track.measures[0].voices[1]
            beat = M.Beat(other, start=960, duration=M.Duration(value=4), status=M.BeatStatus.normal)
            beat.notes.append(M.Note(beat, value=42, string=2, velocity=79, type=M.NoteType.normal))
            other.beats.append(beat)
        song.measureHeaders[0].isRepeatOpen = True
        song.measureHeaders[0].repeatClose = 1
        return song

    def test_tg_keys_lanes_voices_ties_repeats_lyrics_and_routes_roundtrip(self):
        import io
        import zipfile
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport, tablature
        song, _ = tgimport.read_tg(_interchange.TestTgInterchange.archive(self.xml()))
        notes = [n for p in song['score']['patterns'].values() for b in p['beats'] for n in b['notes']]
        self.assertEqual([n['pitch'] for n in notes], [36, 42, 38, 38, 42, 1, 100])
        self.assertTrue(all(n['fret'] == n['pitch'] for n in notes))
        self.assertEqual([n['string'] for n in notes], [1, 2, 1, 1, 2, 1, 1])
        self.assertEqual(len(song['score']['ties']), 1)
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 0, 'bank': 128}})
        restored, _ = tgimport.read_tg(data)
        self.assertEqual(restored['score'], song['score'])
        before = tablature.repeat_projection(song, tgimport._raw(song)).plan
        after = tablature.repeat_projection(restored, tgimport._raw(restored)).plan
        self.assertEqual(after['events'], before['events'])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            root = ET.fromstring(archive.read('content.xml'))
        self.assertEqual({p.get('key'): p.get('value') for p in root.findall('.//TGChannelParameter')},
                         {'gm-channel-1': '9', 'gm-channel-2': '9'})
        with self.assertRaisesRegex(ValueError, 'classification'):
            tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 0, 'bank': 0}})

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_raw_key_99_ties_and_occurrences_survive_all_formats(self):
        from vulturetracker import tgimport
        for version in (3, 4, 5):
            with self.subTest(version=version):
                data = write_repeat_gp(self.gp_song(version=version), version)
                parsed = gpimport._read_native_gp(data)
                song = gpimport._native_gp_song(parsed, 'Drums')
                self.assertEqual(song['score']['tracks']['t1']['midi']['bank'], 128)
                beats = song['score']['patterns']['m1']['beats']
                self.assertEqual([b['notes'][0]['pitch'] for b in beats if b['voice'] == 0], [99, 99])
                self.assertEqual(len(song['score']['ties']), 1)
                self.assertEqual(song['score']['measures'][0]['repeat_close'], 1)
                if version != 3:
                    self.assertEqual(song['score']['tracks']['t1']['lyrics']['text'], 'drum  words')
                exported, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                    channels={'t1': {'program': 0, 'bank': 128}})
                restored, _ = tgimport.read_tg(exported)
                self.assertEqual(self.written_notes(restored), self.written_notes(song))

    def test_tg_invalid_percussion_refuses_before_any_output(self):
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        for case in ('key0', 'key101', 'tuning', 'capo', 'bend', 'slide', 'routes'):
            root = ET.fromstring(self.xml())
            if case.startswith('key'):
                root.find('.//note').set('value', case[3:])
            elif case in ('tuning', 'capo'):
                root.find('.//TGString' if case == 'tuning' else './/TGTrack/offset').text = '1'
            elif case == 'routes':
                ET.SubElement(root.find('.//TGChannel'), 'TGChannelParameter', key='gm-channel-1', value='0')
            else:
                ET.SubElement(root.find('.//note'), case)
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                src = folder / 'invalid.tg'
                src.write_bytes(_interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, folder / 'song.yaml', folder / 'samples')
                self.assertEqual(list(folder.iterdir()), [src])

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_raw_route_contradictions_keys_and_effects_refuse_atomically(self):
        for version in (3, 4, 5):
            for case in ('flagfalse-route9', 'flagtrue-route0', 'secondary', 'key0', 'key100', 'key101',
                         'tuning', 'capo', 'bend'):
                song = self.gp_song(version=version)
                track = song.tracks[0]
                if case == 'flagfalse-route9':
                    track.isPercussionTrack = False
                elif case == 'flagtrue-route0':
                    track.channel.channel = 0
                elif case == 'secondary':
                    track.channel.effectChannel = 3
                elif case.startswith('key'):
                    track.measures[0].voices[0].beats[0].notes[0].value = int(case[3:])
                elif case == 'tuning':
                    track.strings[0].value = 1
                elif case == 'capo':
                    track.offset = 1
                else:
                    track.measures[0].voices[0].beats[0].notes[0].effect.bend = M.BendEffect(
                        type=M.BendType.bend, points=[M.BendPoint(0, 0), M.BendPoint(12, 2)])
                with self.subTest(version=version, case=case), tempfile.TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    src = folder / f'invalid.gp{version}'
                    data = write_repeat_gp(song, version)
                    src.write_bytes(data)
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaises(ValueError):
                            gpimport.import_gp(src, folder / 'song.yaml', folder / 'samples', native=True)
                    self.assertEqual(list(folder.iterdir()), [src])
                    self.assertEqual(src.read_bytes(), data)

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_actual_saved_import_uses_drum_kit_and_retains_written_score(self):
        import yaml
        from vulturetracker import tgimport
        for kind in ('tg', 'gp3', 'gp4', 'gp5'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source, output, samples = folder / ('source.' + kind), folder / 'song.yaml', folder / 'samples'
                if kind == 'tg':
                    source.write_bytes(_interchange.TestTgInterchange.archive(self.xml()))
                    song, _ = tgimport.import_tg(source, output, samples)
                else:
                    version = int(kind[-1])
                    source.write_bytes(write_repeat_gp(self.gp_song(version=version), version))
                    song, _ = gpimport.import_gp(source, output, samples, native=True)
                written = yaml.safe_load(output.read_text(encoding='utf-8'))
                self.assertEqual(written, song)
                self.assertEqual(written['instruments'][1]['name'], 'drums (placeholder)')
                self.assertEqual(len(list(samples.glob('*.wav'))), len(gpimport.KIT))
                self.assertTrue(all(Path(folder / sample['file']).is_file() for sample in written['samples'].values()))
                self.assertEqual(written['instruments'][1]['keymap'][0]['play_note'], 'C-5')
                data, _ = tgimport.native_to_tg(written, tgimport._raw(written),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
                saved = folder / 'roundtrip.tg'
                saved.write_bytes(data)
                restored, _ = tgimport.read_tg(saved.read_bytes())
                self.assertEqual(self.written_notes(restored), self.written_notes(written))
                self.assertEqual(restored['score']['measures'], written['score']['measures'])

    def test_mixed_track_publication_keeps_distinct_guitar_and_kit_instruments(self):
        import copy
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        for drum_first in (True, False):
            root = ET.fromstring(self.xml())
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
            with self.subTest(drum_first=drum_first), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder / 'mixed.tg'
                source.write_bytes(_interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
                song, _ = tgimport.import_tg(source, folder / 'song.yaml', folder / 'samples')
                for track in song['score']['tracks'].values():
                    expected = 'drums' if track['midi']['bank'] == 128 else 'guitar'
                    self.assertEqual(song['instruments'][track['instrument']]['name'], expected + ' (placeholder)')
                self.assertEqual(len(song['instruments']), 2)

    def test_percussion_clef_export_maps_only_neutral_bank128_and_reports_it(self):
        import copy
        from vulturetracker import tgimport
        song, _ = tgimport.read_tg(_interchange.TestTgInterchange.archive(self.xml()))
        track = song['score']['tracks']['t1']
        track.update(clef='percussion', key=dict(fifths=0, mode='major'))
        original = copy.deepcopy(song)
        data, report = tgimport.native_to_tg(song, tgimport._raw(song),
                                             channels={'t1': {'program': 0, 'bank': 128}})
        self.assertEqual(song, original)
        self.assertTrue(any('native percussion clef serialized as TG treble' in w for w in report['warnings']))
        restored, _ = tgimport.read_tg(data)
        self.assertEqual(restored['score']['tracks']['t1']['clef'], 'treble')
        self.assertEqual(restored['score']['tracks']['t1']['midi']['bank'], 128)
        self.assertEqual(self.written_notes(restored), self.written_notes(song))
        for key in (dict(fifths=1, mode='major'), dict(fifths=0, mode='minor')):
            track['key'] = key
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'neutral 0/major'):
                tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 0, 'bank': 128}})
        pitched, _ = tgimport.read_tg(_interchange.TestTgInterchange.archive(_interchange.TestTgInterchange.xml()))
        pitched['score']['tracks']['t1']['clef'] = 'percussion'
        with self.assertRaisesRegex(ValueError, 'clef'):
            tgimport.native_to_tg(pitched, tgimport._raw(pitched), channels={'t1': {'program': 25, 'bank': 0}})

    def test_tg_percussion_dynamics_and_gates_preserve_authored_fields(self):
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport, tablature
        # Installed TG 2.1.0 vectors: 960 ticks/quarter, BPM137, half-note head.
        cases = [(tag, velocity, min(127, max(15, velocity + delta)), 1920)
                 for tag, delta in (('ghostNote', -16), ('accentuatedNote', 16), ('heavyAccentuatedNote', 32))
                 for velocity in (15, 95, 120)]
        cases += [('staccato', 95, 95, 960), ('deadNote', 95, 95, 68), ('palmMute', 95, 95, 137)]
        for tag, velocity, performed, ticks in cases:
            with self.subTest(tag=tag, velocity=velocity):
                root = ET.fromstring(self.xml())
                first = root.find('.//note')
                first.set('velocity', str(velocity))
                ET.SubElement(first, tag)
                song, _ = tgimport.read_tg(_interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
                authored = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                self.assertEqual((authored['pitch'], authored['string'], authored['velocity']), (36, 1, velocity))
                self.assertTrue(authored[tgimport.FLAGS[tag]])
                plan = tablature.repeat_projection(song, tgimport._raw(song)).plan
                events = [e for e in plan['events'] if e['id'] == 'play_1/' + authored['id']]
                # Native note-off is identity/gate-only; its metadata keeps the
                # written velocity, while TG repeats performed velocity there.
                self.assertEqual([e['velocity'] for e in events], [performed, velocity])
                self.assertEqual([Fraction(*e['at']) * 960 for e in events], [0, ticks])
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(restored['score'], song['score'])
                self.assertEqual(tablature.repeat_projection(restored, tgimport._raw(restored)).plan['events'],
                                 plan['events'])
        for index, release in ((2, 3360), (3, 4800)):
            root = ET.fromstring(self.xml())
            ET.SubElement(root.findall('.//note')[index], 'staccato')
            song, _ = tgimport.read_tg(_interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
            plan = tablature.repeat_projection(song, tgimport._raw(song)).plan
            snare = [e for e in plan['events'] if e['pitch'] == 38 and e['type'] == 'note_off']
            self.assertEqual(Fraction(*snare[0]['at']) * 960, release)

    def test_tg_percussion_technique_conflicts_and_unsupported_flags_refuse_atomically(self):
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        for tags in (('ghostNote', 'accentuatedNote'), ('palmMute', 'staccato'),
                     ('hammer',), ('vibrato',), ('fadeIn',), ('harmonic',)):
            root = ET.fromstring(self.xml())
            for tag in tags:
                ET.SubElement(root.find('.//note'), tag)
            with self.subTest(tags=tags), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder / 'invalid.tg'
                source.write_bytes(_interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected publication')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(source, folder / 'song.yaml', folder / 'samples')
                self.assertEqual(list(folder.iterdir()), [source])

    def test_saved_percussion_techniques_and_clef_mapping_use_actual_output(self):
        import xml.etree.ElementTree as ET
        import yaml
        from vulturetracker import tgimport
        root = ET.fromstring(self.xml())
        for index, tag in ((0, 'ghostNote'), (1, 'palmMute'), (2, 'deadNote'), (3, 'staccato')):
            ET.SubElement(root.findall('.//note')[index], tag)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / 'source.tg', folder / 'song.yaml'
            source.write_bytes(_interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
            song, _ = tgimport.import_tg(source, output, folder / 'samples')
            actual = yaml.safe_load(output.read_text(encoding='utf-8'))
            self.assertEqual(actual, song)
            actual['score']['tracks']['t1'].update(clef='percussion', key=dict(fifths=0, mode='major'))
            data, report = tgimport.native_to_tg(actual, tgimport._raw(actual),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
            exported = folder / 'export.tg'
            exported.write_bytes(data)
            restored, _ = tgimport.read_tg(exported.read_bytes())
            actual['score']['tracks']['t1']['clef'] = 'treble'
            self.assertEqual(restored['score'], actual['score'])
            self.assertIn('stored treble field', report['warnings'][-1])

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_percussion_unqualified_techniques_remain_refused(self):
        for field in ('vibrato', 'hammer'):
            song = self.gp_song()
            note = song.tracks[0].measures[0].voices[0].beats[0].notes[0]
            setattr(note.effect, field, True)
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder / 'source.gp5'
                source.write_bytes(write_repeat_gp(song, 5))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected publication')):
                    with self.assertRaisesRegex(ValueError, 'percussion techniques'):
                        gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
                self.assertEqual(list(folder.iterdir()), [source])

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_percussion_versioned_flags_and_native_tg_roundtrip(self):
        from vulturetracker import tgimport, tablature
        fields = {'ghostNote': ('ghost', 79, 1920), 'accentuatedNote': ('accent', 111, 1920),
                  'heavyAccentuatedNote': ('heavy_accent', 127, 1920),
                  'staccato': ('staccato', 95, 960), 'dead': ('dead', 95, 68), 'palmMute': ('palm_mute', 95, 137)}
        for version in (3, 4, 5):
            allowed = ('ghostNote', 'dead') if version == 3 else tuple(
                field for field in fields if version == 5 or field != 'heavyAccentuatedNote')
            for field in allowed:
                with self.subTest(version=version, field=field):
                    source = self.gp_song(version=version)
                    note = source.tracks[0].measures[0].voices[0].beats[0].notes[0]
                    if field == 'dead':
                        note.type = M.NoteType.dead
                    else:
                        setattr(note.effect, field, True)
                    parsed = gpimport._read_native_gp(write_repeat_gp(source, version))
                    song = gpimport._native_gp_song(parsed, 'Drum techniques')
                    native_field, velocity, release = fields[field]
                    authored = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                    self.assertEqual(authored['velocity'], 95)
                    self.assertTrue(authored[native_field])
                    plan = tablature.repeat_projection(song, tgimport._raw(song)).plan
                    events = [e for e in plan['events'] if e['id'] == 'play_1/' + authored['id']]
                    self.assertEqual(events[0]['velocity'], velocity)
                    self.assertEqual([Fraction(*e['at']) * 960 for e in events], [0, release])
                    data, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                     channels={'t1': {'program': 0, 'bank': 128}})
                    restored, _ = tgimport.read_tg(data)
                    self.assertEqual(self.written_notes(restored), self.written_notes(song))
                    self.assertTrue(restored['score']['patterns']['m1']['beats'][0]['notes'][0][native_field])
            unsupported = ('accentuatedNote', 'heavyAccentuatedNote', 'staccato', 'palmMute') if version == 3 else (
                ('heavyAccentuatedNote',) if version == 4 else ())
            for field in unsupported:
                # Test before a GP writer has irreversibly dropped/downgraded it.
                source = self.gp_song(version=version)
                source.versionTuple = (version, 0, 0)
                setattr(source.tracks[0].measures[0].voices[0].beats[0].notes[0].effect, field, True)
                with self.subTest(version=version, unsupported=field), self.assertRaisesRegex(ValueError, 'GP version'):
                    gpimport._native_gp_song(source, 'Unsupported')

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_percussion_raw_bits_conflicts_and_invalid_velocity_refuse_atomically(self):
        from guitarpro.gp3 import GP3File
        from guitarpro.gp4 import GP4File
        from guitarpro.gp5 import GP5File
        for version, reader in ((3, GP3File), (4, GP4File), (5, GP5File)):
            cases = [('velocity', 0), ('velocity', 143)]
            if version < 5:
                cases.append(('raw_bit', 0x02))
            if version == 3:
                cases.append(('raw_bit', 0x40))
            if version >= 4:
                cases += [('dynamics', 0), ('gates', 0)]
            for case, value in cases:
                source = self.gp_song(version=version)
                note = source.tracks[0].measures[0].voices[0].beats[0].notes[0]
                if case == 'velocity':
                    note.velocity = value
                elif case == 'dynamics':
                    note.effect.ghostNote = note.effect.accentuatedNote = True
                elif case == 'gates':
                    note.effect.palmMute = note.effect.staccato = True
                original_flags = reader.packNoteFlags
                def flags(writer, written):
                    return original_flags(writer, written) | (value if case == 'raw_bit' and written is note else 0)
                with patch.object(reader, 'packNoteFlags', flags):
                    data = write_repeat_gp(source, version)
                with self.subTest(version=version, case=case, value=value), tempfile.TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    path = folder / f'invalid.gp{version}'
                    path.write_bytes(data)
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaises(ValueError):
                            gpimport.import_gp(path, folder / 'song.yaml', folder / 'samples', native=True)
                    self.assertEqual(list(folder.iterdir()), [path])
                    self.assertEqual(path.read_bytes(), data)

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_saved_gp_percussion_flags_and_default_velocity(self):
        import yaml
        from guitarpro.gp3 import GP3File
        from guitarpro.gp4 import GP4File
        from guitarpro.gp5 import GP5File
        from vulturetracker import tgimport
        for version, writer in ((3, GP3File), (4, GP4File), (5, GP5File)):
            source = self.gp_song(version=version)
            note = source.tracks[0].measures[0].voices[0].beats[0].notes[0]
            note.type = M.NoteType.dead
            note.effect.ghostNote = True
            if version >= 4:
                note.effect.palmMute = True
            implicit = write_repeat_gp(source, version)
            original_flags = writer.packNoteFlags
            def flags(owner, written):
                return original_flags(owner, written) | 0x10
            with patch.object(writer, 'packNoteFlags', flags):
                explicit = write_repeat_gp(source, version)
            a = gpimport._native_gp_song(gpimport._read_native_gp(implicit), 'Same')
            b = gpimport._native_gp_song(gpimport._read_native_gp(explicit), 'Same')
            self.assertEqual(a, b)
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                path, output = folder / f'source.gp{version}', folder / 'song.yaml'
                path.write_bytes(implicit)
                song, _ = gpimport.import_gp(path, output, folder / 'samples', native=True)
                actual = yaml.safe_load(output.read_text(encoding='utf-8'))
                self.assertEqual(actual, song)
                authored = actual['score']['patterns']['m1']['beats'][0]['notes'][0]
                self.assertEqual(authored['velocity'], 95)
                self.assertTrue(authored['dead'] and authored['ghost'])
                self.assertEqual(authored.get('palm_mute', False), version >= 4)
                data, _ = tgimport.native_to_tg(actual, tgimport._raw(actual),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
                saved = folder / 'roundtrip.tg'
                saved.write_bytes(data)
                restored, _ = tgimport.read_tg(saved.read_bytes())
                self.assertEqual(self.written_notes(actual), self.written_notes(restored))

    @staticmethod
    def gp_ring(kind='other', gates=()):
        song = let_ring_tab(kind, gates=gates)
        track = song.tracks[0]
        track.isPercussionTrack = True
        track.channel.channel = track.channel.effectChannel = 9
        track.channel.instrument = 0
        track.strings = [M.GuitarString(1, 0), M.GuitarString(2, 0)]
        for beat in track.measures[0].voices[0].beats:
            for note in beat.notes:
                note.value = {(1, 5): 36, (1, 7): 38, (2, 3): 42}[note.string, note.value]
        return song

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_percussion_let_ring_ties_gates_and_tg_roundtrip(self):
        from vulturetracker import tgimport, tablature
        for version in (3, 4, 5):
            for case, end, velocity in (('other', 1920, 95), ('overlap', 1920, 95),
                                        ('tie', 2880, 95), ('tie-clears', 1920, 95),
                                        ('tie-enables', 2880, 95), ('dead', 60, 95),
                                        ('ghost', 1920, 79)):
                with self.subTest(version=version, case=case):
                    source = self.gp_ring('tie' if case.startswith('tie') or case == 'dead' else
                                          'overlap' if case == 'overlap' else 'other')
                    beats = source.tracks[0].measures[0].voices[0].beats
                    if case == 'tie-clears':
                        beats[1].notes[0].effect.letRing = False
                    elif case == 'tie-enables':
                        beats[0].notes[0].effect.letRing = False
                    elif case == 'dead':
                        beats[0].notes[0].type = M.NoteType.dead
                    elif case == 'ghost':
                        beats[0].notes[0].effect.ghostNote = True
                    warnings = []
                    song = gpimport._native_gp_song(gpimport._read_native_gp(write_repeat_gp(source, version)),
                                                    'ring', warnings=warnings)
                    self.assertFalse(warnings)
                    head = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                    self.assertEqual((head['pitch'], head['string'], head['velocity']), (36, 1, 95))
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    played = [e for e in events if e['note'] == head['id']]
                    self.assertEqual([(e['type'], Fraction(*e['at']) * 960) for e in played],
                                     [('note_on', 0), ('note_off', end)])
                    self.assertEqual(played[0]['velocity'], velocity)
                    data, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                     channels={'t1': {'program': 0, 'bank': 128}})
                    restored, _ = tgimport.read_tg(data)
                    self.assertEqual(self.written_notes(restored), self.written_notes(song))
                    # GP and TG use different generated IDs; retain every
                    # authored note field, including ring/dead/ghost flags.
                    notes = lambda s: [[{k: v for k, v in n.items() if k != 'id'} for n in b['notes']]
                                       for b in s['score']['patterns']['m1']['beats']]
                    self.assertEqual(notes(restored), notes(song))
                    performed = lambda es: [{k: v for k, v in e.items() if k not in ('id', 'beat', 'note')}
                                             for e in es]
                    self.assertEqual(performed(tablature.playback_plan(restored, tgimport._raw(restored))['events']),
                                     performed(events))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_percussion_let_ring_gate_priority_and_writer_loss(self):
        from vulturetracker import tgimport, tablature
        for version in (3, 4, 5):
            for gate, field, end in (('palmMute', 'palm_mute', 120), ('staccato', 'staccato', 480)):
                with self.subTest(version=version, gate=gate):
                    warnings = []
                    source = write_repeat_gp(self.gp_ring(gates=(gate,)), version)
                    song = gpimport._native_gp_song(gpimport._read_native_gp(source), 'ring', warnings=warnings)
                    head = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                    if version == 3:  # GP3 writer drops the unsupported gate before import.
                        self.assertTrue(head['let_ring'])
                        self.assertNotIn(field, head)
                        self.assertFalse(warnings)
                        end = 1920
                    else:
                        self.assertTrue(head[field])
                        self.assertNotIn('let_ring', head)
                        self.assertEqual(len(warnings), 1)
                        self.assertIn("'let_ring': True", warnings[0])
                        self.assertIn(warnings[0], song['module']['message'])
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    self.assertEqual(next(Fraction(*e['at']) * 960 for e in events
                                          if e['type'] == 'note_off' and e['note'] == head['id']), end)
        for gates in (('palmMute', 'staccato'), ('ghostNote', 'accentuatedNote')):
            source = write_repeat_gp(self.gp_ring(gates=gates), 5)
            with self.subTest(gates=gates), self.assertRaisesRegex(ValueError, 'percussion technique conflict'):
                gpimport._native_gp_song(gpimport._read_native_gp(source), 'conflict')

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_percussion_gapped_let_ring_ties_refuse_before_publication(self):
        for version in (3, 4, 5):
            song = self.gp_ring('tie')
            voice = song.tracks[0].measures[0].voices[0]
            for beat in voice.beats[1:]:
                beat.start += 960
            voice.beats.insert(1, M.Beat(voice, start=1920, duration=M.Duration(value=4), status=M.BeatStatus.rest))
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder / f'gap.gp{version}'
                data = write_repeat_gp(song, version)
                source.write_bytes(data)
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected publication')):
                    with self.assertRaisesRegex(ValueError, 'adjacent same-pitch predecessor'):
                        gpimport.import_gp(source, folder / 'song.yaml', folder / 'samples', native=True)
                self.assertEqual(list(folder.iterdir()), [source])
                self.assertEqual(source.read_bytes(), data)

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_saved_gp_percussion_let_ring_retains_kit_and_written_flags(self):
        import yaml
        from vulturetracker import tgimport
        for version in (3, 4, 5):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source, output = folder / f'ring.gp{version}', folder / 'song.yaml'
                source.write_bytes(write_repeat_gp(self.gp_ring('tie'), version))
                song, _ = gpimport.import_gp(source, output, folder / 'samples', native=True)
                written = yaml.safe_load(output.read_text(encoding='utf-8'))
                self.assertEqual(written, song)
                self.assertEqual(written['instruments'][1]['name'], 'drums (placeholder)')
                self.assertTrue(written['score']['patterns']['m1']['beats'][0]['notes'][0]['let_ring'])
                data, _ = tgimport.native_to_tg(written, tgimport._raw(written),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(self.written_notes(restored), self.written_notes(written))
                self.assertTrue(restored['score']['patterns']['m1']['beats'][0]['notes'][0]['let_ring'])

    @staticmethod
    def ring_xml(kind='other', head_effects='', reverse=False):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(_interchange.TestTgInterchange.ring_xml(kind, head_effects, reverse))
        root.find('.//TGChannel/bank').text = '128'
        root.find('.//TGChannel/program').text = '0'
        for string in root.findall('.//TGString'):
            string.text = '0'
        for note in root.findall('.//note'):
            key = {(1, 5): 36, (1, 7): 38, (2, 3): 42}[int(note.get('string')), int(note.get('value'))]
            note.set('value', str(key))
        return ET.tostring(root, encoding='unicode')

    def test_tg_percussion_let_ring_roundtrip_preserves_order_ties_and_gates(self):
        from vulturetracker import tgimport, tablature
        for kind, reverse, effects in (('other', False, ''), ('tie', False, ''),
                                        ('overlap', False, ''), ('chord', False, ''),
                                        ('chord', True, ''), ('tie', False, '<deadNote/>')):
            with self.subTest(kind=kind, reverse=reverse, effects=effects):
                song, _ = tgimport.read_tg(_interchange.TestTgInterchange.archive(self.ring_xml(kind, effects, reverse)))
                original = song['score']
                events = tablature.playback_plan(song, tgimport._raw(song))['events']
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(restored['score'], original)
                self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], events)
                self.assertTrue(restored['score']['patterns']['m1']['beats'][0]['notes'][0]['let_ring'])

    def test_tg_percussion_let_ring_conflicts_retain_existing_source_notice(self):
        from vulturetracker import tgimport
        for tags in ('<palmMute/>', '<staccato/>', '<palmMute/><staccato/>'):
            with self.subTest(tags=tags):
                song, warnings = tgimport.read_tg(_interchange.TestTgInterchange.archive(self.ring_xml(head_effects=tags)))
                head = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                self.assertTrue(head['let_ring'])
                self.assertNotIn('palm_mute', head)
                self.assertNotIn('staccato', head)
                notice = next(w for w in warnings if 'normalized let-ring conflicts' in w)
                self.assertIn(notice, song['module']['message'])
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                 channels={'t1': {'program': 0, 'bank': 128}})
                restored, _ = tgimport.read_tg(data)
                self.assertIn(notice, restored['module']['message'])
                # Existing source normalization does not permit contradictory
                # native authoring/export flags.
                head['palm_mute'] = True
                with self.assertRaisesRegex(ValueError, 'let_ring conflicts'):
                    tgimport.native_to_tg(song, tgimport._raw(song),
                                           channels={'t1': {'program': 0, 'bank': 128}})

    def test_tg_percussion_gapped_let_ring_ties_refuse_before_publication(self):
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        for marked in (False, True):
            root = ET.fromstring(self.ring_xml('tie'))
            beats = root.findall('.//TGBeat')
            # A gap no longer breaks the tie: TuxGuitar closes it on opening (updatePreciseStart). A predecessor on
            # another drum key leaves the tied note without an adjacent same-pitch predecessor instead.
            beats[0].find('voice/note').set('value', '38')
            if not marked:
                note = beats[1].find('voice/note')
                note.remove(note.find('letRing'))
            with self.subTest(marked=marked), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder / 'gap.tg'
                data = _interchange.TestTgInterchange.archive(ET.tostring(root, encoding='unicode'))
                source.write_bytes(data)
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected publication')):
                    with self.assertRaisesRegex(ValueError, 'adjacent same-pitch predecessor'):
                        tgimport.import_tg(source, folder / 'song.yaml', folder / 'samples')
                self.assertEqual(list(folder.iterdir()), [source])
                self.assertEqual(source.read_bytes(), data)

    def test_saved_tg_percussion_let_ring_retains_kit_and_written_flags(self):
        import yaml
        from vulturetracker import tgimport
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / 'ring.tg', folder / 'song.yaml'
            source.write_bytes(_interchange.TestTgInterchange.archive(self.ring_xml('overlap')))
            song, _ = tgimport.import_tg(source, output, folder / 'samples')
            written = yaml.safe_load(output.read_text(encoding='utf-8'))
            self.assertEqual(written, song)
            self.assertEqual(written['instruments'][1]['name'], 'drums (placeholder)')
            data, _ = tgimport.native_to_tg(written, tgimport._raw(written),
                                             channels={'t1': {'program': 0, 'bank': 128}})
            path = folder / 'saved.tg'
            path.write_bytes(data)
            restored, _ = tgimport.read_tg(path.read_bytes())
            self.assertEqual(restored['score'], written['score'])


@unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
class TestPercussionOrnamentInterchange(unittest.TestCase):
    @staticmethod
    def fixture(**settings):
        from tests.test_tablature import percussion_ornaments_song
        song=percussion_ornaments_song(**settings)
        track=song['score']['tracks']['drums']
        # GP infers implicit treble; percussion engraving follows bank128.
        # Keep the explicit-clef refusal for scores that actually author one.
        track.pop('clef')
        track['midi']['source_pan']=dict(value=63,mixer_pan=32)
        return song

    @staticmethod
    def performance(song):
        from vulturetracker import tgimport,tablature
        raw=tgimport._raw(song);repeated=tablature.repeat_projection(song,raw)
        plan=repeated.plan if repeated else tablature.playback_plan(song,raw)
        return [(e['type'],e['at'],e.get('pitch'),e.get('velocity'),e.get('role')) for e in plan['events'] if e['type'] in ('note_on','note_off')]

    def test_tg_gp_rolls_flams_repeats_and_format_guards(self):
        import copy
        from vulturetracker import tgimport,gpexport
        for roll,grace,on,dead in ((8,None,False,False),(16,16,True,False),(32,32,False,False),
                                    (None,64,False,False),(None,16,True,True)):
            song=self.fixture(roll=roll,grace=grace,on_beat=on,dead=dead,repeat=True)
            before=copy.deepcopy(song);channels={'drums':dict(program=0,bank=128)}
            raw=tgimport._raw(song)
            for version in ('2.0','1.5'):
                with self.subTest(tg=version,roll=roll,grace=grace,on=on,dead=dead):
                    data,_=tgimport.native_to_tg(song,raw,channels=channels,version=version)
                    restored,_=tgimport.read_tg(data)
                    self.assertEqual(self.performance(restored),self.performance(song))
            for version in (3,4,5):
                with self.subTest(gp=version,roll=roll,grace=grace,on=on,dead=dead):
                    if version<5 and grace and (on or dead) or version==3 and roll:
                        with self.assertRaises(ValueError):gpexport.native_to_gp(song,raw,channels=channels,version=version)
                    else:
                        data,_=gpexport.native_to_gp(song,raw,channels=channels,version=version)
                        restored=gpimport._native_gp_song(gpimport._read_native_gp(data),song['module']['title'])
                        self.assertEqual(self.performance(restored),self.performance(song))
            self.assertEqual(song,before)

    def test_midi_keeps_drum_grace_key_with_transposed_roll_and_stripped_lead_in(self):
        import io,mido
        from tests.test_gui import RATE,sine
        from vulturetracker import export
        from vulturetracker.wavload import write_wav
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)
            for name in ('a','b'):write_wav(folder/(name+'.wav'),RATE,[sine(440)])
            snap=export.snapshot(self.fixture(),folder,tail=0)
            data,_=export.native_to_midi(snap,dict(transpose=12,strip=True))
            mid=mido.MidiFile(file=io.BytesIO(data));attacks=[];controls=[]
            for track in mid.tracks:
                at=0
                for msg in track:
                    at+=msg.time
                    if msg.type=='note_on':attacks.append((Fraction(at,mid.ticks_per_beat),msg.note,msg.velocity))
                    if msg.type in ('control_change','program_change'):controls.append(msg)
            self.assertEqual(attacks,[(Fraction(1)+Fraction(i,4),50,95) for i in range(4)]+
                [(Fraction(3),42,47),(Fraction(13,4),50,95)])
            self.assertEqual(controls,[])


if __name__ == '__main__':
    unittest.main()
