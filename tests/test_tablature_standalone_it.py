"""Native score standalone IT export and parity rendering tests."""
import copy
import math
import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from vulturetracker import agent, api, gui
from vulturetracker.model import NOTE_OFF
from vulturetracker.notation import format_cell, parse_cell
from vulturetracker.song import SongError
from vulturetracker.wavload import write_wav
from tests.test_gui import RATE, sine
from tests.test_tablature_sync import score_song


def native_it_song():
    """Two 4/4 bars: guitar quarters with authored velocities (one also a volume), a tie across the bar line and a raw
    tracker pan command on channel 6 that the score does not own."""
    from tests.test_tablature import beat, note
    song = score_song()
    song['patterns']['a']['data'] = '00: ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... X40\n'
    vel = lambda n, v, **extra: dict(n, velocity=v, **extra)
    song['score']['patterns']['a']['beats'] = [
        beat('q0', [0, 1], [vel(note('n0', 64, 1, 0), 95)]), beat('q1', [1, 1], [vel(note('n1', 62, 2, 3), 64, volume=32)]),
        beat('q2', [2, 1], [vel(note('n2', 60, 2, 1), 127)]), beat('q3', [3, 1], [vel(note('n3', 64, 1, 0), 95)])]
    song['score']['patterns']['b']['beats'] = [
        beat('h0', [0, 1], [vel(note('m0', 64, 1, 0), 95)]), beat('h1', [1, 1], [vel(note('m1', 67, 1, 3), 1)]),
        beat('h2', [2, 1], [vel(note('m2', 64, 1, 0), 95)], value=2)]
    song['score']['ties'] = [{'from': {'occurrence': 'first', 'note': 'n3'}, 'to': {'occurrence': 'second', 'note': 'm0'}}]
    song['score']['measures'] = [dict(id=m, meter=[4, 4], **{'from': dict(occurrence=o, at=[0, 1]), 'to': dict(occurrence=o, at=[4, 1])})
                                 for m, o in (('a', 'first'), ('b', 'second'))]
    return song


def native_percussion_it_song():
    """A pitched guitar plus a keymapped kit: chords, two voices, keys 1/100, per-note instrument and raw pan."""
    from tests.test_tablature import beat, note
    song = native_it_song()
    song['samples'] = {1: dict(file='tone.wav'), 2: dict(file='tone.wav', volume=32),
                       3: dict(file='tone.wav', volume=48)}
    song['instruments'] = {
        1: dict(name='Guitar', sample=1),
        2: dict(name='Kit', keymap=[dict(notes='C-0..B-9', sample=2, play_note='C-5'),
                                  dict(notes='F#3', sample=3, play_note='D-5')]),
        3: dict(name='Other drum', keymap=[dict(notes='C-0..B-9', sample=3, play_note='C-4')])}
    song['score']['tracks']['guitar'].update(tuning=[64, 59], channels=[0, 1])
    song['score']['tracks']['drums'] = dict(tuning=[0, 0, 0], channels=[2, 3, 4], instrument=2,
                                            capo=0, midi=dict(bank=128, program=0))
    song['score']['patterns']['a']['beats'] += [
        beat('drums0', [0, 1], [dict(note('kick', 36, 1, 36), velocity=127),
                              dict(note('hat', 42, 2, 42), velocity=95)], track='drums'),
        beat('drums1', [0, 1], [dict(note('highkey', 100, 3, 100), instrument=3, velocity=127)],
             voice=1, track='drums'),
        beat('drums2', [2, 1], [dict(note('lowkey', 1, 1, 1), velocity=64, volume=40)], track='drums')]
    song['score']['patterns']['b']['beats'] += [
        beat('drums3', [1, 1], [dict(note('quiet', 38, 1, 38), velocity=0)], track='drums')]
    return song


def native_technique_it_song():
    """A mixed kit/guitar technique fixture, including tied notes and repeated written patterns."""
    song = native_percussion_it_song()
    song['module']['tempo'] = 160  # TG palm/dead gates fall exactly on IT ticks at this tempo.
    song['samples'][1]['loop'] = dict(start=0)
    song['instruments'][1]['volume_envelope'] = dict(nodes=[[0, 64], [1, 64], [3, 0]], sustain=1)
    a, b = (song['score']['patterns'][p]['beats'] for p in ('a', 'b'))
    a[0]['notes'][0].update(ghost=True, staccato=True)
    a[1]['notes'][0].update(accent=True, palm_mute=True, hammer=True)
    a[2]['notes'][0].update(heavy_accent=True, dead=True)
    a[3]['notes'][0].update(staccato=True, hammer=True)
    b[1]['notes'][0].update(velocity=95, hammer=True)
    b[2]['notes'][0].update(let_ring=True)
    a[4]['notes'][0].update(staccato=True, accent=True)
    a[4]['notes'][1].update(palm_mute=True, ghost=True)
    a[5]['notes'][0].update(dead=True, heavy_accent=True)
    song['score']['measures'][1]['repeat_close'] = 1
    return song


def native_pitch_it_song():
    """Sequential bend, vibrato and shift slide, then a plain note; original samples/keymap remain editable."""
    from tests.test_tablature import beat, note
    song = native_it_song()
    song['module']['title'] = 'Native IT pitch fixture'
    song['score']['ties'] = []
    # The 441-Hz, .5-second probe contains 220.5 cycles; wrap at 220 whole cycles, not its half-cycle end.
    song['samples'][1]['loop'] = dict(start=0, end=22000)
    song['instruments'] = {1: dict(keymap=[dict(notes='C-0..B-9', sample=1, play_note='C-5')],
        volume_envelope=dict(nodes=[[0, 64], [1, 64], [3, 0]], sustain=1))}
    curve = dict(points=[dict(position=0, value=0), dict(position=6, value=4), dict(position=12, value=0)])
    song['score']['patterns']['a']['beats'] = [
        beat('bend', [0, 1], [dict(note('bend', 64, 1, 0), velocity=95, bend=curve)]),
        beat('vibrato', [1, 1], [dict(note('vibrato', 64, 1, 0), velocity=95, vibrato=True)]),
        beat('slide', [2, 1], [dict(note('slide', 64, 1, 0), velocity=95, slide=True)]),
        beat('plain', [3, 1], [dict(note('plain', 66, 1, 2), velocity=95)])]
    song['score']['patterns']['b']['beats'] = []
    return song


def native_articulations_it_song():
    """Notation-only tap/slap/pop on the existing keyed, swung attack probe."""
    song = native_swing_it_song()
    song['module']['title'] = 'Native IT articulations'
    for beat, flag in zip(song['score']['patterns']['a']['beats'], ('tapping', 'slapping', 'popping')):
        beat['notes'][0][flag] = True
    return song


def native_fade_it_song():
    from tests.test_tablature import beat, note
    song=native_grace_it_song();song['module']['title']='Native IT fade'
    song['score'].pop('measures',None)
    song['score']['patterns']['a']['beats']=[
        beat(identity,[at,1],[dict(note(identity,pitch,1,pitch-64),velocity=velocity,**effects)])
        for identity,at,pitch,velocity,effects in [('fade',0,64,95,{'fade_in':True}),
            ('plain',1,66,63,{}),('soft',2,64,79,{'fade_in':True,'volume':32}),('reset',3,64,95,{})]]
    song['score']['patterns']['b']['beats']=[]
    return song


def fade_render_metrics(path,data,rate):
    """Independent gain trajectories, normalized against the same unchanged instrument/sample without fade."""
    import numpy as np
    from vulturetracker.openmpt import LoadedModule
    from vulturetracker.itreader import read_it
    song=api.from_yaml(path.read_text());plain=copy.deepcopy(song)
    for p in plain['score']['patterns'].values():
        for b in p['beats']:
            for n in b['notes']:n.pop('fade_in',None)
    pair=api.prepare_playback(song,path.parent,rate);reference=api.prepare_playback(plain,path.parent,rate)
    plain_it=api.compile_song(plain,path.parent)[0]
    arrays=[]
    for backing,plan in ((pair['backing_it'],pair['plan']),(data,None),(reference['backing_it'],reference['plan']),(plain_it,None)):
        with LoadedModule(backing,rate,1,plan=plan) as mod:
            arrays.append(np.frombuffer(mod.render(rate=rate,oversample=1,floats=True,max_seconds=2.2),'<f4').reshape(-1,2).mean(axis=1))
    native,it,ref_native,ref_it=arrays
    module,_=read_it(data);baseline,_=read_it(plain_it)
    attacks=[e for e in pair['plan']['events'] if e['type']=='note_on']
    checks=[]
    for attack in attacks:
        start=Fraction(*attack['at']);first=int(start*24/module.speed)
        native_gains=[e for e in pair['plan']['events'] if e['type']=='gain' and e['id']==attack['id']]
        volume=baseline.patterns[0].rows[first][0].volcmd
        current=volume
        for row in range(first,first+12):
            cell=module.patterns[0].rows[row][0]
            if cell.volcmd is not None:current=cell.volcmd
            # Fixed 4ms windows centered half a row after each tracker change, beyond the mixer ramp.
            at=Fraction(row*module.speed,24)+Fraction(module.speed,48)
            center=round(float(at)*rate/2)
            it_center=round((row+.5)*module.speed*int(rate*2.5/120))
            width=round(rate*.002)
            def ratio(a,b,c):
                x,y=a[c-width:c+width],b[c-width:c+width]
                denominator=np.dot(y,y)
                return float(np.sqrt(np.dot(x,x)/denominator)) if denominator else (0 if not np.any(x) else float('inf'))
            ng,ig=ratio(native,ref_native,center),ratio(it,ref_it,it_center)
            frames=np.arange(center-width,center+width)
            expressions=np.full(len(frames),1.0)
            for event in native_gains:
                expressions[frames>=event['frame']]=event['expression']/127
            reference_window=ref_native[center-width:center+width]
            expected=float(np.sqrt(np.dot(reference_window*expressions,reference_window*expressions)/np.dot(reference_window,reference_window)))
            checks.append(dict(row=row,native=ng,it=ig,expected=expected,it_expected=current/volume))
    tail=[int(np.flatnonzero(abs(a)>1e-6)[-1]) for a in (native,it)]
    result=dict(max_native_error=max(abs(c['native']-c['expected']) for c in checks),
                max_it_cell_error=max(abs(c['it']-c['it_expected']) for c in checks),
                max_native_it_gain_difference=max(abs(c['native']-c['it']) for c in checks),tail=tail,checks=checks)
    # Independently locate the first fade's steps from PCM ratios, not a fitted alignment.
    def detected(a,b,frame,old,new,radius):
        indices=np.arange(max(0,frame-radius),min(len(a),frame+radius+1))
        valid=abs(b[indices])>max(abs(b))*0.05
        indices=indices[valid]
        ratios=a[indices]/b[indices]
        crossed=ratios >= old+(new-old)*.95
        return int(indices[np.flatnonzero(crossed)[0]]) if np.any(crossed) else None
    first_gains=[e for e in pair['plan']['events'] if e['type']=='gain' and e['id']==attacks[0]['id']]
    native_offsets=[]
    for previous,event in zip(first_gains,first_gains[1:]):
        if not .04*rate<event['frame']<.45*rate:continue
        found=detected(native,ref_native,event['frame'],previous['expression']/127,event['expression']/127,4)
        if found is not None:
            first_valid=event['frame']+int(np.flatnonzero(abs(ref_native[event['frame']:event['frame']+5])>max(abs(ref_native))*.05)[0])
            if found!=first_valid:raise AssertionError(('native fade step timing',found,first_valid))
            native_offsets.append(found-event['frame'])
    result['native_step_offsets']=native_offsets
    it_offsets=[]
    for row in range(1,12):
        old=module.patterns[0].rows[row-1][0].volcmd/48
        new=module.patterns[0].rows[row][0].volcmd/48
        frame=row*module.speed*int(rate*2.5/120)
        found=detected(it,ref_it,frame,old,new,round(rate*.005))
        if found is not None:it_offsets.append(found-frame)
    result['it_step_settle_frames']=it_offsets
    if (result['max_native_error']>.0001 or result['max_it_cell_error']>.001 or
            result['max_native_it_gain_difference']>.04 or not native_offsets or
            len(it_offsets)!=11 or min(it_offsets)<0 or max(it_offsets)>rate*.005 or abs(tail[1]-tail[0])>100):
        raise AssertionError((rate,result))
    return result


def native_swing_it_song():
    """Eighth and sixteenth feel in adjacent measures, alternate mapped pitch, then a plain successor."""
    from tests.test_tablature import beat, note
    song=native_grace_it_song();song['module']['title']='Native IT swing'
    song['score']['patterns']['a']['beats']=[
        beat(identity,at,[dict(note(identity,pitch,1,pitch-64),velocity=velocity)],value)
        for identity,at,pitch,velocity,value in [('e0',[0,1],64,95,8),('e1',[1,2],66,63,8),
            ('s0',[2,1],64,95,16),('s1',[9,4],66,63,16),('plain',[3,1],64,95,4)]]
    song['score']['measures']=[dict(id=identity,meter=[2,4],swing=mode,**{
        'from':dict(occurrence='first',at=[start,1]),'to':dict(occurrence='first',at=[start+2,1])})
        for identity,start,mode in [('eighth',0,'eighth'),('sixteenth',2,'sixteenth')]]
    return song


def swing_render_metrics(path,data,rate):
    """Reuse the keyed attack probe; measure offsets independently before comparing IT tick rounding."""
    from vulturetracker.openmpt import LoadedModule
    pair=api.prepare_playback(path,sample_rate=rate);renders=[]
    for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
        with LoadedModule(backing,rate,1,plan=plan) as mod:
            renders.append(mod.render(rate=rate,oversample=1,max_seconds=2.2))
    metrics=repetition_render_metrics(*renders,rate,pair['plan'])
    for actual,event in zip(metrics['attacks'],[e for e in pair['plan']['events'] if e['type']=='note_on']):
        shift=int(Fraction(*event['at'])*24)*int(rate*2.5/120)-event['frame']
        if abs(actual['shift_frames']-shift)>1 or actual['settled_rms_error']>.025 or abs(actual['settled_level_ratio']-1)>.02:
            raise AssertionError((rate,shift,actual))
        if any(abs(pitch-(200 if event['pitch']==66 else 0))>.5 for pitch in actual['pitch_cents']):
            raise AssertionError((rate,actual))
    if abs(metrics['last_audible_frames'][1]-metrics['last_audible_frames'][0])>(1 if rate==48000 else 100):
        raise AssertionError((rate,metrics))
    return metrics


def native_stroke_it_song():
    """Opposite three-string brushes, then plain successors; keyed whole-cycle tone probe."""
    from tests.test_tablature import beat, note
    song=native_pitch_it_song()
    song['module']['title']='Native IT strokes'
    song['instruments'][1]['volume_envelope']=dict(nodes=[[0,0],[1,64],[2,64],[3,0]],sustain=2)
    song['instruments'][1]['keymap']=[dict(notes='C-0..B-9',sample=1,play_note='C-5'),
        dict(notes='B-4',sample=1,play_note='D-5'),dict(notes='G-4',sample=1,play_note='E-5')]
    beats=[]
    for name,at,direction in [('down',0,'down'),('up',2,'up'),('plain',3,None)]:
        b=beat(name,[at,1],[dict(note(f'{name}{s}',pitch,s,0),velocity=velocity)
            for s,pitch,velocity in [(1,64,127),(2,59,95),(3,55,63)]])
        if direction: b['stroke']=dict(direction=direction,value=4)
        beats.append(b)
    song['score']['patterns']['a']['beats']=beats
    return song


def stroke_render_metrics(path, data, rate):
    """Solo the existing parent channels to measure simultaneous keyed voices with the shared attack probe."""
    from vulturetracker.measure import patch_it
    from vulturetracker.openmpt import LoadedModule
    pair=api.prepare_playback(path,sample_rate=rate)
    result={}
    for ch in (0,1,2):
        renders=[]
        for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
            with LoadedModule(patch_it(backing,silenced=[c for c in range(6) if c!=ch]),rate,1,plan=plan) as mod:
                renders.append(mod.render(rate=rate,oversample=1,max_seconds=2.2))
        plan=dict(pair['plan'],events=[e for e in pair['plan']['events'] if e['ch']==ch])
        metrics=repetition_render_metrics(*renders,rate,plan)
        for actual,event in zip(metrics['attacks'],[e for e in plan['events'] if e['type']=='note_on']):
            expected=int(Fraction(*event['at'])*24)*int(rate*2.5/120)-event['frame']
            if abs(actual['shift_frames']-expected)>1 or actual['settled_rms_error']>.025 or abs(actual['settled_level_ratio']-1)>.02:
                raise AssertionError((rate,ch,expected,actual))
            if any(abs(pitch-ch*200)>.5 for pitch in actual['pitch_cents']):
                raise AssertionError((rate,ch,actual))
        if abs(metrics['last_audible_frames'][1]-metrics['last_audible_frames'][0])>(1 if rate==48000 else 100):
            raise AssertionError((rate,ch,metrics))
        result[ch]=metrics
    return result


