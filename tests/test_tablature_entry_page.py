"""Piano, fretboard, matrix, staff-click entry, duration fit, and beat/voice Playwright tests."""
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
class TestTablatureEntryPage(TablaturePageBase, unittest.TestCase):
    def test_tuxguitar_written_staff_click_accounts_for_capo_and_undo(self):
        song=api.from_yaml(SONG)
        track=song['score']['tracks']['guitar'];track['capo']=2;track['tuning']=[n-2 for n in track['tuning']]
        with self.muted_page(api.to_yaml(song),compact=True) as (page,state,folder):
            before=(folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page)
            page.click('[data-ui=view-tuxguitar]')
            page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            point=page.evaluate("""()=>{
              const beat=tabRendered.tracks[0].staves[0].bars[0].voices[0].beats.find(b=>b.notes.some(n=>n.fret===3));
              const bounds=tabRenderApi.boundsLookup.findBeats(beat)[0];
              const renderer=tabRenderApi.renderer.instance.layout.getRendererForBar('score',beat.voice.bar);
              const surface=document.querySelector('.vt-tab-score .at-surface');
              const marker=document.createElement('div');Object.assign(marker.style,{position:'absolute',left:bounds.onNotesX+'px',
                top:(bounds.barBounds.visualBounds.y+renderer.getLineY(1))+'px',width:'1px',height:'1px',pointerEvents:'none'});
              surface.append(marker);marker.scrollIntoView({block:'center'});const m=marker.getBoundingClientRect();marker.remove();return {x:m.x,y:m.y};
            }""")
            page.mouse.click(point['x'],point['y'])  # Written D5 -> sounding E4 with capo 2.
            self.settled(page,'SCORE.view.score.patterns.verse.beats.find(b=>b.id==="beat-b").notes.some(n=>n.pitch===64)')
            edited=(folder/'song.yaml').read_bytes();self.assertNotEqual(edited,before)
            page.click('[data-action=undo]')
            self.settled(page,'!SCORE.view.score.patterns.verse.beats.find(b=>b.id==="beat-b").notes.some(n=>n.pitch===64)')
            self.assertEqual((folder/'song.yaml').read_bytes(),before)
            page.click('[data-action=redo]')
            self.settled(page,'SCORE.view.score.patterns.verse.beats.find(b=>b.id==="beat-b").notes.some(n=>n.pitch===64)')
            self.assertEqual((folder/'song.yaml').read_bytes(),edited)

    def test_native_fret_place_serial_digits_and_drum_100(self):
        for drums, digits, expected in [(False,'12',[1,12]),(True,'100',[1,10,100])]:
            source = self.piano_song()
            source['score']['tracks']['guitar']['max_fret'] = 29
            rest = source['score']['patterns']['verse']['beats'][-1]
            rest.pop('text')
            if drums:
                source['score']['tracks']['guitar'].update(tuning=[0,0,0],capo=0,midi=dict(bank=128,program=0))
                source['score']['patterns']['verse']['beats'] = [rest]
            with self.subTest(drums=drums), self.muted_page(api.to_yaml(source),compact=True) as (page,state,folder):
                self.assertFalse(state.error,state.error)
                before = (folder/'song.yaml').read_bytes()
                page.evaluate("tab('tab')")
                page.wait_for_selector('.vt-tab-inspector')
                page.locator('.vt-tab-inspector > summary').click()
                page.fill('[data-ui=at]','9/4')
                page.click('[data-action=go]')
                page.select_option('[data-ui=duration]','8')
                held, requests, responses = [], [], []
                page.route('**/api/score_command',lambda route: held.append(route))
                page.on('request',lambda r: requests.append(r.post_data_json)
                        if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
                page.on('response',lambda r: responses.append(r.json())
                        if r.request.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
                revision = page.evaluate('SCORE.view.revision')
                page.locator('#tab-editor').focus()
                page.keyboard.type(digits)
                page.wait_for_function('EDQ.n===1')
                self.assertEqual(len(held),1)
                held[0].continue_()
                self.settled(page,f"SCORE.view.score.patterns.verse.beats.some(b=>b.at[0]===9&&b.at[1]===4&&b.notes[0]?.fret==={expected[-1]})")
                self.assertEqual(len(requests),len(digits))
                self.assertEqual(requests[0]['action'],'place')
                self.assertNotIn('fit',requests[0])
                self.assertEqual(requests[0]['revision'],revision)
                self.assertEqual([r['revision'] for r in requests[1:]],[r['revision'] for r in responses[:-1]])
                inserted = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['at']==[9,4])
                nid,bid = inserted['notes'][0]['id'],inserted['id']
                self.assertTrue(all(r['note']['id']==nid and r['beat']==bid for r in requests[1:]))
                self.assertEqual(inserted['notes'][0]['pitch'],100 if drums else 74)
                self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat,CUR.score.note]'),[[9,4],bid,nid])
                self.assertEqual(len(state.history),len(digits))
                if not drums:
                    for digit,value in [('3',3),('0',0),('1',1)]:
                        page.keyboard.type(digit)
                        self.settled(page,f"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='{bid}').notes[0].fret==={value}")
                        expected.append(value)
                    page.wait_for_timeout(1100)
                    page.keyboard.type('2')  # Past the source timeout: replace with 2, not 12.
                    self.settled(page,f"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='{bid}').notes[0].fret===2")
                    expected.append(2)
                else:
                    count = len(requests)
                    page.keyboard.type('0')  # 1000 is out of the bounded drum range.
                    self.assertIn('1 to 100',page.locator('.vt-tab-status').inner_text())
                    self.assertEqual(len(requests),count)
                for value in reversed(expected[:-1]):
                    page.click('[data-action=undo]')
                    self.settled(page,f"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='{bid}').notes[0].fret==={value}")
                page.click('[data-action=undo]')
                self.settled(page,f"!SCORE.view.score.patterns.verse.beats.some(b=>b.id==='{bid}')")
                self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_edit_completion_preserves_new_voice_selection(self):
        for action in ('velocity', 'duration', 'string-down', 'paste-safe'):
            source = self.piano_song()
            source['score']['patterns']['verse']['beats'] = [
                b for b in source['score']['patterns']['verse']['beats'] if b['voice'] == 0]
            source['score']['patterns']['verse']['beats'][-1].pop('text')
            with self.subTest(action=action), self.muted_page(api.to_yaml(source)) as (page, state, folder):
                original = state.song_path.read_bytes()
                page.click('[data-t=tab]')
                page.wait_for_selector('.vt-tab-grid [data-note=n0]')
                self.settled(page, '!SCORE.pending')
                page.click('.vt-tab-grid [data-note=n0]')
                if action in ('velocity', 'duration'):
                    page.click('[data-action=select-all]')
                if action == 'velocity':
                    page.fill('[data-ui=velocity]', '63')
                elif action == 'duration':
                    page.select_option('[data-ui=duration]', '16')
                elif action == 'paste-safe':
                    page.click('[data-action=copy]')
                    page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
                    page.fill('[data-ui=at]', '3/2')
                    page.click('[data-action=go]')
                held = []
                endpoint = '**/api/score*'
                page.route(endpoint, lambda route: held.append(route) if route.request.method == 'POST' else route.continue_())
                with page.expect_request(lambda r: r.method == 'POST' and urlsplit(r.url).path in ('/api/score', '/api/score_command')):
                    page.click(f'[data-action={action}]')
                page.wait_for_function('EDQ.n===1')
                self.assertEqual(len(held), 1)
                page.select_option('[data-ui=voice]', label='2')
                self.assertEqual(page.input_value('[data-ui=voice]'), '1')
                selected = page.evaluate('JSON.stringify(CUR.score)')
                held[0].continue_()
                self.settled(page, "!document.querySelector('[data-ui=track]').disabled")
                page.unroute(endpoint)
                self.assertEqual(len(state.history), 1, page.inner_text('.vt-tab-status'))
                self.assertEqual(page.evaluate('JSON.stringify(CUR.score)'), selected,
                                 'Finishing an edit must not undo later navigation')
                self.assertEqual(page.input_value('[data-ui=voice]'), '1')
                edited = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'voice-0')
                note = next(n for n in edited['notes'] if n['id'] == 'n0')
                if action == 'velocity':
                    self.assertEqual(note['velocity'], 63)
                elif action == 'duration':
                    self.assertEqual(edited['written']['value'], 16)
                elif action == 'string-down':
                    self.assertEqual((note['pitch'], note['string'], note['fret']), (66, 2, 0))
                else:
                    pasted = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['at'] == [3, 2])
                    self.assertEqual(pasted['notes'][0]['pitch'], 66)
                    self.assertNotEqual(pasted['notes'][0]['id'], 'n0')
                saved = state.song_path.read_bytes()
                self.assertNotEqual(saved, original)
                page.click('[data-action=undo]')
                self.settled(page, 'S.undo===0')
                self.assertEqual(state.song_path.read_bytes(), original)
                page.click('[data-action=redo]')
                self.settled(page, 'S.redo===0')
                self.assertEqual(state.song_path.read_bytes(), saved)

    def test_native_fret_queued_cancellation_preserves_completed_first_edit(self):
        for change in ('voice','string','away-back','external','failed'):
            source = self.piano_song()
            source['score']['tracks']['guitar']['max_fret'] = 29
            if change != 'failed':
                source['score']['patterns']['verse']['beats'][-1].pop('text')
            with self.subTest(change=change), self.muted_page(api.to_yaml(source),compact=True) as (page,state,folder):
                before = (folder/'song.yaml').read_bytes()
                page.evaluate("tab('tab')")
                page.wait_for_selector('.vt-tab-inspector')
                page.locator('.vt-tab-inspector > summary').click()
                page.fill('[data-ui=at]','9/4')
                page.click('[data-action=go]')
                page.select_option('[data-ui=duration]','8')
                held, requests = [], []
                page.route('**/api/score_command',lambda route: held.append(route))
                page.on('request',lambda r: requests.append(r.post_data_json)
                        if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
                page.locator('#tab-editor').focus()
                page.keyboard.type('12')
                page.wait_for_function('EDQ.n===1')
                self.assertEqual(len(held),1)
                if change in ('voice','string','away-back'):
                    page.evaluate("""kind=>{
                        const p={order:0,pattern:'verse',track:'guitar',voice:0,at:[9,4],string:1};
                        SCORE.editor.setSelection({...p,...(kind==='voice'?{voice:1}:kind==='string'?{string:2}:{at:[7,2]})});
                        if(kind==='away-back') SCORE.editor.setSelection(p);
                    }""",change)
                if change == 'external':
                    # Commit digit1 but withhold its response; a separate authoritative edit follows.
                    response = held[0].fetch()
                    first = response.json()
                    result = page.evaluate("""async revision=>{
                        const r=await fetch('/api/score',{method:'POST',headers:{'content-type':'application/json'},
                            body:JSON.stringify({op:'note_set',pattern:'verse',beat:'voice-0',note:{id:'n0',velocity:95},revision})});
                        return r.json();
                    }""",first['revision'])
                    self.assertNotIn('error',result)
                    page.evaluate("revision=>SCORE.editor.update({...SCORE.view,revision})",result['revision'])
                    held[0].fulfill(response=response)
                else:
                    held[0].continue_()
                page.wait_for_function("!EDQ.n && document.querySelector('.vt-tab-status').textContent.includes('queued digits were cancelled')")
                self.assertEqual(len(requests),2 if change=='external' else 1)
                if change == 'failed':
                    self.assertEqual((folder/'song.yaml').read_bytes(),before)
                    self.assertEqual(len(state.history),0)
                else:
                    inserted = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['at']==[9,4])
                    self.assertEqual(inserted['notes'][0]['fret'],1)
                    self.assertEqual(len(state.history),2 if change=='external' else 1)
                    if change == 'external':
                        self.assertEqual(next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id']=='voice-0')['notes'][0]['velocity'],95)
                        page.click('[data-action=undo]')
                        self.settled(page,"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='voice-0').notes[0].velocity===0")
                    page.click('[data-action=undo]')
                    self.settled(page,"SCORE.view.score.patterns.verse.beats.length===3")
                    self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_native_fret_cancel_before_dispatch_and_unchanged_refresh(self):
        source = self.piano_song()
        source['score']['tracks']['guitar']['max_fret']=29
        source['score']['patterns']['verse']['beats'][-1].pop('text')
        with self.muted_page(api.to_yaml(source),compact=True) as (page,state,folder):
            before=(folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-inspector')
            page.locator('.vt-tab-inspector > summary').click()
            page.fill('[data-ui=at]','9/4')
            page.click('[data-action=go]')
            page.select_option('[data-ui=duration]','8')
            requests=[]
            page.on('request',lambda r: requests.append(r.post_data_json)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            for mutation in [
                "SCORE.editor.update({...SCORE.view,revision:'external'})",
                "SCORE.editor.update({...SCORE.view,order:2})",
                "SCORE.editor.setSelection({...p,string:2}); SCORE.editor.setSelection(p)",
            ]:
                page.evaluate("""() => {SCORE.editor.update(SCORE.view);
                    SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[9,4],string:1})}""")
                page.evaluate("""() => {
                    const p={order:0,pattern:'verse',track:'guitar',voice:0,at:[9,4],string:1};
                    document.querySelector('#tab-editor').dispatchEvent(new KeyboardEvent('keydown',{key:'1',bubbles:true}));
                    """+mutation+"}")
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('queued digits were cancelled')")
            self.assertEqual(requests,[])
            self.assertEqual((folder/'song.yaml').read_bytes(),before)
            self.assertEqual(len(state.history),0)
            page.evaluate("""() => {
                SCORE.editor.update(SCORE.view);
                SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[9,4],string:1});
                document.querySelector('#tab-editor').dispatchEvent(new KeyboardEvent('keydown',{key:'1',bubbles:true}));
                SCORE.editor.update({...SCORE.view});
            }""")
            self.settled(page,"SCORE.view.score.patterns.verse.beats.some(b=>b.at[0]===9&&b.at[1]===4&&b.notes[0]?.fret===1)")
            self.assertEqual(len(requests),1)
            page.click('[data-action=undo]')
            self.settled(page,"SCORE.view.score.patterns.verse.beats.length===3")
            self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_piano_exact_entry_toggle_duration_allocation_and_preview(self):
        with self.muted_page(api.to_yaml(self.piano_song()), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-piano')
            self.assertFalse(page.locator('.vt-piano').evaluate('e=>e.open'))
            page.locator('.vt-piano > summary').click()
            # The details toggle event fills the keyboard after the click returns.
            page.wait_for_function("document.querySelectorAll('[data-piano-pitch]').length === 120")
            self.assertEqual(page.locator('[data-piano-pitch]').count(), 120)
            self.assertNotIn('[object Object]', page.locator('.vt-piano').inner_text())
            page.locator('.vt-fretboard > summary').click()
            page.select_option('[data-fb=scale]', '0')
            page.select_option('[data-fb=root]', 'D')
            self.assertEqual(page.locator('[data-piano-pitch="66"]').get_attribute('data-scale'), 'true')
            self.assertEqual(page.locator('[data-piano-pitch="68"]').get_attribute('data-scale'), 'false')
            select = """SCORE.editor.setSelection({order:0,pattern:'verse',occurrence:'pass-1',
                track:'guitar',voice:1,at:[1,1],string:2})"""
            page.evaluate(select)
            key = lambda n: page.locator(f'[data-piano-pitch="{n}"]')
            self.assertEqual(key(66).get_attribute('data-voices'), '0,1')
            key(66).click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===0")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['notes'][0]['id'], 'n1')
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===1")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # Both voices occupy strings 1/2; a new pitch uses string 3 without replacing either.
            page.evaluate(select)
            key(67).focus()
            page.keyboard.press('Enter')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.length===2")
            n = state.song['score']['patterns']['verse']['beats'][1]['notes'][1]
            self.assertEqual((n['pitch'], n['string'], n['fret']), (67,3,10))
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['notes'][0]['velocity'], 0)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.length===1")
            # Shared preview preserves zero velocity and makes no edits; keyboard stays inside piano.
            page.evaluate("window.pianoPreview=[];lvNoteOn=(...args)=>pianoPreview.push(args);lvNoteOff=()=>{}")
            page.select_option('[data-piano=mode]', 'audition')
            key(66).click()
            self.assertEqual(page.evaluate('pianoPreview.at(-1).slice(2)'), [66,0])
            key(66).focus()
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.evaluate('document.activeElement.dataset.pianoPitch'), '67')
            page.keyboard.press('Space')
            self.assertEqual(page.evaluate('pianoPreview.at(-1)[2]'), 67)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.select_option('[data-piano=mode]', 'edit')
            # Gap insertion is exact and uses source string order, not backend minimum-fret allocation.
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:1,at:[1,13],string:1});
                document.querySelector('[data-ui=duration]').value='16';
                document.querySelector('[data-ui=dots]').value='1';
                document.querySelector('[data-ui=tuple-n]').value='3';
                document.querySelector('[data-ui=tuple-d]').value='2';""")
            page.evaluate("SCORE.editor.enterPitch(67,{velocity:0})")
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===4")
            b = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['at'] == [1,13])
            self.assertEqual((b['voice'], b['notes'][0]['string'], b['notes'][0]['fret'], b['notes'][0]['velocity']), (1,1,5,0))
            self.assertEqual(b['written'], dict(value=16,dots=1,tuplet=[3,2]))
            self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat,CUR.score.note]'),
                             [[1,13],b['id'],b['notes'][0]['id']])
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===3")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # Restructuring an annotated rest refuses; unchanged-duration entry still preserves its text/id.
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[2,1],string:1});
                document.querySelector('[data-ui=duration]').value='8';""")
            page.evaluate("SCORE.editor.enterPitch(67)")
            self.assertIn('annotated rest', page.locator('.vt-tab-status').inner_text())
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate("document.querySelector('[data-ui=duration]').value='4'; SCORE.editor.enterPitch(67)")
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===1")
            rest = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'rest')
            self.assertEqual((rest['text'], rest['written']['value']), ('Keep me',4))
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===0")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(errors, [])

    def test_piano_refusals_and_captured_targets(self):
        with self.muted_page(api.to_yaml(self.piano_song()), compact=True) as (page, state, folder):
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-piano')
            before = (folder / 'song.yaml').read_bytes()
            posts = []
            page.on('request', lambda r: posts.append(r.post_data_json) if r.method == 'POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            select_gap = """SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[1,13],string:1});
                document.querySelector('[data-ui=duration]').value='8'"""
            for at, pitch, phrase in [([5,4],67,'inside an authored'), ([5,2],67,'annotated rest'),
                                      ([1,13],73,'first available string'), ([1,13],120,'0–119'),
                                      ([1,13],-1,'0–119'), ([15,4],67,'pattern boundary')]:
                page.evaluate("""x=>SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:x,string:1})""", at)
                page.evaluate('n=>SCORE.editor.enterPitch(n)', pitch)
                self.assertIn(phrase, page.locator('.vt-tab-status').inner_text())
            self.assertEqual(len(posts), 2)  # Backend owns rest/boundary admission.
            self.assertTrue(all(p.get('action') == 'place' for p in posts))
            posts.clear()
            for change in [
                "SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:1,at:[1,13],string:1})",
                "SCORE.editor.update({...SCORE.view,order:2})",
                "SCORE.editor.update({...SCORE.view,order:1,pattern:'bridge'})",
                "SCORE.editor.update({...SCORE.view,song:'another-song'})",
                "SCORE.editor.update({...SCORE.view,revision:'changed'})",
                "SCORE.editor.update({...SCORE.view,editable:false})",
                "LV.playing=true",
            ]:
                page.evaluate("LV.playing=false;SCORE.editor.update(SCORE.view);" + select_gap)
                page.evaluate("() => { void SCORE.editor.enterPitch(67); " + change + "; }")
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('selection changed')")
            page.evaluate("LV.playing=false;SCORE.editor.update(SCORE.view)")
            self.assertEqual(posts, [])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            page.evaluate("SCORE.editor.update({...SCORE.view,editable:false})")
            page.evaluate("SCORE.editor.enterPitch(67)")
            self.assertIn('Enable editing', page.locator('.vt-tab-status').inner_text())
            page.evaluate("SCORE.editor.update(SCORE.view); LV.playing=true")
            page.evaluate("SCORE.editor.enterPitch(67)")
            self.assertIn('Stop playback', page.locator('.vt-tab-status').inner_text())
            page.evaluate("LV.playing=false")
            # Semantically unchanged refresh is allowed and sends the captured full revision.
            page.evaluate(select_gap)
            revision = page.evaluate('SCORE.view.revision')
            page.evaluate("() => { void SCORE.editor.enterPitch(67); SCORE.editor.update({...SCORE.view}); }")
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===4")
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]['revision'], revision)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===3")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_remove_unused_voice_button_removes_rests_in_one_step(self):
        from tests.test_tablature import beat
        source = self.fit_song()
        source['score']['patterns']['verse']['beats'] += [beat(f'v1-{i}', [2*i,1], [], value=2, voice=1) for i in range(2)]
        with self.muted_page(api.to_yaml(source)) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            voice0 = [b for b in json.loads(json.dumps(state.song['score']['patterns']['verse']['beats'])) if b['voice'] == 0]
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="a-note"]')
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            page.click('.vt-tab-grid [data-note="a-note"]')
            page.click('[data-action=remove-unused-voice]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.every(b=>b.voice===0)")
            self.assertEqual([(r['action'], r['beats']) for r in requests], [('remove_unused_voice', ['a'])])
            self.assertEqual(page.inner_text('.vt-tab-status'), 'Removed 2 rests of voice 2.')
            self.assertEqual(state.song['score']['patterns']['verse']['beats'], voice0)
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.voice===1)")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_free_edit_insert_rest_overfills_a_full_bar_and_is_flagged(self):
        from tests.test_tablature_sync import TestMeasureMenuState
        source = TestMeasureMenuState.full_bar_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            page.evaluate('async i=>{setCursor(i,0);await scoreRefresh()}', 2)
            page.wait_for_selector('.vt-tab-grid [data-note="n0"]')
            self.assertFalse(page.is_checked('[data-ui=free-edit]'))   # strict, TuxGuitar's default
            page.wait_for_function("document.querySelector('.vt-tab-meter').textContent.startsWith('2 measure errors')")

            def insert():
                page.click('.vt-tab-grid [data-note="n0"]')
                page.locator('#tab-editor').focus()
                page.keyboard.press('Insert')
            insert()
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.includes('needs room')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.check('[data-ui=free-edit]')
            insert()
            self.settled(page, "SCORE.view.score.measures[2].to.at[0] === 5")
            self.assertEqual(page.inner_text('.vt-tab-status'), 'Rest inserted; the measure is now overfull (free edit).')
            self.assertEqual(state.song['patterns']['c']['rows'], 60)
            page.wait_for_function("document.querySelector('.vt-tab-meter').textContent.startsWith('3 measure errors')")
            self.assertIn('Bar 3, voice 1: is too long (overfull)', page.get_attribute('.vt-tab-meter', 'title'))
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.measures[2].to.at[0] === 4")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_move_beats_buttons_shift_the_track_across_bars_with_exact_undo(self):
        from tests.test_tablature_sync import score_song
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="e"]')
            page.click('.vt-tab-grid [data-note="e"]')   # the chord at 0 in bar 1
            page.click('[data-action=move-beats-right]')
            self.settled(page, "SCORE.view.score.ties[0]?.from.occurrence === 'second'")
            self.assertTrue(page.inner_text('.vt-tab-status').startswith('Moved '))
            tail = next(b for b in state.song['score']['patterns']['b']['beats'] if any(n['id'] == 'tie_a' for n in b['notes']))
            self.assertEqual(tail['at'], [1, 2])   # crossed the bar line by the chord's quarter
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.ties[0]?.from.occurrence === 'first'")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_tied_duration_controls_history_and_voice(self):
        with self.muted_page(api.to_yaml(self.tied_duration_song()), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.tied_duration_edits(page, folder / 'song.yaml')

    def test_native_staff_click_adds_and_removes_the_clicked_pitch(self):
        with self.muted_page(SONG, compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            self.assertEqual(page.input_value('[data-ui=staff-mode]'), 'natural')   # TuxGuitar's default edition mode
            # The treble staff's G4 line (second from the bottom: six steps under the top line F5) at beat-b (D4).
            point = page.evaluate("""() => {
                const beat=tabRendered.tracks[0].staves[0].bars[0].voices[0].beats.find(b=>b.notes.some(n=>n.fret===3));
                const bounds=tabRenderApi.boundsLookup.findBeats(beat)[0];
                const renderer=tabRenderApi.renderer.instance.layout.getRendererForBar('score',beat.voice.bar);
                const top=bounds.barBounds.visualBounds.y+renderer.getLineY(0),spacing=renderer.getLineY(1)-renderer.getLineY(0);
                const surface=document.querySelector('.vt-tab-score .at-surface'),r=surface.getBoundingClientRect(),s=r.width/surface.offsetWidth;
                const marker=document.createElement('div');Object.assign(marker.style,{position:'absolute',left:bounds.onNotesX+'px',
                    top:(top+3*spacing)+'px',width:'1px',height:'1px',pointerEvents:'none'});
                surface.append(marker);marker.scrollIntoView({block:'center'});const m=marker.getBoundingClientRect();marker.remove();
                return {x:m.x,y:m.y};
            }""")
            beat_b = "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-b`)"
            page.mouse.click(point['x'], point['y'])
            self.settled(page, f"{beat_b}.notes.some(n=>n.pitch===67)")
            notes = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'beat-b')['notes']
            self.assertEqual(sorted(n['pitch'] for n in notes), [62, 67])
            page.mouse.click(point['x'], point['y'])   # the same pitch again: TuxGuitar removes it
            self.settled(page, f"!{beat_b}.notes.some(n=>n.pitch===67)")
            self.assertEqual(state.song['score'], api.from_yaml(before.decode('utf-8'))['score'])
            page.select_option('[data-ui=staff-mode]', 'select')
            history = len(state.history)
            page.mouse.click(point['x'], point['y'])
            page.wait_for_timeout(300)
            self.assertEqual(len(state.history), history)

    def test_native_insert_key_inserts_a_rest_and_moves_the_voice(self):
        with self.muted_page(api.to_yaml(self.fit_song(True))) as (page, state, folder):   # a 0, b 1, c 2, rest r 3
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="b-note"]')
            page.click('.vt-tab-grid [data-note="b-note"]')
            page.locator('#tab-editor').focus()
            with page.expect_request('**/api/score_command') as request:
                page.keyboard.press('Insert')
            self.assertEqual(request.value.post_data_json['action'], 'insert_rest')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`b`).at[0]===2")
            at = {b['id']: b['at'] for b in state.song['score']['patterns']['verse']['beats']}
            self.assertEqual((at['a'], at['b'], at['c']), ([0, 1], [2, 1], [3, 1]))
            self.assertNotIn('r', at)
            self.assertEqual(page.inner_text('.vt-tab-status'), 'Rest inserted; 1 trailing rest dropped.')
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`b`).at[0]===1")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_clean_beat_button_rests_both_voices_in_one_step(self):
        from tests.test_tablature import beat, note
        source = self.fit_song()
        beats = source['score']['patterns']['verse']['beats']
        next(b for b in beats if b['id'] == 'a')['text'] = 'clean me'
        beats.append(beat('v1', [0,1], [note('v1-note', 59, 2, 0)], voice=1))
        with self.muted_page(api.to_yaml(source)) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="a-note"]')
            page.click('.vt-tab-grid [data-note="a-note"]')
            with page.expect_response('**/api/score_command') as response:
                page.click('[data-action=clean-beat]')
            self.assertEqual(sorted(response.value.json()['cleaned']), ['a','v1'])
            self.settled(page, "SCORE.view.score.patterns.verse.beats.filter(b=>['a','v1'].includes(b.id)&&!b.notes.length&&!b.text).length===2")
            self.assertEqual(page.inner_text('.vt-tab-status'), 'Cleaned 2 beats.')
            after = {b['id']:b for b in state.song['score']['patterns']['verse']['beats']}
            self.assertEqual([after[i]['notes'] for i in ('a','v1')], [[],[]])
            self.assertEqual(len(after['b']['notes']), 1)
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`a`).notes.length===1")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_duration_keys_apply_to_the_selected_beat_range_in_one_step(self):
        with self.muted_page(api.to_yaml(self.fit_song())) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            original = {b['id']:b for b in json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))}
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="b-note"]')
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            page.click('.vt-tab-grid [data-note="a-note"]')
            page.click('.vt-tab-grid [data-note="b-note"]', modifiers=['Control'])
            page.locator('#tab-editor').focus()
            page.keyboard.press('-')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.filter(b=>['a','b'].includes(b.id)&&b.written.value===8).length===2")
            self.assertEqual([(r['action'], r['beats'], r['written']['value']) for r in requests], [('set_duration', ['a','b'], 8)])
            self.assertNotIn('fit', requests[0])
            self.assertEqual(page.inner_text('.vt-tab-status'), 'Selected rhythm updated; one Undo restores it.')
            after = {b['id']:b for b in state.song['score']['patterns']['verse']['beats']}
            self.assertEqual([after[i]['at'] for i in ('a','b')], [original[i]['at'] for i in ('a','b')])
            self.assertEqual(after['c'], original['c'])
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='a').written.value===4")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            # Strict + keeps blocked a and grows b into the available rest, in one Undo.
            requests.clear()
            page.click('.vt-tab-grid [data-note="a-note"]')
            page.click('.vt-tab-grid [data-note="b-note"]', modifiers=['Control'])
            page.locator('#tab-editor').focus()
            page.keyboard.press('+')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='b').written.value===2")
            self.assertEqual([r['action'] for r in requests], ['set_duration'])
            after = {b['id']:b for b in state.song['score']['patterns']['verse']['beats']}
            self.assertEqual(after['a'], original['a'])
            self.assertEqual(after['c'], original['c'])
            self.assertNotIn('r', after)
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='b').written.value===4")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)

    def test_native_fit_duration_reuses_peer_only_destination(self):
        from tests.test_tablature import TestPlacePeerFitCommand
        source = self.fit_song()
        model, _, length = TestPlacePeerFitCommand().fixture()
        self.assertEqual(length, Fraction(3,2))
        source['score']['patterns']['verse']['beats'] = model['score']['patterns']['A']['beats']
        with self.muted_page(api.to_yaml(source), compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            original = {b['id']:b for b in json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))}
            page.evaluate("tab('tab')")
            page.wait_for_selector('[data-ui=fit]')
            page.locator('.vt-tab-inspector > summary').click()
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[0,1],string:1})")
            page.click('[data-action=go]')
            page.set_checked('[data-ui=fit]',True)
            page.select_option('[data-ui=duration]','4')
            page.select_option('[data-ui=dots]','1')
            with page.expect_response('**/api/score_command') as response:
                page.click('[data-action=duration]')
            result = response.value.json()
            self.settled(page,"!document.querySelector('[data-ui=fit]').disabled")
            self.assertEqual(result['outcomes'],['shifted'],result)
            self.assertEqual(page.inner_text('.vt-tab-status'),'Selected rhythm updated; one Undo restores it. Fit moved or resized following beats.')
            after = {b['id']:b for b in state.song['score']['patterns']['verse']['beats']}
            self.assertEqual(set(after), set(original)-{'r'})
            for identity in ('prefix','peer','suffix'):
                self.assertEqual(after[identity],original[identity])
            self.assertEqual((after['b']['at'],after['c']['at']),([3,2],[5,2]))
            self.assertEqual(len(state.history),1)
            page.click('[data-action=undo]')
            self.settled(page,"SCORE.view.score.patterns.verse.beats.some(b=>b.id==='r')")
            self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_native_fit_insertion_capture_navigation_and_protected_refusal(self):
        from tests.test_tablature import beat, note
        for case in ('shifted','old_duration','partial','protected'):
            source = self.fit_song(case=='old_duration')
            if case=='protected':
                source['score']['patterns']['verse']['beats'].append(
                    beat('peer',[1,1],[note('peer-note',59,2,0)],voice=1))
            with self.subTest(case=case), self.muted_page(api.to_yaml(source),compact=True) as (page,state,folder):
                self.assertFalse(state.error,state.error)
                before = (folder/'song.yaml').read_bytes()
                page.evaluate("tab('tab')")
                page.wait_for_selector('[data-ui=fit]')
                page.locator('.vt-tab-inspector > summary').click()
                page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[0,1],string:1})")
                page.click('[data-action=go]')
                page.check('[data-ui=fit]')
                page.select_option('[data-ui=duration]','1' if case=='old_duration' else '2' if case=='shifted' else '4')
                if case in ('partial','protected'):
                    page.select_option('[data-ui=dots]','1')  # Partial movement involving a peer voice refuses.
                with page.expect_response('**/api/score_command') as response:
                    # Capture before dispatch; even a programmatic later change cannot rebase it.
                    self.assertTrue(page.evaluate("""() => {
                        void SCORE.editor.enterPitch(59);
                        const fit=document.querySelector('[data-ui=fit]'), disabled=fit.disabled;
                        fit.checked=false;return disabled;
                    }"""))
                result = response.value.json()
                self.settled(page,"!document.querySelector('[data-ui=fit]').disabled")
                self.assertEqual(response.value.request.post_data_json['fit'],'tg_insert')
                if case=='protected':
                    self.assertIn('overlapping notes require independent channels',result['error'])
                    self.assertEqual((folder/'song.yaml').read_bytes(),before)
                    self.assertEqual(len(state.history),0)
                    continue
                self.assertEqual(result['fit']['outcome'],'shifted' if case=='partial' else case)
                actual = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id']=='a')
                added = actual['notes'][-1]
                self.assertEqual([n['pitch'] for n in actual['notes']],[64,59])
                self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat,CUR.score.note]'),[[0,1],'a',added['id']])
                self.assertEqual(page.input_value('[data-ui=duration]'),'2' if case=='shifted' else '4')
                self.assertEqual(page.input_value('[data-ui=dots]'),'1' if case=='partial' else '0')
                if case=='partial':
                    from vulturetracker.tablature import duration_quarters
                    following = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id']=='b')
                    self.assertEqual((following['at'],duration_quarters(following['written'])),([3,2],Fraction(3,2)))
                self.assertEqual(page.inner_text('.vt-tab-status'),'Note added at the previous duration.' if case=='old_duration'
                                 else 'Duration applied; following notes moved or resized.')
                self.assertEqual(len(state.history),1)
                page.click('[data-action=undo]')
                self.settled(page,"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='a').notes.length===1")
                self.assertEqual((folder/'song.yaml').read_bytes(),before)
                if case=='shifted':
                    # A submitted fit may finish after the user changes occurrence.
                    def navigate(route):
                        page.evaluate('setCursor(2,0,0,0)')
                        route.continue_()
                    page.route('**/api/score_command',navigate)
                    page.check('[data-ui=fit]')
                    page.select_option('[data-ui=duration]','2')
                    page.evaluate('void SCORE.editor.enterPitch(59)')
                    self.settled(page,"SCORE.view.order===2 && SCORE.view.score.patterns.verse.beats.find(b=>b.id==='a').notes.length===2")
                    self.assertEqual(page.evaluate('[CUR.o,CUR.row]'),[2,0])
                    self.assertEqual(page.input_value('[data-ui=at]'),'0')
                    page.unroute('**/api/score_command')

    def test_piano_cross_voice_onset_and_tie_refusal(self):
        source = self.piano_song()
        beats = source['score']['patterns']['verse']['beats']
        beats[0]['written'] = dict(value=4)  # Voice 0 covers the explicit onset in voice 1.
        beats[1]['at'] = [3,2]
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-piano')
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[3,2],string:1});
                SCORE.editor.enterPitch(66)""")
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.length===0")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['id'], 'n0')
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes.length===1")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
        with self.muted_page(NATIVE_SONG, compact=True) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-piano')
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[48,13],string:1});
                SCORE.editor.enterPitch(64)""")
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('cannot delete a tied')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            page.select_option('[data-ui=duration]','16')
            page.click('[data-action=duration]')
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.includes('not representable on row_step')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)

    def test_piano_percussion_lanes_and_raw_boundary(self):
        source = api.from_yaml(NATIVE_RAW_SONG)
        source['module']['channels'] += [dict(name='Drum 1'), dict(name='Drum 2')]
        source['score']['tracks']['drums'] = dict(tuning=[0,0], channels=[2,3], instrument=1, midi=dict(bank=128,program=0))
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-piano')
            page.locator('.vt-piano > summary').click()
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',row:0,ch:1})")
            page.evaluate("SCORE.editor.enterPitch(64)")
            self.assertIn('Adopt this Pattern note', page.locator('.vt-tab-status').inner_text())
            # Cached playback highlights cannot carry a guitar pitch into the drum panel.
            markers = page.evaluate("""() => {
                LV.playing=true; SCORE.editor.setPlayhead({order:0,o:0,at:[4,13],occurrence:'pass-1'});
                const before=document.querySelector('[data-piano-pitch="64"]').getAttribute('aria-pressed');
                const track=document.querySelector('[data-ui=track]'); track.value='drums'; track.dispatchEvent(new Event('change',{bubbles:true}));
                const after=document.querySelector('[data-piano-pitch="64"]').getAttribute('aria-pressed');
                LV.playing=false; SCORE.editor.setPlayhead(null); return [before,after];
            }""")
            self.assertEqual(markers, ['true','false'])
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'drums',voice:1,at:[0,1],string:1})")
            self.assertEqual(page.locator('[data-piano-pitch]').count(), 100)
            self.assertEqual(page.locator('[data-piano-pitch="1"]').get_attribute('aria-label'), 'Drum key 1')
            for n in [0,101]:
                page.evaluate('n=>SCORE.editor.enterPitch(n)', n)
                self.assertIn('1 to 100', page.locator('.vt-tab-status').inner_text())
            page.locator('[data-piano-pitch="1"]').click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.track==='drums')")
            page.locator('[data-piano-pitch="100"]').click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.track==='drums').notes.length===2")
            b = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['track'] == 'drums')
            self.assertEqual(b['voice'], 1)
            self.assertEqual([(n['pitch'],n['string'],n['fret']) for n in b['notes']], [(1,1,1),(100,2,100)])
            page.evaluate("SCORE.editor.enterPitch(38)")
            self.assertIn('No unused', page.locator('.vt-tab-status').inner_text())
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'drums',voice:0,at:[0,1],string:1})")
            page.locator('[data-piano-pitch="100"]').click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.track==='drums').notes.length===1")
            for condition in ["SCORE.view.score.patterns.verse.beats.find(b=>b.track==='drums').notes.length===2",
                              "SCORE.view.score.patterns.verse.beats.find(b=>b.track==='drums').notes.length===1",
                              "!SCORE.view.score.patterns.verse.beats.some(b=>b.track==='drums')"]:
                page.click('[data-action=undo]')
                self.settled(page, condition)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_fretboard_capo_scales_both_voice_toggle_history_and_guards(self):
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name='High'), dict(name='Reentrant')]
        score = source['score']
        score['tracks']['guitar'].update(tuning=[64,67], channels=[0,1], capo=2, max_fret=29)
        score['ties'] = []
        score['patterns']['verse']['beats'] = [
            dict(id=f'voice-{v}', track='guitar', voice=v, at=[4,13],
                 written=dict(value=8, tuplet=[13,8]),
                 notes=[dict(id=f'n{v}', pitch=66, string=1, fret=0, velocity=0, staccato=True)])
            for v in range(2)]
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            plan = json.loads(json.dumps(state.mod.native_score['plan']))
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-edit-caret:not([hidden])')
            self.assertFalse(page.locator('.vt-fretboard').evaluate('e=>e.open'))
            page.locator('.vt-fretboard > summary').click()
            cell = lambda s, f: page.locator(f'[data-fb-string="{s}"][data-fb-fret="{f}"]')
            page.wait_for_selector('[data-fb-string="1"][data-fb-fret="0"]')
            self.assertEqual(cell(1, 29).get_attribute('data-pitch'), '95')
            self.assertEqual(cell(2, 0).get_attribute('data-pitch'), '69')
            self.assertEqual(page.locator('[data-fb=scale] option').count(), 276)
            self.assertEqual(page.locator('[data-fb=root] option').count(), 17)
            page.select_option('[data-fb=scale]', '0')
            page.select_option('[data-fb=root]', 'D')
            self.assertEqual(cell(1, 0).get_attribute('data-scale'), 'true')  # F# with capo, not unshifted E.
            self.assertEqual(cell(1, 1).get_attribute('data-scale'), 'true')
            self.assertEqual(cell(1, 2).get_attribute('data-scale'), 'false')
            right = cell(1, 0).bounding_box()['x'] < cell(1, 1).bounding_box()['x']
            self.assertTrue(right)
            page.select_option('[data-fb=direction]', 'left')
            self.assertGreater(cell(1, 0).bounding_box()['x'], cell(1, 1).bounding_box()['x'])
            self.assertLess(cell(1, 0).bounding_box()['y'], cell(2, 0).bounding_box()['y'])
            page.locator('.vt-fretboard-settings > summary').click()
            page.check('[data-fb=noteText]')
            page.fill('[data-fb=font]', 'serif')
            page.locator('[data-fb=font]').press('Tab')
            page.fill('[data-fb=size]', '16')
            page.locator('[data-fb=size]').press('Tab')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',occurrence:'pass-1',
                track:'guitar',voice:1,at:[4,13],string:1})""")
            self.assertEqual(cell(1, 0).get_attribute('data-voices'), '0,1')
            # Explicit source-order target wins even when the other voice is active.
            cell(1, 0).click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===0")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['notes'][0]['id'], 'n1')
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===1")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # A different fret replaces the active string note while retaining its identity/techniques.
            cell(1, 1).click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0]?.fret===1")
            note = state.song['score']['patterns']['verse']['beats'][0]['notes'][0]
            self.assertEqual((note['id'], note['pitch'], note['velocity'], note['staccato']), ('n0',67,0,True))
            page.evaluate("window.fbPreview=[];lvNoteOn=(...a)=>fbPreview.push(a);lvNoteOff=()=>{}")
            page.select_option('[data-fb=mode]', 'audition')
            snapshot = (folder / 'song.yaml').read_bytes()
            cell(1, 1).click()
            self.assertEqual(page.evaluate('fbPreview[0].slice(2)'), [67,0])
            self.assertEqual((folder / 'song.yaml').read_bytes(), snapshot)
            # Keyboard hit testing follows left-handed columns and never leaks into TAB fret entry.
            cell(1, 1).focus()
            page.keyboard.press('ArrowLeft')
            self.assertEqual(page.evaluate('document.activeElement.dataset.fbFret'), '2')
            page.keyboard.press('Enter')
            self.assertEqual(page.evaluate('fbPreview.at(-1).slice(2)'), [68,0])
            page.select_option('[data-fb=mode]', 'edit')
            # TAB's editable capability is independent of Pattern's EDIT recording mode.
            page.evaluate("SCORE.editor.update({...SCORE.view,editable:false})")
            self.assertEqual(cell(2, 2).get_attribute('aria-disabled'), 'true')
            cell(2, 2).click(force=True)  # Exercise the handler guard as well as disabled semantics.
            self.assertIn('Enable editing', page.locator('.vt-tab-status').inner_text())
            self.assertEqual((folder / 'song.yaml').read_bytes(), snapshot)
            page.evaluate("SCORE.editor.update(SCORE.view)")
            # Hold the host's playing flag without starting its audio engine.
            page.evaluate("LV.playing=true;SCORE.editor.setPlayhead({order:0,o:0,at:[4,13],occurrence:'pass-1'})")
            cell(2, 2).click(force=True)
            self.assertIn('Stop playback', page.locator('.vt-tab-status').inner_text())
            self.assertEqual((folder / 'song.yaml').read_bytes(), snapshot)
            page.evaluate("LV.playing=false;SCORE.editor.setPlayhead(null)")
            # A queued click cannot mutate the old target after a same-pattern caret move.
            page.evaluate("""() => {
                document.querySelector('[data-fb-string="2"][data-fb-fret="3"]')
                    .dispatchEvent(new MouseEvent('click',{bubbles:true}));
                SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:1,at:[0,1],string:1});
            }""")
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('selection changed')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), snapshot)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0]?.fret===0")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.mod.native_score['plan'], plan)
            # Insert on an empty exact onset in the repeated occurrence.
            page.evaluate("setCursor(2,0,0,0)")
            self.settled(page, "SCORE.view.order===2")
            page.evaluate("""SCORE.editor.setSelection({order:2,pattern:'verse',occurrence:'pass-3',
                track:'guitar',voice:1,at:[8,13],string:2})""")
            cell(2, 29).click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.voice===1&&b.at[0]===8&&b.at[1]===13&&b.notes.some(n=>n.pitch===98))")
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===2")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.reload()
            page.wait_for_function('S && S.song')
            page.evaluate("tab('tab')")
            page.wait_for_selector('[data-fb-string="1"][data-fb-fret="0"]')
            self.assertEqual(page.input_value('[data-fb=root]'), 'D')
            self.assertEqual(page.input_value('[data-fb=direction]'), 'left')
            self.assertEqual(page.input_value('[data-fb=font]'), 'serif')
            self.assertTrue(page.is_checked('[data-fb=noteText]'))
            page.locator('.vt-fretboard-settings > summary').click()
            page.click('[data-fb=reset]')
            self.assertEqual(page.input_value('[data-fb=direction]'), 'right')
            self.assertEqual(page.input_value('[data-fb=root]'), 'D')
            self.assertFalse(page.is_checked('[data-fb=noteText]'))
            self.assertEqual(errors, [])

    def test_fretboard_dense_percussion_and_raw_boundaries(self):
        source = api.from_yaml(NATIVE_RAW_SONG)
        source['module']['channels'] += [dict(name=f'String {i}') for i in range(26)]
        source['score']['tracks']['dense'] = dict(tuning=[119]+[64]*24, channels=list(range(2,27)), instrument=1, max_fret=29)
        source['score']['tracks']['drums'] = dict(tuning=[0], channels=[27], instrument=1, midi=dict(bank=128,program=0))
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-fretboard')
            page.locator('.vt-fretboard > summary').click()
            page.select_option('[data-ui=track]', 'dense')
            self.assertEqual(page.locator('[data-fb-string]').count(), 25*30)
            self.assertFalse(page.locator('.vt-fretboard svg').evaluate("e=>/NaN|undefined/.test(e.outerHTML)"))
            page.set_viewport_size(dict(width=800, height=700))
            page.select_option('[data-fb=direction]', 'left')
            self.assertEqual(page.locator('[data-fb-string="25"][data-fb-fret="29"]').get_attribute('data-pitch'), '93')
            page.select_option('[data-fb=mode]', 'audition')
            page.locator('[data-fb-string="1"][data-fb-fret="1"]').click()
            self.assertIn('preview engine range', page.locator('.vt-tab-status').inner_text())
            page.locator('[data-fb-string="1"][data-fb-fret="9"]').click(force=True)
            self.assertIn('playable range', page.locator('.vt-tab-status').inner_text())
            page.select_option('[data-fb=mode]', 'edit')
            page.select_option('[data-ui=track]', 'drums')
            self.assertEqual(page.locator('[data-fb-string]').count(), 0)
            self.assertTrue(page.locator('[data-fb=scale]').is_disabled())
            page.select_option('[data-ui=track]', 'guitar')
            self.assertFalse(page.locator('[data-fb=scale]').is_disabled())
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',row:0,ch:1})")
            page.locator('[data-fb-string="2"][data-fb-fret="2"]').click(force=True)
            self.assertIn('Adopt this Pattern note', page.locator('.vt-tab-status').inner_text())
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_direct_tab_blank_strings_rests_voices_and_keyboard_history(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name=f'String {i + 1}') for i in range(6)]
        score = source['score']
        score['tracks']['guitar'].update(tuning=[64, 59, 55, 50, 45, 40], channels=list(range(6)))
        score['tracks']['guitar']['lyrics'] = dict(from_measure=1, text='One two three')
        score['ties'] = []
        score['patterns']['verse']['beats'] = [
            beat('head', [0, 1], [note('high', 64, 1, 0)]),
            beat('rest', [1, 1], []),
            beat('tail', [2, 1], [note('low', 40, 6, 0)]),
            # Keep the coincident fret/voice hit target, with independent IT routing.
            dict(beat('second', [0, 1], [note('middle', 55, 3, 0), dict(note('unison', 64, 1, 0), channel=4)]), voice=1),
        ]
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score svg')
            # Coincident source voices require an explicit editing voice.
            page.select_option('[data-ui=voice]', index=0)
            page.wait_for_selector('.vt-tab-edit-caret:not([hidden])')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            self.assertFalse(page.locator('.vt-tab-inspector').evaluate('e=>e.open'))
            self.assertFalse(page.locator('.vt-tab-grid-details').evaluate('e=>e.open'))
            self.assertTrue(page.locator('.vt-tab-grid').is_hidden())
            self.assertTrue(page.locator('[data-ui=beat-text]').is_hidden())
            # Blank string under a chord, on a reused occurrence.
            self.click_tab_lane(page, 2, 0, 6)
            self.settled(page, "CUR.o===2 && CUR.score.string===6 && CUR.score.voice===0")
            self.assertEqual(page.evaluate('[CUR.score.occurrence,CUR.score.at,CUR.score.note]'),
                             ['pass-3', [0, 1], None])
            page.keyboard.press('7')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===6&&n.fret===7)")
            self.assertEqual(page.locator('.vt-tab-edit-caret').get_attribute('data-occurrence'), 'pass-3')
            page.keyboard.press('Delete')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===1")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===2")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length===1")
            # An occupied fret chooses its own voice, even with voice 1 selected.
            self.click_tab_lane(page, 2, 0, 3, voice=1)
            self.settled(page, "CUR.score.voice===1 && CUR.score.note==='middle'")
            self.click_tab_lane(page, 2, 0, 1, voice=1)
            self.settled(page, "CUR.score.voice===1 && CUR.score.note==='unison'")
            page.select_option('[data-ui=voice]', index=0)
            self.click_tab_lane(page, 2, 0, 1)
            self.settled(page, "CUR.score.voice===0 && CUR.score.note==='high'")
            # Explicit rest: any line is an entry target, without opening the grid.
            self.click_tab_lane(page, 1, 1, 2)
            self.settled(page, "CUR.o===1 && CUR.score.beat==='rest' && CUR.score.string===2")
            page.keyboard.press('5')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes[0]?.fret===5")
            page.keyboard.press('-')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').written.value===8")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').written.value===4")
            page.click('[data-action=rest]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===0")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===1")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===0")
            # The final implicit rest is also editable, and uses the same tie path.
            self.click_tab_lane(page, 2, 3, 6)
            self.settled(page, "CUR.o===2 && CUR.score.at[0]===3 && CUR.score.beat===null")
            page.keyboard.press('0')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.at[0]===3&&b.notes[0]?.fret===0)")
            page.keyboard.press('l')
            self.settled(page, "SCORE.view.score.ties.length===1")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.ties.length===0")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===4")
            self.click_tab_lane(page, 0, 0, 3, voice=1)
            page.locator('.vt-tab-inspector > summary').click()
            page.select_option('[data-ui=beat-stem]', 'down')
            held = []
            page.route('**/api/score_command', lambda route: held.append(route))
            page.click('[data-action=beat-stem]')
            page.wait_for_function('EDQ.n===1')
            self.assertEqual(page.evaluate('document.activeElement.id'), 'tab-editor')
            # Undo remains usable while the focused action button is disabled.
            page.keyboard.press('Control+z')
            page.wait_for_function('EDQ.n===2')
            held.pop().continue_()
            page.unroute('**/api/score_command')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[3].stem==null")
            page.keyboard.press('Control+y')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[3].stem==='down'")
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[3].stem==null")
            page.locator('.vt-tab-inspector > summary').click()
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(errors, [])
            self.assertFalse(page.locator('.vt-tab-inspector').evaluate('e=>e.open'))
            self.assertFalse(page.locator('.vt-tab-grid-details').evaluate('e=>e.open'))

    def test_matrix_entry_real_controls(self):
        with self.muted_page(api.to_yaml(self.matrix_entry_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_matrix_entry(page,folder/'song.yaml');self.assertEqual(list(state.history),history)

    def test_matrix_cross_voice_toggle_and_atomic_peer_refusal(self):
        from tests.test_tablature import beat, note
        with self.muted_page(self.track_roll_song(),compact=True) as (page,state,folder):
            original=(folder/'song.yaml').read_bytes();self.open_track_roll(page)
            page.select_option('#roll-entry','matrix')
            # TG searches voice 1 first even when the click hits voice 2's lane.
            page.mouse.click(*self.roll_hit(page,'#roll [data-score-id="a-1/g1"]')[:2])
            self.settled(page,'S.undo===1')
            notes=[n['id'] for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']]
            self.assertNotIn('g0',notes);self.assertIn('g1',notes)
            page.evaluate('patUndo(false)');self.settled(page,'S.undo===0')
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
        source=self.matrix_entry_song()
        source['score']['patterns']['A']['beats'].append(beat('peer',[1,1],[note('p',66,1,2)],voice=1))
        with self.muted_page(api.to_yaml(source),compact=True) as (page,state,folder):
            original=(folder/'song.yaml').read_bytes()
            page.evaluate("tab('pattern');setEdit(true);setCursor(0,0,0,0);showPattern(0)")
            self.settled(page,'PAT.native&&PAT.order===0');page.evaluate('if(!ROLL.on)rollToggle()')
            page.select_option('#roll-scope','track');page.select_option('#roll-entry','matrix')
            page.evaluate("tab('tab')")
            if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
            page.select_option('[data-ui=duration]','4');page.evaluate("tab('pattern')")
            page.mouse.click(*self.roll_point(page,67,14.4))
            page.wait_for_function("document.querySelector('#rollhint').textContent.includes('occupied by the other voice')")
            self.assertEqual((folder/'song.yaml').read_bytes(),original);self.assertFalse(state.history)

    def test_annotated_fit_real_controls(self):
        with self.muted_page(api.to_yaml(self.annotated_fit_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_annotated_fit(page,folder/'song.yaml')

    def test_cohort_annotations_real_controls(self):
        with self.muted_page(api.to_yaml(self.cohort_annotations_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_cohort_annotations(page,folder/'song.yaml')

    def test_cohort_rest_fit_real_controls(self):
        with self.muted_page(api.to_yaml(self.cohort_rest_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_cohort_rest_fit(page,folder/'song.yaml')

    def test_free_cohorts_real_controls(self):
        with self.muted_page(api.to_yaml(self.free_cohort_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_free_cohorts(page,folder/'song.yaml')

    def test_free_duration_repack_real_controls(self):
        with self.muted_page(api.to_yaml(self.free_duration_repack_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_free_duration_repack(page,folder/'song.yaml')

    def test_invalid_bar_automatic_free_and_repair_real_controls(self):
        with self.muted_page(api.to_yaml(self.invalid_bar_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_invalid_bar(page,folder/'song.yaml')

    def test_matrix_free_entry_and_audition_real_controls(self):
        with self.muted_page(api.to_yaml(self.matrix_free_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);self.run_matrix_free(page,folder/'song.yaml')

    def test_stem_group_real_controls(self):
        with self.muted_page(api.to_yaml(self.stem_group_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_stem_groups(page,folder/'song.yaml');self.assertEqual(list(state.history),history)

    def test_duration_plus_minus_clear_dots_keep_tuplet_and_undo(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-note="note-a"]')
            page.select_option('[data-ui=dots]', '1')
            page.click('[data-action=duration]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.dots === 1')
            page.locator('#tab-editor').focus()
            page.keyboard.press('+')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.value === 4')
            self.assertEqual(next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'beat-a')['written'], {'value': 4, 'dots': 0, 'tuplet': [3, 2]})
            page.keyboard.press('-')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.value === 8')
            self.assertEqual(next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'beat-a')['written'], {'value': 8, 'dots': 0, 'tuplet': [3, 2]})
            page.keyboard.press('Control+z')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.value === 4')
            page.keyboard.press('Control+z')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.dots === 1')
            # Out-of-range commands are no-ops and do not clear draft dots.
            before, history = (folder / 'song.yaml').read_bytes(), len(state.history)
            page.select_option('[data-ui=duration]', '1')
            page.click('[data-action=longer]')
            self.assertEqual(page.input_value('[data-ui=dots]'), '1')
            page.select_option('[data-ui=duration]', '64')
            page.click('[data-action=shorter]')
            self.assertEqual(page.input_value('[data-ui=dots]'), '1')
            self.assertEqual(((folder / 'song.yaml').read_bytes(), len(state.history)), (before, history))

    def test_refused_duration_recovers_and_playhead_is_shared(self):
        from tests.test_tablature import beat
        source = api.from_yaml(SONG)
        source['patterns']['verse']['rows'] = 24
        source['score']['patterns']['verse']['beats'].insert(1, beat('gap', [1,3], [], value=4, tuplet=[3,2]))
        source['score']['measures'] = [dict(id='bar', meter=[2,4], **{
            'from': dict(occurrence='occ-verse', at=[0,1]), 'to': dict(occurrence='occ-verse', at=[2,1])})]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-grid [data-note="note-b"]')
            page.wait_for_selector('.vt-tab-score svg')
            before = (folder / 'song.yaml').read_bytes()
            page.click('.vt-tab-grid [data-note="note-b"]')
            page.select_option('[data-ui=duration]', '1')
            page.click('[data-action=duration]')
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.includes('unchanged')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.select_option('[data-ui=duration]', '8')
            page.click('[data-action=duration]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-b`).written.value === 8")
            # The page's 100 ms follow tick would replace this hand-set playhead with the stopped transport's (none).
            page.evaluate('followScorePlayhead=()=>{}')
            page.evaluate("SCORE.editor.setPlayhead({o:0,row:12})")
            self.assertIn('playing', page.get_attribute('.vt-tab-grid [data-note="note-b"]', 'class'))
            page.wait_for_selector('.vt-tab-playhead:not([hidden])')
            self.assertEqual(page.get_attribute('.vt-tab-playhead', 'data-at'), '1/1')
            marker = page.locator('.vt-tab-playhead').bounding_box()
            surface = page.locator('.vt-tab-score .at-surface').bounding_box()
            self.assertGreater(marker['height'], 0)
            self.assertGreater(marker['x'], surface['x'])
            self.assertLess(marker['x'], surface['x'] + surface['width'])
            page.evaluate("SCORE.editor.setPlayhead({o:0,row:0})")
            self.assertEqual(page.get_attribute('.vt-tab-playhead', 'data-at'), '0/1')
            self.assertLess(page.locator('.vt-tab-playhead').bounding_box()['x'], marker['x'])
            # The shared position also marks engraved rests between authored beats.
            page.evaluate("SCORE.editor.setPlayhead({o:0,row:4})")
            self.assertEqual(page.get_attribute('.vt-tab-playhead', 'data-at'), '1/3')
            self.assertEqual(page.locator('.vt-tab-grid .playing[data-note]:not([data-note=""])').count(), 0)
            page.evaluate("SCORE.editor.setPlayhead({o:1,row:0})")
            self.assertTrue(page.is_hidden('.vt-tab-playhead'))
            self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [0, 12, 1])
            page.evaluate('SCORE.editor.setPlayhead(null)')
            self.assertEqual(page.locator('.vt-tab-grid .playing').count(), 0)
            self.assertTrue(page.is_hidden('.vt-tab-playhead'))

    def test_numeric_fret_timeout_maximum_and_string_context(self):
        with self.muted_page(SONG) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-note="note-a"]')
            page.keyboard.type('12')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].fret === 12")
            page.keyboard.type('3')  # A preceding two-digit fret starts a new number.
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].fret === 3")
            page.keyboard.type('0')  # 30 exceeds default maximum 29, so this is open string.
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].fret === 0")
            page.keyboard.type('1')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].fret === 1")
            page.wait_for_timeout(1100)  # Exercise the actual source-defined timeout.
            page.keyboard.type('2')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].fret === 2")
            page.keyboard.press('ArrowDown')
            page.keyboard.type('1')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.some(n=>n.string===2 && n.fret===1)")
            self.assertEqual([n['fret'] for n in state.song['score']['patterns']['verse']['beats'][0]['notes']], [2, 1])

    def test_semitone_and_adjacent_string_preserve_note_identity(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-note="note-a"]')
            page.keyboard.press('Shift+ArrowRight')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].pitch === 65")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['fret'], 1)
            page.keyboard.press('Shift+ArrowDown')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].string === 2")
            note = state.song['score']['patterns']['verse']['beats'][0]['notes'][0]
            self.assertEqual((note['id'], note['pitch'], note['fret']), ('note-a', 65, 6))
            self.assertEqual(page.evaluate('CUR.ch'), 1)
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].string === 1")

    def test_tie_toggle_removes_continuation_attack_and_restores_it(self):
        with self.page(TIE_SONG) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-note="note-b"]')
            page.keyboard.press('l')
            self.settled(page, 'SCORE.view.score.ties.length === 1')
            from vulturetracker.notation import parse_cell
            attack = lambda: parse_cell(state.pattern_rows(0, occurrence='occ-verse')['display_rows'][4][0]).note
            self.assertIsNone(attack())   # the Pattern view's row 4: a tied continuation has no attack
            self.assertEqual(state.song['score']['ties'][0], {
                'from': {'occurrence': 'occ-verse', 'note': 'note-a'},
                'to': {'occurrence': 'occ-verse', 'note': 'note-b'}})
            page.keyboard.press('l')
            self.settled(page, 'SCORE.view.score.ties.length === 0')
            self.assertEqual(attack(), 64)


if __name__ == '__main__':
    unittest.main()
