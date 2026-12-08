"""Guitar Pro and TuxGuitar interchange tests (repeats, chord, fade, stroke, voice, and lyrics)."""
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
from tests.test_gpimport import harmonic_tab, repeat_gp_tab, write_repeat_gp


class TestTgInterchange(unittest.TestCase):
    @staticmethod
    def xml():
        # Independent literal current-format fixture, matching upstream XML.
        return '''<?xml version="1.0" encoding="UTF-8"?>
<TuxGuitarFile><TGVersion major="2" minor="1" revision="0"/><TGSong>
<name>TG fixture</name><artist/><album/><author/><date/><copyright/><writer/><transcriber/><comments/>
<TGChannel><id>1</id><bank>0</bank><program>25</program><volume>127</volume><balance>64</balance>
<chorus>0</chorus><reverb>0</reverb><phaser>0</phaser><tremolo>0</tremolo><name>Guitar</name></TGChannel>
<TGMeasureHeader><timeSignature numerator="4" denominator="4"/><tempo>137</tempo>
<marker R="23" G="45" B="67">Verse &amp; café</marker></TGMeasureHeader><TGMeasureHeader/>
<TGTrack maxFret="29"><name>Guitar</name><channelId>1</channelId><offset>2</offset>
<color R="1" G="2" B="3"/><TGString>64</TGString><TGString>59</TGString><TGLyric from="1"/>
<TGMeasure><clef>bass</clef><keySignature>8</keySignature>
<TGBeat><preciseStart>2882880</preciseStart><text>Literal &lt;tag&gt; &amp; café</text>
<voice direction="up"><duration value="2"/><note string="1" value="0" velocity="79"><ghostNote/></note>
<note string="2" value="0"/></voice><voice empty="true"><duration value="4"/></voice></TGBeat>
<TGBeat><preciseStart>8648640</preciseStart><voice><duration value="2"/>
<note string="1" value="2" velocity="95"><hammer/></note></voice><voice empty="true"><duration value="4"/></voice></TGBeat>
</TGMeasure><TGMeasure>
<TGBeat><preciseStart>14414400</preciseStart><voice><duration value="4"/>
<note string="1" value="2" velocity="95" tiedNote="true"/></voice><voice direction="down"><duration value="2"/>
<note string="2" value="0" velocity="47"/></voice></TGBeat>
<TGBeat><preciseStart>17297280</preciseStart><voice><duration value="4" dotted="dotted"/>
<note string="1" value="3" velocity="95"><accentuatedNote/><bend><point position="0" value="0"/>
<point position="6" value="4"/><point position="12" value="0"/></bend></note></voice>
<voice empty="true"><duration value="4"/></voice></TGBeat>
<TGBeat><preciseStart>21621600</preciseStart><voice><duration value="4" dotted="dotted"/>
<note string="1" value="4" velocity="111"><vibrato/><tremoloBar><point position="0" value="0"/>
<point position="6" value="-4"/><point position="12" value="0"/></tremoloBar></note></voice>
<voice empty="true"><duration value="4"/></voice></TGBeat></TGMeasure></TGTrack></TGSong></TuxGuitarFile>'''

    @staticmethod
    def archive(xml, version=b'TuxGuitar_file_format 2.0'):
        import io
        import zipfile
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('version.txt', version)
            z.writestr('content.xml', xml.encode('utf-8'))
        return out.getvalue()

    def test_ascii_tab_matches_tuxguitar_writer_byte_for_byte(self):
        from vulturetracker.asciitab import tg_to_ascii
        # TuxGuitar 2.1.0's own ASCIITabOutputStream on this fixture (scratch/native-ascii-oracle, CRLF -> LF):
        # the inherited 4/4 header, beat widths from tick lengths, h only before a following note, 3b5 from 0-4-0.
        expected = ('Title: TG fixture\nArtist: \nAlbum: \nAuthor: \n\n\nTrack 1: Guitar\n\n'
                    '                             \nE|-0----2----|-2---3b5--4----|\nB|-0---------|-0-------------|\n\n\n\n')
        self.assertEqual(tg_to_ascii(self.archive(self.xml())), expected)

    @staticmethod
    def semantics(song):
        from vulturetracker import tgimport, tablature
        view = tablature.authoring_view(song, tgimport._raw(song))
        positions = []
        for p in view['positions']:
            if p['kind'] != 'note':
                continue
            fields = ('at', 'end', 'voice', 'pitch', 'string', 'fret', 'velocity', 'ghost', 'accent',
                      'heavy_accent', 'hammer', 'vibrato', 'bend', 'tremolo_bar', 'harmonic',
                      'trill', 'tremolo_picking', 'let_ring', 'fade_in', 'tapping', 'slapping', 'popping', 'tied_in', 'tied_out')
            positions.append({k: p[k] for k in fields if k in p})
        beats = [{k: b[k] for k in ('track', 'voice', 'at', 'written', 'text', 'stem', 'stroke', 'pick_stroke', 'chord') if k in b}
                 for spec in song['score']['patterns'].values() for b in spec['beats']]
        return (song['module']['tempo'], song['score']['tracks'], song['score']['measures'], beats, positions)

    def test_literal_xml_semantic_roundtrip_and_inherited_velocity(self):
        from vulturetracker import tgimport, tablature
        song, warnings = tgimport.read_tg(self.archive(self.xml()))
        self.assertIn('placeholders', warnings[0])
        track = song['score']['tracks']['t1']
        self.assertEqual((track['key'], track['clef'], track['midi']),
                         ({'fifths': -1, 'mode': 'major'}, 'bass', {'program': 25, 'bank': 0}))
        first = song['score']['patterns']['m1']['beats'][0]
        self.assertEqual([n['velocity'] for n in first['notes']], [79, 79])
        self.assertEqual(first['text'], 'Literal <tag> & café')
        self.assertEqual(song['score']['measures'][0]['marker'], {'title': 'Verse & café', 'color': '#172d43'})
        before = self.semantics(song)
        data, report = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': track['midi']})
        restored, _ = tgimport.read_tg(data)
        self.assertEqual(self.semantics(restored), before)
        self.assertEqual((report['tracks'], report['measures'], report['notes']), (1, 2, 7))
        events = tablature.playback_plan(song, tgimport._raw(song))['events']
        self.assertEqual([e['velocity'] for e in events if e['type'] == 'note_on'], [63, 79, 95, 47, 111, 111])
        # Omitted velocity resets to 95 for each voice, then inherits within its chord.
        default, _ = tgimport.read_tg(self.archive(self.xml().replace('velocity="79"', '')))
        self.assertEqual([n['velocity'] for n in default['score']['patterns']['m1']['beats'][0]['notes']], [95, 95])

    def test_exact_thirteen_tuplets_and_two_voice_rest_distinction(self):
        from vulturetracker import tgimport
        import xml.etree.ElementTree as ET
        root = ET.fromstring(self.xml())
        track = root.find('.//TGTrack')
        for old in list(track.findall('TGMeasure')):
            track.remove(old)
        headers = root.find('TGSong').findall('TGMeasureHeader')
        root.find('TGSong').remove(headers[1])
        m = ET.SubElement(track, 'TGMeasure')
        for i in range(13):
            b = ET.SubElement(m, 'TGBeat')
            ET.SubElement(b, 'preciseStart').text = str(tgimport.QUARTER + i * 887040)
            v = ET.SubElement(b, 'voice', {'empty': 'false'} if i == 2 else {})
            d = ET.SubElement(v, 'duration', {'value': '8'})
            ET.SubElement(d, 'divisionType', {'enters': '13', 'times': '8'})
            if i != 2:
                ET.SubElement(v, 'note', {'string': '1', 'value': '0', 'velocity': '79'})
            other = ET.SubElement(b, 'voice', {'empty': 'true'})
            ET.SubElement(other, 'duration', {'value': '4'})
        song, _ = tgimport.read_tg(self.archive(ET.tostring(root, encoding='unicode')))
        beats = song['score']['patterns']['m1']['beats']
        self.assertEqual(len(beats), 13)
        self.assertEqual([Fraction(*b['at']) for b in beats], [Fraction(i * 4, 13) for i in range(13)])
        self.assertEqual(beats[2]['notes'], [])
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        self.assertEqual(self.semantics(tgimport.read_tg(data)[0]), self.semantics(song))

    def test_unsupported_source_and_hostile_archive_refuse_without_outputs(self):
        from vulturetracker import tgimport
        mutations = [
            ('<artist/>', '', 'expected one artist'),
            ('<TGMeasureHeader/>', '<TGMeasureHeader><tempo>31</tempo></TGMeasureHeader>', '32..255'),
            ('<TGMeasureHeader/>', '<TGMeasureHeader><repeatClose>101</repeatClose></TGMeasureHeader>', '0..100'),
            ('<chorus>0</chorus>', '<chorus>100</chorus>', 'non-neutral'),
            ('<bank>0</bank>', '<bank>128</bank>', 'percussion'),
            ('<ghostNote/>', '<ghostNote/><accentuatedNote/>', 'normalized'),
            ('<ghostNote/>', '<fadeIn value="1"/>', 'unsupported'),
            ('<ghostNote/>', '<harmonic type="natural" data="0"/>', 'unsupported'),
            ('<keySignature>8</keySignature>', '<keySignature>15</keySignature>', '0..14'),
            ('<duration value="2"/>', '<duration value="8"><divisionType enters="17" times="8"/></duration>', 'exactly representable')]
        for old, new, error in mutations:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                src = folder / 'input.tg'
                src.write_bytes(self.archive(self.xml().replace(old, new, 1)))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaisesRegex(ValueError, error):
                        tgimport.import_tg(src, folder / 'song.yaml', folder / 'samples')
                self.assertEqual(list(folder.iterdir()), [src])
        # TuxGuitar opens a measure's first beat at the measure start (updatePreciseStart): an off-origin first
        # beat imports where TuxGuitar plays it, with a notice, rather than refusing.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / 'input.tg'
            src.write_bytes(self.archive(self.xml().replace('<preciseStart>2882880</preciseStart>',
                                                            '<preciseStart>2882881</preciseStart>', 1)))
            _, warnings = tgimport.import_tg(src, folder / 'song.yaml', folder / 'samples')
            self.assertTrue(any('moved from quarter' in w for w in warnings), warnings)
        with self.assertRaisesRegex(ValueError, 'only TuxGuitar'):
            tgimport.read_tg(self.archive(self.xml(), b'TuxGuitar_file_format 2.1'))
        with self.assertRaisesRegex(ValueError, 'DTD/entity'):
            tgimport.read_tg(self.archive(self.xml().replace('<TuxGuitarFile>', '<!DOCTYPE x><TuxGuitarFile>', 1)))
        with self.assertRaises(ValueError):
            tgimport.read_tg(b'not a zip')
        # ET can sniff UTF-16 from NULs even after a permissive UTF-8 decode.
        # The format is UTF-8: refuse before XML entity/DTD interpretation.
        import io
        import zipfile
        xml = '<!DOCTYPE TuxGuitarFile [<!ENTITY tiny "ok">]><TuxGuitarFile>&tiny;</TuxGuitarFile>'
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            z.writestr('version.txt', tgimport.VERSION)
            z.writestr('content.xml', xml.encode('utf-16-le'))
        with self.assertRaisesRegex(ValueError, 'UTF-8|NUL'):
            tgimport.read_tg(out.getvalue())

    def test_export_refuses_unrepresentable_native_state_and_does_not_mutate(self):
        import copy
        from vulturetracker import tgimport
        song, _ = tgimport.read_tg(self.archive(self.xml()))
        before = copy.deepcopy(song)
        for field, value, error in (('velocity', None, 'explicit nonzero'), ('volume', 23, 'IT volume'),
                                    ('spelling', {'step': 'E', 'alter': 2}, 'neither the key spelling'),
                                    ('instrument', 1, 'instrument command')):
            candidate = copy.deepcopy(song)
            note = candidate['score']['patterns']['m1']['beats'][0]['notes'][0]
            if value is None:
                note.pop(field)
                note.pop('ghost')
            else:
                note[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, error):
                tgimport.native_to_tg(candidate, tgimport._raw(candidate), channels={'t1': {'program': 25, 'bank': 0}})
        raw = tgimport._raw(song)
        raw[1].rows[-1][1].effect = 24
        raw[1].rows[-1][1].param = 64
        with self.assertRaisesRegex(ValueError, 'residual tracker'):
            tgimport.native_to_tg(song, raw, channels={'t1': {'program': 25, 'bank': 0}})
        with self.assertRaisesRegex(ValueError, 'every track'):
            tgimport.native_to_tg(song, tgimport._raw(song), channels={})
        candidate = copy.deepcopy(song)
        voice_one = next(b for b in candidate['score']['patterns']['m2']['beats'] if b['voice'] == 1)
        voice_one['text'] = 'Only the second voice'
        with self.assertRaisesRegex(ValueError, 'per-voice annotation ownership'):
            tgimport.native_to_tg(candidate, tgimport._raw(candidate), channels={'t1': {'program': 25, 'bank': 0}})
        candidate = copy.deepcopy(song)
        candidate['score']['tracks']['t1']['key']['mode'] = 'minor'
        with self.assertRaisesRegex(ValueError, 'minor-mode'):
            tgimport.native_to_tg(candidate, tgimport._raw(candidate), channels={'t1': {'program': 25, 'bank': 0}})
        self.assertEqual(song, before)

    def test_harmonic_type_data_roundtrip_preserves_authored_and_performed_layers(self):
        from vulturetracker import tgimport, tablature
        import io
        import zipfile
        import xml.etree.ElementTree as ET
        for tag, kind in (('N.H', 'natural'), ('A.H', 'artificial'), ('T.H', 'tapped'),
                          ('P.H', 'pinch'), ('S.H', 'semi')):
            for value in range(6):
                with self.subTest(kind=kind, data=value):
                    xml = self.xml().replace('<ghostNote/>', f'<ghostNote/><harmonic type="{tag}" data="{value}"/>')
                    song, _ = tgimport.read_tg(self.archive(xml))
                    note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                    self.assertEqual(note['harmonic'], {'type': kind, 'data': value})
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    first = next(e for e in events if e['type'] == 'note_on')
                    # Source velocity 79 becomes 63 before harmonic layer attenuation.
                    self.assertEqual(first['layers'][-1]['velocity'], 63)
                    if kind == 'semi':
                        self.assertEqual(first['layers'][0], {'pitch': 66, 'velocity': 15})
                    data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                    restored, _ = tgimport.read_tg(data)
                    self.assertEqual(self.semantics(restored), self.semantics(song))
                    self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], events)
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        harmonic = ET.fromstring(z.read('content.xml')).find('.//harmonic')
                    self.assertEqual(harmonic.attrib, {'type': tag, 'data': str(value)})
        # Native omitted data has a defined zero default; TG always writes it.
        note.pop('harmonic')
        note['harmonic'] = {'type': 'artificial'}
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        restored, _ = tgimport.read_tg(data)
        self.assertEqual(restored['score']['patterns']['m1']['beats'][0]['notes'][0]['harmonic'],
                         {'type': 'artificial', 'data': 0})

    def test_harmonic_malformed_source_refuses_before_publication(self):
        from vulturetracker import tgimport
        for harmonic in ('<harmonic type="N.H"/>', '<harmonic type="N.H" data="-1"/>',
                         '<harmonic type="N.H" data="6"/>', '<harmonic type="N.H" data="0.0"/>',
                         '<harmonic type="N.H" data="true"/>', '<harmonic type="natural" data="0"/>',
                         '<harmonic type="N.H" data="0">lost text</harmonic>',
                         '<harmonic type="N.H" data="0" other="1"/>',
                         '<harmonic type="N.H" data="0"><unknown/></harmonic>',
                         '<harmonic type="N.H" data="0"/><harmonic type="N.H" data="0"/>'):
            with self.subTest(harmonic=harmonic), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(self.archive(self.xml().replace('<ghostNote/>', harmonic)))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    def test_repetition_roundtrip_keeps_written_notes_and_harmonic_metadata(self):
        import io
        import zipfile
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport, tablature
        for tag, field, rates in (('trill', 'trill', (4, 8, 16, 32, 64)),
                                  ('tremoloPicking', 'tremolo_picking', (8, 16, 32))):
            for value in rates:
                with self.subTest(effect=field, value=value):
                    effect = f'<{tag} duration="{value}"' + (' fret="7"' if tag == 'trill' else '') + '/>'
                    xml = self.xml().replace('<ghostNote/>', '<ghostNote/><harmonic type="S.H" data="0"/>' + effect)
                    song, warnings = tgimport.read_tg(self.archive(xml))
                    note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                    self.assertEqual(note[field], dict(value=value, **({'fret': 7} if tag == 'trill' else {})))
                    self.assertEqual(note['harmonic'], dict(type='semi', data=0))
                    self.assertEqual(len(warnings), 1)
                    events = tablature.playback_plan(song, tgimport._raw(song))['events']
                    pulses = [e for e in events if e['type'] == 'note_on' and e.get('source_id') == 'o1/t1_b1_v1_n1']
                    self.assertEqual(len(pulses), value // 2)
                    self.assertTrue(all(e['velocity'] == 63 and 'layers' not in e for e in pulses))
                    data, report = tgimport.native_to_tg(song, tgimport._raw(song),
                                                        channels={'t1': {'program': 25, 'bank': 0}})
                    restored, _ = tgimport.read_tg(data)
                    self.assertEqual(self.semantics(restored), self.semantics(song))
                    self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], events)
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        content = z.read('content.xml')
                        root = ET.fromstring(content)
                    self.assertEqual(len(root.findall('.//note')), report['notes'])
                    self.assertNotIn(b'pulse', content)
                    self.assertEqual(root.find('.//' + tag).get('duration'), str(value))

    def test_repetition_tg_reader_normalizes_in_source_order_with_notice(self):
        from vulturetracker import tgimport
        effects = ('<vibrato/><deadNote/><slide/><hammer/>'
                   '<bend><point position="0" value="0"/></bend>'
                   '<tremoloBar><point position="0" value="0"/></tremoloBar>'
                   '<trill fret="7" duration="32"/><tremoloPicking duration="16"/>')
        # Child order is irrelevant: the TG reader's fixed setter order wins.
        for value in (effects, '<tremoloPicking duration="16"/>' + effects.replace('<tremoloPicking duration="16"/>', '')):
            song, warnings = tgimport.read_tg(self.archive(self.xml().replace('<ghostNote/>', value)))
            note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
            self.assertEqual(note['tremolo_picking'], {'value': 16})
            for field in ('trill', 'vibrato', 'dead', 'slide', 'hammer', 'bend', 'tremolo_bar'):
                self.assertNotIn(field, note)
            notice = next(w for w in warnings if 'normalized repetition conflicts' in w)
            self.assertIn("'trill': {'value': 32, 'fret': 7}", notice)
            self.assertIn(notice, song['module']['message'])

    def test_repetition_malformed_tg_refuses_before_publication(self):
        from vulturetracker import tgimport
        for effect in ('<trill duration="16"/>', '<trill fret="-1" duration="16"/>',
                       '<trill fret="30" duration="16"/>', '<trill fret="7" duration="2"/>',
                       '<trill fret="7" duration="16.0"/>', '<trill fret="7" duration="16" dots="1"/>',
                       '<trill fret="7" duration="16"><divisionType enters="3" times="2"/></trill>',
                       '<trill fret="7" duration="16">text</trill>', '<tremoloPicking duration="64"/>',
                       '<tremoloPicking duration="16" fret="7"/>',
                       '<tremoloPicking duration="16"/><tremoloPicking duration="16"/>'):
            with self.subTest(effect=effect), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(self.archive(self.xml().replace('<ghostNote/>', effect)))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    @staticmethod
    def ring_xml(kind='other', head_effects='', reverse=False):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(TestTgInterchange.xml())
        song = root.find('TGSong')
        song.remove(song.findall('TGMeasureHeader')[1])
        song.find('TGMeasureHeader/tempo').text = '120'
        track = song.find('TGTrack')
        track.find('offset').text = '0'
        for measure in track.findall('TGMeasure'):
            track.remove(measure)
        measure = ET.SubElement(track, 'TGMeasure')
        first = '<note string="1" value="5" velocity="95"><letRing/>' + head_effects + '</note>'
        other = '<note string="2" value="3" velocity="95"><letRing/></note>'
        chord = ['<note string="1" value="5" velocity="95"><letRing/></note>',
                 '<note string="2" value="3" velocity="95"/>']
        specs = [first, other]
        if kind == 'tie':
            specs = [first, '<note string="1" value="5" velocity="31" tiedNote="true"><letRing/></note>', other]
        elif kind == 'overlap':
            specs = [first, '<note string="1" value="7" velocity="95"/>']
        elif kind == 'chord':
            specs = [first, ''.join(reversed(chord) if reverse else chord)]
        for i, notes in enumerate(specs):
            beat = ET.SubElement(measure, 'TGBeat')
            ET.SubElement(beat, 'preciseStart').text = str(2882880 * (i + 1))
            voice = ET.SubElement(beat, 'voice')
            ET.SubElement(voice, 'duration', value='4')
            for note in ET.fromstring('<notes>' + notes + '</notes>'):
                voice.append(note)
            empty = ET.SubElement(beat, 'voice', empty='true')
            ET.SubElement(empty, 'duration', value='4')
        return ET.tostring(root, encoding='unicode')

    def test_let_ring_tg_roundtrip_preserves_notes_ties_and_chord_order(self):
        import io
        import zipfile
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport, tablature
        for kind, end in (('other', 2), ('tie', 3), ('chord', 1)):
            with self.subTest(kind=kind):
                song, _ = tgimport.read_tg(self.archive(self.ring_xml(kind)))
                original = self.semantics(song)
                events = tablature.playback_plan(song, tgimport._raw(song))['events']
                head = next(e for e in events if e['type'] == 'note_off' and e['note'] == 't1_b1_v1_n1')
                self.assertEqual(head['at'], [end, 1])
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(self.semantics(restored), original)
                self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], events)
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    root = ET.fromstring(z.read('content.xml'))
                self.assertGreaterEqual(len(root.findall('.//letRing')), 2)
                if kind == 'chord':
                    self.assertEqual([n.get('string') for n in root.findall('.//TGBeat')[1].findall('./voice/note')], ['1', '2'])
        # The technique itself does not require authored velocity.
        song, _ = tgimport.read_tg(self.archive(self.ring_xml()))
        song['score']['patterns']['m1']['beats'][0]['notes'][0].pop('velocity')
        tablature.playback_plan(song, tgimport._raw(song))

    def test_let_ring_tg_gate_conflicts_normalize_with_source_notice(self):
        from vulturetracker import tgimport, tablature
        for tags in ('<palmMute/>', '<staccato/>', '<staccato/><palmMute/>'):
            with self.subTest(tags=tags):
                song, warnings = tgimport.read_tg(self.archive(self.ring_xml(head_effects=tags)))
                note = song['score']['patterns']['m1']['beats'][0]['notes'][0]
                self.assertTrue(note['let_ring'])
                self.assertNotIn('palm_mute', note)
                self.assertNotIn('staccato', note)
                notice = next(w for w in warnings if 'normalized let-ring conflicts' in w)
                self.assertIn(notice, song['module']['message'])
                events = tablature.playback_plan(song, tgimport._raw(song))['events']
                self.assertEqual(next(e['at'] for e in events if e['type'] == 'note_off' and e['note'] == note['id']), [2, 1])
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored, _ = tgimport.read_tg(data)
                self.assertIn(notice, restored['module']['message'])

    def test_let_ring_tg_ordinary_overlap_retains_held_identity(self):
        from vulturetracker import tgimport, tablature
        for xml in (self.ring_xml('overlap'), self.ring_xml('chord', reverse=True)):
            song, _ = tgimport.read_tg(self.archive(xml))
            plan = tablature.playback_plan(song, tgimport._raw(song))
            self.assertTrue(any(e.get('hold') for e in plan['events']))
            data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
            restored, _ = tgimport.read_tg(data)
            self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], plan['events'])

    def test_swing_tg_headers_roundtrip_written_and_performed_notes(self):
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport, tablature
        for mode, value, second, end in (('none', 8, Fraction(1, 2), Fraction(1)),
                                        ('eighth', 8, Fraction(2, 3), Fraction(1)),
                                        ('sixteenth', 16, Fraction(1, 3), Fraction(1, 2))):
            with self.subTest(mode=mode):
                root = ET.fromstring(self.ring_xml())
                ET.SubElement(root.find('.//TGMeasureHeader'), 'tripletFeel').text = mode
                for i, beat in enumerate(root.findall('.//TGBeat')):
                    beat.find('preciseStart').text = str(tgimport.QUARTER * (1 + Fraction(i * 4, value)))
                    beat.find('voice/duration').set('value', str(value))
                    for note in beat.findall('voice/note'):
                        note.remove(note.find('letRing'))
                song, _ = tgimport.read_tg(self.archive(ET.tostring(root, encoding='unicode')))
                self.assertEqual(song['score']['measures'][0]['swing'], mode)
                plan = tablature.playback_plan(song, tgimport._raw(song))
                self.assertEqual([Fraction(*e['at']) for e in plan['events']], [0, second, second, end])
                self.assertEqual(song['score']['patterns']['m1']['beats'][1]['at'], [1, value // 4])
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(restored['score']['measures'][0]['swing'], mode)
                self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], plan['events'])

    def test_swing_tg_malformed_feel_refuses_before_publication(self):
        from vulturetracker import tgimport
        for field in ('<tripletFeel>shuffle</tripletFeel>', '<tripletFeel rate="8">eighth</tripletFeel>',
                      '<tripletFeel>eighth</tripletFeel><tripletFeel>none</tripletFeel>'):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(self.archive(self.ring_xml().replace('</TGMeasureHeader>', field + '</TGMeasureHeader>')))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    def test_grace_tg_fields_and_performed_events_roundtrip(self):
        from vulturetracker import tgimport, tablature
        for value in (16, 32, 64):
            for transition in ('none', 'slide', 'bend', 'hammer'):
                xml = self.ring_xml().replace('<letRing />',
                    f'<grace fret="2" duration="{value}" dynamic="47" transition="{transition}" onBeat="true" dead="false"/>', 1)
                song, _ = tgimport.read_tg(self.archive(xml))
                authored = song['score']['patterns']['m1']['beats'][0]['notes'][0]['grace']
                self.assertEqual(authored, dict(fret=2, value=value, velocity=47, transition=transition, on_beat=True, dead=False))
                plan = tablature.playback_plan(song, tgimport._raw(song))
                attacks = [e for e in plan['events'] if e['type'] == 'note_on']
                self.assertEqual(attacks[0]['role'], 'grace')
                self.assertEqual(Fraction(*attacks[1]['at']), Fraction(4, value))
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], plan['events'])

    def test_grace_tg_malformed_fields_refuse_before_publication(self):
        from vulturetracker import tgimport
        grace = '<grace fret="2" duration="16" dynamic="47" transition="none" onBeat="true" dead="false"/>'
        invalid = [grace.replace(old, new) for old, new in (
            ('duration="16"', 'duration="8"'), ('dynamic="47"', 'dynamic="128"'),
            ('fret="2"', 'fret="-1"'), ('transition="none"', 'transition="unknown"'),
            ('onBeat="true"', 'onBeat="yes"'), ('dead="false"', 'dead="0"'),
            ('/>', '>text</grace>'))] + [grace + grace]
        for value in invalid:
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(self.archive(self.ring_xml().replace('<letRing />', value, 1)))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    def test_let_ring_tg_malformed_flags_refuse_before_publication(self):
        from vulturetracker import tgimport
        invalid = [self.ring_xml().replace('<letRing />', value, 1)
                    for value in ('<letRing value="false"/>', '<letRing>text</letRing>', '<letRing/><letRing/>')]
        for xml in invalid:
            with self.subTest(xml=xml[-180:]), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(self.archive(xml))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    def test_measure_tempos_roundtrip_through_raw_commands_and_real_publication(self):
        import yaml
        from vulturetracker import api, tgimport, tablature
        xml = self.xml().replace('<TGMeasureHeader/>', '<TGMeasureHeader><tempo>60</tempo></TGMeasureHeader>')
        song, _ = tgimport.read_tg(self.archive(xml))
        self.assertEqual(song['patterns']['m2']['data'], '00: ... .. ... T3C\n')
        raw = tgimport._raw(song)
        before = tablature.playback_plan(song, raw)
        self.assertEqual(before['tempos'], [{'at': [0, 1], 'bpm': 137}, {'at': [4, 1], 'bpm': 60}])
        data, _ = tgimport.native_to_tg(song, raw, channels={'t1': {'program': 25, 'bank': 0}})
        restored, _ = tgimport.read_tg(data)
        self.assertEqual(tablature.playback_plan(restored, tgimport._raw(restored))['events'], before['events'])
        self.assertEqual(restored['patterns']['m2']['data'], song['patterns']['m2']['data'])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / 'tempo.tg'
            src.write_bytes(data)
            imported, _ = tgimport.import_tg(src, folder / 'song.yaml', folder / 'samples')
            self.assertEqual(yaml.safe_load((folder / 'song.yaml').read_text(encoding='utf-8')), imported)
            self.assertEqual(api.prepare_playback(folder / 'song.yaml')['plan']['tempos'], before['tempos'])
            self.assertEqual(len(list((folder / 'samples').glob('*.wav'))), 7)

    def test_tempo_export_refuses_midmeasure_noops_and_mixed_residuals(self):
        from vulturetracker import tgimport
        from vulturetracker.model import Cell
        song, _ = tgimport.read_tg(self.archive(self.xml()))
        for value in (137, 60):
            raw = tgimport._raw(song)
            raw[0].rows[1][0] = Cell(effect=20, param=value)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'midmeasure tempo'):
                tgimport.native_to_tg(song, raw, channels={'t1': {'program': 25, 'bank': 0}})
        raw = tgimport._raw(song)
        raw[0].rows[0][0] = Cell(effect=20, param=60, volcmd=32)
        with self.assertRaisesRegex(ValueError, 'residual tracker'):
            tgimport.native_to_tg(song, raw, channels={'t1': {'program': 25, 'bank': 0}})
        # Beat units read as TGTempo plays them: 60 eighths are 30 quarters (outside the tracker's 32..255),
        # 60 dotted quarters are 90.
        with self.assertRaisesRegex(ValueError, 'outside 32..255'):
            tgimport.read_tg(self.archive(self.xml().replace('<tempo>137</tempo>', '<tempo base="8">60</tempo>')))
        dotted, _ = tgimport.read_tg(self.archive(self.xml().replace('<tempo>137</tempo>', '<tempo dotted="true">60</tempo>')))
        self.assertEqual(dotted['module']['tempo'], 90)

    def test_signature_mapping_midi_banks_and_shared_channel_refusal(self):
        import copy
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        for key in range(15):
            song, _ = tgimport.read_tg(self.archive(self.xml().replace('<keySignature>8', f'<keySignature>{key}')))
            self.assertEqual(song['score']['tracks']['t1']['key']['fifths'], key if key < 8 else 7 - key)
        song, _ = tgimport.read_tg(self.archive(self.xml().replace('<bank>0', '<bank>16383')))
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 16383}})
        self.assertEqual(tgimport.read_tg(data)[0]['score']['tracks']['t1']['midi']['bank'], 16383)
        root = ET.fromstring(self.xml())
        root.find('TGSong').append(copy.deepcopy(root.find('.//TGTrack')))
        with self.assertRaisesRegex(ValueError, 'track 2: shared MIDI-channel'):
            tgimport.read_tg(self.archive(ET.tostring(root, encoding='unicode')))

    def test_real_import_uses_shared_publication_and_preserves_saved_midi(self):
        from vulturetracker import tgimport, api
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / 'fixture.tg'
            source.write_bytes(self.archive(self.xml()))
            song, warnings = tgimport.import_tg(source, folder / 'song.yaml', folder / 'samples')
            self.assertEqual(api.load(folder / 'song.yaml'), song)
            self.assertEqual(len(list((folder / 'samples').glob('*.wav'))), 7)
            self.assertEqual(song['score']['tracks']['t1']['midi'], {'program': 25, 'bank': 0})
            self.assertEqual(api.prepare_playback(folder / 'song.yaml')['plan']['duration']['quarters'], [8, 1])
            with self.assertRaisesRegex(ValueError, 'fresh destination'):
                tgimport.import_tg(source, folder / 'song.yaml', folder / 'samples')


