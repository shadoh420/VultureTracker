"""Chord diagram/generator/library, lyrics, percussion, pitch curves, and technique Playwright tests."""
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
class TestTablatureChordsLyricsPage(TablaturePageBase, unittest.TestCase):
    # User-path backfill (BACKLOG testing rule): each drives a control as a user and checks what the user sees.
    def test_user_path_track_buttons_new_track_and_enharmonic(self):
        with self.muted_page(PRINT_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid button[data-note="lead-note-a"]')
            page.click('[data-action=track-last]')
            self.assertEqual(page.input_value('[data-ui=track]'), 'bass')
            page.click('[data-action=track-first]')
            self.assertEqual(page.input_value('[data-ui=track]'), 'lead')
            page.click('[data-action=new-track]')   # a fresh Setup: empty, editable name
            self.assertTrue(page.is_visible('form.vt-tab-panel[data-panel="setup"]'))
            self.assertEqual(page.input_value('[data-ui=name]'), '')
            self.assertFalse(page.evaluate("document.querySelector('[data-ui=name]').readOnly"))
            page.keyboard.press('Escape')
            page.click('.vt-tab-grid button[data-note="lead-note-a"]')
            page.click('[data-action=enharmonic]')
            # The fixture spells this F as E#; the toggle gives the key's spelling, F, and Undo E# again.
            spelled = "SCORE.view.score.patterns[SCORE.view.pattern].beats.some(b=>b.notes.some(n=>n.id==='lead-note-a' && n.spelling?.step==='%s'))"
            self.settled(page, spelled % 'F')
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, spelled % 'E')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_tab_preview_preserves_explicit_zero_velocity_and_inheritance(self):
        source = api.from_yaml(NATIVE_SONG)
        source['score']['patterns']['verse']['beats'][0]['notes'][0]['velocity'] = 64
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-0]')
            page.click('.vt-tab-grid [data-note=note-0]')
            # Inspect the real UI-to-host callback without starting any audio.
            page.evaluate("window.previewCalls=[];lvNoteOn=(...args)=>previewCalls.push(args);lvNoteOff=()=>{}")
            for value in (64, 0, None):
                if value != 64:
                    page.fill('[data-ui=velocity]', '' if value is None else str(value))
                    page.click('[data-action=velocity]')
                    expected = '==null' if value is None else f'==={value}'
                    self.settled(page, f'SCORE.view.score.patterns.verse.beats[0].notes[0].velocity{expected}')
                page.click('[data-action=preview]')
                self.assertEqual(page.evaluate('previewCalls.at(-1)'),
                                 ['tab', 0, 64, 1 if value is None else value / 127])
            self.assertEqual(page.evaluate('previewCalls.length'), 3)
            self.assertIsNone(page.evaluate('LV.ctx'))

    def test_lyrics_raw_text_history_guards_and_clear(self):
        from vulturetracker import server
        source = api.from_yaml(NATIVE_SONG)
        raw = 'one\r\ntwo\rthree\nhy-phen + _ [x]\t\u00a0'
        source['score']['tracks']['guitar']['lyrics'] = dict(from_measure=1, text=raw)
        source['score']['tracks']['guitar']['midi'] = dict(
            program=25, bank=3, source_pan=dict(value=63, mixer_pan=32))
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            plan = json.loads(json.dumps(state.mod.native_score['plan']))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-action=lyrics]')
            page.click('[data-action=lyrics]')
            self.assertIn('authored measures', page.inner_text('[data-ui=lyrics-map]'))
            preview = page.context.browser.new_page()
            preview.goto(self.print_url(page, state))
            self.print_ready(preview)
            self.assertIn('authored measures', preview.inner_text('[data-print=lyrics]'))
            preview.close()
            self.assertEqual(page.input_value('[data-ui=lyrics-text]'), raw.replace('\r\n', '\n').replace('\r', '\n'))
            self.assertIsNone(page.get_attribute('[data-ui=lyrics-text]', 'maxlength'))
            page.fill('[data-ui=lyrics-text]', 'cancelled')
            page.click('[data-action=lyrics-close]')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.open_setup(page)
            page.fill('[data-ui=display-name]', 'Preserved lyrics')
            page.locator('.vt-tab-setup button[type=submit]').first.click()
            self.settled(page, "SCORE.view.score.tracks.guitar.name==='Preserved lyrics'")
            self.assertEqual(state.song['score']['tracks']['guitar']['lyrics']['text'], raw)
            page.click('[data-action=close-setup]')
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.tracks.guitar.name")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=lyrics]')
            page.fill('[data-ui=lyrics-from]', '2147483647')
            history = len(state.history)
            page.click('[data-ui=lyrics-apply]')
            self.settled(page, 'SCORE.view.score.tracks.guitar.lyrics.from_measure===2147483647')
            self.assertEqual(state.song['score']['tracks']['guitar']['lyrics']['text'], raw)
            self.assertEqual(len(state.history), history + 1)
            self.assertEqual(state.song['score']['tracks']['guitar']['midi'], source['score']['tracks']['guitar']['midi'])
            self.assertEqual(state.mod.native_score['plan'], plan)
            saved = (folder / 'song.yaml').read_bytes()
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.tracks.guitar.lyrics.from_measure===1')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=redo]')
            self.settled(page, 'SCORE.view.score.tracks.guitar.lyrics.from_measure===2147483647')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('[data-action=lyrics]')
            self.assertEqual(state.song['score']['tracks']['guitar']['lyrics']['text'], raw)
            page.click('[data-action=lyrics]')
            page.evaluate("LV.playing=true;SCORE.editor.setPlayhead(null)")
            self.assertTrue(page.is_disabled('[data-ui=lyrics-apply]'))
            page.locator('.vt-tab-lyrics').evaluate("e=>e.dispatchEvent(new Event('submit',{cancelable:true}))")
            self.assertIn('Stop playback', page.inner_text('[data-ui=lyrics-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.evaluate("LV.playing=false;SCORE.editor.setPlayhead(null)")
            page.fill('[data-ui=lyrics-text]', 'x' * 65537)
            page.click('[data-ui=lyrics-apply]')
            self.assertIn('no text was truncated', page.inner_text('[data-ui=lyrics-status]'))
            self.assertEqual(len(page.input_value('[data-ui=lyrics-text]')), 65537)
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.fill('[data-ui=lyrics-text]', 'edited\r\nline\rend')
            page.click('[data-ui=lyrics-apply]')
            self.settled(page, "SCORE.view.score.tracks.guitar.lyrics.text==='edited\\nline\\nend'")
            self.assertEqual(state.song['score']['tracks']['guitar']['lyrics']['text'], 'edited\nline\nend')
            page.click('[data-action=lyrics]')
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.tracks.guitar.lyrics.text!=='edited\\nline\\nend'")
            stale = (folder / 'song.yaml').read_bytes()
            page.click('[data-ui=lyrics-apply]')
            self.assertIn('revision changed', page.inner_text('[data-ui=lyrics-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), stale)
            page.click('[data-action=lyrics-close]')
            page.click('[data-action=lyrics]')
            page.fill('[data-ui=lyrics-text]', '')
            page.click('[data-ui=lyrics-apply]')
            self.settled(page, "SCORE.view.score.tracks.guitar.lyrics.text===''")
            self.assertEqual(state.song['score']['tracks']['guitar']['lyrics'], dict(from_measure=2147483647, text=''))
            page.click('[data-action=lyrics]')
            page.click('[data-action=lyrics-remove]')
            self.settled(page, "!('lyrics' in SCORE.view.score.tracks.guitar)")
            self.assertEqual(state.mod.native_score['plan'], plan)

    def test_chord_generation_settings_order_draft_library_annotation_and_notes(self):
        from tests.test_tablature_sync import score_song
        from vulturetracker.chord_library import read_library
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['patterns']['a']['data'] = ''
        source['score']['ties'] = []
        source['score']['patterns']['b']['beats'] = []
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e]')
            page.click('.vt-tab-grid [data-note=e]')
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'Keep authored label')
            page.click('[data-ui=chord-generator] summary')
            self.assertTrue(page.is_disabled('[data-gen=extension_shift]'))
            for key, value in [('root', '1'), ('quality', 'm7'), ('bass', '4'), ('extension', '13'),
                               ('extension_shift', '1'), ('fifth_shift', '-1'), ('ninth_shift', '1'),
                               ('eleventh_shift', '-1'), ('sharp', 'false'), ('profile', 'inversions')]:
                page.select_option(f'[data-gen={key}]', value)
            page.fill('[data-gen=min_fret]', '3')
            page.fill('[data-gen=max_fret]', '7')
            page.fill('[data-gen=count]', '2')
            page.check('[data-gen=open_strings]')
            with page.expect_response('**/api/chord_generate') as response:
                page.click('[data-action=chord-generate]')
            result = response.value.json()
            self.assertNotIn('error', result, result)
            self.assertEqual(result['spec'], dict(root=1, quality='m7', bass=4, extension=13,
                extension_shift=1, fifth_shift=-1, ninth_shift=1, eleventh_shift=-1, add=False, sharp=False))
            self.assertEqual(result['settings'], dict(profile='inversions', min_fret=3, max_fret=7, open_strings=True, count=2))
            page.wait_for_function("!document.querySelector('[data-action=chord-generate]').disabled")
            page.check('[data-gen=add]')
            self.assertTrue(page.is_disabled('[data-gen=ninth_shift]'))
            self.assertTrue(page.is_disabled('[data-gen=eleventh_shift]'))
            page.select_option('[data-gen=quality]', 'dim')
            self.assertTrue(page.is_disabled('[data-gen=extension]'))
            self.assertFalse(page.is_checked('[data-gen=add]'))
            self.assertEqual(page.input_value('[data-gen=fifth_shift]'), '0')
            page.select_option('[data-gen=quality]', 'M')
            page.select_option('[data-gen=root]', '0')
            page.select_option('[data-gen=bass]', '')
            page.fill('[data-gen=min_fret]', '0')
            page.fill('[data-gen=max_fret]', '5')
            page.fill('[data-gen=count]', '3')
            page.uncheck('[data-gen=open_strings]')
            for profile in ('inversions', 'close-voiced', 'open-voiced', 'normal'):
                page.select_option('[data-gen=profile]', profile)
                with page.expect_response('**/api/chord_generate') as response:
                    page.click('[data-action=chord-generate]')
                result = response.value.json()
                self.assertNotIn('error', result, result)
                page.wait_for_function("!document.querySelector('[data-action=chord-generate]').disabled")
                self.assertEqual(result['settings']['profile'], profile)
                expected = result['chords']
                self.assertGreater(len(expected), 0)
                self.assertEqual(page.locator('[data-generated-index]').count(), len(expected))
                actual_frets = page.locator('[data-generated-index]').evaluate_all(
                    "es=>es.map(e=>[...e.querySelectorAll('svg [data-fret]')].sort((a,b)=>+a.dataset.string-+b.dataset.string).map(n=>+n.dataset.fret))")
                self.assertEqual(actual_frets, [c['frets'] for c in expected])
                self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Keep authored label')
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
                self.assertEqual(len(state.history), 0)
            chosen = expected[0]
            page.click('[data-generated-index="0"]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), chosen['name'])
            self.assertEqual(page.input_value('[data-ui=chord-first]'), '0')
            self.assertEqual([page.input_value(f'[data-chord-string="{i}"]') for i in range(1,7)],
                             ['X' if f < 0 else str(f) for f in chosen['frets']])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-ui=chord-library] summary')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('0 saved')")
            page.fill('[data-ui=library-name]', 'Generated choice')
            page.click('[data-action=library-add]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.startsWith('Library saved')")
            self.assertEqual(read_library()['chords'][0], {**chosen, 'name': 'Generated choice'})
            self.assertEqual(len(state.history), 0)
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.settled(page, '!!SCORE.view.score.patterns.a.beats[0].chord')
            self.assertEqual(state.song['score']['patterns']['a']['beats'][0]['chord'], chosen)
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            page.click('[data-action=undo]')
            self.settled(page, '!SCORE.view.score.patterns.a.beats[0].chord')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=chord-diagram]')
            page.click('[data-action=chord-generate]')
            page.wait_for_selector('[data-generated-index="0"]')
            page.click('[data-generated-index="0"]')
            page.click('[data-action=chord-notes]')
            self.settled(page, '!!SCORE.view.score.patterns.a.beats[0].chord')
            notes = state.song['score']['patterns']['a']['beats'][0]['notes']
            tuning = source['score']['tracks']['guitar']['tuning']
            self.assertEqual([(n['string'], n['pitch']) for n in notes],
                             [(i+1, tuning[i]+f) for i, f in enumerate(chosen['frets']) if f >= 0])
            self.assertEqual(len(state.history), 1)
            saved = (folder / 'song.yaml').read_bytes()
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-beat=chord]')
            page.click('.vt-tab-grid [data-beat=chord][data-string="1"]')
            page.click('[data-action=chord-diagram]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), chosen['name'])
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_chord_generation_delayed_settings_target_revision_and_bounded_refusal(self):
        from tests.test_tablature_sync import score_song
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['patterns']['a']['data'] = ''
        source['score']['ties'] = []
        source['score']['patterns']['b']['beats'] = []
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e]')
            page.click('.vt-tab-grid [data-note=e]')
            page.click('[data-action=chord-diagram]')
            page.click('[data-ui=chord-generator] summary')
            page.fill('[data-ui=chord-name]', 'Draft')
            pending = []
            page.route('**/api/chord_generate', lambda route: pending.append(route))
            for change in ('settings', 'closed'):
                with page.expect_request('**/api/chord_generate'):
                    page.click('[data-action=chord-generate]')
                page.wait_for_function("document.querySelector('[data-action=chord-generate]').disabled")
                held = pending.pop()
                response = held.fetch()
                self.assertEqual(response.status, 200)
                if change == 'settings':
                    page.select_option('[data-gen=profile]', 'inversions')
                else:
                    page.click('[data-action=close-chord-diagram]')
                    page.click('.vt-tab-grid [data-beat=tail][data-string="1"]')
                    page.click('[data-action=chord-diagram]')
                    page.fill('[data-ui=chord-name]', 'Reopened')
                with page.expect_response('**/api/chord_generate') as completed:
                    held.fulfill(response=response)
                self.assertIn('chords', completed.value.json())
                self.assertEqual(page.locator('[data-generated-index]').count(), 0)
            page.unroute('**/api/chord_generate')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=chord-generate]')
            page.wait_for_selector('[data-generated-index="0"]')
            page.fill('[data-ui=beat-text]', 'Changed score')
            page.click('[data-action=beat-text]')
            self.settled(page, "SCORE.view.score.patterns.a.beats.at(-1).text==='Changed score'")
            changed = (folder / 'song.yaml').read_bytes()
            page.click('[data-generated-index="0"]')
            self.assertIn('song or generator settings changed', page.inner_text('[data-ui=generation-status]'))
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Reopened')
            self.assertEqual((folder / 'song.yaml').read_bytes(), changed)
            self.assertEqual(len(state.history), 1)
        from tests.test_tablature import beat, note
        source['module']['channels'] = [dict(name=f'String {i}') for i in range(25)]
        source['score']['tracks']['guitar'].update(tuning=[64]*25, channels=list(range(25)), max_fret=25)
        source['score']['patterns']['a']['beats'] = [beat('dense', [0,1], [note('dense',64,1,0)])]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=dense]')
            page.click('.vt-tab-grid [data-note=dense]')
            page.click('[data-action=chord-diagram]')
            page.click('[data-ui=chord-generator] summary')
            page.click('[data-action=chord-generate]')
            page.wait_for_function("document.querySelector('[data-ui=generation-status]').textContent.includes('limit')")
            self.assertIn('narrow', page.inner_text('[data-ui=generation-status]').lower())
            self.assertEqual(page.locator('[data-generated-index]').count(), 0)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)

    def test_chord_recognition_names_are_ordered_explicit_draft_only_and_spelled(self):
        from tests.test_tablature_sync import score_song
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['score']['ties'] = []
        source['score']['patterns']['b']['beats'] = []
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e]')
            page.click('.vt-tab-grid [data-note=e]')
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'My authored name')
            frets = [1, 2, 1, 3, 4, -1]
            for i, fret in enumerate(frets, 1):
                page.fill(f'[data-chord-string="{i}"]', str(fret) if fret >= 0 else 'X')
            for spelling, expected in [('sharp', 'C#'), ('flat', 'Db')]:
                page.select_option('[data-ui=recognition-spelling]', spelling)
                with page.expect_response('**/api/chord_recognize') as response:
                    page.click('[data-action=chord-recognize]')
                result = response.value.json()
                page.wait_for_function("document.querySelector('[data-ui=recognition-status]').textContent.includes('proposed name(s)')")
                names = [p['name'] for p in result['proposals']]
                self.assertEqual(names[0], expected)
                self.assertEqual(page.locator('[data-ui=recognized-name] option').all_text_contents()[1:], names)
                self.assertEqual(page.input_value('[data-ui=chord-name]'), 'My authored name')
                self.assertTrue(page.is_disabled('[data-action=recognition-apply]'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
                self.assertEqual(len(state.history), 0)
            page.select_option('[data-ui=recognized-name]', '0')
            page.click('[data-action=recognition-apply]')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Db')
            self.assertEqual([page.input_value(f'[data-chord-string="{i}"]') for i in range(1, 7)],
                             ['1', '2', '1', '3', '4', 'X'])
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            self.assertFalse((self.chord_library_dir / 'custom-chords.json').exists())
            for i in range(1, 7):
                page.fill(f'[data-chord-string="{i}"]', 'X')
            page.click('[data-action=chord-recognize]')
            page.wait_for_function("document.querySelector('[data-ui=recognition-status]').textContent.includes('No names found')")
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Db')
            page.click('[data-action=close-chord-diagram]')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_chord_recognition_rejects_delayed_changed_closed_and_stale_results(self):
        from tests.test_tablature_sync import score_song
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['score']['ties'] = []
        source['score']['patterns']['b']['beats'] = []
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=e]')
            page.click('.vt-tab-grid [data-note=e]')
            page.click('[data-action=chord-diagram]')
            for i, fret in enumerate([0, 1, 0, 2, 3, -1], 1):
                page.fill(f'[data-chord-string="{i}"]', str(fret) if fret >= 0 else 'X')
            pending = []
            page.route('**/api/chord_recognize', lambda route: pending.append(route))
            for changed in ('diagram', 'closed'):
                with page.expect_request('**/api/chord_recognize'):
                    page.click('[data-action=chord-recognize]')
                page.wait_for_function("document.querySelector('[data-action=chord-recognize]').disabled")
                held = pending.pop()
                response = held.fetch()
                self.assertEqual(response.status, 200)
                if changed == 'diagram':
                    page.fill('[data-ui=chord-name]', 'Edited while recognizing')
                else:
                    page.click('[data-action=close-chord-diagram]')
                    page.click('.vt-tab-grid [data-beat=tail][data-string="1"]')
                    page.click('[data-action=chord-diagram]')
                    page.fill('[data-ui=chord-name]', 'Reopened target')
                with page.expect_response('**/api/chord_recognize') as completed:
                    held.fulfill(response=response)
                self.assertIn('proposals', completed.value.json())
                self.assertEqual(page.locator('[data-ui=recognized-name] option').count(), 1)
                self.assertTrue(page.is_disabled('[data-action=recognition-apply]'))
                self.assertEqual(page.input_value('[data-ui=chord-name]'),
                                 'Edited while recognizing' if changed == 'diagram' else 'Reopened target')
            page.unroute('**/api/chord_recognize')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)
            for i, fret in enumerate([0, 1, 0, 2, 3, -1], 1):
                page.fill(f'[data-chord-string="{i}"]', str(fret) if fret >= 0 else 'X')
            page.click('[data-action=chord-recognize]')
            page.wait_for_function("document.querySelector('[data-ui=recognition-status]').textContent.includes('proposed name(s)')")
            page.select_option('[data-ui=recognized-name]', '0')
            page.fill('[data-ui=beat-text]', 'Changed score')
            page.click('[data-action=beat-text]')
            self.settled(page, "SCORE.view.score.patterns.a.beats.at(-1).text==='Changed score'")
            changed = (folder / 'song.yaml').read_bytes()
            page.click('[data-action=recognition-apply]')
            self.assertIn('diagram or song changed', page.inner_text('[data-ui=recognition-status]'))
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Reopened target')
            page.click('[data-action=chord-recognize]')
            self.assertIn('song changed', page.inner_text('[data-ui=recognition-status]'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), changed)
            self.assertEqual(len(state.history), 1)

    def test_chord_library_incompatible_shapes_stale_locked_and_corrupt_refuse(self):
        from vulturetracker.chord_library import edit_library, read_library
        from vulturetracker.fileio import lock_file, unlock_file
        source = api.from_yaml(SONG)
        source['score']['tracks']['guitar']['max_fret'] = 12
        with self.page(api.to_yaml(source)) as (page, state, folder):
            shapes = [dict(name='Three strings', first_fret=0, frets=[0, 1, -1]),
                      dict(name='High shape', first_fret=30, frets=[30, 31]),
                      dict(name='Valid shape', first_fret=0, frets=[0, 1])]
            for revision, chord in enumerate(shapes):
                edit_library(dict(op='add', revision=revision, chord=chord))
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-a]')
            page.click('.vt-tab-grid [data-note=note-a]')
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'Keep draft')
            page.fill('[data-chord-string="1"]', '2')
            page.click('[data-ui=chord-library] summary')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('3 saved')")
            for name, message in [('Three strings', 'has 3 strings'), ('High shape', 'maximum fret 12')]:
                page.select_option('[data-ui=library-chord]', name)
                page.click('[data-action=library-load]')
                self.assertIn(message, page.inner_text('[data-ui=library-status]'))
                self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Keep draft')
                self.assertEqual(page.input_value('[data-chord-string="1"]'), '2')
                self.assertEqual(page.locator('[data-ui=chord-strings] input').count(), 2)
            page.select_option('[data-ui=library-chord]', 'Valid shape')
            edit_library(dict(op='rename', revision=3, name='Valid shape', new_name='Concurrent'))
            path = self.chord_library_dir / 'custom-chords.json'
            concurrent = path.read_bytes()
            page.fill('[data-ui=library-name]', 'Wanted')
            page.click('[data-action=library-rename]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('changed; refresh')")
            self.assertEqual(path.read_bytes(), concurrent)
            page.click('[data-action=library-refresh]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('3 saved')")
            page.select_option('[data-ui=library-chord]', 'Concurrent')
            locked = lock_file(path.with_suffix('.lock'))
            self.assertIsNotNone(locked)
            try:
                page.click('[data-action=library-remove]')
                page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('another app')")
                self.assertEqual(path.read_bytes(), concurrent)
            finally:
                unlock_file(locked)
            self.assertEqual(read_library()['revision'], 4)
            path.write_bytes(b'{')
            page.click('[data-action=library-refresh]')
            page.wait_for_function("document.querySelector('[data-ui=library-status]').textContent.includes('Cannot read')")
            self.assertTrue(page.is_disabled('[data-action=library-add]'))
            self.assertTrue(page.is_disabled('[data-action=library-load]'))
            self.assertEqual(path.read_bytes(), b'{')
            self.assertEqual(page.input_value('[data-ui=chord-name]'), 'Keep draft')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), 0)

    def test_chord_note_all_muted_rest_noop_default_entry_and_clear(self):
        from tests.test_tablature_sync import score_song
        from tests.test_tablature import beat
        source = score_song()
        source['samples'][1]['file'] = 'a.wav'
        source['patterns']['a']['data'] = ''
        source['score']['ties'] = []
        source['score']['patterns']['a']['beats'] = [beat('rest', [0, 1], [])]
        source['score']['patterns']['b']['beats'] = []
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            initial_history = len(state.history)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-beat=rest]')
            page.click('.vt-tab-grid [data-beat=rest][data-string="1"]')
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'New muted annotation')
            self.assertIn('whole beat already rests', page.inner_text('[data-ui=chord-notes-preview]'))
            revision = page.evaluate('SCORE.view.revision')
            page.click('[data-action=chord-notes]')
            page.wait_for_selector('.vt-tab-chord', state='hidden')
            self.assertEqual(page.evaluate('SCORE.view.revision'), revision)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.assertEqual(len(state.history), initial_history)
            page.click('[data-action=chord-diagram]')
            page.fill('[data-chord-string="2"]', '0')
            page.click('[data-action=chord-notes]')
            self.settled(page, 'SCORE.view.score.patterns.a.beats[0].notes.length===1')
            n = state.song['score']['patterns']['a']['beats'][0]['notes'][0]
            self.assertEqual((n['pitch'], n['string'], n['velocity']), (59, 2, 95))
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'Muted')
            page.fill('[data-chord-string="2"]', 'X')
            self.assertIn('clears the voice', page.inner_text('[data-ui=chord-notes-preview]'))
            page.click('[data-action=chord-notes]')
            self.settled(page, 'SCORE.view.score.patterns.a.beats[0].notes.length===0')
            self.assertEqual(state.song['score']['patterns']['a']['beats'][0]['chord'],
                             dict(name='Muted', first_fret=0, frets=[-1] * 6))
            page.click('[data-action=chord-diagram]')
            page.fill('[data-ui=chord-name]', 'Annotation only')
            page.fill('[data-ui=chord-velocity]', '128')
            page.locator('.vt-tab-chord button[type=submit]').click()
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].chord.name==='Annotation only'")
            self.assertEqual(state.song['score']['patterns']['a']['beats'][0]['notes'], [])

    def test_sparse_stroke_metadata_controls_both_voices_without_source_rewrite(self):
        from tests.test_tablature import beat, note
        for holder in (0, 1):
            with self.subTest(metadata_voice=holder):
                source = api.from_yaml(SONG)
                source['module']['tempo'] = 120
                source['patterns']['verse'] = dict(rows=48, data='')
                source['score']['patterns']['verse']['beats'] = beats = [
                    beat('chord', [0, 1], [note('hi', 64, 1, 0), note('lo', 59, 2, 0)]),
                    beat('rest', [0, 1], [], value=16, voice=1)]
                beats[holder].update(stroke=dict(direction='down', value=4), pick_stroke='up')
                with self.page(api.to_yaml(source)) as (page, state, folder):
                    before = (folder / 'song.yaml').read_bytes()
                    page.evaluate("tab('tab');setEdit(true)")
                    page.wait_for_selector('.vt-tab-grid [data-note=hi]')
                    self.capture_engraving(page)
                    page.select_option('[data-ui=track]', 'guitar')
                    page.click('.vt-tab-grid [data-note=hi]')
                    for voice in ('0', '1'):
                        page.select_option('[data-ui=voice]', index=int(voice))
                        self.assertEqual(page.input_value('[data-ui=stroke-direction]'), 'down')
                        self.assertEqual(page.input_value('[data-ui=stroke-value]'), '4')
                        self.assertEqual(page.input_value('[data-ui=pick-stroke]'), 'up')
                    self.assertEqual(page.evaluate("""tabRendered.tracks[0].staves[0].bars[0].voices
                        .map(v=>[v.beats[0].brushType,v.beats[0].pickStroke])"""), [[2, 1], [0, 0]])
                    page.select_option('[data-ui=voice]', index=0)
                    self.assertEqual(page.evaluate("""()=>{
                        SCORE.editor.setPlayhead({o:0,occurrence:'occ-verse',row:0,scoreFrame:749,
                            sampleRate:48000,factorQ:65536});
                        return ['hi','lo'].map(id=>document.querySelector('.vt-tab-grid [data-note='+id+']')
                            .classList.contains('playing'));
                    }"""), [False, True])
                    self.assertEqual((folder / 'song.yaml').read_bytes(), before)
                    self.assertNotIn('stroke', state.song['score']['patterns']['verse']['beats'][1 - holder])

    def test_native_grace_chord_mixed_timing_clear_and_uniform_entry(self):
        from tests.test_tablature import beat, note
        source = api.from_yaml(SONG)
        source['patterns']['verse'] = {'rows': 48, 'data': ''}
        source['score']['patterns']['verse']['beats'] = [
            beat('chord', [1, 1], [
                dict(note('high', 64, 1, 0), grace=dict(fret=2, value=16, velocity=47, on_beat=True)),
                dict(note('low', 59, 2, 0), grace=dict(fret=1, value=64, velocity=31))])]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            self.capture_engraving(page)
            page.select_option('[data-ui=track]', 'guitar')
            beats = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats'
            self.assertEqual(page.evaluate(beats + '.filter(b=>b.graceType!==0).length'), 0)
            label = page.evaluate(beats + '.find(b=>!b.isRest).text')
            self.assertEqual(label, 'Grace (mixed timing)')
            self.assertIn('on beat',page.get_attribute('.vt-tab-grid [data-note=high]','title'))
            self.assertIn('before beat',page.get_attribute('.vt-tab-grid [data-note=low]','title'))
            page.click('.vt-tab-grid th [data-at="1/1"]')
            self.assertEqual(page.input_value('[data-ui=grace-kind]'), 'mixed')
            page.select_option('[data-ui=grace-kind]', '')
            page.click('[data-action=grace]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>!n.grace)")
            page.select_option('[data-ui=grace-kind]', 'grace')
            page.fill('[data-ui=grace-fret]', '3')
            page.fill('[data-ui=grace-velocity]', '31')
            page.select_option('[data-ui=grace-value]', '32')
            page.click('[data-action=grace]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.grace?.fret===3)")
            self.assertEqual(page.evaluate(beats + '.filter(b=>b.graceType!==0).map(b=>b.notes.map(n=>n.fret))'), [[3, 3]])
            self.assertEqual(len(state.history), 2)
            for _ in range(2):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_let_ring_same_parent_held_dispatch_live_overlap_and_history(self):
        from tests.test_tablature_sync import let_ring_song
        source = let_ring_song()
        source['samples'][1]['file'] = 'a.wav'
        source['score']['patterns']['a']['beats'][0]['notes'][0].pop('let_ring')
        source['score']['patterns']['a']['beats'][1]['notes'][0].update(pitch=66, string=1, fret=2)
        written = json.loads(json.dumps(source['score']['patterns']['a']['beats']))
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            self.observe_score_dispatch(page, 'held')
            page.evaluate("""()=>{
                tab('tab');setEdit(true);setSpeed(1);
            }""")
            page.wait_for_selector('.vt-tab-grid [data-note=ring]')
            self.capture_engraving(page)
            page.click('.vt-tab-grid [data-note=ring]')
            page.click('[data-action=let-ring]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].notes[0].let_ring")
            plan = state.mod.native_score['plan']
            attacks = [e for e in plan['events'] if e['type'] == 'note_on']
            releases = [e for e in plan['events'] if e['type'] == 'note_off']
            self.assertEqual([(e['id'], e['ch'], e['at'], e.get('hold', False)) for e in attacks],
                             [('first/ring', 0, [0, 1], True), ('first/next', 0, [1, 1], False)])
            self.assertTrue(all(e['at'] == [2, 1] for e in releases))
            self.assertTrue(all(e['velocity'] is None for e in attacks))
            pattern = page.evaluate("""async()=>{
                const r=await fetch('/api/pattern/0?occurrence=first');
                return {status:r.status,body:await r.json()};
            }""")
            self.assertEqual(pattern['status'], 200, pattern)
            self.assertNotIn('error', pattern['body'])
            actual = json.loads(json.dumps(state.song['score']['patterns']['a']['beats']))
            actual[0]['notes'][0].pop('let_ring')
            self.assertEqual(actual, written)
            self.assertEqual(page.evaluate('CUR.row'), 0)
            page.click('.vt-tab-grid [data-note=next]')
            self.assertEqual(page.evaluate('CUR.row'), 12)
            self.assertEqual(page.evaluate("""tabRendered.tracks[0].staves[0].bars[0].voices[0].beats
                .filter(b=>!b.isRest).map(b=>[b.displayStart,b.duration])"""), [[0, 4], [960, 4]])
            start = float(Fraction(*attacks[1]['seconds'])) + .08
            end = float(Fraction(*releases[0]['seconds'])) - .05
            page.evaluate('async()=>{await lvPlay(0,0);LV.pos=null}')
            page.wait_for_function("""({start,end})=>{
                const seconds=(LV.pos?.scoreFrame||0)/(LV.ctx?.sampleRate||1);
                if(!LV.playing||LV.err||!LV.an||seconds<start||seconds>end)return false;
                const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                return Math.max(...x.map(Math.abs))>.0001;
            }""", arg=dict(start=start, end=end))
            try:
                page.wait_for_function("heldPageProbes.some(p=>p.attacks.some(a=>a.id==='first/next'))", timeout=5000)
            except page_fixture.PlaywrightError as error:
                self.fail(f'{error}; '
                          f'diagnostics={page.evaluate("({probes:heldPageProbes,error:LV.err,position:LV.pos})")}')
            probes = page.evaluate('heldPageProbes')
            first = next(p for p in probes if any(a['id'] == 'first/ring' for a in p['attacks']))
            replacement = next(p for p in probes if any(a['id'] == 'first/next' for a in p['attacks']))
            self.assertEqual((first['calls'], first['result'], first['attacks'][0]['hold']), (1, 1, True))
            self.assertEqual((replacement['calls'], replacement['result']), (1, 1))
            voices = {v['id']: v['handles'] for v in replacement['voices']}
            self.assertEqual(set(voices), {'first/ring', 'first/next'})
            self.assertTrue(all(int(h) > 0 for handles in voices.values() for h in handles))
            self.assertNotEqual(voices['first/ring'], voices['first/next'])
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            self.assertEqual(len(state.history), 1)
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.patterns.a.beats[0].notes[0].let_ring")
            self.assertFalse(any(e.get('hold') for e in state.mod.native_score['plan']['events']))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('[data-action=redo]')
            self.settled(page, "SCORE.view.score.patterns.a.beats[0].notes[0].let_ring")
            self.assertTrue(any(e.get('hold') for e in state.mod.native_score['plan']['events']))
            page.click('[data-action=undo]')
            self.settled(page, "!SCORE.view.score.patterns.a.beats[0].notes[0].let_ring")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_concurrent_head_context_dispatch_sources_history_and_reopen(self):
        from tests.test_tablature import beat, note
        from vulturetracker import server
        cases = {
            'trill': ('first', dict(let_ring=True, trill=dict(fret=2, value=16))),
            'picking': ('first', dict(let_ring=True, tremolo_picking=dict(value=16))),
            'before_grace': ('second', dict(grace=dict(fret=3, value=16, velocity=79))),
            'harmonic': ('first', dict(let_ring=True, harmonic=dict(type='semi', data=0))),
        }
        for kind, (edited, effects) in cases.items():
            with self.subTest(kind=kind):
                source = api.from_yaml(SONG)
                source['module']['tempo'] = 60
                source['patterns']['verse'] = dict(rows=48, data='')
                source['samples'][1]['loop'] = dict(start=0, end=RATE // 10)
                source['samples'][2] = dict(file='b.wav', name='Independent source',
                                            loop=dict(start=0, end=RATE // 10))
                source['instruments'] = {1: dict(sample=1), 2: dict(sample=2)}
                source['score']['patterns']['verse']['beats'] = [
                    beat('first', [0, 1], [dict(note('first', 64, 1, 0), instrument=1, velocity=95)]),
                    beat('second', [1, 1], [dict(note('second', 66, 1, 2), instrument=2, velocity=83)]),
                    beat('rest', [2, 1], [])]
                written = source['score']['patterns']['verse']['beats']
                with self.page(api.to_yaml(source)) as (page, state, folder):
                    before = (folder / 'song.yaml').read_bytes()
                    self.observe_score_dispatch(page, 'context')
                    page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
                    page.wait_for_selector('.vt-tab-grid [data-note=first]')
                    self.capture_engraving(page)
                    page.evaluate("""async edit=>{await scoreCommit({
                        op:'note_set',pattern:'verse',beat:edit.id,note:edit
                    })}""", dict(id=edited, **effects))
                    self.settled(page, f"!!SCORE.view.score.patterns.verse.beats[{0 if edited == 'first' else 1}].notes[0].{next(iter(effects))}")
                    changed = (folder / 'song.yaml').read_bytes()
                    plan = state.mod.native_score['plan']
                    attacks = [e for e in plan['events'] if e['type'] == 'note_on']
                    self.assertTrue(all('context' in e for e in attacks), attacks)
                    first = [e for e in attacks if e['note'] == 'first']
                    second = [e for e in attacks if e['note'] == 'second']
                    self.assertEqual({e['ch'] for e in attacks}, {0})
                    self.assertEqual({e['source_instrument'] for e in first}, {1})
                    self.assertEqual({e['source_instrument'] for e in second}, {2})
                    self.assertEqual(len({e['context'] for e in first}), 1)
                    self.assertEqual(len({e['context'] for e in second}), 1)
                    self.assertNotEqual(first[0]['context'], second[0]['context'])
                    overlap = next(e for e in second if e.get('role') == 'grace') if kind == 'before_grace' else second[0]
                    start = float(Fraction(*overlap['seconds'])) + .04
                    first_offs = [e for e in plan['events'] if e['type'] == 'note_off' and e['note'] == 'first']
                    end = float(Fraction(*max(first_offs, key=lambda e: Fraction(*e['at']))['seconds'])) - .04
                    pattern = page.evaluate("""async()=>{
                        const r=await fetch('/api/pattern/0?occurrence=occ-verse');
                        return {status:r.status,body:await r.json()};
                    }""")
                    self.assertEqual(pattern['status'], 200, pattern)
                    self.assertNotIn('error', pattern['body'])
                    positions = [p for p in state.score_view()['positions'] if p['kind'] == 'note']
                    self.assertEqual([(p['note'], p['row'], p['end_row']) for p in positions],
                                     [('first', [0, 1], [12, 1]), ('second', [12, 1], [24, 1])])
                    for identity, row in (('first', 0), ('second', 12)):
                        page.click(f'.vt-tab-grid [data-note={identity}]')
                        self.assertEqual(page.evaluate('CUR.row'), row)
                    self.assertEqual(page.evaluate("""tabRendered.tracks[0].staves[0].bars[0].voices[0].beats
                        .filter(b=>!b.isRest&&!b.graceType).map(b=>b.displayStart)"""), [0, 960])
                    actual = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats']))
                    for key in effects:
                        actual[0 if edited == 'first' else 1]['notes'][0].pop(key)
                    self.assertEqual(actual, written)
                    page.evaluate('async()=>{await lvPlay(0,0);LV.pos=null}')
                    page.wait_for_function("""({start,end})=>{
                        const t=(LV.pos?.scoreFrame||0)/(LV.ctx?.sampleRate||1);
                        if(!LV.playing||LV.err||!LV.an||t<start||t>end)return false;
                        const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                        return Math.max(...x.map(Math.abs))>.0001;
                    }""", arg=dict(start=start, end=end), timeout=10000)
                    with page.expect_response(lambda r: r.url.endswith('/api/uistate')) as reported:
                        page.evaluate('agReportUI()')
                    self.assertEqual(reported.value.status, 200)
                    report = reported.value.request.post_data_json['state']
                    self.assertLess(len(json.dumps(report)), 8192)
                    self.assertNotIn('playbackPlan', report['playback']['position'])
                    self.assertNotIn('visit', report['playback']['position'])
                    page.wait_for_function("id=>contextPageProbes.some(p=>p.attacks.some(a=>a.id===id))",
                                           arg=overlap['id'], timeout=5000)
                    probes = page.evaluate('contextPageProbes')
                    observed = next(p for p in probes if any(a['id'] == overlap['id'] for a in p['attacks']))
                    self.assertEqual((observed['calls'], observed['result']), (1, 1))
                    by_id = {e['id']: e for e in attacks}
                    voices = {v['id']: v['handles'] for v in observed['voices']}
                    old = [identity for identity in voices if by_id.get(identity, {}).get('context') == first[0]['context']]
                    self.assertTrue(old, observed)
                    self.assertIn(overlap['id'], voices)
                    old_handles = {int(h) for identity in old for h in voices[identity]}
                    new_handles = {int(h) for h in voices[overlap['id']]}
                    self.assertTrue(old_handles and new_handles and min(old_handles | new_handles) > 0)
                    self.assertFalse(old_handles & new_handles)
                    if kind == 'harmonic':
                        self.assertEqual(len(voices[first[0]['id']]), len(first[0]['layers']))
                        self.assertGreater(len(old_handles), 1)
                    if kind in ('trill', 'picking'):
                        later = next(e for e in first if e['frame'] > overlap['frame'])
                        page.wait_for_function("id=>contextPageProbes.some(p=>p.attacks.some(a=>a.id===id))",
                                               arg=later['id'], timeout=5000)
                        pulse = page.evaluate("""id=>contextPageProbes
                            .find(p=>p.attacks.some(a=>a.id===id))""", later['id'])
                        attack = next(e for e in pulse['attacks'] if e['id'] == later['id'])
                        self.assertEqual((pulse['calls'], pulse['result'], attack['source'], attack['context']),
                                         (1, 1, 1, first[0]['context']))
                        self.assertFalse(attack['open'])
                        self.assertIn(second[0]['id'], {v['id'] for v in pulse['voices']})
                    self.assertIsNone(page.evaluate('LV.err'))
                    page.evaluate('lvStop()')
                    self.assertEqual(len(state.history), 1)
                    page.click('[data-action=undo]')
                    self.settled(page, f"!SCORE.view.score.patterns.verse.beats[{0 if edited == 'first' else 1}].notes[0].{next(iter(effects))}")
                    self.assertEqual((folder / 'song.yaml').read_bytes(), before)
                    self.assertFalse(any('context' in e for e in state.mod.native_score['plan']['events']))
                    page.click('[data-action=redo]')
                    self.settled(page, f"!!SCORE.view.score.patterns.verse.beats[{0 if edited == 'first' else 1}].notes[0].{next(iter(effects))}")
                    page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
                    state = server.Handler.state
                    page.evaluate("tab('tab');setEdit(true)")
                    page.wait_for_selector('.vt-tab-grid [data-note=first]')
                    self.assertEqual((folder / 'song.yaml').read_bytes(), changed)
                    self.assertEqual({e['source_instrument'] for e in state.mod.native_score['plan']['events']
                                      if e['type'] == 'note_on'}, {1, 2})
                    self.assertTrue(any('context' in e for e in state.mod.native_score['plan']['events']))

    def test_active_voice_expressions_real_controls(self):
        song=self.score_view_song();song['module']['title']='Active voice expressions'
        with self.muted_page(api.to_yaml(song),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            before=list(state.history)
            self.run_active_voice_expressions(page,folder/'song.yaml')
            self.assertEqual(list(state.history),before)

    def test_drum_ornaments_real_controls(self):
        from tests.test_gpimport import TestPercussionOrnamentInterchange as Fixture
        song=Fixture.fixture();song['samples'][2]['file']='a.wav'
        with self.muted_page(api.to_yaml(song),width=1920,height=1080,compact=True) as (page,state,folder):
            self.assertFalse(state.error,state.error)
            self.run_drum_ornaments(page,folder/'song.yaml')

    def test_track_source_pan_setup_same_center_write_mix_and_undo(self):
        from vulturetracker import server
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name='Guitar', pan=32), dict(name='Unused', pan=32)]
        source['score']['tracks']['guitar']['midi'] = dict(
            program=25, bank=3, source_pan=dict(value=63, mixer_pan=32))
        binding = dict(value=63, mixer_pan=32)
        with self.page(api.to_yaml(source)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-0]')
            self.open_setup(page)
            self.assertIn('clearing the program or reassigning channels removes the bindings', page.inner_text('[data-ui=midi-source-pan]'))
            for field, value, condition in [
                    ('display-name', 'Imported guitar', "SCORE.view.score.tracks.guitar.name==='Imported guitar'"),
                    ('midi-program', '26', 'SCORE.view.score.tracks.guitar.midi.program===26'),
                    ('midi-bank', '', "!('bank' in SCORE.view.score.tracks.guitar.midi)")]:
                page.fill(f'[data-ui={field}]', value)
                page.locator('.vt-tab-setup button[type=submit]').first.click()
                self.settled(page, condition)
                self.assertEqual(state.song['score']['tracks']['guitar']['midi']['source_pan'], binding)
            saved = (folder / 'song.yaml').read_bytes()
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-0]')
            self.open_setup(page)
            self.assertEqual(state.song['score']['tracks']['guitar']['midi']['source_pan'], binding)
            page.fill('[data-ui=midi-program]', '')
            page.locator('.vt-tab-setup button[type=submit]').first.click()
            self.settled(page, '!SCORE.view.score.tracks.guitar.midi')
            self.assertNotIn('midi', state.song['score']['tracks']['guitar'])
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.tracks.guitar.midi?.source_pan?.value===63')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.wait_for_function('S.source_pan_channels?.includes(0)')
            page.evaluate("tab('overview')")
            page.click('#mp1')
            page.fill('.typein', '32')
            page.press('.typein', 'Enter')
            page.wait_for_function('!S.mix?.pan')
            page.click('#mp0')
            page.fill('.typein', '32')
            page.press('.typein', 'Enter')
            page.wait_for_function("S.mix?.pan?.['0']===32")
            self.assertEqual(state.song['score']['tracks']['guitar']['midi']['source_pan'], binding)
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.click('#writemix')
            page.wait_for_selector('#diffmodal')
            self.assertIn('source_pan', page.inner_text('#difflines'))
            page.click('#diffmodal .btn.big')
            page.wait_for_function('S.source_pan_channels?.length===0')
            self.assertNotIn('source_pan', state.song['score']['tracks']['guitar']['midi'])
            self.assertEqual(state.song['module']['channels'][0]['pan'], 32)
            page.evaluate("tab('tab')")
            page.wait_for_function('!SCORE.view.score.tracks.guitar.midi.source_pan')
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.tracks.guitar.midi?.source_pan?.value===63')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            self.open_setup(page)
            page.uncheck('[data-ui=auto-channels]')
            page.fill('[data-ui=channels]', '2')
            page.locator('.vt-tab-setup button[type=submit]').first.click()
            self.settled(page, 'SCORE.view.score.tracks.guitar.channels[0]===1')
            self.assertNotIn('source_pan', state.song['score']['tracks']['guitar']['midi'])
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.score.tracks.guitar.midi?.source_pan?.value===63')
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)

    def test_track_midi_assignment_save_preserve_reopen_clear_and_undo(self):
        from vulturetracker import server
        with self.page(NATIVE_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            beats = json.loads(json.dumps(state.song['score']['patterns']))
            events = json.loads(json.dumps(state.mod.native_score['plan']['events']))
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-0]')
            self.open_setup(page)
            self.assertEqual(page.input_value('[data-ui=midi-program]'), '')
            self.assertEqual(page.input_value('[data-ui=midi-bank]'), '')
            page.fill('[data-ui=midi-program]', '127')
            page.fill('[data-ui=midi-bank]', '16383')
            page.click('.vt-tab-setup button[type=submit]')
            self.settled(page, "SCORE.view.score.tracks.guitar.midi?.bank===16383")
            self.assertEqual(state.song['score']['tracks']['guitar']['midi'], {'program': 127, 'bank': 16383})
            self.assertEqual(state.song['score']['patterns'], beats)
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            page.fill('[data-ui=display-name]', 'Export guitar')
            page.click('.vt-tab-setup button[type=submit]')
            self.settled(page, "SCORE.view.score.tracks.guitar.name==='Export guitar'")
            self.assertEqual(state.song['score']['tracks']['guitar']['midi'], {'program': 127, 'bank': 16383})
            saved = (folder / 'song.yaml').read_bytes()
            for field, value in (('midi-program', '128'), ('midi-program', '-1'),
                                 ('midi-program', '1.5'), ('midi-bank', '16384'),
                                 ('midi-bank', '-1'), ('midi-bank', '1.5')):
                page.fill('[data-ui=midi-program]', '127')
                page.fill('[data-ui=midi-bank]', '16383')
                page.fill(f'[data-ui={field}]', value)
                page.click('.vt-tab-setup button[type=submit]')
                self.assertFalse(page.locator(f'[data-ui={field}]').evaluate('e=>e.validity.valid'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.fill('[data-ui=midi-program]', '0')
            page.fill('[data-ui=midi-bank]', '')
            page.click('.vt-tab-setup button[type=submit]')
            self.settled(page, "SCORE.view.score.tracks.guitar.midi?.program===0")
            self.assertEqual(state.song['score']['tracks']['guitar']['midi'], {'program': 0})
            page.evaluate('async path=>{await openSong(path)}', str(folder / 'song.yaml'))
            state = server.Handler.state
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=note-0]')
            self.open_setup(page)
            self.assertEqual(page.input_value('[data-ui=midi-program]'), '0')
            self.assertEqual(page.input_value('[data-ui=midi-bank]'), '')
            self.assertEqual(state.song['score']['patterns'], beats)
            self.assertEqual(state.mod.native_score['plan']['events'], events)
            page.fill('[data-ui=midi-program]', '')
            page.fill('[data-ui=midi-bank]', '400')  # Blank program clears even with a remaining valid bank.
            page.click('.vt-tab-setup button[type=submit]')
            self.settled(page, "!('midi' in SCORE.view.score.tracks.guitar)")
            self.assertNotIn('midi', api.load(folder / 'song.yaml')['score']['tracks']['guitar'])
            self.assertEqual(len(state.history), 4)
            for remaining in range(3, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            self.open_setup(page)
            self.assertEqual(page.input_value('[data-ui=midi-program]'), '')
            self.assertEqual(page.input_value('[data-ui=midi-bank]'), '')

    def test_native_gp_import_ui_retains_annotations_velocity_and_plays(self):
        from tests.test_gpimport import guitarpro, M, native_tab
        from vulturetracker import server
        if guitarpro is None:
            self.skipTest('PyGuitarPro not installed')
        with self.muted_page() as (page, state, folder):
            original = (folder / 'song.yaml').read_bytes()
            fixture = native_tab()
            fixture.measureHeaders[0].marker = M.Marker(title='Verse café', color=M.Color(23, 45, 67))
            fixture.measureHeaders[0].hasDoubleBar = True
            fixture.measureHeaders[1].keySignature = M.KeySignature.DMajor
            fixture.tracks[0].clefTranspose = 12
            fixture.tracks[0].measures[0].voices[0].beats[0].notes[0].durationPercent = .75
            fixture.tracks[0].measures[0].voices[0].beats[0].text = 'Let it breathe <softly>'
            path = folder / 'source.gp5'
            guitarpro.write(fixture, str(path), version=(5, 1, 0))
            source_bytes = path.read_bytes()
            page.evaluate('renderStart()')
            page.wait_for_selector('#imppath')
            page.fill('#imppath', str(path))
            self.assertTrue(page.is_checked('#impnative'))
            with page.expect_response(lambda r: r.url.endswith('/api/import')) as response:
                page.press('#imppath', 'Enter')
            result = response.value.json()
            self.assertNotIn('error', result)
            self.assertEqual(result['path'], str(folder / 'source.yaml'))
            page.wait_for_function(f"!$('startmodal').classList.contains('on') && S?.song?.path==={json.dumps(result['path'])}")
            imported = server.Handler.state
            self.assertEqual(imported.song_path, folder / 'source.yaml')
            saved = api.load(imported.song_path)
            self.assertEqual(saved['score']['measures'][0]['marker'], {'title': 'Verse café', 'color': '#172d43'})
            self.assertTrue(saved['score']['measures'][0]['double_bar'])
            self.assertEqual(saved['score']['measures'][1]['staff']['t1']['key']['fifths'], 2)
            first = saved['score']['patterns']['m1']['beats'][0]
            self.assertEqual(first['text'], 'Let it breathe <softly>')
            self.assertEqual(first['notes'][0]['velocity'], 95)
            self.assertNotIn('volume', first['notes'][0])
            self.assertEqual(len(list((folder / 'source_samples').glob('*.wav'))), 7)
            page.evaluate("scoreScript('/web/alphaTab.min.js')")
            self.capture_engraving(page)
            page.evaluate("tab('tab');setEdit(true)")
            page.wait_for_selector('.vt-tab-grid [data-note=t1_v1_b1_s1]')
            page.click('.vt-tab-grid [data-note=t1_v1_b1_s1]')
            self.assertEqual(page.input_value('[data-ui=beat-text]'), 'Let it breathe <softly>')
            self.assertEqual(page.input_value('[data-ui=dynamics]'), '95')
            self.assertEqual(page.locator('[data-marker]').first.evaluate('e=>e.style.borderLeftColor'), 'rgb(23, 45, 67)')
            page.wait_for_selector('.vt-tab-score svg')
            self.assertIn('Let it breathe <softly>', page.inner_text('.vt-tab-score'))
            self.assertIn('Verse café', page.inner_text('.vt-tab-score'))
            self.assertTrue(page.evaluate('tabRendered.masterBars[0].isDoubleBar'))
            self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars.map(b=>b.keySignature)'), [0, 2])
            page.evaluate('async()=>{setSpeed(1);await lvPlay(0,0)}')
            page.wait_for_function("""()=>{
                if(!LV.playing || LV.err || !LV.an || !LV.pos?.scoreFrame)return false;
                const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                return Math.max(...x.map(Math.abs))>.0001;
            }""")
            self.assertIsNone(page.evaluate('LV.err'))
            page.evaluate('lvStop()')
            imported_bytes = imported.song_path.read_bytes()
            page.fill('[data-ui=beat-text]', 'Editable import')
            page.click('[data-action=beat-text]')
            self.settled(page, "SCORE.view.score.patterns.m1.beats[0].text==='Editable import'")
            edited_bytes = imported.song_path.read_bytes()
            self.assertNotEqual(edited_bytes, imported_bytes)
            self.assertTrue(imported.song['score']['measures'][0]['double_bar'])
            for action, expected in (('undo', imported_bytes), ('redo', edited_bytes), ('undo', imported_bytes)):
                revision = page.evaluate('SCORE.view.revision')
                page.click(f'[data-action={action}]')
                self.settled(page, f'SCORE.view.revision!=={json.dumps(revision)}')
                self.assertEqual(imported.song_path.read_bytes(), expected)
            self.assertEqual(path.read_bytes(), source_bytes)
            self.assertEqual((folder / 'song.yaml').read_bytes(), original)
            self.assertEqual(imported.history, [])

    def test_native_dynamics_presets_custom_chord_inherit_undo_and_live_gain(self):
        """Run after the qualified vt_gain runtime is promoted."""
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module'].update(tempo=120, channels=[{'name': 'High'}, {'name': 'Low'}])
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['pass-1'], []
        source['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
        low = note('low', 59, 2, 0)
        low['volume'] = 23
        source['score']['patterns']['verse']['beats'] = [
            beat('chord', [0, 1], [note('high', 64), low], value=1)]
        with self.muted_page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            original = json.loads(json.dumps(state.song['score']['patterns']['verse']['beats'][0]))
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=high]')
            self.capture_engraving(page)
            rendered = 'tabRendered.tracks[0].staves[0].bars[0].voices[0].beats[0]'
            page.click('.vt-tab-grid [data-note=high]')
            self.assertEqual(page.input_value('[data-ui=dynamics]'), '')
            self.assertEqual(page.input_value('[data-ui=velocity]'), '')
            page.select_option('[data-ui=dynamics]', label='mp')
            self.assertEqual(page.input_value('[data-ui=velocity]'), '63')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].velocity===63")
            self.assertNotIn('velocity', state.song['score']['patterns']['verse']['beats'][0]['notes'][1])
            self.assertIsNone(page.evaluate(rendered + '.dynamics'))
            self.assertIsNone(page.evaluate(rendered + '.text'))
            self.assertIn('string 1=63, string 2=inherit', page.inner_text('[data-ui=velocity-info]'))
            self.assertIn('Velocity: 63', page.get_attribute('.vt-tab-grid [data-note=high]', 'title'))
            saved = (folder / 'song.yaml').read_bytes()
            for invalid in ('128', '-1', '1.5'):
                page.fill('[data-ui=velocity]', invalid)
                page.click('[data-action=velocity]')
                self.assertIn('integer from 0 to 127', page.inner_text('.vt-tab-status'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.fill('[data-ui=velocity]', '73')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].velocity===73")
            self.assertEqual(page.input_value('[data-ui=dynamics]'), 'custom')
            page.click('.vt-tab-grid th [data-at="0/1"]')
            self.assertEqual(page.get_attribute('[data-ui=velocity]', 'placeholder'), 'mixed')
            self.assertEqual(page.input_value('[data-ui=dynamics]'), 'custom')
            saved = (folder / 'song.yaml').read_bytes()
            page.click('[data-action=velocity]')
            self.assertIn('mixed chord', page.inner_text('.vt-tab-status'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), saved)
            page.select_option('[data-ui=dynamics]', label='mf')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.velocity===79)")
            self.assertEqual(len(state.history), 3)
            self.assertEqual(page.evaluate(rendered + '.dynamics'), 4)
            self.assertEqual(page.evaluate(rendered + '.notes.map(n=>n.dynamics)'), [4, 4])
            self.assertIsNone(page.evaluate(rendered + '.text'))
            page.select_option('[data-ui=dynamics]', label='Instrument default')
            page.click('[data-action=velocity]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes.every(n=>n.velocity==null)")
            self.assertEqual(state.song['score']['patterns']['verse']['beats'][0], original)
            self.assertEqual(page.evaluate(rendered + '.dynamics'), 5)
            self.assertIsNone(page.evaluate(rendered + '.text'))

            def rms():
                page.evaluate("async()=>{await lvPlay(0,0);LV.an.fftSize=16384;LV.pos=null}")
                page.wait_for_function("LV.playing && LV.pos?.scoreFrame>LV.ctx.sampleRate*.6 && !LV.loading")
                result = page.evaluate("""()=>{
                    const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                    return {rms:Math.sqrt(x.reduce((sum,v)=>sum+v*v,0)/x.length),error:LV.err};
                }""")
                page.evaluate('lvStop()')
                self.assertIsNone(result['error'])
                return result['rms']

            plain = rms()
            self.assertGreater(plain, .001)
            for velocity in (127, 64, 0, None):
                if velocity == 127:
                    page.select_option('[data-ui=dynamics]', label='fff')
                elif velocity is None:
                    page.select_option('[data-ui=dynamics]', label='Instrument default')
                else:
                    page.fill('[data-ui=velocity]', str(velocity))
                page.click('[data-action=velocity]')
                condition = 'n.velocity==null' if velocity is None else f'n.velocity==={velocity}'
                self.settled(page, f"SCORE.view.score.patterns.verse.beats[0].notes.every(n=>{condition})")
                if velocity in (0, 64):
                    self.assertEqual(page.evaluate(rendered + '.dynamics'), None if velocity == 0 else 3)
                    self.assertIsNone(page.evaluate(rendered + '.text'))
                    self.assertIn(f'string 1={velocity}, string 2={velocity}', page.inner_text('[data-ui=velocity-info]'))
                else:
                    self.assertEqual(page.evaluate(rendered + '.dynamics'), 5 if velocity is None else 7)
                value = rms()
                if velocity == 0:
                    self.assertLess(value, 1e-6)
                else:
                    self.assertAlmostEqual(value / plain, 1 if velocity is None else velocity / 127, delta=.03)
                chord = state.song['score']['patterns']['verse']['beats'][0]
                self.assertEqual(chord['written'], original['written'])
                self.assertNotIn('volume', chord['notes'][0])
                self.assertNotIn('string', chord['notes'][0])
                self.assertEqual(chord['notes'][1]['volume'], 23)
            self.assertEqual(len(state.history), 8)
            for remaining in range(7, -1, -1):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
                self.assertEqual(len(state.history), remaining)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def test_native_pitch_curves_reach_live_audio_after_editor_save(self):
        """Run only after the qualified pitch runtime has been promoted."""
        from tests.test_tablature import beat, note
        source = api.from_yaml(NATIVE_SONG)
        source['module']['tempo'] = 120
        source['samples'][1]['loop'] = {'start': 0, 'end': RATE // 10}
        source['orders'], source['score']['order_ids'], source['score']['ties'] = ['verse'], ['pass-1'], []
        source['score']['patterns']['verse']['beats'] = [
            beat('long', [0, 1], [note('tone', 64)], value=2),
            beat('target', [2, 1], [note('target-note', 67)], value=2)]
        with self.page(api.to_yaml(source)) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            page.evaluate("tab('tab');setEdit(true);setSpeed(1)")
            page.wait_for_selector('.vt-tab-grid [data-note=tone]')
            page.click('.vt-tab-grid [data-note=tone]')

            def frequency():
                page.evaluate("async()=>{await lvPlay(0,0);LV.an.fftSize=8192;LV.pos=null}")
                page.wait_for_function("LV.playing && LV.pos?.scoreFrame>LV.ctx.sampleRate*.35 && !LV.loading")
                result = page.evaluate("""() => {
                    const x=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(x);
                    const crossings=[];let energy=0;
                    for(let i=1;i<x.length;i++){energy+=x[i]*x[i];if(x[i-1]<0&&x[i]>=0)crossings.push(i-1-x[i-1]/(x[i]-x[i-1]));}
                    return {hz:(crossings.length-1)*LV.ctx.sampleRate/(crossings.at(-1)-crossings[0]),
                        rms:Math.sqrt(energy/x.length),error:LV.err,playing:LV.playing};
                }""")
                page.evaluate('lvStop()')
                self.assertIsNone(result['error'])
                self.assertTrue(result['playing'])
                self.assertGreater(result['rms'], .001)
                return result['hz']

            plain = frequency()
            for action, points in [('bend', '0:4, 12:4'), ('tremolo-bar', '0:-2, 12:-2')]:
                page.click(f'[data-action={action}]')
                page.fill('[data-ui=curve-points]', points)
                page.click('[data-ui=curve-apply]')
                field = 'bend' if action == 'bend' else 'tremolo_bar'
                self.settled(page, f"!!SCORE.view.score.patterns.verse.beats[0].notes[0].{field}")
                pitch_event = next(e for e in state.mod.native_score['plan']['events'] if e['type'] == 'pitch')
                expected_ratio = 2 ** ((pitch_event['bend_value'] - 64) * 12 / (64 * 12))
                measured = frequency()
                self.assertAlmostEqual(measured / plain, expected_ratio, delta=.008)
            page.click('[data-action=tremolo-bar]')
            page.click('[data-action=remove-curve]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].tremolo_bar==null")
            page.click('[data-action=vibrato]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].vibrato")
            self.assertTrue(any(e['type'] == 'pitch' for e in state.mod.native_score['plan']['events']))
            page.evaluate("""async()=>{
                window.pitchPositions=[];window.pitchOldMessage=lvMsg;
                lvMsg=m=>{if(m.type==='pos')window.pitchPositions.push({frame:m.scoreFrame,playing:m.playing,factor:m.factorQ});window.pitchOldMessage(m)};
                setSpeed(1.3);lvPatLoop=true;await lvPlay(0,[7,13]);
            }""")
            page.wait_for_function("""LV.playing && !LV.err && pitchPositions.some(p=>p.playing && p.factor===Math.round(65536/1.3)) &&
                pitchPositions.some((p,i)=>i && p.playing && p.frame<pitchPositions[i-1].frame)""")
            self.assertGreater(page.evaluate("""()=>{const a=new Float32Array(LV.an.fftSize);LV.an.getFloatTimeDomainData(a);
                return Math.max(...a.map(Math.abs))}"""), .001)
            page.evaluate('lvStop();lvMsg=window.pitchOldMessage;setSpeed(1)')
            page.click('[data-action=slide]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[0].notes[0].slide")
            self.assertTrue(state.song['score']['patterns']['verse']['beats'][0]['notes'][0]['vibrato'])
            self.assertTrue(any(e['type'] == 'pitch' for e in state.mod.native_score['plan']['events']))
            slid = frequency()
            self.assertGreater(slid / plain, 1.01)
            self.assertLess(slid / plain, 1.21)
            for _ in range(5):
                revision = page.evaluate('SCORE.view.revision')
                page.click('[data-action=undo]')
                self.settled(page, f"SCORE.view.revision!=={json.dumps(revision)}")
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
