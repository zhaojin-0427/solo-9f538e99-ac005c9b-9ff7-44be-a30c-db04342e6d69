"""HTTP API tests (FastAPI TestClient).

These run where fastapi/httpx are installed (e.g. inside the Docker image);
without them the module is skipped so the stdlib test suite still passes.
"""

from __future__ import annotations

import json
import unittest

try:
    from fastapi.testclient import TestClient

    from app.main import app

    HAVE_FASTAPI = True
except ImportError:  # pragma: no cover - environment without fastapi
    HAVE_FASTAPI = False

BODY = {
    "template": (
        "Shuttle update: {shift} now departs at {departure_time} "
        "from {meeting_point}. {arrival_note} {boarding_note}"
    ),
    "slots": [
        {
            "name": "arrival_note",
            "default": "Please gather at the new meeting point 15 minutes before departure.",
            "alternatives": ["Please gather 15 min early."],
        },
        {
            "name": "boarding_note",
            "default": "Show this message to the driver when boarding the shuttle.",
            "alternatives": ["Show this to the driver."],
        },
    ],
    "segment_limit": 2,
    "groups": [
        {
            "id": "G1",
            "values": {
                "shift": "Bus A / CA123",
                "meeting_point": "Terminal 2, Arrivals Door 4",
                "departure_time": "08:40",
            },
        },
        {
            "id": "G2",
            "values": {
                "shift": "Bus B / MU510",
                "meeting_point": "Terminal 1, Gate 7",
                "departure_time": "09:05",
            },
        },
    ],
}


