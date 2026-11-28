"""Portable Node and Python checks for tablature JS helpers, syntax projections and state compilation."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_gui import RATE, sine
from vulturetracker import gui
from vulturetracker.wavload import write_wav


SONG = """\
module: {title: Tab fixture, tempo: 125, speed: 2, channels: [{name: High}, {name: Low}]}
samples:
  1: {file: a.wav, name: Guitar}
patterns:
  verse:
    rows: 25
    data: |
      00: ... .. ... D07 | ... .. ... ...
orders: [verse]
score:
  version: 1
  tracks:
    guitar: {tuning: [64, 59], channels: [0, 1], capo: 0, instrument: 1}
  order_ids: [occ-verse]
  patterns:
    verse:
      row_step: [1, 12]
      beats:
        - {id: beat-a, track: guitar, voice: 0, at: [0, 1], written: {value: 8, dots: 0, tuplet: [3, 2]}, notes: [{id: note-a, pitch: 64, string: 1, fret: 0}]}
        - {id: beat-b, track: guitar, voice: 0, at: [1, 1], written: {value: 4, dots: 0, tuplet: [1, 1]}, notes: [{id: note-b, pitch: 62, string: 2, fret: 3}]}
  ties: []
"""

TIE_SONG = SONG.replace(
    'at: [1, 1], written: {value: 4, dots: 0, tuplet: [1, 1]}, notes: [{id: note-b, pitch: 62, string: 2, fret: 3}]',
    'at: [1, 3], written: {value: 8, dots: 0, tuplet: [3, 2]}, notes: [{id: note-b, pitch: 64, string: 1, fret: 0}]')
RAW_SONG = SONG.split('score:\n')[0].replace(
    '00: ... .. ... D07 | ... .. ... ...',
    '00: E-5 01 ... D07 | ... .. ... ...\n'
    '      01: ... .. ... ... | ... .. ... ...\n'
    '      02: ... .. ... ... | ... .. ... ...\n'
    '      03: ... .. ... ... | ... .. ... ...\n'
    '      04: === .. ... ... | ... .. ... ...') + """score:
  version: 1
  tracks:
    guitar: {tuning: [64, 59], channels: [0, 1], capo: 0, instrument: 1}
  order_ids: [occ-verse]
  patterns: {}
  ties: []
"""

PRINT_SONG = """\
module: {title: Full song print, tempo: 125, speed: 2, channels: [{name: Lead high}, {name: Lead low}, {name: Bass high}, {name: Bass low}]}
samples:
  1: {file: a.wav, name: Guitar}
patterns:
  verse: {rows: 48, data: ''}
  bridge: {rows: 48, data: ''}
  repeat: {rows: 48, data: ''}
orders: [verse, bridge, repeat, repeat]
score:
  version: 1
  tracks:
    lead: {name: Lead guitar, tuning: [64, 59], channels: [0, 1], capo: 0, instrument: 1, clef: treble, key: {fifths: 6, mode: major}}
    bass: {name: Bass guitar, tuning: [40, 35], channels: [2, 3], capo: 0, instrument: 1, clef: bass, key: {fifths: -3, mode: minor}}
  order_ids: [verse-1, bridge-1, repeat-1, repeat-2]
  patterns:
    verse:
      row_step: [1, 12]
      beats:
        - {id: lead-a, track: lead, voice: 0, at: [0, 1], written: {value: 1}, notes: [{id: lead-note-a, pitch: 65, string: 1, fret: 1, spelling: {step: E, alter: 1}}]}
        - {id: bass-a, track: bass, voice: 0, at: [0, 1], written: {value: 2, dots: 1}, notes: [{id: bass-note-a, pitch: 40, string: 1, fret: 0}]}
    repeat:
      row_step: [1, 12]
      beats:
        - {id: lead-r, track: lead, voice: 0, at: [0, 1], written: {value: 2, dots: 1}, notes: [{id: lead-note-r, pitch: 65, string: 1, fret: 1, spelling: {step: E, alter: 1}}]}
        - {id: bass-r, track: bass, voice: 0, at: [0, 1], written: {value: 2, dots: 1}, notes: [{id: bass-note-r, pitch: 40, string: 1, fret: 0}]}
    bridge:
      row_step: [1, 12]
      beats:
        - {id: lead-b, track: lead, voice: 0, at: [0, 1], written: {value: 2, dots: 1}, notes: [{id: lead-note-b, pitch: 65, string: 1, fret: 1, spelling: {step: E, alter: 1}}]}
        - {id: bass-b, track: bass, voice: 0, at: [0, 1], written: {value: 2, dots: 1}, notes: [{id: bass-note-b, pitch: 43, string: 1, fret: 3}]}
  measures:
    - {id: crossing, from: {occurrence: verse-1, at: [0, 1]}, to: {occurrence: bridge-1, at: [2, 1]}, meter: [6, 4]}
    - {id: bridge-tail, from: {occurrence: bridge-1, at: [2, 1]}, to: {occurrence: repeat-1, at: [0, 1]}, meter: [2, 4]}
    - {id: repeated-verse, from: {occurrence: repeat-1, at: [0, 1]}, to: {occurrence: repeat-2, at: [4, 1]}, meter: [8, 4]}
  ties:
    - {from: {occurrence: verse-1, note: lead-note-a}, to: {occurrence: bridge-1, note: lead-note-b}}
"""

NATIVE_SONG = """\
module: {title: Exact native TAB, tempo: 137, speed: 2, channels: [{name: Guitar}]}
samples:
  1: {file: a.wav, name: Guitar}
patterns:
  verse: {rows: 48, data: ''}
orders: [verse, verse, verse]
score:
  version: 1
  tracks:
    guitar: {tuning: [64], channels: [0], instrument: 1}
  order_ids: [pass-1, pass-2, pass-3]
  patterns:
    verse:
      row_step: [1, 12]
      beats:
""" + ''.join(
    f'        - {{id: beat-{i}, track: guitar, voice: 0, at: [{4*i}, 13], '
    f'written: {{value: 8, tuplet: [13, 8]}}, notes: [{{id: note-{i}, pitch: 64}}]}}\n'
    for i in range(13)
) + """\
  ties:
    - {from: {occurrence: pass-1, note: note-12}, to: {occurrence: pass-2, note: note-0}}
