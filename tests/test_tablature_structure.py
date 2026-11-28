"""Score structure, repeat expansion, tempo maps, clipboards, and cross-range edits."""
import copy
from fractions import Fraction
import json
import unittest

import yaml

from vulturetracker import tablature as tab
from vulturetracker.model import Cell, Pattern, Module, NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell
from tests import test_tablature_commands as _commands
from tests.test_tablature import beat, fixture, note, plan_fixture


class TestRepeatedBoundaryRelease(unittest.TestCase):
    def test_attack_or_song_start_is_safe_but_different_predecessor_still_refuses(self):
        for attack in ('score', 'raw', 'none', 'ambiguous'):
            song, raw = plan_fixture()
            song['orders'] = ['A', 'A']
            song['score']['order_ids'] = ['oa', 'oa2']
            song['score']['ties'] = []
            song['score']['patterns'] = {'A': {'row_step': [1, 12], 'beats': [
                beat('tail', [3, 1], [note('tail-n', 64, 1, 0)])]}}
            if attack == 'score':
                song['score']['patterns']['A']['beats'].insert(0, beat('head', [0, 1], [note('head-n', 67, 1, 3)]))
            elif attack == 'raw':
                raw[0].rows[0][0] = Cell(note=67, instrument=1)
                raw[0].rows[12][0] = Cell(note=NOTE_OFF)
            elif attack == 'ambiguous':
                song['orders'] = ['A', 'A', 'B', 'A']
                song['score']['order_ids'] = ['oa', 'oa2', 'ob', 'oa3']
                raw[1].rows[36][0] = Cell(note=55, instrument=1)
            before = copy.deepcopy((song, raw))
            with self.subTest(attack=attack):
                if attack == 'ambiguous':
                    with self.assertRaisesRegex(ValueError, 'occurrence-dependent boundary release'):
                        tab.project_score(song, raw)
                else:
                    projected = tab.project_score(song, raw)
                    self.assertEqual(projected.patterns[0].rows[0][0].note, NOTE_OFF if attack == 'none' else 67)
                    self.assertEqual(projected.patterns[0].rows[36][0].note, 64)
                self.assertEqual((song, raw), before)


class TestWholeBeatPaste(unittest.TestCase):
    def test_implicit_source_silence_matches_explicit_and_keeps_selection_exact(self):
        for cross in (False, True):
            from tools.tg_edit_oracle import clipboard_replace_song
            song = clipboard_replace_song('clipboard replace explicit source rest')
            if cross:
                for name in ('m1', 'm2'):
                    song['score']['patterns'][name]['beats'] = copy.deepcopy(
                        clipboard_replace_song('clipboard replace one voice over two')['score']['patterns']['m1']['beats'])
                song['score']['patterns']['m1']['beats'][3]['notes'] = []
                song['score']['patterns']['m2']['beats'][0]['notes'] = []
            raw = [Pattern(name, [[Cell() for _ in song['module']['channels']]
                                 for _ in range(spec['rows'])]) for name, spec in song['patterns'].items()]
            names = ['m1', 'm2'] if cross else ['m1']
            selection = []
            for i, name in enumerate(names):
                beats = song['score']['patterns'][name]['beats']
                ids = [b['id'] for b in beats if (Fraction(*b['at']) >= 2 if i == 0 and cross else
                       Fraction(*b['at']) <= (1 if cross else 2))]
                selection.append(dict(occurrence=song['score']['order_ids'][i], beats=ids))
            explicit = tab.capture_score_clipboard(song, selection=selection, raw_patterns=raw)
            implicit = copy.deepcopy(song)
            for entry, name in zip(selection, names):
                beats = implicit['score']['patterns'][name]['beats']
                beats[:] = [b for b in beats if b['notes']]
                entry['beats'] = [identity for identity in entry['beats'] if any(b['id'] == identity for b in beats)]
            before = copy.deepcopy(implicit)
            captured = tab.capture_score_clipboard(implicit, selection=selection, raw_patterns=raw, complete_silence=True)
            def musical(clip):
                return sorted((b['at'], b['voice'], b['written'], [(n['pitch']) for n in b['notes']])
                              for b in clip['beats'] + clip.get('implicit_rests', []))
            with self.subTest(cross=cross):
                self.assertEqual(musical(captured), musical(explicit))
                self.assertEqual(implicit, before)
                if not cross:
                    local = tab.capture_score_clipboard(implicit, 'm1', selection[0]['beats'], complete_silence=True)
                    self.assertEqual(musical(local), musical(explicit))
        song, raw = self.fixture()
        # Skipping an authored note is a sparse selection, not implicit silence.
        clip = tab.capture_score_clipboard(song, 'A', ['0b0', '0b2'], complete_silence=True)
        self.assertEqual(len(clip['beats']), 2)
        self.assertNotIn('implicit_rests', clip)

    def test_implicit_rests_follow_remapping_and_leave_span_copy_sparse(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['A']['beats']
        beats[:] = [b for b in beats if b['voice'] == 0 and b['at'] in ([0, 1], [2, 1])]
        beats[-1]['written']['value'] = 2
        clip = tab.capture_score_clipboard(song, 'A', ['0b0', '0b2'], complete_silence=True)
        before = copy.deepcopy((song, clip))
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 1, 0, clip, 'ob', across=True,
                                          mode='tg_replace', track_map={'guitar': 'guitar'}, voice_map={'0': 1})
        target = result['score']['patterns']['B']['beats']
        self.assertEqual(sorted((b['at'], b['voice']) for b in target if b['notes']), [([0, 1], 1), ([2, 1], 1)])
        sparse = dict(clip); sparse.pop('implicit_rests')
        self.assertEqual(tab.paste_score_clipboard(song, Module(patterns=raw), 1, 0, clip, 'ob', across=True, replace=True),
                         tab.paste_score_clipboard(song, Module(patterns=raw), 1, 0, sparse, 'ob', across=True, replace=True))
        invalid = copy.deepcopy(clip); invalid['implicit_rests'][0]['notes'] = [note('bad', 64, 1, 0)]
        with self.assertRaisesRegex(ValueError, 'implicit rests'):
            tab.paste_score_clipboard(song, Module(patterns=raw), 1, 0, invalid, 'ob', across=True, mode='tg_replace')
        self.assertEqual((song, clip), before)

    def fixture(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        for name in ('A', 'B'):
            song['score']['patterns'][name]['beats'] = [
                beat(f'{v}b{i}', [i, 1], [note(f'{v}n{i}', 64+i if v == 0 else 40+i,
                                               1 if v == 0 else 6, i)], voice=v)
                for i in range(4) for v in range(2)]
        song['score']['measures'] = [dict(id=name, meter=[4,4], **{
            'from': dict(occurrence=oid, at=[0,1]), 'to': dict(occurrence=oid, at=[4,1])})
            for name, oid in (('A','oa'),('B','ob'))]
        return song, raw

    def paste(self, song, raw, ids, row=0, **options):
        clip = tab.capture_score_clipboard(song, 'A', ids, 'oa')
        return tab.paste_score_clipboard(song, Module(patterns=raw), 1, row, clip, 'ob',
                                        across=True, mode='tg_replace', **options)

    def test_both_voices_whole_notes_metadata_and_exact_span_alternative(self):
        song, raw = self.fixture()
        source = song['score']['patterns']['A']['beats'][0]
        source['written']['value'] = 8
        source.update(text='Copied annotation', stem='up')
        song['score']['patterns']['B']['beats'] = [
            beat(f'{v}b{i}', [i,1], [note(f'{v}n{i}',64+i if v==0 else 40+i,1 if v==0 else 6,i)],2,voice=v)
            for i in (0,2) for v in range(2)]
        before = copy.deepcopy(song)
        result = self.paste(song, raw, ['0b0'])
        sounding = [b for b in result['score']['patterns']['B']['beats'] if b['notes']]
        self.assertEqual([(b['voice'],b['at']) for b in sounding],[(0,[2,1]),(1,[2,1]),(0,[0,1])])
        copied = next(b for b in sounding if b['at']==[0,1])
        self.assertEqual((copied['text'],copied['stem'],copied['written']['value']),('Copied annotation','up',8))
        self.assertEqual(song,before)
        clip = tab.capture_score_clipboard(song,'A',['0b0'],'oa')
        span = tab.paste_score_clipboard(song,Module(patterns=raw),1,0,clip,'ob',across=True,replace=True)
        self.assertTrue(any(b['voice']==1 and b['at']==[0,1] and b['notes'] for b in span['score']['patterns']['B']['beats']))
        self.assertTrue(any(b['voice']==0 and b['at']==[1,2] and b['notes'] for b in span['score']['patterns']['B']['beats']))

    def test_unequal_cohorts_advance_and_select_actual_new_attacks(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['A']['beats']
        beats[:] = [b for b in beats if b['voice']==0 or b['at'] in ([0,1],[2,1])]
        for b in beats:
            if b['voice']==1:b['written']['value']=2
        report = {}
        result = self.paste(song,raw,['0b0','1b0','0b1'],report=report)
        target = result['score']['patterns']['B']['beats']
        copied = [b for b in target if b['id'] in report['selection']['beats']]
        self.assertEqual([(b['voice'],b['at']) for b in copied],[(0,[0,1]),(1,[0,1]),(0,[2,1])])
        self.assertFalse(any(b['notes'] and b['voice']==1 and b['at']==[2,1] for b in target))
        self.assertEqual(report['selection']['at'],[0,1])

    def test_implicit_destination_rests_ties_and_atomic_safety(self):
        song,raw=self.fixture()
        song['score']['patterns']['B']['beats']=[]
        report={};result=self.paste(song,raw,['0b0'],report=report)
        self.assertEqual(len([b for b in result['score']['patterns']['B']['beats'] if b['notes']]),1)
        self.assertEqual(len(report['selection']['beats']),1)
        for failure in ('overflow','approved','shared','bad tie'):
            source,raw=self.fixture(); options={}; row=0
            if failure=='overflow':source['score']['patterns']['A']['beats']=[beat('whole',[0,1],[note('wn',64,1,0)],1)];row=36
            if failure=='approved':source['patterns']['B']['approved']=True
            if failure=='shared':source['orders'].append('B');source['score']['order_ids'].append('ob2')
            ids=['whole'] if failure=='overflow' else ['0b0']
            clip=tab.capture_score_clipboard(source,'A',ids,'oa')
            if failure=='bad tie':clip['ties']=[{'from':'0n0','to':'missing'}]
            before=copy.deepcopy(source)
            with self.subTest(failure=failure),self.assertRaises(ValueError):
                tab.paste_score_clipboard(source,Module(patterns=raw),1,row,clip,'ob',across=True,mode='tg_replace')
            self.assertEqual(source,before)

    def test_internal_ties_and_next_available_destination(self):
        song,raw=self.fixture()
        source=song['score']['patterns']['A']['beats']
        tail=next(b for b in source if b['id']=='0b1')['notes'][0]
        tail.update(pitch=64,fret=0)
        song['score']['ties']=[{'from':dict(occurrence='oa',note='0n0'),'to':dict(occurrence='oa',note='0n1')}]
        report={};result=self.paste(song,raw,['0b0','0b1'],row=13,report=report)
        self.assertEqual(report['selection']['at'],[2,1])
        copied=[t for t in result['score']['ties'] if t['from']['occurrence']=='ob']
        self.assertEqual(len(copied),1)
        self.assertEqual((copied[0]['from']['note'],copied[0]['to']['note']),('copy_0n0','copy_0n1'))
        self.assertEqual(len(result['score']['ties']),2)


class TestMatrixEntry(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns']['A']['beats'] = [beat('rest', [0, 1], [], 1)]
        song['score']['patterns']['B']['beats'] = []
        return song, raw

    def entry(self, song, raw, at, value=4, **options):
        return tab.score_command(song, raw, dict(action='matrix_entry', occurrence='oa', track='guitar',
            voice=0, at=at, pitch=67, written=dict(value=value), **options))

    def test_free_anchor_shrink_growth_and_original_cohort_audition(self):
        song,raw=self.fixture()
        candidate,result=self.entry(song,raw,[27,10],free=True,fit=True)
        placed=next(b for b in candidate['score']['patterns']['A']['beats'] if b['notes'])
        self.assertEqual((placed['at'],placed['written']['value']),([0,1],4))
        self.assertEqual([n['pitch'] for n in result['audition']],[67])
        song['score']['patterns']['A']['beats']=[beat('chord',[0,1],[dict(note('n',64,1,0),velocity=0)]),
            beat('peer',[0,1],[dict(note('p',59,2,0),velocity=63)],2,voice=1),
            beat('next',[1,1],[note('nextn',65,1,1)])]
        candidate,result=self.entry(song,raw,[7,10],value=8,free=True)
        chord=next(b for b in candidate['score']['patterns']['A']['beats'] if b['id']=='chord')
        self.assertEqual([n['pitch'] for n in chord['notes']],[64,67]);self.assertEqual(chord['at'],[0,1])
        self.assertEqual(sorted(n['pitch'] for n in result['audition']),[59,64,67])
        self.assertEqual(next(n['velocity'] for n in result['audition'] if n['pitch']==64),0)
        normal,report=self.entry(song,raw,[7,10],value=8)
        self.assertEqual(sorted(n['pitch'] for n in report['audition']),[59,64])
        self.assertEqual(report['selection']['at'],[1,2])
        before=copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError,'overlaps'):
            self.entry(song,raw,[7,10],value=2,free=True,fit=True)
        self.assertEqual(song,before)
        song,raw=self.fixture();song['score']['patterns']['A']['beats']=[beat('last',[3,1],[])]
        candidate,result=self.entry(song,raw,[37,10],value=2,free=True)
        self.assertEqual(candidate['patterns']['A']['rows'],60)
        self.assertEqual(result['selection']['at'],[3,1])

    def test_free_gap_and_absent_voice_audition_are_immutable(self):
        song,raw=self.fixture();song['score']['patterns']['A']['beats']=[]
        before=copy.deepcopy(song)
        candidate,result=self.entry(song,raw,[27,10],free=True)
        self.assertEqual(candidate,before);self.assertEqual(result['matrix'],'absent_voice')
        self.assertEqual(result['audition'],[dict(pitch=67,instrument=1)])
        candidate,result=tab.score_command(song,raw,dict(action='matrix_entry',occurrence='oa',track='guitar',
            voice=1,at=[0,1],pitch=67,written=dict(value=4)))
        self.assertEqual(candidate,before);self.assertEqual(result['audition'][0]['pitch'],67)

    def test_rest_duration_cells_dots_triplets_and_implicit_silence(self):
        for authored in (True, False):
            for written, click, expected, duration in (
                    (dict(value=4), [27,10], [2,1], Fraction(1)),
                    (dict(value=8), [17,10], [3,2], Fraction(1,2)),
                    (dict(value=4,dots=1), [27,10], [3,2], Fraction(3,2)),
                    (dict(value=4,dots=1), [37,10], [3,1], Fraction(1)),
                    (dict(value=8,tuplet=[3,2]), [17,10], [5,3], Fraction(1,3))):
                with self.subTest(authored=authored, written=written, click=click):
                    song, raw = self.fixture()
                    if not authored: song['score']['patterns']['A']['beats'] = []
                    before = copy.deepcopy((song, raw))
                    candidate, report = tab.score_command(song, raw, dict(action='matrix_entry', occurrence='oa',
                        track='guitar', voice=0, at=click, pitch=67, written=written))
                    placed = next(b for b in candidate['score']['patterns']['A']['beats'] if b['notes'])
                    self.assertEqual(placed['at'], expected)
                    self.assertEqual(tab.duration_quarters(placed['written']), duration)
                    self.assertEqual(placed['notes'][0]['fret'], 3)
                    self.assertEqual(report['selection']['at'], expected)
                    self.assertEqual((song, raw), before)

    def test_chord_resize_retarget_toggle_capo_and_absent_voice(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['A']['beats'] = [
            beat('chord',[0,1],[note('e',64,1,0),note('b',59,2,0)]),
            beat('next',[1,1],[note('nextn',65,1,1)]), beat('rest',[2,1],[],2)]
        for value, at, chord_duration in ((4,[0,1],1),(8,[1,2],Fraction(1,2))):
            result, report = self.entry(song,raw,[7,10],value)
            chord = next(b for b in result['score']['patterns']['A']['beats'] if b['id']=='chord')
            self.assertEqual(tab.duration_quarters(chord['written']),chord_duration)
            self.assertEqual(report['selection']['at'],at)
            added = next(n for b in result['score']['patterns']['A']['beats'] for n in b['notes'] if n['id']=='matrix_note')
            self.assertEqual((added['string'],added['fret']),(3,12))
            self.assertEqual(next(b for b in result['score']['patterns']['A']['beats'] if b['id']=='next'),beats[1])
        with self.assertRaisesRegex(ValueError,'overlaps sounding'):
            self.entry(song,raw,[7,10],2)
        fitted, report = self.entry(song,raw,[7,10],2,fit=True)
        self.assertEqual(next(b for b in fitted['score']['patterns']['A']['beats'] if b['id']=='next')['at'],[2,1])
        self.assertEqual(report['selection']['at'],[0,1])
        song, raw = self.fixture()
        song['score']['patterns']['A']['beats'].append(beat('lower',[0,1],[note('peer',67,1,3)],voice=1))
        deleted, report = self.entry(song,raw,[7,10])
        self.assertEqual(report['matrix'],'deleted')
        self.assertEqual(report['selection']['voice'],1)
        self.assertFalse(next(b for b in deleted['score']['patterns']['A']['beats'] if b['id']=='lower')['notes'])
        song,raw=self.fixture();song['score']['tracks']['guitar']['capo']=2
        result,_=self.entry(song,raw,[27,10])
        self.assertEqual(next(b for b in result['score']['patterns']['A']['beats'] if b['notes'])['notes'][0]['fret'],1)
        absent, report=tab.score_command(song,raw,dict(action='matrix_entry',occurrence='oa',track='guitar',voice=1,
            at=[27,10],pitch=67,written=dict(value=4)))
        self.assertEqual(absent,song);self.assertEqual(report['matrix'],'absent_voice')

    def test_atomic_peer_collision_annotations_fret_and_ties(self):
        for case in ('peer','annotation','fret','tie','approved','outside'):
            with self.subTest(case=case):
                song,raw=self.fixture();beats=song['score']['patterns']['A']['beats'];at=[12,10];value=4
                if case=='peer':beats.append(beat('peer',[1,1],[note('p',66,1,2)],voice=1))
                if case=='annotation':beats[0]['text']='Keep this rest annotation'
                if case=='fret':song['score']['tracks']['guitar']['max_fret']=2
                if case=='approved':song['patterns']['A']['approved']=True
                if case=='outside':at=[4,1]
                if case=='tie':
                    beats[:]=[beat('one',[0,1],[note('n1',64,1,0)]),beat('two',[1,1],[note('n2',64,1,0)])]
                    song['score']['ties']=[{'from':dict(occurrence='oa',note='n1'),'to':dict(occurrence='oa',note='n2')}]
                    at=[7,10];value=8
                before=copy.deepcopy((song,raw))
                with self.assertRaises(ValueError):self.entry(song,raw,at,value)
                self.assertEqual((song,raw),before)


class TestPortableScoreClipboard(unittest.TestCase):
    def destination(self, source, *, tuning=None, capo=0, max_fret=29, percussion=False):
        song = copy.deepcopy(source)
        song['samples'] = {2: {'file': 'destination.wav'}}
        track = dict(tuning=tuning or [62, 57, 53, 48, 43, 38], capo=capo, max_fret=max_fret,
                     channels=list(range(len(tuning or [62, 57, 53, 48, 43, 38]))), instrument=2)
        if percussion:
            track['midi'] = {'bank': 128, 'program': 0}
        song['score']['tracks'] = {'part': track}
        song['score']['ties'] = []
        for spec in song['score']['patterns'].values():
            spec['beats'] = []
        raw = [Pattern(name, [[Cell() for _ in range(7)] for _ in range(48)]) for name in ('A', 'B')]
        return song, raw

    def test_cross_song_pitch_capo_grace_destination_routing_and_portable_json(self):
        source, _ = fixture()
        original = source['score']['patterns']['A']['beats'][1]['notes'][0]
        original.update(instrument=1, channel=0, grace=dict(fret=1, value=16, velocity=70,
                                                         transition='none', on_beat=False, dead=False))
        clip = json.loads(json.dumps(tab.capture_score_clipboard(source, 'A', ['t1', 't2', 't3'])))
        song, raw = self.destination(source, capo=1)
        before = copy.deepcopy((source, song, clip, raw))
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa',
                                          track_map={'guitar': 'part'})
        notes = [b['notes'][0] for b in result['score']['patterns']['A']['beats']]
        self.assertEqual([n['pitch'] for n in notes], [64, 65, 67])
        self.assertEqual([(n['string'], n['fret']) for n in notes], [(1, 1), (1, 2), (1, 4)])
        self.assertEqual(notes[0]['grace']['fret'], 2)
        self.assertTrue(all('instrument' not in n and 'channel' not in n for n in notes))
        plan = tab.playback_plan(result, raw)
        self.assertTrue(all(n['instrument'] == 2 for n in plan['events'] if n['type'] == 'note_on'))
        self.assertEqual((source, song, clip, raw), before)

    def test_cross_track_ties_voices_and_boundary_split(self):
        source, source_raw = fixture()
        clip = tab.capture_score_clipboard(source, selection=[dict(occurrence='oa', beats=['tail']),
            dict(occurrence='ob', beats=['head'])], raw_patterns=source_raw)
        song, raw = self.destination(source, tuning=[40], capo=2)
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 45, clip, 'oa', across=True,
                                          track_map={'guitar': 'part'})
        notes = [n for p in result['score']['patterns'].values() for b in p['beats'] for n in b['notes']]
        self.assertEqual(len(notes), 3)
        self.assertTrue(all((n['pitch'], n['string'], n['fret']) == (64, 1, 22) for n in notes))
        self.assertEqual(len(result['score']['ties']), 2)
        self.assertEqual(sum(e['type'] == 'note_on' for e in tab.playback_plan(result, raw)['events']), 1)

    def test_both_voices_allocate_distinct_destination_strings(self):
        source, _ = fixture()
        source['score']['patterns']['A']['beats'].append(beat('peer', [0, 1], [note('peer_n', 40, 6, 0)], voice=1))
        clip = tab.capture_score_clipboard(source, 'A', ['chord', 'peer'])
        song, raw = self.destination(source)
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa',
                                          track_map={'guitar': 'part'})
        beats = result['score']['patterns']['A']['beats']
        self.assertEqual({b['voice'] for b in beats}, {0, 1})
        self.assertEqual(len({n['string'] for b in beats for n in b['notes']}), 4)
        self.assertEqual(sorted(n['pitch'] for b in beats for n in b['notes']), [40, 60, 64, 67])
        tab.project_score(result, raw)

    def test_impossible_pitch_chord_and_kind_refuse_without_mutation(self):
        source, _ = fixture()
        clip = tab.capture_score_clipboard(source, 'A', ['chord'])
        for tuning, top, percussion in (([40], 29, False), ([90], 4, False), ([0] * 6, 29, True)):
            song, raw = self.destination(source, tuning=tuning, max_fret=top, percussion=percussion)
            before = copy.deepcopy((song, raw, clip))
            with self.assertRaisesRegex(ValueError, 'cannot place|pitched/percussion'):
                tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map={'guitar': 'part'})
            self.assertEqual((song, raw, clip), before)

    def test_percussion_preserves_keys_and_uses_destination_instrument(self):
        source, _ = fixture()
        source['score']['tracks']['guitar'].update(tuning=[0] * 6, midi={'bank': 128, 'program': 0})
        source['score']['patterns']['A']['beats'] = [beat('drums', [0, 1], [
            dict(note('kick', 36, 1, 36), instrument=1, channel=0), note('hat', 42, 2, 42)])]
        source['score']['patterns']['B']['beats'] = []; source['score']['ties'] = []
        clip = tab.capture_score_clipboard(source, 'A', ['drums'])
        song, raw = self.destination(source, tuning=[0, 0], percussion=True)
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map={'guitar': 'part'})
        notes = result['score']['patterns']['A']['beats'][0]['notes']
        self.assertEqual([n['pitch'] for n in notes], [36, 42])
        self.assertTrue(all('channel' not in n and 'instrument' not in n for n in notes))
        self.assertEqual({n['string'] for n in notes}, {1, 2})

    def test_legacy_same_track_retains_explicit_routing_and_metadata(self):
        song, raw = fixture()
        song['score']['patterns']['A']['beats'][1]['notes'][0].update(channel=0, instrument=1)
        clip = tab.capture_score_clipboard(song, 'A', ['t1'])
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 1, 12, clip, 'ob')
        pasted = result['score']['patterns']['B']['beats'][-1]['notes'][0]
        self.assertEqual((pasted['channel'], pasted['instrument']), (0, 1))
        self.assertEqual(pasted['pitch'], 64)

    def test_mapping_requires_complete_unambiguous_portable_metadata(self):
        source, _ = fixture()
        clip = tab.capture_score_clipboard(source, 'A', ['chord'])
        song, raw = self.destination(source)
        for mapping in ({}, {'guitar': 'missing'}, {'guitar': 'part', 'bass': 'part'}):
            with self.assertRaisesRegex(ValueError, 'track_map'):
                tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map=mapping)
        inconsistent = copy.deepcopy(clip)
        inconsistent['track_kinds']['guitar'] = 'percussion'
        with self.assertRaisesRegex(ValueError, 'kind and geometry disagree'):
            tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, inconsistent, 'oa', track_map={'guitar': 'part'})
        segment_clip = copy.deepcopy(clip)
        segment_clip.pop('track_kinds')  # Portable measure segments use track_specs as their kind authority.
        adapted = tab.remap_score_clipboard(song, segment_clip, {'guitar': 'part'})
        self.assertEqual(adapted['track_kinds'], {'part': 'pitched'})
        clip.pop('track_specs')
        with self.assertRaisesRegex(ValueError, 'copy the phrase again'):
            tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map={'guitar': 'part'})

    def test_trill_negative_capo_and_harmonic_pitch_are_preserved(self):
        source, _ = fixture()
        source['score']['patterns']['A']['beats'][1]['notes'][0].update(trill={'fret': 2, 'value': 16}, velocity=95)
        clip = tab.capture_score_clipboard(source, 'A', ['t1'])
        song, raw = self.destination(source, tuning=[64, 59, 55, 50, 45, 40], capo=-1)
        pasted = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map={'guitar': 'part'})
        n = pasted['score']['patterns']['A']['beats'][0]['notes'][0]
        self.assertEqual((n['pitch'], n['fret'], n['trill']['fret']), (64, 1, 3))
        source['score']['patterns']['A']['beats'] = [beat('harmonic', [0, 1], [
            dict(note('hn', 52, 6, 12), harmonic={'type': 'natural'}, velocity=95)])]
        source['score']['ties'] = []
        clip = tab.capture_score_clipboard(source, 'A', ['harmonic'])
        with self.assertRaisesRegex(ValueError, 'cannot place'):
            tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map={'guitar': 'part'})
        song['score']['tracks']['part']['tuning'][-1] = 41
        pasted = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 0, clip, 'oa', track_map={'guitar': 'part'})
        self.assertEqual(pasted['score']['patterns']['A']['beats'][0]['notes'][0]['fret'], 12)

    def test_swapping_track_names_does_not_remap_a_phrase_twice(self):
        source, _ = fixture()
        source['score']['patterns']['A']['beats'] = [beat('g', [0, 1], [note('gn', 52, 6, 12)]),
            beat('b', [1, 1], [note('bn', 48, 1, 8)], track='bass')]
        source['score']['ties'] = []
        clip = tab.capture_score_clipboard(source, 'A', ['g', 'b'])
        remapped = tab.remap_score_clipboard(source, clip, {'guitar': 'bass', 'bass': 'guitar'})
        self.assertEqual([b['track'] for b in remapped['beats']], ['bass', 'guitar'])
        self.assertEqual([b['notes'][0]['pitch'] for b in remapped['beats']], [52, 48])
        self.assertEqual([b['track'] for b in clip['beats']], ['guitar', 'bass'])