@unittest.skipIf(guitarpro is None, 'PyGuitarPro not installed')
class TestRepeatInterchange(unittest.TestCase):
    def native(self, source, version):
        data = write_repeat_gp(source, version)
        return gpimport._native_gp_song(gpimport._read_native_gp(data), 'Repeats')

    def plan(self, song):
        from vulturetracker import tablature, tgimport
        projection = tablature.repeat_projection(song, tgimport._raw(song))
        return projection.plan if projection else tablature.playback_plan(song, tgimport._raw(song))

    def events(self, song):
        return [{key: e[key] for key in ('type', 'at', 'frame', 'seconds', 'pitch', 'velocity', 'ch', 'source_order')}
                for e in self.plan(song)['events']]

    def test_gp_versions_keep_authored_headers_and_source_controller_visits(self):
        from vulturetracker import tgimport
        configs = [dict(isRepeatOpen=True), dict(repeatAlternative=1), dict(repeatClose=1),
                   dict(repeatAlternative=2), {}]
        for version in (3, 4, 5):
            with self.subTest(version=version):
                song = self.native(repeat_gp_tab(configs), version)
                self.assertEqual(len(song['orders']), 5)
                self.assertEqual(song['score']['measures'][1]['endings'], [1])
                self.assertEqual(song['score']['measures'][3]['endings'], [2])
                plan = self.plan(song)
                self.assertEqual([o['source_order'] for o in plan['occurrences']], [0, 1, 2, 0, 3, 4])
                data, report = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored, _ = tgimport.read_tg(data)
                self.assertEqual(restored['score']['measures'], song['score']['measures'])
                self.assertEqual(self.events(restored), self.events(song))
                self.assertEqual(report['measures'], 5)

    def test_gp34_ordinal_masks_include_opening_header_and_never_xor_old_bits(self):
        for version in (3, 4):
            for configs, masks in [
                ([dict(isRepeatOpen=True, repeatAlternative=1), dict(repeatAlternative=2, repeatClose=1), {}], [[1], [2], []]),
                ([dict(isRepeatOpen=True), dict(repeatAlternative=3), dict(repeatAlternative=1, repeatClose=1), {}],
                 [[], [1, 2], [], []])]:
                with self.subTest(version=version, masks=masks):
                    song = self.native(repeat_gp_tab(configs), version)
                    self.assertEqual([m.get('endings', []) for m in song['score']['measures']], masks)

    def test_gp5_endings_follow_time_signature_bytes(self):
        source = repeat_gp_tab([dict(isRepeatOpen=True, repeatAlternative=2), dict(repeatClose=1), {}])
        source.measureHeaders[0].timeSignature.beams = [3, 2, 2, 1]
        song = self.native(source, 5)
        self.assertEqual(song['score']['measures'][0]['endings'], [2])
        self.assertEqual([o['source_order'] for o in self.plan(song)['occurrences']], [0, 1, 0, 1, 2])
        source = repeat_gp_tab([dict(isRepeatOpen=True), dict(repeatAlternative=1, repeatClose=1),
                                dict(repeatAlternative=2), {}])
        source.measureHeaders[1].timeSignature = M.TimeSignature(numerator=3)
        source.tracks[0].measures[1].voices[0].beats[0].duration = M.Duration(value=2, isDotted=True)
        song = self.native(source, 5)
        self.assertEqual(song['score']['measures'][1]['endings'], [1])
        self.assertEqual(song['score']['measures'][1]['meter'], [3, 4])
        visits = self.plan(song)['occurrences']
        self.assertEqual([o['source_order'] for o in visits], [0, 1, 0, 2, 3])
        self.assertEqual([o['at'] for o in visits], [[0, 1], [4, 1], [7, 1], [11, 1], [15, 1]])

    def test_gp_ending8_imports_but_tg_export_refuses_signed_reader_mismatch(self):
        from vulturetracker import tgimport
        configs = [dict(isRepeatOpen=True), dict(repeatAlternative=127, repeatClose=7),
                   dict(repeatAlternative=128), {}]
        for version in (3, 4, 5):
            with self.subTest(version=version):
                song = self.native(repeat_gp_tab(configs), version)
                self.assertEqual(song['score']['measures'][2]['endings'], [8])
                self.assertEqual([o['source_order'] for o in self.plan(song)['occurrences']], [0, 1] * 7 + [0, 2, 3])
                with self.assertRaisesRegex(ValueError, 'ending 8.*signed-byte'):
                    tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})

    def test_tg_repeat_tempo_export_uses_source_clock_and_never_expands_measures(self):
        import xml.etree.ElementTree as ET
        import zipfile
        import io
        from vulturetracker import tgimport
        source = repeat_gp_tab([dict(isRepeatOpen=True), dict(repeatClose=1), {}])
        source.tracks[0].measures[1].voices[0].beats[0].effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(60))
        source.tracks[0].measures[2].voices[0].beats[0].effect.mixTableChange = M.MixTableChange(tempo=M.MixTableItem(90))
        song = self.native(source, 5)
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        root = ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read('content.xml'))
        self.assertEqual([int(h.find('tempo').text) for h in root.findall('.//TGMeasureHeader')], [120, 60, 90])
        restored, _ = tgimport.read_tg(data)
        self.assertEqual(len(restored['orders']), 3)
        self.assertEqual(self.plan(restored)['tempos'], self.plan(song)['tempos'])
        self.assertEqual(self.events(restored), self.events(song))

    def test_tg_repeat_shape_and_ending8_refuse_before_publication(self):
        from vulturetracker import tgimport
        fields = [
            '<repeatOpen>true</repeatOpen>', '<repeatOpen/><repeatOpen/>',
            '<repeatClose>-1</repeatClose>', '<repeatClose>101</repeatClose>',
            '<repeatAlternative><alternative>0</alternative></repeatAlternative>',
            '<repeatAlternative><alternative>9</alternative></repeatAlternative>',
            '<repeatAlternative><alternative>1</alternative><alternative>1</alternative></repeatAlternative>',
            '<repeatAlternative><alternative>8</alternative></repeatAlternative>']
        for field in fields:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'source.tg'
                xml = TestTgInterchange.ring_xml().replace('</TGMeasureHeader>', field + '</TGMeasureHeader>')
                src.write_bytes(TestTgInterchange.archive(xml))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('preflight wrote samples')):
                    with self.assertRaisesRegex(ValueError, 'signed-byte' if '>8<' in field else 'TG 2.0'):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    def test_repeat_import_publishes_authored_yaml_and_reopens_native_backing(self):
        import yaml
        from vulturetracker import api, tgimport
        source = repeat_gp_tab([dict(isRepeatOpen=True), dict(repeatClose=1), {}])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / 'source.gp5'
            src.write_bytes(write_repeat_gp(source, 5))
            saved, _ = gpimport.import_gp(src, folder / 'song.yaml', folder / 'samples', native=True)
            written = yaml.safe_load((folder / 'song.yaml').read_text(encoding='utf-8'))
            self.assertEqual(written, saved)
            self.assertEqual(written['orders'], ['m1', 'm2', 'm3'])
            self.assertEqual(written['score']['measures'][1]['repeat_close'], 1)
            compiled = api.prepare_playback(written, base_dir=folder)['module']
            self.assertEqual(len(compiled.native_score['plan']['occurrences']), 5)
            self.assertEqual(len(compiled.orders), 3)
            data, _ = tgimport.native_to_tg(written, compiled.patterns, channels={'t1': {'program': 25, 'bank': 0}})
            tg = folder / 'source.tg'
            tg.write_bytes(data)
            restored, _ = tgimport.import_tg(tg, folder / 'restored.yaml', folder / 'restored-samples')
            self.assertEqual(len(yaml.safe_load((folder / 'restored.yaml').read_text())['orders']), 3)
            self.assertEqual([o['source_order'] for o in self.plan(restored)['occurrences']], [0, 1, 0, 1, 2])


