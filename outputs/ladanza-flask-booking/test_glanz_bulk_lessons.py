import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from flask import Flask

from glanz_booking import create_blueprint, core, staff
from glanz_booking.bulk_lessons import lesson_pattern, save_bulk_lessons
from test_glanz_booking import AT, MemoryStore


class BulkLessonTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = {"id": "owner", "name": "管理者", "role": "owner"}
        self.env = patch.dict(os.environ, {"GLANZ_ADMIN_TOKEN": "test-only", "GLANZ_LINE_BOOKING_ENABLED": "false"})
        self.env.start()
        self.clock = patch("glanz_booking.core.now", return_value=AT)
        self.clock.start()
        app = Flask(__name__)
        app.register_blueprint(create_blueprint(self.store), url_prefix="/glanz")
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer test-only"}
        self.payload = {"instructor": "別當 純也", "from": "2027-01-01", "to": "2027-01-31",
                        "excluded_dates": ["2027-01-11"], "weekdays": {
                            "0": [{"time": t, "capacity": 1} for t in ["10:30", "11:00", "15:30"]],
                            "3": [{"time": "12:00", "capacity": 1}],
                            "6": [{"time": "20:00", "capacity": 1}]}}

    def tearDown(self):
        self.clock.stop()
        self.env.stop()

    def post(self, suffix="", payload=None, headers=None):
        return self.client.post("/glanz/api/admin/bulk-lessons" + suffix,
                                json=self.payload if payload is None else payload,
                                headers=self.headers if headers is None else headers)

    def test_photo_pattern_preview_exclusions_lunch_break_and_sunday(self):
        before = deepcopy(self.store.state)
        preview = self.post("/preview")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(self.store.state, before)
        self.assertEqual((preview.json["days"], preview.json["total"], preview.json["excluded_days"]), (12, 18, 1))
        result = self.post()
        self.assertEqual(result.json, preview.json)
        starts = [s["starts_at"] for s in self.store.state["slots"].values()]
        self.assertIn("2027-01-03T20:00:00+09:00", starts)
        self.assertEqual([s[11:16] for s in starts if s.startswith("2027-01-04")], ["10:30", "11:00", "15:30"])
        self.assertFalse(any(s.startswith("2027-01-11") for s in starts))
        self.assertEqual(self.store.state["bookings"], {})
        history = self.client.get("/glanz/api/admin/bulk-lessons/history", headers=self.headers).json["history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["total"], 18)
        self.assertEqual(history[0]["configuration"]["weekdays"]["0"][2]["time"], "15:30")

    def test_add_only_and_retry_keep_closed_slots_and_customer_booking(self):
        slot = lesson_pattern(self.payload)[1][0]
        slot.update(enabled=False, session={"note": "既存の休止設定", "fee": "既存の料金"})
        self.store.state["slots"][slot["id"]] = deepcopy(slot)
        self.store.state["bookings"]["existing"] = {"slot_id": slot["id"], "name": "既存のお客様"}
        bookings = deepcopy(self.store.state["bookings"])
        result = save_bulk_lessons(self.store, self.owner, self.payload)
        self.assertEqual((result["created"], result["existing"]), (17, 1))
        self.assertEqual(self.store.state["slots"][slot["id"]], slot)
        self.assertEqual(self.store.state["bookings"], bookings)
        before, etag = deepcopy(self.store.state), self.store.etag
        repeated = save_bulk_lessons(self.store, self.owner, self.payload)
        self.assertEqual((repeated["created"], repeated["existing"]), (0, 18))
        self.assertEqual(self.store.state, before)
        self.assertEqual(self.store.etag, etag)

    def test_invalid_inputs_are_atomic(self):
        invalid = [[], {}, {**self.payload, "instructor": []},
                   {**self.payload, "from": "2027-02-01"}, {**self.payload, "to": "2027-02-30"},
                   {**self.payload, "to": "2028-01-02"}, {**self.payload, "excluded_dates": [None]},
                   {**self.payload, "excluded_dates": ["2027-02-01"]},
                   {**self.payload, "excluded_dates": ["2027-01-11"] * 2},
                   {**self.payload, "weekdays": {"7": []}}, {**self.payload, "weekdays": {}},
                   {**self.payload, "weekdays": {"0": None}}]
        for row in [{"time": "24:00", "capacity": 1}, {"time": "10:15", "capacity": 1},
                    {"time": "10:00", "capacity": 2}, {"time": "10:00", "capacity": True}, None]:
            invalid.append({**self.payload, "weekdays": {"0": [row]}})
        invalid.append({**self.payload, "weekdays": {"0": [{"time": "10:00", "capacity": 1}] * 2}})
        for payload in invalid:
            with self.subTest(payload=payload):
                before = deepcopy(self.store.state)
                self.assertEqual(self.post(payload=payload).status_code, 400)
                self.assertEqual(self.store.state, before)

    def test_current_month_skips_only_elapsed_times_and_handles_leap_dates(self):
        payload = {**self.payload, "from": "2026-12-24", "to": "2026-12-24", "excluded_dates": [],
                   "weekdays": {"3": [{"time": t, "capacity": 1} for t in ["16:30", "17:00", "17:30"]]}}
        result = self.post(payload=payload)
        self.assertEqual((result.json["total"], result.json["skipped_past"]), (1, 2))
        payload.update({"from": "2028-02-29", "to": "2028-02-29", "weekdays": {"1": [{"time": "10:00", "capacity": 1}]}})
        self.assertEqual(self.post(payload=payload).json["total"], 1)
        payload["excluded_dates"] = ["2028-02-29"]
        self.assertEqual(self.post(payload=payload).status_code, 400)

    def test_history_is_limited_per_teacher_and_retained_by_migration(self):
        for i in range(12):
            payload = {**self.payload, "weekdays": {"0": [{"time": f"{8+i//2:02}:{'30' if i%2 else '00'}", "capacity": 1}]}}
            self.assertEqual(self.post(payload=payload).status_code, 200)
        self.assertEqual(len(self.store.state["lesson_bulk_history"]), 10)
        expected = deepcopy(self.store.state)
        imported = {"version": 1, "migration": {"source": "pochico"}, "slots": {}, "bookings": {}}
        for _ in range(2):
            self.assertEqual(self.client.post("/glanz/api/admin/import", json=imported, headers=self.headers).status_code, 200)
            self.assertEqual(self.store.state["lesson_bulk_history"], expected["lesson_bulk_history"])
            self.assertEqual(self.store.state["slots"], expected["slots"])

    def test_auth_history_scope_and_concurrent_staff_revocation(self):
        for suffix in ["", "/preview"]:
            self.assertEqual(self.post(suffix, headers={}).status_code, 401)
        self.assertEqual(self.client.get("/glanz/api/admin/bulk-lessons/history").status_code, 401)
        self.post()
        account = {"id": "staff", "username": "staff", "name": "スタッフ", "role": "teacher", "version": 1,
                   "instructor": "大村 尊", "enabled": True}
        self.store.state["staff_accounts"] = {"staff": account}
        headers = {"Authorization": "Bearer " + staff.session(account)}
        self.assertEqual(self.post(headers=headers).status_code, 403)
        self.assertEqual(self.post("/preview", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/glanz/api/admin/bulk-lessons/history", headers=headers).json["history"], [])
        account["role"] = "viewer"
        self.assertEqual(self.post(headers=headers).status_code, 403)
        account["role"] = "reception"
        self.assertEqual(len(self.client.get("/glanz/api/admin/bulk-lessons/history", headers=headers).json["history"]), 1)
        other = MemoryStore()
        other.state["staff_accounts"] = {"staff": deepcopy(account)}
        other.concurrent = lambda state: state["staff_accounts"]["staff"].update(enabled=False)
        with self.assertRaises(core.BookingError):
            save_bulk_lessons(other, staff.public_account(account), self.payload)
        self.assertEqual(other.state["slots"], {})
        self.assertNotIn("lesson_bulk_history", other.state)

    def test_concurrent_slot_is_preserved_and_preview_is_recounted_on_save(self):
        slot = lesson_pattern(self.payload)[1][0]
        slot.update(enabled=False)
        preview = self.post("/preview")
        self.assertEqual(preview.json["created"], 18)
        self.store.concurrent = lambda state: state["slots"].update({slot["id"]: slot})
        result = self.post()
        self.assertEqual((result.json["created"], result.json["existing"]), (17, 1))
        self.assertEqual(self.store.state["slots"][slot["id"]], slot)

    def test_large_month_and_bounded_year(self):
        payload = {**self.payload, "excluded_dates": [], "weekdays": {
            str(i): [{"time": f"{hour:02}:{minute:02}", "capacity": 1} for hour in range(9, 19) for minute in [0, 30]]
            for i in range(7)}}
        self.assertEqual(self.post(payload=payload).json["total"], 620)
        before = deepcopy(self.store.state)
        payload["to"] = "2027-12-31"
        self.assertEqual(self.post(payload=payload).status_code, 400)
        self.assertEqual(self.store.state, before)


if __name__ == "__main__":
    unittest.main()