class TestCrossMeasureClipboard(unittest.TestCase):
    def fixture(self):
        song, raw = fixture()
        for name in ('C', 'D', 'E', 'F'):
            song['patterns'][name] = {'rows': 48, 'data': ''}
            song['orders'].append(name)
            song['score']['order_ids'].append('o' + name.lower())
            song['score']['patterns'][name] = {'row_step': [1, 12], 'beats': []}
            raw.append(Pattern(name, [[Cell() for _ in range(7)] for _ in range(48)]))
        return song, raw

    def capture(self, song, raw):
        return tab.capture_score_clipboard(song, selection=[
            dict(occurrence='oa', beats=['tail']), dict(occurrence='ob', beats=['head'])], raw_patterns=raw)

    def test_cross_pattern_tie_fresh_ids_twice_exact_timing_and_source(self):
        song, raw = self.fixture()
        clipboard = self.capture(song, raw)
        before = copy.deepcopy((song, raw, clipboard))
        self.assertEqual([b['at'] for b in clipboard['beats']], [[0, 1], [1, 2]])
        first = tab.paste_score_clipboard(song, tab.project_score(song, raw), 2, 42, clipboard, 'oc', across=True)
        second = tab.paste_score_clipboard(first, tab.project_score(first, raw), 3, 42, clipboard, 'od', across=True)
        result = tab.project_score(yaml.safe_load(yaml.safe_dump(second)), raw)
        self.assertEqual(result.patterns[2].rows[42][0].note, 64)
        self.assertIsNone(result.patterns[3].rows[0][0].note)
        self.assertEqual(result.patterns[3].rows[6][0].note, NOTE_OFF)
        self.assertEqual(result.patterns[3].rows[42][0].note, 64)
        self.assertIsNone(result.patterns[4].rows[0][0].note)
        self.assertEqual(result.patterns[4].rows[6][0].note, NOTE_OFF)
        self.assertEqual([e['from']['occurrence'] for e in second['score']['ties']], ['oa', 'oc', 'od'])
        self.assertEqual((song, raw, clipboard), before)
        self.assertEqual(first['patterns'], song['patterns'])
        self.assertEqual(result.patterns[0], tab.project_score(song, raw).patterns[0])

    def test_repeated_source_visits_duplicate_local_ids_and_sparse_stroke(self):
        song, raw = self.fixture()
        raw[0].rows[0][1].effect = raw[0].rows[0][1].param = 0
        song['score']['ties'] = []
        song['orders'].insert(1, 'A'); song['score']['order_ids'].insert(1, 'oa2')
        first = song['score']['patterns']['A']['beats'][0]
        first.update(text='Keep this', stroke={'direction': 'up', 'value': 4})
        second = beat('lower', [0, 1], [note('low', 40, 6, 0)], voice=1)
        song['score']['patterns']['A']['beats'].append(second)
        clip = tab.capture_score_clipboard(song, selection=[dict(occurrence=o, beats=['chord', 'lower'])
            for o in ('oa', 'oa2')], raw_patterns=raw)
        self.assertEqual([b['at'] for b in clip['beats']], [[0, 1], [0, 1], [4, 1], [4, 1]])
        self.assertEqual(len({n['id'] for b in clip['beats'] for n in b['notes']}), 8)
        self.assertTrue(all(b['stroke'] == first['stroke'] for b in clip['beats']))
        self.assertEqual([b['text'] for b in clip['beats'] if 'text' in b], ['Keep this', 'Keep this'])
        pasted = tab.paste_score_clipboard(song, Module(patterns=raw), 2, 0, clip, 'oc', across=True)
        self.assertEqual(len(pasted['score']['patterns']['C']['beats']), 2)
        self.assertEqual(len(pasted['score']['patterns']['D']['beats']), 2)

    def test_cross_span_refusals_are_immutable_including_later_pattern(self):
        song, raw = self.fixture()
        clip = self.capture(song, raw)
        for case, message in [('shared', 'unique destination'), ('approved', 'approved'),
                              ('occupied', 'empty destination')]:
            with self.subTest(case=case):
                source = copy.deepcopy(song); row = 42; pi = 2; oid = 'oc'
                if case == 'shared':
                    source['orders'].append('D'); source['score']['order_ids'].append('od2')
                if case == 'approved': source['patterns']['D']['approved'] = True
                if case == 'occupied': source['score']['patterns']['D']['beats'] = [beat('rest', [0, 1], [])]
                if case == 'overflow': pi, oid = 5, 'of'
                if case == 'straddle': row = 45
                saved = copy.deepcopy((source, raw, clip))
                with self.assertRaisesRegex(ValueError, message):
                    tab.paste_score_clipboard(source, Module(patterns=raw), pi, row, clip, oid, across=True)
                self.assertEqual((source, raw, clip), saved)

    def test_legacy_shared_single_pattern_paste_stays_supported(self):
        song, raw = self.fixture()
        song['orders'].append('C'); song['score']['order_ids'].append('oc2')
        clip = tab.capture_score_clipboard(song, 'A', ['chord'])
        candidate = tab.paste_score_clipboard(song, tab.project_score(song, raw), 2, 0, clip, 'oc', across=True)
        self.assertEqual(tab.project_score(candidate, raw).patterns[2].rows[0][0].note, 64)
        self.assertEqual(candidate['orders'], song['orders'])

    def test_external_tie_and_malformed_range_payloads_refuse(self):
        song, raw = self.fixture()
        fragment = tab.capture_score_clipboard(song, selection=[dict(occurrence='oa', beats=['tail'])], raw_patterns=raw)
        self.assertEqual(fragment['ties'], [])
        clip = self.capture(song, raw)
        for value in (None, [], {'track': 'guitar', 'voice': []}, dict(clip['beats'][0], at=[-1, 1])):
            bad = dict(clip, beats=[value])
            with self.subTest(value=value), self.assertRaises(ValueError):
                tab.paste_score_clipboard(song, Module(patterns=raw), 2, 42, bad, 'oc', across=True)
        with self.assertRaisesRegex(ValueError, 'boolean'):
            tab.paste_score_clipboard(song, Module(patterns=raw), 2, 42, clip, 'oc', across=1)


class TestReplacementClipboard(unittest.TestCase):
    fixture = TestCrossMeasureClipboard.fixture
    capture = TestCrossMeasureClipboard.capture

    def test_replace_tied_phrase_twice_and_self_with_fresh_ids(self):
        song, raw = self.fixture()
        clip = self.capture(song, raw)
        saved = copy.deepcopy((song, raw, clip))
        first = tab.paste_score_clipboard(song, Module(patterns=raw), 0, 42, clip, 'oa', replace=True)
        second = tab.paste_score_clipboard(first, Module(patterns=raw), 0, 42, clip, 'oa', replace=True)
        self.assertEqual((song, raw, clip), saved)
        self.assertEqual(first['patterns'], song['patterns'])
        for name in ('A', 'B'):
            old = {n['id'] for b in first['score']['patterns'][name]['beats'] for n in b['notes']}
            new = [n['id'] for b in second['score']['patterns'][name]['beats'] if b['id'].startswith('copy_') for n in b['notes']]
            self.assertTrue(new and not old.intersection(new))
        self.assertEqual(len(second['score']['ties']), 1)
        self.assertEqual(tab.project_score(second, raw).patterns[0].rows[42][0].note, 64)
        self.assertEqual(tab.project_score(second, raw).patterns[1].rows[6][0].note, NOTE_OFF)

    def test_replace_clears_gaps_only_in_copied_lanes(self):
        song, raw = self.fixture()
        clip = tab.capture_score_clipboard(song, 'A', ['chord', 'rest'])
        destination = [beat('old0', [0, 1], [note('oldn', 64, 1, 0)]),
                       beat('gap', [1, 1], []), beat('old2', [2, 1], []),
                       beat('lower', [0, 1], [note('low', 40, 6, 0)], voice=1),
                       beat('other', [0, 1], [note('bassn', 40, 1, 0)], track='bass'),
                       beat('outside', [3, 1], [])]
        song['score']['patterns']['C']['beats'] = destination
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 2, 0, clip, 'oc', replace=True)
        actual = result['score']['patterns']['C']['beats']
        self.assertEqual([b for b in actual if not b['id'].startswith('copy_')], destination[3:])
        self.assertEqual([b['at'] for b in actual if b['id'].startswith('copy_')], [[0, 1], [2, 1]])
        tab.project_score(result, raw)

    def test_replacement_refusals_are_atomic(self):
        song, raw = self.fixture()
        clip = self.capture(song, raw)
        for case, message in [('shared', 'unique destination'), ('approved', 'approved'),
                              ('stroke', 'retained voice shared'), ('flag', 'boolean')]:
            with self.subTest(case=case):
                source = copy.deepcopy(song); payload = copy.deepcopy(clip); pi, row, oid = 2, 42, 'oc'
                if case == 'partial': source['score']['patterns']['D']['beats'] = [beat('rest', [0, 1], [])]
                if case == 'tie':
                    pi, row, oid = 0, 42, 'oa'; payload['beats'] = payload['beats'][:1]; payload['ties'] = []
                if case == 'shared': source['orders'].append('D'); source['score']['order_ids'].append('od2')
                if case == 'approved': source['patterns']['D']['approved'] = True
                if case == 'stroke':
                    old = beat('old', [7, 2], [], value=8); old['stroke'] = {'direction': 'up', 'value': 4}
                    source['score']['patterns']['C']['beats'] = [old, beat('lower', [7, 2], [], value=8, voice=1)]
                saved = copy.deepcopy((source, raw, payload))
                with self.assertRaisesRegex(ValueError, message):
                    tab.paste_score_clipboard(source, Module(patterns=raw), pi, row, payload, oid,
                                              replace=1 if case == 'flag' else True)
                self.assertEqual((source, raw, payload), saved)