@unittest.skipIf(guitarpro is None, 'PyGuitarPro not installed')
class TestTapSlapPopInterchange(unittest.TestCase):
    flags = ('tapping', 'slapping', 'popping')

    @classmethod
    def tg_cases(cls):
        import xml.etree.ElementTree as ET
        for name, markings in (
                ('plain', {}), ('tap', {0: ['tapping']}), ('slap', {0: ['slapping']}),
                ('pop', {0: ['popping']}), ('mixed-chord', {0: ['tapping'], 1: ['popping']}),
                ('all-forward', {0: list(cls.flags)}), ('all-reverse', {0: list(reversed(cls.flags))}),
                ('tied-continuation', {3: ['slapping']}), ('two-voices', {3: ['tapping'], 4: ['popping']})):
            tree = ET.fromstring(TestTgInterchange.xml())
            notes = tree.findall('.//note')
            expected = [''] * len(notes)
            for index, markers in markings.items():
                for flag in markers:
                    ET.SubElement(notes[index], flag)
                expected[index] = next(flag for flag in reversed(cls.flags) if flag in markers)
            yield 'tg-' + name + '.tg', TestTgInterchange.archive(ET.tostring(tree, encoding='unicode')), 'tg-plain.tg', expected

    @classmethod
    def gp_cases(cls):
        for version in (3, 4, 5):
            for effect in ('none', *cls.flags):
                song = TestFadeInterchange.gp_song(version)
                for voice in song.tracks[0].measures[0].voices:
                    for beat in voice.beats:
                        beat.effect.fadeIn = False
                song.tracks[0].measures[0].voices[0].beats[0].effect.slapEffect = getattr(M.SlapEffect, effect)
                expected = [effect if effect != 'none' else ''] * 2 + ([''] if version == 5 else []) + ['']
                yield (f'gp{version}-{effect}.gp{version}', TestFadeInterchange.gp_bytes(version, song=song),
                       f'gp{version}-none.gp{version}', expected)
            if version == 5:
                song.tracks[0].measures[0].voices[0].beats[0].effect.slapEffect = M.SlapEffect.tapping
                song.tracks[0].measures[0].voices[1].beats[0].effect.slapEffect = M.SlapEffect.popping
                yield ('gp5-independent.gp5', TestFadeInterchange.gp_bytes(5, song=song),
                       'gp5-none.gp5', ['tapping', 'tapping', 'popping', ''])

    @classmethod
    def markings(cls, song):
        return [next((k for k in cls.flags if note.get(k)), '')
                for spec in song['score']['patterns'].values()
                for beat in sorted(spec['beats'], key=lambda b: (Fraction(*b['at']), b['voice']))
                for note in beat['notes']]

    def test_tg_per_note_flags_normalize_with_warning_and_roundtrip(self):
        import copy
        from vulturetracker import tgimport
        baseline = None
        for name, data, _, expected in self.tg_cases():
            with self.subTest(name=name):
                song, warnings = tgimport.read_tg(data)
                self.assertEqual(self.markings(song), expected)
                events = TestWrittenVoiceInterchange.plan(song)['events']
                if baseline is None:
                    baseline = events
                self.assertEqual(events, baseline)
                if 'all-' in name:
                    warning = next(w for w in warnings if 'tap/slap/pop conflicts' in w)
                    self.assertIn("'tapping': True", warning)
                    self.assertIn("'slapping': True", warning)
                    self.assertIn(warning, song['module']['message'])
                else:
                    self.assertFalse(any('tap/slap/pop conflicts' in w for w in warnings))
                exported, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored = tgimport.read_tg(exported)[0]
                self.assertEqual(TestTgInterchange.semantics(restored), TestTgInterchange.semantics(song))
                false = copy.deepcopy(song)
                for spec in false['score']['patterns'].values():
                    for beat in spec['beats']:
                        for note in beat['notes']:
                            for flag in self.flags:
                                note[flag] = False
                exported, _ = tgimport.native_to_tg(false, tgimport._raw(false), channels={'t1': {'program': 25, 'bank': 0}})
                self.assertEqual(self.markings(tgimport.read_tg(exported)[0]), [''] * len(expected))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_expands_own_voice_beat_and_preserves_tied_flags(self):
        from vulturetracker import tgimport
        baselines = {}
        for name, data, baseline, expected in self.gp_cases():
            with self.subTest(name=name):
                song = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Techniques')
                self.assertEqual(self.markings(song), expected)
                events = TestWrittenVoiceInterchange.plan(song)['events']
                if name == baseline:
                    baselines[name] = events
                self.assertEqual(events, baselines[baseline])
                self.assertTrue(all(not any(k in b for k in self.flags) for p in song['score']['patterns'].values()
                                    for b in p['beats']))
                exported, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                self.assertEqual(self.markings(tgimport.read_tg(exported)[0]), expected)
        for version in (3, 4, 5):
            for flag in self.flags:
                with self.subTest(version=version, continuation=flag):
                    gp = TestFadeInterchange.gp_song(version)
                    gp.tracks[0].measures[0].voices[0].beats[1].effect.slapEffect = getattr(M.SlapEffect, flag)
                    song = gpimport._native_gp_song(gpimport._read_native_gp(
                        TestFadeInterchange.gp_bytes(version, song=gp)), 'Tie')
                    note = next(b for b in song['score']['patterns']['m1']['beats']
                                if b['voice'] == 0 and b['at'] == [1, 1])['notes'][0]
                    self.assertTrue(note[flag])
                    self.assertEqual(song['score']['ties'][0]['to']['note'], note['id'])

    def test_malformed_tg_techniques_refuse_before_publication(self):
        from vulturetracker import tgimport
        for flag in self.flags:
            for marker in (f'<{flag}>true</{flag}>', f'<{flag} value="1"/>',
                           f'<{flag}><value/></{flag}>', f'<{flag}/><{flag}/>'):
                with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                    src = Path(tmp) / 'invalid.tg'
                    src.write_bytes(TestTgInterchange.archive(TestTgInterchange.xml().replace('<ghostNote/>', marker)))
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaises(ValueError):
                            tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                    self.assertEqual(list(Path(tmp).iterdir()), [src])
            with self.assertRaisesRegex(ValueError, 'unsupported'):
                tgimport.read_tg(TestTgInterchange.archive(TestTgInterchange.xml().replace(
                    '<TGBeat>', f'<TGBeat><{flag}/>', 1)))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_flagged_rest_empty_and_unknown_values_refuse_before_output(self):
        from guitarpro.gp3 import GP3File
        from guitarpro.gp4 import GP4File
        for version in (3, 4, 5):
            for flag in self.flags:
                for status in (M.BeatStatus.rest, M.BeatStatus.empty):
                    with self.subTest(version=version, flag=flag, status=status), tempfile.TemporaryDirectory() as tmp:
                        gp = TestFadeInterchange.gp_song(version)
                        first = gp.tracks[0].measures[0].voices[0].beats[0]
                        first.effect.fadeIn = False
                        first.effect.slapEffect = getattr(M.SlapEffect, flag)
                        first.status, first.notes = status, []
                        src = Path(tmp) / f'invalid.gp{version}'
                        src.write_bytes(TestFadeInterchange.gp_bytes(version, song=gp))
                        with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                            with self.assertRaisesRegex(ValueError, 'tap/slap/pop on a rest or empty beat'):
                                gpimport.import_gp(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples', native=True)
                        self.assertEqual(list(Path(tmp).iterdir()), [src])
            def invalid_effect(writer, beat):
                writer.writeU8(0x20)
                if version != 3:
                    writer.writeU8(0)
                writer.writeU8(4)
                if version == 3:
                    writer.writeI32(0)
            with self.subTest(version=version, unknown=4), tempfile.TemporaryDirectory() as tmp:
                with patch.object(GP3File if version == 3 else GP4File, 'writeBeatEffects', invalid_effect):
                    data = TestFadeInterchange.gp_bytes(version)
                src = Path(tmp) / f'invalid.gp{version}'
                src.write_bytes(data)
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaisesRegex(ValueError, 'SlapEffect'):
                        gpimport.import_gp(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples', native=True)
                self.assertEqual(list(Path(tmp).iterdir()), [src])


class TestSourcePanInterchange(unittest.TestCase):
    @staticmethod
    def xml(balance):
        return TestTgInterchange.xml().replace('<balance>64</balance>', f'<balance>{balance}</balance>')

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_pan_bytes_keep_mixer_and_add_exact_source_binding(self):
        from vulturetracker import tgimport
        for version in (3, 4, 5):
            for byte in range(17):
                with self.subTest(version=version, byte=byte):
                    gp = harmonic_tab([None], fret=5, tuning=64)
                    gp.tracks[0].channel.volume = 128
                    gp.tracks[0].channel.balance = byte * 8
                    source = TestFadeInterchange.gp_bytes(version, song=gp)
                    song = gpimport._native_gp_song(gpimport._read_native_gp(source), 'Pan')
                    self.assertEqual(song['module']['channels'][0]['pan'], byte * 4)
                    self.assertEqual(song['score']['tracks']['t1']['midi']['source_pan'],
                                     dict(value=max(byte * 8 - 1, 0), mixer_pan=byte * 4))
                    exported, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                       channels={'t1': {'program': 25, 'bank': 0}})
                    restored = tgimport.read_tg(exported)[0]
                    self.assertEqual(restored['score']['tracks']['t1']['midi']['source_pan'],
                                     dict(value=max(byte * 8 - 1, 0), mixer_pan=byte * 4))
                    self.assertEqual(restored['module']['channels'][0].get('pan', 32), byte * 4)

    def test_tg_63_and_64_remain_distinct_and_do_not_change_playback(self):
        from vulturetracker import tgimport
        songs = [tgimport.read_tg(TestTgInterchange.archive(self.xml(value)))[0] for value in (63, 64)]
        self.assertEqual(songs[0]['module']['channels'], songs[1]['module']['channels'])
        self.assertEqual(TestWrittenVoiceInterchange.plan(songs[0])['events'],
                         TestWrittenVoiceInterchange.plan(songs[1])['events'])
        self.assertEqual(songs[0]['score']['tracks']['t1']['midi']['source_pan'], dict(value=63, mixer_pan=32))
        self.assertNotIn('source_pan', songs[1]['score']['tracks']['t1']['midi'])
        for song in songs:
            data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
            self.assertEqual(TestTgInterchange.semantics(tgimport.read_tg(data)[0]), TestTgInterchange.semantics(song))

    def test_tg_source_binding_obeys_anchor_and_existing_mixer_guards(self):
        import copy
        from vulturetracker import tgimport
        song = tgimport.read_tg(TestTgInterchange.archive(self.xml(63)))[0]
        stale = copy.deepcopy(song)
        stale['score']['tracks']['t1']['midi']['source_pan']['mixer_pan'] = 31
        data, _ = tgimport.native_to_tg(stale, tgimport._raw(stale), channels={'t1': {'program': 25, 'bank': 0}})
        self.assertNotIn('source_pan', tgimport.read_tg(data)[0]['score']['tracks']['t1']['midi'])
        edited = copy.deepcopy(song)
        edited['module']['channels'][0]['pan'] = 31
        with self.assertRaisesRegex(ValueError, 'per-string mixer'):
            tgimport.native_to_tg(edited, tgimport._raw(edited), channels={'t1': {'program': 25, 'bank': 0}})
        song['score']['tracks']['t1']['midi']['source_pan']['value'] = 7
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        self.assertEqual(tgimport._xml(data).findtext('TGChannel/balance'), '7')

    def test_effects_still_refuse_before_publication(self):
        from vulturetracker import tgimport
        for balance in (0, 7, 62, 65, 127):
            with self.subTest(balance=balance), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'input.tg'
                src.write_bytes(TestTgInterchange.archive(self.xml(balance).replace('<chorus>0</chorus>', '<chorus>1</chorus>')))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaisesRegex(ValueError, 'non-neutral effects'):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])


