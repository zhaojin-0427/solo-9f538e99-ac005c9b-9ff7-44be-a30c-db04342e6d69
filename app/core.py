"""Domain logic for the shuttle SMS drafting service.

Pure standard library: template validation, wording optimisation, the trial
store and the send-list rules all live here so they can be tested without
the web framework.  ``app.main`` is only a thin HTTP adapter over these
functions.

Business rules
--------------
* A template carries the placeholders ``{shift}``, ``{meeting_point}`` and
  ``{departure_time}`` plus up to 8 optional appended-sentence slots.
* Each slot has a default sentence and 1..3 short alternative rewrites.
* All passenger groups share ONE wording (one chosen option per slot).
* The chosen wording must keep every group's message within the unified
  segment limit (1 or 2); among feasible wordings the number of rewritten
  slots (non-default choices) is minimised.  If none exists -> "no_solution".
* Groups may be appended after the trial; the send list always applies the
  trial's frozen wording to the *current* groups and is refused as a whole
  when any group exceeds the limit.
"""

from __future__ import annotations

import itertools
import re
import string
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from .sms import count_segments

RESERVED_FIELDS = ("shift", "meeting_point", "departure_time")
MAX_SLOTS = 8
MIN_ALTERNATIVES = 1
MAX_ALTERNATIVES = 3
SEGMENT_LIMITS = (1, 2)

# UTF-16 surrogate code-unit range. After JSON decoding a *well-formed*
# surrogate pair ("😀") becomes one astral character (U+1F600), so
# any code point still in this range is an isolated/lone surrogate that can
# neither be encoded as UTF-8 nor serialised to JSON.
SURROGATE_MIN = 0xD800
SURROGATE_MAX = 0xDFFF

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FORMATTER = string.Formatter()


