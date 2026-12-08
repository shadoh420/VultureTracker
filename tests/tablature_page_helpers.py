"""Shared fixtures and page helpers for split native TAB Playwright tests."""
import os
import shutil
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import contextmanager
from urllib.parse import urlencode, urlsplit
from pathlib import Path
from fractions import Fraction
from unittest import mock
from types import SimpleNamespace

from tests import page_fixture
from tests.test_tablature_syntax import NATIVE_SONG, PRINT_SONG, RAW_SONG, SONG, TIE_SONG
from tests.test_gui import RATE, sine
from vulturetracker import gui, api
from vulturetracker.wavload import write_wav


def tempo_marks(page, selector):
    """Read the actual engraved symbols and numbers, not the automation model."""
    return page.locator(selector).evaluate("""root=>{
        const texts=[...root.querySelectorAll('svg text')], result=[], measure=document.createElement('canvas').getContext('2d');
        const ink=(e,text,offset=0)=>{
            const style=getComputedStyle(e), p=e.getStartPositionOfChar(offset).matrixTransform(e.getScreenCTM());
            measure.font=`${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
            const m=measure.measureText(text);
            return {left:p.x-m.actualBoundingBoxLeft,right:p.x+m.actualBoundingBoxRight,top:p.y-m.actualBoundingBoxAscent};
        };
        texts.forEach((e,i)=>{
            if(!/^ = [0-9]+$/.test(e.textContent)) return;
            const glyph=texts[i-1];
            if(![...glyph.textContent].some(c=>c.charCodeAt(0)>=0xeca2&&c.charCodeAt(0)<=0xecad)) return;
            // The native label starts with a space; its advance box can overlap
            // the music glyph's overhang while the painted '=' remains clear.
            const a=ink(glyph,glyph.textContent), b=ink(e,e.textContent.slice(1),1);
            // Plain quarters use alphaTab's unchanged painter; its tiny-scale
            // bounding ink can overlap horizontally despite separate contours.
            if(a.right<=a.left||b.right<=b.left||(glyph.textContent!=='\ueca5'&&b.left<a.right)) throw Error('Tempo symbol/number ink overlap '+JSON.stringify({glyph:glyph.textContent,a,b}));
            result.push({glyph:glyph.textContent,value:+e.textContent.slice(3),left:a.left,right:b.right,top:b.top});
        });return result;
    }""")


def lyric_boxes(page, selector, words):
    """Check the actual ink, including repeated words, at the rendered scale."""
    boxes = page.locator(selector).evaluate("""(root,words)=>[...root.querySelectorAll('svg text')]
        .filter(e=>words.includes(e.textContent)).map(e=>({text:e.textContent,...e.getBoundingClientRect().toJSON()}))""", words)
    boxes.sort(key=lambda b: (round(b['top'], 1), b['left']))
    assert sorted(b['text'] for b in boxes) == sorted(words), boxes
    gaps = []
    for a, b in zip(boxes, boxes[1:]):
        assert a['width'] > 0 and b['width'] > 0
        if abs(a['top']-b['top']) < min(a['height'], b['height']) / 2:
            gap = b['left']-a['right']
            assert gap >= min(a['height'], b['height']) * .15, (a, b, gap)
            gaps.append(gap)
    return dict(words=len(boxes), min_gap=min(gaps) if gaps else None,
                lines=len({round(b['top'], 1) for b in boxes}))


def articulation_harmonic_boxes(page, selector):
    """The demonstrated combined-label collision must stay separated in real SVG output."""
    boxes = page.locator(selector).evaluate("""root=>[...root.querySelectorAll('svg text')].map(e=>({
        text:e.textContent, ...e.getBoundingClientRect().toJSON()}))""")
    gaps = {}
    for mark, harmonic in (('T', 'A.H.'), ('S', 'N.H.'), ('P', 'S.H.')):
        marks = [b for b in boxes if b['text'] == mark or b['text'].endswith(' · '+mark)]
        labels = [b for b in boxes if b['text'] == harmonic]
        assert marks and len(labels) == 1, (mark, marks, labels)
        b = labels[0]
        a = min(marks, key=lambda a: abs(a['top']-b['top']))
        assert a['width'] > 0 and b['width'] > 0
        gap = max(b['top']-a['bottom'], a['top']-b['bottom'])
        assert gap >= 1, (mark, harmonic, a, b)
        gaps[mark+'/'+harmonic] = gap
    return gaps



NATIVE_RAW_SONG = """\
module: {title: Native raw preview, tempo: 137, speed: 2, channels: [{name: High}, {name: Low}]}
samples:
  1: {file: a.wav, name: Guitar}
patterns:
  verse:
    rows: 48
    data: |
""" + ''.join(
    f'      {i:02d}: ' + {
        0: 'C-5 01 ... ... | B-4 01 ... V40',
        4: '... .. ... ... | === .. ... ...',
        8: '... .. ... ... | B-4 01 ... ...',
        12: '=== .. ... ... | B-4 01 ... ...',
        16: '... .. ... ... | ^^^ .. ... ...',
        20: '... .. ... ... | B-4 01 ... ...',
    }.get(i, '... .. ... ... | ... .. ... ...') + '\n'
    for i in range(48)
) + """\
  unplayed:
    rows: 48
    data: |
      00: ... .. ... ... | B-4 01 ... ...
orders: [verse, verse, verse]
score:
  version: 1
  tracks:
    guitar: {tuning: [64, 59], channels: [0, 1], instrument: 1}
  order_ids: [pass-1, pass-2, pass-3]
  patterns:
    verse:
      row_step: [1, 12]
      beats:
        - {id: exact, track: guitar, voice: 0, at: [4, 13], written: {value: 8, tuplet: [13, 8]}, notes: [{id: exact-note, pitch: 64, string: 1, fret: 0}]}
  ties: []
"""

def roll_scroll(page, selector):
    """Scroll a ROLL element into view, let the onscroll re-render settle, and return its fresh rect.

    #rollscroll re-renders the whole roll on scroll, so a held Playwright handle can be
    detached mid-action; query afresh in the page instead."""
    page.wait_for_selector(selector, state='attached')
    return page.evaluate("""s=>new Promise(r=>{document.querySelector(s).scrollIntoView({block:'nearest',inline:'nearest'});
        requestAnimationFrame(()=>requestAnimationFrame(()=>{const b=document.querySelector(s).getBoundingClientRect();
            r({x:b.x,y:b.y,width:b.width,height:b.height})}))})""", selector)


NATIVE_TRANSFORM_SONG = NATIVE_SONG.replace(
    'channels: [{name: Guitar}]', 'channels: [{name: Guitar}, {name: Raw}]'
).replace("  verse: {rows: 48, data: ''}", '  verse:\n    data: |\n' + ''.join(
    f'      {i:02d}: ' + {
        3: '... .. v17 V40 | ... .. ... ...',
        7: '... .. ... ... | C-5 01 v23 X80',
        8: '... .. ... ... | === .. ... ...',
    }.get(i, '... .. ... ... | ... .. ... ...') + '\n'
    for i in range(48)
).rstrip())