class TestChordInterchange(unittest.TestCase):
    @staticmethod
    def xml(name='Literal & café', first=1, frets=(0, 3)):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(TestTgInterchange.xml())
        chord = ET.SubElement(root.find('.//TGBeat'), 'chord')
        ET.SubElement(chord, 'name').text = name
        ET.SubElement(chord, 'firstFret').text = str(first)
        for fret in frets:
            ET.SubElement(chord, 'string').text = str(fret) if fret >= 0 else None
        return ET.tostring(root, encoding='unicode')

    @staticmethod
    def gp_bytes(version, *, extended=None, name='Authored', first=1, frets=None,
                 strings=None, prefix=None, detail=None, second=None, empty=False, declared_size=None):
        import io
        from guitarpro.gp3 import GP3File
        from guitarpro.gp4 import GP4File
        from guitarpro.gp5 import GP5File
        extended = version == 5 if extended is None else extended
        count = 7 if extended and version != 3 else 6
        frets = list(frets if frets is not None else [0, 1, 0, 2, 3, -1] + ([-1] if count == 7 else []))
        song = harmonic_tab([None], fret=5, tuning=64)
        track = song.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(i + 1, 64 - i * 5) for i in range(strings or count)]
        beat = track.measures[0].voices[0].beats[0]
        beat.effect.chord = M.Chord(len(track.strings), name=name, firstFret=first)
        if empty:
            beat.status, beat.notes = M.BeatStatus.empty, []
        if second is not None:
            voice = track.measures[0].voices[1]
            other = M.Beat(voice, start=960, duration=M.Duration(value=4), status=M.BeatStatus.rest)
            if second != 'sparse':
                other.effect.chord = M.Chord(len(track.strings), name=second, firstFret=first)
            voice.beats.append(other)
        def write_chord(writer, chord):
            writer.writeU8(int(extended))
            if not extended:
                writer.writeIntByteSizeString(chord.name)
                writer.writeI32(first)
                if first:
                    for fret in frets:
                        writer.writeI32(fret)
                return
            basic = bytes([1, 0, 0, 0, 12, 0, 0, 255, 255, 255, 255, 0, 0, 0, 0, 0])
            writer.data.write(prefix if prefix is not None else
                              basic if version == 5 else bytes(25 if version == 3 else 16))
            width = 34 if version == 3 else 21
            encoded = chord.name.encode(writer.encoding)
            writer.writeU8(min(len(encoded), width) if declared_size is None else declared_size)
            writer.data.write(encoded[:width].ljust(width, b'\0'))
            if version != 3:
                writer.data.write(bytes(4))
            writer.writeI32(first)
            for fret in frets:
                writer.writeI32(fret)
            writer.data.write(detail if detail is not None else bytes(36 if version == 3 else 32))
        out = io.BytesIO()
        with patch.object({3: GP3File, 4: GP4File, 5: GP5File}[version], 'writeChord', write_chord):
            guitarpro.write(song, out, version={3: (3, 0, 0), 4: (4, 0, 6), 5: (5, 1, 0)}[version])
        return out.getvalue()

    def test_tg_literal_diagrams_auto_fret_empty_name_and_all_muted_roundtrip(self):
        from vulturetracker import tgimport
        baseline = tgimport.read_tg(TestTgInterchange.archive(TestTgInterchange.xml()))[0]
        for name, first, frets in (('Literal & café', 1, [0, 3]), ('', 7, [7, -1]),
                                   ('Automatic', 0, [7, 11]), ('Open', 0, [0, -1]),
                                   ('Literal muted', 0, [-1, -1]), ('N' * 4096, 24, [24, -1])):
            with self.subTest(name=name[:20], first=first):
                song = tgimport.read_tg(TestTgInterchange.archive(self.xml(name, first, frets)))[0]
                chord = song['score']['patterns']['m1']['beats'][0]['chord']
                self.assertEqual(chord, dict(name=name, first_fret=first, frets=frets))
                self.assertEqual(TestWrittenVoiceInterchange.plan(song)['events'],
                                 TestWrittenVoiceInterchange.plan(baseline)['events'])
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                self.assertEqual(TestTgInterchange.semantics(tgimport.read_tg(data)[0]), TestTgInterchange.semantics(song))

    def test_tg_shared_sparse_conflict_and_clear_export(self):
        import copy
        from vulturetracker import tgimport, tablature
        song = tgimport.read_tg(TestTgInterchange.archive(self.xml()))[0]
        beat = song['score']['patterns']['m1']['beats'][0]
        other = copy.deepcopy(beat)
        other.update(id='other', voice=1, notes=[])
        other.pop('chord')
        other.pop('text', None)
        song['score']['patterns']['m1']['beats'].append(other)
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        restored = tgimport.read_tg(data)[0]
        simultaneous = [b for b in restored['score']['patterns']['m1']['beats'] if b['at'] == [0, 1]]
        self.assertEqual(len(simultaneous), 2)
        self.assertEqual(simultaneous[0]['chord'], simultaneous[1]['chord'])
        self.assertIsNot(simultaneous[0]['chord']['frets'], simultaneous[1]['chord']['frets'])
        other['chord'] = dict(beat['chord'], name='Conflict')
        with self.assertRaisesRegex(ValueError, 'conflicting.*chord'):
            tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        other.pop('chord')
        cleared = tablature.apply_score_edit(song, dict(op='beat_set', pattern='m1', beat=dict(beat, chord=None)))
        data, _ = tgimport.native_to_tg(cleared, tgimport._raw(cleared), channels={'t1': {'program': 25, 'bank': 0}})
        self.assertTrue(all(b.get('chord') is None for p in tgimport.read_tg(data)[0]['score']['patterns'].values()
                            for b in p['beats']))

    def test_tg_invalid_chord_refuses_before_publication(self):
        from vulturetracker import tgimport
        cases = [self.xml(first=-1), self.xml(first=30), self.xml(frets=[1]), self.xml(frets=[1, 6]),
                 self.xml(first=0, frets=[7, 12]), self.xml(name='x' * 4097),
                 self.xml().replace('<name>Literal &amp; café</name>', '<name>A</name><name>B</name>'),
                 self.xml().replace('<string>0</string>', '<string><fret>0</fret></string>')]
        for data in cases:
            with self.subTest(xml=data[-150:]), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(TestTgInterchange.archive(data))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_basic_formats_shared_voices_and_native_tg_export(self):
        from vulturetracker import tgimport
        for version, extended in ((3, False), (3, True), (4, False), (4, True), (5, True)):
            for first in (0, 1, 7):
                if not extended and first == 0:
                    continue  # No frets are serialized by the legacy zero-first form.
                frets = [0, first or 1, -1, -1, -1, -1] + ([first or 1] if extended and version != 3 else [])
                with self.subTest(version=version, extended=extended, first=first):
                    data = self.gp_bytes(version, extended=extended, first=first, frets=frets,
                                         name='X' * 21, second='sparse' if version == 5 else None)
                    song = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Chords')
                    beats = song['score']['patterns']['m1']['beats']
                    self.assertTrue(all(b['chord'] == dict(name='X' * 21, first_fret=first, frets=frets) for b in beats))
                    exported, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                    self.assertEqual(TestTgInterchange.semantics(tgimport.read_tg(exported)[0])[3:],
                                     TestTgInterchange.semantics(song)[3:])

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_unmodified_pyguitarpro_basic_chord_defaults_are_admitted(self):
        import io
        for version in (3, 4, 5):
            with self.subTest(version=version):
                song = harmonic_tab([None], fret=5, tuning=64)
                track = song.tracks[0]
                chord = M.Chord(1, name='café', firstFret=1, strings=[0])
                track.measures[0].voices[0].beats[0].effect.chord = chord
                out = io.BytesIO()
                guitarpro.write(song, out, version={3: (3, 0, 0), 4: (4, 0, 6), 5: (5, 1, 0)}[version])
                native = gpimport._native_gp_song(gpimport._read_native_gp(out.getvalue()), 'Basic')
                self.assertEqual(native['score']['patterns']['m1']['beats'][0]['chord'],
                                 dict(name='café', first_fret=1, frets=[0]))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_unrepresentable_chords_refuse_before_publication(self):
        cases = []
        for version in (3, 4, 5):
            cases += [(version, dict(frets=[-1] * (7 if version == 5 else 6)), 'name-only/all-muted'),
                      (version, dict(empty=True), 'chord on an empty beat'),
                      (version, dict(strings=2), 'played string outside')]
            size = 25 if version == 3 else 16
            cases.append((version, dict(extended=True, prefix=bytes([2]) + bytes(size - 1)), 'structured harmonic'))
            for position in ((0, 28) if version == 3 else (0, 16, 24, 31)):
                tail = bytearray(36 if version == 3 else 32)
                tail[position] = 1
                cases.append((version, dict(extended=True, detail=bytes(tail)), 'barres'))
        cases += [(3, dict(first=0), 'name-only/all-muted'), (4, dict(first=0), 'name-only/all-muted'),
                  (3, dict(extended=True, name='x' * 23), 'name length'),
                  (4, dict(extended=True, declared_size=22), 'name length'),
                  (5, dict(declared_size=22), 'name length'),
                  (5, dict(second='Different'), 'conflicting shared beat chord')]
        for version, kwargs, error in cases:
            with self.subTest(version=version, kwargs=kwargs), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / f'invalid.gp{version}'
                src.write_bytes(self.gp_bytes(version, **kwargs))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaisesRegex(ValueError, error):
                        gpimport.import_gp(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples', native=True)
                self.assertEqual(list(Path(tmp).iterdir()), [src])


class TestFadeInterchange(unittest.TestCase):
    @staticmethod
    def gp_song(version=5, second_voice=False):
        song = harmonic_tab([None], fret=5, tuning=64)
        song.tempo = 120
        track = song.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(1, 64), M.GuitarString(2, 59)]
        voice = track.measures[0].voices[0]
        head = voice.beats[0]
        head.notes.append(M.Note(head, value=3, string=2, velocity=95, type=M.NoteType.normal))
        head.effect.fadeIn = not second_voice
        continuation = M.Beat(voice, start=1920, duration=M.Duration(value=4), status=M.BeatStatus.normal)
        continuation.notes.append(M.Note(continuation, value=5, string=1, velocity=95, type=M.NoteType.tie))
        continuation.effect.fadeIn = True
        voice.beats.append(continuation)
        if version == 5:
            other = track.measures[0].voices[1]
            beat = M.Beat(other, start=960, duration=M.Duration(value=4), status=M.BeatStatus.normal)
            beat.notes.append(M.Note(beat, value=7, string=2, velocity=95, type=M.NoteType.normal))
            beat.effect.fadeIn = second_voice
            other.beats.append(beat)
        return song

    @staticmethod
    def gp_bytes(version=5, second_voice=False, song=None):
        import io
        out = io.BytesIO()
        guitarpro.write(song or TestFadeInterchange.gp_song(version, second_voice), out,
                        version={3: (3, 0, 0), 4: (4, 0, 6), 5: (5, 1, 0)}[version])
        return out.getvalue()

    def test_tg_fade_is_per_note_in_chords_voices_and_tied_continuations(self):
        import copy
        from vulturetracker import tgimport
        xml = TestTgInterchange.xml().replace('<ghostNote/>', '<ghostNote/><fadeIn/>').replace(
            'tiedNote="true"/>', 'tiedNote="true"><fadeIn/></note>')
        song, _ = tgimport.read_tg(TestTgInterchange.archive(xml))
        beats = song['score']['patterns']['m1']['beats']
        self.assertEqual([n.get('fade_in', False) for n in beats[0]['notes']], [True, False])
        later = song['score']['patterns']['m2']['beats']
        self.assertTrue(later[0]['notes'][0]['fade_in'])
        self.assertNotIn('fade_in', later[1]['notes'][0])
        baseline = tgimport.read_tg(TestTgInterchange.archive(TestTgInterchange.xml()))[0]
        events = TestWrittenVoiceInterchange.plan(song)['events']
        self.assertTrue(any(event['type'] == 'gain' for event in events))
        self.assertEqual([event for event in events if event['type'] != 'gain'],
                         TestWrittenVoiceInterchange.plan(baseline)['events'])
        exported, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        restored = tgimport.read_tg(exported)[0]
        self.assertEqual(TestTgInterchange.semantics(restored), TestTgInterchange.semantics(song))
        explicit_false = copy.deepcopy(song)
        explicit_false['score']['patterns']['m1']['beats'][0]['notes'][1]['fade_in'] = False
        exported, _ = tgimport.native_to_tg(explicit_false, tgimport._raw(explicit_false),
                                           channels={'t1': {'program': 25, 'bank': 0}})
        self.assertEqual(TestTgInterchange.semantics(tgimport.read_tg(exported)[0]),
                         TestTgInterchange.semantics(song))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_fade_expands_only_its_serialized_voice_beat(self):
        from vulturetracker import tgimport
        for version, second in ((3, False), (4, False), (5, False), (5, True)):
            with self.subTest(version=version, second_voice=second):
                gp = gpimport._read_native_gp(self.gp_bytes(version, second))
                song = gpimport._native_gp_song(gp, 'Fade')
                beats = song['score']['patterns']['m1']['beats']
                primary = [b for b in beats if b['voice'] == 0]
                self.assertEqual([n.get('fade_in', False) for n in primary[0]['notes']], [not second] * 2)
                self.assertTrue(primary[1]['notes'][0]['fade_in'])
                self.assertEqual(song['score']['ties'][0]['to']['note'], primary[1]['notes'][0]['id'])
                if version == 5:
                    other = next(b for b in beats if b['voice'] == 1)
                    self.assertEqual(other['notes'][0].get('fade_in', False), second)
                self.assertTrue(all('fade_in' not in b for b in beats))
                exported, _ = tgimport.native_to_tg(song, tgimport._raw(song),
                                                   channels={'t1': {'program': 25, 'bank': 0}})
                # GP stores voices in blocks; TG stores simultaneous voices
                # together. Compare written positions independently of storage.
                before = TestTgInterchange.semantics(song)[3:]
                after = TestTgInterchange.semantics(tgimport.read_tg(exported)[0])[3:]
                for expected, actual in zip(before, after):
                    self.assertEqual(sorted(actual, key=repr), sorted(expected, key=repr))

    def test_malformed_duplicate_and_misplaced_tg_fade_refuses_before_publication(self):
        from vulturetracker import tgimport
        for marker in ('<fadeIn>1</fadeIn>', '<fadeIn value="true"/>', '<fadeIn><curve/></fadeIn>',
                       '<fadeIn/><fadeIn/>'):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(TestTgInterchange.archive(TestTgInterchange.xml().replace('<ghostNote/>', marker)))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])
        for marker in ('<TGBeat><fadeIn/>', '<voice direction="up"><fadeIn/>'):
            old = '<TGBeat>' if marker.startswith('<TGBeat>') else '<voice direction="up">'
            with self.subTest(marker=marker):
                with self.assertRaisesRegex(ValueError, 'unsupported'):
                    tgimport.read_tg(TestTgInterchange.archive(TestTgInterchange.xml().replace(old, marker, 1)))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_flagged_rest_empty_and_shared_routes_refuse_before_publication(self):
        import copy
        cases = []
        for version in (3, 4, 5):
            for status in (M.BeatStatus.rest, M.BeatStatus.empty):
                song = self.gp_song(version)
                beat = song.tracks[0].measures[0].voices[0].beats[0]
                beat.status, beat.notes = status, []
                cases.append((version, status.name, song, 'fade-in on a rest or empty beat'))
            for primary, secondary, port in ((0, 1, 1), (0, 1, 2), (2, 1, 1), (1, 3, 1)):
                song = self.gp_song(version)
                other = copy.deepcopy(song.tracks[0])
                other.number, other.port = 2, port
                other.channel.channel, other.channel.effectChannel = primary, secondary
                song.tracks.append(other)
                cases.append((version, (primary, secondary, port), song, 'fade-in shares MIDI routing'))
        for version, kind, song, error in cases:
            with self.subTest(version=version, kind=kind), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / f'invalid.gp{version}'
                src.write_bytes(self.gp_bytes(version, song=song))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaisesRegex(ValueError, error):
                        gpimport.import_gp(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples', native=True)
                self.assertEqual(list(Path(tmp).iterdir()), [src])
        # Disjoint routes remain representable, and the refusal is scoped to fade.
        for fade, routes in ((True, (2, 3)), (False, (0, 1))):
            song = self.gp_song()
            other = copy.deepcopy(song.tracks[0])
            other.number = 2
            other.channel.channel, other.channel.effectChannel = routes
            song.tracks.append(other)
            if not fade:
                for track in song.tracks:
                    for voice in track.measures[0].voices:
                        for beat in voice.beats:
                            beat.effect.fadeIn = False
            result = gpimport._native_gp_song(gpimport._read_native_gp(self.gp_bytes(song=song)), 'Routes')
            self.assertEqual(len(result['score']['tracks']), 2)


class TestStrokeInterchange(unittest.TestCase):
    @staticmethod
    def gp_bytes(version, direction='down', value=16, pick='none', *, raw_stroke=None, other=None):
        import io
        from contextlib import nullcontext
        from guitarpro.gp3 import GP3File
        song = harmonic_tab([None], fret=5, tuning=64)
        song.tempo = 120
        track = song.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(1, 64), M.GuitarString(2, 59)]
        beat = track.measures[0].voices[0].beats[0]
        beat.notes.append(M.Note(beat, value=3, string=2, velocity=95, type=M.NoteType.normal))
        beat.notes[0].effect.letRing = True
        beat.effect.stroke = M.BeatStroke(getattr(M.BeatStrokeDirection, direction), value)
        beat.effect.pickStroke = getattr(M.BeatStrokeDirection, pick)
        if other is not None:
            voice = track.measures[0].voices[1]
            second = M.Beat(voice, start=960, duration=M.Duration(value=16), status=M.BeatStatus.rest)
            second.effect.stroke = M.BeatStroke(getattr(M.BeatStrokeDirection, other), 16 if other != 'none' else 0)
            voice.beats.append(second)
        def write_raw(writer, stroke):
            for byte in raw_stroke:
                writer.writeI8(byte)
        out = io.BytesIO()
        with patch.object(GP3File, 'writeBeatStroke', write_raw) if raw_stroke is not None else nullcontext():
            guitarpro.write(song, out, version={3: (3, 0, 0), 4: (4, 0, 6), 5: (5, 1, 0)}[version])
        return out.getvalue()

    def test_gp_versions_direction_rates_pick_and_tg_roundtrip(self):
        from vulturetracker import tgimport
        for version in (3, 4, 5):
            for direction in ('up', 'down'):
                for value in (4, 8, 16, 32, 64):
                    with self.subTest(version=version, direction=direction, value=value):
                        pick = 'up' if version != 3 else 'none'
                        gp = gpimport._read_native_gp(self.gp_bytes(version, direction, value, pick))
                        song = gpimport._native_gp_song(gp, 'Strokes')
                        beat = song['score']['patterns']['m1']['beats'][0]
                        self.assertEqual(beat['stroke'], dict(direction=direction, value=value))
                        self.assertEqual(beat.get('pick_stroke'), pick if version != 3 else None)
                        self.assertTrue(beat['notes'][0]['let_ring'])
                        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                        restored = tgimport.read_tg(data)[0]
                        self.assertEqual(TestTgInterchange.semantics(restored)[3:], TestTgInterchange.semantics(song)[3:])

    def test_gp_raw_byte_one_zero_and_invalid_before_publication(self):
        for version in (3, 4, 5):
            for raw, expected in (((1, 0), 64), ((0, 1), 64), ((0, 0), None)):
                with self.subTest(version=version, raw=raw):
                    gp = gpimport._read_native_gp(self.gp_bytes(version, raw_stroke=raw))
                    song = gpimport._native_gp_song(gp, 'Raw strokes')
                    stroke = song['score']['patterns']['m1']['beats'][0].get('stroke')
                    self.assertEqual(stroke['value'] if stroke else None, expected)
                    if stroke:
                        self.assertEqual(stroke['direction'], ('up' if version == 5 else 'down') if raw[0]
                                         else ('down' if version == 5 else 'up'))
            for raw in ((7, 0), (-1, 0), (4, 5)):
                with self.subTest(version=version, raw=raw), tempfile.TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    src = folder / f'in.gp{version}'
                    src.write_bytes(self.gp_bytes(version, raw_stroke=raw))
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaisesRegex(ValueError, 'stroke bytes'):
                            gpimport.import_gp(src, folder / 'song.yaml', folder / 'samples', native=True)
                    self.assertEqual(list(folder.iterdir()), [src])

    def test_gp5_shared_cohort_and_conflicts_gp3_pick_loss(self):
        for version in (4, 5):
            for pick in ('none', 'up', 'down'):
                gp = gpimport._read_native_gp(self.gp_bytes(version, direction='none', value=0, pick=pick))
                song = gpimport._native_gp_song(gp, 'Pick only')
                entry = song['score']['patterns']['m1']['beats'][0]
                self.assertNotIn('stroke', entry)
                self.assertEqual(entry.get('pick_stroke'), None if pick == 'none' else pick)
        for other in ('none', 'down'):
            gp = gpimport._read_native_gp(self.gp_bytes(5, other=other))
            song = gpimport._native_gp_song(gp, 'Shared')
            beats = song['score']['patterns']['m1']['beats']
            self.assertEqual(len(beats), 2)
            self.assertTrue(all(b['stroke'] == {'direction': 'down', 'value': 16} for b in beats))
            self.assertEqual(beats[1]['notes'], [])
        gp = gpimport._read_native_gp(self.gp_bytes(5, other='up'))
        with self.assertRaisesRegex(ValueError, 'conflicting shared beat stroke'):
            gpimport._native_gp_song(gp, 'Conflict')
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / 'conflict.gp5'
            src.write_bytes(self.gp_bytes(5, other='up'))
            with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                with self.assertRaisesRegex(ValueError, 'conflicting shared beat stroke'):
                    gpimport.import_gp(src, folder / 'song.yaml', folder / 'samples', native=True)
            self.assertEqual(list(folder.iterdir()), [src])
        # GP3's writer silently discards pick metadata; reject it in a model
        # preflight, rather than pretending it can be recovered from the bytes.
        gp = gpimport._read_native_gp(self.gp_bytes(3, pick='up'))
        self.assertEqual(gp.tracks[0].measures[0].voices[0].beats[0].effect.pickStroke, M.BeatStrokeDirection.none)
        gp.tracks[0].measures[0].voices[0].beats[0].effect.pickStroke = M.BeatStrokeDirection.up
        with self.assertRaisesRegex(ValueError, 'not representable in GP3'):
            gpimport._native_gp_song(gp, 'Lost pick')

    def test_tg_shared_metadata_defaults_and_refusals(self):
        import io
        import zipfile
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        root = ET.fromstring(TestTgInterchange.xml())
        beat = root.find('.//TGBeat')
        ET.SubElement(beat, 'stroke', direction='down', value='16')
        ET.SubElement(beat, 'pickStroke').text = 'up'
        voice = beat.findall('voice')[1]
        voice.set('empty', 'false')
        voice.find('duration').set('value', '16')
        song, _ = tgimport.read_tg(TestTgInterchange.archive(ET.tostring(root, encoding='unicode')))
        cohort = song['score']['patterns']['m1']['beats'][:2]
        self.assertTrue(all(b['stroke'] == {'direction': 'down', 'value': 16} and b['pick_stroke'] == 'up' for b in cohort))
        data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            written = ET.fromstring(archive.read('content.xml')).find('.//TGBeat')
        self.assertEqual(len(written.findall('stroke')), 1)
        self.assertEqual(len(written.findall('pickStroke')), 1)
        self.assertEqual(TestTgInterchange.semantics(tgimport.read_tg(data)[0]), TestTgInterchange.semantics(song))
        # Model accepts sparse/nullable shared metadata. Export resolves one
        # nonnull value across the cohort without mutating the authoring source.
        cohort[1]['stroke'], cohort[1]['pick_stroke'] = None, None
        sparse, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
        self.assertIsNone(cohort[1]['stroke'])
        self.assertEqual(TestTgInterchange.semantics(tgimport.read_tg(sparse)[0]),
                         TestTgInterchange.semantics(tgimport.read_tg(data)[0]))
        original = TestTgInterchange.xml()
        default = original.replace('<text>', '<stroke direction="none" value="0"/><text>', 1)
        plain, _ = tgimport.read_tg(TestTgInterchange.archive(default))
        self.assertNotIn('stroke', plain['score']['patterns']['m1']['beats'][0])
        for markup in ('<stroke direction="up" value="0"/>', '<stroke direction="down" value="128"/>',
                       '<stroke direction="none" value="16"/>', '<stroke direction="side" value="16"/>',
                       '<stroke direction="up" value="16">junk</stroke>', '<pickStroke>none</pickStroke>',
                       '<pickStroke extra="x">up</pickStroke>', '<pickStroke>up</pickStroke><pickStroke>down</pickStroke>'):
            with self.subTest(markup=markup), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                src = folder / 'in.tg'
                src.write_bytes(TestTgInterchange.archive(original.replace('<text>', markup + '<text>', 1)))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, folder / 'song.yaml', folder / 'samples')
                self.assertEqual(list(folder.iterdir()), [src])


