"""Score document schema, validation, tempo clock, timelines, and cohorts."""
import copy
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from fractions import Fraction
from .notation import format_cell


@dataclass
class Projection:
    patterns: list
    raw_patterns: list = field(default_factory=list)
    owners: dict = field(default_factory=dict)
    positions: list = field(default_factory=list)
    diagnostics: list = field(default_factory=list)
    orders: list | None = None  # Only standalone repeat export replaces the authored order sequence.
    channel_parents: dict = field(default_factory=dict)  # Export-only harmonic lanes -> authored channel.

@dataclass
class RepeatProjection:
    """Disposable backing and schedule; callers must adopt both atomically."""
    patterns: list
    orders: list
    plan: dict
    source_view: dict

def _has_repeats(song):
    return any(m.get('repeat_open') or m.get('repeat_close') or m.get('endings')
               for m in song.get('score', {}).get('measures', []))

def _guard_repeat_projection(song):
    if _has_repeats(song):
        raise ValueError('repeat/endings require adopting repeat_projection backing and plan together')

def _int(value, low, high, where):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{where}: expected integer {low}..{high}')
    return value

def _id(value, where):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', value):
        raise ValueError(f'{where}: expected a 1..80 character identifier')
    return value

def _keys(value, allowed, where):
    if not isinstance(value, dict):
        raise ValueError(f'{where}: expected a mapping')
    if set(value) - set(allowed):
        raise ValueError(f'{where}: unsupported fields {sorted(set(value) - set(allowed), key=str)}')

def _fraction(value, where, positive=False):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f'{where}: expected [numerator, denominator]')
    a = _int(value[0], 1 if positive else 0, 1000000, where)
    b = _int(value[1], 1, 1000000, where)
    return Fraction(a, b)

def _pair(value):
    return [value.numerator, value.denominator]

class TempoClock:
    """Exact piecewise quarter/second clock, built once per plan.

    ``tempos`` is the optional plan list of {at: [n,d], bpm: 32..255}.
    Entries start at zero and strictly increase. Coordinates stay JSON-safe;
    potentially large Fraction second prefixes are kept only inside Python.
    Public queries accept nonnegative int/Fraction values or exact pairs.
    """
    def __init__(self, tempo, tempos=None):
        tempo = _int(tempo, 32, 255, 'tempo')
        if tempos is None:
            tempos = [{'at': [0, 1], 'bpm': tempo}]
        if not isinstance(tempos, list) or not 1 <= len(tempos) <= 200000:
            raise ValueError('tempos: expected 1..200000 changes')
        self._ats, self._bpms, self._seconds = [], [], []
        for change in tempos:
            _keys(change, ('at', 'bpm'), 'tempo change')
            pair = change.get('at')
            if (not isinstance(pair, list) or len(pair) != 2 or
                    any(type(x) is not int or not 0 <= x <= 2**53 - 1 for x in pair) or pair[1] == 0):
                raise ValueError('tempo change at: expected a nonnegative JSON-safe fraction pair')
            at, bpm = Fraction(*pair), _int(change.get('bpm'), 32, 255, 'tempo change bpm')
            if not self._ats and at != 0 or self._ats and at <= self._ats[-1]:
                raise ValueError('tempos must start at zero and strictly increase')
            seconds = (self._seconds[-1] + (at - self._ats[-1]) * Fraction(60, self._bpms[-1])
                       if self._ats else Fraction(0))
            self._ats.append(at)
            self._bpms.append(bpm)
            self._seconds.append(seconds)

    @staticmethod
    def _exact(value):
        if isinstance(value, (list, tuple)) and len(value) == 2 and all(type(x) is int for x in value) and value[1] > 0:
            value = Fraction(*value)
        if not isinstance(value, (int, Fraction)) or isinstance(value, bool) or value < 0:
            raise ValueError('clock coordinate must be a nonnegative exact fraction')
        return Fraction(value)

    def seconds_at(self, quarter):
        quarter = self._exact(quarter)
        i = bisect_right(self._ats, quarter) - 1
        return self._seconds[i] + (quarter - self._ats[i]) * Fraction(60, self._bpms[i])

    def quarters_at(self, seconds):
        seconds = self._exact(seconds)
        i = bisect_right(self._seconds, seconds) - 1
        return self._ats[i] + (seconds - self._seconds[i]) * Fraction(self._bpms[i], 60)

    def tempo_at(self, quarter):
        return self._bpms[bisect_right(self._ats, self._exact(quarter)) - 1]

def _tempo_commands(raw_patterns, step):
    """Source bindings, once per pattern, including redundant T commands."""
    result = []
    for pattern in raw_patterns:
        for index, row in enumerate(pattern.rows):
            commands = [(ch, cell.param) for ch, cell in enumerate(row) if cell.effect == 20]
            if len(commands) > 1:
                raise ValueError(f'{pattern.name} row {index}: multiple T commands on one row')
            if commands:
                ch, bpm = commands[0]
                if type(bpm) is not int or not 32 <= bpm <= 255:
                    raise ValueError(f'{pattern.name}: raw tempo/speed/flow unsupported; only absolute T20..FF is supported')
                lane = pattern.lanes.get((index, ch))
                result.append(dict(pattern=pattern.name, row=index, ch=ch, at=_pair(index * step), bpm=bpm,
                                   automation=lane[1] if lane and lane[0] == 'e' else None))
    return result

def _raw_tempos(timeline, raw_patterns, tempo, *, commands=None):
    """Resolve absolute T commands in occurrence order without changing source."""
    commands = _tempo_commands(raw_patterns, timeline['step']) if commands is None else commands
    rows = {pattern.name: [] for pattern in raw_patterns}
    for command in commands:
        rows[command['pattern']].append((command['row'], command['bpm']))
    result = [{'at': [0, 1], 'bpm': _int(tempo, 32, 255, 'module.tempo')}]
    for occurrence in timeline['occurrences']:
        origin = Fraction(*occurrence['at'])
        for row, bpm in rows[occurrence['pattern']]:
            at = origin + row * timeline['step']
            if at == 0:
                result[0]['bpm'] = bpm
            elif bpm != result[-1]['bpm']:
                result.append({'at': _pair(at), 'bpm': bpm})
    return result

def _tempo_fields(tempo, tempos):
    # A row-zero override still carries its map; plan.tempo retains module.tempo.
    return {} if tempos == [{'at': [0, 1], 'bpm': tempo}] else {'tempos': tempos}

