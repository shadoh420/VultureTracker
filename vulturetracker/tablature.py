"""Exact, optional score events over residual tracker cells (score.version = 1).

There is one authoring document. ``patterns`` contains residual tracker commands;
``score.patterns[name].beats`` owns its generated attacks/releases. Never save the
projected cells back as source. Existing songs without ``score`` are unchanged.

Times are reduced [numerator, denominator] quarter notes. A score pattern has
``row_step`` and ``beats``. Each beat is {id, track, voice, at, written, notes};
written is {value: 1|2|4|8|16|32|64, dots: 0..2, tuplet: [enters,times]}.
Optional beat.text is an anchored plain-text annotation (up to 4096 characters).
An empty notes list is a rest. Notes are {id, pitch, string?, fret?, instrument?,
volume?, velocity?, spelling?, channel?, staccato?, palm_mute?, let_ring?, dead?, vibrato?, slide?, bend?,
tremolo_bar?, ghost?, accent?, heavy_accent?, hammer?, harmonic?, trill?, tremolo_picking?, grace?,
fade_in?, tapping?, slapping?, popping?};
trill is {fret, value: 4|8|16|32|64}, picking is {value: 8|16|32}.
Grace is {fret, value: 16|32|64, velocity, transition?: none|slide|bend|hammer,
on_beat?: bool, dead?: bool}; transition is notation only. It requires explicit
source instrument state; generated attacks share the authored score volume.
Repetition needs explicit head velocity and keeps logical note ownership while
emitting unique head-id/pulse/index attacks. Curves contain points with integer position 0..12 and value
0..12 for bend or -12..12 for tremolo_bar. Pitch is VT/IT's 0..119, string is 1-based. Missing fingering
is assigned deterministically; null string/fret keeps an unplayable pitch visible.
Dynamics retain authored velocity; affected attacks require explicit MIDI velocity
and derive a separate performed value. Hammer modifies the next same-string/voice
attack via its nearest written predecessor, including tied continuations.
Tracks are {tuning: [pitches, high string first], channels: [zero-based indices],
capo: -24..24, max_fret: 0..36 (default 29), instrument: 1..99, name?: str,
color?: '#rrggbb', clef?: treble|bass|alto|tenor|percussion,
key?: {fifths: -7..7, mode: major|minor}, stem?: auto|up|down}.
Optional track.lyrics is {from_measure: 1..2147483647, text: str<=65536};
raw text and line endings remain authoritative. Written-view anchors are
derived per occurrence, not persisted or added to playback events.
Clef/key/stem/color are notation metadata only; they never transpose or retune
playback. Beat.stem optionally overrides Track.stem. Omitted/null note.spelling
means automatic spelling; a non-null spelling is an explicit checked step/alter.
Tracks permit 1..25 strings. Optional note.channel overrides its fingering's
playback channel, preserving tracker channel identity during explicit adoption.
MIDI bank128 identifies bounded percussion tracks: zero tuning/capo, authored
keys1..100, string as lane and fret equal to key. Guitar max_fret does not bound
drum keys. Rhythm/dynamics, grace hits and tremolo rolls are admitted;
unqualified pitched techniques refuse.
Promoted beats carry duration_source: tracker_boundary: notation inferred from
the next attack/note-off, not a claim about an instrument's audible decay.
``order_ids`` names each existing order occurrence. Ties are {from: {occurrence,
note}, to: {occurrence,note}}. Note and beat IDs are unique within a pattern.
Optional ``measures`` entries are {id, from: {occurrence,at}, to: {occurrence,at},
meter: [numerator,denominator], marker?: {title, color?: '#rrggbb'}}. Markers are
anchored to the measure start. Bounds, exact meter length and overlap are checked
against the compiled timing map; optional swing is none/eighth/sixteenth.
Optional repeat_open/repeat_close/endings use the opt-in repeat_projection
backing/plan pair; public linear callers refuse them until they adopt that pair.
Key changes are not yet supported.

Pure edit payloads (all replacements/patches leave their input unchanged):
  track_set: {op, track: id, value: complete track}
  track_delete: {op, track: id, remove_notes?: bool}
  measure_set: {op, measure: complete {id,from,to,meter}}
  measure_delete: {op, measure: id}
  beat_set: {op, pattern: name, beat: complete beat, row_step?: fraction}
  beat_delete: {op, pattern, beat: id, remove_ties?: bool}
  note_set: {op, pattern, beat: id, note: {id, ...changed fields}}
  note_delete: {op, pattern, beat: id, note: id, remove_ties?: bool}
  tie_set: {op, from: {occurrence,note}, to: {occurrence,note}}
  tie_delete: {op, from: {occurrence,note}, to?: {occurrence,note}}
note_set with string/fret computes pitch; with pitch alone preserves or repairs
fingering. Explicit incompatible pitch and fingering is refused. track_set keeps
pitches and repairs fingering. No automatic migration of legacy notes occurs.
Deleting a tied note/beat refuses by default. Explicit remove_ties: true removes
only incident ties; surviving continuations become attacks. Pitch/channel/voice/
instrument/volume changes that break a tie refuse atomically, never silently
retune the other notes. tie_delete removes only its explicitly selected edge.
track_delete refuses any used track unless remove_notes: true explicitly removes
all its beats/rests and incident ties. It never removes raw cells, channels,
samples/instruments or measure anchors. Measure changes only edit exact notation
boundaries; they do not stretch notes or alter tempo. Per-measure tempo remains
unsupported; absolute raw T commands supply the shared tempo map.

The first playback slice requires row_step == module.speed / 24; no regridding.
Unrepresentable timing, unsupported techniques/flow and conflicting ownership
raise ValueError before persistence. Two voices and exact ties are supported;
overlapping notes must have independent channels. Reused patterns must have the
same generated cells in every occurrence. Occurrence-dependent projections are
refused with a make-unique instruction. This is not full TuxGuitar parity.
"""
import copy
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from fractions import Fraction
import re
import struct

