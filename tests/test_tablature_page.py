"""Native TAB on a disposable real app song; run under the browser resource lease.

These tests exercise the renderer and shared server/history path. The UI worker
authors them; the integration lead owns browser execution and visual acceptance.
"""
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
class TestTablaturePage(TablaturePageBase, unittest.TestCase):
    def test_tuxguitar_view_preset_preserves_pitch_and_history(self):
        with self.muted_page(api.to_yaml(self.score_view_song()), compact=True, width=1920, height=1040) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            history = list(state.history)
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score svg')
            self.capture_engraving(page)
            page.click('[data-ui=view-tuxguitar]')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-layout'), 'horizontal')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-tracks'), 'guitar,guitar2,bass,drums')
            self.assertFalse(page.is_checked('[data-ui=view-dynamics]'))
            self.assertEqual(page.input_value('[data-ui=view-pitch]'), 'tuxguitar')
            self.assertEqual(page.evaluate('tabRendered.tracks.map(t=>t.staves[0].displayTranspositionPitch)'), [-12, -12, -12, 0])
            self.assertFalse(page.evaluate('tabRenderApi.settings.notation.elements.get(alphaTab.NotationElement.EffectDynamics)'))
            pitches_js = 'tabRendered.tracks.flatMap(t=>t.staves.flatMap(s=>s.bars.flatMap(b=>b.voices.flatMap(v=>v.beats.flatMap(b=>b.notes.map(n=>n.realValue))))))'
            pitches = page.evaluate(pitches_js)
            before = page.evaluate('window.tabRenderCount')
            page.select_option('[data-ui=view-pitch]', 'concert')
            page.wait_for_function('n=>tabRenderCount>n && tabRenderApi.boundsLookup?.isFinished', arg=before)
            self.assertEqual(page.evaluate(pitches_js), pitches)
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            self.assertEqual(list(state.history), history)
            page.reload()
            page.wait_for_function('S&&!S.rendering')
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score svg')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-layout'), 'horizontal')
            self.assertFalse(page.is_checked('[data-ui=view-dynamics]'))

    def test_clean_score_default_and_explicit_saved_preferences(self):
        with self.muted_page(api.to_yaml(self.score_view_song()), compact=True, score_view=None,
                             width=1920, height=1040) as (page, state, folder):
            original = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-score svg')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-layout'), 'horizontal')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-scale'), '80')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-tracks'), 'guitar,guitar2,bass,drums')
            self.assertFalse(page.is_checked('[data-ui=view-dynamics]'))
            self.assertEqual(page.input_value('[data-ui=view-pitch]'), 'tuxguitar')
            self.capture_engraving(page)
            page.locator('.vt-tab-view > summary').click()
            page.select_option('[data-ui=view-pitch]', 'concert')
            page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            pitches = page.evaluate('tabRendered.tracks.flatMap(t=>t.staves.flatMap(s=>s.bars.flatMap(b=>b.voices.flatMap(v=>v.beats.flatMap(b=>b.notes.map(n=>n.realValue))))))')
            page.click('[data-ui=view-tuxguitar]')
            page.wait_for_function('tabRendered.tracks[0].staves[0].displayTranspositionPitch===-12&&tabRenderApi.boundsLookup?.isFinished')
            self.assertEqual(page.evaluate('tabRendered.tracks.flatMap(t=>t.staves.flatMap(s=>s.bars.flatMap(b=>b.voices.flatMap(v=>v.beats.flatMap(b=>b.notes.map(n=>n.realValue))))))'), pitches)
            self.assertFalse(page.evaluate('tabRenderApi.settings.notation.elements.get(alphaTab.NotationElement.EffectDynamics)'))
            page.select_option('[data-ui=view-layout]', 'page')
            page.uncheck('[data-ui=view-multitrack]')
            page.check('[data-ui=view-dynamics]')
            page.select_option('[data-ui=view-pitch]', 'concert')
            page.reload(); page.wait_for_function('S&&!S.rendering')
            page.evaluate("tab('tab')"); page.wait_for_selector('.vt-tab-score svg')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-layout'), 'page')
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-tracks'), 'guitar')
            self.assertTrue(page.is_checked('[data-ui=view-dynamics]'))
            self.assertEqual(page.input_value('[data-ui=view-pitch]'), 'concert')
            self.assertEqual((folder/'song.yaml').read_bytes(), original)
            self.assertEqual(list(state.history), [])

    def test_owner_fixes_play_button_tab_playhead_panels_and_setup_label(self):
        with self.muted_page(NATIVE_SONG, compact=True) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            page.evaluate("tab('tab')")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            # (1) Space plays through the live engine; the main button must show pause, then play again.
            page.locator('#tab-editor').focus()
            page.keyboard.press(' ')
            page.wait_for_function('LV.playing')
            page.wait_for_function("document.getElementById('playbtn').textContent==='❚❚'", timeout=3000)
            page.evaluate('lvStop()')
            page.wait_for_function("document.getElementById('playbtn').textContent==='▶'", timeout=3000)
            # (2) The playhead marker spans the TAB staff as well as standard notation. The page's follow tick
            # would replace a hand-set playhead with the stopped transport's, so it is paused here.
            page.evaluate('followScorePlayhead=()=>{}')
            page.evaluate("SCORE.editor.setPlayhead({o:0,row:12})")
            page.wait_for_selector('.vt-tab-playhead:not([hidden])')
            span = page.evaluate("""() => {
                const el=document.querySelector('.vt-tab-playhead'),beat=tabRendered.tracks[0].staves[0].bars[0].voices[0].beats.find(b=>b.notes.length);
                const all=tabRenderApi.boundsLookup.findBeats(beat),tab=all.at(-1).barBounds.visualBounds,score=all[0].barBounds.visualBounds;
                return {top:parseFloat(el.style.top),bottom:parseFloat(el.style.top)+parseFloat(el.style.height),
                        staves:all.length,scoreTop:score.y,tabBottom:tab.y+tab.h};
            }""")
            self.assertGreaterEqual(span['staves'], 2)
            self.assertLessEqual(span['top'], span['scoreTop'] + 0.5)
            self.assertGreaterEqual(span['bottom'], span['tabBottom'] - 0.5)
            page.evaluate("SCORE.editor.setPlayhead(null)")
            # (5) Track setup names tuning and capo, and opens at the tuning field.
            self.assertEqual(page.inner_text('[data-action=setup]'), 'Track setup')
            self.assertIn('tuning', page.get_attribute('[data-action=setup]', 'title').lower())
            for panel, button, close in (('.vt-tab-setup:not(.vt-tab-lyrics):not(.vt-tab-chord):not(.vt-tab-curve)', 'setup', 'close-setup'),
                                         ('.vt-tab-lyrics', 'lyrics', 'lyrics-close')):
                with self.subTest(panel=button):
                    hidden = lambda: page.evaluate(f"document.querySelector('{panel}').hidden")
                    page.click(f'[data-action={button}]')
                    self.assertFalse(hidden())
                    if button == 'setup':
                        self.assertEqual(page.evaluate("document.activeElement.dataset.ui"), 'tuning')
                    page.click(f'[data-action={button}]')   # (4) the button toggles
                    self.assertTrue(hidden())
                    page.click(f'[data-action={button}]')
                    page.locator(f'{panel} .vt-tab-close').click()   # (4) a Close at the top
                    self.assertTrue(hidden())
                    page.click(f'[data-action={button}]')
                    page.keyboard.press('Escape')   # (4) Escape, also with focus in a field
                    self.assertTrue(hidden())

    def test_user_path_setup_max_fret_and_instrument_refuse_readably(self):
        with self.muted_page(SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            self.open_tab(page)
            self.open_setup(page)
            self.assertEqual((page.input_value('[data-ui=max-fret]'), page.input_value('[data-ui=instrument]')), ('29', '1'))
            page.fill('[data-ui=max-fret]', '2')   # note-b sits on fret 3
            page.locator('.vt-tab-setup button[type=submit]').first.click()
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.startsWith('Edit refused')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.open_setup(page)
            page.fill('[data-ui=instrument]', '0')   # below 1: the browser's own check stops the form before sending
            page.locator('.vt-tab-setup button[type=submit]').first.click()
            self.assertFalse(page.evaluate("document.querySelector('[data-ui=instrument]').validity.valid"))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_user_path_transpose_options_unticked_send_tuxguitars_flags(self):
        with self.muted_page(SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            self.open_tab(page)
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/score_command' else None)
            self.open_panel(page, 'transpose')
            for box in ('all', 'chords', 'strings'):
                page.uncheck(f'[data-ui=transpose-{box}]')
            page.fill('[data-ui=transpose-semitones]', '1')
            page.click('.vt-tab-transpose button[type=submit]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes[0].pitch===65")
            self.assertEqual({k: requests[0][k] for k in ('all_tracks', 'apply_to_chords', 'try_keep_strings')},
                             dict(all_tracks=False, apply_to_chords=False, try_keep_strings=False))
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes[0].pitch===64")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_user_path_measure_fields_add_after_all_tracks_meter_to_end_and_move_left(self):
        from tests.test_tablature_sync import repeat_song, score_song
        source = repeat_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            self.settled(page, 'SCORE.view?.native')
            self.open_panel(page, 'measures')
            page.fill('[data-ui=ops-from]', '1'); page.fill('[data-ui=ops-to]', '1')
            page.click('[data-action=measure-add-after]')
            self.settled(page, 'SCORE.view.orders.length===4')
            self.assertEqual([str(o) for o in state.song['orders']][:2], ['a', 'bar1'])
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.orders.length===3')
            page.check('[data-ui=ops-all]')
            page.click('[data-action=measure-copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent==='Copied measure 1 (all tracks).'")
            # The occurrence pickers name each order readably; an overlapping new measure refuses.
            self.assertIn('1: a (first)', page.inner_text('[data-ui=measure-from-occ]'))
            page.select_option('[data-ui=measure]', '')
            page.select_option('[data-ui=measure-from-occ]', 'first')
            page.select_option('[data-ui=measure-to-occ]', 'second')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "document.querySelector('.vt-tab-status').textContent.startsWith('Edit refused')")
            # 6/8 to the end from bar 2 (bar 1 holds a tracker tempo command, which re-barring would move): bars 2 and
            # 3 take it, and bar 3's note keeps its time, a quarter into its shorter bar.
            page.evaluate('async i=>{setCursor(i,0);await scoreRefresh()}', 1)
            self.open_panel(page, 'measures')
            page.select_option('[data-ui=measure]', 'b')
            page.fill('[data-ui=meter-n]', '6')
            page.select_option('[data-ui=meter-d]', '8')
            page.check('[data-ui=meter-to-end]')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, "SCORE.view.score.measures.slice(1).every(m => m.meter[0]===6 && m.meter[1]===8)")
            self.assertEqual([state.song['patterns'][n]['rows'] for n in 'abc'], [48, 36, 36])
            self.assertEqual(state.song['score']['patterns']['c']['beats'][0]['at'], [1, 1])
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.measures.every(m => m.meter[0]===4)")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="e"]')
            page.click('.vt-tab-grid [data-note="e"]')
            page.click('[data-action=move-beats-left]')
            self.settled(page, "!SCORE.view.score.patterns.a.beats.some(b=>b.notes.some(n=>n.id==='e'))")
            self.assertTrue(page.inner_text('.vt-tab-status').startswith('Moved '))
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats.some(b=>b.notes.some(n=>n.id==='e'))")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_every_side_panel_toggles_and_closes_by_x_and_escape(self):
        with self.muted_page(SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            self.open_tab(page)
            page.evaluate('setEdit(true)')
            self.check_side_panels(page, 'note-a')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)

    def test_complete_section_composition_arrangement_and_boundary_edits(self):
        from tests.test_tablature_sync import complete_section_song
        source = complete_section_song()
        source['samples'][1]['file'] = 'a.wav'
        with self.muted_page(api.to_yaml(source), width=1920, height=1080) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            self.complete_section_edits(page, folder / 'song.yaml')

    def test_ui_audit_panels_labels_note_names_layout_and_whole_score(self):
        """The shared UI audit: panels close three ways, every button is named, pitches read as note names, toolbar
        controls neither overlap nor clip at the default and a narrow width, and the whole piece is engraved. A
        screenshot of the score is kept for a look (VT_UI_AUDIT_DIR, else the test folder)."""
        with self.muted_page(api.to_yaml(self.four_bar_song())) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-ui=track]', state='attached')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            page.wait_for_selector('.vt-tab-grid [data-note="note0"]')
            self.check_side_panels(page, 'note0')
            unnamed = page.evaluate("""[...document.querySelectorAll('#tab-editor button')]
                .filter(b => !(b.textContent.trim() || b.title || b.getAttribute('aria-label'))).map(b => b.outerHTML.slice(0, 80))""")
            self.assertEqual(unnamed, [])
            # Readable pitches: note names where a guitarist reads them, not MIDI numbers.
            self.open_setup(page)
            self.assertEqual(page.input_value('[data-ui=tuning]'), 'E4 B3 G3 D3 A2 E2')
            page.keyboard.press('Escape')
            headers = page.evaluate("[...document.querySelectorAll('.vt-tab-grid tr th:first-child')].slice(1).map(t => t.textContent)")
            self.assertEqual(headers, ['1 · E4', '2 · B3', '3 · G3', '4 · D3', '5 · A2', '6 · E2'])
            board = page.locator('details.vt-fretboard')
            if not board.evaluate('e => e.open'):
                board.locator(':scope > summary').click()
            page.wait_for_function("document.querySelector('[data-fb=context]').textContent.includes('tuning')")
            self.assertIn('tuning E4 B3 G3 D3 A2 E2', page.inner_text('[data-fb=context]'))
            # Layout at the default and the narrowest width: no two toolbar controls overlap, none is clipped or pushed off.
            for width in (1400, 1180):   # 1180: the app's own minimum (#app min-width); narrower, the whole app scrolls
                with self.subTest(width=width):
                    page.set_viewport_size({'width': width, 'height': 900})
                    page.wait_for_function("w => window.innerWidth === w && document.documentElement.clientWidth === w", arg=width)
                    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    problems = page.evaluate("""() => {
                        const controls = [...document.querySelectorAll('#tab-editor .vt-tab-tools button, #tab-editor .vt-tab-tools input, #tab-editor .vt-tab-tools select, #tab-editor .vt-tab-nav button')]
                            .filter(e => e.checkVisibility());
                        const rects = controls.map(e => [e, e.getBoundingClientRect()]), out = [];
                        const name = e => (e.dataset.action || e.dataset.ui || e.textContent.trim()).slice(0, 30);
                        const page = document.documentElement.clientWidth;
                        for (const [e, r] of rects) {
                            if (r.right > page + 1) out.push('off the page: ' + name(e));
                            if (e.tagName === 'BUTTON' && e.scrollWidth > e.clientWidth + 1) out.push('clipped: ' + name(e));
                        }
                        for (let i = 0; i < rects.length; i++) for (let j = i + 1; j < rects.length; j++) {
                            const [a, p] = rects[i], [b, q] = rects[j];
                            const w = Math.min(p.right, q.right) - Math.max(p.left, q.left), h = Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top);
                            if (w > 1 && h > 1) out.push('overlap: ' + name(a) + ' / ' + name(b));
                        }
                        return out;
                    }""")
                    self.assertEqual(problems, [])
            page.set_viewport_size({'width': 1400, 'height': 900})
            # The whole piece is engraved: four bars, each drawn inside the score area.
            page.wait_for_function('window.tabRendered && tabRenderApi.boundsLookup?.isFinished')
            self.assertEqual(page.evaluate('tabRendered.masterBars.length'), 4)
            shot = Path(os.environ.get('VT_UI_AUDIT_DIR') or folder) / 'four-bars-score.png'
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.locator('.vt-tab-score').screenshot(path=str(shot))
            self.assertGreater(shot.stat().st_size, 1000)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_transpose_dialog_sends_tuxguitar_defaults(self):
        with self.muted_page(SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            self.open_tab(page)
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path in ('/api/score', '/api/score_command') else None)
            page.click('[data-action=transpose]')
            self.assertEqual([page.is_checked(f'[data-ui=transpose-{k}]') for k in ('all', 'chords', 'strings')], [True] * 3)
            self.assertEqual(page.input_value('[data-ui=transpose-scope]'), 'track')
            page.fill('[data-ui=transpose-semitones]', '13')
            page.click('.vt-tab-transpose button[type=submit]')
            self.assertEqual(requests, [])   # out of range: the form refuses before sending
            page.fill('[data-ui=transpose-semitones]', '2')
            page.click('.vt-tab-transpose button[type=submit]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes[0].pitch===66")
            self.assertEqual(len(requests), 1)
            self.assertEqual({k: requests[0][k] for k in ('action', 'semitones', 'scope', 'all_tracks', 'apply_to_chords', 'try_keep_strings')},
                             dict(action='transpose', semitones=2, scope='track', all_tracks=True, apply_to_chords=True, try_keep_strings=True))
            notes = {n['id']: (n['pitch'], n['string'], n['fret']) for b in state.song['score']['patterns']['verse']['beats'] for n in b['notes']}
            self.assertEqual(notes, {'note-a': (66, 1, 2), 'note-b': (64, 2, 5)})   # strings kept, frets +2
            self.assertTrue(page.inner_text('.vt-tab-status').startswith('Transposed'))
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`beat-a`).notes[0].pitch===64")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_setup_tuning_change_retunes_keeping_pitch_or_frets(self):
        for keep, expected in (('pitch', (62, 5)), ('frets', (60, 3))):   # SONG: note-b D4 = string 2 (B3) fret 3
            with self.subTest(keep=keep), self.muted_page(SONG) as (page, state, folder):
                self.assertFalse(state.error, state.error)
                before = (folder/'song.yaml').read_bytes()
                self.open_tab(page)
                requests = []
                page.on('request', lambda r: requests.append(r.post_data_json)
                        if r.method == 'POST' and urlsplit(r.url).path in ('/api/score', '/api/score_command') else None)
                self.open_setup(page)
                page.fill('[data-ui=tuning]', '64, 57')   # string 2 down a tone
                page.select_option('[data-ui=retune-keep]', keep)
                page.locator('.vt-tab-setup button[type=submit]').first.click()
                self.settled(page, "SCORE.view.score.tracks.guitar.tuning[1]===57")
                self.assertEqual([(r.get('action'), r.get('keep')) for r in requests], [('retune', keep)])
                note = next(n for b in state.song['score']['patterns']['verse']['beats'] for n in b['notes'] if n['id'] == 'note-b')
                self.assertEqual((note['pitch'], note['fret']), expected)
                self.assertTrue(page.inner_text('.vt-tab-status').startswith('Retuned'))
                self.assertEqual(len(state.history), 1)
                page.click('[data-action=undo]')
                self.settled(page, "SCORE.view.score.tracks.guitar.tuning[1]===59")
                self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_setup_note_name_tuning_presets_and_capo(self):
        with self.muted_page(SONG) as (page, state, folder):   # SONG: guitar E4 B3; note-a E4 open, note-b D4 = string 2 fret 3
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            self.open_tab(page)
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path in ('/api/score', '/api/score_command') else None)
            self.open_setup(page)
            self.assertEqual(page.input_value('[data-ui=tuning]'), 'E4 B3')
            page.select_option('[data-ui=tuning-preset]', label='Drop D')
            self.assertEqual(page.input_value('[data-ui=tuning]'), 'E4 B3 G3 D3 A2 D2')
            self.assertIn('6 strings', page.inner_text('.vt-tab-status'))
            self.assertEqual(requests, [])
            # Names in either case, with commas, sharps or flats: the same E4 B3; then a capo on the second fret.
            page.fill('[data-ui=tuning]', 'e4, Cb4')
            page.fill('[data-ui=capo]', '2')
            page.locator('.vt-tab-setup button[type=submit]').first.click()
            self.settled(page, "SCORE.view.score.tracks.guitar.capo===2")
            self.assertEqual([(r.get('action'), r.get('tuning'), r.get('capo')) for r in requests], [('retune', [64, 59], 2)])
            # TuxGuitar's offset, as on a real guitar: strings and frets stay, the sound rises by the capo.
            notes = {n['id']: (n['string'], n['fret'], n['pitch']) for b in state.song['score']['patterns']['verse']['beats'] for n in b['notes']}
            self.assertEqual(notes, {'note-a': (1, 0, 66), 'note-b': (2, 3, 64)})
            self.assertTrue(page.inner_text('.vt-tab-meter').startswith('Capo 2 · '))
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.tracks.guitar.capo")
            self.assertFalse(page.inner_text('.vt-tab-meter').startswith('Capo'))
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_native_capo_spinner_applies_without_apply_and_raises_cells_live_and_render(self):
        """The owner's fix2 retest: a capo set in Setup only took effect on Apply track, so closing the panel lost it."""
        import numpy as np
        from vulturetracker.notation import parse_cell

        def render_peak(page):
            page.wait_for_function("S.own && S.own.status==='ready' && S.own.key", timeout=30000)
            body = page.request.get(page.evaluate("new URL(tok(srcFor(null)),location.href).href")).body()
            with wave.open(io.BytesIO(body), 'rb') as w:
                rate, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), np.int16)
            mono = pcm.reshape(-1, w.getnchannels()).mean(axis=1)[int(0.55 * rate):int(0.9 * rate)]   # note-b
            spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono)), 8 * len(mono)))
            return np.argmax(spectrum) * rate / (8 * len(mono))

        def live_pitches(page):
            plan = page.request.get(page.evaluate("new URL(tok('/api/playback?sample_rate=48000'),location.href).href")).json()['plan']
            return sorted(e['pitch'] for e in plan['events'] if e['type'] == 'note_on')

        with self.muted_page(SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder/'song.yaml').read_bytes()
            self.open_tab(page)
            cell = lambda: parse_cell(state.pattern_rows(0, 'occ-verse')['display_rows'][0][0]).note
            cells0, live0, peak0 = cell(), live_pitches(page), render_peak(page)
            key0 = page.evaluate('S.own.key')
            # The live engine loaded (not playing), every error text it shows recorded: back-to-back retunes can get the
            # server's "inputs changed, retry" for a superseded load, which must not show.
            page.evaluate("""async () => {await lvStart(); let shown = null; window.liveErrors = [];
                Object.defineProperty(LV, 'err', {get: () => shown, set: v => { shown = v; if (v) window.liveErrors.push(v); }})}""")
            self.open_setup(page)
            page.locator('[data-ui=capo]').focus()   # a click can land on the spinner and step it too
            page.keyboard.press('ArrowUp')
            page.keyboard.press('ArrowUp')
            page.keyboard.press('Escape')   # closes Setup without Apply track
            self.settled(page, "SCORE.view.score.tracks.guitar.capo===2")
            self.assertEqual(api.from_yaml((folder/'song.yaml').read_text())['score']['tracks']['guitar']['capo'], 2)
            self.assertEqual(len(state.history), 2)   # each spinner step is its own retune and Undo
            self.assertEqual(cell(), cells0 + 2)   # Pattern view
            self.assertEqual(live_pitches(page), [p + 2 for p in live0])   # what the live engine is fed
            page.wait_for_function(f"S.own && S.own.key && S.own.key!=={key0!r}", timeout=30000)
            self.assertAlmostEqual(render_peak(page) / peak0, 2 ** (2 / 12), delta=0.01)   # the offline render
            self.assertTrue(page.inner_text('.vt-tab-meter').startswith('Capo 2 · '))
            page.wait_for_function('LV.key === lvKey() && !LV.err', timeout=15000)
            # The server's retry answer for a superseded load, forced once: nothing shows, and the load is retried.
            page.evaluate("""() => {const real = window.fetch; window.playbackFetches = 0; LV.key = 'stale';
                window.fetch = (url, ...rest) => {
                    if (String(url).includes('/api/playback') && window.playbackFetches++ === 0)
                        return Promise.resolve(new Response(JSON.stringify({error: 'Playback inputs changed during preparation; retry with the current song and mix'}), {status: 400}));
                    return real(url, ...rest);
                };
                lvLoad(true);}""")
            page.wait_for_function('window.playbackFetches >= 2 && LV.key === lvKey()', timeout=15000)
            self.assertEqual(page.evaluate('window.liveErrors'), [])
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.tracks.guitar.capo===1")
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.tracks.guitar.capo")
            self.assertEqual((folder/'song.yaml').read_bytes(), before)
            # Typed digits settle into one change: "12" is one retune, not 1 then 12; no Apply, Setup closed at once.
            self.open_setup(page)
            page.fill('[data-ui=capo]', '')
            page.locator('[data-ui=capo]').press_sequentially('12')
            page.keyboard.press('Escape')
            self.settled(page, "SCORE.view.score.tracks.guitar.capo===12")
            self.assertEqual(len(state.history), 1)

    def test_native_tuxguitar_default_keys(self):
        import copy
        source = self.fit_song()
        # Independent written bars avoid unrelated occurrence-dependent IT release differences.
        for i in (2,3):
            name=f'verse{i}';source['orders'][i-1]=name
            source['patterns'][name]=copy.deepcopy(source['patterns']['verse'])
            source['score']['patterns'][name]=copy.deepcopy(source['score']['patterns']['verse'])
        source['score']['measures'] = [dict(id=f'm{i}', meter=[4,4], marker=dict(title=t, color='#123456'),
                                            **{'from': dict(occurrence=o, at=[0,1])}, to=dict(occurrence=o, at=[4,1]))
                                       for i, (o, t) in enumerate((('pass-1','A'), ('pass-3','C')))]
        for b in source['score']['patterns']['verse']['beats']:
            for n in b['notes']:
                n['velocity'] = 95   # a hammer-on needs explicit velocities
        with self.muted_page(api.to_yaml(source)) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before = (folder/'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note="a-note"]')
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
            beat = lambda: next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id'] == 'a')

            def press(key, condition):
                page.click('.vt-tab-grid [data-note="a-note"]')
                page.locator('#tab-editor').focus()
                page.keyboard.press(key)
                self.settled(page, condition)

            def undo_all():
                while page.evaluate('S.undo'):
                    page.click('[data-action=undo]')
                    self.settled(page, 'true')
                self.assertEqual((folder/'song.yaml').read_bytes(), before)

            for key, flag in (('x','dead'), ('o','ghost'), ('h','hammer'), ('p','palm_mute'), ('s','slide'), ('v','vibrato'), ('f','fade_in')):
                with self.subTest(key=key):
                    press(key, f"SCORE.view.score.patterns.verse.beats.find(b=>b.id===`a`).notes[0].{flag}")
                    self.assertTrue(beat()['notes'][0].get(flag))
                    undo_all()
            # / makes the quarter a triplet; * then dots it, which is exactly one quarter again (no overlap).
            press('/', "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`a`).written.tuplet?.[0]===3")
            press('*', "SCORE.view.score.patterns.verse.beats.find(b=>b.id===`a`).written.dots===1")
            self.assertEqual(beat()['written'], {'value': 4, 'dots': 1, 'tuplet': [3, 2]})
            undo_all()
            requests.clear()
            page.click('.vt-tab-grid [data-note="a-note"]')
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+a')
            self.assertTrue(page.inner_text('.vt-tab-status').startswith('Selected 12 beats'))
            # Select All spans every written occurrence; this shortcut check edits a local range.
            self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
            self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
            start,end=(self.tab_lane_point(page,0,i,1) for i in (0,3))
            page.mouse.move(start['x'],start['y']);page.mouse.down();page.mouse.move(end['x'],end['y'],steps=5);page.mouse.up()
            page.locator('#tab-editor').focus()
            page.keyboard.press('-')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.filter(b=>b.notes.length).every(b=>b.written.value===8)")
            self.assertEqual(next(b for b in state.song['score']['patterns']['verse']['beats'] if b['id']=='r')['written']['value'],4)
            self.assertEqual([(r['action'], sorted(r['beats'])) for r in requests], [('set_duration', ['a','b','c','r'])])
            undo_all()
            page.click('.vt-tab-grid [data-note="a-note"]')
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+2')
            self.assertEqual(page.input_value('[data-ui=voice]'), '1')
            page.keyboard.press('Control+1')
            self.assertEqual(page.input_value('[data-ui=voice]'), '0')
            press('Control+Delete', "!SCORE.view.score.patterns.verse.beats.find(b=>b.id===`a`).notes.length")
            undo_all()
            page.click('.vt-tab-grid [data-note="a-note"]')
            page.locator('#tab-editor').focus()
            page.keyboard.press('Alt+ArrowRight')
            page.wait_for_function('SCORE.view.order===2')
            page.keyboard.press('Alt+Shift+ArrowLeft')
            page.wait_for_function('SCORE.view.order===0')
            self.assertEqual((folder/'song.yaml').read_bytes(), before)

    def test_full_score_wrapped_occurrence_hits_edit_undo_and_scroll(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name=f'String {i + 1}') for i in range(6)]
        source['orders'] = ['verse'] * 32
        score = source['score']
        score['tracks']['guitar'].update(tuning=[64, 59, 55, 50, 45, 40], channels=list(range(6)))
        score['order_ids'] = [f'pass-{i + 1}' for i in range(32)]
        score['ties'] = []
        score['patterns']['verse']['beats'] = [beat('head', [0, 1], [note('hit', 64, 1, 0)], value=1)]
        score['measures'] = [dict(id=f'm{i}', meter=[4, 4],
            **{'from': dict(occurrence=oid, at=[0, 1]), 'to': dict(occurrence=oid, at=[4, 1])})
            for i, oid in enumerate(score['order_ids'])]
        with self.muted_page(api.to_yaml(source), width=900, height=800, compact=True) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(false)")
            page.wait_for_selector('.vt-tab-score[data-bars="32"]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            page.wait_for_function('tabRenderApi.boundsLookup?.isFinished')
            self.assertGreater(page.evaluate('tabRenderApi.boundsLookup.staffSystems.length'), 1)
            count = page.evaluate('tabRenderCount')
            page.check('[data-ui=follow]')
            page.evaluate("LV.playing=true;LV.pos={order:31,row:0,occurrence:'pass-32'};followScorePlayhead()")
            page.wait_for_selector('.vt-tab-playhead[data-occurrence="pass-32"]:not([hidden])')
            self.assertTrue(page.locator('.vt-tab-playhead').evaluate(
                "e=>{const r=e.getBoundingClientRect(),v=document.querySelector('#t-tab').getBoundingClientRect();return r.top>=v.top&&r.bottom<=v.bottom}"))
            self.assertEqual(page.evaluate('CUR.o'), 0)
            self.assertEqual(page.evaluate('tabRenderCount'), count)
            page.locator('#tab-editor').dispatch_event('wheel', dict(deltaY=-100))
            self.assertFalse(page.is_checked('[data-ui=follow]'))
            page.evaluate("document.querySelector('#tab-editor').scrollTop=0;document.querySelector('#t-tab').scrollTop=0")
            scroll = page.evaluate("[document.querySelector('#tab-editor').scrollTop,document.querySelector('#t-tab').scrollTop]")
            page.evaluate("LV.pos={order:30,row:0,occurrence:'pass-31'};followScorePlayhead()")
            self.assertEqual(page.evaluate("[document.querySelector('#tab-editor').scrollTop,document.querySelector('#t-tab').scrollTop]"), scroll)
            page.check('[data-ui=follow]')
            page.locator('#tab-editor').dispatch_event('keydown', dict(key='PageUp'))
            self.assertFalse(page.is_checked('[data-ui=follow]'))
            page.evaluate("LV.pos={order:0,row:0,occurrence:'pass-1'};followScorePlayhead()")
            self.assertEqual(page.evaluate('tabRenderCount'), count)
            page.evaluate('LV.playing=false;LV.pos=null')
            # Keyboard navigation brings the edit caret into view, independently
            # of the paused playback follower, including across staff systems.
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+Shift+ArrowRight')
            self.settled(page, 'CUR.o===31')
            self.assertTrue(page.locator('.vt-tab-edit-caret').evaluate(
                "e=>{const r=e.getBoundingClientRect(),v=document.querySelector('#t-tab').getBoundingClientRect();return r.top>=v.top&&r.bottom<=v.bottom}"))
            page.keyboard.press('Control+Shift+ArrowLeft')
            self.settled(page, 'CUR.o===0')
            self.assertTrue(page.locator('.vt-tab-edit-caret').evaluate(
                "e=>{const r=e.getBoundingClientRect(),v=document.querySelector('#t-tab').getBoundingClientRect();return r.top>=v.top&&r.bottom<=v.bottom}"))
            self.click_tab_lane(page, 31, 0, 1)
            self.settled(page, 'CUR.o===31 && SCORE.view.order===31')
            self.assertEqual(page.evaluate('[CUR.score.occurrence,CUR.score.note,CUR.score.beat,CUR.score.voice]'),
                             ['pass-32', 'hit', 'head', 0])
            self.assertEqual(page.evaluate('tabRenderCount'), count)
            self.assertEqual(page.get_attribute('.vt-tab-score', 'data-bars'), '32')
            page.keyboard.press('ArrowLeft')
            self.settled(page, 'CUR.o===30 && SCORE.view.order===30')
            self.assertEqual(page.input_value('[data-ui=at]'), '0')
            page.keyboard.press('ArrowRight')
            self.settled(page, 'CUR.o===31 && SCORE.view.order===31')
            self.assertEqual(page.input_value('[data-ui=at]'), '0')
            self.assertEqual(page.evaluate('tabRenderCount'), count)
            page.keyboard.press('2')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[0].notes[0].fret===2')
            page.wait_for_selector('.vt-tab-score[data-bars="32"]')
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars.map(b=>b.voices[0].beats[0].notes[0].fret)'), [2] * 32)
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats[0].notes[0].fret===0')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_tab_speed_130_uses_sounding_factor_and_rounded_boundary(self):
        with self.page(NATIVE_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setSpeed(1.3)")
            page.wait_for_selector('.vt-tab-grid [data-note="note-1"]')
            page.wait_for_selector('.vt-tab-score svg')
            page.click('.vt-tab-grid [data-note="note-1"]')
            page.click('[data-action=play]')
            q = 50412  # Engine's half-up 16.16 inverse of 1.3.
            page.wait_for_function('q=>LV.playing && LV.pos?.factorQ===q && LV.pos.scoreFrame>0', arg=q)
            sample = page.evaluate("""() => {
                const p=playPos();SCORE.editor.setPlayhead(p);
                return {position:p,notes:[...document.querySelectorAll('.vt-tab-grid .playing')].map(e=>e.dataset.note)};
            }""")
            p = sample['position']
            self.assertEqual(p['factorQ'], q)
            rate, tempo = p['sampleRate'], 137
            origin = Fraction(4*p['o'])
            def exact(at):
                return (origin+at)*60*rate*q/(tempo*65536)
            def rounded(at):
                f = exact(at)
                return (2*f.numerator+f.denominator)//(2*f.denominator)
            active = next(i for i in range(13)
                          if rounded(Fraction(4*i, 13)) <= p['scoreFrame'] < rounded(Fraction(4*(i+1), 13)))
            self.assertEqual(sample['notes'], [f'note-{active}'])
            # Use the actual sounding clock at an onset rounded below musical time.
            i = next(i for i in range(1, 13) if 0 < exact(Fraction(4*i, 13)) % 1 < Fraction(1, 2))
            frame = rounded(Fraction(4*i, 13))
            local = Fraction(frame*tempo*65536, 60*rate*q)-origin
            self.assertLess(local, Fraction(4*i, 13))
            boundary = dict(o=p['o'], occurrence=p['occurrence'], scoreFrame=frame,
                            sampleRate=rate, factorQ=q, at=[local.numerator, local.denominator])
            page.evaluate("""p=>{
                lvStop();setSpeed(.5);window.tabPosition=p;
                playPos=()=>window.tabPosition;SCORE.editor.setPlayhead(p);
            }""", boundary)
            page.wait_for_selector(f'.vt-tab-grid [data-note="note-{i}"].playing')
            self.assertEqual(page.get_attribute('.vt-tab-playhead', 'data-at'), f'{4*i}/13')
            boundary['scoreFrame'] -= 1
            page.evaluate("p=>{window.tabPosition=p;SCORE.editor.setPlayhead(p)}", boundary)
            page.wait_for_selector(f'.vt-tab-grid [data-note="note-{i-1}"].playing')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_raw_preview_occurrence_boundaries_adoption_and_undo(self):
        with self.page(NATIVE_RAW_SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            authored = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))
            requests = []
            page.on('request', lambda r: requests.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/score' else None)
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-raw [data-raw-row="0"]')
            self.assertEqual(page.locator('.vt-tab-raw [data-raw-row]').count(), 5)
            self.assertEqual(page.locator('.vt-tab-raw [data-occurrence="pass-1"]').count(), 5)
            page.click('.vt-tab-raw [data-raw-row="0"][data-raw-ch="0"]')
            self.assertIn('Row 0 → 48/13', page.inner_text('.vt-tab-raw'))
            self.assertIn('explicit raw note-off', page.inner_text('[data-ui=cursor]'))
            self.assertTrue(page.is_disabled('[data-action=adopt]'))
            for row, reason in [(8, 'explicit raw note-off'), (12, 'cut/fade'), (20, 'unknown duration')]:
                page.click(f'.vt-tab-raw [data-raw-row="{row}"][data-raw-ch="1"]')
                self.assertIn(reason, page.inner_text('[data-ui=cursor]'))
                self.assertTrue(page.is_disabled('[data-action=adopt]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate("async () => {setCursor(2,0,1,0);await scoreRefresh()}")
            self.settled(page, 'SCORE.view.order===2')
            self.assertEqual(page.locator('.vt-tab-raw [data-raw-row]').count(), 5)
            self.assertEqual(page.locator('.vt-tab-raw [data-occurrence="pass-3"]').count(), 5)
            page.click('.vt-tab-raw [data-raw-row="0"][data-raw-ch="1"]')
            self.assertEqual(page.evaluate('CUR.score.occurrence'), 'pass-3')
            self.assertFalse(page.is_disabled('[data-action=adopt]'))
            page.click('[data-action=adopt]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats.length===2")
            self.assertEqual(page.locator('.vt-tab-raw [data-raw-row]').count(), 4)
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][:1], authored)
            adopted = state.song['score']['patterns']['verse']['beats'][1]
            self.assertEqual(adopted['at'], [0, 1])
            self.assertEqual(adopted['notes'][0]['channel'], 1)
            self.assertEqual(state.pattern_rows(0, occurrence='pass-3')['rows'][0][1], '... .. ... V40')
            self.assertEqual(state.pattern_rows(0, occurrence='pass-3')['rows'][4][1], '... .. ... ...')
            self.assertEqual([r['occurrence'] for r in requests if r.get('op') == 'promote_pattern'], ['pass-3'])
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, 'SCORE.view.score.patterns.verse.beats.length===1')
            self.assertEqual(page.locator('.vt-tab-raw [data-occurrence="pass-3"]').count(), 5)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_measure_and_track_navigation_preserves_occurrences_and_song(self):
        with self.page(PRINT_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            history = (list(state.history), list(state.future))
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-grid button[data-note="lead-note-a"]')
            page.click('.vt-tab-grid button[data-note="lead-note-a"]')
            page.keyboard.press('Control+ArrowRight')
            self.settled(page, "CUR.o===1 && CUR.row===24 && SCORE.view.order===1")
            self.assertEqual(page.input_value('[data-ui=at]'), '2')
            page.keyboard.press('Control+Shift+ArrowDown')
            self.assertEqual(page.input_value('[data-ui=track]'), 'bass')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [1, 24, 2])
            self.assertEqual(page.input_value('[data-ui=at]'), '2')
            page.keyboard.press('Control+Shift+ArrowDown')
            self.assertEqual(page.input_value('[data-ui=track]'), 'bass')
            page.keyboard.press('Control+Shift+ArrowUp')
            self.assertEqual(page.input_value('[data-ui=track]'), 'lead')
            page.keyboard.press('Control+ArrowRight')
            self.settled(page, "CUR.o===2 && CUR.row===0 && SCORE.view.order===2")
            page.keyboard.press('Control+ArrowRight')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'), [2, 0])
            page.keyboard.press('Control+Shift+ArrowLeft')
            self.settled(page, "CUR.o===0 && CUR.row===0 && SCORE.view.order===0")
            page.keyboard.press('Control+ArrowLeft')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row]'), [0, 0])
            page.keyboard.press('Control+Shift+ArrowRight')
            self.settled(page, "CUR.o===2 && CUR.row===0 && SCORE.view.order===2")
            page.get_by_role('button', name='Last track', exact=True).focus()
            page.keyboard.press('Enter')
            self.assertEqual(page.input_value('[data-ui=track]'), 'bass')
            page.get_by_role('button', name='First track', exact=True).focus()
            page.keyboard.press('Enter')
            self.assertEqual(page.input_value('[data-ui=track]'), 'lead')
            page.get_by_role('button', name='Previous measure', exact=True).click()
            self.settled(page, "CUR.o===1 && CUR.row===24 && SCORE.view.order===1")
            page.select_option('[data-ui=track]', 'bass')
            self.assertEqual(page.input_value('[data-ui=at]'), '2')
            # Text controls retain their normal Ctrl+arrow behavior.
            page.fill('[data-ui=at]', '2')
            page.keyboard.press('Control+ArrowLeft')
            self.assertEqual(page.evaluate('[CUR.o,CUR.row,CUR.ch]'), [1, 24, 2])
            # TAB bindings do not replace Pattern's own cursor movement.
            page.evaluate("tab('pattern'); setCursor(1,24,0,0)")
            page.keyboard.press('Control+ArrowRight')
            self.assertEqual(page.evaluate('CUR.o'), 1)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual((state.history, state.future), history)

    def test_track_delete_refuses_used_then_explicit_removal_preserves_raw_and_undo(self):
        mixed = TIE_SONG.replace('00: ... .. ... D07 | ... .. ... ...',
            '00: ... .. ... D07 | C-5 01 ... ...\n'
            '      01: ... .. ... ... | ... .. ... ...\n'
            '      02: ... .. ... ... | ... .. ... ...\n'
            '      03: ... .. ... ... | ... .. ... ...\n'
            '      04: ... .. ... ... | === .. ... ...')
        with self.muted_page(mixed) as (page, state, folder):
            self.open_tab(page)
            page.click('.vt-tab-grid [data-note="note-b"]')
            page.keyboard.press('l')
            self.settled(page, 'SCORE.view.score.ties.length === 1')
            before = (folder / 'song.yaml').read_bytes()
            self.open_setup(page)
            page.click('[data-action=delete-track]')
            page.wait_for_function("!EDQ.n && document.querySelector('.vt-tab-status').textContent.includes('track contains')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.check('[data-ui=remove-notes]')
            page.click('[data-action=delete-track]')
            self.settled(page, 'Object.keys(SCORE.view.score.tracks).length === 0')
            self.assertEqual(state.song['score']['patterns']['verse']['beats'], [])
            self.assertEqual(state.song['score']['ties'], [])
            self.assertEqual(state.mod.patterns[0].rows[0][1].note, 60)
            self.assertIn('D07', state.pattern_rows(0, occurrence='occ-verse')['rows'][0][0])   # the view needs a played occurrence
            self.assertEqual(len(state.song['module']['channels']), 2)
            self.assertIn(1, state.song['samples'])
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, 'SCORE.view.score.ties.length === 1 && SCORE.view.score.tracks.guitar')
            page.wait_for_selector('.vt-tab-score svg')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            # Use the actual transport: its regular stopped-position refresh
            # correctly clears synthetic playheads injected while stopped.
            page.keyboard.press('F6')
            page.wait_for_function('LV.playing && LV.pos')
            page.wait_for_selector('.vt-tab-playhead:not([hidden])')
            page.keyboard.press('Escape')
            page.wait_for_function('!LV.playing')

    def test_exact_measure_edit_refusal_delete_and_unmetered_remainder(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            self.capture_engraving(page)
            played = state.pattern_rows(0, occurrence='occ-verse')['rows']
            self.open_panel(page, 'measures')
            page.fill('[data-ui=measure-from]', '0')
            page.fill('[data-ui=measure-to]', '1')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, 'SCORE.view.score.measures?.length === 1')
            measure = state.song['score']['measures'][0]
            self.assertEqual(measure['from'], {'occurrence': 'occ-verse', 'at': [0, 1]})
            self.assertEqual(measure['to'], {'occurrence': 'occ-verse', 'at': [1, 1]})
            self.assertEqual(measure['meter'], [1, 4])
            self.assertIn('unmetered display groups', page.inner_text('.vt-tab-meter'))
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices.flatMap(v=>v.beats)).filter(b=>b.notes.length).length'), 2)
            self.assertEqual(page.evaluate('tabRendered.masterBars.map(b=>[b.timeSignatureNumerator,b.timeSignatureDenominator])'), [[1, 4], [4, 4]])
            # A note beyond the authored measure remains engraved and follows playback.
            page.evaluate('SCORE.editor.setPlayhead({o:0,row:12})')
            page.wait_for_function("document.querySelector('.vt-tab-playhead')?.dataset.at === '1/1'")
            before = (folder / 'song.yaml').read_bytes()
            page.fill('[data-ui=meter-n]', '2')
            page.click('.vt-tab-measures button[type=submit]')
            page.wait_for_function("!EDQ.n && document.querySelector('.vt-tab-status').textContent.includes('exact span')")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.fill('[data-ui=measure-to]', '2')
            page.click('.vt-tab-measures button[type=submit]')
            self.settled(page, 'SCORE.view.score.measures[0].meter[0] === 2')
            self.assertEqual(state.song['score']['measures'][0]['id'], measure['id'])
            self.assertEqual(state.pattern_rows(0, occurrence='occ-verse')['rows'], played)
            page.click('[data-action=delete-measure]')
            self.settled(page, 'SCORE.view.score.measures.length === 0')
            self.assertIn('unmetered display groups', page.inner_text('.vt-tab-meter'))
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, 'SCORE.view.score.measures.length === 1')
            self.assertEqual(state.song['score']['measures'][0]['meter'], [2, 4])

    def test_actual_ord_new_retains_occurrence_identity_and_undo(self):
        with self.page(SONG) as (page, state, folder):
            self.open_tab(page)
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate('ORD_SEL=0;ordNew()')
            page.wait_for_function('!EDQ.n && ordList().length === 2')
            new_name = state.song['orders'][1]
            self.assertIn(new_name, state.song['patterns'])
            self.assertEqual(state.song['score']['order_ids'][0], 'occ-verse')
            self.assertEqual(len(set(state.song['score']['order_ids'])), 2)
            page.locator('#tab-editor').focus()
            page.keyboard.press('Control+z')
            self.settled(page, 'SCORE.view.score.order_ids.length === 1')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)


_MOVED_TEST_CASES = {
    'TestScoreDeliveryPage': 'tests.test_tablature_engraving_page',
    'TestCompleteSongClipboardPage': 'tests.test_tablature_clipboard_page',
    'TestCompleteSongArrangementPage': 'tests.test_tablature_clipboard_page',
}


def __getattr__(name):
    mod_name = _MOVED_TEST_CASES.get(name)
    if mod_name is not None:
        import importlib
        return getattr(importlib.import_module(mod_name), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


if __name__ == '__main__':
    unittest.main()