class TestSectionClipboard(unittest.TestCase):
    fixture = TestCrossMeasureClipboard.fixture

    @staticmethod
    def raw_for(song, raw):
        known = {p.name for p in raw}
        return raw + [Pattern(name, [[Cell() for _ in range(7)] for _ in range(spec['rows'])])
                      for name, spec in song['patterns'].items() if name not in known]

    def test_paste_at_song_end_adds_metered_bars_and_preserves_source(self):
        song, raw = self.fixture()
        song['score']['measures'] = [dict(id='final', meter=[4, 4], swing='eighth', **{
            'from': dict(occurrence='of', at=[0, 1]), 'to': dict(occurrence='of', at=[4, 1])})]
        clip = tab.capture_score_clipboard(song, 'A', ['chord', 'rest', 'tail'], 'oa')
        before = copy.deepcopy((song, raw, clip))
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 5, 48, clip, 'of', across=True)
        self.assertEqual(len(result['orders']), 7)
        final = result['orders'][-1]
        self.assertEqual(result['score']['measures'][-1]['meter'], [4, 4])
        self.assertEqual(result['score']['measures'][-1]['swing'], 'eighth')
        self.assertEqual([b['at'] for b in result['score']['patterns'][final]['beats']], [[0, 1], [2, 1], [7, 2]])
        tab.project_score(result, self.raw_for(result, raw))
        self.assertEqual((song, raw, clip), before)

    def test_cross_bar_note_splits_to_one_sounding_tied_chain(self):
        song, raw = self.fixture()
        clip = tab.capture_score_clipboard(song, 'A', ['chord'])
        before = copy.deepcopy((song, clip))
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 5, 45, clip, 'of', across=True)
        final = result['orders'][-1]
        left = result['score']['patterns']['F']['beats'][0]
        right = result['score']['patterns'][final]['beats'][0]
        self.assertEqual(tab.duration_quarters(left['written']), Fraction(1, 4))
        self.assertEqual(tab.duration_quarters(right['written']), Fraction(3, 4))
        self.assertEqual(len(result['score']['ties']), 4)  # original plus three chord continuations
        projected = tab.project_score(result, self.raw_for(result, raw))
        self.assertEqual(projected.patterns[5].rows[45][0].note, 64)
        self.assertIsNone(projected.patterns[-1].rows[0][0].note)
        self.assertEqual(projected.patterns[-1].rows[9][0].note, NOTE_OFF)
        self.assertEqual((song, clip), before)

    def test_replace_inside_sustain_keeps_both_exterior_fragments_and_peer(self):
        song, raw = self.fixture()
        sustained = beat('sustain', [0, 1], [note('held', 64, 1, 0)], value=1)
        peer = beat('peer', [0, 1], [note('low', 40, 6, 0)], value=1, voice=1)
        song['score']['patterns']['C']['beats'] = [sustained, peer]
        clip = tab.capture_score_clipboard(song, 'A', ['rest'])
        before = copy.deepcopy(song)
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 2, 12, clip, 'oc', replace=True)
        actual = result['score']['patterns']['C']['beats']
        sounding = sorted((Fraction(*b['at']), tab.duration_quarters(b['written'])) for b in actual
                          if b['notes'] and b.get('voice', 0) == 0)
        self.assertEqual(sounding, [(Fraction(0), Fraction(1)), (Fraction(2), Fraction(2))])
        self.assertIn(peer, actual)
        projected = tab.project_score(result, raw)
        self.assertEqual(projected.patterns[2].rows[12][0].note, NOTE_OFF)
        self.assertEqual(projected.patterns[2].rows[24][0].note, 64)
        self.assertEqual(song, before)

    def test_replace_rest_middle_has_distinct_ids_and_no_spurious_ties(self):
        song, raw = self.fixture()
        song['score']['patterns']['C']['beats'] = [beat('whole_rest', [0, 1], [], value=1)]
        clip = tab.capture_score_clipboard(song, 'A', ['chord'])
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 2, 12, clip, 'oc', replace=True)
        beats = result['score']['patterns']['C']['beats']
        self.assertEqual(len({b['id'] for b in beats}), len(beats))
        self.assertEqual(result['score']['ties'], song['score']['ties'])
        tab.project_score(result, raw)

    def test_copy_boundary_tie_independent_attack_and_replace_severs_only_cut_link(self):
        song, raw = self.fixture()
        before = copy.deepcopy(song)
        for pattern, bid, oid in [('A', 'tail', 'oa'), ('B', 'head', 'ob')]:
            clip = tab.capture_score_clipboard(song, pattern, [bid], oid)
            self.assertEqual(clip['ties'], [])
            pasted = tab.paste_score_clipboard(song, Module(patterns=raw), 2, 0, clip, 'oc', across=True)
            self.assertEqual(tab.project_score(pasted, raw).patterns[2].rows[0][0].note, 64)
        clip = tab.capture_score_clipboard(song, 'A', ['rest'])
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 1, 0, clip, 'ob', replace=True)
        self.assertEqual(result['score']['ties'], [])
        self.assertEqual(result['score']['patterns']['A'], song['score']['patterns']['A'])
        tab.project_score(result, raw)
        self.assertEqual(song, before)

    def test_late_raw_collision_after_extension_refuses_immutably(self):
        song, raw = self.fixture()
        raw[-1].rows[47][0].note = 67
        clip = tab.capture_score_clipboard(song, 'A', ['chord'])
        before = copy.deepcopy((song, raw, clip))
        with self.assertRaisesRegex(ValueError, 'raw'):
            tab.paste_score_clipboard(song, Module(patterns=raw), 5, 45, clip, 'of', across=True)
        self.assertEqual((song, raw, clip), before)

    def test_paste_splits_at_authored_bar_inside_backing_pattern(self):
        song, raw = self.fixture()
        song['score']['measures'] = [dict(id='half' + str(i), meter=[2, 4], **{
            'from': dict(occurrence='oc', at=[i * 2, 1]),
            'to': dict(occurrence='oc', at=[(i + 1) * 2, 1])}) for i in range(2)]
        clip = tab.capture_score_clipboard(song, 'A', ['chord'])
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 2, 21, clip, 'oc', across=True)
        parts = result['score']['patterns']['C']['beats']
        self.assertEqual([b['at'] for b in parts], [[7, 4], [2, 1]])
        self.assertEqual(len(result['score']['ties']), 4)
        tab.project_score(result, raw)

    def test_replacement_preserves_exterior_incoming_and_outgoing_ties(self):
        song, raw = self.fixture()
        song['score']['patterns']['C']['beats'] = [beat('head', [3, 1], [note('h', 64, 1, 0)])]
        song['score']['patterns']['D']['beats'] = [beat('body', [0, 1], [note('b', 64, 1, 0)], value=1)]
        song['score']['patterns']['E']['beats'] = [beat('tail', [0, 1], [note('t', 64, 1, 0)])]
        song['score']['ties'] += [
            {'from': dict(occurrence='oc', note='h'), 'to': dict(occurrence='od', note='b')},
            {'from': dict(occurrence='od', note='b'), 'to': dict(occurrence='oe', note='t')}]
        clip = tab.capture_score_clipboard(song, 'A', ['rest'])
        result = tab.paste_score_clipboard(song, Module(patterns=raw), 3, 12, clip, 'od', replace=True)
        self.assertEqual(len(result['score']['ties']), 3)
        projected = tab.project_score(result, raw)
        self.assertIsNone(projected.patterns[3].rows[0][0].note)
        self.assertEqual(projected.patterns[3].rows[12][0].note, NOTE_OFF)
        self.assertEqual(projected.patterns[3].rows[24][0].note, 64)
        self.assertIsNone(projected.patterns[4].rows[0][0].note)