class DomainError(Exception):
    """Business-rule violation carrying an HTTP status code."""

    def __init__(self, status_code: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class Slot:
    """One appended-sentence slot: default wording plus short rewrites."""

    name: str
    default: str
    alternatives: tuple[str, ...]

    def options(self) -> tuple[str, ...]:
        return (self.default, *self.alternatives)


@dataclass
class Trial:
    """A solved trial draft with its frozen wording and current groups."""

    id: str
    template: str
    slots: list[Slot]
    segment_limit: int
    choices: dict[str, int]           # slot name -> chosen option index (0 = default)
    groups: dict[str, dict[str, str]]  # group id -> placeholder values, insertion ordered
    created_at: str


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _template_fields(template: str) -> set[str]:
    try:
        parsed = list(_FORMATTER.parse(template))
    except ValueError as exc:
        raise DomainError(422, "invalid_template", f"template has unbalanced braces: {exc}")
    fields: set[str] = set()
    for _, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if not _NAME_RE.match(field_name):
            raise DomainError(
                422, "invalid_template",
                f"unsupported placeholder {{{field_name}}}: use plain names such as {{shift}}",
            )
        if format_spec:
            raise DomainError(422, "invalid_template", f"format spec not supported: {{{field_name}:{format_spec}}}")
        if conversion:
            raise DomainError(422, "invalid_template", f"conversion not supported: {{{field_name}!{conversion}}}")
        fields.add(field_name)
    return fields


def _validate_slots(slots: list[Slot]) -> None:
    if len(slots) > MAX_SLOTS:
        raise DomainError(422, "too_many_slots", f"at most {MAX_SLOTS} slots are allowed, got {len(slots)}")
    seen: set[str] = set()
    for slot in slots:
        if not _NAME_RE.match(slot.name):
            raise DomainError(422, "invalid_slot", f"invalid slot name {slot.name!r}")
        if slot.name in RESERVED_FIELDS:
            raise DomainError(422, "invalid_slot", f"slot name {slot.name!r} collides with a reserved placeholder")
        if slot.name in seen:
            raise DomainError(422, "invalid_slot", f"duplicate slot name {slot.name!r}")
        seen.add(slot.name)
        if not (MIN_ALTERNATIVES <= len(slot.alternatives) <= MAX_ALTERNATIVES):
            raise DomainError(
                422, "invalid_slot",
                f"slot {slot.name!r} must have {MIN_ALTERNATIVES}..{MAX_ALTERNATIVES} alternative(s)",
            )
        for text in (slot.default, *slot.alternatives):
            if not isinstance(text, str):
                raise DomainError(422, "invalid_slot", f"slot {slot.name!r}: sentences must be strings")


def _validate_template(template: str, slots: list[Slot]) -> None:
    if not isinstance(template, str) or not template.strip():
        raise DomainError(422, "invalid_template", "template must be a non-empty string")
    fields = _template_fields(template)
    missing = [name for name in RESERVED_FIELDS if name not in fields]
    if missing:
        raise DomainError(422, "invalid_template", f"template is missing required placeholder(s): {missing}")
    slot_names = {slot.name for slot in slots}
    unknown = sorted(fields - set(RESERVED_FIELDS) - slot_names)
    if unknown:
        raise DomainError(422, "invalid_template", f"undeclared placeholder(s) in template: {unknown}; declare them as slots")
    unused = [slot.name for slot in slots if slot.name not in fields]
    if unused:
        raise DomainError(422, "invalid_template", f"slot(s) declared but not used in template: {unused}")


def _validate_segment_limit(segment_limit: int) -> None:
    if segment_limit not in SEGMENT_LIMITS:
        raise DomainError(422, "invalid_segment_limit", f"segment_limit must be one of {SEGMENT_LIMITS}")


def _validate_groups(groups: list[dict], existing_ids: set[str]) -> None:
    if not groups:
        raise DomainError(422, "no_groups", "at least one passenger group is required")
    seen: set[str] = set()
    for group in groups:
        gid = group.get("id")
        if not isinstance(gid, str) or not gid.strip():
            raise DomainError(422, "invalid_group", "every group needs a non-empty string id")
        if gid in seen:
            raise DomainError(422, "invalid_group", f"duplicate group id {gid!r} in request")
        if gid in existing_ids:
            raise DomainError(409, "group_exists", f"group {gid!r} already exists in this trial")
        seen.add(gid)
        values = group.get("values")
        if not isinstance(values, dict):
            raise DomainError(422, "invalid_group", f"group {gid!r}: values must be an object")
        missing = [name for name in RESERVED_FIELDS if name not in values]
        if missing:
            raise DomainError(422, "invalid_group", f"group {gid!r}: missing value(s) for {missing}")
        extra = sorted(set(values) - set(RESERVED_FIELDS))
        if extra:
            raise DomainError(422, "invalid_group", f"group {gid!r}: unknown placeholder value(s) {extra}")
        for key, value in values.items():
            if not isinstance(value, str):
                raise DomainError(422, "invalid_group", f"group {gid!r}: value for {key!r} must be a string")


# ---------------------------------------------------------------------------
# Lone-surrogate (broken UTF-16) validation
# ---------------------------------------------------------------------------

def _lone_surrogates(text: str) -> list[int]:
    """Code points of any isolated UTF-16 surrogate code units in *text*."""
    return [ord(ch) for ch in text if SURROGATE_MIN <= ord(ch) <= SURROGATE_MAX]


def _scan_text_fields(fields: list[tuple[str, str]]) -> list[dict]:
    """Scan ``(field_path, text)`` pairs and describe every bad field.

    Returns a list of ``{"field", "code_points"}`` entries; an empty list
    means every string is free of lone surrogate code units.
    """
    offenders = []
    for path, text in fields:
        bad = _lone_surrogates(text)
        if bad:
            offenders.append({"field": path, "code_points": [f"U+{cp:04X}" for cp in bad]})
    return offenders


def _group_text_fields(groups: list[dict], prefix: str) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = []
    for index, group in enumerate(groups):
        gid = group.get("id")
        base = f"{prefix}[{index}]"
        if isinstance(gid, str):
            fields.append((f"{base}.id", gid))
        values = group.get("values")
        if isinstance(values, dict):
            for key in RESERVED_FIELDS:
                value = values.get(key)
                if isinstance(value, str):
                    fields.append((f"{base}.values.{key}", value))
    return fields


def _reject_lone_surrogates(offenders: list[dict]) -> None:
    if offenders:
        raise DomainError(
            422,
            "invalid_text",
            "text contains isolated UTF-16 surrogate code unit(s); "
            "fix the marked field(s) before resubmitting",
            {"fields": offenders},
        )


def _validate_create_text(template: str, slots: list[Slot], groups: list[dict]) -> None:
    """Reject lone surrogates in a trial-creation payload.

    Every supplied string is inspected -- including alternatives the
    optimiser would never choose -- so a rejected request never leaves a
    trial draft behind.
    """
    fields: list[tuple[str, str]] = [("template", template)]
    for index, slot in enumerate(slots):
        fields.append((f"slots[{index}].name", slot.name))
        fields.append((f"slots[{index}].default", slot.default))
        for alt_index, text in enumerate(slot.alternatives):
            fields.append((f"slots[{index}].alternatives[{alt_index}]", text))
    fields.extend(_group_text_fields(groups, "groups"))
    _reject_lone_surrogates(_scan_text_fields(fields))


def _validate_append_text(groups: list[dict]) -> None:
    """Reject lone surrogates in a group-append payload (whole batch or none)."""
    _reject_lone_surrogates(_scan_text_fields(_group_text_fields(groups, "groups")))


# ---------------------------------------------------------------------------
# Composition and measurement
# ---------------------------------------------------------------------------

def compose_message(template: str, slot_texts: dict[str, str], values: dict[str, str]) -> str:
    """Substitute slot choices and group values into the template."""
    return template.format_map({**values, **slot_texts})


def _group_result(trial: Trial, group_id: str, values: dict[str, str]) -> dict:
    slot_texts = {slot.name: slot.options()[trial.choices[slot.name]] for slot in trial.slots}
    message = compose_message(trial.template, slot_texts, values)
    info = count_segments(message)
    return {
        "group_id": group_id,
        "message": message,
        "encoding": info.encoding,
        "units": info.units,
        "segments": info.segments,
        "within_limit": info.segments <= trial.segment_limit,
    }


# ---------------------------------------------------------------------------
# Wording optimisation
# ---------------------------------------------------------------------------

def _combos_of_weight(option_counts: list[int], weight: int):
    """Yield option-index vectors with exactly *weight* non-default choices.

    Deterministic order: slot order, then alternative order.
    """
    n = len(option_counts)
    for positions in itertools.combinations(range(n), weight):
        pools = [range(1, option_counts[pos]) for pos in positions]
        for picks in itertools.product(*pools):
            combo = [0] * n
            for pos, pick in zip(positions, picks):
                combo[pos] = pick
            yield combo


def optimize_wording(
    template: str,
    slots: list[Slot],
    groups: list[dict],
    segment_limit: int,
) -> dict[str, int] | None:
    """Find a shared wording with the fewest rewritten slots.

    Returns ``{slot_name: option_index}`` or ``None`` when no wording keeps
    every group within *segment_limit* segments.
    """
    option_counts = [len(slot.options()) for slot in slots]
    for weight in range(len(slots) + 1):
        for combo in _combos_of_weight(option_counts, weight):
            slot_texts = {slot.name: slot.options()[combo[i]] for i, slot in enumerate(slots)}
            if all(
                count_segments(compose_message(template, slot_texts, group["values"])).segments <= segment_limit
                for group in groups
            ):
                return {slot.name: combo[i] for i, slot in enumerate(slots)}
    return None


# ---------------------------------------------------------------------------
# Trial store and use cases
# ---------------------------------------------------------------------------

_TRIALS: dict[str, Trial] = {}


def reset_store() -> None:
    """Drop all trials (test helper)."""
    _TRIALS.clear()


def _get_trial(trial_id: str) -> Trial:
    trial = _TRIALS.get(trial_id)
    if trial is None:
        raise DomainError(404, "trial_not_found", f"trial {trial_id!r} not found")
    return trial


def _trial_view(trial: Trial) -> dict:
    return {
        "trial_id": trial.id,
        "template": trial.template,
        "segment_limit": trial.segment_limit,
        "slots": [
            {"name": slot.name, "default": slot.default, "alternatives": list(slot.alternatives)}
            for slot in trial.slots
        ],
        "choices": {
            slot.name: {
                "option": trial.choices[slot.name],
                "text": slot.options()[trial.choices[slot.name]],
                "is_default": trial.choices[slot.name] == 0,
            }
            for slot in trial.slots
        },
        "rewrites": sum(1 for slot in trial.slots if trial.choices[slot.name] != 0),
        "groups": [_group_result(trial, gid, values) for gid, values in trial.groups.items()],
        "created_at": trial.created_at,
    }


def create_trial(template: str, slots: list[Slot], segment_limit: int, groups: list[dict]) -> dict:
    """Validate, solve the wording, store the trial and return its view."""
    # Broken UTF-16 is checked before any business rule so every surrogate
    # failure is reported uniformly as 422 invalid_text, regardless of where
    # the bad code point sits. Nothing is stored until all checks pass.
    _validate_create_text(template, slots, groups)
    _validate_slots(slots)
    _validate_template(template, slots)
    _validate_segment_limit(segment_limit)
    _validate_groups(groups, existing_ids=set())

    choices = optimize_wording(template, slots, groups, segment_limit)
    if choices is None:
        raise DomainError(
            422, "no_solution",
            "no wording keeps every group within the segment limit",
            {"segment_limit": segment_limit, "group_ids": [g["id"] for g in groups]},
        )

    trial = Trial(
        id="tr_" + uuid.uuid4().hex[:12],
        template=template,
        slots=list(slots),
        segment_limit=segment_limit,
        choices=choices,
        groups={g["id"]: dict(g["values"]) for g in groups},
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    _TRIALS[trial.id] = trial
    return _trial_view(trial)


def get_trial_view(trial_id: str) -> dict:
    return _trial_view(_get_trial(trial_id))


def append_groups(trial_id: str, groups: list[dict]) -> dict:
    """Record additional passenger groups on an existing trial.

    The whole batch is rejected (422 ``invalid_text``) when any group id or
    placeholder value carries an isolated UTF-16 surrogate, and no group is
    recorded so the existing roster stays usable.
    """
    trial = _get_trial(trial_id)
    _validate_append_text(groups)
    _validate_groups(groups, existing_ids=set(trial.groups))
    added = []
    for group in groups:
        trial.groups[group["id"]] = dict(group["values"])
        added.append(_group_result(trial, group["id"], trial.groups[group["id"]]))
    return {"trial_id": trial.id, "added": added, "total_groups": len(trial.groups)}


def get_send_list(trial_id: str) -> dict:
    """Build the send list with the trial's frozen wording.

    The whole list is refused (409) when any current group exceeds the
    trial's segment limit.
    """
    trial = _get_trial(trial_id)
    results = [_group_result(trial, gid, values) for gid, values in trial.groups.items()]
    over_limit = [
        {"group_id": r["group_id"], "segments": r["segments"], "segment_limit": trial.segment_limit}
        for r in results
        if not r["within_limit"]
    ]
    if over_limit:
        raise DomainError(
            409, "segment_limit_exceeded",
            f"{len(over_limit)} group(s) exceed the segment limit; the whole send list is refused",
            {"over_limit": over_limit},
        )
    return {"trial_id": trial.id, "segment_limit": trial.segment_limit, "messages": results}
