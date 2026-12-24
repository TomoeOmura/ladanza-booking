import base64
import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import Mock, patch

from flask import Flask, jsonify
import line_booking as lb


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


class LineBookingTests(unittest.TestCase):
    def setUp(self):
        lb._identity_cache.clear()
        lb._delivered.clear()
        self.env = patch.dict(os.environ, {"LINE_CHANNEL_SECRET": "test-channel-secret", "LINE_CHANNEL_ACCESS_TOKEN": "test-access-token",
                              "LINE_BOOKING_ENABLED": "true", "PUBLIC_URL": "https://booking.example.com"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = Flask(__name__)
        self.client = self.app.test_client()
        self.settings = Mock(return_value={"menus": {name: {} for name in lb.MENU_IDS.values()}})
        self.rows = [{"starts_at": "2030-01-07T13:00:00+09:00", "available": True, "capacity": 10, "remaining": 4}]
        self.slots = Mock(side_effect=lambda args: jsonify(self.rows))
        self.admin = Mock(return_value=False)
        self.user_id = "U" + "1" * 32
        self.bookings = Mock(side_effect=lambda payload, identity: jsonify({"status": "confirmed", "reservation_number": "LD-TEST",
                              "reservation_url": "https://booking.example.com/reservation.html?token=test-reservation"}))
        lb.register_line_booking(self.app, settings_provider=self.settings, slots_provider=self.slots,
                                 admin_required=self.admin, booking_provider=self.bookings)
        self.cards = lb.BookingCards(self.settings, self.slots, self.bookings)
        self.api = patch.object(lb, "line_api", side_effect=lambda path, *args:
            {"userId": self.user_id, "displayName": "予約テスト"} if path.startswith("/profile/")
            else {"basicId": lb.EXPECTED_ACCOUNT, "userId": "test-bot", "displayName": "La Danza"}).start()
        self.addCleanup(patch.stopall)

    def event(self, data=None, **changes):
        event = {"type": "message", "source": {"type": "user", "userId": self.user_id}, "replyToken": "test-reply", "webhookEventId": "test-event",
                 "message": {"type": "text", "text": "レッスン予約"}}
        if data is not None:
            event.update(type="postback", postback={"data": data})
        event.update(changes)
        return event

    def post(self, events=None, *, raw=None, signature=None, destination="test-bot"):
        body = raw if raw is not None else json.dumps({"destination": destination, "events": [self.event()] if events is None else events}, ensure_ascii=False).encode()
        sig = signature if signature is not None else base64.b64encode(hmac.new(b"test-channel-secret", body, hashlib.sha256).digest()).decode()
        return self.client.post(lb.WEBHOOK_PATH, data=body, headers={"X-Line-Signature": sig}, content_type="application/json")

    def reply(self):
        return next(call.args[2]["messages"][0] for call in self.api.call_args_list if call.args[0] == "/message/reply")

    def test_start_shows_teachers_and_group_names_before_lesson_types(self):
        self.assertEqual(self.post().status_code, 200)
        message = self.reply()
        self.assertEqual(message["type"], "flex")
        actions = [v for v in walk(message) if v.get("type") == "postback"]
        self.assertEqual([v["label"] for v in actions],
                         ["大村 尊先生", "大村 友恵先生", "廣瀬 裕貴先生", "サロン", "チャーター", "テーマパークダンス", "社会人サークル"])
        self.assertTrue(all(lb.parse_action(v["data"])["a"] == "teacher" for v in actions[:3]))
        self.slots.assert_not_called()

    def test_earlier_lesson_first_messages_remain_usable(self):
        message = self.cards.respond({"a": "menu", "m": "private30"})
        data = [v["data"] for v in walk(message) if v.get("type") == "postback"]
        self.assertEqual(len([d for d in data if "a=dates" in d]), 3)
        self.slots.assert_not_called()

    def test_selected_teacher_is_carried_through_lesson_choices_to_dates(self):
        for teacher in ("takeru", "tomoe", "hirose"):
            self.slots.reset_mock()
            message = self.cards.respond({"a": "teacher", "i": teacher})
            choices = [lb.parse_action(v["data"]) for v in walk(message)
                       if v.get("type") == "postback" and lb.parse_action(v["data"])["a"] == "menu"]
            self.assertEqual([choice["m"] for choice in choices], ["private60", "private30", "beginner", "elementary"])
            self.assertTrue(all(choice["i"] == teacher for choice in choices))
            self.slots.assert_not_called()
            with self.app.app_context():
                dates = self.cards.respond(choices[1])
            self.slots.assert_called_once_with({"menu": "個人レッスン 30分", "instructor": lb.TEACHER_IDS[teacher], "days": "62"})
            back = lb.parse_action(dates["contents"]["footer"]["contents"][0]["action"]["data"])
            self.assertEqual(back, {"a": "teacher", "i": teacher})

    def test_start_and_teacher_choices_respect_configured_menus(self):
        self.settings.return_value = {"menus": {"個人レッスン 30分": {}, "サロン": {}}}
        start = self.cards.menus()
        self.assertEqual([v["label"] for v in walk(start) if v.get("type") == "postback"],
                         ["大村 尊先生", "大村 友恵先生", "廣瀬 裕貴先生", "サロン"])
        choices = self.cards.teacher_menus("tomoe")
        self.assertEqual([v["label"] for v in walk(choices) if v.get("type") == "postback" and "a=menu" in v["data"]], ["個人レッスン 30分"])
        self.settings.return_value = {"menus": {"サロン": {}}}
        self.assertEqual([v["label"] for v in walk(self.cards.menus()) if v.get("type") == "postback"], ["サロン"])

    def test_invalid_teacher_never_fetches_availability(self):
        for teacher in ("unknown", "studio", None):
            with self.assertRaises(ValueError):
                self.cards.respond({"a": "teacher", "i": teacher})
        self.slots.assert_not_called()

    def test_teacher_selection_webhook_returns_lesson_choices(self):
        self.assertEqual(self.post([self.event("ld1:a=teacher&i=tomoe")]).status_code, 200)
        choices = [lb.parse_action(v["data"]) for v in walk(self.reply())
                   if v.get("type") == "postback" and "a=menu" in v["data"]]
        self.assertEqual(len(choices), 4)
        self.assertTrue(all(choice["i"] == "tomoe" for choice in choices))

    def test_group_skips_teacher_and_shares_availability(self):
        with self.app.app_context():
            self.cards.respond({"a": "menu", "m": "salon"})
        self.slots.assert_called_once_with({"menu": "サロン", "instructor": "スタジオ主催", "days": "62"})

    def test_date_cards_are_two_columns_and_paginated(self):
        self.rows = [{"starts_at": f"2030-01-{day:02}T13:00:00+09:00", "available": True} for day in range(1, 32)]
        with self.app.app_context():
            message = self.cards.dates("salon", "studio")
        self.assertEqual(message["contents"]["type"], "carousel")
        bubbles = message["contents"]["contents"]
        self.assertEqual(len(bubbles), 3)
        for bubble in bubbles:
            for row in bubble["body"]["contents"]:
                if row.get("layout") == "horizontal":
                    self.assertEqual(len(row["contents"]), 2)
        self.assertEqual(len([v for v in walk(message) if v.get("type") == "postback" and "a=times" in v["data"]]), 31)

    def test_unavailable_dates_are_not_offered(self):
        self.rows[0]["available"] = False
        with self.app.app_context():
            message = self.cards.dates("salon", "studio")
        self.assertIn("現在、空き日程がありません", json.dumps(message, ensure_ascii=False))

    def test_time_buttons_have_remaining_capacity(self):
        with self.app.app_context():
            message = self.cards.times("salon", "studio", "2030-01-07")
        self.assertIn("13:00〜 残4名", json.dumps(message, ensure_ascii=False))

    def confirmation(self):
        with self.app.app_context():
            return self.cards.confirm("salon", "studio", self.rows[0]["starts_at"], self.user_id)

    def confirm_action(self, message=None):
        return next(v for v in walk(message or self.confirmation()) if v.get("type") == "postback" and "a=book" in v["data"])

    def test_time_selection_shows_display_name_and_one_confirm_without_booking(self):
        message = self.confirmation()
        content = json.dumps(message, ensure_ascii=False)
        self.assertIn("予約テスト（LINE表示名）", content)
        self.assertIn("電話番号の入力は不要", content)
        target = self.confirm_action(message)
        self.assertEqual(target["label"], "確定")
        self.assertLessEqual(len(target["data"]), 300)
        self.assertNotIn(self.user_id, target["data"])
        self.assertNotIn("予約テスト", target["data"])
        self.assertEqual([v["uri"] for v in walk(message) if v.get("type") == "uri"], ["https://booking.example.com/privacy"])
        self.bookings.assert_not_called()

    def test_confirm_webhook_books_with_verified_display_name_and_returns_link(self):
        target = self.confirm_action()
        self.assertEqual(self.post([self.event(target["data"])]).status_code, 200)
        self.bookings.assert_called_once()
        payload, identity = self.bookings.call_args.args
        self.assertEqual(payload, {"menu": "サロン", "instructor": "スタジオ主催", "starts_at": self.rows[0]["starts_at"]})
        self.assertEqual(identity["display_name"], "予約テスト")
        self.assertNotIn("phone", payload)
        content = json.dumps(self.reply(), ensure_ascii=False)
        self.assertIn("予約が確定しました", content)
        self.assertIn("予約確認・キャンセル", content)
        self.assertIn("LD-TEST", content)

    def test_confirmation_is_bound_to_user_and_exact_booking(self):
        selection = lb.parse_action(self.confirm_action()["data"])
        changes = ({"m": "charter"}, {"s": "2030-01-08T13:00:00+09:00"}, {"i": "tomoe"}, {"n": "2" * 32}, {"k": ""})
        for change in changes:
            with self.assertRaises(ValueError):
                self.cards.respond({**selection, **change}, self.user_id)
        for user_id in (None, "bad-user", "U" + "2" * 32):
            with self.assertRaises(ValueError):
                self.cards.respond(selection, user_id)
        self.bookings.assert_not_called()

    def test_profile_failure_does_not_book_or_invent_name(self):
        target = self.confirm_action()
        self.api.side_effect = lambda path, *args: ({"userId": self.user_id} if path.startswith("/profile/")
                                                   else {"basicId": lb.EXPECTED_ACCOUNT, "userId": "test-bot"})
        self.post([self.event(target["data"])])
        self.assertIn("表示名を確認できない", self.reply()["text"])
        self.bookings.assert_not_called()

    def test_uncertain_booking_result_retries_exact_same_confirmation(self):
        original = self.confirm_action()
        for result in (503, RuntimeError("network unavailable")):
            def failure(payload, identity):
                if isinstance(result, Exception):
                    raise result
                response = jsonify({"detail": "unavailable"})
                response.status_code = result
                return response
            self.bookings.side_effect = failure
            with self.app.app_context():
                message = self.cards.respond(lb.parse_action(original["data"]), self.user_id)
            self.assertEqual(self.confirm_action(message)["data"], original["data"])
            self.assertNotIn("予約が確定しました", json.dumps(message, ensure_ascii=False))

    def test_full_or_cancelled_booking_never_claims_success(self):
        selection = lb.parse_action(self.confirm_action()["data"])
        for status, result in [(409, {"detail": "この回は満員です"}), (200, {"status": "cancelled"})]:
            with self.app.app_context():
                response = jsonify(result)
                response.status_code = status
                self.bookings.side_effect = lambda payload, identity: response
                message = self.cards.respond(selection, self.user_id)
            self.assertNotIn("予約が確定しました", json.dumps(message, ensure_ascii=False))
            self.assertFalse(any(v.get("type") == "uri" for v in walk(message)))

    def test_capacity_rechecked_at_confirmation(self):
        with self.app.app_context():
            self.cards.times("salon", "studio", "2030-01-07")
            self.rows[0]["available"] = False
            message = self.cards.confirm("salon", "studio", self.rows[0]["starts_at"])
        self.assertFalse(any(v.get("type") == "uri" for v in walk(message)))
        self.assertEqual(self.slots.call_count, 2)

    def test_bad_menu_teacher_pair_is_rejected(self):
        for menu, teacher in [("salon", "tomoe"), ("private30", "studio"), ("unknown", "studio")]:
            with self.assertRaises(ValueError):
                self.cards.available(menu, teacher)
        self.slots.assert_not_called()

    def test_invalid_selection_restarts_safely(self):
        self.assertEqual(self.post([self.event("ld1:a=times&m=salon&i=studio&d=invalid")]).status_code, 200)
        self.assertIn("選び直して", self.reply()["text"])

    def test_downstream_error_does_not_invent_slots(self):
        self.slots.side_effect = lambda args: (None)
        self.post([self.event("ld1:a=dates&m=salon&i=studio")])
        self.assertIn("空き状況を確認できません", self.reply()["text"])

    def test_signature_required_and_body_cannot_change(self):
        for signature in ("", "invalid", "日本語"):
            self.assertEqual(self.post(signature=signature).status_code, 403)
        self.api.assert_not_called()

    def test_missing_secret_stays_unavailable(self):
        os.environ["LINE_CHANNEL_SECRET"] = ""
        self.assertEqual(self.post().status_code, 503)
        self.api.assert_not_called()

    def test_disabled_and_verification_events_do_not_send(self):
        self.assertEqual(self.post([]).status_code, 200)
        os.environ["LINE_BOOKING_ENABLED"] = "false"
        self.assertEqual(self.post().status_code, 200)
        self.api.assert_not_called()

    def test_unrelated_chats_groups_and_standby_are_ignored(self):
        events = [self.event(message={"type": "text", "text": "こんにちは"}), self.event(source={"type": "group"}),
                  self.event("different:data"), self.event(mode="standby"), self.event(replyToken="")]
        self.assertEqual(self.post(events).status_code, 200)
        self.api.assert_not_called()

    def test_duplicate_event_is_not_replied_twice(self):
        self.post()
        self.post()
        self.assertEqual(len([c for c in self.api.call_args_list if c.args[0] == "/message/reply"]), 1)

    def test_failed_reply_can_be_retried(self):
        def fail_reply(path, *args):
            if path == "/info":
                return {"basicId": lb.EXPECTED_ACCOUNT, "userId": "test-bot"}
            raise OSError("test transport error")
        self.api.side_effect = fail_reply
        self.assertEqual(self.post().status_code, 503)
        self.assertFalse(lb._delivered)
        self.api.side_effect = None
        self.assertEqual(self.post().status_code, 200)

    def test_wrong_account_and_destination_never_reply(self):
        self.api.side_effect = None
        self.api.return_value = {"basicId": "@another-account", "userId": "test-bot"}
        self.assertEqual(self.post().status_code, 503)
        self.assertTrue(all(c.args[0] == "/info" for c in self.api.call_args_list))
        self.api.reset_mock()
        self.api.return_value = {"basicId": lb.EXPECTED_ACCOUNT, "userId": "test-bot"}
        self.assertEqual(self.post(destination="other-bot").status_code, 403)
        self.assertTrue(all(c.args[0] == "/info" for c in self.api.call_args_list))

    def test_admin_status_does_not_expose_secrets(self):
        self.assertEqual(self.client.get("/api/admin/line-booking/status").status_code, 401)
        self.admin.return_value = True
        response = self.client.get("/api/admin/line-booking/status?verify=1")
        self.assertTrue(response.json["account_verified"])
        self.assertNotIn("test-access-token", response.text)
        self.assertNotIn("test-channel-secret", response.text)

    def test_bad_payloads_and_duplicate_action_fields_rejected(self):
        for raw in (b"not-json", b"{}", b"[]", b'{"events":{}}', b'{"events":[1]}'):
            self.assertEqual(self.post(raw=raw).status_code, 400)
        with self.assertRaises(ValueError):
            lb.parse_action("ld1:a=start&a=confirm")

    def test_public_url_requires_https_without_credentials(self):
        for url in ("http://example.com", "https://user:pass@example.com", "https://example.com/?q=x"):
            os.environ["PUBLIC_URL"] = url
            with self.assertRaises(ValueError):
                lb.public_url()


if __name__ == "__main__":
    unittest.main()