class TestCrossRangeCommands(unittest.TestCase):
    def test_range_duration_fit_moves_following_notes_and_mixed_meter(self):
        song,raw,groups=self.fixture();song['score']['ties']=[]
        fitted,_=_commands.TestPlaceFitCommand().fixture()
        song['score']['patterns']['B']['beats']=copy.deepcopy(fitted['score']['patterns']['A']['beats'])
        song['score']['patterns']['A']['beats']=[beat('a',[0,1],[dict(note('a',64,1,0),velocity=95)],value=2)]
        groups=[dict(occurrence='oa',beats=['a']),dict(occurrence='ob',beats=['a'])]
        request=dict(action='set_duration',track='guitar',voice=0,selection=groups,fit='tg_duration',
                     written=dict(value=2,dots=0,tuplet=[1,1]))
        candidate,report=tab.score_command(song,raw,request)
        self.assertEqual(tab._beat(candidate['score'],'B','b')['at'],[2,1])
        self.assertEqual(tab._beat(candidate['score'],'B','c')['at'],[3,1])
        self.assertEqual(report['selection']['range'],groups)
        self.assertEqual(report['outcomes'],['unchanged','shifted'])
        self.assertEqual(tab._beat(candidate['score'],'B','b')['notes'],tab._beat(song['score'],'B','b')['notes'])
        # The next measure has a shorter boundary; no rebarring or pattern growth.
        song['score']['measures']=[dict(id='three',meter=[3,4],**{'from':dict(occurrence='ob',at=[0,1]),'to':dict(occurrence='ob',at=[3,1])})]
        # A valid bar exercises normal Fit; a short authored bar requires Free.
        song['score']['patterns']['B']['beats']=[beat('a',[0,1],[note('a',64,1,0)],value=2),beat('r',[2,1],[])]
        shorter,_=tab.score_command(song,raw,dict(request,written=dict(value=4,dots=1,tuplet=[1,1])))
        self.assertEqual(tab._beat(shorter['score'],'B','a')['written']['dots'],1)
        unchanged,report=tab.score_command(song,raw,dict(request,written=dict(value=1,dots=0,tuplet=[1,1])))
        self.assertEqual(tab._beat(unchanged['score'],'B','a'),tab._beat(song['score'],'B','a'))
        self.assertEqual(report['kept_durations'][0]['reason'],'bar_end')

    def test_range_duration_voice_spelling_noop_and_generated_rests(self):
        song,raw,groups=self.fixture();song['score']['ties']=[]
        before=copy.deepcopy((song,raw,groups))
        edit=dict(action='set_duration',track='guitar',voice=0,selection=groups,written=dict(value=8,dots=0,tuplet=[1,1]))
        short,report=tab.score_command(song,raw,edit)
        self.assertEqual(report['selection']['voice'],0)
        for original_group,returned_group in zip(groups,report['selection']['range']):
            self.assertTrue(set(original_group['beats']) <= set(returned_group['beats']))
        tab._score_range(short,raw,dict(edit,selection=report['selection']['range'],action='transpose'))
        self.assertEqual(tab._beat(short['score'],'A','lower'),tab._beat(song['score'],'A','lower'))
        for own in ('A','B'):
            for i in range(4):
                b=tab._beat(short['score'],own,f'b{i}')
                self.assertEqual(b['at'],[i,1]);self.assertEqual(b['written'],edit['written'])
                self.assertEqual(b['notes'],tab._beat(song['score'],own,f'b{i}')['notes'])
        again,_=tab.score_command(short,raw,edit);self.assertEqual(again,short)
        restored,_=tab.score_command(short,raw,dict(edit,written=dict(value=4,dots=0,tuplet=[1,1])))
        self.assertEqual(tab.project_score(restored,raw).patterns,tab.project_score(song,raw).patterns)
        # Dotted quarter triplet is exactly one quarter: ties survive spelling-only change.
        song['score']['ties']=self.fixture()[0]['score']['ties']
        spelling,_=tab.score_command(song,raw,dict(edit,written=dict(value=4,dots=1,tuplet=[3,2])))
        self.assertEqual(spelling['score']['ties'],song['score']['ties'])
        shorter,report=tab.score_command(song,raw,edit)
        self.assertEqual(shorter['score']['ties'],[])
        self.assertEqual(report['removed_ties'],song['score']['ties'])
        song['score']['ties']=[];self.assertEqual((song,raw,groups),before)

    def test_range_duration_fit_selected_rest_and_late_guards(self):
        song,raw,groups=self.fixture();song['score']['ties']=[]
        edit=dict(action='set_duration',track='guitar',voice=0,selection=groups,written=dict(value=2,dots=0,tuplet=[1,1]))
        for mode in ('overlap','fit-full','shared','approved','late-raw','selected-rest'):
            source,patterns=copy.deepcopy((song,raw));request=copy.deepcopy(edit)
            if mode=='fit-full':request['fit']='tg_duration'
            if mode=='shared':source['orders'].append('B');source['score']['order_ids'].append('again')
            if mode=='approved':source['patterns']['B']['approved']=True
            if mode=='late-raw':
                request['written']['value']=8;patterns[1].rows[6][0]=Cell(note=70,instrument=1)
            if mode=='selected-rest':
                for name in ('A','B'):
                    source['score']['patterns'][name]['beats'][1]['notes']=[]
            original=copy.deepcopy(source)
            with self.subTest(mode=mode):
                if mode in ('overlap','fit-full','selected-rest'):
                    candidate,report=tab.score_command(source,patterns,request)
                    if mode=='selected-rest':self.assertEqual(len(report['consumed_rests']),2)
                    else:self.assertEqual(candidate,source)
                else:
                    with self.assertRaises(ValueError):tab.score_command(source,patterns,request)
            self.assertEqual(source,original)
        # Untouched voice's tie crosses beyond selection; it does not block voice0.
        for name in ('B','C'):
            source_beat=copy.deepcopy(tab._beat(song['score'],'A','lower'));source_beat['at']=[3,1] if name=='B' else [0,1]
            song['score']['patterns'][name]['beats'].append(source_beat)
        groups[1]['beats'].append('lower')
        song['score']['ties']=[{'from':dict(occurrence='ob',note='low'),'to':dict(occurrence='oc',note='low')}]
        candidate,_=tab.score_command(song,raw,dict(edit,written=dict(value=8,dots=0,tuplet=[1,1])))
        self.assertEqual(candidate['score']['ties'],song['score']['ties'])

    def test_range_expression_reuses_local_exclusivity_and_noop(self):
        song,raw,groups=self.fixture()
        song['score']['patterns']['A']['beats'][0]['notes'][0]['velocity']=None
        song['score']['patterns']['A']['beats'][0]['notes'][0].pop('velocity')
        before=copy.deepcopy((song,raw,groups))
        def edit(source,changes):
            return tab.score_command(source,raw,dict(action='set_expression',track='guitar',selection=groups,changes=changes))
        candidate,report=edit(song,dict(velocity=63,ghost=True,staccato=True))
        self.assertEqual(report['selection']['range'],groups)
        self.assertNotIn('clipboard',report)
        for name in ('A','B'):
            for b in candidate['score']['patterns'][name]['beats']:
                if b['voice'] != 0:
                    self.assertEqual(b,tab._beat(song['score'],name,b['id']));continue
                for n in b['notes']:
                    self.assertEqual(n['velocity'],63);self.assertTrue(n['ghost']);self.assertTrue(n['staccato'])
                    self.assertNotIn('accent',n)
        self.assertEqual(candidate['score']['patterns']['C'],song['score']['patterns']['C'])
        self.assertEqual(candidate['score']['ties'],song['score']['ties'])
        again,_=edit(candidate,dict(velocity=63,ghost=True,staccato=True));self.assertEqual(again,candidate)
        muted,_=edit(candidate,dict(palm_mute=True,heavy_accent=True))
        self.assertTrue(all(n.get('palm_mute') and n.get('heavy_accent') and not n.get('staccato') and not n.get('ghost')
            for name in ('A','B') for b in muted['score']['patterns'][name]['beats'] if b['voice']==0 for n in b['notes']))
        cleared,_=edit(muted,dict(palm_mute=False,heavy_accent=False,velocity=None))
        self.assertTrue(all(not n.get('palm_mute') and not n.get('heavy_accent') and 'velocity' not in n
            for name in ('A','B') for b in cleared['score']['patterns'][name]['beats'] if b['voice']==0 for n in b['notes']))
        with self.assertRaisesRegex(ValueError,'choose one ghost'):edit(candidate,dict(ghost=True,accent=True))
        with self.assertRaisesRegex(ValueError,'not both'):edit(candidate,dict(staccato=True,palm_mute=True))
        with self.assertRaisesRegex(ValueError,'velocity'):edit(song,dict(velocity=128))
        with self.assertRaisesRegex(ValueError,'boolean'):edit(song,dict(dead=1))
        self.assertEqual((song,raw,groups),before)

    def test_range_expression_active_voice_peer_ties_and_empty_voice(self):
        song,raw,groups=self.fixture()
        original=copy.deepcopy(song)
        request=dict(action='set_expression',track='guitar',voice=1,selection=groups,changes=dict(velocity=47,ghost=True))
        result,report=tab.score_command(song,raw,request)
        self.assertEqual(report['selection']['range'],groups)
        for name,pattern in result['score']['patterns'].items():
            for b in pattern['beats']:
                if name=='A' and b['id']=='lower':
                    self.assertEqual(b['notes'][0],dict(tab._beat(song['score'],'A','lower')['notes'][0],velocity=47,ghost=True))
                else:self.assertEqual(b,tab._beat(song['score'],name,b['id']))
        # The untouched voice's incomplete outside tie must not block expression edits.
        song['score']['ties'].append({'from':dict(occurrence='ob',note='n3'),'to':dict(occurrence='oc',note='n0')})
        result,_=tab.score_command(song,raw,request)
        self.assertEqual(result['score']['ties'],song['score']['ties'])
        with self.assertRaisesRegex(ValueError,'complete ties'):
            tab.score_command(song,raw,dict(request,voice=0))
        # No note of voice1 in B: no-op, with its peer's expression untouched.
        result,_=tab.score_command(original,raw,dict(request,selection=[groups[1]]))
        self.assertEqual(result,original)
        with self.assertRaisesRegex(ValueError,'velocity'):
            tab.score_command(original,raw,dict(request,changes=dict(velocity=128,ghost=True)))
        self.assertEqual(original,self.fixture()[0])

    def test_range_expression_dead_replaces_existing_effects_and_guards(self):
        song,raw,groups=self.fixture()
        note=song['score']['patterns']['B']['beats'][1]['notes'][0]
        note['bend']=dict(points=[dict(position=0,value=0),dict(position=12,value=2)])
        request=dict(action='set_expression',track='guitar',selection=groups,changes=dict(dead=True))
        candidate,_=tab.score_command(song,raw,request)
        self.assertNotIn('bend',candidate['score']['patterns']['B']['beats'][1]['notes'][0])
        for mode in ('shared','approved','tie','raw'):
            source=copy.deepcopy(song);patterns=copy.deepcopy(raw)
            if mode=='shared':source['orders'].append('B');source['score']['order_ids'].append('again')
            if mode=='approved':source['patterns']['B']['approved']=True
            if mode=='tie':source['score']['ties'].append({'from':dict(occurrence='ob',note='n3'),'to':dict(occurrence='oc',note='n0')})
            if mode=='raw':patterns[1].rows[12][0]=Cell(note=70,instrument=1)
            before=copy.deepcopy((source,patterns))
            with self.subTest(mode=mode),self.assertRaises(ValueError):tab.score_command(source,patterns,request)
            self.assertEqual((source,patterns),before)

    def test_range_pitch_transpose_shift_routing_and_reversal(self):
        song, raw, groups = self.fixture()
        song['score']['patterns']['A']['beats'][-1]['notes'][0].update(string=3,fret=4)
        original = copy.deepcopy((song, raw, groups))
        request = dict(action='transpose', scope='selection', track='guitar', selection=groups, semitones=2)
        moved, report = tab.score_command(song, raw, request)
        self.assertEqual(report['selection']['range'], groups)
        for name in ('A', 'B'):
            for before, after in zip(song['score']['patterns'][name]['beats'], moved['score']['patterns'][name]['beats']):
                self.assertEqual([n['pitch']+2 for n in before['notes']], [n['pitch'] for n in after['notes']])
        self.assertEqual(moved['score']['patterns']['C'], song['score']['patterns']['C'])
        shift = dict(action='shift_strings', track='guitar', selection=groups, direction=1)
        alternate, report = tab.score_command(moved, raw, shift)
        self.assertEqual(tab.project_score(alternate, raw).patterns, tab.project_score(moved, raw).patterns)
        back, _ = tab.score_command(alternate, raw, dict(shift, direction=-1))
        for name in ('A','B'):
            for b, a in zip(moved['score']['patterns'][name]['beats'], back['score']['patterns'][name]['beats']):
                for n, actual in zip(b['notes'], a['notes']):
                    self.assertEqual((n['pitch'],n['string'],n['fret']), (actual['pitch'],actual['string'],actual['fret']))
        self.assertEqual((song, raw, groups), original)
        # The shared allocator may move a high note; its audio channel stays owned.
        high = song['score']['patterns']['A']['beats'][1]['notes'][0]
        high.update(pitch=87,string=2,fret=28,channel=5)
        moved, _ = tab.score_command(song, raw, dict(request, semitones=5))
        self.assertEqual(moved['score']['patterns']['A']['beats'][1]['notes'][0]['channel'], 5)

    def test_range_string_effect_frets_and_atomic_guards(self):
        song, raw, groups = self.fixture()
        song['score']['patterns']['A']['beats'][-1]['notes'][0].update(string=3,fret=4)
        n = song['score']['patterns']['B']['beats'][1]['notes'][0]
        n['trill'] = dict(fret=3, value=16)
        n['velocity'] = 95
        song['score']['patterns']['A']['beats'][1]['notes'][0]['grace'] = dict(fret=1,value=16,velocity=80,on_beat=True)
        request = dict(action='shift_strings',track='guitar',selection=groups,direction=1)
        moved, _ = tab.score_command(song,raw,request)
        self.assertEqual(moved['score']['patterns']['B']['beats'][1]['notes'][0]['trill']['fret'],8)
        self.assertEqual(moved['score']['patterns']['A']['beats'][1]['notes'][0]['grace']['fret'],6)
        for mode, message in [('shared','unique'),('approved','approved'),('tie','tie'),('edge','adjacent'),
                              ('harmonic','harmonic'),('collision','same string'),('overflow','fret'),('raw','raw')]:
            source = copy.deepcopy(song); patterns = copy.deepcopy(raw)
            with self.subTest(mode=mode):
                if mode=='shared': source['orders'].append('A'); source['score']['order_ids'].append('again')
                if mode=='approved': source['patterns']['B']['approved']=True
                if mode=='tie': source['score']['ties'].append({'from':dict(occurrence='ob',note='n3'),'to':dict(occurrence='oc',note='n0')})
                if mode=='edge': request2=dict(request,direction=-1)
                else: request2=request
                if mode=='harmonic':
                    target=source['score']['patterns']['B']['beats'][1]['notes'][0]
                    target.pop('trill');target.update(pitch=76,fret=12,harmonic=dict(type='natural',data=0))
                if mode=='overflow': source['score']['patterns']['B']['beats'][1]['notes'][0].update(pitch=93,fret=29)
                if mode=='collision':
                    # A retained voice starts before the selected range and sustains onto its target string.
                    source['score']['patterns']['A']['beats'][0]['notes'] = [note('n0', 59, 2, 0)]
                    source['score']['patterns']['A']['beats'][0]['written'] = dict(value=1)
                    source['score']['patterns']['A']['beats'][0]['voice'] = 1
                    source['score']['patterns']['A']['beats'] = source['score']['patterns']['A']['beats'][:4]
                    request2=dict(request, selection=[dict(occurrence='oa',beats=['b1','b2','b3']),groups[1]])
                if mode=='raw': patterns[1].rows[12][0]=Cell(note=70,instrument=1)
                before=copy.deepcopy((source,patterns))
                with self.assertRaisesRegex(ValueError,message): tab.score_command(source,patterns,request2)
                self.assertEqual((source,patterns),before)

    def test_selected_harmonic_interval_and_unrelated_links(self):
        song,raw,groups=self.fixture()
        song['score']['patterns']['A']['beats'][-1]['notes'][0].update(string=3,fret=4)
        target=song['score']['patterns']['B']['beats'][1]['notes'][0]
        target.update(pitch=71,fret=7,harmonic=dict(type='natural',data=0))
        request=dict(action='transpose',scope='selection',track='guitar',selection=groups,semitones=2)
        with self.assertRaisesRegex(ValueError,'requested interval'):tab.score_command(song,raw,request)
        target['harmonic']=dict(type='artificial',data=0)
        result,_=tab.score_command(song,raw,request)
        self.assertEqual(result['score']['patterns']['B']['beats'][1]['notes'][0]['pitch'],73)
        # A later unrelated hammer pair does not prevent an earlier alternate fingering.
        target.pop('harmonic')
        song['score']['patterns']['D']['beats'][1]['notes'][0]['hammer']=True
        result,_=tab.score_command(song,raw,dict(action='shift_strings',track='guitar',selection=groups,direction=1))
        self.assertEqual(tab.playback_plan(song,raw)['events'],tab.playback_plan(result,raw)['events'])
        song['score']['ties']=[]
        song['score']['patterns']['A']['beats'][3]['notes'][0]['hammer']=True
        before=copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError,'changes native playback'):
            tab.score_command(song,raw,dict(action='shift_strings',track='guitar',selection=[groups[1]],direction=1))
        self.assertEqual(song,before)

    def test_semitone_active_voice_same_string_limits_and_peer_ties(self):
        song,raw,groups=self.fixture();original=copy.deepcopy(song)
        request=dict(action='shift_pitch',track='guitar',voice=0,selection=groups,direction=1)
        moved,report=tab.score_command(song,raw,request)
        self.assertEqual(report['selection']['voice'],0)
        for name in ('A','B'):
            for old,new in zip(song['score']['patterns'][name]['beats'],moved['score']['patterns'][name]['beats']):
                if old['voice']==1:self.assertEqual(new,old)
                else:
                    for a,b in zip(old['notes'],new['notes']):
                        self.assertEqual((b['pitch'],b['string'],b['fret']),(a['pitch']+1,a['string'],a['fret']+1))
        lower,report=tab.score_command(song,raw,dict(request,voice=1))
        self.assertEqual(report['selection']['voice'],1)
        self.assertEqual(lower['score']['patterns']['A']['beats'][0],song['score']['patterns']['A']['beats'][0])
        self.assertEqual(lower['score']['patterns']['A']['beats'][-1]['notes'][0]['pitch'],60)
        # An upper tie leaving the range is unrelated to a lower-voice pitch edit.
        tab.score_command(song,raw,dict(request,voice=1,selection=groups[:1]))
        with self.assertRaisesRegex(ValueError,'complete ties'):
            tab.score_command(song,raw,dict(request,selection=groups[:1]))
        for mode in ('fret','shared','approved','harmonic'):
            source=copy.deepcopy(song)
            if mode=='fret':source['score']['patterns']['A']['beats'][1]['notes'][0].update(string=2,fret=29,pitch=88)
            if mode=='shared':source['orders'].append('A');source['score']['order_ids'].append('again')
            if mode=='approved':source['patterns']['A']['approved']=True
            if mode=='harmonic':source['score']['patterns']['A']['beats'][1]['notes'][0].update(fret=7,pitch=71,harmonic=dict(type='natural',data=0))
            before=copy.deepcopy(source)
            with self.subTest(mode=mode),self.assertRaises(ValueError):tab.score_command(source,raw,request)
            self.assertEqual(source,before)
        self.assertEqual(song,original)

    def fixture(self):
        song, raw = TestCrossMeasureClipboard().fixture()
        for name in ('A', 'B', 'C', 'D'):
            song['score']['patterns'][name]['beats'] = [beat(f'b{i}', [i, 1],
                [dict(note(f'n{i}', 64 if i in (0, 3) else 64+i, 1, 0 if i in (0, 3) else i),
                      velocity=95, accent=True)]) for i in range(4)]
        song['score']['patterns']['A']['beats'].append(beat('lower', [0, 1], [note('low', 59, 2, 0)], voice=1))
        song['score']['ties'] = [dict(**{'from': dict(occurrence='oa', note='n3'), 'to': dict(occurrence='ob', note='n0')})]
        groups = [dict(occurrence='o'+name.lower(), beats=[b['id'] for b in song['score']['patterns'][name]['beats']]) for name in ('A','B')]
        return song, raw, groups

    def test_cut_whole_qualified_notes_keeps_rests_timing_and_clipboard(self):
        song, raw, groups = self.fixture()
        other = beat('bass', [0, 1], [note('bass',40,1,0)], track='bass')
        song['score']['patterns']['A']['beats'].append(other)
        song['score']['patterns']['B']['beats'][1]['notes'] = []
        before = copy.deepcopy((song, raw, groups))
        cut, result = tab.score_command(song, raw, dict(action='cut', track='guitar', selection=groups))
        self.assertTrue(all(not b['notes'] for name in ('A','B') for b in cut['score']['patterns'][name]['beats'] if b['track']=='guitar' and b['voice']==0))
        self.assertEqual(tab._beat(cut['score'],'A','lower'),tab._beat(song['score'],'A','lower'))
        self.assertEqual(cut['score']['patterns']['A']['beats'][-1],other)
        self.assertEqual(cut['score']['ties'], [])
        self.assertEqual(cut['score']['patterns']['C'], song['score']['patterns']['C'])
        self.assertEqual(cut['patterns'], song['patterns'])
        self.assertEqual([(b['id'], b['at'], b['written']) for b in cut['score']['patterns']['B']['beats']],
                         [(b['id'], b['at'], b['written']) for b in song['score']['patterns']['B']['beats']])
        restored = tab.paste_score_clipboard(cut, Module(patterns=raw), 0, 0, result['clipboard'], 'oa', replace=True)
        self.assertEqual(len(restored['score']['ties']), 1)
        self.assertEqual(tab.project_score(restored, raw).patterns, tab.project_score(song, raw).patterns)
        self.assertEqual((song, raw, groups), before)

    def test_delete_cut_rest_active_voice_local_cross_and_empty(self):
        song,raw,groups=self.fixture();original=copy.deepcopy(song)
        for action in ('delete','cut','rest'):
            for voice in (0,1):
                for selection in (groups,groups[:1],groups[1:]):
                    with self.subTest(action=action,voice=voice,selection=selection):
                        candidate,result=tab.score_command(song,raw,dict(action=action,track='guitar',voice=voice,selection=selection))
                        selected={g['occurrence'] for g in selection}
                        for name,p in candidate['score']['patterns'].items():
                            for b in p['beats']:
                                old=tab._beat(song['score'],name,b['id'])
                                if 'o'+name.lower() in selected and b['voice']==voice:
                                    self.assertEqual(b['notes'],[])
                                    self.assertEqual(b['at'],old['at']);self.assertEqual(b['written'],old['written'])
                                else:self.assertEqual(b,old)
                        self.assertEqual(result['selection']['voice'],voice)
                        if voice==1:self.assertEqual(candidate['score']['ties'],song['score']['ties'])
                        else:self.assertEqual(candidate['score']['ties'],[])
                        if action=='cut':self.assertEqual({b['voice'] for b in result['clipboard']['beats']},{0,1} if 'oa' in selected else {0})
        self.assertEqual(song,original)

    def test_delete_rest_only_closes_active_voice_and_clean_clears_both(self):
        song,raw,groups=self.fixture();song['score']['ties']=[]
        for b in song['score']['patterns']['A']['beats']:
            if b['voice']==0:b['notes']=[]
        selection=[groups[0]];original=copy.deepcopy(song)
        for action in ('cut','delete'):
            candidate,_=tab.score_command(song,raw,dict(action=action,track='guitar',voice=0,selection=selection))
            self.assertEqual(tab._beat(candidate['score'],'A','lower'),tab._beat(song['score'],'A','lower'))
            rests=[b for b in candidate['score']['patterns']['A']['beats'] if b['voice']==0]
            self.assertTrue(all(not b['notes'] for b in rests))
            self.assertEqual([b['at'] for b in rests],[[i,1] for i in range(4)])
            self.assertFalse({b['id'] for b in rests}&set(groups[0]['beats']))
        cleaned,_=tab.score_command(song,raw,dict(action='clean_beat',track='guitar',voice=0,selection=selection))
        self.assertTrue(all(not b['notes'] for b in cleaned['score']['patterns']['A']['beats']))
        self.assertEqual(song,original)

    def test_repeat_uses_replace_ties_fresh_ids_and_immutable_payload(self):
        song, raw, groups = self.fixture()
        before = copy.deepcopy((song, raw, groups))
        edit = dict(action='repeat', track='guitar', selection=groups)
        first, report = tab.score_command(song, raw, edit)
        second, again = tab.score_command(first, raw, edit)
        self.assertEqual((song, raw, groups), before)
        self.assertEqual(report['clipboard'], again['clipboard'])
        self.assertEqual([g['occurrence'] for g in report['selection']['range']], ['oc','od'])
        self.assertEqual(len(second['score']['ties']), 2)
        for name in ('C','D'):
            self.assertFalse({b['id'] for b in first['score']['patterns'][name]['beats']} &
                             {b['id'] for b in second['score']['patterns'][name]['beats']})
        self.assertEqual(second['score']['patterns']['A'], song['score']['patterns']['A'])
        tab.project_score(second, raw)

    def test_cross_commands_refuse_atomically(self):
        song, raw, groups = self.fixture()
        for action, case, message in [('cut','shared','unique source'), ('cut','approved','approved'),
                ('cut','rest',None), ('cut','tie','every onset'), ('cut','hole','every onset'),
                ('repeat','shared','unique destination'), ('repeat','approved','approved'),
                ('repeat','overflow',None), ('repeat','raw','raw note')]:
            with self.subTest(action=action,case=case):
                source, patterns, selection = copy.deepcopy((song,raw,groups))
                name = 'B' if action == 'cut' else 'D'
                if case == 'shared': source['orders'].append(name); source['score']['order_ids'].append('again')
                if case == 'approved': source['patterns'][name]['approved'] = True
                if case == 'rest':
                    for p in source['score']['patterns'].values():
                        for b in p['beats']: b['notes'] = []
                    source['score']['ties'] = []
                if case == 'tie': selection[1]['beats'].remove('b0')
                if case == 'hole': selection[0]['beats'].remove('lower')
                if case == 'overflow': source['orders']=source['orders'][:3]; source['score']['order_ids']=source['score']['order_ids'][:3]
                if case == 'raw': patterns[3].rows[12][0].note = 67
                before = copy.deepcopy((source,patterns,selection))
                if message:
                    with self.assertRaisesRegex(ValueError,message):
                        tab.score_command(source,patterns,dict(action=action,track='guitar',selection=selection))
                else:
                    candidate, report = tab.score_command(source,patterns,dict(action=action,track='guitar',selection=selection))
                    if case == 'overflow':
                        self.assertGreater(len(candidate['orders']),len(source['orders']))
                    else:
                        self.assertTrue(all(not b['notes'] for p in candidate['score']['patterns'].values() for b in p['beats']))
                self.assertEqual((source,patterns,selection),before)


class TestStemGroups(unittest.TestCase):
    def fixture(self):
        song,raw=plan_fixture();song['score']['ties']=[]
        song['score']['patterns']['A']['beats']=[beat(f'b{i}',[i,2],[note(f'n{i}',64,1,0)],value=8) for i in range(8)]
        song['score']['patterns']['A']['beats'].append(beat('peer',[0,1],[note('low',40,6,0)],value=1,voice=1))
        song['score']['patterns']['B']['beats']=[]
        song['score']['measures']=[dict(id='m',meter=[4,4],**{'from':dict(occurrence='oa',at=[0,1]),'to':dict(occurrence='oa',at=[4,1])})]
        return song,raw

    def test_groups_boundaries_peer_audio_and_noop(self):
        song,raw=self.fixture();original=copy.deepcopy(song)
        request=dict(action='set_stem',occurrence='oa',track='guitar',beat='b1',stem='down')
        candidate,report=tab.score_command(song,raw,request)
        self.assertEqual(report['changed_beats'],[dict(occurrence='oa',beat=b) for b in ('b0','b1')])
        for b in candidate['score']['patterns']['A']['beats']:
            old=tab._beat(song['score'],'A',b['id'])
            self.assertEqual(b,dict(old,stem='down') if b['id'] in ('b0','b1') else old)
        self.assertEqual(tab.playback_plan(candidate,raw),tab.playback_plan(song,raw))
        self.assertEqual(tab.project_score(candidate,raw).patterns,tab.project_score(song,raw).patterns)
        again,report=tab.score_command(candidate,raw,request);self.assertIs(again,candidate);self.assertFalse(report['changed_beats'])
        restored,_=tab.score_command(candidate,raw,dict(request,stem='inherit'));self.assertEqual(restored,song)
        self.assertEqual(song,original)
        song['orders'].append('A');song['score']['order_ids'].append('again')
        candidate,_=tab.score_command(song,raw,request)
        self.assertEqual(tab._beat(candidate['score'],'A','b0')['stem'],'down')

    def test_rests_gaps_quarters_triplets_and_compound_meter(self):
        for kind,expected in (('rest',['b1']),('gap',['b1']),('quarter',['b0']),('triplet',['b0','b1','b2']),('compound',['b0','b1','b2'])):
            song,raw=self.fixture();beats=song['score']['patterns']['A']['beats']
            target='b1'
            if kind=='rest':beats[0]['notes']=[]
            if kind=='gap':beats.pop(0)
            if kind=='quarter':beats.pop(1);beats[0]['written']['value']=4;target='b0'
            if kind=='triplet':
                beats[:]=[beat(f'b{i}',[i,3],[note(f'n{i}',64,1,0)],value=8,tuplet=[3,2]) for i in range(12)]
            if kind=='compound':song['score']['measures'][0]['meter']=[6,8]
            with self.subTest(kind=kind):
                candidate,report=tab.score_command(song,raw,dict(action='set_stem',occurrence='oa',track='guitar',beat=target,stem='up'))
                self.assertEqual([b['beat'] for b in report['changed_beats']],expected)
                self.assertEqual(tab.playback_plan(candidate,raw),tab.playback_plan(song,raw))
        song,raw=self.fixture();song['score']['patterns']['A']['beats'][0]['notes']=[]
        candidate,report=tab.score_command(song,raw,dict(action='set_stem',occurrence='oa',track='guitar',beat='b0',stem='down'))
        self.assertEqual(candidate,song);self.assertFalse(report['changed_beats'])

    def test_shared_approval_and_invalid_payload_are_atomic(self):
        for kind in ('shared','approved','stem','beat','track'):
            song,raw=self.fixture();edit=dict(action='set_stem',occurrence='oa',track='guitar',beat='b1',stem='up')
            if kind=='shared':
                song['orders'].append('A');song['score']['order_ids'].append('again')
                song['score']['measures'].append(dict(id='compound',meter=[6,8],**{'from':dict(occurrence='again',at=[0,1]),'to':dict(occurrence='again',at=[4,1])}))
            if kind=='approved':song['patterns']['A']['approved']=True
            if kind in ('stem','beat','track'):edit[kind]='invalid'
            before=copy.deepcopy((song,raw))
            with self.subTest(kind=kind),self.assertRaises(ValueError):tab.score_command(song,raw,edit)
            self.assertEqual((song,raw),before)