class TablaturePageBase:
    """Shared Playwright server/score harness and reusable interaction helpers (not a TestCase)."""

    @contextmanager
    def muted_page(self, *args, **kwargs):
        with self.page(*args, muted=True, **kwargs) as result:
            yield result

    @staticmethod
    def roll_gesture_song():
        source = api.from_yaml(SONG)
        source['patterns'] = {
            name: dict(rows=48, data='\n'.join(
                f'{row:02d}: ... .. ... ... | ' + {24:'C-5 01 ... ...',36:'=== .. ... ...',40:'... .. ... X80'}
                .get(row,'... .. ... ...') for row in range(48)))
            for name in ('a','b')}
        source['orders'] = ['a','b','a']
        source['score']['order_ids'] = ['a-first','b-first','a-repeat']
        source['score']['tracks']['guitar'].update(tuning=[64],channels=[0])
        source['score']['patterns'] = {
            name: dict(row_step=[1,12], beats=[
                dict(id=name+'-beat',track='guitar',voice=0,at=[1,13],
                     written=dict(value=4),notes=[
                         dict(id=name+'-note',pitch=64,string=1,fret=0,staccato=True)])])
            for name in ('a','b')}
        return api.to_yaml(source)

    @staticmethod
    def begin_roll_drag(page, *, resize=False, raw=False):
        channel = 1 if raw else 0
        page.evaluate(f"tab('pattern');setEdit(true);setCursor(0,0,{channel},0);showPattern(0)")
        page.wait_for_function("PAT.order===0 && PAT.occurrence==='a-first' && PAT.rows && PAT.revision && PAT.score_positions?.length")
        page.evaluate("if(!ROLL.on)rollToggle()")
        selector = '#roll .rnote[data-row="24"]' if raw else '#roll .rnote[data-score-id="a-first/a-note"]'
        box = roll_scroll(page, selector)
        scale = page.evaluate('zf()')
        x = box['x'] + box['width'] - 2*scale if resize else box['x'] + min(box['width']/2, 10*scale)
        y = box['y'] + box['height']/2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + (6 if raw else 12)*page.evaluate('ROLL.RW')*scale, y)

    @staticmethod
    def track_roll_song():
        # Guitar voices 1 and 2 sound the same pitch at once on different strings/channels.
        # A later bass note at that pitch and a raw note on a trackless channel stay ghosts.
        source = api.from_yaml(SONG)
        source['module']['channels'] = [dict(name=n) for n in ('High','Low','Bass','Raw')]
        source['patterns'] = {'a': dict(rows=48, data='\n'.join(
            f'{row:02d}: ' + ' | '.join(['... .. ... ...']*3 + [
                {36:'E-5 01 ... ...',44:'=== .. ... ...'}.get(row,'... .. ... ...')]) for row in range(48)))}
        source['orders'] = ['a','a']
        score = source['score']
        score['order_ids'] = ['a-1','a-2']
        score['tracks'] = {'guitar': dict(tuning=[64,59],channels=[0,1],capo=0,instrument=1),
                           'bass': dict(name='Bass',tuning=[52],channels=[2],capo=0,instrument=1)}
        beat = lambda bid, track, voice, at, nid, string, fret, volume: dict(
            id=bid, track=track, voice=voice, at=at, written=dict(value=4),
            notes=[dict(id=nid, pitch=64, string=string, fret=fret, volume=volume)])
        score['patterns'] = {'a': dict(row_step=[1,12], beats=[
            beat('g-v0','guitar',0,[0,1],'g0',1,0,40), beat('g-v1','guitar',1,[0,1],'g1',2,5,20),
            beat('b-v0','bass',0,[2,1],'b0',1,12,30)])}
        score['ties'] = []
        return api.to_yaml(source)

    @staticmethod
    def open_track_roll(page, notes=3):
        page.evaluate("tab('pattern');setEdit(true);setCursor(0,0,0,0);showPattern(0)")
        page.wait_for_function("PAT.order===0 && PAT.native && PAT.revision && PAT.score_positions?.filter(p=>p.kind==='note').length==="+str(notes))
        page.evaluate("if(!ROLL.on)rollToggle()")
        page.select_option('#roll-scope','track')
        page.wait_for_function("""rollTrack()==='guitar' && ['a-1/g0','a-1/g1'].every(id=>
            document.querySelector(`#roll [data-score-id="${id}"]`) && document.querySelector(`#rollvel [data-score-id="${id}"]`))""")

    @staticmethod
    def roll_hit(page, selector, *, resize=False):
        """Pointer coordinates on an element, and whether that element is what the point actually hits."""
        box, scale = roll_scroll(page, selector), page.evaluate('zf()')
        x = box['x'] + box['width'] - 2*scale if resize else box['x'] + min(box['width']/2, 10*scale)
        y = box['y'] + box['height']/2
        hit = page.evaluate("([x,y,s])=>document.elementFromPoint(x,y)===document.querySelector(s)", [x, y, selector])
        return x, y, hit

    @staticmethod
    def roll_point(page, pitch, row, lane=0):
        """Viewport point of a ROLL pitch row (and lane) at a fractional pattern row."""
        roll_scroll(page, f'#roll [data-roll-pitch="{pitch}"]')
        return page.evaluate("""([pitch,row,lane])=>{const r=$('roll').getBoundingClientRect(),z=zf();
            return [r.left+(40+row*ROLL.RW)*z,r.top+((ROLL.hi-pitch)*ROLL.pitchHeight+lane*ROLL.PH+ROLL.PH/2)*z]}""", [pitch, row, lane])

    @staticmethod
    def piano_song():
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name=f'String {i}') for i in range(3)]
        score = source['score']
        score['tracks']['guitar'].update(tuning=[60,64,55], channels=[0,1,2], capo=2, max_fret=10)
        score['ties'] = []
        score['patterns']['verse']['beats'] = [
            dict(id=f'voice-{v}', track='guitar', voice=v, at=[1,1], written=dict(value=8),
                 notes=[dict(id=f'n{v}', pitch=66, string=v+1, fret=4 if v == 0 else 0,
                             velocity=0, staccato=True)])
            for v in range(2)] + [
                dict(id='rest', track='guitar', voice=0, at=[2,1], written=dict(value=4), notes=[], text='Keep me')]
        source['patterns']['bridge'] = dict(rows=48, data='')
        source['orders'][1] = 'bridge'
        return source

    @staticmethod
    def fit_song(insufficient=False):
        from tests.test_tablature import TestPlaceFitCommand
        source = api.from_yaml(NATIVE_SONG)
        source['module']['channels'] = [dict(name='High'), dict(name='Low')]
        source['score']['tracks']['guitar'].update(tuning=[64,59], channels=[0,1])
        source['score']['ties'] = []
        model, _ = TestPlaceFitCommand().fixture(insufficient)
        source['score']['patterns']['verse']['beats'] = model['score']['patterns']['A']['beats']
        return source

    @staticmethod
    def open_panel(page, name, action=None):
        """Open a TAB side panel afresh: its button toggles, so an open panel is closed and reopened."""
        if page.is_visible(f'form.vt-tab-panel[data-panel="{name}"]'):
            page.click(f'[data-action="{action or name}"]')
        page.click(f'[data-action="{action or name}"]')

    @staticmethod
    def open_setup(page):
        """Open Track setup with fresh fields: the button toggles, so an open panel is closed and reopened."""
        if page.is_visible('.vt-tab-setup:not(.vt-tab-lyrics):not(.vt-tab-chord):not(.vt-tab-curve)'):
            page.click('[data-action=setup]')
        page.click('[data-action=setup]')

    def check_side_panels(self, page, note):
        """Every TAB side panel opens from its button, which also closes it, has one ✕ Close at its top and closes on
        Escape (the owner could not close Measures). `note` is a grid note for the chord and curve panels."""
        names = page.evaluate("[...document.querySelectorAll('form.vt-tab-panel')].map(f => f.dataset.panel)")
        self.assertEqual(sorted(names), ['chord', 'curve', 'lyrics', 'measures', 'properties', 'setup', 'transpose'])
        openers = {'properties': 'properties', 'setup': 'setup', 'lyrics': 'lyrics', 'measures': 'measures', 'transpose': 'transpose',
                   'chord': 'chord-diagram', 'curve': 'bend'}
        for name, action in openers.items():
            with self.subTest(panel=name):
                form = f'form.vt-tab-panel[data-panel="{name}"]'
                hidden = lambda: page.evaluate(f"document.querySelector('{form}').hidden")

                def open_():
                    if name in ('chord', 'curve'):
                        page.click(f'.vt-tab-grid [data-note="{note}"]')
                    page.click(f'[data-action="{action}"]')
                    self.assertFalse(hidden())
                self.assertEqual(page.evaluate(f"[...document.querySelector('{form}').children].filter(c => c.matches('.vt-tab-close')).length"), 1)
                self.assertTrue(page.evaluate(f"document.querySelector('{form}').firstElementChild.matches('.vt-tab-close')"))
                open_()
                page.click(f'[data-action="{action}"]')   # the button toggles
                self.assertTrue(hidden())
                open_()
                page.click(f'{form} > .vt-tab-close')
                self.assertTrue(hidden())
                open_()
                page.locator(f'{form} input, {form} select, {form} textarea').first.focus()
                page.keyboard.press('Escape')   # also with focus in a field
                self.assertTrue(hidden())

    @staticmethod
    def four_bar_song():
        """A four-bar guitar piece like the owner's four-bars example: one pattern and one 4/4 measure per bar."""
        tuning, bars = [64, 59, 55, 50, 45, 40], [[(2, 1), (1, 0), (1, 3), (1, 0)], [(4, 3), (3, 2), (2, 1), (3, 2)],
                                                  [(3, 0), (2, 0), (2, 3), (2, 0)], [(2, 1), (1, 0), (1, 3), (2, 1)]]
        names, ids = ['C', 'F', 'G', 'C2'], ['bar1', 'bar2', 'bar3', 'bar4']
        return {'module': {'title': 'Four-bar TAB example', 'tempo': 90, 'speed': 2, 'channels': [{'name': f'String {i + 1}'} for i in range(6)]},
                'samples': {1: {'file': 'a.wav', 'name': 'Guitar'}}, 'instruments': {1: {'sample': 1}},
                'patterns': {n: {'rows': 48, 'data': ''} for n in names}, 'orders': names,
                'score': {'version': 1, 'tracks': {'guitar': {'name': 'Guitar', 'tuning': tuning, 'capo': 0, 'instrument': 1, 'channels': list(range(6))}},
                          'order_ids': ids, 'ties': [],
                          'patterns': {n: {'row_step': [1, 12], 'beats': [
                              dict(id=f'beat{i}', track='guitar', voice=0, at=[i, 1], written=dict(value=4, dots=0, tuplet=[1, 1]),
                                   notes=[dict(id=f'note{i}', pitch=tuning[s - 1] + f, string=s, fret=f, velocity=95)])
                              for i, (s, f) in enumerate(bars[b])]} for b, n in enumerate(names)},
                          'measures': [dict(id=o, meter=[4, 4], **{'from': dict(occurrence=o, at=[0, 1]), 'to': dict(occurrence=o, at=[4, 1])})
                                       for o in ids]}}

    @staticmethod
    def duration_boundary_song():
        """The logged boundary selection: a final sixteenth rest and the next bar's sixteenth note."""
        import copy
        song = TablaturePageBase.four_bar_song()
        song['module']['title'] = 'Duration boundary editing'
        for visit, name in enumerate(('G', 'C2')):
            beats = []
            for index, original in enumerate(song['score']['patterns'][name]['beats']):
                beat = copy.deepcopy(original)
                beat['id'] = f'copy_visit{visit}_beat{index}'
                beat['notes'][0]['id'] = f'copy_visit{visit}_note{index}'
                beat['written'] = dict(value=8, dots=1, tuplet=[1, 1])
                beats.extend([beat, dict(id=f'rest_copy_visit{visit}_beat{index}', track='guitar', voice=0,
                    at=[index * 4 + 3, 4], written=dict(value=16, dots=0, tuplet=[1, 1]), notes=[])])
            song['score']['patterns'][name]['beats'] = beats
        head = song['score']['patterns']['C2']['beats'][0]
        head['written'] = dict(value=16, dots=0, tuplet=[1, 1])
        head['notes'][0].update(pitch=55, string=5, fret=10, channel=3)
        song['score']['patterns']['C2']['beats'].append(dict(id='rest_copy_visit1_beat0_2', track='guitar', voice=0,
            at=[1, 4], written=dict(value=8, dots=0, tuplet=[1, 1]), notes=[]))
        return song

    def duration_boundary_edits(self, page, song_path):
        """Shared by the real page and final packaged check; each edit gets one exact-source Undo."""
        original = song_path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('[data-ui=track]', state='attached')
        self.capture_engraving(page)
        page.select_option('[data-ui=track]', 'guitar')
        for fit in (False, True):
            for action, value in (('shorter', 32), ('longer', 8)):
                page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
                self.click_tab_lane(page, 2, 7, 5)
                self.settled(page, 'SCORE.view.order===2')
                page.keyboard.down('Shift')
                try:
                    self.click_tab_lane(page, 3, 0, 5)
                finally:
                    page.keyboard.up('Shift')
                self.settled(page, "document.querySelectorAll('.vt-tab-selection').length===2")
                page.set_checked('[data-ui=fit]', fit)
                with page.expect_request('**/api/score_command') as request:
                    page.click(f'[data-action={action}]')
                self.assertEqual(request.value.post_data_json['ui_context']['fit'], fit)
                self.settled(page, f"SCORE.view.score.patterns.C2.beats.find(b=>b.id==='copy_visit1_beat0').written.value==={value}")
                status = page.inner_text('.vt-tab-status')
                self.assertNotIn('refused', status)
                if action == 'longer':
                    self.assertIn('kept at the previous duration', status)
                self.assertEqual(page.evaluate("SCORE.view.score.patterns.G.beats.find(b=>b.id==='rest_copy_visit0_beat3').written.value"),
                                 16 if action == 'longer' else 32)
                # The API refresh completes before alphaTab's postRenderFinished paints the range.
                self.settled(page, "tabRenderApi.boundsLookup?.isFinished&&document.querySelector('.vt-tab-score').dataset.bars==='4'&&document.querySelectorAll('.vt-tab-selection').length==="
                             + ('4' if action == 'shorter' else '2'))
                page.click('[data-action=undo]')
                self.settled(page, "SCORE.view.score.patterns.C2.beats.find(b=>b.id==='copy_visit1_beat0').written.value===16")
                page.wait_for_function("tabRenderApi.boundsLookup?.isFinished&&document.querySelector('.vt-tab-score').dataset.bars==='4'")
                self.assertEqual(song_path.read_bytes(), original)
        self.assertFalse(errors, errors)

    @staticmethod
    def tied_duration_song():
        """A bar-line sustain, room to lengthen its continuation, and an independent lower voice."""
        song = TablaturePageBase.four_bar_song()
        song['module']['title'] = 'Tied duration editing'
        for pattern, index in (('C', 3), ('F', 0)):
            song['score']['patterns'][pattern]['beats'][index]['notes'] = [
                dict(id=f'tie_{pattern}', pitch=64, string=1, fret=0, velocity=95)]
        song['score']['patterns']['F']['beats'][1]['notes'] = []
        song['score']['patterns']['F']['beats'].append(dict(id='lower', track='guitar', voice=1,
            at=[0, 1], written=dict(value=1, dots=0, tuplet=[1, 1]),
            notes=[dict(id='low', pitch=40, string=6, fret=0, velocity=95)]))
        song['score']['ties'] = [{'from': dict(occurrence='bar1', note='tie_C'),
                                  'to': dict(occurrence='bar2', note='tie_F')}]
        return song

    def tied_duration_edits(self, page, song_path):
        """Real duration controls, shared with the packaged check; every change has exact-source Undo."""
        original = song_path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)")
        self.settled(page, 'SCORE.view?.score&&SCORE.editor')
        self.capture_engraving(page)
        page.select_option('[data-ui=track]', 'guitar')
        peer = None
        for fit in (False, True):
            for action, value, dots, tuplet in (('shorter', 8, 0, [1, 1]), ('longer', 2, 0, [1, 1]),
                                                ('dots', 4, 1, [1, 1]), ('tuplet', 4, 0, [3, 2])):
                page.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
                self.click_tab_lane(page, 1, 0, 1)
                self.settled(page, 'SCORE.view.order===1')
                if peer is None:
                    peer = page.evaluate("SCORE.view.score.patterns.F.beats.find(b=>b.id==='lower')")
                page.set_checked('[data-ui=fit]', fit)
                with page.expect_request('**/api/score_command') as request:
                    if action in ('shorter', 'longer'):
                        page.click(f'[data-action={action}]')
                    else:
                        page.locator('#tab-editor').focus()
                        page.keyboard.press('*' if action == 'dots' else '/')
                self.assertEqual(request.value.post_data_json['ui_context']['fit'], fit)
                expected = dict(value=value, dots=dots, tuplet=tuplet)
                self.settled(page, "JSON.stringify(SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat0').written)==="
                             + json.dumps(json.dumps(expected, separators=(',', ':'))))
                self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
                self.assertEqual(page.evaluate('SCORE.view.score.ties.length'), 1)
                self.assertEqual(page.evaluate("SCORE.view.score.patterns.F.beats.find(b=>b.id==='lower')"), peer)
                self.settled(page, "tabRenderApi.boundsLookup?.isFinished&&document.querySelector('.vt-tab-grid [data-note=\"tie_F\"]').getAttribute('aria-pressed')==='true'")
                self.assertEqual(page.input_value('[data-ui=duration]'), str(value))
                page.click('[data-action=undo]')
                self.settled(page, "SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat0').written.value===4&&SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat0').written.dots===0&&SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat0').written.tuplet[0]===1")
                self.assertEqual(song_path.read_bytes(), original)
        for ranged in (False, True):
            page.wait_for_function('tabRenderApi.boundsLookup?.isFinished')
            self.click_tab_lane(page, 0, 3, 1)
            self.settled(page, 'SCORE.view.order===0')
            if ranged:
                page.keyboard.down('Shift')
                try:
                    self.click_tab_lane(page, 1, 0, 1)
                finally:
                    page.keyboard.up('Shift')
                self.settled(page, "document.querySelectorAll('.vt-tab-selection').length===3")
            page.click('[data-action=shorter]')
            self.settled(page, "SCORE.view.score.patterns.C.beats.find(b=>b.id==='beat3').written.value===8&&SCORE.view.score.ties.length===0")
            self.assertIn('1 tie removed; separated notes play normally.', page.inner_text('.vt-tab-status'))
            self.assertEqual(page.evaluate("SCORE.view.score.patterns.F.beats.find(b=>b.id==='lower')"), peer)
            # The full-bar peer keeps the existing F rest in the phrase, alongside both new tails.
            self.settled(page, "tabRenderApi.boundsLookup?.isFinished&&" + ("document.querySelectorAll('.vt-tab-selection').length===6" if ranged
                         else "document.querySelector('.vt-tab-grid [data-note=\"tie_C\"]').getAttribute('aria-pressed')==='true'"))
            if ranged:
                self.assertEqual(page.evaluate("SCORE.view.score.patterns.F.beats.find(b=>b.id==='beat0').written.value"), 8)
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.ties.length===1&&SCORE.view.score.patterns.C.beats.find(b=>b.id==='beat3').written.value===4")
            self.assertEqual(song_path.read_bytes(), original)
        self.assertFalse(errors, errors)

    @staticmethod
    def everyday_rhythm_song():
        """Two editable note/rest phrases, a lower voice, and two untouched response bars."""
        song = TablaturePageBase.four_bar_song()
        song['module']['title'] = 'Everyday rhythm editing'
        for name in ('C', 'F'):
            phrase = []
            for i, beat in enumerate(song['score']['patterns'][name]['beats']):
                beat['written']['value'] = 8
                phrase.extend([beat, dict(id=f'rest{i}', track='guitar', voice=0, at=[2 * i + 1, 2],
                    written=dict(value=8, dots=0, tuplet=[1, 1]), notes=[])])
            song['score']['patterns'][name]['beats'] = phrase
        song['score']['patterns']['C']['beats'].append(dict(id='lower', track='guitar', voice=1,
            at=[0, 1], written=dict(value=1, dots=0, tuplet=[1, 1]),
            notes=[dict(id='low', pitch=40, string=6, fret=0, velocity=95)]))
        song['score']['patterns']['G']['beats'] = [b for b in song['score']['patterns']['G']['beats'] if b['id'] != 'beat2']
        song['score']['patterns']['G']['beats'].append(dict(id='peer-rest', track='guitar', voice=1,
            at=[0, 1], written=dict(value=1, dots=0, tuplet=[1, 1]), notes=[]))
        song['patterns']['C2']['data'] = '00: ... .. ... X40\n'
        return song

    def everyday_rhythm_edits(self, page, song_path):
        """A sustained editing session, shared with the packaged check, without reselecting after each edit."""
        original = song_path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('[data-ui=track]', state='attached')
        self.capture_engraving(page)
        page.select_option('[data-ui=track]', 'guitar')
        if page.locator('.vt-tab-inspector').get_attribute('open') is None:
            page.locator('.vt-tab-inspector > summary').click()
        original_revision = page.evaluate('SCORE.view.revision')
        rendered = "window.tabRendered&&SCORE.view.revision===" + json.dumps(original_revision) + \
            "&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished&&document.querySelector('.vt-tab-score').dataset.bars==='4'"
        for fit in (False, True):
            page.wait_for_function(rendered)
            self.click_tab_lane(page, 0, 0, 2)
            self.settled(page, 'SCORE.view.order===0')
            page.keyboard.down('Shift')
            try:
                self.click_tab_lane(page, 1, 7, 3)
            finally:
                page.keyboard.up('Shift')
            self.settled(page, "document.querySelectorAll('.vt-tab-selection').length===17")
            peer = page.evaluate("SCORE.view.score.patterns.C.beats.find(b=>b.id==='lower')")
            page.set_checked('[data-ui=fit]', fit)
            changed_bytes = []
            for action, value, dots, tuplet, highlights in (
                    ('longer', 4, 0, [1, 1], 9), ('shorter', 8, 0, [1, 1], 17),
                    ('dots', 8, 1, [1, 1], None), ('tuplet', 8, 1, [3, 2], None)):
                with page.expect_request('**/api/score_command') as request:
                    if action in ('longer', 'shorter'):
                        page.click(f'[data-action={action}]')
                    else:
                        page.locator('#tab-editor').focus()
                        page.keyboard.press('*' if action == 'dots' else '/')
                self.assertEqual(request.value.post_data_json['ui_context']['fit'], fit)
                self.settled(page, "['C','F'].every(p=>SCORE.view.score.patterns[p].beats.filter(b=>b.voice===0&&b.notes.length).every(b=>"
                    + f"b.written.value==={value}&&b.written.dots==={dots}&&b.written.tuplet[0]==={tuplet[0]}))")
                self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
                self.assertEqual(page.evaluate("SCORE.view.score.patterns.C.beats.find(b=>b.id==='lower')"), peer)
                self.settled(page, 'tabRenderApi.boundsLookup?.isFinished' +
                             (f"&&document.querySelectorAll('.vt-tab-selection').length==={highlights}" if highlights else ''))
                changed_bytes.append(song_path.read_bytes())
                # Copy must see a complete phrase, including current rest fills, after every duration change.
                page.click('[data-action=copy]')
                page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied ')")
            page.fill('[data-ui=velocity]', '63')
            page.click('[data-action=velocity]')
            self.settled(page, "['C','F'].every(p=>SCORE.view.score.patterns[p].beats.filter(b=>b.voice===0).every(b=>b.notes.every(n=>n.velocity===63)))")
            self.assertEqual(page.evaluate("SCORE.view.score.patterns.C.beats.find(b=>b.id==='lower')"), peer)
            self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
            page.click('[data-action=copy]')
            page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied ')")
            saved = song_path.read_bytes()
            page.click('[data-action=undo]')
            self.settled(page, "SCORE.view.score.patterns.C.beats.find(b=>b.id==='beat0').notes[0].velocity===95")
            self.assertEqual(song_path.read_bytes(), changed_bytes[-1])
            page.click('[data-action=redo]')
            self.settled(page, "SCORE.view.score.patterns.C.beats.find(b=>b.id==='beat0').notes[0].velocity===63")
            self.assertEqual(song_path.read_bytes(), saved)
            for _ in range(5):
                page.click('[data-action=undo]')
                self.settled(page, '!EDQ.n')
            self.assertEqual(song_path.read_bytes(), original)
        # An invalid bar's implicit gap enables Free and preserves the following note's duration.
        page.wait_for_function(rendered)
        self.click_tab_lane(page, 2, 0, 3)
        self.settled(page, 'SCORE.view.order===2')
        peer_rest = page.evaluate("SCORE.view.score.patterns.G.beats.find(b=>b.id==='peer-rest')")
        page.check('[data-ui=fit]')
        page.select_option('[data-ui=dots]', '2')
        page.click('[data-action=duration]')
        self.settled(page, "SCORE.view.score.patterns.G.beats.find(b=>b.id==='beat0').written.dots===2&&SCORE.view.score.patterns.G.beats.find(b=>b.id==='beat1').written.value===4")
        self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
        self.assertEqual(page.evaluate("SCORE.view.score.patterns.G.beats.find(b=>b.id==='beat1').at"), [7, 4])
        self.assertEqual(page.evaluate("SCORE.view.score.patterns.G.beats.find(b=>b.id==='beat3').at"), [11, 4])
        self.assertEqual(page.evaluate("SCORE.view.score.patterns.G.beats.find(b=>b.id==='peer-rest')"), peer_rest)
        self.assertEqual(page.input_value('[data-ui=dots]'), '2')
        page.click('[data-action=undo]')
        self.settled(page, "SCORE.view.score.patterns.G.beats.find(b=>b.id==='beat0').written.dots===0")
        self.assertEqual(song_path.read_bytes(), original)
        # Ordinary no-room and bar-end choices are visible no-ops, not an error or a new history entry.
        for bar, beat, string in ((3, 0, 2), (3, 3, 2)):
            page.wait_for_function(rendered)
            self.click_tab_lane(page, bar, beat, string)
            self.settled(page, f'SCORE.view.order==={bar}')
            for fit in (False, True):
                page.set_checked('[data-ui=fit]', fit)
                page.click('[data-action=longer]')
                self.settled(page, "document.querySelector('.vt-tab-status').textContent.includes('unchanged')")
                self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
                self.assertEqual(page.input_value('[data-ui=duration]'), '4')
                self.assertEqual(song_path.read_bytes(), original)
        self.assertFalse(errors, errors)

    def complete_section_edits(self, page, song_path):
        """Compose, arrange and vary sixteen bars through real controls; shared with the package check."""
        original = song_path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(error.stack or str(error)))
        page.on('requestfailed', lambda request: print('section request failed:', request.method,
            urlsplit(request.url).path, request.failure) if request.failure != 'net::ERR_ABORTED' else None)
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('[data-ui=track]', state='attached')
        self.capture_engraving(page)
        page.select_option('[data-ui=track]', 'guitar')
        if page.locator('.vt-tab-inspector').get_attribute('open') is None:
            page.locator('.vt-tab-inspector > summary').click()
        self.settled(page, 'SCORE.view?.native')
        original_revision = page.evaluate('SCORE.view.revision')
        snapshots = [(original, original_revision)]

        def rendered():
            self.settled(page, 'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')

        def select(first, last, first_beat=0, last_beat=3):
            rendered()
            self.click_tab_lane(page, first, first_beat, 2)
            self.settled(page, f'SCORE.view.order==={first}')
            page.keyboard.down('Shift')
            try:
                self.click_tab_lane(page, last, last_beat, 2)
            finally:
                page.keyboard.up('Shift')
            self.settled(page, f'SCORE.view.order==={last}&&document.querySelectorAll(".vt-tab-selection").length>1')

        def edit(selector, endpoint='score_command', remember=True):
            with page.expect_response('**/api/' + endpoint) as response:
                page.click(selector)
            result = response.value.json()
            self.assertTrue(result.get('ok'), result)
            self.settled(page, 'SCORE.view.revision===' + json.dumps(result['revision']))
            self.assertNotIn('refused', page.inner_text('.vt-tab-status'))
            if remember:
                snapshots.append((song_path.read_bytes(), result['revision']))
            return result

        def undo(expected):
            page.click('[data-action=undo]')
            self.settled(page, 'SCORE.view.revision===' + json.dumps(expected[1]))
            self.assertEqual(song_path.read_bytes(), expected[0])

        select(0, 3)
        for total in (8, 12, 16):
            result = edit('[data-action=repeat]')
            self.assertEqual(page.evaluate('SCORE.view.orders.length'), total)
            self.assertEqual(len(result['selection']['range']), 4)
            self.assertGreater(page.locator('.vt-tab-selection').count(), 15)
        self.open_panel(page, 'measures')
        page.fill('[data-ui=ops-from]', '13')
        page.fill('[data-ui=ops-to]', '16')
        page.fill('[data-ui=ops-destination]', '5')
        before_orders = page.evaluate('SCORE.view.orders')
        edit('[data-action=measure-move]')
        self.assertEqual(page.evaluate('SCORE.view.orders'), before_orders[:4] + before_orders[12:] + before_orders[4:12])
        page.click('[data-action=close-measures]')
        select(12, 15)
        self.open_panel(page, 'transpose')
        self.assertEqual(page.input_value('[data-ui=transpose-scope]'), 'selection')
        self.assertTrue(page.is_disabled('[data-ui=transpose-all]'))
        page.fill('[data-ui=transpose-semitones]', '2')
        edit('.vt-tab-transpose button[type=submit]')
        page.click('[data-action=close-transpose]')
        edit('[data-action=shorter]')
        page.click('[data-action=copy]')
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied ')")
        page.fill('[data-ui=velocity]', '78')
        edit('[data-action=velocity]')
        self.assertTrue(page.evaluate("SCORE.view.orders.slice(12).every(p=>SCORE.view.score.patterns[p].beats.filter(b=>b.voice===0&&b.track==='guitar').every(b=>b.notes.every(n=>n.velocity===78)))"))
        # Changing the second bar to5/4 splits crossing bass notes and preserves sounding events (State check).
        rendered()
        self.click_tab_lane(page, 1, 0, 2)
        self.settled(page, 'SCORE.view.order===1')
        self.open_panel(page, 'measures')
        measure_id = page.evaluate('SCORE.view.score.measures[1].id')
        page.select_option('[data-ui=measure]', measure_id)
        page.fill('[data-ui=meter-n]', '5')
        edit('.vt-tab-measures button[type=submit]')
        self.assertEqual(page.evaluate('SCORE.view.score.measures[1].meter'), [5, 4])
        page.fill('[data-ui=ops-from]', '9')
        page.fill('[data-ui=ops-to]', '9')
        page.fill('[data-ui=ops-count]', '2')
        edit('[data-action=measure-add-before]')
        self.assertEqual(page.evaluate('SCORE.view.orders.length'), 18)
        page.fill('[data-ui=ops-from]', '9')
        page.fill('[data-ui=ops-to]', '10')
        edit('[data-action=measure-remove]')
        self.assertEqual(page.evaluate('SCORE.view.orders.length'), 16)
        page.click('[data-action=close-measures]')
        undo(snapshots[-2])
        page.click('[data-action=redo]')
        self.settled(page, 'SCORE.view.revision===' + json.dumps(snapshots[-1][1]))
        self.assertEqual(song_path.read_bytes(), snapshots[-1][0])
        for snapshot in reversed(snapshots[:-1]):
            undo(snapshot)

        # Boundary ties no longer block whole-phrase rest, delete and clean operations.
        for action in ('rest', 'delete', 'delete-beat', 'clean-beat'):
            select(0, 1)
            edit('[data-action=' + action + ']', remember=False)
            source = page.evaluate('SCORE.view.score')
            for name in ('C', 'F'):
                beats = source['patterns'][name]['beats']
                if action == 'delete-beat':
                    self.assertEqual(beats, [])
                else:
                    self.assertTrue(all(not b['notes'] for b in beats if action == 'clean-beat' or b.get('voice', 0) == 0))
            self.assertFalse(source['ties'])
            undo(snapshots[0])

        # Copy the head of an external tie, then replace the first quarter of a destination half note.
        rendered()
        self.click_tab_lane(page, 1, 3, 2)
        self.settled(page, 'SCORE.view.order===1')
        page.click('[data-action=copy]')
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied ')")
        self.click_tab_lane(page, 2, 0, 2)
        self.settled(page, 'SCORE.view.order===2')
        edit('[data-action=paste-span]', endpoint='score', remember=False)
        self.assertTrue(page.evaluate("SCORE.view.score.patterns.G.beats.some(b=>b.id.startsWith('copy_')&&b.written.value===4&&b.notes.length)"))
        self.assertTrue(page.evaluate("SCORE.view.score.patterns.G.beats.some(b=>b.id==='n1'&&b.at[0]===2)"))
        page.click('[data-action=copy]')
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied ')")
        undo(snapshots[0])

        rendered()
        self.click_tab_lane(page, 0, 0, 2)
        self.settled(page, 'SCORE.view.order===0')
        edit('[data-action=move-beats-right]', remember=False)
        self.assertEqual(page.evaluate('SCORE.view.orders.length'), 5)
        self.assertGreater(page.evaluate('SCORE.view.score.ties.length'), 1)
        undo(snapshots[0])
        self.assertFalse(errors, errors)

    def check_render_export_it_pitch_controls(self, whammy):
        from tests.test_tablature_sync import native_pitch_it_song, native_whammy_it_song, pitch_render_metrics
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song = native_whammy_it_song() if whammy else native_pitch_it_song()
        song['samples'][1]['file'] = 'a.wav'
        flags = ('tremolo_bar',) * 3 if whammy else ('bend', 'vibrato', 'slide')
        edits = [(beat['notes'][0]['id'], flag, beat['notes'][0].pop(flag))
                 for beat, flag in zip(song['score']['patterns']['a']['beats'], flags)]
        with mock.patch.object(page_fixture, 'sine', lambda _: tone(441)), self.muted_page(api.to_yaml(song)) as (page, state, folder):
            page.evaluate("tab('tab');setEdit(true)")
            for index, (identity, flag, value) in enumerate(edits):
                page.wait_for_selector(f'.vt-tab-grid [data-note={identity}]')
                page.click(f'.vt-tab-grid [data-note={identity}]')
                page.click(f'[data-action={flag.replace("_", "-")}]')
                if flag in ('bend', 'tremolo_bar'):
                    page.fill('[data-ui=curve-points]', ', '.join(f"{p['position']}:{p['value']}" for p in value['points']))
                    page.click('[data-ui=curve-apply]')
                self.settled(page, f'SCORE.view.score.patterns.a.beats[{index}].notes[0].{flag}')
            before = (folder / 'song.yaml').read_bytes(), len(state.history)
            page.click('[data-t=export]')
            page.select_option('#export-format', 'it')
            page.fill('#export-dest', str(folder / 'pitch-output'))
            page.fill('#export-name', 'pitch')
            page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)", timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'), 'done', page.evaluate('S.export'))
            self.assertIn('IT pitch:', page.inner_text('#export-result'))
            data = (folder / 'pitch-output/pitch.it').read_bytes()
            pair = api.prepare_playback(folder / 'song.yaml', sample_rate=48000)
            renders = []
            for backing, plan in [(pair['backing_it'], pair['plan']), (data, None)]:
                with LoadedModule(backing, 48000, 1, plan=plan) as module:
                    renders.append(module.render(rate=48000, oversample=1, max_seconds=2))
            metrics = pitch_render_metrics(*renders, 48000, whammy=whammy, plan=pair['plan'])
            self.assertLess(metrics['mixed' if whammy else 'slide']['cents'], 38.5, metrics)
            self.assertLess(max(metrics['cycle_error_cents']), 75, metrics)
            self.assertLess(abs(metrics['plain'][1]), .5, metrics)
            self.assertEqual(((folder / 'song.yaml').read_bytes(), len(state.history)), before)

    def check_render_export_native_it(self, repeated, percussion=False, techniques=False):
        """Drive the real export control, then reopen editable IT cells without a native playback plan."""
        from tests.test_tablature_sync import it_cells
        song = self.four_bar_song()
        if percussion:
            from tests.test_tablature_sync import native_percussion_it_song
            song = native_percussion_it_song()
            if techniques:
                from tests.test_tablature_sync import native_technique_it_song
                song = native_technique_it_song()
                first = song['score']['patterns']['a']['beats'][0]['notes'][0]
                first.pop('ghost')
                first.pop('staccato')
            for sample in song['samples'].values():
                sample['file'] = 'a.wav'
            song['score']['measures'][1]['repeat_close'] = 1
        elif repeated:
            song['score']['measures'][0]['repeat_open'] = True
            song['score']['measures'][1].update(repeat_close=1, endings=[1])
            song['score']['measures'][2]['endings'] = [2]
        with self.muted_page(api.to_yaml(song)) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            if techniques:
                page.evaluate("tab('tab');setEdit(true)")
                page.wait_for_selector('.vt-tab-grid [data-note=n0]')
                page.click('.vt-tab-grid [data-note=n0]')
                for flag in ('ghost', 'staccato'):
                    page.click(f'[data-action={flag}]')
                    self.settled(page, f'SCORE.view.score.patterns.a.beats[0].notes[0].{flag}')
                    self.assertEqual(page.get_attribute(f'[data-action={flag}]', 'aria-pressed'), 'true')
            before = (folder / 'song.yaml').read_bytes(), len(state.history)
            destination = folder / 'it-output'
            page.click('[data-t=export]')
            page.select_option('#export-format', 'it')
            page.fill('#export-dest', str(destination))
            page.fill('#export-name', 'four-bars')
            page.click('#export-go')
            page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)", timeout=20000)
            self.assertEqual(page.evaluate('S.export.status'), 'done', page.evaluate('S.export'))
            self.assertTrue(page.inner_text('#export-result').startswith('done · 1/1 files'))
            cells, rows, seconds = it_cells((destination / 'four-bars.it').read_bytes())
            attacks = [(r, n, v) for r, ch, n, v, *_ in cells if n is not None and n < 120]
            if percussion:
                from vulturetracker.itreader import read_it
                module, _ = read_it((destination / 'four-bars.it').read_bytes())
                self.assertEqual(module.instruments[1].keymap[36], (60, 2))
                self.assertEqual(module.instruments[1].keymap[42], (62, 3))
                self.assertEqual(module.instruments[2].keymap[100], (48, 3))
                self.assertEqual((len(attacks), rows), (22, 192))
                self.assertAlmostEqual(seconds, 6 if techniques else 8, delta=.01)
                expected = [(r, n, v) for r, ch, n, v, *_ in it_cells(api.compile_song(folder / 'song.yaml')[0])[0]
                            if n is not None and n < 120]
            else:
                expected_rows = 240 if repeated else 192
                self.assertEqual(len(attacks), expected_rows // 12)
                self.assertEqual(attacks[:4], [(0, 60, 48), (12, 64, 48), (24, 67, 48), (36, 64, 48)])
                self.assertEqual(rows, expected_rows)
                self.assertAlmostEqual(seconds, expected_rows * 2 * 2.5 / 90, delta=0.01)
                expected = [(round(Fraction(*e['at']) * 12), e['pitch'], 48)
                            for e in state.mod.native_score['plan']['events'] if e['type'] == 'note_on']
            self.assertEqual(attacks, expected)
            if techniques:
                from vulturetracker.openmpt import LoadedModule
                from tests.test_pipeline import left, rms
                pair = api.prepare_playback(folder / 'song.yaml', sample_rate=48000)
                with LoadedModule(pair['backing_it'], 48000, 1, plan=pair['plan']) as native:
                    reference = left(native.render(rate=48000, oversample=1, max_seconds=6))
                with LoadedModule((destination / 'four-bars.it').read_bytes(), 48000, 1) as standalone:
                    actual = left(standalone.render(rate=48000, oversample=1, max_seconds=6))
                self.assertAlmostEqual(rms(actual) / rms(reference), 1, delta=.04)
                self.assertIn((6, 0, 255, None, 0, 0), cells)  # the enabled staccato actually releases early
                self.assertIn((0, 0, 64, 40, 0, 0), cells)  # the enabled ghost uses performed velocity
            self.assertEqual(((folder / 'song.yaml').read_bytes(), len(state.history)), before)

    # Reuse the existing server/browser fixture without inheriting its test cases.
    @contextmanager
    def page(self, *args, compact=False, score_view='page', muted=False, **kwargs):
        with tempfile.TemporaryDirectory() as library_dir, mock.patch(
                'vulturetracker.chord_library.user_dir', return_value=Path(library_dir)):
            self.chord_library_dir = Path(library_dir)
            with page_fixture.open_page(*args, muted=muted, **kwargs) as result:
                if score_view == 'page':
                    # Geometry/editing fixtures explicitly use the original single-track sounding-pitch view.
                    # Fresh-install defaults are exercised separately with score_view=None.
                    result[0].evaluate("""localStorage.setItem('vt.scoreView',JSON.stringify({layout:'page',scale:100,
                        notation:'both',multitrack:false,compact:false,chordNames:true,chordDiagrams:true,
                        dynamics:true,pitch:'concert'}))""")
                if not compact:
                    # Existing feature tests exercise the optional controls.
                    # Direct-score tests use compact=True to test collapsed editing panels.
                    result[0].locator('#pat-advanced').evaluate('(e)=>e.open=true')
                    result[0].evaluate("""() => {
                        const expand=()=>{const inspector=document.querySelector('.vt-tab-inspector');
                            if(!inspector)return false;
                            inspector.open=true;document.querySelector('.vt-tab-grid-details').open=true;return true;};
                        if(!expand()){const observer=new MutationObserver(()=>{if(expand())observer.disconnect()});
                            observer.observe(document.body,{childList:true,subtree:true});}
                    }""")
                yield result

    def observe_score_dispatch(self, page, mode):
        """Observe the real ABI dispatch; AudioWorklet fetches bypass browser routing."""
        flag, dispatch, prefix = {'held': ('hasHolds', 'dispatchHeld', 'held'),
                                  'context': ('hasContexts', 'dispatchContexts', 'context')}[mode]
        worklet_url = f'{urlsplit(page.url).scheme}://{urlsplit(page.url).netloc}/engine-worklet.js'
        response = page.request.get(worklet_url)
        self.assertEqual(response.status, 200)
        script, anchor = response.text(), 'this.E = E;'
        self.assertEqual(script.count(anchor), 1)
        probe = """
                  const probePort=this.port, originalEvents=E.Song.prototype.scoreEvents;
                  E.Song.prototype.scoreEvents=function(...args){
                    const s=this.score;
                    if(!s?.FLAG)return originalEvents.apply(this,args);
                    const frame=s.frame, attacks=s.events.slice(s.index).filter(e=>e.frame===frame&&e.type==='note_on');
                    const dispatch=s.DISPATCH;let calls=0,result=null;
                    s.DISPATCH=(...values)=>{calls++;result=dispatch(...values);return result};
                    try{return originalEvents.apply(this,args)}
                    finally{
                      s.DISPATCH=dispatch;
                      if(calls&&attacks.length)probePort.postMessage({
                        type:'PREFIX-page-probe',frame,rate:s.rate,calls,result,
                        attacks:attacks.map(e=>({id:e.id,ch:e.ch,hold:e.hold===true,
                          source:e.source_instrument,head:e.source_id||e.id,role:e.role,
                          context:e.context,open:e.context_open,close:e.context_close,
                          pulse:e.pulse,layers:e.layers?.length||1})),
                        voices:[...s.voices].map(([id,h])=>({id,handles:(Array.isArray(h)?h:[h]).map(String)}))
                      });
                    }
                  };
        """.replace('FLAG', flag).replace('DISPATCH', dispatch).replace('PREFIX', prefix)
        page.evaluate("""script=>{
                const add=AudioWorklet.prototype.addModule;
                AudioWorklet.prototype.addModule=function(url,...args){
                    if(String(url)!=='/engine-worklet.js')return add.call(this,url,...args);
                    const blob=URL.createObjectURL(new Blob([script],{type:'text/javascript'}));
                    return add.call(this,blob,...args).finally(()=>URL.revokeObjectURL(blob));
                };
        }""", script.replace(anchor, anchor + probe))
        page.evaluate("""prefix=>{
            window[prefix+'PageProbes']=[];const old=lvMsg;
            lvMsg=m=>{if(m.type===prefix+'-page-probe')window[prefix+'PageProbes'].push(m);old(m)};
        }""", prefix)

    def run_notation_options(self,page,path):
        from tests.test_score_collection_page import TestScoreCollectionPage
        from vulturetracker import notation_export,tgimport
        original=path.read_bytes()
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        settings=dict(track=2,measureFrom=2,measureTo=3,score=False,tablature=True,trackName=False,
                      trackGroup=True,lyrics=False,text=False,chordDiagram=False,version='2.14.0')
        def set_options(prefix):
            for key,value in settings.items():
                selector=f'#{prefix}-ly-{key}'
                if isinstance(value,bool): page.locator(selector).set_checked(value)
                else: page.fill(selector,str(value))
        expected=notation_export.native_to_lilypond(api.from_yaml(original.decode()),
            tgimport._raw(api.from_yaml(original.decode())),settings=settings)[0]
        with tempfile.TemporaryDirectory(prefix='vt-notation-options-') as temporary:
            folder=Path(temporary)
            page.click('[data-t=export]');page.select_option('#export-format','ly')
            self.assertTrue(page.is_visible('#export-lilypond'))
            set_options('export')
            page.uncheck('#export-stems');page.fill('#export-dest',str(folder));page.fill('#export-name','selected-part')
            page.click('#export-go')
            page.wait_for_function('S.export?.status==="done"&&S.export.files?.some(p=>p.endsWith("selected-part.ly"))',timeout=30000)
            self.assertEqual((folder/'selected-part.ly').read_text(encoding='utf-8'),expected)
            collection=TestScoreCollectionPage()
            page.evaluate('collectionOpen()')
            collection.scan(page,path.parent)
            page.fill('#collection-filter',path.name)
            page.locator('#collection-files input[type=checkbox]').check()
            page.select_option('#collection-format','ly');set_options('collection')
            previous=page.evaluate("localStorage.getItem('vt-delivery-settings')")
            try:
                page.get_by_role('button',name='Remember delivery settings',exact=True).click()
                page.reload();page.wait_for_function('S?.song?.facts')
                page.evaluate('collectionOpen()')
                self.assertEqual(page.evaluate('lilypondSettings("collection")'),settings)
                collection.scan(page,path.parent);page.fill('#collection-filter',path.name)
                page.locator('#collection-files input[type=checkbox]').check()
                result=collection.convert(page,folder/'batch','ly')['results'][0]
                self.assertEqual(result['status'],'done',result)
                self.assertEqual(Path(result['files'][0]).read_text(encoding='utf-8'),expected)
                page.click('#collection-close')
            finally:
                page.evaluate("v=>{if(v===null)localStorage.removeItem('vt-delivery-settings');else localStorage.setItem('vt-delivery-settings',v)}",previous)
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual(errors,[])
        return dict(single_and_batch_settings=True,persisted_options=True,source_unchanged=True,page_errors=errors)

    @staticmethod
    def score_view_song():
        from tests.test_tablature_sync import complete_song_seed
        song=complete_song_seed();song['module']['title']='Score view modes'
        for sample in song['samples'].values():sample['file']='a.wav'
        song['score']['patterns']['C']['beats'][0]['chord']=dict(name='C',first_fret=1,frets=[0,1,0,2,3,-1])
        return song

    @staticmethod
    def compact_score_song():
        song=TablaturePageBase.score_view_song();song['module']['title']='Compact score spacing'
        song['module']['tempo']=120
        pattern=song['score']['patterns']['C']
        pattern['beats']=[b for b in pattern['beats'] if b['track']!='guitar' or b['voice']==1]
        specs=[([0,1],4,0,[1,1]),([1,1],8,0,[1,1]),([3,2],4,1,[1,1]),
               ([3,1],8,0,[3,2]),([10,3],8,0,[3,2]),([11,3],8,0,[3,2])]
        for i,(at,value,dots,tuplet) in enumerate(specs):
            pattern['beats'].append(dict(id=f'compact{i}',track='guitar',voice=0,at=at,
                written=dict(value=value,dots=dots,tuplet=tuplet),notes=[
                    dict(id=f'compact-note{i}',pitch=60,string=2,fret=1,velocity=95)]))
        lead=[b for b in song['score']['patterns']['F']['beats'] if b['track']=='guitar' and b['voice']==0]
        for b in lead[:2]:b['chord']=dict(name='C major',first_fret=1,frets=[0,1,0,2,3,-1])
        lead[0]['notes'][0]['grace']=dict(fret=0,value=16,velocity=79,transition='none',on_beat=True,dead=False)
        lead[2]['notes'][0]['bend']=dict(points=[dict(position=0,value=0),dict(position=12,value=2)])
        # A later bar introduces shorter notes after the earlier bars were laid out.
        later=song['score']['patterns']['G']['beats']
        first=next(b for b in later if b['track']=='guitar' and b['voice']==0 and b['at']==[0,1])
        later[:]=[b for b in later if not(b['track']=='guitar' and b['voice']==0 and b['at']==[0,1])]
        for i in range(4):
            later.append(dict(id=f'dense{i}',track='guitar',voice=0,at=[i,4],
                written=dict(value=16,dots=0,tuplet=[1,1]),notes=first['notes'] if i==0 else [
                    dict(id=f'dense-note{i}',pitch=60,string=2,fret=1,velocity=95)]))
        return song

    def run_compact_score(self,page,path):
        original=path.read_bytes();errors=[];writes=[]
        page.set_viewport_size(dict(width=1920,height=1080))
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda r:writes.append(r.url) if '/api/score_' in r.url and r.method=='POST' else None)
        saved=page.evaluate("localStorage.getItem('vt.scoreView')")
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        for selector in ('.vt-tab-view','.vt-tab-inspector'):
            if not page.locator(selector).evaluate('e=>e.open'):page.locator(selector+' > summary').click()
        page.select_option('[data-ui=track]','guitar');page.select_option('[data-ui=staff-mode]','select')
        self.capture_engraving(page)
        def rendered():
            self.settled(page,'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        def change(field,value):
            count=page.evaluate('window.tabRenderCount||0');control=page.locator('[data-ui=view-'+field+']')
            if (control.is_checked() == value if isinstance(value,bool) else control.input_value() == str(value)):
                return
            if isinstance(value,bool):control.set_checked(value)
            elif field=='scale':control.fill(str(value));control.press('Tab')
            else:control.select_option(value)
            page.wait_for_function('n=>(window.tabRenderCount||0)>n',arg=count);rendered()
        def gaps():
            return page.evaluate("""() => {
                const beats=tabRendered.tracks[0].staves[0].bars[0].voices[0].beats;
                const xs=beats.map(b=>tabRenderApi.boundsLookup.findBeats(b).at(-1).onNotesX);
                return xs.slice(1).map((x,i)=>x-xs[i]);
            }""")
        change('multitrack',False);change('scale',100)
        change('layout','horizontal');change('notation','tab')
        normal=gaps();change('compact',True);compact=gaps()
        self.assertTrue(all(x>0 for x in compact),compact)
        self.assertLess(abs(compact[0]/compact[1]-1),abs(normal[0]/normal[1]-1),(normal,compact))
        self.assertAlmostEqual(compact[0],compact[2],delta=1)
        geometry=page.evaluate("""() => tabRendered.tracks[0].staves[0].bars.map(bar=>{
            const info=tabRenderApi.renderer.instance.layout.getRendererForBar('tab',bar).layoutingInfo;
            const springs=[...info.springs.values()].sort((a,b)=>a.timePosition-b.timePosition);
            return springs.map((s,i)=>({space:1/s.springConstant,floor:s.postSpringWidth+(springs[i+1]?.preSpringWidth||0)}));
        })""")
        for bar in geometry:
            for spring in bar:self.assertGreaterEqual(spring['space']+1e-8,spring['floor'])
        self.assertAlmostEqual(geometry[0][0]['space'],21,delta=1e-6)
        self.assertAlmostEqual(geometry[0][1]['space'],20,delta=1e-6)
        self.assertAlmostEqual(geometry[0][2]['space'],21,delta=1e-6)
        self.assertEqual(path.read_bytes(),original);self.assertEqual(writes,[])
        # A real reload retains the presentation choice without creating history.
        page.reload();page.wait_for_function('S&&!S.rendering');page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('.vt-tab-score svg')
        for selector in ('.vt-tab-view','.vt-tab-inspector'):
            if not page.locator(selector).evaluate('e=>e.open'):page.locator(selector+' > summary').click()
        self.assertTrue(page.locator('[data-ui=view-compact]').is_checked())
        self.capture_engraving(page);change('scale',80)
        smaller=gaps();self.assertLess(smaller[0],compact[0])
        change('multitrack',True)
        self.assertTrue(page.locator('[data-ui=view-compact]').is_disabled())
        change('multitrack',False)
        self.assertFalse(page.locator('[data-ui=view-compact]').is_disabled())
        self.assertTrue(page.locator('[data-ui=view-compact]').is_checked())
        change('layout','page');change('notation','both');change('scale',100)
        page.set_viewport_size(dict(width=1280,height=900))
        page.wait_for_function('tabRenderApi.boundsLookup?.isFinished')
        self.assertEqual(path.read_bytes(),original);self.assertEqual(writes,[])
        # Font metrics can make the narrow page trigger the existing chord-label
        # width guard. Follow its instruction before testing edit hit targets.
        page.set_viewport_size(dict(width=1920,height=1080))
        change('scale',80);change('scale',100)
        self.assertNotIn('need more width',page.locator('.vt-tab-status').inner_text())
        # Georgia is absent on Linux. Its serif fallback exposed page justification
        # shrinking compact label spacing below the glyph collision minimum.
        page.evaluate("""() => new Promise(resolve=>{
            const api=tabRenderApi;
            api.settings.display.resources.elementFonts.get(alphaTab.NotationElement.EffectChordNames).families=['Times New Roman','serif'];
            api.postRenderFinished.on(()=>resolve());api.updateSettings();api.render();
        })""")
        self.assertFalse(page.locator('.vt-tab-score .at-surface').evaluate('e=>e.hidden'))
        gap, floor = page.evaluate("""() => {
            const bar=tabRendered.tracks[0].staves[0].bars[1],beats=bar.voices[0].beats.filter(b=>b.hasChord),
                info=tabRenderApi.renderer.instance.layout.getRendererForBar('tab',bar).layoutingInfo,
                springs=[...info.springs.values()].sort((a,b)=>a.timePosition-b.timePosition);
            return [tabRenderApi.boundsLookup.findBeat(beats[1]).onNotesX-tabRenderApi.boundsLookup.findBeat(beats[0]).onNotesX,
                springs[0].postSpringWidth+springs[1].preSpringWidth];
        }""")
        self.assertGreaterEqual(gap+1e-6,floor)
        # Hit targets, selection and playback markers use the compact geometry.
        self.click_tab_lane(page,0,1,2)
        self.settled(page,"CUR.score?.note==='compact-note1'")
        self.assertEqual(page.get_attribute('.vt-tab-edit-caret','data-track'),'guitar')
        marker=page.evaluate("() => {SCORE.editor.setPlayhead({o:0,row:12});const e=document.querySelector('.vt-tab-playhead');return {track:e.dataset.track,hidden:e.hidden}}")
        self.assertEqual(marker,dict(track='guitar',hidden=False))
        def action(name):
            rev=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}');rendered()
        action('ghost');edited=path.read_bytes()
        score=api.from_yaml(edited.decode('utf-8'))['score']
        self.assertEqual([n['id'] for p in score['patterns'].values() for b in p['beats'] for n in b['notes'] if n.get('ghost')],['compact-note1'])
        action('undo');self.assertEqual(path.read_bytes(),original)
        action('redo');self.assertEqual(path.read_bytes(),edited)
        action('undo');self.assertEqual(path.read_bytes(),original)
        self.assertEqual(errors,[])
        page.evaluate("v=>{if(v===null)localStorage.removeItem('vt.scoreView');else localStorage.setItem('vt.scoreView',v)}",saved)
        return dict(normal_gaps=normal,compact_gaps=compact,persisted=True,multitrack_guard=True,exact_history=True,page_errors=errors)

    @staticmethod
    def selection_pitch_song():
        song=TablaturePageBase.score_view_song();song['module']['title']='Selection pitch editing'
        song['score']['tracks']['guitar']['max_fret']=24
        note=next(b for b in song['score']['patterns']['C2']['beats'] if b['id']=='n3')['notes'][0]
        note.update(fret=24,pitch=83)
        return song

    @staticmethod
    def selection_delete_song():
        song=TablaturePageBase.score_view_song();song['module']['title']='Selection delete and rest'
        return song

    def run_selection_delete(self,page,path):
        original=path.read_bytes();source=api.from_yaml(original.decode('utf-8'));errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
        self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        def action(key):
            rev=page.evaluate('SCORE.view.revision')
            if key in ('Delete','Control+x','Control+Delete'):
                page.locator('#tab-editor').focus();page.keyboard.press(key)
            else:page.click('[data-action='+key+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        def select(voice,local):
            page.select_option('[data-ui=voice]',index=voice)
            if local:
                self.click_tab_lane(page,0,0,2)
                self.settled(page,'SCORE.view.order===0&&tabRenderApi.boundsLookup?.isFinished')
                start,end=(self.tab_lane_point(page,0,i,2) for i in (0,1))
                page.mouse.move(start['x'],start['y']);page.mouse.down();page.mouse.move(end['x'],end['y'],steps=5);page.mouse.up()
            else:
                page.locator('#tab-editor').focus();page.keyboard.press('Control+a')
        for local,voice in ((True,0),(False,1)):
            for key in ('Delete','Control+x','rest','Control+Delete'):
                select(voice,local)
                if key=='Control+x':
                    with page.expect_response('**/api/score_command') as response:action(key)
                    self.assertEqual({b['voice'] for b in response.value.json()['clipboard']['beats']},{0,1})
                else:action(key)
                self.assertEqual(page.evaluate('CUR.score.voice'),voice)
                saved=path.read_bytes();actual=api.from_yaml(saved.decode('utf-8'))
                for name,p in actual['score']['patterns'].items():
                    for b in p['beats']:
                        old=next(x for x in source['score']['patterns'][name]['beats'] if x['id']==b['id'])
                        selected=b['track']=='guitar' and (not local or name=='C' and Fraction(*b['at'])<=1)
                        changed=selected and (key=='Control+Delete' or b['voice']==voice)
                        if changed:
                            self.assertEqual(b['notes'],[]);self.assertEqual(b['at'],old['at']);self.assertEqual(b['written'],old['written'])
                        else:self.assertEqual(b,old)
                action('undo');self.assertEqual(path.read_bytes(),original)
                action('redo');self.assertEqual(path.read_bytes(),saved)
                action('undo');self.assertEqual(path.read_bytes(),original)
        # Whole-track deletion in an empty voice is an exact no-op, not peer deletion.
        page.select_option('[data-ui=track]','bass');select(1,False)
        with page.expect_response('**/api/score_command') as response:page.keyboard.press('Delete')
        self.assertEqual(response.value.status,200)
        self.settled(page,"document.querySelector('.vt-tab-status').textContent.startsWith('Selected phrase updated')")
        self.assertEqual(path.read_bytes(),original);self.assertEqual(errors,[])
        page.select_option('[data-ui=voice]',index=0);page.select_option('[data-ui=track]','guitar')
        self.settled(page,'tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        page.evaluate('setEdit(false)')
        return dict(local_and_whole_track=True,active_voice=True,clipboard_both_voices=True,clean_both_voices=True,empty_voice_noop=True,exact_history=True,page_errors=errors)

    @staticmethod
    def stem_group_song():
        from tools.tg_edit_oracle import stem_song
        song=stem_song();song['module']['title']='Beam group stems'
        song['samples'][1]['file']='a.wav'
        return song

    def run_stem_groups(self,page,path):
        original=path.read_bytes();source=api.from_yaml(original.decode('utf-8'));errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
        self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        def action(key):
            rev=page.evaluate('SCORE.view.revision')
            if key.startswith('Control+'):
                page.locator('#tab-editor').focus();page.keyboard.press(key)
            else:page.click('[data-action='+key+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        for bar,voice,count in ((0,0,2),(0,1,1),(1,0,3),(1,1,3),(3,0,3)):
            self.click_tab_lane(page,bar,0,1 if voice==0 else 6,voice=voice)
            self.settled(page,f'CUR.score.voice==={voice}&&SCORE.view.order==={bar}')
            if bar==0 and voice==0:
                page.locator('#tab-editor').focus();page.keyboard.press('Control+a')
            action('Control+ArrowDown')
            self.assertEqual(page.input_value('[data-ui=beat-stem]'),'down')
            saved=path.read_bytes();actual=api.from_yaml(saved.decode('utf-8'))
            for name,p in actual['score']['patterns'].items():
                for b in p['beats']:
                    old=next(x for x in source['score']['patterns'][name]['beats'] if x['id']==b['id'])
                    changed=name==f'm{bar+1}' and b['voice']==voice and b['id'] in [f'v{voice}b{i}' for i in range(count)]
                    self.assertEqual(b,dict(old,stem='down') if changed else old)
            directions=page.evaluate(f'tabRendered.tracks[0].staves[0].bars[{bar}].voices[{voice}].beats.slice(0,{count}).map(b=>b.preferredBeamDirection)')
            self.assertEqual(directions,[1]*count)
            action('undo');self.assertEqual(path.read_bytes(),original)
            action('redo');self.assertEqual(path.read_bytes(),saved)
            action('undo');self.assertEqual(path.read_bytes(),original)
        self.click_tab_lane(page,0,0,1);action('Control+ArrowUp')
        self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats.slice(0,2).map(b=>b.preferredBeamDirection)'),[0,0])
        page.select_option('[data-ui=beat-stem]','auto');action('beat-stem')
        self.assertEqual(page.evaluate('tabRendered.tracks[0].staves[0].bars[0].voices[0].beats.slice(0,2).map(b=>b.preferredBeamDirection)'),[None,None])
        action('undo');action('undo');self.assertEqual(path.read_bytes(),original)
        self.click_tab_lane(page,2,1,1)
        self.assertTrue(page.locator('[data-action=beat-stem]').is_disabled())
        requests=[];page.on('request',lambda r:requests.append(r.url) if r.url.endswith('/api/score_command') else None)
        page.locator('#tab-editor').focus();page.keyboard.press('Control+ArrowUp')
        self.assertEqual(path.read_bytes(),original);self.assertEqual(requests,[])
        self.click_tab_lane(page,0,0,1);page.evaluate('setEdit(false)')
        self.assertEqual(errors,[])
        return dict(caret_group_only=True,voices=[0,1],compound_and_triplets=True,projected_directions=True,rest_noop=True,exact_history=True,page_errors=errors)

    @staticmethod
    def matrix_entry_song():
        from tests.test_tablature import TestMatrixEntry, beat, note
        song,_=TestMatrixEntry().fixture();song['module']['title']='Matrix entry study'
        song['samples'][1]['file']='a.wav'
        song['score']['patterns']['B']['beats']=[beat('chord',[0,1],[note('e',64,1,0),note('b',59,2,0)]),
            beat('next',[1,1],[note('nextn',65,1,1)]),beat('rest',[2,1],[],2)]
        return song

    def run_matrix_entry(self,page,path):
        original=path.read_bytes();errors=[];posts=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:posts.append(r.post_data_json) if r.method=='POST' and urlsplit(r.url).path=='/api/score_command' else None)
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        page.select_option('[data-ui=track]','guitar')
        def roll(order=0):
            page.evaluate("o=>{tab('pattern');setCursor(o,0,0,0);showPattern(o)}",order)
            self.settled(page,f'PAT.order==={order}&&PAT.native')
            page.evaluate('if(!ROLL.on)rollToggle()');page.select_option('#roll-scope','track')
            page.select_option('#roll-entry','matrix');self.settled(page,"rollTrack()==='guitar'")
        def undo_redo():
            saved=path.read_bytes()
            page.evaluate('patUndo(false)');self.settled(page,'S.undo===0');self.assertEqual(path.read_bytes(),original)
            page.evaluate('patUndo(true)');self.settled(page,'S.undo===1');self.assertEqual(path.read_bytes(),saved)
            page.evaluate('patUndo(false)');self.settled(page,'S.undo===0');self.assertEqual(path.read_bytes(),original)
        # Changing only the painted grid cannot change the Matrix target.
        for grid in ('1','4'):
            roll();page.evaluate("tab('tab')");page.select_option('[data-ui=duration]','4')
            page.evaluate("tab('pattern')");page.select_option('#roll-grid',grid);posts.clear()
            page.mouse.click(*self.roll_point(page,67,32.4))
            self.settled(page,'S.undo===1')
            self.assertEqual([p['action'] for p in posts],['matrix_entry'])
            song=api.from_yaml(path.read_text(encoding='utf-8'));placed=next(b for b in song['score']['patterns']['A']['beats'] if b['notes'])
            self.assertEqual(placed['at'],[2,1]);self.assertEqual(placed['notes'][0]['pitch'],67)
            # Click the rendered note itself to toggle it, still one shared edit.
            page.mouse.click(*self.roll_point(page,67,32.4));self.settled(page,'S.undo===2')
            self.assertFalse([b for b in api.from_yaml(path.read_text(encoding='utf-8'))['score']['patterns']['A']['beats'] if b['notes']])
            page.evaluate('patUndo(false)');self.settled(page,'S.undo===1')
            undo_redo()
        # A shorter caret duration resizes the chord and inserts into the new rest,
        # atomically, while the next sounding beat stays at quarter 1.
        roll(1);page.evaluate("tab('tab')");page.select_option('[data-ui=duration]','8');page.evaluate("tab('pattern')")
        page.mouse.click(*self.roll_point(page,67,8.4));self.settled(page,'S.undo===1')
        actual=api.from_yaml(path.read_text(encoding='utf-8'))['score']['patterns']['B']['beats']
        self.assertEqual(next(b for b in actual if b['id']=='chord')['written']['value'],8)
        self.assertEqual(next(b for b in actual if any(n['pitch']==67 for n in b['notes']))['at'],[1,2])
        self.assertEqual(next(b for b in actual if b['id']=='next')['at'],[1,1])
        undo_redo()
        roll();page.select_option('#roll-entry','grid');page.evaluate("tab('tab');setEdit(false)")
        self.assertEqual(errors,[])
        return dict(grid_independent=True,toggle=True,chord_retarget=True,exact_history=True,page_errors=errors)

    @staticmethod
    def whole_beat_paste_song():
        from tests.test_tablature import TestWholeBeatPaste
        song,_=TestWholeBeatPaste().fixture();song['module']['title']='Whole-beat replacement';song['samples'][1]['file']='a.wav'
        beats=song['score']['patterns']['A']['beats']
        beats[:]=[b for b in beats if b['voice']==0 or b['at'] in ([0,1],[2,1])]
        for b in beats:
            if b['voice']==1:b['written']['value']=2
        return song

    @staticmethod
    def implicit_silence_paste_song():
        from tests.test_tablature import TestWholeBeatPaste
        song, _ = TestWholeBeatPaste().fixture()
        song['module']['title'] = 'Whole-beat silence'
        song['samples'][1]['file'] = 'a.wav'
        beats = song['score']['patterns']['A']['beats']
        beats[:] = [b for b in beats if b['voice'] == 0 and b['at'] in ([0, 1], [2, 1])]
        beats[-1]['written']['value'] = 2
        return song

    @staticmethod
    def matrix_free_song():
        from tests.test_tablature import beat,note
        song=TablaturePageBase.matrix_entry_song();song['module']['title']='Matrix free entry'
        chord=song['score']['patterns']['B']['beats'][0]
        chord['notes'][0]['velocity']=0;chord['notes'][1]['velocity']=63
        song['score']['patterns']['B']['beats'].append(beat('peer',[0,1],[note('low',40,6,0)],2,voice=1))
        return song

    @staticmethod
    def free_duration_repack_song():
        from tests.test_tablature import TestPlaceFitCommand,beat,note
        song,_=TestPlaceFitCommand().fixture();song['module']['title']='Free duration repacking'
        song['samples'][1]['file']='a.wav'
        song['score']['measures']=[dict(id='m'+str(i),meter=[4,4],**{
            'from':dict(occurrence=oid,at=[0,1]),'to':dict(occurrence=oid,at=[4,1])})
            for i,oid in enumerate(song['score']['order_ids'])]
        song['score']['patterns']['A']['beats'].extend([
            beat('peer',[0,1],[note('peer-note',59,2,0)],2,voice=1),
            beat('peer-tail',[2,1],[note('peer-tail-note',60,2,1)],2,voice=1)])
        return song

    @staticmethod
    def free_cohort_song():
        from tests.test_advanced_rhythm import free_cohort_song
        song=free_cohort_song();song['samples'][1]['file']='a.wav'
        return song

    @staticmethod
    def cohort_rest_song():
        from tests.test_advanced_rhythm import cohort_rest_song
        song=cohort_rest_song();song['samples'][1]['file']='a.wav'
        return song

    @staticmethod
    def cohort_annotations_song():
        from tests.test_advanced_rhythm import cohort_rest_song
        song=cohort_rest_song(True);song['samples'][1]['file']='a.wav'
        song['module']['title']='Group annotation transfer'
        next(b for b in song['score']['patterns']['A']['beats'] if b['id']=='c').update(
            text='Keep this text',stroke=dict(direction='up',value=4),pick_stroke='up',
            chord=dict(name='Em',first_fret=1,frets=[0,0,0,2,2,0]))
        return song

    def run_cohort_annotations(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        for panel in ('.vt-tab-inspector','.vt-tab-grid-details'):
            if not page.locator(panel).evaluate('e=>e.open'):page.locator(panel+' > summary').click()
        page.select_option('[data-ui=track]','guitar');page.select_option('[data-ui=voice]',index=0)
        def action(name):
            before=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&SCORE.view.revision.startsWith(S.version.hash)')
        page.click('.vt-tab-grid [data-beat="b"][data-string="1"]');action('cut')
        saved=path.read_bytes();page.click('.vt-tab-grid [data-note="c-note"]')
        self.assertEqual(page.input_value('[data-ui=stroke-direction]'),'up')
        self.assertEqual(page.input_value('[data-ui=stroke-value]'),'4')
        self.assertEqual(page.input_value('[data-ui=pick-stroke]'),'up')
        self.assertEqual(page.input_value('[data-ui=beat-text]'),'')
        page.click('[data-action=chord-diagram]')
        self.assertEqual(page.input_value('[data-ui=chord-name]'),'Em')
        page.click('[data-action=close-chord-diagram]')
        page.click('.vt-tab-grid [data-beat="r"][data-string="1"]')
        self.assertEqual(page.input_value('[data-ui=beat-text]'),'Keep this text')
        self.assertEqual(page.input_value('[data-ui=stroke-direction]'),'')
        action('undo');self.assertEqual(path.read_bytes(),original)
        action('redo');self.assertEqual(path.read_bytes(),saved)
        action('undo');self.assertEqual(path.read_bytes(),original)
        page.locator('.vt-tab-grid-details > summary').click();page.evaluate('setEdit(false)');self.assertEqual(errors,[])
        return dict(chord_stroke_transferred=True,text_retained=True,exact_history=True,page_errors=errors)

    @staticmethod
    def annotated_fit_song():
        from tests.test_advanced_rhythm import cohort_rest_song
        song=cohort_rest_song();song['samples'][1]['file']='a.wav';song['module']['title']='Annotated rhythm Fit'
        for track in song['score']['tracks'].values():track['midi']=dict(program=25,bank=0)
        for pattern in song['score']['patterns'].values():
            for beat in pattern['beats']:
                for note in beat['notes']:note['velocity']=95
        next(b for b in song['score']['patterns']['A']['beats'] if b['id']=='b').update(
            text='Follow the phrase',stroke=dict(direction='up',value=4),pick_stroke='up',
            chord=dict(name='Em',first_fret=1,frets=[0,0,0,2,2,0]))
        return song

    def run_annotated_fit(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        for panel in ('.vt-tab-inspector','.vt-tab-grid-details'):
            if not page.locator(panel).evaluate('e=>e.open'):page.locator(panel+' > summary').click()
        page.select_option('[data-ui=track]','guitar');page.select_option('[data-ui=voice]',index=0)
        def action(name):
            before=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&SCORE.view.revision.startsWith(S.version.hash)')
        for value,dots,at in (('2','0',[2,1]),('4','1',[3,2])):
            page.click('.vt-tab-grid [data-note="a-note"]');page.check('[data-ui=fit]')
            self.assertFalse(page.is_checked('[data-ui=free-edit]'))
            page.select_option('[data-ui=duration]',value);page.select_option('[data-ui=dots]',dots);action('duration')
            saved=path.read_bytes();beats=api.from_yaml(saved.decode('utf-8'))['score']['patterns']['A']['beats']
            self.assertEqual(next(b for b in beats if b['id']=='b')['at'],at)
            page.click('.vt-tab-grid [data-note="b-note"]')
            self.assertEqual(page.input_value('[data-ui=beat-text]'),'Follow the phrase')
            self.assertEqual(page.input_value('[data-ui=stroke-direction]'),'up')
            self.assertEqual(page.input_value('[data-ui=pick-stroke]'),'up')
            page.click('[data-action=chord-diagram]');self.assertEqual(page.input_value('[data-ui=chord-name]'),'Em')
            page.click('[data-action=close-chord-diagram]')
            if dots=='1':
                from vulturetracker import gpimport
                with tempfile.TemporaryDirectory(prefix='vt-annotated-fit-') as destination:
                    page.click('[data-t=export]');page.select_option('#export-format','gp5');page.uncheck('#export-stems')
                    page.fill('#export-dest',destination);page.fill('#export-name','fitted')
                    with page.expect_response('**/api/export') as response:page.click('#export-go')
                    self.assertEqual(response.value.status,200,response.value.text())
                    page.wait_for_function("['done','error','failed','cancelled'].includes(S.export?.status)",timeout=20000)
                    self.assertEqual(page.evaluate('S.export.status'),'done',page.evaluate('S.export'))
                    restored=gpimport._native_gp_song(gpimport._read_native_gp((Path(destination)/'fitted.gp5').read_bytes()),'Fit')
                    annotated=[b for p in restored['score']['patterns'].values() for b in p['beats'] if b.get('text')=='Follow the phrase']
                    self.assertEqual(len(annotated),1);self.assertEqual(annotated[0]['at'],[3,2])
                    self.assertEqual(annotated[0]['chord']['name'],'Em')
                self.assertEqual(path.read_bytes(),saved);page.evaluate("tab('tab')")
            action('undo');self.assertEqual(path.read_bytes(),original)
            action('redo');self.assertEqual(path.read_bytes(),saved)
            action('undo');self.assertEqual(path.read_bytes(),original)
        page.locator('.vt-tab-grid-details > summary').click();page.evaluate('setEdit(false)');self.assertEqual(errors,[])
        return dict(half_fit=True,dotted_fit=True,annotations=True,gp5_export=True,exact_history=True,page_errors=errors)

    def run_cohort_rest_fit(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        for panel in ('.vt-tab-inspector','.vt-tab-grid-details'):
            if not page.locator(panel).evaluate('e=>e.open'):page.locator(panel+' > summary').click()
        page.select_option('[data-ui=track]','guitar');page.select_option('[data-ui=voice]',index=0)
        def action(name):
            before=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&SCORE.view.revision.startsWith(S.version.hash)')
        def beats():return {b['id']:b for b in api.from_yaml(path.read_text(encoding='utf-8'))['score']['patterns']['A']['beats']}
        page.click('.vt-tab-grid [data-note="b-note"]');self.assertFalse(page.is_checked('[data-ui=free-edit]'))
        action('insert-rest');inserted=path.read_bytes();current=beats()
        self.assertEqual([current[k]['at'] for k in ('b','c')],[[2,1],[3,1]])
        rest=next(b for b in current.values() if b['voice']==0 and b['at']==[1,1])
        self.assertEqual(rest.get('cohort',0),current['peer-tail'].get('cohort',0))
        action('undo');self.assertEqual(path.read_bytes(),original)
        action('redo');self.assertEqual(path.read_bytes(),inserted)
        action('undo');self.assertEqual(path.read_bytes(),original)
        page.click('.vt-tab-grid [data-note="a-note"]');page.check('[data-ui=fit]')
        page.select_option('[data-ui=duration]','4');page.select_option('[data-ui=dots]','1');action('duration')
        fitted=path.read_bytes();current=beats()
        self.assertEqual([current[k]['at'] for k in ('b','c','peer-tail')],[[3,2],[5,2],[1,1]])
        action('undo');self.assertEqual(path.read_bytes(),original)
        action('redo');self.assertEqual(path.read_bytes(),fitted)
        action('undo');self.assertEqual(path.read_bytes(),original)
        page.uncheck('[data-ui=fit]');page.click('.vt-tab-grid [data-note="b-note"]');action('rest');rested=path.read_bytes()
        page.click('.vt-tab-grid [data-beat="b"][data-string="1"]');action('cut');cut=path.read_bytes();current=beats()
        self.assertEqual(current['c']['at'],[1,1])
        self.assertEqual(current['c'].get('cohort',0),current['peer-tail'].get('cohort',0))
        self.assertEqual(current['peer-tail']['notes'][0]['pitch'],60)
        for expected in (rested,original):action('undo');self.assertEqual(path.read_bytes(),expected)
        for expected in (rested,cut):action('redo');self.assertEqual(path.read_bytes(),expected)
        for expected in (rested,original):action('undo');self.assertEqual(path.read_bytes(),expected)
        page.locator('.vt-tab-grid-details > summary').click();page.evaluate('setEdit(false)');self.assertEqual(errors,[])
        return dict(insert_rebinds=True,fit_preserves_peer=True,rest_cut_rebinds=True,exact_history=True,page_errors=errors)

    def run_free_cohorts(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        def open_tab():
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            for panel in ('.vt-tab-inspector','.vt-tab-grid-details'):
                if not page.locator(panel).evaluate('e=>e.open'):page.locator(panel+' > summary').click()
            page.select_option('[data-ui=track]','guitar')
        def action(name):
            before=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&SCORE.view.revision.startsWith(S.version.hash)')
        open_tab();page.select_option('[data-ui=voice]',index=1);page.click('.vt-tab-grid [data-note="pn0"]')
        self.assertEqual(page.evaluate('CUR.score.voice'),1)
        page.check('[data-ui=free-edit]');page.select_option('[data-ui=duration]','4');action('duration')
        aligned=path.read_bytes();beats=api.from_yaml(aligned.decode('utf-8'))['score']['patterns']['A']['beats']
        self.assertEqual({b['id']:b['at'] for b in beats if b['id'] in ('b','peer-tail')},
                         {'b':[1,1],'peer-tail':[1,1]})
        self.assertEqual(next(b for b in beats if b['id']=='peer-tail')['cohort'],1)
        page.reload();page.wait_for_function("typeof S!=='undefined'&&S?.song?.facts");open_tab()
        page.select_option('[data-ui=voice]',index=0);page.click('.vt-tab-grid [data-note="a-note"]');page.check('[data-ui=free-edit]')
        page.select_option('[data-ui=duration]','8');action('duration');separated=path.read_bytes()
        beats=api.from_yaml(separated.decode('utf-8'))['score']['patterns']['A']['beats']
        self.assertEqual({b['id']:b['at'] for b in beats},
                         dict(a=[0,1],b=[1,2],c=[3,2],peer=[0,1],**{'peer-tail':[1,1]}))
        self.assertEqual(page.evaluate('CUR.score.beat'),'a')
        self.assertEqual(page.input_value('[data-ui=duration]'),'8')
        for expected in (aligned,original):action('undo');self.assertEqual(path.read_bytes(),expected)
        for expected in (aligned,separated):action('redo');self.assertEqual(path.read_bytes(),expected)
        for expected in (aligned,original):action('undo');self.assertEqual(path.read_bytes(),expected)
        page.uncheck('[data-ui=free-edit]');page.locator('.vt-tab-grid-details > summary').click()
        page.evaluate('setEdit(false)');self.assertEqual(errors,[])
        return dict(distinct_groups=True,reload=True,repeated_duration=True,exact_two_step_history=True,page_errors=errors)

    def run_free_duration_repack(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        grid_open=page.locator('.vt-tab-grid-details').evaluate('e=>e.open')
        if not grid_open:page.locator('.vt-tab-grid-details > summary').click()
        page.select_option('[data-ui=track]','guitar')
        def action(name):
            before=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&SCORE.view.revision.startsWith(S.version.hash)')
        for value,positions,rows in (('8',{'a':[0,1],'b':[1,2],'r':[2,1],'c':[3,1],'peer':[0,1],'peer-tail':[2,1]},48),
                                     ('2',{'a':[0,1],'b':[2,1],'r':[3,1],'c':[4,1],'peer':[0,1],'peer-tail':[3,1]},60)):
            page.click('.vt-tab-grid [data-note="a-note"]');page.check('[data-ui=free-edit]');page.check('[data-ui=fit]')
            page.select_option('[data-ui=duration]',value)
            with page.expect_request('**/api/score_command') as request:action('duration')
            self.assertTrue(request.value.post_data_json['free'])
            actual=api.from_yaml(path.read_text(encoding='utf-8'));beats=actual['score']['patterns']['A']['beats']
            self.assertEqual({b['id']:b['at'] for b in beats},positions)
            self.assertEqual(actual['patterns']['A']['rows'],rows)
            self.assertEqual(page.input_value('[data-ui=duration]'),value)
            self.assertEqual(page.evaluate('CUR.score.beat'),'a')
            self.assertEqual(page.evaluate('S.undo'),1)
            if rows==60:self.assertTrue(any('long' in e['errors'] for e in page.evaluate('SCORE.view.measure_errors')))
            saved=path.read_bytes();action('undo');self.assertEqual(path.read_bytes(),original)
            action('redo');self.assertEqual(path.read_bytes(),saved)
            action('undo');self.assertEqual(path.read_bytes(),original)
        page.uncheck('[data-ui=free-edit]');page.uncheck('[data-ui=fit]');page.evaluate('setEdit(false)')
        if not grid_open:page.locator('.vt-tab-grid-details > summary').click()
        self.assertEqual(errors,[])
        return dict(shrink=True,growth=True,paired_voice_cohorts=True,free_precedes_fit=True,
                    caret_retained=True,exact_history=True,page_errors=errors)

    @staticmethod
    def invalid_bar_song():
        song=TablaturePageBase.free_duration_repack_song();song['module']['title']='Invalid bar repair'
        song['score']['measures']=[]
        return song

    def run_invalid_bar(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        def open_tab():
            page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
            for panel in ('.vt-tab-inspector','.vt-tab-grid-details'):
                if not page.locator(panel).evaluate('e=>e.open'):page.locator(panel+' > summary').click()
            page.select_option('[data-ui=track]','guitar')
        def action(name):
            before=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&SCORE.view.revision.startsWith(S.version.hash)')
        open_tab();page.click('.vt-tab-grid [data-note="a-note"]')
        self.assertFalse(page.is_checked('[data-ui=free-edit]'));page.check('[data-ui=free-edit]')
        page.select_option('[data-ui=duration]','2');action('duration');grown=path.read_bytes()
        measure=api.from_yaml(grown.decode('utf-8'))['score']['measures'][0]
        self.assertEqual(measure['meter'],[4,4]);self.assertEqual(measure['to']['at'],[5,1])
        page.reload();page.wait_for_function("typeof S!=='undefined'&&S?.song?.facts");open_tab()
        page.click('.vt-tab-grid [data-note="a-note"]')
        self.assertTrue(page.is_checked('[data-ui=free-edit]'));self.assertTrue(page.is_disabled('[data-ui=free-edit]'))
        self.assertTrue(page.is_visible('[data-ui=free-required]'))
        page.select_option('[data-ui=duration]','4');action('duration');corrected=path.read_bytes()
        self.assertFalse(page.is_disabled('[data-ui=free-edit]'));self.assertFalse(page.is_checked('[data-ui=free-edit]'))
        self.assertTrue(page.is_hidden('[data-ui=free-required]'))
        page.click('[data-action=measures]');page.select_option('[data-ui=measure]',measure['id'])
        before=page.evaluate('SCORE.view.revision');page.get_by_role('button',name='Apply measure',exact=True).click()
        self.settled(page,f'SCORE.view.revision!=={json.dumps(before)}&&S.undo===3')
        page.click('[data-action=close-measures]');repaired=path.read_bytes()
        self.assertEqual(api.from_yaml(repaired.decode('utf-8'))['patterns']['A']['rows'],48)
        for expected in (corrected,grown,original):action('undo');self.assertEqual(path.read_bytes(),expected)
        for expected in (grown,corrected,repaired):action('redo');self.assertEqual(path.read_bytes(),expected)
        for expected in (corrected,grown,original):action('undo');self.assertEqual(path.read_bytes(),expected)
        page.locator('.vt-tab-grid-details > summary').click();page.evaluate('setEdit(false)')
        self.assertEqual(errors,[])
        return dict(nominal_meter_retained=True,automatic_after_reload=True,required_mode_visible=True,
                    mode_clears_when_valid=True,repair_empty_rows=True,exact_three_step_history=True,page_errors=errors)

    def run_matrix_free(self,page,path):
        original=path.read_bytes();errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        page.select_option('[data-ui=track]','guitar')
        page.evaluate("""async()=>{await lvStart();window.matrixSounds=[];window.matrixLiveOn=lvNoteOn;window.matrixLiveOff=lvNoteOff;
          lvNoteOn=(...a)=>matrixSounds.push({kind:'on',args:a,time:performance.now()});
          lvNoteOff=(...a)=>matrixSounds.push({kind:'off',args:a,time:performance.now()});}""")
        def roll(order):
            page.evaluate("o=>{tab('pattern');setCursor(o,0,0,0);showPattern(o)}",order)
            self.settled(page,f'PAT.order==={order}&&PAT.native')
            page.evaluate('async()=>{await scoreRefresh()}')
            page.evaluate('if(!ROLL.on)rollToggle()');page.select_option('#roll-scope','track')
            page.select_option('#roll-entry','matrix');self.settled(page,"rollTrack()==='guitar'")
        def sounds(pitches):
            page.wait_for_function('n=>matrixSounds.filter(e=>e.kind==="off").length===n',arg=len(pitches))
            events=page.evaluate('matrixSounds');ons=[e for e in events if e['kind']=='on'];offs=[e for e in events if e['kind']=='off']
            self.assertEqual(sorted(e['args'][2] for e in ons),sorted(pitches))
            self.assertEqual(len({e['args'][0] for e in ons}),len(pitches))
            for on in ons:
                off=next(e for e in offs if e['args'][0]==on['args'][0])
                self.assertGreaterEqual(off['time']-on['time'],450)
            return ons
        def ready(count):self.settled(page,f'S.undo==={count}&&SCORE.view.revision.startsWith(S.version.hash)')
        def history():
            saved=path.read_bytes()
            for redo,expected,count in ((False,original,0),(True,saved,1),(False,original,0)):
                page.evaluate('async redo=>{patUndo(redo);await EDQ.chain;await scoreRefresh()}',redo)
                ready(count);self.assertEqual(path.read_bytes(),expected)
        roll(0);page.evaluate("tab('tab')");page.select_option('[data-ui=duration]','4')
        page.check('[data-ui=free-edit]');page.check('[data-ui=fit]');page.evaluate("tab('pattern');matrixSounds=[]")
        page.mouse.click(*self.roll_point(page,67,32.4));ready(1);sounds([67])
        current=api.from_yaml(path.read_text(encoding='utf-8'));added=next(b for b in current['score']['patterns']['A']['beats'] if b['notes'])
        self.assertEqual(added['at'],[0,1]);history()
        for free,expected,at in ((True,[40,59,64,67],[0,1]),(False,[40,59,64],[1,2])):
            roll(1);page.evaluate("tab('tab')");page.select_option('[data-ui=duration]','8')
            page.locator('[data-ui=free-edit]').set_checked(free);page.evaluate("tab('pattern');matrixSounds=[]")
            page.mouse.click(*self.roll_point(page,67,8.4));ready(1);ons=sounds(expected)
            self.assertEqual(next(e['args'][3] for e in ons if e['args'][2]==64),0)
            current=api.from_yaml(path.read_text(encoding='utf-8'))
            added=next(b for b in current['score']['patterns']['B']['beats'] if any(n['pitch']==67 for n in b['notes']))
            self.assertEqual(added['at'],at);history()
        roll(0);page.evaluate("tab('tab')")
        page.select_option('[data-ui=voice]',index=1)
        self.assertEqual(page.evaluate('[CUR.score?.voice,document.querySelector("[data-ui=voice]").value]'),[1,'1'])
        page.evaluate("tab('pattern');matrixSounds=[]")
        self.assertEqual(page.evaluate('[CUR.score?.voice,document.querySelector("[data-ui=voice]").value]'),[1,'1'])
        page.mouse.click(*self.roll_point(page,67,8.4))
        self.settled(page,"document.querySelector('#rollhint').textContent.includes('Audition only')")
        sounds([67]);self.assertEqual(path.read_bytes(),original);self.assertEqual(page.evaluate('S.undo'),0)
        # A transport boundary while the engine starts cancels the queued preview.
        page.evaluate("()=>{matrixSounds=[];window.matrixStart=lvStart;lvStart=()=>new Promise(resolve=>window.matrixRelease=resolve)}")
        page.mouse.click(*self.roll_point(page,67,8.4));page.wait_for_function('typeof matrixRelease==="function"')
        page.evaluate('async()=>{playEpoch++;matrixRelease();lvStart=matrixStart;await Promise.resolve();await Promise.resolve()}')
        self.assertEqual(page.evaluate('matrixSounds'),[]);self.assertEqual(path.read_bytes(),original)
        page.evaluate("tab('tab')");page.select_option('[data-ui=voice]','0');page.uncheck('[data-ui=free-edit]')
        page.uncheck('[data-ui=fit]');page.evaluate('setEdit(false);lvNoteOn=matrixLiveOn;lvNoteOff=matrixLiveOff');self.assertEqual(errors,[])
        return dict(free_anchor=True,free_precedes_fit=True,normal_retarget=True,original_cohort_preview=True,
                    simultaneous_500ms=True,zero_velocity=True,absent_voice_no_edit=True,exact_history=True,page_errors=errors)

    def run_whole_beat_paste(self,page,path,failed_responses=None):
        original=path.read_bytes();errors=[];posts=[]
        implicit = api.from_yaml(original.decode('utf-8'))['module']['title'] == 'Whole-beat silence'
        second_index = 2 if implicit else 1
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:posts.append(r.post_data_json) if r.method=='POST' and urlsplit(r.url).path=='/api/score' else None)
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
        self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        def ready(count):
            self.settled(page,f'S.undo==={count}&&SCORE.view.revision.startsWith(S.version.hash)&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        self.click_tab_lane(page,0,0,1)
        page.keyboard.down('Shift');self.click_tab_lane(page,0,second_index,1);page.keyboard.up('Shift')
        page.click('[data-action=copy]');page.wait_for_function(f"document.querySelector('.vt-tab-status').textContent.startsWith('Copied {2 if implicit else 3} beats')")
        for action,mode,onset in (('paste-replace','tg_replace',[2,1]),('paste-span',None,[second_index,1]),('keyboard','tg_replace',[2,1])):
            self.click_tab_lane(page,1,0,1);posts.clear()
            if action=='keyboard':page.locator('#tab-editor').focus();page.keyboard.press('Control+v')
            else:page.click(f'[data-action={action}]')
            ready(1)
            self.assertEqual(posts[-1].get('mode'),mode)
            target=api.from_yaml(path.read_text(encoding='utf-8'))['score']['patterns']['B']['beats']
            second=next(b for b in target if any(n['id'].startswith(f'copy_0n{second_index}') for n in b['notes']))
            self.assertEqual(second['at'],onset)
            self.assertEqual(any(b['voice']==1 and b['at']==[2,1] and b['notes'] for b in target),mode is None)
            if mode:
                self.assertIn(f'copy_0b{second_index}',page.locator('.vt-tab-selection').evaluate_all('els=>els.map(e=>e.dataset.beat)'))
            saved=path.read_bytes()
            for redo,expected,count in ((False,original,0),(True,saved,1),(False,original,0)):
                page.evaluate('redo=>patUndo(redo)',redo);ready(count);self.assertEqual(path.read_bytes(),expected)
        # Same complete clipboard at the final quarter must refuse as one transaction.
        self.click_tab_lane(page,1,3,1);page.click('[data-action=paste-replace]')
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.includes('insufficient room')")
        self.assertEqual(path.read_bytes(),original);self.assertEqual(page.evaluate('S.undo'),0)
        if failed_responses is not None:
            failed_responses[:]=[r for r in failed_responses if not (
                r.url.endswith('/api/score') and r.status==400 and
                r.json().get('error')=='ValueError: whole-beat paste has insufficient room; no notes were cleared')]
        self.click_tab_lane(page,0,0,1);page.evaluate('setEdit(false)');self.assertEqual(errors,[])
        return dict(whole_both_voices=True,unequal_cohort_advance=True,span_preserved=True,
                    keyboard=True,exact_history=True,atomic_overflow=True,page_errors=errors)

    @staticmethod
    def clipboard_workflow_song():
        from tests.test_tablature import TestMatrixEntry,beat,note
        song,_=TestMatrixEntry().fixture();song['module']['title']='Clipboard workflow';song['samples'][1]['file']='a.wav'
        for name,base in (('A',64),('B',69)):
            song['score']['patterns'][name]['beats']=[beat(f'{name}{i}',[i,1],[note(f'{name}n{i}',base+i,1,base+i-64)]) for i in range(4)]
        song['score']['measures']=[dict(id=name,meter=[4,4],**{'from':dict(occurrence=oid,at=[0,1]),'to':dict(occurrence=oid,at=[4,1])})
                                   for name,oid in (('A','oa'),('B','ob'))]
        return song

    def run_clipboard_workflow(self,page,path):
        original=path.read_bytes();errors=[];posts=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:posts.append(r.post_data_json) if r.method=='POST' and urlsplit(r.url).path in ('/api/score','/api/score_command') else None)
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
        self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        def key(keys):page.locator('#tab-editor').focus();page.keyboard.press(keys)
        def history():
            saved=path.read_bytes()
            for redo,expected,count in ((False,original,0),(True,saved,1),(False,original,0)):
                page.evaluate('redo=>patUndo(redo)',redo)
                self.settled(page,f'S.undo==={count}&&SCORE.view.revision.startsWith(S.version.hash)&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
                self.assertEqual(path.read_bytes(),expected)
        self.click_tab_lane(page,0,0,1);key('Control+c')
        self.assertTrue(page.locator('[data-panel=measures]').is_visible());self.assertEqual(posts,[])
        page.click('[data-action=close-measures]')
        page.click('[data-action=copy]');page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 1 beat')")
        self.open_panel(page,'measures');page.fill('[data-ui=ops-from]','2');page.fill('[data-ui=ops-to]','2')
        page.click('[data-action=measure-copy]');page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied measure 2')")
        page.click('[data-action=close-measures]');posts.clear();key('Control+v')
        self.assertTrue(page.locator('[data-panel=measures]').is_visible());self.assertEqual(posts,[])
        self.assertTrue(page.is_disabled('[data-action=paste-safe]'))
        page.fill('[data-ui=ops-from]','1');page.fill('[data-ui=ops-count]','1');page.click('[data-action=measure-paste]')
        self.settled(page,'S.undo===1&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        actual=api.from_yaml(path.read_text(encoding='utf-8'))
        self.assertEqual([n['pitch'] for b in actual['score']['patterns']['A']['beats'] for n in b['notes']],[69,70,71,72])
        page.click('[data-action=close-measures]');history()
        self.click_tab_lane(page,0,0,1);page.click('[data-action=copy]')
        page.wait_for_function("document.querySelector('.vt-tab-status').textContent.startsWith('Copied 1 beat')")
        self.assertTrue(page.is_disabled('[data-action=measure-paste]'))
        # Cancelling the no-selection measure dialog retains the successful beat copy.
        key('Control+c');self.assertTrue(page.locator('[data-panel=measures]').is_visible());page.click('[data-action=close-measures]')
        for first,last,pattern,onset in (([1,1],[1,3],'B',1),([1,3],[1,1],'B',1),([0,3],[1,1],'A',3)):
            self.click_tab_lane(page,*first,1)
            page.keyboard.down('Shift');self.click_tab_lane(page,*last,1);page.keyboard.up('Shift')
            page.evaluate('SCORE.key=null;scoreRefresh()')  # Delayed host echo must preserve the entire selection.
            posts.clear();key('Control+v')
            self.settled(page,'S.undo===1&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
            request=next(p for p in posts if p.get('op')=='beats_paste')
            self.assertTrue(request['replace']);self.assertEqual(request['occurrence'],'oa' if pattern=='A' else 'ob')
            self.assertEqual(request['row'],[onset*12,1])
            actual=api.from_yaml(path.read_text(encoding='utf-8'))
            changed=next(b for b in actual['score']['patterns'][pattern]['beats'] if b['at']==[onset,1])
            self.assertEqual(changed['notes'][0]['pitch'],64)
            self.assertEqual(len([n for p in actual['score']['patterns'].values() for b in p['beats'] for n in b['notes']]),8)
            history()
        self.click_tab_lane(page,0,0,1);page.evaluate('setEdit(false)');self.assertEqual(errors,[])
        return dict(latest_clipboard_kind=True,cancel_preserves_copy=True,measure_replace=True,selection_first=True,
                    directions=['forward','backward','cross-bar'],exact_history=True,page_errors=errors)

    def run_selection_pitch(self,page,path,expected_failures=None):
        original=path.read_bytes();source=api.from_yaml(original.decode('utf-8'));errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        if not page.locator('.vt-tab-inspector').evaluate('e=>e.open'):page.locator('.vt-tab-inspector > summary').click()
        self.capture_engraving(page);page.select_option('[data-ui=track]','guitar')
        self.settled(page,'window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        def local_range():
            page.select_option('[data-ui=voice]',index=0)
            start,end=(self.tab_lane_point(page,0,i,2) for i in (0,1))
            page.mouse.move(start['x'],start['y']);page.mouse.down();page.mouse.move(end['x'],end['y'],steps=5);page.mouse.up()
            page.locator('#tab-editor').focus()
        def action(key):
            rev=page.evaluate('SCORE.view.revision')
            if key.startswith('Shift+'):page.locator('#tab-editor').focus();page.keyboard.press(key)
            else:page.click('[data-action='+key+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        def history():
            saved=path.read_bytes();self.assertNotEqual(saved,original)
            action('undo');self.assertEqual(path.read_bytes(),original)
            action('redo');self.assertEqual(path.read_bytes(),saved)
            action('undo');self.assertEqual(path.read_bytes(),original)
            return api.from_yaml(saved.decode('utf-8'))
        local_range();action('Shift+ArrowRight');pitched=history()
        for name,pattern in pitched['score']['patterns'].items():
            for b in pattern['beats']:
                old=next(x for x in source['score']['patterns'][name]['beats'] if x['id']==b['id'])
                if name=='C' and b['id'] in ('n0','n1'):
                    self.assertEqual(b['notes'][0]['pitch'],old['notes'][0]['pitch']+1)
                    self.assertEqual(b['notes'][0]['string'],old['notes'][0]['string'])
                else:self.assertEqual(b,old)
        local_range();action('Shift+ArrowDown')
        self.assertEqual(page.evaluate('CUR.score.string'),3)
        shifted=history()
        for b in shifted['score']['patterns']['C']['beats']:
            old=next(x for x in source['score']['patterns']['C']['beats'] if x['id']==b['id'])
            if b['id'] in ('n0','n1'):
                self.assertEqual(b['notes'][0]['string'],3);self.assertEqual(b['notes'][0]['pitch'],old['notes'][0]['pitch'])
            else:self.assertEqual(b,old)
        page.select_option('[data-ui=voice]',index=1);page.locator('#tab-editor').focus();page.keyboard.press('Control+a')
        self.assertEqual(page.locator('.vt-tab-selection').count(),19)
        action('Shift+ArrowRight');self.assertEqual(page.evaluate('CUR.score.voice'),1);lower=history()
        for name,pattern in lower['score']['patterns'].items():
            for b in pattern['beats']:
                old=next(x for x in source['score']['patterns'][name]['beats'] if x['id']==b['id'])
                if b['track']=='guitar' and b['voice']==1:self.assertEqual(b['notes'][0]['pitch'],old['notes'][0]['pitch']+1)
                else:self.assertEqual(b,old)
        page.select_option('[data-ui=voice]',index=0);page.locator('#tab-editor').focus();page.keyboard.press('Control+a')
        with page.expect_response('**/api/score_command') as refused:page.keyboard.press('Shift+ArrowRight')
        response=refused.value;self.assertEqual(response.status,400);self.assertIn('fret range',response.json()['error'])
        self.settled(page,"document.querySelector('.vt-tab-status').textContent.startsWith('Range edit refused:')")
        self.assertEqual(path.read_bytes(),original)
        if expected_failures is not None:
            expected_failures[:]=[r for r in expected_failures if r.url!=response.url or r.status!=400 or r.body()!=response.body()]
        self.assertEqual(errors,[])
        return dict(local_pitch_and_strings=True,whole_track_selection=19,active_voice_retained=True,atomic_fret_limit=True,exact_history=True,page_errors=errors)

    def run_active_voice_expressions(self,page,path):
        original=path.read_bytes();source=api.from_yaml(original.decode('utf-8'));errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        was_open=page.locator('.vt-tab-inspector').evaluate('e=>e.open')
        if not was_open:page.locator('.vt-tab-inspector > summary').click()
        page.select_option('[data-ui=track]','guitar')
        def select_voice(voice):
            # Index avoids the overlapping displayed labels (1/2) and values (0/1).
            self.assertEqual(page.select_option('[data-ui=voice]',index=voice),[str(voice)])
            page.locator('#tab-editor').focus();page.keyboard.press('Control+a')
            self.assertEqual(page.evaluate('CUR.score.voice'),voice)
            self.assertFalse(page.locator('[data-ui=range-expression]').is_hidden())
        def action(name):
            rev=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}')
        def history():
            saved=path.read_bytes();self.assertNotEqual(saved,original)
            action('undo');self.assertEqual(path.read_bytes(),original)
            action('redo');self.assertEqual(path.read_bytes(),saved)
            actual=api.from_yaml(saved.decode('utf-8'))
            action('undo');self.assertEqual(path.read_bytes(),original)
            return actual
        for voice in (0,1):
            select_voice(voice)
            with page.expect_response('**/api/score_copy') as copied:page.keyboard.press('Control+c')
            payload=copied.value.json()
            self.assertEqual({b['voice'] for b in payload['clipboard']['beats']},{0,1})
            self.assertEqual(path.read_bytes(),original)
            self.assertEqual(page.input_value('[data-ui=velocity]'),'95' if voice==0 else '63')
            with page.expect_request('**/api/score_command') as request:page.click('[data-action=ghost]')
            self.assertEqual(request.value.post_data_json['voice'],voice)
            self.settled(page,'SCORE.view.score.patterns.C.beats.some(b=>b.notes.some(n=>n.ghost))')
            actual=history()
            for name,pattern in actual['score']['patterns'].items():
                for b in pattern['beats']:
                    old=next(x for x in source['score']['patterns'][name]['beats'] if x['id']==b['id'])
                    if b['track']=='guitar' and b['voice']==voice:
                        self.assertTrue(all(n.get('ghost') for n in b['notes']))
                    else:self.assertEqual(b,old)
            select_voice(voice);page.fill('[data-ui=velocity]','47');action('velocity');actual=history()
            for name,pattern in actual['score']['patterns'].items():
                for b in pattern['beats']:
                    old=next(x for x in source['score']['patterns'][name]['beats'] if x['id']==b['id'])
                    if b['track']=='guitar' and b['voice']==voice:self.assertEqual([n['velocity'] for n in b['notes']],[47]*len(b['notes']))
                    else:self.assertEqual(b,old)
        # An empty active voice does not borrow the other voice's notes or controls.
        page.select_option('[data-ui=track]','bass');select_voice(1)
        for name in ('ghost','velocity','harmonic','grace','repetition','bend'):
            self.assertTrue(page.locator('[data-action='+name+']').is_disabled(),name)
        self.assertEqual(path.read_bytes(),original)
        page.select_option('[data-ui=voice]','0');page.select_option('[data-ui=track]','guitar')
        page.evaluate('setEdit(false)')
        if not was_open:page.locator('.vt-tab-inspector > summary').click()
        self.assertEqual(errors,[])
        return dict(active_voices=[0,1],peer_notes_preserved=True,empty_voice_disabled=True,exact_undo_redo=True,page_errors=errors)

    def run_score_view_modes(self,page,path,expected_failures=None):
        original=path.read_bytes();errors=[];requests=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda r:requests.append(r.url) if '/api/score_' in r.url and r.method=='POST' else None)
        page.evaluate("tab('tab');setEdit(true)");page.wait_for_selector('.vt-tab-score svg')
        saved=page.evaluate("localStorage.getItem('vt.scoreView')")
        saved_staff=page.input_value('[data-ui=staff-mode]')
        page.select_option('[data-ui=staff-mode]','select')
        opened=[]
        for selector in ('.vt-tab-view','.vt-tab-inspector'):
            if not page.locator(selector).evaluate('e=>e.open'):
                page.locator(selector+' > summary').click();opened.append(selector)
        self.capture_engraving(page)
        def rendered():
            self.settled(page,'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished&&document.querySelector(".vt-tab-score").dataset.bars')
        def change_view(field,value):
            count=page.evaluate('window.tabRenderCount||0')
            control=page.locator('[data-ui=view-'+field+']')
            if isinstance(value,bool):control.set_checked(value)
            elif field=='scale':control.fill(str(value));control.press('Tab')
            else:control.select_option(value)
            page.wait_for_function('n=>(window.tabRenderCount||0)>n',arg=count);rendered()
        def action(name):
            rev=page.evaluate('SCORE.view.revision');page.click('[data-action='+name+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}');rendered()
        change_view('multitrack',True)
        self.assertEqual(page.get_attribute('.vt-tab-score','data-tracks'),'guitar,guitar2,bass,drums')
        self.assertEqual(page.evaluate('tabRendered.tracks.length'),4)
        for field,value in (('layout','horizontal'),('scale',80),('notation','staff'),('chord-names',False),('chord-diagrams',False)):
            change_view(field,value)
        self.assertTrue(page.evaluate('tabRendered.tracks.every(t=>t.staves[0].showStandardNotation&&!t.staves[0].showTablature)'))
        self.assertTrue(page.evaluate('[...tabRendered.tracks[0].staves[0].chords.values()].every(c=>!c.showName&&!c.showDiagram)'))
        self.assertEqual(path.read_bytes(),original);self.assertEqual(requests,[])
        # Preferences survive a real reload without entering the shared edit history.
        page.reload();page.wait_for_function('S&&!S.rendering');page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('.vt-tab-score svg')
        for selector in ('.vt-tab-view','.vt-tab-inspector'):
            if not page.locator(selector).evaluate('e=>e.open'):page.locator(selector+' > summary').click()
        self.assertEqual(page.get_attribute('.vt-tab-score','data-layout'),'horizontal')
        self.assertEqual(page.get_attribute('.vt-tab-score','data-scale'),'80')
        self.assertEqual(page.get_attribute('.vt-tab-score','data-notation'),'staff')
        self.assertEqual(path.read_bytes(),original);self.assertEqual(requests,[])
        self.capture_engraving(page);change_view('scale',90)
        # Actual notehead clicks select the clicked part, including bass and drums.
        for index,track in enumerate(('guitar2','bass','drums'),1):
            self.click_score_note(page,0,index)
            self.settled(page,'CUR.score?.track==='+json.dumps(track))
            self.assertEqual(page.get_attribute('.vt-tab-edit-caret','data-track'),track)
            self.assertIn(page.evaluate('CUR.ch'),page.evaluate('SCORE.view.score.tracks['+json.dumps(track)+'].channels'))
            action('ghost');edited=path.read_bytes();self.assertNotEqual(edited,original)
            actual=api.from_yaml(edited.decode('utf-8'))
            ghosts=[b['track'] for p in actual['score']['patterns'].values() for b in p['beats'] for n in b['notes'] if n.get('ghost')]
            self.assertEqual(ghosts,[track])
            action('undo');self.assertEqual(path.read_bytes(),original)
            action('redo');self.assertEqual(path.read_bytes(),edited)
            action('undo');self.assertEqual(path.read_bytes(),original)
            marker=page.evaluate("() => {SCORE.editor.setPlayhead({o:0,row:0});const e=document.querySelector('.vt-tab-playhead');return {track:e.dataset.track,hidden:e.hidden}}")
            self.assertEqual(marker,dict(track=track,hidden=False))
        change_view('layout','page');change_view('notation','both')
        change_view('scale',100)
        start,end=(self.tab_lane_point(page,0,i,3,track_index=1) for i in (0,1))
        page.mouse.move(start['x'],start['y']);page.mouse.down();page.mouse.move(end['x'],end['y'],steps=5);page.mouse.up()
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.vt-tab-selection')].map(e=>e.dataset.track)"),['guitar2','guitar2'])
        action('ghost');edited=path.read_bytes()
        ghosts=[b['track'] for p in api.from_yaml(edited.decode('utf-8'))['score']['patterns'].values() for b in p['beats'] for n in b['notes'] if n.get('ghost')]
        self.assertEqual(ghosts,['guitar2']*4)
        action('undo');self.assertEqual(path.read_bytes(),original)
        action('redo');self.assertEqual(path.read_bytes(),edited)
        action('undo');self.assertEqual(path.read_bytes(),original)
        # A one-bar range uses the same atomic expression path as a phrase spanning bars.
        start,end=(self.tab_lane_point(page,0,i,3,track_index=1) for i in (0,1))
        page.mouse.move(start['x'],start['y']);page.mouse.down();page.mouse.move(end['x'],end['y'],steps=5);page.mouse.up()
        page.fill('[data-ui=velocity]','47');action('velocity');edited=path.read_bytes()
        actual=api.from_yaml(edited.decode('utf-8'))
        selected=[n['velocity'] for b in actual['score']['patterns']['C']['beats'] if b['track']=='guitar2' for n in b['notes']]
        self.assertEqual(selected,[47]*4)
        action('undo');self.assertEqual(path.read_bytes(),original)
        action('redo');self.assertEqual(path.read_bytes(),edited)
        action('undo');self.assertEqual(path.read_bytes(),original)
        start,end=(self.tab_lane_point(page,0,i,3,track_index=1) for i in (0,1))
        page.mouse.move(start['x'],start['y']);page.mouse.down();page.mouse.move(end['x'],end['y'],steps=5);page.mouse.up()
        # At 96 BPM the palm-mute cap falls between IT ticks; the whole range must refuse.
        with page.expect_response(lambda r:r.url.endswith('/api/score_command') and r.request.method=='POST') as refused:
            page.click('[data-action=palm-mute]')
        self.settled(page,"document.querySelector('.vt-tab-status').textContent.startsWith('Range edit refused:')")
        refusal=refused.value
        self.assertEqual(refusal.status,400)
        self.assertIn('not representable on the IT tick grid',refusal.json()['error'])
        self.assertEqual(path.read_bytes(),original)
        if expected_failures is not None and refusal in expected_failures:expected_failures.remove(refusal)
        change_view('notation','tab')
        self.assertTrue(page.evaluate('tabRendered.tracks.slice(0,3).every(t=>!t.staves[0].showStandardNotation&&t.staves[0].showTablature)'))
        self.assertTrue(page.evaluate('tabRendered.tracks[3].staves[0].showStandardNotation&&!tabRendered.tracks[3].staves[0].showTablature'))
        change_view('scale',50);page.click('[data-ui=view-reset-scale]');rendered()
        self.assertEqual(page.input_value('[data-ui=view-scale]'),'100')
        change_view('notation','both');change_view('chord-names',True);change_view('chord-diagrams',True);change_view('multitrack',False)
        page.select_option('[data-ui=track]','guitar');rendered();page.evaluate('SCORE.editor.setPlayhead(null);setEdit(false)')
        page.select_option('[data-ui=staff-mode]',saved_staff)
        for selector in reversed(opened):
            if page.locator(selector).evaluate('e=>e.open'):page.locator(selector+' > summary').click()
        page.evaluate("value=>{if(value===null)localStorage.removeItem('vt.scoreView');else localStorage.setItem('vt.scoreView',value)}",saved)
        self.assertEqual(path.read_bytes(),original);self.assertEqual(errors,[])
        return dict(tracks=4,layouts=['page','horizontal'],notation=['both','staff','tab'],preferences_no_writes=True,
                    reload=True,part_hits=True,part_range=True,exact_undo_redo=True,atomic_refusal=True,playhead=True,page_errors=errors)

    def run_drum_ornaments(self,page,path):
        from tests.test_gpimport import TestPercussionOrnamentInterchange as Fixture
        from vulturetracker import gpimport,tgimport
        original=path.read_bytes();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.evaluate("tab('tab');setEdit(true)");opened=[]
        for selector in ('.vt-tab-inspector','.vt-tab-grid-details'):
            if not page.locator(selector).evaluate('e=>e.open'):
                page.locator(selector+' > summary').click();opened.append(selector)
        self.capture_engraving(page)
        def changed(action):
            rev=page.evaluate('SCORE.view.revision');page.click('[data-action='+action+']')
            self.settled(page,f'SCORE.view.revision!=={json.dumps(rev)}')
            self.settled(page,'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        def history():
            saved=path.read_bytes();self.assertNotEqual(saved,original)
            changed('undo');self.assertEqual(path.read_bytes(),original)
            changed('redo');self.assertEqual(path.read_bytes(),saved)
            return api.from_yaml(saved.decode('utf-8'))
        with tempfile.TemporaryDirectory(prefix='vt-drum-ornaments-') as temporary:
            folder=Path(temporary)
            for rate in (8,32):
                page.click('.vt-tab-grid [data-note=roll]')
                self.assertFalse(page.locator('[data-action=repetition]').is_disabled())
                self.assertTrue(page.locator('[data-ui=repetition-type] option[value=trill]').evaluate('e=>e.disabled'),
                    page.evaluate('({track:document.querySelector("[data-ui=track]").value,score:SCORE.view.score.tracks})'))
                self.assertEqual(page.locator('[data-ui=repetition-type] option[value=tremolo_picking]').inner_text(),'Drum roll')
                page.select_option('[data-ui=repetition-type]','tremolo_picking');page.select_option('[data-ui=repetition-value]',str(rate))
                changed('repetition');song=history()
                self.assertEqual(song['score']['patterns']['a']['beats'][0]['notes'][0]['tremolo_picking'],dict(value=rate))
                self.assertTrue(page.locator('.vt-tab-score svg').count())
                changed('undo');self.assertEqual(path.read_bytes(),original)
            for value,on,dead,key in ((32,False,False,42),(16,True,True,38),(64,False,False,42)):
                page.click('.vt-tab-grid [data-note=flam]')
                self.assertEqual(page.inner_text('[data-ui=grace-key-label]'),'Grace drum key')
                self.assertFalse(page.locator('[data-action=grace]').is_disabled())
                page.select_option('[data-ui=grace-kind]','grace');page.fill('[data-ui=grace-fret]',str(key))
                page.select_option('[data-ui=grace-value]',str(value));page.fill('[data-ui=grace-velocity]','47')
                page.select_option('[data-ui=grace-timing]','on' if on else 'before');page.locator('[data-ui=grace-dead]').set_checked(dead)
                changed('grace');song=history()
                self.assertIn('Grace drum key '+str(key),page.locator('.vt-tab-grid [data-note=flam]').get_attribute('title'))
                actual=page.evaluate('tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices.flatMap(v=>v.beats.filter(b=>b.graceType!==alphaTab.model.GraceType.None).flatMap(b=>b.notes.map(n=>n.percussionArticulation))))')
                self.assertEqual(actual,[key])
                page.click('[data-t=export]');page.uncheck('#export-stems');page.fill('#export-dest',str(folder))
                for fmt in ('tg','gp5'):
                    name=f'grace{value}-{int(on)}-{int(dead)}-{fmt}'
                    page.select_option('#export-format',fmt);page.fill('#export-name',name);page.click('#export-go')
                    page.wait_for_function('suffix=>S.export?.status==="done"&&S.export.files?.some(p=>p.endsWith(suffix))',arg=name+'.'+fmt,timeout=30000)
                    data=(folder/(name+'.'+fmt)).read_bytes()
                    restored=tgimport.read_tg(data)[0] if fmt=='tg' else gpimport._native_gp_song(gpimport._read_native_gp(data),song['module']['title'])
                    self.assertEqual(Fixture.performance(restored),Fixture.performance(song))
                page.click('[data-t=tab]');changed('undo');self.assertEqual(path.read_bytes(),original)
        page.click('[data-action=print]')
        frame=page.locator('#score-print-frame').element_handle().content_frame();self.print_ready(frame)
        self.capture_engraving(frame);frame.locator('form button[type=submit]').click();self.print_ready(frame)
        frame.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        self.assertTrue(frame.evaluate('tabRendered.tracks[0].staves[0].isPercussion'))
        self.assertEqual(frame.evaluate('tabRendered.tracks[0].staves[0].bars.flatMap(b=>b.voices.flatMap(v=>v.beats.filter(b=>b.graceType!==alphaTab.model.GraceType.None).flatMap(b=>b.notes.map(n=>n.percussionArticulation))))'),[42])
        self.assertGreater(frame.locator('.vt-print-page svg').count(),0)
        page.get_by_role('button',name='Close preview',exact=True).click()
        page.evaluate('setEdit(false)')
        for selector in reversed(opened):page.locator(selector+' > summary').click()
        self.assertEqual(errors,[])
        return dict(rolls=[8,16,32],grace_values=[16,32,64],drum_articulations=True,print=True,tg_gp5=True,exact_undo_redo=True,page_errors=errors)

    def run_gp_encoding(self,page,path):
        from tests.test_score_collection_page import TestScoreCollectionPage
        from tests.test_real_interchange import TestRealInterchangePage
        from tests.test_gpimport import TestGuitarProEncoding
        from vulturetracker import gpimport
        original=path.read_bytes();song=api.from_yaml(original.decode('utf-8'))
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        saved=page.evaluate("localStorage.getItem('vt-delivery-settings')")
        def verify(target,encoding=None):
            data=Path(target).read_bytes()
            actual=(gpimport._native_gp_song(gpimport._read_native_gp(data,encoding),'GP text encodings') if encoding else api.from_yaml(data.decode('utf-8')))
            self.assertEqual(actual['score'],song['score'])
        with tempfile.TemporaryDirectory(prefix='vt-gp-encoding-') as temporary:
            folder=Path(temporary)
            try:
                TestRealInterchangePage().run_imported_edits(page,path)
                page.click('[data-t=export]');page.select_option('#export-format','gp5')
                self.assertTrue(page.is_visible('#export-gp-options'))
                page.uncheck('#export-stems');page.fill('#export-dest',str(folder))
                for encoding in ('utf-8','shift_jis'):
                    page.fill('#export-gp-encoding',encoding);page.fill('#export-name',encoding);page.click('#export-go')
                    page.wait_for_function('name=>S.export?.status==="done"&&S.export.files?.some(p=>p.endsWith(name+".gp5"))',arg=encoding,timeout=30000)
                    verify(folder/(encoding+'.gp5'),encoding)
                source=folder/'utf-8.gp5';data=source.read_bytes()
                page.evaluate('renderStart()');page.check('#impnative')
                page.locator('#import-gp-options > summary').click();page.fill('#import-gp-encoding','utf-8')
                page.fill('#imppath',str(source))
                with page.expect_response('**/api/import') as response:page.press('#imppath','Enter')
                result=response.value.json();self.assertNotIn('error',result,result)
                target=Path(result['path']);verify(target)
                page.wait_for_function('p=>S?.song?.path===p&&S.song.facts.native_score',arg=str(target))
                page.wait_for_selector('.vt-tab-score .at-surface svg')
                TestRealInterchangePage().run_imported_edits(page,target)
                collection=TestScoreCollectionPage();page.evaluate('collectionOpen()')
                page.locator('#collection-gp-options > summary').click();page.fill('#collection-gp-encoding','utf-8')
                page.get_by_role('button',name='Remember delivery settings',exact=True).click()
                page.reload();page.wait_for_function('S?.song?.facts');page.evaluate('collectionOpen()')
                self.assertEqual(page.evaluate('gpEncoding("collection")'),'utf-8')
                collection.scan(page,folder);page.fill('#collection-filter','utf-8.gp5')
                page.locator('#collection-files input[type=checkbox]').check()
                result=collection.convert(page,folder/'batch','gp5')['results'][0]
                self.assertEqual(result['status'],'done',result);verify(next(p for p in result['files'] if p.endswith('.gp5')),'utf-8')
                with page.expect_response('**/api/import') as response:page.locator('#collection-files button').click()
                result=response.value.json();self.assertNotIn('error',result,result);verify(result['path'])
                page.wait_for_function('p=>S?.song?.path===p',arg=result['path'])
                self.assertEqual(source.read_bytes(),data)
            finally:
                page.evaluate("v=>{if(v===null)localStorage.removeItem('vt-delivery-settings');else localStorage.setItem('vt-delivery-settings',v)}",saved)
                page.evaluate('async p=>{await openSong(p)}',str(path))
        page.click('[data-t=tab]');page.evaluate('setEdit(false)');self.settled(page,'!SCORE.busy')
        self.assertEqual(path.read_bytes(),original);self.assertEqual(errors,[])
        return dict(encodings=['utf-8','shift_jis'],single_batch_collection_open=True,remembered_settings=True,source_unchanged=True,exact_undo_redo=True,page_errors=errors)

    def run_midi_export_options(self,page,path):
        from tests.test_score_collection_page import TestScoreCollectionPage
        from tests.test_real_interchange import TestRealInterchangePage
        from vulturetracker import export
        original=path.read_bytes();song=api.from_yaml(original.decode())
        snap=export.snapshot(song,path.parent,tail=0)
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        TestRealInterchangePage().run_imported_edits(page,path)
        settings=dict(transpose=12,strip=True)
        expected=export.native_to_midi(snap,settings)[0]
        def set_options(prefix,value):
            page.fill('#'+prefix+'-midi-export-transpose',str(value['transpose']))
            page.locator('#'+prefix+'-midi-export-strip').set_checked(value['strip'])
        with tempfile.TemporaryDirectory(prefix='vt-midi-export-options-') as temporary:
            folder=Path(temporary)
            page.click('[data-t=export]');page.select_option('#export-format','mid')
            self.assertTrue(page.is_visible('#export-midi-export'))
            page.uncheck('#export-stems');page.select_option('#export-tail-mode','cut');page.fill('#export-dest',str(folder))
            for name,value in (('defaults',dict(transpose=0,strip=False)),('transposed',settings)):
                set_options('export',value);page.fill('#export-name',name);page.click('#export-go')
                page.wait_for_function('name=>S.export?.status==="done"&&S.export.files?.some(p=>p.endsWith(name+".mid"))',arg=name,timeout=30000)
                self.assertEqual((folder/(name+'.mid')).read_bytes(),export.native_to_midi(snap,value)[0])
            self.assertTrue(any('grace' in w for w in page.evaluate('S.export.warnings')))
            collection=TestScoreCollectionPage();page.evaluate('collectionOpen()')
            collection.scan(page,path.parent);page.fill('#collection-filter',path.name)
            page.locator('#collection-files input[type=checkbox]').check()
            page.select_option('#collection-format','mid');set_options('collection',settings)
            previous=page.evaluate("localStorage.getItem('vt-delivery-settings')")
            try:
                page.get_by_role('button',name='Remember delivery settings',exact=True).click()
                page.reload();page.wait_for_function('S?.song?.facts')
                page.evaluate('collectionOpen()');self.assertEqual(page.evaluate('midiExportSettings("collection")'),settings)
                collection.scan(page,path.parent);page.fill('#collection-filter',path.name)
                page.locator('#collection-files input[type=checkbox]').check()
                result=collection.convert(page,folder/'batch','mid')['results'][0]
                self.assertEqual(result['status'],'done',result)
                self.assertEqual(Path(result['files'][0]).read_bytes(),expected)
                page.click('#collection-close')
            finally:page.evaluate("v=>{if(v===null)localStorage.removeItem('vt-delivery-settings');else localStorage.setItem('vt-delivery-settings',v)}",previous)
        page.evaluate("tab('tab');setEdit(false)")
        self.assertEqual(path.read_bytes(),original);self.assertEqual(errors,[])
        return dict(defaults=True,transpose=12,strip=True,single_and_batch=True,persisted_options=True,source_unchanged=True,exact_undo_redo=True,page_errors=errors)

    def run_gp5_harmonics(self,page,path):
        from vulturetracker import gpimport
        from tests.test_gpexport_legacy import plan
        original=path.read_bytes();source=api.from_yaml(original.decode())
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        target=source['score']['patterns']['m1']['beats'][-1]['notes'][0]['id']
        page.evaluate("tab('tab');setEdit(true)")
        opened=[]
        for selector in ('.vt-tab-inspector','.vt-tab-grid-details'):
            panel=page.locator(selector)
            if not panel.evaluate('e=>e.open'):
                panel.locator('summary').first.click();opened.append(selector)
        page.wait_for_selector(f'.vt-tab-grid [data-note="{target}"]')
        with tempfile.TemporaryDirectory(prefix='vt-gp5-harmonics-') as destination:
            for kind,data in [('tapped',i) for i in range(1,6)]+[('pinch',0),('semi',0),('artificial',2),('artificial',3)]:
                page.click(f'.vt-tab-grid [data-note="{target}"]')
                page.select_option('[data-ui=harmonic-type]',kind)
                page.select_option('[data-ui=harmonic-data]',str(data))
                revision=page.evaluate('SCORE.view.revision')
                page.click('[data-action=harmonic]')
                self.settled(page,f'SCORE.view.revision!=={json.dumps(revision)}')
                changed=path.read_bytes();song=api.from_yaml(changed.decode())
                self.assertEqual(song['score']['patterns']['m1']['beats'][-1]['notes'][0]['harmonic'],dict(type=kind,data=data))
                self.assertNotEqual(changed,original)
                revision=page.evaluate('SCORE.view.revision');page.click('[data-action=undo]')
                self.settled(page,f'SCORE.view.revision!=={json.dumps(revision)}');self.assertEqual(path.read_bytes(),original)
                revision=page.evaluate('SCORE.view.revision');page.click('[data-action=redo]')
                self.settled(page,f'SCORE.view.revision!=={json.dumps(revision)}');self.assertEqual(path.read_bytes(),changed)
                page.click('[data-t=export]');page.uncheck('#export-stems')
                for version in ((4,) if kind=='artificial' else (4,5) if kind in ('pinch','semi') else (5,)):
                    fmt=f'gp{version}';page.select_option('#export-format',fmt)
                    name=f'{kind}-{data}-{fmt}';page.fill('#export-dest',destination);page.fill('#export-name',name);page.click('#export-go')
                    page.wait_for_function('suffix=>S.export?.status==="done"&&S.export.files?.some(p=>p.endsWith(suffix))',arg=name+'.'+fmt,timeout=30000)
                    restored=gpimport._native_gp_song(gpimport._read_native_gp((Path(destination)/(name+'.'+fmt)).read_bytes()),song['module']['title'])
                    self.assertEqual(restored['score'],song['score']);self.assertEqual(plan(restored),plan(song))
                page.click('[data-t=tab]');self.settled(page,'SCORE.view.score.patterns.m1')
                revision=page.evaluate('SCORE.view.revision');page.click('[data-action=undo]')
                self.settled(page,f'SCORE.view.revision!=={json.dumps(revision)}');self.assertEqual(path.read_bytes(),original)
        page.evaluate('setEdit(false)')
        for selector in reversed(opened):page.locator(selector+' > summary').click()
        self.assertEqual(errors,[])
        return dict(tapped_intervals=6,pinch=True,semi=True,gp4_artificial=[2,3],gp4_gp5_roundtrip=True,exact_undo_redo=True,page_errors=errors)

    def run_gp_rhythm_clefs(self,page,path):
        from tests.test_real_interchange import TestRealInterchangePage
        original=path.read_bytes()
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        page.click('[data-t=tab]');page.wait_for_selector('.vt-tab-score .at-surface svg');self.capture_engraving(page)
        page.select_option('[data-ui=track]','t1')
        self.settled(page,'window.tabRendered&&tabRenderedRevision===SCORE.view.revision&&tabRenderApi.boundsLookup?.isFinished')
        def verify(surface):
            self.assertEqual(surface.evaluate('tabRendered.tracks[0].staves[0].bars.map(b=>b.clef)'),
                surface.evaluate('[alphaTab.model.Clef.F4,alphaTab.model.Clef.C3,alphaTab.model.Clef.C4,alphaTab.model.Clef.G2]'))
            self.assertEqual(surface.evaluate('tabRendered.tracks[0].staves[0].bars.map(b=>b.voices[0].beats[0].dots)'),[2]*4)
        verify(page)
        TestRealInterchangePage().run_imported_edits(page,path)
        verify(page)
        page.click('[data-action=print]')
        frame=page.locator('#score-print-frame').element_handle().content_frame();self.print_ready(frame)
        self.capture_engraving(frame)
        frame.locator('form button[type=submit]').click();self.print_ready(frame)
        frame.wait_for_function('window.tabRendered&&tabRenderApi.boundsLookup?.isFinished')
        verify(frame)
        self.assertGreater(frame.locator('.vt-print-page svg').count(),0)
        page.get_by_role('button',name='Close preview',exact=True).click()
        page.evaluate('setEdit(false)')
        self.assertEqual(path.read_bytes(),original);self.assertEqual(errors,[])
        return dict(double_dots=True,clefs=['bass','alto','tenor','treble'],editor_and_print=True,exact_undo_redo=True,page_errors=errors)

    def run_midi_import_options(self,page,path):
        from tests.test_real_interchange import midi_workflow_bytes,TestRealInterchangePage
        from tests.test_score_collection_page import TestScoreCollectionPage
        from vulturetracker import midiimport
        original=path.read_bytes()
        settings=dict(transpose=12,quantize=True,max_duration=32,max_division=3)
        data=midi_workflow_bytes()
        expected,_=midiimport.read_midi_score(data,**settings)
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        saved=page.evaluate("localStorage.getItem('vt-delivery-settings')")
        def set_options(prefix):
            page.locator('#'+prefix+'-midi-options > summary').click()
            page.fill('#'+prefix+'-midi-transpose','12')
            page.check('#'+prefix+'-midi-quantize')
            page.select_option('#'+prefix+'-midi-max_duration','32')
            page.select_option('#'+prefix+'-midi-max_division','3')
        def imported(target):
            self.assertEqual(api.from_yaml(target.read_text(encoding='utf-8'))['score'],expected['score'])
        with tempfile.TemporaryDirectory(prefix='vt-midi-options-') as temporary:
            folder=Path(temporary);source=folder/'study.mid';source.write_bytes(data)
            try:
                page.evaluate('renderStart()');page.wait_for_selector('#imppath')
                page.check('#impnative');set_options('import');page.fill('#imppath',str(source))
                with page.expect_response('**/api/import') as response:page.press('#imppath','Enter')
                result=response.value.json();self.assertNotIn('error',result,result)
                target=Path(result['path'])
                page.wait_for_function('p=>S?.song?.path===p&&S.song.facts.native_score',arg=str(target))
                page.wait_for_selector('.vt-tab-score .at-surface svg');imported(target)
                TestRealInterchangePage().run_imported_edits(page,target)
                collection=TestScoreCollectionPage();page.evaluate('collectionOpen()')
                set_options('collection')
                page.get_by_role('button',name='Remember delivery settings',exact=True).click()
                page.reload();page.wait_for_function('S?.song?.facts');page.evaluate('collectionOpen()')
                self.assertEqual(page.evaluate('midiImportSettings("collection")'),settings)
                collection.scan(page,folder);page.fill('#collection-filter','study.mid')
                page.locator('#collection-files input[type=checkbox]').check()
                result=collection.convert(page,folder/'batch','yaml')['results'][0]
                self.assertEqual(result['status'],'done',result);imported(Path(result['files'][0]))
                with page.expect_response('**/api/import') as response:page.locator('#collection-files button').click()
                result=response.value.json();self.assertNotIn('error',result,result)
                self.assertNotEqual(result['path'],str(target));imported(Path(result['path']))
                page.wait_for_function('p=>S?.song?.path===p',arg=result['path'])
                self.assertEqual(source.read_bytes(),data)
            finally:
                page.evaluate("v=>{if(v===null)localStorage.removeItem('vt-delivery-settings');else localStorage.setItem('vt-delivery-settings',v)}",saved)
                page.evaluate('async p=>{await openSong(p)}',str(path))
        page.click('[data-t=tab]');page.evaluate('setEdit(false)')
        self.settled(page,'!SCORE.busy')
        self.assertEqual(path.read_bytes(),original);self.assertEqual(errors,[])
        return dict(single_batch_collection_open=True,persisted_settings=settings,imported_notes=28,source_unchanged=True,exact_note_undo_redo=True,page_errors=errors)

    def run_library_mixer(self,page,path):
        """Imported part mix, note editing and actual export share the original document."""
        from tests.test_real_interchange import TestRealInterchangePage
        from vulturetracker import tgimport
        import mido
        original=path.read_bytes()
        source=api.from_yaml(original.decode('utf-8'))
        tracks=source['score']['tracks']
        tid=next(iter(tracks));track=tracks[tid]
        wanted=tgimport.track_midi_mix(source,track)
        channel=track['channels'][0]
        volume=source['module']['channels'][channel]['volume']
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        page.click('[data-t=tab]');page.select_option('[data-ui=track]',tid)
        self.open_setup(page)
        feedback=page.inner_text('[data-ui=midi-source-pan]')
        self.assertIn(f"pan {wanted['pan']}, volume {wanted['volume']}",feedback)
        page.click('[data-action=close-setup]')
        TestRealInterchangePage().run_imported_edits(page,path)
        page.click('[data-t=overview]')
        page.click(f'#mv{channel}');page.fill('.typein',str(volume));page.press('.typein','Enter')
        page.wait_for_function('([ch,v])=>S.mix?.volume?.[ch]===v',arg=[str(channel),volume])
        page.click('#writemix');page.wait_for_selector('#diffmodal');page.click('#diffmodal .btn.big')
        page.wait_for_function('ch=>!S.source_volume_channels?.includes(ch)',arg=channel)
        changed=path.read_bytes()
        self.assertNotEqual(changed,original)
        self.assertNotIn('source_volume',api.from_yaml(changed.decode())['score']['tracks'][tid]['midi'])
        page.click('[data-t=tab]')
        for action,expected in [('undo',original),('redo',changed),('undo',original)]:
            self.settled(page, 'SCORE.view.revision.startsWith(S.version.hash)')
            revision=page.evaluate('SCORE.view.revision')
            page.click(f'[data-action={action}]')
            self.settled(page,'SCORE.view.revision!=='+json.dumps(revision))
            self.assertEqual(path.read_bytes(),expected)
        with tempfile.TemporaryDirectory(prefix='vt-library-mix-') as temporary:
            destination=Path(temporary)
            page.click('[data-t=export]');page.uncheck('#export-stems');page.fill('#export-dest',str(destination))
            for fmt in ('tg','mid'):
                page.select_option('#export-format',fmt);page.fill('#export-name','imported-'+fmt);page.click('#export-go')
                page.wait_for_function('name=>S.export?.status==="done"&&S.export.files?.some(p=>p.includes(name))',arg='imported-'+fmt,timeout=30000)
                output=destination/('imported-'+fmt+'.'+fmt)
                if fmt=='tg':
                    again,_=tgimport.read_tg(output.read_bytes())
                    self.assertEqual([tgimport.track_midi_mix(again,t) for t in again['score']['tracks'].values()],
                                     [tgimport.track_midi_mix(source,t) for t in tracks.values()])
                else:
                    messages=[m for t in mido.MidiFile(output).tracks for m in t]
                    for cc,key in ((7,'volume'),(10,'pan')):
                        self.assertTrue(any(m.type=='control_change' and m.control==cc and m.value==wanted[key] for m in messages))
        page.click('[data-t=tab]');page.evaluate('setEdit(false)')
        self.settled(page,'!SCORE.busy')
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual(errors,[])
        return dict(source_mix=wanted,note_and_mix_undo_redo=True,exports=['tg','mid'],source_unchanged=True,page_errors=errors)

    def run_mixer_interchange(self, page, path):
        from vulturetracker import tgimport, gpimport
        import mido
        original = path.read_bytes()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.evaluate("tab('tab');setEdit(true)")
        page.wait_for_selector('[data-ui=track]')
        page.select_option('[data-ui=track]', 'guitar')
        self.open_setup(page)
        self.assertIn('pan 15, volume 63', page.inner_text('[data-ui=midi-source-pan]'))
        page.fill('[data-ui=display-name]', 'Imported mix retained')
        page.locator('.vt-tab-setup button[type=submit]').first.click()
        self.settled(page, "SCORE.view.score.tracks.guitar.name==='Imported mix retained'")
        self.assertEqual(api.from_yaml(path.read_text())['score']['tracks']['guitar']['midi']['source_volume']['value'],63)
        page.click('[data-action=undo]')
        self.settled(page, "SCORE.view.score.tracks.guitar.name!=='Imported mix retained'")
        self.assertEqual(path.read_bytes(),original)
        page.evaluate("tab('overview')")
        page.wait_for_function('S.source_volume_channels?.includes(0)')
        page.click('#mv0'); page.fill('.typein','32'); page.press('.typein','Enter')
        page.wait_for_function("S.mix?.volume?.['0']===32")
        self.assertEqual(path.read_bytes(),original)
        page.click('#writemix'); page.wait_for_selector('#diffmodal')
        self.assertIn('source_volume',page.inner_text('#difflines'))
        page.click('#diffmodal .btn.big')
        page.wait_for_function('!S.source_volume_channels?.includes(0)')
        changed = path.read_bytes()
        changed_song = api.from_yaml(changed.decode())
        self.assertNotIn('source_volume',changed_song['score']['tracks']['guitar']['midi'])
        self.assertIn('source_pan',changed_song['score']['tracks']['guitar']['midi'])
        page.evaluate("tab('tab')")
        self.settled(page,'!SCORE.view.score.tracks.guitar.midi.source_volume')
        page.click('[data-action=undo]')
        self.settled(page,'SCORE.view.score.tracks.guitar.midi.source_volume?.value===63')
        self.assertEqual(path.read_bytes(),original)
        page.click('[data-action=redo]')
        self.settled(page,'!SCORE.view.score.tracks.guitar.midi.source_volume')
        self.assertEqual(path.read_bytes(),changed)
        page.click('[data-action=undo]')
        self.settled(page,'SCORE.view.score.tracks.guitar.midi.source_volume?.value===63')
        self.assertEqual(path.read_bytes(),original)
        with tempfile.TemporaryDirectory(prefix='vt-mixer-export-') as destination:
            page.click('[data-t=export]')
            page.uncheck('#export-stems')
            page.fill('#export-dest',destination)
            for fmt in ('tg','gp5','mid'):
                page.select_option('#export-format',fmt)
                page.fill('#export-name','mixer-'+fmt)
                page.click('#export-go')
                page.wait_for_function('name=>S.export?.files?.some(p=>p.includes(name))&&S.export.status==="done"',arg='mixer-'+fmt,timeout=30000)
                output = Path(destination)/('mixer-'+fmt+'.'+fmt)
                if fmt=='tg':
                    channel = tgimport._xml(output.read_bytes()).find('TGChannel')
                    self.assertEqual((channel.findtext('volume'),channel.findtext('balance')),('63','15'))
                elif fmt=='gp5':
                    channel = gpimport._read_native_gp(output.read_bytes()).tracks[0].channel
                    self.assertEqual((channel.volume,channel.balance),(64,16))
                else:
                    messages = [m for track in mido.MidiFile(output).tracks for m in track]
                    self.assertTrue(any(m.type=='control_change' and m.control==7 and m.value==63 for m in messages))
                    self.assertTrue(any(m.type=='control_change' and m.control==10 and m.value==15 for m in messages))
        page.evaluate("tab('tab');setEdit(false)")
        self.settled(page,'SCORE.view.score.tracks.guitar.midi.source_volume?.value===63')
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual(errors,[])
        return dict(source_mix=True,same_value_write=True,exact_undo_redo=True,exports=['tg','gp5','mid'],page_errors=errors)

    def immediate_native_clipboard(self, cut, fail=False):
        with self.page(NATIVE_TRANSFORM_SONG) as (page, state, folder):
            before = (folder / 'song.yaml').read_bytes()
            raw = state.pattern_rows(0, occurrence='pass-1')['rows']
            page.evaluate("tab('pattern');showPattern(0)")
            page.wait_for_function('PAT.native && PAT.score_positions?.length')
            page.click('#pat [data-score-id="pass-1/note-2"]')
            page.click('[onclick="selCopy(false)"]')
            page.wait_for_function("!EDQ.n && CLIP?.native?.score?.beats[0].notes[0].id==='note-2'")
            page.wait_for_function('PAT.rows && PAT.revision')
            previous_clipboard = page.evaluate('CLIP.native')
            selected = 'note-12' if fail else 'note-1'
            page.click(f'#pat [data-score-id="pass-1/{selected}"]')
            pasted = []
            page.on('request', lambda r: pasted.append(r.post_data_json)
                    if r.method == 'POST' and urlsplit(r.url).path == '/api/pattern_paste' else None)
            # Both commands happen before the asynchronous copy response arrives.
            page.evaluate('cut => {selCopy(cut);selPaste(false);setCursor(0,33,0,0)}', cut)
            page.wait_for_function('!EDQ.n')
            if fail:
                self.assertEqual(pasted, [])
                self.assertIn('earlier edit failed', page.evaluate('EDQ.err').lower())
                self.assertEqual(page.evaluate('CLIP.native'), previous_clipboard)
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
                return
            self.assertEqual(len(pasted), 1)
            self.assertEqual(pasted[0]['clipboard']['score']['beats'][0]['notes'][0]['id'], 'note-1')
            self.assertEqual(pasted[0]['row'], [48, 13])
            self.assertEqual(pasted[0]['occurrence'], 'pass-1')
            if cut:
                self.assertIsNone(page.evaluate('EDQ.err'))
                copied = state.song['score']['patterns']['verse']['beats'][1]['notes']
                self.assertEqual(len(copied), 1)
                self.assertNotEqual(copied[0]['id'], 'note-1')
                self.assertEqual(copied[0]['pitch'], 64)
                self.assertEqual(state.pattern_rows(0, occurrence='pass-1')['rows'], raw)
                page.click('#lv-undo')
                page.wait_for_function("!EDQ.n && PAT.score_positions && !PAT.score_positions.some(p=>p.kind==='note' && p.beat==='beat-1')")
                page.click('#lv-undo')
                page.wait_for_function("!EDQ.n && PAT.score_positions?.some(p=>p.note==='note-1')")
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            else:
                self.assertIn('occupied', page.evaluate('EDQ.err'))
                self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def native_phrase_page(self, order):
        with self.page(NATIVE_TRANSFORM_SONG) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            before = (folder / 'song.yaml').read_bytes()
            score = json.loads(json.dumps(state.song['score']['patterns']['verse']))
            occurrence = f'pass-{order+1}'
            page.evaluate("o=>{tab('pattern');setCursor(o,1,0,0);showPattern(o)}", order)
            page.wait_for_function("o=>PAT.native && PAT.occurrence===o && PAT.rows", arg=occurrence)
            page.evaluate("o=>{setFocus('all');SEL={o,a:{row:1,ch:0,col:0},b:{row:5,ch:1,col:4}};renderPat()}", order)
            page.click('[data-t="phrases"]')
            with page.expect_response(lambda r: urlsplit(r.url).path == '/api/phrase' and r.request.method == 'POST') as capture:
                page.get_by_role('button', name='NEW COMPARISON FROM PATTERN SELECTION').click()
            self.assertNotIn('error', capture.value.json(), capture.value.json())
            page.wait_for_function('S.phrase?.variants?.length===3')
            positions = page.evaluate('S.phrase.score_positions')
            self.assertEqual([(p['note'], p['row'], p['occurrence']) for p in positions],
                             [('note-1', [48, 13], occurrence)])
            rows = page.input_value('#phrase-data').splitlines()
            self.assertEqual(len(rows), 5)
            cells = rows[1].split('|')
            cells[1] = ' C-5 01 v32 D07'
            rows[1] = '|'.join(cells)
            page.fill('#phrase-name', 'Native neighbor')
            page.fill('#phrase-data', '\n'.join(rows))
            page.get_by_role('button', name='SAVE ALTERNATIVE / RATING / NOTE').click()
            page.wait_for_function("S.phrase.variants[0].name==='Native neighbor'")
            self.assertEqual(page.evaluate('S.phrase.score_positions'), positions)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.get_by_role('button', name='▶ Native neighbor', exact=True).click()
            page.wait_for_function("!$('phrase-audio').paused && $('phrase-audio').currentTime>.02")
            response = page.request.get(page.eval_on_selector('#phrase-audio', 'a=>a.src'))
            self.assertEqual(response.status, 200)
            def frame(at):
                exact = at * 60 * 44100 / 137
                return (2 * exact.numerator + exact.denominator) // (2 * exact.denominator)
            with wave.open(io.BytesIO(response.body()), 'rb') as rendered:
                self.assertEqual(rendered.getframerate(), 44100)
                self.assertEqual(rendered.getnframes(), frame(4*order + Fraction(1, 2)) - frame(4*order + Fraction(1, 12)))
                self.assertTrue(any(rendered.readframes(rendered.getnframes())))
            self.assertEqual(page.evaluate('S.phrase.score_positions'), positions)
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.evaluate("$('phrase-audio').pause()")
            page.get_by_role('button', name='YAML DIFF / ACCEPT').click()
            page.wait_for_selector('#workflowmodal.on')
            self.assertIn('C-5 01 v32 D07', page.inner_text('#workflow-diff'))
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)
            page.click('#workflow-confirm')
            page.wait_for_function('S.phrase.accepted===0')
            name = state.song['orders'][order]
            self.assertNotEqual(name, 'verse')
            self.assertEqual([name for i, name in enumerate(state.song['orders']) if i != order], ['verse', 'verse'])
            self.assertEqual(state.song['score']['patterns']['verse'], score)
            self.assertEqual(state.song['score']['patterns'][name], score)
            self.assertIn('C-5 01 v32 D07', state.song['patterns'][name]['data'])
            self.assertEqual(page.evaluate('S.phrase.score_positions'), positions)
            page.click('[data-t="project"]')
            page.get_by_role('button', name='UNDO', exact=True).click()
            page.wait_for_function('S.redo===1')
            self.assertEqual((folder / 'song.yaml').read_bytes(), before)

    def roll_selection_refreshes_stale_tab_occurrence(self, playback, width=1400, height=900):
        with self.page(NATIVE_SONG, width=width, height=height) as (page, state, folder):
            self.assertFalse(state.error, state.error)
            page.evaluate("tab('tab')")
            page.wait_for_selector('.vt-tab-grid [data-note="note-1"]')
            page.click('.vt-tab-grid [data-note="note-1"]')
            page.fill('[data-ui=fret]', '2')
            page.click('[data-action=fret]')
            self.settled(page, "SCORE.view.score.patterns.verse.beats[1].notes[0].pitch===66")
            # TAB stays on order zero while Pattern follows a later occurrence.
            if playback:
                page.click('[data-action=play]')
                page.evaluate("tab('pattern')")
                page.wait_for_function('LV.playing && LV.oi===2 && LV.pos.row>=30')
                page.evaluate('lvStop()')
            else:
                page.evaluate("tab('pattern');showPattern(2)")
            page.wait_for_function("PAT.order===2 && PAT.score_positions?.some(p=>p.id==='pass-3/note-1')")
            if not playback:
                page.evaluate('setCursor(2,39,0,0)')
            page.evaluate("rollToggle();setEdit(true)")
            self.assertEqual(page.evaluate('SCORE.view.order'), 0)
            # Scrolling redraws ROLL; roll_scroll queries the current element, not an old handle.
            roll_scroll(page, '#roll [data-score-id="pass-3/note-1"]')
            note = page.locator('#roll [data-score-id="pass-3/note-1"]')
            hit = page.evaluate("""() => {
                const el=document.querySelector('#roll [data-score-id="pass-3/note-1"]');
                const rect = e => {const r=e.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height}};
                const r=el.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
                const target=document.elementFromPoint(x,y), scroll=document.getElementById('rollscroll');
                return {note:rect(el),target:target?.outerHTML.slice(0,300),hits:target===el||el.contains(target),
                    scroll:{...rect(scroll),clientHeight:scroll.clientHeight,scrollHeight:scroll.scrollHeight,scrollTop:scroll.scrollTop},
                    velocity:rect(document.getElementById('rollvel'))};
            }""")
            self.assertTrue(hit['hits'], json.dumps(hit))
            note.click()
            selected = page.evaluate('CUR.score')
            self.assertIsNotNone(selected)
            self.assertEqual(selected['id'], 'pass-3/note-1')
            self.assertEqual(selected['row'], [48, 13])
            self.assertEqual(selected['at'], [4, 13])
            page.evaluate("tab('tab')")
            self.settled(page, 'SCORE.view.order===2')
            self.assertEqual(page.evaluate('CUR.score'), selected)
            self.assertEqual(page.input_value('[data-ui=at]'), '4/13')
            self.assertEqual(page.input_value('[data-ui=fret]'), '2')
            self.assertEqual(page.get_attribute('.vt-tab-grid [data-note="note-1"]', 'aria-pressed'), 'true')

    def open_tab(self, page):
        page.evaluate("tab('tab')")
        page.wait_for_function("SCORE.editor && SCORE.view?.score && document.querySelector('.vt-tab-grid [data-note=\"note-a\"]')")
        page.wait_for_selector('.vt-tab-score svg')
        self.assertNotIn('rendering failed', page.inner_text('.vt-tab-status'))
        self.assertNotIn('12:1', page.inner_text('.vt-tab-score'))
        self.assertIn('unmetered display groups', page.inner_text('.vt-tab-meter'))

    def settled(self, page, condition):
        try:
            page.wait_for_function("!EDQ.n && !SCORE.fetching && (" + condition + ")", timeout=10000)
        except page_fixture.PlaywrightError as error:
            diagnostic = page.evaluate("""() => ({
                queue: {pending: EDQ.n, error: EDQ.err}, fetching: SCORE.fetching,
                status: document.querySelector('.vt-tab-status')?.textContent,
                highlights: [...document.querySelectorAll('.vt-tab-selection')].map(e=>({...e.dataset})),
                cursor: {...CUR}, focus: {tag: document.activeElement?.tagName, id: document.activeElement?.id,
                    html: document.activeElement?.outerHTML.slice(0, 300)},
                view: {song: SCORE.view?.song, pattern: SCORE.view?.pattern, order: SCORE.view?.order,
                    revision: SCORE.view?.revision, score: SCORE.view?.score},
                events: window.tabKeyTrace || []
            })""")
            self.fail(f'{condition}\n{error}\nTAB diagnostics: {json.dumps(diagnostic, ensure_ascii=False)}')

    def click_score_note(self, page, bar, track_index=0):
        point = page.evaluate("""({bar,track_index})=>{
            const beat=tabRendered.tracks[track_index].staves[0].bars[bar].voices[0].beats.find(b=>b.notes.length);
            const bounds=tabRenderApi.boundsLookup.findBeat(beat).notes.find(n=>n.note===beat.notes[0]).noteHeadBounds;
            const marker=document.createElement('div');
            Object.assign(marker.style,{position:'absolute',left:bounds.x+'px',top:bounds.y+'px',
                width:bounds.w+'px',height:bounds.h+'px',pointerEvents:'none'});
            document.querySelector('.vt-tab-score .at-surface').append(marker);
            marker.scrollIntoView({block:'center'});
            const r=marker.getBoundingClientRect(),point={x:r.x+r.width/2,y:r.y+r.height/2};
            marker.remove();return point;
        }""", dict(bar=bar,track_index=track_index))
        page.mouse.click(point['x'], point['y'])

    def click_tab_lane(self, page, bar, beat, string, voice=0, track_index=0):
        point = self.tab_lane_point(page, bar, beat, string, voice, track_index)
        page.mouse.click(point['x'], point['y'])

    @staticmethod
    def tab_lane_point(page, bar, beat, string, voice=0, track_index=0):
        return page.evaluate("""({bar,beat,string,voice,track_index})=>{
            const b=tabRendered.tracks[track_index].staves[0].bars[bar].voices[voice].beats[beat];
            if (!b) throw new Error('Missing rendered beat '+JSON.stringify({bar,beat,voice,
                counts:tabRendered.tracks[track_index].staves[0].bars.map(b=>b.voices.map(v=>v.beats.length)),
                revision:SCORE.view.revision,renderedRevision:window.tabRenderedRevision}));
            const bounds=tabRenderApi.boundsLookup.findBeats(b).at(-1);
            const renderer=tabRenderApi.renderer.instance.layout.getRendererForBar('tab',b.voice.bar);
            const x=bounds.onNotesX,y=bounds.barBounds.visualBounds.y+renderer.getLineY(string-1);
            const marker=document.createElement('div');
            Object.assign(marker.style,{position:'absolute',left:x+'px',top:y+'px',
                width:'1px',height:'1px',pointerEvents:'none'});
            document.querySelector('.vt-tab-score .at-surface').append(marker);
            marker.scrollIntoView({block:'center'});
            const r=marker.getBoundingClientRect();marker.remove();return {x:r.x,y:r.y};
        }""", dict(bar=bar, beat=beat, string=string, voice=voice, track_index=track_index))

    def capture_engraving(self, page):
        page.evaluate("""() => {
            const render = alphaTab.AlphaTabApi.prototype.renderScore;
            alphaTab.AlphaTabApi.prototype.renderScore = function(score, ...args) {
                window.tabRendered = score;
                window.tabRenderedRevision = typeof SCORE === 'undefined' ? null : SCORE.view?.revision;
                window.tabRenderApi = this;
                window.tabRenderCount = (window.tabRenderCount || 0) + 1;
                return render.call(this, score, ...args);
            };
        }""")

    def print_ready(self, page):
        page.wait_for_function("document.querySelector('[data-print=print]:not(:disabled)') || document.querySelector('.vt-print-status')?.textContent.startsWith('Cannot print')")
        self.assertFalse(page.locator('[data-print=print]').is_disabled(), page.inner_text('.vt-print-status'))

    def print_url(self, page, state, **overrides):
        query = dict(token=page.url.split('token=')[1], song=str(state.song_path), revision=state.text_sha())
        query.update(overrides)
        return f'{urlsplit(page.url).scheme}://{urlsplit(page.url).netloc}/score-print?{urlencode(query)}'
