"""Score timing resolution, repeat expansion, authoring views, and playback plans."""
import sys
import copy
import struct
from bisect import bisect_left, bisect_right
from dataclasses import field
from fractions import Fraction
from .model import Pattern, NOTE_OFF
from .notation import format_cell

from .score_schema import (
    RepeatProjection, _has_repeats, _guard_repeat_projection, _int, _id, _fraction, _pair,
    TempoClock, _tempo_commands, _raw_tempos, _tempo_fields, validate_score, _score_timeline
)


def _call_playback_plan(*args, **kwargs):
    tab = sys.modules.get("vulturetracker.tablature")
    fn = getattr(tab, "_playback_plan", _playback_plan) if tab is not None else _playback_plan
    return fn(*args, **kwargs)

def _written_ticks(written):
    value = 3840 // written['value']
    dots = written.get('dots', 0)
    value += value // 2 if dots == 1 else 3 * value // 4 if dots == 2 else 0
    enters, times = written.get('tuplet', [1, 1])
    return value * times // enters

def _legacy_duration(head, last, beats):
    written = beats[f"{last['occurrence']}/{last['beat']}"]['written']
    # TG adds the gap between rounded beat starts when extending a tie.
    # Summing each truncated duration loses these compensating ticks.
    return int(last['start'] * 960) - int(head['start'] * 960) + _written_ticks(written)

def _repeat_visits(timeline):
    """TG's single repeat register, including inherited endings (not a stack)."""
    measures = sorted(timeline['measures'], key=lambda item: item[0])
    occurrences = timeline['occurrences']
    covered, source_index, fragments = Fraction(0), 0, []
    for start, end, measure in measures:
        if start != covered:
            raise ValueError('repeats require explicit measures covering the entire arrangement without gaps')
        covered = end
        pieces = []
        while source_index < len(occurrences):
            occurrence = occurrences[source_index]
            origin = Fraction(*occurrence['at'])
            stop = origin + Fraction(*occurrence['duration'])
            if origin >= end:
                break
            left, right = max(start, origin), min(end, stop)
            if any(((point - origin) / timeline['step']).denominator != 1 for point in (left, right)):
                raise ValueError(f"measure {measure['id']}: repeat fragment boundaries must align exactly to backing rows")
            pieces.append(dict(source_occurrence=occurrence['id'], source_order=source_index,
                source_pattern=occurrence['pattern'], source_from=_pair(left - origin),
                source_to=_pair(right - origin), source_at=_pair(left), duration=_pair(right - left)))
            if stop > end:
                break
            source_index += 1
        fragments.append(pieces)
    if not measures or covered != timeline['duration']:
        raise ValueError('repeats require explicit measures covering the entire arrangement without gaps')
    measure_index = 0
    for beat in sorted(timeline['beats'], key=lambda b: b['start']):
        while measure_index < len(measures) and measures[measure_index][1] <= beat['start']:
            measure_index += 1
        if measure_index == len(measures) or beat['end'] > measures[measure_index][1]:
            raise ValueError(f"{beat['id']}: written beat crosses a repeat measure boundary; split and tie explicitly")
    index, last_index, repeat_start, number, alternative = 0, -1, 0, 0, 0
    opened, cursor, steps, visits, measure_plays = True, Fraction(0), 0, [], 0
    while index < len(measures):
        steps += 1
        if steps > 200000:
            raise ValueError('repeat controller exceeds 200000 steps; simplify the arrangement')
        start, end, measure = measures[index]
        if index == 0:
            repeat_start, opened = index, True
        play = True
        if measure.get('repeat_open', False):
            repeat_start, opened = index, True
            if index > last_index:
                number, alternative = 0, 0
        else:
            if alternative == 0:
                alternative = sum(1 << (ending - 1) for ending in measure.get('endings', []))
            # Java int shift distance is modulo 32.
            if opened and alternative > 0 and not alternative & (1 << (number & 31)):
                play = False
                if measure.get('repeat_close', 0) > 0:
                    alternative = 0
        if play:
            if len(visits) + len(fragments[index]) > 255:
                raise ValueError('repeat backing exceeds the qualified 255 played orders')
            measure_plays += 1
            for piece in fragments[index]:
                identity = f"play_{len(visits) + 1}"
                visits.append(dict(piece, id=identity, play_id=identity,
                    measure_play_id=f'measure_play_{measure_plays}', source_measure=measure['id'],
                    at=_pair(cursor + Fraction(*piece['source_at']) - start), **{'pass': number + 1},
                    repeat_close=measure.get('repeat_close', 0)))
            cursor += end - start
            last_index = max(last_index, index)
            close = measure.get('repeat_close', 0)
            if opened and close > 0:
                if number < close or alternative > 0:
                    index = repeat_start - 1
                    number += 1
                else:
                    number, opened = 0, False
                alternative = 0
        index += 1
    if not visits:
        raise ValueError('repeat traversal has no played measures')
    return visits

def _repeat_backing(song, raw_patterns, source, visits):
    """Use one traversal for backing; restore authored entry tempo after jumps."""
    tempo = song.get('module', {}).get('tempo', 125)
    source_clock = TempoClock(tempo, _raw_tempos(source, raw_patterns, tempo))
    patterns, orders = list(raw_patterns), []
    indices = {p.name: i for i, p in enumerate(patterns)}
    variants, current = {}, tempo
    for visit in visits:
        name = visit['source_pattern']
        pattern = raw_patterns[indices[name]]
        at, length = Fraction(*visit['source_at']), Fraction(*visit['duration'])
        target = source_clock.tempo_at(at)
        row0 = int(Fraction(*visit['source_from']) / source['step'])
        row1 = int(Fraction(*visit['source_to']) / source['step'])
        reset = target if current != target and not any(cell.effect == 20 for cell in pattern.rows[row0]) else None
        index = indices[name]
        if row0 != 0 or row1 != len(pattern.rows) or reset is not None:
            key = (name, row0, row1, reset)
            if key not in variants:
                if len(patterns) >= 254:
                    raise ValueError('repeat fragments/tempo reset exceed 254 backing patterns')
                variant = Pattern(name, copy.deepcopy(pattern.rows[row0:row1]),
                    {(row - row0, ch): copy.deepcopy(value) for (row, ch), value in pattern.lanes.items()
                     if row0 <= row < row1})
                suffix = len(patterns)
                variant.name = f'repeat_backing_{suffix}'
                while variant.name in indices:
                    suffix += 1
                    variant.name = f'repeat_backing_{suffix}'
                if reset is not None:
                    slot = next((ch for ch, cell in enumerate(variant.rows[0])
                                 if not cell.effect and not cell.param and
                                 variant.lanes.get((0, ch), (None,))[0] != 'e'), None)
                    if slot is None:
                        raise ValueError(f'{name}: repeat entry tempo reset has no free row-zero effect slot')
                    variant.rows[0][slot].effect, variant.rows[0][slot].param = 20, reset
                variants[key] = len(patterns)
                indices[variant.name] = len(patterns)
                patterns.append(variant)
            index = variants[key]
        visit.update(pattern=patterns[index].name, backing_pattern=index)
        orders.append(index)
        current = source_clock.tempo_at(at + length - source['step'])
    return patterns, orders

def _repeat_timeline(source, visits, patterns):
    """Expand source records once; retain source swing phase and close provenance."""
    source_swings = _swing_timing(source)
    grouped = {o['id']: dict(records=[], beats=[]) for o in source['occurrences']}
    for kind in ('records', 'beats'):
        for record in source[kind]:
            grouped[record['occurrence']][kind].append(record)
    result = dict(step=source['step'], occurrences=visits, measures=[], records=[], beats=[],
                  track_order=source['track_order'],
                  written_overlap_channels=source.get('written_overlap_channels', set()),
                  by_id={}, raw_actions=[], incoming={}, outgoing={}, conflicts=[], swings={})
    pattern_map = {p.name: p for p in patterns}
    for visit in visits:
        origin, source_origin = Fraction(*visit['at']), Fraction(*visit['source_at'])
        shift = origin - source_origin
        oid, played = visit['source_occurrence'], visit['id']
        local_from, local_to = Fraction(*visit['source_from']), Fraction(*visit['source_to'])
        for kind in ('records', 'beats'):
            included = [item for item in grouped[oid][kind] if local_from <= item['local_at'] < local_to]
            if len(result[kind]) + len(included) > (100000 if kind == 'records' else 200000):
                raise ValueError('repeat expansion exceeds note/beat capacity')
            for item in included:
                record = copy.deepcopy(item)
                record.update(id=f"{played}/{item.get('note', item['beat'])}",
                    occurrence=played, pattern=visit['pattern'], start=item['start'] + shift,
                    end=item['end'] + shift, play_id=played, source_occurrence=oid,
                    measure_play_id=visit['measure_play_id'],
                    source_local_at=_pair(item['local_at']), source_row=_pair(item['row']),
                    source_end_row=_pair(item['end_row']),
                    local_at=item['local_at'] - local_from,
                    row=item['row'] - local_from / source['step'],
                    end_row=item['end_row'] - local_from / source['step'],
                    source_order=visit['source_order'], source_measure=visit['source_measure'],
                    source_pattern=visit['source_pattern'], source_beat_id=f"{oid}/{item['beat']}",
                    repeat_close=visit['repeat_close'])
                if kind == 'records':
                    record['source_note_id'] = item['id']
                    result['by_id'][record['id']] = record
                elif item['id'] in source_swings:
                    result['swings'][record['id']] = source_swings[item['id']]
                result[kind].append(record)
        for row_index, row in enumerate(pattern_map[visit['pattern']].rows):
            for ch, cell in enumerate(row):
                if cell.note is not None or cell.instrument:
                    result['raw_actions'].append((origin + row_index * source['step'], ch, cell))
    result['duration'] = Fraction(*visits[-1]['at']) + Fraction(*visits[-1]['duration'])
    previous = {}
    for record in sorted(result['records'], key=lambda r: (r['start'], r['id'])):
        key = (record['track'], record['voice'], record['string'],
               record.get('ch') if record['string'] is None else None)
        if record['source_note_id'] in source['incoming']:
            prior = previous.get(key)
            if (prior is None or prior['source_note_id'] != source['incoming'][record['source_note_id']] or
                    prior['end'] != record['start']):
                raise ValueError(f"{record['id']}: unmatched performed tie continuation; repeat path skips its authored predecessor")
            result['incoming'][record['id']] = prior['id']
            result['outgoing'][prior['id']] = record['id']
        previous[key] = record
    return result