class TestTempoAuthoring(unittest.TestCase):
    def edit(self, bpm=60, **fields):
        return dict(op='tempo_set', occurrence='oa', at=[5, 2], bpm=bpm, **fields)

    def checked(self, song, raw, edit, error=None):
        before = copy.deepcopy((song, raw, [p.lanes for p in raw], edit))
        if error:
            with self.assertRaisesRegex(ValueError, error):
                tab.tempo_edit(song, raw, edit)
            result = None
        else:
            result = tab.tempo_edit(song, raw, edit)
        self.assertEqual((song, raw, [p.lanes for p in raw], edit), before)
        return result

    def test_set_update_clear_preserve_non_effect_fields_and_return_only_residuals(self):
        song, raw = plan_fixture()
        original = Cell(note=62, instrument=1, volcmd=32)
        raw[0].rows[30][0] = copy.deepcopy(original)
        groups = self.checked(song, raw, self.edit())
        self.assertEqual(groups, [(0, [dict(row=30, ch=0, cell='D-5 01 v32 T3C')])])
        raw[0].rows[30][0] = parse_cell(groups[0][1][0]['cell'])
        updated = self.checked(song, raw, self.edit(255))
        self.assertEqual(updated, [(0, [dict(row=30, ch=0, cell='D-5 01 v32 TFF')])])
        cleared = self.checked(song, raw, self.edit(None))
        self.assertEqual(parse_cell(cleared[0][1][0]['cell']), original)

    def test_exact_noops_and_explicit_inherited_value(self):
        song, raw = plan_fixture()
        self.assertEqual(self.checked(song, raw, self.edit(None)), [])
        groups = self.checked(song, raw, self.edit(120))
        self.assertEqual(groups[0][1][0]['cell'], '... .. ... T78')
        raw[0].rows[30][0] = parse_cell(groups[0][1][0]['cell'])
        self.assertEqual(self.checked(song, raw, self.edit(120)), [])
        # A redundant source command remains visible even though the clock collapses it.
        view = tab.authoring_view(song, raw)
        self.assertNotIn('tempos', view)
        self.assertEqual(view['tempo_commands'],
                         [dict(pattern='A', row=30, ch=0, at=[5, 2], bpm=120, automation=None)])

    def test_existing_command_wins_over_earlier_free_slots_and_other_controls_survive(self):
        song, raw = plan_fixture()
        raw[0].rows[30][4] = Cell(effect=20, param=120)
        self.assertEqual(self.checked(song, raw, self.edit())[0][1][0]['ch'], 4)
        raw[0].rows[30][4] = Cell()
        raw[0].rows[30][0] = Cell(effect=24, param=64)
        raw[0].rows[30][1] = Cell(param=1)  # malformed nonempty effect pair is never a free slot
        raw[0].lanes[(30, 2)] = ('e', 1)
        raw[0].lanes[(30, 3)] = ('v', 2)
        raw[0].rows[30][3].volcmd = 48
        groups = self.checked(song, raw, self.edit())
        self.assertEqual(groups, [(0, [dict(row=30, ch=3, cell='... .. v48 T3C')])])
        for cell in raw[0].rows[30]:
            cell.effect, cell.param = 24, 64
        self.checked(song, raw, self.edit(), 'no free unowned effect column')
        self.assertEqual(self.checked(song, raw, self.edit(None)), [])

    def test_automation_owned_command_and_duplicate_commands_refuse(self):
        song, raw = plan_fixture()
        raw[0].rows[30][2] = Cell(effect=20, param=120)
        raw[0].lanes[(30, 2)] = ('e', 3)
        for bpm in (60, 120, None):
            with self.subTest(bpm=bpm):
                self.checked(song, raw, self.edit(bpm), 'automation lane 3')
        self.assertEqual(tab.authoring_view(song, raw)['tempo_commands'][0]['automation'], 3)
        raw[0].lanes[(30, 2)] = ('v', 3)
        self.assertEqual(tab.authoring_view(song, raw)['tempo_commands'][0]['automation'], None)
        self.assertTrue(self.checked(song, raw, self.edit()))
        raw[0].rows[30][4] = Cell(effect=20, param=120)
        self.checked(song, raw, self.edit(), 'multiple T commands')

    def test_reused_patterns_require_explicit_pattern_scope_and_view_is_not_duplicated(self):
        song, raw = plan_fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('again')
        self.checked(song, raw, self.edit(), 'Make unique')
        self.checked(song, raw, self.edit(scope='occurrence'), 'Make unique')
        groups = self.checked(song, raw, self.edit(scope='pattern'))
        self.assertEqual(len(groups), 1)
        raw[0].rows[30][0] = parse_cell(groups[0][1][0]['cell'])
        raw[0].rows[31][0] = Cell(effect=20, param=60)
        raw[1].rows[0][0] = Cell(effect=20, param=240)
        view = tab.authoring_view(song, raw)
        self.assertEqual(len(view['tempo_commands']), 3)
        self.assertEqual(view['tempo_commands'][1],
                         dict(pattern='A', row=31, ch=0, at=[31, 12], bpm=60, automation=None))
        self.assertEqual(view['tempos'], [{'at': [0, 1], 'bpm': 120}, {'at': [5, 2], 'bpm': 60},
                                         {'at': [4, 1], 'bpm': 240}, {'at': [21, 2], 'bpm': 60}])

    def test_raw_only_pattern_in_native_song_can_receive_a_tempo(self):
        song, raw = plan_fixture()
        song['score']['ties'] = []
        song['score']['patterns'].pop('B')
        edit = dict(op='tempo_set', occurrence='ob', at=[0, 1], bpm=32)
        self.assertEqual(self.checked(song, raw, edit),
                         [(1, [dict(row=0, ch=0, cell='... .. ... T20')])])

    def test_strict_payload_bounds_and_exact_rows(self):
        song, raw = plan_fixture()
        invalid = [
            ({'extra': 1}, 'unsupported fields'), ({'revision': 'old'}, 'unsupported fields'),
            ({'op': 'tempo_clear'}, 'tempo_set'), ({'scope': 'all'}, 'tempo scope'),
            ({'scope': None}, 'tempo scope'), ({'occurrence': 'missing'}, 'unknown tempo occurrence'),
            ({'at': [1, 13]}, 'integral row'), ({'at': [4, 1]}, 'inside the pattern'),
            ({'at': [-1, 1]}, 'expected integer'), ({'at': [0, 0]}, 'expected integer'),
            ({'at': [True, 1]}, 'expected integer'),
            *[({'bpm': value}, 'integer 32..255') for value in (True, 31, 256, 60.0, '60')]]
        for patch, error in invalid:
            with self.subTest(patch=patch):
                self.checked(song, raw, dict(self.edit(), **patch), error)
        for field in ('op', 'occurrence', 'at', 'bpm'):
            edit = self.edit()
            edit.pop(field)
            with self.subTest(missing=field):
                self.checked(song, raw, edit, 'requires|expected')


class TestNativeTempoMap(unittest.TestCase):
    def test_exact_clock_boundaries_inverse_and_validation(self):
        changes = [{'at': [0, 1], 'bpm': 120}, {'at': [1, 1], 'bpm': 60},
                   {'at': [2, 1], 'bpm': 137}]
        clock = tab.TempoClock(125, changes)
        for at in (Fraction(0), Fraction(1), Fraction(3, 2), Fraction(2), Fraction(29, 7)):
            expected = at / 2 if at < 1 else Fraction(1, 2) + (at - 1) if at < 2 else Fraction(3, 2) + (at - 2) * Fraction(60, 137)
            self.assertEqual(clock.seconds_at(at), expected)
            self.assertEqual(clock.quarters_at(expected), at)
        self.assertEqual([clock.tempo_at(x) for x in (0, 1, 2)], [120, 60, 137])
        self.assertEqual(tab.TempoClock(120).seconds_at([3, 2]), Fraction(3, 4))
        for changes in ([], [{'at': [1, 1], 'bpm': 120}],
                        [{'at': [0, 1], 'bpm': 120}, {'at': [0, 2], 'bpm': 60}],
                        [{'at': [0, 1], 'bpm': True}],
                        [{'at': [0, 1], 'bpm': 31}],
                        [{'at': [0, 1], 'bpm': 256}],
                        [{'at': [0, 1], 'bpm': 120, 'seconds': [0, 1]}],
                        [{'at': [0, 1], 'bpm': 120}, {'at': [2**53, 1], 'bpm': 60}]):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                tab.TempoClock(120, changes)
        for value in (-1, .5, True, [1, 0]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                clock.seconds_at(value)

    def test_piecewise_events_positions_duration_and_absolute_rounding(self):
        song, raw = plan_fixture()
        raw[0].rows[12][6] = Cell(effect=20, param=60)
        raw[1].rows[0][6] = Cell(effect=20, param=240)
        before = copy.deepcopy((song, raw))
        changes = [{'at': [0, 1], 'bpm': 120}, {'at': [1, 1], 'bpm': 60}, {'at': [4, 1], 'bpm': 240}]
        for rate in (8000, 44100, 48000, 88200, 96000):
            plan = tab.playback_plan(song, raw, rate)
            self.assertEqual(plan['tempos'], changes)
            self.assertEqual(plan['duration'], {'quarters': [8, 1], 'seconds': [9, 2], 'frames': rate * 9 // 2})
            for event in plan['events']:
                at = Fraction(*event['at'])
                seconds = at / 2 if at < 1 else Fraction(1, 2) + at - 1 if at < 4 else Fraction(7, 2) + (at - 4) / 4
                exact = seconds * rate
                rounded = (2 * exact.numerator + exact.denominator) // (2 * exact.denominator)
                self.assertEqual(Fraction(*event['seconds']), seconds)
                self.assertEqual(event['frame'], rounded)
            head = next(p for p in plan['positions'] if p['id'] == 'ob/headn')
            self.assertEqual(head['seconds'], [7, 2])
            self.assertEqual(head['end_frame'], (rate * 29 + 4) // 8)
        self.assertEqual(tab.authoring_view(song, raw)['tempos'], changes)
        self.assertEqual((song, raw), before)

    def test_repeated_patterns_reapply_commands_and_inherit_between_them(self):
        song, raw = plan_fixture()
        song['orders'].append('A')
        song['score']['order_ids'].append('again')
        raw[0].rows[12][6] = Cell(effect=20, param=60)
        raw[1].rows[0][6] = Cell(effect=20, param=240)
        self.assertEqual(tab.playback_plan(song, raw)['tempos'],
                         [{'at': [0, 1], 'bpm': 120}, {'at': [1, 1], 'bpm': 60},
                          {'at': [4, 1], 'bpm': 240}, {'at': [9, 1], 'bpm': 60}])

    def test_row_zero_override_noops_conflicts_and_slide_refusals(self):
        song, raw = plan_fixture()
        self.assertNotIn('tempos', tab.playback_plan(song, raw))
        raw[0].rows[0][6] = Cell(effect=20, param=150)
        raw[1].rows[0][6] = Cell(effect=20, param=150)
        plan = tab.playback_plan(song, raw)
        self.assertEqual(plan['tempo'], 120)
        self.assertEqual(plan['tempos'], [{'at': [0, 1], 'bpm': 150}])
        self.assertEqual(plan['duration']['seconds'], [16, 5])
        raw[0].rows[0][5] = Cell(effect=20, param=150)
        for view in (tab.playback_plan, tab.authoring_view):
            with self.assertRaisesRegex(ValueError, 'multiple T commands'):
                view(song, raw)
        raw[0].rows[0][5] = Cell()
        for param in (0, 0x0f, 0x10, 0x1f, 256):
            raw[0].rows[0][6].param = param
            with self.subTest(param=param), self.assertRaisesRegex(ValueError, 'absolute T20..FF'):
                tab.playback_plan(song, raw)

    def test_cross_boundary_tie_gates_and_pitch_controls_match_tg_ticks(self):
        song, raw = plan_fixture()
        song['module']['tempo'] = 240
        song['score']['tracks']['guitar']['tuning'] = list(range(60, 66))
        heads = [dict(note(f'h{i}', 60 + i, i + 1, 0), velocity=95) for i in range(6)]
        heads[1]['staccato'], heads[2]['palm_mute'], heads[3]['dead'] = True, True, True
        heads[4]['bend'] = {'points': [dict(position=p, value=v) for p, v in ((0, 0), (6, 4), (12, 0))]}
        heads[5]['vibrato'] = True
        tails = [dict(note(f't{i}', 60 + i, i + 1, 0), velocity=95) for i in range(6)]
        song['score']['patterns']['A']['beats'] = [beat('head', [63, 16], heads, 64)]
        song['score']['patterns']['B']['beats'] = [beat('tail', [0, 1], tails)]
        song['score']['ties'] = [{'from': dict(occurrence='oa', note=f'h{i}'),
                                 'to': dict(occurrence='ob', note=f't{i}')} for i in range(6)]
        raw[1].rows[0][6] = Cell(effect=20, param=60)
        plan = tab.playback_plan(song, raw, 48000)
        releases = {e['id']: e for e in plan['events'] if e['type'] == 'note_off'}
        for i, seconds in enumerate((Fraction(2), Fraction(47, 32), Fraction(19, 16),
                                     Fraction(17, 16), Fraction(2), Fraction(2))):
            self.assertEqual(Fraction(*releases[f'oa/h{i}']['seconds']), seconds)
        bend_peak = next(e for e in plan['events'] if e['id'] == 'oa/h4' and e['type'] == 'pitch' and e['bend_value'] == 75)
        self.assertEqual(bend_peak['at'], [2143, 480])  # TG's integer bend interpolation first reaches peak at tick4286.
        first_vibrato = next(e for e in plan['events'] if e['id'] == 'oa/h5' and e['type'] == 'pitch')
        self.assertEqual(first_vibrato['at'], [197, 48])
        self.assertEqual(first_vibrato['seconds'], [53, 48])
        view = tab.authoring_view(song, raw)
        palm = next(p for p in view['positions'] if p['kind'] == 'note' and p['id'] == 'oa/h2')
        self.assertEqual(palm['sounding_end'], [67, 16])
        # An attack exactly on the boundary uses the new BPM, not the module base.
        song['score']['ties'] = []
        tails[2]['palm_mute'] = True
        plan = tab.playback_plan(song, raw)
        release = next(e for e in plan['events'] if e['type'] == 'note_off' and e['id'] == 'ob/t2')
        self.assertEqual(release['at'], [65, 16])


class TestNativeContexts(unittest.TestCase):
    def fixture(self):
        song, raw = plan_fixture()
        head = dict(note('z_head', 69, 1, 5), let_ring=True, trill=dict(fret=7, value=16), velocity=95)
        later = dict(note('a_later', 71, 1, 7), instrument=2)
        song['samples'][2] = {'file': 'other.wav'}
        song['score']['patterns']['A']['beats'] = [
            beat('z_first', [0, 1], [head]), beat('a_second', [1, 1], [later])]
        song['score']['patterns']['B']['beats'] = []
        song['score']['ties'] = []
        return song, raw, head, later

    def test_interleaved_pulses_keep_source_head_lifecycle_and_release(self):
        song, raw, _, _ = self.fixture()
        before = copy.deepcopy((song, raw))
        plan = tab.playback_plan(song, raw)
        attacks = [e for e in plan['events'] if e['type'] == 'note_on']
        pulses = [e for e in attacks if e.get('source_id') == 'oa/z_head']
        later = next(e for e in attacks if e['id'] == 'oa/a_later')
        self.assertEqual([e['context'] for e in pulses], [1] * 8)
        self.assertEqual([e['source_instrument'] for e in pulses], [1] * 8)
        self.assertEqual((later['context'], later['source_instrument'], later['context_open'], later['context_close']),
                         (2, 2, True, True))
        self.assertEqual([e['context_open'] for e in pulses], [True] + [False] * 7)
        self.assertEqual([e['context_close'] for e in pulses], [False] * 7 + [True])
        self.assertEqual(pulses[-1]['at'], [7, 4])
        self.assertEqual([e['id'] for e in attacks if e['at'] == [1, 1]], ['oa/z_head/pulse/4', 'oa/a_later'])
        self.assertEqual(next(e['at'] for e in plan['events'] if e['type'] == 'note_off' and e['id'] == pulses[-1]['id']),
                         [1919, 960])
        self.assertTrue(all(not any(k.startswith('context') for k in e) for e in plan['events'] if e['type'] != 'note_on'))
        self.assertFalse(any(e.get('hold') for e in plan['events']))
        self.assertEqual((song, raw), before)

    def test_before_grace_opens_at_actual_attack_and_main_reuses_context(self):
        song, raw, head, later = self.fixture()
        head.pop('trill')
        head.pop('let_ring')
        later['grace'] = dict(fret=2, value=16, velocity=47)
        plan = tab.playback_plan(song, raw)
        attacks = [e for e in plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['at'] for e in attacks], [[0, 1], [3, 4], [1, 1]])
        self.assertEqual([e['context'] for e in attacks], [1, 2, 2])
        self.assertEqual([(e['context_open'], e['context_close']) for e in attacks],
                         [(True, True), (True, False), (False, True)])
        self.assertEqual(attacks[1]['source_id'], 'oa/a_later')
        self.assertNotIn('source_id', attacks[2])
        view = tab.authoring_view(song, raw)
        predecessor = next(p for p in view['positions'] if p['kind'] == 'note' and p['id'] == 'oa/z_head')
        self.assertEqual((predecessor['sounding_start'], predecessor['sounding_end']), ([0, 1], [1, 1]))
        self.assertEqual(view['ownership'][0]['end'], [1, 1])

    def test_final_frame_order_assigns_keys_after_rational_onset_reversal(self):
        song, raw, head, later = self.fixture()
        head.pop('trill')
        head.pop('let_ring')
        beats = song['score']['patterns']['A']['beats']
        beats[0]['at'], beats[0]['written']['value'] = [750001, 1000000], 32
        later['grace'] = dict(fret=2, value=16, velocity=47)
        attacks = [e for e in tab.playback_plan(song, raw, 8000)['events'] if e['type'] == 'note_on']
        self.assertEqual([e['id'] for e in attacks[:2]], ['oa/z_head', 'oa/a_later/grace'])
        self.assertGreater(Fraction(*attacks[0]['at']), Fraction(*attacks[1]['at']))
        self.assertEqual([e['frame'] for e in attacks[:2]], [3000, 3000])
        self.assertEqual([e['context'] for e in attacks[:2]], [1, 2])

    def test_harmonic_context_preserves_layers_and_main_only_controls(self):
        song, raw, head, later = self.fixture()
        head.pop('trill')
        head['harmonic'] = dict(type='semi', data=0)
        head['vibrato'] = True
        later.update(grace=dict(fret=2, value=16, velocity=47, on_beat=True),
                     harmonic=dict(type='semi', data=0), velocity=95)
        plan = tab.playback_plan(song, raw)
        attacks = [e for e in plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['context'] for e in attacks], [1, 2, 2])
        self.assertEqual(len(attacks[0]['layers']), 3)
        self.assertNotIn('layers', attacks[1])
        self.assertEqual(len(attacks[2]['layers']), 3)
        self.assertTrue(any(e['type'] == 'pitch' for e in plan['events']))
        self.assertTrue(all('context' not in e for e in plan['events'] if e['type'] != 'note_on'))

    def test_any_context_converts_all_ordinary_held_parents(self):
        song, raw, _, _ = self.fixture()
        song['score']['patterns']['A']['beats'] += [
            beat('bass_first', [0, 1], [dict(note('bass_head', 40, 1, 0), let_ring=True)], track='bass'),
            beat('bass_next', [1, 1], [note('bass_next', 41, 1, 1)], track='bass')]
        plan = tab.playback_plan(song, raw)
        self.assertFalse(any('hold' in e for e in plan['events']))
        self.assertTrue(all('context' in e for e in plan['events'] if e['type'] == 'note_on'))
        bass = [e for e in plan['events'] if e['type'] == 'note_on' and e['ch'] == 6]
        self.assertTrue(all(e['context_open'] and e['context_close'] for e in bass))

    def test_grace_only_short_repetition_closes_on_its_actual_last_attack(self):
        song, raw, head, later = self.fixture()
        head.pop('trill')
        later.update(grace=dict(fret=2, value=16, velocity=47, on_beat=True),
                     tremolo_picking=dict(value=16), velocity=95)
        song['score']['patterns']['A']['beats'][1]['written']['tuplet'] = [192, 49]
        plan = tab.playback_plan(song, raw)
        later_attacks = [e for e in plan['events'] if e['type'] == 'note_on' and e.get('source_id') == 'oa/a_later']
        self.assertEqual(len(later_attacks), 1)
        self.assertEqual((later_attacks[0]['role'], later_attacks[0]['context_open'],
                          later_attacks[0]['context_close']), ('grace', True, True))
        self.assertFalse(any(e['id'] == 'oa/a_later' for e in plan['events']))

    def test_context_parent_guards_cover_unused_backing_and_inherited_later_heads(self):
        for command in ('C-5 01 ... ...', '=== .. ... ...', '... 01 ... ...', '... .. v32 ...',
                        '... .. ... X40', '... .. ... D01', '... .. ... M20'):
            song, raw, _, _ = self.fixture()
            raw.append(Pattern('unused', [[parse_cell(command)] + [Cell() for _ in range(6)]]))
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, 'context overlap cannot share raw'):
                tab.playback_plan(song, raw)
        song, raw, _, _ = self.fixture()
        song['score']['patterns']['A']['beats'].append(
            beat('late', [3, 1], [dict(note('late', 69, 1, 5), instrument=0)]))
        with self.assertRaisesRegex(ValueError, 'context parent requires explicit source'):
            tab.playback_plan(song, raw)
        for command in ('... .. ... T53', '... .. ... V40'):
            song, raw, _, _ = self.fixture()
            raw[1].rows[0][0] = parse_cell(command)
            self.assertTrue(any('context' in e for e in tab.playback_plan(song, raw)['events']))

    def test_context_carry_random_and_all_mapped_samples_refuse(self):
        for field in ('volume_envelope', 'panning_envelope', 'pitch_envelope', 'random_volume', 'random_pan',
                      'sample_random', 'mapped_random'):
            song, raw, _, _ = self.fixture()
            song['instruments'] = {1: {'sample': 1}, 2: {'sample': 2}}
            instrument = song['instruments'][1]
            if field.endswith('envelope'):
                instrument[field] = dict(nodes=[[0, 64], [2, 32]], carry=True)
            elif field in ('random_volume', 'random_pan'):
                instrument[field] = 1
            elif field == 'sample_random':
                song.pop('instruments')
                song['samples'][1]['vibrato'] = dict(type='random', speed=4, depth=1)
            else:
                song['samples'][3] = dict(file='mapped.wav', name='random mapped', vibrato=dict(type='random'))
                instrument['keymap'] = [dict(notes='C-9..B-9', sample='random mapped')]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'context parent refuses'):
                tab.playback_plan(song, raw)
        song, raw, _, _ = self.fixture()
        song['samples'][3] = dict(file='unused.wav', vibrato=dict(type='random'))
        song['instruments'] = {1: dict(sample=3, keymap=[dict(notes='C-0..B-9', sample=1)]),
                               2: dict(sample=2)}
        self.assertTrue(any('context' in e for e in tab.playback_plan(song, raw)['events']))

    def test_repeat_context_identity_and_source_pattern_remain_separate(self):
        song, raw, _, _ = self.fixture()
        song['score']['measures'] = [
            dict(id='first', meter=[4, 4], repeat_close=1,
                 **{'from': dict(occurrence='oa', at=[0, 1])}, to=dict(occurrence='oa', at=[4, 1])),
            dict(id='second', meter=[4, 4],
                 **{'from': dict(occurrence='ob', at=[0, 1])}, to=dict(occurrence='ob', at=[4, 1]))]
        projection = tab.repeat_projection(song, raw)
        opens = [e for e in projection.plan['events'] if e.get('context_open')]
        self.assertEqual([e['context'] for e in opens], [1, 2, 3, 4])
        self.assertEqual([e['source_pattern'] for e in opens], ['A'] * 4)
        self.assertEqual([e['source_note_id'] for e in opens], ['oa/z_head', 'oa/a_later'] * 2)
        self.assertEqual([e['play_id'] for e in opens], ['play_1'] * 2 + ['play_2'] * 2)
        self.assertEqual(len(projection.source_view['occurrences']), 2)

    def schedule(self, rows):
        identities = list(dict.fromkeys(row[0] for row in rows))
        records = [dict(id=identity, occurrence='o', track='t', start=Fraction(i), voice=0)
                   for i, identity in enumerate(identities)]
        timeline = dict(context_parents={0: identities[0]}, occurrences=[dict(id='o')], track_order=['t'],
                        records=records, by_id={r['id']: r for r in records})
        events = [dict(id=f'{identity}/pulse/{index}', source_id=identity, pulse=index,
                       type='note_on', frame=frame, ch=0) for index, (identity, frame) in enumerate(rows)]
        tab._context_schedule(events, timeline)
        return events

    def test_same_head_frame_collision_and_frame_attack_capacity_refuse(self):
        with self.assertRaisesRegex(ValueError, 'same head round to one frame'):
            self.schedule([('a', 0), ('a', 0)])
        self.assertEqual(len(self.schedule([(f'h{i}', 0) for i in range(64)])), 64)
        with self.assertRaisesRegex(ValueError, '64 attacks'):
            self.schedule([(f'h{i}', 0) for i in range(65)])

    def test_live_capacity_releases_only_after_the_final_attack_frame(self):
        rows = [(f'h{i}', 0) for i in range(64)] + [('h0', 10), ('new', 10)]
        rows += [(f'h{i}', 20) for i in range(1, 64)]
        with self.assertRaisesRegex(ValueError, '64 live contexts'):
            self.schedule(rows)
        rows[65] = ('new', 11)
        events = self.schedule(rows)
        new = next(e for e in events if e['source_id'] == 'new')
        self.assertEqual((new['context'], new['context_open'], new['context_close']), (65, True, True))


