"""Score projection to Impulse Tracker patterns, samples, and control streams."""
import copy
import math
from bisect import bisect_left, bisect_right
from fractions import Fraction
from .model import Cell, Pattern, NOTE_OFF, NOTE_CUT

from .score_schema import (
    Projection, _has_repeats, _int, _fraction, _pair, TempoClock, duration_quarters, _track,
    is_percussion, _resolved_notes, _cohort_key, _cohort_strokes, validate_score, _check_beat_span,
    _IT_PITCH, _IT_REPETITION, _IT_TECHNIQUES, _validate_measure_timeline, _score_timeline, _beat
)
from .score_plan import (
    _repeat_visits, _repeat_backing, _repeat_timeline, playback_plan, _call_playback_plan
)


def sampled_timing_projection(song, module, default_volume):
    """Export-only escape for sub-tick timing: sample bounded, silent-ended passages.

    Strict document validation/editing never calls this. Keep normal notes outside
    each affected string's passage, and use the native renderer for its complete
    voice history (including release tails and note replacement ramps).
    """
    import numpy as np
    from dataclasses import replace
    from .model import Channel, Instrument, Sample, Pattern
    from .itwriter import write_it
    from .openmpt import LoadedModule

    rate = 88200
    if _has_repeats(song) or len(set(song['orders'])) != len(song['orders']):
        raise ValueError('IT sampled timing needs unique, unrepeated orders')
    if module.plugins:
        raise ValueError('IT sampled timing cannot separate routed/master plugins')
    plan = playback_plan(song, module.patterns, rate)
    attacks = [e for e in plan['events'] if e['type'] == 'note_on']
    offs = {e['id']: e for e in plan['events'] if e['type'] == 'note_off'}
    final_pulses = {}
    for e in attacks:
        if 'pulse' in e:
            final_pulses[e['source_id']] = max(final_pulses.get(e['source_id'], (-1, '')), (e['pulse'], e['id']))
    final_ids = {identity for _, identity in final_pulses.values()}
    inexact = {e['id'] for e in plan['events'] if (Fraction(*e['at']) * 24).denominator != 1 and not (
        e['type'] == 'note_off' and e['id'] in final_ids and
        (Fraction(*e['at']) * 24 + Fraction(1, 40)).denominator == 1)}
    affected = [e for e in attacks if e['id'] in inexact]
    if not affected:
        raise ValueError('IT sampled timing found no sub-tick events; original cell conflict remains unsupported')
    channels = sorted({e['ch'] for e in affected})
    if len(module.samples) + len(channels) > 99 or module.instruments is not None and len(module.instruments) + len(channels) > 99:
        raise ValueError('IT sampled timing needs free sample/instrument slots (maximum 99)')
    duration = Fraction(*plan['duration']['quarters'])
    if plan['duration']['frames'] > rate * 600:
        raise ValueError('IT sampled timing is limited to ten-minute arrangements; split the song')
    clock = TempoClock(module.tempo, plan.get('tempos'))
    step = Fraction(module.speed, 24)
    anchors = [row * step for row in range(int(duration / step) + 1)]
    frames = [round(clock.seconds_at(q) * rate) for q in anchors]
    patterns = {p.name: i for i, p in enumerate(module.patterns)}
    blank = [Pattern(p.name, [[Cell(effect=c.effect, param=c.param) if c.effect == 20 and c.param >= 32
                              else Cell() for c in row] for row in p.rows]) for p in module.patterns]
    # A one-channel backing retains global tempo commands from every source lane.
    backing = [Pattern(p.name, [[next((c for c in row if c.effect == 20), Cell())] for row in p.rows]) for p in blank]
    rendered, sampled_ids, sampled_keys = [], set(), set()
    for channel in channels:
        notes = [e for e in attacks if e['ch'] == channel]
        for e in notes:
            default_volume(e['instrument'], e['pitch'], require_harmonic=True)
            if e['instrument_inherited']:
                raise ValueError('IT sampled timing requires explicit instruments')
            ins = module.instruments[e['instrument'] - 1] if module.instruments is not None else None
            number = ins.keymap[e['pitch']][1] if ins else e['instrument']
            if len(module.samples[number - 1].data) != 1:
                raise ValueError('IT sampled timing needs mono source samples to preserve channel pan')
        if any(p.lanes or any(not c.is_empty() and not (c.effect == 20 and c.param >= 32 and
                c.note is None and not c.instrument and c.volcmd is None)
                for row in p.rows for c in [row[channel]]) for p in module.patterns):
            raise ValueError('IT sampled timing cannot replace raw notes, mix controls or automation on the affected lane')
        local = copy.deepcopy(plan)
        local['events'] = [dict(e, ch=0) for e in local['events'] if e['ch'] == channel]
        neutral = replace(module, channels=[Channel()], patterns=backing, global_volume=128,
                          mix_volume=128, separation=128, score_projection=None, native_score=None)
        with LoadedModule(write_it(neutral), rate, 1, plan=local) as player:
            pcm = np.frombuffer(player.render(rate, oversample=1, floats=True), '<f4').reshape(-1, 2).sum(axis=1)
        if not np.isfinite(pcm).all() or np.max(np.abs(pcm), initial=0) >= 1:
            raise ValueError('IT sampled timing would clip; reduce the source sample/instrument gain')
        spans = [(Fraction(*e['at']), Fraction(*offs[e['id']]['at'])) for e in notes]
        # Do not cut through a written pulse/tie source when the performed voice is momentarily silent.
        spans += [(Fraction(*p['at']), Fraction(*p['end']))
                  for p in plan['positions'] if p['ch'] == channel]
        def quiet(index):
            q, f = anchors[index], frames[index]
            window = pcm[max(0, f - rate // 100):min(len(pcm), f + rate // 100)]
            return (len(window) >= rate // 100 and np.max(np.abs(window), initial=0) == 0
                    and not any(a < q < b for a, b in spans))
        ranges = []
        for event in (e for e in affected if e['ch'] == channel):
            first, last = Fraction(*event['at']), Fraction(*offs[event['id']]['at'])
            begin = next((i for i in range(bisect_left(anchors, first)-1, -1, -1) if quiet(i)), None)
            end = next((i for i in range(bisect_right(anchors, last), len(anchors)) if quiet(i)), None)
            if begin is None or end is None:
                raise ValueError('IT sampled timing needs silent row boundaries around the affected passage')
            if ranges and begin <= ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
            else:
                ranges.append((begin, end))
        for begin, end in ranges:
            a, b = anchors[begin], anchors[end]
            sampled_ids.update(e['id'] for e in notes if a <= Fraction(*e['at']) < b)
            sampled_keys.update((p['pattern'], p['note']) for p in plan['positions']
                                if p['ch'] == channel and a <= Fraction(*p['at']) < b)
            rendered.append((channel, a, b, np.rint(pcm[frames[begin]:frames[end]] * 32768).astype(np.int16)))
    if len(module.samples) + len(rendered) > 99 or module.instruments is not None and len(module.instruments) + len(rendered) > 99:
        raise ValueError('IT sampled timing needs free sample/instrument slots (maximum 99)')
    filtered = dict(plan, events=[e for e in plan['events'] if e['id'] not in sampled_ids], _sampled_notes=sampled_keys)
    projection = project_score(song, module.patterns, default_volume, _plan=filtered)
    # No samples/instruments are installed until all guards and normal-note projection pass.
    samples, instruments = list(module.samples), None if module.instruments is None else list(module.instruments)
    for ch, a, b, pcm in rendered:
        occurrence = next(o for o in plan['occurrences'] if Fraction(*o['at']) <= a < Fraction(*o['at']) + Fraction(*o['duration']))
        pindex = patterns[occurrence['pattern']]
        factor = len(projection.patterns[pindex].rows) // len(module.patterns[pindex].rows)
        row = int((a - Fraction(*occurrence['at'])) / step) * factor
        cell = projection.patterns[pindex].rows[row][ch]
        if cell.note is not None or cell.instrument or cell.volcmd is not None:
            raise ValueError('IT sampled timing overlaps an existing cell at its silent boundary')
        label = f'Timed ch{ch+1} {a}-{b}'
        samples.append(Sample(name=label[:25], data=[pcm], c5_speed=rate, rate=rate))
        if instruments is not None:
            instruments.append(Instrument(name=label[:25], keymap=[(60, len(samples))] * 120))
        cell.note, cell.instrument, cell.volcmd = 60, len(instruments) if instruments is not None else len(samples), 64
        projection.diagnostics.append(f'IT timing: channel {ch+1}, quarters {a} to {b} rendered into a sample to preserve '
                                      'sub-tick attacks, gates and release tails. Other passages remain tracker notes; '
                                      'the native source keeps every editable note.')
    module.samples, module.instruments = samples, instruments
    module.message += '\n' + '\n'.join(d for d in projection.diagnostics if d.startswith('IT timing:'))
    return projection

def project_score(song, raw_patterns, default_volume=None, *, _plan=None):
    """Try the authored rows first, then subdivide only exact IT-cell collisions."""
    try:
        return _project_score(song, raw_patterns, default_volume, _plan=_plan)
    except ValueError as error:
        if _has_repeats(song):
            raise  # The expanded traversal retries its own exact cells.
        message = str(error)
        if not any(reason in message for reason in (
                'attacks share an IT cell', 'conflicting note at', 'conflicting effect at',
                'delayed technique release would delay', 'note delay beyond SDf',
                'row quantization loses a pitch', 'row-quantized pitch exceeds')):
            raise
        plan = _plan or _call_playback_plan(song, raw_patterns)
        speed = song.get('module', {}).get('speed', 6)
        finer = 1 if ('row quantization loses a pitch' in message or 'row-quantized pitch exceeds' in message) else speed
        final_pulses = {}
        for event in plan['events']:
            if event['type'] == 'note_on' and 'pulse' in event:
                final_pulses[event['source_id']] = max(final_pulses.get(event['source_id'], (-1, '')),
                                                      (event['pulse'], event['id']))
        final_pulse_ids = {identity for _, identity in final_pulses.values()}
        for event in plan['events']:
            if event['type'] in ('note_on', 'note_off'):
                ticks = Fraction(*event['at']) * 24
                if (event['type'] == 'note_off' and event['id'] in final_pulse_ids and
                        ticks.denominator != 1 and (ticks + Fraction(1, 40)).denominator == 1):
                    ticks += Fraction(1, 40)  # Same documented final-pulse tail as the release projector.
                if ticks.denominator != 1:
                    raise error
                finer = math.gcd(finer, int(ticks))
        if finer == speed:
            raise
        factor = speed // finer
        # Tick duration stays unchanged: envelopes, sample pitch and absolute
        # tempo retain their clock. Per-row slides/delays/automation do not.
        for pattern in raw_patterns:
            if len(pattern.rows) * factor > 1024:
                raise ValueError(f'{error}; {pattern.name}: exact IT timing needs more than 1024 rows; split the pattern') from error
            if pattern.lanes or any(
                    cell.effect and not (cell.effect == 20 and cell.param >= 32 or cell.effect == 24)
                    or cell.volcmd is not None and cell.volcmd > 64
                    for row in pattern.rows for cell in row):
                raise ValueError(f'{error}; {pattern.name}: exact IT row subdivision cannot preserve raw tick/row effects or automation') from error
        expanded = copy.deepcopy(song)
        expanded.setdefault('module', {})['speed'] = finer
        patterns = copy.deepcopy(raw_patterns)
        for pattern in patterns:
            pattern.rows = [new for row in pattern.rows for new in
                            [row] + [[Cell() for _ in row] for _ in range(factor - 1)]]
            expanded['patterns'][pattern.name]['rows'] = len(pattern.rows)
            spec = expanded['score']['patterns'].get(pattern.name)
            if spec is not None:
                spec['row_step'] = _pair(Fraction(finer, 24))
        result = _project_score(expanded, patterns, default_volume, _plan=plan)
        for pattern in result.patterns:
            slot = next((cell for cell in pattern.rows[0] if not cell.effect and not cell.param), None)
            if slot is None:
                raise ValueError(f'{pattern.name}: exact IT row subdivision needs a free row-zero effect slot') from error
            slot.effect, slot.param = 1, finer
        result.diagnostics.append(f'IT notation: exact rhythm uses {factor} export rows per authored row; '
                                  'tempo, tick duration and source patterns are unchanged.')
        return result

def _project_score(song, raw_patterns, default_volume=None, *, _plan=None):
    """Return fresh patterns and JSON-safe links; never mutate cached compiler cells.

    The standalone IT conversion. An authored velocity scales the attack's volume as native playback does (gain
    velocity/127): the volume column gets round(base * velocity / 127), half up, where base is the note's own volume or
    `default_volume(instrument, pitch)`, the default volume of the sample IT plays (64 when not given). A note whose
    release falls on the end of the song needs no note-off: the module ends there."""
    projection = Projection(copy.deepcopy(raw_patterns), raw_patterns)
    if 'score' not in song:
        return projection
    validate_score(song)
    score = song['score']
    if any(track.get('lyrics', {}).get('text') for track in score['tracks'].values()):
        projection.diagnostics.append('IT notation: lyrics omitted; lyrics do not synthesize vocals. The source score retains them.')
    if any(b.get('chord') is not None for p in score['patterns'].values() for b in p['beats']):
        projection.diagnostics.append('IT notation: chord diagrams omitted; diagrams do not generate notes. Existing chord notes and source diagrams are retained.')
    if _has_repeats(song):
        result = _project_repeated_score(song, raw_patterns, default_volume)
        result.diagnostics = list(dict.fromkeys(projection.diagnostics + result.diagnostics))
        return result
    has_swing = any(m.get('swing', 'none') != 'none' for m in score.get('measures', []))
    markings = [k for k in ('tapping', 'slapping', 'popping') if any(
        n.get(k) for p in score['patterns'].values() for b in p['beats'] for n in b['notes'])]
    if markings:
        projection.diagnostics.append('IT notation: ' + ', '.join(markings) +
            ' markings omitted; these markings do not change native playback. The source score retains them.')
    names = {p.name: i for i, p in enumerate(raw_patterns)}
    orders = [str(o) for o in song.get('orders', [])]
    if any(o not in names for o in orders):
        raise ValueError('score projection: skip/end order markers are not supported yet')
    speed = _int(song.get('module', {}).get('speed', 6), 1, 255, 'module.speed')
    for p in raw_patterns:
        for row in p.rows:
            for cell in row:
                if cell.effect in (1, 2, 3) or cell.effect == 19 and cell.param >> 4 in (6, 11, 14):
                    raise ValueError(f'{p.name}: raw speed/jump/loop/row-delay commands need an exact timing map')
    records = {}
    for name, spec in score['patterns'].items():
        if name not in names:
            raise ValueError(f'{name}: compiled pattern is missing')
        step = _fraction(spec['row_step'], f'{name} row_step', True)
        if step != Fraction(speed, 24):
            raise ValueError(f'{name}: row_step must equal module.speed/24; regridding is unsupported')
        pindex, pattern = names[name], projection.patterns[names[name]]
        voice_spans = {}
        cohorts = _cohort_strokes(spec['beats'])
        for beat in spec['beats']:
            at, duration = _fraction(beat['at'], 'beat at'), duration_quarters(beat['written'])
            start, end = at / step, (at + duration) / step
            subrow = bool(beat['notes']) and (start.denominator != 1 or end.denominator != 1)
            if subrow and ((at * 24).denominator != 1 or ((at + duration) * 24).denominator != 1):
                raise ValueError(f"beat {beat['id']}: exact timing {at}+{duration} is not representable on row_step {step}")
            _check_beat_span(beat, start, end, len(pattern.rows), voice_spans)
            # Cell coverage is conservative; at/duration retain exact musical time.
            # Silent rests need no IT cells; sounding subrow timing uses the existing SDx path.
            start, end = math.floor(start), math.ceil(end)
            base = dict(pattern=pindex, pattern_name=name, beat=beat['id'], track=beat['track'],
                        voice=beat.get('voice', 0), row=start, end_row=end, at=_pair(at), duration=_pair(duration),
                        stem=beat.get('stem', _track(score, beat).get('stem', 'auto')))
            if 'duration_source' in beat:
                base['duration_source'] = beat['duration_source']
            projection.positions.append(dict(base, kind='beat'))
            for note in _resolved_notes(score, beat):
                rec = dict(base, note=note['id'], ch=note['channel'], pitch=note['pitch'],
                           string=note['string'], fret=note['fret'], kind='note',
                           instrument=note.get('instrument', _track(score, beat)['instrument']))
                if 'volume' in note:
                    rec['volume'] = note['volume']
                if 'velocity' in note:
                    rec['velocity'] = note['velocity']
                rec['pitch_technique'] = any(note.get(k) for k in _IT_PITCH)
                rec['repetition'] = any(note.get(k) for k in _IT_REPETITION)
                rec['grace'] = note.get('grace') is not None
                rec['stroke'] = 'stroke' in cohorts[_cohort_key(beat)]
                rec['swing'] = False  # The performed plan, including source repeat phase, decides eligibility.
                rec['subrow'] = subrow
                records[name, note['id']] = rec
                projection.positions.append(rec)
                if note['string'] is None:
                    projection.diagnostics.append(f"{name}/{note['id']}: pitch {note['pitch']} has no available fingering")
    starts, cursor = [], 0
    for name in orders:
        starts.append(cursor)
        cursor += len(raw_patterns[names[name]].rows)
    occurrences = {oid: i for i, oid in enumerate(score['order_ids'])}
    _validate_measure_timeline(score, {oid: (starts[oi] * Fraction(speed, 24),
        len(raw_patterns[names[orders[oi]]].rows) * Fraction(speed, 24)) for oid, oi in occurrences.items()})
    tied_in, tied_out = set(), set()
    for tie in score.get('ties', []):
        ends = []
        for side in ('from', 'to'):
            endpoint = tie[side]
            oi = occurrences[endpoint['occurrence']]
            rec = records[orders[oi], endpoint['note']]
            ends.append((oi, rec))
        (a, left), (b, right) = ends
        if (starts[a] * Fraction(speed, 24) + Fraction(*left['at']) + Fraction(*left['duration']) !=
                starts[b] * Fraction(speed, 24) + Fraction(*right['at']) or
                left['pitch'] != right['pitch'] or left['ch'] != right['ch'] or
                left['track'] != right['track'] or left['voice'] != right['voice'] or
                left['instrument'] != right['instrument'] or left.get('volume') != right.get('volume')):
            raise ValueError('tie: endpoints must be adjacent, same pitch/channel/voice/instrument')
        tied_out.add((a, left['note']))
        tied_in.add((b, right['note']))
    # A compiled Pattern is shared by every occurrence; context-dependent cells
    # must not be inferred from whichever occurrence happens to come first.
    flags = {}
    for (name, nid), rec in records.items():
        uses = [i for i, n in enumerate(orders) if n == name]
        states = {(i, nid) in tied_in for i in uses}
        releases = {(i, nid) in tied_out for i in uses}
        if len(states) > 1 or len(releases) > 1:
            raise ValueError(f'{name}/{nid}: occurrence-dependent tie; make this pattern unique')
        flags[name, nid] = (True in states, True in releases)

    subrow_patterns = {name for (name, _), rec in records.items() if rec['subrow']}
    if subrow_patterns or has_swing or any(b.get('stroke') is not None or any(n.get(k) for n in b['notes'] for k in _IT_TECHNIQUES)
           for p in score['patterns'].values() for b in p['beats']):
        # The native plan owns TG dynamics, gate precedence, ties and let-ring lookup.
        # Repeated exports supply the original performed plan, retaining repeat-close provenance.
        if any(name not in orders and any(has_swing or name in subrow_patterns or b.get('stroke') is not None or
               any(n.get(k) for n in b['notes'] for k in _IT_TECHNIQUES) for b in spec['beats'])
               for name, spec in score['patterns'].items()):
            raise ValueError('unplayed pattern has techniques without a performed context; include it in orders')
        _plan = _plan or _call_playback_plan(song, raw_patterns)
        for position in _plan['positions']:
            if position.get('swing'):
                records[orders[occurrences[position['occurrence']]], position['note']]['swing'] = True
        velocities = {}
        for event in _plan['events']:
            if event['type'] == 'note_on' and event.get('role') != 'grace':
                if event['instrument_inherited']:
                    raise ValueError('standalone techniques need explicit note instruments; inherited volume state is unsupported')
                key = orders[occurrences[event['occurrence']]], event['note']
                velocities.setdefault(key, set()).add(event['velocity'])
        for key, values in velocities.items():
            if len(values) != 1:
                raise ValueError(f'{key}: occurrence-dependent technique velocity; make this pattern unique')
            value, = values
            if value is not None:
                records[key]['velocity'] = value

    retirements = []
    if _plan is not None and any('layers' in e for e in _plan['events']):
        _plan, raw_patterns, retirements = _project_harmonic_layers(
            _plan, projection, records, flags, orders, occurrences, default_volume)

    def put(pindex, row, ch, attribute, value, rec, role):
        cell = projection.patterns[pindex].rows[row][ch]
        address = (pindex, row, ch, attribute)
        default = None if attribute in ('note', 'volcmd') else 0
        if address in projection.owners or getattr(cell, attribute) != default:
            raise ValueError(f"{rec['pattern_name']}/{rec['note']}: conflicting {attribute} at pattern {pindex} row {row} channel {ch}")
        setattr(cell, attribute, value)
        projection.owners[address] = dict(pattern=rec['pattern_name'], beat=rec['beat'], note=rec['note'], role=role)

    occupied = {}
    for key, rec in records.items():
        p, start, end, ch = rec['pattern'], rec['row'], rec['end_row'], rec['ch']
        spans = occupied.setdefault((p, ch), [])
        exact_start = Fraction(*rec['at'])
        exact_end = exact_start + Fraction(*rec['duration'])
        if any(exact_start < b and a < exact_end for a, b in spans):
            raise ValueError(f"{key}: overlapping notes require independent channels")
        spans.append((exact_start, exact_end))
        for row in range(start, end):
            raw = raw_patterns[p].rows[row][ch]
            if raw.note is not None or raw.instrument:
                raise ValueError(f'{key}: raw note/instrument interrupts score-owned sustain at row {row}')
            if raw.effect == 19 and raw.param >> 4 in (12, 13):
                raise ValueError(f'{key}: raw note cut/delay needs explicit score timing')
        incoming, outgoing = flags[key]
        if _plan is not None and key in _plan.get('_sampled_notes', ()):
            continue  # Export-only rendered passage; source ownership was still validated above.
        drum_volume = None
        if is_percussion(score['tracks'][rec['track']]) and default_volume is not None:
            # Keep the authored drum key: the IT instrument's existing keymap selects sample and playback pitch.
            # Validate every drum attack/continuation, even without an authored velocity.
            drum_volume = default_volume(rec['instrument'], rec['pitch'], require_sample=True)
        if not incoming and not rec['repetition'] and not rec['grace'] and not rec['stroke'] and not rec['swing'] and not rec['subrow']:
            put(p, start, ch, 'note', rec['pitch'], rec, 'attack')
            put(p, start, ch, 'instrument', rec['instrument'], rec, 'attack')
            if 'velocity' in rec:
                base = (rec['volume'] if 'volume' in rec else drum_volume if drum_volume is not None
                        else (default_volume or (lambda *_: 64))(rec['instrument'], rec['pitch']))
                put(p, start, ch, 'volcmd', int(Fraction(base * rec['velocity'], 127) + Fraction(1, 2)), rec, 'attack')
            elif 'volume' in rec:
                put(p, start, ch, 'volcmd', rec['volume'], rec, 'attack')
    if _plan is not None:
        _project_performed_attacks(_plan, projection, records, orders, names, starts, speed, put, default_volume)
        _project_performed_releases(_plan, projection, records, orders, names, starts, speed, put)
        _project_pitch_controls(song, _plan, projection, records, orders, names, starts, speed, put, default_volume)
        _project_layer_retirements(retirements, projection, records, orders, names, starts, occurrences, speed, put)
        _project_fade_controls(_plan, projection, records, orders, names, starts, speed, put, default_volume)
        return projection
    for key, rec in records.items():
        if flags[key][1]:
            continue
        p, row, ch = rec['pattern'], rec['end_row'], rec['ch']
        destinations = {(p, row)}
        if row == len(raw_patterns[p].rows):
            uses = [i for i, name in enumerate(orders) if name == rec['pattern_name']]
            if not uses:
                raise ValueError(f'{key}: release at an unplayed pattern boundary is unsupported; leave a release row')
            destinations = {(names[orders[i + 1]], 0) for i in uses if i + 1 < len(orders)}   # at the song's end, none
        for dp, dr in destinations:
            existing = projection.owners.get((dp, dr, ch, 'note'))
            if existing and existing['role'] == 'attack':
                continue  # The next attack ends this voice without a note-off cell.
            raw_note = raw_patterns[dp].rows[dr][ch].note
            if raw_note is not None and 0 <= raw_note <= 119:
                continue  # A following residual attack is also an explicit boundary.
            if row == len(raw_patterns[p].rows):
                # Only an emitted release must be valid in every destination
                # use. An existing attack already ends the preceding voice.
                # A release at song start has no preceding voice to truncate.
                for oi, name in enumerate(orders):
                    if name == raw_patterns[dp].name and oi > 0 and orders[oi - 1] != rec['pattern_name']:
                        raise ValueError(f'{key}: occurrence-dependent boundary release; make patterns unique')
            put(dp, dr, ch, 'note', NOTE_OFF, rec, 'release')
    return projection

def _project_harmonic_layers(plan, projection, records, flags, orders, occurrences, default_volume):
    """Route the native layer list into fixed export lanes, retaining its last/primary layer on the parent."""
    attacks = {e['id']: e for e in plan['events'] if e['type'] == 'note_on'}
    offs = {e['id']: e['at'] for e in plan['events'] if e['type'] == 'note_off'}
    counts = {}
    for e in attacks.values():
        if 'layers' in e:
            if offs[e['id']] == plan['duration']['quarters']:
                raise ValueError('IT harmonic release at song end needs a following release row')
            if e['instrument_inherited'] or 'pulse' in e:
                raise ValueError('IT harmonics require explicit instruments and independent non-pulse layers')
            counts[e['ch']] = max(counts.get(e['ch'], 0), len(e['layers']) - 1)
    original = len(projection.patterns[0].rows[0])
    if original + sum(counts.values()) > 64:
        raise ValueError('IT harmonic layers exceed the 64-channel limit')
    lanes = {}
    for parent, count in sorted(counts.items()):
        lanes[parent] = list(range(original + len(projection.channel_parents),
                                   original + len(projection.channel_parents) + count))
        projection.channel_parents.update({ch: parent for ch in lanes[parent]})
        # Native group children inherit the parent's state and selected live effects. Do not silently discard it.
        for pattern in projection.raw_patterns:
            for row in pattern.rows:
                cell = row[parent]
                if cell.note is not None or cell.instrument or cell.volcmd is not None or cell.effect not in (0, 20, 22):
                    raise ValueError('IT harmonic parent has raw channel state; move it to an independent channel')
        if default_volume is not None:
            for rec in records.values():
                if rec['ch'] == parent:
                    default_volume(rec['instrument'], rec['pitch'], require_harmonic=True)
    raw = copy.deepcopy(projection.raw_patterns)
    for patterns in (raw, projection.patterns):
        for pattern in patterns:
            for row in pattern.rows:
                row.extend(Cell() for _ in projection.channel_parents)
    layers_by_key = {}
    for position in plan['positions']:
        attack = attacks.get(position['attack_id'])
        if attack is None:
            continue
        key = orders[occurrences[position['occurrence']]], position['note']
        layers = attack.get('layers')
        if key in layers_by_key and layers_by_key[key] != layers:
            raise ValueError('occurrence-dependent harmonic layers; make this pattern unique')
        layers_by_key[key] = layers
    note_ids = {}
    for key, layers in layers_by_key.items():
        if layers is None:
            continue
        source = dict(records[key])
        for index, layer in enumerate(layers):
            primary = index == len(layers) - 1
            nid = source['note'] if primary else source['note'] + f'/it-layer/{index}'
            if not primary and (key[0], nid) in records:
                raise ValueError('IT harmonic generated note identity collides with authored note')
            ch = source['ch'] if primary else lanes[source['ch']][index]
            if default_volume is not None:
                default_volume(source['instrument'], layer['pitch'], require_harmonic=True)
            records[key[0], nid] = dict(source, note=nid, ch=ch, **layer)
            flags[key[0], nid] = flags[key]
            note_ids[key, index] = nid
    events, retirements = [], []
    for event in plan['events']:
        attack = attacks[event['id']]
        layers = attack.get('layers')
        if layers is None:
            events.append(event)
        else:
            key = orders[occurrences[attack['occurrence']]], attack['note']
            for index, layer in enumerate(layers):
                primary = index == len(layers) - 1
                eid = event['id'] if primary else event['id'] + f'/it-layer/{index}'
                if not primary and eid in attacks:
                    raise ValueError('IT harmonic generated attack identity collides with native note')
                e = dict(event, id=eid, note=note_ids[key, index],
                         ch=event['ch'] if primary else lanes[event['ch']][index], **layer)
                e.pop('layers', None)
                if event['type'] == 'gain':
                    e['gains'] = [event['gains'][index]]
                events.append(e)
        if event['type'] == 'note_on' and event['ch'] in lanes:
            # Snd_fx::ConsumeEventGroupNNA retires all siblings at the next parent attack, even after key-off.
            used = len(layers) - 1 if layers else 0
            retirements.extend((event, ch) for ch in lanes[event['ch']][used:])
    return dict(plan, events=events), raw, retirements

def _project_layer_retirements(retirements, projection, records, orders, names, starts, occurrences, speed, put):
    requests = {}
    for attack, ch in retirements:
        ticks = Fraction(*attack['at']) * 24
        if ticks.denominator != 1:
            raise ValueError('IT harmonic retirement is off the IT tick grid')
        absolute, delay = divmod(int(ticks), speed)
        if delay > 15:
            raise ValueError('IT harmonic retirement needs a note delay beyond SDf')
        oi = bisect_right(starts, absolute) - 1
        p, row = names[orders[oi]], absolute - starts[oi]
        requests.setdefault((p, row, ch), []).append((oi, delay, attack))
    for (p, row, ch), values in requests.items():
        if {oi for oi, _, _ in values} != {i for i, name in enumerate(orders) if names[name] == p} or len({d for _, d, _ in values}) != 1:
            raise ValueError('occurrence-dependent harmonic retirement; make this pattern unique')
        oi, delay, attack = values[0]
        rec = records[orders[occurrences[attack['occurrence']]], attack['note']]
        cell = projection.patterns[p].rows[row][ch]
        owner = projection.owners.get((p, row, ch, 'note'))
        if cell.note == NOTE_OFF and owner and owner['role'] == 'release' and not delay and not cell.effect:
            cell.note = NOTE_CUT
        else:
            put(p, row, ch, 'note', NOTE_CUT, rec, 'layer retirement')
            if delay:
                put(p, row, ch, 'effect', 19, rec, 'layer retirement')
                put(p, row, ch, 'param', 0xD0 | delay, rec, 'layer retirement')

def _project_pitch_controls(song, plan, projection, records, orders, names, starts, speed, put, default_volume):
    """Native discrete controls -> IT fine linear slides; bounded row-time quantization, no musical re-interpretation."""
    if not any(r['pitch_technique'] for r in records.values()):
        return
    if not song.get('module', {}).get('linear_slides', True):
        raise ValueError('IT pitch techniques require linear_slides')
    step = Fraction(speed, 24)
    occurrences = {o['id']: i for i, o in enumerate(plan['occurrences'])}
    attacks = {(Fraction(*e['at']), e['ch']) for e in plan['events'] if e['type'] == 'note_on'}
    offs = {e['id']: Fraction(*e['at']) for e in plan['events'] if e['type'] == 'note_off'}
    controls = {}
    for event in plan['events']:
        if event['type'] == 'pitch':
            controls.setdefault(event['id'], []).append(event)
    requests, rounded = {}, False
    for attack in plan['events']:
        if attack['type'] != 'note_on' or attack.get('role') == 'grace':
            continue
        oi = occurrences[attack['occurrence']]
        rec = records[orders[oi], attack['note']]
        if not rec['pitch_technique']:
            continue
        events = controls.get(attack['id'], [])
        if not events:
            source = next(n for n in _beat(song['score'], orders[oi], rec['beat'])['notes'] if n['id'] == rec['note'])
            if source.get('slide'):
                # TG addSlide emits nothing when the immediate next beat has
                # no same-string note (including a rest inserted by Shorter).
                # Retain the written slide; its plain attack needs no IT bend.
                continue
            raise ValueError(f"{attack['id']}: pitch technique has no native target/control events (slide needs a following same-string target)")
        if default_volume is not None:
            default_volume(attack['instrument'], attack['pitch'], require_pitch=True)
        start, end, ch = Fraction(*attack['at']), offs[attack['id']], attack['ch']
        native, quantized = {start: 0}, {start: 0}
        for event in events:
            at, value = Fraction(*event['at']), event['bend_value'] - 64
            if at > end:
                raise ValueError(f"{attack['id']}: pitch controls after key-off need independent voice ownership")
            native[at] = value  # coincident native controls retain their final value, including resets
            row_at = int(at / step + Fraction(1, 2)) * step
            rounded |= row_at != at
            quantized[row_at] = value
        # A new attack resets the channel period. Do not apply the prior voice's final controls to that new note.
        if (end, ch) in attacks or end == Fraction(*plan['duration']['quarters']):
            quantized[end] = 0
        def turns(values):
            distinct = [v for i, v in enumerate(values) if not i or v != values[i - 1]]
            return [v for i, v in enumerate(distinct) if i in (0, len(distinct) - 1)
                    or (v - distinct[i - 1]) * (distinct[i + 1] - v) < 0]
        if turns(list(native.values())) != turns([v for _, v in sorted(quantized.items())]):
            raise ValueError(f"{attack['id']}: row quantization loses a pitch endpoint or turning point")
        # Bound the entire discrete trajectory, including collapsed changes, not just individual rounded points.
        a = b = 0
        for at in sorted(native.keys() | quantized.keys()):
            a, b = native.get(at, a), quantized.get(at, b)
            if abs(a - b) > 2 and not (at >= end and ((end, ch) in attacks or end == Fraction(*plan['duration']['quarters']))):
                raise ValueError(f"{attack['id']}: row-quantized pitch exceeds 37.5-cent trajectory bound")
        previous = 0
        for at, value in sorted(quantized.items()):
            if at >= end and ((end, ch) in attacks or end == Fraction(*plan['duration']['quarters'])):
                continue
            if at != start and (at, ch) in attacks:
                raise ValueError(f"{attack['id']}: rounded pitch control lands on another attack")
            delta = value - previous
            if not delta:
                continue
            # Fine portamento x uses 4*x linear-slide units: one native step (3/16 semitone) is FF3/EF3.
            amount = abs(delta) * 3
            if amount > 15:
                raise ValueError(f"{attack['id']}: pitch step/reset exceeds one IT fine-portamento command")
            absolute_row = int(at / step)
            target = bisect_right(starts, absolute_row) - 1
            p, row = names[orders[target]], absolute_row - starts[target]
            if projection.patterns[p].rows[row][ch].effect or projection.patterns[p].rows[row][ch].param:
                raise ValueError(f"{attack['id']}: pitch control conflicts with an existing tracker effect")
            requests.setdefault((p, row, ch), []).append((target, 6 if delta > 0 else 5, 0xF0 | amount, rec))
            previous = value
    for (p, row, ch), values in requests.items():
        uses = {i for i, name in enumerate(orders) if names[name] == p}
        if {oi for oi, *_ in values} != uses or len({(fx, param) for _, fx, param, _ in values}) != 1:
            raise ValueError('occurrence-dependent pitch controls; make this pattern unique')
        _, effect, param, rec = values[0]
        put(p, row, ch, 'effect', effect, rec, 'pitch')
        put(p, row, ch, 'param', param, rec, 'pitch')
    if rounded:
        projection.diagnostics.append('IT pitch: controls rounded to nearest tracker row (at most half a row); '
                                      'discrete trajectory error at most 37.5 cents, plus IT frequency/tick rounding')

def _project_fade_controls(plan, projection, records, orders, names, starts, speed, put, default_volume):
    """Shared expression -> owned IT volume cells; bound the full normalized gain trajectory."""
    gains = {}
    for e in plan['events']:
        if e['type'] == 'gain':
            gains.setdefault(e['id'], []).append(e)
    if not gains:
        return
    step, end = Fraction(speed, 24), Fraction(*plan['duration']['quarters'])
    occurrences = {o['id']: i for i, o in enumerate(plan['occurrences'])}
    attacks = [e for e in plan['events'] if e['type'] == 'note_on']
    parents = projection.channel_parents
    channels = {e['ch'] for e in attacks if e['id'] in gains}
    for pattern in projection.raw_patterns:
        for row in pattern.rows:
            for ch in channels:
                if ch >= len(row): continue  # Export-only harmonic lanes have no raw content.
                cell = row[ch]
                if cell.volcmd is not None or cell.effect not in (0, 13, 20, 22, 24):
                    raise ValueError('IT fade_in: raw volume/effect ownership on an expression channel is unsupported')
    requests, rounded, worst = {}, False, 0.0
    for attack in attacks:
        controls = gains.get(attack['id'])
        if not controls: continue
        start, ch = Fraction(*attack['at']), attack['ch']
        parent = parents.get(ch, ch)
        successors = [Fraction(*e['at']) for e in attacks
                      if parents.get(e['ch'], e['ch']) == parent and Fraction(*e['at']) > start]
        stop = min(successors, default=end)
        if all(e['expression'] == 127 for e in controls if Fraction(*e['at']) < stop):
            continue  # A neutral, newly struck instrument already resets its own volume.
        if (start / step).denominator != 1:
            raise ValueError('IT fade_in: affected attacks must be row-aligned; delayed volume ownership is unsupported')
        source = occurrences[attack['occurrence']]
        rec = records[orders[source], attack['note']]
        base = (default_volume or (lambda *_args, **_kw: 64))(attack['instrument'], attack['pitch'], require_fade=True)
        base = attack['volume'] if attack['volume'] is not None else base
        native, quantized = {}, {}
        for event in controls:
            at = Fraction(*event['at'])
            if at >= stop: continue  # Next parent attack retires every cut-NNA sibling/tail.
            value = event['gains'][0]
            native[at] = value
            target = int(at / step + Fraction(1, 2)) * step
            if target >= stop:
                target = stop  # Checked against every native interval below, but never written on a successor.
            rounded |= at != target
            quantized[target] = int(base * value + .5)
        if not native: continue
        a, b = native[start], quantized[start]
        for at in sorted(native.keys() | quantized.keys()):
            a, b = native.get(at, a), quantized.get(at, b)
            error = abs(a - b / base) if base else 0
            worst = max(worst, error)
            if error > 1 / 16 + 1e-12:
                raise ValueError('IT fade_in: row/volume quantization exceeds 6.25 percentage-point gain bound')
        if stop == end and base:
            final = next(e['gains'][0] for e in reversed(controls) if Fraction(*e['at']) <= end)
            last = next(v for at, v in reversed(sorted(quantized.items())) if at < end)
            if abs(final - last / base) > 1 / 16:
                raise ValueError('IT fade_in: final release tail needs a following expression row')
        for at, volume in sorted(quantized.items()):
            if at >= stop: continue
            absolute = int(at / step)
            oi = bisect_right(starts, absolute) - 1
            p, row = names[orders[oi]], absolute - starts[oi]
            requests.setdefault((p, row, ch), []).append((oi, volume, rec))
    for (p, row, ch), values in requests.items():
        if {oi for oi, _, _ in values} != {i for i, name in enumerate(orders) if names[name] == p} or len({v for _, v, _ in values}) != 1:
            raise ValueError('IT fade_in: occurrence-dependent expression; make this pattern unique')
        _, value, rec = values[0]
        cell = projection.patterns[p].rows[row][ch]
        if cell.effect == 19 and cell.param >> 4 == 13 and cell.param & 15:
            raise ValueError('IT fade_in: SDx would delay the expression volume on this release/attack row')
        address = (p, row, ch, 'volcmd')
        if address in projection.owners and projection.owners[address]['role'] == 'attack':
            projection.patterns[p].rows[row][ch].volcmd = value
        else:
            put(p, row, ch, 'volcmd', value, rec, 'fade_in')
    projection.diagnostics.append(f'IT fade_in: expression rounded to nearest row (at most half a row) and volume step; '
                                  f'maximum normalized gain error {worst * 100:.3f} percentage points (limit 6.25), '
                                  'plus IT tick and mixer ramp differences')

def _project_performed_attacks(plan, projection, records, orders, names, starts, speed, put, default_volume):
    """Project native pulses/grace/strokes/swing by performed time, retaining head source identity."""
    occurrences = {o['id']: i for i, o in enumerate(plan['occurrences'])}
    requests = {}
    for event in plan['events']:
        if event['type'] != 'note_on':
            continue
        rec = records[orders[occurrences[event['occurrence']]], event['note']]
        if 'pulse' not in event and not rec['grace'] and not rec['stroke'] and not rec['swing'] and not rec.get('subrow'):
            continue
        kind = 'grace' if rec['grace'] else 'repetition' if 'pulse' in event else 'stroke' if rec['stroke'] else 'swing' if rec['swing'] else 'duration'
        ticks = Fraction(*event['at']) * 24
        if ticks.denominator != 1:
            raise ValueError(f"{event['id']}: {kind} attack is not representable on the IT tick grid")
        absolute_row, delay = divmod(int(ticks), speed)
        if delay > 15:
            raise ValueError(f"{event['id']}: {kind} attack needs a note delay beyond SDf")
        target = bisect_right(starts, absolute_row) - 1
        p, row, ch = names[orders[target]], absolute_row - starts[target], event['ch']
        # Reuse the pitch path's explicit sample/keymap and non-carried voice ownership guard.
        extra = {'require_harmonic': True} if ch in projection.channel_parents.values() else {}
        base = default_volume(event['instrument'], event['pitch'], require_pitch=True, **extra) if default_volume else 64
        base = event['volume'] if event['volume'] is not None else base
        volume = base if event['velocity'] is None else int(Fraction(base * event['velocity'], 127) + Fraction(1, 2))
        payload = (delay, event['pitch'], event['instrument'], volume)
        requests.setdefault((p, row, ch), []).append((target, payload, rec))
    for (p, row, ch), values in requests.items():
        uses = {i for i, name in enumerate(orders) if names[name] == p}
        if len({oi for oi, _, _ in values}) != len(values):
            raise ValueError('multiple repetition/grace/stroke/swing attacks share an IT cell; use finer rows')
        if {oi for oi, _, _ in values} != uses or len({payload for _, payload, _ in values}) != 1:
            raise ValueError('occurrence-dependent repetition/grace/stroke/swing attacks; make this pattern unique')
        _, (delay, pitch, instrument, volume), rec = values[0]
        for attribute, value in (('note', pitch), ('instrument', instrument), ('volcmd', volume)):
            put(p, row, ch, attribute, value, rec, 'attack')
        if delay:
            put(p, row, ch, 'effect', 19, rec, 'attack')
            put(p, row, ch, 'param', 0xD0 | delay, rec, 'attack')

def _project_performed_releases(plan, projection, records, orders, names, starts, speed, put):
    """Exact tick keyoffs, except the explicitly warned final TG pulse's one-tick-short tail."""
    step = Fraction(speed, 24)
    occurrences = {o['id']: i for i, o in enumerate(plan['occurrences'])}
    offs = {e['id']: Fraction(*e['at']) for e in plan['events'] if e['type'] == 'note_off'}
    attacks = {(Fraction(*e['at']), e['ch']) for e in plan['events'] if e['type'] == 'note_on'}
    last_pulses = {}
    for event in plan['events']:
        if event['type'] == 'note_on' and 'pulse' in event:
            last_pulses[event['source_id']] = max(last_pulses.get(event['source_id'], (-1, '')),
                                                 (event['pulse'], event['id']))
    spans, requests = {}, {}
    rounded = False
    for event in plan['events']:
        if event['type'] != 'note_on':
            continue
        oi = occurrences[event['occurrence']]
        rec = records[orders[oi], event['note']]
        start, end, ch = Fraction(*event['at']), offs[event['id']], event['ch']
        if 'pulse' not in event and not rec['grace'] and not rec['stroke'] and not rec['swing'] and not rec.get('subrow') and start != (starts[oi] + rec['row']) * step:
            raise ValueError(f"{event['id']}: moved technique attack cannot be preserved by standalone IT")
        if ch in spans and start < spans[ch]:
            raise ValueError(f"{event['id']}: performed technique overlap needs independent IT channels")
        spans[ch] = end
        ticks = end * 24
        if (ticks.denominator != 1 and 'pulse' in event and
                last_pulses[event['source_id']][1] == event['id'] and (ticks + Fraction(1, 40)).denominator == 1):
            end += Fraction(1, 960)
            ticks = end * 24
            rounded = True
        if ticks.denominator != 1:
            raise ValueError(f"{event['id']}: technique release {end} is not representable on the IT tick grid")
        if end == Fraction(*plan['duration']['quarters']):
            continue
        absolute_row, delay = divmod(int(ticks), speed)
        if delay > 15:
            raise ValueError(f"{event['id']}: technique release needs a note delay beyond SDf")
        target_order = bisect_right(starts, absolute_row) - 1
        p, row = names[orders[target_order]], absolute_row - starts[target_order]
        cell = projection.patterns[p].rows[row][ch]
        owner = projection.owners.get((p, row, ch, 'note'))
        if (end, ch) in attacks or not delay and owner is None and cell.note is not None and cell.note < 120:
            continue  # This coincident attack ends the previous note, as in ordinary strict projection.
        requests.setdefault((p, row, ch), []).append((target_order, delay, rec))
    for (p, row, ch), values in requests.items():
        uses = {i for i, name in enumerate(orders) if names[name] == p}
        if {oi for oi, _, _ in values} != uses or len({delay for _, delay, _ in values}) != 1:
            raise ValueError('occurrence-dependent technique release; make this pattern unique')
        _, delay, rec = values[0]
        cell = projection.patterns[p].rows[row][ch]
        if delay and (cell.instrument or cell.volcmd is not None):
            raise ValueError('delayed technique release would delay an existing instrument/volume command')
        put(p, row, ch, 'note', NOTE_OFF, rec, 'release')
        if delay:
            # OpenMPT Snd_fx.cpp: SDx delays NOTE_KEYOFF through the same triggerNote path as notes.
            put(p, row, ch, 'effect', 19, rec, 'release')
            put(p, row, ch, 'param', 0xD0 | delay, rec, 'release')
    if rounded:
        projection.diagnostics.append('IT repetition: final pulse key-off extended by 1/960 quarter to an exact IT tick '
                                      '(62.5/tempo milliseconds); attacks unchanged, plus IT audio-tick rounding')

def _project_repeated_score(song, raw_patterns, default_volume):
    """Strict IT export of the existing performed traversal, without editing the source.

    Each played fragment gets its own tracker pattern: attacks/releases may differ by
    pass (especially ties). The native traversal owns endings, tempo resets and ties.
    """
    source = _score_timeline(song, raw_patterns)
    if source['conflicts']:
        raise ValueError(source['conflicts'][0]['message'])
    visits = _repeat_visits(source)
    if len(visits) > 254:
        raise ValueError('standalone repeat IT exceeds 254 played fragment patterns')
    backing, _ = _repeat_backing(song, raw_patterns, source, visits)
    timeline = _repeat_timeline(source, visits, backing)
    expanded = copy.deepcopy(song)
    score = expanded['score']
    score.update(patterns={}, order_ids=[], ties=[], measures=[])
    expanded.update(patterns={}, orders=[])
    patterns = []
    measure_groups = {}
    originals = {m['id']: m for m in song['score']['measures']}
    for visit in visits:
        name = visit['id']
        pattern = copy.deepcopy(backing[visit['backing_pattern']])
        pattern.name = name
        patterns.append(pattern)
        expanded['patterns'][name] = dict(rows=len(pattern.rows), data='')
        expanded['orders'].append(name)
        score['order_ids'].append(name)
        left, right = Fraction(*visit['source_from']), Fraction(*visit['source_to'])
        spec = song['score']['patterns'].get(visit['source_pattern'], dict(row_step=_pair(source['step']), beats=[]))
        beats = copy.deepcopy([b for b in spec['beats'] if left <= Fraction(*b['at']) < right])
        for beat in beats:
            beat['at'] = _pair(Fraction(*beat['at']) - left)
        score['patterns'][name] = dict(row_step=_pair(source['step']), beats=beats)
        group = measure_groups.setdefault(visit['measure_play_id'], [])
        group.append(visit)
    for identity, group in measure_groups.items():
        measure = copy.deepcopy(originals[group[0]['source_measure']])
        for key in ('repeat_open', 'repeat_close', 'endings'):
            measure.pop(key, None)
        measure.update(id=identity, **{'from': dict(occurrence=group[0]['id'], at=[0, 1]),
            'to': dict(occurrence=group[-1]['id'], at=group[-1]['duration'])})
        score['measures'].append(measure)
    for target, origin in timeline['incoming'].items():
        a, b = timeline['by_id'][origin], timeline['by_id'][target]
        score['ties'].append({'from': dict(occurrence=a['occurrence'], note=a['note']),
                              'to': dict(occurrence=b['occurrence'], note=b['note'])})
    technique_plan = (_call_playback_plan(song, backing, timeline=timeline)
                      if any(m.get('swing', 'none') != 'none' for m in song['score'].get('measures', [])) or
                         any(b.get('stroke') is not None or any(n.get(k) for n in b['notes'] for k in _IT_TECHNIQUES)
                             for p in song['score']['patterns'].values() for b in p['beats']) else None)
    result = project_score(expanded, patterns, default_volume, _plan=technique_plan)
    result.orders = list(range(len(patterns)))
    return result