def repeat_projection(song, raw_patterns, sample_rate=44100):
    """Opt-in repeat schedule/backing pair. Never mutate authored orders or cells.

    Linear songs return None. Repeat source requires row-aligned measures. The
    caller must use this backing with this plan, never with authored mod.orders.
    source_view keeps authored ownership; performed note overlays are read-only.
    """
    validate_score(song)
    if not _has_repeats(song):
        return None
    source = _score_timeline(song, raw_patterns)
    if source['conflicts']:
        raise ValueError(source['conflicts'][0]['message'])
    visits = _repeat_visits(source)
    patterns, orders = _repeat_backing(song, raw_patterns, source, visits)
    timeline = _repeat_timeline(source, visits, patterns)
    plan = _call_playback_plan(song, patterns, sample_rate, timeline=timeline)
    plan['repeat_projection'] = 1
    plan['source_occurrences'] = copy.deepcopy(source['occurrences'])
    view = _authoring_view(song, raw_patterns, source_only=True)
    bindings = {}
    visits_by_id = {v['id']: v for v in visits}
    for position in plan['positions']:
        visit = visits_by_id[position['play_id']]
        shift = Fraction(*visit['source_at']) - Fraction(*visit['at'])
        variant = dict(play_id=visit['id'], **{'pass': visit['pass']},
                       attack_id=position['attack_id'], tied_in=position['tied_in'], tied_out=position['tied_out'],
                       sounding_start=_pair(Fraction(*position.get('sounding_start', position['at'])) + shift),
                       sounding_end=_pair(Fraction(*position.get('sounding_end', position['end'])) + shift))
        bindings.setdefault(position['source_note_id'], []).append(variant)
    for position in view['positions']:
        if position['kind'] == 'note':
            variants = bindings.get(position['id'], [])
            position.update(performed_variants=variants, performed_readonly=True, performed_unplayed=not variants,
                performed_ambiguous=len({(tuple(v['sounding_start']), tuple(v['sounding_end']),
                                           v['tied_in'], v['tied_out']) for v in variants}) > 1)
    view['repeat_projection'] = 1
    view['diagnostics'].append('Repeat playback overlays are read-only; authored ownership and orders are unchanged.')
    return RepeatProjection(patterns, orders, plan, view)

def resolve_source_region(plan, region):
    """Inclusive authored (order,row,order,row) -> one inclusive played span.

    Linear plans preserve their existing region contract. A repeat selection may
    contain several visits only if the selected played rows form one continuous
    interval. No min/max over gaps and no second traversal of a truncated score.
    """
    if not plan.get('repeat_projection'):
        return region
    if not isinstance(region, (tuple, list)) or len(region) != 4 or any(type(x) is not int for x in region):
        raise ValueError('source region must be four inclusive integer order/row coordinates')
    a, r0, b, r1 = region
    source = plan['source_occurrences']
    step = Fraction(*plan['row_step'])
    if not 0 <= a <= b < len(source) or (a == b and r0 > r1):
        raise ValueError('source region order bounds are invalid')
    rows_a, rows_b = Fraction(*source[a]['duration']) / step, Fraction(*source[b]['duration']) / step
    if not 0 <= r0 < rows_a or not 0 <= r1 < rows_b:
        raise ValueError('source region row bounds are invalid')
    selected = []
    for index, visit in enumerate(plan['occurrences']):
        order = visit['source_order']
        if a <= order <= b:
            offset = int(Fraction(*visit['source_from']) / step)
            stop = int(Fraction(*visit['source_to']) / step)
            first = max(offset, r0 if order == a else 0)
            last = min(stop - 1, r1 if order == b else stop - 1)
            if first > last:
                continue
            first, last = first - offset, last - offset
            origin = Fraction(*visit['at'])
            selected.append((origin + first * step, origin + (last + 1) * step, index, first, last))
    if not selected:
        raise ValueError('source region is unreachable in the performed repeat traversal')
    if any(left[1] != right[0] for left, right in zip(selected, selected[1:])):
        raise ValueError('source region maps to disjoint played spans; select an explicit performed pass')
    return (selected[0][2], selected[0][3], selected[-1][2], selected[-1][4])

def _slide_controls(length, distance):
    """TG slide steps retain Java float32 operation order and integer tick stride."""
    f32 = lambda value: struct.unpack('f', struct.pack('f', value))[0]
    count = length // 120
    for i in range(1, count + 1):
        stride = length // count
        tone = f32(f32(f32(f32(stride) * f32(i)) * f32(distance)) / f32(length))
        yield stride * i, max(0, min(127, 64 + int(f32(tone * 5.5))))
    yield length, 64