class TestNativeRepeats(unittest.TestCase):
    def fixture(self, configs):
        song, _ = plan_fixture()
        song['patterns'], song['orders'] = {}, []
        score = song['score']
        score.update(patterns={}, order_ids=[], measures=[], ties=[])
        raw = []
        for i, config in enumerate(configs):
            name, oid = f'P{i}', f'o{i}'
            song['patterns'][name] = dict(rows=48, data='')
            song['orders'].append(name)
            score['order_ids'].append(oid)
            score['patterns'][name] = dict(row_step=[1, 12], beats=[
                beat('b', [0, 1], [note('n', 69 + i % 10, 1, 5 + i % 10)])])
            score['measures'].append(dict(id=f'm{i}', meter=[4, 4],
                **{'from': dict(occurrence=oid, at=[0, 1])},
                to=dict(occurrence=oid, at=[4, 1]), **config))
            raw.append(Pattern(name, [[Cell() for _ in range(7)] for _ in range(48)]))
        return song, raw

    def test_controller_traversals_and_source_identity(self):
        cases = [
            ([{}, {'repeat_close': 1}, {}], [0, 1, 0, 1, 2]),
            ([{}, {'repeat_open': True}, {'repeat_close': 2}, {}], [0, 1, 2, 1, 2, 1, 2, 3]),
            ([{'repeat_open': True}, {'repeat_close': 1}, {'repeat_open': True}, {'repeat_close': 1}],
             [0, 1, 0, 1, 2, 3, 2, 3]),
            ([{'repeat_open': True}, {'repeat_open': True}, {'repeat_close': 1}, {'repeat_close': 1}],
             [0, 1, 2, 1, 2, 3]),
            ([{'repeat_open': True}, {'endings': [1], 'repeat_close': 1}, {'endings': [2]}, {}],
             [0, 1, 0, 2, 3]),
            ([{'repeat_open': True}, {'endings': [1]}, {'repeat_close': 1}, {'endings': [2]}, {}],
             [0, 1, 2, 0, 3, 4]),
            ([{'repeat_open': True}, {'endings': [1], 'repeat_close': 2},
              {'endings': [2], 'repeat_close': 2}, {'endings': [3]}], [0, 1, 0, 2, 0, 3]),
            ([{'repeat_open': True, 'endings': [2]}, {'repeat_close': 1}, {}], [0, 1, 0, 1, 2]),
        ]
        for configs, expected in cases:
            song, raw = self.fixture(configs)
            before = copy.deepcopy((song, raw))
            projection = tab.repeat_projection(song, raw)
            visits = projection.plan['occurrences']
            self.assertEqual([v['source_order'] for v in visits], expected)
            self.assertEqual([v['at'] for v in visits], [[4 * i, 1] for i in range(len(expected))])
            self.assertEqual(projection.orders, expected)
            self.assertEqual(len({v['id'] for v in visits}), len(visits))
            attacks = [e for e in projection.plan['events'] if e['type'] == 'note_on']
            self.assertEqual([e['source_note_id'] for e in attacks], [f'o{i}/n' for i in expected])
            self.assertEqual(len({e['id'] for e in attacks}), len(attacks))
            self.assertEqual((song, raw), before)

    def test_ui_limit_close100_and_all_eight_ending_bits(self):
        song, raw = self.fixture([{'repeat_open': True}, {'repeat_close': 100}, {}])
        projection = tab.repeat_projection(song, raw)
        self.assertEqual(projection.orders, [0, 1] * 101 + [2])
        self.assertEqual([v['pass'] for v in projection.plan['occurrences'][:6]], [1, 1, 2, 2, 3, 3])
        song, raw = self.fixture([{'repeat_open': True},
            {'repeat_close': 7, 'endings': list(range(1, 8))}, {'endings': [8]}, {}])
        self.assertEqual(tab.repeat_projection(song, raw).orders, [0, 1] * 7 + [0, 2, 3])
        song, raw = self.fixture([{'repeat_open': True}, {'repeat_close': 7, 'endings': [1, 3]}, {}])
        self.assertEqual(tab.repeat_projection(song, raw).orders, [0, 1, 0, 2])

    def test_linear_identity_and_public_guards(self):
        song, raw = self.fixture([{}, {}])
        before = tab.playback_plan(song, raw)
        self.assertIsNone(tab.repeat_projection(song, raw))
        song['score']['measures'][0].update(repeat_open=False, repeat_close=0, endings=[])
        self.assertIsNone(tab.repeat_projection(song, raw))
        self.assertEqual(tab.playback_plan(song, raw), before)
        song['score']['measures'][0]['repeat_open'] = True
        with self.assertRaisesRegex(ValueError, 'backing and plan together'):
            tab.playback_plan(song, raw)
        self.assertEqual(tab.project_score(song, raw).orders, [0, 1])
        self.assertEqual(tab.authoring_view(song, raw), tab.repeat_projection(song, raw).source_view)

    def test_repeat_pattern_edit_and_adoption_keep_authored_ownership(self):
        song, raw = self.fixture([{'repeat_close': 1}])
        before = copy.deepcopy((song, raw))
        display = tab.pattern_authoring_view(song, raw, 0, 'o0')
        cell = parse_cell(display['display_rows'][0][0])
        cell.note = 71
        score, residual = tab.translate_native_pattern_edits(
            song, raw, [(0, [dict(row=0, ch=0, cell=format_cell(cell))])], occurrences={0: 'o0'})
        self.assertFalse(residual)
        changed = dict(song, score=score)
        attacks = [e for e in tab.repeat_projection(changed, raw).plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['pitch'] for e in attacks], [71, 71])
        self.assertEqual((song, raw), before)
        raw[0].rows[24][0] = parse_cell('A-5 01 ... ...')
        raw[0].rows[36][0] = Cell(note=NOTE_OFF)
        projected = tab.repeat_projection(song, raw)
        backing = Module(patterns=raw, orders=[0], native_score=dict(
            plan=projected.plan, view=projected.source_view, backing=projected))
        adopted, residual = tab.promote_pattern(song, backing, 0, 'guitar',
                                                [dict(row=24, ch=0)], occurrence='o0')
        staged = copy.deepcopy(raw)
        for index, cells in residual:
            for change in cells:
                staged[index].rows[change['row']][change['ch']] = parse_cell(change['cell'])
        adopted_plan = tab.repeat_projection(adopted, staged).plan
        self.assertEqual(len([e for e in adopted_plan['events'] if e['type'] == 'note_on']), 4)
        self.assertEqual(len(adopted['orders']), 1)

    def test_schema_edits_and_boundaries(self):
        song, raw = self.fixture([{}, {}])
        measure = song['score']['measures'][0]
        for changes in ({'repeat_open': 1}, {'repeat_close': -1}, {'repeat_close': 101},
                        {'repeat_close': True}, {'endings': [0]}, {'endings': [9]},
                        {'endings': [1, 1]}, {'endings': '1'}, {'endings': [True]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                tab.apply_score_edit(song, dict(op='measure_set', measure=dict(measure, **changes)))
        candidate = tab.apply_score_edit(song, dict(op='measure_set', measure=dict(measure, repeat_close=1)))
        self.assertNotIn('repeat_close', measure)
        self.assertEqual(tab.repeat_projection(candidate, raw).orders, [0, 0, 1])
        candidate['score']['measures'].pop()
        with self.assertRaisesRegex(ValueError, 'entire arrangement'):
            tab.repeat_projection(candidate, raw)
        song['score']['measures'][0].update(repeat_close=1, meter=[3, 4], to=dict(occurrence='o0', at=[3, 1]))
        with self.assertRaisesRegex(ValueError, 'entire arrangement'):
            tab.repeat_projection(song, raw)
        song, raw = self.fixture([{'repeat_close': 1}, {}])
        song['score']['measures'][0].update(meter=[5, 4], to=dict(occurrence='o1', at=[1, 1]))
        song['score']['measures'][1].update(meter=[3, 4], **{'from': dict(occurrence='o1', at=[1, 1])})
        projected = tab.repeat_projection(song, raw)
        self.assertEqual([v['source_order'] for v in projected.plan['occurrences']], [0, 1, 0, 1, 1])

    def test_tempo_backing_variants_reused_without_source_mutation(self):
        song, raw = self.fixture([{'repeat_open': True}, {'repeat_close': 2}])
        raw[1].rows[0][1] = parse_cell('... .. ... T3C')
        before = copy.deepcopy((song, raw))
        result = tab.repeat_projection(song, raw)
        self.assertEqual(result.orders, [0, 1, 2, 1, 2, 1])
        self.assertEqual(len(result.patterns), 3)
        self.assertEqual((result.patterns[2].rows[0][0].effect, result.patterns[2].rows[0][0].param), (20, 120))
        self.assertIs(result.patterns[0], raw[0])
        self.assertEqual(result.plan['tempos'], [
            dict(at=[i * 4, 1], bpm=120 if i % 2 == 0 else 60) for i in range(6)])
        self.assertEqual(result.plan['duration']['seconds'], [18, 1])
        self.assertEqual((song, raw), before)
        # A source row-zero T needs no variant or overwrite.
        raw[0].rows[0][2] = parse_cell('... .. ... T78')
        self.assertEqual(tab.repeat_projection(song, raw).orders, [0, 1, 0, 1, 0, 1])

    def test_tempo_reset_free_slot_and_capacity_refusal(self):
        song, raw = self.fixture([{'repeat_open': True}, {'repeat_close': 1}])
        raw[1].rows[0][1] = parse_cell('... .. ... T3C')
        for ch in range(7):
            raw[0].rows[0][ch] = parse_cell('... .. ... X40')
        with self.assertRaisesRegex(ValueError, 'no free row-zero effect slot'):
            tab.repeat_projection(song, raw)
        raw[0].rows[0][5] = Cell()
        result = tab.repeat_projection(song, raw)
        self.assertEqual(result.patterns[2].rows[0][5].effect, 20)
        self.assertEqual(result.patterns[2].rows[0][0].effect, 24)
        raw.extend(Pattern(f'unused{i}', [[Cell() for _ in range(7)]]) for i in range(252))
        with self.assertRaisesRegex(ValueError, '254 backing patterns'):
            tab.repeat_projection(song, raw)

    def test_skipped_source_tempo_restores_first_played_entry(self):
        song, raw = self.fixture([{'endings': [2], 'repeat_close': 1}, {}])
        raw[0].rows[24][0] = parse_cell('... .. ... T3C')
        result = tab.repeat_projection(song, raw)
        self.assertEqual(result.orders, [2])
        self.assertEqual(result.plan['tempos'], [dict(at=[0, 1], bpm=60)])
        self.assertEqual(result.plan['duration']['seconds'], [4, 1])
        self.assertEqual(result.plan['occurrences'][0]['source_order'], 1)

    def test_tie_releases_differ_per_pass_and_source_view_stays_authored(self):
        song, raw = self.fixture([{'repeat_close': 1}, {}])
        for name in song['orders']:
            b = song['score']['patterns'][name]['beats'][0]
            b['written']['value'] = 1
            b['notes'][0].update(pitch=69, fret=5)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='n')}, to=dict(occurrence='o1', note='n'))]
        result = tab.repeat_projection(song, raw)
        self.assertEqual([(e['type'], e['at']) for e in result.plan['events']],
                         [('note_on', [0, 1]), ('note_off', [4, 1]), ('note_on', [4, 1]), ('note_off', [12, 1])])
        view = result.source_view
        self.assertEqual([o['id'] for o in view['occurrences']], ['o0', 'o1'])
        p = next(p for p in view['positions'] if p['kind'] == 'note' and p['id'] == 'o0/n')
        self.assertEqual((p['at'], p['end']), ([0, 1], [4, 1]))
        self.assertTrue(p['performed_ambiguous'])
        self.assertTrue(p['performed_readonly'])
        self.assertNotIn('sounding_end', p)
        self.assertEqual([v['sounding_end'] for v in p['performed_variants']], [[4, 1], [8, 1]])
        self.assertEqual(view['ownership'][0]['end'], [4, 1])
        pattern = tab.pattern_authoring_view(song, raw, 0, 'o0', view=view)
        self.assertEqual(pattern['occurrence'], 'o0')
        self.assertTrue(next(p for p in pattern['positions'] if p['kind'] == 'note')['performed_ambiguous'])
        self.assertTrue(all(b['occurrence'] == 'o0' for b in pattern['bindings']))

    def test_pattern_release_overlay_is_readonly_with_source_binding(self):
        song, raw = self.fixture([{'repeat_close': 1}])
        result = tab.repeat_projection(song, raw)
        pattern = tab.pattern_authoring_view(song, raw, 0, 'o0', view=result.source_view)
        release = next(b for b in pattern['bindings'] if b['role'] == 'release')
        self.assertEqual((release['occurrence'], release['row'], release['note']), ('o0', 12, 'n'))
        self.assertTrue(release['readonly'])
        self.assertFalse(release['performed_ambiguous'])

    def test_unmatched_performed_tie_refuses(self):
        song, raw = self.fixture([{'endings': [2], 'repeat_close': 1}, {}])
        for name in song['orders']:
            b = song['score']['patterns'][name]['beats'][0]
            b['written']['value'] = 1
            b['notes'][0].update(pitch=69, fret=5)
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='n')}, to=dict(occurrence='o1', note='n'))]
        with self.assertRaisesRegex(ValueError, 'unmatched performed tie'):
            tab.repeat_projection(song, raw)

    def test_source_region_uses_one_contiguous_played_span(self):
        song, raw = self.fixture([{'repeat_close': 1}, {}])
        plan = tab.repeat_projection(song, raw).plan
        self.assertEqual(tab.resolve_source_region(plan, (0, 0, 1, 47)), (0, 0, 2, 47))
        self.assertEqual(tab.resolve_source_region(plan, (0, 0, 0, 47)), (0, 0, 1, 47))
        self.assertEqual(tab.resolve_source_region(plan, (1, 3, 1, 9)), (2, 3, 2, 9))
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            tab.resolve_source_region(plan, (0, 3, 0, 9))
        for region in ((-1, 0, 0, 0), (0, 0, 2, 0), (0, 0, 1, 48), (0, 5, 0, 4)):
            with self.assertRaises(ValueError):
                tab.resolve_source_region(plan, region)
        song, raw = self.fixture([{'repeat_open': True}, {'repeat_close': 1}, {'endings': [2]}, {}])
        plan = tab.repeat_projection(song, raw).plan
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            tab.resolve_source_region(plan, (0, 0, 0, 47))
        song, raw = self.fixture([{'endings': [2], 'repeat_close': 1}, {}])
        plan = tab.repeat_projection(song, raw).plan
        with self.assertRaisesRegex(ValueError, 'unreachable'):
            tab.resolve_source_region(plan, (0, 0, 0, 47))
        region = (0, 0, 0, 47)
        self.assertIs(tab.resolve_source_region({}, region), region)

    def test_repeat_order_capacity_refuses_before_projection(self):
        song, raw = self.fixture([{'repeat_open': True}, {}, {'repeat_close': 100}])
        with self.assertRaisesRegex(ValueError, '255 played orders'):
            tab.repeat_projection(song, raw)

    def test_ring_close_provenance_applies_even_on_final_pass(self):
        song, raw = self.fixture([{'repeat_close': 1}, {}])
        for i, name in enumerate(song['orders']):
            b = song['score']['patterns'][name]['beats'][0]
            b['written']['value'] = 1
            b['notes'][0] = dict(note('n', 69 if i == 0 else 62, 1 if i == 0 else 2, 5 if i == 0 else 3), let_ring=True)
        result = tab.repeat_projection(song, raw)
        self.assertEqual([e['at'] for e in result.plan['events'] if e['type'] == 'note_off'], [[4, 1], [8, 1], [12, 1]])

    def test_odd_meter_repeat_uses_source_swing_phase(self):
        song, raw = self.fixture([{'repeat_close': 1, 'swing': 'eighth'}, {'swing': 'eighth'}])
        raw[0].rows = raw[0].rows[:18]
        song['patterns']['P0']['rows'] = 18
        song['score']['measures'][0].update(meter=[3, 8], to=dict(occurrence='o0', at=[3, 2]))
        for spec in song['score']['patterns'].values():
            spec['beats'][0]['written']['value'] = 8
        result = tab.repeat_projection(song, raw)
        self.assertEqual([e['at'] for e in result.plan['events'] if e['type'] == 'note_on'],
                         [[0, 1], [3, 2], [19, 6]])
        self.assertEqual([e['at'] for e in result.plan['events'] if e['type'] == 'note_off'],
                         [[2, 3], [13, 6], [7, 2]])

    def test_generated_children_keep_performed_parent_and_source_binding(self):
        for technique in ('grace', 'tremolo_picking'):
            song, raw = self.fixture([{'repeat_close': 1}])
            head = song['score']['patterns']['P0']['beats'][0]['notes'][0]
            head['velocity'] = 95
            head[technique] = dict(fret=2, value=16, velocity=47, on_beat=True) if technique == 'grace' else dict(value=16)
            result = tab.repeat_projection(song, raw)
            children = [e for e in result.plan['events'] if 'source_id' in e]
            self.assertTrue(children)
            for event in children:
                self.assertEqual(event['source_id'], f"{event['play_id']}/n")
                self.assertEqual(event['source_note_id'], 'o0/n')
                self.assertEqual(event['source_occurrence'], 'o0')