from .model import Cell, Pattern, Module, NOTE_OFF, NOTE_CUT
from .notation import parse_cell, format_cell

from .score_schema import (
    Projection, RepeatProjection, _has_repeats, _guard_repeat_projection, _int, _id, _keys,
    _fraction, _pair, TempoClock, _tempo_commands, _raw_tempos, _tempo_fields, tempo_edit,
    _edit_row, duration_quarters, _channels, _pattern_names, _track, is_percussion, _fingering,
    _resolved_notes, _beat_strokes, _cohort_key, _beat_cohorts, _stamp_cohorts,
    _has_distinct_cohorts, _require_single_cohorts, _move_voice_cohort, _cohort_strokes,
    _validate_chord, _clear_removed_chords, _validate_grace, validate_score, _check_beat_span,
    _IT_PITCH, _IT_REPETITION, _IT_TECHNIQUES, _SPLIT_UNSAFE, _SPLIT_BOUNDARY_UNSAFE,
    _validate_measure_timeline, _score_timeline, _new_score, _beat, MEASURE_ACTIONS, _fresh_id
)
from .score_plan import (
    _written_ticks, _legacy_duration, _repeat_visits, _repeat_backing, _repeat_timeline,
    repeat_projection, resolve_source_region, _slide_controls, _pitch_controls,
    _performed_velocities, _harmonic_layers, _swing_timing, _stroke_delays, _performed_releases,
    _performed_conflicts, _context_source_reason, _source_ordinals, _context_schedule,
    _lyric_tokens, _lyrics_projection, authoring_view, _authoring_view, pattern_authoring_view,
    playback_plan, fade_expression_streams, _fade_gain_events, _playback_plan
)
from .score_it import (
    sampled_timing_projection, project_score, _project_score, _project_harmonic_layers,
    _project_layer_retirements, _project_pitch_controls, _project_fade_controls,
    _project_performed_attacks, _project_performed_releases, _project_repeated_score
)
from .score_edits import (
    _repair_fingering, validate_tuning_preset, score_template, new_score_song, track_command,
    apply_score_edit, _delete_incident_ties, transform_native_selections,
    translate_native_pattern_edits, translate_pattern_edits, resize_beat, _written_for,
    promote_pattern, _local_id, _split_written, _place_measure_bounds, _repair_duration_ties,
    _place_score_beat, _fit_score_beat, _set_duration_range, _grow_free_measure, _set_duration_free,
    _resize_free_anchored, _remove_unused_voice, _clean_beats, _keep_tied_strings, _retune_track,
    _tg_transpose_strings, _transpose_score, _insert_rest, _insert_rest_free, _crop_phrase_curve,
    _split_moved_beat, _check_reflow_gates, _move_beats, _score_range, _unique_range,
    _range_selection, _shift_range_pitch, _shift_range_strings, _range_expression,
    _check_range_strings, _stem_group, _set_stem_group, _range_score_command, _matrix_entry,
    score_command, capture_native_clipboard, paste_native_clipboard, _check_clipboard_track_kinds,
    _clipboard_beats, _clipboard_tracks, remap_score_clipboard, _clipboard_silences,
    capture_score_clipboard, _check_paste_split_gates, _paste_score_span, _paste_tg_cohorts,
    paste_score_clipboard, transfer_score_voice, move_beat, move_note, _release_moves, score_view,
    tracker_staff_groups, raw_note_view, native_raw_note_view, tg_quarter_tempo, measure_errors,
    _automatic_free, independent_score_occurrences, prepare_score_measures, measure_units,
    measure_segment, measure_command, apply_structure_edit
)