def tempo_edit(song, raw_patterns, edit):
    """Return residual Pattern cell edits for one tempo_set action; mutate nothing.

    Payload: {op:'tempo_set', occurrence, at:[n,d], bpm:int|null,
    scope?:'occurrence'|'pattern'}. Omitted scope means occurrence-only.
    State owns revision, approval, history and publication checks.
    """
    _keys(edit, ('op', 'occurrence', 'at', 'bpm', 'scope'), 'tempo edit')
    if edit.get('op') != 'tempo_set' or 'bpm' not in edit:
        raise ValueError('tempo edit requires op tempo_set and bpm (integer or null)')
    bpm = edit['bpm']
    if bpm is not None:
        _int(bpm, 32, 255, 'tempo bpm')
    scope = edit.get('scope', 'occurrence')
    if scope not in ('occurrence', 'pattern'):
        raise ValueError('tempo scope must be occurrence or pattern')
    identity = _id(edit.get('occurrence'), 'tempo occurrence')
    at = _fraction(edit.get('at'), 'tempo at')
    timeline = _score_timeline(song, raw_patterns)
    occurrence = next((o for o in timeline['occurrences'] if o['id'] == identity), None)
    if occurrence is None:
        raise ValueError(f'unknown tempo occurrence {identity}')
    name = occurrence['pattern']
    if scope == 'occurrence' and sum(o['pattern'] == name for o in timeline['occurrences']) > 1:
        raise ValueError(f'{name}: occurrence-only tempo edit affects a reused pattern; Make unique first '
                         'or choose pattern scope explicitly')
    row = at / timeline['step']
    index = next(i for i, p in enumerate(raw_patterns) if p.name == name)
    pattern = raw_patterns[index]
    if row.denominator != 1 or not 0 <= row < len(pattern.rows):
        raise ValueError(f'{name}: tempo at must resolve to an integral row inside the pattern')
    row = int(row)
    commands = _tempo_commands(raw_patterns, timeline['step'])
    existing = next((c for c in commands if c['pattern'] == name and c['row'] == row), None)
    if existing is not None:
        ch = existing['ch']
        if existing['automation'] is not None:
            raise ValueError(f'{name} row {row}: tempo is owned by automation lane {existing["automation"]}; '
                             'edit the lane or use MAKE EDITABLE first')
        if bpm == existing['bpm']:
            return []
    elif bpm is None:
        return []
    else:
        ch = next((ch for ch, cell in enumerate(pattern.rows[row])
                   if cell.effect == 0 and cell.param == 0 and
                   pattern.lanes.get((row, ch), (None,))[0] != 'e'), None)
        if ch is None:
            raise ValueError(f'{name} row {row}: no free unowned effect column for tempo')
    cell = copy.copy(pattern.rows[row][ch])
    cell.effect, cell.param = (0, 0) if bpm is None else (20, bpm)
    return [(index, [dict(row=row, ch=ch, cell=format_cell(cell))])]

def _edit_row(value, rows, where, *, endpoint=False):
    """An integer grid address or an exact row pair; floats never enter authoring."""
    if type(value) is int:
        return Fraction(_int(value, 1 if endpoint else 0, rows if endpoint else rows - 1, where))
    value = _fraction(value, where, positive=endpoint)
    if value > rows or (not endpoint and value == rows):
        raise ValueError(f'{where}: outside pattern row bounds')
    return value

def duration_quarters(written):
    """Exact written duration, retaining spelling separately in the document."""
    _keys(written, ('value', 'dots', 'tuplet'), 'written duration')
    value = _int(written.get('value'), 1, 64, 'duration value')
    if value not in (1, 2, 4, 8, 16, 32, 64):
        raise ValueError('duration value: expected a power of two through 64')
    dots = _int(written.get('dots', 0), 0, 2, 'duration dots')
    division = _fraction(written.get('tuplet', [1, 1]), 'duration tuplet', True)
    return Fraction(4, value) * (2 - Fraction(1, 2 ** dots)) / division

def _channels(song):
    value = song.get('module', {}).get('channels', 0)
    return len(value) if isinstance(value, list) else _int(value, 1, 64, 'module.channels')

def _pattern_names(song):
    return {str(k) for k in song.get('patterns', {})}

def _track(score, beat):
    try:
        return score['tracks'][beat['track']]
    except (KeyError, TypeError):
        raise ValueError(f"beat {beat.get('id')}: unknown track") from None

def is_percussion(track):
    """TG channel-bank authority; a percussion clef alone does not retune notes."""
    return isinstance(track.get('midi'), dict) and track['midi'].get('bank') == 128

def _fingering(track, note, used=()):
    """Keep a valid assignment, otherwise minimum fret then string; no transpose."""
    pitch = _int(note.get('pitch'), 0, 119, 'note pitch')
    capo, top = track.get('capo', 0), track.get('max_fret', 29)
    string, fret = note.get('string'), note.get('fret')
    if is_percussion(track):
        if not 1 <= pitch <= 100:
            return None, None  # Raw previews may contain keys outside authored admission.
        if type(string) is int and 1 <= string <= len(track['channels']) and string not in used:
            return string, pitch
        if note.get('channel') in track['channels']:
            lane = track['channels'].index(note['channel']) + 1
            if lane not in used:
                return lane, pitch
        lane = next((i for i in range(1, len(track['channels']) + 1) if i not in used), None)
        return (lane, pitch) if lane is not None else (None, None)
    if (type(string) is int and 1 <= string <= len(track['tuning']) and
            type(fret) is int and 0 <= fret <= top and
            track['tuning'][string - 1] + capo + fret == pitch and string not in used):
        return string, fret
    choices = [(pitch - p - capo, i + 1) for i, p in enumerate(track['tuning'])
               if i + 1 not in used and 0 <= pitch - p - capo <= top]
    if choices:
        fret, string = min(choices)
        return string, fret
    return None, None