"""


class TestTablatureSyntax(unittest.TestCase):
    def test_fretboard_catalogue_spelling_and_preferences(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.fb={scaleCatalogue,scaleRoots,rootPitch,scaleHas,scaleFifths,keySpelling,fretboardPreferences};'),{window:target});
const f=target.fb,major=f.scaleCatalogue[0][1];
assert.equal(f.scaleCatalogue.length,275);assert.equal(f.scaleRoots.length,17);
assert.equal(f.scaleCatalogue[0][0],'Major Scale');
assert.equal(f.scaleCatalogue.find(s=>s[0]==='Chromatic Scale')[1],4095);
assert(f.scaleCatalogue.some((s,i,a)=>a.some((x,j)=>i!==j&&x[1]===s[1]))); // source aliases retained
for(const [root,fifths] of [['C',0],['D',2],['Db',-5],['C#',7],['F#',6],['Gb',-6],['F',-1]]){
 assert.equal(f.scaleFifths(major,root),fifths,root);
 for(let p=0;p<128;p++)assert.equal(f.scaleHas(major,f.rootPitch(root),p),
  [0,2,4,5,7,9,11].includes((p-f.rootPitch(root)+120)%12));
}
assert.equal(f.keySpelling(65,7).step,'E');assert.equal(f.keySpelling(60,7).step,'B');
assert.equal(f.keySpelling(59,-6).step,'C');
const p=f.fretboardPreferences({font:'serif',root:'Db',scale:274,spacing:60,notes:'#123456',size:999,direction:'oops',open:true});
assert.equal(p.size,12);assert.equal(p.direction,'right');assert.equal(p.font,'serif');
assert.equal(p.root,'Db');assert.equal(p.scale,274);assert.equal(p.spacing,60);assert.equal(p.notes,'#123456');assert(p.open);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])

    def test_percussion_projection_keys_symbols_lanes_ties_and_source_immutability(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;'),{window:target,alphaTab});
const spec={tuning:[0,0,0],channels:[0,1,2],capo:0,midi:{bank:128,program:0},clef:'bass',key:{fifths:4}};
const note=(id,key,lane)=>({id,pitch:key,string:lane,fret:key});
const notes=[[note('h1',42,1),note('h2',42,2)],[note('t2',42,2),note('t1',42,1)],
 [note('low',1,1),note('snare',38,2)],[note('high',100,1),note('open',46,2)],[note('hat',42,1),note('kick',36,2)]];
const source=notes.map((notes,i)=>({id:'b'+i,track:'d',voice:0,at:[i,1],written:{value:4},notes}));
const before=JSON.stringify([spec,source]),score=new alphaTab.model.Score(),seen=[];
const ranges=[{from:[0,1],to:[4,1],meter:[4,4],authored:true},{from:[4,1],to:[8,1],meter:[4,4],authored:true}];
const track=target.project(score,'d',spec,ranges,source,new Set(['t1','t2']),()=>{},
 (n,original)=>seen.push({n,original}));
score.finish(new alphaTab.Settings());
const staff=track.staves[0],art=track.percussionArticulations,by=id=>seen.find(x=>x.original.id===id).n;
assert(staff.isPercussion);assert.equal(staff.showTablature,false);assert.equal(staff.tuning.length,0);
assert(staff.bars.every(b=>b.clef===alphaTab.model.Clef.Neutral&&b.keySignature===0));
for(let key=1;key<=100;key++)assert.equal(art[key].outputMidiNumber,key);
for(const {n,original} of seen){assert(n.isPercussion);assert(!n.isStringed);
 assert.equal(art[n.percussionArticulation].outputMidiNumber,original.pitch);}
assert.equal(by('high').percussionArticulation,100);assert.equal(art[100].staffLine,0);
assert.equal(art[100].noteHeadDefault,alphaTab.model.MusicFontSymbol.NoteheadBlack);
assert.equal(by('h1').percussionArticulation,101);assert.equal(by('t1').percussionArticulation,42);
assert.equal(by('hat').percussionArticulation,101);
assert.equal(by('t1').tieOrigin,by('h1'));assert.equal(by('t2').tieOrigin,by('h2'));
assert.equal(art[46].noteHeadDefault,alphaTab.model.MusicFontSymbol.NoteheadXBlack);
assert.equal(art[46].techniqueSymbol,alphaTab.model.MusicFontSymbol.FretboardO);
assert.equal(art[101].techniqueSymbol,alphaTab.model.MusicFontSymbol.NoteheadPlusBlack);
const cropped=new alphaTab.model.Score();
target.project(cropped,'d',spec,[{from:[1,1],to:[4,1],meter:[3,4],authored:true}],source,new Set());
cropped.finish(new alphaTab.Settings());
assert(cropped.tracks[0].staves[0].bars[0].voices[0].beats[0].notes.every(n=>n.percussionArticulation===42));
assert.equal(JSON.stringify([spec,source]),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])

    def test_lyrics_projection_occurrences_voices_fragments_and_crop(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;window.timeline=printTimeline;'),{window:target,alphaTab});
const source=[
 {id:'rest',track:'g',voice:0,at:[0,1],written:{value:4},notes:[]},
 {id:'head',track:'g',voice:1,at:[0,1],written:{value:4},notes:[{id:'n',pitch:64,string:1,fret:0}]},
 {id:'tail',track:'g',voice:1,at:[1,1],written:{value:4},notes:[{id:'t',pitch:64,string:1,fret:0}]}];
const view={orders:['p','p'],pattern_names:['p'],rows:[48],row_step:[1,12],
 lyrics:{anchors:[['A','head',1,'hy-phen + _ [x]'],['A','tail',1,''],['B','head',1,'\u00a0word\u00a0'],['B','tail',1,'last']]
 .map(([occurrence,beat,voice,display_text])=>({track:'g',pattern:'p',occurrence,beat,voice,display_text})),errors:[]},
 score:{order_ids:['A','B'],tracks:{g:{tuning:[64],lyrics:{from_measure:1,text:'raw untouched'}}},
 patterns:{p:{row_step:[1,12],beats:source}},ties:[{from:{occurrence:'A',note:'n'},to:{occurrence:'A',note:'t'}}]}};
const before=JSON.stringify(view),timeline=target.timeline(view);
function project(ranges){
 const score=new alphaTab.model.Score(),seen=[];
 target.project(score,'g',view.score.tracks.g,ranges,timeline.source,timeline.tieTargets,
  (b,o,at,end,voice)=>{if(b.lyrics)seen.push([o.sourceOccurrence,o.id,voice,b.lyrics[0]])});
 score.finish(new alphaTab.Settings());return seen;
}
const ranges=[{from:[0,1],to:[1,2],meter:[1,8],authored:true},
 {from:[1,2],to:[4,1],meter:[7,8],authored:true},{from:[4,1],to:[8,1],meter:[4,4],authored:true}];
assert.deepStrictEqual(project(ranges),[['A','head',1,'hy-phen + _ [x]'],['B','head',1,'\u00a0word\u00a0'],['B','tail',1,'last']]);
assert.deepStrictEqual(project(ranges.slice(2)),[['B','head',1,'\u00a0word\u00a0'],['B','tail',1,'last']]);
assert.deepStrictEqual(project([{from:[9,2],to:[8,1],meter:[7,8],authored:true}]),[['B','tail',1,'last']]);
assert.equal(JSON.stringify(view),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_fixture_compiles_in_state(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gui, 'remember_song'):
            folder = Path(tmp)
            write_wav(folder / 'a.wav', RATE, [sine(440)])
            path = folder / 'song.yaml'
            path.write_bytes(SONG.encode('utf-8'))
            state = gui.State(path, headless=True)
            try:
                self.assertFalse(state.error, state.error)
                self.assertEqual(len(state.mod.patterns[0].rows), 25)
                positions = state.score_view()['positions']
                self.assertEqual([(p['note'], p['row'], p['end_row']) for p in positions if p['kind'] == 'note'],
                                 [('note-a', [0, 1], [4, 1]), ('note-b', [12, 1], [24, 1])])
            finally:
                state.close()

    def test_script_parses(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = Path(__file__).resolve().parents[1] / 'vulturetracker' / 'web' / 'tablature.js'
        result = subprocess.run([node, '--check', str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        html = script.parent.parent / 'gui.html'
        for body in re.findall(r'<script(?:\s[^>]*)?>(.*?)</script>', html.read_text(encoding='utf-8'), re.S):
            result = subprocess.run([node, '-e', "new Function(require('fs').readFileSync(0,'utf8'))"],
                                    input=body, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_repeat_transport_contract_preserves_authored_selection(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),assert=require('assert');
const html=fs.readFileSync('vulturetracker/gui.html','utf8');
const code=html.split('// ---- source/play coordinate mapping')[1].split('// ---- song overview')[0];
assert(code,'mapping helpers missing');
let S={version:{hash:'rev'},playback_revision:'rev-full',orders:null,song:{facts:{duration:10,orders:[
 {order:0,index:4,occurrence:'A',rows:4,playback_loop_error:'Source region maps to disjoint played spans'},
 {order:1,index:5,occurrence:'B',rows:4},
 {order:2,index:4,occurrence:'C',rows:4,playback_loop:{from:[4,0],to:[4,3]}}]}}},LV={pos:null,plan:null},solo=false;
const visits=[0,1,0,1,2].map((source,i)=>({order:i,index:10+i,id:'v'+i,
 source_order:source,source_occurrence:['A','B','C'][source],source_from:[0,1],source_to:[4,1],
 at:[i*4,1],duration:[4,1],pass:i<2?1:2,rows:4,start:i*2,seconds:2,row_times:[0,.5,1,1.5,2]}));
S.song.facts.playback_orders=visits;
eval(code+`
assert.equal(sourceVisit(0,1).visit.id,'v0');
LV.pos={playId:'v2',revision:'rev-full'};
assert.equal(sourceVisit(0,1).visit.id,'v2');
assert.equal(sourceVisit(2,1).visit.id,'v4'); // same pattern, different source occurrence
assert.throws(()=>sourceVisit(9,0),/reachable/);
const m={order:2,row:1,sourceOrder:0,sourceOccurrence:'A',sourceRow:1,
 sourceAt:[3,2],sourceScoreRow:[3,2],playId:'v2',pass:2,revision:'rev-full'};
assert.equal(sourcePosition(m).o,0);
assert.equal(sourcePosition(m).playOrder,2);
assert.deepEqual(sourcePosition(m).exactRow,[3,2]);
assert.equal(sourcePosition({...m,revision:'old'}),null);
assert.equal(sourcePosition({...m,sourceOccurrence:'C'}),null);
assert.throws(()=>patternPlaybackLoop(0),/disjoint/);
assert.deepEqual(patternPlaybackLoop(2),{from:[4,0],to:[4,3]});
S.playback_region={revision:'rev-full',from:[2,0],to:[3,3],start:4,end:8};
assert.deepEqual(playbackWindow(),{start:4,end:8});
assert.deepEqual(renderPlaybackOrders().map(x=>x.id),['v2','v3']);
S.playback_region.revision='old';
assert.equal(playbackWindow(),null);
delete S.song.facts.playback_orders;
assert.equal(playbackOrders(),null);
assert.deepEqual(sourceVisit(0,2),{order:0,row:2});
`);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_report_position_omits_private_playback_plan_and_visit(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),assert=require('assert'),html=fs.readFileSync('vulturetracker/gui.html','utf8');
const code='function reportPlayPosition'+html.split('function reportPlayPosition')[1].split('async function agReportUI')[0];
eval(code+`
const p={o:0,row:30,exactRow:[61,2],occurrence:'A',playId:'pass2',playOrder:3,playRow:6,pass:2,
 revision:'full-revision',scoreFrame:48000,visit:{row_times:Array(4000).fill(1.234)},
 playbackPlan:{events:Array(1000).fill({id:'attack',frame:1})}};
assert(JSON.stringify(p).length>8192);
const report=reportPlayPosition(p);
assert(JSON.stringify(report).length<512);
assert(!('visit' in report));assert(!('playbackPlan' in report));
assert.equal(report.row,30);assert.equal(report.playRow,6);assert.deepEqual(report.exactRow,[61,2]);
assert.equal(report.playId,'pass2');assert.equal(reportPlayPosition(null),null);
`);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fragment_source_rows_offline_time_and_backend_loop_contract(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),assert=require('assert'),html=fs.readFileSync('vulturetracker/gui.html','utf8');
const helpers=html.split('// ---- source/play coordinate mapping')[1].split('// ---- song overview')[0];
const pos='function posAt'+html.split('function posAt')[1].split('function playPos')[0];
const time='function timeAt'+html.split('function timeAt')[1].split('function loopSpan')[0];
let S={version:{hash:'rev'},playback_revision:'rev-full',orders:null,
 song:{facts:{duration:8,orders:[{order:0,occurrence:'A',rows:48,playback_loop:{from:[0,0],to:[3,23]}}]}}},
 LV={pos:{playId:'tail2',revision:'rev-full'}};
S.song.facts.playback_orders=[0,1,2,3].map(i=>({id:['head1','tail1','head2','tail2'][i],
 order:i,source_order:0,source_occurrence:'A',source_from:[i%2*2,1],source_to:[i%2*2+2,1],
 at:[i*2,1],duration:[2,1],rows:24,start:i*2,seconds:2,row_times:Array.from({length:25},(_,r)=>r/12)}));
eval(helpers+pos+time+`
assert.deepEqual(sourceVisit(0,30).row,6);assert.equal(sourceVisit(0,30).order,3);
assert.deepEqual(sourceVisit(0,[61,2]).row,[13,2]);
assert.equal(sourceVisit(0,24,null).order,1);
assert.throws(()=>sourceVisit(0,48),/reachable/);
const p=posAt(6.5);assert.equal(p.row,30);assert.equal(p.playRow,6);assert.equal(p.playOrder,3);
assert.equal(timeAt(0,30),6.5);
S.playback_region={revision:'rev-full',start:6.25,end:7.5};
assert.deepEqual(renderPlaybackOrders().map(v=>v.id),['tail2']);
assert.equal(posAt(.25).row,30);assert.equal(timeAt(0,30),.25);
assert.deepEqual(patternPlaybackLoop(0),{from:[0,0],to:[3,23]});
S.song.facts.orders[0].playback_loop_error='disjoint';
assert.throws(()=>patternPlaybackLoop(0),/disjoint/);
assert.throws(()=>fragmentRowOffset({source_from:[1,13],duration:[2,1],rows:24}),/row grid/);
`);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repeat_tab_playhead_uses_performed_clock_and_source_binding(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),assert=require('assert'),{nativeScoreClock}=require('./vulturetracker/web/engine-core.js');
const js=fs.readFileSync('vulturetracker/web/tablature.js','utf8');
const helpers=js.slice(js.indexOf('  const gcd'),js.indexOf('  const divisions'));
const marker=js.slice(js.indexOf('    function markPlayhead()'),js.indexOf('    function setPlayhead'));
const plan={tempo:120,tempos:[{at:[0,1],bpm:120},{at:[4,1],bpm:60}],row_step:[1,12]};
let view={order:0,tempo:120,row_step:[1,12],orders:['p'],score:{order_ids:['A']},occurrences:[{id:'A',at:[0,1]}]},clock=nativeScoreClock(view),
 playbackClockPlan=null,playbackClock=null,voice=0,renderedBeats=[],api=null,track='g',board={open:false},piano={open:false};
const rawPreview=()=>false,occurrence=()=>'A',rowStep=()=>[1,12],beats=()=>[
 {id:'first',at:[0,1],written:{value:4}},{id:'second',at:[1,1],written:{value:4}}];
const resolvedBeats=()=>beats().map(b=>({...b,track:'g',voice:0}));
const buttons=beats().map(b=>({dataset:{beat:b.id},classList:{toggle(k,on){this.on=on}}}));
const grid={querySelectorAll:()=>buttons},scoreCursor={},scoreHost={querySelector:()=>null};
let playhead={o:0,occurrence:'A',visit:{at:[8,1],source_from:[0,1],source_to:[4,1]},
 playbackPlan:plan,scoreFrame:7*48000,sampleRate:48000,factorQ:65536};
eval(helpers+marker+`
markPlayhead();
assert.deepEqual(buttons.map(b=>b.classList.on),[false,true]); // source beat 1 at performed quarter 9
playhead.scoreFrame--;
markPlayhead();assert.deepEqual(buttons.map(b=>b.classList.on),[true,false]);
playhead.occurrence='B';markPlayhead();assert(buttons.every(b=>!b.classList.on));
playhead.occurrence='A';playhead.playbackPlan=null;
markPlayhead();assert(buttons.every(b=>!b.classList.on)); // no authored clock fallback
`);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repeat_reload_resolves_source_before_resuming(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),assert=require('assert');
const html=fs.readFileSync('vulturetracker/gui.html','utf8');
const code='async function lvLoad'+html.split('async function lvLoad')[1].split('function lvMsg')[0];
let S={version:{hash:'new'},song:{path:'song',facts:{orders:[{occurrence:'B'},{occurrence:'A'}]}}},
 CUR={o:0,row:0},messages=[],calls=[],valid=true;
const bundle={song:'song',revision:'new-full',sample_rate:48000,backing_it:'',plan:{tempo:120}};
const fetch=async()=>({ok:true,json:async()=>bundle}),lvKey=()=>S.version.hash,
 playbackOrders=()=>[{}],renderLiveBar=()=>{},lvSync=()=>valid,REHEARSAL={active:false};
const sourceVisit=(oi,row,current)=>{calls.push([oi,row,current]);return {order:3,row}};
let LV={ctx:{sampleRate:48000},planRevision:'old-full',playing:true,
 pos:{sourceOccurrence:'A',sourceScoreRow:[13,2]},node:{port:{postMessage(m){
 messages.push(m);if(m.type==='load')queueMicrotask(()=>LV.loads[m.id].ok());
 }}}};
eval(code+`
(async()=>{
 await lvLoad(true);
 assert.deepEqual(calls,[[1,[13,2],{sourceOccurrence:'A',sourceScoreRow:[13,2],revision:'new-full'}]]);
 assert.equal(messages[0].keep,false);
 assert.equal(messages[0].revision,'new-full');
 assert.deepEqual([messages[0].order,messages[0].row],[3,[13,2]]);
 assert.deepEqual(messages[1],{type:'play',order:3,row:[13,2]});
 messages=[];calls=[];await lvLoad(true);
 assert.equal(messages[0].keep,true);assert.equal(messages.length,1);assert.equal(calls.length,0);
 LV.planRevision='old-full';messages=[];valid=false;await lvLoad(true);
 assert.equal(messages.length,1); // a refused current selection cannot be restarted after load
})().catch(e=>{console.error(e);process.exitCode=1});
`);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repeat_notation_projects_authored_bars_and_additional_pass_count(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const code=fs.readFileSync('./vulturetracker/web/tablature.js','utf8'),hook='window.VultureTab = {mount, mountPrint};',target={};
vm.runInNewContext(code.replace(hook,hook+'window.project=notationTrack;window.timeline=printTimeline;'),{window:target,alphaTab});
const view={orders:['a','b','a'],pattern_names:['a','b'],rows:[48,48],row_step:[1,12],score:{order_ids:['A','B','C'],tracks:{guitar:{tuning:[64,59]}},
 patterns:{a:{row_step:[1,12],beats:[]},b:{row_step:[1,12],beats:[]}},ties:[],measures:[
 {id:'A',from:{occurrence:'A',at:[0,1]},to:{occurrence:'A',at:[4,1]},meter:[4,4],repeat_open:true},
 {id:'B',from:{occurrence:'B',at:[0,1]},to:{occurrence:'B',at:[4,1]},meter:[4,4],repeat_close:100,endings:[1,8]},
 {id:'C',from:{occurrence:'C',at:[0,1]},to:{occurrence:'C',at:[4,1]},meter:[4,4]}]}};
const before=JSON.stringify(view),timeline=target.timeline(view),score=new alphaTab.model.Score();
target.project(score,'guitar',{tuning:[64,59]},timeline.ranges,timeline.source,timeline.tieTargets);
assert.equal(score.masterBars.length,3); // authored once, not the performed traversal
assert.equal(score.masterBars[0].isRepeatStart,true);
assert.equal(score.masterBars[1].repeatCount,101);
assert.equal(score.masterBars[1].alternateEndings,129);
assert.equal(score.masterBars[2].repeatCount,0);
assert.equal(JSON.stringify(view),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_fragment_notation_marks_only_actual_measure_edges(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;window.ranges=measureRanges;'),{window:target,alphaTab});
const spec={tuning:[64]},view={orders:['p','p','p'],rows:[48],pattern_names:['p'],row_step:[1,12],score:{
 order_ids:['A','B','C'],tracks:{guitar:spec},patterns:{p:{row_step:[1,12],beats:[]}},measures:[
 {from:{occurrence:'A',at:[0,1]},to:{occurrence:'A',at:[2,1]},meter:[2,4]},
 {from:{occurrence:'A',at:[2,1]},to:{occurrence:'C',at:[0,1]},meter:[6,4],
  repeat_open:true,repeat_close:1,endings:[1,2],marker:{title:'Crossing'},swing:'eighth'},
 {from:{occurrence:'C',at:[0,1]},to:{occurrence:'C',at:[4,1]},meter:[4,4]}]}};
const bars=oid=>{const score=new alphaTab.model.Score();
 target.project(score,'guitar',spec,target.ranges(view,oid),[],new Set());return score.masterBars};
const a=bars('A'),b=bars('B'),c=bars('C');
assert.equal(a.length,2);assert.equal(a[1].isRepeatStart,true);assert.equal(a[1].repeatCount,0);
assert.equal(a[1].alternateEndings,3);assert.equal(a[1].section.text,'Crossing');
assert.equal(b.length,1);assert.equal(b[0].isRepeatStart,false);assert.equal(b[0].repeatCount,2);
assert.equal(b[0].alternateEndings,0);assert.equal(b[0].section,null);assert.equal(b[0].tripletFeel,0);
assert.equal(c.length,1);assert.equal(c[0].repeatCount,0); // B-end and C-start are one boundary
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_tap_slap_pop_projection_mixed_voices_ties_and_fragments(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;window.timeline=printTimeline;'),{window:target,alphaTab});
const source=[
 {id:'mixed',track:'g',voice:0,at:[0,1],written:{value:4},text:'Keep cue',notes:[
  {id:'hi',pitch:64,string:1,fret:0,tapping:true,harmonic:{type:'tapped',data:0},velocity:79},
  {id:'lo',pitch:59,string:2,fret:0,popping:true}]},
 {id:'other',track:'g',voice:1,at:[0,1],written:{value:4},notes:[{id:'other',pitch:65,string:1,fret:1,slapping:true}]},
 {id:'tail',track:'g',voice:0,at:[1,1],written:{value:4},notes:[{id:'tail',pitch:64,string:1,fret:0,tapping:true}]}];
const view={orders:['p'],pattern_names:['p'],rows:[48],row_step:[1,12],score:{order_ids:['o'],
 tracks:{g:{tuning:[64,59]}},patterns:{p:{row_step:[1,12],beats:source}},
 ties:[{from:{occurrence:'o',note:'hi'},to:{occurrence:'o',note:'tail'}}]}};
const before=JSON.stringify(view),timeline=target.timeline(view),score=new alphaTab.model.Score(),seen=[];
target.project(score,'g',view.score.tracks.g,
 [{from:[0,1],to:[1,2],meter:[1,8],authored:true},{from:[1,2],to:[4,1],meter:[7,8],authored:true}],
 timeline.source,timeline.tieTargets,(b,o,at,end,voice)=>seen.push({b,o,voice}));
score.finish(new alphaTab.Settings());
const marked=seen.filter(x=>x.b.tap||x.b.slap||x.b.pop);
assert.deepStrictEqual(marked.map(x=>[x.o.id,x.voice,x.b.tap,x.b.slap,x.b.pop]),
 [['other',1,false,true,false],['tail',0,true,false,false]]);
const mixed=seen.filter(x=>x.b.text?.includes('Tap: string 1'));
assert.equal(mixed.length,1);assert(mixed[0].b.text.includes('Pop: string 2'));assert(mixed[0].b.text.includes('Keep cue'));
assert(!mixed[0].b.tap&&!mixed[0].b.slap&&!mixed[0].b.pop);
assert.equal(mixed[0].b.notes.find(n=>n.string===2).harmonicType,alphaTab.model.HarmonicType.Tap);
assert.equal(JSON.stringify(view),before);
for (const type of ['natural','artificial','tapped','pinch','semi']) for (const [flag,letter] of [['tapping','T'],['slapping','S'],['popping','P']]) {
 const s=new alphaTab.model.Score(),ns=[{id:'h',pitch:76,string:1,fret:12,harmonic:{type,data:0},[flag]:true}],bs=[];
 target.project(s,'g',view.score.tracks.g,[{from:[0,1],to:[4,1],meter:[4,4]}],
  [{id:'h',track:'g',voice:0,at:[0,1],written:{value:4},text:'Keep cue',notes:ns}],new Set(),b=>bs.push(b));
 assert.equal(bs[0].text,'Keep cue');assert(bs[0][{T:'tap',S:'slap',P:'pop'}[letter]]);
 assert.notEqual(bs[0].notes[0].harmonicType,alphaTab.model.HarmonicType.None);
}
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_chord_note_impact_resolved_strings_reused_ties_and_all_muted(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.impact=chordNoteImpact;'),{window:target});
const own={id:'own',track:'g',voice:0,at:[0,1],notes:[{id:'a',string:2}]},
 other={id:'other',track:'g',voice:1,at:[0,2],notes:[{id:'b'},{id:'c',string:3}]};
const view={order:0,orders:['p','p'],positions:[{kind:'note',pattern:'p',occurrence:'first',note:'b',string:1,fret:0}],
 score:{order_ids:['first','again'],patterns:{p:{beats:[own,other]}},ties:[
 {from:{occurrence:'first',note:'a'},to:{occurrence:'first',note:'tail'}},
 {from:{occurrence:'again',note:'b'},to:{occurrence:'again',note:'tail2'}}]}};
const before=JSON.stringify(view),chord={frets:[0,-1,-1]},i=target.impact(view,'p','own',chord);
assert.equal(i.affected.length,1);assert.equal(i.affected[0].id,'b');assert.equal(i.uses,2);assert.equal(i.ties.length,2);
assert.equal(i.unresolved.length,0);assert(!i.noOp);assert.equal(JSON.stringify(view),before);
view.positions=[];assert.equal(target.impact(view,'p','own',chord).unresolved[0].id,'b');
const muted={frets:[-1,-1,-1]};assert.equal(target.impact(view,'p','own',muted).affected.length,0);
own.notes=[];assert(!target.impact(view,'p','own',muted).noOp);
other.notes=[];assert(target.impact(view,'p','own',muted).noOp);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_chord_diagram_projection_sparse_rest_anchor_auto_fret_and_unique_ids(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;window.timeline=printTimeline;'),{window:target,alphaTab});
const open={name:'C',first_fret:0,frets:[0,1,0,2,3,-1]},
 high={name:'C',first_fret:8,frets:[8,10,8,9,10,-1]},muted={name:'',first_fret:0,frets:Array(6).fill(-1)};
const source=[
 {id:'rest',track:'guitar',voice:0,at:[0,2],written:{value:4},notes:[]},
 {id:'sparse',track:'guitar',voice:1,at:[0,1],written:{value:4},chord:open,notes:[{id:'n',pitch:64,string:1,fret:0}]},
 {id:'high',track:'guitar',voice:0,at:[1,1],written:{value:4},chord:high,notes:[]},
 {id:'muted',track:'guitar',voice:1,at:[2,1],written:{value:4},chord:muted,notes:[]}];
const view={orders:['p'],pattern_names:['p'],rows:[48],row_step:[1,12],score:{order_ids:['o'],
 tracks:{guitar:{tuning:[64,59,55,50,45,40]}},patterns:{p:{row_step:[1,12],beats:source}},ties:[]}};
const before=JSON.stringify(view),timeline=target.timeline(view),score=new alphaTab.model.Score(),anchors=[];
const ranges=[{from:[0,1],to:[1,2],meter:[1,8],authored:true},{from:[1,2],to:[4,1],meter:[7,8],authored:true}];
target.project(score,'guitar',view.score.tracks.guitar,ranges,timeline.source,timeline.tieTargets,
 (b,o,at,end,v)=>{if(b.chordId)anchors.push({id:o.id,voice:v,chordId:b.chordId,chord:b.chord})});
score.finish(new alphaTab.Settings());
assert.equal(anchors.length,3);assert.deepStrictEqual(anchors.map(x=>x.voice),[0,0,1]);
assert.equal(new Set(anchors.map(x=>x.chordId)).size,3);
assert.deepStrictEqual(anchors.map(x=>x.chord.firstFret),[1,8,1]);
assert.equal(JSON.stringify(anchors.map(x=>x.chord.strings)),JSON.stringify([open.frets,high.frets,muted.frets]));
assert(anchors.every(x=>x.chord.showDiagram&&!x.chord.showFingering&&!x.chord.barreFrets.length));
assert(!anchors[2].chord.showName);
assert.equal(JSON.stringify(view),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_fade_projection_preserves_sparse_chords_voices_and_tied_markings(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;window.timeline=printTimeline;'),{window:target,alphaTab});
const source=[
 {id:'chord',track:'guitar',voice:0,at:[0,1],written:{value:4},text:'Keep cue',notes:[
   {id:'hi',pitch:64,string:1,fret:0,fade_in:true},{id:'lo',pitch:59,string:2,fret:0}]},
 {id:'other',track:'guitar',voice:1,at:[0,1],written:{value:4},notes:[{id:'other',pitch:65,string:1,fret:1}]},
 {id:'tail',track:'guitar',voice:0,at:[1,1],written:{value:4},notes:[{id:'tail',pitch:64,string:1,fret:0,fade_in:true}]}];
const view={orders:['p'],pattern_names:['p'],rows:[48],row_step:[1,12],score:{order_ids:['o'],
 tracks:{guitar:{tuning:[64,59]}},patterns:{p:{row_step:[1,12],beats:source}},
 ties:[{from:{occurrence:'o',note:'hi'},to:{occurrence:'o',note:'tail'}}]}};
for(const uniform of [false,true]){
 source[0].notes[1].fade_in=uniform;
 const before=JSON.stringify(view),timeline=target.timeline(view),score=new alphaTab.model.Score();
 target.project(score,'guitar',view.score.tracks.guitar,timeline.ranges,timeline.source,timeline.tieTargets);
 score.finish(new alphaTab.Settings());
 const voices=score.tracks[0].staves[0].bars[0].voices,chord=voices[0].beats[0],tail=voices[0].beats[1];
 assert.equal(chord.fade,uniform?alphaTab.model.FadeType.FadeIn:alphaTab.model.FadeType.None);
 assert(chord.text.includes('Keep cue')&&!chord.text.includes('MIDI track expression'));
 if(!uniform)assert(chord.text.includes('Fade-in: string 1'));else assert.equal(chord.text,'Keep cue');
 assert.equal(voices[1].beats[0].fade,alphaTab.model.FadeType.None);
 assert.equal(tail.fade,alphaTab.model.FadeType.FadeIn);assert(tail.notes[0].isTieDestination);assert(!tail.text);
 assert.deepStrictEqual([chord.displayStart,chord.displayDuration,tail.displayStart,tail.displayDuration],[0,960,960,960]);
 assert.equal(JSON.stringify(view),before);
}
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_stroke_and_pick_projection_are_shared_glyphs_with_written_anchors(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('vulturetracker/web/tablature.js','utf8').replace(hook,
 hook+'window.project=notationTrack;window.timeline=printTimeline;'),{window:target,alphaTab});
const stroke={direction:'down',value:4},source=[
 {id:'chord',track:'guitar',voice:0,at:[0,1],written:{value:4},text:'Keep cue',stroke,pick_stroke:'up',notes:[
   {id:'hi',pitch:64,string:1,fret:0},{id:'lo',pitch:59,string:2,fret:0}]},
 {id:'rest',track:'guitar',voice:1,at:[0,1],written:{value:16},stroke,pick_stroke:'up',notes:[]}];
const view={orders:['p'],pattern_names:['p'],rows:[48],row_step:[1,12],score:{order_ids:['o'],
 tracks:{guitar:{tuning:[64,59]}},patterns:{p:{row_step:[1,12],beats:source}},ties:[]}};
for(const holder of ['both',0,1]){
source.forEach((b,i)=>{delete b.stroke;delete b.pick_stroke;if(holder==='both'||holder===i){b.stroke=stroke;b.pick_stroke='up'}});
const before=JSON.stringify(view),timeline=target.timeline(view),score=new alphaTab.model.Score(),anchors=[];
target.project(score,'guitar',view.score.tracks.guitar,timeline.ranges,timeline.source,timeline.tieTargets,
 (b,o,at,end,v)=>{if(o)anchors.push([o.id,at,end,v])});
score.finish(new alphaTab.Settings());
const voices=score.tracks[0].staves[0].bars[0].voices,main=voices[0].beats[0],rest=voices[1].beats[0];
assert.equal(main.brushType,alphaTab.model.BrushType.BrushDown);
assert.equal(main.pickStroke,alphaTab.model.PickStroke.Up);
assert.strictEqual(main.text,'Keep cue');
assert.equal(rest.brushType,0);assert.equal(rest.pickStroke,0); // one cohort glyph
assert.equal(main.displayStart,0);assert.equal(main.displayDuration,960);
assert.equal(rest.displayStart,0);assert.equal(rest.displayDuration,240);
assert.equal(JSON.stringify(view),before);
}
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_repetition_projection_uses_note_trills_and_scoped_tremolo(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = """
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const testWindow={},hook='window.VultureTab = {mount, mountPrint};';
const code=fs.readFileSync('./vulturetracker/web/tablature.js','utf8');
assert(code.includes(hook));
vm.runInNewContext(code.replace(hook,hook+'window.project=notationTrack;'),{window:testWindow,alphaTab});
const spec={tuning:[64,59],capo:2},note=(id,string,extra={})=>({id,string,fret:0,pitch:spec.tuning[string-1]+2,...extra});
const source=[
 {id:'trill',voice:0,at:[0,1],written:{value:4},notes:[note('t',1,{trill:{fret:7,value:4}}),note('plain',2,{let_ring:true})]},
 {id:'both',voice:0,at:[1,1],written:{value:2},notes:[note('a',1,{tremolo_picking:{value:16}}),note('b',2,{tremolo_picking:{value:16}})]},
 {id:'mixed',voice:0,at:[3,1],written:{value:4},text:'Keep cue',notes:[note('c',1,{tremolo_picking:{value:8}}),note('d',2)]}
];
const before=JSON.stringify(source),score=new alphaTab.model.Score();
testWindow.project(score,'guitar',spec,[{from:[0,1],to:[4,1],meter:[4,4],authored:true}],source,new Set());
score.finish(new alphaTab.Settings());
const beats=score.tracks[0].staves[0].bars[0].voices[0].beats;
assert.strictEqual(beats[0].notes[0].trillValue,73);
assert.strictEqual(beats[0].notes[0].trillFret,7);
assert.strictEqual(beats[0].notes[0].trillSpeed,4);
assert.strictEqual(beats[0].notes[1].isTrill,false);
assert.strictEqual(beats[0].notes[0].isLetRing,false);
assert.strictEqual(beats[0].notes[1].isLetRing,true);
assert.strictEqual(beats[1].tremoloSpeed,16);
assert.strictEqual(beats[1].tremoloPicking.marks,3);
assert.strictEqual(beats[2].isTremolo,false);
assert(beats[2].text.includes('Keep cue'));
assert(beats[2].text.includes('Tremolo picking: string 1 1/8'));
assert.strictEqual(JSON.stringify(source),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_grace_projection_keeps_written_voices_anchors_and_mixed_timing(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = """
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('./vulturetracker/web/tablature.js','utf8').replace(hook,hook+'window.project=notationTrack;'),{window:target,alphaTab});
const grace=(value,on_beat=false)=>({fret:2,value,velocity:47,on_beat,transition:'slide'});
const note=(id,string,g)=>({id,string,fret:0,pitch:string===1?64:59,grace:g});
const source=[
 {id:'first',voice:0,at:[0,1],written:{value:4},text:'Keep grace cue',notes:[note('a',1,grace(16)),note('b',2,grace(64))]},
 {id:'mixed',voice:0,at:[1,1],written:{value:4},notes:[note('c',1,grace(32,true)),note('d',2,grace(16))]},
 {id:'voice1',voice:1,at:[0,1],written:{value:2},notes:[note('e',1,grace(32,true))]}
],before=JSON.stringify(source),score=new alphaTab.model.Score(),refs=[],anchors=[];
target.project(score,'guitar',{tuning:[64,59]},[{from:[0,1],to:[4,1],meter:[4,4],authored:true}],
 source,new Set(),(b,o,start,end,v)=>{if(o)anchors.push([b.graceType,o.id,start,end,v]);},
 (n,o,b,v)=>refs.push([o.id,b.id,v]));
score.finish(new alphaTab.Settings());
const voices=score.tracks[0].staves[0].bars[0].voices;
assert.strictEqual(voices.length,2);
assert.strictEqual(voices[0].beats.filter(b=>b.graceType!==0).length,1);
assert.deepStrictEqual(voices[0].beats[0].notes.map(n=>n.fret),[2,2]);
assert.strictEqual(voices[0].beats[0].displayDuration,0);
const mains=voices[0].beats.filter(b=>b.graceType===0);
assert.deepStrictEqual(mains.slice(0,2).map(b=>[b.duration,b.displayStart,b.displayDuration]),[[4,0,960],[4,960,960]]);
assert.strictEqual(mains[0].text,'Keep grace cue');
assert.strictEqual(mains[1].text,'Grace (mixed timing)');
assert(voices[0].beats[0].notes.every(n=>n.slideOutType===0&&!n.isHammerPullOrigin));
assert.strictEqual(voices[1].beats[0].graceType,alphaTab.model.GraceType.OnBeat);
assert.strictEqual(voices[1].beats[1].duration,2);
assert(voices.every(v=>v.beats.reduce((n,b)=>n+b.displayDuration,0)===3840));
assert.deepStrictEqual(anchors[0],[alphaTab.model.GraceType.BeforeBeat,'first',[0,1],[0,1],0]);
assert.strictEqual(refs.filter(r=>r[0]==='a'&&r[1]==='first').length,2);
assert.strictEqual(JSON.stringify(source),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_swing_projection_and_print_keep_straight_written_positions(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        script = """
const fs=require('fs'),vm=require('vm'),assert=require('assert'),alphaTab=require('./vulturetracker/web/alphaTab.min.js');
const target={},hook='window.VultureTab = {mount, mountPrint};';
vm.runInNewContext(fs.readFileSync('./vulturetracker/web/tablature.js','utf8').replace(hook,hook+'window.projection={notationTrack,printTimeline};'),{window:target,alphaTab});
const beat=(id,at,value)=>({id,track:'guitar',voice:0,at,written:{value},notes:[{id:id+'-note',pitch:64,string:1,fret:0}]});
const view={orders:['p'],pattern_names:['p'],rows:[144],row_step:[1,12],score:{
 order_ids:['o'],tracks:{guitar:{tuning:[64]}},ties:[],patterns:{p:{row_step:[1,12],beats:[
 beat('e0',[0,1],8),beat('e1',[1,2],8),beat('s0',[4,1],16),beat('s1',[17,4],16),beat('plain',[8,1],4)]}},
 measures:['eighth','sixteenth','none'].map((swing,i)=>({id:'m'+i,swing,meter:[4,4],
 from:{occurrence:'o',at:[i*4,1]},to:{occurrence:'o',at:[(i+1)*4,1]},
 marker:{title:'Part '+i,color:'#123456'}}))}};
const before=JSON.stringify(view),timeline=target.projection.printTimeline(view),score=new alphaTab.model.Score();
target.projection.notationTrack(score,'guitar',view.score.tracks.guitar,timeline.ranges,timeline.source,timeline.tieTargets);
score.finish(new alphaTab.Settings());
assert.deepStrictEqual(score.masterBars.map(b=>b.tripletFeel),[
 alphaTab.model.TripletFeel.Triplet8th,alphaTab.model.TripletFeel.Triplet16th,alphaTab.model.TripletFeel.NoTripletFeel]);
const bars=score.tracks[0].staves[0].bars;
assert.deepStrictEqual(bars[0].voices[0].beats.slice(0,2).map(b=>[b.duration,b.displayStart,b.displayDuration]),[[8,0,480],[8,480,480]]);
assert.deepStrictEqual(bars[1].voices[0].beats.slice(0,2).map(b=>[b.duration,b.displayStart,b.displayDuration]),[[16,0,240],[16,240,240]]);
assert.strictEqual(score.masterBars[0].section.text,'Part 0');
assert.strictEqual(JSON.stringify(view),before);
"""
        result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_full_song_projection_without_browser(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gui, 'remember_song'):
            folder = Path(tmp)
            write_wav(folder / 'a.wav', RATE, [sine(440)])
            path = folder / 'song.yaml'
            path.write_bytes(PRINT_SONG.encode('utf-8'))
            state = gui.State(path, headless=True)
            try:
                self.assertFalse(state.error, state.error)
                script = """
const fs=require('fs'), vm=require('vm'), assert=require('assert');
const alphaTab=require('./vulturetracker/web/alphaTab.min.js'), testWindow={};
let code=fs.readFileSync('./vulturetracker/web/tablature.js','utf8');
const hook='window.VultureTab = {mount, mountPrint};';
assert(code.includes(hook));
vm.runInNewContext(code.replace(hook, hook+'window.projection={printTimeline,notationTrack};'), {window:testWindow,alphaTab});
const view=JSON.parse(fs.readFileSync(0,'utf8'));
view.score.measures[1].double_bar=true;
const lead=Object.keys(view.score.tracks)[0];
view.score.tracks[lead].key={fifths:0,mode:'major'};
view.score.measures[1].staff={[lead]:{key:{fifths:2,mode:'major'}}};
const before=JSON.stringify(view);
const p=testWindow.projection.printTimeline(view), score=new alphaTab.model.Score();
for(const [id,spec] of Object.entries(view.score.tracks)) testWindow.projection.notationTrack(score,id,spec,p.ranges,p.source.filter(b=>b.track===id),p.tieTargets);
score.finish(new alphaTab.Settings());
assert.strictEqual(JSON.stringify(view),before);
assert.deepStrictEqual(score.masterBars.map(b=>[b.timeSignatureNumerator,b.timeSignatureDenominator]),[[6,4],[2,4],[8,4]]);
const notes=score.tracks[0].staves[0].bars.flatMap(b=>b.voices[0].beats.flatMap(b=>b.notes));
assert.deepStrictEqual(notes.map(n=>n.realValue),[65,65,65,65,65]);
assert.deepStrictEqual(notes.map(n=>n.isTieDestination),[false,true,true,false,false]);
assert.strictEqual(notes[1].tieOrigin,notes[0]);
assert.strictEqual(notes[2].tieOrigin,notes[1]);
assert.strictEqual(score.tracks[1].staves[0].bars.length,3);
assert.deepStrictEqual(score.masterBars.map(b=>b.isDoubleBar),[false,true,false]);
assert.deepStrictEqual(score.tracks[0].staves[0].bars.map(b=>b.keySignature),[0,2,2]);
"""
                result = subprocess.run([node, '-e', script], input=json.dumps(state.score_view()), capture_output=True,
                                        text=True, encoding='utf-8', cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(result.returncode, 0, result.stderr[-3000:])
            finally:
                state.close()

    def test_native_print_resolves_each_occurrence(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gui, 'remember_song'):
            folder = Path(tmp)
            write_wav(folder / 'a.wav', RATE, [sine(440)])
            path = folder / 'song.yaml'
            path.write_bytes(NATIVE_SONG.encode('utf-8'))
            state = gui.State(path, headless=True)
            try:
                self.assertFalse(state.error, state.error)
                view = state.score_view()
                self.assertTrue(view['native'])
                script = """
const fs=require('fs'), vm=require('vm'), assert=require('assert');
const alphaTab=require('./vulturetracker/web/alphaTab.min.js'), testWindow={};
let code=fs.readFileSync('./vulturetracker/web/tablature.js','utf8');
const hook='window.VultureTab = {mount, mountPrint};';
assert(code.includes(hook));
vm.runInNewContext(code.replace(hook,hook+'window.projection={printTimeline,notationTrack};'),{window:testWindow,alphaTab});
const view=JSON.parse(fs.readFileSync(0,'utf8'));
// Print snapshots have no active order. Editor snapshots may be on any repeat.
for(const order of [undefined,2]){
  view.order=order; const before=JSON.stringify(view);
  const p=testWindow.projection.printTimeline(view), score=new alphaTab.model.Score();
  assert.strictEqual(p.source.length,39);
  for(const beat of p.source) for(const note of beat.notes){
    const [occurrence,id]=JSON.parse(note.id);
    const position=view.positions.find(p=>p.occurrence===occurrence&&p.note===id);
    assert(position);
    assert.strictEqual(note.string,position.string);
    assert.strictEqual(note.fret,position.fret);
  }
  testWindow.projection.notationTrack(score,'guitar',view.score.tracks.guitar,p.ranges,p.source,p.tieTargets);
  score.finish(new alphaTab.Settings());
  const notes=score.tracks[0].staves[0].bars.flatMap(b=>b.voices[0].beats.flatMap(b=>b.notes));
  assert.strictEqual(notes.length,39);
  assert.deepStrictEqual(notes.flatMap((n,i)=>n.isTieDestination?[i]:[]),[13]);
  assert.strictEqual(notes[13].tieOrigin,notes[12]);
  assert.strictEqual(JSON.stringify(view),before);
}
"""
                result = subprocess.run([node, '-e', script], input=json.dumps(view), capture_output=True,
                                        text=True, encoding='utf-8', cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(result.returncode, 0, result.stderr[-3000:])
            finally:
                state.close()

    def test_tie_and_raw_fixtures_compile_in_state(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gui, 'remember_song'):
            folder = Path(tmp)
            write_wav(folder / 'a.wav', RATE, [sine(440)])
            for name, source in [('tie', TIE_SONG), ('raw', RAW_SONG), ('print', PRINT_SONG)]:
                with self.subTest(fixture=name):
                    path = folder / (name + '.yaml')
                    path.write_bytes(source.encode('utf-8'))
                    state = gui.State(path, headless=True)
                    try:
                        self.assertIsNone(state.error, state.error)
                        view = state.score_view()
                        if name == 'tie':
                            self.assertEqual([(p['row'], p['end_row']) for p in view['positions'] if p['kind'] == 'note'], [([0, 1], [4, 1]), ([4, 1], [8, 1])])
                        elif name == 'raw':
                            self.assertEqual([(p['row'], p['end_row'], p['pitch']) for p in view['raw_positions']], [(0, [4, 1], 64)])
                        else:
                            self.assertEqual(len(view['score']['measures']), 3)
                    finally:
                        state.close()


if __name__ == '__main__':
    unittest.main()
