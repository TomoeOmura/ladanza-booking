import base64
import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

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
        lb.register_line_booking(self.app, settings_provider=self.settings, slots_provider=self.slots, admin_required=self.admin)
        self.cards = lb.BookingCards(self.settings, self.slots)
        self.api = patch.object(lb, "line_api", return_value={"basicId": lb.EXPECTED_ACCOUNT, "userId": "test-bot", "displayName": "La Danza"}).start()
        self.addCleanup(patch.stopall)

    def event(self, data=None, **changes):
        event = {"type": "message", "source": {"type": "user", "userId": "test-user"}, "replyToken": "test-reply", "webhookEventId": "test-event",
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

    def test_start_returns_configured_menu_buttons(self):
        self.assertEqual(self.post().status_code, 200)
        message = self.reply()
        self.assertEqual(message["type"], "flex")
        self.assertEqual(len([v for v in walk(message) if v.get("type") == "button"]), 8)
        self.slots.assert_not_called()

    def test_private_selects_teacher_before_dates(self):
        message = self.cards.respond({"a": "menu", "m": "private30"})
        data = [v["data"] for v in walk(message) if v.get("type") == "postback"]
        self.assertEqual(len([d for d in data if "a=dates" in d]), 3)
        self.slots.assert_not_called()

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

    def test_confirmation_is_only_a_prefilled_form_link(self):
        with self.app.app_context():
            message = self.cards.confirm("salon", "studio", self.rows[0]["starts_at"])
        uri = next(v["uri"] for v in walk(message) if v.get("type") == "uri")
        self.assertTrue(uri.startswith("https://booking.example.com/?"))
        params = parse_qs(urlparse(uri).query)
        self.assertEqual(params["menu"], ["サロン"])
        self.assertEqual(params["starts_at"], [self.rows[0]["starts_at"]])
        self.assertNotIn("userId", params)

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