def _pitch_controls(note, ticks, slide=None):
    """Yield (relative TG tick, 7-bit bend value), preserving coincident resets.

    TG's parser uses integer step widths and a 64-neutral bend value. The native
    receiver establishes +/-12 semitones, matching its default MIDI bend range.
    Bend takes precedence over tremolo bar, slide, then vibrato.
    """
    bend = note.get('bend')
    bar = note.get('tremolo_bar')
    if bend and bend['points'] or bar is not None:
        curve, scale = (bend, Fraction(11, 4)) if bend and bend['points'] else (bar, Fraction(11, 2))
        points = curve['points']
        for i, point in enumerate(points):
            at = ticks * point['position'] // 12
            value = max(0, min(127, 64 + int(point['value'] * scale)))
            yield at, value
            if i + 1 < len(points):
                after = points[i + 1]
                target = 64 + int(after['value'] * scale)
                if target != value:
                    width = (ticks * after['position'] // 12 - at) // abs(target - value)
                    direction = 1 if target > value else -1
                    while value != target:
                        value += direction
                        at += width
                        yield at, max(0, min(127, value))
        yield ticks, 64
    elif note.get('slide'):
        if slide is not None:
            yield from _slide_controls(*slide)
    elif note.get('vibrato'):
        at = 0
        while at < ticks:
            at = min(at + 160, ticks)
            yield at, 64
            at = min(at + 160, ticks)
            yield at, 65
        yield ticks, 64

def _performed_velocities(timeline):
    """TG getRealVelocity: previous written same-string/voice hammer, then accent.

    Lookup crosses rests/occurrences and includes tied continuations, although
    only chain heads attack. Missing MIDI velocity never becomes default 95 or
    derives from IT volume. Residual attacks have no authored voice/string.
    """
    previous, unresolved, raw_attacks, result = {}, {}, {}, {}
    for at, ch, cell in timeline['raw_actions']:
        if cell.note is not None and 0 <= cell.note < 120:
            raw_attacks.setdefault(ch, []).append(at)
    for values in raw_attacks.values():
        values.sort()
    for record in sorted(timeline['records'], key=lambda r: (r['start'], r['id'])):
        voice = (record['track'], record['voice'])
        strings = previous.setdefault(voice, {})
        unknown = unresolved.setdefault(voice, {})
        string, at = record['string'], record['start']
        old = strings.get(string)
        if record['id'] not in timeline['incoming']:
            if string is None and any(n.get('hammer') and n['start'] < at for n in strings.values()):
                raise ValueError(f"{record['id']}: hammer predecessor lookup needs resolved string/fret")
            ambiguous = [n for n in unknown.values()
                         if n['ch'] == record['ch'] and n['start'] < at
                         and (old is None or n['start'] > old['start'])]
            hammered = old is not None and old.get('hammer', False)
            if ambiguous and (hammered or any(n.get('hammer') for n in ambiguous)):
                raise ValueError(f"{record['id']}: unresolved string/fret makes hammer predecessor ambiguous")
            if hammered:
                for ch in {old['ch'], record['ch']}:
                    times = raw_attacks.get(ch, [])
                    index = bisect_right(times, old['start'])
                    if index < len(times) and times[index] <= at:
                        raise ValueError(f"{record['id']}: raw attack makes hammer predecessor "
                                         f"{old['id']} ambiguous")
            dynamic = next((k for k in ('ghost', 'accent', 'heavy_accent') if record.get(k)), None)
            if hammered or dynamic:
                value = record['velocity']
                if value is None:
                    reason = f"hammer predecessor {old['id']}" if hammered else dynamic
                    raise ValueError(f"{record['id']}: {reason} requires explicit authored MIDI velocity")
                if hammered:
                    value = max(15, value - 25)
                if dynamic:
                    value = max(15, value + {'ghost': -16, 'accent': 16, 'heavy_accent': 32}[dynamic])
                result[record['id']] = min(127, value)
        # Continuations deliberately replace the previous written note. A hammer
        # on the head does not propagate through an unmarked tied continuation.
        if string is None:
            unknown[(record['ch'], bool(record.get('hammer')))] = record
        else:
            strings[string] = record
    return result

def _harmonic_layers(record, velocity):
    """TG 2.1.0 source order: optional semi fundamental, lower layer, primary.

    Every layer shares the authored gate and pitch controls. Distinct identities
    are needed even when two layers have the same pitch. Missing velocity is not
    TG's default 95: it remains unspecified until the author assigns one.
    """
    if velocity is None:
        raise ValueError(f"{record['id']}: harmonic requires explicit authored MIDI velocity")
    harmonic, original = record['harmonic'], record['pitch']
    frequencies = ((12, 12), (9, 28), (5, 24), (7, 19), (4, 28), (3, 31))
    key, layers = original, []
    if harmonic['type'] == 'natural':
        if record['fret'] is None:
            raise ValueError(f"{record['id']}: natural harmonic needs resolved string/fret")
        for fret, offset in frequencies:
            if record['fret'] % 12 == fret % 12:
                key = original + offset - record['fret']
                break
    else:
        if harmonic['type'] == 'semi':
            layers.append(dict(pitch=original, velocity=max(15, velocity - 48)))
        key = original + frequencies[harmonic.get('data', 0)][1]
    if key - 12 > 0:
        layers.append(dict(pitch=key - 12, velocity=max(15, velocity - 64)))
    layers.append(dict(pitch=max(0, min(127, key)), velocity=velocity))
    if any(not 0 <= layer['pitch'] <= 119 for layer in layers):
        raise ValueError(f"{record['id']}: harmonic layer exceeds native pitch range 0..119")
    return layers

def _swing_timing(timeline):
    """TG's source-measure/voice neighbor rule on floored ticks; preserve exact A."""
    measures = sorted((a, b, m) for a, b, m in timeline['measures'] if m.get('swing', 'none') != 'none')
    if not measures:
        return {}
    starts = [a for a, _, _ in measures]
    voices, result = {}, {}
    for beat in timeline['beats']:
        index = bisect_right(starts, beat['start']) - 1
        if index >= 0 and beat['start'] < measures[index][1]:
            if beat['end'] > measures[index][1]:
                raise ValueError(f"{beat['id']}: beat crosses swing measure boundary; split it with an explicit tie")
            measure = measures[index][2]
            voices.setdefault((measure['id'], beat['track'], beat['voice'], measure['swing']), []).append(beat)
        elif index + 1 < len(measures) and measures[index + 1][0] < beat['end']:
            raise ValueError(f"{beat['id']}: beat crosses swing measure boundary; coverage must be unambiguous")

    def normal(beat, value):
        written = beat['written']
        return (written['value'] == value and not written.get('dots', 0) and
                written.get('tuplet', [1, 1]) == [1, 1])

    for (_, _, _, mode), beats in voices.items():
        beats.sort(key=lambda b: b['start'])
        tick_starts = [int(b['start'] * 960) for b in beats]
        value, unit = (8, 960) if mode == 'eighth' else (16, 480)
        for beat in beats:
            if not normal(beat, value):
                continue
            start = int(beat['start'] * 960)
            if start % unit == 0:
                next_index = bisect_right(tick_starts, start)
                next_beat = beats[next_index] if next_index < len(beats) else None
                if next_beat is None or int(next_beat['start'] * 960) > start + unit // 2 or normal(next_beat, value):
                    result[beat['id']] = dict(shift=0, ticks=unit * 2 // 3, mode=mode)
            elif start % (unit // 2) == 0:
                previous_index = bisect_left(tick_starts, start) - 1
                previous = beats[previous_index] if previous_index >= 0 else None
                if previous is None or int(previous['start'] * 960) < start - unit // 2 or normal(previous, value):
                    result[beat['id']] = dict(shift=unit // 6, ticks=unit // 3, mode=mode)
    return result

def _stroke_delays(timeline):
    """Shared onset/track cohort, written voice durations, untied distinct strings."""
    cohorts, beats, notes = {}, {}, {}
    for beat in timeline['beats']:
        beats[beat['id']] = beat
        cohorts.setdefault((beat['occurrence'], beat['track'], beat['start'], beat.get('cohort', 0)), []).append(beat)
    for record in timeline['records']:
        if record['id'] not in timeline['incoming']:
            notes.setdefault((record['occurrence'], record['track'], record['start'], record.get('cohort', 0)), []).append(record)
    delays = {}
    for key, voices in cohorts.items():
        stroke = voices[0].get('stroke')
        if stroke is None:
            continue
        heads = notes.get(key, [])
        if any(head['string'] is None for head in heads):
            raise ValueError('beat stroke needs resolved strings for every untied head')
        duration = min(960, *(_legacy_duration(b, b, beats) for b in voices))
        increment = (duration + stroke['value']) // (2 * stroke['value'])
        strings = sorted({head['string'] for head in heads}, reverse=stroke['direction'] == 'down')
        offsets = {string: i * increment for i, string in enumerate(strings)}
        delays.update((head['id'], offsets[head['string']]) for head in heads)
    return delays

def _performed_releases(timeline, clock):
    """TG 2.1.0 gate durations use truncated 960-tick units; written times stay exact.

    Swing supplies initial start/duration; tie/ring accounting keeps written ends.
    Let-ring scans the original ordered voice, including flags on tied notes.
    Apply initiating gates afterward: dead wins over palm mute, then staccato.
    Repeated visits retain the initiating source measure's repeat-close flag.
    A key-off starts the instrument release; it does not cut its sounding tail.
    """
    beats = {b['id']: b for b in timeline['beats']}
    swings = timeline['swings'] if 'swings' in timeline else _swing_timing(timeline)
    voice_beats, beat_notes, beat_indices = {}, {}, {}
    for beat in timeline['beats']:
        voice_beats.setdefault((beat['track'], beat['voice']), []).append(beat)
    for values in voice_beats.values():
        values.sort(key=lambda b: b['start'])
        beat_indices.update((b['id'], i) for i, b in enumerate(values))
    for record in timeline['records']:
        beat_notes.setdefault(f"{record['occurrence']}/{record['beat']}", []).append(record)

    def ring_ticks(head, chain, initial_ticks):
        if head['string'] is None:
            raise ValueError(f"{head['id']}: let_ring needs resolved string/fret")
        ticks = initial_ticks
        last_end = int(head['start'] * 960) + _legacy_duration(head, head, beats)
        ringing = head.get('let_ring', False)
        tied_ids = {n['id'] for n in chain[1:]}
        voice = voice_beats[head['track'], head['voice']]
        index = beat_indices[f"{head['occurrence']}/{head['beat']}"]
        for next_index in range(index + 1, len(voice)):
            beat = voice[next_index]
            notes = beat_notes.get(beat['id'], [])
            if not notes:  # Absent voices are not in this stream; authored rests are.
                break
            duration = _legacy_duration(notes[0], notes[0], beats)
            changed = False
            for note in notes:  # Source chord order is observable; do not sort.
                if (ringing and head.get('repeat_close', 0) > 0 and
                        beat.get('measure_play_id', beat['occurrence']) != head.get('measure_play_id', head['occurrence'])):
                    return ticks
                if ringing and not note.get('let_ring'):
                    return ticks + duration
                if note['string'] is None:
                    raise ValueError(f"{head['id']}: let_ring lookup encounters unresolved string/fret at {note['id']}")
                if note['string'] == head['string']:
                    if note['id'] not in tied_ids:
                        return ticks
                    ticks += int(beat['start'] * 960) - last_end + duration
                    last_end = int(beat['start'] * 960) + duration
                    ringing, changed = note.get('let_ring', False), True
            if ringing and not changed:
                ticks += duration
                last_end += duration
        return ticks

    strokes = _stroke_delays(timeline)
    releases = {}
    for head in timeline['records']:
        if head['id'] in timeline['incoming']:
            continue
        last, chain = head, [head]
        while last['id'] in timeline['outgoing']:
            last = timeline['by_id'][timeline['outgoing'][last['id']]]
            chain.append(last)
        ring = any(n.get('let_ring') for n in chain)
        swing = swings.get(f"{head['occurrence']}/{head['beat']}")
        written_ticks = _legacy_duration(head, head, beats)
        initial_ticks = swing['ticks'] if swing else written_ticks
        ticks = (ring_ticks(head, chain, initial_ticks) if ring else
                 _legacy_duration(head, last, beats) + initial_ticks - written_ticks)
        start = head['start'] + Fraction(swing['shift'], 960) if swing else head['start']
        if start != head['start'] and head['source_instrument'] <= 0:
            raise ValueError(f"{head['id']}: delayed swing requires an explicit source instrument; inheritance is unsupported")
        effect = next((k for k in ('dead', 'palm_mute', 'staccato') if head.get(k)), None)
        end = last['end']
        if effect:
            if effect == 'staccato':
                ticks //= 2
            else:
                tempo = clock.tempo_at(head['start'])
                ticks = min(ticks, tempo * (30 if effect == 'dead' else 60) // 60)
            if ticks <= 0 and head.get('trill') is None and head.get('tremolo_picking') is None:
                raise ValueError(f"{head['id']}: technique gate has zero performed ticks")
        if ring and ticks <= 0 and head.get('trill') is None and head.get('tremolo_picking') is None:
            raise ValueError(f"{head['id']}: let_ring has zero performed ticks")
        if effect or ring or swing:
            end = start + Fraction(ticks, 960)
        stroke = strokes.get(head['id'])
        if stroke is not None:
            if stroke and head['source_instrument'] <= 0:
                raise ValueError(f"{head['id']}: delayed stroke requires an explicit source instrument; inheritance is unsupported")
            start += Fraction(stroke, 960)
            if ticks > stroke:
                ticks -= stroke
            end = start + Fraction(ticks, 960)
            if end > timeline['duration']:
                raise ValueError(f"{head['id']}: stroke release exceeds arrangement bounds")
        # TG mixer expression uses the real gate after stroke but before grace.
        # This descriptor is export-only; it must not alter native audio events.
        midi_fade = dict(at=_pair(start), ticks=ticks) if head.get('fade_in') else None
        grace_interval = None
        grace = head.get('grace')
        if grace is not None:
            if head['source_instrument'] <= 0:
                raise ValueError(f"{head['id']}: grace requires an explicit source instrument; inheritance is unsupported")
            length = 3840 // grace['value']
            duration = min(length, clock.tempo_at(head['start']) * 30 // 60) if grace.get('dead') else length
            end = start + Fraction(ticks, 960)
            if grace.get('on_beat') or start < Fraction(length, 960):
                if ticks <= length:
                    raise ValueError(f"{head['id']}: grace delay exhausts the main duration; requires D > L")
                grace_start = start
                start += Fraction(length, 960)
                ticks -= length
            else:
                grace_start = start - Fraction(length, 960)
            grace_interval = dict(start=grace_start, end=grace_start + Fraction(duration, 960),
                                  pitch=head['pitch'] - head['fret'] + grace['fret'])
            if ticks <= 0 or end > timeline['duration'] or grace_interval['end'] > timeline['duration']:
                raise ValueError(f"{head['id']}: grace/main duration exceeds arrangement bounds or has no performed ticks")
        releases[head['id']] = dict(end=end, gate_effect=effect, ticks=ticks,
                                    start=start, grace=grace_interval, swing=swing['mode'] if swing else None,
                                    midi_fade=midi_fade,
                                    stroke=stroke,
                                    let_ring=ring, written_end=last['end'])
    return releases

def _performed_conflicts(timeline, releases, raw_patterns, song):
    """Shared diagnostics and scoped hold admission; written ownership stays unchanged.

    An earlier ordinary ring or extended swing may survive a later ordinary attack through the
    negotiated held-score runtime. Other qualified performed overlaps use
    independent head contexts. Written ownership and source gates stay intact.
    """
    def ordinary(record):
        return record['source_instrument'] > 0 and not any(
            record.get(k) is not None for k in ('harmonic', 'trill', 'tremolo_picking', 'grace'))

    def event_end(head, release):
        repetition = head.get('trill') or head.get('tremolo_picking')
        if repetition is None:
            return release['end']
        ticks, length = release['ticks'], 3840 // repetition['value']
        return release['start'] if ticks <= 10 else release['start'] + Fraction(
            min(((ticks - 11) // length + 1) * length, ticks - 1), 960)

    written_channels = timeline.get('written_overlap_channels', set())
    if not written_channels and not any(
            release['let_ring'] or release['grace'] or release['swing'] or release.get('stroke') is not None
            for release in releases.values()):
        return []
    spans, extensions, conflicts = {}, {}, []
    context_parents = {timeline['by_id'][identity]['ch']: identity for identity in releases
                       if timeline['by_id'][identity]['ch'] in written_channels}
    for identity, release in releases.items():
        head = timeline['by_id'][identity]
        end = release['end']
        if (release['let_ring'] or release['swing'] or release.get('stroke') is not None) and end > timeline['duration']:
            conflicts.append(dict(id=identity, occurrence=head['occurrence'], pattern=head['pattern'],
                at=_pair(head['start']), row=_pair(head['row']), ch=head['ch'], fields=['note'],
                message=f"{identity}: {'stroke' if release.get('stroke') is not None else 'swing' if release['swing'] else 'let_ring'} sounding end {end} exceeds arrangement end "
                        f"{timeline['duration']}; unsupported performed duration"))
        end = event_end(head, release)
        if end > release['start']:
            spans.setdefault(head['ch'], []).append((release['start'], end, identity))
        if release['grace']:
            spans.setdefault(head['ch'], []).append((release['grace']['start'], release['grace']['end'], identity))
        if release['let_ring'] and not release['swing'] and end > release['written_end']:
            extensions.setdefault(head['ch'], []).append((release['written_end'], end, identity))
    for ch, values in spans.items():
        previous = None
        for current in sorted(values):
            start, end, identity = current
            if previous is not None and start < previous[1] and (
                    releases[previous[2]]['let_ring'] or releases[identity]['let_ring'] or
                    releases[previous[2]]['grace'] or releases[identity]['grace'] or
                    releases[previous[2]]['swing'] or releases[identity]['swing'] or
                    releases[previous[2]].get('stroke') is not None or releases[identity].get('stroke') is not None):
                head, earlier = timeline['by_id'][identity], timeline['by_id'][previous[2]]
                prior = releases[previous[2]]
                extended = prior['let_ring'] or (prior['swing'] and prior['end'] > prior['written_end'])
                if (ch not in context_parents and extended and ordinary(earlier) and ordinary(head) and
                        prior.get('stroke') is None and releases[identity].get('stroke') is None):
                    releases[previous[2]]['hold'] = True
                elif earlier['source_instrument'] > 0 and head['source_instrument'] > 0:
                    context_parents[ch] = identity
                else:
                    conflicts.append(dict(id=identity, occurrence=head['occurrence'], pattern=head['pattern'],
                        at=_pair(start), row=_pair(head['row']), ch=ch, fields=['note', 'instrument'],
                        message=f"unsupported {'stroke' if prior.get('stroke') is not None or releases[identity].get('stroke') is not None else 'grace' if earlier.get('grace') or head.get('grace') else 'swing' if releases[previous[2]]['swing'] or releases[identity]['swing'] else 'let_ring'} "
                                f"overlap on native channel {ch}: "
                                f"{previous[2]} sustains through {identity}; held overlaps require explicit "
                                "single-pitch attacks without harmonic layers, repetition or grace"))
            if previous is None or end > previous[1]:
                previous = current
    occurrences = timeline['occurrences']
    starts = [Fraction(*o['at']) for o in occurrences]
    # Keep the backing at authored time. Prefix and delayed-attack windows
    # cannot silently acquire/move channel-local instrument, volume or effects.
    patterns = {pattern.name: pattern for pattern in raw_patterns}
    for identity, release in releases.items():
        if release['grace'] is None and release['swing'] is None and release.get('stroke') is None:
            continue
        head = timeline['by_id'][identity]
        windows = []
        if release['grace']:
            low, high = min(release['grace']['start'], head['start']), release['start']
            shifted = high > head['start']
            windows.append((low, high, shifted, f"grace {'delayed attack' if shifted else 'before-beat prefix'}"))
        elif release['start'] > head['start']:
            windows.append((head['start'], release['start'], True,
                            'stroke delayed attack' if release.get('stroke') is not None else 'swing delayed attack'))
        end = event_end(head, release)
        if release['swing'] and end > release['written_end']:
            windows.append((release['written_end'], end, False, 'extended swing sustain'))
        if release.get('stroke') is not None and end > release['written_end']:
            windows.append((release['written_end'], end, False, 'extended stroke sustain'))
        for low, high, include_end, reason in windows:
            for occurrence_index in range(max(0, bisect_right(starts, low) - 1), bisect_right(starts, high)):
                occurrence = occurrences[occurrence_index]
                base = Fraction(*occurrence['at'])
                if base > high or base + Fraction(*occurrence['duration']) <= low:
                    continue
                pattern = patterns[occurrence['pattern']]
                first = max(0, (low - base) // timeline['step'])
                last = min(len(pattern.rows) - 1, (high - base) // timeline['step'])
                for row in range(first, last + 1):
                    at = base + row * timeline['step']
                    if at < low or at > high or at == high and not include_end:
                        continue
                    cell = pattern.rows[row][head['ch']]
                    fields = [field for field, present in (('note', cell.note is not None),
                              ('instrument', bool(cell.instrument)), ('volcmd', cell.volcmd is not None),
                              ('effect', cell.effect not in (0, 20, 22) or not cell.effect and bool(cell.param))) if present]
                    if fields:
                        conflicts.append(dict(id=identity, occurrence=occurrence['id'], pattern=pattern.name,
                            at=_pair(at), row=[row, 1], ch=head['ch'], fields=fields,
                            message=f"{identity}: raw {'/'.join(fields)} conflicts with {reason} "
                                    f"on native channel {head['ch']}"))
    raw_channels = {}
    for at, ch, cell in timeline['raw_actions']:
        if ch in extensions:
            raw_channels.setdefault(ch, []).append((at, cell))
    for ch, entries in raw_channels.items():
        entries.sort(key=lambda entry: entry[0])
        times = [entry[0] for entry in entries]
        for start, end, identity in extensions[ch]:
            for index in range(bisect_left(times, start), bisect_left(times, end)):
                at, cell = entries[index]
                occurrence = occurrences[bisect_right(starts, at) - 1]
                fields = [field for field, present in (('note', cell.note is not None),
                          ('instrument', bool(cell.instrument))) if present]
                conflicts.append(dict(id=identity, occurrence=occurrence['id'], pattern=occurrence['pattern'],
                    at=_pair(at), row=_pair((at - Fraction(*occurrence['at'])) / timeline['step']),
                    ch=ch, fields=fields,
                    message=f"{identity}: raw {'/'.join(fields)} conflicts with extended let_ring sustain "
                            f"on native channel {ch} at quarter {at}"))
    # Release-tail lifetime depends on sample/envelope playback. Until a state
    # trace can narrow it, the first held capability requires a clean parent
    # throughout the backing, including unused patterns that it validates.
    held = {timeline['by_id'][identity]['ch']: identity for identity, release in releases.items()
            if release.get('hold')}
    for identity in releases:
        head = timeline['by_id'][identity]
        if head['ch'] in held and not ordinary(head) and head['source_instrument'] > 0:
            context_parents[head['ch']] = identity
    if context_parents:
        context_parents.update(held)
        for identity, release in releases.items():
            release.pop('hold', None)
            if timeline['by_id'][identity]['ch'] in context_parents:
                release['context'] = True
        held = {}
    timeline['context_parents'] = context_parents
    protected = {**held, **context_parents}
    if protected:
        for identity in releases:
            head = timeline['by_id'][identity]
            reason = None
            if head['ch'] in context_parents:
                reason = _context_source_reason(song, head)
            elif head['ch'] in held and not ordinary(head):
                reason = 'requires explicit single-pitch attacks without harmonic layers, repetition or grace throughout the arrangement'
            if reason:
                conflicts.append(dict(id=head['id'], occurrence=head['occurrence'], pattern=head['pattern'],
                    at=_pair(head['start']), row=_pair(head['row']), ch=head['ch'], fields=['note', 'instrument'],
                    message=f"{head['id']}: {'context' if head['ch'] in context_parents else 'held swing' if releases[held[head['ch']]]['swing'] else 'held let_ring'} parent {reason}"))
        for pattern in raw_patterns:
            uses = [o for o in occurrences if o['pattern'] == pattern.name]
            for row, cells in enumerate(pattern.rows):
                for ch, identity in protected.items():
                    cell = cells[ch]
                    fields = [field for field, present in (('note', cell.note is not None),
                              ('instrument', bool(cell.instrument)), ('volcmd', cell.volcmd is not None),
                              ('effect', cell.effect not in (0, 20, 22) or not cell.effect and bool(cell.param))) if present]
                    if fields:
                        for occurrence in uses or [None]:
                            at = (Fraction(*occurrence['at']) if occurrence else 0) + row * timeline['step']
                            conflicts.append(dict(id=identity, occurrence=occurrence['id'] if occurrence else None,
                                pattern=pattern.name, at=_pair(at), row=[row, 1], ch=ch, fields=fields,
                                message=f"{identity}: {'context' if ch in context_parents else 'held swing' if releases[identity]['swing'] else 'held let_ring'} overlap cannot share raw {'/'.join(fields)} "
                                        f"on native channel {ch}; the entire backing must contain only empty/T/V cells"))
    return conflicts

def _context_source_reason(song, head):
    """Early source-visible exclusions; the engine also checks compiled maps."""
    source = head['source_instrument']
    if source <= 0:
        return 'requires explicit source for every executed head throughout the arrangement'
    instruments, samples = song.get('instruments') or {}, song.get('samples') or {}
    instrument = instruments.get(source, instruments.get(str(source), {}))
    for key in ('volume_envelope', 'panning_envelope', 'pitch_envelope'):
        if isinstance(instrument.get(key), dict) and instrument[key].get('carry'):
            return f'refuses {key} carry until context source behavior is qualified'
    if instrument.get('random_volume') or instrument.get('random_pan'):
        return 'refuses random instrument swing until context source behavior is qualified'
    refs = [instrument.get('sample')] * 120 if instruments else [source]
    if instrument.get('keymap'):
        from .song import Ctx, _Bad, _note_range
        context = Ctx('<native head context>')
        for entry in instrument['keymap']:
            try:
                low, high = _note_range(context, entry.get('notes'), 0, 'context source keymap')
            except _Bad:
                return 'has an invalid source keymap'
            refs[low:high + 1] = [entry.get('sample')] * (high - low + 1)
    for ref in refs:
        if ref is None:
            continue
        sample = samples.get(ref, samples.get(str(ref)))
        if sample is None:
            sample = next((s for s in samples.values() if s.get('name') == ref), {})
        if isinstance(sample.get('vibrato'), dict) and sample['vibrato'].get('type') == 'random':
            return 'refuses random sample auto-vibrato in the source mapping'
    return None

def _source_ordinals(timeline):
    """Written insertion order, independent of swung/stroked/grace attack times."""
    occurrence_order = {o['id']: i for i, o in enumerate(timeline['occurrences'])}
    track_order = {track: i for i, track in enumerate(timeline['track_order'])}
    record_order = {r['id']: i for i, r in enumerate(timeline['records'])}
    return {r['id']: i for i, r in enumerate(sorted(timeline['records'],
        key=lambda r: (occurrence_order[r['occurrence']], track_order[r['track']], r['start'], r['voice'],
                       record_order[r['id']])))}

def _context_schedule(events, timeline):
    """Annotate final scheduled attacks; closes occur after the frame's batch."""
    parents = timeline.get('context_parents', {})
    if not parents and not any(b.get('stroke') is not None for b in timeline['beats']):
        return
    source_order = _source_ordinals(timeline)
    def order(event):
        head = event.get('source_id', event['id'])
        grace = bool(timeline['by_id'][head].get('grace'))
        attack = 0 if event.get('role') == 'grace' else event.get('pulse', 0) + grace
        return source_order[head], attack
    ranks = {'note_off': 0, 'note_on': 1, 'pitch': 2}
    events.sort(key=lambda e: (e['frame'], ranks[e['type']], *order(e)))
    if not parents:
        return
    attacks = [e for e in events if e['type'] == 'note_on']
    final = {e.get('source_id', e['id']): e for e in attacks if e['ch'] in parents}
    keys, active, closing, frame_heads, frame_count, frame = {}, set(), set(), set(), 0, None
    for event in attacks:
        if event['frame'] != frame:
            active.difference_update(closing)
            closing, frame_heads, frame_count, frame = set(), set(), 0, event['frame']
        frame_count += 1
        if frame_count > 64:
            raise ValueError('native context plan exceeds 64 attacks in one frame')
        if event['ch'] not in parents:
            continue
        head = event.get('source_id', event['id'])
        if head in frame_heads:
            raise ValueError(f'{head}: multiple attacks of the same head round to one frame')
        frame_heads.add(head)
        opened = head not in keys
        if opened:
            if len(active) >= 64:
                raise ValueError('native context plan exceeds 64 live contexts before end-frame closes')
            keys[head] = len(keys) + 1
            active.add(head)
        event.update(context=keys[head], context_open=opened, context_close=event is final[head])
        event.pop('hold', None)
        if event['context_close']:
            closing.add(head)

def _lyric_tokens(text):
    """TG literal-space split: CR and LF each separate; trailing blanks vanish."""
    tokens = text.replace('\r', ' ').replace('\n', ' ').split(' ')
    if text:
        while tokens and tokens[-1] == '':
            tokens.pop()
    return tokens

def _lyrics_projection(score, timeline):
    """Disposable written anchors; incomplete meter maps do not disable audio."""
    anchors, errors = [], []
    measures = sorted(timeline['measures'], key=lambda entry: entry[0])
    cursor, mapped = Fraction(0), bool(measures)
    for start, end, _ in measures:
        mapped &= start == cursor
        cursor = end
    mapped &= cursor == timeline['duration']
    cohorts = {}
    for beat in timeline['beats']:
        if not beat['rest'] and 'lyrics' in score['tracks'][beat['track']]:
            key = beat['track'], beat['start'], beat.get('cohort', 0)
            if key not in cohorts or beat['voice'] < cohorts[key]['voice']:
                cohorts[key] = beat
    by_track = {}
    for beat in sorted(cohorts.values(), key=lambda b: (b['start'], b.get('cohort', 0), b['id'])):
        by_track.setdefault(beat['track'], []).append(beat)
    trim_chars = ''.join(map(chr, range(33)))  # Java trim, not Unicode strip.
    for identity, track in score['tracks'].items():
        if 'lyrics' not in track:
            continue
        lyrics = track['lyrics']
        tokens = _lyric_tokens(lyrics['text'])
        if not lyrics['text'] or not tokens:
            continue  # Empty source has zero lyric height; retain its metadata.
        if not mapped:
            errors.append(dict(track=identity, code='lyrics_measure_map',
                message=f'Track {identity}: lyrics require authored measures covering the written arrangement without gaps.'))
            continue
        measure_index, slot = 0, 0
        for beat in by_track.get(identity, []):
            while measure_index < len(measures) and beat['start'] >= measures[measure_index][1]:
                measure_index += 1
            if measure_index + 1 < lyrics['from_measure']:
                continue
            if slot == len(tokens):
                break
            token = tokens[slot]
            anchors.append(dict(track=identity, occurrence=beat['occurrence'], pattern=beat['pattern'],
                beat=beat['beat'], voice=beat['voice'], measure=measures[measure_index][2]['id'],
                measure_number=measure_index + 1, slot=slot, at=_pair(beat['start']),
                local_at=_pair(beat['local_at']), text=token, display_text=token.strip(trim_chars)))
            slot += 1
    return dict(anchors=anchors, errors=errors)

def authoring_view(song, raw_patterns):
    if _has_repeats(song):
        return repeat_projection(song, raw_patterns).source_view
    return _authoring_view(song, raw_patterns)

def _authoring_view(song, raw_patterns, *, source_only=False):
    """JSON-safe exact notation view; no generated tracker cells or playback claim.

    Returns version=1, row_step, duration (quarter pairs), occurrences (id,
    pattern, at, duration), positions, ownership, conflicts and diagnostics.
    Each position has kind ('beat' or 'note'), id=occurrence/local-id (unique
    within its kind), occurrence, pattern name, beat, track, voice, absolute
    at/end/duration, local_at, row/end_row: all times are reduced quarter pairs,
    except row/end_row which are reduced local row pairs. Beat positions add
    rest, written, stem and optional duration_source. Note positions add note,
    ch, pitch, source_instrument, nullable volume, string/fret, attack_id and
    tied_in/tied_out. Instrument inheritance is deliberately NOT resolved here.
    Ownership lists note intervals with attack/release flags and source command
    fields; conflicts name residual note/instrument cells inside those intervals.
    Absolute raw T20..FF controls provide the optional tempos map and
    tempo_commands source bindings (once per pattern, including redundant T).
    Other raw
    controls remain diagnostics, with no playback-safety claim. Invalid score semantics raise;
    conflicts remain visible for authoring repair. Inputs are never mutated.
    Optional lyrics={anchors,errors} maps raw track streams over the full written
    arrangement. Anchors include blank slots and source beat/occurrence identity;
    missing/gapped measure coverage reports a view error without disabling audio.
    """
    timeline = _score_timeline(song, raw_patterns)
    tempo = song.get('module', {}).get('tempo', 125)
    commands = _tempo_commands(raw_patterns, timeline['step'])
    tempos = _raw_tempos(timeline, raw_patterns, tempo, commands=commands)
    releases = {} if source_only else _performed_releases(timeline, TempoClock(tempo, tempos))
    if not source_only:
        timeline['conflicts'].extend(_performed_conflicts(timeline, releases, raw_patterns, song))
    incoming, outgoing = timeline['incoming'], timeline['outgoing']
    roots = {}
    for record in sorted(timeline['records'], key=lambda r: r['start']):
        identity = record['id']
        roots[identity] = roots[incoming[identity]] if identity in incoming else identity
    positions, ownership, diagnostics = [], [], []
    for kind, records in (('beat', timeline['beats']), ('note', timeline['records'])):
        for record in records:
            position = {key: value for key, value in record.items()
                        if key not in ('start', 'end', 'local_at', 'row', 'end_row')}
            position.update(kind=kind, at=_pair(record['start']), end=_pair(record['end']),
                            duration=_pair(record['end'] - record['start']),
                            **{key: _pair(record[key]) for key in ('local_at', 'row', 'end_row')})
            if kind == 'note':
                identity = record['id']
                position.update(attack_id=roots[identity], tied_in=identity in incoming, tied_out=identity in outgoing)
                release = releases.get(roots[identity], dict(gate_effect=None, let_ring=False, grace=None, swing=None))
                if release['gate_effect'] or release['let_ring'] or release['grace'] or release['swing'] or release.get('context') or release.get('stroke') is not None:
                    position['sounding_end'] = _pair(release['end'])
                if release.get('context'):
                    position['sounding_start'] = _pair(release['start'])
                if release.get('stroke') is not None:
                    position.update(sounding_start=_pair(release['start']),
                                    stroke_delay=_pair(Fraction(release['stroke'], 960)))
                if release['swing']:
                    position.update(sounding_start=_pair(release['start']), swing=release['swing'])
                if release['grace']:
                    position.update(sounding_start=_pair(release['start']),
                                    grace_start=_pair(release['grace']['start']),
                                    grace_end=_pair(release['grace']['end']))
                if release['gate_effect']:
                    position['gate_effect'] = release['gate_effect']
                ownership.append({key: position[key] for key in ('id', 'occurrence', 'pattern', 'beat', 'note',
                                                                 'ch', 'at', 'end', 'row', 'end_row', 'attack_id')})
                ownership[-1].update(attack=identity not in incoming, release=identity not in outgoing,
                                     fields=['note', 'instrument'] + (['volume'] if record['volume'] is not None else []))
                if record['string'] is None:
                    diagnostics.append(f"{identity}: pitch {record['pitch']} has no available fingering")
            positions.append(position)
    positions.sort(key=lambda p: (Fraction(*p['at']), p['kind'], p['id']))
    for pattern in raw_patterns:
        if any((c.effect or c.param) and not (c.effect == 20 and 32 <= c.param <= 255)
               or c.volcmd is not None for row in pattern.rows for c in row):
            diagnostics.append(f'{pattern.name}: raw controls retained; authoring coordinates are not a playback timing map')
    diagnostics.extend(c['message'] for c in timeline['conflicts'])
    lyrics = None
    if any('lyrics' in track for track in song['score']['tracks'].values()):
        lyrics = _lyrics_projection(song['score'], timeline)
        diagnostics.extend(error['message'] for error in lyrics['errors'])
    return dict(version=1, row_step=_pair(timeline['step']), duration=_pair(timeline['duration']),
                occurrences=timeline['occurrences'], positions=positions, ownership=ownership,
                conflicts=timeline['conflicts'], diagnostics=diagnostics, tempo_commands=commands,
                **_tempo_fields(tempo, tempos), **({'lyrics': lyrics} if lyrics is not None else {}))

def pattern_authoring_view(song, raw_patterns, pattern_index, occurrence, *, view=None):
    """One played occurrence's exact notation plus disposable, aligned cell fields.

    rows contains formatted raw cells; display_rows overlays only integral boundaries.
    positions/ownership retain authoring_view's rational coordinates and are filtered
    by occurrence. bindings are {row,ch,field,role,occurrence,pattern,beat,note,value}:
    field is Cell's note/instrument/volcmd, with numeric values (including instrument
    0 and NOTE_OFF). Identity names the SOURCE segment; row/ch address THIS displayed
    occurrence, including a previous occurrence's release at row zero. A final
    arrangement release has no cell binding. No generated cells are persisted.

    A raw field is never overwritten. Conflicts stay visible, with additional field
    collisions reported alongside authoring conflicts. Missing occurrence refuses
    rather than guessing tie state. Optional view must be the same song/raw snapshot's
    authoring_view, allowing callers to reuse its validation and timeline.
    """
    _int(pattern_index, 0, len(raw_patterns) - 1, 'pattern index')
    if occurrence is None:
        raise ValueError('pattern authoring view requires an explicit played occurrence')
    _id(occurrence, 'occurrence')
    ids = song.get('score', {}).get('order_ids', [])
    if occurrence not in ids:
        raise ValueError('pattern authoring view: unknown occurrence')
    order = ids.index(occurrence)
    pattern = raw_patterns[pattern_index]
    if order >= len(song.get('orders', [])) or str(song['orders'][order]) != pattern.name:
        raise ValueError('pattern index does not match occurrence')
    view = authoring_view(song, raw_patterns) if view is None else view
    if (view.get('version') != 1 or order >= len(view.get('occurrences', [])) or
            view['occurrences'][order]['id'] != occurrence or
            view['occurrences'][order]['pattern'] != pattern.name):
        raise ValueError('authoring view does not match occurrence')
    source = view['occurrences'][order]
    start, step = Fraction(*source['at']), Fraction(*view['row_step'])
    if step <= 0 or Fraction(*source['duration']) != len(pattern.rows) * step:
        raise ValueError('authoring view does not match pattern rows')
    display = copy.deepcopy(pattern.rows)
    positions = copy.deepcopy([p for p in view['positions'] if p['occurrence'] == occurrence])
    ownership = copy.deepcopy([p for p in view['ownership'] if p['occurrence'] == occurrence])
    conflicts = copy.deepcopy([c for c in view['conflicts'] if c['occurrence'] == occurrence])
    bindings, addresses = [], {}
    notes = [p for p in positions if p['kind'] == 'note']
    attacks = {}
    for p in notes:
        if not p['tied_in']:
            attacks.setdefault((Fraction(*p['row']), p['ch']), []).append(p)

    def bind(position, row, field, value, role):
        ch = position['ch']
        raw_value = getattr(pattern.rows[row][ch], field)
        if raw_value != (0 if field == 'instrument' else None):
            # Existing authoring conflicts cover note/instrument collisions at attacks.
            if not any(c['row'] == [row, 1] and c['ch'] == ch and field in c['fields'] for c in conflicts):
                conflicts.append(dict(id=position['id'], occurrence=occurrence, pattern=pattern.name,
                                      at=_pair(start + row * step), row=[row, 1], ch=ch, fields=[field],
                                      message=f"{position['id']}: raw {field} conflicts with score {role} "
                                              f"at {occurrence} row {row}"))
            return
        address = row, ch, field
        binding = dict(row=row, ch=ch, field=field, role=role, value=value,
                       **{key: position[key] for key in ('id', 'occurrence', 'pattern', 'beat', 'note', 'track', 'voice')})
        if role == 'release':
            binding['readonly'] = True
            at = start + row * step
            if any(
                other['kind'] == 'note' and other['ch'] == ch and
                other['attack_id'] != position['attack_id'] and
                Fraction(*other.get('sounding_start', other['at'])) <= at <
                Fraction(*other.get('sounding_end', other['end']))
                for other in view['positions']):
                binding['sounding_overlap'] = True
            if position.get('performed_readonly'):
                binding['performed_ambiguous'] = position['performed_ambiguous']
        addresses.setdefault(address, []).append(binding)

    for position in notes:
        row = Fraction(*position['row'])
        if position['tied_in'] or row.denominator != 1:
            continue
        row = int(row)
        bind(position, row, 'note', position['pitch'], 'attack')
        bind(position, row, 'instrument', position['source_instrument'], 'attack')
        if position['volume'] is not None:
            bind(position, row, 'volcmd', position['volume'], 'attack')
    previous = view['occurrences'][order - 1]['id'] if order else None
    for position in view['positions']:
        if position['kind'] != 'note':
            continue
        if 'sounding_end' in position:
            if position['tied_in']:
                continue
            end = position['sounding_end']
        else:
            if position['tied_out'] or position['occurrence'] not in (occurrence, previous):
                continue
            end = position['end']
        row = (Fraction(*end) - start) / step
        if row.denominator != 1 or not 0 <= row < len(pattern.rows):
            continue
        ch, row = position['ch'], int(row)
        raw_note = pattern.rows[row][ch].note
        coincident = attacks.get((row, ch), [])
        if (coincident and all(p['voice'] == position['voice'] for p in coincident) or
                raw_note is not None and 0 <= raw_note <= 119):
            continue  # Same-voice adjacency retains the usual tracker attack display.
        bind(position, row, 'note', NOTE_OFF, 'release')
    # One voice's coincident releases (a held note ending with its successor) share one
    # read-only NOTE_OFF; releases of different voices stay a visible collision.
    for owners in addresses.values():
        if len(owners) > 1 and all(o['role'] == 'release' and (o['track'], o['voice']) ==
                                   (owners[0]['track'], owners[0]['voice']) for o in owners):
            owners[1:] = []
    collided = {(row, ch) for (row, ch, field), owners in addresses.items() if len(owners) > 1}
    collisions = {}
    for (row, ch, field), owners in addresses.items():
        if (row, ch) in collided:
            group = collisions.setdefault((row, ch), {})
            for owner in owners:
                key = owner['id'], owner['role']
                entry = group.setdefault(key, dict(
                    **{k: owner[k] for k in ('id', 'occurrence', 'pattern', 'beat', 'note', 'track', 'voice', 'role')},
                    fields=[], values={}))
                entry['fields'].append(field)
                entry['values'][field] = owner['value']
        else:
            bindings.append({key: value for key, value in owners[0].items() if key not in ('id', 'track', 'voice')})
            if not owners[0].get('sounding_overlap'):
                setattr(display[row][ch], field, owners[0]['value'])
    collision_list = [dict(row=row, ch=ch, owners=list(owners.values()))
                      for (row, ch), owners in sorted(collisions.items())]
    bindings.sort(key=lambda b: (b['row'], b['ch'], b['field']))
    return dict(version=1, index=pattern_index, pattern=pattern.name, occurrence=occurrence,
                row_step=list(view['row_step']), rows=[[format_cell(c) for c in row] for row in pattern.rows],
                display_rows=[[format_cell(c) for c in row] for row in display],
                positions=positions, ownership=ownership, bindings=bindings, collisions=collision_list, conflicts=conflicts,
                diagnostics=list(view['diagnostics']))

def playback_plan(song, raw_patterns, sample_rate=44100):
    _guard_repeat_projection(song)
    return _call_playback_plan(song, raw_patterns, sample_rate)

def fade_expression_streams(fades, tracks, duration):
    """TG track expression callbacks, shared by native audio, MIDI and standalone IT."""
    streams, identities, ordinals, count = {}, set(), set(), 0
    if not isinstance(fades, list) or len(fades) > 100000:
        raise ValueError('fade_in: invalid or excessive ramp list')
    for fade in fades:
        if (not isinstance(fade, dict) or not isinstance(fade.get('id'), str) or not fade['id'] or
                fade['id'] in identities or fade.get('track') not in tracks or
                type(fade.get('ticks')) is not int or not 0 <= fade['ticks'] <= 2147483647 or
                type(fade.get('ordinal')) is not int or fade['ordinal'] < 0 or fade['ordinal'] in ordinals):
            raise ValueError('fade_in: invalid source identity, track, duration or insertion ordinal')
        at = _fraction(fade.get('at'), 'fade_in start')
        if at < 0 or at > duration:
            raise ValueError('fade_in: start outside arrangement')
        identities.add(fade['id']); ordinals.add(fade['ordinal'])
        stream = streams.setdefault(fade['track'], [(Fraction(0), -1, 127)])
        ticks = fade['ticks']
        count += 97 if ticks else 1
        if count + len(streams) > 200000:
            raise ValueError('fade_in: more than 200000 logical expression events; split the arrangement')
        if ticks:
            stream.extend((at + Fraction(i * (ticks // 96), 960), fade['ordinal'], 31 + i) for i in range(96))
        stream.append((at + Fraction(ticks, 960), fade['ordinal'], 127))
    for stream in streams.values():
        stream.sort(key=lambda e: (e[0], e[1]))
    return streams

def _fade_gain_events(events, streams, clock, end, raw_actions):
    """Compose expression with each score identity's original gain, including released tails."""
    affected = [e for e in events if e['type'] == 'note_on' and e['track'] in streams]
    parents = {e['ch'] for e in affected}
    if any(ch in parents and (cell.note is not None or cell.instrument) for _, ch, cell in raw_actions):
        raise ValueError('fade_in: raw notes/instruments on an expression track need owned voice identities')
    for attack in affected:
        values = {at: value for at, _, value in streams[attack['track']]}  # Last source callback wins at a tick.
        start = Fraction(*attack['at'])
        preceding = [at for at in values if at <= start]
        controls = {start: values[max(preceding)] if preceding else 127}
        controls.update({at: value for at, value in values.items() if start < at <= end})
        velocities = [layer['velocity'] for layer in attack['layers']] if 'layers' in attack else [attack.get('velocity')]
        for at, expression in sorted(controls.items()):
            if len(events) >= 200000:
                raise ValueError('fade_in: more than 200000 routed native events; split the arrangement')
            fields = {key: attack[key] for key in ('id', 'occurrence', 'pattern', 'beat', 'note', 'track', 'ch')}
            events.append(dict(fields, **clock(at), type='gain', expression=expression,
                               gains=[(127 if v is None else v) * expression / (127 * 127) for v in velocities]))
    events.sort(key=lambda e: (e['frame'], {'note_off': 0, 'note_on': 1, 'pitch': 2, 'gain': 3}[e['type']]))

def _playback_plan(song, raw_patterns, sample_rate=44100, *, timeline=None):
    """Build a JSON-safe exact score schedule, without changing strict IT projection.

The plan schedules score-owned notes only. Its caller must merge it with raw
tracker playback on the SAME channel/instrument state, not independently mix a
second song. Raw attacks outside score sustains are retained in the backing
module and are not emitted a second time. No renderer is selected or invoked.

Integer module.tempo and row-aligned absolute T20..FF changes. Qualified Xxx, M00..M40, Dxx, V00..V80 and
ordinary volume-column v00..v64 stay in the backing and are executed by the
shared parent batch mixer. Raw speed/tempo slides/flow and all other effect or
volume-column commands refuse explicitly. Raw instrument fields and attacks before score notes
seed channel instrument memory. Instrument 0 resolves from that memory (including
prior score attacks) or refuses; it never picks a sample. volume=None means no
explicit volume command: the matched mixer must honor the resolved instrument's
defaults/inheritance, not substitute a made-up velocity. source_instrument and
instrument_inherited retain the distinction needed by that mixer.

Output: {version,sample_rate,tempo,tempos?,row_step,duration,occurrences,events,positions,
diagnostics}. Optional tempos is [{at:[n,d],bpm:32..255}], starting at zero.
It resolves raw absolute T commands in arrangement order; a row-zero override
is explicit in the map while tempo retains module.tempo. Every time is a reduced fraction pair. duration has quarters,
seconds,frames; each event has type note_on/note_off/pitch/gain, id, occurrence, pattern,
beat,note,track,voice,ch,pitch,instrument,source_instrument,instrument_inherited,
volume,at (absolute quarters),seconds,frame. id is occurrence/note (both IDs forbid
slashes); a tied chain shares its first note's event id. positions includes every
written segment, its attack_id, rational local row and exact end, even if tied.
Pitch events add semitones (absolute voice offset) and bend_value (TG 64-neutral
controller value); curve timing follows TG legacy ticks while onsets stay exact.
Gain events contain one composed gain per layer from shared track expression, including released tails.

Frames round absolute rational seconds to nearest, half up; deltas never
accumulate rounding. Events sort by frame, then note_off, note_on, pitch, gain, then
stable identity; coincident controls for one identity retain source order.
Sub-frame notes rounding to zero frames refuse. Occurrence ties
may differ for reused patterns. Final-boundary note-offs are explicit events.
Written beats still fit their pattern; qualified cross-voice overlaps use contexts. Arbitrary
positive rational starts/durations need not lie on an IT row/tick boundary.
"""
    _int(sample_rate, 8000, 384000, 'sample rate')
    validate_score(song)
    if 'score' not in song:
        raise ValueError('exact playback planning requires a score; legacy songs retain their existing player')
    score, module = song['score'], song.get('module', {})
    tempo = _int(module.get('tempo', 125), 32, 255, 'module.tempo')
    for pattern in raw_patterns:
        for row in pattern.rows:
            for cell in row:
                if cell.effect in (1, 2, 3) or cell.effect == 20 and not 32 <= cell.param <= 255 or cell.effect == 19 and cell.param >> 4 in (6, 11, 14):
                    raise ValueError(f'{pattern.name}: raw tempo/speed/flow commands unsupported; only absolute T20..FF is supported')
                control = (cell.effect in (4, 24) and 0 <= cell.param <= 255 or
                           cell.effect == 20 and 32 <= cell.param <= 255 or
                           cell.effect == 13 and 0 <= cell.param <= 64 or
                           cell.effect == 22 and 0 <= cell.param <= 128)
                volume = cell.volcmd is None or type(cell.volcmd) is int and 0 <= cell.volcmd <= 64
                if not volume or (cell.effect or cell.param) and not control:
                    raise ValueError(f'{pattern.name}: raw effect/volume commands require shared mixer semantics; playback plan refused')
    timeline = _score_timeline(song, raw_patterns) if timeline is None else timeline
    tempos = _raw_tempos(timeline, raw_patterns, tempo)
    tempo_clock = TempoClock(tempo, tempos)
    releases = _performed_releases(timeline, tempo_clock)
    timeline['conflicts'].extend(_performed_conflicts(timeline, releases, raw_patterns, song))
    if timeline['conflicts']:
        raise ValueError(timeline['conflicts'][0]['message'])
    patterns_by_name = {p.name: p for p in raw_patterns}
    for record in timeline['records']:
        row = record['row']
        if (record['volume'] is not None and record['id'] not in timeline['incoming'] and
                row.denominator == 1 and patterns_by_name[record['pattern']].rows[int(row)][record['ch']].volcmd is not None):
            raise ValueError(f"{record['id']}: raw volume conflicts with score-owned attack volume")
    step, cursor, occurrences = timeline['step'], timeline['duration'], timeline['occurrences']
    records, by_id, raw_actions = timeline['records'], timeline['by_id'], timeline['raw_actions']
    instrument_entries = song.get('instruments') if song.get('instruments') else song.get('samples', {})
    declared = {int(key) for key in instrument_entries if isinstance(key, (str, int)) and str(key).isdigit()}
    memory = {}
    actions = [(at, 0, ch, cell) for at, ch, cell in raw_actions]
    actions.extend((r['start'], 1, r['ch'], r) for r in records)
    for at, kind, ch, item in sorted(actions, key=lambda item: (item[0], item[1], item[2])):
        if kind == 0:
            if item.instrument:
                _int(item.instrument, 1, 99, 'raw instrument')
                if item.instrument not in declared:
                    raise ValueError(f'raw instrument {item.instrument} has no declared instrument/sample slot')
                memory[ch] = item.instrument
        else:
            source = item['source_instrument']
            instrument = source or memory.get(ch)
            if instrument is None:
                raise ValueError(f"{item['id']}: instrument inheritance 0 has no preceding channel instrument; assign one explicitly")
            if instrument not in declared:
                raise ValueError(f"{item['id']}: instrument {instrument} has no declared instrument/sample slot")
            item['instrument'] = instrument
            item['instrument_inherited'] = source == 0
            memory[ch] = instrument
    incoming, outgoing = timeline['incoming'], timeline['outgoing']
    for right_id, left_id in incoming.items():
        left, right = by_id[left_id], by_id[right_id]
        if left['instrument'] != right['instrument']:
            raise ValueError('playback tie endpoints must be adjacent with the same resolved instrument')

    def clock(at):
        seconds = tempo_clock.seconds_at(at)
        frames = seconds * sample_rate
        frame = frames.numerator // frames.denominator + (2 * (frames.numerator % frames.denominator) >= frames.denominator)
        return {'at': _pair(at), 'seconds': _pair(seconds), 'frame': frame}

    events, positions = [], []
    velocities = _performed_velocities(timeline)
    # TG stops at the first following authored voice, even a rest or a chord
    # without this string; absent voices do not stop the search.
    voice_beats, beat_notes, next_beat = {}, {}, {}
    for b in timeline['beats']:
        voice_beats.setdefault((b['track'], b['voice']), []).append(b)
    for r in records:
        beat_notes.setdefault(f"{r['occurrence']}/{r['beat']}", []).append(r)
    for values in voice_beats.values():
        values.sort(key=lambda b: b['start'])
        next_beat.update((a['id'], b) for a, b in zip(values, values[1:]))
    for record in sorted(records, key=lambda r: (r['start'], r['id'])):
        if record['id'] in incoming:
            continue
        chain, current = [record], record
        while current['id'] in outgoing:
            current = by_id[outgoing[current['id']]]
            chain.append(current)
        performed = releases[record['id']]
        sounding_end, gate_effect = performed['end'], performed['gate_effect']
        onset, release = clock(performed['start']), clock(sounding_end)
        repetition = record.get('trill') or record.get('tremolo_picking')
        if repetition is None and onset['frame'] == release['frame']:
            raise ValueError(f"{record['id']}: note rounds to zero sample frames at {sample_rate} Hz")
        fields = {key: record[key] for key in ('id', 'occurrence', 'pattern', 'beat', 'note', 'track', 'voice',
                  'ch', 'pitch', 'instrument', 'source_instrument', 'instrument_inherited', 'volume', 'velocity')}
        fields.update({key: record[key] for key in ('play_id', 'source_occurrence', 'source_order',
                       'source_measure', 'source_pattern', 'source_note_id', 'source_beat_id',
                       'measure_play_id', 'stroke', 'pick_stroke') if key in record})
        if performed['grace']:
            grace = performed['grace']
            grace_on, grace_off = clock(grace['start']), clock(grace['end'])
            if grace_on['frame'] >= grace_off['frame']:
                raise ValueError(f"{record['id']}: grace rounds to zero sample frames at {sample_rate} Hz")
            if len(events) + 2 > 200000:
                raise ValueError('native score plan exceeds 200000 events; split the arrangement')
            grace_fields = dict(fields, id=f"{record['id']}/grace", source_id=record['id'], role='grace',
                                pitch=grace['pitch'], velocity=record['grace']['velocity'],
                                authored_velocity=record['grace']['velocity'])
            events.append(dict(grace_fields, type='note_on', **grace_on))
            events.append(dict(grace_fields, type='note_off', **grace_off))
        attack = dict(fields, type='note_on', **onset)
        if performed.get('hold'):
            attack['hold'] = True
        if record['id'] in velocities:
            attack.update(authored_velocity=record['velocity'], velocity=velocities[record['id']])
        if repetition is None and record.get('harmonic') is not None:
            attack['layers'] = _harmonic_layers(record, attack['velocity'])
        ticks = performed['ticks']
        if repetition is not None:
            if record['velocity'] is None:
                raise ValueError(f"{record['id']}: repetition requires explicit authored MIDI velocity")
            alternate = record['pitch']
            if record.get('trill') is not None:
                track = song['score']['tracks'][record['track']]
                alternate = track['tuning'][record['string'] - 1] + track.get('capo', 0) + repetition['fret']
            tick, pulse, length = 0, 0, 3840 // repetition['value']
            # TG 2.1.0: omit tails of at most ten ticks; clip only the last
            # pulse. Preserve the exact native onset and the tied tick carry.
            while tick + 10 < ticks:
                if len(events) + 2 > 200000:
                    raise ValueError('native score plan exceeds 200000 events; split the arrangement')
                if tick + length >= ticks:
                    length = ticks - tick - 1
                pulse_fields = dict(fields, id=f"{record['id']}/pulse/{pulse}",
                                    source_id=record['id'], pulse=pulse,
                                    pitch=alternate if pulse % 2 else record['pitch'],
                                    authored_velocity=record['velocity'], velocity=attack['velocity'])
                events.append(dict(pulse_fields, type='note_on',
                                   **clock(performed['start'] + Fraction(tick, 960))))
                events.append(dict(pulse_fields, type='note_off',
                                   **clock(performed['start'] + Fraction(tick + length, 960))))
                tick += length
                pulse += 1
        else:
            if len(events) + 2 > 200000:
                raise ValueError('native score plan exceeds 200000 events; split the arrangement')
            events.append(attack)
            events.append(dict(fields, type='note_off', **release))
        slide = None
        if record.get('slide'):
            if record['string'] is None:
                raise ValueError(f"{record['id']}: slide needs resolved string/fret")
            following = next_beat.get(f"{record['occurrence']}/{record['beat']}")
            target = next((r for r in beat_notes.get(following['id'], [])
                           if r['string'] == record['string']), None) if following else None
            if target is not None:
                slide = (int(target['start'] * 960) - int(record['start'] * 960),
                         target['fret'] - record['fret'])
        for tick, value in (() if repetition is not None else _pitch_controls(record, ticks, slide)):
            # TG slide lookup stays anchored to the written beat, unlike bend,
            # bar and vibrato. Refuse controls preceding a grace-delayed main.
            at = (record['start'] if slide is not None else performed['start']) + Fraction(tick, 960)
            if at < performed['start']:
                technique = 'grace' if performed['grace'] else 'stroke' if performed.get('stroke') is not None else 'swing'
                raise ValueError(f"{record['id']}: {technique} with slide controls before the main attack is unsupported")
            if at > cursor:
                raise ValueError(f"{record['id']}: pitch control exceeds the arrangement")
            events.append(dict(fields, type='pitch', semitones=(value - 64) * 3 / 16,
                               bend_value=value, **clock(at)))
            if len(events) > 200000:
                raise ValueError('native score plan exceeds 200000 events; split the arrangement')
        for segment in chain:
            position = {key: segment[key] for key in ('id', 'occurrence', 'pattern', 'beat', 'note', 'track', 'voice',
                        'ch', 'pitch', 'instrument', 'source_instrument', 'instrument_inherited', 'volume', 'velocity', 'string', 'fret')}
            position.update({key: segment[key] for key in ('play_id', 'source_occurrence', 'source_order',
                            'source_measure', 'source_pattern', 'source_note_id', 'source_beat_id',
                            'measure_play_id', 'source_local_at', 'source_row', 'source_end_row',
                            'stroke', 'pick_stroke', 'fade_in', 'chord', 'tapping', 'slapping', 'popping') if key in segment})
            position.update(clock(segment['start']), end=_pair(segment['end']), end_frame=clock(segment['end'])['frame'],
                            local_at=_pair(segment['local_at']), row=_pair(segment['row']), end_row=_pair(segment['end_row']),
                            attack_id=record['id'], tied_in=segment['id'] in incoming, tied_out=segment['id'] in outgoing)
            if gate_effect or performed['let_ring'] or performed['grace'] or performed['swing'] or performed.get('context') or performed.get('stroke') is not None:
                position['sounding_end'] = _pair(sounding_end)
            if performed.get('context'):
                position.update(sounding_start=_pair(performed['start']), sounding_start_frame=onset['frame'])
            if performed.get('stroke') is not None:
                position.update(sounding_start=_pair(performed['start']), sounding_start_frame=onset['frame'],
                                stroke_delay=_pair(Fraction(performed['stroke'], 960)))
            if performed['swing']:
                position.update(sounding_start=_pair(performed['start']),
                                sounding_start_frame=onset['frame'], swing=performed['swing'])
            if 'play_id' in segment:
                position.update(sounding_start=_pair(performed['start']), sounding_end=_pair(sounding_end),
                                sounding_start_frame=onset['frame'])
            if performed['grace']:
                position.update(sounding_start=_pair(performed['start']),
                                sounding_start_frame=onset['frame'],
                                grace_start=_pair(performed['grace']['start']),
                                grace_end=_pair(performed['grace']['end']))
            if gate_effect:
                position['gate_effect'] = gate_effect
            positions.append(position)
    priority = {'note_off': 0, 'note_on': 1, 'pitch': 2}
    events.sort(key=lambda event: (event['frame'], priority[event['type']], event['id']))
    _context_schedule(events, timeline)
    positions.sort(key=lambda position: (Fraction(*position['at']), position['id']))
    end = clock(cursor)
    diagnostics = ['Residual raw note/instrument cells are backing playback, not duplicated in score events.'] if raw_actions else []
    midi_fades = []
    if any(release['midi_fade'] is not None for release in releases.values()):
        ordinals = _source_ordinals(timeline)
        midi_fades = [dict(id=identity, track=by_id[identity]['track'], ordinal=ordinals[identity],
                          **release['midi_fade'])
                      for identity, release in releases.items() if release['midi_fade'] is not None]
        midi_fades.sort(key=lambda fade: fade['ordinal'])
        streams = fade_expression_streams(midi_fades, timeline['track_order'], cursor)
        _fade_gain_events(events, streams, clock, cursor, raw_actions)
    return {'version': 1, 'sample_rate': sample_rate, 'tempo': tempo, 'row_step': _pair(step),
            'duration': {'quarters': end['at'], 'seconds': end['seconds'], 'frames': end['frame']},
            'occurrences': occurrences, 'events': events, 'positions': positions, 'diagnostics': diagnostics,
            'midi_fades': midi_fades,
            **_tempo_fields(tempo, tempos)}
