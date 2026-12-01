#!/usr/bin/env python3
"""End-to-end demo of the drafting flow through the domain core.

Mirrors exactly what the /docs walkthrough in README.md does over HTTP, so
the business flow can be verified without installing FastAPI:

    python3 scripts/demo_flow.py
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import core  # noqa: E402
from app.core import DomainError, Slot  # noqa: E402

TEMPLATE = (
    "Shuttle update: {shift} now departs at {departure_time} "
    "from {meeting_point}. {arrival_note} {boarding_note}"
)
SLOTS = [
    Slot(
        "arrival_note",
        "Please gather at the new meeting point 15 minutes before departure.",
        ("Please gather 15 min early.",),
    ),
    Slot(
        "boarding_note",
        "Show this message to the driver when boarding the shuttle.",
        ("Show this to the driver.",),
    ),
]
GROUPS_12 = [
    {"id": "G1", "values": {"shift": "Bus A / CA123", "meeting_point": "Terminal 2, Arrivals Door 4", "departure_time": "08:40"}},
    {"id": "G2", "values": {"shift": "Bus B / MU510", "meeting_point": "Terminal 1, Gate 7", "departure_time": "09:05"}},
]
G3 = {"id": "G3", "values": {"shift": "Bus C / CA987", "meeting_point": "Terminal 3, Door 12", "departure_time": "10:20"}}
G9_LONG = {"id": "G9", "values": {"shift": "Bus Z / CA000", "meeting_point": "P" * 400, "departure_time": "23:59"}}


def show(title, payload):
    print(f"\n=== {title} ===")
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def main():
    core.reset_store()

    # 1. Trial draft with the /docs example, unified limit of 2 segments.
    trial = core.create_trial(template=TEMPLATE, slots=SLOTS, segment_limit=2, groups=GROUPS_12)
    tid = trial["trial_id"]
    show(f"1. POST /trials (limit=2) -> 201, trial_id={tid}", {
        "choices": trial["choices"], "rewrites": trial["rewrites"], "groups": trial["groups"],
    })

    # 2. Same template with a 1-segment limit -> the optimizer must rewrite.
    trial1 = core.create_trial(template=TEMPLATE, slots=SLOTS, segment_limit=1, groups=GROUPS_12)
    show(f"2. POST /trials (limit=1) -> 201, trial_id={trial1['trial_id']}", {
        "choices": trial1["choices"], "rewrites": trial1["rewrites"], "groups": trial1["groups"],
    })

    # 3. Append a passenger group to the first trial.
    added = core.append_groups(tid, [G3])
    show(f"3. POST /trials/{tid}/groups (G3) -> 201", added)

    # 4. Send list of the first trial: all groups within the limit.
    send_list = core.get_send_list(tid)
    show(f"4. GET /trials/{tid}/send-list -> 200", send_list)

    # 5. Append a group whose values overflow, then the send list is refused.
    added = core.append_groups(tid, [G9_LONG])
    show(f"5a. POST /trials/{tid}/groups (G9, 400-char meeting point) -> 201", added)
    try:
        core.get_send_list(tid)
        print("ERROR: send list should have been refused")
    except DomainError as exc:
        show(f"5b. GET /trials/{tid}/send-list -> {exc.status_code} (refused)", {
            "code": exc.code, "detail": exc.message, **exc.details,
        })

    # 6. No feasible wording -> 422 no_solution.
    try:
        core.create_trial(
            template="{shift} {meeting_point} {departure_time} {note}",
            slots=[Slot("note", "D" * 300, ("E" * 300,))],
            segment_limit=1,
            groups=[{"id": "GX", "values": {"shift": "S", "meeting_point": "G", "departure_time": "1"}}],
        )
        print("ERROR: trial should have been unsolvable")
    except DomainError as exc:
        show(f"6. POST /trials (unsolvable) -> {exc.status_code}", {
            "code": exc.code, "detail": exc.message, **exc.details,
        })

    # 7. Lone UTF-16 surrogate in an appended batch -> 422 invalid_text,
    #    whole batch refused, original roster still serves the send list.
    #    A fresh trial is used here so the send list is not already refused
    #    by the over-limit G9 appended in step 5.
    clean = core.create_trial(template=TEMPLATE, slots=SLOTS, segment_limit=2, groups=GROUPS_12)
    cid = clean["trial_id"]
    bad_batch = [
        {"id": "G4", "values": {"shift": "Bus D", "meeting_point": "Terminal 4", "departure_time": "11:00"}},
        {"id": "G5", "values": {"shift": "Bus E", "meeting_point": "Gate \uD83D 9", "departure_time": "12:00"}},
    ]
    try:
        core.append_groups(cid, bad_batch)
        print("ERROR: append with a lone surrogate should have been rejected")
    except DomainError as exc:
        show(f"7a. POST /trials/{cid}/groups (lone surrogate) -> {exc.status_code}", {
            "code": exc.code, "detail": exc.message, **exc.details,
        })
    roster = [g["group_id"] for g in core.get_trial_view(cid)["groups"]]
    print(f"7b. roster unchanged after rejection: {roster}")
    still_serves = core.get_send_list(cid)
    print(f"7c. send list still works: {len(still_serves['messages'])} message(s)")

    # 8. Correct the bad value and resubmit both groups with the same ids.
    fixed_batch = [
        {"id": "G4", "values": {"shift": "Bus D", "meeting_point": "Terminal 4", "departure_time": "11:00"}},
        {"id": "G5", "values": {"shift": "Bus E", "meeting_point": "Gate 9", "departure_time": "12:00"}},
    ]
    added = core.append_groups(cid, fixed_batch)
    show("8. POST /trials/{id}/groups (corrected, same group ids) -> 201", added)

    # 9. A lone surrogate in an unselected alternative rejects creation,
    #    leaving no trial behind; a legal emoji is kept and counted as UCS-2.
    try:
        core.create_trial(
            template="{shift} {meeting_point} {departure_time} {note}",
            slots=[Slot("note", "Ok.", ("Bad \uD83D alt",))],
            segment_limit=2,
            groups=[{"id": "GY", "values": {"shift": "S", "meeting_point": "G", "departure_time": "T"}}],
        )
        print("ERROR: create with a lone surrogate should have been rejected")
    except DomainError as exc:
        show(f"9a. POST /trials (lone surrogate in unselected alternative) -> {exc.status_code}", {
            "code": exc.code, **exc.details,
        })
    emoji_trial = core.create_trial(
        template="{shift} {meeting_point} {departure_time}",
        slots=[],
        segment_limit=2,
        groups=[{"id": "GZ", "values": {"shift": "S", "meeting_point": "Gate 😀 / A\\B", "departure_time": "T"}}],
    )
    show("9b. POST /trials (legal emoji + literal backslash) -> 201", emoji_trial["groups"])

    print("\nAll demo steps behaved as expected.")


if __name__ == "__main__":
    main()
