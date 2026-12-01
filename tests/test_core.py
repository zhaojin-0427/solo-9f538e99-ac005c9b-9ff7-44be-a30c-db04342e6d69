"""Unit tests for the pure-stdlib core: segment counting and domain logic.

Runnable without any third-party dependency:

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import unittest

from app import core
from app.core import DomainError, Slot
from app.sms import GSM7_BASIC, GSM7_EXTENDED, count_segments

TEMPLATE = "Shuttle {shift} at {departure_time} from {meeting_point}. {note}"


def group(gid, shift="S1", point="Gate 1", time="08:00"):
    return {"id": gid, "values": {"shift": shift, "meeting_point": point, "departure_time": time}}


class TestSegmentCounting(unittest.TestCase):
    def test_basic_gsm7_chars(self):
        info = count_segments("Hello, bus 7!")
        self.assertEqual(info.encoding, "gsm7")
        self.assertEqual(info.units, 13)
        self.assertEqual(info.segments, 1)

    def test_gsm7_basic_table_has_128_chars(self):
        self.assertEqual(len(GSM7_BASIC), 128)
        self.assertEqual(len(GSM7_EXTENDED), 10)

    def test_extended_chars_count_two_units(self):
        for ch in "^{}\\[~]|€\f":
            self.assertEqual(count_segments(ch).units, 2, ch)
        # '~' and '^' are extended, not basic
        self.assertEqual(count_segments("a~b").units, 4)

    def test_gsm7_accented_basic_chars(self):
        self.assertEqual(count_segments("éèùÇØåÉ").encoding, "gsm7")
        self.assertEqual(count_segments("éèùÇØåÉ").units, 7)

    def test_single_segment_boundaries_gsm7(self):
        self.assertEqual(count_segments("a" * 160).segments, 1)
        self.assertEqual(count_segments("a" * 161).segments, 2)

    def test_concat_boundaries_gsm7(self):
        self.assertEqual(count_segments("a" * 306).segments, 2)
        self.assertEqual(count_segments("a" * 307).segments, 3)

    def test_extended_char_not_split_at_boundary(self):
        # 152 + 2 + 152 = 306 units would naively fit 2 segments of 153,
        # but the '{' may not straddle the boundary -> 3 segments.
        text = "a" * 152 + "{" + "a" * 152
        info = count_segments(text)
        self.assertEqual(info.units, 306)
        self.assertEqual(info.segments, 3)

    def test_extended_char_packing_wastes_one_unit(self):
        # 80 euro signs = 160 units -> still a single segment.
        self.assertEqual(count_segments("€" * 80).segments, 1)
        # 81 euro signs = 162 units -> two concatenated segments.
        self.assertEqual(count_segments("€" * 81).segments, 2)

    def test_non_gsm7_char_switches_whole_message_to_ucs2(self):
        info = count_segments("Hello 你好")
        self.assertEqual(info.encoding, "ucs2")
        self.assertEqual(info.units, 8)  # 6 ASCII + 2 CJK, all in UTF-16 code units

    def test_tab_is_not_gsm7(self):
        self.assertEqual(count_segments("a\tb").encoding, "ucs2")

    def test_ucs2_single_segment_boundaries(self):
        self.assertEqual(count_segments("你" * 70).segments, 1)
        self.assertEqual(count_segments("你" * 71).segments, 2)

    def test_ucs2_concat_boundaries(self):
        self.assertEqual(count_segments("你" * 134).segments, 2)
        self.assertEqual(count_segments("你" * 135).segments, 3)

    def test_surrogate_pair_counts_two_units(self):
        info = count_segments("😀")
        self.assertEqual(info.encoding, "ucs2")
        self.assertEqual(info.units, 2)
        self.assertEqual(info.segments, 1)

    def test_surrogate_pair_not_split_at_boundary(self):
        # 66 + 2 + 66 = 134 code units would naively fit 2 segments of 67,
        # but the emoji may not be split -> 3 segments.
        text = "你" * 66 + "😀" + "你" * 66
        info = count_segments(text)
        self.assertEqual(info.units, 134)
        self.assertEqual(info.segments, 3)

    def test_empty_message_is_one_segment(self):
        self.assertEqual(count_segments("").segments, 1)


class TestValidation(unittest.TestCase):
    def setUp(self):
        core.reset_store()

    def test_missing_required_placeholder(self):
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="Bus {shift} from {meeting_point}.",
                slots=[], segment_limit=1, groups=[group("G1")],
            )
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("departure_time", ctx.exception.message)

    def test_undeclared_placeholder_rejected(self):
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift} {meeting_point} {departure_time} {oops}",
                slots=[], segment_limit=1, groups=[group("G1")],
            )
        self.assertEqual(ctx.exception.code, "invalid_template")

    def test_slot_declared_but_unused(self):
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift} {meeting_point} {departure_time}",
                slots=[Slot("note", "a", ("b",))],
                segment_limit=1, groups=[group("G1")],
            )
        self.assertIn("not used", ctx.exception.message)

    def test_too_many_slots(self):
        slots = [Slot(f"s{i}", "x", ("y",)) for i in range(9)]
        template = "{shift} {meeting_point} {departure_time} " + " ".join(
            f"{{s{i}}}" for i in range(9)
        )
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(template=template, slots=slots, segment_limit=1, groups=[group("G1")])
        self.assertEqual(ctx.exception.code, "too_many_slots")

    def test_segment_limit_must_be_1_or_2(self):
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift} {meeting_point} {departure_time}",
                slots=[], segment_limit=3, groups=[group("G1")],
            )
        self.assertEqual(ctx.exception.code, "invalid_segment_limit")

    def test_duplicate_group_ids(self):
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift} {meeting_point} {departure_time}",
                slots=[], segment_limit=1, groups=[group("G1"), group("G1")],
            )
        self.assertEqual(ctx.exception.code, "invalid_group")

    def test_group_missing_value(self):
        bad = {"id": "G1", "values": {"shift": "S1", "meeting_point": "Gate 1"}}
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift} {meeting_point} {departure_time}",
                slots=[], segment_limit=1, groups=[bad],
            )
        self.assertIn("departure_time", ctx.exception.message)

    def test_group_extra_value_rejected(self):
        bad = {"id": "G1", "values": {"shift": "S1", "meeting_point": "G1", "departure_time": "8", "x": "y"}}
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift} {meeting_point} {departure_time}",
                slots=[], segment_limit=1, groups=[bad],
            )
        self.assertIn("unknown", ctx.exception.message)

    def test_unbalanced_braces(self):
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                template="{shift {meeting_point} {departure_time}",
                slots=[], segment_limit=1, groups=[group("G1")],
            )
        self.assertEqual(ctx.exception.status_code, 422)


class TestOptimizer(unittest.TestCase):
    def setUp(self):
        core.reset_store()

    def _create(self, slots, groups, limit=1, template=TEMPLATE):
        return core.create_trial(template=template, slots=slots, segment_limit=limit, groups=groups)

    def test_defaults_used_when_they_fit(self):
        view = self._create([Slot("note", "Ok.", ("Short.",))], [group("G1")])
        self.assertEqual(view["rewrites"], 0)
        self.assertTrue(view["choices"]["note"]["is_default"])

    def test_single_rewrite_when_default_overflows(self):
        # Pad so the default sentence pushes the message past 160 units.
        default = "D" * 140
        alt = "Be early."
        view = self._create([Slot("note", default, (alt,))], [group("G1")])
        self.assertEqual(view["rewrites"], 1)
        self.assertEqual(view["choices"]["note"]["text"], alt)
        self.assertEqual(view["groups"][0]["segments"], 1)

    def test_minimal_rewrites_two_slots_one_needed(self):
        # Slot order matters: the first sufficient single rewrite wins.
        long_default = "D" * 140
        slots = [
            Slot("note", long_default, ("Be early.",)),
            Slot("extra", "E" * 10, ("F" * 10,)),  # same length, no help
        ]
        template = "Shuttle {shift} at {departure_time} from {meeting_point}. {note} {extra}"
        view = self._create(slots, [group("G1")], template=template)
        self.assertEqual(view["rewrites"], 1)
        self.assertEqual(view["choices"]["note"]["option"], 1)
        self.assertEqual(view["choices"]["extra"]["option"], 0)

    def test_shared_wording_must_fit_all_groups(self):
        # G1 fits with the default, G2 (long meeting point) only fits with
        # the rewrite -> the shared wording must rewrite the slot.
        default = "D" * 100
        alt = "Be early."
        g2 = group("G2", point="P" * 80)
        view = self._create([Slot("note", default, (alt,))], [group("G1"), g2])
        self.assertEqual(view["rewrites"], 1)
        self.assertTrue(all(g["within_limit"] for g in view["groups"]))

    def test_two_rewrites_when_one_is_not_enough(self):
        # Base is 33 units; each default is 130 -> 294 total. One rewrite
        # still leaves 173 > 160, so both slots must be rewritten.
        slots = [
            Slot("note", "D" * 130, ("Be early.",)),
            Slot("extra", "E" * 130, ("Pack light.",)),
        ]
        template = "Shuttle {shift} at {departure_time} from {meeting_point}. {note} {extra}"
        view = self._create(slots, [group("G1")], template=template)
        self.assertEqual(view["rewrites"], 2)

    def test_no_solution_reported(self):
        slots = [Slot("note", "D" * 200, ("E" * 200,))]
        with self.assertRaises(DomainError) as ctx:
            self._create(slots, [group("G1")])
        self.assertEqual(ctx.exception.code, "no_solution")
        self.assertEqual(ctx.exception.status_code, 422)

    def test_non_gsm_alternative_avoided_when_gsm_fits(self):
        # Base is 87 units with this group. alt1 contains CJK chars -> flips
        # the whole message to UCS-2 (91 units > 70, over the 1-segment
        # limit); alt2 stays GSM-7 (96 units <= 160) and is chosen.
        default = "D" * 140
        alt_cjk = "早点到。"
        alt_gsm = "Be early."
        g1 = group("G1", point="P" * 60)
        view = self._create([Slot("note", default, (alt_cjk, alt_gsm))], [g1])
        self.assertEqual(view["choices"]["note"]["text"], alt_gsm)
        self.assertEqual(view["groups"][0]["encoding"], "gsm7")

    def test_empty_alternative_drops_sentence(self):
        default = "D" * 140
        view = self._create([Slot("note", default, ("",))], [group("G1")])
        self.assertEqual(view["choices"]["note"]["text"], "")
        self.assertEqual(view["groups"][0]["segments"], 1)


class TestTrialFlow(unittest.TestCase):
    def setUp(self):
        core.reset_store()

    def _trial(self, limit=2):
        slots = [Slot("note", "Please be early.", ("Be early.",))]
        return core.create_trial(
            template=TEMPLATE, slots=slots, segment_limit=limit,
            groups=[group("G1"), group("G2", shift="S2")],
        )

    def test_create_and_inspect(self):
        view = self._trial()
        again = core.get_trial_view(view["trial_id"])
        self.assertEqual(again["trial_id"], view["trial_id"])
        self.assertEqual(len(again["groups"]), 2)
        self.assertEqual(again["segment_limit"], 2)

    def test_unknown_trial_404(self):
        with self.assertRaises(DomainError) as ctx:
            core.get_trial_view("tr_missing")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_append_groups_and_send_list(self):
        view = self._trial()
        tid = view["trial_id"]
        result = core.append_groups(tid, [group("G3", shift="S3")])
        self.assertEqual(result["total_groups"], 3)
        self.assertTrue(result["added"][0]["within_limit"])

        send_list = core.get_send_list(tid)
        self.assertEqual(len(send_list["messages"]), 3)
        ids = [m["group_id"] for m in send_list["messages"]]
        self.assertEqual(ids, ["G1", "G2", "G3"])
        for msg in send_list["messages"]:
            self.assertIn("Shuttle", msg["message"])
            self.assertLessEqual(msg["segments"], 2)

    def test_append_duplicate_group_rejected(self):
        view = self._trial()
        with self.assertRaises(DomainError) as ctx:
            core.append_groups(view["trial_id"], [group("G1")])
        self.assertEqual(ctx.exception.status_code, 409)

    def test_send_list_refused_when_appended_group_overflows(self):
        view = self._trial(limit=1)
        tid = view["trial_id"]
        # This group's values are far too long for one segment.
        core.append_groups(tid, [group("G9", point="P" * 200)])
        with self.assertRaises(DomainError) as ctx:
            core.get_send_list(tid)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "segment_limit_exceeded")
        over = ctx.exception.details["over_limit"]
        self.assertEqual([o["group_id"] for o in over], ["G9"])
        self.assertGreater(over[0]["segments"], 1)

    def test_send_list_uses_frozen_wording(self):
        # Solve with G1 only (default fits), then append a group that would
        # have needed the rewrite: the wording must NOT change.
        slots = [Slot("note", "D" * 100, ("Be early.",))]
        view = core.create_trial(
            template=TEMPLATE, slots=slots, segment_limit=1, groups=[group("G1")],
        )
        self.assertEqual(view["rewrites"], 0)
        tid = view["trial_id"]
        core.append_groups(tid, [group("G2", point="P" * 80)])
        with self.assertRaises(DomainError) as ctx:
            core.get_send_list(tid)
        self.assertEqual(ctx.exception.code, "segment_limit_exceeded")
        # Wording stayed frozen at the default.
        self.assertEqual(core.get_trial_view(tid)["choices"]["note"]["option"], 0)


class TestLoneSurrogateValidation(unittest.TestCase):
    """Isolated UTF-16 surrogate code units must be rejected with 422.

    Such code points survive JSON parsing as Python strings but cannot be
    UTF-8/JSON encoded, which previously raised a 500 and corrupted the
    trial store.
    """

    def setUp(self):
        core.reset_store()

    def _kwargs(self, **overrides):
        kwargs = dict(
            template=TEMPLATE,
            slots=[Slot("note", "Ok.", ("Short.",))],
            segment_limit=2,
            groups=[group("G1")],
        )
        kwargs.update(overrides)
        return kwargs

    def test_create_rejects_surrogate_in_group_value_and_stores_nothing(self):
        bad = {"id": "G1", "values": {"shift": "S1", "meeting_point": "Gate \uD83D 9", "departure_time": "08:00"}}
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(**self._kwargs(groups=[bad]))
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.code, "invalid_text")
        offenders = ctx.exception.details["fields"]
        self.assertEqual(offenders[0]["field"], "groups[0].values.meeting_point")
        self.assertEqual(offenders[0]["code_points"], ["U+D83D"])
        # Rejected creation must leave no trial behind.
        self.assertEqual(core._TRIALS, {})

    def test_create_rejects_lone_low_surrogate(self):
        bad = group("G1", point="Gate \uDC00")
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(**self._kwargs(groups=[bad]))
        self.assertEqual(ctx.exception.code, "invalid_text")
        self.assertIn("U+DC00", ctx.exception.details["fields"][0]["code_points"])

    def test_append_rejects_surrogate_in_group_id(self):
        tid = core.create_trial(**self._kwargs())["trial_id"]
        bad = {"id": "G\uD83D", "values": {"shift": "S2", "meeting_point": "Gate 2", "departure_time": "09:00"}}
        with self.assertRaises(DomainError) as ctx:
            core.append_groups(tid, [bad])
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.code, "invalid_text")
        self.assertEqual(ctx.exception.details["fields"][0]["field"], "groups[0].id")
        view = core.get_trial_view(tid)
        self.assertEqual([g["group_id"] for g in view["groups"]], ["G1"])

    def test_create_rejects_surrogate_in_template(self):
        template = "Shuttle {shift} at {departure_time} from {meeting_point}. \uDFFF"
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(**self._kwargs(template=template, slots=[]))
        self.assertEqual(ctx.exception.code, "invalid_text")
        self.assertEqual(ctx.exception.details["fields"][0]["field"], "template")

    def test_create_rejects_surrogate_in_slot_default(self):
        slots = [Slot("note", "Bad \uD83D default", ("Short.",))]
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(**self._kwargs(slots=slots))
        self.assertEqual(ctx.exception.details["fields"][0]["field"], "slots[0].default")

    def test_create_rejects_surrogate_even_in_unselected_alternative(self):
        # The default sentence fits, so the optimizer would never pick this
        # alternative; the request must still be refused atomically.
        slots = [Slot("note", "Ok.", ("Bad \uD83D alternative",))]
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(**self._kwargs(slots=slots))
        self.assertEqual(ctx.exception.code, "invalid_text")
        self.assertEqual(
            ctx.exception.details["fields"][0]["field"],
            "slots[0].alternatives[0]",
        )
        self.assertEqual(core._TRIALS, {})

    def test_all_offending_fields_are_reported_together(self):
        bad = group("G1", point="Gate \uDC00")
        template = "Shuttle {shift} at {departure_time} from {meeting_point}. {note} \uD83D"
        with self.assertRaises(DomainError) as ctx:
            core.create_trial(
                **self._kwargs(template=template, groups=[bad])
            )
        paths = {item["field"] for item in ctx.exception.details["fields"]}
        self.assertEqual(
            paths,
            {"template", "groups[0].values.meeting_point"},
        )

    def test_append_batch_rejected_atomically_and_roster_stays_usable(self):
        tid = core.create_trial(**self._kwargs())["trial_id"]
        batch = [
            group("G2"),
            group("G3", point="Gate \uD83D 9"),
        ]
        with self.assertRaises(DomainError) as ctx:
            core.append_groups(tid, batch)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.code, "invalid_text")
        # Nothing from the rejected batch was recorded...
        view = core.get_trial_view(tid)
        self.assertEqual([g["group_id"] for g in view["groups"]], ["G1"])
        # ...and the dispatcher can still inspect the trial and fetch its list.
        send_list = core.get_send_list(tid)
        self.assertEqual([m["group_id"] for m in send_list["messages"]], ["G1"])

    def test_corrected_batch_can_be_resubmitted_with_same_group_numbers(self):
        tid = core.create_trial(**self._kwargs())["trial_id"]
        with self.assertRaises(DomainError):
            core.append_groups(tid, [group("G3", point="Gate \uD83D 9")])
        # Fix the value and resubmit using the very same group id.
        result = core.append_groups(tid, [group("G3", point="Gate 9")])
        self.assertEqual(result["total_groups"], 2)
        messages = core.get_send_list(tid)["messages"]
        self.assertEqual([m["group_id"] for m in messages], ["G1", "G3"])

    def test_well_formed_emoji_and_literal_backslash_are_preserved(self):
        g = {"id": "G1", "values": {"shift": "S1", "meeting_point": "Gate 😀 / A\\B", "departure_time": "08:00"}}
        view = core.create_trial(
            template="{shift} {meeting_point} {departure_time}",
            slots=[], segment_limit=2, groups=[g],
        )
        message = view["groups"][0]["message"]
        self.assertIn("😀", message)
        self.assertIn("A\\B", message)  # single literal backslash kept verbatim
        # The astral emoji flips the message to UCS-2 and costs 2 code units.
        self.assertEqual(view["groups"][0]["encoding"], "ucs2")
        self.assertEqual(count_segments(message).units, view["groups"][0]["units"])

    def test_literal_backslash_is_gsm7_extended_two_units(self):
        # Without any non-GSM character the backslash stays in the GSM-7
        # alphabet and is charged as an extended character (2 units).
        self.assertEqual(count_segments("A\\B").encoding, "gsm7")
        self.assertEqual(count_segments("A\\B").units, 4)   # 1 + 2 + 1
        self.assertEqual(count_segments("AxB").units, 3)


if __name__ == "__main__":
    unittest.main()
