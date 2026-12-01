"""HTTP API tests (FastAPI TestClient).

These run where fastapi/httpx are installed (e.g. inside the Docker image);
without them the module is skipped so the stdlib test suite still passes.
"""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