@unittest.skipUnless(HAVE_FASTAPI, "fastapi is not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        from app import core

        core.reset_store()
        self.client = TestClient(app)

    def test_health(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_full_flow(self):
        # 1. Trial draft
        resp = self.client.post("/trials", json=BODY)
        self.assertEqual(resp.status_code, 201, resp.text)
        trial = resp.json()
        tid = trial["trial_id"]
        self.assertEqual(trial["segment_limit"], 2)
        self.assertEqual(len(trial["groups"]), 2)
        for grp in trial["groups"]:
            self.assertTrue(grp["within_limit"])
            self.assertLessEqual(grp["segments"], 2)
            self.assertIn(grp["group_id"], ("G1", "G2"))
            self.assertIn("Shuttle update:", grp["message"])

        # 2. Inspect
        resp = self.client.get(f"/trials/{tid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["trial_id"], tid)

        # 3. Append a group
        resp = self.client.post(
            f"/trials/{tid}/groups",
            json={
                "groups": [
                    {
                        "id": "G3",
                        "values": {
                            "shift": "Bus C / CA987",
                            "meeting_point": "Terminal 3, Door 12",
                            "departure_time": "10:20",
                        },
                    }
                ]
            },
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        self.assertEqual(resp.json()["total_groups"], 3)

        # 4. Send list
        resp = self.client.get(f"/trials/{tid}/send-list")
        self.assertEqual(resp.status_code, 200, resp.text)
        messages = resp.json()["messages"]
        self.assertEqual([m["group_id"] for m in messages], ["G1", "G2", "G3"])
        self.assertTrue(all(m["within_limit"] for m in messages))

    def test_send_list_refused_with_over_limit_group(self):
        tid = self.client.post("/trials", json=BODY).json()["trial_id"]
        resp = self.client.post(
            f"/trials/{tid}/groups",
            json={
                "groups": [
                    {
                        "id": "G9",
                        "values": {
                            "shift": "Bus Z",
                            "meeting_point": "P" * 400,
                            "departure_time": "23:59",
                        },
                    }
                ]
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.assertFalse(resp.json()["added"][0]["within_limit"])

        resp = self.client.get(f"/trials/{tid}/send-list")
        self.assertEqual(resp.status_code, 409)
        payload = resp.json()
        self.assertEqual(payload["code"], "segment_limit_exceeded")
        self.assertEqual([g["group_id"] for g in payload["over_limit"]], ["G9"])

    def test_no_solution(self):
        body = {
            "template": "{shift} {meeting_point} {departure_time} {note}",
            "slots": [{"name": "note", "default": "D" * 300, "alternatives": ["E" * 300]}],
            "segment_limit": 1,
            "groups": [
                {
                    "id": "G1",
                    "values": {"shift": "S", "meeting_point": "G", "departure_time": "1"},
                }
            ],
        }
        resp = self.client.post("/trials", json=body)
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["code"], "no_solution")

    def test_validation_error_status(self):
        bad = dict(BODY, segment_limit=3)
        resp = self.client.post("/trials", json=bad)
        self.assertEqual(resp.status_code, 422)

        bad = dict(BODY, template="no placeholders here")
        resp = self.client.post("/trials", json=bad)
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["code"], "invalid_template")

    def test_unknown_trial(self):
        resp = self.client.get("/trials/tr_nope/send-list")
        self.assertEqual(resp.status_code, 404)


@unittest.skipUnless(HAVE_FASTAPI, "fastapi is not installed")
class TestLoneSurrogateApi(unittest.TestCase):
    """Lone UTF-16 surrogate code units must yield 422 parseable JSON, never 500."""

    TEMPLATE = "Shuttle {shift} at {departure_time} from {meeting_point}. {note}"

    def setUp(self):
        from app import core

        core.reset_store()
        self.client = TestClient(app, raise_server_exceptions=False)
        self.valid_body = {
            "template": self.TEMPLATE,
            "slots": [{"name": "note", "default": "Ok.", "alternatives": ["Short."]}],
            "segment_limit": 2,
            "groups": [
                {
                    "id": "G1",
                    "values": {"shift": "S1", "meeting_point": "Gate 1", "departure_time": "08:00"},
                }
            ],
        }

    def _create(self):
        resp = self.client.post("/trials", json=self.valid_body)
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()["trial_id"]

    def test_append_lone_surrogate_returns_422_json_and_no_500(self):
        tid = self._create()
        # Raw body: a lone high surrogate shipped as a JSON escape.
        raw = (
            '{"groups":[{"id":"G2","values":{'
            '"shift":"S2","meeting_point":"Gate \\uD83D 9","departure_time":"09:00"}}]}'
        )
        resp = self.client.post(
            f"/trials/{tid}/groups",
            content=raw,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 422)
        payload = resp.json()  # must be parseable JSON
        self.assertEqual(payload["code"], "invalid_text")
        self.assertEqual(
            payload["fields"][0]["field"],
            "groups[0].values.meeting_point",
        )
        self.assertEqual(payload["fields"][0]["code_points"], ["U+D83D"])

        # Rejected batch left the roster intact and the trial usable.
        view = self.client.get(f"/trials/{tid}").json()
        self.assertEqual([g["group_id"] for g in view["groups"]], ["G1"])
        send_list = self.client.get(f"/trials/{tid}/send-list")
        self.assertEqual(send_list.status_code, 200)
        self.assertEqual([m["group_id"] for m in send_list.json()["messages"]], ["G1"])

    def test_failed_append_can_be_fixed_and_resubmitted_with_same_group_id(self):
        tid = self._create()
        raw = (
            '{"groups":[{"id":"G3","values":{'
            '"shift":"S3","meeting_point":"Gate \\uD83D 9","departure_time":"10:00"}}]}'
        )
        resp = self.client.post(
            f"/trials/{tid}/groups",
            content=raw,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 422)

        fixed = {
            "groups": [
                {
                    "id": "G3",
                    "values": {"shift": "S3", "meeting_point": "Gate 9", "departure_time": "10:00"},
                }
            ]
        }
        resp = self.client.post(f"/trials/{tid}/groups", json=fixed)
        self.assertEqual(resp.status_code, 201, resp.text)
        self.assertEqual([g["group_id"] for g in resp.json()["added"]], ["G3"])

    def test_create_rejects_surrogate_in_group_value_and_creates_no_trial(self):
        from app import core

        raw = (
            '{"template":"Shuttle {shift} at {departure_time} from {meeting_point}.",'
            '"slots":[],"segment_limit":2,'
            '"groups":[{"id":"G1","values":{'
            '"shift":"S1","meeting_point":"Gate \\uDC00","departure_time":"08:00"}}]}'
        )
        resp = self.client.post(
            "/trials", content=raw, headers={"content-type": "application/json"}
        )
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["code"], "invalid_text")
        self.assertEqual(core._TRIALS, {})

    def test_create_rejects_surrogate_in_unselected_alternative(self):
        from app import core

        body = json.loads(json.dumps(self.valid_body))
        # Default "Ok." fits; the offending alternative would never be chosen.
        body["slots"][0]["alternatives"] = ["Bad \uD83D alt"]
        raw = json.dumps(body).replace("\\ud83d", "\\uD83D")
        resp = self.client.post(
            "/trials", content=raw, headers={"content-type": "application/json"}
        )
        self.assertEqual(resp.status_code, 422)
        payload = resp.json()
        self.assertEqual(payload["code"], "invalid_text")
        self.assertEqual(
            payload["fields"][0]["field"],
            "slots[0].alternatives[0]",
        )
        self.assertEqual(core._TRIALS, {})

    def test_create_rejects_surrogate_in_template(self):
        body = json.loads(json.dumps(self.valid_body))
        body["template"] = self.TEMPLATE + " \uDFFF"
        raw = json.dumps(body).replace("\\udfff", "\\uDFFF")
        resp = self.client.post(
            "/trials", content=raw, headers={"content-type": "application/json"}
        )
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["fields"][0]["field"], "template")

    def test_surrogate_in_group_id_never_500s(self):
        # Pydantic rejects this before the domain layer runs; its default
        # 422 handler used to crash while echoing the bad input -> 500.
        tid = self._create()
        raw = (
            '{"groups":[{"id":"G\\uDC00","values":{'
            '"shift":"S2","meeting_point":"Gate 2","departure_time":"09:00"}}]}'
        )
        resp = self.client.post(
            f"/trials/{tid}/groups",
            content=raw,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 422)
        payload = resp.json()  # parseable, clean JSON
        self.assertEqual(payload["code"], "invalid_text")
        self.assertEqual(payload["fields"][0]["field"], "groups[0].id")
        json.dumps(payload).encode("utf-8")  # no unencodable surrogate leaks
        self.assertEqual(
            [g["group_id"] for g in self.client.get(f"/trials/{tid}").json()["groups"]],
            ["G1"],
        )

        # Same on creation, and no trial is stored.
        from app import core

        before = len(core._TRIALS)
        resp = self.client.post(
            "/trials",
            content=(
                '{"template":"Shuttle {shift} at {departure_time} from {meeting_point}.",'
                '"slots":[],"segment_limit":2,'
                '"groups":[{"id":"G\\uD83D","values":{'
                '"shift":"S1","meeting_point":"Gate 1","departure_time":"08:00"}}]}'
            ),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["code"], "invalid_text")
        self.assertEqual(len(core._TRIALS), before)

    def test_unrelated_validation_errors_keep_standard_shape(self):
        tid = self._create()
        resp = self.client.post(
            f"/trials/{tid}/groups",
            json={"groups": [{"id": "G9", "values": {
                "shift": 123, "meeting_point": "X", "departure_time": "t"}}]},
        )
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["detail"][0]["type"], "string_type")

        resp = self.client.post(
            f"/trials/{tid}/groups",
            content="{not json",
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["detail"][0]["type"], "json_invalid")

    def test_emoji_character_and_json_escape_give_identical_segments(self):
        body = {
            "template": "Meet at {meeting_point} {shift} {departure_time}",
            "slots": [],
            "segment_limit": 2,
            "groups": [
                {
                    "id": "G1",
                    "values": {
                        "shift": "S1",
                        "meeting_point": "Gate 😀",
                        "departure_time": "08:00",
                    },
                }
            ],
        }
        # Same payload twice: once with the well-formed surrogate pair kept
        # as JSON \uXXXX escapes, once carrying the emoji as a raw character.
        raw_escaped = json.dumps(body).replace("\\ud83d\\ude00", "\\uD83D\\uDE00")
        escaped = self.client.post(
            "/trials",
            content=raw_escaped,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(escaped.status_code, 201, escaped.text)
        direct = self.client.post("/trials", json=body)
        self.assertEqual(direct.status_code, 201, direct.text)

        a = escaped.json()["groups"][0]
        b = direct.json()["groups"][0]
        self.assertEqual(a["message"], b["message"])
        self.assertEqual(a["encoding"], "ucs2")
        self.assertEqual(a["units"], b["units"])
        self.assertEqual(a["segments"], b["segments"])
        self.assertEqual(a["within_limit"], b["within_limit"])
        self.assertIn("😀", a["message"])

    def test_literal_backslash_preserved_and_gsm7_extended(self):
        body = {
            "template": "{shift} {meeting_point} {departure_time}",
            "slots": [],
            "segment_limit": 2,
            "groups": [
                {
                    "id": "G1",
                    "values": {"shift": "S1", "meeting_point": "A\\B", "departure_time": "08:00"},
                }
            ],
        }
        resp = self.client.post("/trials", json=body)
        self.assertEqual(resp.status_code, 201, resp.text)
        group = resp.json()["groups"][0]
        self.assertIn("A\\B", group["message"])
        self.assertEqual(group["encoding"], "gsm7")

    def test_undeclared_top_level_fields_are_ignored(self):
        body = json.loads(json.dumps(self.valid_body))
        body["unknown_top_level"] = {"nested": "x"}
        body["hobby"] = "ignored"
        resp = self.client.post("/trials", json=body)
        self.assertEqual(resp.status_code, 201, resp.text)

        tid = resp.json()["trial_id"]
        # Even an undeclared field carrying a lone surrogate is ignored:
        # validation only covers declared fields, and the response must
        # stay a valid JSON 201 rather than a 500 at serialisation time.
        raw = (
            '{"extra":1,"debug":"\\uD83D","groups":[{"id":"G2","values":{'
            '"shift":"S2","meeting_point":"Gate 2","departure_time":"09:00"}}]}'
        )
        resp = self.client.post(
            f"/trials/{tid}/groups",
            content=raw,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        self.assertEqual(resp.json()["total_groups"], 2)


if __name__ == "__main__":
    unittest.main()
