"""Pattern view, track roll, written overlaps, and staff preview Playwright tests."""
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
class TestTablaturePatternRollPage(TablaturePageBase, unittest.TestCase):
    def test_tracker_import_staff_preview_is_read_only_and_maps_to_pattern(self):
        song = api.from_yaml(RAW_SONG)
        song.pop('score')
        song['module']['speed'] = 8  # Playback tick timing differs from the four-row notation grid.
        song['module']['channels'].append({'name': 'Empty'})
        cells = {0: 'C-5 01 ... A06', 4: '=== .. ... ... | E-5 01 ... ...',
                 6: '... .. ... ... | ^^^ .. ... ...', 8: 'D-5 01 ... ...'}
        song['patterns'] = {
            'verse': {'rows': 16, 'data': '\n'.join(f'{i:02}: {cells.get(i, "... .. ... ...")}' for i in range(16))},
            'next': {'rows': 8, 'data': '00: ... .. ... ...\n01: ... .. ... ...\n02: F-5 01 ... ...\n'},
            'unused': {'rows': 16, 'data': '00: C-8 01 ... ...\n'},
        }
        song['orders'] = ['verse', 'next', 'verse']
        with self.muted_page(api.to_yaml(song), compact=True, score_view=None) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score[data-preview-notes="7"][data-preview-orders="3"][data-bars="3"] svg')
            self.assertEqual(page.input_value('[data-ui=track]'), '-1')
            page.evaluate("""() => {
                const render = alphaTab.AlphaTabApi.prototype.renderScore;
                alphaTab.AlphaTabApi.prototype.renderScore = function(score, ...args) {
                    window.previewApi=this; window.previewScore=score; window.previewRenders=(window.previewRenders||0)+1; return render.call(this,score,...args);
                };
            }""")
            page.select_option('[data-ui=track]', '1')
            page.select_option('[data-ui=track]', '0')
            page.wait_for_selector('.vt-tab-score[data-preview-notes="5"][data-bars] svg')
            self.assertIsNone(state.score_view()['score'])
            self.assertEqual(state.score_view()['rows_per_beat'], 4)
            raw = state.score_view()['raw_positions']
            self.assertEqual([p['boundary_row'] for p in raw[:3]], [4, 6, None])
            self.assertTrue(all(p['at'] is None for p in raw))  # Flow guard still prevents unsafe adoption.
            self.assertIn('read only', page.inner_text('.vt-tab-raw'))
            self.assertNotIn('undefined', page.inner_text('[data-ui=order-context]'))
            pitches = """()=>{const result=[];for(const t of previewScore.tracks)for(const s of t.staves)for(const b of s.bars)
                for(const v of b.voices)for(const beat of v.beats)for(const n of beat.notes)if(!n.isTieDestination)result.push(n.octave*12+n.tone);return result;}"""
            self.assertEqual(page.evaluate(pitches), [72, 74, 77, 72, 74])  # All ordered occurrences, with matching Pattern octave labels.
            page.select_option('[data-ui=track]', '-1')
            page.wait_for_selector('.vt-tab-score[data-preview-notes="7"][data-bars] svg')
            self.assertEqual(sorted(page.evaluate(pitches)), [72, 72, 74, 74, 76, 76, 77])
            self.assertEqual(page.evaluate('previewScore.tracks.length'), 1)  # one sound, interleaved channels
            page.select_option('[data-ui=track]', '-2')
            page.wait_for_selector('.vt-tab-score[data-preview-staves="2"][data-bars] svg')
            attacks = page.evaluate("""()=>previewScore.tracks.flatMap((t,ch)=>{let offset=0;return t.staves[0].bars.flatMap(bar=>{
                const out=bar.voices[0].beats.flatMap(b=>b.notes.filter(n=>!n.isTieDestination).map(n=>
                    [ch,offset+b.displayStart/240,b.displayDuration/240,n.realValue]));
                offset+=bar.voices[0].beats.reduce((s,b)=>s+b.displayDuration/240,0);return out;})})""")
            self.assertEqual(attacks, [[0, 0, 4, 72], [0, 8, 8, 74], [0, 18, 6, 77],
                                      [0, 24, 4, 72], [0, 32, 8, 74], [1, 4, 2, 76], [1, 28, 2, 76]])
            # Shared tracker transport: the marker must move through rests too.
            marker = """row=>{SCORE.editor.setPlayhead({o:0,row});const e=document.querySelector('.vt-tab-playhead');
                return [e.hidden,e.dataset.row,parseFloat(e.style.left),parseFloat(e.style.height)];}"""
            page.evaluate('document.activeElement.blur()')
            first, second = [page.evaluate(marker, row) for row in (6, 7)]
            self.assertEqual(first[:2], [False, '6'])
            self.assertEqual(second[:2], [False, '7'])
            self.assertGreater(second[2], first[2])
            self.assertGreater(first[3], 60)  # spans both displayed channels
            page.evaluate('SCORE.editor.setPlayhead(null)')
            self.assertTrue(page.locator('.vt-tab-playhead').is_hidden())
            page.select_option('[data-ui=track]', '2')
            page.wait_for_selector('.vt-tab-score[data-preview-notes="0"][data-bars] svg')
            self.assertEqual(page.evaluate(pitches), [])
            self.assertEqual(page.evaluate(marker, 12)[:2], [False, '12'])
            page.evaluate('SCORE.editor.setPlayhead(null)')
            page.select_option('[data-ui=track]', '0')
            page.wait_for_selector('.vt-tab-score[data-preview-notes="5"][data-bars] svg')
            renders = page.evaluate('previewRenders')
            # Click the repeated pattern's attack: it must select its third occurrence, not the first.
            point = page.evaluate("""()=>{const beat=previewScore.tracks[0].staves[0].bars.flatMap(b=>b.voices[0].beats).findLast(b=>b.notes.some(n=>n.realValue===74));
                const bounds=previewApi.boundsLookup.findBeat(beat).notes[0].noteHeadBounds;
                const r=document.querySelector('.vt-tab-score .at-surface').getBoundingClientRect();
                return {x:r.x+bounds.x+bounds.w/2,y:r.y+bounds.y+bounds.h/2};}""")
            page.mouse.click(**point)
            page.wait_for_function('CUR.o===2&&CUR.row===8&&CUR.ch===0')
            page.keyboard.press('Delete')
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            page.wait_for_function('SCORE.view.order===2')
            page.evaluate("SCORE.editor.setSelection({order:2,pattern:'verse',row:15,ch:0})")
            self.assertEqual(page.input_value('[data-ui=track]'), '0')  # rests preserve the channel filter
            page.click('[data-action=quick-previous]')
            page.wait_for_function('CUR.o===1')
            self.assertEqual(page.evaluate(pitches), [72, 74, 77, 72, 74])
            self.assertEqual(page.evaluate('CUR.o'), 1)
            # Browsing pauses scrolling, but the full-score marker remains visible at the sounding occurrence.
            self.assertFalse(page.is_checked('[data-ui=follow]'))
            self.assertEqual(page.evaluate(marker, 2)[:2], [False, '2'])
            page.check('[data-ui=follow]')
            last = page.evaluate("""()=>{document.activeElement.blur();SCORE.editor.setPlayhead({o:2,row:15});
                const e=document.querySelector('.vt-tab-playhead');return [e.hidden,e.dataset.order,e.dataset.row,e.dataset.bar];}""")
            self.assertEqual(last, [False, '2', '15', '2'])
            self.assertEqual(page.evaluate('previewRenders'), renders)  # no score replacement at order boundaries
            page.evaluate('SCORE.editor.setPlayhead({o:3,row:0})')
            self.assertTrue(page.locator('.vt-tab-playhead').is_hidden())
            page.evaluate('SCORE.editor.setPlayhead(null)')
            self.assertEqual((folder/'song.yaml').read_bytes(), original)

    def test_tracker_grouped_staves_preserve_chords_voices_and_source_selection(self):
        song = api.from_yaml(RAW_SONG)
        song.pop('score')
        song['module']['channels'] = [{'name': f'Ch {i + 1}'} for i in range(6)]
        blank = '... .. ... ...'
        cells = {0: ['C-5 01 ... ...', 'E-5 01 ... ...', 'C-5 01 ... ...', blank, blank, blank],
                 4: [blank, blank, blank, 'G-5 01 ... ...', blank, blank],
                 6: [blank, blank, blank, blank, 'A-5 01 ... ...', 'C-6 01 ... ...'],
                 8: [blank, blank, blank, '=== .. ... ...', blank, blank],
                 12: [blank, blank, blank, blank, '=== .. ... ...', '=== .. ... ...']}
        song['patterns'] = {'verse': {'rows': 16, 'data': '\n'.join(f'{r:02}: ' + ' | '.join(cells.get(r, [blank]*6)) for r in range(16))}}
        song['orders'] = ['verse', 'verse']
        with self.muted_page(api.to_yaml(song), compact=True, score_view=None) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score[data-preview-notes="12"][data-preview-heads="10"][data-preview-staves="2"][data-bars] svg')
            page.evaluate("""() => {
                const render=alphaTab.AlphaTabApi.prototype.renderScore;
                alphaTab.AlphaTabApi.prototype.renderScore=function(score,...args){window.previewApi=this;window.previewScore=score;return render.call(this,score,...args)};
            }""")
            page.select_option('[data-ui=track]', '-2')
            page.wait_for_selector('.vt-tab-score[data-preview-staves="6"][data-preview-heads="12"][data-bars] svg')
            page.select_option('[data-ui=track]', '-1')
            page.wait_for_selector('.vt-tab-score[data-preview-staves="2"][data-bars] svg')
            attacks = page.evaluate("""()=>previewScore.tracks.flatMap((t,ti)=>t.staves[0].bars.flatMap(bar=>bar.voices.flatMap((v,vi)=>v.beats.flatMap(b=>b.notes.filter(n=>!n.isTieDestination).map(n=>[ti,vi,bar.index*16+b.displayStart/240,b.displayDuration/240,n.realValue])))))""")
            expected = [[0, 0, 0, 16, 72], [0, 0, 0, 16, 76], [0, 1, 4, 4, 79],
                        [1, 0, 6, 6, 81], [1, 0, 6, 6, 84]]
            self.assertEqual(sorted(attacks), sorted(expected + [[t,v,r+16,d,n] for t,v,r,d,n in expected]))
            # A chord's second pitch must select its own channel; shared unisons name all sources.
            page.locator('.vt-tab-score').scroll_into_view_if_needed()
            for pitch, ch in [(76, 1), (72, 0)]:
                point = page.evaluate("""pitch=>{const beat=previewScore.tracks[0].staves[0].bars[0].voices[0].beats.find(b=>b.notes.some(n=>n.realValue===pitch));
                    const n=previewApi.boundsLookup.findBeat(beat).notes.find(n=>n.note.realValue===pitch).noteHeadBounds;
                    const r=document.querySelector('.vt-tab-score .at-surface').getBoundingClientRect();return {x:r.x+n.x+n.w/2,y:r.y+n.y+n.h/2};}""", pitch)
                page.mouse.click(**point)
                page.wait_for_function(f'CUR.o===0&&CUR.row===0&&CUR.ch==={ch}')
            self.assertIn('channels 1, 3', page.inner_text('.vt-tab-status'))
            page.evaluate('SCORE.editor.setPlayhead({o:1,row:14})')
            page.wait_for_selector('.vt-tab-playhead[data-order="1"][data-row="14"]:not([hidden])')
            page.evaluate('SCORE.editor.setPlayhead(null)')
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            self.assertEqual(errors, [])

    def test_pattern_readable_all_channels_and_collapsible_tools(self):
        song = api.from_yaml(RAW_SONG)
        song['module']['channels'].extend({'name': f'Channel {i+1}'} for i in range(2, 35))
        song['orders'] = ['verse'] * 3
        song['score']['order_ids'] = ['first', 'second', 'third']
        with self.muted_page(api.to_yaml(song), compact=True) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('pattern')")
            page.wait_for_function('PAT.rows?.length===25')
            self.assertEqual(page.evaluate('PAT.fo'), list(range(35)))
            self.assertFalse(page.locator('#pat-advanced').evaluate('(e)=>e.open'))
            self.assertFalse(page.is_visible('#au-from'))
            geometry = page.evaluate("""()=>{const r=document.querySelector('#pat .pt'),c=r.querySelector('.pc');
                return [getComputedStyle(r).fontSize,r.offsetHeight,c.offsetWidth,getComputedStyle(c).borderRightWidth]}""")
            self.assertEqual(geometry, ['14px', 22, 132, '1px'])
            # Native details is keyboard accessible; rerendering must not collapse it or lose field values.
            page.focus('#pat-advanced summary')
            page.keyboard.press('Enter')
            self.assertTrue(page.is_visible('#au-from'))
            page.fill('#au-from', '12')
            page.evaluate('renderPat()')
            self.assertEqual(page.input_value('#au-from'), '12')
            page.click('#pat-advanced summary')
            self.assertFalse(page.is_visible('#au-from'))
            page.click('#pat .pt[data-r="0"] .n >> nth=0')
            page.keyboard.press('ArrowDown')
            self.assertEqual(page.evaluate('CUR.row'), 1)
            # Filter is opt-in; selecting an individual channel starts from the visible set.
            page.click("#patctl [onclick=\"setFocus('active')\"]")
            self.assertLess(page.evaluate('PAT.fo.length'), 35)
            page.click("#patctl [onclick=\"setFocus('all')\"]")
            page.evaluate('setFocus(1)')
            self.assertEqual(page.evaluate('PAT.fo.length'), 34)
            self.assertNotIn(1, page.evaluate('PAT.fo'))
            page.evaluate("setFocus('all');setCursor(0,0,33,0)")
            page.keyboard.press('Tab')
            self.assertEqual(page.evaluate('CUR.ch'), 34)
            self.assertTrue(page.evaluate("""()=>{const a=document.querySelector('#pat .cc').getBoundingClientRect(),
                b=$('patscroll').getBoundingClientRect();return a.left>=b.left+38&&a.right<=b.right}"""))
            page.evaluate('setCursor(0,0,0,0)')
            self.assertEqual(page.evaluate("$('patscroll').scrollLeft"), 0)
            # Adjacent patterns share exact column geometry and musical row highlights.
            page.locator('#patscroll').evaluate('(e)=>e.scrollTop=550')
            page.wait_for_selector('.pat-preview[data-order="1"] .pat-preview-row')
            # find and measure in one step: the previews are redrawn on scroll frames and as other orders load, and a
            # replaced node measures 0
            self.assertEqual(page.evaluate("""document.querySelector('.pat-preview[data-order="1"] .pat-preview-cell')
                .offsetWidth"""), 132)
            self.assertTrue(page.locator('.pat-preview[data-order="1"] [data-row="0"]').evaluate('(e)=>e.classList.contains("b16")'))
            self.assertEqual(page.evaluate('PAT_SONG.heights[0]'), 60+25*22)
            self.assertEqual((folder/'song.yaml').read_bytes(), original)

    def test_pattern_order_controls_browse_short_bars_without_editing(self):
        song = api.from_yaml(SONG)
        song['orders'] = ['verse'] * 3
        song['score']['order_ids'] = ['first', 'second', 'third']
        with self.muted_page(api.to_yaml(song), compact=True) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            history = list(state.history)
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.evaluate("tab('pattern')")
            page.wait_for_function('PAT.rows?.length>0')
            page.uncheck('#pat-continuous')  # Retained single-pattern navigation mode.
            count = page.locator('#pat-order option').count()
            self.assertGreater(count, 1)
            page.select_option('#pat-order', '0')
            self.assertTrue(page.locator('#pat-prev').is_disabled())
            page.click('#pat-next')
            page.wait_for_function('PAT.order===1 && PAT.rows?.length>0')
            self.assertFalse(page.is_checked('#pat-follow'))
            # A short bar has nothing inside it to scroll; wheel crosses into the next order.
            page.locator('#patscroll').hover()
            page.mouse.wheel(0, -500)
            page.wait_for_function('PAT.order===0 && PAT.rows?.length>0')
            page.mouse.wheel(0, -500)
            self.assertEqual(page.evaluate('PAT.order'), 0)
            page.select_option('#pat-order', str(count-1))
            page.wait_for_function(f'PAT.order==={count-1} && PAT.rows?.length>0')
            self.assertTrue(page.locator('#pat-next').is_disabled())
            page.mouse.wheel(0, 500)
            self.assertEqual(page.evaluate('PAT.order'), count-1)
            self.assertEqual(page.evaluate('viewOrder()'), count-1)
            page.check('#pat-follow')
            self.assertTrue(page.is_checked('#pat-follow'))
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            self.assertEqual(list(state.history), history)
            self.assertEqual(errors, [])

    def test_continuous_pattern_scroll_select_edit_and_follow(self):
        song = api.from_yaml(RAW_SONG)
        song['patterns']['verse']['rows'] = 8
        song['orders'] = ['verse'] * 40
        song['score']['order_ids'] = [f'occ-{i}' for i in range(40)]
        with self.muted_page(api.to_yaml(song), compact=True, width=1920, height=1040) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.evaluate("tab('pattern')")
            page.wait_for_selector('.pat-preview[data-order="1"] .pat-preview-row')
            self.assertTrue(page.is_checked('#pat-continuous'))
            visible = """()=>{const r=$('patscroll').getBoundingClientRect();return [...document.querySelectorAll('.pat-song-title')].filter(e=>{const b=e.getBoundingClientRect();return b.top>=r.top&&b.bottom<=r.bottom}).length}"""
            self.assertGreaterEqual(page.evaluate(visible), 3)
            page.locator('#patscroll').hover()
            page.mouse.wheel(0, 650)
            page.wait_for_function("$('patscroll').scrollTop>500")
            self.assertFalse(page.is_checked('#pat-follow'))
            # Scrollbar reaches the last occurrence without changing the document.
            page.locator('#patscroll').evaluate('(e)=>e.scrollTop=e.scrollHeight')
            page.wait_for_selector('.pat-preview[data-order="39"] .pat-preview-row')
            page.click('.pat-preview[data-order="39"] .pat-preview-row[data-row="0"] [data-ch="0"]')
            page.wait_for_function("PAT.order===39&&PAT.rows?.length===8&&CUR.o===39")
            self.assertEqual(page.evaluate('PAT.occurrence'), 'occ-39')
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            page.evaluate('setEdit(true)')
            page.click('#pat .pt[data-r="0"] .n')
            page.keyboard.press('Delete')
            self.settled(page, "PAT.rows?.[0]?.[0].startsWith('...')")
            edited = (folder/'song.yaml').read_bytes()
            self.assertNotEqual(edited, original)
            page.click('#lv-undo')
            self.settled(page, "PAT.rows?.[0]?.[0].startsWith('E-5')")
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            page.click('#lv-redo')
            self.settled(page, "PAT.rows?.[0]?.[0].startsWith('...')")
            self.assertEqual((folder/'song.yaml').read_bytes(), edited)
            # A repeated pattern's preview must refresh after edit/Undo/Redo.
            page.locator('#patscroll').evaluate('(e)=>e.scrollTop=0')
            page.wait_for_function("document.querySelector('.pat-preview[data-order=\"0\"] [data-ch=\"0\"]')?.textContent.startsWith('...')")
            page.evaluate('setEdit(false)')
            page.check('#pat-follow')
            page.click('#livebar [onclick="lvPlay(0,0,true)"]')
            page.wait_for_function('LV.playing&&PAT.order<3&&PAT.rows?.length>0')
            page.wait_for_function("PAT.order>=1&&!!document.querySelector('#pat .pt.now')", timeout=20000)
            self.assertTrue(page.is_checked('#pat-follow'))
            self.assertLess(page.evaluate("$('patscroll').scrollTop"), 2000)
            page.evaluate('lvStop()')
            self.assertEqual(errors, [])

    def test_continuous_native_occurrence_columns_keyboard_and_undo(self):
        song = api.from_yaml(SONG)
        song['orders'] = ['verse'] * 8
        song['score']['order_ids'] = [f'occ-{i}' for i in range(8)]
        with self.muted_page(api.to_yaml(song), compact=True, width=1920, height=1040) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('pattern')")
            page.wait_for_selector('.pat-preview[data-order="1"] .pat-preview-row')
            page.click('.pat-preview[data-order="1"] .pat-preview-row[data-row="0"] [data-ch="0"] [data-col="2"]')
            page.wait_for_function('PAT.order===1&&PAT.rows?.length>0&&CUR.col===2')
            self.assertEqual(page.evaluate('PAT.occurrence'), 'occ-1')
            self.assertTrue(page.evaluate("PAT.score_positions.every(p=>p.occurrence==='occ-1')"))
            page.click('#lv-edit')
            page.click('#pat .pt[data-r="0"] .n >> nth=0')
            page.keyboard.press('Delete')
            self.settled(page, 'S.undo===1')
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'], [])
            edited = (folder/'song.yaml').read_bytes()
            page.click('#lv-undo'); self.settled(page, 'S.undo===0')
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            page.click('#lv-redo'); self.settled(page, 'S.undo===1')
            self.assertEqual((folder/'song.yaml').read_bytes(), edited)
            page.click('#pat .pt[data-r="0"] .n >> nth=0')
            page.keyboard.press('ArrowUp')
            page.wait_for_function('PAT.order===0&&CUR.o===0&&CUR.row===24&&PAT.rows?.length===25')
            page.keyboard.press('ArrowDown')
            page.wait_for_function('PAT.order===1&&CUR.o===1&&CUR.row===0&&PAT.rows?.length===25')
            self.assertEqual((folder/'song.yaml').read_bytes(), edited)

    def test_roll_drag_cancels_stale_pattern_occurrence_and_revision(self):
        for change in ('occurrence','pattern','revision'):
            for resize in (False,True):
                with self.subTest(change=change,resize=resize), self.muted_page(self.roll_gesture_song(),compact=True) as (page,state,folder):
                    self.assertFalse(state.error,state.error)
                    self.begin_roll_drag(page,resize=resize)
                    if change == 'revision':
                        page.evaluate("""async()=>{await scoreCommit({op:'note_set',pattern:0,beat:'a-beat',
                            note:{id:'a-note',velocity:94}},PAT.revision)}""")
                        page.wait_for_function("!EDQ.n && PAT.revision?.startsWith(S.version.hash) && PAT.score_positions?.some(p=>p.note==='a-note')")
                    else:
                        order = 2 if change == 'occurrence' else 1
                        page.evaluate(f"setCursor({order},0,0,0);showPattern({order})")
                        page.wait_for_function(f"PAT.order==={order} && PAT.rows && PAT.revision && PAT.score_positions?.length")
                    before = (folder/'song.yaml').read_bytes(),len(state.history),json.loads(json.dumps(state.mod.native_score['plan']))
                    posts = []
                    page.on('request',lambda r: posts.append(r.url) if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/edit') else None)
                    page.mouse.up()
                    page.wait_for_function("!EDQ.n && !SCORE.fetching")
                    self.assertEqual(posts,[],'stale gesture must not submit even a backend-rejected request')
                    self.assertEqual(((folder/'song.yaml').read_bytes(),len(state.history),state.mod.native_score['plan']),before)
                    self.assertIn('cancel',page.inner_text('#rollhint').lower())

    def test_roll_drag_guard_preserves_exact_edits_and_raw_behavior(self):
        from vulturetracker.model import NOTE_OFF, NOTE_CUT
        with self.muted_page(self.roll_gesture_song(),compact=True) as (page,state,folder):
            before = (folder/'song.yaml').read_bytes()
            original_plan = json.loads(json.dumps(state.mod.native_score['plan']))
            for raw in (False,True):
                for resize in (False,True):
                    with self.subTest(raw=raw,resize=resize):
                        self.begin_roll_drag(page,resize=resize,raw=raw)
                        if not raw and not resize:
                            page.evaluate("async()=>{await refresh()}")  # Ordinary polling must not invalidate a valid gesture.
                        page.mouse.up()
                        page.wait_for_function("!EDQ.n && !SCORE.fetching && S.undo===1")
                        beat = state.song['score']['patterns']['a']['beats'][0]
                        self.assertEqual(beat['notes'][0]['id'],'a-note')
                        self.assertTrue(beat['notes'][0]['staccato'])
                        self.assertIn('X80',state.song['patterns']['a']['data'])
                        if not raw:
                            self.assertEqual(beat['at'],[1,13] if resize else [14,13])
                            self.assertEqual(beat['written']['value'],2 if resize else 4)
                        else:
                            self.assertEqual(beat['at'],[1,13])
                            self.assertEqual(state.mod.patterns[0].rows[24 if resize else 30][1].note,60)
                            # Existing sample-only resize uses CUT; a move retains the source OFF.
                            self.assertEqual(state.mod.patterns[0].rows[42][1].note,NOTE_CUT if resize else NOTE_OFF)
                        page.evaluate("patUndo(false)")
                        page.wait_for_function("!EDQ.n && !SCORE.fetching && S.undo===0")
                        self.assertEqual((folder/'song.yaml').read_bytes(),before)
                        self.assertEqual(state.mod.native_score['plan'],original_plan)
            for change in ('channel','edit','approved'):
                with self.subTest(change=change):
                    self.begin_roll_drag(page,raw=True)
                    if change == 'channel':
                        page.evaluate("setCursor(0,24,0,0)")
                    elif change == 'edit':
                        page.evaluate("setEdit(false)")
                    else:
                        page.evaluate("S.marks.patterns.a={approved:true}")
                    posts = []
                    page.on('request',lambda r: posts.append(r.url) if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/edit') else None)
                    page.mouse.up()
                    page.wait_for_function("!EDQ.n")
                    self.assertEqual(posts,[])
                    self.assertEqual((folder/'song.yaml').read_bytes(),before)
                    self.assertEqual(len(state.history),0)
                    self.assertRegex(page.inner_text('#rollhint').lower(),'cancel|approved')
                    page.evaluate("S.marks.patterns.a={};setEdit(true)")

    def test_native_track_roll_overlapping_voices_target_their_own_source(self):
        with self.muted_page(self.track_roll_song(), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            before = (folder/'song.yaml').read_bytes()
            plan = json.loads(json.dumps(state.mod.native_score['plan']))
            self.open_track_roll(page)
            self.assertEqual(page.evaluate("[...$('roll-track').options].map(o=>o.value)"), ['guitar','bass'])
            geometry = {}
            for nid in ('g0','g1'):
                for host in ('roll','rollvel'):
                    x, y, hit = self.roll_hit(page, f'#{host} [data-score-id="a-1/{nid}"]')
                    self.assertTrue(hit, f'{host} {nid} must be hittable')
                    # Content coordinates distinguish lanes even when scrolling
                    # different notes to the edge gives them the same viewport y.
                    geometry[host, nid] = page.locator(f'#{host} [data-score-id="a-1/{nid}"]').evaluate(
                        'e=>[e.offsetLeft,e.offsetTop]')
            self.assertNotEqual(geometry['roll','g0'][1], geometry['roll','g1'][1], 'same-pitch voices need separate lanes')
            self.assertNotEqual(geometry['rollvel','g0'][0], geometry['rollvel','g1'][0])
            ghosts = page.evaluate("""[...document.querySelectorAll('#roll [data-roll-ghost]')].map(e=>
                [e.dataset.rollGhost,!!e.dataset.scoreId,getComputedStyle(e).pointerEvents])""")
            self.assertEqual(sorted(ghosts), [['raw',False,'none'],['track',False,'none']])
            for nid in ('g0','g1'):
                x, y, hit = self.roll_hit(page, f'#roll [data-score-id="a-1/{nid}"]')
                self.assertTrue(hit)
                page.mouse.click(x, y)
                self.assertEqual(page.evaluate('[CUR.score.id,CUR.score.voice,CUR.ch]'),
                                 [f'a-1/{nid}', int(nid[1]), int(nid[1])])
            self.assertEqual((folder/'song.yaml').read_bytes(), before, 'a plain click selects; it does not edit')

            def notes():
                return {n['id']: (b['id'], b['at'], b['written']['value'], n.get('volume'))
                        for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']}
            original = notes()
            posts = []
            page.on('request', lambda r: posts.append(r.post_data_json)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/edit') else None)
            for action, nid in (('volume','g1'),('move','g1'),('resize','g0')):
                with self.subTest(action=action, nid=nid):
                    posts.clear()
                    host = 'rollvel' if action == 'volume' else 'roll'
                    x, y, hit = self.roll_hit(page, f'#{host} [data-score-id="a-1/{nid}"]', resize=action=='resize')
                    self.assertTrue(hit)
                    if action == 'volume':
                        page.mouse.click(x, y)
                    else:
                        page.mouse.move(x, y)
                        page.mouse.down()
                        page.mouse.move(x + 12*page.evaluate('ROLL.RW*zf()'), y)
                        page.mouse.up()
                    self.settled(page, 'S.undo===1')
                    self.assertEqual([p['op'] for p in posts],
                                     [{'volume':'note_set','move':'note_move','resize':'beat_resize'}[action]])
                    # The edit's pattern reload must not drop the roll back to Channel scope.
                    self.assertEqual(page.evaluate("[$('roll-scope').value,rollTrack()]"), ['track','guitar'])
                    after, other = notes(), 'g0' if nid == 'g1' else 'g1'
                    self.assertEqual(after[other], original[other])
                    self.assertEqual(after['b0'], original['b0'])
                    expected = list(original[nid])
                    if action == 'volume':
                        self.assertNotEqual(after[nid][3], original[nid][3])
                        expected[3] = after[nid][3]
                    elif action == 'move':
                        expected[1] = [1,1]
                    else:
                        expected[2] = 2
                    self.assertEqual(list(after[nid]), expected)
                    page.evaluate("patUndo(false)")
                    self.settled(page, 'S.undo===0')
                    self.assertEqual((folder/'song.yaml').read_bytes(), before)
                    self.assertEqual(state.mod.native_score['plan'], plan)
                    page.wait_for_function("""['a-1/g0','a-1/g1'].every(id=>document.querySelector(`#roll [data-score-id="${id}"]`))""")
            page.select_option('#roll-track', 'bass')
            page.wait_for_function("""document.querySelector('#roll [data-score-id="a-1/b0"]') &&
                !document.querySelector('#roll [data-score-id="a-1/g0"]')""")
            self.assertEqual(page.locator('#roll [data-roll-ghost=track]').count(), 2)
            self.assertEqual(errors, [])

    def test_native_track_roll_ghosts_and_blank_clicks_do_not_edit(self):
        with self.muted_page(self.track_roll_song(), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            self.open_track_roll(page)
            page.select_option('#roll-from', 'next')
            page.wait_for_function("ROLL.from?.positions?.some(p=>p.occurrence==='a-2') && document.querySelectorAll('#roll .rnote.from').length")
            self.assertEqual(page.evaluate("[...document.querySelectorAll('#roll .rnote.from')].filter(e=>e.dataset.scoreId).length"), 0)
            posts = []
            page.on('request', lambda r: posts.append(r.url)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/edit','/api/score_command') else None)
            # Ghosts sit after the guitar notes (bass at row 24, raw and its foreign copy at row 36).
            foreign_index = page.evaluate("""()=>{const e=[...document.querySelectorAll('#roll .rnote.from')]
                .sort((a,b)=>parseFloat(b.style.left)-parseFloat(a.style.left))[0];
                return [...e.parentElement.children].indexOf(e)+1}""")
            for name, selector in [('foreign', f'#roll > :nth-child({foreign_index})'),
                                   ('track', '#roll [data-roll-ghost=track]'),
                                   ('raw', '#roll [data-roll-ghost=raw]'),
                                   ('blank', '#roll [data-score-id="a-1/g0"]')]:
                for button in ('left','right'):
                    with self.subTest(target=name, button=button):
                        box = roll_scroll(page, selector)
                        x = box['x'] + (box['width'] + 30*page.evaluate('zf()') if name == 'blank' else box['width']/2)
                        y = box['y'] + box['height']/2
                        # Ghosts let the pointer through to the roll's background, never to a note.
                        self.assertTrue(page.evaluate("""([x,y])=>{const e=document.elementFromPoint(x,y);
                            return $('roll').contains(e)&&!e.closest('.rnote')}""", [x, y]))
                        # A left click on blank space enters a note (its own test); here EDIT is off for it.
                        page.evaluate(f"setEdit({'false' if button == 'left' else 'true'});$('rollhint').textContent=''")
                        page.mouse.click(x, y, button=button)
                        page.wait_for_function('!EDQ.n')
                        self.assertEqual(posts, [])
                        self.assertIn('turn EDIT on' if button == 'left' else 'Native track scope', page.inner_text('#rollhint'))
            self.assertEqual(page.evaluate('S.undo'), 0)
            self.assertEqual(len(state.history), 0)
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_track_roll_grid_follows_meter_and_persists_outside_the_song(self):
        source = api.from_yaml(self.track_roll_song())
        source['score']['measures'] = [dict(id='m68', meter=[6,8],
            **{'from': dict(occurrence='a-1', at=[0,1])}, to=dict(occurrence='a-1', at=[3,1]))]
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            self.open_track_roll(page)
            guides = lambda: page.evaluate("""[...document.querySelectorAll('#roll [data-grid-row]')]
                .map(e=>[+e.dataset.gridRow,+e.dataset.gridKind])""")
            # 6/8 beats are eighths: division 2 is 1/4 quarter (3 rows); the 4/4 display group after it is 1/2 quarter.
            self.assertEqual(page.input_value('#roll-grid'), '2')
            self.assertEqual(guides(), [[r, 2 if r == 0 else 1 if r % 6 == 0 else 0] for r in range(0, 36, 3)] + [[36,2],[42,0]])
            page.select_option('#roll-grid', '3')
            self.assertEqual([r for r,_ in guides()], list(range(0, 36, 2)) + [36,40,44])
            self.assertEqual(page.locator('#roll [data-score-id]').count(), 2)
            self.assertEqual((folder/'song.yaml').read_bytes(), before, 'the grid is display only')
            self.assertEqual(len(state.history), 0)
            for saved, shown in (('3','3'), ('5','2')):  # An invalid saved division falls back to 2, as TuxGuitar.
                page.evaluate(f"localStorage.rollgrid='{saved}'")
                page.reload()
                page.wait_for_function("typeof S!=='undefined'&&S?.song?.facts")
                self.open_track_roll(page)
                self.assertEqual(page.input_value('#roll-grid'), shown)
            page.select_option('#roll-scope', 'channel')
            self.assertTrue(page.is_hidden('#roll-grid-label'))
            self.assertEqual(page.locator('#roll [data-grid-row]').count(), 0)

    def test_native_track_roll_percussion_rows_are_named(self):
        source = api.from_yaml(self.track_roll_song())
        score = source['score']
        score['tracks']['bass'].update(name='Kit', tuning=[0], midi=dict(bank=128, program=0))
        score['patterns']['a']['beats'][2:] = [
            dict(id=f'k{key}', track='bass', voice=0, at=[i,1], written=dict(value=4),
                 notes=[dict(id=f'key{key}', pitch=key, string=1, fret=key)])
            for i, key in enumerate((27, 42, 87, 100))]
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.open_track_roll(page, notes=6)
            self.assertEqual(page.locator('#roll .rdrum').count(), 0, 'a pitched track keeps note names')
            page.select_option('#roll-track', 'bass')
            page.wait_for_function("""document.querySelector('#roll [data-score-id="a-1/key42"]')""")
            names = page.evaluate("""Object.fromEntries([...document.querySelectorAll('#roll [data-roll-pitch]')]
                .map(e=>[e.dataset.rollPitch,e.querySelector('.rdrum')?.textContent]))""")
            self.assertEqual({k: names[k] for k in ('26','27','42','87','88','100')},
                             {'26':'Drum key 26','27':'High Q','42':'Closed Hi-Hat','87':'Open Surdo','88':'Drum key 88','100':'Drum key 100'})
            note = page.locator('#roll [data-score-id="a-1/key42"]')
            self.assertEqual(note.inner_text(), '42')
            self.assertIn('Closed Hi-Hat', note.get_attribute('title'))
            self.assertIn('42', page.evaluate("[...document.querySelectorAll('#roll .rlab')].map(e=>e.textContent)"))

    def test_native_track_roll_blank_click_enters_a_note_on_the_grid(self):
        source = api.from_yaml(self.track_roll_song())
        source['score']['patterns']['a']['beats'][1]['written']['value'] = 8  # g1 shorter: lane 2 is blank after it
        with self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            before = (folder/'song.yaml').read_bytes()
            original = json.loads(json.dumps(state.song['score']['patterns']['a']['beats']))
            self.open_track_roll(page)
            posts = []
            page.on('request', lambda r: posts.append(r.post_data_json)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/edit','/api/score_command') else None)
            for grid, row, at in (('2', 14.5, [1,1]), ('4', 16.2, [5,4])):
                with self.subTest(grid=grid):
                    posts.clear()
                    page.select_option('#roll-grid', grid)
                    x, y = self.roll_point(page, 67, row)
                    self.assertTrue(page.evaluate("([x,y])=>!document.elementFromPoint(x,y).closest('.rnote')", [x, y]))
                    page.mouse.click(x, y)
                    self.settled(page, 'S.undo===1')
                    self.assertEqual([p.get('action') for p in posts], ['place'])
                    beats = state.song['score']['patterns']['a']['beats']
                    added = [b for b in beats if b['id'] not in {o['id'] for o in original}]
                    self.assertEqual(len(added), 1)
                    self.assertEqual((added[0]['track'], added[0]['voice'], added[0]['at'], added[0]['written']['value']),
                                     ('guitar', 0, at, 4))
                    self.assertEqual([(n['pitch'], n['string'], n['fret']) for n in added[0]['notes']], [(67, 1, 3)])
                    self.assertEqual([b for b in beats if b['id'] in {o['id'] for o in original}], original)
                    self.assertEqual([page.evaluate("$('roll-scope').value"), len(state.history)], ['track', 1])
                    page.evaluate("patUndo(false)")
                    self.settled(page, 'S.undo===0')
                    self.assertEqual((folder/'song.yaml').read_bytes(), before)
                    page.wait_for_function("""document.querySelector('#roll [data-score-id="a-1/g0"]')""")
            # Grid 1 floors a click in g1's empty second lane back to onset 0, where pitch 64 already sounds:
            # piano entry would toggle (delete) it, so the roll refuses instead.
            posts.clear()
            page.select_option('#roll-grid', '1')
            x, y = self.roll_point(page, 64, 8, lane=1)
            self.assertTrue(page.evaluate("([x,y])=>!document.elementFromPoint(x,y).closest('.rnote')", [x, y]))
            page.mouse.click(x, y)
            page.wait_for_function('!EDQ.n')
            self.assertEqual(posts, [])
            page.wait_for_function("$('rollhint').textContent.includes('already has that pitch')")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            self.assertEqual(errors, [])

    def test_native_track_roll_blank_click_voice_2_and_percussion_key(self):
        for case in ('voice2', 'drums'):
            source = api.from_yaml(self.track_roll_song())
            if case == 'drums':
                score = source['score']
                score['tracks']['bass'].update(name='Kit', tuning=[0], midi=dict(bank=128, program=0))
                score['patterns']['a']['beats'][2] = dict(id='k42', track='bass', voice=0, at=[0,1], written=dict(value=4),
                                                          notes=[dict(id='key42', pitch=42, string=1, fret=42)])
            with self.subTest(case=case), self.muted_page(api.to_yaml(source), compact=True) as (page, state, folder):
                self.assertFalse(state.error, state.error)
                before = (folder/'song.yaml').read_bytes()
                original = {b['id'] for b in state.song['score']['patterns']['a']['beats']}
                self.open_track_roll(page)
                if case == 'voice2':
                    page.mouse.click(*self.roll_hit(page, '#roll [data-score-id="a-1/g1"]')[:2])  # select a voice-2 note
                    self.assertEqual(page.evaluate('CUR.score.voice'), 1)
                    pitch, expected = 67, ('guitar', 1, 67, 1, 3)
                else:
                    page.select_option('#roll-track', 'bass')
                    page.wait_for_function("""document.querySelector('#roll [data-score-id="a-1/key42"]')""")
                    pitch, expected = 38, ('bass', 0, 38, 1, 38)
                x, y = self.roll_point(page, pitch, 14.5)
                self.assertTrue(page.evaluate("([x,y])=>!document.elementFromPoint(x,y).closest('.rnote')", [x, y]))
                page.mouse.click(x, y)
                self.settled(page, 'S.undo===1')
                added = [b for b in state.song['score']['patterns']['a']['beats'] if b['id'] not in original]
                self.assertEqual(len(added), 1)
                n = added[0]['notes'][0]
                self.assertEqual((added[0]['track'], added[0]['voice'], n['pitch'], n['string'], n['fret']), expected)
                self.assertEqual(added[0]['at'], [1,1])
                page.evaluate("patUndo(false)")
                self.settled(page, 'S.undo===0')
                self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_track_roll_non_native_reload_resets_scope_and_hint(self):
        with self.muted_page(self.track_roll_song(), compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.open_track_roll(page)
            self.assertTrue(page.inner_text('#rollhint').startswith('Native track'))
            # The state a reload leaves when the song no longer has a score.
            version = page.evaluate("PAT.native=false;const v=ROLL.scopeVersion;renderRoll();ROLL.scopeVersion-v")
            self.assertEqual(version, 1, 'a forced scope change cancels any held drag')
            self.assertEqual(page.evaluate("[$('roll-scope').value,$('roll-scope').querySelector('[value=track]').disabled]"),
                             ['channel', True])
            self.assertTrue(page.inner_text('#rollhint').startswith('Channel / raw'))

    def test_native_track_roll_drag_cancels_on_scope_track_and_revision_change(self):
        for change in ('scope','track','revision'):
            with self.subTest(change=change), self.muted_page(self.track_roll_song(), compact=True) as (page, state, folder):
                self.assertFalse(state.error, state.error)
                self.open_track_roll(page)
                x, y, hit = self.roll_hit(page, '#roll [data-score-id="a-1/g0"]')
                self.assertTrue(hit)
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + 12*page.evaluate('ROLL.RW*zf()'), y)
                if change == 'scope':
                    page.select_option('#roll-scope', 'channel')
                elif change == 'track':
                    page.select_option('#roll-track', 'bass')
                else:
                    revision = page.evaluate('PAT.revision')
                    page.evaluate("""async()=>{await scoreCommit({op:'note_set',pattern:0,beat:'g-v1',
                        note:{id:'g1',velocity:94}},PAT.revision)}""")
                    page.wait_for_function(f"!EDQ.n && PAT.revision && PAT.revision!=={json.dumps(revision)}")
                before = (folder/'song.yaml').read_bytes(), len(state.history), json.loads(json.dumps(state.mod.native_score['plan']))
                posts = []
                page.on('request', lambda r: posts.append(r.url)
                        if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/edit') else None)
                page.mouse.up()
                page.wait_for_function("!EDQ.n && !SCORE.fetching")
                self.assertEqual(posts, [])
                self.assertEqual(((folder/'song.yaml').read_bytes(), len(state.history), state.mod.native_score['plan']), before)
                self.assertIn('cancel', page.inner_text('#rollhint').lower())

    def test_written_overlap_roll_identical_heads_have_distinct_note_and_velocity_hits(self):
        from tests.test_tablature_sync import written_voice_song
        source = written_voice_song()
        source['samples'][1]['file'] = 'a.wav'
        for b in source['score']['patterns']['a']['beats']:
            b['written']['value'] = 4
            b['notes'][0].update(pitch=65, fret=1, velocity=95, volume=32)
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('pattern');setEdit(true);setFocus('all');setCursor(0,0,0,0)")
            page.wait_for_function('PAT.collisions?.length && PAT.score_positions?.length')
            self.assertEqual(page.locator('#pat [data-role=release]').count(), 2)
            page.evaluate('rollToggle()')
            for identity in ('long', 'short'):
                for host in ('roll', 'rollvel'):
                    roll_scroll(page, f'#{host} [data-score-id="first/{identity}"]')
                    target = page.locator(f'#{host} [data-score-id="first/{identity}"]')
                    self.assertTrue(target.evaluate("""e=>{const r=e.getBoundingClientRect();
                        return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===e}"""))
                page.locator(f'#roll [data-score-id="first/{identity}"]').click()
                self.assertEqual(page.evaluate('CUR.score.note'), identity)
            for action in ('rollLength(0,6)', 'rollMove(0,4,66)'):
                page.evaluate('EDQ.err=null;' + action)
                self.assertIn('Choose a source note', page.evaluate('EDQ.err'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            for identity in ('long', 'short'):
                target = page.locator(f'#roll [data-score-id="first/{identity}"]')
                page.evaluate('EDQ.err=null')
                target.click(button='right')
                page.wait_for_function("!EDQ.n && (EDQ.err||PAT.score_positions?.filter(p=>p.kind==='note').length===1)")
                self.assertIsNone(page.evaluate('EDQ.err'))
                self.assertEqual([n['id'] for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']],
                                 ['short' if identity == 'long' else 'long'])
                page.click('#lv-undo')
                page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.kind==='note').length===2")
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.locator('#rollvel [data-score-id="first/short"]').click()
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.volume!==32)")
            notes = {n['id']: n for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']}
            self.assertEqual(notes['long']['volume'], 32)
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.every(p=>p.kind!=='note'||p.volume===32)")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_written_overlap_release_can_navigate_to_a_head_in_another_order(self):
        from tests.test_tablature_sync import written_voice_song
        from tests.test_tablature import beat, note
        source = written_voice_song()
        source['samples'][1]['file'] = 'a.wav'
        source['score']['patterns']['a']['beats'][0]['written']['value'] = 1
        source['score']['patterns']['b']['beats'] = [
            beat('tail', [0, 1], [note('tail', 65, 1, 1)]),
            beat('other', [0, 1], [note('other', 65, 1, 1)], value=2, voice=1)]
        source['score']['ties'] = [dict(
            **{'from': dict(occurrence='first', note='long')},
            to=dict(occurrence='second', note='tail'))]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('pattern');setEdit(true);setCursor(1,12,0,0);showPattern(1)")
            page.wait_for_function("PAT.occurrence==='second' && PAT.bindings?.some(b=>b.note==='long'&&b.sounding_overlap)")
            chip = page.locator('#pat [data-role=release][data-score-id="first/long"]')
            self.assertEqual(chip.count(), 1)
            chip.click()
            page.wait_for_function("PAT.occurrence==='first' && CUR.score?.id==='first/long'")
            self.assertEqual(page.evaluate('[CUR.o,CUR.score.readonly]'), [0, True])
            page.keyboard.press('Delete')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_chord_note_replace_preview_ties_pattern_sync_history_stale_and_reopen(self):
        from tests.test_tablature_sync import score_song
        from tests.test_tablature import beat, note
        from vulturetracker import server
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['instruments'] = {1: dict(sample=1), 2: dict(sample=1)}
        source['patterns']['a']['data'] = ''
        source['orders'] = ['a', 'b', 'a']
        source['score']['order_ids'] = ['first', 'middle', 'again']
        source['score']['tracks']['guitar']['capo'] = 2
        source['score']['patterns']['b']['beats'] = []
        source['score']['patterns']['a']['beats'] = [
            dict(beat('target', [0, 1], [dict(note('old', 61, 2, 0), fade_in=True, velocity=31, instrument=2)]), text='Keep cue'),
            beat('other', [0, 1], [note('replace-other', 66, 1, 0), note('keep-other', 57, 3, 0)], voice=1),
            beat('tail', [1, 1], [dict(note('tail', 61, 2, 0), velocity=31, instrument=2)]),
            beat('other-tail', [1, 1], [note('other-tail', 66, 1, 0)], voice=1)]
        source['score']['ties'] = [
            {'from': dict(occurrence=o, note=a), 'to': dict(occurrence=o, note=b)}
            for o in ('first', 'again') for a, b in [('old', 'tail'), ('replace-other', 'other-tail')]]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            initial_history = len(state.history)
            page.evaluate("tab('tab');setEdit(true)")
            # The controls mount before the initial score request restores the
            # tracker caret (voice 2 here). Choose voice 1 after that restore.
            page.wait_for_function('SCORE.view && !SCORE.fetching')
            page.select_option('[data-ui=voice]', index=0)
            page.click('.vt-tab-grid [data-note=old]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-velocity]'), '95')
            page.fill('[data-ui=chord-name]', 'Authored voicing')
            for i, fret in enumerate([1, -1, -1, 2, -1, -1], 1):
                page.fill(f'[data-chord-string="{i}"]', 'X' if fret < 0 else str(fret))
            preview = page.inner_text('[data-ui=chord-notes-preview]')
            for expected in ('voice 1', 'preserve duration 1/4', 'track instrument 1',
                             '2 affected occurrence(s)', 'voice 2 string 1 (replace-other)', 'notes and their effects'):
                self.assertIn(expected, preview)
            self.assertNotIn('string 3 (keep-other)', preview)
            self.assertIn('4 affected tie(s)', page.inner_text('[data-ui=chord-ties-preview]'))
            page.fill('[data-ui=chord-velocity]', '128')
            page.click('[data-action=chord-notes]')
            self.assertIn('integer from 0 to 127', page.inner_text('[data-ui=chord-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.fill('[data-ui=chord-velocity]', '79')
            page.click('[data-action=chord-notes]')
            page.wait_for_function("document.querySelector('[data-ui=chord-status]').textContent.includes('remove_ties')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), initial_history)
            page.check('[data-ui=chord-remove-ties]')
            page.click('[data-action=chord-notes]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].notes.length===2")
            beats = state.song['score']['patterns']['a']['beats']
            new_notes = beats[0]['notes']
            self.assertEqual([(n['string'], n['fret'], n['pitch'], n['velocity']) for n in new_notes],
                             [(1, 1, 67, 79), (4, 2, 54, 79)])
            self.assertTrue(all(set(n) == {'id', 'string', 'fret', 'pitch', 'velocity'} for n in new_notes))
            self.assertFalse({'old', 'replace-other'} & {n['id'] for n in new_notes})
            self.assertEqual(beats[0]['written'], source['score']['patterns']['a']['beats'][0]['written'])
            self.assertEqual(beats[0]['text'], 'Keep cue')
            self.assertEqual([n['id'] for n in beats[1]['notes']], ['keep-other'])
            self.assertEqual(state.song['score']['ties'], [])
            self.assertEqual(len(state.history), initial_history + 1)
            attacks = [e for e in state.mod.native_score['plan']['events'] if e['type'] == 'note_on'
                       and e['note'] in {n['id'] for n in new_notes}]
            self.assertEqual(sorted(e['pitch'] for e in attacks), [54, 54, 67, 67])
            saved = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('pattern');setCursor(0,0,0,0)")
            page.wait_for_function("PAT.score_positions?.some(p=>p.kind==='note'&&p.pitch===67)")
            self.assertEqual(page.evaluate('PAT.rows[0][0].slice(0,3)'), 'G-5')
            self.assertEqual(page.evaluate('PAT.rows[0][3].slice(0,3)'), 'F#4')
            self.assertEqual(page.evaluate('PAT.rows[0][2].slice(0,3)'), 'A-4')
            page.evaluate("tab('tab')")
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].notes[0].id==='old'")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=redo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].notes.length===2")
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.click('.vt-tab-grid [data-beat=target][data-string="1"]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-velocity]'), '79')
            self.assertFalse(page.is_checked('[data-ui=chord-remove-ties]'))
            page.fill('[data-ui=beat-text]', 'Changed while open')
            page.click('[data-action=beat-text]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].text==='Changed while open'")
            changed = (folder / 'song.yaml').read_bytes()
            page.click('[data-action=chord-notes]')
            self.assertIn('song changed', page.inner_text('[data-ui=chord-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), changed)
            page.click('[data-action=close-chord-diagram]')
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].text==='Keep cue'")
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-beat=target]')
            page.click('.vt-tab-grid [data-beat=target][data-string="1"]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Authored voicing')
            self.assertEqual([n['pitch'] for n in state.song['score']['patterns']['a']['beats'][0]['notes']], [67, 54])
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_native_tempo_measure_set_update_clear_pattern_sync_undo_and_reopen(self):
        from tests.test_tablature_sync import score_song
        from vulturetracker import server
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['a'], ['first'], []
        source['patterns'].pop('b')
        source['score']['patterns'].pop('b')
        source['score']['measures'] = [dict(id='middle', meter=[1, 4], **{
            'from': dict(occurrence='first', at=[1, 1]), 'to': dict(occurrence='first', at=[2, 1])})]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e]')
            self.capture_engraving(page)
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'middle')
            self.assertIn('Saved measure start', page.inner_text('[data-ui=tempo-target]'))
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 120 BPM')
            self.assertEqual(page.input_value('[data-ui=tempo-bpm]'), '')
            self.assertTrue(page.locator('[data-action=tempo-clear]').is_disabled())
            # Explicit no-op commands must remain distinguishable from inheritance.
            page.fill('[data-ui=tempo-bpm]', '120')
            page.click('[data-action=tempo-set]')
            self.settled(page, "SCORE.view.tempo_commands?.some(c=>c.pattern==='a'&&c.row===12&&c.bpm===120)")
            self.assertEqual(page.input_value('[data-ui=tempo-bpm]'), '120')
            self.assertFalse(page.locator('[data-action=tempo-clear]').is_disabled())
            self.assertEqual(len(state.history), 1)
            page.fill('[data-ui=tempo-bpm]', '180')
            page.click('[data-action=tempo-set]')
            self.settled(page, "SCORE.view.tempo_commands?.some(c=>c.row===12&&c.bpm===180)")
            self.assertEqual(len(state.history), 2)
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 180 BPM')
            self.assertEqual([(c.effect, c.param) for c in state.mod.patterns[0].rows[12] if c.effect], [(20, 180)])
            self.assertEqual(page.evaluate("""tabRendered.masterBars.flatMap(bar =>
                bar.tempoAutomations.map(tempo => tempo.value))"""), [120, 180])
            page.click('[data-t=pattern]')
            page.wait_for_function("PAT.rows?.[12]?.some(cell=>cell.includes('TB4'))")
            page.click('[data-t=tab]')
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'middle')
            # Endpoint edits affect the measure, never relocate the Pattern T.
            page.fill('[data-ui=measure-from]', '2')
            page.fill('[data-ui=measure-to]', '3')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "SCORE.view.score.measures[0].from.at[0]===2")
            self.assertEqual(state.mod.patterns[0].rows[12][0].param, 180)
            self.assertEqual(page.input_value('[data-ui=tempo-bpm]'), '')
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 180 BPM')
            revision = page.evaluate('SCORE.view.revision')
            page.click('[data-action=undo]')
            self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            page.select_option('[data-ui=measure]', 'middle')
            page.fill('[data-ui=tempo-bpm]', '150')
            page.click('[data-action=tempo-set]')
            self.settled(page, "SCORE.view.tempo_commands?.some(c=>c.row===12&&c.bpm===150)")
            self.assertEqual(len(state.history), 3)
            saved = (folder / 'song.yaml').read_bytes()
            for invalid in ('31', '256', '32.5', ''):
                page.fill('[data-ui=tempo-bpm]', invalid)
                page.click('[data-action=tempo-set]')
                self.assertIn('integer from 32 to 255', page.inner_text('.vt-tab-status'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
                self.assertEqual(len(state.history), 3)
            page.click('[data-action=tempo-clear]')
            self.settled(page, "!SCORE.view.tempo_commands?.some(c=>c.pattern==='a'&&c.row===12)")
            self.assertEqual(len(state.history), 4)
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 120 BPM')
            self.assertEqual(page.input_value('[data-ui=tempo-bpm]'), '')
            self.assertEqual(state.song['score'], source['score'])
            revision = page.evaluate('SCORE.view.revision')
            page.click('[data-action=undo]')
            self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual(page.input_value('[data-ui=tempo-bpm]'), '150')
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e]')
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'middle')
            self.assertEqual(page.input_value('[data-ui=tempo-bpm]'), '150')
            self.assertEqual(page.inner_text('[data-ui=tempo-effective]'), 'Effective: 150 BPM')
            for remaining in (2, 1, 0):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertFalse(page.evaluate('LV.playing'))

    def test_native_tempo_steps_share_tab_pattern_seek_and_speed_clock(self):
        from vulturetracker.tablature import TempoClock
        source = api.from_yaml(SONG)
        source['module']['tempo'] = 137
        source['patterns']['verse']['data'] = ''.join(
            f"{row:02d}: ... .. ... { {12: 'T53', 18: 'TFB'}.get(row, '...')} | ... .. ... ...\n"
            for row in range(25))
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['score']['patterns']['verse']['beats'][1]['notes'][0].update(
            velocity=95, harmonic={'type': 'semi', 'data': 0})
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-b]')
            plan = state.mod.native_score['plan']
            clock = TempoClock(plan['tempo'], plan['tempos'])
            self.assertEqual(page.evaluate('SCORE.view.tempos'), plan['tempos'])
            for row in (0, 12, 13, 18, 24):
                self.assertAlmostEqual(page.evaluate('r=>timeAt(0,r)', row), float(clock.seconds_at(Fraction(row, 12))))
                self.assertEqual(page.evaluate('r=>posAt(timeAt(0,r)).row', row), row)
            page.evaluate('async()=>{await lvPlay(0,12)}')
            page.wait_for_function('LV.playing && LV.pos?.row>=12 && !LV.loading')
            page.evaluate('setSpeed(1.3)')
            q = round(65536 / 1.3)
            page.wait_for_function(f'LV.playing && LV.pos?.factorQ==={q} && !LV.loading')
            self.assertIsNone(page.evaluate('LV.err'))
            sample = page.evaluate("""()=>{const p=playPos();SCORE.editor.setPlayhead(p);
                return {p,notes:[...document.querySelectorAll('.vt-tab-grid .playing')].map(e=>e.dataset.note).filter(Boolean)}}""")
            p = sample['p']
            rate = p['sampleRate']
            def frame(at):
                exact = clock.seconds_at(at) * rate * q / 65536
                return (2 * exact.numerator + exact.denominator) // (2 * exact.denominator)
            expected = [b['notes'][0]['id'] for b in source['score']['patterns']['verse']['beats']
                        if frame(Fraction(*b['at'])) <= p['scoreFrame'] < frame(Fraction(*b['at']) +
                            (Fraction(1, 3) if b['id'] == 'beat-a' else 1))]
            self.assertEqual(sample['notes'], expected)
            boundary_frame = frame(Fraction(1))
            at = clock.quarters_at(Fraction(boundary_frame * 65536, rate * q))
            boundary = dict(o=0, occurrence='occ-verse', scoreFrame=boundary_frame, sampleRate=rate,
                            factorQ=q, at=[at.numerator, at.denominator])
            page.evaluate("""p=>{lvStop();window.tempoPosition=p;playPos=()=>window.tempoPosition;SCORE.editor.setPlayhead(p)}""", boundary)
            page.wait_for_selector('.vt-tab-grid [data-note=note-b].playing')
            boundary['scoreFrame'] -= 1
            page.evaluate('p=>{window.tempoPosition=p;SCORE.editor.setPlayhead(p)}', boundary)
            self.assertFalse(page.locator('.vt-tab-grid [data-note=note-b].playing').count())
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_pattern_cursor_transpose_amplify_and_undo(self):
        with self.page(NATIVE_TRANSFORM_SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            raw = state.pattern_rows(0, occurrence='pass-3')['rows']
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/transform' else None)
            page.evaluate("tab('pattern');setCursor(2,0,0,0);showPattern(2)")
            page.wait_for_function("PAT.native && PAT.occurrence==='pass-3' && PAT.score_positions?.length")
            page.click('#pat [data-score-id="pass-3/note-1"]')
            revision = state.text_sha()
            page.click('[onclick="selTranspose(1)"]')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='note-1' && p.pitch===65)")
            self.assertIsNone(page.evaluate('EDQ.err'))
            note = state.song['score']['patterns']['verse']['beats'][1]['notes'][0]
            self.assertEqual((note['pitch'], note['fret']), (65, 1))
            self.assertEqual(state.pattern_rows(0, occurrence='pass-3')['rows'], raw)
            self.assertEqual(requests[0]['revision'], revision)
            self.assertEqual(requests[0]['selections'][0]['notes'], ['note-1'])
            self.assertEqual(requests[0]['selections'][0]['occurrence'], 'pass-3')
            page.fill('#sel-amp', '50')
            page.click('[onclick="selAmplify()"]')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='note-1' && p.volume===32)")
            self.assertEqual(state.pattern_rows(0, occurrence='pass-3')['rows'], raw)
            self.assertEqual(requests[1]['selections'][0]['notes'], ['note-1'])
            page.evaluate("tab('tab')")
            self.settled(page, "SCORE.view.order===2 && SCORE.view.score.patterns.verse.beats[1].notes[0].volume===32")
            self.assertEqual(page.input_value('[data-ui=at]'), '4/13')
            self.assertEqual(page.input_value('[data-ui=fret]'), '1')
            page.evaluate("tab('pattern')")
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='note-1' && p.volume==null)")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['notes'][0]['pitch'], 65)
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='note-1' && p.pitch===64)")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_roll_ghost_occurrences_fractional_geometry_and_read_only_source(self):
        text = NATIVE_SONG.replace(
            "  verse: {rows: 48, data: ''}", "  verse: {rows: 48, data: ''}\n  blank: {rows: 48, data: ''}"
        ).replace('orders: [verse, verse, verse]', 'orders: [verse, blank, verse, verse]'
        ).replace('order_ids: [pass-1, pass-2, pass-3]', 'order_ids: [pass-1, gap, pass-2, pass-3]'
        ).replace('occurrence: pass-1, note: note-12', 'occurrence: pass-2, note: note-12'
        ).replace('occurrence: pass-2, note: note-0', 'occurrence: pass-3, note: note-0')
        with self.page(text) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            source = json.loads(json.dumps(state.song['score']['patterns']['verse']))
            page.evaluate("tab('pattern');setCursor(1,0,0,0);showPattern(1)")
            page.wait_for_function("PAT.order===1 && PAT.rows")
            page.evaluate('rollToggle()')
            page.select_option('#roll-from', 'prev')
            page.wait_for_function("ROLL.from?.positions?.some(p=>p.occurrence==='pass-1') && document.querySelectorAll('#roll .rnote.from').length===13")
            self.assertEqual(page.evaluate("[...new Set(ROLL.from.positions.map(p=>p.occurrence))]"), ['pass-1'])
            geometry = page.evaluate("""() => {
                const el=document.querySelectorAll('#roll .rnote.from')[1];
                return {left:parseFloat(el.style.left),width:parseFloat(el.style.width),rw:ROLL.RW,
                    pointer:getComputedStyle(el).pointerEvents,row:el.dataset.row,id:el.dataset.scoreId};
            }""")
            self.assertAlmostEqual(geometry['left'], 41 + 48/13*geometry['rw'], places=3)
            self.assertAlmostEqual(geometry['width'], 48/13*geometry['rw']-2, places=3)
            self.assertEqual(geometry['pointer'], 'none')
            self.assertIsNone(geometry['row'])
            self.assertIsNone(geometry['id'])
            page.select_option('#roll-from', 'next')
            page.wait_for_function("ROLL.from?.positions?.some(p=>p.occurrence==='pass-2')")
            self.assertEqual(page.evaluate("[...new Set(ROLL.from.positions.map(p=>p.occurrence))]"), ['pass-2'])
            self.assertEqual(page.locator('#roll .rnote.from').count(), 13)
            # A click through the ghost edits the blank destination, never the source.
            page.evaluate("setEdit(true);$('rollscroll').scrollTop=(ROLL.hi-64)*ROLL.PH-30")
            page.evaluate('() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
            point = page.evaluate("""() => {
                const el=document.querySelectorAll('#roll .rnote.from')[1],r=el.getBoundingClientRect();
                const x=r.x+r.width/2,y=r.y+r.height/2,target=document.elementFromPoint(x,y);
                return {x,y,ghost:target?.classList.contains('from'),inside:document.getElementById('roll').contains(target)};
            }""")
            self.assertFalse(point['ghost'])
            self.assertTrue(point['inside'])
            page.mouse.click(point['x'], point['y'])
            self.settled(page, "PAT.raw_rows?.some(r=>!r[0].startsWith('...'))")
            self.assertEqual(state.song['score']['patterns']['verse'], source)
            page.evaluate("setCursor(2,0,0,0);showPattern(2)")
            page.wait_for_function("PAT.order===2 && ROLL.from?.positions?.some(p=>p.occurrence==='pass-3')")
            self.assertEqual(page.evaluate("[...new Set(ROLL.from.positions.map(p=>p.occurrence))]"), ['pass-3'])
            self.assertTrue(page.evaluate("ROLL.from.positions.find(p=>p.note==='note-0').tied_in"))
            self.assertEqual(page.locator('#roll .rnote.from').count(), 13)

    def test_roll_selection_refreshes_stale_tab_occurrence(self):
        self.roll_selection_refreshes_stale_tab_occurrence(False)

    def test_roll_selection_after_playback_refreshes_stale_tab_occurrence(self):
        self.roll_selection_refreshes_stale_tab_occurrence(True)

    def test_narrow_roll_selection_after_playback_refreshes_stale_tab_occurrence(self):
        self.roll_selection_refreshes_stale_tab_occurrence(True, width=432, height=540)

    def test_fret_chord_duration_pattern_history_and_reload(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            self.assertEqual(page.input_value('[data-ui=tuple-n]'), '3')
            page.click('.vt-tab-grid [data-string="1"][data-at="0/1"]')
            page.keyboard.type('12')
            # Digits commit immediately and combine even while the first save is pending.
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes[0].fret === 12")
            self.assertEqual(next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'beat-a')['notes'][0]['pitch'], 76)
            page.click('.vt-tab-grid [data-string="2"][data-at="0/1"]')
            page.keyboard.type('1')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes.length === 2")
            self.assertEqual(len(next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'beat-a')['notes']), 2)
            page.click('[data-action=chord]')
            page.select_option('[data-ui=duration]', '8')
            page.fill('[data-ui=tuple-n]', '1')
            page.fill('[data-ui=tuple-d]', '1')
            page.click('[data-action=duration]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.tuplet[0] === 1")
            self.assertIn('D07', (folder / 'song.yaml').read_text(encoding='utf-8'))
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.tuplet[0] === 3")
            page.keyboard.press('Control+y')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).written.tuplet[0] === 1")
            # Change the same source event through Pattern; TAB must follow its pitch/fingering.
            page.evaluate("tab('pattern');setEdit(true);showPattern(0)")
            page.wait_for_function('PAT.rows && PAT.order === 0')
            page.evaluate("const c=cellOf(PAT.rows[0][1]);c.n='D-5';patEdit([{row:0,ch:1,cell:cellText(c)}])")
            page.wait_for_function("!EDQ.n && PAT.rows[0][1].startsWith('D-5')")
            page.evaluate("tab('tab')")
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes.some(n=>n.pitch===62)")
            page.reload()
            page.wait_for_function('S && S.song && S.song.facts')
            self.open_tab(page)
            self.assertIn('D07', (folder / 'song.yaml').read_text(encoding='utf-8'))
            # After reload the optional grid is collapsed again (hidden text reads ''); check its content.
            self.assertEqual(page.text_content('.vt-tab-grid [data-string="2"][data-at="0/1"]'), '3')

    def test_first_track_setup_preserves_existing_pattern_cells(self):
        with self.page(SONG.split('score:\n')[0]) as (page, state, folder):
            page.evaluate("tab('tab')")
            page.wait_for_function('SCORE.editor && SCORE.view')
            self.open_setup(page)
            page.fill('[data-ui=tuning]', '64,59')
            page.uncheck('[data-ui=auto-channels]')
            page.fill('[data-ui=channels]', '1,2')
            page.click('.vt-tab-setup button[type=submit]')
            self.settled(page, "SCORE.view.score?.tracks?.guitar")
            self.assertEqual(state.song['score']['tracks']['guitar']['channels'], [0, 1])
            self.assertIn('D07', (folder / 'song.yaml').read_text(encoding='utf-8'))

    def test_roll_length_resizes_whole_score_chord(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-string="2"][data-at="0/1"]')
            page.keyboard.type('1')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length === 2")
            original_ids = [n['id'] for n in state.song['score']['patterns']['verse']['beats'][0]['notes']]
            page.evaluate("tab('pattern');setEdit(true);showPattern(0)")
            page.wait_for_function("PAT.rows && PAT.score_positions?.filter(p=>p.kind==='note' && p.beat==='beat-a').length === 2 && PAT.revision")
            # Exercise the actual roll resize entry point, not a direct score API call.
            page.evaluate("setCursor(0,0,0,0);if(!ROLL.on)rollToggle();rollLength(0,6)")
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.kind==='note' && p.beat==='beat-a' && scoreRowNumber(p.end_row)===6).length === 2")
            beat = state.song['score']['patterns']['verse']['beats'][0]
            self.assertEqual([n['id'] for n in beat['notes']], original_ids)
            self.assertEqual(beat['written'], {'value': 8, 'dots': 0, 'tuplet': [1, 1]})
            self.assertIn('D07', (folder / 'song.yaml').read_text(encoding='utf-8'))
            page.evaluate("tab('tab')")
            self.settled(page, "SCORE.view.positions.filter(p=>p.kind==='note' && p.beat==='beat-a' && scoreRowNumber(p.end_row)===6).length === 2")
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.positions.filter(p=>p.kind==='note' && p.beat==='beat-a' && scoreRowNumber(p.end_row)===4).length === 2")
            self.assertEqual(len(state.song['score']['patterns']['verse']['beats'][0]['notes']), 2)

    def test_actual_roll_move_preserves_note_id_and_undo(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            page.evaluate("tab('pattern');setEdit(true);showPattern(0)")
            page.wait_for_function("PAT.rows && PAT.score_positions?.some(p=>p.note==='note-a') && PAT.revision")
            page.evaluate("setCursor(0,0,0,0);if(!ROLL.on)rollToggle();rollMove(0,6,65)")
            page.wait_for_function("!EDQ.n && PAT.rows[0][0].startsWith('...') && PAT.rows[6][0].startsWith('F-5')")
            # Native notes play from the score plan, not module cells: check the displayed rows.
            self.assertEqual([state.pattern_rows(0, occurrence='occ-verse')['display_rows'][r][0][:3] for r in (0, 6)], ['...', 'F-5'])
            notes = [(b, n) for b in state.song['score']['patterns']['verse']['beats'] for n in b['notes'] if n['id'] == 'note-a']
            self.assertEqual(len(notes), 1)
            self.assertEqual((notes[0][0]['at'], notes[0][1]['pitch']), ([1, 2], 65))
            self.assertIn('D07', (folder / 'song.yaml').read_text(encoding='utf-8'))
            page.evaluate("tab('tab')")
            self.settled(page, "SCORE.view.positions.some(p=>p.note==='note-a' && scoreRowNumber(p.row)===6)")
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.positions.some(p=>p.note==='note-a' && scoreRowNumber(p.row)===0)")
            self.assertEqual([state.pattern_rows(0, occurrence='occ-verse')['display_rows'][r][0][:3] for r in (0, 6)], ['E-5', '...'])

    def test_actual_horizontal_roll_move_preserves_whole_chord(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-string="2"][data-at="0/1"]')
            page.keyboard.type('1')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length === 2")
            original = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats'][0]))
            page.evaluate("tab('pattern');setEdit(true);showPattern(0)")
            page.wait_for_function("PAT.rows && PAT.score_positions?.filter(p=>p.kind==='note' && p.beat==='beat-a').length === 2 && PAT.revision")
            page.evaluate("setCursor(0,0,0,0);if(!ROLL.on)rollToggle();rollMove(0,6,64)")
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.kind==='note' && p.beat==='beat-a' && scoreRowNumber(p.row)===6).length === 2")
            moved = state.song['score']['patterns']['verse']['beats'][0]
            self.assertEqual(moved, dict(original, at=[1, 2]))
            self.assertEqual([state.pattern_rows(0, occurrence='occ-verse')['display_rows'][0][ch][:3] for ch in (0, 1)], ['...', '...'])
            self.assertEqual([state.pattern_rows(0, occurrence='occ-verse')['display_rows'][6][ch][:3] for ch in (0, 1)], ['E-5', 'C-5'])
            self.assertIn('D07', state.pattern_rows(0, occurrence='occ-verse')['display_rows'][0][0])
            page.evaluate("tab('tab')")
            self.settled(page, "SCORE.view.positions.filter(p=>p.kind==='note' && p.beat==='beat-a' && scoreRowNumber(p.row)===6).length === 2")
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.positions.filter(p=>p.kind==='note' && p.beat==='beat-a' && scoreRowNumber(p.row)===0).length === 2")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0], original)
            self.assertEqual([state.pattern_rows(0, occurrence='occ-verse')['display_rows'][6][ch][:3] for ch in (0, 1)], ['...', '...'])

    def test_existing_pattern_note_is_selectable_without_adoption(self):
        with self.page(RAW_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-raw [data-raw-row="0"][data-raw-ch="0"]')
            page.click('.vt-tab-raw [data-raw-row="0"][data-raw-ch="0"]')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [0, 0, 0])
            self.assertTrue(page.is_disabled('[data-action=fret]'))
            self.assertIn('notation boundary from raw/score events', page.inner_text('.vt-tab-raw'))   # its note-off ends it
            page.keyboard.type('1')
            self.assertIn('Adopt', page.inner_text('.vt-tab-status'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(state.song['score']['patterns'], {})
            played = state.pattern_rows(0, occurrence='occ-verse')['display_rows']
            page.click('[data-action=adopt]')
            self.settled(page, "SCORE.view.raw_positions.length === 0 && SCORE.view.positions.some(p=>p.kind==='note' && scoreRowNumber(p.row)===0 && p.ch===0)")
            self.assertEqual(state.pattern_rows(0, occurrence='occ-verse')['display_rows'], played)
            adopted = state.song['score']['patterns']['verse']['beats'][0]
            self.assertEqual(adopted['duration_source'], 'tracker_boundary')
            self.assertEqual(adopted['notes'][0]['channel'], 0)
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.raw_positions.some(p=>p.row===0 && p.ch===0)")
            self.assertEqual(state.song['score']['patterns'], {})


if __name__ == '__main__':
    unittest.main()