@unittest.skipIf(guitarpro is None, 'PyGuitarPro not installed')
class TestWrittenVoiceInterchange(unittest.TestCase):
    kinds = ('same-pitch', 'staggered', 'stroke', 'tie', 'tie-boundary', 'repeat')

    @staticmethod
    def xml(kind):
        import xml.etree.ElementTree as ET
        from vulturetracker import tgimport
        root = ET.fromstring(TestTgInterchange.xml())
        song = root.find('TGSong')
        song.remove(song.findall('TGMeasureHeader')[1])
        header = song.find('TGMeasureHeader')
        header.find('tempo').text = '120'
        if kind == 'repeat':
            ET.SubElement(header, 'repeatClose').text = '1'
        track = song.find('TGTrack')
        track.find('offset').text = '0'
        for old in track.findall('TGMeasure'):
            track.remove(old)
        measure = ET.SubElement(track, 'TGMeasure')
        def beat(at, specs, stroke=False):
            b = ET.SubElement(measure, 'TGBeat')
            ET.SubElement(b, 'preciseStart').text = str(tgimport.QUARTER * (1 + at))
            if stroke:
                ET.SubElement(b, 'stroke', direction='down', value='16')
            for vi in (0, 1):
                spec = specs.get(vi)
                v = ET.SubElement(b, 'voice', empty='false' if spec else 'true')
                ET.SubElement(v, 'duration', value=str(spec[0] if spec else 4))
                if spec:
                    for string, fret, tied in spec[1]:
                        note = ET.SubElement(v, 'note', string=str(string), value=str(fret), velocity='95')
                        if tied:
                            note.set('tiedNote', 'true')
        primary = [(1, 5, False)] + ([(2, 3, False)] if kind == 'stroke' else [])
        beat(0, {0: (1 if kind == 'tie-boundary' else 4, primary),
                 **({1: (16, [(1, 5, False)])} if kind != 'staggered' else {1: (8, [])})},  # TG closes voice holes on opening
             stroke=kind == 'stroke')
        if kind == 'staggered':
            beat(Fraction(1, 2), {1: (16, [(1, 5, False)])})
        if kind == 'tie':
            beat(1, {0: (4, [(1, 5, True)])})
        if kind == 'tie-boundary':
            ET.SubElement(song, 'TGMeasureHeader')
            measure = ET.SubElement(track, 'TGMeasure')
            beat(4, {0: (4, [(1, 5, True)]), 1: (16, [(1, 5, False)])})
        return ET.tostring(root, encoding='unicode')

    @staticmethod
    def gp_bytes(kind):
        import io
        song = harmonic_tab([None], fret=5, tuning=64)
        song.tempo = 120
        track = song.tracks[0]
        track.channel.volume = 128
        track.strings = [M.GuitarString(1, 64), M.GuitarString(2, 59)]
        measure = track.measures[0]
        first = measure.voices[0].beats[0]
        if kind == 'repeat':
            song.measureHeaders[0].repeatClose = 1
        if kind == 'stroke':
            first.effect.stroke = M.BeatStroke(M.BeatStrokeDirection.down, 16)
            first.notes.append(M.Note(first, string=2, value=3, velocity=95, type=M.NoteType.normal))
        voice = measure.voices[1]
        if kind == 'staggered':
            voice.beats.append(M.Beat(voice, start=960, duration=M.Duration(value=8), status=M.BeatStatus.rest))
        second = M.Beat(voice, start=1440 if kind == 'staggered' else 960,
                        duration=M.Duration(value=16), status=M.BeatStatus.normal)
        second.notes.append(M.Note(second, string=1, value=5, velocity=95, type=M.NoteType.normal))
        voice.beats.append(second)
        if kind == 'tie':
            voice = measure.voices[0]
            continuation = M.Beat(voice, start=1920, duration=M.Duration(value=4), status=M.BeatStatus.normal)
            continuation.notes.append(M.Note(continuation, string=1, value=5, velocity=95, type=M.NoteType.tie))
            voice.beats.append(continuation)
        if kind == 'tie-boundary':
            first.duration = M.Duration(value=1)
            header = M.MeasureHeader(number=2, start=4800)
            song.measureHeaders.append(header)
            measure = M.Measure(track, header)
            track.measures.append(measure)
            for vi, value in ((0, 4), (1, 16)):
                voice = measure.voices[vi]
                beat = M.Beat(voice, start=4800, duration=M.Duration(value=value), status=M.BeatStatus.normal)
                beat.notes.append(M.Note(beat, string=1, value=5, velocity=95,
                                         type=M.NoteType.tie if vi == 0 else M.NoteType.normal))
                voice.beats.append(beat)
        out = io.BytesIO()
        guitarpro.write(song, out, version=(5, 1, 0))
        return out.getvalue()

    @staticmethod
    def plan(song):
        from vulturetracker import tgimport, tablature
        raw = tgimport._raw(song)
        repeated = tablature.repeat_projection(song, raw, 48000)
        return repeated.plan if repeated is not None else tablature.playback_plan(song, raw, 48000)

    def test_tg_gp5_two_voice_roundtrip_identity_order_and_gates(self):
        from vulturetracker import tgimport
        for kind in self.kinds:
            for source in ('tg', 'gp5'):
                with self.subTest(kind=kind, source=source):
                    if source == 'tg':
                        song = tgimport.read_tg(TestTgInterchange.archive(self.xml(kind)))[0]
                    else:
                        parsed = gpimport._read_native_gp(self.gp_bytes(kind))
                        song = gpimport._native_gp_song(parsed, 'Two voices')
                    plan = self.plan(song)
                    attacks = [e for e in plan['events'] if e['type'] == 'note_on']
                    releases = {e['id']: Fraction(*e['at']) for e in plan['events'] if e['type'] == 'note_off'}
                    self.assertEqual(len(attacks), 4 if kind == 'repeat' else 3 if kind in ('stroke', 'tie-boundary') else 2)
                    self.assertEqual(len({e['id'] for e in attacks}), len(attacks))
                    same_parent = [e for e in attacks if e['ch'] == 0]
                    self.assertTrue(all(e.get('context') and e['context_open'] and e['context_close'] for e in same_parent))
                    self.assertEqual(len({e['context'] for e in same_parent}), len(same_parent))
                    self.assertEqual([e['voice'] for e in same_parent],
                                     [0, 1, 1] if kind == 'tie-boundary' else [0, 1] * (2 if kind == 'repeat' else 1))
                    first, second = same_parent[:2]
                    self.assertEqual(releases[first['id']], 5 if kind == 'tie-boundary' else 2 if kind == 'tie' else 1)
                    self.assertEqual(releases[second['id']], Fraction(3, 4) if kind == 'staggered' else Fraction(1, 4))
                    self.assertEqual(Fraction(*second['at']), Fraction(1, 2) if kind == 'staggered'
                                     else Fraction(1, 120) if kind == 'stroke' else 0)
                    data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                    restored = tgimport.read_tg(data)[0]
                    musical = lambda p: [(e['type'], e['at'], e['voice'], e['ch'], e['pitch'], e.get('velocity'),
                                           e.get('context'), e.get('context_open'), e.get('context_close'))
                                          for e in p['events'] if e['type'] in ('note_on', 'note_off')]
                    self.assertEqual(musical(self.plan(restored)), musical(plan))
                    self.assertEqual(len(restored['score']['ties']), len(song['score']['ties']))


