import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from flask import Flask

from glanz_booking import create_blueprint, core, staff
from glanz_booking.lesson_days import lesson_slots, save_lesson_days
from test_glanz_booking import AT, MemoryStore


class LessonDaysTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = {"id": "owner", "name": "管理者", "role": "owner"}
        self.env = patch.dict(os.environ, {"GLANZ_ADMIN_TOKEN": "test-only", "GLANZ_LINE_BOOKING_ENABLED": "false"})
        self.env.start()
        self.clock = patch("glanz_booking.core.now", return_value=AT)
        self.clock.start()
        self.app = Flask(__name__)
        self.app.register_blueprint(create_blueprint(self.store), url_prefix="/glanz")
        self.client = self.app.test_client()
        self.payload = {"instructor": "村松 樹", "month": "2027-01", "days": [
            {"date": "2027-01-06", "start": "10:00", "end": "12:00"},
            {"date": "2027-01-13", "start": "13:00", "end": "14:30"},
            {"date": "2027-01-20", "start": "10:00", "end": "11:00"}]}

    def tearDown(self):
        self.clock.stop()
        self.env.stop()

    def test_three_dates_have_separate_times_and_no_customer_bookings(self):
        response = self.client.post("/glanz/api/admin/lesson-days", json=self.payload,
                                    headers={"Authorization": "Bearer test-only"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"days": 3, "total": 9, "created": 9, "existing": 0})
        self.assertEqual(self.store.state["bookings"], {})
        self.assertEqual([s["starts_at"][11:16] for s in self.store.state["slots"].values()
                          if s["starts_at"].startswith("2027-01-13")], ["13:00", "13:30", "14:00"])

    def test_existing_closed_slots_notes_and_bookings_are_unchanged(self):
        existing = lesson_slots(self.payload)[0]
        existing.update(enabled=False, session={"fee": "既存の料金", "note": "受付停止"})
        self.store.state["slots"][existing["id"]] = deepcopy(existing)
        booking = {"id": "a" * 32, "slot_id": existing["id"], "name": "既存のお客様", "party_size": 1, "status": "confirmed"}
        self.store.state["bookings"][booking["id"]] = deepcopy(booking)
        result = save_lesson_days(self.store, self.owner, self.payload)
        self.assertEqual(result["existing"], 1)
        self.assertEqual(result["created"], 8)
        self.assertEqual(self.store.state["slots"][existing["id"]], existing)
        self.assertEqual(self.store.state["bookings"][booking["id"]], booking)
        before, etag = deepcopy(self.store.state), self.store.etag
        repeated = save_lesson_days(self.store, self.owner, self.payload)
        self.assertEqual(repeated["created"], 0)
        self.assertEqual(repeated["existing"], 9)
        self.assertEqual(self.store.state, before)
        self.assertEqual(self.store.etag, etag)

    def test_invalid_day_time_or_payload_does_not_partially_save(self):
        invalid = [None, [], {}, {**self.payload, "instructor": []}, {**self.payload, "month": "0000-01"},
                   {**self.payload, "days": []}, {**self.payload, "days": [None]},
                   {**self.payload, "days": self.payload["days"] * 11}]
        for changes in [{"date": "2027-02-01"}, {"date": "2027-01-32"}, {"date": "2027-1-20"},
                        {"start": "12:15"}, {"start": "24:00"}, {"end": "09:00"}, {"end": "10:00"}]:
            invalid.append({**self.payload, "days": [self.payload["days"][0], {**self.payload["days"][2], **changes}]})
        invalid.append({**self.payload, "days": [self.payload["days"][0]] * 2})
        invalid.append({**self.payload, "month": "2026-12", "days": [{"date": "2026-12-24", "start": "16:00", "end": "18:00"}]})
        for payload in invalid:
            with self.subTest(payload=payload):
                response = self.client.post("/glanz/api/admin/lesson-days", json=payload,
                                           headers={"Authorization": "Bearer test-only"})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.store.state["slots"], {})

    def test_full_month_can_exceed_old_500_slot_limit(self):
        payload = {**self.payload, "days": [{"date": f"2027-01-{day:02}", "start": "09:00", "end": "19:00"} for day in range(1, 32)]}
        self.assertEqual(save_lesson_days(self.store, self.owner, payload)["created"], 620)

    def test_prelaunch_import_keeps_monthly_slots_and_stop_settings(self):
        save_lesson_days(self.store, self.owner, self.payload)
        first = next(iter(self.store.state["slots"].values()))
        core.save_slots(self.store, [{**first, "enabled": False}])
        expected = deepcopy(self.store.state["slots"])
        imported = {"version": 1, "migration": {"source": "pochico"}, "slots": {}, "bookings": {}}
        for _ in range(2):
            result = self.client.post("/glanz/api/admin/import", json=imported,
                                      headers={"Authorization": "Bearer test-only"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json["slots"], 9)
            self.assertEqual(self.store.state["slots"], expected)
            self.assertEqual(len(self.store.state["staff_lesson_slots"]), 9)

    def test_auth_and_staff_scope_are_checked_before_changes(self):
        path = "/glanz/api/admin/lesson-days"
        self.assertEqual(self.client.post(path, json=self.payload).status_code, 401)
        account = {"id": "test-staff", "username": "test-staff", "name": "テストスタッフ", "enabled": True,
                   "version": 1, "role": "viewer", "instructor": "", "password_hash": "unused"}
        self.store.state["staff_accounts"] = {account["id"]: account}
        headers = {"Authorization": "Bearer " + staff.session(account)}
        self.assertEqual(self.client.post(path, json=self.payload, headers=headers).status_code, 403)
        account.update(role="teacher", instructor="大村 尊")
        self.assertEqual(self.client.post(path, json=self.payload, headers=headers).status_code, 403)
        self.assertEqual(self.store.state["slots"], {})
        account.update(role="reception", instructor="")
        self.assertEqual(self.client.post(path, json=self.payload, headers=headers).status_code, 200)

    def test_concurrent_slot_and_staff_changes_are_rechecked(self):
        slot = lesson_slots(self.payload)[0]
        slot.update(enabled=False, session={"note": "他のスタッフが受付停止"})
        self.store.concurrent = lambda state: state["slots"].update({slot["id"]: slot})
        result = save_lesson_days(self.store, self.owner, self.payload)
        self.assertEqual(result["existing"], 1)
        self.assertEqual(self.store.state["slots"][slot["id"]], slot)
        other = MemoryStore()
        account = {"id": "staff", "name": "スタッフ", "role": "reception", "version": 1, "enabled": True}
        other.state["staff_accounts"] = {"staff": account}
        other.concurrent = lambda state: state["staff_accounts"]["staff"].update(enabled=False)
        with self.assertRaises(core.BookingError):
            save_lesson_days(other, staff.public_account(account), self.payload)
        self.assertEqual(other.state["slots"], {})


if __name__ == "__main__":
    unittest.main()