def native_grace_it_song():
    """Origin fallback, delayed main and before-beat prefix, with independently keyed grace samples."""
    from tests.test_tablature import beat, note
    song=native_repetition_it_song()
    song['module']['title']='Native IT grace notes'
    song['score']['patterns']['a']['beats']=[
        beat('origin',[0,1],[dict(note('origin',64,1,0),velocity=95,
            grace=dict(fret=2,value=16,velocity=47,on_beat=False,transition='none'))]),
        beat('on',[1,1],[dict(note('on',64,1,0),velocity=95,
            grace=dict(fret=2,value=32,velocity=64,on_beat=True,transition='hammer'))]),
        beat('before',[3,1],[dict(note('before',64,1,0),velocity=95,
            grace=dict(fret=2,value=16,velocity=95,on_beat=False,transition='slide'))])]
    return song


def native_harmonic_it_song():
    """Five native harmonic types, duplicate semi layers and plain successors on a whole-cycle probe."""
    from tests.test_tablature import beat, note
    song = native_pitch_it_song()
    song['module']['title'] = 'Native IT harmonic layers'
    song['instruments'][1].pop('keymap')
    song['instruments'][1]['sample'] = 1
    for p in ('a', 'b'):
        song['score']['patterns'][p]['beats'] = []
    for i, kind in enumerate(('natural', 'artificial', 'tapped', 'pinch', 'semi', None, 'natural')):
        fret = 12 if kind == 'natural' else 0
        n = dict(note(f'h{i}',64+fret,1,fret), velocity=95)
        if kind:
            n['harmonic'] = dict(type=kind, **({} if kind=='natural' else dict(data=(0,2,1,3,0)[i] if i<5 else 0)))
        song['score']['patterns']['a' if i<4 else 'b']['beats'].append(beat(f'h{i}',[i%4,1],[n]))
    return song


def harmonic_render_metrics(native, standalone, rate, plan):
    """Whole-cycle harmonic probe: actual spectral layer gains/pitches, bounded attack alignment and final tail."""
    import numpy as np
    a,b=[np.frombuffer(data,np.int16)[::2].astype(float)/32768 for data in (native,standalone)]
    out=[]
    for event in (e for e in plan['events'] if e['type']=='note_on'):
        at=event['frame']
        lo,hi=at+int(.08*rate),at+int(.3*rate)
        bound=int(float(Fraction(*event['at']))*24)+3
        shifts=range(-bound,4)
        shift=min(shifts,key=lambda d:np.mean((a[lo:hi]-b[lo+d:hi+d])**2))
        x,y=a[lo:hi],b[lo+shift:hi+shift]
        pitches=sorted({l['pitch'] for l in event.get('layers',[dict(pitch=event['pitch'])])})
        measured=[]
        for pitch in pitches:
            wanted=441*2**((pitch-60)/12)
            spectra=[abs(np.fft.rfft(z*np.hanning(len(z)),262144)) for z in (x,y)]
            estimates=[]
            for spectrum in spectra:
                left,right=int(wanted*.99*262144/rate),int(wanted*1.01*262144/rate)
                k=left+int(np.argmax(spectrum[left:right]))
                p=np.log(spectrum[k-1:k+2])
                delta=.5*(p[0]-p[2])/(p[0]-2*p[1]+p[2])
                estimates.append((k+delta)*rate/262144)
            t=np.arange(len(x))/rate
            # Complex projection at the independently measured native frequency resolves each distinct layer.
            amps=[abs(np.sum(z*np.hanning(len(z))*np.exp(-2j*np.pi*estimates[0]*t))) for z in (x,y)]
            measured.append(dict(pitch=pitch,cents=[1200*math.log2(f/wanted) for f in estimates],gain_ratio=amps[1]/amps[0]))
        first=max(at,-shift)
        last=at+int(.005*rate)
        tx,ty=a[first:last],b[first+shift:last+shift]
        out.append(dict(id=event['id'],shift_frames=shift,layers=measured,
                        transient_error=float(np.sqrt(np.mean((tx-ty)**2)/np.mean(tx*tx))),
                        settled_error=float(np.sqrt(np.mean((x-y)**2)/np.mean(x*x)))))
    tails=[int(np.flatnonzero(abs(z)>1/32768)[-1]) for z in (a,b)]
    return dict(attacks=out,last_audible_frames=tails)


def native_repetition_it_song():
    """Whole-cycle keyed probe: alternate sample/pitch, delayed picking pulses, plain successor and final release."""
    from tests.test_tablature import beat, note
    song = native_pitch_it_song()
    song['module']['title'] = 'Native IT repeat pulses'
    song['samples'][2] = dict(file='upper.wav', volume=32, loop=dict(start=0, end=22000))
    song['instruments'][1]['keymap'].append(dict(notes='F#5', sample=2, play_note='D-4'))
    song['instruments'][1]['volume_envelope'] = dict(nodes=[[0,0],[1,64],[2,64],[3,0]], sustain=2)
    song['score']['patterns']['a']['beats'] = [
        beat('trill', [0,1], [dict(note('trill',64,1,0), velocity=95, trill=dict(fret=2,value=16))]),
        beat('picking', [1,1], [dict(note('picking',64,1,0), velocity=95, tremolo_picking=dict(value=32))]),
        beat('plain', [2,1], [dict(note('plain',64,1,0), velocity=95)]),
        beat('final', [3,1], [dict(note('final',64,1,0), velocity=95, trill=dict(fret=2,value=4))])]
    return song


def repetition_render_metrics(native, standalone, rate, plan):
    """Compare actual attack waveforms/pitches and the final envelope tail of the keyed pulse probe."""
    import numpy as np
    x, y = [np.frombuffer(data, np.int16)[::2].astype(float) / 32768 for data in (native, standalone)]
    ons = [e for e in plan['events'] if e['type'] == 'note_on']
    offs = {e['id']: e for e in plan['events'] if e['type'] == 'note_off'}
    results = []
    for event in ons:
        frame, end = event['frame'], offs[event['id']]['frame']
        size = min(round(rate*.05), end-frame-round(rate*.004))
        # At 120 BPM IT floors each audio tick; this search bounds accumulated rounding, not musical retiming.
        bound = int(np.ceil(frame / rate * 48)) + 2
        shifts = range(max(-frame,-bound), bound+1)
        settled = round(rate*.005)  # align the new voice, not the preceding voice's phase-dependent cut ramp
        shift = min(shifts, key=lambda d: np.mean((x[frame+settled:frame+size]-y[frame+d+settled:frame+d+size])**2))
        a, b = x[frame:frame+size], y[frame+shift:frame+shift+size]
        pitches = []
        for segment in (a, b):
            segment = segment[round(rate*.025):]
            i = np.flatnonzero((segment[:-1]<0)&(segment[1:]>=0))
            crossings = i-segment[i]/(segment[i+1]-segment[i])
            pitches.append(float(1200*np.log2(rate/np.mean(np.diff(crossings))/441)))
        transient_reference = np.mean(a[:settled]**2)
        transient_error = np.mean((a[:settled]-b[:settled])**2)
        transient_ratio = (float(np.sqrt(transient_error/transient_reference)) if transient_reference
                           else (0.0 if transient_error == 0 else float('inf')))
        results.append(dict(id=event['id'], shift_frames=shift, pitch_cents=pitches,
                            level_ratio=float(np.sqrt(np.mean(b*b)/np.mean(a*a))),
                            settled_level_ratio=float(np.sqrt(np.mean(b[settled:]**2)/np.mean(a[settled:]**2))),
                            transient_rms_error=transient_ratio,
                            settled_rms_error=float(np.sqrt(np.mean((a[settled:]-b[settled:])**2)/np.mean(a[settled:]**2))),
                            relative_rms_error=float(np.sqrt(np.mean((a-b)**2)/np.mean(a*a)))))
    tails = [int(np.flatnonzero(np.abs(signal)>2/32768)[-1]) for signal in (x,y)]
    return dict(attacks=results, last_audible_frames=tails)


def native_whammy_it_song():
    """Whole-cycle probe: a negative dive/return, positive lift/return, mixed curve and plain successor."""
    song = native_pitch_it_song()
    song['module']['title'] = 'Native IT whammy fixture'
    curves = [([(0, 0), (6, -2), (12, 0)], 'dive'), ([(0, 0), (6, 2), (12, 0)], 'raise'),
              ([(0, 0), (3, -1), (9, 1), (12, 0)], 'mixed')]
    for beat, (points, name) in zip(song['score']['patterns']['a']['beats'], curves):
        note = beat['notes'][0]
        for flag in ('bend', 'vibrato', 'slide'):
            note.pop(flag, None)
        beat['id'] = note['id'] = name
        note['tremolo_bar'] = dict(points=[dict(position=p, value=v) for p, v in points])
    return song


def pitch_render_metrics(native, standalone, rate, *, whammy=False, plan=None):
    """Independent cycle measurements of the 441-Hz pitch fixture, in cents and milliseconds.

    Each interpolated rising crossing measures one complete period. Compare short-window frequencies
    (20 ms, no attack/ramp edge); locate threshold crossings separately so timing error isn't hidden by RMS.
    """
    import numpy as np
    def cycles(pcm):
        signal = np.frombuffer(pcm, dtype=np.int16)[::2].astype(float)
        i = np.flatnonzero((signal[:-1] < 0) & (signal[1:] >= 0))
        at = (i - signal[i] / (signal[i + 1] - signal[i])) / rate
        return (at[1:] + at[:-1]) / 2, 1200 * np.log2(1 / np.diff(at) / 441)
    signals = [cycles(pcm) for pcm in (native, standalone)]
    result = {}
    result['minimum_cycle_cents'] = [round(float(np.min(c[(t > .01) & (t < 1.99) &
        (np.abs(t * 2 - np.round(t * 2)) > .015)])), 4) for t, c in signals]
    if plan is not None:
        # Continuity is relative to the actual native controls, not a positive-pitch floor: whammy dives are valid.
        controls = [(0, 0)] + [(e['frame'] / plan['sample_rate'], (e['bend_value'] - 64) * 18.75)
                              for e in plan['events'] if e['type'] == 'pitch']
        result['cycle_error_cents'] = []
        for times, cents in signals:
            valid = (times > .01) & (times < 1.99) & (np.abs(times * 2 - np.round(times * 2)) > .015)
            expected = [next(value for at, value in reversed(controls) if at <= time) for time in times[valid]]
            result['cycle_error_cents'].append(round(float(np.max(np.abs(cents[valid] - expected))), 4))
    segments = ([('dive', 0, .5, (-46.875, -103.125, -159.375)),
                 ('raise', .5, 1, (46.875, 103.125, 159.375)), ('mixed', 1, 1.5, (-46.875, 46.875))] if whammy else
                [('bend', 0, .5, (46.875, 103.125, 159.375)), ('vibrato', .5, 1, (9.375,)),
                 ('slide', 1, 1.5, (46.875, 103.125, 159.375))])
    for name, start, stop, levels in segments:
        means = []
        for at, cents in signals:
            means.append([float(np.mean(cents[(at >= t) & (at < t + .02)]))
                          for t in np.arange(start + .02, stop - .025, .005)])
        error = float(np.max(np.abs(np.array(means[0]) - means[1])))
        shifts = []
        for level in levels:
            transitions = []
            for at, cents in signals:
                mask = (at > start + .01) & (at < stop - .01)
                t, values = at[mask], cents[mask]
                changes = np.flatnonzero((values[:-1] < level) != (values[1:] < level))
                transitions.append([float((t[i] + t[i+1]) / 2) for i in changes])
            if len(transitions[0]) != len(transitions[1]):
                raise AssertionError((name, level, transitions))
            shifts.extend(abs(a - b) * 1000 for a, b in zip(*transitions))
        result[name] = dict(cents=round(error, 4), milliseconds=round(max(shifts), 4))
    endpoints = ([('bar_low', .252, .263), ('bar_high', .752, .763), ('mixed_low', 1.13, 1.14), ('mixed_high', 1.38, 1.39)] if whammy else
                 [('bend_peak', .252, .263), ('vibrato_depth', .69, .73)])
    for name, start, stop in [('plain', 1.53, 1.9)] + endpoints:
        result[name] = [round(float(np.mean(c[(t > start) & (t < stop)])), 4) for t, c in signals]
    return result


def it_cells(data):
    """Reopen a standalone .it without any native plan: every non-empty cell as (absolute row, channel, note, volume,
    effect, param), the rows in play order, and libopenmpt's own length in seconds."""
    from vulturetracker.itreader import read_it
    from vulturetracker.openmpt import LoadedModule
    module, _ = read_it(data)
    cells, origin = [], 0
    for index in module.orders:
        if index >= 254:
            continue
        for r, row in enumerate(module.patterns[index].rows):
            cells += [(origin + r, ch, c.note, c.volcmd, c.effect, c.param) for ch, c in enumerate(row) if not c.is_empty()]
        origin += len(module.patterns[index].rows)
    with LoadedModule(data) as played:
        return cells, origin, played.duration()