def _resolved_notes(score, beat):
    track, used = _track(score, beat), set()
    out = []
    for original in beat['notes']:
        note = dict(original)
        # Explicit assignments take priority over automatic assignments in a chord.
        others = {n['string'] for n in beat['notes'] if n is not original and n.get('string') is not None}
        string, fret = _fingering(track, note, used | others)
        if original.get('string') is not None:
            string, fret = original['string'], original['fret']
        if string is None:
            available = [i for i in range(1, len(track['channels']) + 1) if i not in used | others]
            if not available:
                raise ValueError(f"beat {beat['id']}: more simultaneous notes than track channels")
            lane = available[0]
        else:
            lane = string
        if lane in used:
            raise ValueError(f"beat {beat['id']}: simultaneous notes share string/channel {lane}")
        used.add(lane)
        note.update(string=string, fret=fret, channel=note.get('channel', track['channels'][lane - 1]))
        if note.get('trill') is not None:
            if string is None:
                raise ValueError(f"note {note['id']}: trill needs resolved string/fret")
            alternate = track['tuning'][string - 1] + track.get('capo', 0) + note['trill']['fret']
            if not 0 <= alternate <= 119:
                raise ValueError(f"note {note['id']}: trill alternate exceeds native pitch range 0..119")
        if note.get('grace') is not None:
            _validate_grace(note['grace'], track)
            if string is None:
                raise ValueError(f"note {note['id']}: grace needs resolved string/fret")
            pitch = track['tuning'][string - 1] + track.get('capo', 0) + note['grace']['fret']
            if not 0 <= pitch <= 119:
                raise ValueError(f"note {note['id']}: grace exceeds native pitch range 0..119")
        out.append(note)
    return out

def _beat_strokes(beat):
    """Shared TG beat metadata; null and omission both mean none."""
    stroke, pick = beat.get('stroke'), beat.get('pick_stroke')
    if stroke is not None:
        _keys(stroke, ('direction', 'value'), 'beat stroke')
        if stroke.get('direction') not in ('up', 'down'):
            raise ValueError('beat stroke direction must be up or down')
        if type(stroke.get('value')) is not int or stroke['value'] not in (4, 8, 16, 32, 64):
            raise ValueError('beat stroke value must be 4, 8, 16, 32 or 64')
    if pick is not None and pick not in ('up', 'down'):
        raise ValueError('beat pick_stroke must be up or down')
    return stroke, pick

def _cohort_key(beat):
    """One TGBeat's voices; distinct beats may legally share an onset."""
    return beat['track'], _fraction(beat['at'], 'beat at'), beat.get('cohort', 0)

def _beat_cohorts(beats):
    groups = {}
    for beat in beats:
        groups.setdefault(_cohort_key(beat), []).append(beat)
    return [groups[key] for key in sorted(groups, key=lambda key: (key[1], key[2]))]

def _stamp_cohorts(groups, *, keep_single=False):
    """Save stable collision order after moving existing group objects."""
    counts = {}
    totals = {}
    for group in groups:
        key = _cohort_key(group[0])[:2]
        totals[key] = totals.get(key, 0) + 1
    for group in groups:
        key = _cohort_key(group[0])[:2]
        if keep_single and totals[key] == 1:
            continue
        rank = counts.get(key, 0)
        counts[key] = rank + 1
        for beat in group:
            if rank:
                beat['cohort'] = rank
            else:
                beat.pop('cohort', None)

def _has_distinct_cohorts(beats):
    onsets = {}
    for beat in beats:
        key = _cohort_key(beat)
        ranks = onsets.setdefault(key[:2], set())
        ranks.add(key[2])
        if len(ranks) > 1:
            return True
    return False

def _require_single_cohorts(beats, operation):
    if _has_distinct_cohorts(beats):
        raise ValueError(f'{operation} does not yet preserve independent coincident beat groups; no changes applied')

def _move_voice_cohort(beats, beat, destination):
    """TG moveVoicePrecise joins the first destination TGBeat, not its old rank."""
    source = [b for b in beats if _cohort_key(b) == _cohort_key(beat)]
    targets = _beat_cohorts(b for b in beats if b is not beat and b['track'] == beat['track']
                            and Fraction(*b['at']) == destination)
    target = targets[0] if targets else []
    others = [b for b in source if b is not beat]
    shared = _cohort_strokes(source)[_cohort_key(beat)]
    inherited = _cohort_strokes(target)[_cohort_key(target[0])] if target else {}
    transferred = dict(inherited)
    unique_sounding = not any(b['notes'] for b in others)
    if unique_sounding:
        for key, value in shared.items():
            if key in transferred and transferred[key] != value:
                raise ValueError(f'moving voice has conflicting {key} at its destination group')
            transferred[key] = value
    texts = [{b['text'] for b in group if b.get('text')} for group in (source, target)]
    if any(len(values) > 1 for values in texts):
        raise ValueError('moving voice cannot preserve conflicting per-voice text in one group')
    source_text, target_text = (next(iter(values), None) for values in texts)
    if not others and source_text is not None:
        if target_text is not None and target_text != source_text:
            raise ValueError('moving voice has conflicting text at its destination group')
        target_text = source_text
    occupied = [b for b in target if b.get('voice', 0) == beat.get('voice', 0)]
    if any(b['notes'] or b.get('stem', 'auto') != 'auto' or 'duration_source' in b for b in occupied):
        raise ValueError('moving voice would replace a sounding or annotated destination voice')
    rank = target[0].get('cohort', 0) if target else 0
    for other in occupied:
        beats.remove(other)
    target = [b for b in target if b not in occupied] + [beat]
    for members, values, text in ((others, {} if unique_sounding else shared, source_text),
                                  (target, transferred, target_text)):
        for member in members:
            for key in ('chord', 'stroke', 'pick_stroke', 'text'):
                member.pop(key, None)
            member.update(copy.deepcopy(values))
        if members and text is not None:
            min(members, key=lambda b: b.get('voice', 0))['text'] = text
    beat['at'] = _pair(destination)
    beat.pop('cohort', None)
    if rank:
        beat['cohort'] = rank

def _cohort_strokes(beats):
    """Resolve sparse shared metadata without mutating the authored voices."""
    cohorts = {}
    for beat in beats:
        values = cohorts.setdefault(_cohort_key(beat), {})
        for key, value in zip(('stroke', 'pick_stroke', 'chord'), (*_beat_strokes(beat), beat.get('chord'))):
            if value is not None:
                if key in values and values[key] != value:
                    raise ValueError(f"{beat['id']}: conflicting {key} across the shared beat cohort")
                values[key] = value
    return cohorts