class TestRepeatFragments(unittest.TestCase):
    def fixture(self, close=1):
        song, raw = TestNativeRepeats().fixture([{}])
        song['score']['patterns']['P0']['beats'] = [
            beat(f'b{i}', [i, 1], [note(f'n{i}', 69, 1, 5)]) for i in range(4)]
        song['score']['measures'] = [
            dict(id='left', meter=[2, 4], repeat_open=True,
                 **{'from': dict(occurrence='o0', at=[0, 1])}, to=dict(occurrence='o0', at=[2, 1])),
            dict(id='right', meter=[2, 4], repeat_close=close,
                 **{'from': dict(occurrence='o0', at=[2, 1])}, to=dict(occurrence='o0', at=[4, 1]))]
        return song, raw

    def test_slices_onset_ownership_source_rows_and_cache(self):
        song, raw = self.fixture()
        raw[0].rows[23][6] = Cell(effect=13, param=31)
        raw[0].rows[24][6] = Cell(effect=22, param=80)
        raw[0].lanes = {(23, 6): ('e', 1), (24, 6): ('e', 2)}
        before = copy.deepcopy((song, raw, raw[0].lanes))
        result = tab.repeat_projection(song, raw)
        visits = result.plan['occurrences']
        self.assertEqual(result.orders, [1, 2, 1, 2])
        self.assertEqual([len(p.rows) for p in result.patterns], [48, 24, 24])
        self.assertEqual([v['source_from'] for v in visits], [[0, 1], [2, 1]] * 2)
        self.assertEqual([v['source_at'] for v in visits], [[0, 1], [2, 1]] * 2)
        self.assertEqual([v['at'] for v in visits], [[i * 2, 1] for i in range(4)])
        self.assertEqual(len({v['measure_play_id'] for v in visits}), 4)
        self.assertEqual(result.patterns[1].lanes, {(23, 6): ('e', 1)})
        self.assertEqual(result.patterns[2].lanes, {(0, 6): ('e', 2)})
        self.assertEqual(result.patterns[2].rows[0][6], raw[0].rows[24][6])
        self.assertIsNot(result.patterns[2].rows[0][6], raw[0].rows[24][6])
        attacks = [e for e in result.plan['events'] if e['type'] == 'note_on']
        self.assertEqual([e['source_note_id'] for e in attacks], [f'o0/n{i}' for i in range(4)] * 2)
        positions = result.plan['positions']
        self.assertEqual([p['row'] for p in positions], [[0, 1], [12, 1]] * 4)
        self.assertEqual([p['source_row'] for p in positions], [[i * 12, 1] for i in range(4)] * 2)
        self.assertEqual([p['local_at'] for p in positions], [[0, 1], [1, 1]] * 4)
        self.assertEqual([p['source_local_at'] for p in positions], [[i, 1] for i in range(4)] * 2)
        self.assertEqual([p['source_end_row'] for p in positions], [[(i + 1) * 12, 1] for i in range(4)] * 2)
        self.assertEqual((song, raw, raw[0].lanes), before)
        self.assertEqual([p['id'] for p in result.source_view['positions'] if p['kind'] == 'note'],
                         [f'o0/n{i}' for i in range(4)])

    def test_selected_rows_intersect_fragments_and_refuse_gaps(self):
        song, raw = self.fixture(close=0)
        plan = tab.repeat_projection(song, raw).plan
        self.assertEqual(tab.resolve_source_region(plan, (0, 18, 0, 29)), (0, 18, 1, 5))
        self.assertEqual(tab.resolve_source_region(plan, (0, 30, 0, 35)), (1, 6, 1, 11))
        self.assertEqual(tab.resolve_source_region(plan, (0, 23, 0, 24)), (0, 23, 1, 0))
        song['score']['measures'][1]['repeat_close'] = 1
        plan = tab.repeat_projection(song, raw).plan
        with self.assertRaisesRegex(ValueError, 'disjoint'):
            tab.resolve_source_region(plan, (0, 18, 0, 29))
        self.assertEqual(tab.resolve_source_region(plan, (0, 0, 0, 47)), (0, 0, 3, 23))
        song['score']['measures'][0].pop('repeat_open')
        song['score']['measures'][0].update(endings=[2], repeat_close=1)
        song['score']['measures'][1]['repeat_close'] = 0
        plan = tab.repeat_projection(song, raw).plan
        with self.assertRaisesRegex(ValueError, 'unreachable'):
            tab.resolve_source_region(plan, (0, 0, 0, 23))

    def test_cross_order_measure_ring_stops_at_measure_not_fragment(self):
        song, raw = TestNativeRepeats().fixture([{}, {}])
        song['score']['patterns']['P0']['beats'] = [
            beat('ring', [2, 1], [dict(note('ring', 69, 1, 5), let_ring=True)], value=2)]
        song['score']['patterns']['P1']['beats'] = [
            beat('other', [0, 1], [dict(note('other', 62, 2, 3), let_ring=True)], value=2),
            beat('tail', [2, 1], [note('tail', 55, 3, 0)], value=2)]
        song['score']['measures'] = [
            dict(id='first', meter=[2, 4], **{'from': dict(occurrence='o0', at=[0, 1])},
                 to=dict(occurrence='o0', at=[2, 1])),
            dict(id='middle', meter=[4, 4], repeat_close=1,
                 **{'from': dict(occurrence='o0', at=[2, 1])}, to=dict(occurrence='o1', at=[2, 1])),
            dict(id='last', meter=[2, 4], **{'from': dict(occurrence='o1', at=[2, 1])},
                 to=dict(occurrence='o1', at=[4, 1]))]
        result = tab.repeat_projection(song, raw)
        visits = result.plan['occurrences']
        self.assertEqual([v['source_order'] for v in visits], [0, 0, 1, 0, 0, 1, 1])
        self.assertEqual(visits[1]['measure_play_id'], visits[2]['measure_play_id'])
        self.assertEqual(visits[4]['measure_play_id'], visits[5]['measure_play_id'])
        self.assertNotEqual(visits[1]['measure_play_id'], visits[4]['measure_play_id'])
        self.assertEqual(visits[2]['source_at'], [4, 1])
        releases = [e for e in result.plan['events'] if e['type'] == 'note_off' and e['note'] == 'ring']
        self.assertEqual([e['at'] for e in releases], [[6, 1], [12, 1]])

    def test_tempo_slice_reset_variant_is_distinct_from_no_reset(self):
        song, raw = self.fixture(close=2)
        raw[0].rows[12][6] = Cell(effect=20, param=60)
        raw[0].rows[36][6] = Cell(effect=20, param=90)
        result = tab.repeat_projection(song, raw)
        self.assertEqual(result.orders, [1, 2, 3, 2, 3, 2])
        self.assertEqual(result.patterns[1].rows[0][0].effect, 0)
        self.assertEqual((result.patterns[3].rows[0][0].effect, result.patterns[3].rows[0][0].param), (20, 120))
        self.assertEqual(result.plan['tempos'], [
            dict(at=[at, 1], bpm=bpm) for at, bpm in
            [(0, 120), (1, 60), (3, 90), (4, 120), (5, 60), (7, 90), (8, 120), (9, 60), (11, 90)]])
        raw[0].rows[0][6] = Cell(effect=20, param=120)
        self.assertEqual(tab.repeat_projection(song, raw).orders, [1, 2] * 3)
        raw[0].rows[0] = [Cell(effect=24, param=64) for _ in range(7)]
        with self.assertRaisesRegex(ValueError, 'no free row-zero effect slot'):
            tab.repeat_projection(song, raw)

    def test_inherited_instrument_uses_only_played_raw_rows(self):
        song, raw = self.fixture(close=0)
        song['score']['patterns']['P0']['beats'] = [
            beat('n', [2, 1], [dict(note('n', 69, 1, 5), instrument=0)])]
        raw[0].rows[23][0] = Cell(instrument=1)
        raw[0].rows[36][0] = Cell(note=NOTE_OFF)
        result = tab.repeat_projection(song, raw)
        attack = next(e for e in result.plan['events'] if e['type'] == 'note_on')
        self.assertEqual((attack['instrument'], attack['instrument_inherited']), (1, True))
        song['score']['measures'][0].pop('repeat_open')
        song['score']['measures'][0].update(endings=[2], repeat_close=1)
        with self.assertRaisesRegex(ValueError, 'instrument inheritance'):
            tab.repeat_projection(song, raw)

    def test_tie_across_measure_cut_and_skipped_predecessor(self):
        song, raw = self.fixture()
        song['score']['ties'] = [dict(**{'from': dict(occurrence='o0', note='n1')},
                                    to=dict(occurrence='o0', note='n2'))]
        result = tab.repeat_projection(song, raw)
        self.assertEqual(len([e for e in result.plan['events'] if e['type'] == 'note_on']), 6)
        continuation = next(p for p in result.plan['positions'] if p['id'] == 'play_2/n2')
        self.assertEqual(continuation['attack_id'], 'play_1/n1')
        self.assertTrue(continuation['tied_in'])
        song['score']['measures'][0].pop('repeat_open')
        song['score']['measures'][0].update(endings=[2], repeat_close=1)
        song['score']['measures'][1]['repeat_close'] = 0
        with self.assertRaisesRegex(ValueError, 'unmatched performed tie'):
            tab.repeat_projection(song, raw)

    def test_before_grace_keeps_later_fragment_identity_and_context_source(self):
        song, raw = self.fixture()
        beats = song['score']['patterns']['P0']['beats']
        for b in beats:
            b['notes'][0]['velocity'] = 95
        beats[2]['notes'][0]['grace'] = dict(fret=2, value=16, velocity=47, on_beat=False)
        result = tab.repeat_projection(song, raw)
        grace = next(e for e in result.plan['events'] if e['type'] == 'note_on' and e.get('role') == 'grace')
        self.assertEqual((grace['play_id'], grace['source_id'], grace['source_note_id']),
                         ('play_2', 'play_2/n2', 'o0/n2'))
        self.assertLess(Fraction(*grace['at']), 2)
        self.assertEqual(grace['source_pattern'], 'P0')
        self.assertIn('context', grace)

    def test_fractional_quarter_order_boundary_is_row_aligned(self):
        song, raw = TestNativeRepeats().fixture([{}, {}])
        for name, pattern, rows in zip(song['orders'], raw, (5, 7)):
            pattern.rows = pattern.rows[:rows]
            song['patterns'][name]['rows'] = rows
            song['score']['patterns'][name]['beats'] = []
        song['score']['measures'] = [dict(id='cross', meter=[1, 4], repeat_close=1,
            **{'from': dict(occurrence='o0', at=[0, 1])}, to=dict(occurrence='o1', at=[7, 12]))]
        result = tab.repeat_projection(song, raw)
        self.assertEqual(result.orders, [0, 1, 0, 1])
        self.assertEqual([v['source_at'] for v in result.plan['occurrences']], [[0, 1], [5, 12]] * 2)
        self.assertEqual(result.plan['occurrences'][0]['measure_play_id'],
                         result.plan['occurrences'][1]['measure_play_id'])

    def test_fractional_measure_cut_keeps_authored_swing_phase(self):
        song, raw = self.fixture()
        first, second = song['score']['measures']
        first.update(meter=[3, 8], to=dict(occurrence='o0', at=[3, 2]))
        second.update(meter=[5, 8], swing='eighth',
                      **{'from': dict(occurrence='o0', at=[3, 2])})
        song['score']['patterns']['P0']['beats'] = [
            beat('odd', [3, 2], [note('odd', 69, 1, 5)], value=8),
            beat('even', [2, 1], [note('even', 69, 1, 5)], value=8)]
        result = tab.repeat_projection(song, raw)
        self.assertEqual([len(result.patterns[i].rows) for i in result.orders], [18, 30] * 2)
        self.assertEqual([e['at'] for e in result.plan['events'] if e['type'] == 'note_on'],
                         [[5, 3], [2, 1], [17, 3], [6, 1]])

    def test_slice_local_volume_conflict_and_unused_raw_guards(self):
        song, raw = self.fixture()
        song['score']['patterns']['P0']['beats'][2]['notes'][0]['volume'] = 30
        raw[0].rows[24][0] = Cell(volcmd=23)
        with self.assertRaisesRegex(ValueError, 'play_2/n2: raw volume conflicts'):
            tab.repeat_projection(song, raw)
        raw[0].rows[24][0] = Cell()
        raw.append(Pattern('unused', [[Cell(effect=1, param=6)] + [Cell() for _ in range(6)]]))
        with self.assertRaisesRegex(ValueError, 'unused: raw tempo/speed/flow'):
            tab.repeat_projection(song, raw)

    def test_non_grid_cut_crossing_beat_and_capacity_refuse_without_mutation(self):
        song, raw = self.fixture()
        measures = song['score']['measures']
        measures[0].update(meter=[1, 64], to=dict(occurrence='o0', at=[1, 16]))
        measures[1].update(meter=[63, 64], **{'from': dict(occurrence='o0', at=[1, 16])})
        before = copy.deepcopy((song, raw))
        with self.assertRaisesRegex(ValueError, 'align exactly to backing rows'):
            tab.repeat_projection(song, raw)
        self.assertEqual((song, raw), before)
        song, raw = self.fixture()
        song['score']['patterns']['P0']['beats'] = [beat('crossing', [1, 1], [], value=2)]
        with self.assertRaisesRegex(ValueError, 'written beat crosses.*split and tie'):
            tab.repeat_projection(song, raw)
        song, raw = self.fixture()
        raw.extend(Pattern(f'unused{i}', [[Cell() for _ in range(7)]]) for i in range(253))
        with self.assertRaisesRegex(ValueError, '254 backing patterns'):
            tab.repeat_projection(song, raw)
        song, raw = self.fixture()
        song['score']['measures'] = [dict(id='all', meter=[4, 4], repeat_close=100,
            **{'from': dict(occurrence='o0', at=[0, 1])}, to=dict(occurrence='o0', at=[4, 1]))]
        # One measure spans three occurrences: 101 measure visits exceed 255 fragments.
        song['patterns']['P0']['rows'] = 16
        raw[0].rows = raw[0].rows[:16]
        song['orders'] = ['P0'] * 3
        song['score']['order_ids'] = ['o0', 'o1', 'o2']
        song['score']['patterns']['P0']['beats'] = []
        song['score']['measures'][0]['to'] = dict(occurrence='o2', at=[4, 3])
        with self.assertRaisesRegex(ValueError, '255 played orders'):
            tab.repeat_projection(song, raw)


