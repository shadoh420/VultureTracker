"""Repeats, tempo map/units, playback follow, WAV/IT export, and shortcut Playwright tests."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode, urlsplit

from tests import page_fixture
from tests.tablature_page_helpers import (
    NATIVE_RAW_SONG, NATIVE_SONG, NATIVE_TRANSFORM_SONG, PRINT_SONG, RAW_SONG, SONG, TIE_SONG,
    TablaturePageBase, articulation_harmonic_boxes, lyric_boxes, roll_scroll, tempo_marks,
)
from tests.test_gui import RATE, sine
from tests.test_tablature_syntax import NATIVE_SONG as _SYNTAX_NATIVE_SONG
from vulturetracker import api, gui
from vulturetracker.wavload import write_wav


@page_fixture.skip_without_playwright
class TestTablatureRepeatsTempoPage(TablaturePageBase, unittest.TestCase):
    def test_native_song_wav_stops_at_score_extent_without_silent_margin(self):
        source = api.from_yaml(NATIVE_SONG)
        source['module']['tempo'] = 120
        source['orders'] = ['verse']
        source['patterns']['verse']['rows'] = 24
        source['score']['order_ids'] = ['pass-1']
        source['score']['ties'] = []
        source['score']['patterns']['verse']['beats'] = [
            dict(id='short-tone', track='guitar', voice=0, at=[0,1],
                 written=dict(value=4), notes=[dict(id='tone',pitch=64,string=1,fret=0)])]
        # Two quarter notes at 120 BPM: 1 second. The fixture's unlooped,
        # 0.3-second decaying sample finishes before that boundary, so no tail is due.
        expected = 1.0
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.assertIsNotNone(state.mod.native_score)
            page.wait_for_function("S.own && ['ready','failed'].includes(S.own.status)", timeout=15000)
            self.assertEqual(page.evaluate('S.own.status'), 'ready', page.evaluate('S.own.error'))
            page.wait_for_function("audio.readyState>=1 && audio.src.includes(S.own.key)", timeout=10000)
            # Inspect the normal SONG resource actually selected by the page,
            # not an explicitly length-limited export or the live engine.
            response = page.request.get(page.evaluate("new URL(tok(srcFor(null)),location.href).href"))
            self.assertEqual(response.status, 200)
            with wave.open(io.BytesIO(response.body()), 'rb') as rendered:
                rate, frames = rendered.getframerate(), rendered.getnframes()
                pcm = rendered.readframes(frames)
            self.assertTrue(any(pcm), 'the short native tone must be present')
            self.assertAlmostEqual(frames / rate, expected, delta=2 / rate)
            self.assertAlmostEqual(page.evaluate('audio.duration'), expected, delta=2 / rate)
            self.assertTrue(page.evaluate('audio.paused && !LV.playing'))

    def test_render_export_it_of_a_native_score_reopens_as_tracker_notes(self):
        self.check_render_export_native_it(False)

    def test_render_export_it_repeats_and_endings_follow_performed_order(self):
        self.check_render_export_native_it(True)

    def test_render_export_it_percussion_keymaps_and_repeats(self):
        self.check_render_export_native_it(True, percussion=True)

    def test_render_export_it_technique_controls_and_standalone_audio(self):
        self.check_render_export_native_it(True, percussion=True, techniques=True)

    def test_render_export_it_pitch_controls_and_warning(self):
        self.check_render_export_it_pitch_controls(False)

    def test_render_export_it_whammy_control_and_warning(self):
        self.check_render_export_it_pitch_controls(True)

    def test_render_export_it_repetition_controls_and_warning(self):
        from tests.test_tablature_sync import native_repetition_it_song, repetition_render_metrics, it_cells
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song = native_repetition_it_song()
        song['samples'][1]['file'], song['samples'][2]['file'] = 'a.wav', 'b.wav'
        edits = [(0,'trill',16),(1,'tremolo_picking',32),(3,'trill',4)]
        for index, flag, value in edits:
            song['score']['patterns']['a']['beats'][index]['notes'][0].pop(flag)
        with mock.patch.object(page_fixture,'sine',lambda hz:tone(hz*441/440)), self.muted_page(api.to_yaml(song)) as (page,state,folder):
            page.evaluate("tab('tab');setEdit(true)")
            for index, flag, value in edits:
                identity = song['score']['patterns']['a']['beats'][index]['notes'][0]['id']
                page.wait_for_selector(f'.vt-tab-grid [data-note={identity}]')
                page.click(f'.vt-tab-grid [data-note={identity}]')
                page.select_option('[data-ui=repetition-type]',flag)
                if flag=='trill': page.fill('[data-ui=trill-fret]','2')
                page.select_option('[data-ui=repetition-value]',str(value))
                page.click('[data-action=repetition]')
                self.settled(page,f'SCORE.view.score.patterns.a.beats[{index}].notes[0].{flag}?.value==={value}')
            before = (folder/'song.yaml').read_bytes(),len(state.history)
            page.click('[data-t=export]')
            page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'pulse-output'))
            page.fill('#export-name','pulses')
            page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            self.assertIn('IT repetition:',page.inner_text('#export-result'))
            data = (folder/'pulse-output/pulses.it').read_bytes()
            self.assertEqual(sum(n is not None and n<120 for _,_,n,*_ in it_cells(data)[0]),14)
            pair = api.prepare_playback(folder/'song.yaml',sample_rate=48000)
            renders = []
            for backing,plan in [(pair['backing_it'],pair['plan']),(data,None)]:
                with LoadedModule(backing,48000,1,plan=plan) as module:
                    renders.append(module.render(rate=48000,oversample=1,max_seconds=2.2))
            metrics = repetition_render_metrics(*renders,48000,pair['plan'])
            self.assertLess(max(a['settled_rms_error'] for a in metrics['attacks']),.025,metrics)
            self.assertTrue(all(a['shift_frames']==0 for a in metrics['attacks']),metrics)
            self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history)),before)

    def test_render_export_it_harmonic_controls_layers_and_audio(self):
        from tests.test_tablature_sync import native_harmonic_it_song, harmonic_render_metrics, it_cells
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song=native_harmonic_it_song()
        song['samples'][1]['file']='a.wav'
        edits=[(i,b['notes'][0].pop('harmonic')) for i,b in enumerate(song['score']['patterns']['a']['beats'])]
        with mock.patch.object(page_fixture,'sine',lambda _:tone(441)), self.muted_page(api.to_yaml(song)) as (page,state,folder):
            page.evaluate("tab('tab');setEdit(true)")
            for index,value in [(0,dict(type='semi',data=0))]+edits:
                page.wait_for_selector(f'.vt-tab-grid [data-note=h{index}]')
                page.click(f'.vt-tab-grid [data-note=h{index}]')
                page.select_option('[data-ui=harmonic-type]',value['type'])
                if value['type']!='natural': page.select_option('[data-ui=harmonic-data]',str(value['data']))
                page.click('[data-action=harmonic]')
                self.settled(page,f"SCORE.view.score.patterns.a.beats[{index}].notes[0].harmonic?.type==='{value['type']}'")
                self.assertIn(value['type']+' harmonic',page.get_attribute(f'.vt-tab-grid [data-note=h{index}]','title'))
            before=(folder/'song.yaml').read_bytes(),len(state.history)
            page.click('[data-t=export]'); page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'harmonic-output')); page.fill('#export-name','harmonics')
            page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            data=(folder/'harmonic-output/harmonics.it').read_bytes()
            self.assertEqual(sum(n is not None and n<120 for _,_,n,*_ in it_cells(data)[0]),14)
            pair=api.prepare_playback(folder/'song.yaml',sample_rate=48000)
            renders=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,48000,1,plan=plan) as mod:
                    renders.append(mod.render(rate=48000,oversample=1,max_seconds=4.2))
            metrics=harmonic_render_metrics(*renders,48000,pair['plan'])
            self.assertLess(max(a['settled_error'] for a in metrics['attacks']),.02,metrics)
            self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history)),before)

    def test_render_export_it_articulation_controls_warning_audio_and_undo(self):
        from tests.test_tablature_sync import native_articulations_it_song, swing_render_metrics
        from tests.test_pipeline import sine as tone
        song = native_articulations_it_song()
        song['samples'][1]['file'] = 'a.wav'; song['samples'][2]['file'] = 'b.wav'
        for b in song['score']['patterns']['a']['beats']:
            for flag in ('tapping', 'slapping', 'popping'): b['notes'][0].pop(flag, None)
        with mock.patch.object(page_fixture, 'sine', lambda hz: tone(hz*441/440)), self.muted_page(api.to_yaml(song)) as (page, state, folder):
            before = (folder/'song.yaml').read_bytes()
            baseline = api.compile_song(folder/'song.yaml')[0]
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.evaluate("tab('tab');setEdit(true)"); page.wait_for_selector('.vt-tab-grid [data-note=e0]')
            self.capture_engraving(page)
            for identity, flag in zip(('e0', 'e1', 's0'), ('tapping', 'slapping', 'popping')):
                page.click(f'.vt-tab-grid [data-note={identity}]')
                page.select_option('[data-ui=tap-slap-pop]', flag); page.click('[data-action=tap-slap-pop]')
                self.settled(page, f'SCORE.view.score.patterns.a.beats.find(b=>b.id==={json.dumps(identity)}).notes[0].{flag}')
                self.assertEqual(page.input_value('[data-ui=tap-slap-pop]'), flag)
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            page.click('[data-t=export]'); page.select_option('#export-format', 'it')
            page.fill('#export-dest', str(folder/'marks-output')); page.fill('#export-name', 'marks'); page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)", timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'), 'done', page.evaluate('S.export'))
            self.assertIn('IT notation: tapping, slapping, popping markings omitted', page.inner_text('#export-result'))
            data = (folder/'marks-output/marks.it').read_bytes()
            self.assertEqual(data, baseline)
            swing_render_metrics(folder/'song.yaml', data, 48000)
            page.evaluate("tab('tab')")
            for _ in range(3):
                revision = page.evaluate('SCORE.view.revision'); page.click('[data-action=undo]')
                self.settled(page, f'SCORE.view.revision!=={json.dumps(revision)}')
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_render_export_it_fade_control_warning_audio_and_undo(self):
        from tests.test_tablature_sync import native_fade_it_song,fade_render_metrics
        from tests.test_pipeline import sine as tone
        song=native_fade_it_song();song['samples'][1]['file']='a.wav';song['samples'][2]['file']='b.wav'
        song['score']['patterns']['a']['beats'][0]['notes'][0].pop('fade_in')
        with mock.patch.object(page_fixture,'sine',lambda hz:tone(hz*441/440)),self.muted_page(api.to_yaml(song)) as (page,state,folder):
            before=(folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-grid [data-note=fade]')
            self.capture_engraving(page);page.click('.vt-tab-grid [data-note=fade]');page.click('[data-action=fade-in]')
            self.settled(page,'SCORE.view.score.patterns.a.beats[0].notes[0].fade_in')
            self.assertEqual(page.get_attribute('[data-action=fade-in]','aria-pressed'),'true')
            self.assertTrue(any(e['type']=='gain' for e in state.mod.native_score['plan']['events']))
            page.click('[data-t=export]');page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'fade-output'));page.fill('#export-name','fade');page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            self.assertIn('IT fade_in:',page.inner_text('#export-result'))
            fade_render_metrics(folder/'song.yaml',(folder/'fade-output/fade.it').read_bytes(),48000)
            page.evaluate("tab('tab')");page.click('[data-action=undo]')
            self.settled(page,'!SCORE.view.score.patterns.a.beats[0].notes[0].fade_in')
            self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_render_export_it_swing_controls_and_standalone_audio(self):
        from tests.test_tablature_sync import native_swing_it_song,swing_render_metrics,it_cells
        from tests.test_pipeline import sine as tone
        song=native_swing_it_song();song['samples'][1]['file']='a.wav';song['samples'][2]['file']='b.wav'
        for m in song['score']['measures']:m.pop('swing')
        with mock.patch.object(page_fixture,'sine',lambda hz:tone(hz*441/440)),self.muted_page(api.to_yaml(song)) as (page,state,folder):
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page);self.open_panel(page,'measures')
            for index,mode in enumerate(('eighth','sixteenth')):
                page.select_option('[data-ui=measure]',mode);page.select_option('[data-ui=measure-swing]',mode)
                page.click('.vt-tab-measures button[type=submit]')
                self.settled(page,f'SCORE.view.score.measures[{index}].swing==="{mode}"')
                self.assertEqual(page.input_value('[data-ui=measure-swing]'),mode)
            self.assertEqual(page.evaluate('tabRendered.masterBars.slice(0,2).map(b=>b.tripletFeel)'),
                page.evaluate('[alphaTab.model.TripletFeel.Triplet8th,alphaTab.model.TripletFeel.Triplet16th]'))
            before=(folder/'song.yaml').read_bytes(),len(state.history)
            page.click('[data-t=export]');page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'swing-output'));page.fill('#export-name','swing');page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            data=(folder/'swing-output/swing.it').read_bytes()
            self.assertEqual(sum(n is not None and n<120 for _,_,n,*_ in it_cells(data)[0]),5)
            swing_render_metrics(folder/'song.yaml',data,48000)
            self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history)),before)

    def test_render_export_it_stroke_controls_and_standalone_audio(self):
        from tests.test_tablature_sync import native_stroke_it_song,stroke_render_metrics,it_cells
        from tests.test_pipeline import sine as tone
        song=native_stroke_it_song();song['samples'][1]['file']='a.wav'
        for b in song['score']['patterns']['a']['beats']: b.pop('stroke',None)
        with mock.patch.object(page_fixture,'sine',lambda _:tone(441)),self.muted_page(api.to_yaml(song)) as (page,state,folder):
            page.evaluate("tab('tab');setEdit(true)")
            for index,direction in enumerate(('down','up')):
                page.wait_for_selector(f'.vt-tab-grid [data-note={direction}1]')
                page.click(f'.vt-tab-grid [data-note={direction}1]')
                page.select_option('[data-ui=stroke-direction]',direction)
                page.select_option('[data-ui=stroke-value]','4');page.click('[data-action=stroke]')
                self.settled(page,f'SCORE.view.score.patterns.a.beats[{index}].stroke?.direction==="{direction}"')
                self.assertEqual(page.input_value('[data-ui=stroke-direction]'),direction)
            before=(folder/'song.yaml').read_bytes(),len(state.history)
            page.click('[data-t=export]');page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'stroke-output'));page.fill('#export-name','strokes');page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            data=(folder/'stroke-output/strokes.it').read_bytes()
            self.assertEqual(sum(n is not None and n<120 for _,_,n,*_ in it_cells(data)[0]),9)
            stroke_render_metrics(folder/'song.yaml',data,48000)
            self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history)),before)

    def test_render_export_it_grace_controls_and_standalone_audio(self):
        from tests.test_tablature_sync import native_grace_it_song,repetition_render_metrics,it_cells
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song=native_grace_it_song()
        song['samples'][1]['file'],song['samples'][2]['file']='a.wav','b.wav'
        edits=[(i,b['notes'][0].pop('grace')) for i,b in enumerate(song['score']['patterns']['a']['beats'])]
        with mock.patch.object(page_fixture,'sine',lambda hz:tone(hz*441/440)),self.muted_page(api.to_yaml(song)) as (page,state,folder):
            page.evaluate("tab('tab');setEdit(true)")
            for index,value in edits:
                nid=song['score']['patterns']['a']['beats'][index]['notes'][0]['id']
                page.wait_for_selector(f'.vt-tab-grid [data-note={nid}]'); page.click(f'.vt-tab-grid [data-note={nid}]')
                page.select_option('[data-ui=grace-kind]','grace')
                page.fill('[data-ui=grace-fret]',str(value['fret']))
                page.fill('[data-ui=grace-velocity]',str(value['velocity']))
                page.select_option('[data-ui=grace-value]',str(value['value']))
                page.select_option('[data-ui=grace-timing]','on' if value['on_beat'] else 'before')
                page.select_option('[data-ui=grace-transition]',value['transition'])
                page.click('[data-action=grace]')
                self.settled(page,f'SCORE.view.score.patterns.a.beats[{index}].notes[0].grace?.value==={value["value"]}')
                self.assertEqual(page.input_value('[data-ui=grace-velocity]'),str(value['velocity']))
            before=(folder/'song.yaml').read_bytes(),len(state.history)
            page.click('[data-t=export]');page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'grace-output'));page.fill('#export-name','grace');page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            data=(folder/'grace-output/grace.it').read_bytes()
            self.assertEqual(sum(n is not None and n<120 for _,_,n,*_ in it_cells(data)[0]),6)
            pair=api.prepare_playback(folder/'song.yaml',sample_rate=48000)
            renders=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,48000,1,plan=plan) as mod:
                    renders.append(mod.render(rate=48000,oversample=1,max_seconds=2.2))
            metrics=repetition_render_metrics(*renders,48000,pair['plan'])
            self.assertLess(max(a['settled_rms_error'] for a in metrics['attacks']),.035)
            self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history)),before)

    def test_time_signature_to_the_end_reflows_notes_keep_their_times(self):
        """TuxGuitar's time signature from bar 2 to the end on the four-bar piece: 3/4 bars, notes at the same times,
        one bar added for the last beat; Pattern, the live engine's onsets and the engraving all follow."""
        from vulturetracker.notation import parse_cell
        with self.muted_page(api.to_yaml(self.four_bar_song())) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            onsets = lambda: sorted((e['frame'], e['pitch']) for e in state.mod.native_score['plan']['events'] if e['type'] == 'note_on')
            played = onsets()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_selector('.vt-tab-grid [data-note="note0"]')
            page.evaluate('async i=>{setCursor(i,0);await scoreRefresh()}', 1)
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'bar2')
            page.fill('[data-ui=meter-n]', '3')
            page.check('[data-ui=meter-to-end]')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, 'SCORE.view.orders.length === 5')
            self.assertEqual(page.inner_text('.vt-tab-status'),
                             'Time signature 3/4 from measure 2 to the end; notes keep their times, 1 measure added.')
            self.assertEqual(onsets(), played)   # what the live engine plays: every note at the same frame
            # Bar 3 (pattern G) now starts at quarter 7: bar 2's last quarter (F's fourth note, A3) opens it.
            self.assertEqual(parse_cell(state.pattern_rows(2, occurrence='bar3')['display_rows'][0][2]).note, 57)
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished && tabRendered.masterBars.length === 5')
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.orders.length === 4')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_score_playback_follow_orders_manual_edits_and_muted_transport(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module'].update(tempo=240, channels=[dict(name=f'String {i + 1}') for i in range(6)])
        names = ['C', 'F', 'G', 'C2']
        source['orders'] = names
        source['patterns'] = {name: dict(rows=48, data='') for name in names}
        score = source['score']
        score['order_ids'], score['ties'] = ['bar1', 'bar2', 'bar3', 'bar4'], []
        score['tracks']['guitar'].update(tuning=[64, 59, 55, 50, 45, 40], channels=list(range(6)))
        score['patterns'] = {name: dict(row_step=[1, 12], beats=[
            beat(f'b{i}', [i, 1], [dict(note(f'n{i}', pitch), velocity=64)])
            for i, pitch in enumerate(pitches)])
            for name, pitches in zip(names, [[60, 64, 67, 64], [53, 57, 60, 57], [55, 59, 62, 59], [60, 64, 67, 60]])}
        score['measures'] = [dict(id=f'm{i}', meter=[4, 4],
            **{'from': dict(occurrence=oid, at=[0, 1]), 'to': dict(occurrence=oid, at=[4, 1])})
            for i, oid in enumerate(score['order_ids'])]
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            plan = json.loads(json.dumps(state.mod.native_score['plan']))
            page.evaluate("tab('tab');setEdit(false)")
            page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.check('[data-ui=follow]')
            page.wait_for_function("document.querySelector('.vt-tab-score').dataset.bars==='4'")
            rendered = page.evaluate('tabRenderCount')
            page.fill('[data-ui=at]', '2')
            page.click('[data-action=go]')
            page.locator('#tab-editor').focus()
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.input_value('[data-ui=at]'), '3')
            page.keyboard.press('ArrowRight')
            self.settled(page, 'CUR.o===1')
            self.assertEqual(page.input_value('[data-ui=at]'), '0')
            page.keyboard.press('ArrowLeft')
            self.settled(page, 'CUR.o===0')
            self.assertEqual(page.input_value('[data-ui=at]'), '3')
            page.click('[data-action=measure-first]')
            page.check('[data-ui=follow]')
            cursor = page.evaluate('JSON.stringify(CUR)')
            score_requests = []
            page.on('request', lambda request: score_requests.append(request.url) if urlsplit(request.url).path == '/api/score' else None)

            def position(order):
                page.evaluate("""order=>{
                    LV.playing=true;LV.pos={order,row:0,occurrence:'bar'+(order+1)};
                    followScorePlayhead();
                }""", order)

            for order in (1, 2, 3, 0, 3):
                position(order)
                page.wait_for_function(f"document.querySelector('.vt-tab-playhead:not([hidden])')?.dataset.occurrence==='bar{order + 1}'")
                self.assertEqual(page.evaluate('JSON.stringify(CUR)'), cursor)
                self.assertEqual(page.evaluate('SCORE.view.order'), 0)
                self.assertEqual(page.evaluate('tabRendered.masterBars.length'), 4)
                self.assertEqual(page.evaluate('tabRenderCount'), rendered)
                self.assertNotIn('Velocity:', page.locator('.vt-tab-score').text_content())
            self.assertEqual(score_requests, [])
            page.click('[data-action=measure-last]')
            page.click('[data-action=measure-previous]')
            self.settled(page, 'SCORE.view.order===2')
            self.assertFalse(page.is_checked('[data-ui=follow]'))
            position(1)
            page.wait_for_timeout(150)
            self.assertEqual(page.evaluate('[SCORE.view.order,CUR.o]'), [2, 2])
            page.check('[data-ui=follow]')
            self.assertEqual(page.evaluate('SCORE.view.order'), 2)
            self.assertEqual(page.evaluate('CUR.o'), 2)
            page.click('[data-action=lyrics]')
            position(3)
            page.wait_for_timeout(150)
            self.assertEqual(page.evaluate('SCORE.view.order'), 2)
            page.click('[data-action=lyrics-close]')
            page.evaluate('setEdit(true)')
            protected = page.evaluate('JSON.stringify(CUR)')
            position(2)
            page.wait_for_timeout(150)
            self.assertEqual(page.evaluate('SCORE.view.order'), 2)
            self.assertEqual(page.evaluate('JSON.stringify(CUR)'), protected)
            page.evaluate('setEdit(false)')
            page.evaluate('setCursor(2,0);scoreRefresh()')
            self.settled(page, 'SCORE.view.order===2')
            page.fill('[data-ui=beat-text]', 'Unsaved cue')
            position(0)
            page.wait_for_timeout(150)
            self.assertEqual(page.input_value('[data-ui=beat-text]'), 'Unsaved cue')
            self.assertEqual(page.evaluate('SCORE.view.order'), 2)
            self.assertFalse(page.is_checked('[data-ui=follow]'))
            page.fill('[data-ui=beat-text]', '')
            page.check('[data-ui=follow]')
            page.evaluate("LV.playing=false;LV.pos=null")
            # The actual native engine runs with Chromium's output muted.
            page.evaluate("""async()=>{
                window.followedOrders=[];
                const follow=followScorePlayhead;
                followScorePlayhead=()=>{follow();const o=playPos()?.o;
                    if(followedOrders.at(-1)!==o)followedOrders.push(o)};
                await lvPlay(0,0);
            }""")
            page.wait_for_function('followedOrders.includes(3)', timeout=15000)
            self.assertEqual(page.evaluate('followedOrders.slice(0,4)'), [0, 1, 2, 3])
            page.evaluate('lvStop()')
            self.assertIsNone(page.evaluate('LV.err'))
            self.assertEqual(page.evaluate('tabRenderCount'), rendered)
            self.assertEqual(page.evaluate('tabRendered.masterBars.length'), 4)
            self.click_score_note(page, 3)
            self.settled(page, "CUR.o===3 && CUR.score.pattern==='C2' && CUR.score.note==='n0'")
            page.fill('[data-ui=fret]', '2')
            page.click('[data-action=fret]')
            self.settled(page, "SCORE.view.score.patterns.C2.beats[0].notes[0].pitch===61")
            self.assertEqual(state.song['score']['patterns']['C']['beats'][0]['notes'][0]['pitch'], 60)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.C2.beats[0].notes[0].pitch===60")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.mod.native_score['plan'], plan)

    def test_score_follow_repeat_occurrences_and_stale_messages(self):
        source = api.from_yaml(PRINT_SONG)
        # Full authored measures permit a real repeat expansion over the first
        # two patterns; later repeated pattern names have distinct occurrences.
        score = source['score']
        score['measures'] = [dict(id=f'm{i}', meter=[4, 4],
            **{'from': dict(occurrence=oid, at=[0, 1]), 'to': dict(occurrence=oid, at=[4, 1])})
            for i, oid in enumerate(score['order_ids'])]
        score['measures'][0]['repeat_open'] = True
        score['measures'][1]['repeat_close'] = 1
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            page.evaluate("tab('tab');setEdit(false)")
            page.wait_for_selector('.vt-tab-score svg')
            visits = page.evaluate('S.song.facts.playback_orders')
            self.assertEqual([v['source_occurrence'] for v in visits],
                             ['verse-1', 'bridge-1', 'verse-1', 'bridge-1', 'repeat-1', 'repeat-2'])
            cursor = page.evaluate('JSON.stringify(CUR)')
            for i, visit in enumerate(visits):
                page.evaluate("""i=>{
                    const v=S.song.facts.playback_orders[i];
                    LV.playing=true;LV.pos={order:i,row:0,sourceOrder:v.source_order,
                        sourceOccurrence:v.source_occurrence,sourceRow:0,playId:v.id,pass:v.pass,
                        revision:S.playback_revision};followScorePlayhead();
                }""", i)
                order = score['order_ids'].index(visit['source_occurrence'])
                page.wait_for_function("oid=>document.querySelector('.vt-tab-playhead:not([hidden])')?.dataset.occurrence===oid", arg=visit['source_occurrence'])
                self.assertEqual(page.get_attribute('.vt-tab-score', 'data-bars'), '4')
                self.assertEqual(page.evaluate('SCORE.view.order'), 0)
                self.assertEqual(page.evaluate('JSON.stringify(CUR)'), cursor)
            page.evaluate("LV.pos={...LV.pos,order:0,revision:'stale'};followScorePlayhead()")
            self.assertTrue(page.locator('.vt-tab-playhead').is_hidden())
            page.evaluate('LV.playing=false;LV.pos=null;followScorePlayhead()')
            self.assertEqual(page.evaluate('SCORE.view.order'), 0)

    def test_repeated_context_live_ui_report_stays_under_server_limit(self):
        from tests.test_tablature_sync import repeat_song
        from tests.test_tablature import beat, note
        source = repeat_song()
        source['samples'][1]['file'] = 'a.wav'
        source['samples'][2] = dict(file='b.wav', loop=dict(start=0, end=RATE // 10))
        source['instruments'][2] = dict(sample=2)
        first = source['score']['patterns']['a']['beats'][0]['notes'][0]
        first.update(let_ring=True, trill=dict(fret=2, value=16), velocity=95)
        source['score']['patterns']['a']['beats'].extend([
            beat('other', [1, 1], [dict(note('other', 66, 1, 2), instrument=2, velocity=83)]),
            beat('rest', [2, 1], [])])
        with self.page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=head]')
            page.evaluate('async()=>{await lvPlay(0,0);LV.pos=null}')
            page.wait_for_function('LV.playing&&LV.pos?.scoreFrame>0&&playPos()?.playbackPlan&&!LV.err')
            raw_size = page.evaluate('JSON.stringify(playPos()).length')
            self.assertGreater(raw_size, 8192)
            # The old payload shape is concretely rejected by this same real server.
            bad_status = page.evaluate("""async()=>{
                const r=await fetch('/api/uistate',{method:'POST',headers:{'content-type':'application/json'},
                  body:JSON.stringify({song:S.song.path,state:{playback:{position:playPos()}}})});
                return r.status;
            }""")
            self.assertEqual(bad_status, 400)
            with page.expect_response(lambda r: r.url.endswith('/api/uistate')) as reported:
                page.evaluate('agReportUI()')
            self.assertEqual(reported.value.status, 200)
            report = reported.value.request.post_data_json['state']
            self.assertLess(len(json.dumps(report)), 8192)
            position = report['playback']['position']
            self.assertNotIn('playbackPlan', position)
            self.assertNotIn('visit', position)
            self.assertIsNotNone(position.get('playId'))
            self.assertIn(position['occurrence'], source['score']['order_ids'])
            print(f'repeat/context UI report: old position {raw_size} chars rejected HTTP 400; '
                  f'bounded state {len(json.dumps(report))} chars accepted HTTP 200')
            page.evaluate('lvStop()')

    def test_repeat_live_pass_maps_to_shared_source_and_rejects_disjoint_loop(self):
        import copy
        source = api.from_yaml(SONG)
        source['module']['tempo'] = 120
        source['patterns']['verse'] = dict(rows=48, data='')
        source['patterns']['bridge'] = dict(rows=48, data='')
        source['orders'] = ['verse', 'bridge', 'verse']
        source['score']['order_ids'] = ['A', 'B', 'C']
        source['score']['patterns']['bridge'] = copy.deepcopy(source['score']['patterns']['verse'])
        source['score']['measures'] = [
            dict(id=oid, meter=[4, 4], **{'from': dict(occurrence=oid, at=[0, 1])},
                 to=dict(occurrence=oid, at=[4, 1]), **flags)
            for oid, flags in [('A', dict(repeat_open=True)), ('B', dict(repeat_close=1)), ('C', {})]]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-b]')
            self.assertEqual(page.evaluate('S.song.facts.orders.length'), 3)
            self.assertEqual(page.evaluate('S.song.facts.playback_orders.map(v=>v.source_occurrence)'),
                             ['A', 'B', 'A', 'B', 'C'])
            self.assertEqual(page.evaluate('posAt(4.6).revision'), state.text_sha())
            self.assertEqual(page.evaluate("""async()=>{
              const p=posAt(4.6),r=await fetch('/api/sounding/'+p.o+'?'+new URLSearchParams({
                play_id:p.playId,revision:p.revision}));
              return r.status;
            }"""), 200)
            page.evaluate("""async()=>{
              await lvStart();
              const v=S.song.facts.playback_orders[2];
              LV.pos={order:2,row:12,sourceOrder:0,sourceOccurrence:'A',sourceRow:12,
                sourceAt:[1,1],sourceScoreRow:[12,1],playId:v.id,pass:v.pass,revision:LV.planRevision};
              await lvPlay(0,12);
            }""")
            page.wait_for_function("LV.playing&&LV.pos?.order===2&&LV.pos?.row>=12&&LV.oi===0")
            self.assertEqual(page.evaluate('[playPos().o,playPos().playOrder,playPos().occurrence]'),
                             [0, 2, 'A'])
            page.wait_for_function("document.querySelector('.vt-tab-grid [data-beat=\"beat-b\"]')?.classList.contains('playing')")
            page.evaluate("agCue({action:'pause'},S.song.path)")
            page.evaluate("addNote()")
            page.wait_for_function("S.notes?.length===1")
            self.assertGreaterEqual(page.evaluate('S.notes[0].time'), 4.5)
            page.evaluate("lvStop()")
            self.assertEqual(page.evaluate('CUR.o'), 0)
            # Source A's two visits are separated by B: never broaden its pattern loop.
            page.evaluate("lvLoopPattern()")
            page.wait_for_function("LV.err?.includes('disjoint')")
            self.assertFalse(page.evaluate('LV.playing'))
            page.evaluate("""async()=>{
              lvPatLoop=false;
              await scoreCommit({op:'note_set',pattern:'verse',beat:'beat-b',
                note:{id:'note-b',pitch:63,string:2,fret:4}});
            }""")
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].pitch===63")
            self.assertEqual(state.song['orders'], source['orders'])
            self.assertEqual(state.song['score']['order_ids'], ['A', 'B', 'C'])
            attacks = [e for e in state.mod.native_score['plan']['events']
                       if e['type'] == 'note_on' and e.get('note') == 'note-b' and e['pitch'] == 63]
            self.assertEqual(len(attacks), 3)  # Both A visits plus shared-pattern occurrence C.

    def test_repeat_fragments_live_offline_loop_note_and_source_edit(self):
        from tests.test_tablature_sync import repeat_fragment_song
        from vulturetracker import server
        source = repeat_fragment_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=later]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')  # Re-select invalidates the notation render cache.
            page.wait_for_function('window.tabRendered?.masterBars.length===2')
            self.assertEqual(page.evaluate('S.song.facts.orders.length'), 1)
            self.assertEqual(page.evaluate('S.song.facts.playback_orders.map(v=>v.rows)'), [24] * 4)
            self.assertEqual(page.evaluate('S.song.facts.playback_orders.map(v=>v.source_from)'), [[0, 1], [2, 1]] * 2)
            self.assertEqual(page.evaluate('patternPlaybackLoop(0)'), {'from': [0, 0], 'to': [3, 23]})
            self.assertEqual(page.evaluate('tabRendered.masterBars.map(b=>[b.isRepeatStart,b.repeatCount])'),
                             [[True, 0], [False, 2]])
            self.assertEqual(page.evaluate("""(()=>{
              const v=S.song.facts.playback_orders[3],p=posAt(v.start+v.row_times[6]+.001);
              return [p.o,p.row,p.playOrder,p.playRow];
            })()"""), [0, 30, 3, 6])
            pattern = page.evaluate("""async()=>{
              const r=await fetch('/api/pattern/0?occurrence=first');return {status:r.status,body:await r.json()};
            }""")
            self.assertEqual(pattern['status'], 200, pattern)
            self.assertEqual(len(pattern['body']['rows']), 48)
            page.evaluate("""async()=>{
              await lvStart();const v=S.song.facts.playback_orders[3];
              LV.pos={order:3,row:6,sourceOrder:0,sourceOccurrence:'first',sourceRow:30,
                sourceAt:[5,2],sourceScoreRow:[30,1],playId:v.id,pass:v.pass,revision:LV.planRevision};
              await lvPlay(0,30);
            }""")
            page.wait_for_function("LV.playing&&LV.pos?.order===3&&LV.pos.sourceRow>=30&&LV.oi===0")
            page.wait_for_function("document.querySelector('.vt-tab-grid [data-beat=later]')?.classList.contains('playing')")
            self.assertEqual(page.evaluate('playPos().row-playPos().playRow'), 24)
            self.assertEqual(page.evaluate('sourceVisit(0,30).row'), 6)
            self.assertAlmostEqual(page.evaluate('timeAt(0,30)'),
                                   page.evaluate('S.song.facts.playback_orders[3].start+S.song.facts.playback_orders[3].row_times[6]'))
            page.evaluate("agCue({action:'pause'},S.song.path)")
            page.evaluate('addNote()')
            page.wait_for_function('S.notes?.length===1')
            saved = page.evaluate('S.notes[0]')
            self.assertEqual(saved['play_order'], 3)
            self.assertEqual(saved['row'] - saved['play_row'], 24)
            timing = state.facts['playback_orders'][3]
            self.assertAlmostEqual(saved['time'], timing['start'] + timing['row_times'][saved['play_row']], delta=.011)
            page.evaluate('lvStop();lvLoopPattern()')
            page.wait_for_function('LV.playing&&lvPatLoop')
            self.assertEqual(page.evaluate('JSON.parse(LV.sent.loop)'), {'from': [0, 0], 'to': [3, 23]})
            page.evaluate('lvStop()')
            page.click('.vt-tab-grid [data-note=later]')
            self.assertEqual(page.evaluate('CUR.row'), 24)
            page.evaluate("""async()=>{await scoreCommit({op:'note_set',pattern:'a',beat:'later',
              note:{id:'later',pitch:67,string:1,fret:3}})}""")
            self.settled(page, 'SCORE.view.score.patterns.a.beats[1].notes[0].pitch===67')
            self.assertEqual(state.song['orders'], ['a'])
            self.assertEqual(state.song['score']['order_ids'], ['first'])
            self.assertEqual([e['pitch'] for e in state.mod.native_score['plan']['events']
                              if e['type'] == 'note_on' and e['note'] == 'later'], [67, 67])
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.patterns.a.beats[1].notes[0].pitch===66')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            self.assertEqual(len(state.facts['playback_orders']), 4)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_tempo_units_integer_midbar_imported_stale_repair_reopen(self):
        from vulturetracker import server
        source=self.four_bar_song(); source['module']['tempo']=91
        source['patterns']['C']['data']='\n'.join(f'{row:02}: ... .. ... '+('T78' if row==24 else '...') for row in range(48))
        units=[dict(base=4,dotted=True,value=61),dict(base=1,dotted=False,value=30),
               dict(base=32,dotted=True,value=640),dict(base=64,dotted=True,value=1280)]
        for measure,unit in zip(source['score']['measures'],units): measure['tempo_unit']=unit
        with self.muted_page(api.to_yaml(source),width=1920,height=1080) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before=state.song_path.read_bytes(); data=api.compile_song(state.song_path)[0]
            events=json.loads(json.dumps(state.mod.native_score['plan']['events']))
            errors=[]; page.on('pageerror',lambda e:errors.append(str(e)))
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page)
            expected=[('\ueca5\uecb7',61),('\ueca5',120),('\ueca2',30),('\uecab\uecb7',640),('\uecad\uecb7',1280)]
            marks=tempo_marks(page,'.vt-tab-score')
            self.assertEqual([(m['glyph'],m['value']) for m in marks],expected)
            self.assertGreater(marks[1]['left']-marks[0]['right'],0)
            preview=page.context.browser.new_page();preview.goto(self.print_url(page,state));self.print_ready(preview)
            self.assertEqual([(m['glyph'],m['value']) for m in tempo_marks(preview,'.vt-print-pages')],expected)
            preview.close()
            # Reopen uses saved units, never inverse-rounded 91/1.5 instead of 61.
            page.evaluate('async path=>{await openSong(path)}',str(state.song_path));state=server.Handler.state
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            self.assertEqual([(m['glyph'],m['value']) for m in tempo_marks(page,'.vt-tab-score')],expected)
            self.open_panel(page,'measures');page.select_option('[data-ui=measure]','bar1')
            page.click('.vt-tab-measures button[type=submit]');self.settled(page,'true')
            self.assertEqual(state.song['score']['measures'][0]['tempo_unit']['value'],61)
            self.assertEqual(state.song_path.read_bytes(),before)
            page.evaluate('async()=>{setCursor(3,0);await scoreRefresh()}')
            self.open_panel(page,'measures');page.select_option('[data-ui=measure]','bar4')
            self.assertEqual(page.input_value('[data-ui=tempo-unit]'),'64.')
            page.fill('[data-ui=tempo-bpm]','150');page.click('[data-action=tempo-set]')
            self.settled(page,"SCORE.view.tempo_commands.some(c=>c.pattern==='C2'&&c.bpm===150)")
            page.wait_for_function("!document.querySelector('[data-ui=tempo-warning]').hidden")
            self.assertIn('written tempo is stale',page.inner_text('[data-ui=tempo-effective]'))
            self.assertEqual(tempo_marks(page,'.vt-tab-score')[-1]['value'],150)
            self.assertEqual(state.song['score']['measures'][3]['tempo_unit'],units[3])
            stale=state.song_path.read_bytes()
            preview=page.context.browser.new_page();preview.goto(self.print_url(page,state));self.print_ready(preview)
            self.assertIn('Bar 4: written tempo is stale; showing 150',preview.inner_text('.vt-print-status'))
            self.assertEqual(tempo_marks(preview,'.vt-print-pages')[-1]['glyph'],'\ueca5');preview.close()
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page,'SCORE.view.score.measures[3].tempo_unit.value===1600')
            page.wait_for_function("document.querySelector('[data-ui=tempo-warning]').hidden")
            self.assertEqual(tempo_marks(page,'.vt-tab-score')[-1]['value'],1600)
            page.click('[data-action=undo]');self.settled(page,'SCORE.view.score.measures[3].tempo_unit.value===1280')
            self.assertEqual(state.song_path.read_bytes(),stale)
            page.click('[data-action=undo]');self.settled(page,"!SCORE.view.tempo_commands.some(c=>c.pattern==='C2')")
            self.assertEqual(state.song_path.read_bytes(),before)
            self.assertEqual(api.compile_song(state.song_path)[0],data)
            self.assertEqual(state.mod.native_score['plan']['events'],events)
            self.assertEqual(errors,[])

    def test_native_tempo_occurrence_start_shared_scope_refusal_and_all_uses(self):
        with self.page(NATIVE_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-0]')
            page.fill('[data-ui=at]', '1')
            page.click('[data-action=go]')
            self.open_panel(page, 'measures')
            self.assertEqual(page.input_value('[data-ui=measure]'), '')
            self.assertIn('Occurrence start · pass-1 · 0/1', page.inner_text('[data-ui=tempo-target]'))
            self.assertIn('3 uses', page.inner_text('[data-ui=tempo-help]'))
            self.assertEqual(page.input_value('[data-ui=tempo-scope]'), 'occurrence')
            page.fill('[data-ui=tempo-bpm]', '180')
            page.click('[data-action=tempo-set]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('Make unique')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.history, [])
            page.select_option('[data-ui=tempo-scope]', 'pattern')
            page.click('[data-action=tempo-set]')
            self.settled(page, "SCORE.view.tempo_commands?.some(c=>c.pattern==='verse'&&c.row===0&&c.bpm===180)")
            self.assertEqual(len(state.history), 1)
            self.assertEqual(state.song['orders'], ['verse'] * 3)
            self.assertEqual(state.mod.native_score['plan']['tempos'], [{'at': [0, 1], 'bpm': 180}])
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 180 BPM')
            page.click('[data-action=tempo-clear]')
            self.settled(page, "!SCORE.view.tempo_commands?.length")
            self.assertEqual(len(state.history), 2)
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 137 BPM')
            for _ in range(2):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_tempo_fractional_measure_start_refuses_without_write(self):
        source = api.from_yaml(SONG)
        source['patterns']['verse']['data'] = ''
        source['score']['measures'] = [dict(id='fractional', meter=[1, 4], **{
            'from': dict(occurrence='occ-verse', at=[1, 13]),
            'to': dict(occurrence='occ-verse', at=[14, 13])})]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-a]')
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'fractional')
            page.fill('[data-ui=tempo-bpm]', '180')
            page.click('[data-action=tempo-set]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('integral row')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.history, [])

    def test_native_listening_note_shows_tempo_row_time(self):
        source = api.from_yaml(SONG)
        source['module']['tempo'] = 120
        source['patterns']['verse']['data'] = ''.join(
            f"{row:02d}: ... .. ... {'T3C' if row == 12 else '...'}\n" for row in range(25))
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            result = page.evaluate("""async()=>await act('note',
                {order:0,row:12,text:'Tempo boundary fixture',source:'agent annotation'})""")
            self.assertEqual(result['time'], .5)
            page.click('[data-t=notes]')
            page.wait_for_function("document.querySelector('#notelist')?.textContent.includes('0:00.50')")
            self.assertIn('row 12', page.inner_text('#notelist'))
            self.assertEqual(page.input_value('#notelist input.note'), 'Tempo boundary fixture')
            self.assertEqual(json.loads(state.notes_path.read_text(encoding='utf-8'))['notes'][0]['time'], .5)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertFalse(page.evaluate('LV.playing'))

    def test_native_midi_page_harmonics_pitch_tempo_and_capacity_refusal(self):
        import mido
        from tests.test_tablature import beat
        from tests.test_tablature_sync import score_song
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['a'], ['first'], []
        source['patterns'].pop('b')
        source['score']['patterns'].pop('b')
        source['patterns']['a']['data'] = ''.join(
            f"{row:02d}: ... .. ... {'TB4' if row == 6 else '...'}\n" for row in range(48))
        source['score']['tracks']['guitar']['midi'] = {'program': 24, 'bank': 129}
        source['score']['patterns']['a']['beats'] = [beat('combined', [0, 1], [
            dict(id='harmonic', string=6, fret=12, pitch=52, velocity=95,
                 harmonic={'type': 'semi', 'data': 0},
                 bend={'points': [{'position': 0, 'value': 0}, {'position': 12, 'value': 4}]}),
            dict(id='independent', string=1, fret=0, pitch=64, velocity=73, vibrato=True)])]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = {name: (folder / name).read_bytes() for name in ('song.yaml', 'a.wav', 'b.wav')}
            dialogs, console_errors = [], []
            page.on('dialog', lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
            page.on('console', lambda message: console_errors.append(message.text) if message.type == 'error' else None)
            page.click('[data-t=tab]')
            page.wait_for_selector('.vt-tab-grid [data-note=harmonic]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function("window.tabRendered?.masterBars?.length > 0")
            self.assertEqual(page.evaluate("""tabRendered.masterBars.map(bar =>
                bar.tempoAutomations.map(tempo => [tempo.value, tempo.ratioPosition]))"""),
                [[[120, 0], [180, .125]]])
            page.wait_for_selector('.vt-tab-score svg')
            page.click('[data-t=export]')
            page.select_option('#export-format', 'mid')
            destination = folder / 'layered-midi'
            page.fill('#export-dest', str(destination))
            page.fill('#export-name', 'harmonic-tempo')
            page.select_option('#export-tail-mode', 'cut')
            page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)", timeout=20000)
            result = page.evaluate('S.export')
            self.assertEqual(result['status'], 'done', result)
            output = destination / 'harmonic-tempo.mid'
            self.assertEqual(result['files'], [str(output)])
            report = result['conversion']
            self.assertEqual((report['note_count'], report['quantized_events']), (4, 0))
            self.assertEqual([segment['source_bpm'] for segment in report['tempo']['segments']], [120, 180])
            self.assertTrue(page.locator('#export-result').is_visible())
            visible = page.inner_text('#export-result')
            self.assertIn('MIDI: 4 notes · 4 channels · exact beat timing · tempo 120 BPM', visible)
            self.assertIn('MIDI tempo rounds to integer microseconds per quarter', visible)
            self.assertIn('Pitch channels remain owned through their last in-range control', visible)
            midi = mido.MidiFile(output, charset='utf-8')
            events = []
            for track in midi.tracks:
                tick = 0
                for message in track:
                    tick += message.time
                    events.append((Fraction(tick, midi.ticks_per_beat), message))
            attacks = [(at, m.note, m.velocity, m.channel) for at, m in events if m.type == 'note_on']
            self.assertEqual(sorted((at, pitch, velocity) for at, pitch, velocity, _ in attacks),
                             [(0, 52, 31), (0, 52, 47), (0, 64, 73), (0, 64, 95)])
            self.assertEqual(len({channel for _, _, _, channel in attacks}), 4)
            self.assertNotIn(9, {channel for _, _, _, channel in attacks})
            self.assertEqual([(at, m.tempo) for at, m in events if m.type == 'set_tempo'],
                             [(Fraction(0), 500000), (Fraction(1, 2), 333333)])
            plan = state.mod.native_score['plan']
            for voice in report['voices']:
                channel = voice['midi_channel']
                channel_events = [(at, m) for at, m in events if getattr(m, 'channel', None) == channel]
                self.assertEqual([(at, m.note) for at, m in channel_events if m.type == 'note_off'],
                                 [(Fraction(1), voice['pitch'])])
                rpn = [(m.control, m.value) for _, m in channel_events if m.type == 'control_change'
                       and m.control in (101, 100, 6, 38)]
                self.assertEqual(rpn, [(101, 0), (100, 0), (6, 12), (38, 0), (101, 127), (100, 127)])
                expected_pitch = [(Fraction(*e['at']), int(e['semitones'] * 8192 / 12))
                                  for e in plan['events'] if e['type'] == 'pitch' and e['id'] == voice['id']]
                self.assertEqual([(at, m.pitch) for at, m in channel_events if m.type == 'pitchwheel'],
                                 [(Fraction(0), 0), *expected_pitch, (Fraction(*voice['controls_end']), 0)])
                kinds = [m.type for at, m in channel_events if at == 0]
                self.assertLess(kinds.index('program_change'), kinds.index('note_on'))
                self.assertLess(kinds.index('pitchwheel'), kinds.index('note_on'))
            self.assertEqual({name: (folder / name).read_bytes() for name in before}, before)
            self.assertEqual((dialogs, console_errors), ([], []))
            self.assertFalse(page.evaluate('LV.playing'))
        # Six semi harmonics require 18 independent channels. The same real
        # export form must refuse before creating a destination or partial file.
        source['score']['patterns']['a']['beats'][0]['notes'] = [
            dict(id=f'layer{i}', string=i + 1, fret=0, pitch=pitch, velocity=95, harmonic={'type': 'semi'})
            for i, pitch in enumerate(source['score']['tracks']['guitar']['tuning'])]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            destination = folder / 'capacity-refusal'
            page.on('dialog', lambda dialog: dialog.accept())
            page.click('[data-t=export]')
            page.select_option('#export-format', 'mid')
            page.fill('#export-dest', str(destination))
            page.fill('#export-name', 'too-many-layers')
            with page.expect_response(lambda response: response.url.endswith('/api/export')) as response:
                with page.expect_event('dialog') as refusal:
                    page.click('#export-go')
            self.assertEqual(response.value.status, 400)
            self.assertIn('more than 15 independent melodic channels', refusal.value.message)
            self.assertIn('multiport routing is not enabled', refusal.value.message)
            page.wait_for_function("!$('export-go').disabled")
            self.assertIsNone(state.export_job)
            self.assertIsNone(state.export_result)
            self.assertFalse(destination.exists())
            self.assertFalse(list(folder.rglob('*.mid')))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertFalse(page.evaluate('LV.playing'))

    def test_native_tg_page_export_rejection_archive_import_and_playback(self):
        from tests.test_tablature_sync import score_song
        from vulturetracker import server
        from vulturetracker.tgimport import read_tg
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['patterns']['a']['data'] = ''
        source['score']['tracks']['guitar']['midi'] = {'program': 24, 'bank': 129}
        for pattern in source['score']['patterns'].values():
            for beat in pattern['beats']:
                for note in beat['notes']:
                    note['velocity'] = 95
        # TuxGuitar closes a gap between written beats on opening, so the writer refuses one: fill 2 to 3.5.
        source['score']['patterns']['a']['beats'].append(dict(id='gap-rest', track='guitar', voice=0, at=[2, 1],
                                                              written=dict(value=4, dots=1, tuplet=[1, 1]), notes=[]))
        source['score']['measures'] = [
            {'id': f'm{i}', 'meter': [4, 4], 'from': {'occurrence': oid, 'at': [0, 1]},
             'to': {'occurrence': oid, 'at': [4, 1]}}
            for i, oid in enumerate(source['score']['order_ids'])]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            destination = folder / 'tg-output'
            dialogs = []
            def accept_dialog(dialog):
                dialogs.append(dialog.message)
                dialog.accept()
            page.on('dialog', accept_dialog)
            page.click('[data-t=export]')
            page.select_option('#export-format', 'tg')
            page.fill('#export-dest', str(destination))
            page.fill('#export-name', 'rejected')
            page.check('#export-stems')
            with page.expect_response(lambda r: r.url.endswith('/api/export')) as response:
                page.click('#export-go')
            rejection = response.value.json()
            self.assertIn('no stems or repeat', rejection['error'])
            page.wait_for_function("!$('export-go').disabled")
            self.assertTrue(any('no stems or repeat' in message for message in dialogs))
            self.assertFalse((destination / 'rejected.tg').exists())
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.uncheck('#export-stems')
            page.fill('#export-name', 'archive')
            page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)", timeout=20000)
            result = page.evaluate('S.export')
            self.assertEqual(result['status'], 'done', result)
            output = destination / 'archive.tg'
            self.assertEqual(result['files'], [str(output)])
            self.assertIn('TuxGuitar: 7 notes · 1 tracks · 2 measures', page.inner_text('#export-result'))
            archive = output.read_bytes()
            decoded, _ = read_tg(archive)
            self.assertEqual(len(decoded['score']['measures']), 2)
            self.assertEqual(next(iter(decoded['score']['tracks'].values()))['midi'], {'program': 24, 'bank': 129})
            decoded_notes = [n for p in decoded['score']['patterns'].values() for b in p['beats'] for n in b['notes']]
            self.assertEqual(len(decoded_notes), 7)
            self.assertTrue(all(n['velocity'] == 95 for n in decoded_notes))
            self.assertEqual(len(decoded['score']['ties']), 1)
            page.evaluate('renderStart()')
            page.wait_for_selector('#imppath')
            page.fill('#imppath', str(output))
            page.uncheck('#impnative')  # Current .tg import remains native regardless of the GP checkbox.
            with page.expect_response(lambda r: r.url.endswith('/api/import')) as response:
                page.press('#imppath', 'Enter')
            imported_result = response.value.json()
            self.assertNotIn('error', imported_result)
            self.assertEqual(imported_result['path'], str(destination / 'archive.yaml'))
            page.wait_for_function(f"!$('startmodal').classList.contains('on') && S?.song?.path==={json.dumps(imported_result['path'])}")
            imported = server.Handler.state
            self.assertIsNone(imported.error)
            self.assertIsNotNone(imported.mod.native_score)
            self.assertEqual(imported.song['score'], decoded['score'])
            self.assertEqual(len(list((destination / 'archive_samples').glob('*.wav'))), 7)
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-grid [data-note]:not([data-note=""])')
            page.wait_for_selector('.vt-tab-score svg')
            self.assertNotIn('rendering failed', page.inner_text('.vt-tab-status'))
            page.evaluate('async()=>{setSpeed(1);await lvPlay(0,0)}')
            page.wait_for_function("""()=>{
                if(!LV.playing || LV.err || !LV.an || !LV.pos?.scoreFrame)return false;
                const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                return Math.max(...x.map(Math.abs))>.0001;
            }""")
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            self.assertEqual(output.read_bytes(), archive)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(imported.history, [])

    def test_native_section_wav_export_from_page(self):
        with self.page(NATIVE_SONG + 'sections:\n  First: [0, 1]\n') as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            destination = folder / 'section-export'
            page.click('[data-t="export"]')
            self.assertEqual(page.input_value('#export-format'), 'wav')
            page.fill('#export-dest', str(destination))
            page.fill('#export-name', 'first-section')
            page.select_option('#export-region', 'First')
            page.select_option('#export-tail-mode', 'cut')
            page.check('#export-stems')
            page.click('#export-go')
            page.wait_for_function("['done','error','cancelled'].includes(S.export?.status)", timeout=20000)
            result = page.evaluate('S.export')
            self.assertEqual(result['status'], 'done', result)
            files = [Path(p) for p in result['files']]
            self.assertEqual(len(files), 2)  # Song plus the guitar channel's aligned stem.
            self.assertEqual(set(files), set(destination.rglob('*.wav')))
            self.assertEqual(result['done'], result['total'])
            exact_frames = Fraction(4 * 60 * 44100, 137)
            expected_frames = (2 * exact_frames.numerator + exact_frames.denominator) // (2 * exact_frames.denominator)
            for path in files:
                with wave.open(str(path), 'rb') as output:
                    self.assertEqual(output.getframerate(), 44100)
                    self.assertEqual(output.getnchannels(), 2)
                    self.assertEqual(output.getsampwidth(), 2)
                    self.assertEqual(output.getnframes(), expected_frames)
                    self.assertTrue(any(output.readframes(expected_frames)))
            self.assertIn('done', page.inner_text('#export-result'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_selection_transport_and_rounded_frame_playhead(self):
        with self.muted_page(NATIVE_SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_function("SCORE.view?.native && document.querySelector('.vt-tab-grid [data-note=\"note-1\"]')")
            page.wait_for_selector('.vt-tab-score svg')
            page.click('.vt-tab-grid [data-note="note-1"]')
            selection = page.evaluate('CUR.score')
            self.assertEqual({k: selection[k] for k in ('id', 'occurrence', 'beat', 'note', 'track', 'voice', 'string', 'at', 'row')},
                             dict(id='pass-1/note-1', occurrence='pass-1', beat='beat-1', note='note-1',
                                  track='guitar', voice=0, string=1, at=[4, 13], row=[48, 13]))
            self.assertEqual(page.evaluate('CUR.row'), 3)  # Pattern's containing row is display-only.
            page.evaluate("async () => {SCORE.key=null;await scoreRefresh()}")
            self.assertEqual(page.evaluate('CUR.score'), selection)
            self.assertEqual(page.input_value('[data-ui=at]'), '4/13')
            page.evaluate("() => {lvPlay=(order,row)=>{window.tabTransport={order,row}}}")
            page.click('[data-action=play]')
            self.assertEqual(page.evaluate('window.tabTransport'), dict(order=0, row=[48, 13]))
            page.locator('#tab-editor').focus()
            page.keyboard.press('Space')
            self.assertEqual(page.evaluate('window.tabTransport'), dict(order=0, row=[48, 13]))

            # Repeated patterns carry occurrence identity through refresh and selection.
            page.evaluate("async () => {setCursor(2,0,0,0);await scoreRefresh()}")
            self.settled(page, 'SCORE.view.order===2')
            page.click('.vt-tab-grid [data-note="note-1"]')
            self.assertEqual(page.evaluate('CUR.score.id'), 'pass-3/note-1')
            page.evaluate("SCORE.editor.setSelection({order:2,occurrence:'pass-2',at:[0,1],track:'guitar'})")
            self.assertEqual(page.input_value('[data-ui=at]'), '4/13')
            page.click('[data-action=play]')
            self.assertEqual(page.evaluate('window.tabTransport'), dict(order=2, row=[48, 13]))

            # Choose an onset whose half-up frame lies just before its musical time.
            rate, tempo = 48000, 137
            origin = Fraction(8)
            i = next(i for i in range(1, 13)
                     if (origin + Fraction(4*i, 13)) * 60 * rate / tempo % 1 < Fraction(1, 2))
            exact = (origin + Fraction(4*i, 13)) * 60 * rate / tempo
            frame = (2*exact.numerator + exact.denominator) // (2*exact.denominator)
            local = Fraction(frame*tempo, 60*rate) - origin
            self.assertLess(local, Fraction(4*i, 13))
            position = dict(o=2, occurrence='pass-3', at=[local.numerator, local.denominator],
                            scoreFrame=frame, sampleRate=rate)
            page.evaluate("p => {window.tabPosition=p;playPos=()=>window.tabPosition;SCORE.editor.setPlayhead(p)}", position)
            page.wait_for_selector(f'.vt-tab-grid [data-note="note-{i}"].playing')
            page.wait_for_selector('.vt-tab-playhead:not([hidden])')
            self.assertEqual(page.get_attribute('.vt-tab-playhead', 'data-at'), f'{4*i}/13')
            position['scoreFrame'] = frame-1
            page.evaluate("p => {window.tabPosition=p;SCORE.editor.setPlayhead(p)}", position)
            page.wait_for_selector(f'.vt-tab-grid [data-note="note-{i-1}"].playing')
            # Hosts without a frame clock can provide exact rational row positions.
            position = dict(o=2, occurrence='pass-3', row=3, exactRow=[48, 13])
            page.evaluate("p => {window.tabPosition=p;SCORE.editor.setPlayhead(p)}", position)
            page.wait_for_selector('.vt-tab-grid [data-note="note-1"].playing')
            position['occurrence'] = 'pass-2'
            page.evaluate("p => {window.tabPosition=p;SCORE.editor.setPlayhead(p)}", position)
            self.assertEqual(page.locator('.vt-tab-grid .playing').count(), 0)
            self.assertTrue(page.is_hidden('.vt-tab-playhead'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_unmetered_navigation_uses_repeated_order_occurrences(self):
        song = SONG.replace('orders: [verse]', 'orders: [verse, verse]').replace(
            'order_ids: [occ-verse]', 'order_ids: [occ-verse, occ-repeat]')
        with self.page(song) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid button[data-note="note-a"]')
            page.keyboard.press('Control+ArrowRight')
            self.settled(page, "CUR.o===1 && CUR.row===0 && SCORE.view.order===1")
            self.assertEqual(page.evaluate('SCORE.view.score.order_ids[CUR.o]'), 'occ-repeat')
            page.keyboard.press('Control+ArrowRight')
            self.assertEqual(page.evaluate('CUR.o'), 1)
            page.keyboard.press('Control+ArrowLeft')
            self.settled(page, "CUR.o===0 && SCORE.view.order===0")
            self.assertEqual(state.history, [])

    def test_plain_arrows_cross_empty_and_repeated_occurrences_without_adoption(self):
        song = SONG.replace('voice: 0', 'voice: 1').replace('orders: [verse]',
            '  empty:\n    rows: 12\n    data: |\n'
            '      00: ... .. ... ... | D-5 01 ... D07\n'
            '      01: ... .. ... ... | ... .. ... ...\n'
            '      02: ... .. ... ... | ... .. ... ...\n'
            '      03: ... .. ... ... | ... .. ... ...\n'
            '      04: ... .. ... ... | === .. ... ...\n'
            'orders: [verse, empty, verse]').replace(
            'order_ids: [occ-verse]', 'order_ids: [occ-verse, occ-empty, occ-repeat]')
        with self.page(song) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            revision, raw = state.text_sha(), state.score_view()['raw_positions']
            page.evaluate("tab('tab')")
            page.wait_for_function('SCORE.view?.score && SCORE.editor')
            # The first option's label "1" equals the second option's value;
            # select by index to avoid Playwright's value-or-label ambiguity.
            page.select_option('[data-ui=voice]', index=1)
            page.click('.vt-tab-grid button[data-note="note-b"]')
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [0, 24, 1])
            page.keyboard.press('ArrowRight')
            self.settled(page, "CUR.o===1 && CUR.row===0 && SCORE.view.order===1")
            self.assertEqual(page.input_value('[data-ui=voice]'), '1')
            self.assertEqual(page.input_value('[data-ui=track]'), 'guitar')
            self.assertIn('string 2', page.inner_text('[data-ui=cursor]'))
            self.assertTrue(page.locator('[data-action=adopt]').is_disabled())
            # The empty order sits inside a 4/4 display bar: its fourth beat is a written rest starting at row 11.
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [1, 11, 1])
            page.keyboard.press('ArrowRight')
            self.settled(page, "CUR.o===2 && CUR.row===0 && SCORE.view.order===2")
            self.assertEqual(page.evaluate('SCORE.view.score.order_ids[CUR.o]'), 'occ-repeat')
            self.assertEqual(page.input_value('[data-ui=voice]'), '1')
            self.assertIn('string 2', page.inner_text('[data-ui=cursor]'))
            # This order starts at 37/12: the 4/4 display bar line at 48/12 splits its rest at row 11.
            for expected in (4, 11, 12, 24):
                page.keyboard.press('ArrowRight')
                self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [2, expected, 1])
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'), [2, 24])
            for expected in (12, 11, 4, 0):
                page.keyboard.press('ArrowLeft')
                self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [2, expected, 1])
            page.keyboard.press('ArrowLeft')
            self.settled(page, "CUR.o===1 && CUR.row===11 && SCORE.view.order===1")
            page.keyboard.press('ArrowLeft')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'), [1, 0])
            self.assertTrue(page.locator('[data-action=adopt]').is_disabled())
            page.keyboard.press('ArrowLeft')
            self.settled(page, "CUR.o===0 && CUR.row===24 && SCORE.view.order===0")
            for expected in (12, 8, 4, 0):
                page.keyboard.press('ArrowLeft')
                self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [0, expected, 1])
            page.keyboard.press('ArrowLeft')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'), [0, 0])
            page.fill('[data-ui=at]', '0')
            page.keyboard.press('ArrowRight')
            page.keyboard.press('ArrowLeft')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'), [0, 0])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.text_sha(), revision)
            self.assertEqual(state.score_view()['raw_positions'], raw)
            self.assertEqual((state.history, state.future), ([], []))


if __name__ == '__main__':
    unittest.main()