def _validate_chord(chord, track):
    if chord is None:
        return
    if is_percussion(track):
        raise ValueError('percussion chord diagrams and diagram-to-notes are unsupported')
    _keys(chord, ('name', 'first_fret', 'frets'), 'beat chord')
    if not isinstance(chord.get('name'), str) or len(chord['name']) > 4096:
        raise ValueError('beat chord name must be a string of at most 4096 characters')
    maximum = track.get('max_fret', 29)
    first = _int(chord.get('first_fret'), 0, maximum, 'beat chord first_fret')
    frets = chord.get('frets')
    if not isinstance(frets, list) or len(frets) != len(track['tuning']):
        raise ValueError('beat chord frets must have one entry per track string')
    for fret in frets:
        _int(fret, -1, maximum, 'beat chord fret')
    positive = [f for f in frets if f > 0]
    resolved = first or max(1, min(positive, default=1))
    if any(not resolved <= fret <= resolved + 4 for fret in positive):
        raise ValueError('beat chord positive frets must fit its explicit/resolved five-fret window')

def _clear_removed_chords(before, after):
    """Final sounding-note removal clears shared annotations, not existing rests."""
    for name, spec in before.get('score', {}).get('patterns', {}).items():
        sounding = {_cohort_key(b) for b in spec['beats'] if b['notes']}
        beats = after.get('score', {}).get('patterns', {}).get(name, {}).get('beats', [])
        remaining = {_cohort_key(b) for b in beats if b['notes']}
        removed = sounding - remaining
        for beat in beats:
            if _cohort_key(beat) in removed:
                beat.pop('chord', None)

def _validate_grace(grace, track):
    _keys(grace, ('fret', 'value', 'velocity', 'transition', 'on_beat', 'dead'), 'grace')
    _int(grace.get('fret'), 1 if is_percussion(track) else 0,
         100 if is_percussion(track) else track.get('max_fret', 29), 'grace fret')
    _int(grace.get('velocity'), 0, 127, 'grace velocity')
    if type(grace.get('value')) is not int or grace['value'] not in (16, 32, 64):
        raise ValueError('grace value must be 16, 32 or 64')
    if grace.get('transition', 'none') not in ('none', 'slide', 'bend', 'hammer'):
        raise ValueError('grace transition must be none, slide, bend or hammer')
    for flag in ('on_beat', 'dead'):
        if flag in grace and type(grace[flag]) is not bool:
            raise ValueError(f'grace {flag} must be boolean')