class TestLyricsInterchange(unittest.TestCase):
    @staticmethod
    def xml(text='', start=1):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(TestTgInterchange.xml())
        lyric = root.find('.//TGLyric')
        lyric.set('from', str(start))
        lyric.text = text
        return ET.tostring(root, encoding='unicode').replace('\r', '&#13;')

    @staticmethod
    def gp_song(text='', start=1):
        song = harmonic_tab([None], fret=5, tuning=64)
        # Neutral mixer is required for the existing strict native TG exporter.
        song.tracks[0].channel.volume = 128
        song.lyrics.trackChoice = 1
        song.lyrics.lines[0].lyrics = text
        song.lyrics.lines[0].startingMeasure = start
        return song

    @staticmethod
    def lyrics(song, track='t1'):
        return song['score']['tracks'][track].get('lyrics', dict(from_measure=1, text=''))

    @classmethod
    def tg_cases(cls):
        # The four cases already qualified against installed TG 2.1.0.
        for name, text, start in (
                ('plain', '', 1),
                ('spaces', ' leading  blanks hy-phen + _ [literal] trailing  ', 1),
                ('crlf', 'one\r\ntwo\nthree\rfour', 2),
                ('dormant', 'beyond end', 3)):
            yield 'tg-' + name + '.tg', TestTgInterchange.archive(cls.xml(text, start)), dict(from_measure=start, text=text)

    @classmethod
    def gp_cases(cls):
        # The six existing source cases include two deliberate TG-loss cases.
        for version in (4, 5):
            for variant in ('plain', 'first', 'extra'):
                text = '' if variant == 'plain' else 'one  two\r\nhy-phen'
                song = cls.gp_song(text)
                if variant == 'extra':
                    song.lyrics.lines[1].lyrics = 'second GP line retained only in source'
                    song.lyrics.lines[1].startingMeasure = 2
                yield (f'gp{version}-{variant}.gp{version}', TestFadeInterchange.gp_bytes(version, song=song),
                       dict(from_measure=1, text=text), variant == 'extra')

    def test_tg_exact_text_start_roundtrip_and_unchanged_native_events(self):
        from vulturetracker import tgimport, tablature
        import io
        import zipfile
        import xml.etree.ElementTree as ET
        baseline = tgimport.read_tg(TestTgInterchange.archive(self.xml()))[0]
        events = tablature.playback_plan(baseline, tgimport._raw(baseline))['events']
        cases = list(self.tg_cases())
        for text, start in (('', 3), ('\t café 🎵 <&> \u00a0\u2028', 2147483647), ('🎵' * 65536, 1)):
            cases.append(('extended', TestTgInterchange.archive(self.xml(text, start)), dict(from_measure=start, text=text)))
        for name, source, expected in cases:
            with self.subTest(case=name, start=expected['from_measure']):
                song = tgimport.read_tg(source)[0]
                self.assertEqual(self.lyrics(song), expected)
                self.assertEqual(tablature.playback_plan(song, tgimport._raw(song))['events'], events)
                data, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                restored = tgimport.read_tg(data)[0]
                self.assertEqual(self.lyrics(restored), expected)
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    xml = archive.read('content.xml')
                self.assertNotIn(b'\r', xml)
                if '\r' in expected['text']:
                    self.assertIn(b'&#13;', xml)
                node = ET.fromstring(xml).find('.//TGLyric')
                self.assertEqual(node.text or '', expected['text'])
                self.assertEqual(int(node.get('from')), expected['from_measure'])

    def test_tg_invalid_lyrics_refuse_before_publication(self):
        from vulturetracker import tgimport
        valid = self.xml('raw')
        cases = [self.xml('', start) for start in (0, -1, 2147483648, 'no')]
        cases += [self.xml('x' * 65537), valid.replace('>raw</TGLyric>', '><text>raw</text></TGLyric>'),
                  valid.replace('<TGLyric ', '<TGLyric extra="1" '),
                  valid.replace('</TGLyric>', '</TGLyric><TGLyric from="1"/>')]
        for xml in cases:
            with self.subTest(xml=xml[:80]), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'invalid.tg'
                src.write_bytes(TestTgInterchange.archive(xml))
                with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                    with self.assertRaises(ValueError):
                        tgimport.import_tg(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples')
                self.assertEqual(list(Path(tmp).iterdir()), [src])

    def test_tg_export_refuses_xml_illegal_text_without_mutation(self):
        import copy
        from vulturetracker import tgimport
        song = tgimport.read_tg(TestTgInterchange.archive(self.xml()))[0]
        for char in ('\0', '\x0b', '\x1f', '\ud800', '\udfff', '\ufffe', '\uffff'):
            with self.subTest(codepoint=ord(char)):
                song['score']['tracks']['t1']['lyrics'] = dict(from_measure=1, text='before' + char + 'after')
                before = copy.deepcopy(song)
                with self.assertRaisesRegex(ValueError, 'lyrics text.*XML 1.0'):
                    tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                self.assertEqual(song, before)

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_first_line_ownership_and_empty_start_metadata(self):
        import copy
        from vulturetracker import tgimport, tablature
        baseline = gpimport._native_gp_song(gpimport._read_native_gp(
            TestFadeInterchange.gp_bytes(5, song=self.gp_song())), 'Lyrics')
        for name, data, expected, refused in self.gp_cases():
            with self.subTest(case=name):
                if refused:
                    with self.assertRaisesRegex(ValueError, 'lyrics line 2.*additional'):
                        gpimport._native_gp_song(gpimport._read_native_gp(data), 'Lyrics')
                    continue
                song = gpimport._native_gp_song(gpimport._read_native_gp(data), 'Lyrics')
                self.assertEqual(self.lyrics(song), expected)
                self.assertEqual(tablature.playback_plan(song, tgimport._raw(song))['events'],
                                 tablature.playback_plan(baseline, tgimport._raw(baseline))['events'])
                exported, _ = tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})
                self.assertEqual(self.lyrics(tgimport.read_tg(exported)[0]), expected)
        for version in (4, 5):
            for text, start in (('', 3), ('dormant', 2147483647)):
                gp = self.gp_song(text, start)
                second = copy.deepcopy(gp.tracks[0])
                second.number = 2
                second.channel.channel = second.channel.effectChannel = 1
                gp.tracks.append(second)
                gp.lyrics.trackChoice = 2
                native = gpimport._native_gp_song(gpimport._read_native_gp(
                    TestFadeInterchange.gp_bytes(version, song=gp)), 'Lyrics')
                self.assertNotIn('lyrics', native['score']['tracks']['t1'])
                self.assertEqual(self.lyrics(native, 't2'), dict(from_measure=start, text=text))

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_unsupported_lyrics_refuse_before_publication(self):
        for version in (4, 5):
            for case in ('owner0', 'owner2', 'owner_negative', 'extra', 'extra_spaces',
                         'extra_start', 'unused_start', 'start0', 'start_negative', 'oversized'):
                song, error = self.gp_song('text'), 'lyrics'
                if case.startswith('owner'):
                    song.lyrics.trackChoice = {'owner0': 0, 'owner2': 2, 'owner_negative': -1}[case]
                elif case in ('extra', 'extra_spaces'):
                    song.lyrics.lines[4].lyrics = ' ' if case == 'extra_spaces' else 'another verse'
                    error = 'lyrics line 5'
                elif case == 'extra_start':
                    song.lyrics.lines[3].startingMeasure = 2
                    error = 'lyrics line 4.*metadata'
                elif case == 'unused_start':
                    song.lyrics.trackChoice = 0
                    song.lyrics.lines[0].lyrics = ''
                    song.lyrics.lines[0].startingMeasure = 2
                    error = 'lyrics line 1.*metadata'
                elif case.startswith('start'):
                    song.lyrics.lines[0].startingMeasure = 0 if case == 'start0' else -1
                else:
                    song.lyrics.lines[0].lyrics = 'x' * 65537
                with self.subTest(version=version, case=case), tempfile.TemporaryDirectory() as tmp:
                    src = Path(tmp) / f'invalid.gp{version}'
                    data = TestFadeInterchange.gp_bytes(version, song=song)
                    src.write_bytes(data)
                    with patch.object(gpimport, 'Placeholders', side_effect=AssertionError('unexpected output')):
                        with self.assertRaisesRegex(ValueError, error):
                            gpimport.import_gp(src, Path(tmp) / 'song.yaml', Path(tmp) / 'samples', native=True)
                    self.assertEqual(list(Path(tmp).iterdir()), [src])
                    self.assertEqual(src.read_bytes(), data)

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_gp_unused_empty_sentinels_and_xml_only_export_constraint(self):
        from vulturetracker import tgimport
        for version in (3, 4, 5):
            for start in (0, 1):
                gp = self.gp_song()
                gp.lyrics.trackChoice = 0
                for line in gp.lyrics.lines:
                    line.startingMeasure = start
                song = gpimport._native_gp_song(gpimport._read_native_gp(
                    TestFadeInterchange.gp_bytes(version, song=gp)), 'Empty')
                self.assertNotIn('lyrics', song['score']['tracks']['t1'])
        # GP/native text is not XML: retain a control character there, and
        # refuse specifically at the TG export boundary rather than stripping it.
        song = gpimport._native_gp_song(gpimport._read_native_gp(
            TestFadeInterchange.gp_bytes(5, song=self.gp_song('a\x0bb'))), 'Control')
        self.assertEqual(self.lyrics(song)['text'], 'a\x0bb')
        with self.assertRaisesRegex(ValueError, 'lyrics text.*XML 1.0'):
            tgimport.native_to_tg(song, tgimport._raw(song), channels={'t1': {'program': 25, 'bank': 0}})

    @unittest.skipIf(guitarpro is None, 'PyGuitarPro is optional')
    def test_real_saved_yaml_and_tg_output_retain_raw_lyrics(self):
        import yaml
        from vulturetracker import tgimport
        text = ' leading  café\r\nhy-phen + _ [literal]\tlast  '
        for kind in ('tg', 'gp4', 'gp5'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source, output, samples = folder / ('source.' + kind), folder / 'song.yaml', folder / 'samples'
                if kind == 'tg':
                    source.write_bytes(TestTgInterchange.archive(self.xml(text, 3)))
                    song, _ = tgimport.import_tg(source, output, samples)
                else:
                    source.write_bytes(TestFadeInterchange.gp_bytes(int(kind[-1]), song=self.gp_song(text, 3)))
                    song, _ = gpimport.import_gp(source, output, samples, native=True)
                written = yaml.safe_load(output.read_text(encoding='utf-8'))
                self.assertEqual(self.lyrics(written), dict(from_measure=3, text=text))
                self.assertEqual(written, song)
                self.assertTrue(list(samples.glob('*.wav')))
                data, _ = tgimport.native_to_tg(written, tgimport._raw(written),
                                                 channels={'t1': {'program': 25, 'bank': 0}})
                saved = folder / 'roundtrip.tg'
                saved.write_bytes(data)
                self.assertEqual(self.lyrics(tgimport.read_tg(saved.read_bytes())[0]), self.lyrics(written))


if __name__ == '__main__':
    unittest.main()
