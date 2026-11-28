"""Engraving, print preview, notation delivery, score view modes, and GP/MIDI UI export options."""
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
class TestTablatureEngravingPage(TablaturePageBase, unittest.TestCase):
    def test_tracker_whole_score_marker_scrolls_inside_score_pane(self):
        song = api.from_yaml(RAW_SONG)
        song.pop('score')
        song['orders'] = ['verse'] * 12
        with self.muted_page(api.to_yaml(song), width=900, height=800, compact=True, score_view=None) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score[data-preview-orders="12"][data-bars] svg')
            notes = len([p for p in state.score_view()['raw_positions'] if p['pattern_name'] == 'verse'])
            self.assertEqual(page.locator('.vt-tab-score').get_attribute('data-preview-notes'), str(notes * 12))
            page.evaluate("followScorePlayhead=()=>{};window.initialScoreSvg=document.querySelector('.vt-tab-score svg');document.activeElement.blur()")
            page.locator('#tab-editor').dispatch_event('wheel', dict(deltaY=100, deltaX=0))
            self.assertTrue(page.is_checked('[data-ui=follow]'))  # inspecting channels keeps horizontal follow
            vertical = page.evaluate("()=>{const e=document.querySelector('#tab-editor').closest('.main');e.scrollTop=100;return e.scrollTop;}")
            positions = []
            for order in (11, 0, 11):
                position = page.evaluate("""order=>{SCORE.editor.setPlayhead({o:order,row:24});
                    const m=document.querySelector('.vt-tab-playhead'),h=document.querySelector('.vt-tab-score'),
                        r=m.getBoundingClientRect(),v=h.getBoundingClientRect();
                    return [m.hidden,m.dataset.order,r.left>=v.left&&r.right<=v.right,h.scrollLeft,
                        initialScoreSvg===h.querySelector('svg')];}""", order)
                self.assertEqual(position[:3], [False, str(order), True])
                self.assertTrue(position[4])
                positions.append(position[3])
            self.assertGreater(positions[0], positions[1])
            self.assertEqual(page.evaluate("document.querySelector('#tab-editor').closest('.main').scrollTop"), vertical)
            page.locator('#tab-editor').dispatch_event('wheel', dict(deltaX=-100, deltaY=0))
            self.assertFalse(page.is_checked('[data-ui=follow]'))  # browsing time deliberately pauses follow
            page.evaluate('SCORE.editor.setPlayhead(null)')
            self.assertTrue(page.locator('.vt-tab-playhead').is_hidden())
            self.assertEqual((folder/'song.yaml').read_bytes(), original)

    def test_harmonic_articulation_labels_separated_controls_print_and_undo(self):
        from tests.test_tablature_sync import native_harmonic_it_song
        from tests.test_tablature import beat, note
        song = native_harmonic_it_song(); song['samples'][1]['file'] = 'a.wav'
        song['samples'][1]['loop']['end'] = 8820
        song['score']['patterns']['a']['beats'] = [
            dict(beat('artificial', [0,1], [dict(note('artificial',64,1,0), velocity=95, harmonic=dict(type='artificial',data=0))]), text='Keep cue'),
            beat('natural', [1,1], [dict(note('natural',76,1,12), velocity=95, harmonic=dict(type='natural'))]),
            beat('semi', [2,1], [dict(note('semi',64,1,0), velocity=95, harmonic=dict(type='semi',data=0))])]
        song['score']['patterns']['b']['beats'] = []
        with self.muted_page(api.to_yaml(song), width=1920, height=1080) as (page,state,folder):
            before = (folder/'song.yaml').read_bytes()
            baseline = api.compile_song(folder/'song.yaml')[0]
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.evaluate("tab('tab');setEdit(true)"); page.wait_for_selector('.vt-tab-grid [data-note=semi]')
            self.capture_engraving(page)
            for identity, flag in zip(('artificial','natural','semi'), ('tapping','slapping','popping')):
                page.click(f'.vt-tab-grid [data-note={identity}]')
                page.select_option('[data-ui=tap-slap-pop]',flag);page.click('[data-action=tap-slap-pop]')
                self.settled(page,f'SCORE.view.score.patterns.a.beats.find(b=>b.id==={json.dumps(identity)}).notes[0].{flag}')
            page.wait_for_function("[...document.querySelectorAll('.vt-tab-score svg text')].some(e=>e.textContent==='P')")
            print('editor label gaps', articulation_harmonic_boxes(page,'.vt-tab-score'))
            self.assertIn('Keep cue', page.inner_text('.vt-tab-score'))
            saved = (folder/'song.yaml').read_bytes()
            self.assertEqual(api.compile_song(folder/'song.yaml')[0],baseline)
            self.assertEqual(state.mod.native_score['plan']['events'],events)
            preview=page.context.browser.new_page(viewport={'width':1920,'height':1080})
            preview.goto(self.print_url(page,state));self.print_ready(preview)
            print('print label gaps', articulation_harmonic_boxes(preview,'.vt-print-pages'))
            self.assertIn('Keep cue',preview.inner_text('.vt-print-pages'))
            preview.locator('form button[type=submit]').click();self.print_ready(preview)
            articulation_harmonic_boxes(preview,'.vt-print-pages')  # Repeated render remains stable.
            preview.select_option('[name=notation]','tab')
            preview.locator('form button[type=submit]').click();self.print_ready(preview)
            print('TAB-only label gaps', articulation_harmonic_boxes(preview,'.vt-print-pages'))
            for scale in ('40','150'):
                preview.fill('[name=scale]',scale)
                preview.locator('form button[type=submit]').click();self.print_ready(preview)
                print('TAB-only scale',scale,articulation_harmonic_boxes(preview,'.vt-print-pages'))
            preview.close()
            self.assertEqual((folder/'song.yaml').read_bytes(),saved)
            for _ in range(3):
                revision=page.evaluate('SCORE.view.revision');page.click('[data-action=undo]')
                self.settled(page,f'SCORE.view.revision!=={json.dumps(revision)}')
            self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_compact_stroke_grace_annotations_preserve_cues_tooltips_and_print(self):
        from tests.test_tablature import note
        source=self.four_bar_song()
        patterns=source['score']['patterns']
        stroke=patterns['C']['beats'][3];stroke['stroke']=dict(direction='up',value=4)
        stroke['notes'].append(dict(note('brush',60,2,1),velocity=79))
        patterns['F']['beats'][0]['text']='Play softly'
        patterns['G']['beats'][0]['notes'][0]['grace']=dict(fret=2,value=16,velocity=63,on_beat=True,transition='hammer')
        with self.muted_page(api.to_yaml(source),width=1920,height=1080) as (page,state,folder):
            before=(folder/'song.yaml').read_bytes(),len(state.history)
            events=json.dumps(state.mod.native_score['plan'],sort_keys=True)
            page.evaluate("tab('tab');setEdit(false)")
            page.wait_for_selector('.vt-tab-score svg');self.capture_engraving(page)
            page.select_option('[data-ui=track]','guitar')
            page.wait_for_function('window.tabRendered && window.tabRenderApi?.boundsLookup')
            summary="""()=>{const beats=tabRendered.tracks.flatMap(t=>t.staves.flatMap(s=>s.bars.flatMap(b=>b.voices.flatMap(v=>v.beats))));
                return {texts:beats.map(b=>b.text).filter(Boolean),brushes:beats.filter(b=>b.brushType!==0).length,
                    graces:beats.filter(b=>b.graceType!==0).length};}"""
            expected=dict(texts=['Play softly'],brushes=1,graces=1)
            self.assertEqual(page.evaluate(summary),expected)
            self.assertIn('Stroke up · 1/4',page.get_attribute('.vt-tab-grid [data-note=note3]','title'))
            page.evaluate('setCursor(2,0,0,0)');self.settled(page,'SCORE.view.order===2')
            self.assertIn('Grace fret 2, 1/16, velocity 63, on beat, hammer (notation only)',
                          page.get_attribute('.vt-tab-grid [data-note=note0]','title'))
            self.assertNotIn('Grace fret',page.inner_text('.vt-tab-score'))
            self.assertNotIn('Stroke up',page.inner_text('.vt-tab-score'))
            preview=page.context.browser.new_page(viewport={'width':1920,'height':1080})
            preview.goto(self.print_url(page,state));self.print_ready(preview);self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click();self.print_ready(preview)
            self.assertEqual(preview.evaluate(summary),expected)
            self.assertNotIn('Grace fret',preview.locator('body').inner_text())
            self.assertNotIn('Stroke up',preview.locator('body').inner_text())
            preview.close()
            self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history)),before)
            self.assertEqual(json.dumps(state.mod.native_score['plan'],sort_keys=True),events)

    def test_percussion_key_entry_lanes_controls_history_and_print(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name=f'Lane {i+1}') for i in range(5)]
        score = source['score']
        score['tracks']['guitar'].update(name='Drums', tuning=[0,0,0], channels=[0,1,2],
                                        midi=dict(bank=128, program=0))
        score['tracks']['strings'] = dict(tuning=[64,59], channels=[3,4], instrument=1)
        score['ties'] = []
        score['patterns']['verse']['beats'] = [
            beat(f'd{i}', [i,1], [note(f'key-{key}', key, 1, key)])
            for i, key in enumerate([36,38,42,46])] + [dict(beat('voice-rest', [0,1], []), voice=1)]
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            plan = json.loads(json.dumps(state.mod.native_score['plan']))
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-edit-caret:not([hidden])')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            self.assertEqual(page.locator('[data-ui=entry-label]').inner_text(), 'Drum key')
            self.assertTrue(page.locator('[data-ui=fret]').is_visible())
            self.assertTrue(page.locator('.vt-tab-grid').is_hidden())
            self.assertTrue(page.evaluate('tabRendered.tracks[0].staves[0].isPercussion'))
            self.assertFalse(page.evaluate('tabRendered.tracks[0].staves[0].showTablature'))
            self.assertFalse(page.locator('.vt-tab-score svg').evaluate_all(
                "nodes=>nodes.some(e=>/NaN|undefined/.test(e.outerHTML))"))
            self.click_score_note(page, 2)
            self.settled(page, "CUR.o===2 && CUR.score.note==='key-36'")
            page.select_option('[data-ui=lane]', '2')
            page.locator('#tab-editor').focus()
            page.keyboard.type('100')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===2&&n.pitch===100&&n.fret===100)")
            page.keyboard.press('Shift+ArrowDown')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===3&&n.pitch===100)")
            self.assertEqual(page.locator('.vt-tab-edit-caret').get_attribute('data-string'), '3')
            revision = state.text_sha()
            page.fill('[data-ui=fret]', '101')
            page.click('[data-action=fret]')
            self.assertIn('1 to 100', page.locator('.vt-tab-status').inner_text())
            self.assertEqual(state.text_sha(), revision)
            page.locator('#tab-editor').focus()
            page.keyboard.press('e')
            self.assertIn('not supported on percussion', page.locator('.vt-tab-status').inner_text())
            self.assertEqual(state.text_sha(), revision)
            page.locator('.vt-tab-inspector > summary').click()
            page.fill('[data-ui=velocity]', '95')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===3&&n.velocity===95)")
            for action in ('bend','hammer','chord-diagram','stroke'):
                self.assertTrue(page.locator(f'[data-action="{action}"]').is_disabled(), action)
            for action in ('ghost','accent','heavy-accent','staccato','dead','palm-mute'):
                self.assertFalse(page.locator(f'[data-action="{action}"]').is_disabled(), action)
                page.click(f'[data-action="{action}"]')
                flag = action.replace('-', '_')
                self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===3&&n.{flag})")
            self.assertFalse(page.locator('[data-action=let-ring]').is_disabled())
            page.click('[data-action=let-ring]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===3&&n.let_ring&&!n.palm_mute&&!n.staccato)")
            page.fill('[data-ui=velocity]', '0')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===3&&n.velocity===0)")
            page.evaluate("window.drumPreview=[];lvNoteOn=(...args)=>drumPreview.push(args);lvNoteOff=()=>{}")
            page.click('[data-action=preview]')
            self.assertEqual(page.evaluate('drumPreview[0].slice(2)'), [100, 0])
            self.open_setup(page)
            self.assertTrue(page.locator('[data-ui=track-kind]').is_disabled())
            revision = state.text_sha()
            page.fill('[data-ui=midi-program]', '')
            page.click('.vt-tab-setup button[type=submit]')
            self.assertIn('explicit kit program', page.locator('.vt-tab-status').inner_text())
            self.assertEqual(state.text_sha(), revision)
            page.fill('[data-ui=midi-program]', '0')
            page.fill('[data-ui=display-name]', 'Drum lanes')
            page.click('.vt-tab-setup button[type=submit]')
            self.settled(page, "SCORE.view.score.tracks.guitar.name==='Drum lanes'")
            self.assertEqual(state.song['score']['tracks']['guitar']['midi']['bank'], 128)
            page.click('[data-action=close-setup]')
            # Undo the exact edits through the shared history, then qualify print.
            while state.history:
                old = len(state.history)
                page.click('[data-action=undo]')
                page.wait_for_function('!EDQ.n && !SCORE.fetching')
                self.assertLess(len(state.history), old)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.select_option('[data-ui=voice]', index=1)
            page.select_option('[data-ui=lane]', '2')
            page.fill('[data-ui=fret]', '1')
            page.click('[data-action=fret]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[4].notes[0]?.pitch===1")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][4]['notes'][0]['string'], 2)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[4].notes.length===0")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.mod.native_score['plan'], plan)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state)); self.print_ready(preview)
            self.capture_engraving(preview)
            for mode in ('staff','tab','both'):
                preview.select_option('[name=notation]', mode)
                preview.get_by_role('button', name='Update preview', exact=True).click()
                self.print_ready(preview)
                self.assertEqual(preview.evaluate('[tabRendered.tracks[0].staves[0].showStandardNotation,tabRendered.tracks[0].staves[0].showTablature]'), [True, False])
                self.assertGreater(preview.locator('.vt-print-pages svg').count(), 0)
            preview.close()
            page.select_option('[data-ui=track]', 'strings')
            self.assertEqual(page.locator('[data-ui=entry-label]').inner_text(), 'Fret')
            self.assertTrue(page.locator('[data-ui=lane-label]').is_hidden())
            self.assertNotEqual(page.locator('[data-action=pitch-up]').get_attribute('title'), 'Not supported on percussion tracks')
            self.assertEqual(errors, [])

    def test_section_labels_track_names_and_rerender_overlays(self):
        source = self.four_bar_song()
        source['score']['tracks']['guitar']['name'] = 'Lead guitar'
        source['score']['measures'][0]['marker'] = dict(title='Opening')
        for pattern in source['score']['patterns'].values():
            for beat in pattern['beats']:
                for note in beat['notes']:
                    note['vibrato'] = True
        boxes = """selector => {
          const texts=[...document.querySelectorAll(selector+' svg text')];
          const marker=texts.find(e=>e.textContent==='Opening').getBoundingClientRect();
          const name=texts.find(e=>e.textContent==='Lead guitar').getBoundingClientRect();
          const wave=texts.find(e=>e.textContent.includes('\ueab2'));
          const canvas=document.createElement('canvas').getContext('2d');
          canvas.font=getComputedStyle(wave).font;
          const ink=canvas.measureText(wave.textContent);
          const top=new DOMPoint(0,-ink.actualBoundingBoxAscent).matrixTransform(wave.getScreenCTM()).y;
          return {clearance:top-marker.bottom,nameWidth:name.width,nameHeight:name.height};
        }"""
        with self.muted_page(api.to_yaml(source), width=1400, height=1000, compact=True) as (page, state, folder):
            before = state.song_path.read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score svg')
            page.evaluate('() => document.fonts.ready')
            layout = page.evaluate(boxes, '.vt-tab-score')
            self.assertGreater(layout['clearance'], 2, layout)
            self.assertGreater(layout['nameWidth'], layout['nameHeight'] * 3, layout)
            for opened in (False, True):
                page.locator('#part-sounds').evaluate('(e,v)=>e.open=v', opened)
                self.assertTrue(page.evaluate("document.querySelector('#part-sounds').getBoundingClientRect().bottom <= document.querySelector('#tab-editor').getBoundingClientRect().top"))
            page.locator('#part-sounds').evaluate('e=>e.open=false')
            # Resizing and rerendering must not turn our caret into an SVG part.
            for width in (1600, 1400):
                prev_w = page.evaluate("document.querySelector('.vt-tab-score .at-surface').getBoundingClientRect().width")
                page.set_viewport_size(dict(width=width, height=1000))
                page.wait_for_function(
                    "([w, prev]) => window.innerWidth === w && Math.abs(document.querySelector('.vt-tab-score .at-surface').getBoundingClientRect().width - prev) > 20",
                    arg=[width, prev_w],
                )
                page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                caret = page.locator('.vt-tab-edit-caret')
                self.assertEqual(caret.locator('svg').count(), 0)
                self.assertAlmostEqual(caret.bounding_box()['width'], 20, delta=1)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state)); self.print_ready(preview)
            layout = preview.evaluate(boxes, '.vt-print-pages')
            self.assertGreater(layout['clearance'], 2, layout)
            self.assertGreater(layout['nameWidth'], layout['nameHeight'] * 3, layout)
            preview.close()
            self.assertEqual(state.song_path.read_bytes(), before)

    def test_dense_lyrics_spacing_controls_print_and_navigation(self):
        from tests.test_tablature import beat, note
        source = self.four_bar_song()
        words = ('Soft light drifts home Silver morning carries whispers '
                 'Through the quiet valley gently floating over water '
                 'Underneath branches daylight gathers slowly Beyond the hills '
                 'we follow home again').split()
        for pattern, value in zip(source['score']['patterns'].values(), (8, 16, 4, 4)):
            pattern['beats'] = [beat(f'b{i}', [i * 4, value], [note(f'n{i}', 64, 1, 0)], value=value)
                                for i in range(value)]
        for i, b in enumerate(source['score']['patterns']['C']['beats']):
            b['voice'] = i % 2  # Authoritative lyric anchors alternate voices at each onset.
        with self.muted_page(api.to_yaml(source), width=1920, height=1080, compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = state.song_path.read_bytes()
            data = api.compile_song(state.song_path)[0]
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            errors = []; page.on('pageerror', lambda error: errors.append(str(error)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-score svg'); self.capture_engraving(page)
            page.click('[data-action=lyrics]'); page.fill('[data-ui=lyrics-text]', ' '.join(words))
            page.click('[data-ui=lyrics-apply]')
            self.settled(page, "SCORE.view.score.tracks.guitar.lyrics?.text.startsWith('Soft light')")
            page.wait_for_function("document.querySelector('.vt-tab-score')?.textContent.includes('Underneath')")
            print('dense editor:', lyric_boxes(page, '.vt-tab-score', words))
            self.assertEqual(page.evaluate("tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices.flatMap(v=>v.beats).filter(b=>b.lyrics).sort((a,b)=>a.absoluteDisplayStart-b.absoluteDisplayStart).map(b=>b.lyrics[0]))"), words)
            self.assertEqual(api.compile_song(state.song_path)[0], data)
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            # Native hit bounds must move together with the spaced notes.
            point = self.tab_lane_point(page, 0, 3, 1, voice=1)
            page.mouse.click(point['x'], point['y'])
            page.wait_for_selector('.vt-tab-edit-caret:not([hidden])')
            self.assertEqual(Fraction(page.locator('.vt-tab-edit-caret').get_attribute('data-at')), Fraction(3, 2))
            page.evaluate("followScorePlayhead=()=>{};SCORE.editor.setPlayhead({o:0,row:18})")
            page.wait_for_selector('.vt-tab-playhead:not([hidden])')
            positions = page.evaluate("""()=>{
                const b=tabRendered.tracks[0].staves[0].bars[0].voices[1].beats[3];
                return {expected:tabRenderApi.boundsLookup.findBeats(b).at(-1).onNotesX,
                    actual:parseFloat(document.querySelector('.vt-tab-playhead').style.left)};
            }""")
            self.assertAlmostEqual(positions['actual'], positions['expected'], delta=1)
            page.evaluate('SCORE.editor.setPlayhead(null)')
            prev_w = page.evaluate("document.querySelector('.vt-tab-score .at-surface').getBoundingClientRect().width")
            page.set_viewport_size(dict(width=900,height=1080))
            page.wait_for_function(
                "prev => window.innerWidth === 900 && document.querySelector('.vt-tab-score .at-surface').getBoundingClientRect().width < prev - 100 && (!window.tabRenderApi || tabRenderApi.boundsLookup?.isFinished)",
                arg=prev_w,
            )
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            print('dense narrow editor:', lyric_boxes(page, '.vt-tab-score', words))
            page.locator('.vt-tab-score').evaluate("e=>e.style.width='480px'")
            page.wait_for_function("document.querySelector('.vt-tab-score .at-surface').hidden")
            self.assertIn('need more width', page.locator('.vt-tab-status').inner_text())
            page.locator('.vt-tab-score').evaluate("e=>e.style.width=''")
            page.wait_for_function("!document.querySelector('.vt-tab-score .at-surface').hidden")
            self.assertNotIn('need more width', page.locator('.vt-tab-status').inner_text())
            lyric_boxes(page, '.vt-tab-score', words)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            preview.wait_for_function("document.querySelector('.vt-print-status')?.textContent.startsWith('Cannot print')")
            self.assertIn('Lyrics in bar 2 need more width', preview.inner_text('.vt-print-status'))
            self.assertTrue(preview.locator('[data-print=print]').is_disabled())
            for mode, scale in (('both',40),('tab',40),('staff',40),('both',40)):
                preview.select_option('[name=notation]', mode); preview.fill('[name=scale]', str(scale))
                preview.locator('form button[type=submit]').click(); self.print_ready(preview)
                print('dense print:', mode, scale, lyric_boxes(preview, '.vt-print-pages', words))
            preview.select_option('[name=orientation]', 'landscape'); preview.fill('[name=scale]', '80')
            preview.locator('form button[type=submit]').click(); self.print_ready(preview)
            print('dense landscape:', lyric_boxes(preview, '.vt-print-pages', words))
            preview.close()
            page.click('[data-action=undo]'); self.settled(page, "!SCORE.view.score.tracks.guitar.lyrics")
            self.assertEqual(state.song_path.read_bytes(), before)
            self.assertEqual(api.compile_song(state.song_path)[0], data)
            page.click('[data-action=lyrics]'); page.fill('[data-ui=lyrics-text]', 'Soft light drifts home')
            page.click('[data-ui=lyrics-apply]'); self.settled(page, "!!SCORE.view.score.tracks.guitar.lyrics")
            page.wait_for_function("document.querySelector('.vt-tab-score')?.textContent.includes('drifts')")
            lyric_boxes(page, '.vt-tab-score', words[:4])
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state)); self.print_ready(preview)
            for scale in (80,150):
                preview.fill('[name=scale]', str(scale)); preview.locator('form button[type=submit]').click(); self.print_ready(preview)
                print('phrase print:', scale, lyric_boxes(preview, '.vt-print-pages', words[:4]))
            preview.close()
            page.click('[data-action=undo]'); self.settled(page, "!SCORE.view.score.tracks.guitar.lyrics")
            self.assertEqual(state.song_path.read_bytes(), before)
            self.assertFalse(errors, errors)

    def test_lyrics_written_engraving_print_and_mapping_error(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        score = source['score']
        score['patterns']['verse']['beats'] = [
            beat('rest', [0, 1], []),
            beat('sound', [0, 1], [note('n', 64, 1, 0)], voice=1),
            beat('tail', [1, 1], [note('t', 64, 1, 0)], voice=1)]
        score['ties'] = [{'from': dict(occurrence='pass-1', note='n'), 'to': dict(occurrence='pass-1', note='t')}]
        score['measures'] = [dict(id=f'm{i}', meter=[4, 4],
            **{'from': dict(occurrence=oid, at=[0, 1]), 'to': dict(occurrence=oid, at=[4, 1])})
            for i, oid in enumerate(score['order_ids'])]
        score['tracks']['guitar']['lyrics'] = dict(from_measure=1, text='hy-phen + _ [x] \u00a0word\u00a0 last')
        source['module']['channels'] = [dict(name=f'String {i + 1}') for i in range(6)] + [dict(name='Other')]
        score['tracks']['guitar'].update(tuning=[64, 59, 55, 50, 45, 40], channels=list(range(6)))
        score['tracks']['other'] = dict(tuning=[59], channels=[6], instrument=1)
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-action=lyrics]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            expression = "tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices.flatMap(v=>v.beats)).filter(b=>b.lyrics).map(b=>[b.voice.index,b.lyrics[0]])"
            all_lyrics = [[1, word] for word in ['hy-phen', '+', '_', '[x]', '\u00a0word\u00a0', 'last']]
            self.assertEqual(page.evaluate(expression), all_lyrics)
            page.wait_for_function("document.querySelector('.vt-tab-score')?.textContent.includes('hy-phen')")
            self.assertEqual(page.locator('.vt-tab-score svg text').filter(has_text='hy-phen').count(), 1)
            page.evaluate('async()=>{setCursor(1,0);await scoreRefresh()}')
            self.assertEqual(page.evaluate(expression), all_lyrics)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(expression),
                             [[1, word] for word in ['hy-phen', '+', '_', '[x]', '\u00a0word\u00a0', 'last']])
            self.assertEqual(preview.locator('.vt-print-page svg text').filter(has_text='hy-phen').count(), 1)
            self.assertEqual(preview.locator('.vt-print-page svg text').filter(has_text='[x]').count(), 1)
            for notation in ('staff', 'tab', 'both'):
                preview.select_option('[name=notation]', notation)
                preview.locator('form button[type=submit]').click()
                self.print_ready(preview)
                self.assertEqual(preview.locator('.vt-print-page svg text').filter(has_text='hy-phen').count(), 1)
            self.assertEqual(preview.inner_text('[data-print=lyrics]'), '')
            preview.close()
            page.click('[data-action=lyrics]')
            self.assertEqual(page.inner_text('[data-ui=lyrics-map]'), '')
            saved = (folder / 'song.yaml').read_bytes()
            page.select_option('[data-ui=track]', 'other')
            page.click('[data-ui=lyrics-apply]')
            self.assertIn('track or revision changed', page.inner_text('[data-ui=lyrics-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.select_option('[data-ui=track]', 'guitar')
            page.click('[data-action=lyrics-close]')
            page.click('[data-action=lyrics]')

    def test_tap_slap_pop_controls_mixed_voices_ties_print_history_reopen(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(SONG)
        source['patterns']['verse'] = dict(rows=48, data='')
        harmonic = dict(type='tapped', data=0)
        source['score']['patterns']['verse']['beats'] = [
            dict(beat('chord', [0, 1], [
                dict(note('hi', 64, 1, 0), harmonic=harmonic, velocity=79, fade_in=True),
                note('lo', 59, 2, 0)]), text='Keep cue'),
            beat('other', [0, 1], [note('other', 65, 1, 1)], voice=1),
            beat('tail', [1, 1], [dict(note('tail', 64, 1, 0), harmonic=harmonic, velocity=79)])]
        source['score']['ties'] = [{'from': dict(occurrence='occ-verse', note='hi'),
                                   'to': dict(occurrence='occ-verse', note='tail')}]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=hi]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=hi]')
            self.assertIn('Tapped harmonic is separate', page.inner_text('#tab-editor'))
            page.select_option('[data-ui=tap-slap-pop]', 'tapping')
            page.click('[data-action=tap-slap-pop]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[0].notes[0].tapping')
            engraving = 'tabRendered.tracks[0].staves[0].bars[0].voices'
            self.assertFalse(page.evaluate(engraving + '[0].beats[0].tap'))
            self.assertIn('Tap: string 1', page.evaluate(engraving + '[0].beats[0].text'))
            self.assertEqual(page.input_value('[data-ui=harmonic-type]'), 'tapped')
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['harmonic'], harmonic)
            page.click('[data-action=chord]')
            self.assertEqual(page.input_value('[data-ui=tap-slap-pop]'), 'mixed')
            page.click('[data-action=tap-slap-pop]')
            self.assertIn('Choose None, Tap, Slap or Pop', page.inner_text('.vt-tab-status'))
            page.select_option('[data-ui=tap-slap-pop]', 'slapping')
            page.click('[data-action=tap-slap-pop]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.slapping&&!n.tapping)')
            self.assertEqual(page.evaluate(engraving + '[0].beats[0].slap'), True)
            self.assertIn('Keep cue', page.evaluate(engraving + '[0].beats[0].text'))
            self.assertEqual(page.evaluate(engraving + '[0].beats[0].tap'), False)
            page.click('.vt-tab-grid [data-note=lo]')
            page.select_option('[data-ui=tap-slap-pop]', 'popping')
            page.click('[data-action=tap-slap-pop]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[0].notes[1].popping')
            self.assertIn('Slap: string 1', page.evaluate(engraving + '[0].beats[0].text'))
            self.assertIn('Pop: string 2', page.evaluate(engraving + '[0].beats[0].text'))
            self.assertFalse(page.evaluate(engraving + '[0].beats[0].slap'))
            page.select_option('[data-ui=voice]', index=1)
            page.click('.vt-tab-grid [data-note=other]')
            page.select_option('[data-ui=tap-slap-pop]', 'popping')
            page.click('[data-action=tap-slap-pop]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[1].notes[0].popping')
            page.select_option('[data-ui=voice]', index=0)
            page.click('.vt-tab-grid [data-note=tail]')
            page.select_option('[data-ui=tap-slap-pop]', 'tapping')
            page.click('[data-action=tap-slap-pop]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[2].notes[0].tapping')
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            self.assertEqual(state.song['score']['ties'], source['score']['ties'])
            saved = (folder / 'song.yaml').read_bytes()
            flags = '.map(v=>v.beats.slice(0,2).map(b=>[b.tap,b.slap,b.pop]))'
            expected = [[[False, False, False], [True, False, False]],
                        [[False, False, True], [False, False, False]]]
            self.assertEqual(page.evaluate(engraving + flags), expected)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(engraving + flags), expected)
            self.assertIn('Pop: string 2', preview.evaluate(engraving + '[0].beats[0].text'))
            preview.close()
            page.select_option('[data-ui=tap-slap-pop]', '')
            page.click('[data-action=tap-slap-pop]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[2].notes[0].tapping===false')
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            for i in range(6):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f'SCORE.view.revision!=={json.dumps(revision)}')
                if i == 0:
                    self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            for _ in range(5):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=redo]')
                self.settled(page, f'SCORE.view.revision!=={json.dumps(revision)}')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=hi]')
            page.click('.vt-tab-grid [data-note=hi]')
            page.click('[data-action=chord]')
            self.assertEqual(page.input_value('[data-ui=tap-slap-pop]'), 'mixed')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_fade_controls_sparse_chord_voice_tie_print_clear_history_and_reopen(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(SONG)
        source['patterns']['verse'] = dict(rows=48, data='')
        source['score']['patterns']['verse']['beats'] = [
            dict(beat('chord', [0, 1], [note('hi', 64, 1, 0), note('lo', 59, 2, 0)]), text='Keep cue'),
            beat('other', [0, 1], [note('other', 65, 1, 1)], voice=1),
            beat('tail', [1, 1], [note('tail', 64, 1, 0)])]
        source['score']['ties'] = [dict(
            **{'from': dict(occurrence='occ-verse', note='hi')},
            to=dict(occurrence='occ-verse', note='tail'))]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            events = [{k: v for k, v in event.items() if k != 'fade_in'}
                      for event in state.mod.native_score['plan']['events']]
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=hi]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=hi]')
            self.assertIn('whole track', page.inner_text('#tab-editor'))
            self.assertIn('playback and exports', page.inner_text('#tab-editor'))
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].fade_in")
            self.assertFalse(state.song['score']['patterns']['verse']['beats'][0]['notes'][1].get('fade_in'))
            self.assertFalse(state.song['score']['patterns']['verse']['beats'][1]['notes'][0].get('fade_in'))
            engraving = 'tabRendered.tracks[0].staves[0].bars[0].voices'
            self.assertEqual(page.evaluate(engraving + '[0].beats[0].fade'), 0)
            self.assertIn('Fade-in: string 1', page.evaluate(engraving + '[0].beats[0].text'))
            page.click('.vt-tab-grid th [data-at="0/1"]')
            self.assertEqual(page.get_attribute('[data-action=fade-in]', 'aria-pressed'), 'mixed')
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.fade_in)")
            self.assertEqual(page.evaluate(engraving + '[0].beats[0].fade'), 1)
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.fade_in===false)")
            page.select_option('[data-ui=voice]', index=1)
            self.assertEqual(page.locator('.vt-tab-grid [data-note=other]').count(), 1)
            page.click('.vt-tab-grid [data-note=other]')
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].fade_in")
            page.select_option('[data-ui=voice]', index=0)
            page.click('.vt-tab-grid [data-note=tail]')
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[2].notes[0].fade_in")
            self.assertTrue(page.evaluate(engraving + '[0].beats[1].notes[0].isTieDestination'))
            self.assertEqual([{k: v for k, v in event.items() if k != 'fade_in'}
                              for event in state.mod.native_score['plan']['events'] if event['type'] != 'gain'], events)
            self.assertEqual(state.song['score']['ties'], source['score']['ties'])
            saved = (folder / 'song.yaml').read_bytes()
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(engraving + '.map(v=>v.beats.slice(0,2).map(b=>b.fade))'),
                             [[0, 1], [1, 0]])
            preview.close()
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[2].notes[0].fade_in===false")
            page.select_option('[data-ui=voice]', index=1)
            page.click('.vt-tab-grid [data-note=other]')
            page.click('[data-action=fade-in]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.every(b=>b.notes.every(n=>!n.fade_in))")
            for i in range(7):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                if i == 1:
                    self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            for _ in range(5):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=redo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=voice]')
            page.select_option('[data-ui=voice]', index=0)
            page.wait_for_selector('.vt-tab-grid [data-note=tail]')
            page.click('.vt-tab-grid [data-note=tail]')
            self.assertEqual(page.get_attribute('[data-action=fade-in]', 'aria-pressed'), 'true')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_stroke_controls_cohort_timing_pick_print_clear_undo_reopen(self):
        from tests.test_tablature import beat, note
        from vulturetracker import server
        source = api.from_yaml(SONG)
        source['module']['tempo'] = 120
        source['patterns']['verse'] = dict(rows=48, data='')
        source['score']['patterns']['verse']['beats'] = [
            dict(beat('chord', [0, 1], [note('hi', 64, 1, 0), note('lo', 59, 2, 0)]), text='Keep cue'),
            beat('rest', [0, 1], [], value=16, voice=1)]
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=hi]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=hi]')
            page.select_option('[data-ui=stroke-direction]', 'down')
            page.select_option('[data-ui=stroke-value]', '4')
            page.click('[data-action=stroke]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.every(b=>b.stroke?.direction==='down')")
            self.assertTrue(all(b['stroke'] == dict(direction='down', value=4)
                                for b in state.song['score']['patterns']['verse']['beats']))
            onsets = {e['note']: e['at'] for e in state.mod.native_score['plan']['events'] if e['type'] == 'note_on'}
            self.assertEqual(onsets, {'hi': [1, 32], 'lo': [0, 1]})  # Shortest written voice is a sixteenth rest.
            self.assertEqual(page.evaluate('CUR.row'), 0)
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].displayStart'), 0)
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].brushType'),
                             page.evaluate('alphaTab.model.BrushType.BrushDown'))
            # Inspect exact performed boundaries without moving the written cursor.
            frame = round(48000 * .5 / 32)
            marker = dict(o=0, occurrence='occ-verse', row=0, scoreFrame=frame - 1,
                          sampleRate=48000, factorQ=65536)
            highlighted = """p=>{SCORE.editor.setPlayhead(p);return ['hi','lo'].map(id=>
                document.querySelector('.vt-tab-grid [data-note='+id+']').classList.contains('playing'))}"""
            self.assertEqual(page.evaluate(highlighted, marker), [False, True])
            marker['scoreFrame'] = frame
            self.assertEqual(page.evaluate(highlighted, marker), [True, True])
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.select_option('[data-ui=pick-stroke]', 'up')
            page.click('[data-action=pick-stroke]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.every(b=>b.pick_stroke==='up')")
            self.assertEqual([{k: v for k, v in event.items() if k != 'pick_stroke'}
                              for event in state.mod.native_score['plan']['events']], events)
            saved = (folder / 'song.yaml').read_bytes()
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].pickStroke'),
                             page.evaluate('alphaTab.model.PickStroke.Up'))
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate("""tabRendered.tracks[0].staves[0].bars[0].voices
                .map(v=>[v.beats[0].brushType,v.beats[0].pickStroke])"""), [[2, 1], [0, 0]])
            preview.close()
            page.select_option('[data-ui=pick-stroke]', '')
            page.click('[data-action=pick-stroke]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.every(b=>!b.pick_stroke)')
            page.select_option('[data-ui=stroke-direction]', '')
            page.click('[data-action=stroke]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.every(b=>!b.stroke)')
            self.assertEqual(api.from_yaml((folder / 'song.yaml').read_text(encoding='utf-8')), api.from_yaml(before.decode()))
            for remaining in (3, 2):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=hi]')
            page.click('.vt-tab-grid [data-note=hi]')
            self.assertEqual(page.input_value('[data-ui=stroke-direction]'), 'down')
            self.assertEqual(page.input_value('[data-ui=stroke-value]'), '4')
            self.assertEqual(page.input_value('[data-ui=pick-stroke]'), 'up')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_repeat_measure_controls_print_clear_refusal_undo_and_reopen(self):
        from tests.test_tablature_sync import repeat_song
        from vulturetracker import server
        source = repeat_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=head]')
            def measure(order, name):
                page.evaluate('async i=>{setCursor(i,0);await scoreRefresh()}', order)
                self.open_panel(page, 'measures')
                page.select_option('[data-ui=measure]', name)
            measure(1, 'b')
            self.assertEqual(page.input_value('[data-ui=measure-repeat-close]'), '1')
            page.fill('[data-ui=measure-repeat-close]', '2')
            page.check('[data-ending="1"]'); page.check('[data-ending="2"]')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "SCORE.view.score.measures[1].repeat_close===2")
            self.assertEqual(state.song['score']['measures'][1]['endings'], [1, 2])
            self.assertEqual(state.song['orders'], ['a', 'b', 'c'])
            self.assertEqual(state.song['score']['patterns'], source['score']['patterns'])
            unchanged = (folder / 'song.yaml').read_bytes()
            # TGRepeatAlternativeDialog: after b's endings 1 and 2 (since a's repeat start), c can take 3..8 only.
            measure(2, 'c')
            self.assertEqual([page.is_disabled(f'[data-ending="{i}"]') for i in range(1, 9)], [True, True] + [False] * 6)
            measure(1, 'b')
            # An end that no longer matches the meter must be refused by the shared model (a new meter would
            # resize the bar instead, as TuxGuitar's time signature does).
            page.fill('[data-ui=measure-to]', '3')
            page.click('.vt-tab-measures button[type=submit]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Edit refused')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), unchanged)
            self.assertEqual(len(state.history), 1)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate('tabRendered.masterBars.length'), 3)
            self.assertEqual(preview.evaluate('tabRendered.masterBars[1].repeatCount'), 3)
            self.assertEqual(preview.evaluate('tabRendered.masterBars[1].alternateEndings'), 3)
            preview.close()
            measure(0, 'a')
            self.assertTrue(page.is_checked('[data-ui=measure-repeat-open]'))
            measure(1, 'b')
            page.fill('[data-ui=measure-repeat-close]', '0')
            page.uncheck('[data-ending="1"]'); page.uncheck('[data-ending="2"]')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "!SCORE.view.score.measures[1].repeat_close")
            self.assertNotIn('endings', state.song['score']['measures'][1])
            measure(0, 'a')
            page.uncheck('[data-ui=measure-repeat-open]')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "!SCORE.view.score.measures[0].repeat_open")
            self.assertFalse(page.evaluate('!!S.song.facts.playback_orders'))
            for remaining in (2, 1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=head]')
            measure(1, 'b')
            self.assertEqual(page.input_value('[data-ui=measure-repeat-close]'), '2')
            self.assertEqual([page.is_checked(f'[data-ending="{i}"]') for i in range(1, 9)], [True, True] + [False] * 6)
            self.assertEqual((folder / 'song.yaml').read_bytes(), unchanged)

    def test_native_grace_controls_print_anchor_playback_clear_and_undo(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(SONG)
        source['module']['tempo'] = 120
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['patterns']['verse'] = {'rows': 48, 'data': ''}
        source['score']['patterns']['verse']['beats'] = [
            beat('main', [1, 1], [dict(note('main-note', 64, 1, 0), staccato=True)], value=2)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=main-note]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=main-note]')
            page.select_option('[data-ui=grace-kind]', 'grace')
            for field, value, message in [('grace-fret', '30', 'grace fret'),
                                           ('grace-fret', '', 'grace fret')]:
                page.fill(f'[data-ui={field}]', value)
                page.click('[data-action=grace]')
                self.assertIn(message, page.inner_text('.vt-tab-status'))
            page.fill('[data-ui=grace-fret]', '2')
            page.fill('[data-ui=grace-velocity]', '128')
            page.click('[data-action=grace]')
            self.assertIn('Grace velocity', page.inner_text('.vt-tab-status'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.fill('[data-ui=grace-velocity]', '47')
            page.select_option('[data-ui=grace-timing]', 'on')
            page.select_option('[data-ui=grace-transition]', 'hammer')
            page.click('[data-action=grace]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].grace?.on_beat")
            written = state.song['score']['patterns']['verse']['beats'][0]
            self.assertEqual((written['at'], written['written']['value']), ([1, 1], 2))
            self.assertTrue(written['notes'][0]['staccato'])
            self.assertNotIn('velocity', written['notes'][0])
            self.assertEqual(len(written['notes']), 1)
            events = state.mod.native_score['plan']['events']
            grace = next(e for e in events if e['type'] == 'note_on' and e.get('role') == 'grace')
            main = next(e for e in events if e['type'] == 'note_on' and e.get('role') != 'grace')
            self.assertEqual((grace['pitch'], grace['velocity'], grace['at']), (66, 47, [1, 1]))
            self.assertEqual(main['at'], [5, 4])
            self.assertEqual(grace['source_id'], main['id'])
            beats = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats'
            self.assertEqual(page.evaluate(beats + '.filter(b=>b.graceType!==0).map(b=>b.notes[0].fret)'), [2])
            self.assertEqual(page.evaluate(beats + '.find(b=>b.graceType===0&&!b.isRest).displayStart'), 960)
            self.assertEqual(page.evaluate(beats + '.find(b=>b.graceType===0&&!b.isRest).duration'), 2)
            self.assertIn('hammer (notation only)', page.get_attribute('.vt-tab-grid [data-note=main-note]', 'title'))
            self.assertEqual(page.evaluate('CUR.row'), 12)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(beats + '.filter(b=>b.graceType!==0).map(b=>b.notes[0].fret)'), [2])
            self.assertEqual(preview.evaluate(beats + '.find(b=>b.graceType===0&&!b.isRest).duration'), 2)
            preview.close()
            page.evaluate('async()=>{await lvPlay(0,0);LV.pos=null}')
            page.wait_for_function("""()=>{
                if(!LV.playing||LV.err||!LV.an||(LV.pos?.scoreFrame||0)<LV.ctx.sampleRate*.51)return false;
                const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                return Math.max(...x.map(Math.abs))>.0001;
            }""")
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            page.fill('[data-ui=grace-velocity]', '0')
            page.select_option('[data-ui=grace-value]', '64')
            page.select_option('[data-ui=grace-timing]', 'before')
            page.select_option('[data-ui=grace-transition]', 'bend')
            page.check('[data-ui=grace-dead]')
            page.click('[data-action=grace]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].grace?.velocity===0")
            grace = state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['grace']
            self.assertEqual(grace, dict(fret=2, value=64, velocity=0, on_beat=False, transition='bend', dead=True))
            page.select_option('[data-ui=grace-kind]', '')
            page.click('[data-action=grace]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats[0].notes[0].grace")
            self.assertTrue(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['staccato'])
            self.assertEqual(page.evaluate(beats + '.filter(b=>b.graceType!==0).length'), 0)
            self.assertEqual(len(state.history), 3)
            for _ in range(3):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_let_ring_note_chord_print_sustain_exclusions_clear_and_undo(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(SONG)
        source['module']['tempo'] = 120
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['patterns']['verse'] = {'rows': 48, 'data': ''}
        source['score']['patterns']['verse']['beats'] = [
            beat('opening', [0, 1], [
                dict(note('high', 64, 1, 0), palm_mute=True),
                dict(note('low', 59, 2, 0), staccato=True)]),
            beat('following', [3, 1], [
                note('high-next', 65, 1, 1), note('low-next', 60, 2, 1)])]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertIsNotNone(state.mod.native_score)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            self.assertTrue(page.evaluate('SCORE.view.native'))
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=high]')
            page.click('[data-action=let-ring]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].let_ring")
            notes = state.song['score']['patterns']['verse']['beats'][0]['notes']
            self.assertFalse(notes[0].get('palm_mute'))
            self.assertFalse(notes[1].get('let_ring'))
            self.assertTrue(all('velocity' not in n for n in notes))
            self.assertIn('Let ring', page.get_attribute('.vt-tab-grid [data-note=high]', 'title'))
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0]'
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.isLetRing)'), [True, False])
            page.click('.vt-tab-grid th [data-at="0/1"]')
            self.assertEqual(page.get_attribute('[data-action=let-ring]', 'aria-pressed'), 'mixed')
            page.click('[data-action=let-ring]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.let_ring)")
            notes = state.song['score']['patterns']['verse']['beats'][0]['notes']
            self.assertTrue(all(not n.get('palm_mute') and not n.get('staccato') for n in notes))
            self.assertEqual(len(state.history), 2)
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.isLetRing)'), [True, True])
            releases = [e for e in state.mod.native_score['plan']['events']
                        if e['type'] == 'note_off' and e['note'] in ('high', 'low')]
            self.assertEqual(len(releases), 2)
            self.assertEqual({e['ch'] for e in releases}, {0, 1})
            self.assertTrue(all(Fraction(*e['at']) == 2 for e in releases))
            self.assertEqual([b['written']['value'] for b in
                              state.song['score']['patterns']['verse']['beats']], [4, 4])
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(rendered + '.notes.map(n=>n.isLetRing)'), [True, True])
            preview.close()
            # The next unmarked chord adds its written quarter, excluding the gap:
            # release is quarter 2 (1 s), before that chord at quarter 3 (1.5 s).
            # Check output after the original written end (.5 s), before release.
            page.evaluate('async()=>{await lvPlay(0,0);LV.pos=null}')
            page.wait_for_function("""()=>{
                const seconds=(LV.pos?.scoreFrame||0)/(LV.ctx?.sampleRate||1);
                if(!LV.playing||LV.err||!LV.an||seconds<.7||seconds>.9)return false;
                const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                return Math.max(...x.map(Math.abs))>.0001;
            }""")
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            for flag, action in [('palm_mute', 'palm-mute'), ('staccato', 'staccato')]:
                page.click(f'[data-action={action}]')
                self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.{flag}&&!n.let_ring)")
                self.assertEqual(page.get_attribute('[data-action=let-ring]', 'aria-pressed'), 'false')
                self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.isLetRing)'), [False, False])
                page.click('[data-action=let-ring]')
                self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.let_ring&&!n.{flag})")
            page.click('[data-action=let-ring]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>!n.let_ring)")
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.isLetRing)'), [False, False])
            self.assertNotIn('Let ring', page.get_attribute('.vt-tab-grid [data-note=high]', 'title') or '')
            releases = [e for e in state.mod.native_score['plan']['events']
                        if e['type'] == 'note_off' and e['note'] in ('high', 'low')]
            self.assertTrue(all(Fraction(*e['at']) == 1 for e in releases))
            self.assertEqual(len(state.history), 7)
            for remaining in range(6, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_repetition_entry_print_playback_exclusions_clear_and_undo(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['tempo'] = 120
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['only'], []
        source['score']['tracks']['guitar']['tuning'] = [40]
        item = dict(note('repeated', 52, 1, 12), volume=23, vibrato=True,
                    bend={'points': [{'position': 0, 'value': 0}, {'position': 12, 'value': 4}]})
        source['score']['patterns']['verse']['beats'] = [beat('long', [0, 1], [item], value=1)]
        source['score']['measures'] = [dict(id='whole', meter=[4, 4], **{
            'from': dict(occurrence='only', at=[0, 1]), 'to': dict(occurrence='only', at=[4, 1])})]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=repeated]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=repeated]')
            page.select_option('[data-ui=repetition-type]', 'trill')
            page.fill('[data-ui=trill-fret]', '17')
            page.select_option('[data-ui=repetition-value]', '16')
            page.click('[data-action=repetition]')
            self.assertIn('explicit velocity', page.inner_text('.vt-tab-status'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.fill('[data-ui=velocity]', '95')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].velocity===95")
            page.select_option('[data-ui=harmonic-type]', 'semi')
            page.click('[data-action=harmonic]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].harmonic?.type==='semi'")
            saved = (folder / 'song.yaml').read_bytes()
            page.select_option('[data-ui=repetition-type]', 'trill')
            for invalid in ('-1', '30', '1.5', ''):
                page.fill('[data-ui=trill-fret]', invalid)
                page.click('[data-action=repetition]')
                self.assertIn('alternate fret', page.inner_text('.vt-tab-status'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.fill('[data-ui=trill-fret]', '17')
            self.assertEqual(page.locator('[data-ui=repetition-value] option').evaluate_all('xs=>xs.map(x=>x.value)'),
                             ['4', '8', '16', '32', '64'])
            page.select_option('[data-ui=repetition-value]', '16')
            page.click('[data-action=repetition]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].trill?.fret===17")
            written = state.song['score']['patterns']['verse']['beats'][0]['notes'][0]
            self.assertEqual((written['pitch'], written['volume'], written['velocity']), (52, 23, 95))
            self.assertEqual(written['harmonic']['type'], 'semi')
            self.assertFalse(written.get('bend') or written.get('vibrato'))
            attacks = [e for e in state.mod.native_score['plan']['events'] if e['type'] == 'note_on']
            self.assertEqual([e['pitch'] for e in attacks], [52, 57] * 8)
            self.assertTrue(all(e['velocity'] == 95 and 'layers' not in e for e in attacks))
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0]'
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>[n.trillFret,n.trillSpeed])'), [[17, 16]])
            self.assertIn('Trill to fret 17 (1/16)', page.get_attribute('.vt-tab-grid [data-note=repeated]', 'title'))
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(rendered + '.notes.map(n=>[n.trillFret,n.trillSpeed])'), [[17, 16]])
            preview.close()
            page.evaluate('async()=>{await lvPlay(0,0)}')
            page.wait_for_function("""()=>{
                if(!LV.playing||LV.err||!LV.an||!LV.pos?.scoreFrame)return false;
                const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                return Math.max(...x.map(Math.abs))>.0001;
            }""")
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            page.select_option('[data-ui=repetition-type]', 'tremolo_picking')
            self.assertEqual(page.locator('[data-ui=repetition-value] option').evaluate_all('xs=>xs.map(x=>x.value)'),
                             ['8', '16', '32'])
            page.select_option('[data-ui=repetition-value]', '32')
            page.click('[data-action=repetition]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].tremolo_picking?.value===32")
            self.assertNotIn('trill', state.song['score']['patterns']['verse']['beats'][0]['notes'][0])
            self.assertEqual(page.evaluate(rendered + '.tremoloSpeed'), 32)
            self.assertEqual(page.evaluate(rendered + '.tremoloPicking.marks'), 5)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate(rendered + '.tremoloSpeed'), 32)
            preview.close()
            page.select_option('[data-ui=repetition-type]', '')
            page.click('[data-action=repetition]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats[0].notes[0].tremolo_picking")
            self.assertEqual(page.evaluate(rendered + '.isTremolo'), False)
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['harmonic']['type'], 'semi')
            # Enabling a conflicting effect clears repetition in the shared model.
            page.select_option('[data-ui=repetition-type]', 'trill')
            page.fill('[data-ui=trill-fret]', '17')
            page.click('[data-action=repetition]')
            self.settled(page, "!!SCORE.view.score.patterns.verse.beats[0].notes[0].trill")
            page.click('[data-action=vibrato]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].vibrato")
            self.assertEqual(page.input_value('[data-ui=repetition-type]'), '')
            self.assertNotIn('trill', state.song['score']['patterns']['verse']['beats'][0]['notes'][0])
            self.assertEqual(len(state.history), 7)
            for remaining in range(6, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_repetition_chord_mixed_engraving_and_one_step_edits(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(SONG)
        source['patterns']['verse']['data'] = ''
        source['score']['patterns']['verse']['beats'] = [dict(beat('chord', [0, 1], [
            dict(note('high', 64, 1, 0), velocity=95, tremolo_picking={'value': 16}),
            dict(note('low', 59, 2, 0), velocity=95)]), text='Keep cue')]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0]'
            self.assertFalse(page.evaluate(rendered + '.isTremolo'))
            self.assertIn('Keep cue', page.evaluate(rendered + '.text'))
            self.assertIn('Tremolo picking: string 1 1/16', page.evaluate(rendered + '.text'))
            page.click('.vt-tab-grid th [data-at="0/1"]')
            self.assertEqual(page.input_value('[data-ui=repetition-type]'), 'mixed')
            page.select_option('[data-ui=repetition-type]', 'trill')
            page.fill('[data-ui=trill-fret]', '3')
            page.select_option('[data-ui=repetition-value]', '8')
            page.click('[data-action=repetition]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.trill?.value===8)")
            self.assertEqual(len(state.history), 1)
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>[n.trillValue,n.trillSpeed])'), [[67, 8], [62, 8]])
            page.select_option('[data-ui=repetition-type]', 'tremolo_picking')
            page.select_option('[data-ui=repetition-value]', '16')
            page.click('[data-action=repetition]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.tremolo_picking?.value===16)")
            self.assertEqual(len(state.history), 2)
            self.assertEqual(page.evaluate(rendered + '.tremoloSpeed'), 16)
            page.select_option('[data-ui=repetition-type]', '')
            page.click('[data-action=repetition]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>!n.trill&&!n.tremolo_picking)")
            self.assertEqual(len(state.history), 3)
            for _ in range(3):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_measure_swing_plan_print_clear_undo_and_reopen(self):
        from tests.test_tablature import beat, note
        from vulturetracker import server
        source = api.from_yaml(SONG)
        source['patterns']['verse'] = {'rows': 48, 'data': ''}
        source['score']['patterns']['verse']['beats'] = [
            beat(identity, at, [note(identity, pitch, 1, pitch - 64)], value=value)
            for identity, at, pitch, value in [
                ('e0', [0, 1], 64, 8), ('e1', [1, 2], 66, 8),
                ('s0', [1, 1], 67, 16), ('s1', [5, 4], 69, 16)]]
        measure = dict(id='whole', meter=[4, 4], marker=dict(title='Swing study', color='#123456'), **{
            'from': dict(occurrence='occ-verse', at=[0, 1]), 'to': dict(occurrence='occ-verse', at=[4, 1])})
        source['score']['measures'] = [measure]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e0]')
            self.capture_engraving(page)
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'whole')
            self.assertEqual(page.input_value('[data-ui=measure-swing]'), 'none')
            page.select_option('[data-ui=measure-swing]', 'eighth')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "SCORE.view.score.measures[0].swing==='eighth'")
            self.assertEqual(state.song['score']['measures'], [dict(measure, swing='eighth')])
            self.assertEqual(state.song['score']['patterns'], source['score']['patterns'])
            def intervals():
                events = state.mod.native_score['plan']['events']
                offs = {e['id']: e['at'] for e in events if e['type'] == 'note_off'}
                return [(e['note'], e['at'], offs[e['id']]) for e in events if e['type'] == 'note_on']
            self.assertEqual(intervals(), [('e0', [0, 1], [2, 3]), ('e1', [2, 3], [1, 1]),
                                          ('s0', [1, 1], [5, 4]), ('s1', [5, 4], [3, 2])])
            second = next(p for p in state.mod.native_score['plan']['positions'] if p['note'] == 'e1')
            self.assertEqual((second['at'], second['sounding_start']), ([1, 2], [2, 3]))
            self.assertEqual(page.evaluate('tabRendered.masterBars[0].tripletFeel'),
                             page.evaluate('alphaTab.model.TripletFeel.Triplet8th'))
            self.assertEqual(page.evaluate("""tabRendered.tracks[0].staves[0].bars[0].voices[0].beats
                .filter(b=>!b.isRest).map(b=>b.displayStart)"""), [0, 480, 960, 1200])
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate('tabRendered.masterBars[0].tripletFeel'),
                             preview.evaluate('alphaTab.model.TripletFeel.Triplet8th'))
            self.assertEqual(preview.evaluate('tabRendered.masterBars[0].section.text'), 'Swing study')
            preview.close()
            page.select_option('[data-ui=measure-swing]', 'sixteenth')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "SCORE.view.score.measures[0].swing==='sixteenth'")
            self.assertEqual(intervals(), [('e0', [0, 1], [1, 2]), ('e1', [1, 2], [1, 1]),
                                          ('s0', [1, 1], [4, 3]), ('s1', [4, 3], [3, 2])])
            self.assertEqual(state.song['score']['measures'], [dict(measure, swing='sixteenth')])
            self.assertEqual(page.evaluate('tabRendered.masterBars[0].tripletFeel'),
                             page.evaluate('alphaTab.model.TripletFeel.Triplet16th'))
            page.select_option('[data-ui=measure-swing]', 'none')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "!SCORE.view.score.measures[0].swing")
            self.assertEqual(state.song['score'], source['score'])
            self.assertEqual(page.evaluate('tabRendered.masterBars[0].tripletFeel'), 0)
            self.assertEqual(len(state.history), 3)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.measures[0].swing==='sixteenth'")
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e0]')
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'whole')
            self.assertEqual(page.input_value('[data-ui=measure-swing]'), 'sixteenth')
            self.assertEqual(state.song['score']['patterns'], source['score']['patterns'])
            for remaining in (1, 0):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_tempo_units_controls_exact_undo_and_print(self):
        source = self.four_bar_song(); source['module']['tempo'] = 120
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before=state.song_path.read_bytes(); data=api.compile_song(state.song_path)[0]
            events=json.loads(json.dumps(state.mod.native_score['plan']['events']))
            errors=[]; page.on('pageerror',lambda e:errors.append(str(e)))
            page.evaluate("tab('tab');setEdit(true)"); page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page)
            for choice,value,symbol in [('1',30,0xeca2),('2.',40,0xeca3),('2',60,0xeca3),
                    ('4.',80,0xeca5),('8',240,0xeca7),('8.',160,0xeca7),('16',480,0xeca9)]:
                with self.subTest(unit=choice):
                    self.open_panel(page,'measures'); page.select_option('[data-ui=measure]','bar1')
                    page.select_option('[data-ui=tempo-unit]',choice)
                    page.click('.vt-tab-measures button[type=submit]')
                    self.settled(page,f'SCORE.view.score.measures[0].tempo_unit?.value==={value}')
                    page.wait_for_function(f"document.querySelector('.vt-tab-score').textContent.includes(' = {value}')")
                    mark=tempo_marks(page,'.vt-tab-score')[0]
                    self.assertEqual((mark['glyph'],mark['value']),(chr(symbol)+('\uecb7' if choice.endswith('.') else ''),value))
                    self.assertEqual(page.evaluate('tabRendered.masterBars[0].tempoAutomations[0].value'),120)
                    self.assertEqual(api.compile_song(state.song_path)[0],data)
                    self.assertEqual(state.mod.native_score['plan']['events'],events)
                    preview=page.context.browser.new_page(); preview.goto(self.print_url(page,state)); self.print_ready(preview)
                    for mode,scale in [('both',40),('tab',80),('staff',150)]:
                        preview.select_option('[name=notation]',mode); preview.fill('[name=scale]',str(scale))
                        preview.locator('form button[type=submit]').click(); self.print_ready(preview)
                        printed=tempo_marks(preview,'.vt-print-pages')[0]
                        self.assertEqual((printed['glyph'],printed['value']),(mark['glyph'],value))
                    preview.close()
                    page.click('[data-action=undo]'); self.settled(page,'!SCORE.view.score.measures[0].tempo_unit')
                    self.assertEqual(state.song_path.read_bytes(),before)
            self.assertEqual(errors,[])

    def test_native_harmonic_controls_engraving_layers_playback_and_undo(self):
        """Run after the qualified grouped runtime is promoted."""
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module'].update(tempo=120, channels=[{'name': 'Harmonic'}])
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['pass-1'], []
        source['score']['tracks']['guitar'].update(tuning=[40], channels=[0])
        source['score']['patterns']['verse']['beats'] = [beat('h', [0, 1], [note('harmonic', 52, 1, 12)], value=1)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=harmonic]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=harmonic]')
            page.select_option('[data-ui=harmonic-type]', 'semi')
            page.click('[data-action=harmonic]')
            self.assertIn('explicit velocity', page.inner_text('.vt-tab-status'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.fill('[data-ui=velocity]', '95')
            page.click('[data-action=velocity]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[0].notes[0].velocity===95')
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].notes[0]'
            for kind, enum, pitch in [('semi', 5, 12), ('artificial', 2, 12), ('tapped', 4, 12), ('pinch', 3, 12), ('natural', 1, 12)]:
                page.select_option('[data-ui=harmonic-type]', kind)
                if kind != 'natural':
                    page.select_option('[data-ui=harmonic-data]', '0')
                page.click('[data-action=harmonic]')
                self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].notes[0].harmonic?.type==='{kind}'")
                self.assertEqual(page.evaluate(rendered + '.harmonicType'), enum)
                self.assertEqual(page.evaluate(rendered + '.harmonicPitch'), pitch)
                self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['pitch'], 52)
                self.assertIn(kind + ' harmonic', page.get_attribute('.vt-tab-grid [data-note=harmonic]', 'title'))
            page.select_option('[data-ui=harmonic-type]', 'semi')
            page.click('[data-action=harmonic]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].harmonic?.type==='semi'")
            attack = next(e for e in state.mod.native_score['plan']['events'] if e['type'] == 'note_on')
            self.assertEqual(attack['layers'], [{'pitch': 52, 'velocity': 47}, {'pitch': 52, 'velocity': 31}, {'pitch': 64, 'velocity': 95}])
            page.evaluate('async()=>{await lvPlay(0,0)}')
            page.wait_for_function('LV.playing && LV.pos?.scoreFrame>512 && !LV.loading')
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            page.select_option('[data-ui=harmonic-type]', '')
            page.click('[data-action=harmonic]')
            self.settled(page, "!('harmonic' in SCORE.view.score.patterns.verse.beats[0].notes[0])")
            for _ in range(len(state.history)):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f'SCORE.view.revision!=={json.dumps(revision)}')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_notation_delivery_options_real_controls(self):
        from tests.test_tablature_sync import complete_song_seed
        song=complete_song_seed()
        song['module']['title']='Notation delivery'
        for sample in song['samples'].values():sample['file']='a.wav'
        with self.muted_page(api.to_yaml(song)) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_notation_options(page,folder/'song.yaml')

    def test_compact_score_spacing_real_controls(self):
        with self.muted_page(api.to_yaml(self.compact_score_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_compact_score(page,folder/'song.yaml')
            self.assertEqual(list(state.history),history)

    def test_compact_score_25_strings_real_controls(self):
        song=self.compact_score_song();track=song['score']['tracks']['guitar']
        first=len(song['module']['channels'])
        track['tuning'].extend([40]*19);track['channels'].extend(range(first,first+19))
        song['module']['channels'].extend(dict(name=f'Extra string {i}') for i in range(19))
        for pattern in song['score']['patterns'].values():
            for beat in pattern['beats']:
                if beat['track']=='guitar' and 'chord' in beat:beat['chord']['frets'].extend([-1]*19)
        with self.muted_page(api.to_yaml(song),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_compact_score(page,folder/'song.yaml')
            self.assertEqual(list(state.history),history)

    def test_score_view_modes_real_controls(self):
        with self.muted_page(api.to_yaml(self.score_view_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before=(list(state.history),list(state.future))
            self.run_score_view_modes(page,folder/'song.yaml')
            self.assertEqual(list(state.history),before[0])

    def test_gp_encoding_real_controls(self):
        from tests.test_gpimport import TestGuitarProEncoding
        song=TestGuitarProEncoding.fixture('音楽')
        song['module']['title']=song['score']['metadata']['title']='GP text encodings'
        song['samples']={1:dict(file='a.wav',name='Guitar')}
        with self.muted_page(api.to_yaml(song),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_gp_encoding(page,folder/'song.yaml')

    def test_midi_export_options_real_controls(self):
        from tests.test_workflow import midi_export_options_song
        with self.muted_page(api.to_yaml(midi_export_options_song()),compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_midi_export_options(page,folder/'song.yaml')

    def test_gp5_harmonic_exports_real_controls(self):
        from tests.test_gpimport import TestGp5ExtendedHarmonicExport
        song=TestGp5ExtendedHarmonicExport.fixture()
        song['samples']={1:dict(file='a.wav',base_note='A-4')}
        with self.muted_page(api.to_yaml(song),compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_gp5_harmonics(page,folder/'song.yaml')

    def test_gp_rhythm_clefs_real_controls(self):
        from tests.test_gpx import rhythm_clef_fixture,gp6,gp7
        for version,pack in ((6,gp6),(7,gp7)):
            with self.subTest(version=version),tempfile.TemporaryDirectory() as temporary:
                folder=Path(temporary);src=folder/('source.gpx' if version==6 else 'source.gp')
                src.write_bytes(pack(rhythm_clef_fixture(version,True)))
                target,_=gui.import_song(src,folder/'song.yaml',folder/'samples',native_tab=True)
                song=api.from_yaml(target.read_text(encoding='utf-8'))
                for sample in song['samples'].values():sample['file']=str((folder/sample['file']).resolve())
                with self.muted_page(api.to_yaml(song),width=1920,height=1080) as (page,state,controls):
                    self.assertFalse(state.error,state.error)
                    self.run_gp_rhythm_clefs(page,controls/'song.yaml')

    def test_midi_import_options_real_controls(self):
        from tests.test_tablature_sync import complete_song_seed
        song=complete_song_seed()
        for sample in song['samples'].values():sample['file']='a.wav'
        with self.muted_page(api.to_yaml(song),width=1920,height=1080) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_midi_import_options(page,folder/'song.yaml')

    def test_library_import_mix_real_controls(self):
        from tests.test_band_imports import ptb_fixture,tef2_fixture,tef3_fixture
        for name,fixture,values in [('ptb',ptb_fixture,dict(volume=63,pan=15)),
                                    ('tef2',tef2_fixture,dict(volume=6,pan=3)),
                                    ('tef3',tef3_fixture,dict(volume=6,pan=3))]:
            with self.subTest(format=name),tempfile.TemporaryDirectory() as temporary:
                folder=Path(temporary)
                source=folder/('source.ptb' if name=='ptb' else 'source.tef')
                source.write_bytes(fixture(**values))
                target,_=gui.import_song(source,folder/'song.yaml',folder/'samples')
                song=api.from_yaml(target.read_text(encoding='utf-8'))
                for sample in song['samples'].values():sample['file']=str((folder/sample['file']).resolve())
                with self.muted_page(api.to_yaml(song),width=1920,height=1080) as (page,state,controls):
                    self.assertFalse(state.error,state.error)
                    self.run_library_mixer(page,controls/'song.yaml')

    def test_mixer_interchange_real_controls(self):
        from tests.test_tablature_sync import complete_song_seed
        source = complete_song_seed()
        source['module']['title'] = 'Mixer interchange'
        for sample in source['samples'].values(): sample['file']='a.wav'
        track = source['score']['tracks']['guitar']
        for ch in track['channels']: source['module']['channels'][ch].update(volume=32,pan=8)
        track['midi'].update(source_volume=dict(value=63,mixer_volume=32),source_pan=dict(value=15,mixer_pan=8))
        with self.muted_page(api.to_yaml(source)) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_mixer_interchange(page,folder/'song.yaml')

    def test_hammer_engraving_falls_back_beyond_renderer_link_range(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['only'], []
        source['patterns']['verse']['rows'] = 60
        first, last = note('origin', 64), note('target', 67)
        first['hammer'] = last['hammer'] = True
        last['velocity'] = 95
        source['score']['patterns']['verse']['beats'] = [
            {**beat('first', [0, 1], [first]), 'text': 'Across long rest'},
            {**beat('last', [4, 1], [last]), 'text': 'End'}]
        source['score']['measures'] = [
            {'id': f'm{i}', 'from': {'occurrence': 'only', 'at': [i, 1]},
             'to': {'occurrence': 'only', 'at': [i + 1, 1]}, 'meter': [1, 4]} for i in range(5)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-grid [data-note=origin]')
            self.capture_engraving(page)
            page.evaluate("""()=>{
                const view=JSON.parse(JSON.stringify(SCORE.view));
                view.score.tracks.guitar.name='Fallback engraving';
                SCORE.editor.update(view);
            }""")
            displayed = page.evaluate("""tabRendered.tracks[0].staves[0].bars.flatMap(
                b=>b.voices[0].beats).filter(b=>b.notes.length).map(
                b=>({text:b.text,link:b.notes[0].isHammerPullOrigin}))""")
            self.assertEqual(displayed, [
                {'text': 'Across long rest · Hammer-on/pull-off: string 1', 'link': False},
                {'text': 'End · Hammer-on/pull-off: string 1', 'link': False}])
            page.wait_for_selector('.vt-tab-score svg')
            self.assertIn('Hammer-on/pull-off: string 1', page.inner_text('.vt-tab-score'))
            self.assertNotIn('rendering failed', page.inner_text('.vt-tab-status'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.history, [])

    def test_native_ghost_accents_hammer_refusals_chord_engraving_audio_and_undo(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module'].update(tempo=120, channels=[{'name': 'High'}, {'name': 'Low'}])
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['only'], []
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        high, low = note('high', 64), note('low', 59, 2, 0)
        high['slide'] = True
        low['volume'] = 23
        source['score']['patterns']['verse']['beats'] = [
            beat('origin', [0, 1], [high, low], value=2),
            beat('rest', [2, 1], [], value=4),
            beat('target', [3, 1], [note('next-high', 67, 1, 3), note('next-low', 62, 2, 3)], value=4)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            self.capture_engraving(page)
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0]'
            page.click('.vt-tab-grid th [data-at="0/1"]')
            page.click('[data-action=ghost]')
            page.wait_for_function("!EDQ.n && document.querySelector('.vt-tab-status').textContent.includes('explicit authored MIDI velocity')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(page.input_value('[data-ui=velocity]'), '')
            page.select_option('[data-ui=dynamics]', '95')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.velocity===95)")

            def rms(row=0):
                page.evaluate(f"async()=>{{await lvPlay(0,{row});LV.an.fftSize=8192;LV.pos=null}}")
                page.wait_for_function(f"LV.playing && !LV.loading && LV.pos?.scoreFrame>LV.ctx.sampleRate*({row}/24+.25)")
                result = page.evaluate("""()=>{
                    const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                    return {rms:Math.sqrt(x.reduce((sum,v)=>sum+v*v,0)/x.length),error:LV.err};
                }""")
                page.evaluate('lvStop()')
                self.assertIsNone(result['error'])
                return result['rms']

            plain = rms()
            self.assertGreater(plain, .001)
            for action, field, performed, accent in (
                    ('ghost', 'ghost', 79, 0), ('accent', 'accent', 111, 1),
                    ('heavy-accent', 'heavy_accent', 127, 2)):
                page.click(f'[data-action={action}]')
                self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.{field})")
                notes = state.song['score']['patterns']['verse']['beats'][0]['notes']
                for n in notes:
                    self.assertEqual([key for key in ('ghost', 'accent', 'heavy_accent') if n.get(key)], [field])
                    self.assertEqual(n['velocity'], 95)
                self.assertNotIn('string', notes[0])
                self.assertEqual(notes[1]['volume'], 23)
                self.assertEqual(page.input_value('[data-ui=velocity]'), '95')
                self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.isGhost)'), [field == 'ghost'] * 2)
                self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.accentuated)'), [accent] * 2)
                if field == 'ghost':
                    self.assertEqual(page.inner_text('.vt-tab-grid [data-note=high]'), '(0)')
                self.assertAlmostEqual(rms() / plain, performed / 95, delta=.035)
            page.click('[data-action=heavy-accent]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>!n.heavy_accent)")
            page.click('.vt-tab-grid [data-note=high]')
            page.click('[data-action=ghost]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].ghost")
            page.click('.vt-tab-grid th [data-at="0/1"]')
            self.assertEqual(page.get_attribute('[data-action=ghost]', 'aria-pressed'), 'mixed')
            page.click('[data-action=ghost]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.ghost)")
            for _ in range(2):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual(len(state.history), 5)
            saved = (folder / 'song.yaml').read_bytes()
            page.click('.vt-tab-grid th [data-at="0/1"]')
            page.click('[data-action=hammer]')
            page.wait_for_function("!EDQ.n && document.querySelector('.vt-tab-status').textContent.includes('hammer predecessor')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            self.assertTrue(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['slide'])
            page.click('.vt-tab-grid th [data-at="3/1"]')
            self.assertEqual(page.input_value('[data-ui=velocity]'), '')
            page.select_option('[data-ui=dynamics]', '95')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[2].notes.every(n=>n.velocity===95)")
            target_plain = rms(36)
            page.click('.vt-tab-grid th [data-at="0/1"]')
            page.click('[data-action=hammer]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.hammer)")
            self.assertFalse(state.song['score']['patterns']['verse']['beats'][0]['notes'][0].get('slide'))
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.isHammerPullOrigin)'), [True, True])
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.hammerPullDestination.fret)'), [3, 3])
            self.assertAlmostEqual(rms(36) / target_plain, 70 / 95, delta=.035)
            self.assertEqual(len(state.history), 7)
            for remaining in range(6, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_annotations_save_navigation_split_print_and_undo(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [{'name': 'High'}, {'name': 'Low'}]
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse', 'verse'], ['first', 'second'], []
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        high, low = note('high', 64), note('low', 59, 2, 0)
        high.update(velocity=73, slide=True)
        low.update(volume=23, tremolo_bar={'points': [{'position': 0, 'value': 0}, {'position': 12, 'value': 0}]})
        source['score']['patterns']['verse']['beats'] = [beat('long', [0, 1], [high, low], value=1)]
        source['score']['measures'] = [
            {'id': 'intro', 'from': {'occurrence': 'first', 'at': [0, 1]},
             'to': {'occurrence': 'first', 'at': [1, 1]}, 'meter': [1, 4],
             'marker': {'title': 'Intro', 'color': '#2468ac'}},
            {'id': 'return', 'from': {'occurrence': 'second', 'at': [1, 3]},
             'to': {'occurrence': 'second', 'at': [4, 3]}, 'meter': [1, 4],
             'marker': {'title': 'Return', 'color': '#aa3355'}}]
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=high]')
            annotation = 'Let ring <naturally> & breathe "café"'
            page.fill('[data-ui=beat-text]', annotation)
            page.click('[data-action=beat-text]')
            self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].text==={json.dumps(annotation)}")
            chord = state.song['score']['patterns']['verse']['beats'][0]
            self.assertNotIn('string', chord['notes'][0])
            self.assertEqual(chord['notes'], source['score']['patterns']['verse']['beats'][0]['notes'])
            texts = page.evaluate('tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices[0].beats).map(b=>b.text)')
            self.assertEqual(sum(annotation in (text or '') for text in texts), 2)
            self.assertIn('Tremolo bar: string 2', texts[0])
            self.assertNotIn('Velocity:', ' '.join(t or '' for t in texts))
            self.assertIn('string 1=73, string 2=inherit', page.inner_text('[data-ui=velocity-info]'))
            self.assertIn('Slide: string 1', texts[-1])
            self.assertEqual(page.evaluate('tabRendered.masterBars[0].section.text'), 'Intro')
            page.wait_for_selector('.vt-tab-score svg')
            self.assertIn(annotation, page.inner_text('.vt-tab-score'))
            self.assertNotIn('rendering failed', page.inner_text('.vt-tab-status'))

            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'intro')
            self.assertEqual(page.input_value('[data-ui=marker-color]'), '#2468ac')
            page.fill('[data-ui=marker-title]', 'Opening <A>')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "SCORE.view.score.measures[0].marker.title==='Opening <A>'")
            self.assertEqual(state.song['score']['measures'][0]['marker']['color'], '#2468ac')
            self.assertEqual(page.locator('[data-marker=intro]').evaluate('e=>e.style.borderLeftColor'), 'rgb(36, 104, 172)')
            self.assertEqual(page.evaluate('tabRendered.masterBars[0].section.text'), 'Opening <A>')
            page.click('[data-action=close-measures]')
            page.click('[data-action=marker-next]')
            self.settled(page, "SCORE.view.order===1 && CUR.o===1 && CUR.row===4")
            self.assertEqual(page.input_value('[data-ui=at]'), '1/3')
            page.click('[data-action=marker-previous]')
            self.settled(page, "SCORE.view.order===0 && CUR.o===0 && CUR.row===0")
            page.click('[data-marker=return]')
            self.settled(page, "SCORE.view.order===1 && CUR.row===4")
            self.assertEqual(page.input_value('[data-ui=at]'), '1/3')
            self.assertEqual(len(state.history), 2)

            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.locator('form button[type=submit]').click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate("tabRendered.masterBars.map(b=>b.section?.text).filter(t=>t && t!=='Unmetered')"),
                             ['Opening <A>', 'Return'])
            printed = preview.evaluate('tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices[0].beats).map(b=>b.text)')
            self.assertEqual(sum(annotation in (text or '') for text in printed), 2)
            self.assertIn(annotation, preview.inner_text('.vt-print-pages'))
            preview.close()

            page.click('[data-marker=intro]')
            self.settled(page, "SCORE.view.order===0 && CUR.row===0")
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'intro')
            page.fill('[data-ui=marker-color]', '')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "!('color' in SCORE.view.score.measures[0].marker)")
            self.assertEqual(state.song['score']['measures'][0]['marker'], {'title': 'Opening <A>'})
            page.fill('[data-ui=marker-title]', '')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "!SCORE.view.score.measures[0].marker")
            self.assertEqual(page.locator('[data-marker=intro]').count(), 0)
            page.click('[data-action=close-measures]')
            page.fill('[data-ui=beat-text]', '')
            page.click('[data-action=beat-text]')
            self.settled(page, "!('text' in SCORE.view.score.patterns.verse.beats[0])")
            self.assertEqual(len(state.history), 5)
            for remaining in range(4, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_slide_chord_exclusions_retriggered_engraving_and_undo(self):
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [{'name': 'High'}, {'name': 'Low'}]
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        chord = source['score']['patterns']['verse']['beats'][1]
        chord['notes'][0].update(bend={'points': [{'position': 0, 'value': 0}, {'position': 12, 'value': 4}]},
                                 vibrato=True)
        chord['notes'].append(dict(id='low', pitch=59, string=2, fret=0, volume=23,
                                  tremolo_bar={'points': [{'position': 0, 'value': 0}, {'position': 12, 'value': -2}]}))
        source['score']['patterns']['verse']['beats'][2]['notes'][0]['pitch'] = 66
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="note-1"]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid th [data-at="4/13"]')
            page.click('[data-action=slide]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.every(n=>n.slide)")
            notes = state.song['score']['patterns']['verse']['beats'][1]['notes']
            self.assertTrue(all(not n.get('bend') and not n.get('tremolo_bar') and not n.get('dead') for n in notes))
            self.assertTrue(notes[0]['vibrato'])
            self.assertNotIn('string', notes[0])
            self.assertEqual(notes[1]['volume'], 23)
            self.assertEqual(len(state.history), 1)
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[1]'
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.slideOutType)'), [1, 0])
            self.assertEqual(page.evaluate(rendered + '.notes[0].slideTarget.fret'), 2)
            self.assertIn('no following note', page.evaluate(rendered + '.text'))
            page.click('.vt-tab-grid [data-note="note-1"]')
            page.click('[data-action=dead]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].dead")
            self.assertFalse(state.song['score']['patterns']['verse']['beats'][1]['notes'][0].get('slide'))
            self.assertTrue(state.song['score']['patterns']['verse']['beats'][1]['notes'][1]['slide'])
            page.click('[data-action=bend]')
            page.click('[data-ui=curve-apply]')
            self.settled(page, "!!SCORE.view.score.patterns.verse.beats[1].notes[0].bend")
            n = state.song['score']['patterns']['verse']['beats'][1]['notes'][0]
            self.assertFalse(n.get('slide') or n.get('dead'))
            self.assertTrue(n['vibrato'])
            for remaining in range(2, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_pitch_curve_engraving_splits_at_authored_measure_without_restarting(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['pass-1'], []
        n = note('bend', 64)
        n['bend'] = {'points': [{'position': 0, 'value': 0}, {'position': 6, 'value': 4}, {'position': 12, 'value': 0}]}
        source['score']['patterns']['verse']['beats'] = [beat('long', [0, 1], [n], value=2)]
        source['score']['measures'] = [dict(id=f'm{i}', meter=[1, 4], **{
            'from': dict(occurrence='pass-1', at=[i, 1]), 'to': dict(occurrence='pass-1', at=[i+1, 1])}) for i in range(2)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=bend]')
            self.capture_engraving(page)
            # A display-only name change triggers a new engraving without a write.
            page.evaluate("()=>{const v=structuredClone(SCORE.view);v.score.tracks.guitar.name='Curve split';SCORE.editor.update(v)}")
            curves = page.evaluate("""tabRendered.tracks[0].staves[0].bars.slice(0,2).map(
                b=>b.voices[0].beats[0].notes[0].bendPoints.map(p=>[p.offset,p.value]))""")
            self.assertEqual(curves, [[[0, 0], [60, 4]], [[0, 4], [60, 0]]])
            self.assertTrue(page.evaluate('tabRendered.tracks[0].staves[0].bars[1].voices[0].beats[0].notes[0].isTieDestination'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_pitch_curve_editor_validation_engraving_and_atomic_history(self):
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [{'name': 'High'}, {'name': 'Low'}]
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        chord = source['score']['patterns']['verse']['beats'][1]
        chord['notes'][0]['dead'] = True
        chord['notes'].append(dict(id='low', pitch=59, string=2, fret=0, volume=23))
        with self.page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="note-1"]')
            self.capture_engraving(page)
            before = (folder / 'song.yaml').read_bytes()
            page.click('.vt-tab-grid [data-note="note-1"]')
            page.click('[data-action=bend]')
            self.assertEqual(page.input_value('[data-ui=curve-points]'), '0:0, 6:4, 12:4')
            page.fill('[data-ui=curve-points]', '6:4, 0:0')
            page.click('[data-ui=curve-apply]')
            self.assertIn('time order', page.inner_text('[data-ui=curve-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.fill('[data-ui=curve-points]', '0:0, 6:4, 6:2, 12:0')
            self.assertEqual(page.locator('[data-ui=curve-preview] circle').count(), 4)
            page.click('[data-ui=curve-apply]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].bend?.points.length===4")
            note = state.song['score']['patterns']['verse']['beats'][1]['notes'][0]
            expected = [{'position': p, 'value': v} for p, v in [(0, 0), (6, 4), (6, 2), (12, 0)]]
            self.assertEqual(note['bend']['points'], expected)
            self.assertFalse(note.get('dead'))
            self.assertNotIn('string', note)
            self.assertNotIn('volume', note)
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[1]'
            self.assertEqual(page.evaluate(rendered + '.notes[0].bendPoints.map(p=>[p.offset,p.value])'),
                             [[0, 0], [30, 4], [30, 2], [60, 0]])
            page.click('[data-action=bend]')
            page.click('[data-action=vibrato]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].vibrato")
            page.click('[data-ui=curve-apply]')
            self.assertIn('song changed', page.inner_text('.vt-tab-status'))
            self.assertEqual(len(state.history), 2)
            page.click('[data-action=close-curve]')
            self.assertEqual(page.evaluate(rendered + '.notes[0].vibrato'), 1)
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['notes'][0]['bend']['points'], expected)

            page.click('.vt-tab-grid th [data-at="4/13"]')
            page.click('[data-action=tremolo-bar]')
            self.assertEqual(page.input_value('[data-ui=curve-points]'), '0:0, 6:-2, 12:0')
            page.click('[data-ui=curve-apply]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.every(n=>n.tremolo_bar)")
            notes = state.song['score']['patterns']['verse']['beats'][1]['notes']
            self.assertTrue(all(not n.get('bend') and not n.get('dead') for n in notes))
            self.assertTrue(notes[0]['vibrato'])
            self.assertEqual(notes[1]['volume'], 23)
            self.assertNotIn('string', notes[0])
            self.assertEqual(page.evaluate(rendered + '.whammyBarPoints.map(p=>[p.offset,p.value])'),
                             [[0, 0], [30, -4], [60, 0]])
            self.assertEqual(len(state.history), 3)  # The whole chord is one transaction.
            # Different per-note bar curves are retained, not merged into a
            # misleading single alphaTab beat-level curve.
            page.click('.vt-tab-grid [data-note="low"]')
            page.click('[data-action=tremolo-bar]')
            page.select_option('[data-ui=curve-preset]', label='Dive')
            page.click('[data-ui=curve-apply]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[1].tremolo_bar.points[1].position===9")
            self.assertIsNone(page.evaluate(rendered + '.whammyBarPoints'))
            self.assertIn('individual curves', page.evaluate(rendered + '.text'))
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['written'], chord['written'])

            page.click('[data-action=tremolo-bar]')
            page.click('[data-action=remove-curve]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[1].tremolo_bar==null")
            self.assertTrue(state.song['score']['patterns']['verse']['beats'][1]['notes'][0]['tremolo_bar'])
            for remaining in range(4, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_note_technique_controls_chord_engraving_and_undo(self):
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [{'name': 'High'}, {'name': 'Low'}]
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        source['score']['patterns']['verse']['beats'][1]['notes'].append(
            dict(id='low', pitch=59, string=2, fret=0, volume=23))
        with self.page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="note-1"]')
            self.capture_engraving(page)
            before = (folder / 'song.yaml').read_bytes()
            original = json.loads(json.dumps(source['score']['patterns']['verse']['beats'][1]))
            page.click('.vt-tab-grid [data-note="note-1"]')
            page.click('[data-action=staccato]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].staccato")
            self.assertEqual(page.get_attribute('[data-action=staccato]', 'aria-pressed'), 'true')
            self.assertFalse(state.song['score']['patterns']['verse']['beats'][1]['notes'][1].get('staccato'))
            engraving = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[1].notes'
            self.assertEqual(page.evaluate(engraving + '.map(n=>n.isStaccato)'), [True, False])

            page.click('.vt-tab-grid th [data-at="4/13"]')
            self.assertEqual(page.get_attribute('[data-action=staccato]', 'aria-pressed'), 'mixed')
            page.click('[data-action=palm-mute]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.every(n=>n.palm_mute)")
            chord = state.song['score']['patterns']['verse']['beats'][1]
            self.assertTrue(all(not n.get('staccato') for n in chord['notes']))
            self.assertEqual(chord['written'], original['written'])
            self.assertEqual(chord['at'], original['at'])
            self.assertEqual(chord['notes'][1]['volume'], 23)
            self.assertNotIn('volume', chord['notes'][0])
            self.assertNotIn('string', chord['notes'][0])
            self.assertNotIn('fret', chord['notes'][0])
            self.assertEqual(page.evaluate(engraving + '.map(n=>[n.isPalmMute,n.isStaccato])'), [[True, False], [True, False]])
            self.assertEqual(len(state.history), 2)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].staccato")
            self.assertFalse(state.song['score']['patterns']['verse']['beats'][1]['notes'][1].get('palm_mute'))
            page.click('[data-action=redo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.every(n=>n.palm_mute)")

            page.click('.vt-tab-grid [data-note="note-1"]')
            page.click('[data-action=dead]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].dead")
            self.assertEqual(page.inner_text('.vt-tab-grid [data-note="note-1"]'), 'x')
            self.assertEqual(page.evaluate(engraving + '.map(n=>n.isDead)'), [True, False])
            chord = state.song['score']['patterns']['verse']['beats'][1]
            self.assertEqual(chord['notes'][0]['pitch'], original['notes'][0]['pitch'])
            self.assertNotIn('volume', chord['notes'][0])
            positions = [p for p in state.score_view()['positions'] if p['kind'] == 'note' and p['note'] == 'note-1']
            self.assertTrue(all(p['gate_effect'] == 'dead' and Fraction(*p['sounding_end']) < Fraction(*p['end']) for p in positions))
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats[1].notes[0].dead")
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].staccato")
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats[1].notes[0].staccato")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_tracker_print_uses_grouped_full_song_and_selected_channel_without_writes(self):
        song = api.from_yaml(RAW_SONG)
        song.pop('score')
        song['orders'] = ['verse', 'verse']
        with self.muted_page(api.to_yaml(song), score_view=None) as (page, state, folder):
            before = (folder/'song.yaml').read_bytes()
            history = (list(state.history), list(state.future))
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score[data-preview-notes][data-bars] svg')
            source_count = page.locator('.vt-tab-score').get_attribute('data-preview-notes')
            staves = int(page.locator('.vt-tab-score').get_attribute('data-preview-staves'))
            bars = page.locator('.vt-tab-score').get_attribute('data-bars')
            page.click('[data-action=print]')
            frame = page.locator('#score-print-frame').element_handle().content_frame()
            self.print_ready(frame)
            self.assertEqual(frame.locator('input[name=track]').count(), staves)
            self.assertIn(f'{source_count} source notes', frame.inner_text('[data-print=summary]'))
            self.assertEqual(frame.input_value('[name=last]'), bars)
            self.assertEqual(frame.input_value('[name=notation]'), 'staff')
            self.assertTrue(frame.is_disabled('[name=notation]'))
            self.capture_engraving(frame)
            frame.locator('form button[type=submit]').click(); self.print_ready(frame)
            self.assertEqual(frame.evaluate('tabRendered.masterBars.length'), int(bars))
            frame.evaluate('()=>{window.printCalls=0;window.print=()=>window.printCalls++}')
            frame.click('[data-print=print]')
            self.assertEqual(frame.evaluate('printCalls'), 1)
            page.click('button:text("Close preview")')
            page.select_option('[data-ui=track]', '0')
            page.click('[data-action=print]')
            frame = page.locator('#score-print-frame').element_handle().content_frame()
            self.print_ready(frame)
            self.assertEqual(frame.locator('input[name=track]').count(), 1)
            self.assertEqual(frame.input_value('[name=last]'), bars)
            frame.fill('[name=first]', '2')
            frame.fill('[name=last]', '2')
            frame.locator('form button[type=submit]').click(); self.print_ready(frame)
            self.assertIn('Bars 2–2', frame.inner_text('.vt-print-status'))
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            self.assertEqual((state.history, state.future), history)
            self.assertEqual(errors, [])

    def test_full_song_print_occurrences_ties_layout_and_no_writes(self):
        with self.page(PRINT_SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            history = (list(state.history), list(state.future))
            page.evaluate("tab('tab')")
            page.wait_for_selector('[data-action=print]')
            page.click('[data-action=print]')
            page.wait_for_selector('#score-print-frame')
            frame = page.locator('#score-print-frame').element_handle().content_frame()
            self.print_ready(frame)
            frame.get_by_role('button', name='Print / Save PDF', exact=True).evaluate('e=>{window.printCalls=0;window.print=()=>window.printCalls++}')
            frame.get_by_role('button', name='Print / Save PDF', exact=True).click()
            self.assertEqual(frame.evaluate('window.printCalls'), 1)
            page.evaluate('() => {window.printTransportCalls=0; window.printSavedPlay=lvPlay; lvPlay=()=>window.printTransportCalls++;}')
            page.get_by_role('button', name='Close preview', exact=True).focus()
            page.keyboard.press('F6')
            self.assertEqual(page.evaluate('window.printTransportCalls'), 0)
            page.evaluate('lvPlay=window.printSavedPlay; delete window.printSavedPlay')
            frame.get_by_role('button', name='Print / Save PDF', exact=True).focus()
            page.keyboard.press('Escape')
            self.assertFalse(page.locator('#score-print-dialog').is_visible())
            page.click('[data-action=print]')
            page.wait_for_selector('#score-print-frame')
            self.print_ready(page.locator('#score-print-frame').element_handle().content_frame())
            page.get_by_role('button', name='Close preview', exact=True).click()
            self.assertFalse(page.locator('#score-print-dialog').is_visible())
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            errors = []
            preview.on('pageerror', lambda error: errors.append(str(error)))
            self.print_ready(preview)
            self.assertIn('4 order occurrences · 3 authored measures · 3 displayed bars', preview.inner_text('[data-print=summary]'))
            self.capture_engraving(preview)
            preview.evaluate('() => {window.printCalls = 0; window.print = () => { window.printCalls++; };}')
            preview.select_option('[name=breaks]', ['1', '2'])
            preview.fill('[name=composer]', 'Print-only composer')
            preview.get_by_role('button', name='Update preview', exact=True).click()
            self.print_ready(preview)
            model = preview.evaluate("""() => ({title: tabRendered.title, composer: tabRendered.music, tempo: tabRendered.tempo,
                meters: tabRendered.masterBars.map(b => [b.timeSignatureNumerator,b.timeSignatureDenominator]),
                tracks: tabRendered.tracks.map(t => ({name:t.name, clef:t.staves[0].bars[0].clef,key:t.staves[0].bars[0].keySignature,
                    notes:t.staves[0].bars.flatMap(b=>b.voices[0].beats.flatMap(b=>b.notes.map(n=>({pitch:n.realValue,tied:n.isTieDestination,spelling:n.accidentalMode}))))}))})""")
            self.assertEqual(model['title'], 'Full song print')
            self.assertEqual(model['composer'], 'Print-only composer')
            self.assertEqual(model['tempo'], 125)
            self.assertEqual(model['meters'], [[6, 4], [2, 4], [8, 4]])
            self.assertEqual([t['name'] for t in model['tracks']], ['Lead guitar', 'Bass guitar'])
            self.assertEqual(preview.evaluate('tabRenderApi.tracks.map(t=>t.name)'), ['Lead guitar', 'Bass guitar'])
            self.assertIn('Lead guitar', preview.inner_text('.vt-print-pages'))
            self.assertIn('Bass guitar', preview.inner_text('.vt-print-pages'))
            self.assertEqual([t['key'] for t in model['tracks']], [6, -3])
            self.assertNotEqual(model['tracks'][0]['clef'], model['tracks'][1]['clef'])
            self.assertEqual([n['pitch'] for n in model['tracks'][0]['notes']], [65, 65, 65, 65, 65])
            self.assertEqual([n['tied'] for n in model['tracks'][0]['notes']], [False, True, True, False, False])
            self.assertTrue(all(n['spelling'] == preview.evaluate('alphaTab.model.NoteAccidentalMode.ForceSharp') for n in model['tracks'][0]['notes']))
            self.assertEqual(preview.locator('.vt-print-page').count(), 3)
            self.assertEqual(preview.evaluate('window.printCalls'), 0)
            preview.get_by_role('button', name='Print / Save PDF', exact=True).click()
            self.assertEqual(preview.evaluate('window.printCalls'), 1)
            preview.emulate_media(media='print')
            self.assertTrue(preview.locator('.vt-print-controls').is_hidden())
            self.assertTrue(preview.evaluate("[...document.querySelectorAll('.vt-print-content')].every(e=>e.scrollHeight<=e.clientHeight+1 && e.scrollWidth<=e.clientWidth+1)"))
            pdf = preview.pdf(prefer_css_page_size=True, print_background=True)
            self.assertTrue(pdf.startswith(b'%PDF-'))
            self.assertEqual(len(re.findall(rb'/Type /Page\b', pdf)), 3)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual((state.history, state.future), history)
            self.assertEqual(errors, [])
            preview.close()

    def test_print_modes_track_selection_invalid_geometry_and_stale_snapshot(self):
        with self.page(PRINT_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.capture_engraving(preview)
            preview.uncheck('[name=track][value=lead]')
            preview.select_option('[name=notation]', 'staff')
            preview.select_option('[name=paper]', 'letter')
            preview.select_option('[name=orientation]', 'landscape')
            preview.fill('[name=left]', '20')
            preview.get_by_role('button', name='Update preview', exact=True).click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate('tabRendered.tracks.map(t=>[t.name,t.staves[0].showStandardNotation,t.staves[0].showTablature])'), [['Bass guitar', True, False]])
            self.assertEqual(preview.locator('.vt-print').evaluate("e=>[e.style.getPropertyValue('--vt-paper-width'),e.style.getPropertyValue('--vt-paper-height')]"), ['279.4mm', '215.9mm'])
            preview.select_option('[name=notation]', 'tab')
            preview.get_by_role('button', name='Update preview', exact=True).click()
            self.print_ready(preview)
            self.assertEqual(preview.evaluate('[tabRendered.tracks[0].staves[0].showStandardNotation,tabRendered.tracks[0].staves[0].showTablature]'), [False, True])
            preview.fill('[name=scale]', '150')
            preview.fill('[name=top]', '60')
            preview.fill('[name=bottom]', '60')
            preview.select_option('[name=notation]', 'both')
            preview.check('[name=track][value=lead]')
            preview.get_by_role('button', name='Update preview', exact=True).click()
            preview.wait_for_function("document.querySelector('.vt-print-status').textContent.startsWith('Cannot print') || !document.querySelector('[data-print=print]').disabled")
            self.assertIn('taller than the page', preview.inner_text('.vt-print-status'))
            self.assertTrue(preview.locator('[data-print=print]').is_disabled())
            preview.uncheck('[name=track][value=lead]')
            preview.uncheck('[name=track][value=bass]')
            preview.get_by_role('button', name='Update preview', exact=True).click()
            self.assertIn('Choose at least one track', preview.inner_text('.vt-print-status'))
            self.assertTrue(preview.locator('[data-print=print]').is_disabled())
            for override in ({'revision': 'stale'}, {'song': 'another-song.yaml'}):
                preview.goto(self.print_url(page, state, **override))
                preview.wait_for_selector('#score-print[role=alert]')
                self.assertIn('song changed', preview.inner_text('#score-print'))
                self.assertEqual(preview.locator('.vt-print-page').count(), 0)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            preview.close()

    def test_long_score_print_automatic_pages_and_unmetered_remainder(self):
        song = PRINT_SONG.replace('orders: [verse, bridge, repeat, repeat]',
            'orders: [verse, bridge, ' + ', '.join(['repeat'] * 80) + ']').replace(
            'order_ids: [verse-1, bridge-1, repeat-1, repeat-2]',
            'order_ids: [verse-1, bridge-1, ' + ', '.join(f'repeat-{i}' for i in range(1, 81)) + ']')
        with self.page(song) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.assertIn('82 order occurrences · 3 authored measures · 81 displayed bars', preview.inner_text('[data-print=summary]'))
            self.assertIn('Unmetered', preview.inner_text('.vt-print-pages'))
            page_count = preview.locator('.vt-print-page').count()
            self.assertGreater(page_count, 1)
            self.assertEqual(preview.locator('.vt-print-part[data-last-bar="80"]').count(), 1)
            pdf = preview.pdf(prefer_css_page_size=True, print_background=True)
            self.assertEqual(len(re.findall(rb'/Type /Page\b', pdf)), page_count)
            preview.close()

    def test_print_narrow_preview_keeps_both_paper_edges_reachable(self):
        with self.page(PRINT_SONG) as (page, state, folder):
            preview = page.context.browser.new_page(viewport={'width': 368, 'height': 900})
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            geometry = preview.locator('.vt-print-pages').evaluate("""e=>{
                e.scrollLeft=0; const paper=e.querySelector('.vt-print-page'), left=paper.getBoundingClientRect().left,
                    container=e.getBoundingClientRect();
                e.scrollLeft=e.scrollWidth; const right=paper.getBoundingClientRect().right;
                return {left, containerLeft:container.left, right, containerRight:container.right, width:paper.getBoundingClientRect().width};
            }""")
            self.assertGreaterEqual(geometry['left'], geometry['containerLeft'] - 1)
            self.assertLessEqual(geometry['right'], geometry['containerRight'] + 1)
            self.assertAlmostEqual(geometry['width'], 210 * 96 / 25.4, delta=1)
            preview.close()

    def test_track_notation_and_beat_stem_reach_renderer_without_retuning(self):
        with self.muted_page(SONG) as (page, state, folder):
            self.open_tab(page)
            self.capture_engraving(page)
            played = state.pattern_rows(0, occurrence='occ-verse')['rows']
            self.open_setup(page)
            self.assertTrue(page.locator('[data-ui=name]').evaluate('(e) => e.readOnly'))
            page.fill('[data-ui=display-name]', 'Lead guitar')
            page.fill('[data-ui=color]', '#2468ac')
            page.fill('[data-ui=key-fifths]', '-3')
            page.select_option('[data-ui=key-mode]', 'minor')
            page.select_option('[data-ui=track-stem]', 'down')
            for clef, enum_name in [('bass', 'F4'), ('alto', 'C3'), ('tenor', 'C4'), ('percussion', 'Neutral'), ('treble', 'G2')]:
                page.select_option('[data-ui=clef]', clef)
                page.click('.vt-tab-setup button[type=submit]')
                self.settled(page, f"SCORE.view.score.tracks.guitar.clef === '{clef}'")
                page.wait_for_function(f"tabRendered.tracks[0].staves[0].bars[0].clef === alphaTab.model.Clef.{enum_name}")
                self.assertNotIn('rendering failed', page.inner_text('.vt-tab-status'))
            self.assertEqual(page.evaluate("[tabRendered.tracks[0].name,tabRendered.tracks[0].staves[0].bars[0].keySignature,tabRendered.tracks[0].staves[0].bars[0].keySignatureType]"), ['Lead guitar', -3, 1])
            self.assertEqual(page.evaluate("tabRendered.tracks[0].color.rgba.toLowerCase()"), '#2468ac')
            self.assertEqual(page.inner_text('[data-ui=track] option:checked'), 'Lead guitar')
            page.click('[data-action=close-setup]')
            page.click('.vt-tab-grid [data-note="note-a"]')
            for selected, expected in [('up', 0), ('auto', None), ('inherit', 1)]:
                page.select_option('[data-ui=beat-stem]', selected)
                page.click('[data-action=beat-stem]')
                condition = "!('stem' in SCORE.view.score.patterns.verse.beats[0])" if selected == 'inherit' else f"SCORE.view.score.patterns.verse.beats[0].stem === '{selected}'"
                self.settled(page, condition)
                self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].preferredBeamDirection'), expected)
            self.assertEqual(state.pattern_rows(0, occurrence='occ-verse')['rows'], played)

    def test_enharmonic_spelling_renderer_undo_and_invalid_spelling(self):
        song = SONG.replace('pitch: 64, string: 1, fret: 0', 'pitch: 66, string: 1, fret: 2')
        with self.page(song) as (page, state, folder):
            self.open_tab(page)
            self.capture_engraving(page)
            played = state.pattern_rows(0, occurrence='occ-verse')['rows']
            page.click('.vt-tab-grid [data-note="note-a"]')
            page.keyboard.press('e')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].spelling?.step === 'G'")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['spelling'], {'step': 'G', 'alter': -1})
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].notes.map(n=>[n.accidentalMode,n.realValue,n.string,n.fret])'), [[5, 66, 2, 2]])
            page.keyboard.press('e')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].spelling?.step === 'F'")
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].notes[0].accidentalMode'), 3)
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].spelling?.step === 'G'")
            page.select_option('[data-ui=spelling-alter]', '2')
            page.select_option('[data-ui=spelling-step]', 'E')
            page.click('[data-action=spelling]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].spelling?.alter === 2")
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].notes[0].accidentalMode'), 4)
            before, history = (folder / 'song.yaml').read_bytes(), len(state.history)
            page.select_option('[data-ui=spelling-alter]', '1')
            page.select_option('[data-ui=spelling-step]', 'C')
            page.click('[data-action=spelling]')
            page.wait_for_function("!EDQ.n && document.querySelector('.vt-tab-status').textContent.includes('spelling does not match pitch')")
            self.assertEqual(((folder / 'song.yaml').read_bytes(), len(state.history)), (before, history))
            page.select_option('[data-ui=spelling-alter]', 'auto')
            page.click('[data-action=spelling]')
            self.settled(page, '!SCORE.view.score.patterns.verse.beats[0].notes[0].spelling')
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0].notes[0].accidentalMode'), 0)
            page.click('.vt-tab-grid [data-note="note-b"]')
            self.assertFalse(page.locator('[data-ui=spelling-alter] option[value="0"]').evaluate('(e)=>e.disabled || e.matches(":disabled")'), page.locator('[data-ui=spelling-alter]').evaluate('(e)=>e.outerHTML'))
            page.select_option('[data-ui=spelling-alter]', '0')
            page.select_option('[data-ui=spelling-step]', 'D')
            page.click('[data-action=spelling]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].spelling?.step === 'D'")
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats.flatMap(b=>b.notes).at(-1).accidentalMode'), 2)
            self.assertEqual(state.pattern_rows(0, occurrence='occ-verse')['rows'], played)
            self.assertNotIn('rendering failed', page.inner_text('.vt-tab-status'))


@page_fixture.skip_without_playwright
class TestScoreDeliveryPage(TablaturePageBase, unittest.TestCase):
    """Portable images and PDF use the same paginated score as the preview."""
    def capture_engraving(self, page):
        page.evaluate("""() => {
          const render = alphaTab.AlphaTabApi.prototype.renderScore;
          alphaTab.AlphaTabApi.prototype.renderScore = function(score, ...args) {
            window.tabRendered = score; return render.call(this, score, ...args);
          };
        }""")

    def export_preview(self, preview, folder, *, native=False):
        """Exercise real Save buttons; replace only the native file chooser endpoint."""
        import base64
        from PIL import Image, ImageFilter, ImageChops
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        count = preview.locator('.vt-print-page').count()
        self.assertGreater(count, 0)
        index = min(1, count - 1)
        preview.select_option('[name=imagePage]', str(index))
        paper = preview.locator('.vt-print-page').nth(index)
        expected = Image.open(io.BytesIO(paper.screenshot())).convert('RGB')
        captured = []
        def save(route):
            body = route.request.post_data_json
            self.assertIn(body['format'], ('svg', 'png', 'jpg', 'bmp'))
            self.assertTrue(body['song'])
            self.assertTrue(body['revision'])
            target = folder / ('score-page.' + body['format'])
            captured.append(body)
            if native:
                route.continue_()
            else:
                target.write_bytes(base64.b64decode(body['data'], validate=True))
                route.fulfill(json={'path': str(target)})
        preview.route('**/api/score_export', save)
        try:
            for fmt in ('svg', 'png', 'jpg', 'bmp'):
                preview.click(f'[data-print={fmt}]')
                preview.wait_for_function("document.querySelector('.vt-print-status').textContent.startsWith('Saved ') || document.querySelector('.vt-print-status').textContent.startsWith('Image export failed')")
                self.assertTrue(preview.inner_text('.vt-print-status').startswith('Saved '), preview.inner_text('.vt-print-status'))
            self.assertEqual([body['format'] for body in captured], ['svg', 'png', 'jpg', 'bmp'])
        finally:
            preview.unroute('**/api/score_export', save)
        svg = (folder / 'score-page.svg').read_text(encoding='utf-8')
        self.assertIn('data:', svg)
        self.assertIn('VTExportMusic', svg)
        self.assertIn('SIL OPEN FONT LICENSE', svg)
        self.assertNotIn('url(/', svg)
        self.assertNotIn('foreignObject', svg)
        image = Image.open(folder / 'score-page.png').convert('RGB')
        for fmt in ('jpg', 'bmp'):
            other = Image.open(folder / ('score-page.' + fmt)).convert('RGB')
            self.assertEqual(other.size, image.size)
            if fmt == 'bmp':
                self.assertIsNone(ImageChops.difference(other,image).getbbox())
            else:
                difference = ImageChops.difference(other,image)
                self.assertLess(sum(v*n for v,n in enumerate(difference.convert('L').histogram()))/(image.width*image.height),2)
        self.assertAlmostEqual(image.width / expected.width, 2, delta=.01)
        self.assertAlmostEqual(image.height / expected.height, 2, delta=.01)
        # Ink overlap detects missing music fonts, shifted systems and empty raster exports.
        def mask(image):
            return image.convert('L').point(lambda v: 255 if v < 150 else 0)
        actual = mask(image.resize(expected.size, Image.Resampling.LANCZOS))
        wanted = mask(expected)
        wanted_ink = sum(wanted.histogram()[128:])
        self.assertGreater(wanted_ink, 1000)
        overlap = ImageChops.multiply(actual.filter(ImageFilter.MaxFilter(3)), wanted)
        self.assertGreater(sum(overlap.histogram()[128:]) / wanted_ink, .92)
        self.assertLess(sum(actual.histogram()[128:]) / wanted_ink, 1.4)
        offline = preview.context.browser.new_page(viewport={'width': expected.width, 'height': expected.height})
        try:
            offline.route('http://**/*', lambda route: route.abort())
            offline.route('https://**/*', lambda route: route.abort())
            offline.goto((folder / 'score-page.svg').resolve().as_uri())
            offline.evaluate('document.fonts.ready')
            self.assertTrue(offline.evaluate("document.fonts.check('20px VTExportMusic')"))
            offline.bring_to_front()
            offline.screenshot(path=str(folder / 'score-svg-offline.png'))
        finally:
            offline.close()
        pdf = preview.pdf(prefer_css_page_size=True, print_background=True)
        (folder / 'score.pdf').write_bytes(pdf)
        self.assertTrue(pdf.startswith(b'%PDF-'))
        self.assertEqual(len(re.findall(rb'/Type /Page\b', pdf)), count)
        print('score delivery:', count, 'PDF pages;', image.size, 'PNG; embedded offline music font')

    def test_selected_tracks_bar_range_portable_svg_png_and_pdf(self):
        with self.page(PRINT_SONG) as (page, state, folder):
            original = state.song_path.read_bytes()
            history = (list(state.history), list(state.future))
            preview = page.context.browser.new_page()
            try:
                preview.goto(self.print_url(page, state)); self.print_ready(preview)
                self.capture_engraving(preview)
                preview.select_option('[name=breaks]', ['1', '2'])
                preview.click('button[type=submit]'); self.print_ready(preview)
                self.assertEqual(preview.locator('.vt-print-page').count(), 3)
                output = Path(os.environ.get('VT_SCORE_DELIVERY_EVIDENCE', folder / 'exports')).resolve()
                from vulturetracker import server
                window = mock.Mock()
                window.create_file_dialog.side_effect = [(str(output / ('score-page.'+fmt)),) for fmt in ('svg','png','jpg','bmp')]
                with mock.patch.dict(sys.modules, {'webview': SimpleNamespace(SAVE_DIALOG=30)}), \
                     mock.patch.object(server.Handler, 'window', window):
                    self.export_preview(preview, output, native=True)
                self.assertEqual(window.create_file_dialog.call_count, 4)
                preview.uncheck('[name=track][value=bass]')
                preview.fill('[name=first]', '2'); preview.fill('[name=last]', '3')
                self.assertTrue(preview.is_disabled('[data-print=svg]'))
                preview.click('button[type=submit]'); self.print_ready(preview)
                self.assertEqual(preview.evaluate('tabRendered.tracks.map(t=>t.name)'), ['Lead guitar'])
                self.assertEqual(preview.evaluate('tabRendered.masterBars.map(b=>b.timeSignatureNumerator)'), [2, 8])
                self.assertIn('Source bars 2', preview.inner_text('.vt-print-pages'))
                self.assertEqual(preview.locator('.vt-print-page').count(), 2)
                self.assertIn('Bars 2', preview.inner_text('.vt-print-status'))
                preview.fill('[name=first]', '3'); preview.fill('[name=last]', '2')
                preview.click('button[type=submit]')
                self.assertIn('first bar must not follow', preview.inner_text('.vt-print-status'))
                self.assertTrue(preview.is_disabled('[data-print=png]'))
                self.assertEqual(state.song_path.read_bytes(), original)
                self.assertEqual((state.history, state.future), history)
            finally:
                preview.close()


if __name__ == '__main__':
    unittest.main()