class TestSectionStructure(unittest.TestCase):
    """Whole passages and exact re-barring preserve notes, raw source and occurrence identity."""

    @staticmethod
    def source():
        song, _ = fixture()
        song['orders'] = ['A', 'B', 'C', 'D']
        song['score']['order_ids'] = ['oa', 'ob', 'oc', 'od']
        song['patterns'] = {name: dict(rows=48, data='') for name in song['orders']}
        song['score']['patterns'] = {name: dict(row_step=[1, 12], beats=[
            beat('whole', [0, 1], [dict(note('n', 64, 1, 0), velocity=90)], 1)])
            for name in song['orders']}
        song['score']['measures'] = [dict(id=name, meter=[4, 4], **{
            'from': dict(occurrence=oid, at=[0, 1]), 'to': dict(occurrence=oid, at=[4, 1])})
            for name, oid in zip(song['orders'], song['score']['order_ids'])]
        song['score']['ties'] = [dict(**{'from': dict(occurrence='oa', note='n'),
                                        'to': dict(occurrence='ob', note='n')})]
        return song

    @staticmethod
    def raw(song):
        return [Pattern(name, [[Cell() for _ in range(7)] for _ in range(spec['rows'])])
                for name, spec in song['patterns'].items()]

    def sounding(self, song):
        plan = tab.playback_plan(song, self.raw(song))
        return [(e['type'], e['frame'], e.get('pitch'), e.get('ch')) for e in plan['events']
                if e['type'] in ('note_on', 'note_off')]

    def test_meter_splits_notes_rests_and_existing_tie_chains_without_retiming(self):
        song = self.source()
        song['score']['patterns']['A']['beats'][0]['text'] = 'opening'
        song['score']['patterns']['A']['beats'].append(beat('silence', [0, 1], [], 1, voice=1))
        before, sounding = copy.deepcopy(song), self.sounding(song)
        result = tab.measure_command(song, dict(action='measure_meter', at=0, meter=[3, 4], to_end=True))
        after = result['song']
        self.assertEqual(song, before)
        self.assertEqual(self.sounding(after), sounding)
        self.assertEqual(len(after['orders']), 6)
        self.assertEqual(len(after['score']['ties']), 5)
        self.assertFalse(result['removed_ties'])
        self.assertEqual([b['text'] for p in after['score']['patterns'].values() for b in p['beats'] if 'text' in b],
                         ['opening'])
        self.assertEqual(sum(tab.duration_quarters(b['written']) for p in after['score']['patterns'].values()
                             for b in p['beats'] if not b['notes']), 4)
        self.assertTrue(all(Fraction(*b['at']) + tab.duration_quarters(b['written']) <= 3
                            for p in after['score']['patterns'].values() for b in p['beats']))

    def test_meter_keeps_incoming_tie_from_untouched_prefix(self):
        song = self.source()
        before = self.sounding(song)
        result = tab.measure_command(song, dict(action='measure_meter', at=1, meter=[3, 4], to_end=True))
        self.assertEqual(self.sounding(result['song']), before)
        self.assertEqual(result['song']['score']['patterns']['A'], song['score']['patterns']['A'])
        self.assertEqual(result['song']['score']['ties'][0]['from'], dict(occurrence='oa', note='n'))

    def test_insert_remove_clean_repair_boundary_ties_without_deleting_survivors(self):
        song = self.source()
        for edit, ids in ((dict(action='measure_add', at=1), ['oa', 'occ_1', 'ob', 'oc', 'od']),
                          (dict(action='measure_remove', **{'from': 0, 'to': 0}), ['ob', 'oc', 'od']),
                          (dict(action='measure_clean', track='guitar', **{'from': 0, 'to': 0}),
                           ['oa', 'ob', 'oc', 'od'])):
            with self.subTest(action=edit['action']):
                result = tab.measure_command(song, edit)
                self.assertEqual(result['song']['score']['order_ids'], ids)
                self.assertEqual(result['song']['score']['ties'], [])
                self.assertEqual(len(result['removed_ties']), 1)
                self.assertEqual(result['song']['score']['patterns']['B'], song['score']['patterns']['B'])
                self.assertIn('surviving notes play normally', result['report'])
                self.sounding(result['song'])

    def test_move_passage_preserves_internal_tie_raw_headers_and_origins(self):
        song = self.source()
        song['patterns']['A']['data'] = 'raw tracker source retained verbatim'
        song['score']['measures'][0]['marker'] = dict(title='Theme')
        before = copy.deepcopy(song)
        moved = tab.measure_command(song, dict(action='measure_move', **{'from': 0, 'to': 1}, at=4))
        self.assertEqual(moved['orders'], ['C', 'D', 'A', 'B'])
        self.assertEqual(moved['origins'], [2, 3, 0, 1])
        self.assertEqual(moved['song']['patterns'], song['patterns'])
        self.assertEqual(moved['song']['score']['ties'], song['score']['ties'])
        self.assertEqual(moved['song']['score']['measures'][2]['marker'], dict(title='Theme'))
        self.assertFalse(moved['removed_ties'])
        restored = tab.measure_command(moved['song'], dict(action='measure_move', **{'from': 2, 'to': 3}, at=0))
        self.assertEqual(restored['song'], song)
        self.assertEqual(song, before)

    def test_move_tail_removes_only_boundary_tie_and_inside_destination_is_noop(self):
        song = self.source()
        moved = tab.measure_command(song, dict(action='measure_move', **{'from': 1, 'to': 1}, at=4))
        self.assertEqual(moved['orders'], ['A', 'C', 'D', 'B'])
        self.assertEqual(len(moved['removed_ties']), 1)
        self.assertEqual(moved['song']['score']['patterns'], song['score']['patterns'])
        for at in (0, 1, 2):
            unchanged = tab.measure_command(song, dict(action='measure_move', **{'from': 0, 'to': 1}, at=at))
            self.assertEqual(unchanged['song'], song)

    def test_rebar_refuses_technique_grid_raw_and_shared_ambiguity_atomically(self):
        cases = []
        technique = self.source()
        technique['score']['patterns']['A']['beats'][0]['notes'][0]['slide'] = True
        cases.append((technique, dict(meter=[3, 4]), {}, 'splitting a technique'))
        shared = self.source()
        shared['orders'][3] = 'A'
        cases.append((shared, dict(meter=[3, 4]), {}, 'more than one order'))
        cases.append((self.source(), dict(meter=[1, 64]), {}, 'whole number of rows'))
        cases.append((self.source(), dict(meter=[3, 4]), dict(A=0), 'tracker commands'))
        for song, extra, raw_last, reason in cases:
            before = copy.deepcopy(song)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                tab.measure_command(song, dict(action='measure_meter', at=0, **extra), raw_last)
            self.assertEqual(song, before)

    def test_move_beats_extends_and_splits_with_exact_shift_and_untouched_other_track(self):
        song = self.source()
        song['score']['ties'] = [dict(**{'from': dict(occurrence='ob', note='n'),
                                        'to': dict(occurrence='oc', note='n')})]
        song['score']['patterns']['A']['beats'] = [
            beat('head', [0, 1], [dict(note('headn', 65, 1, 1), velocity=90)]),
            beat('long', [2, 1], [dict(note('longn', 67, 1, 3), velocity=90)], 2),
            beat('bass', [0, 1], [dict(note('bassn', 40, 1, 0), velocity=80)], 1, track='bass')]
        before, sounding = copy.deepcopy(song), self.sounding(song)
        after, result = tab.score_command(song, self.raw(song), dict(action='move_beats', occurrence='oa',
            track='guitar', voice=0, at=[0, 1], direction='right'))
        expected = [(kind, frame + (0 if pitch == 40 else 22050), pitch, channel)
                    for kind, frame, pitch, channel in sounding]
        self.assertEqual(sorted(self.sounding(after)), sorted(expected))
        self.assertEqual(len(after['orders']), 5)
        self.assertEqual(result['moved'], 5)
        self.assertFalse(result['removed_ties'])
        self.assertEqual(next(b for b in after['score']['patterns']['A']['beats'] if b['track'] == 'bass'),
                         song['score']['patterns']['A']['beats'][-1])
        self.assertEqual(len(after['score']['ties']), 5)
        self.assertEqual(song, before)

    def test_move_beats_left_removes_incident_tie_but_keeps_surviving_tail(self):
        song = self.source()
        after, result = tab.score_command(song, self.raw(song), dict(action='move_beats', occurrence='oa',
            track='guitar', voice=0, at=[0, 1], direction='left'))
        self.assertEqual(result['removed'], ['whole'])
        self.assertEqual(len(result['removed_ties']), 1)
        self.assertEqual(len(self.sounding(after)), 6)
        self.assertEqual(after['score']['patterns']['A']['beats'][0]['notes'][0]['pitch'], 64)

    def test_move_beats_raw_collision_refuses_without_mutating_source(self):
        song = self.source()
        song['score']['patterns']['A']['beats'][0]['written']['value'] = 4
        song['score']['ties'] = []
        raw = self.raw(song)
        raw[0].rows[12][0] = Cell(note=70, instrument=1)
        self.assertFalse(tab.authoring_view(song, raw)['conflicts'])
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'raw|residual|overlap|ownership|conflict'):
            tab.score_command(song, raw, dict(action='move_beats', occurrence='oa', track='guitar',
                                            voice=0, at=[0, 1], direction='right'))
        self.assertEqual(song, before)


class TestCompleteSongStructure(unittest.TestCase):
    source = staticmethod(TestSectionStructure.source)
    raw = staticmethod(TestSectionStructure.raw)

    def test_unique_preserves_occurrences_ties_raw_and_unselected_pattern(self):
        song = self.source()
        song['orders'][2] = 'A'
        song['patterns']['A']['data'] = 'owner raw data'
        before = copy.deepcopy(song)
        result = tab.measure_command(song, dict(action='measure_unique', **{'from': 2, 'to': 2}))
        after, name = result['song'], result['orders'][2]
        self.assertNotEqual(name, 'A')
        self.assertEqual(after['score']['order_ids'], song['score']['order_ids'])
        self.assertEqual(after['score']['ties'], song['score']['ties'])
        self.assertEqual(result['origins'], [0, 1, 2, 3])
        self.assertEqual(after['patterns'][name], song['patterns']['A'])
        self.assertEqual(after['score']['patterns'][name], song['score']['patterns']['A'])
        self.assertEqual(result['created'][name]['clone'], 'A')
        self.assertEqual(song, before)
        again = tab.measure_command(after, dict(action='measure_unique', **{'from': 2, 'to': 2}))
        self.assertEqual(again['song'], after)
        self.assertFalse(again['created'])

    def test_custom_move_exact_third_and_invalid_amount_atomic(self):
        song = self.source()
        song['score']['ties'] = []
        before = copy.deepcopy(song)
        original = tab.playback_plan(song, self.raw(song))['events']
        after, report = tab.score_command(song, self.raw(song), dict(action='move_beats', occurrence='oa',
            track='guitar', voice=0, at=[0, 1], direction='right', amount=[1, 3]))
        moved = tab.playback_plan(after, self.raw(after))['events']
        events = lambda values: sorted((e['type'], e['frame'], e.get('pitch')) for e in values
                                       if e['type'] in ('note_on', 'note_off'))
        self.assertEqual(events(moved), sorted((kind, frame + 7350, pitch) for kind, frame, pitch in events(original)))
        self.assertEqual(len(after['orders']), 5)
        self.assertEqual(song, before)
        for amount in ([0, 1], [1, 0], [1, 7], [257, 1]):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                tab.score_command(song, self.raw(song), dict(action='move_beats', occurrence='oa',
                    track='guitar', at=[0, 1], direction='right', amount=amount))
            self.assertEqual(song, before)

    def test_portable_copy_is_detached_tracks_headers_and_internal_ties_only(self):
        song = self.source()
        song['score']['measures'][0].update(marker=dict(title='Theme', color='#123456'), line_break=True,
            staff=dict(guitar=dict(clef='treble'), bass=dict(clef='bass')))
        clip = tab.measure_segment(song, 0, 1, 'guitar', True)
        self.assertEqual(clip['ties'], [dict(**{'from': dict(unit=0, note='n'), 'to': dict(unit=1, note='n')})])
        self.assertEqual(clip['units'][0]['measure']['staff'], dict(guitar=dict(clef='treble')))
        self.assertEqual(clip['units'][0]['measure']['marker']['title'], 'Theme')
        self.assertNotIn('pattern', clip['units'][0])
        self.assertNotIn('marker', tab.measure_segment(song, 0, 0)['units'][0]['measure'])
        song['score']['patterns']['A']['beats'][0]['notes'][0]['pitch'] = 70
        self.assertEqual(clip['units'][0]['beats'][0]['notes'][0]['pitch'], 64)

    def test_cross_song_measure_paste_maps_tracks_ties_and_destination_routing(self):
        source = self.source()
        for p in source['score']['patterns'].values():
            p['beats'][0]['notes'][0].update(channel=0, instrument=1)
        clip = tab.measure_segment(source, 0, 1, 'guitar', True)
        song = self.source()
        song['score']['tracks']['lead'] = song['score']['tracks'].pop('guitar')
        song['score']['tracks']['lead']['tuning'] = [62, 57, 53, 48, 43, 38]
        for p in song['score']['patterns'].values():
            p['beats'][0]['track'] = 'lead'
            p['beats'][0]['notes'][0]['fret'] = 2
        before = copy.deepcopy(song)
        plan = tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace', segment=clip, track='lead'))
        after = plan['song']
        self.assertEqual(song, before)
        self.assertEqual(len(after['score']['ties']), 2)
        for name in after['orders'][2:]:
            b = after['score']['patterns'][name]['beats'][0]
            n = b['notes'][0]
            self.assertEqual(b['track'], 'lead')
            self.assertEqual(n['pitch'], 64)
            self.assertEqual(n['fret'], 2)
            self.assertNotIn('channel', n)
            self.assertNotIn('instrument', n)
        tab.validate_score(after)
        self.assertFalse(tab.authoring_view(after, self.raw(after))['conflicts'])

    def test_header_marker_options_and_staff_mapping_are_explicit(self):
        source = self.source()
        source['score']['measures'][0].update(marker=dict(title='Theme'), repeat_open=True, line_break=True,
                                             staff=dict(guitar=dict(clef='alto')))
        clip = tab.measure_segment(source, 0, 0, copy_markers=True)
        song = self.source()
        song['score']['measures'][2].update(marker=dict(title='Old'), repeat_close=1)
        plain = tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace', segment=clip))['song']
        self.assertEqual(plain['score']['measures'][2], song['score']['measures'][2])
        selected = tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace', segment=clip,
                                                  copy_headers=True, copy_markers=True))['song']
        header = selected['score']['measures'][2]
        self.assertEqual(header['marker'], dict(title='Theme'))
        self.assertEqual(header['staff'], dict(guitar=dict(clef='alto')))
        self.assertTrue(header['repeat_open'])
        self.assertTrue(header['line_break'])
        self.assertNotIn('repeat_close', header)
        markers = tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace', segment=clip,
                                                 copy_markers=True))['song']['score']['measures'][2]
        self.assertEqual(markers['marker'], dict(title='Theme'))
        self.assertEqual(markers['repeat_close'], 1)
        self.assertNotIn('repeat_open', markers)

    def test_header_replace_resizes_all_tracks_and_refuses_partial_raw_shared(self):
        source = self.source()
        source['score']['ties'] = []
        source['patterns']['A']['rows'] = 36
        source['score']['patterns']['A']['beats'][0]['written'] = dict(value=2, dots=1, tuplet=[1, 1])
        source['score']['measures'][0].update(meter=[3, 4])
        source['score']['measures'][0]['to']['at'] = [3, 1]
        clip = tab.measure_segment(source, 0, 0)
        song = self.source()
        plan = tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace', segment=clip,
                                             copy_headers=True))
        self.assertEqual(plan['resized'], dict(C=36))
        self.assertEqual(plan['song']['score']['measures'][2]['meter'], [3, 4])
        self.assertEqual(plan['song']['score']['measures'][2]['to']['at'], [3, 1])
        tab.validate_score(plan['song'])
        before = copy.deepcopy(song)
        with self.assertRaisesRegex(ValueError, 'tracker commands'):
            tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace', segment=clip,
                                           copy_headers=True), dict(C=0))
        with self.assertRaisesRegex(ValueError, 'every destination track'):
            tab.measure_command(song, dict(action='measure_paste', at=2, mode='replace',
                segment=tab.measure_segment(source, 0, 0, 'guitar'), track='guitar', copy_headers=True))
        self.assertEqual(song, before)

    def test_portable_insert_never_clones_unrelated_same_named_raw_pattern(self):
        source = self.source()
        clip = tab.measure_segment(source, 0, 1)
        song = self.source()
        song['patterns']['A']['data'] = 'unrelated raw owner material'
        result = tab.measure_command(song, dict(action='measure_paste', at=2, mode='insert', segment=clip))
        self.assertTrue(all(spec['clone'] is None for spec in result['created'].values()))
        self.assertEqual(result['song']['patterns']['A'], song['patterns']['A'])
        self.assertEqual(len(result['song']['orders']), 6)
        tab.validate_score(result['song'])


if __name__ == '__main__':
    unittest.main()