def validate_score(song):
    """Validate source shape and identity. Projection additionally checks cells/timing."""
    if 'score' not in song:
        return
    score = song['score']
    _keys(score, ('version', 'tracks', 'patterns', 'order_ids', 'ties', 'measures', 'metadata'), 'score')
    if 'metadata' in score:
        _keys(score['metadata'], ('title', 'artist', 'album', 'author', 'date', 'copyright', 'writer', 'transcriber', 'comments'), 'score metadata')
        for key, value in score['metadata'].items():
            if not isinstance(value, str) or len(value) > (8000 if key == 'comments' else 200) or '\x00' in value:
                raise ValueError(f'score metadata {key}: expected text of at most {8000 if key == "comments" else 200} characters without NUL')
    _int(score.get('version'), 1, 1, 'score.version')
    tracks, patterns = score.get('tracks'), score.get('patterns')
    if not isinstance(tracks, dict) or not isinstance(patterns, dict):
        raise ValueError('score: tracks and patterns must be mappings')
    if len(tracks) > 64 or len(patterns) > 254:
        raise ValueError('score: track/pattern capacity exceeded')
    channel_count, owned_channels = _channels(song), set()
    for key, track in tracks.items():
        _id(key, 'track id')
        _keys(track, ('tuning', 'channels', 'capo', 'max_fret', 'instrument', 'name', 'color', 'clef', 'key', 'stem', 'midi', 'lyrics',
                      'solo_mute'), f'track {key}')
        if track.get('solo_mute', 'solo') not in ('solo', 'mute'):   # TuxGuitar's track solo/mute flag (notation metadata)
            raise ValueError(f'track {key}: solo_mute must be solo or mute')
        tuning, channels = track.get('tuning'), track.get('channels')
        if not isinstance(tuning, list) or not 1 <= len(tuning) <= 25:
            raise ValueError(f'track {key}: tuning needs 1..25 strings')
        if not isinstance(channels, list) or len(channels) != len(tuning):
            raise ValueError(f'track {key}: one channel per string is required')
        for pitch in tuning:
            _int(pitch, 0, 119, f'track {key} tuning')
        for channel in channels:
            _int(channel, 0, channel_count - 1, f'track {key} channel')
            if channel in owned_channels:
                raise ValueError(f'track {key}: channel {channel} is already assigned')
            owned_channels.add(channel)
        _int(track.get('capo', 0), -24, 24, f'track {key} capo')
        _int(track.get('max_fret', 29), 0, 36, f'track {key} max_fret')
        _int(track.get('instrument'), 1, 99, f'track {key} instrument')
        if 'lyrics' in track:
            lyrics = track['lyrics']
            _keys(lyrics, ('from_measure', 'text'), f'track {key} lyrics')
            _int(lyrics.get('from_measure'), 1, 2147483647, f'track {key} lyrics from_measure')
            if not isinstance(lyrics.get('text'), str) or len(lyrics['text']) > 65536:
                raise ValueError(f'track {key} lyrics text must be a string of at most 65536 characters')
        if 'midi' in track:
            _keys(track['midi'], ('program', 'bank', 'source_pan', 'source_volume'), f'track {key} MIDI')
            _int(track['midi'].get('program'), 0, 127, f'track {key} MIDI program')
            _int(track['midi'].get('bank', 0), 0, 16383, f'track {key} MIDI bank')
            for field in ('pan', 'volume'):
                if 'source_' + field in track['midi']:
                    binding = track['midi']['source_' + field]
                    _keys(binding, ('value', 'mixer_' + field), f'track {key} MIDI source_{field}')
                    _int(binding.get('value'), 0, 127, f'track {key} MIDI source_{field} value')
                    _int(binding.get('mixer_' + field), 0, 64, f'track {key} MIDI source_{field} mixer_{field}')
        if is_percussion(track) and (any(tuning) or track.get('capo', 0) != 0):
            raise ValueError(f'track {key}: percussion requires zero tuning and capo')
        if 'name' in track and (not isinstance(track['name'], str) or len(track['name']) > 80):
            raise ValueError(f'track {key}: invalid name')
        if 'color' in track and (not isinstance(track['color'], str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', track['color'])):
            raise ValueError(f'track {key}: color must be #rrggbb')
        if 'clef' in track and track['clef'] not in ('treble', 'bass', 'alto', 'tenor', 'percussion'):
            raise ValueError(f'track {key}: unsupported clef')
        if 'stem' in track and track['stem'] not in ('auto', 'up', 'down'):
            raise ValueError(f'track {key}: stem must be auto, up or down')
        if 'key' in track:
            signature = track['key']
            _keys(signature, ('fifths', 'mode'), f'track {key} key signature')
            _int(signature.get('fifths'), -7, 7, f'track {key} key fifths')
            if signature.get('mode', 'major') not in ('major', 'minor'):
                raise ValueError(f'track {key}: key mode must be major or minor')
    orders, order_ids = song.get('orders', []), score.get('order_ids')
    if not isinstance(order_ids, list) or len(order_ids) != len(orders):
        raise ValueError('score.order_ids must identify every order occurrence')
    for identity in order_ids:
        _id(identity, 'order occurrence')
    if len(set(order_ids)) != len(order_ids):
        raise ValueError('score.order_ids contains duplicate identities')
    measures, measure_ids = score.get('measures', []), set()
    if not isinstance(measures, list) or len(measures) > 12800:
        raise ValueError('score.measures must be a bounded list')
    for measure in measures:
        if isinstance(measure, dict) and 'tempo' in measure:
            raise ValueError('measure tempo changes are unsupported by shared playback; use module.tempo for a song-wide change')
        _keys(measure, ('id', 'from', 'to', 'meter', 'marker', 'swing',
                        'repeat_open', 'repeat_close', 'endings', 'line_break', 'double_bar', 'staff', 'tempo_unit'), 'measure')
        if 'tempo_unit' in measure:
            # TuxGuitar's written tempo: `value` beats of `base` (dotted or not) per minute. Notation only; the
            # performed quarter tempo stays the shared tempo map's, and the TG writer checks the two agree.
            unit = measure['tempo_unit']
            _keys(unit, ('base', 'dotted', 'value'), 'measure tempo_unit')
            if unit.get('base') not in (1, 2, 4, 8, 16, 32, 64) or type(unit.get('dotted', False)) is not bool:
                raise ValueError('measure tempo_unit needs base 1, 2, 4, 8, 16, 32 or 64 and boolean dotted')
            _int(unit.get('value'), 1, 10000, 'measure tempo_unit value')
        if type(measure.get('line_break', False)) is not bool:
            raise ValueError('measure line_break must be boolean')
        if type(measure.get('double_bar', False)) is not bool:
            raise ValueError('measure double_bar must be boolean')
        staff = measure.get('staff', {})   # per-track clef/key changes from this measure, as TuxGuitar stores them
        if not isinstance(staff, dict):
            raise ValueError('measure staff must map tracks to clef/key changes')
        for tid, change in staff.items():
            if tid not in score.get('tracks', {}) or not isinstance(change, dict) or not change:
                raise ValueError(f'measure staff {tid!r}: an existing track with a clef or key change')
            _keys(change, ('clef', 'key'), f'measure staff {tid}')
            if 'clef' in change and change['clef'] not in ('treble', 'bass', 'alto', 'tenor', 'percussion'):
                raise ValueError(f'measure staff {tid}: unsupported clef')
            if 'key' in change:
                _keys(change['key'], ('fifths', 'mode'), f'measure staff {tid} key')
                _int(change['key'].get('fifths'), -7, 7, f'measure staff {tid} key fifths')
                if change['key'].get('mode', 'major') not in ('major', 'minor'):
                    raise ValueError(f'measure staff {tid}: key mode must be major or minor')
        if measure.get('swing', 'none') not in ('none', 'eighth', 'sixteenth'):
            raise ValueError('measure swing must be none, eighth or sixteenth')
        if type(measure.get('repeat_open', False)) is not bool:
            raise ValueError('measure repeat_open must be boolean')
        _int(measure.get('repeat_close', 0), 0, 100, 'measure repeat_close')
        endings = measure.get('endings', [])
        if not isinstance(endings, list) or len(endings) > 8:
            raise ValueError('measure endings must be a list of unique pass numbers 1..8')
        for ending in endings:
            _int(ending, 1, 8, 'measure ending')
        if len(set(endings)) != len(endings):
            raise ValueError('measure endings must be unique')
        identity = _id(measure.get('id'), 'measure id')
        if identity in measure_ids:
            raise ValueError(f'duplicate measure id {identity}')
        measure_ids.add(identity)
        if 'marker' in measure:
            marker = measure['marker']
            _keys(marker, ('title', 'color'), f'measure {identity} marker')
            if not isinstance(marker.get('title'), str) or not 1 <= len(marker['title']) <= 4096:
                raise ValueError(f'measure {identity}: marker title needs 1..4096 characters')
            if 'color' in marker and (not isinstance(marker['color'], str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', marker['color'])):
                raise ValueError(f'measure {identity}: marker color must be #rrggbb')
        for side in ('from', 'to'):
            endpoint = measure.get(side)
            _keys(endpoint, ('occurrence', 'at'), f'measure {side}')
            if endpoint.get('occurrence') not in order_ids:
                raise ValueError(f'measure {identity}: unknown occurrence')
            _fraction(endpoint.get('at'), f'measure {identity} {side}')
        meter = measure.get('meter')
        if not isinstance(meter, list) or len(meter) != 2:
            raise ValueError(f'measure {identity}: meter is [numerator, denominator]')
        _int(meter[0], 1, 64, 'meter numerator')
        denominator = _int(meter[1], 1, 64, 'meter denominator')
        if denominator not in (1, 2, 4, 8, 16, 32, 64):
            raise ValueError('meter denominator must be a power of two through 64')
    note_ids = {}
    for name, spec in patterns.items():
        if not isinstance(name, str) or name not in _pattern_names(song):
            raise ValueError(f'score pattern {name}: no matching tracker pattern')
        _keys(spec, ('row_step', 'beats'), f'score pattern {name}')
        _fraction(spec.get('row_step'), f'{name} row_step', True)
        beats = spec.get('beats')
        if not isinstance(beats, list) or len(beats) > 12800:
            raise ValueError(f'{name}: beats must be a bounded list')
        ids, notes = set(), {}
        for beat in beats:
            _keys(beat, ('id', 'track', 'voice', 'at', 'written', 'notes', 'duration_source', 'stem', 'text',
                         'stroke', 'pick_stroke', 'chord', 'cohort'), f'{name} beat')
            identity = _id(beat.get('id'), 'beat id')
            if identity in ids:
                raise ValueError(f'{name}: duplicate beat id {identity}')
            ids.add(identity)
            if 'text' in beat and (not isinstance(beat['text'], str) or len(beat['text']) > 4096):
                raise ValueError(f'beat {identity}: text must be a string of at most 4096 characters')
            track = _track(score, beat)
            _int(beat.get('voice', 0), 0, 1, f'beat {identity} voice')
            _int(beat.get('cohort', 0), 0, 127, f'beat {identity} cohort')
            _fraction(beat.get('at'), f'beat {identity} at')
            _beat_strokes(beat)
            if is_percussion(track) and any(beat.get(k) is not None for k in ('stroke', 'pick_stroke')):
                raise ValueError(f'beat {identity}: percussion stroke/pick_stroke is unsupported')
            _validate_chord(beat.get('chord'), track)
            duration_quarters(beat.get('written'))
            if 'duration_source' in beat and beat['duration_source'] != 'tracker_boundary':
                raise ValueError(f'beat {identity}: unknown duration_source')
            if 'stem' in beat and beat['stem'] not in ('auto', 'up', 'down'):
                raise ValueError(f'beat {identity}: stem must be auto, up or down')
            if not isinstance(beat.get('notes'), list) or len(beat['notes']) > 25:
                raise ValueError(f'beat {identity}: notes must be a list of at most 25')
            for note in beat['notes']:
                _keys(note, ('id', 'pitch', 'string', 'fret', 'instrument', 'volume', 'velocity', 'spelling', 'channel',
                             'staccato', 'palm_mute', 'let_ring', 'dead', 'vibrato', 'bend', 'tremolo_bar', 'slide',
                             'ghost', 'accent', 'heavy_accent', 'hammer', 'harmonic',
                             'trill', 'tremolo_picking', 'grace', 'fade_in', 'tapping', 'slapping', 'popping'), 'note')
                if is_percussion(track):
                    _int(note.get('pitch'), 1, 100, f'note {note.get("id")} percussion key')
                    unsupported = [k for k in ('vibrato', 'slide',
                        'hammer', 'fade_in', 'tapping', 'slapping', 'popping')
                        if note.get(k)]
                    unsupported += [k for k in ('spelling', 'bend', 'tremolo_bar', 'harmonic',
                                               'trill') if note.get(k) is not None]
                    if unsupported:
                        raise ValueError(f'note {note.get("id")}: unsupported percussion technique {unsupported[0]}')
                if note.get('grace') is not None:
                    _validate_grace(note['grace'], track)
                repetitions = []
                for effect, rates in (('trill', (4, 8, 16, 32, 64)),
                                      ('tremolo_picking', (8, 16, 32))):
                    repetition = note.get(effect)
                    if repetition is None:
                        continue
                    repetitions.append(effect)
                    _keys(repetition, ('fret', 'value') if effect == 'trill' else ('value',), effect)
                    value = repetition.get('value')
                    if type(value) is not int or value not in rates:
                        raise ValueError(f'{effect}: unsupported repetition value')
                    if effect == 'trill':
                        _int(repetition.get('fret'), 0, track.get('max_fret', 29), 'trill fret')
                if repetitions and (len(repetitions) > 1 or
                        any(note.get(k) for k in ('dead', 'slide', 'hammer', 'vibrato')) or
                        any(note.get(k) is not None for k in ('bend', 'tremolo_bar'))):
                    raise ValueError('repetition conflicts with bend, tremolo_bar, slide, hammer, dead, vibrato or another repetition')
                if note.get('harmonic') is not None:
                    harmonic = note['harmonic']
                    _keys(harmonic, ('type', 'data'), 'harmonic')
                    if harmonic.get('type') not in ('natural', 'artificial', 'tapped', 'pinch', 'semi'):
                        raise ValueError('harmonic: unsupported type')
                    _int(harmonic.get('data', 0), 0, 5, 'harmonic data')
                for effect in ('staccato', 'palm_mute', 'let_ring', 'dead', 'vibrato', 'slide', 'ghost', 'accent', 'heavy_accent', 'hammer', 'fade_in', 'tapping', 'slapping', 'popping'):
                    if effect in note and type(note[effect]) is not bool:
                        raise ValueError(f'note {note.get("id")}: {effect} must be boolean')
                if sum(bool(note.get(k)) for k in ('tapping', 'slapping', 'popping')) > 1:
                    raise ValueError('tapping, slapping and popping are mutually exclusive per note')
                if note.get('let_ring') and (note.get('staccato') or note.get('palm_mute')):
                    raise ValueError('let_ring conflicts with staccato or palm_mute')
                for effect in ('bend', 'tremolo_bar'):
                    curve = note.get(effect)
                    if curve is None:
                        continue
                    _keys(curve, ('points',), effect)
                    points = curve.get('points')
                    if not isinstance(points, list) or len(points) > 129:
                        raise ValueError(f'{effect}: points must contain at most 129 entries')
                    previous = -1
                    for point in points:
                        _keys(point, ('position', 'value'), effect + ' point')
                        position = _int(point.get('position'), 0, 12, effect + ' position')
                        _int(point.get('value'), -12 if effect == 'tremolo_bar' else 0, 12, effect + ' value')
                        if position < previous:
                            raise ValueError(f'{effect}: point positions must be nondecreasing')
                        previous = position
                nid = _id(note.get('id'), 'note id')
                if nid in notes:
                    raise ValueError(f'{name}: duplicate note id {nid}')
                notes[nid] = (beat, note)
                pitch = _int(note.get('pitch'), 0, 119, f'note {nid} pitch')
                if (note.get('string') is None) != (note.get('fret') is None):
                    raise ValueError(f'note {nid}: string and fret must both be present or null')
                if note.get('string') is not None:
                    string = _int(note['string'], 1, len(track['tuning']), f'note {nid} string')
                    fret = _int(note['fret'], 1 if is_percussion(track) else 0,
                                100 if is_percussion(track) else track.get('max_fret', 29), f'note {nid} fret')
                    if track['tuning'][string - 1] + track.get('capo', 0) + fret != pitch:
                        raise ValueError(f'note {nid}: fingering does not match pitch')
                if 'instrument' in note:
                    _int(note['instrument'], 0, 99, f'note {nid} instrument')
                if 'channel' in note:
                    channel = _int(note['channel'], 0, channel_count - 1, f'note {nid} channel')
                    if channel not in track['channels']:
                        raise ValueError(f'note {nid}: playback channel must belong to its track')
                if 'volume' in note:
                    _int(note['volume'], 0, 64, f'note {nid} volume')
                if 'velocity' in note:
                    _int(note['velocity'], 0, 127, f'note {nid} velocity')
                if note.get('spelling') is not None:
                    spelling = note['spelling']
                    _keys(spelling, ('step', 'alter'), f'note {nid} spelling')
                    if spelling.get('step') not in ('C', 'D', 'E', 'F', 'G', 'A', 'B'):
                        raise ValueError(f'note {nid}: invalid spelling step')
                    alter = _int(spelling.get('alter', 0), -2, 2, f'note {nid} accidental')
                    if ('C D EF G A B'.index(spelling['step']) + alter) % 12 != pitch % 12:
                        raise ValueError(f'note {nid}: spelling does not match pitch')
            _resolved_notes(score, beat)
        _cohort_strokes(beats)
        note_ids[name] = notes
    ties = score.get('ties', [])
    if not isinstance(ties, list) or len(ties) > 12800:
        raise ValueError('score.ties must be a bounded list')
    incoming, outgoing = set(), set()
    for tie in ties:
        _keys(tie, ('from', 'to'), 'tie')
        linked = []
        for side, seen in (('from', outgoing), ('to', incoming)):
            endpoint = tie.get(side)
            _keys(endpoint, ('occurrence', 'note'), f'tie {side}')
            occurrence, nid = endpoint.get('occurrence'), endpoint.get('note')
            if not isinstance(occurrence, str) or occurrence not in order_ids:
                raise ValueError(f'tie {side}: unknown occurrence')
            name = str(orders[order_ids.index(occurrence)])
            if not isinstance(nid, str) or nid not in note_ids.get(name, {}):
                raise ValueError(f'tie {side}: unknown note {nid}')
            key = (occurrence, nid)
            if key in seen:
                raise ValueError(f'tie {side}: duplicate endpoint {key}')
            seen.add(key)
            beat, note = note_ids[name][nid]
            resolved = next(n for n in _resolved_notes(score, beat) if n['id'] == nid)
            linked.append((note['pitch'], beat['track'], beat.get('voice', 0), resolved['channel'],
                           note.get('instrument', _track(score, beat)['instrument']), note.get('volume')))
        if linked[0] != linked[1]:
            raise ValueError('tie continuity would change (pitch/channel/voice/instrument/volume); '
                             'remove or edit the tie explicitly before changing its note')

def _check_beat_span(beat, start, end, length, voices):
    """Same bounds/voice rule in row projection and exact quarter coordinates."""
    if not 0 <= start < end <= length:
        raise ValueError(f"beat {beat['id']}: outside pattern; split written duration and use a tie")
    spans = voices.setdefault((beat['track'], beat.get('voice', 0)), [])
    if any(start < b and a < end for a, b in spans):
        raise ValueError(f"beat {beat['id']}: overlapping beats in the same voice")
    spans.append((start, end))

_IT_PITCH = ('bend', 'tremolo_bar', 'vibrato', 'slide')

_IT_REPETITION = ('trill', 'tremolo_picking')

_IT_TECHNIQUES = ('staccato', 'palm_mute', 'dead', 'let_ring', 'ghost', 'accent', 'heavy_accent', 'hammer', 'harmonic', 'grace', 'fade_in') + _IT_PITCH + _IT_REPETITION

# Most effects are evaluated once on a tie chain; generated continuations do
# not repeat their attack notation. Clipped fragments have separate rules.
_SPLIT_UNSAFE = tuple(key for key in _IT_TECHNIQUES if key not in ('ghost', 'accent', 'heavy_accent'))

# Slide targets the next written beat, including a generated tied continuation.
_SPLIT_BOUNDARY_UNSAFE = ('slide',)

def _validate_measure_timeline(score, occurrence_spans):
    """Shared exact measure checks for strict IT projection and native planning."""
    spans = []
    for measure in score.get('measures', []):
        endpoints = []
        for side in ('from', 'to'):
            endpoint = measure[side]
            start, length = occurrence_spans[endpoint['occurrence']]
            offset = _fraction(endpoint['at'], 'measure position')
            if offset > length:
                raise ValueError(f"measure {measure['id']}: endpoint outside pattern")
            endpoints.append(start + offset)
        start, end = endpoints
        meter = measure['meter']
        # A span longer than the meter is an overfull bar, as TuxGuitar's free-edit mode leaves one (flagged by
        # measure_errors); a shorter span is refused.
        if end - start < Fraction(4 * meter[0], meter[1]):
            raise ValueError(f"measure {measure['id']}: exact span does not match its meter")
        if any(start < b and a < end for a, b, _ in spans):
            raise ValueError(f"measure {measure['id']}: overlapping measures")
        spans.append((start, end, measure))
    return spans

def _score_timeline(song, raw_patterns):
    """Validated musical coordinates, independent of IT cells or sample frames."""
    validate_score(song)
    if 'score' not in song:
        raise ValueError('exact score timeline requires a score')
    score = song['score']
    step = Fraction(_int(song.get('module', {}).get('speed', 6), 1, 255, 'module.speed'), 24)
    channels = _channels(song)
    patterns = {p.name: p for p in raw_patterns}
    if len(patterns) != len(raw_patterns):
        raise ValueError('playback plan: duplicate compiled pattern names')
    pattern_beats, written_overlap_channels = {}, set()
    for name, spec in score['patterns'].items():
        if name not in patterns:
            raise ValueError(f'{name}: raw pattern is missing')
        if _fraction(spec['row_step'], 'row_step', True) != step:
            raise ValueError(f'{name}: row_step must equal module.speed/24; raw timing cannot be reinterpreted')
        # Validate even unused authored patterns; expand occurrence identity later.
        voices, channel_spans, timed = {}, {}, []
        cohorts = _cohort_strokes(spec['beats'])
        for beat in spec['beats']:
            at = _fraction(beat['at'], 'beat at')
            beat = dict(beat, **cohorts[_cohort_key(beat)])
            end = at + duration_quarters(beat['written'])
            _check_beat_span(beat, at, end, len(patterns[name].rows) * step, voices)
            notes = _resolved_notes(score, beat)
            for note in notes:
                channel_spans.setdefault(note['channel'], []).append((at, end, note['id'], beat.get('voice', 0)))
            timed.append((beat, at, end, notes))
        for channel, intervals in channel_spans.items():
            intervals.sort()
            active = []
            for current in intervals:
                active = [previous for previous in active if previous[1] > current[0]]
                if any(previous[3] == current[3] for previous in active):
                    raise ValueError(f'{name}/{current[2]}: overlapping score notes in the same voice require independent channels')
                if active:
                    written_overlap_channels.add(channel)
                active.append(current)
        pattern_beats[name] = timed
    for pattern in raw_patterns:
        if any(len(row) != channels for row in pattern.rows):
            raise ValueError(f'{pattern.name}: raw channel count does not match module.channels')
    cursor, occurrences, spans = Fraction(0), [], {}
    for identity, name in zip(score['order_ids'], map(str, song.get('orders', []))):
        if name not in patterns:
            raise ValueError('playback plan: order skips/ends/jumps and missing patterns are unsupported')
        length = len(patterns[name].rows) * step
        if not length:
            raise ValueError(f'{name}: empty raw pattern')
        spans[identity] = (cursor, length)
        occurrences.append({'id': identity, 'pattern': name, 'at': _pair(cursor), 'duration': _pair(length)})
        cursor += length
    measures = _validate_measure_timeline(score, spans)
    records, beats, by_id, raw_actions = [], [], {}, []
    for occurrence in occurrences:
        oid, name = occurrence['id'], occurrence['pattern']
        start, _ = spans[oid]
        for beat, at, end, notes in pattern_beats.get(name, []):
            base = dict(occurrence=oid, pattern=name, beat=beat['id'], track=beat['track'],
                        voice=beat.get('voice', 0), start=start + at, end=start + end,
                        local_at=at, row=at / step, end_row=end / step)
            base.update({key: copy.deepcopy(beat[key]) for key in ('stroke', 'pick_stroke', 'chord', 'cohort')
                         if beat.get(key) is not None})
            beats.append(dict(base, id=f"{oid}/{beat['id']}", rest=not beat['notes'],
                              written=copy.deepcopy(beat['written']),
                              stem=beat.get('stem', _track(score, beat).get('stem', 'auto')),
                              **({'duration_source': beat['duration_source']} if 'duration_source' in beat else {})))
            for note in notes:
                if len(records) >= 100000:
                    raise ValueError('playback plan exceeds 100000 note occurrences; split the arrangement')
                record = dict(base, id=f"{oid}/{note['id']}", note=note['id'], ch=note['channel'],
                              pitch=note['pitch'], source_instrument=note.get('instrument', _track(score, beat)['instrument']),
                              volume=note.get('volume'), velocity=note.get('velocity'), string=note['string'], fret=note['fret'])
                record.update({k: True for k in ('staccato', 'palm_mute', 'let_ring', 'dead', 'vibrato', 'slide',
                                                'ghost', 'accent', 'heavy_accent', 'hammer') if note.get(k)})
                for key in ('fade_in', 'tapping', 'slapping', 'popping'):
                    if key in note:
                        record[key] = note[key]
                record.update({k: copy.deepcopy(note[k]) for k in
                               ('bend', 'tremolo_bar', 'harmonic', 'trill', 'tremolo_picking', 'grace')
                               if note.get(k) is not None})
                records.append(record)
                by_id[record['id']] = record
        for row_index, row in enumerate(patterns[name].rows):
            for channel, cell in enumerate(row):
                if cell.note is not None or cell.instrument:
                    raw_actions.append((start + row_index * step, channel, cell))
    by_channel = {}
    for record in records:
        by_channel.setdefault(record['ch'], []).append(record)
    for channel_records in by_channel.values():
        channel_records.sort(key=lambda r: (r['start'], r['end'], r['id']))
    conflicts = []
    heads = {ch: 0 for ch in by_channel}
    for at, ch, cell in sorted(raw_actions, key=lambda item: (item[0], item[1])):
        active = by_channel.get(ch, [])
        head = heads.get(ch, 0)
        while head < len(active) and active[head]['end'] <= at:
            head += 1
        heads[ch] = head
        if head < len(active) and active[head]['start'] <= at < active[head]['end']:
            record = active[head]
            kind = 'note/release' if cell.note is not None else 'instrument'
            conflicts.append(dict(id=record['id'], occurrence=record['occurrence'], pattern=record['pattern'],
                                  at=_pair(at), row=_pair((at - spans[record['occurrence']][0]) / step), ch=ch,
                                  fields=[field for field, present in (('note', cell.note is not None),
                                          ('instrument', bool(cell.instrument))) if present],
                                  message=f"{record['id']}: raw {kind} conflicts with score sustain at quarter {at}"))
    incoming, outgoing = {}, {}
    for tie in score.get('ties', []):
        left_id = f"{tie['from']['occurrence']}/{tie['from']['note']}"
        right_id = f"{tie['to']['occurrence']}/{tie['to']['note']}"
        if by_id[left_id]['end'] != by_id[right_id]['start']:
            raise ValueError('playback tie endpoints must be adjacent with the same resolved instrument')
        incoming[right_id], outgoing[left_id] = left_id, right_id
    return dict(step=step, duration=cursor, occurrences=occurrences, measures=measures, records=records, beats=beats,
                track_order=list(score['tracks']), written_overlap_channels=written_overlap_channels,
                by_id=by_id, raw_actions=raw_actions, conflicts=conflicts, incoming=incoming, outgoing=outgoing)

def _new_score(song):
    return {'version': 1, 'tracks': {}, 'patterns': {},
            'order_ids': [f'occ_{i + 1}' for i in range(len(song.get('orders', [])))], 'ties': [], 'measures': []}

def _beat(score, pattern, identity):
    try:
        return next(b for b in score['patterns'][pattern]['beats'] if b['id'] == identity)
    except (KeyError, StopIteration, TypeError):
        raise ValueError(f'{pattern}: unknown beat {identity}') from None

MEASURE_ACTIONS = ('measure_add', 'measure_remove', 'measure_clean', 'measure_paste', 'measure_meter', 'measure_move',
                   'measure_unique', 'prepare_measures')

def _fresh_id(used):
    i = 1
    while f'occ_{i}' in used:
        i += 1
    return f'occ_{i}'