class TestNativeStandaloneIt(unittest.TestCase):
    def test_lyrics_diagrams_notation_loss_without_audio_changes(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        plain = native_swing_it_song()
        self.open(plain, {'tone.wav':tone(441),'upper.wav':tone(882)})
        baseline = api.compile_song(plain,self.path.parent)[0]
        for lyrics, diagrams in ((True,False),(False,True),(True,True),(False,False)):
            marked = copy.deepcopy(plain)
            if lyrics: marked['score']['tracks']['guitar']['lyrics'] = dict(from_measure=1,text='Soft light drifts home')
            if diagrams:
                for b in marked['score']['patterns']['a']['beats']:
                    b['chord'] = dict(name='Em',first_fret=0,frets=[0,0,0,2,2,0])
            before = copy.deepcopy(marked)
            data,_,warnings = api.compile_song(marked,self.path.parent)
            self.assertEqual(data,baseline);self.assertEqual(marked,before)
            self.assertEqual(sum('IT notation: lyrics' in w for w in warnings),int(lyrics))
            self.assertEqual(sum('IT notation: chord diagrams' in w for w in warnings),int(diagrams))
            for rate in (44100,48000):
                a,b = [api.prepare_playback(s,self.path.parent,rate) for s in (plain,marked)]
                self.assertEqual(a['plan']['events'],b['plan']['events']);self.assertEqual(a['backing_it'],b['backing_it'])
                if lyrics and diagrams:
                    pcm=[]
                    for pair in (a,b):
                        with LoadedModule(pair['backing_it'],rate,1,plan=pair['plan']) as mod:
                            pcm.append(mod.render(rate=rate,oversample=1,max_seconds=2.2))
                    self.assertEqual(*pcm)
                    print('notation',rate,swing_render_metrics(self.path,data,rate))

    def test_diagrams_lyrics_repeats_ties_and_rest_do_not_generate_notes(self):
        from tests.test_tablature_page import TestTablaturePage
        for source in (TestTablaturePage.four_bar_song(),native_it_song()):
            source['samples'][1]['file']='tone.wav'
            if len(source['score']['measures'])==4:
                for m,fields in zip(source['score']['measures'],({'repeat_open':True},{'endings':[1],'repeat_close':1},{'endings':[2]},{})):m.update(fields)
            self.open(source)
            baseline=api.compile_song(source,self.path.parent)[0]
            source['score']['tracks']['guitar']['lyrics']=dict(from_measure=1,text='One two')
            for p in source['score']['patterns'].values():
                for b in p['beats']:b['chord']=dict(name='C',first_fret=0,frets=[0,1,0,2,3,-1])
            data,_,warnings=api.compile_song(source,self.path.parent)
            self.assertEqual(data,baseline)
            self.assertEqual(sum('IT notation: lyrics' in w for w in warnings),1)
            self.assertEqual(sum('IT notation: chord diagrams' in w for w in warnings),1)
        from tests.test_tablature import beat
        source=native_it_song();source['score']['ties']=[]
        source['score']['patterns']['a']['beats']=[beat('rest',[0,1],[])]
        self.open(source);baseline=api.compile_song(source,self.path.parent)[0]
        source['score']['patterns']['a']['beats'][0]['chord']=dict(name='Em',first_fret=0,frets=[0,0,0,2,2,0])
        self.assertEqual(api.compile_song(source,self.path.parent)[0],baseline)

    def test_articulations_notation_warning_and_independent_render_neutrality(self):
        from vulturetracker.openmpt import LoadedModule
        from tests.test_pipeline import sine as tone
        song = native_articulations_it_song()
        st, data = self.assert_repeat_it(song, raw_channels=(5,), waves={'tone.wav': tone(441), 'upper.wav': tone(882)})
        plain = copy.deepcopy(song)
        for b in plain['score']['patterns']['a']['beats']:
            for flag in ('tapping', 'slapping', 'popping'):
                b['notes'][0][flag] = False
        cleared, _, warnings = api.compile_song(plain, self.path.parent)
        self.assertEqual(data, cleared)
        self.assertFalse(any('IT notation:' in w for w in warnings))
        warnings = api.compile_song(self.path)[2]
        self.assertEqual(sum('IT notation: tapping, slapping, popping markings omitted' in w for w in warnings), 1)
        for rate in (48000, 44100):
            marked = api.prepare_playback(song, self.path.parent, rate)
            unmarked = api.prepare_playback(plain, self.path.parent, rate)
            self.assertEqual(marked['plan']['events'], unmarked['plan']['events'])
            self.assertEqual(marked['backing_it'], unmarked['backing_it'])
            rendered = []
            for pair in (marked, unmarked):
                with LoadedModule(pair['backing_it'], rate, 1, plan=pair['plan']) as mod:
                    rendered.append(mod.render(rate=rate, oversample=1, max_seconds=2.2))
            self.assertEqual(*rendered)
            print('articulations', rate, swing_render_metrics(self.path, data, rate))

    def test_articulation_flags_preserve_existing_techniques_and_raw_state(self):
        from tests.test_pipeline import sine as tone
        for factory in (native_it_song, native_percussion_it_song, native_technique_it_song,
                        native_pitch_it_song, native_whammy_it_song, native_repetition_it_song,
                        native_harmonic_it_song, native_grace_it_song, native_stroke_it_song,
                        native_swing_it_song, native_fade_it_song):
            with self.subTest(factory=factory.__name__):
                plain = factory()
                self.open(plain, {'tone.wav': tone(441), 'upper.wav': tone(882)})
                baseline = api.compile_song(plain, self.path.parent)[0]
                marked = copy.deepcopy(plain)
                for spec in marked['score']['patterns'].values():
                    for b in spec['beats']:
                        if b['track'] == 'drums': continue  # Native percussion does not admit these guitar markings.
                        for i, n in enumerate(b['notes']):
                            n[('tapping', 'slapping', 'popping')[i % 3]] = True
                before = copy.deepcopy(marked)
                data, _, warnings = api.compile_song(marked, self.path.parent)
                self.assertEqual(data, baseline)
                self.assertEqual(marked, before)
                self.assertEqual(api.prepare_playback(marked, self.path.parent)['plan']['events'],
                                 api.prepare_playback(plain, self.path.parent)['plan']['events'])
                self.assertEqual(sum('IT notation:' in w for w in warnings), 1)
                self.st.close()

    def test_articulation_repeat_endings_and_tie_only_warning(self):
        from tests.test_tablature_page import TestTablaturePage
        source = TestTablaturePage.four_bar_song()
        source['samples'][1]['file'] = 'tone.wav'
        for m, fields in zip(source['score']['measures'],
                             ({'repeat_open': True}, {'endings': [1], 'repeat_close': 1}, {'endings': [2]}, {})):
            m.update(fields)
        self.open(source)
        baseline = api.compile_song(source, self.path.parent)[0]
        for spec in source['score']['patterns'].values():
            for b in spec['beats']:
                for n in b['notes']: n['popping'] = True
        data, _, warnings = api.compile_song(source, self.path.parent)
        self.assertEqual(data, baseline)
        self.assertEqual(sum('IT notation: popping' in w for w in warnings), 1)
        tied = native_it_song()
        self.open(tied)
        baseline = api.compile_song(tied, self.path.parent)[0]
        tied['score']['patterns']['b']['beats'][0]['notes'][0]['slapping'] = True
        data, _, warnings = api.compile_song(tied, self.path.parent)
        self.assertEqual(data, baseline)
        self.assertEqual(sum('IT notation: slapping' in w for w in warnings), 1)

    def test_fade_it_gain_trajectory_reset_mapping_source_and_warning(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker import export
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        st,data=self.assert_repeat_it(native_fade_it_song(),raw_channels=(5,),waves=waves)
        self.assertTrue(any('IT fade_in:' in w for w in api.compile_song(self.path)[2]))
        snap=export.prepare(st,{'fmt':'it','name':'fade-warning'})
        self.assertIn('IT fade_in:',str(snap))
        for rate in (48000,44100):
            metrics=fade_render_metrics(self.path,data,rate)
            print('IT fade',rate,{k:v for k,v in metrics.items() if k!='checks'})

    def test_fade_it_combinations_track_scope_tails_and_repeat(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat,note
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        for mode in ('chord','grace','harmonic','picking','swing','tie','repeat','pitch','tail'):
            song=native_fade_it_song();beats=song['score']['patterns']['a']['beats'];head=beats[0]['notes'][0]
            if mode=='chord':beats[0]['notes'].append(dict(note('unmarked',59,2,0),velocity=63))
            elif mode=='grace':head['grace']=dict(fret=2,value=16,velocity=63,on_beat=True)
            elif mode=='harmonic':head['harmonic']=dict(type='semi',data=0)
            elif mode=='picking':head['tremolo_picking']=dict(value=16)
            elif mode=='pitch':head['vibrato']=True
            elif mode=='swing':
                beats[0]['written']['value']=8
                song['score']['measures']=[dict(id='s',meter=[4,4],swing='eighth',**{'from':dict(occurrence='first',at=[0,1]),'to':dict(occurrence='first',at=[4,1])})]
            elif mode=='tie':
                beats[1]['notes'][0].update(pitch=64,fret=0,velocity=95)
                song['score']['ties']=[{'from':dict(occurrence='first',note='fade'),'to':dict(occurrence='first',note='plain')}]
            elif mode=='repeat':
                song['score']['measures']=[dict(id='r',meter=[4,4],repeat_open=True,repeat_close=2,**{'from':dict(occurrence='first',at=[0,1]),'to':dict(occurrence='first',at=[4,1])})]
                song['score']['measures'].append(dict(id='tail',meter=[4,4],**{'from':dict(occurrence='second',at=[0,1]),'to':dict(occurrence='second',at=[4,1])}))
            elif mode=='tail':
                beats[0]['written']['value']=8
                beats[1]['notes'][0]['fade_in']=True
                beats[1]['notes'][0].update(string=2,pitch=59,fret=0)
                song['instruments'][1]['volume_envelope']=dict(nodes=[[0,64],[48,64],[60,0]],sustain=0)
            with self.subTest(mode=mode):
                st,data=self.assert_repeat_it(song,raw_channels=(5,),waves=waves,pulse_release=mode=='picking')
                gain=[e for e in st.mod.native_score['plan']['events'] if e['type']=='gain']
                self.assertTrue(gain)
                if mode=='chord':self.assertTrue(any(e['id'].endswith('/unmarked') and e['gains'][0]<.2 for e in gain))
                if mode=='tail':self.assertTrue(any(e['id']=='first/fade' and Fraction(*e['at'])>1 for e in gain))

    def test_fade_refusals_atomic_and_no_raw_or_instrument_loss(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.song import SongError
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        for mode,message in [('coarse','gain bound'),('volume','raw volume'),('nna','cut NNA'),
                             ('carry','carried'),('random','randomized'),('delay','SDx'),('raw','owned voice')]:
            song=native_fade_it_song();head=song['score']['patterns']['a']['beats'][0]['notes'][0]
            if mode=='coarse':
                song['module']['speed']=6
                for name in ('a','b'):song['patterns'][name]['rows']=16;song['score']['patterns'][name]['row_step']=[1,4]
            elif mode=='volume':song['patterns']['a']['data']+='01: ... .. v32\n'
            elif mode=='nna':song['instruments'][1]['nna']='continue'
            elif mode=='carry':song['instruments'][1]['volume_envelope']['carry']=True
            elif mode=='random':song['instruments'][1]['random_volume']=20
            elif mode=='delay':
                from tests.test_tablature import note
                song['score']['patterns']['a']['beats'][0]['notes'].append(dict(note('short',59,2,0),palm_mute=True))
            elif mode=='raw':song['patterns']['b']['data']='00: C-5 01 ...\n'
            self.open(native_fade_it_song(),waves)
            target=self.path.parent/'guard.it';target.write_bytes(b'keep')
            before=copy.deepcopy(song)
            with self.subTest(mode=mode),self.assertRaisesRegex(SongError,message):api.build(song,target,self.path.parent)
            self.assertEqual(target.read_bytes(),b'keep');self.assertEqual(song,before)

    """A native score as a standalone, editable .it (api.compile_song: CLI build and RENDER & EXPORT's IT)."""

    def open(self, song, waves=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        for filename, samples in (waves or {'tone.wav': sine(220)}).items():
            write_wav(base / filename, RATE, [samples])
        self.path = base / 'song.yaml'
        self.path.write_bytes(api.to_yaml(song).encode())
        self.st = gui.State(self.path, headless=True)
        self.addCleanup(lambda: self.st.close())
        return self.st

    def test_swing_exact_attacks_render_and_source_ownership(self):
        from tests.test_pipeline import sine as tone
        song=native_swing_it_song()
        st,data=self.assert_repeat_it(song,raw_channels=(5,),waves={'tone.wav':tone(441),'upper.wav':tone(882)})
        self.assertEqual([(r,n,fx,p) for r,ch,n,v,fx,p in it_cells(data)[0] if n is not None and n<120],
                         [(0,64,0,0),(8,66,0,0),(24,64,0,0),(28,66,0,0),(36,64,0,0)])
        for rate in (48000,44100): print('IT swing',rate,swing_render_metrics(self.path,data,rate))

    def test_swing_neighbors_spelling_voices_gates_and_combinations(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat,note
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        for case in ('isolated_first','isolated_second','rest','mismatched_rest','dotted','tuplet','other_voice',
                     'staccato','palm_mute','grace','vibrato','harmonic','tremolo_picking','stroke'):
            song=native_swing_it_song();bs=song['score']['patterns']['a']['beats'];n=bs[0]['notes'][0]
            if case=='isolated_first': bs.pop(1)
            elif case=='isolated_second': bs.pop(0)
            elif case in ('rest','mismatched_rest'):
                bs[1]['notes']=[]
                if case=='mismatched_rest':bs[1]['written']['value']=16
            elif case=='dotted': bs.pop(1);bs[0]['written']['dots']=1
            elif case=='tuplet': bs.pop(1);bs[0]['written']['tuplet']=[3,2]
            elif case=='other_voice': bs[1].update(voice=1,notes=[dict(note('e1',59,2,0),velocity=95)])
            elif case=='grace':n['grace']=dict(fret=2,value=16,velocity=47,on_beat=True)
            elif case=='harmonic':n['harmonic']=dict(type='semi',data=0)
            elif case=='tremolo_picking':n[case]=dict(value=16)
            elif case=='stroke':
                # Quarter-triplet feel doesn't alter the quarter; the short swung pair uses a single-string stroke.
                bs[0]['stroke']=dict(direction='down',value=4)
            else:n[case]=True
            with self.subTest(case=case):self.assert_repeat_it(song,raw_channels=(5,),waves=waves,pulse_release=case=='tremolo_picking')
        # Swing-only export uses the sample default when no velocity/volume is authored.
        song=native_swing_it_song()
        for b in song['score']['patterns']['a']['beats']:b['notes'][0].pop('velocity')
        _,data=self.assert_repeat_it(song,waves=waves)
        self.assertIn((8,0,66,32,0,0),it_cells(data)[0])

    def test_swing_repeat_source_phase_endings_shared_patterns_and_tie_boundary(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat,note
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        song=native_swing_it_song();song['patterns']['a']['rows']=18
        song['score']['patterns']['a']['beats']=song['score']['patterns']['a']['beats'][:1]
        song['score']['patterns']['b']['beats']=[beat('next',[0,1],[dict(note('next',64,1,0),velocity=95)],8)]
        song['score']['measures']=[dict(id='odd',meter=[3,8],swing='eighth',repeat_close=1,**{
            'from':dict(occurrence='first',at=[0,1]),'to':dict(occurrence='first',at=[3,2])}),
            dict(id='later',meter=[4,4],swing='eighth',**{
            'from':dict(occurrence='second',at=[0,1]),'to':dict(occurrence='second',at=[4,1])})]
        _,data=self.assert_repeat_it(song,waves=waves)
        self.assertEqual([r for r,ch,n,*_ in it_cells(data)[0] if n is not None and n<120],[0,18,38])
        song=native_swing_it_song()
        song['score']['measures']=[dict(id='all',meter=[4,4],swing='eighth',**{
            'from':dict(occurrence='first',at=[0,1]),'to':dict(occurrence='first',at=[4,1])})]
        song['score']['patterns']['a']['beats']=[beat('head',[7,2],[dict(note('head',64,1,0),velocity=95)],8)]
        song['score']['patterns']['b']['beats']=[beat('tail',[0,1],[dict(note('tail',64,1,0),velocity=95)],8)]
        song['score']['ties']=[dict(**{'from':dict(occurrence='first',note='head')},to=dict(occurrence='second',note='tail'))]
        song['patterns']['b']['data']='00: '+'... .. ... ... | '*5+'... .. ... T3C'
        self.assert_repeat_it(song,raw_channels=(5,),waves=waves)
        from tests.test_tablature_page import TestTablaturePage
        song=TestTablaturePage.four_bar_song();song['samples'][1]['file']='tone.wav'
        for p in song['score']['patterns'].values():
            p['beats'][0]['written']['value']=8
        for m in song['score']['measures']:m['swing']='eighth'
        song['score']['measures'][0]['repeat_open']=True
        song['score']['measures'][1].update(endings=[1],repeat_close=1)
        song['score']['measures'][2]['endings']=[2]
        self.assert_repeat_it(song,waves=waves)

    def test_swing_refusals_are_atomic(self):
        from tests.test_pipeline import sine as tone
        base=native_swing_it_song();self.open(base,{'tone.wav':tone(441),'upper.wav':tone(882)})
        target=self.path.parent/'keep.it';target.write_bytes(b'prior IT');cases=[]
        song=copy.deepcopy(base);song['score']['patterns']['a']['beats'][0]['notes'][0]['dead']=True
        cases.append((song,'release.*tick grid'))
        song=copy.deepcopy(base);song['patterns']['a']['data']='\n'.join(
            f'{r:02}: ... .. ... '+('X40' if r==7 else '...') for r in range(8))
        cases.append((song,'swing'))
        song=copy.deepcopy(base);song['score']['patterns']['a']['beats'][1]['notes'][0]['instrument']=0
        cases.append((song,'delayed swing.*explicit'))
        song=copy.deepcopy(base);song['instruments'][1]['nna']='continue';cases.append((song,'cut NNA'))
        song=copy.deepcopy(base);song['score']['patterns']['a']['beats'][0]['at']=[1,13]
        cases.append((song,'not representable'))
        song=copy.deepcopy(base);b=song['score']['patterns']['a']['beats'][1];b['at']=[7,12];b['written']['value']=16
        cases.append((song,'overlap'))
        song=copy.deepcopy(base);song['patterns']['unused']=copy.deepcopy(song['patterns']['a'])
        song['score']['patterns']['unused']=copy.deepcopy(song['score']['patterns']['a']);cases.append((song,'unplayed pattern'))
        # Same written pattern has different measure feels in different occurrences: don't choose one silently.
        song=copy.deepcopy(base);song['orders']=['a','a'];song['patterns'].pop('b');song['score']['patterns'].pop('b')
        song['score']['measures'].append(dict(id='straight',meter=[4,4],**{
            'from':dict(occurrence='second',at=[0,1]),'to':dict(occurrence='second',at=[4,1])}))
        cases.append((song,'occurrence-dependent'))
        for song,message in cases:
            before=copy.deepcopy(song)
            with self.subTest(message=message),self.assertRaisesRegex(SongError,message):api.build(song,target,self.path.parent)
            self.assertEqual(song,before);self.assertEqual(target.read_bytes(),b'prior IT')

    def test_swing_note_delays_releases_and_global_tempo_on_speed_six(self):
        from tests.test_pipeline import sine as tone
        song=native_swing_it_song();song['module']['speed']=6
        for p in song['patterns'].values():p['rows']=16
        for p in song['score']['patterns'].values():p['row_step']=[1,4]
        song['patterns']['a']['data']+='01: '+'... .. ... ... | '*5+'... .. ... TA0\n'
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        _,data=self.assert_repeat_it(song,raw_channels=(5,),waves=waves)
        self.assertIn((2,0,66,16,19,0xD4),it_cells(data)[0])
        self.assertIn((9,0,66,16,19,0xD2),it_cells(data)[0])
        song['score']['patterns']['a']['beats']=[b for b in song['score']['patterns']['a']['beats'] if b['id'] not in ('e1','s1')]
        _,data=self.assert_repeat_it(song,raw_channels=(5,),waves=waves)
        self.assertIn((2,0,NOTE_OFF,None,19,0xD4),it_cells(data)[0])
        self.assertIn((9,0,NOTE_OFF,None,19,0xD2),it_cells(data)[0])

    def test_stroke_direction_cohorts_and_source_ownership(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat
        song=native_stroke_it_song()
        st,data=self.assert_repeat_it(song,raw_channels=(5,),waves={'tone.wav':tone(441)})
        attacks=[c for c in it_cells(data)[0] if c[2] is not None and c[2]<120]
        self.assertEqual([(r,ch,fx,p) for r,ch,n,v,fx,p in attacks[:6]],
                         [(0,2,0,0),(1,1,19,0xD1),(3,0,0,0),(24,0,0,0),(25,1,19,0xD1),(27,2,0,0)])
        # Sparse metadata on a co-onset rest controls both voices without rewriting the source.
        b=song['score']['patterns']['a']['beats'][0]
        rest=beat('rest',[0,1],[],voice=1);rest['stroke']=b.pop('stroke')
        song['score']['patterns']['a']['beats'].append(rest)
        self.assertEqual(self.assert_repeat_it(song,raw_channels=(5,),waves={'tone.wav':tone(441)})[1],data)
        b['notes'][0].pop('velocity');b['notes'][0]['volume']=40
        _,volume_data=self.assert_repeat_it(song,raw_channels=(5,),waves={'tone.wav':tone(441)})
        self.assertIn((3,0,64,40,0,0),it_cells(volume_data)[0])
        # One string has zero offset at every authored rate.
        for value in (4,8,16,32,64):
            source=native_stroke_it_song()
            for b in source['score']['patterns']['a']['beats']:
                b['notes']=b['notes'][:1]
                if 'stroke' in b: b['stroke']['value']=value
            self.assert_repeat_it(source,waves={'tone.wav':tone(441)})

    def test_stroke_independent_render_order_pitch_gain_and_tail(self):
        from tests.test_pipeline import sine as tone
        self.open(native_stroke_it_song(),{'tone.wav':tone(441)})
        data=api.compile_song(self.path)[0]
        for rate in (48000,44100):
            print('IT strokes',rate,stroke_render_metrics(self.path,data,rate))

    def test_stroke_combinations_tied_strings_repeats_and_exact_tuplet_rate(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat
        waves={'tone.wav':tone(441)}
        for technique,value in [('staccato',True),('let_ring',True),('vibrato',True),
                                ('harmonic',dict(type='semi',data=0)),
                                ('grace',dict(fret=2,value=16,velocity=47,on_beat=True)),
                                ('tremolo_picking',dict(value=16))]:
            source=native_stroke_it_song()
            for n in source['score']['patterns']['a']['beats'][0]['notes']: n[technique]=value
            with self.subTest(technique=technique):
                self.assert_repeat_it(source,waves=waves,pulse_release=technique=='tremolo_picking')
        source=native_stroke_it_song()
        beats=source['score']['patterns']['a']['beats']
        beats[1]['at']=[1,1]
        source['score']['ties']=[dict(**{'from':dict(occurrence='first',note='down1')},
                                    to=dict(occurrence='first',note='up1'))]
        source['score']['measures'][1]['repeat_close']=1
        st,data=self.assert_repeat_it(source,waves=waves)
        self.assertNotIn((12,0),[(r,c) for r,c,n,*_ in it_cells(data)[0] if n is not None and n<120])
        # A quarter triplet is 640 TG ticks; value8 gives exactly one IT tick per string.
        source=native_stroke_it_song();b=source['score']['patterns']['a']['beats'][0]
        b['written']['tuplet']=[3,2];b['stroke']['value']=8
        self.assert_repeat_it(source,waves=waves)
        from tests.test_tablature_page import TestTablaturePage
        from tests.test_tablature import note
        source=TestTablaturePage.four_bar_song();source['samples'][1]['file']='tone.wav'
        for p in source['score']['patterns'].values():
            b=p['beats'][0];b['stroke']=dict(direction='down',value=4)
            b['notes'].append(dict(note(b['id']+'chord',40,6,0),velocity=95))
        source['score']['measures'][0]['repeat_open']=True
        source['score']['measures'][1].update(endings=[1],repeat_close=1)
        source['score']['measures'][2]['endings']=[2]
        self.assert_repeat_it(source,waves=waves)

    def test_stroke_short_gate_cross_pattern_release_and_dead_render(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        from vulturetracker.measure import patch_it
        import numpy as np
        source=native_stroke_it_song();source['module'].update(tempo=160,speed=1)
        for p in source['patterns'].values(): p['rows']=96
        for p in source['score']['patterns'].values(): p['row_step']=[1,24]
        beats=source['score']['patterns']['a']['beats'];beats[:]=beats[:1]
        for n in beats[0]['notes']: n['dead']=True
        self.assert_repeat_it(source,waves={'tone.wav':tone(441)})
        data=api.compile_song(self.path)[0]
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate);tails=[]
            for ch in range(3):
                ends=[]
                for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                    with LoadedModule(patch_it(backing,silenced=[c for c in range(6) if c!=ch]),rate,1,plan=plan) as mod:
                        samples=np.frombuffer(mod.render(rate=rate,oversample=1,max_seconds=.3),np.int16)[::2]
                    ends.append(int(np.flatnonzero(abs(samples)>2)[-1]))
                self.assertLessEqual(abs(ends[1]-ends[0]),10);tails.append(ends)
            print('IT stroke dead tails',rate,tails)
        # Six-string offset exhausts the staccato gate: TG keeps the full gate, crossing the pattern boundary.
        from tests.test_tablature import note
        source=native_stroke_it_song()
        b=source['score']['patterns']['a']['beats'][0];b['at']=[3,1]
        b['notes']=[dict(note(f's{s}',pitch,s,0),velocity=95,staccato=True)
                    for s,pitch in enumerate((64,59,55,50,45,40),1)]
        source['score']['patterns']['a']['beats']=[b]
        _,data=self.assert_repeat_it(source,waves={'tone.wav':tone(441)})
        self.assertIn((49,0,NOTE_OFF,None,19,0xD1),it_cells(data)[0])

    def test_stroke_refusals_are_atomic(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat
        base=native_stroke_it_song();self.open(base,{'tone.wav':tone(441)})
        target=self.path.parent/'keep.it';target.write_bytes(b'previous IT')
        cases=[]
        for value in (8,16,32,64):
            song=copy.deepcopy(base);song['score']['patterns']['a']['beats'][0]['stroke']['value']=value
            cases.append((song,'stroke attack.*tick grid'))
        song=copy.deepcopy(base);song['score']['patterns']['a']['beats'].append(beat('short',[0,1],[],value=16,voice=1))
        cases.append((song,'stroke attack.*tick grid'))
        # Strict projection still refuses sub-tick strokes. Explicit export may now
        # sample them; its audio and failed-fallback atomicity are covered above.
        for song,message in cases:
            before=copy.deepcopy(song)
            with self.subTest(message=message),self.assertRaisesRegex(SongError,message):
                api.compile_song(song,self.path.parent)
            self.assertEqual(song,before)
        cases=[]
        for key,value in [('nna','continue'),('volume_envelope',dict(nodes=[[0,64],[2,64]],carry=True))]:
            song=copy.deepcopy(base);song['instruments'][1][key]=value;cases.append((song,'cut NNA'))
        song=copy.deepcopy(base);song['instruments'][1]['keymap']=[dict(notes='E-5',sample=1)]
        cases.append((song,'mapped sample'))
        song=copy.deepcopy(base);song['patterns']['a']['data']='00: ... .. ... X40'
        cases.append((song,'stroke delayed attack'))
        song=copy.deepcopy(base);song['orders']=['b'];song['score']['order_ids']=['second'];song['score']['measures']=[]
        cases.append((song,'unplayed pattern'))
        song=copy.deepcopy(base);b=song['score']['patterns']['a']['beats'][0]
        other=copy.deepcopy(b);other.update(id='overlap',voice=1);other['notes']=other['notes'][:1];other['notes'][0]['id']='overlap'
        song['score']['patterns']['a']['beats'].append(other);cases.append((song,'overlap'))
        for song,message in cases:
            before=copy.deepcopy(song)
            with self.subTest(message=message),self.assertRaisesRegex(SongError,message): api.build(song,target,self.path.parent)
            self.assertEqual(song,before);self.assertEqual(target.read_bytes(),b'previous IT')

    def test_grace_performed_attacks_transitions_dynamics_and_source_ownership(self):
        from tests.test_pipeline import sine as tone
        song=native_grace_it_song()
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        st,data=self.assert_repeat_it(song,raw_channels=(5,),waves=waves)
        cells=it_cells(data)[0]
        self.assertIn((0,0,66,12,0,0),cells)
        self.assertIn((3,0,64,48,0,0),cells)
        self.assertIn((13,0,64,48,19,0xD1),cells)
        self.assertIn((33,0,66,24,0,0),cells)
        for transition in ('none','slide','bend','hammer'):
            variant=copy.deepcopy(song)
            for beat in variant['score']['patterns']['a']['beats']:
                beat['notes'][0]['grace']['transition']=transition
            self.assertEqual(api.compile_song(variant,self.path.parent)[0],data)
        n=song['score']['patterns']['a']['beats'][0]['notes'][0]
        n.pop('velocity'); n['volume']=32
        self.open(song,waves)
        cells=it_cells(api.compile_song(self.path)[0])[0]
        self.assertIn((0,0,66,12,0,0),cells)
        self.assertIn((3,0,64,32,0,0),cells)

    def test_grace_cross_pattern_prefix_ties_repeats_endings_and_harmonic_main(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat,note
        song=native_grace_it_song()
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        song['score']['patterns']['a']['beats']=song['score']['patterns']['a']['beats'][:2]
        song['score']['patterns']['b']['beats']=[
            beat('head',[0,1],[dict(note('head',64,1,0),velocity=95,grace=dict(fret=2,value=16,velocity=47))]),
            beat('tail',[1,1],[dict(note('tail',64,1,0),velocity=95,grace=dict(fret=3,value=64,velocity=31))])]
        song['score']['ties']=[dict(**{'from':dict(occurrence='second',note='head'),'to':dict(occurrence='second',note='tail')})]
        song['score']['measures'][1]['repeat_close']=1
        st,data=self.assert_repeat_it(song,raw_channels=(5,),waves=waves)
        self.assertIn((45,0,66,12,0,0),it_cells(data)[0])
        source=native_grace_it_song()
        source['score']['patterns']['a']['beats'][0]['notes'][0]['harmonic']=dict(type='semi',data=0)
        self.assert_repeat_it(source,raw_channels=(5,),waves=waves)
        source['score']['patterns']['a']['beats'][0]['notes'][0].pop('harmonic')
        source['score']['patterns']['a']['beats'][0]['notes'][0]['vibrato']=True
        self.assert_repeat_it(source,raw_channels=(5,),waves=waves)
        source['score']['patterns']['a']['beats'][0]['notes'][0].pop('vibrato')
        source['score']['patterns']['a']['beats'][0]['notes'][0]['trill']=dict(fret=2,value=16)
        self.assert_repeat_it(source,raw_channels=(5,),waves=waves,pulse_release=True)
        from tests.test_tablature_page import TestTablaturePage
        source=TestTablaturePage.four_bar_song()
        source['samples'][1]['file']='tone.wav'
        for pattern in source['score']['patterns'].values():
            n=pattern['beats'][0]['notes'][0]
            n['grace']=dict(fret=n['fret']+2,value=16,velocity=47,on_beat=True)
        source['score']['measures'][0]['repeat_open']=True
        source['score']['measures'][1].update(endings=[1],repeat_close=1)
        source['score']['measures'][2]['endings']=[2]
        self.assert_repeat_it(source)

    def test_grace_refusals_do_not_shorten_predecessor_or_replace_output(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat,note
        base=native_grace_it_song()
        self.open(base,{'tone.wav':tone(441),'upper.wav':tone(882)})
        target=self.path.parent/'keep.it'; target.write_bytes(b'prior IT')
        cases=[]
        for field,value,reason in [('value',64,'IT tick grid'),('dead',True,'release.*IT tick grid')]:
            song=copy.deepcopy(base); song['score']['patterns']['a']['beats'][0]['notes'][0]['grace'][field]=value
            cases.append((song,reason))
        song=copy.deepcopy(base)
        song['score']['patterns']['a']['beats'].insert(2,beat('previous',[2,1],[dict(note('previous',64,1,0),velocity=95)]))
        pair=api.prepare_playback(song,self.path.parent)
        self.assertEqual(next(e['at'] for e in pair['plan']['events'] if e['id']=='first/previous' and e['type']=='note_off'),[3,1])
        cases.append((song,'overlap needs independent IT channels'))
        song=copy.deepcopy(base); song['instruments'][1]['keymap']=[dict(notes='E-5',sample=1)]
        cases.append((song,'mapped sample'))
        song=copy.deepcopy(base); song['instruments'][1]['nna']='continue'; cases.append((song,'cut NNA'))
        song=copy.deepcopy(base); song['patterns']['a']['data']='00: ... .. ... X40'; cases.append((song,'grace delayed attack'))
        for song,reason in cases:
            before=copy.deepcopy(song)
            with self.subTest(reason=reason),self.assertRaisesRegex(SongError,reason): api.build(song,target,self.path.parent)
            self.assertEqual(song,before); self.assertEqual(target.read_bytes(),b'prior IT')

    def test_grace_independent_render_attacks_pitches_levels_and_release(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song=native_grace_it_song()
        self.open(song,{'tone.wav':tone(441),'upper.wav':tone(882)})
        data=api.compile_song(self.path)[0]
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate)
            renders=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,rate,1,plan=plan) as mod:
                    renders.append(mod.render(rate=rate,oversample=1,max_seconds=2.2))
            metrics=repetition_render_metrics(*renders,rate,pair['plan'])
            print('IT grace',rate,metrics)
            for actual,event in zip(metrics['attacks'],(e for e in pair['plan']['events'] if e['type']=='note_on')):
                expected=int(Fraction(*event['at'])*24)*int(rate*2.5/120)-event['frame']
                self.assertAlmostEqual(actual['shift_frames'],expected,delta=1)
                self.assertLess(abs(actual['pitch_cents'][1]-(200 if event['pitch']==66 else 0)),.5)
                self.assertLess(actual['settled_rms_error'],.035)
                self.assertLess(abs(actual['settled_level_ratio']-1),.02)
                self.assertLessEqual(abs(actual['shift_frames']),float(Fraction(*event['at']))*24+3)
            self.assertLessEqual(abs(metrics['last_audible_frames'][1]-metrics['last_audible_frames'][0]),1 if rate==48000 else 100)

    def test_grace_dead_gate_chord_and_tempo_keep_exact_native_times(self):
        import numpy as np
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import note
        from vulturetracker.openmpt import LoadedModule
        song=native_grace_it_song()
        song['module'].update(tempo=160,speed=1)
        for pattern in song['patterns'].values(): pattern['rows']=96
        for pattern in song['score']['patterns'].values(): pattern['row_step']=[1,24]
        song['score']['patterns']['a']['beats']=song['score']['patterns']['a']['beats'][:1]
        head=song['score']['patterns']['a']['beats'][0]['notes'][0]
        head['grace']['dead']=True
        waves={'tone.wav':tone(441),'upper.wav':tone(882)}
        self.assert_repeat_it(song,raw_channels=(5,),waves=waves)
        data=api.compile_song(self.path)[0]
        self.assertIn((2,0,255,None,0,0),it_cells(data)[0])
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate)
            tails=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,rate,1,plan=plan) as mod:
                    z=np.frombuffer(mod.render(rate=rate,oversample=1,max_seconds=.5),np.int16)[::2]
                    grace=z[:int(.08*rate)]
                    tails.append((int(np.flatnonzero(abs(grace)>2)[-1]),int(np.flatnonzero(abs(z)>2)[-1])))
            print('IT dead grace tails',rate,tails)
            self.assertLessEqual(abs(tails[0][0]-tails[1][0]),5)
            self.assertLessEqual(abs(tails[0][1]-tails[1][1]),30)
        head['grace'].update(dead=False,value=32,velocity=0)
        song['score']['patterns']['a']['beats'][0]['notes'].append(dict(note('chord',59,2,0),velocity=95,
            grace=dict(fret=2,value=16,velocity=127,on_beat=True)))
        song['patterns']['a']['data']='\n'.join(f'{r:02}: '+'... .. ... ... | '*5+
            ('... .. ... TA0' if r==0 else '... .. ... V60' if r==12 else '... .. ... ...') for r in range(96))
        self.assert_repeat_it(song,raw_channels=(5,),waves=waves)

    def test_harmonic_types_layers_mappings_and_retirement(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.model import NOTE_CUT
        song = native_harmonic_it_song()
        st, data = self.assert_repeat_it(song, raw_channels=(5,), waves={'tone.wav':tone(441)})
        mod = api.compile_song(self.path)[1]
        self.assertEqual(mod.score_projection.channel_parents, {6:0,7:0})
        self.assertEqual([(c.volume,c.pan,c.muted,c.plugin) for c in mod.channels[6:]],
                         [(mod.channels[0].volume,mod.channels[0].pan,mod.channels[0].muted,mod.channels[0].plugin)]*2)
        cells = it_cells(data)[0]
        self.assertEqual([(ch,n,v) for r,ch,n,v,*_ in cells if r==48 and n is not None and n<120],
                         [(0,76,48),(6,64,24),(7,64,16)])
        self.assertIn((60,6,NOTE_CUT,None,0,0), cells)
        self.assertIn((60,7,NOTE_CUT,None,0,0), cells)
        self.assertIn((72,7,NOTE_CUT,None,0,0), cells)  # semi -> natural has only one lower layer

    def test_harmonic_ties_repeats_chord_controls_and_raw_cells(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import note
        song = native_it_song()
        song['samples'][1]['loop'] = dict(start=0,end=22000)
        song['instruments'] = {1:dict(sample=1,volume_envelope=dict(nodes=[[0,64],[1,64],[3,0]],sustain=1))}
        a = song['score']['patterns']['a']['beats']
        a[0]['notes'][0].update(harmonic=dict(type='artificial',data=2),vibrato=True)
        a[0]['notes'].append(dict(note('chord',59,2,0),velocity=95,harmonic=dict(type='pinch',data=0)))
        a[3]['notes'][0]['harmonic'] = dict(type='semi',data=0)
        song['score']['measures'][1]['repeat_close'] = 1
        song['patterns']['b']['data'] = '\n'.join(f'{r:02}: '+'... .. ... ... | '*5+
            ('C-3 01 v40 ...' if r==0 else '=== .. ... ...' if r==24 else '... .. ... ...') for r in range(48))
        self.assert_repeat_it(song,raw_channels=(5,),waves={'tone.wav':tone(441)})
        a[3]['notes'][0].pop('harmonic')
        a[3]['notes'][0]['trill'] = dict(fret=2,value=32)
        self.assert_repeat_it(song,raw_channels=(5,),waves={'tone.wav':tone(441)},pulse_release=True)

    def test_harmonic_refusals_are_atomic(self):
        from tests.test_pipeline import sine as tone
        base = native_harmonic_it_song()
        self.open(base,{'tone.wav':tone(441)})
        target = self.path.parent/'keep.it'
        target.write_bytes(b'old module')
        cases = []
        for key,value in [('nna','continue'),('dct','note'),('pitch_envelope',dict(nodes=[[0,0],[2,0]],carry=True))]:
            song=copy.deepcopy(base); song['instruments'][1][key]=value; cases.append((song,'cut NNA'))
        song=copy.deepcopy(base); song['instruments'][1]={'keymap':[dict(notes='C-0..B-5',sample=1)]}
        cases.append((song,'mapped sample'))
        song=copy.deepcopy(base); song['module']['channels']=64; cases.append((song,'64-channel'))
        song=copy.deepcopy(base); song['score']['patterns']['b']['beats'][-1]['written']['value']=2
        cases.append((song,'following release row'))
        for effect in ('M20','X40','D01'):
            song=copy.deepcopy(base); song['patterns']['a']['data']='00: ... .. ... '+effect
            cases.append((song,'raw channel state'))
        for field,value in [('random_volume',5),('random_pan',5),('pan',12),('pitch_pan_separation',4),('filter_cutoff',80)]:
            song=copy.deepcopy(base); song['instruments'][1][field]=value; cases.append((song,'harmonic.*state'))
        for song,message in cases:
            before=copy.deepcopy(song)
            with self.subTest(message=message), self.assertRaisesRegex(SongError,message):
                api.build(song,target,self.path.parent)
            self.assertEqual(song,before); self.assertEqual(target.read_bytes(),b'old module')

    def test_harmonic_keymapped_samples_keep_independent_pitch_volume_and_envelopes(self):
        import numpy as np
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        from vulturetracker.itreader import read_it
        song=native_harmonic_it_song()
        song['score']['patterns']['a']['beats']=song['score']['patterns']['a']['beats'][:1]
        song['score']['patterns']['b']['beats']=[]
        song['samples'][2]=dict(file='upper.wav',volume=32,loop=dict(start=0,end=22000))
        ins=song['instruments'][1]
        ins.pop('sample')
        ins['keymap']=[dict(notes='C-0..B-9',sample=1,play_note='C-5'),dict(notes='E-5',sample=2,play_note='C-5')]
        ins['panning_envelope']=dict(nodes=[[0,0],[1,0]])
        ins['pitch_envelope']=dict(nodes=[[0,0],[1,0]])
        self.open(song,{'tone.wav':tone(441),'upper.wav':tone(882)})
        data,model,_=api.compile_song(self.path)
        actual,_=read_it(data)
        self.assertEqual(actual.instruments[0].keymap,model.instruments[0].keymap)
        self.assertEqual(actual.instruments[0].volume_envelope,model.instruments[0].volume_envelope)
        self.assertIn((0,6,64,8,0,0),it_cells(data)[0])
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate)
            spectra=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,rate,1,plan=plan) as mod:
                    z=np.frombuffer(mod.render(rate=rate,oversample=1,max_seconds=.4),np.int16)[::2]/32768.
                    z=z[int(.08*rate):int(.3*rate)]
                    spectra.append([abs(np.sum(z*np.hanning(len(z))*np.exp(-2j*np.pi*f*np.arange(len(z))/rate))) for f in (441,882)])
            ratios=np.array(spectra[1])/spectra[0]
            print('harmonic independent sample gains',rate,ratios)
            self.assertLess(max(abs(ratios-1)),.027)

    def test_harmonic_export_copies_saved_and_current_mix_mutes(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker import export
        from unittest.mock import patch
        song=native_harmonic_it_song()
        st=self.open(song,{'tone.wav':tone(441)})
        with patch.object(st,'mix',return_value={'volume':{'0':23},'pan':{'0':12}}), patch.object(st,'silenced',return_value=[0]):
            job=export.prepare(st,dict(fmt='it',name='mixed',mix='current',mutes='respect'))
            self.assertEqual(len(st.mod.channels),6)
            self.assertEqual(job['snapshot']['channels'],6)
            self.assertTrue(any('layers' in e for e in job['snapshot']['plan']['events']))
            result=export.run(job,gui._encode)
        self.assertEqual(result['status'],'done',result)
        data=(self.path.parent/'mixed.it').read_bytes()
        for ch in (0,6,7):
            self.assertEqual(data[0x80+ch],23)
            self.assertEqual(data[0x40+ch],128|12)

    def test_harmonic_independent_render_layers_retirement_and_release(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        self.open(native_harmonic_it_song(),{'tone.wav':tone(441)})
        data=api.compile_song(self.path)[0]
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate)
            renders=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,rate,1,plan=plan) as mod:
                    renders.append(mod.render(rate=rate,oversample=1,max_seconds=4.2))
            metrics=harmonic_render_metrics(*renders,rate,pair['plan'])
            print(f'IT harmonic layers {rate}: {metrics}')
            for attack,event in zip(metrics['attacks'],(e for e in pair['plan']['events'] if e['type']=='note_on')):
                expected=int(Fraction(*event['at'])*24)*int(rate*2.5/120)-event['frame']
                self.assertAlmostEqual(attack['shift_frames'],expected,delta=1)
                self.assertLess(attack['settled_error'],.02,attack)
                for layer in attack['layers']:
                    self.assertLess(max(abs(c) for c in layer['cents']),.5,layer)
                    self.assertLess(abs(layer['gain_ratio']-1),.027,layer)
            self.assertLessEqual(abs(metrics['last_audible_frames'][1]-metrics['last_audible_frames'][0]),
                                 1 if rate==48000 else 3.6*48+3,metrics)

    def test_harmonic_released_tails_retire_on_plain_and_fewer_layers(self):
        import numpy as np
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song=native_harmonic_it_song()
        song['instruments'][1]['volume_envelope']=dict(nodes=[[0,64],[1,64],[41,0]],sustain=1)
        beats=song['score']['patterns']['a']['beats']
        beats[0]['notes'][0]['harmonic']=dict(type='semi',data=0)
        beats[0]['notes'][0]['staccato']=True
        beats[1]['notes'][0]['harmonic']=dict(type='natural')
        beats[1]['notes'][0].update(pitch=76,fret=12)
        beats[1]['notes'][0]['staccato']=True
        beats[2]['notes'][0].pop('harmonic')
        beats[2]['notes'][0].update(pitch=64,fret=0)
        self.open(song,{'tone.wav':tone(441)})
        data=api.compile_song(self.path)[0]
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate)
            arrays=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,rate,1,plan=plan) as mod:
                    arrays.append(np.frombuffer(mod.render(rate=rate,oversample=1,max_seconds=1.45),np.int16)[::2]/32768.)
            # The first release is at .25s, but its 40-tick envelope remains audible at the .5s successor.
            # The unused semi lane must be cut at .5, and both lower lanes at the plain 1s attack.
            for start,shift in ((.65,-18 if rate==44100 else 0),(1.15,-36 if rate==44100 else 0)):
                lo,hi=int(start*rate),int((start+.15)*rate)
                x,y=arrays[0][lo:hi],arrays[1][lo+shift:hi+shift]
                error=float(np.sqrt(np.mean((x-y)**2)/np.mean(x*x)))
                print('harmonic retired released tails',rate,start,error)
                self.assertLess(error,.02)

    def test_harmonic_pitch_controls_reset_all_layers_without_replacing_envelopes(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        song=native_pitch_it_song()
        for beat in song['score']['patterns']['a']['beats'][:3]:
            beat['notes'][0]['harmonic']=dict(type='artificial',data=0)
        self.open(song,{'tone.wav':tone(441)})
        with self.assertRaisesRegex(SongError,'step/reset exceeds'):
            api.compile_song(self.path)  # lower slide layer has no successor attack to reset its period
        song['score']['patterns']['a']['beats'][2]['notes'][0].pop('harmonic')
        self.open(song,{'tone.wav':tone(441)})
        data=api.compile_song(self.path)[0]
        for rate in (48000,44100):
            pair=api.prepare_playback(self.path,sample_rate=rate)
            renders=[]
            for backing,plan in ((pair['backing_it'],pair['plan']),(data,None)):
                with LoadedModule(backing,rate,1,plan=plan) as mod:
                    renders.append(mod.render(rate=rate,oversample=1,max_seconds=2.1))
            metrics=pitch_render_metrics(*renders,rate,plan=pair['plan'])
            print('harmonic pitch controls',rate,metrics)
            self.assertLess(max(metrics[n]['cents'] for n in ('bend','vibrato','slide')),38.5)
            self.assertLess(abs(metrics['plain'][1]),.5)

    def test_velocity_volume_tie_and_raw_cells_become_tracker_cells(self):
        st = self.open(native_it_song())
        before, history = self.path.read_bytes(), len(st.history)
        cells, rows, seconds = it_cells(api.compile_song(self.path)[0])
        attacks = [(r, ch, n, v) for r, ch, n, v, *_ in cells if n is not None and n < 120]
        # Velocity becomes the volume column, round(base * velocity / 127) half up: base 64 (the sample's default
        # volume) for 95 -> 48, 127 -> 64, 1 -> 1 (0.504); base 32 (the note's own volume) for 64 -> 16.
        self.assertEqual(attacks, [(0, 0, 64, 48), (12, 1, 62, 16), (24, 1, 60, 64), (36, 0, 64, 48),
                                   (60, 0, 67, 1), (72, 0, 64, 48)])   # m0 (row 48) continues n3's tie: no attack
        offs = sorted((r, ch) for r, ch, n, *_ in cells if n == NOTE_OFF)
        # A release where no next attack on that channel ends the note; the last note ends with the song.
        self.assertEqual(offs, [(12, 0), (36, 1)])
        self.assertIn((0, 5, None, None, 24, 0x40), cells)   # the raw X40 pan stays where it was
        self.assertEqual(rows, 96)
        self.assertAlmostEqual(seconds, 96 * 2 * 2.5 / 120, delta=0.01)   # speed 2 at 120 BPM: 4 s
        self.assertEqual((self.path.read_bytes(), len(st.history)), (before, history))   # the song is untouched

    def test_export_runner_writes_four_bars_it_and_reflow_keeps_every_attack_row(self):
        from vulturetracker import export
        from tests.test_tablature_page import TestTablaturePage
        song = TestTablaturePage.four_bar_song()
        song['samples'][1]['file'] = 'tone.wav'
        st = self.open(song)

        def export_it(name):
            result = export.run(export.prepare(st, {'fmt': 'it', 'name': name}), gui._encode)
            self.assertEqual(result['status'], 'done', result)
            return it_cells((self.path.parent / f'{name}.it').read_bytes())
        cells, rows, seconds = export_it('four-bars')
        attacks = [(r, n, v) for r, ch, n, v, *_ in cells if n is not None and n < 120]
        self.assertEqual(len(attacks), 16)
        self.assertEqual(attacks[:4], [(0, 60, 48), (12, 64, 48), (24, 67, 48), (36, 64, 48)])   # velocity 95 -> v48
        self.assertEqual(rows, 192)
        self.assertAlmostEqual(seconds, 192 * 2 * 2.5 / 90, delta=0.01)   # 16 quarters at 90 BPM: 10.667 s
        st.score_command(dict(action='measure_meter', at=1, meter=[3, 4], to_end=True, revision=st.text_sha()))
        after, after_rows, _ = export_it('reflowed')
        self.assertEqual([(r, n, v) for r, ch, n, v, *_ in after if n is not None and n < 120], attacks)
        self.assertEqual(after_rows, 192)   # bars of 3/4 plus the added one: the same 16 quarters

    def assert_repeat_it(self, song, raw_channels=(), *, waves=None, pulse_release=False):
        from vulturetracker import export
        from vulturetracker.itreader import read_it
        from vulturetracker.openmpt import LoadedModule
        st = self.open(song, waves)
        self.assertFalse(st.error, st.error)
        before = self.path.read_bytes(), copy.deepcopy(st.song), len(st.history)
        plan = st.mod.native_score['plan']
        result = export.run(export.prepare(st, {'fmt': 'it', 'name': 'repeated'}), gui._encode)
        self.assertEqual(result['status'], 'done', result)
        data = (self.path.parent / 'repeated.it').read_bytes()
        self.assertEqual(data, api.compile_song(self.path)[0])
        api.build(self.path, self.path.parent / 'build.it')
        self.assertEqual(data, (self.path.parent / 'build.it').read_bytes())
        module, _ = read_it(data)
        attacks, releases, held, intervals = [], {}, {}, []
        # Standalone IT advances in integer audio ticks; allow at most one 48 kHz sample per tick.
        tolerance = float(Fraction(*plan['duration']['quarters']) * 24 / 48000) + 1 / plan['sample_rate']
        with LoadedModule(data, 48000, 1) as played:
            for oi, pi in enumerate(module.orders):
                if pi >= 254:
                    continue
                for row, cells in enumerate(module.patterns[pi].rows):
                    for ch, cell in enumerate(cells):
                        if ch in raw_channels:
                            continue
                        if cell.note is not None:
                            at = played.order_start(oi, row)
                            if cell.effect == 19 and cell.param >> 4 == 13:
                                next_row = (played.order_start(oi, row + 1) if row + 1 < len(module.patterns[pi].rows)
                                            else played.order_start(oi + 1) if oi + 1 < len(module.orders) and module.orders[oi + 1] < 254
                                            else played.duration())
                                at += (next_row - at) * (cell.param & 15) / module.speed
                            if ch in held:
                                start, pitch = held.pop(ch)
                                intervals.append((start, at, ch, pitch))
                            if cell.note < 120:
                                attacks.append((at, ch, cell.note))
                                held[ch] = (at, cell.note)
            for ch, (start, pitch) in held.items():
                intervals.append((start, played.duration(), ch, pitch))
            parents = api.compile_song(self.path)[1].score_projection.channel_parents
            performed = []
            for e in plan['events']:
                if e['type'] != 'note_on': continue
                layers = e.get('layers', [dict(pitch=e['pitch'], velocity=e['velocity'])])
                channels = [ch for ch, parent in parents.items() if parent == e['ch']][:len(layers)-1] + [e['ch']]
                performed.extend(dict(e, ch=ch, **layer) for ch, layer in zip(channels, layers))
            expected = [(e['frame'] / plan['sample_rate'], e['ch'], e['pitch']) for e in performed]
            self.assertEqual(len(attacks), len(expected))
            for actual, wanted in zip(sorted(attacks), sorted(expected)):
                self.assertEqual(actual[1:], wanted[1:])
                self.assertAlmostEqual(actual[0], wanted[0], delta=tolerance)
            self.assertAlmostEqual(played.duration(), plan['duration']['frames'] / plan['sample_rate'], delta=tolerance)
            releases = {e['id']: e['frame'] / plan['sample_rate'] for e in plan['events'] if e['type'] == 'note_off'}
            expected_intervals = [(e['frame'] / plan['sample_rate'], releases[e['id']], e['ch'], e['pitch'])
                                 for e in performed]
            self.assertEqual(len(intervals), len(expected_intervals))
            for actual, wanted in zip(sorted(intervals), sorted(expected_intervals)):
                self.assertEqual(actual[2:], wanted[2:])
                self.assertAlmostEqual(actual[0], wanted[0], delta=tolerance)
                self.assertAlmostEqual(actual[1], wanted[1], delta=tolerance +
                                       (60 / song['module']['tempo'] / 960 if pulse_release else 0))
        self.assertEqual((self.path.read_bytes(), st.song, len(st.history)), before)
        return st, data

    def test_repeat_endings_and_counts_match_native_performed_timing(self):
        from tests.test_tablature_page import TestTablaturePage
        cases = [([{}, {'repeat_close': 2}, {}, {}], [0, 1, 0, 1, 0, 1, 2, 3]),
                 ([{'repeat_open': True}, {'endings': [1], 'repeat_close': 1}, {'endings': [2]}, {}],
                  [0, 1, 0, 2, 3]),
                 ([{'repeat_open': True}, {'endings': [1], 'repeat_close': 2},
                   {'endings': [2], 'repeat_close': 2}, {'endings': [3]}], [0, 1, 0, 2, 0, 3])]
        for configs, expected in cases:
            with self.subTest(configs=configs):
                song = TestTablaturePage.four_bar_song()
                song['samples'][1]['file'] = 'tone.wav'
                for measure, config in zip(song['score']['measures'], configs):
                    measure.update(config)
                st, data = self.assert_repeat_it(song)
                self.assertEqual([v['source_order'] for v in st.mod.native_score['plan']['occurrences']], expected)
                cells, rows, _ = it_cells(data)
                self.assertEqual(rows, 48 * len(expected))
                self.assertEqual({v for r, ch, n, v, *_ in cells if n is not None and n < 120}, {48})

    def test_repeat_ties_raw_cells_and_tempo_reset(self):
        song = native_it_song()
        song['score']['measures'][0]['repeat_open'] = True
        song['score']['measures'][1]['repeat_close'] = 1
        song['patterns']['b']['data'] = '00: ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... ... | ... .. ... T53\n'
        st, data = self.assert_repeat_it(song)
        cells, _, _ = it_cells(data)
        self.assertEqual(len([c for c in cells if c[2] is not None and c[2] < 120]), 12)  # tie attacks only once per pass
        self.assertIn((96, 5, None, None, 24, 0x40), cells)  # the repeat retained raw X40
        self.assertTrue(any(r == 96 and fx == 20 and param == 120 for r, ch, n, v, fx, param in cells))
        self.assertNotIn(48, [r for r, ch, n, *_ in cells if ch == 0 and n is not None and n < 120])

    def test_repeat_preserves_raw_tracker_notes_and_releases(self):
        song = native_it_song()
        blank = '... .. ... ... | ' * 5
        rows = [blank + '... .. ... ...'] * 48
        rows[0], rows[12] = blank + 'C-3 01 v40 X40', blank + '=== .. ... ...'
        song['patterns']['a']['data'] = '\n'.join(rows) + '\n'
        song['score']['measures'][1]['repeat_close'] = 1
        st, data = self.assert_repeat_it(song, raw_channels=(5,))
        cells = it_cells(data)[0]
        self.assertEqual([(r, n, v, fx, p) for r, ch, n, v, fx, p in cells if ch == 5],
                         [(0, 36, 40, 24, 64), (12, NOTE_OFF, None, 0, 0),
                          (96, 36, 40, 24, 64), (108, NOTE_OFF, None, 0, 0)])

    def test_repeat_fragments_and_shared_authored_pattern_are_disposable(self):
        song = native_it_song()
        song['score']['ties'] = []
        song['orders'] = ['a', 'a']
        song['score']['patterns'].pop('b')
        song['patterns'].pop('b')
        song['score']['measures'] = [dict(id=f'm{i}', meter=[2, 4],
            **{'from': dict(occurrence=oid, at=[start, 1]), 'to': dict(occurrence=oid, at=[start + 2, 1])})
            for i, (oid, start) in enumerate([('first', 0), ('first', 2), ('second', 0), ('second', 2)])]
        song['score']['measures'][1]['repeat_close'] = 1
        st, data = self.assert_repeat_it(song)
        self.assertEqual(st.song['orders'], ['a', 'a'])
        self.assertEqual(it_cells(data)[1], 144)

    def test_repeat_capacity_and_unmatched_tie_refuse_without_output_replacement(self):
        from vulturetracker import export
        song = native_it_song()
        # The first measure is skipped, but its tied continuation is still reached.
        song['score']['measures'][0].update(repeat_close=1, endings=[2])
        st = self.open(song)
        target = self.path.parent / 'keep.it'
        target.write_bytes(b'previous export')
        with self.assertRaisesRegex(SongError, 'unmatched performed tie'):
            api.build(self.path, target)
        self.assertEqual(target.read_bytes(), b'previous export')
        from tests.test_tablature import TestNativeRepeats
        from vulturetracker import tablature
        for configs, message in [([{'repeat_open': True}, {}, {'repeat_close': 100}], '255 played orders'),
                                 ([{'repeat_open': True}, {}, {}, {'repeat_close': 62}, {}, {}, {}], '254 played fragment')]:
            candidate, raw = TestNativeRepeats().fixture(configs)
            before = copy.deepcopy((candidate, raw))
            with self.assertRaisesRegex(ValueError, message):
                tablature.project_score(candidate, raw)
            self.assertEqual((candidate, raw), before)

    def test_percussion_mixed_keymap_voices_repeats_and_tracker_content(self):
        from vulturetracker.itreader import read_it
        song = native_percussion_it_song()
        song['score']['measures'][1]['repeat_close'] = 1
        st, data = self.assert_repeat_it(song)
        module, _ = read_it(data)
        self.assertEqual(module.instruments[1].keymap[36], (60, 2))
        self.assertEqual(module.instruments[1].keymap[42], (62, 3))
        self.assertEqual(module.instruments[2].keymap[100], (48, 3))
        cells, rows, seconds = it_cells(data)
        drums = [(r, ch, n, v) for r, ch, n, v, *_ in cells if ch in (2, 3, 4) and n is not None and n < 120]
        expected = [(0, 2, 36, 32), (0, 3, 42, 36), (0, 4, 100, 48), (24, 2, 1, 20), (60, 2, 38, 0)]
        self.assertEqual(drums, expected + [(r + 96, ch, n, v) for r, ch, n, v in expected])
        self.assertEqual(module.patterns[0].rows[0][4].instrument, 3)
        self.assertIn((96, 5, None, None, 24, 64), cells)
        self.assertEqual(rows, 192)
        self.assertAlmostEqual(seconds, 8.0, delta=0.01)

    def test_percussion_render_keymap_pitch_velocity_one_shot_and_release_match_native(self):
        from tests.test_tablature import beat, note
        from tests.test_pipeline import sine as tone, left, rms, zero_crossing_freq
        from vulturetracker.openmpt import LoadedModule
        song = native_percussion_it_song()
        song['score']['ties'] = []
        song['samples'][2].update(file='short.wav')
        song['samples'][3].update(file='loop.wav', loop=dict(start=0))
        for instrument in (2, 3):
            song['instruments'][instrument]['volume_envelope'] = dict(nodes=[[0, 64], [1, 64], [3, 0]], sustain=1)
        for pattern, keys in [('a', [36, 42]), ('b', [1, 100])]:
            song['score']['patterns'][pattern]['beats'] = [
                beat(f'd{i}{pattern}', [i * 2, 1], [dict(note(f'n{i}{pattern}', key, 1, key),
                    instrument=3 if key == 100 else 2, velocity=64 if key == 1 else 127)], track='drums')
                for i, key in enumerate(keys)]
        self.open(song, {'tone.wav': tone(220), 'short.wav': tone(441, seconds=0.15), 'loop.wav': tone(882)})
        prepared = api.prepare_playback(self.path)
        data = api.compile_song(self.path)[0]
        rendered = []
        for backing, plan in [(prepared['backing_it'], prepared['plan']), (data, None)]:
            with LoadedModule(backing, 44100, 1, plan=plan) as module:
                rendered.append(left(module.render(rate=44100, oversample=1, max_seconds=4)))
        native, standalone = rendered
        def window(samples, start, stop):
            return samples[round(start * 44100):round(stop * 44100)]
        # Actual sample and mapped pitch, independently measured from the reopened module with no score plan.
        for onset, frequency in [(0, 441), (1, 882 * 2 ** (2 / 12)), (2, 441), (3, 441)]:
            for samples in rendered:
                self.assertAlmostEqual(zero_crossing_freq(window(samples, onset + .03, onset + .13)), frequency, delta=15)
            self.assertAlmostEqual(rms(window(standalone, onset + .03, onset + .13)) /
                                   rms(window(native, onset + .03, onset + .13)), 1, delta=.04)
        for samples in rendered:
            # Natural one-shot expiry, and loop/envelope key-off after the quarter-note duration (.5 s).
            self.assertLess(rms(window(samples, .3, .45)), 1)
            self.assertGreater(rms(window(samples, 1.3, 1.45)), 100)
            self.assertLess(rms(window(samples, 1.7, 1.9)), 1)
            self.assertLess(rms(window(samples, 3.7, 3.9)), 1)
            self.assertAlmostEqual(rms(window(samples, 2.03, 2.13)) / rms(window(samples, .03, .13)), .5, delta=.03)

    def test_percussion_sample_mode_keys_and_unsupported_mapping_are_atomic(self):
        song = native_percussion_it_song()
        song.pop('instruments')  # Instrument numbers now directly name samples, exactly as native playback does.
        st = self.open(song)
        self.assertFalse(st.error, st.error)
        cells = it_cells(api.compile_song(self.path)[0])[0]
        self.assertIn((0, 2, 36, 32, 0, 0), cells)
        target = self.path.parent / 'keep.it'
        target.write_bytes(b'old export')
        base = native_percussion_it_song()
        variants = []
        unmapped = copy.deepcopy(base)
        unmapped['instruments'][2]['keymap'] = [dict(notes='F#3', sample=3, play_note='C-5')]
        variants.append((unmapped, 'no mapped sample'))
        inherited = copy.deepcopy(base)
        inherited['score']['tracks']['drums']['instrument'] = 0
        variants.append((inherited, 'instrument: expected integer'))
        collision = copy.deepcopy(base)
        collision['score']['patterns']['a']['beats'][-2]['notes'][0].update(string=1, channel=2)
        variants.append((collision, 'overlapping notes'))
        for key in (0, 101):
            invalid = copy.deepcopy(base)
            invalid['score']['patterns']['a']['beats'][-1]['notes'][0].update(pitch=key, fret=key)
            variants.append((invalid, 'percussion key'))
        for candidate, message in variants:
            before = copy.deepcopy(candidate)
            with self.subTest(message=message), self.assertRaisesRegex(SongError, message):
                api.build(candidate, target, self.path.parent)
            self.assertEqual(target.read_bytes(), b'old export')
            self.assertEqual(candidate, before)

    def test_repetition_rates_delays_keymaps_and_independent_render(self):
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        from vulturetracker.itreader import read_it
        waves = {'tone.wav': tone(441), 'upper.wav': tone(882)}
        for kind, rates in [('trill', (4,8,16,32)), ('tremolo_picking', (8,16,32))]:
            for value in rates:
                song = native_repetition_it_song()
                note = song['score']['patterns']['a']['beats'][0]['notes'][0]
                note.pop('trill')
                note[kind] = dict(value=value, **({'fret':2} if kind == 'trill' else {}))
                with self.subTest(kind=kind, value=value):
                    self.assert_repeat_it(song, raw_channels=(5,), waves=waves, pulse_release=True)
        boundary = native_repetition_it_song()
        boundary['orders'] = ['a']
        boundary['score']['order_ids'] = ['first']
        boundary['score']['measures'] = boundary['score']['measures'][:1]
        self.assert_repeat_it(boundary,raw_channels=(5,),waves=waves,pulse_release=True)
        song = native_repetition_it_song()
        self.open(song, waves)
        data, original, warnings = api.compile_song(self.path)
        self.assertTrue(any('IT repetition:' in w for w in warnings))
        cells, _, _ = it_cells(data)
        self.assertIn((13,0,64,48,19,0xD1), cells)  # second picking pulse is halfway through row 13
        self.assertIn((3,0,66,24,0,0), cells)       # alternate key selects the quieter mapped sample
        readback, _ = read_it(data)
        self.assertEqual(readback.instruments[0].keymap, original.instruments[0].keymap)
        self.assertEqual(readback.instruments[0].volume_envelope, original.instruments[0].volume_envelope)
        for rate in (48000,44100):
            pair = api.prepare_playback(self.path, sample_rate=rate)
            renders = []
            for backing, plan in [(pair['backing_it'],pair['plan']), (data,None)]:
                with LoadedModule(backing,rate,1,plan=plan) as module:
                    renders.append(module.render(rate=rate,oversample=1,max_seconds=2.2))
            metrics = repetition_render_metrics(*renders,rate,pair['plan'])
            print(f'IT repetition {rate}: {metrics}')
            self.assertEqual(len(metrics['attacks']),14)
            for attack, event in zip(metrics['attacks'], [e for e in pair['plan']['events'] if e['type']=='note_on']):
                self.assertLessEqual(abs(attack['shift_frames']), math.ceil(event['frame']/rate*48)+2)
                self.assertLess(attack['settled_rms_error'], .025)
                self.assertLess(abs(attack['level_ratio']-1), .015)
                self.assertLess(abs(attack['pitch_cents'][0]-attack['pitch_cents'][1]), .5)
                self.assertAlmostEqual(attack['pitch_cents'][1], 200 if event['pitch']==66 else 0, delta=.5)
            # The intended late keyoff adds <=1 TG tick; IT audio tick floors accumulate independently.
            self.assertLessEqual(abs(metrics['last_audible_frames'][1]-metrics['last_audible_frames'][0]),
                                 math.ceil(rate/1920)+100)

    def test_repetition_ties_endings_dotted_gates_and_raw_data(self):
        from tests.test_pipeline import sine as tone
        from tests.test_tablature import beat, note
        song = native_it_song()
        song['module']['tempo'] = 160
        song['samples'][1]['loop'] = dict(start=0,end=22000)
        song['instruments'] = {1: dict(sample=1, volume_envelope=dict(nodes=[[0,64],[1,64],[3,0]],sustain=1))}
        a, b = (song['score']['patterns'][p]['beats'] for p in ('a','b'))
        a[0]['notes'][0].update(trill=dict(fret=2,value=32), ghost=True, staccato=True)
        a[0]['notes'].append(dict(note('chord',59,2,0), velocity=95, tremolo_picking=dict(value=16)))
        a[1]['notes'][0].update(tremolo_picking=dict(value=8), accent=True, palm_mute=True)
        a[2]['notes'][0].update(trill=dict(fret=3,value=16), heavy_accent=True, staccato=True)
        a[3]['notes'][0].update(trill=dict(fret=2,value=16))  # crosses into b under the head identity
        b[1]['notes'][0].update(pitch=60,string=2,fret=1,velocity=95, tremolo_picking=dict(value=16), let_ring=True)
        b[2]['written'] = dict(value=4,dots=1)  # dotted note leaves room for a final shortened pulse
        b[2]['notes'][0].update(trill=dict(fret=2,value=4))
        song['patterns']['b']['data'] = '\n'.join(f'{r:02}: ' + '... .. ... ... | '*5 +
            ('C-3 01 v40 ...' if r==0 else '=== .. ... ...' if r==24 else '... .. ... ...') for r in range(48))
        song['score']['measures'][1]['repeat_close'] = 1
        song['patterns']['a']['data'] = '\n'.join(f'{r:02}: ' + '... .. ... ... | '*5 +
            ('... .. ... X40' if r==0 else '... .. ... T80' if r==24 else '... .. ... ...') for r in range(48))
        st, data = self.assert_repeat_it(song, raw_channels=(5,), waves={'tone.wav':tone(441)}, pulse_release=True)
        cells, _, _ = it_cells(data)
        self.assertTrue(any(48 <= row < 60 and ch==0 and pitch is not None and pitch<120 for row,ch,pitch,*_ in cells))
        self.assertIn((48,5,36,40,0,0),cells)
        # First/second endings reuse the same native traversal and pulse projection.
        from tests.test_tablature_page import TestTablaturePage
        endings = TestTablaturePage.four_bar_song()
        endings['samples'][1]['file'] = 'tone.wav'
        for pattern in endings['score']['patterns'].values():
            pattern['beats'][0]['notes'][0]['trill'] = dict(fret=3,value=16)
        endings['score']['measures'][0]['repeat_open'] = True
        endings['score']['measures'][1].update(endings=[1],repeat_close=1)
        endings['score']['measures'][2]['endings'] = [2]
        self.assert_repeat_it(endings,pulse_release=True)

    def test_repetition_refusals_are_atomic_and_final_gap_is_specific(self):
        from tests.test_pipeline import sine as tone
        base = native_repetition_it_song()
        self.open(base, {'tone.wav':tone(441),'upper.wav':tone(882)})
        target = self.path.parent/'keep.it'
        target.write_bytes(b'previous module')
        cases = []
        for value in (64,):
            song = copy.deepcopy(base)
            song['score']['patterns']['a']['beats'][0]['notes'][0]['trill']['value'] = value
            cases.append((song,'attack.*IT tick grid'))
        song = copy.deepcopy(base)
        song['module']['tempo'] = 100
        song['score']['patterns']['a']['beats'][0]['notes'][0]['palm_mute'] = True
        cases.append((song,'release.*IT tick grid'))  # 100-BPM gate plus one TG tick is still off-grid
        for key, value in [('nna','continue'),('dct','note'),('volume_envelope',dict(nodes=[[0,64],[2,0]],carry=True))]:
            song = copy.deepcopy(base)
            song['instruments'][1][key] = value
            cases.append((song,'cut NNA'))
        song = copy.deepcopy(base)
        song['instruments'][1]['keymap'] = [dict(notes='E-5',sample=1)]
        cases.append((song,'no mapped sample'))
        song = copy.deepcopy(base)
        song['score']['patterns']['a']['beats'][0]['notes'][0].update(let_ring=True)
        cases.append((song,'share an IT cell|overlap'))
        for flag in ('dead','hammer'):
            song = copy.deepcopy(base)
            song['score']['patterns']['a']['beats'][0]['notes'][0][flag] = True
            cases.append((song,'repetition conflicts'))
        for song, reason in cases:
            before = copy.deepcopy(song)
            with self.subTest(reason=reason), self.assertRaisesRegex(SongError,reason):
                api.build(song,target,self.path.parent)
            self.assertEqual(song,before)
            self.assertEqual(target.read_bytes(),b'previous module')
        from vulturetracker import tablature
        original_plan = tablature._playback_plan
        def off_grid_release(*args, **kwargs):
            plan = original_plan(*args, **kwargs)
            middle = next(e for e in plan['events'] if e['type']=='note_off' and e['id']=='first/trill/pulse/1')
            end = Fraction(*middle['at'])-Fraction(1,960)
            middle['at'] = [end.numerator,end.denominator]
            return plan
        with patch('vulturetracker.tablature._playback_plan', side_effect=off_grid_release), self.assertRaisesRegex(SongError,'release.*IT tick grid'):
            api.compile_song(base,self.path.parent)
        self.assertEqual(target.read_bytes(),b'previous module')

    def test_whammy_chord_untouched_string_ties_repeats_and_sample_ownership(self):
        import numpy as np
        from tests.test_tablature import beat, note
        from tests.test_pipeline import sine as tone
        from vulturetracker.openmpt import LoadedModule
        from vulturetracker.itreader import read_it
        from vulturetracker.measure import patch_it
        song = native_it_song()
        curve = lambda value: dict(points=[dict(position=0, value=0), dict(position=6, value=value), dict(position=12, value=0)])
        song['samples'] = {1: dict(file='tone.wav', loop=dict(start=0, end=22000)),
                           2: dict(file='upper.wav', loop=dict(start=0, end=22000))}
        song['instruments'] = {i: dict(keymap=[dict(notes='C-0..B-9', sample=i, play_note='C-5' if i == 1 else 'C-4')],
            volume_envelope=dict(nodes=[[0, 64], [1, 64], [3, 0]], sustain=1),
            pitch_envelope=dict(nodes=[[0, 0], [8, 2], [16, 0]])) for i in (1, 2)}
        beats = song['score']['patterns']['a']['beats']
        beats[0]['notes'][0].update(tremolo_bar=curve(-1), staccato=True, ghost=True)
        beats[0]['notes'].append(dict(note('other-bar', 59, 2, 0), velocity=95, instrument=2, tremolo_bar=curve(2)))
        beats.append(beat('untouched', [0, 1], [dict(note('untouched', 55, 3, 0), velocity=95)], voice=1))
        beats[3]['notes'][0]['tremolo_bar'] = curve(-2)  # tied across the bar; played again after repeat close
        song['score']['measures'][1]['repeat_close'] = 1
        blanks = '... .. ... ... | ' * 5
        raw = {0: '... .. ... X40', 12: 'C-3 01 v40 ...', 24: '=== .. ... ...'}
        song['patterns']['a']['data'] = '\n'.join(f'{r:02}: {blanks}{raw.get(r, "... .. ... ...")}' for r in range(48))
        self.open(song, {'tone.wav': tone(441), 'upper.wav': tone(882)})
        before = self.path.read_bytes(), copy.deepcopy(self.st.song), len(self.st.history)
        data = api.compile_song(self.path)[0]
        cells, rows, _ = it_cells(data)
        self.assertEqual(rows, 192)
        self.assertIn((6, 0, NOTE_OFF, None, 6, 243), cells)  # final return and keyoff share the row
        self.assertFalse(any(ch == 2 and fx in (5, 6) for _, ch, _, _, fx, _ in cells))
        module, _ = read_it(data)
        original = api.prepare_playback(self.path, sample_rate=48000)['module']
        self.assertEqual([i.keymap for i in module.instruments], [i.keymap for i in original.instruments])
        for actual, expected in zip(module.instruments, original.instruments):
            self.assertEqual(actual.volume_envelope, expected.volume_envelope)
            self.assertEqual(actual.pitch_envelope, expected.pitch_envelope)
        self.assertIn((12, 5, 36, 40, 0, 0), cells)
        self.assertIn((24, 5, NOTE_OFF, None, 0, 0), cells)
        for rate in (48000, 44100):
            pair = api.prepare_playback(self.path, sample_rate=rate)
            for channel in (0, 1, 2):
                values = []
                for backing, plan in [(pair['backing_it'], pair['plan']), (data, None)]:
                    isolated = patch_it(backing, [c for c in range(6) if c != channel])
                    with LoadedModule(isolated, rate, 1, plan=plan) as played:
                        x = np.frombuffer(played.render(rate=rate, oversample=1, max_seconds=.4), np.int16)[::2].astype(float)
                    i = np.flatnonzero((x[:-1] < 0) & (x[1:] >= 0))
                    times = (i - x[i] / (x[i+1] - x[i])) / rate
                    select = (times[1:] > .18) & (times[1:] < .23)
                    values.append(float(np.mean(1200 * np.log2(1 / np.diff(times)[select] / 441))))
                self.assertLess(abs(values[0] - values[1]), .5 if channel == 2 else 38.5, (rate, channel, values))
                print(f'whammy isolated ch{channel} {rate}: native/IT cents {values}')
        self.assertEqual((self.path.read_bytes(), self.st.song, len(self.st.history)), before)

    def test_whammy_unsafe_curves_ownership_and_effects_refuse_atomically(self):
        from tests.test_pipeline import sine as tone
        base = native_whammy_it_song()
        self.open(base, {'tone.wav': tone(441)})
        target = self.path.parent / 'keep.it'
        target.write_bytes(b'previous module')
        cases = []
        for points, message in [([(0, -12)], 'fine-portamento'),
                                ([(0, 0), (1, -2), (2, 0)], 'endpoint|37.5-cent'),
                                ([(0, 0), (6, -2), (9, -2)], 'fine-portamento')]:
            song = copy.deepcopy(base)
            song['score']['patterns']['a']['beats'] = song['score']['patterns']['a']['beats'][:1]
            song['score']['patterns']['a']['beats'][0]['notes'][0]['tremolo_bar']['points'] = [dict(position=p, value=v) for p,v in points]
            cases.append((song, message))
        for field, value in [('nna', 'continue'), ('dct', 'note'),
                             ('volume_envelope', dict(nodes=[[0,64],[2,0]], carry=True))]:
            song = copy.deepcopy(base)
            song['instruments'][1][field] = value
            cases.append((song, 'cut NNA'))
        conflict = copy.deepcopy(base)
        conflict['patterns']['a']['data'] = '\n'.join(f'{r:02}: ... .. ... ' + ('X40' if r == 4 else '...') for r in range(48))
        cases.append((conflict, 'existing tracker effect'))
        for song, message in cases:
            before = copy.deepcopy(song)
            with self.subTest(message=message), self.assertRaisesRegex(SongError, message):
                api.build(song, target, self.path.parent)
            self.assertEqual(target.read_bytes(), b'previous module')
            self.assertEqual(song, before)

    def test_whammy_independent_render_negative_positive_mixed_and_continuity(self):
        from vulturetracker.openmpt import LoadedModule
        from tests.test_pipeline import sine as tone
        song = native_whammy_it_song()
        self.open(song, {'tone.wav': tone(441)})
        data, _, warnings = api.compile_song(self.path)
        self.assertTrue(any('IT pitch:' in w for w in warnings))
        for rate in (48000, 44100):
            pair = api.prepare_playback(self.path, sample_rate=rate)
            renders = []
            for backing, plan in [(pair['backing_it'], pair['plan']), (data, None)]:
                with LoadedModule(backing, rate, 1, plan=plan) as module:
                    renders.append(module.render(rate=rate, oversample=1, max_seconds=2.1))
            metrics = pitch_render_metrics(*renders, rate, whammy=True, plan=pair['plan'])
            print(f'IT whammy {rate}: {metrics}')
            for name in ('dive', 'raise', 'mixed'):
                self.assertLessEqual(metrics[name]['cents'], 38.5, metrics)
                self.assertLessEqual(metrics[name]['milliseconds'], 1000 / 48 + 1000 / 390 + 72000 / rate, metrics)
            # A cycle straddling a native step can average either pitch; 75c detects the old >500c loop defect.
            # This continuity guard is separate from the unchanged 37.5c compiler trajectory admission bound.
            self.assertLess(max(metrics['cycle_error_cents']), 75, metrics)
            for name, expected in [('bar_low', -206.25), ('bar_high', 206.25), ('mixed_low', -93.75),
                                   ('mixed_high', 93.75), ('plain', 0)]:
                self.assertLess(abs(metrics[name][1] - expected), .5, metrics)

    def test_pitch_probe_loop_seam_is_not_an_unintended_pitch_jump(self):
        from vulturetracker.openmpt import LoadedModule
        from tests.test_pipeline import sine as tone
        song = native_pitch_it_song()
        self.open(song, {'tone.wav': tone(441)})
        minima = []
        for half_cycle in (True, False):
            candidate = copy.deepcopy(song)
            if half_cycle:
                candidate['samples'][1]['loop'].pop('end')
            pair = api.prepare_playback(candidate, self.path.parent, sample_rate=48000)
            with LoadedModule(pair['backing_it'], 48000, 1, plan=pair['plan']) as module:
                pcm = module.render(rate=48000, oversample=1, max_seconds=2.1)
            minima.append(pitch_render_metrics(pcm, pcm, 48000)['minimum_cycle_cents'][0])
        self.assertLess(minima[0], -500)  # reproduces the bad probe's spurious cycle, not a native bend step
        self.assertGreater(minima[1], -1)
        print('pitch probe original/corrected minimum cycle cents:', minima)

    def test_pitch_rounded_reset_cannot_detune_a_later_attack_or_tail(self):
        from vulturetracker.tablature import _project_pitch_controls
        from vulturetracker.model import Pattern, Cell
        rec = dict(pitch_technique=True)
        plan = dict(occurrences=[dict(id='first')], duration=dict(quarters=[4, 1]), events=[
            dict(type='note_on', id='head', note='head', occurrence='first', at=[0, 1], ch=0, instrument=1, pitch=64),
            dict(type='note_off', id='head', at=[1, 8]),
            dict(type='pitch', id='head', at=[1, 16], bend_value=65),
            dict(type='pitch', id='head', at=[1, 8], bend_value=64),
            dict(type='note_on', id='next', note='next', occurrence='first', at=[1, 6], ch=0, instrument=1, pitch=64),
            dict(type='note_off', id='next', at=[1, 1])])
        projection = SimpleNamespace(patterns=[Pattern('a', [[Cell()] for _ in range(48)])], raw_patterns=[], diagnostics=[])
        def run():
            return _project_pitch_controls({}, plan, projection, {('a', 'head'): rec, ('a', 'next'): dict(pitch_technique=False)},
                ['a'], {'a': 0}, [0], 2, lambda *a: None, None)
        with self.assertRaisesRegex(ValueError, 'lands on another attack'):
            run()
        plan['events'] = plan['events'][:4]  # a held instrument release tail, no successor resetting its period
        plan['events'][2]['bend_value'] = 67
        with self.assertRaisesRegex(ValueError, '37.5-cent trajectory bound'):
            run()
        plan['events'][2]['bend_value'] = 65
        run()  # bounded one-step tail reset is retained, with a quantization warning
        self.assertTrue(projection.diagnostics)

    def test_pitch_ties_voices_repeats_raw_cells_and_instruments(self):
        from vulturetracker.itreader import read_it
        song = native_technique_it_song()
        a, b = (song['score']['patterns'][p]['beats'] for p in ('a', 'b'))
        a[0]['notes'][0].pop('staccato')
        a[0]['notes'][0]['vibrato'] = True
        a[3]['notes'][0].pop('staccato')
        a[3]['notes'][0]['vibrato'] = True  # follows the tied head through the repeat traversal
        from tests.test_tablature import note
        a[0]['notes'].append(dict(note('second-string', 59, 2, 0), velocity=95, vibrato=True))
        song['instruments'][1]['pitch_envelope'] = dict(nodes=[[0, 0], [8, 2], [16, 0]])
        blanks = '... .. ... ... | ' * 5
        raw = {0: '... .. ... X40', 12: 'C-3 01 v40 ...', 24: '=== .. ... ...'}
        song['patterns']['a']['data'] = '\n'.join(f'{r:02}: {blanks}{raw.get(r, "... .. ... ...")}' for r in range(48))
        st, data = self.assert_repeat_it(song, raw_channels=(5,))
        module, _ = read_it(data)
        self.assertEqual([i.keymap for i in module.instruments], [i.keymap for i in api.compile_song(self.path)[1].instruments])
        self.assertEqual(module.instruments[0].volume_envelope, api.compile_song(self.path)[1].instruments[0].volume_envelope)
        self.assertEqual(module.instruments[0].pitch_envelope.nodes, [(0, 0), (8, 2), (16, 0)])
        self.assertIn((4, 0, None, None, 6, 0xf3), it_cells(data)[0])
        self.assertIn((4, 1, None, None, 6, 0xf3), it_cells(data)[0])

    def test_pitch_refusals_keep_existing_output_and_authored_data(self):
        from tests.test_tablature import beat, note
        base = native_pitch_it_song()
        self.open(base)
        target = self.path.parent / 'keep.it'
        target.write_bytes(b'previous module')
        cases = []
        for field, value, message in [('linear_slides', False, 'require linear_slides')]:
            candidate = copy.deepcopy(base)
            candidate['module'][field] = value
            cases.append((candidate, message))
        for field, value in [('nna', 'continue'), ('dct', 'note'),
                             ('pitch_envelope', dict(nodes=[[0, 0], [1, 2]], carry=True))]:
            candidate = copy.deepcopy(base)
            candidate['instruments'][1][field] = value
            cases.append((candidate, 'cut NNA'))
        jump = copy.deepcopy(base)
        jump['score']['patterns']['a']['beats'][0]['notes'][0]['bend']['points'] = [dict(position=0, value=4)]
        cases.append((jump, 'exceeds one IT fine'))
        conflict = copy.deepcopy(base)
        conflict['patterns']['a']['data'] = '\n'.join(f'{r:02}: ... .. ... ' + ('X40' if r == 4 else '...') for r in range(48))
        cases.append((conflict, 'existing tracker effect'))
        raw_pitch = copy.deepcopy(base)
        raw_pitch['patterns']['a']['data'] = '\n'.join(f'{r:02}: ... .. ... ' + ('H01' if r == 2 else '...') for r in range(48))
        cases.append((raw_pitch, 'shared mixer semantics'))
        for song, message in cases:
            before = copy.deepcopy(song)
            with self.subTest(message=message), self.assertRaisesRegex(SongError, message):
                api.build(song, target, self.path.parent)
            self.assertEqual(target.read_bytes(), b'previous module')
            self.assertEqual(song, before)

    def test_slide_without_immediate_target_keeps_plain_it_pitch_and_gate(self):
        from tests.test_pipeline import sine as tone
        for rest in (False, True):
            song = native_pitch_it_song()
            beats = song['score']['patterns']['a']['beats']
            if rest:
                target = beats[-1]
                target['notes'] = []
            else:
                beats.pop()
            before = copy.deepcopy(song)
            self.open(song, {'tone.wav': tone(441)})
            written = self.path.read_bytes()
            data, _, _ = api.compile_song(self.path)
            plain = copy.deepcopy(song)
            for b in plain['score']['patterns']['a']['beats']:
                for n in b['notes']:
                    n.pop('slide', None)
            reference, _, _ = api.compile_song(plain, self.path.parent)
            self.assertEqual(data, reference)
            self.assertEqual(it_cells(data), it_cells(reference))
            self.assertEqual(self.path.read_bytes(), written)
            self.assertEqual(song, before)

    def test_pitch_exact_vibrato_and_down_bend_endpoints(self):
        from vulturetracker.openmpt import LoadedModule
        from tests.test_pipeline import sine as tone
        import numpy as np
        for flag in ('vibrato', 'bend', 'envelope'):
            song = native_pitch_it_song()
            beats = song['score']['patterns']['a']['beats']
            beats[0]['notes'][0].pop('bend')
            if flag == 'envelope':
                song['instruments'][1]['pitch_envelope'] = dict(nodes=[[0, 0], [8, 2], [16, 0]])
            beats[0]['notes'][0]['vibrato' if flag == 'envelope' else flag] = (True if flag != 'bend' else
                dict(points=[dict(position=0, value=2), dict(position=12, value=0)]))
            beats[3]['at'] = [1, 1]
            song['score']['patterns']['a']['beats'] = [beats[0], beats[3]]
            self.open(song, {'tone.wav': tone(441)})
            data, _, warnings = api.compile_song(self.path)
            if flag == 'vibrato':
                self.assertFalse(any('IT pitch:' in w for w in warnings), warnings)
            for rate in (48000, 44100):
                pair = api.prepare_playback(self.path, sample_rate=rate)
                curves = []
                for backing, plan in [(pair['backing_it'], pair['plan']), (data, None)]:
                    with LoadedModule(backing, rate, 1, plan=plan) as module:
                        x = np.frombuffer(module.render(rate=rate, oversample=1, max_seconds=1), np.int16)[::2].astype(float)
                    i = np.flatnonzero((x[:-1] < 0) & (x[1:] >= 0))
                    t = (i - x[i] / (x[i+1]-x[i])) / rate
                    cents = 1200 * np.log2(1 / np.diff(t) / 441)
                    curves.append([float(np.mean(cents[(t[1:] > a) & (t[1:] < a + .025)]))
                                   for a in (.03, .12, .22, .32, .42, .53)])
                error = max(abs(a-b) for a,b in zip(*curves))
                self.assertLess(error, 38.5)
                if flag == 'bend':
                    self.assertLess(abs(curves[1][0] - 93.75), .5)
                    self.assertLess(abs(curves[1][-1]), .5)
                print(f'IT {flag} {rate}: measured pitch windows {curves}; max error {error:.4f} cents')

    def test_pitch_standalone_render_curves_and_visible_export_warning(self):
        from vulturetracker.openmpt import LoadedModule
        from tests.test_pipeline import sine as tone
        from vulturetracker.export import prepare
        song = native_pitch_it_song()
        st = self.open(song, {'tone.wav': tone(441)})
        before, history = self.path.read_bytes(), len(st.history)
        data, mod, warnings = api.compile_song(self.path)
        self.assertTrue(any('IT pitch:' in w for w in warnings), warnings)
        job = prepare(st, dict(fmt='it', name='pitch'))
        self.assertTrue(any('IT pitch:' in w for w in job['snapshot']['warnings']), job)
        for rate in (48000, 44100):
            pair = api.prepare_playback(self.path, sample_rate=rate)
            renders = []
            for backing, plan in [(pair['backing_it'], pair['plan']), (data, None)]:
                with LoadedModule(backing, rate, 1, plan=plan) as played:
                    renders.append(played.render(rate=rate, oversample=1, max_seconds=2))
            metrics = pitch_render_metrics(*renders, rate)
            print(f'IT pitch {rate}: {metrics}')
            for name in ('bend', 'vibrato', 'slide'):
                self.assertLessEqual(metrics[name]['cents'], 38.5, (rate, name, metrics))
                # Half a 41.667-ms row + one carrier cycle for independent crossing detection,
                # plus accumulated tick rounding through the 1.5-second curve sequence.
                self.assertLessEqual(metrics[name]['milliseconds'], 1000 / 48 + 1000 / 441 + 72 * 1000 / rate)
            self.assertGreater(min(metrics['minimum_cycle_cents']), -1, metrics)
            self.assertLess(abs(metrics['bend_peak'][1] - 206.25), .5, metrics)
            self.assertLess(abs(metrics['plain'][1]), .5, metrics)
            self.assertLess(abs(metrics['vibrato_depth'][1] - 18.75), .5, metrics)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(st.history), history)

    def test_techniques_mixed_voices_ties_repeats_and_raw_cells(self):
        song = native_technique_it_song()
        # Native precedence uses dead before palm mute and staccato; preserve residual tracker attacks too.
        song['score']['patterns']['a']['beats'][2]['notes'][0].update(palm_mute=True, staccato=True)
        blanks = '... .. ... ... | ' * 5
        raw = {0: '... .. ... X40', 12: 'C-3 01 v40 ...', 24: '=== .. ... ...'}
        song['patterns']['a']['data'] = '\n'.join(f'{r:02}: {blanks}{raw.get(r, "... .. ... ...")}' for r in range(48))
        st, data = self.assert_repeat_it(song, raw_channels=(5,))
        cells, rows, _ = it_cells(data)
        self.assertIn((0, 0, 64, 40, 0, 0), cells)  # ghost 95 -> 79 -> v40
        self.assertIn((12, 1, 62, 20, 0, 0), cells)  # accent 64 -> 80, explicit v32
        self.assertIn((72, 0, 64, 35, 0, 0), cells)  # previous hammer 95 -> 70 -> v35
        for row, channel in [(6, 0), (14, 1), (25, 1), (48, 0), (2, 3), (1, 4)]:
            self.assertIn((row, channel, NOTE_OFF, None, 0, 0), cells)
        self.assertIn((0, 5, None, None, 24, 64), cells)
        self.assertIn((12, 5, 36, 40, 0, 0), cells)
        self.assertIn((24, 5, NOTE_OFF, None, 0, 0), cells)
        self.assertEqual(rows, 192)

    def test_technique_renders_match_native_without_a_plan(self):
        from tests.test_pipeline import sine as tone, left, rms
        from vulturetracker.openmpt import LoadedModule
        from tests.test_tablature import beat, note
        for flag, tempo in [('ghost', 120), ('accent', 120), ('heavy_accent', 120), ('hammer', 120),
                            ('staccato', 120), ('palm_mute', 120), ('dead', 160), ('let_ring', 120)]:
            with self.subTest(technique=flag):
                song = native_it_song()
                song['module']['tempo'] = tempo
                song['score']['ties'] = []
                song['instruments'] = {1: dict(sample=1, volume_envelope=dict(nodes=[[0, 64], [1, 64], [3, 0]], sustain=1))}
                song['samples'][1]['loop'] = dict(start=0)
                song['score']['patterns']['a']['beats'] = [
                    beat('head', [0, 1], [dict(note('head', 64, 1, 0), velocity=95, **{flag: True})]),
                    beat('other', [1, 1], [dict(note('other', 59, 2, 0), velocity=0, let_ring=flag == 'let_ring')]),
                    beat('next', [2, 1], [dict(note('next', 64, 1, 0), velocity=95, let_ring=flag == 'let_ring')])]
                song['score']['patterns']['b']['beats'] = []
                self.open(song, {'tone.wav': tone(441)})
                bundle = api.prepare_playback(self.path, sample_rate=48000)
                data = api.compile_song(self.path)[0]
                signals = []
                for backing, plan in [(bundle['backing_it'], bundle['plan']), (data, None)]:
                    with LoadedModule(backing, 48000, 1, plan=plan) as module:
                        signals.append(left(module.render(rate=48000, oversample=1, max_seconds=3)))
                native, standalone = signals
                # Sample-aligned tick rounding can shift phase slightly; compare short-window energy throughout
                # attacks, sustains and envelope releases, not just the internal event plan.
                peak = max(rms(native[i:i + 480]) for i in range(0, len(native) - 480, 480))
                for i in range(0, min(len(native), len(standalone)) - 480, 480):
                    self.assertLess(abs(rms(native[i:i + 480]) - rms(standalone[i:i + 480])) / peak, .06,
                                    (flag, i / 48000))
                if flag == 'palm_mute':
                    self.assertIn((1, 0, NOTE_OFF, None, 19, 0xD1), it_cells(data)[0])

    def test_technique_release_at_44100_bounds_real_render_tail_by_tick_rounding(self):
        from tests.test_pipeline import sine as tone, left
        from tests.test_tablature import beat, note
        from vulturetracker.openmpt import LoadedModule
        for flag, tempo in [('staccato', 120), ('palm_mute', 120), ('dead', 160), ('let_ring', 120)]:
            with self.subTest(technique=flag):
                song = native_it_song()
                song['module']['tempo'] = tempo
                song['score']['ties'] = []
                song['samples'][1]['loop'] = dict(start=0)
                song['instruments'] = {1: dict(keymap=[dict(notes='C-0..B-9', sample=1, play_note='C-5')],
                    volume_envelope=dict(nodes=[[0, 64], [1, 64], [3, 0]], sustain=1))}
                song['score']['patterns']['a']['beats'] = [
                    beat('head', [0, 1], [dict(note('head', 64, 1, 0), velocity=95, **{flag: True})]),
                    beat('other', [1, 1], [dict(note('other', 59, 2, 0), velocity=0, let_ring=flag == 'let_ring')]),
                    beat('rest', [2, 1], [])]
                song['score']['patterns']['b']['beats'] = []
                self.open(song, {'tone.wav': tone(441)})
                pair = api.prepare_playback(self.path, sample_rate=44100)
                ends = []
                for data, plan in [(pair['backing_it'], pair['plan']), (api.compile_song(self.path)[0], None)]:
                    with LoadedModule(data, 44100, 1, plan=plan) as module:
                        signal = left(module.render(rate=44100, oversample=1, max_seconds=2))
                        ends.append(max(i for i, sample in enumerate(signal) if abs(sample) > 4))
                off = next(e for e in pair['plan']['events'] if e['type'] == 'note_off' and e['note'] == 'head')
                # One sample maximum per rounded IT tick, through the gate and three envelope ticks,
                # plus the known native frame-rounding edge (one sample). No relaxed amplitude threshold.
                bound = int(Fraction(*off['at']) * 24) + 4
                self.assertLessEqual(abs(ends[0] - ends[1]), bound, (flag, ends, bound))
                print(f'44100 {flag}: native/IT last audible frame {ends}; drift {ends[0]-ends[1]}, bound {bound}')

    def test_technique_refusals_are_atomic_and_do_not_quantize(self):
        from tests.test_tablature import beat, note
        base = native_it_song()
        self.open(base)
        target = self.path.parent / 'keep.it'
        target.write_bytes(b'previous module')
        candidates = []
        inherited = copy.deepcopy(base)
        inherited['score']['patterns']['a']['beats'][2]['notes'][0].update(instrument=0, ghost=True)
        candidates.append((inherited, 'need explicit note instruments'))
        shared = copy.deepcopy(base)
        shared['orders'] = ['a', 'a']
        shared['patterns'].pop('b')
        shared['score']['patterns'].pop('b')
        shared['score']['ties'] = []
        shared['score']['patterns']['a']['beats'][-1]['notes'][0]['hammer'] = True
        candidates.append((shared, 'occurrence-dependent technique velocity'))
        off_grid = copy.deepcopy(base)
        off_grid['score']['patterns']['a']['beats'][0]['notes'][0]['dead'] = True  # 1.5 IT ticks
        candidates.append((off_grid, 'IT tick grid'))
        overlap = copy.deepcopy(base)
        overlap['score']['ties'] = []
        overlap['score']['patterns']['a']['beats'] = [
            beat('first', [0, 1], [dict(note('first', 64, 1, 0), let_ring=True)]),
            beat('second', [1, 1], [note('second', 66, 1, 2)])]
        candidates.append((overlap, 'performed technique overlap'))
        for song, message in candidates:
            before = copy.deepcopy(song)
            with self.subTest(message=message), self.assertRaisesRegex(SongError, message):
                api.build(song, target, self.path.parent)
            self.assertEqual(song, before)
            self.assertEqual(target.read_bytes(), b'previous module')

    def test_notation_loss_warnings_reach_export_prepare(self):
        from vulturetracker import export
        song = native_it_song()
        song['score']['measures'][0]['swing'] = 'eighth'
        song['score']['patterns']['a']['beats'][0]['chord'] = dict(name='C', first_fret=0, frets=[0,0,0,0,0,0])
        st = self.open(song)
        snap = export.prepare(st, {'fmt': 'it', 'name': 'swung'})
        self.assertIn('IT notation: chord diagrams omitted',str(snap))
        self.assertFalse((self.path.parent / 'swung.it').exists())


if __name__ == '__main__':
    unittest.main()
