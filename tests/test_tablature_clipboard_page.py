"""Clipboard, selection ranges, cut/repeat, and cross-measure arrangement Playwright tests."""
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
class TestTablatureClipboardPage(TablaturePageBase, unittest.TestCase):
    def test_piano_place_rest_spans_duration_clipboard_and_response_navigation(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name='High'), dict(name='Low')]
        score = source['score']
        score['ties'] = []
        score['tracks']['guitar'].update(tuning=[64,59], channels=[0,1])
        score['patterns']['verse']['beats'] = [
            dict(beat('chord', [0,1], [note('high',64,1,0),note('low',59,2,0)]), text='Sounding metadata'),
            beat('rest',[1,1],[]),
            beat('next',[2,1],[note('next-n',65,1,1)]),
            beat('other',[2,1],[note('other-n',59,2,0)],voice=1),
            beat('tail',[3,1],[note('tail-n',66,1,2)])]
        with self.muted_page(api.to_yaml(source), compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            original = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-piano')
            requests, responses = [], []
            page.locator('.vt-tab-inspector > summary').click()
            page.on('request', lambda r: requests.append((urlsplit(r.url).path,r.post_data_json))
                    if r.method == 'POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            page.on('response', lambda r: responses.append(r.json()) if urlsplit(r.url).path == '/api/score_command' else None)
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[0,1],string:1})")
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
            # Interior entry splits only the bare rest and selects the returned exact source identity.
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[5,4],string:1});
                document.querySelector('[data-ui=duration]').value='8'""")
            revision = page.evaluate('SCORE.view.revision')
            history = len(state.history)
            page.evaluate("SCORE.editor.enterPitch(67)")
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.at[0]===5&&b.at[1]===4&&b.notes.length)")
            self.assertEqual(len(state.history), history+1)
            self.assertEqual(len(requests),1)
            self.assertEqual((requests[0][0],requests[0][1]['action'],requests[0][1]['revision']),
                             ('/api/score_command','place',revision))
            actual = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['at']==[5,4])
            selected = responses[-1]['selection']
            self.assertEqual((selected['at'],selected['beats']),([5,4],[actual['id']]))
            self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat,CUR.score.note]'),
                             [[5,4],actual['id'],actual['notes'][0]['id']])
            rests = [b for b in state.song['score']['patterns']['verse']['beats'] if not b['notes']]
            self.assertEqual(sorted((b['at'],b['written']['value']) for b in rests), [([1,1],16),([7,4],16)])
            self.assertEqual(next(b for b in rests if b['at']==[1,1])['id'],'rest')
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===5")
            self.assertEqual((folder/'song.yaml').read_bytes(),before)
            # Same-onset entry keeps the original rest ID, even after shortening.
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[1,1],string:1});
                document.querySelector('[data-ui=duration]').value='8'; SCORE.editor.enterPitch(67)""")
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===1")
            self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat]'), [[1,1],'rest'])
            self.assertEqual(responses[-1]['selection']['beats'], ['rest'])
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='rest').notes.length===0")
            self.assertEqual((folder/'song.yaml').read_bytes(),before)
            # Native duration growth consumes rests; shrink leaves explicit tail rests, one undo each.
            for value, end in [('2',Fraction(2)),('8',Fraction(1,2))]:
                page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[0,1],string:1})""")
                page.click('[data-action=go]')  # Publish the caret through the same UI path as a user.
                page.select_option('[data-ui=duration]',value)
                count, history = len(requests), len(state.history)
                page.click('[data-action=duration]')
                self.settled(page, f"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='chord').written.value==={value}")
                self.assertEqual(len(requests),count+1)
                self.assertEqual(len(state.history),history+1)
                actual_beats = state.song['score']['patterns']['verse']['beats']
                head = next(b for b in actual_beats if b['id']=='chord')
                self.assertEqual((head['notes'],head['text']),(original[0]['notes'],'Sounding metadata'))
                for identity in ['next','other','tail']:
                    self.assertEqual(next(b for b in actual_beats if b['id']==identity),next(b for b in original if b['id']==identity))
                self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat,CUR.score.note]'), [[0,1],'chord','high'])
                if end == Fraction(1,2):
                    self.assertTrue(any(b['at']==[1,2] and not b['notes'] for b in actual_beats))
                page.click('[data-action=undo]')
                self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='chord').written.value===4")
                self.assertEqual((folder/'song.yaml').read_bytes(),before)
            # A whole-note resize would hit sounding material; no shifting or fallback is allowed.
            page.select_option('[data-ui=duration]','1')
            page.click('[data-action=duration]')
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.includes('unchanged')")
            self.assertEqual((folder/'song.yaml').read_bytes(),before)
            # Place must not replace Copy's clipboard; inspect the attempted paste into occupied material.
            page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[3,1],string:1})")
            page.click('[data-action=paste-safe]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Edit refused')")
            self.assertEqual([n['id'] for n in requests[-1][1]['clipboard']['beats'][0]['notes']],['high','low'])
            self.assertEqual((folder/'song.yaml').read_bytes(),before)
            # Navigation after submission is not undone by the returned selection.
            def navigate_during_request(route):
                page.evaluate('setCursor(2,0,0,0)')
                route.continue_()
            page.route('**/api/score_command',navigate_during_request)
            page.evaluate("""SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[5,4],string:1});
                document.querySelector('[data-ui=duration]').value='8'; void SCORE.editor.enterPitch(67)""")
            self.settled(page, "SCORE.view.order===2 && SCORE.view.score.patterns.verse.beats.some(b=>b.at[0]===5&&b.at[1]===4&&b.notes.length)")
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'),[2,0])
            self.assertEqual(page.input_value('[data-ui=at]'),'0')
            page.unroute('**/api/score_command',navigate_during_request)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===5")
            self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_native_fit_duration_outcomes_history_clipboard_and_defaults(self):
        for insufficient in (False, True):
            with self.subTest(insufficient=insufficient), self.muted_page(
                    api.to_yaml(self.fit_song(insufficient)), compact=True) as (page,state,folder):
                self.assertFalse(state.error,state.error)
                before = (folder/'song.yaml').read_bytes()
                original = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))
                page.evaluate("tab('tab')")
                page.wait_for_selector('[data-ui=fit]')
                page.locator('.vt-tab-inspector > summary').click()
                page.evaluate("SCORE.editor.setSelection({order:0,pattern:'verse',track:'guitar',voice:0,at:[0,1],string:1})")
                page.click('[data-action=go]')
                self.assertFalse(page.is_checked('[data-ui=fit]'))
                page.click('[data-action=copy]')
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
                requests = []
                page.on('request', lambda r: requests.append(r.post_data_json)
                        if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)

                def duration(value, checked=True):
                    page.set_checked('[data-ui=fit]',checked)
                    page.select_option('[data-ui=duration]',str(value))
                    with page.expect_response('**/api/score_command') as response:
                        page.click('[data-action=duration]')
                    result = response.value.json()
                    self.settled(page,"!document.querySelector('[data-ui=fit]').disabled")
                    return result

                # Unchecked remains strict, even though the model offers a qualified fit.
                result = duration(2,False)
                self.assertEqual(result['outcomes'], ['unchanged'])
                self.assertEqual(result['kept_durations'][0]['reason'], 'no_space')
                self.assertNotIn('fit',requests[-1])
                self.assertEqual((folder/'song.yaml').read_bytes(),before)
                self.assertEqual(len(state.history),0)
                # Shrink is an exact fit; undo creates the redo branch used by the no-op check.
                result = duration(8)
                self.assertEqual(result['outcomes'],['exact'])
                self.assertEqual(requests[-1]['fit'],'tg_duration')
                self.assertEqual(page.inner_text('.vt-tab-status'),'Selected rhythm updated; one Undo restores it.')
                self.assertEqual(page.input_value('[data-ui=duration]'),'8')
                self.assertEqual(len(state.history),1)
                page.click('[data-action=undo]')
                self.settled(page,"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='a').written.value===4")
                self.assertEqual((folder/'song.yaml').read_bytes(),before)
                revision = page.evaluate('SCORE.view.revision')
                future = json.loads(json.dumps(state.future))
                # Same duration is a no-op; insufficient room is the other unchanged outcome.
                result = duration(1 if insufficient else 4)
                self.assertEqual(result['outcomes'],['unchanged'])
                self.assertTrue(page.inner_text('.vt-tab-status').startswith('Duration unchanged.'))
                self.assertEqual(page.input_value('[data-ui=duration]'),'4')
                self.assertEqual(page.evaluate('SCORE.view.revision'),revision)
                self.assertEqual((folder/'song.yaml').read_bytes(),before)
                self.assertEqual((len(state.history),state.future),(0,future))
                self.assertFalse(page.is_disabled('[data-action=redo]'))
                self.assertEqual(page.evaluate('[CUR.score.at,CUR.score.beat,CUR.score.note]'),[[0,1],'a','a-note'])
                if not insufficient:
                    result = duration(2)
                    self.assertEqual(result['outcomes'],['shifted'])
                    self.assertEqual(page.inner_text('.vt-tab-status'),'Selected rhythm updated; one Undo restores it. Fit moved or resized following beats.')
                    actual = state.song['score']['patterns']['verse']['beats']
                    self.assertEqual({b['id']:b['at'] for b in actual},{'a':[0,1],'b':[2,1],'c':[3,1]})
                    self.assertEqual(next(b for b in actual if b['id']=='b')['notes'],original[1]['notes'])
                    self.assertEqual(page.input_value('[data-ui=duration]'),'2')
                    self.assertEqual(len(state.history),1)
                    page.click('[data-action=undo]')
                    self.settled(page,"SCORE.view.score.patterns.verse.beats.find(b=>b.id==='a').written.value===4")
                    self.assertEqual((folder/'song.yaml').read_bytes(),before)
                # Read the actual Paste payload without changing the fixture.
                page.route('**/api/score',lambda route: route.fulfill(
                    status=200,content_type='application/json',body='{"error":"clipboard inspected"}'))
                page.click('[data-action=paste]')
                self.settled(page,"document.querySelector('.vt-tab-status').textContent.includes('clipboard inspected')")
                self.assertEqual(requests[-1]['clipboard']['beats'][0]['notes'][0]['id'],'a-note')
                page.unroute('**/api/score')
                page.reload()
                page.wait_for_function("typeof S!=='undefined'&&S?.song?.facts")
                page.evaluate("tab('tab')")
                page.wait_for_selector('[data-ui=fit]')
                self.assertFalse(page.is_checked('[data-ui=fit]'))

    def test_native_tab_drag_selects_the_beat_range_and_shows_it(self):
        source=self.fit_song()
        # This case tests one-bar hit/range editing. Reusing its last sustained note
        # at both a loop boundary and song end correctly fails the IT release guard.
        source['orders']=['verse'];source['score']['order_ids']=['pass-1']
        with self.muted_page(api.to_yaml(source), compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            # fit_song: a, b, a rest r and c, one per quarter of the first bar.
            start, end = (self.tab_lane_point(page, 0, i, 1) for i in (0, 2))
            page.mouse.move(start['x'], start['y'])
            page.mouse.down()
            page.mouse.move(start['x'] + 2, start['y'])   # under the drag distance: still a plain selection
            self.assertEqual(page.locator('.vt-tab-selection').count(), 0)
            page.mouse.move(end['x'], end['y'], steps=4)
            page.mouse.up()
            self.assertEqual(page.inner_text('.vt-tab-status'), 'Selected 3 beats.')
            self.assertEqual(sorted(page.evaluate("[...document.querySelectorAll('.vt-tab-selection')].map(e=>e.dataset.beat)")),
                             ['a', 'b', 'r'])
            # The range is the one TAB commands use: Shorter on it is one set_duration of those three beats.
            with page.expect_request('**/api/score_command') as request:
                page.keyboard.press('-')
            self.assertEqual(sorted(request.value.post_data_json['beats']), ['a', 'b', 'r'])
            # Strict Place splits the notes; the selected rest coalesces with its remainder.
            self.settled(page, "SCORE.view.score.patterns.verse.beats.filter(b=>['a','b'].includes(b.id)&&b.written.value===8).length===2")
            self.assertEqual(page.evaluate("SCORE.view.score.patterns.verse.beats.find(b=>b.id==='r').written.value"),4)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.every(b=>b.written.value===4)")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            # A plain click afterwards clears the range and its highlight.
            self.click_tab_lane(page, 0, 3, 1)
            self.assertEqual(page.locator('.vt-tab-selection').count(), 0)

    def test_native_extend_and_clear_selection_buttons(self):
        with self.muted_page(api.to_yaml(self.fit_song())) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="a-note"]')
            page.click('.vt-tab-grid [data-note="b-note"]')   # fit_song: a, b, rest r, c in one 4/4 display bar
            shaded = lambda: sorted(page.evaluate("[...document.querySelectorAll('.vt-tab-selection')].map(e=>e.dataset.beat)"))
            for action, status, beats in (
                    ('select-right', 'Selected 2 beats.', ['b', 'r']),
                    ('select-right', 'Selected 3 beats.', ['b', 'c', 'r']),
                    ('select-left', 'Selected 2 beats.', ['b', 'r']),
                    ('select-previous', 'Selected 2 beats.', ['a', 'b']),       # to the measure start, anchor b kept
                    ('select-next', 'Selected 3 beats.', ['b', 'c', 'r']),       # to the measure end
                    ('select-next', 'Selected 7 beats.', ['a', 'b', 'b', 'c', 'c', 'r', 'r']),
                    ('select-first', 'Selected 2 beats.', ['a', 'b']),
                    ('select-last', 'Selected 11 beats.', ['a', 'a', 'b', 'b', 'b', 'c', 'c', 'c', 'r', 'r', 'r']),
                    ('select-next', 'The selection cannot extend past the written song.', ['a', 'a', 'b', 'b', 'b', 'c', 'c', 'c', 'r', 'r', 'r']),
                    ('select-all', 'Selected 12 beats.', sorted(['a', 'b', 'c', 'r'] * 3)),
                    ('select-none', 'Selection cleared.', [])):
                with self.subTest(action=action, status=status):
                    page.click(f'[data-action={action}]')
                    self.assertEqual(page.inner_text('.vt-tab-status'), status)
                    self.assertEqual(shaded(), beats)
                    if action == 'select-last':
                        self.settled(page, 'SCORE.view.order===2')
            # The extended range is what the range commands use.
            page.click('.vt-tab-grid [data-note="b-note"]')
            page.click('[data-action=select-right]')
            with page.expect_request('**/api/score_command') as request:
                page.locator('#tab-editor').focus()
                page.keyboard.press('-')
            self.assertEqual(sorted(request.value.post_data_json['beats']), ['b', 'r'])
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`b`).written.value===8")
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`b`).written.value===4")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_tab_shift_click_extends_from_the_anchor(self):
        with self.muted_page(api.to_yaml(self.fit_song()), compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            shaded = lambda: sorted(page.evaluate("[...document.querySelectorAll('.vt-tab-selection')].map(e=>e.dataset.beat)"))

            def shift_click(beat):
                point = self.tab_lane_point(page, 0, beat, 1)
                page.keyboard.down('Shift'); page.mouse.click(point['x'], point['y']); page.keyboard.up('Shift')

            self.click_tab_lane(page, 0, 1, 1)                     # caret on b
            shift_click(3)
            self.assertEqual((page.inner_text('.vt-tab-status'), shaded()), ('Selected 3 beats.', ['b', 'c', 'r']))
            shift_click(0)                                         # the anchor (b) stays
            self.assertEqual((page.inner_text('.vt-tab-status'), shaded()), ('Selected 2 beats.', ['a', 'b']))
            self.click_tab_lane(page, 0, 2, 1)                     # a plain click starts again
            self.assertEqual(shaded(), [])
            self.assertEqual(page.evaluate('CUR.score.beat'), 'r')

    def test_cross_range_duration_boundary_rest_and_tick_note(self):
        with self.muted_page(api.to_yaml(self.duration_boundary_song()), width=1920, height=1080) as (page, state, folder):
            self.duration_boundary_edits(page, folder / 'song.yaml')

    def test_everyday_rhythm_sequence_selection_copy_expression_and_history(self):
        with self.muted_page(api.to_yaml(self.everyday_rhythm_song()), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.everyday_rhythm_edits(page, folder / 'song.yaml')

    def test_lyrics_diagram_it_controls_warnings_undo_and_shortcut(self):
        from vulturetracker import server
        from tests.test_gui import read_song_shortcut
        source=self.four_bar_song()
        with self.muted_page(api.to_yaml(source),width=1920,height=1080) as (page,state,folder):
            before=(folder/'song.yaml').read_bytes();baseline=api.compile_song(folder/'song.yaml')[0]
            events=json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg');self.capture_engraving(page)
            page.click('[data-action=lyrics]');page.fill('[data-ui=lyrics-text]','Soft light drifts home')
            page.click('[data-ui=lyrics-apply]');self.settled(page,"SCORE.view.score.tracks.guitar.lyrics?.text==='Soft light drifts home'")
            page.click('[data-action=chord-diagram]');page.fill('[data-ui=chord-name]','Em')
            for i,fret in enumerate((0,0,0,2,2,0),1):page.fill(f'[data-chord-string="{i}"]',str(fret))
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.settled(page,"Object.values(SCORE.view.score.patterns).some(p=>p.beats.some(b=>b.chord?.name==='Em'))")
            self.assertEqual(state.mod.native_score['plan']['events'],events)
            self.assertEqual(api.compile_song(folder/'song.yaml')[0],baseline)
            page.click('[data-t=export]');page.select_option('#export-format','it')
            page.fill('#export-dest',str(folder/'notation-output'));page.fill('#export-name','notation');page.click('#export-go')
            page.wait_for_function("['done','error','failed'].includes(S.export?.status)",timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
            for label in ('IT notation: lyrics omitted','IT notation: chord diagrams omitted'):
                self.assertIn(label,page.inner_text('#export-result'))
            self.assertEqual((folder/'notation-output/notation.it').read_bytes(),baseline)
            from vulturetracker.itreader import read_it
            self.assertTrue(read_it(baseline)[0].patterns)
            if os.name=='nt':
                link=folder/"Café's & $ shortcut.lnk";window=mock.Mock()
                window.create_file_dialog.side_effect=[(str(link),),None]
                page.click('[data-t=project]')
                with mock.patch.dict(sys.modules, {'webview': SimpleNamespace(SAVE_DIALOG=30)}), \
                     mock.patch.object(server.Handler,'window',window):
                    page.click('#song-shortcut');page.wait_for_function("document.querySelector('#shortcut-result').textContent.startsWith('Saved shortcut:')")
                    self.assertIn(str(folder/'song.yaml'),read_song_shortcut(link)['args'])
                    page.click('#song-shortcut');page.wait_for_function("document.querySelector('#shortcut-result').textContent.startsWith('Cancelled')")
            page.evaluate("tab('tab')")
            for _ in range(2):
                rev=page.evaluate('SCORE.view.revision');page.click('[data-action=undo]');self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}')
            self.assertEqual((folder/'song.yaml').read_bytes(),before)

    @unittest.skipUnless(os.name=='nt' and os.environ.get('VT_NATIVE_DIALOG')=='1','Opt-in native Save dialog; desktop lease required')
    def test_windows_shortcut_native_save_cancel(self):
        from tools.exe_check import native_shortcut_dialog
        from tests.test_gui import read_song_shortcut
        with self.muted_page(NATIVE_SONG) as (page,state,folder):
            before=(folder/'song.yaml').read_bytes()
            link=folder/"Café's & $ shortcut.lnk"
            native_shortcut_dialog(page,link,os.getpid())
            self.assertIn(str(folder/'song.yaml'),read_song_shortcut(link)['args'])
            saved=link.read_bytes()
            native_shortcut_dialog(page,link,os.getpid(),cancel_overwrite=True)
            self.assertEqual(link.read_bytes(),saved)
            native_shortcut_dialog(page,link,os.getpid(),cancel=True)
            self.assertEqual(link.read_bytes(),saved);self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_native_measure_menu_add_remove_clean_copy_paste_with_exact_undo(self):
        from tests.test_tablature_sync import repeat_song
        source = repeat_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.settled(page, 'SCORE.view?.native')
            # TuxGuitar's measure errors: each bar holds one quarter note, so each voice ends early.
            page.wait_for_function("document.querySelector('.vt-tab-meter').textContent.startsWith('3 measure errors · ')")
            self.assertIn('Bar 1, voice 1: ends early', page.get_attribute('.vt-tab-meter', 'title'))
            self.open_panel(page, 'measures')
            self.assertEqual(page.input_value('[data-ui=ops-from]'), '1')
            self.assertTrue(page.is_disabled('[data-action=measure-paste]'))
            orders = lambda: [str(o) for o in state.song['orders']]

            def undo(expected_orders):
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.orders.length==={len(expected_orders)}")
                self.assertEqual((folder/'song.yaml').read_bytes(), before)

            def run(action, condition):
                page.click(f'[data-action={action}]')
                self.settled(page, condition)

            page.fill('[data-ui=ops-from]', '2'); page.fill('[data-ui=ops-to]', '2'); page.fill('[data-ui=ops-count]', '2')
            run('measure-add-before', 'SCORE.view.orders.length===5')
            self.assertEqual(orders(), ['a', 'bar1', 'bar2', 'b', 'c'])
            self.assertTrue(page.inner_text('.vt-tab-status').startswith('Added 2 measures at 2'))
            undo(['a', 'b', 'c'])
            page.fill('[data-ui=ops-from]', '2'); page.fill('[data-ui=ops-to]', '2')
            run('measure-remove', 'SCORE.view.orders.length===2')
            self.assertEqual(orders(), ['a', 'c'])
            undo(['a', 'b', 'c'])
            page.fill('[data-ui=ops-from]', '1'); page.fill('[data-ui=ops-to]', '1'); page.fill('[data-ui=ops-count]', '1')
            page.click('[data-action=measure-copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent==='Copied measure 1 (guitar).'")
            page.fill('[data-ui=ops-from]', '3')
            run('measure-paste', "SCORE.view.score.patterns.c.beats[0].notes[0].pitch===64")
            self.assertEqual(orders(), ['a', 'b', 'c'])
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.c.beats[0].notes[0].pitch===67")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            page.fill('[data-ui=ops-from]', '3')
            run('measure-paste-insert', 'SCORE.view.orders.length===4')
            self.assertEqual(orders(), ['a', 'b', 'bar1', 'c'])
            undo(['a', 'b', 'c'])
            page.fill('[data-ui=ops-from]', '2'); page.fill('[data-ui=ops-to]', '3')
            run('measure-clean', '!SCORE.view.score.patterns.b.beats.length && !SCORE.view.score.patterns.c.beats.length')
            self.assertEqual(len(state.history), 1)
            undo(['a', 'b', 'c'])
            # TuxGuitar's time signature: 3/4 on measure 3 resizes its pattern; one Undo restores the bytes.
            page.evaluate('async i=>{setCursor(i,0);await scoreRefresh()}', 2)
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'c')
            page.fill('[data-ui=meter-n]', '3')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, 'SCORE.view.score.measures[2].meter[0]===3')
            self.assertEqual(state.song['patterns']['c']['rows'], 36)
            self.assertEqual(len(state.history), 1)
            undo(['a', 'b', 'c'])
            # The tempo's beat unit (TuxGuitar's tempo base) is notation: 83 quarters per minute (T53) is 166 eighths.
            page.evaluate('async i=>{setCursor(i,0);await scoreRefresh()}', 2)
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'c')
            page.select_option('[data-ui=tempo-unit]', '4.')
            page.click('.vt-tab-measures button[type=submit]')
            self.assertEqual(page.inner_text('.vt-tab-status'), '83 quarter notes per minute has no exact dotted quarter value.')
            page.select_option('[data-ui=tempo-unit]', '8')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, 'SCORE.view.score.measures[2].tempo_unit?.value===166')
            self.assertEqual(state.song['score']['measures'][2]['tempo_unit'], dict(base=8, dotted=False, value=166))
            self.assertIn('written 166 eighths per minute', page.inner_text('[data-ui=tempo-effective]'))
            undo(['a', 'b', 'c'])
            page.fill('[data-ui=ops-from]', '1'); page.fill('[data-ui=ops-to]', '3')
            page.click('[data-action=measure-remove]')
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.includes('keep at least one')")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_written_overlap_pattern_identity_range_clipboard_and_release_navigation(self):
        from tests.test_tablature_sync import written_voice_song
        source = written_voice_song()
        source['samples'][1]['file'] = 'a.wav'
        source['instruments'][2] = dict(sample=1)
        for b in source['score']['patterns']['a']['beats']:
            b['notes'][0].update(pitch=65, fret=1, velocity=95, volume=32)
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=long]')
            page.evaluate("tab('pattern');setFocus('all');setCursor(0,0,0,0)")
            page.wait_for_function("PAT.native && PAT.collisions?.length && PAT.score_positions?.length")
            self.assertEqual(page.evaluate('PAT.rows[0][0]'), '... .. ... ...')
            chips = page.locator('#pat [data-role=attack][data-score-id]')
            self.assertEqual(chips.count(), 2)
            self.assertIn('V1 F-5 · long', chips.nth(0).inner_text())
            self.assertIn('V2 F-5 · short', chips.nth(1).inner_text())
            for action in ('selTranspose(1)', 'selClear()', 'selCopy(false)', 'cursorCopy()',
                           "editKey({key:'Delete'},'delete')"):
                page.evaluate('EDQ.err=null;' + action)
                self.assertIn('Choose a source note', page.evaluate('EDQ.err'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            self.assertEqual(page.evaluate('agSelection().source_note'),
                             dict(id='first/short', beat='short', note='short', voice=1, occurrence='first'))
            self.assertFalse(page.evaluate('agSelection().all_heads'))
            page.evaluate("tab('tab')")
            self.settled(page, "SCORE.view.pattern==='a'")
            self.assertEqual(page.input_value('[data-ui=voice]'), '1')
            self.assertEqual(page.get_attribute('.vt-tab-grid [data-note=short]', 'aria-pressed'), 'true')
            page.evaluate('setCursor(0,0,0,0)')
            self.assertEqual(page.input_value('[data-ui=voice]'), '1')
            self.assertEqual(page.locator('.vt-tab-grid [aria-pressed=true]').count(), 0)
            page.evaluate("tab('pattern')")
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            page.keyboard.press('Control+q')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.pitch===66)")
            notes = {n['id']: n for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']}
            self.assertEqual([notes['long']['pitch'], notes['short']['pitch']], [65, 66])
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.pitch===65)")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            page.evaluate("$('lv-step').value='0'")
            page.keyboard.press('ArrowRight')
            page.keyboard.press('ArrowRight')
            page.keyboard.press('4')
            page.keyboard.press('8')
            page.wait_for_function("!EDQ.n && (EDQ.err||PAT.score_positions?.some(p=>p.note==='short'&&p.volume===48))")
            self.assertIsNone(page.evaluate('EDQ.err'))
            notes = {n['id']: n for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']}
            self.assertEqual([notes['long']['volume'], notes['short']['volume']], [32, 48])
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.volume===4)")
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.volume===32)")
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            page.evaluate("$('lv-ins').value='1';selSetIns()")
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.source_instrument===2)")
            self.assertEqual(page.evaluate("PAT.score_positions.find(p=>p.kind==='note'&&p.note==='long').source_instrument"), 1)
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='short'&&p.source_instrument===1)")
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            page.keyboard.press('ArrowRight')
            page.keyboard.press('Delete')
            page.wait_for_function('!EDQ.n && !!EDQ.err')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            page.click('[onclick="selCopy(false)"]')
            page.wait_for_function('!EDQ.n && CLIP?.native')
            self.assertEqual(page.evaluate('CLIP.native.score.beats.flatMap(b=>b.notes.map(n=>n.id))'), ['short'])
            page.evaluate("SEL={o:0,a:{row:0,ch:0,col:0},b:{row:1,ch:0,col:2}};renderPat()")
            self.assertTrue(page.evaluate('agSelection().all_heads'))
            self.assertNotIn('source_note', page.evaluate('agSelection()'))
            page.click('[onclick="selCopy(false)"]')
            page.wait_for_function('!EDQ.n && CLIP?.native.score.beats.length===2')
            self.assertEqual(page.evaluate('CLIP.native.score.beats.map(b=>b.voice)'), [0, 1])
            page.evaluate("SEL=null;setCursor(1,0,0,0);showPattern(1)")
            page.wait_for_function("PAT.native && PAT.occurrence==='second' && PAT.rows")
            page.click('#sel-paste')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.kind==='note').length===2")
            self.assertIsNone(page.evaluate('EDQ.err'))
            self.assertEqual([b['voice'] for b in state.song['score']['patterns']['b']['beats']], [0, 1])
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.length===0")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate("setCursor(0,0,0,0);showPattern(0)")
            page.wait_for_function("PAT.occurrence==='first' && PAT.score_positions?.length")
            page.click('#pat [data-role=release][data-score-id="first/short"]')
            self.assertEqual(page.evaluate('[CUR.row,CUR.score.note,CUR.score.readonly]'), [3, 'short', True])
            self.assertEqual(page.locator('#pat .pt[data-r="3"] .pc .n').first.inner_text(), '...')
            self.assertEqual(page.locator('#pat .score-events .on').count(), 1)
            page.keyboard.press('Delete')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('#pat [data-role=attack][data-score-id="first/short"]')
            page.keyboard.press('Delete')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.kind==='note').length===1")
            self.assertEqual([n['id'] for b in state.song['score']['patterns']['a']['beats'] for n in b['notes']], ['long'])
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.collisions?.length")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            page.evaluate("tab('pattern')")
            page.wait_for_function("PAT.collisions?.some(c=>c.owners.length===2)")
            self.assertEqual(page.locator('#pat [data-role=attack][data-score-id]').count(), 2)

    def test_chord_library_lifecycle_draft_copy_cancel_and_song_history(self):
        from vulturetracker.chord_library import read_library
        with self.page(SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-a]')
            page.click('.vt-tab-grid [data-note=note-a]')
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'Draft only')
            page.fill('[data-chord-string="1"]', '0')
            page.fill('[data-chord-string="2"]', '1')
            page.click('[data-ui=chord-library] summary')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('0 saved')")
            self.assertIn('not tuning', page.inner_text('[data-ui=chord-library]'))
            self.assertIn('even if you cancel', page.inner_text('[data-ui=chord-library]'))
            self.assertFalse((self.chord_library_dir / 'custom-chords.json').exists())
            page.fill('[data-ui=library-name]', ' ')
            page.click('[data-action=library-add]')
            self.assertIn('nonblank', page.inner_text('[data-ui=library-status]'))
            page.fill('[data-ui=library-name]', 'Shape <one>')
            page.click('[data-action=library-add]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.startsWith('Library saved')")
            self.assertEqual(read_library()['chords'], [dict(name='Shape <one>', first_fret=0, frets=[0, 1])])
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Draft only')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            page.fill('[data-ui=library-name]', 'Renamed')
            page.click('[data-action=library-rename]')
            page.wait_for_function("document.querySelector('[data-ui=library-chord]').value==='Renamed'")
            self.assertEqual(read_library()['revision'], 2)
            saved_library = (self.chord_library_dir / 'custom-chords.json').read_bytes()
            page.click('[data-action=library-add]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('already has that name')")
            self.assertEqual((self.chord_library_dir / 'custom-chords.json').read_bytes(), saved_library)
            page.click('[data-action=library-load]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Renamed')
            page.fill('[data-chord-string="1"]', '3')
            self.assertEqual(read_library()['chords'][0]['frets'], [0, 1])
            page.click('[data-action=close-chord-diagram]')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            page.reload()
            page.wait_for_function("typeof S!=='undefined' && S?.song?.facts")
            page.evaluate("tab('tab');setEdit(true)")
            # The reload drops the fixture's opened optional panels: open the inspector and grid again.
            page.wait_for_selector('.vt-tab-grid [data-note=note-a]', state='attached')
            page.evaluate("document.querySelector('.vt-tab-inspector').open=true;document.querySelector('.vt-tab-grid-details').open=true")
            page.click('.vt-tab-grid [data-note=note-a]')
            page.click('[data-action=chord-diagram]')
            page.click('[data-ui=chord-library] summary')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('1 saved')")
            page.select_option('[data-ui=library-chord]', 'Renamed')
            page.click('[data-action=library-load]')
            self.assertEqual(page.input_value('[data-chord-string="1"]'), '0')
            self.assertEqual(page.input_value('[data-ui=chord-first]'), '0')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].chord?.name==='Renamed'")
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, '!SCORE.view.score.patterns.verse.beats[0].chord')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual((self.chord_library_dir / 'custom-chords.json').read_bytes(), saved_library)
            page.click('[data-action=chord-diagram]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('1 saved')")
            page.click('[data-action=library-remove]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.startsWith('Library saved')")
            self.assertEqual(read_library(), dict(version=1, revision=3, chords=[]))
            page.click('[data-action=close-chord-diagram]')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)

    def test_chord_diagram_editor_sparse_rest_preview_print_copy_clear_history_reopen(self):
        from tests.test_tablature_sync import score_song
        from tests.test_tablature import beat, note
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['patterns']['a']['data'] = ''
        source['score']['ties'] = []
        source['score']['patterns']['b']['beats'] = []
        shape = dict(name='C', first_fret=0, frets=[0, 1, 0, 2, 3, -1])
        source['score']['patterns']['a']['beats'] = [
            beat('rest', [0, 1], []),
            dict(beat('sound', [0, 1], [note('n', 64, 1, 0)], voice=1), chord=shape)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            notes = [b['notes'] for b in source['score']['patterns']['a']['beats']]
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=voice]')
            page.select_option('[data-ui=voice]', index=0)
            page.wait_for_selector('.vt-tab-grid [data-beat=rest]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.click('.vt-tab-grid [data-beat=rest][data-string="1"]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'C')
            self.assertEqual(page.input_value('[data-ui=chord-first]'), '0')
            self.assertEqual(page.locator('[data-ui=chord-strings] input').evaluate_all(
                'es=>es.map(e=>[e.dataset.chordString,e.value])'),
                [['6', 'X'], ['5', '3'], ['4', '2'], ['3', '0'], ['2', '1'], ['1', '0']])
            preview = '[data-ui=chord-preview]'
            self.assertEqual(page.locator(preview + ' [data-string="1"]').text_content(), 'O')
            self.assertEqual(page.locator(preview + ' [data-string="6"]').text_content(), 'X')
            self.assertGreater(float(page.get_attribute(preview + ' [data-string="1"]', 'x')),
                               float(page.get_attribute(preview + ' [data-string="6"]', 'x')))
            self.assertIn('saved first fret remains 0', page.inner_text('[data-ui=chord-status]'))
            page.fill('[data-ui=chord-name]', 'Cancelled')
            page.click('[data-action=close-chord-diagram]')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertNotIn('chord', state.song['score']['patterns']['a']['beats'][0])
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-first]', '8')
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.assertIn('five-fret window', page.inner_text('[data-ui=chord-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            high = dict(name='High C', first_fret=8, frets=[8, 10, 8, 9, 10, -1])
            page.fill('[data-ui=chord-name]', high['name'])
            for i, fret in enumerate(high['frets'], 1):
                page.fill(f'[data-chord-string="{i}"]', 'X' if fret == -1 else str(fret))
            self.assertEqual(page.get_attribute(preview + ' circle[data-string="1"]', 'cy'), '50')
            self.assertGreater(float(page.get_attribute(preview + ' circle[data-string="1"]', 'cx')),
                               float(page.get_attribute(preview + ' [data-string="6"]', 'x')))
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.settled(page, "SCORE.view.score.patterns.a.beats.every(b=>b.chord?.name==='High C')")
            self.assertTrue(all(b['chord'] == high for b in state.song['score']['patterns']['a']['beats']))
            self.assertEqual([b['notes'] for b in state.song['score']['patterns']['a']['beats']], notes)
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            saved = (folder / 'song.yaml').read_bytes()
            engraving = 'tabRendered.tracks[0].staves[0]'
            self.assertEqual(page.evaluate(engraving + '.bars.flatMap(b=>b.voices.flatMap(v=>v.beats)).filter(b=>b.chordId).length'), 1)
            self.assertEqual(page.evaluate(engraving + '.bars[0].voices[0].beats[0].chord.strings'), high['frets'])
            print_page = page.context.browser.new_page()
            print_page.goto(self.print_url(page, state))
            self.print_ready(print_page)
            self.capture_engraving(print_page)
            print_page.locator('form button[type=submit]').click()
            self.print_ready(print_page)
            self.assertEqual(print_page.evaluate(engraving + '.bars.flatMap(b=>b.voices.flatMap(v=>v.beats)).filter(b=>b.chordId).map(b=>[b.voice.index,b.chord.name,b.chord.firstFret,b.chord.strings])'),
                             [[0, 'High C', 8, high['frets']]])
            print_page.close()
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
            page.fill('[data-ui=at]', '1')
            page.click('[data-action=go]')
            page.click('[data-action=select-none]')
            page.click('[data-action=paste-safe]')
            self.settled(page, 'SCORE.view.score.patterns.a.beats.length===3')
            copied = state.song['score']['patterns']['a']['beats'][-1]
            self.assertEqual(copied['chord'], high)
            self.assertEqual(copied['notes'], [])
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.patterns.a.beats.length===2')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.select_option('[data-ui=voice]', index=1)
            page.click('.vt-tab-grid [data-note=n]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'High C')
            page.fill('[data-ui=chord-name]', '')
            page.fill('[data-ui=chord-first]', '0')
            for i in range(1, 7):
                page.fill(f'[data-chord-string="{i}"]', 'X')
            self.assertEqual(page.locator(preview + ' [data-fret="-1"]').count(), 6)
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.settled(page, "SCORE.view.score.patterns.a.beats.every(b=>b.chord?.name==='')")
            muted = (folder / 'song.yaml').read_bytes()
            self.assertTrue(all(b['chord'] == dict(name='', first_fret=0, frets=[-1] * 6)
                                for b in state.song['score']['patterns']['a']['beats']))
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            page.click('[data-action=chord-diagram]')
            page.click('[data-action=remove-chord-diagram]')
            self.settled(page, 'SCORE.view.score.patterns.a.beats.every(b=>!b.chord)')
            self.assertEqual([b['notes'] for b in state.song['score']['patterns']['a']['beats']], notes)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats.every(b=>b.chord?.name==='')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), muted)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats.every(b=>b.chord?.name==='High C')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[1].chord?.name==='C'")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=redo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats.every(b=>b.chord?.name==='High C')")
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=voice]')
            page.select_option('[data-ui=voice]', index=0)
            page.click('.vt-tab-grid [data-beat=rest][data-string="1"]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-first]'), '8')
            self.assertEqual(page.input_value('[data-chord-string="1"]'), '8')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_selection_delete_real_controls(self):
        with self.muted_page(api.to_yaml(self.selection_delete_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_selection_delete(page,folder/'song.yaml');self.assertEqual(list(state.history),history)

    def test_whole_beat_paste_real_controls_and_span_alternative(self):
        with self.muted_page(api.to_yaml(self.whole_beat_paste_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_whole_beat_paste(page,folder/'song.yaml');self.assertFalse(state.history)

    def test_implicit_silence_paste_real_controls_and_span_alternative(self):
        with self.muted_page(api.to_yaml(self.implicit_silence_paste_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.run_whole_beat_paste(page,folder/'song.yaml');self.assertFalse(state.history)

    def test_clipboard_context_and_selection_start_real_controls(self):
        with self.muted_page(api.to_yaml(self.clipboard_workflow_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_clipboard_workflow(page,folder/'song.yaml');self.assertEqual(list(state.history),history)

    def test_failed_measure_copy_blocks_paste_and_keeps_beat_clipboard(self):
        with self.muted_page(api.to_yaml(self.clipboard_workflow_song()),compact=True) as (page,state,folder):
            original=(folder/'song.yaml').read_bytes();page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-score svg')
            if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
            page.click('[data-action=copy]');page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 1 beat')")
            self.open_panel(page,'measures')
            page.route('**/api/measure_copy',lambda route:route.fulfill(status=200,content_type='application/json',body='{"error":"measure copy test refusal"}'))
            posts=[];page.on('request',lambda r:posts.append(r.url) if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            page.evaluate("""()=>{document.querySelector('[data-action=measure-copy]').click();const root=document.getElementById('tab-editor');root.focus();
                root.dispatchEvent(new KeyboardEvent('keydown',{key:'v',ctrlKey:true,bubbles:true,cancelable:true}))}""")
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('measure copy test refusal')")
            self.assertEqual(posts,[]);self.assertEqual((folder/'song.yaml').read_bytes(),original)
            page.click('[data-action=close-measures]')
            self.assertFalse(page.is_disabled('[data-action=paste-safe]'))
            page.evaluate("async()=>{setCursor(1,0,0,0);await scoreRefresh()}");self.settled(page,'SCORE.view.order===1')
            page.locator('#tab-editor').focus();page.keyboard.press('Control+v');self.settled(page,'S.undo===1')
            self.assertEqual(next(b for b in state.song['score']['patterns']['B']['beats'] if b['at']==[0,1])['notes'][0]['pitch'],64)
            page.evaluate('patUndo(false)');self.settled(page,'S.undo===0');self.assertEqual((folder/'song.yaml').read_bytes(),original)

    def test_selection_pitch_real_controls(self):
        with self.muted_page(api.to_yaml(self.selection_pitch_song()),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);history=list(state.history)
            self.run_selection_pitch(page,folder/'song.yaml');self.assertEqual(list(state.history),history)

    def test_select_all_duration_error_preserves_selection(self):
        song=self.selection_pitch_song()
        next(b for b in song['score']['patterns']['C2']['beats'] if b['id']=='n3')['written']['value']=8
        with self.muted_page(api.to_yaml(song),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error);original=(folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
            self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            self.click_tab_lane(page,0,0,2);page.locator('#tab-editor').focus()
            before=page.evaluate("[...document.querySelectorAll('.vt-tab-selection')].map(e=>({...e.dataset}))")
            page.keyboard.press('Control+a')
            self.assertIn('measure-duration errors',page.inner_text('.vt-tab-status'))
            self.assertEqual(page.evaluate("[...document.querySelectorAll('.vt-tab-selection')].map(e=>({...e.dataset}))"),before)
            self.assertEqual((folder/'song.yaml').read_bytes(),original);self.assertFalse(state.history)

    def test_native_tab_cut_repeat_selection_rest_overflow_and_playback_guard(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [{'name': 'High'}, {'name': 'Low'}]
        source['orders'] = ['verse']
        source['score']['order_ids'] = ['pass-1']
        source['score']['ties'] = []
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        source['score']['patterns']['verse']['beats'] = [
            beat('chord', [0, 1], [note('high', 64, 1, 0), note('low', 59, 2, 0)]),
            beat('rest', [1, 1], []),
            beat('next', [2, 1], [note('next-n', 65, 1, 1)]),
            beat('other', [2, 1], [note('other-n', 59, 2, 0)], voice=1),
            beat('tail', [3, 1], [note('tail-n', 66, 1, 2)])]
        source['score']['measures'] = [dict(id='m', meter=[4, 4], **{
            'from': dict(occurrence='pass-1', at=[0, 1]), 'to': dict(occurrence='pass-1', at=[4, 1])})]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            history = len(state.history)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            page.click('.vt-tab-grid [data-note=high]')
            page.click('[data-action=cut]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats.find(b=>b.id==='chord').notes.some(n=>n.id==='high')")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['id'], 'low')
            self.assertEqual(page.input_value('[data-ui=at]'), '0')
            self.assertEqual(len(state.history), history + 1)
            page.click('[data-action=cut]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Cut saved')")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['id'], 'low')
            self.assertEqual(len(state.history), history + 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='chord').notes.length===2")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

            page.click('.vt-tab-grid [data-note=high]')
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
            page.click('.vt-tab-grid [data-note=next-n]')
            writes = []
            page.on('request', lambda r: writes.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/score' else None)
            with mock.patch.object(state, '_write_step', side_effect=OSError('test write refused')):
                page.evaluate("""() => {const root=document.getElementById('tab-editor');root.focus();
                    for(const key of ['x','v'])root.dispatchEvent(new KeyboardEvent('keydown',{key,ctrlKey:true,bubbles:true,cancelable:true}))}""")
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Cut refused')")
            self.assertEqual(writes, [])  # Failed Cut blocks the immediately dependent Paste.
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=paste-safe]')  # A later deliberate safe Paste still has the previous clipboard.
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Edit refused')")
            self.assertEqual([n['id'] for n in writes[-1]['clipboard']['beats'][0]['notes']], ['high', 'low'])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

            # Ctrl-click two strings in one beat selects both notes, not a
            # toggle that accidentally deselects the entire chord.
            page.click('.vt-tab-grid [data-note=high]')
            page.click('.vt-tab-grid [data-note=low]', modifiers=['Control'])
            page.click('[data-action=cut]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='chord').notes.length===0")
            chord = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'chord')
            self.assertEqual(chord['written']['value'], 4)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id==='chord').notes.length===2")

            page.click('.vt-tab-grid th [data-at="1/1"]')
            page.click('[data-action=cut]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats.some(b=>b.id==='rest')")
            positions = {b['id']: b['at'] for b in state.song['score']['patterns']['verse']['beats']}
            self.assertEqual(positions, {'chord': [0, 1], 'next': [1, 1], 'other': [2, 1], 'tail': [2, 1], 'rest_rest': [3, 1]})
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.id==='rest')")

            page.click('.vt-tab-grid th [data-at="0/1"]')
            page.focus('#tab-editor')
            page.keyboard.press('Control+r')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.some(b=>b.id==='copy_chord')")
            copied = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'copy_chord')
            self.assertEqual(copied['at'], [1, 1])
            self.assertEqual([n['id'] for n in copied['notes']], ['copy_high', 'copy_low'])
            self.assertEqual(page.input_value('[data-ui=at]'), '1')
            self.assertEqual(len(state.history), history + 1)
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.patterns.verse.beats.some(b=>b.id==='copy_chord')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

            page.click('.vt-tab-grid [data-note=tail-n]')
            page.click('[data-action=repeat]')
            self.settled(page, "SCORE.view.orders.length===2 && SCORE.view.order===1")
            self.assertEqual(page.input_value('[data-ui=at]'), '0')
            self.assertEqual(state.song['score']['patterns'][state.song['orders'][1]]['beats'][0]['notes'][0]['pitch'], 66)
            self.assertEqual(len(state.history), history + 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.orders.length===1")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

            page.evaluate("setCursor(0,0,0,0);scoreRefresh()")
            self.settled(page, "SCORE.view.order===0")
            page.click('.vt-tab-grid [data-note=high]')
            page.click('[data-action=play]')
            page.wait_for_function('LV.playing')
            page.wait_for_function("document.querySelector('[data-action=cut]').disabled && document.querySelector('[data-action=repeat]').disabled")
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/score_command' else None)
            page.evaluate("""() => {const root=document.getElementById('tab-editor');root.focus();
                for(const key of ['x','r'])root.dispatchEvent(new KeyboardEvent('keydown',{key,ctrlKey:true,bubbles:true,cancelable:true}))}""")
            page.evaluate('lvStop()')
            self.assertEqual(requests, [])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_tab_failed_copy_blocks_dependent_paste_keeps_previous_clipboard(self):
        with self.page(api.to_yaml(self.clipboard_workflow_song())) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="An0"]')
            page.click('.vt-tab-grid [data-note="An0"]')
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
            page.evaluate("async()=>{setCursor(1,0,0,0);await scoreRefresh()}")
            self.settled(page, 'SCORE.view.order===1')
            page.click('.vt-tab-grid [data-note="Bn0"]')
            page.click('.vt-tab-grid [data-note="Bn1"]', modifiers=['Control'])
            before = (folder / 'song.yaml').read_bytes()
            mutations = []
            page.on('request', lambda r: mutations.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/score' else None)
            with mock.patch.object(state,'score_clipboard',side_effect=ValueError('test copy refused')):
                page.evaluate("""() => {
                    const root=document.getElementById('tab-editor');root.focus();
                    for(const key of ['c','v'])root.dispatchEvent(new KeyboardEvent('keydown',{key,ctrlKey:true,bubbles:true}));
                }""")
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copy refused')")
            self.assertIn('test copy refused', page.inner_text('.vt-tab-status'))
            self.assertEqual(mutations, [])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # A later deliberate paste can still use the previous successful copy.
            page.click('.vt-tab-grid [data-note="Bn2"]')
            page.click('[data-action=delete-beat]')
            self.settled(page, "!SCORE.view.score.patterns.B.beats.some(b=>b.id==='B2')")
            page.click('[data-action=paste-safe]')
            self.settled(page, 'SCORE.view.score.patterns.B.beats.length===4')
            copied = next(b for b in state.song['score']['patterns']['B']['beats'] if b['at'] == [2,1])
            self.assertEqual(copied['notes'][0]['pitch'],64)
            self.assertTrue(copied['notes'][0]['id'].startswith('copy_An0'))

    def test_native_pattern_mixed_copy_paste_and_fractional_cut_undo(self):
        text = NATIVE_TRANSFORM_SONG.replace('orders: [verse, verse, verse]',
            "  blank: {rows: 48, data: ''}\norders: [verse, verse, verse, blank]"
        ).replace('order_ids: [pass-1, pass-2, pass-3]', 'order_ids: [pass-1, pass-2, pass-3, destination]')
        with self.page(text) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            source = json.loads(json.dumps(state.song['score']['patterns']['verse']))
            raw = state.pattern_rows(0, occurrence='pass-3')['rows']
            page.evaluate("tab('pattern');setCursor(2,3,0,0);showPattern(2)")
            page.wait_for_function("PAT.native && PAT.occurrence==='pass-3' && PAT.rows")
            page.evaluate("setEdit(true);setFocus('all');SEL={o:2,a:{row:3,ch:0,col:0},b:{row:7,ch:1,col:4}};renderPat()")
            page.click('[onclick="selCopy(false)"]')
            page.wait_for_function('!EDQ.n && CLIP?.native')
            clipboard = page.evaluate('CLIP.native')
            self.assertEqual({n['id'] for b in clipboard['score']['beats'] for n in b['notes']}, {'note-1', 'note-2'})
            self.assertTrue(clipboard['raw'])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate("SEL=null;setCursor(3,0,0,0);showPattern(3)")
            page.wait_for_function("PAT.native && PAT.occurrence==='destination' && PAT.rows")
            page.click('#sel-paste')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.kind==='note').length===2")
            self.assertIsNone(page.evaluate('EDQ.err'))
            copied = state.song['score']['patterns']['blank']['beats']
            self.assertEqual([b['at'] for b in copied], [[3, 52], [19, 52]])
            self.assertTrue(all(n['id'] not in {'note-1', 'note-2'} for b in copied for n in b['notes']))
            self.assertEqual(state.song['score']['patterns']['verse'], source)
            self.assertEqual(state.pattern_rows(0, occurrence='pass-3')['rows'], raw)
            destination = state.pattern_rows(1, occurrence='destination')['rows']
            self.assertEqual(destination[0][0], '... .. v17 V40')
            self.assertEqual(destination[4][1], 'C-5 01 v23 X80')
            self.assertEqual(page.evaluate('CLIP.native'), clipboard)
            pasted = (folder / 'song.yaml').read_bytes()
            # Occupied and unsupported paste modes must refuse without changing anything.
            for selector, overflow in [('#sel-paste', False), ('#sel-mix', False),
                                       ('#sel-push', False), ('#sel-flood', False), ('#sel-paste', True)]:
                page.evaluate('EDQ.err=null')
                if overflow:
                    page.check('#sel-over')
                page.click(selector)
                page.wait_for_function('!EDQ.n && !!EDQ.err')
                if selector != '#sel-paste' or overflow:
                    self.assertIn('not supported', page.evaluate('EDQ.err'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), pasted)
                self.assertEqual(page.evaluate('CLIP.native'), clipboard)
                if overflow:
                    page.uncheck('#sel-over')
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.length===0")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

            page.evaluate("setCursor(2,3,0,0);showPattern(2)")
            page.wait_for_function("PAT.occurrence==='pass-3' && PAT.score_positions?.length")
            page.click('#pat [data-score-id="pass-3/note-1"]')
            page.click('[onclick="selCopy(true)"]')
            page.wait_for_function("!EDQ.n && PAT.score_positions && !PAT.score_positions.some(p=>p.note==='note-1')")
            cut_clipboard = page.evaluate('CLIP.native')
            self.assertEqual(cut_clipboard['raw'], [])
            self.assertEqual(cut_clipboard['origin'], [48, 13])
            self.assertEqual(state.pattern_rows(0, occurrence='pass-3')['rows'], raw)
            page.evaluate("setCursor(3,[25,13],0,0,{row:[25,13]});showPattern(3)")
            page.wait_for_function("PAT.native && PAT.occurrence==='destination' && PAT.rows")
            with page.expect_response(lambda r: urlsplit(r.url).path == '/api/pattern_paste' and r.request.method == 'POST') as paste:
                page.click('#sel-paste')
            self.assertNotIn('error', paste.value.json(), paste.value.json())
            page.wait_for_function("revision=>!EDQ.n && PAT.score_positions && PAT.revision===revision", arg=state.text_sha())
            actual = page.evaluate("({order:PAT.order,occurrence:PAT.occurrence,positions:PAT.score_positions,cursor:CUR,error:EDQ.err})")
            self.assertEqual(len([p for p in actual['positions'] if p['kind'] == 'note']), 1, json.dumps(actual))
            self.assertEqual(state.song['score']['patterns']['blank']['beats'][0]['at'], [25, 156])
            self.assertEqual(page.evaluate('CLIP.native'), cut_clipboard)
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.length===0")
            page.click('#lv-undo')
            page.wait_for_function('!EDQ.n && S.redo===2')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # An external tie refuses cut and leaves the prior clipboard intact.
            page.evaluate("setCursor(1,0,0,0);showPattern(1)")
            page.wait_for_function("PAT.occurrence==='pass-2' && PAT.score_positions?.length")
            page.click('#pat [data-score-id="pass-2/note-0"]')
            page.evaluate('EDQ.err=null')
            page.click('[onclick="selCopy(true)"]')
            page.wait_for_function('!EDQ.n && !!EDQ.err')
            self.assertIn('tie', page.evaluate('EDQ.err'))
            self.assertEqual(page.evaluate('CLIP.native'), cut_clipboard)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_pattern_immediate_copy_paste_uses_new_clipboard(self):
        self.immediate_native_clipboard(False)

    def test_native_pattern_immediate_cut_paste_uses_new_clipboard(self):
        self.immediate_native_clipboard(True)

    def test_native_pattern_failed_cut_blocks_dependent_paste_keeps_clipboard(self):
        self.immediate_native_clipboard(True, fail=True)

    def test_native_phrase_capture_raw_alternative_audition_accept_and_undo(self):
        self.native_phrase_page(1)

    def test_native_untied_phrase_capture_raw_alternative_audition_accept_and_undo(self):
        self.native_phrase_page(2)

    def test_native_pattern_range_transforms_fractional_notes_preserve_other_fields(self):
        with self.page(NATIVE_TRANSFORM_SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            original = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))
            raw = state.pattern_rows(0, occurrence='pass-1')['rows']
            page.evaluate("tab('pattern');showPattern(0)")
            page.wait_for_function('PAT.native && PAT.rows && PAT.score_positions?.length')
            page.evaluate("setEdit(true);setFocus('all');SEL={o:0,a:{row:3,ch:0,col:0},b:{row:7,ch:0,col:0}};renderPat()")
            page.click('[onclick="selTranspose(1)"]')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.pitch===65).length===2")
            beats = state.song['score']['patterns']['verse']['beats']
            self.assertEqual([b['notes'][0]['pitch'] for b in beats], [64, 65, 65] + [64]*10)
            self.assertEqual([b for i, b in enumerate(beats) if i not in (1, 2)],
                             [b for i, b in enumerate(original) if i not in (1, 2)])
            self.assertEqual(state.pattern_rows(0, occurrence='pass-1')['rows'], raw)
            transposed = json.loads(json.dumps(beats))
            page.click('[onclick="selClear()"]')
            page.wait_for_function("!EDQ.n && PAT.score_positions && !PAT.score_positions.some(p=>['note-1','note-2'].includes(p.note))")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][1]['notes'], [])
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][2]['notes'], [])
            self.assertEqual(state.pattern_rows(0, occurrence='pass-1')['rows'], raw)
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.pitch===65).length===2")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'], transposed)
            page.fill('#sel-hum', '6')
            page.click('[onclick="selHumanize()"]')
            page.wait_for_function("!EDQ.n && PAT.score_positions?.filter(p=>p.volume!=null).length===2")
            beats = state.song['score']['patterns']['verse']['beats']
            for i in (1, 2):
                self.assertGreaterEqual(beats[i]['notes'][0]['volume'], 58)
                self.assertLessEqual(beats[i]['notes'][0]['volume'], 64)
            self.assertEqual([b for i, b in enumerate(beats) if i not in (1, 2)],
                             [b for i, b in enumerate(original) if i not in (1, 2)])
            self.assertEqual(state.pattern_rows(0, occurrence='pass-1')['rows'], raw)
            page.click('#lv-undo')
            page.wait_for_function("!EDQ.n && PAT.score_positions && !PAT.score_positions.some(p=>p.volume!=null)")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'], transposed)

    def test_native_clipboard_pastes_at_fractional_row(self):
        from tests.test_tablature import beat,note
        source=api.from_yaml(NATIVE_SONG);source['score']['ties']=[]
        source['score']['patterns']['verse']['beats']=[beat('beat-0',[0,1],[note('note-0',64,1,0)],32)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="note-0"]')
            page.click('.vt-tab-grid [data-note="note-0"]')
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied')")
            before=(folder/'song.yaml').read_bytes()
            page.evaluate("SCORE.editor.setSelection({order:0,occurrence:'pass-1',track:'guitar',at:[1,8],row:[3,2]})")
            page.click('[data-action=paste-safe]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===2")
            copied = next(b for b in state.song['score']['patterns']['verse']['beats'] if b['at'] == [1,8])
            self.assertNotEqual(copied['id'],'beat-0')
            self.assertNotEqual(copied['notes'][0]['id'],'note-0')
            self.assertEqual(copied['written']['value'],32)
            self.assertEqual(copied['notes'][0]['pitch'], 64)
            self.assertEqual([p['row'] for p in state.score_view()['positions']
                              if p['kind'] == 'note' and p['note'] == copied['notes'][0]['id']], [[3,2]] * 3)
            api.compile_song(folder/'song.yaml')
            page.evaluate('patUndo(false)');self.settled(page,'S.undo===0');self.assertEqual((folder/'song.yaml').read_bytes(),before)

    def test_cross_measure_rendered_selection_copy_paste_history_and_views(self):
        from vulturetracker.itreader import read_it
        source = self.four_bar_song()
        names = source['orders']
        for name in names[2:]:
            source['score']['patterns'][name]['beats'] = []
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function("window.tabRendered && tabRenderApi.boundsLookup?.isFinished")
            # Drag and Extend Right cross the same order boundary as Shift-click.
            start = self.tab_lane_point(page, 0, 3, 1)
            end = self.tab_lane_point(page, 1, 0, 1)
            page.mouse.move(start['x'], start['y']); page.mouse.down()
            page.mouse.move(end['x'], end['y'], steps=4); page.mouse.up()
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 2')")
            page.select_option('[data-ui=track]', 'guitar')
            self.assertEqual(page.locator('.vt-tab-selection').count(), 0)
            self.click_tab_lane(page, 0, 3, 1)
            page.click('[data-action=select-right]')
            self.settled(page, 'SCORE.view.order===1')
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 2')")
            self.click_tab_lane(page, 0, 3, 1)
            self.settled(page, 'SCORE.view.order===0')
            point = self.tab_lane_point(page, 1, 0, 1)
            page.keyboard.down('Shift'); page.mouse.click(point['x'], point['y']); page.keyboard.up('Shift')
            self.settled(page, 'SCORE.view.order===1')
            self.settled(page, "document.querySelectorAll('.vt-tab-selection').length>=2")
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 2')")
            with page.expect_response('**/api/score_command') as response:
                page.click('[data-action=delete-beat]')
            self.assertTrue(response.value.json().get('ok'), response.value.json())
            self.settled(page, 'S.undo===1')
            page.click('[data-action=undo]')
            self.settled(page, 'S.undo===0')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # Use the rendered blank destination bar, then its exact quarter position.
            self.click_tab_lane(page, 2, 0, 1)
            self.settled(page, 'SCORE.view.order===2')
            page.fill('[data-ui=at]', '3'); page.click('[data-action=go]')
            page.click('[data-action=select-none]')
            page.click('[data-action=paste-span]')
            self.settled(page, f"SCORE.view.score.patterns[{json.dumps(names[3])}].beats.length===1")
            saved = (folder / 'song.yaml').read_bytes()
            copied = [state.song['score']['patterns'][name]['beats'][0] for name in names[2:]]
            self.assertEqual([b['at'] for b in copied], [[3, 1], [0, 1]])
            module, _ = read_it(api.compile_song(folder / 'song.yaml')[0])
            for pi, row, b in zip((2, 3), (36, 0), copied):
                n = b['notes'][0]
                self.assertEqual(module.patterns[pi].rows[row][n['string'] - 1].note, n['pitch'])
            page.evaluate("tab('pattern');showPattern(3)")
            page.wait_for_function("PAT.order===3 && PAT.score_positions?.some(p=>p.kind==='note')")
            page.evaluate('rollToggle()')
            page.wait_for_selector('#roll [data-score-id]')
            self.assertEqual(page.locator('#roll [data-score-id]').count(), 1)
            page.click('#lv-undo')
            page.wait_for_function('!EDQ.n')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate("tab('tab')")
            self.settled(page, 'SCORE.view.order===2')
            # A range ending in an empty bar still edits its selected authored
            # source group, leaving the empty destination untouched.
            self.click_tab_lane(page, 1, 3, 1)
            point = self.tab_lane_point(page, 2, 0, 1)
            page.keyboard.down('Shift'); page.mouse.click(point['x'], point['y']); page.keyboard.up('Shift')
            self.settled(page, 'SCORE.view.order===2')
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 1')")
            page.click('[data-action=rest]')
            self.settled(page, "SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat3').notes.length===0")
            self.assertEqual(state.song['score']['patterns']['G']['beats'], [])
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat3').notes.length===1")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertFalse(errors, errors)

    def test_replacement_paste_controls_preserve_safe_paste_and_history(self):
        import copy
        from vulturetracker.itreader import read_it
        source = self.four_bar_song()
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            self.assertTrue(page.is_disabled('[data-action=paste-replace]'))
            self.click_tab_lane(page, 0, 0, 2)
            end = self.tab_lane_point(page, 1, 3, 3)
            page.keyboard.down('Shift'); page.mouse.click(end['x'], end['y']); page.keyboard.up('Shift')
            self.settled(page, 'SCORE.view.order===1')
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 8')")
            self.assertFalse(page.is_disabled('[data-action=paste-replace]'))
            self.click_tab_lane(page, 2, 0, 1)
            self.settled(page, 'SCORE.view.order===2')
            page.click('[data-action=paste-safe]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('empty destination span')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=paste-replace]')
            self.settled(page, "SCORE.view.score.patterns.G.beats.every(b=>b.id.startsWith('copy_'))")
            first = copy.deepcopy(state.song)
            compiled = read_it(api.compile_song(folder / 'song.yaml')[0])[0]
            for src, dst in (('C', 'G'), ('F', 'C2')):
                for left, right in zip(first['score']['patterns'][src]['beats'], first['score']['patterns'][dst]['beats']):
                    self.assertEqual(left['at'], right['at'])
                    self.assertEqual([n['pitch'] for n in left['notes']], [n['pitch'] for n in right['notes']])
            self.assertEqual(len([e for e in state.mod.native_score['plan']['events'] if e['type']=='note_on']), 16)
            self.assertEqual(sum(c.note is not None and c.note < 120 for p in compiled.patterns for row in p.rows for c in row), 16)
            page.click('[data-action=paste-replace]')
            old_ids = [b['id'] for b in first['score']['patterns']['G']['beats']]
            self.settled(page, f"SCORE.view.score.patterns.G.beats.every(b=>!{json.dumps(old_ids)}.includes(b.id))")
            page.evaluate("tab('pattern');showPattern(3)")
            page.wait_for_function("PAT.order===3 && PAT.score_positions?.some(p=>p.kind==='note')")
            page.evaluate('rollToggle()'); page.wait_for_selector('#roll [data-score-id]')
            page.select_option('#roll-scope', 'track')
            page.select_option('#roll-track', 'guitar')
            self.assertEqual(page.locator('#roll [data-score-id]').count(), 4)
            page.click('#lv-undo'); page.wait_for_function('!EDQ.n')
            self.assertEqual(state.song, first)
            page.click('#lv-undo'); page.wait_for_function('!EDQ.n')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertFalse(errors, errors)

    def test_cross_range_duration_voice_dots_tuplet_refresh_and_history(self):
        import copy
        source=self.four_bar_song()
        # Retained second voice has independent duration and routing.
        peer=copy.deepcopy(source['score']['patterns']['C']['beats'][0])
        peer.update(id='lower',voice=1,written=dict(value=1,dots=0,tuplet=[1,1]));peer['notes']=[dict(id='low',pitch=40,string=6,fret=0,velocity=95)]
        source['score']['patterns']['C']['beats'].append(peer)
        with self.muted_page(api.to_yaml(source),width=1920,height=1080) as (page,state,folder):
            original=(folder/'song.yaml').read_bytes();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]',state='attached');self.capture_engraving(page)
            page.select_option('[data-ui=track]','guitar');page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            self.click_tab_lane(page,0,0,2);self.settled(page,'SCORE.view.order===0')
            page.keyboard.down('Shift')
            try:self.click_tab_lane(page,1,3,3)
            finally:page.keyboard.up('Shift')
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===9")
            self.assertIn('voice 1',page.inner_text('[data-ui=range-duration]'))
            # Ordinary lack of room is a logged no-op; diagnostics still include the user's control and selection.
            with self.assertLogs(gui._log,level='INFO') as logged, page.expect_request('**/api/score_command') as request:
                page.click('[data-action=longer]')
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('unchanged')")
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('unchanged')")
            self.settled(page,'!EDQ.n&&!SCORE.fetching')
            sent=request.value.post_data_json
            self.assertEqual(sent['ui_context']['action'],'longer')
            self.assertFalse(sent['ui_context']['fit'])
            self.assertEqual(sent['ui_context']['written']['value'],4)
            self.assertEqual(sent['written']['value'],2)
            event=next(json.loads(r.getMessage().removeprefix('TAB edit ')) for r in logged.records
                       if r.getMessage().startswith('TAB edit '))
            self.assertEqual(event['outcome'],'noop')
            self.assertEqual(event['ui_context'],sent['ui_context'])
            self.assertEqual(event['song'],str(folder/'song.yaml'))
            self.assertEqual(event['selected_total'],9)
            self.assertEqual(event['before_revision'],event['after_revision'])
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            self.assertEqual(len(state.history),0)
            def changed(value,dots=0,n=1,d=1):
                self.settled(page,f"['C','F'].every(p=>SCORE.view.score.patterns[p].beats.filter(b=>b.voice===0&&b.notes.length).every(b=>b.written.value==={value}&&b.written.dots==={dots}&&b.written.tuplet[0]==={n}&&b.written.tuplet[1]==={d}))")
                self.assertEqual(next(b for b in state.song['score']['patterns']['C']['beats'] if b['id']=='lower'),peer)
            page.locator('#tab-editor').focus()
            with page.expect_request('**/api/score_command') as request:
                page.keyboard.press('-')
            changed(8)
            self.assertEqual(request.value.post_data_json['ui_context']['action'],'shorter')
            self.assertEqual(request.value.post_data_json['written']['value'],8)
            page.evaluate("async()=>{SCORE.key=null;await scoreRefresh()}")
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===17")
            saved=(folder/'song.yaml').read_bytes();count=len(state.history)
            page.click('[data-action=duration]');self.settled(page,'!EDQ.n&&!SCORE.fetching')
            self.assertEqual((folder/'song.yaml').read_bytes(),saved);self.assertEqual(len(state.history),count)
            page.click('[data-action=longer]');changed(4)
            page.click('[data-action=shorter]');changed(8)
            page.select_option('[data-ui=dots]','1');page.click('[data-action=duration]');changed(8,1)
            page.fill('[data-ui=tuple-n]','3');page.fill('[data-ui=tuple-d]','2')
            page.click('[data-action=duration]');changed(8,1,3,2)
            # +/- clear dots, retain tuplet and apply caret-chosen spelling to every selected active beat.
            page.click('[data-action=longer]');changed(4,0,3,2)
            page.locator('#tab-editor').focus();page.keyboard.press('/')
            changed(4)
            page.check('[data-ui=fit]');saved=(folder/'song.yaml').read_bytes();count=len(state.history)
            page.click('[data-action=longer]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('unchanged')")
            self.assertEqual((folder/'song.yaml').read_bytes(),saved);self.assertEqual(len(state.history),count)
            for _ in range(count):
                page.click('[data-action=undo]');page.wait_for_function('!EDQ.n&&!SCORE.fetching')
            self.assertEqual((folder/'song.yaml').read_bytes(),original);self.assertFalse(errors,errors)

    def test_cross_range_expression_mixed_set_clear_and_history(self):
        source=self.four_bar_song()
        source['module']['tempo']=120  # Palm-mute's native cap lands exactly on this IT tick grid.
        source['score']['patterns']['C']['beats'][0]['notes'][0].update(velocity=63,accent=True)
        source['score']['patterns']['F']['beats'][1]['notes'][0].pop('velocity',None)
        with self.muted_page(api.to_yaml(source),width=1920,height=1080) as (page,state,folder):
            original=(folder/'song.yaml').read_bytes();errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]',state='attached');self.capture_engraving(page)
            page.select_option('[data-ui=track]','guitar')
            page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            self.click_tab_lane(page,0,0,2);page.keyboard.down('Shift')
            try:self.click_tab_lane(page,1,3,3)
            finally:page.keyboard.up('Shift')
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===8")
            self.assertEqual(page.get_attribute('[data-ui=velocity]','placeholder'),'mixed')
            self.assertIn('accent',page.inner_text('[data-ui=range-expression-info]'))
            self.assertEqual(page.get_attribute('[data-action=accent]','aria-pressed'),'mixed')
            page.locator('#tab-editor').focus();page.keyboard.press('Control+c')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 8')")
            page.click('[data-action=ghost]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('requires explicit')")
            self.assertEqual((folder/'song.yaml').read_bytes(),original);self.assertEqual(len(state.history),0)
            page.select_option('[data-ui=dynamics]','63');page.click('[data-action=velocity]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>n.velocity===63))")
            page.click('[data-action=ghost]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>n.ghost))")
            self.assertEqual(page.get_attribute('[data-action=accent]','aria-pressed'),'false')
            page.evaluate("async()=>{SCORE.key=null;await scoreRefresh()}")
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===8")
            saved=(folder/'song.yaml').read_bytes();count=len(state.history)
            page.click('[data-action=ghost]');self.settled(page,'!EDQ.n&&!SCORE.fetching')
            self.assertEqual((folder/'song.yaml').read_bytes(),saved);self.assertEqual(len(state.history),count)
            page.click('[data-action=staccato]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>n.staccato))")
            page.click('[data-action=palm-mute]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>n.palm_mute&&!n.staccato))")
            page.select_option('[data-ui=range-articulation]','clear')
            self.assertTrue(page.get_attribute('[data-action=ghost]','title').startswith('Clear'))
            page.click('[data-action=ghost]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>!n.ghost))")
            page.click('[data-action=palm-mute]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>!n.palm_mute))")
            # Exact custom velocity, including silent attacks, uses the same range path.
            page.fill('[data-ui=velocity]','0');page.click('[data-action=velocity]')
            self.settled(page,"SCORE.view.score.patterns.F.beats.every(b=>b.notes.every(n=>n.velocity===0))")
            self.assertEqual(state.song['score']['patterns']['G'],source['score']['patterns']['G'])
            for _ in range(7):
                revision=page.evaluate('SCORE.view.revision');page.click('[data-action=undo]')
                self.settled(page,'SCORE.view.revision!=='+json.dumps(revision))
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            # Range expression never replaces the copied payload, including failed commands.
            self.click_tab_lane(page,2,0,1)
            self.settled(page,'SCORE.view.order===2&&SCORE.view.revision==='+json.dumps(state.text_sha()))
            page.click('[data-action=paste-replace]')
            self.settled(page,"SCORE.view.score.patterns.C2.beats.every(b=>b.id.startsWith('copy_'))")
            pasted=state.song['score']['patterns']['G']['beats'][0]['notes'][0]
            self.assertEqual(pasted['velocity'],63);self.assertTrue(pasted['accent'])
            page.click('[data-action=undo]');page.wait_for_function('!EDQ.n&&!SCORE.fetching')
            self.assertEqual((folder/'song.yaml').read_bytes(),original);self.assertFalse(errors,errors)

    def test_cross_range_pitch_controls_refresh_undo_and_tracker(self):
        import copy
        from vulturetracker.itreader import read_it
        source=self.four_bar_song()
        with self.muted_page(api.to_yaml(source),width=1920,height=1080) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            original=(folder/'song.yaml').read_bytes();errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]',state='attached');self.capture_engraving(page)
            page.select_option('[data-ui=track]','guitar')
            page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            self.click_tab_lane(page,0,0,1);page.keyboard.down('Shift')
            try:self.click_tab_lane(page,1,3,1)
            finally:page.keyboard.up('Shift')
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===8")
            page.locator('#tab-editor').focus();page.keyboard.press('Shift+ArrowRight')
            self.settled(page,"SCORE.view.score.patterns.C.beats[0].notes[0].pitch===61")
            page.evaluate("async()=>{SCORE.key=null;await scoreRefresh()}")
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===8")
            page.keyboard.press('Shift+ArrowLeft')
            self.settled(page,"SCORE.view.score.patterns.C.beats[0].notes[0].pitch===60")
            page.click('[data-action=transpose]')
            self.assertEqual(page.input_value('[data-ui=transpose-scope]'),'selection')
            self.assertTrue(page.is_disabled('[data-ui=transpose-all]'))
            self.assertFalse(page.is_checked('[data-ui=transpose-all]'))
            page.select_option('[data-ui=transpose-scope]','track')
            self.assertTrue(page.is_checked('[data-ui=transpose-all]'));self.assertFalse(page.is_disabled('[data-ui=transpose-all]'))
            page.select_option('[data-ui=transpose-scope]','selection')
            page.fill('[data-ui=transpose-semitones]','2');page.click('.vt-tab-transpose button[type=submit]')
            self.settled(page,"SCORE.view.score.patterns.F.beats[0].notes[0].pitch===55")
            page.click('[data-action=close-transpose]')
            pitched=(folder/'song.yaml').read_bytes();plan=copy.deepcopy(state.mod.native_score['plan']['events'])
            it=api.compile_song(folder/'song.yaml')[0]
            page.click('[data-action=string-down]')
            self.settled(page,"SCORE.view.score.patterns.C.beats[0].notes[0].string===3")
            page.evaluate("async()=>{SCORE.key=null;await scoreRefresh()}")
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===8")
            self.assertEqual(state.mod.native_score['plan']['events'],plan)
            self.assertEqual(api.compile_song(folder/'song.yaml')[0],it)
            self.assertEqual(state.song['score']['patterns']['G'],source['score']['patterns']['G'])
            page.click('[data-action=string-up]')
            self.settled(page,"SCORE.view.score.patterns.C.beats[0].notes[0].string===2")
            self.assertEqual(api.compile_song(folder/'song.yaml')[0],it)
            compiled=read_it(it)[0]
            self.assertEqual([c.note for row in compiled.patterns[0].rows for c in row if c.note is not None and c.note<120],[62,66,69,66])
            page.evaluate("setCursor(1,0,0,0);tab('pattern');showPattern(1)")
            page.wait_for_function("PAT.order===1&&PAT.score_positions?.some(p=>p.kind==='note')")
            page.evaluate('rollToggle()');page.select_option('#roll-scope','track');page.select_option('#roll-track','guitar')
            page.wait_for_function("document.querySelectorAll('#roll .rnote[data-score-id]').length===4")
            for _ in range(5):
                page.click('#lv-undo');page.wait_for_function('!EDQ.n&&!SCORE.fetching')
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            self.assertEqual(errors,[])

    def test_cross_cut_repeat_clipboard_failure_history_and_roll(self):
        from vulturetracker.itreader import read_it
        source = self.four_bar_song()
        # A partial tie is supported; an approved destination provides the real Cut refusal.
        n = source['score']['patterns']['C']['beats'][2]['notes'][0]
        n.update(pitch=64, string=1, fret=0)
        source['score']['ties'] = [{'from': dict(occurrence='bar1', note='note1'),
                                   'to': dict(occurrence='bar1', note='note2')}]
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            original = (folder/'song.yaml').read_bytes()
            errors=[]; page.on('pageerror',lambda e:errors.append(str(e)))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]',state='attached'); self.capture_engraving(page)
            page.select_option('[data-ui=track]','guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            def select(firstbar,firstbeat,lastbar,lastbeat):
                self.click_tab_lane(page,firstbar,firstbeat,1)
                self.settled(page,f'SCORE.view.order==={firstbar} && tabRenderApi.boundsLookup?.isFinished')
                end=self.tab_lane_point(page,lastbar,lastbeat,1)
                page.keyboard.down('Shift');page.mouse.click(end['x'],end['y']);page.keyboard.up('Shift')
                self.settled(page,f'SCORE.view.order==={lastbar}')
                self.settled(page,f'document.querySelectorAll(".vt-tab-selection").length==={(lastbar-firstbar)*4+lastbeat-firstbeat+1}')
            self.click_tab_lane(page,0,0,2); page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 1')")
            page.evaluate("tab('song')")
            page.locator('span[title="approved: an agent\'s tools leave this pattern alone"]').nth(1).click()
            self.settled(page,"S.marks.patterns.F?.approved")
            protected=(folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab')");self.settled(page,'tabRenderApi.boundsLookup?.isFinished')
            select(0,2,1,0)
            page.locator('#tab-editor').focus(); page.keyboard.press('Control+x')
            self.settled(page,"document.querySelector('.vt-tab-status').textContent.includes('approved')")
            self.assertEqual((folder/'song.yaml').read_bytes(),protected)
            page.click('[data-action=undo]');self.settled(page,"!S.marks.patterns.F?.approved")
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            # A failed Cut must keep the previous one-beat clipboard, not the failed range.
            self.click_tab_lane(page,2,0,1); self.settled(page,'SCORE.view.order===2')
            page.click('[data-action=paste-replace]')
            self.settled(page,"SCORE.view.score.patterns.G.beats.some(b=>b.id==='copy_beat0')")
            pasted=next(b for b in state.song['score']['patterns']['G']['beats'] if b['id']=='copy_beat0')
            self.assertEqual(pasted['notes'][0]['pitch'],60)
            page.click('[data-action=undo]'); self.settled(page,"!SCORE.view.score.patterns.G.beats.some(b=>b.id==='copy_beat0')")
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            select(0,0,1,3)
            page.locator('#tab-editor').focus();page.keyboard.press('Control+x')
            self.settled(page,"SCORE.view.score.patterns.C.beats.every(b=>!b.notes.length)&&SCORE.view.score.patterns.F.beats.every(b=>!b.notes.length)")
            self.assertEqual(state.song['score']['ties'],[])
            self.click_tab_lane(page,2,0,1); self.settled(page,'SCORE.view.order===2')
            page.click('[data-action=paste-replace]')
            self.settled(page,"SCORE.view.score.patterns.C2.beats.every(b=>b.id.startsWith('copy_'))")
            self.assertEqual(len(state.song['score']['ties']),1)
            for _ in range(2):
                page.click('[data-action=undo]'); page.wait_for_function('!EDQ.n&&!SCORE.fetching')
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            select(0,0,1,3)
            page.locator('#tab-editor').focus();page.keyboard.press('Control+r')
            self.settled(page,"SCORE.view.order===2&&SCORE.view.score.patterns.C2.beats.every(b=>b.id.startsWith('copy_'))")
            page.evaluate("async()=>{SCORE.key=null;await scoreRefresh()}")
            page.wait_for_function('tabRenderApi.boundsLookup?.isFinished')
            self.settled(page,"document.querySelectorAll('.vt-tab-selection').length===8")
            self.assertEqual(sorted(page.locator('.vt-tab-selection').evaluate_all('els=>els.map(e=>e.dataset.occurrence)')),
                             ['bar3']*4+['bar4']*4)
            saved=(folder/'song.yaml').read_bytes()
            page.keyboard.press('Control+r')
            self.settled(page,'SCORE.view.orders.length===6')
            page.click('[data-action=undo]');self.settled(page,'SCORE.view.orders.length===4')
            self.assertEqual((folder/'song.yaml').read_bytes(),saved)
            compiled=read_it(api.compile_song(folder/'song.yaml')[0])[0]
            self.assertEqual(sum(c.note is not None and c.note<120 for p in compiled.patterns for row in p.rows for c in row),14)
            page.evaluate("tab('pattern');showPattern(3)")
            page.wait_for_function("PAT.order===3&&PAT.score_positions?.some(p=>p.kind==='note')")
            page.evaluate('rollToggle()');page.select_option('#roll-scope','track');page.select_option('#roll-track','guitar')
            self.assertEqual(page.locator('#roll .rnote[data-score-id]').count(),4)
            page.click('#lv-undo');page.wait_for_function('!EDQ.n')
            self.assertEqual((folder/'song.yaml').read_bytes(),original)
            self.assertFalse(errors,errors)

    def test_copy_chord_and_selected_beats_paste_fresh_ids_and_undo(self):
        with self.page(SONG.replace('rows: 25', 'rows: 49')) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-string="2"][data-at="0/1"]')
            page.keyboard.type('1')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.length === 2")
            original = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))
            page.click('.vt-tab-grid [data-note="note-a"]')
            page.click('.vt-tab-grid [data-note="note-b"]', modifiers=['Control'])
            # The clicked strings' notes are shown selected; Copy still takes their whole beats.
            self.assertEqual(page.locator('.vt-tab-grid .copy-selected').count(), 2)
            page.keyboard.press('Control+c')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('Copied 2 beats')")
            page.fill('[data-ui=at]', '2')
            page.click('[data-action=go]')
            page.click('[data-action=select-none]')
            page.click('[data-action=paste-safe]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length === 4")
            pasted = state.song['score']['patterns']['verse']['beats']
            self.assertEqual(pasted[:2], original)
            self.assertEqual([b['at'] for b in pasted[2:]], [[2, 1], [3, 1]])
            self.assertEqual([len(b['notes']) for b in pasted[2:]], [2, 1])
            self.assertEqual(len({b['id'] for b in pasted}), 4)
            self.assertEqual(len({n['id'] for b in pasted for n in b['notes']}), 6)
            for source, copied in zip(original, pasted[2:]):
                self.assertEqual(copied['written'], source['written'])
                self.assertEqual([{k: v for k, v in n.items() if k != 'id'} for n in copied['notes']],
                                 [{k: v for k, v in n.items() if k != 'id'} for n in source['notes']])
            self.assertIn('D07', state.pattern_rows(0, occurrence='occ-verse')['rows'][0][0])   # the view needs a played occurrence
            self.assertNotIn('D07', state.pattern_rows(0, occurrence='occ-verse')['rows'][24][0])
            page.keyboard.press('Control+z')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length === 2")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'], original)


@page_fixture.skip_without_playwright
class TestCompleteSongClipboardPage(TablaturePageBase, unittest.TestCase):
    """Copy/Paste controls retain a portable phrase across track and song changes."""

    def run_portable_edits(self, page, song_path, dest_path):
        original, destination_original = song_path.read_bytes(), dest_path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(error.stack or str(error)))
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('[data-ui=track]', state='attached')
        self.capture_engraving(page)

        def prepare(track):
            page.select_option('[data-ui=track]', track)
            if page.locator('.vt-tab-inspector').get_attribute('open') is None:
                page.locator('.vt-tab-inspector > summary').click()
            self.settled(page, 'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')

        def paste(track, path, expected):
            prepare(track)
            self.click_tab_lane(page, 0, 0, 2)
            self.settled(page, 'SCORE.view.order===0')
            before_revision = page.evaluate('SCORE.view.revision')
            with page.expect_response('**/api/score') as response:
                page.click('[data-action=paste-span]')
            result = response.value.json()
            self.assertTrue(result.get('ok'), result)
            self.assertEqual(result['selection']['track'], track)
            self.assertEqual(len(result['selection']['range']), 4)
            self.settled(page, 'SCORE.view.revision===' + json.dumps(result['revision']))
            self.assertIn('Pasted phrase selected', page.inner_text('.vt-tab-status'))
            self.assertGreater(page.locator('.vt-tab-selection').count(), 15)
            current = api.from_yaml(path.read_text(encoding='utf-8'))
            beats = [b for p in current['score']['patterns'].values() for b in p['beats'] if b['track'] == track]
            self.assertEqual({b['voice'] for b in beats}, {0, 1})
            self.assertEqual(len(beats), 19)
            self.assertTrue(all('instrument' not in n and 'channel' not in n for b in beats for n in b['notes']))
            self.assertEqual(current['score']['tracks'][track]['instrument'], expected)
            saved = path.read_bytes()
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.revision===' + json.dumps(before_revision))
            page.click('[data-action=redo]')
            self.settled(page, 'SCORE.view.revision===' + json.dumps(result['revision']))
            self.assertEqual(path.read_bytes(), saved)
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.revision===' + json.dumps(before_revision))

        prepare('guitar')
        self.click_tab_lane(page, 0, 0, 2)
        page.keyboard.down('Shift')
        try:
            self.click_tab_lane(page, 3, 3, 2)
        finally:
            page.keyboard.up('Shift')
        self.settled(page, 'SCORE.view.order===3&&document.querySelectorAll(".vt-tab-selection").length>15')
        page.click('[data-action=copy]')
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 19')")
        paste('reply', song_path, 2)
        self.assertEqual(song_path.read_bytes(), original)
        # Open song is a navigation boundary; the user's next edit is still the real Paste control.
        page.evaluate('async path=>{await openSong(path)}', str(dest_path))
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_function("SCORE.view?.score?.tracks?.part")
        self.assertFalse(page.is_disabled('[data-action=paste]'))
        paste('part', dest_path, 7)
        self.assertEqual(dest_path.read_bytes(), destination_original)
        self.assertEqual(song_path.read_bytes(), original)
        page.evaluate('async path=>{await openSong(path)}', str(song_path))
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_function("SCORE.view?.score?.tracks?.guitar")
        prepare('guitar')
        self.assertFalse(errors, errors)

    def test_cross_track_and_cross_song_real_copy_paste_and_history(self):
        from tests.test_tablature_sync import TestCompleteSongClipboardState
        source, destination = TestCompleteSongClipboardState.song_pair()
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            dest = folder / 'destination.yaml'
            dest.write_text(api.to_yaml(destination), encoding='utf-8', newline='\n')
            self.run_portable_edits(page, folder / 'song.yaml', dest)


@page_fixture.skip_without_playwright
class TestCompleteSongArrangementPage(TablaturePageBase, unittest.TestCase):
    """Whole-song measure operations through the same controls shipped in the package."""

    def prepare(self, page):
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('[data-ui=track]', state='attached')
        self.capture_engraving(page)
        page.select_option('[data-ui=track]', 'guitar')
        if page.locator('.vt-tab-inspector').get_attribute('open') is None:
            page.locator('.vt-tab-inspector > summary').click()
        self.rendered(page)

    def rendered(self, page):
        self.settled(page, 'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')

    def command(self, page, selector, endpoint='score_command'):
        with page.expect_response('**/api/' + endpoint) as response:
            page.click(selector)
        result = response.value.json()
        self.assertTrue(result.get('ok'), result)
        self.settled(page, 'SCORE.view.revision===' + json.dumps(result['revision']))
        self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
        return result

    def restore(self, page, path, snapshot):
        page.click('[data-action=undo]')
        self.settled(page, 'SCORE.view.revision===' + json.dumps(snapshot[1]))
        self.assertEqual(path.read_bytes(), snapshot[0])
        self.rendered(page)

    def run_arrangement_edits(self, page, song_path):
        original = song_path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(error.stack or str(error)))
        self.prepare(page)
        self.assertEqual(page.evaluate('SCORE.view.orders.length'), 4)
        self.assertEqual(page.evaluate('Object.keys(SCORE.view.score.tracks).length'), 4)
        snapshots = [(original, page.evaluate('SCORE.view.revision'))]
        self.click_tab_lane(page, 0, 0, 2)
        self.settled(page, 'SCORE.view.order===0')
        self.open_panel(page, 'measures')
        first = page.evaluate('SCORE.view.score.measures[0].id')
        page.select_option('[data-ui=measure]', first)
        page.fill('[data-ui=marker-title]', 'Whole song theme')
        page.fill('[data-ui=marker-color]', '#2f84aa')
        page.check('[data-ui=measure-repeat-open]')
        page.fill('[data-ui=measure-repeat-close]', '1')
        result = self.command(page, '.vt-tab-measures button[type=submit]', endpoint='score')
        snapshots.append((song_path.read_bytes(), result['revision']))
        page.fill('[data-ui=ops-from]', '1'); page.fill('[data-ui=ops-to]', '4')
        page.check('[data-ui=ops-all]'); page.check('[data-ui=ops-headers]'); page.check('[data-ui=ops-markers]')
        with page.expect_response('**/api/measure_copy') as response:
            page.click('[data-action=measure-copy]')
        copied = response.value.json()
        self.assertIn('segment', copied, copied)
        self.assertEqual(copied['segment']['tracks'], ['guitar', 'guitar2', 'bass', 'drums'])
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied measures')")
        self.assertEqual(page.locator('[data-ui=ops-track-map] select').count(), 4)
        self.assertTrue(page.is_checked('[data-ui=ops-markers]'))
        self.assertTrue(page.is_checked('[data-ui=ops-headers]'))
        page.fill('[data-ui=ops-from]', '5'); page.fill('[data-ui=ops-count]', '7')
        result = self.command(page, '[data-action=measure-paste-insert]')
        snapshots.append((song_path.read_bytes(), result['revision']))
        self.assertEqual(page.evaluate('SCORE.view.orders.length'), 32)
        source = api.from_yaml(song_path.read_text(encoding='utf-8'))
        measures = source['score']['measures']
        self.assertEqual(len(measures), 32)
        for header in measures[::4]:
            self.assertEqual(header['marker'], dict(title='Whole song theme', color='#2f84aa'))
            self.assertTrue(header['repeat_open'])
            self.assertEqual(header['repeat_close'], 1)
        for name in source['orders']:
            self.assertEqual({b['track'] for b in source['score']['patterns'][name]['beats']},
                             {'guitar', 'guitar2', 'bass', 'drums'})
        self.assertIn('Pasted 28 measures', page.inner_text('.vt-tab-status'))
        page.click('[data-action=close-measures]')
        self.restore(page, song_path, snapshots[-2])
        page.click('[data-action=redo]')
        self.settled(page, 'SCORE.view.revision===' + json.dumps(snapshots[-1][1]))
        self.assertEqual(song_path.read_bytes(), snapshots[-1][0])
        self.restore(page, song_path, snapshots[-2])
        self.restore(page, song_path, snapshots[0])

        # Custom movement is exact in native time and leaves every other instrument untouched.
        self.click_tab_lane(page, 0, 0, 2)
        self.settled(page, 'SCORE.view.order===0')
        before = api.from_yaml(original.decode('utf-8'))
        page.fill('[data-ui=move-amount]', '1/3')
        self.command(page, '[data-action=move-beats-right]')
        moved = api.from_yaml(song_path.read_text(encoding='utf-8'))
        first_pattern = moved['score']['patterns'][moved['orders'][0]]
        self.assertEqual(min(Fraction(*b['at']) for b in first_pattern['beats'] if b['track'] == 'guitar'), Fraction(1, 3))
        for name in before['orders']:
            self.assertEqual([b for b in before['score']['patterns'][name]['beats'] if b['track'] != 'guitar'],
                             [b for b in moved['score']['patterns'][name]['beats'] if b['track'] != 'guitar'])
        self.assertEqual(page.input_value('[data-ui=move-amount]'), '1/3')
        self.restore(page, song_path, snapshots[0])
        page.fill('[data-ui=move-amount]', '')
        self.assertFalse(errors, errors)
        self.assertEqual(song_path.read_bytes(), original)
        print('complete-song arrangement: 32 four-track bars; copied headers/markers; exact custom move and Undo/Redo')

    @staticmethod
    def source():
        from tests.test_tablature_sync import complete_song_seed
        source = complete_song_seed()
        for sample in source['samples'].values():
            sample['file'] = 'a.wav'
        return source

    def test_32_bar_four_track_headers_markers_custom_move_and_history(self):
        with self.muted_page(api.to_yaml(self.source()), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.run_arrangement_edits(page, folder / 'song.yaml')

    def test_make_passage_unique_preserves_occurrences_ties_and_exact_undo(self):
        source = self.source()
        unused = source['orders'][-1]
        source['orders'][-1] = source['orders'][0]
        source['patterns'].pop(unused)
        source['score']['patterns'].pop(unused)
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            path = folder / 'song.yaml'
            original = path.read_bytes()
            self.prepare(page)
            revision = page.evaluate('SCORE.view.revision')
            self.open_panel(page, 'measures')
            page.fill('[data-ui=ops-from]', '4'); page.fill('[data-ui=ops-to]', '4')
            self.command(page, '[data-action=measure-unique]')
            after = api.from_yaml(path.read_text(encoding='utf-8'))
            name = after['orders'][-1]
            self.assertNotEqual(name, source['orders'][0])
            self.assertEqual(after['score']['patterns'][name], source['score']['patterns'][source['orders'][0]])
            self.assertEqual(after['score']['order_ids'], source['score']['order_ids'])
            self.assertEqual(after['score']['ties'], source['score']['ties'])
            self.assertIn('Made 1 measure independent', page.inner_text('.vt-tab-status'))
            page.click('[data-action=close-measures]')
            self.restore(page, path, (original, revision))


if __name__ == '__main__':
    unittest.main()
