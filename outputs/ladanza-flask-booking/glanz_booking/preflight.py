"""Owner-only checks using isolated test data and a private Calendar test event."""
from copy import deepcopy
from datetime import timedelta
import hashlib
import os
import re

from flask import jsonify

from . import core
from . import line_booking as line
from .reservation_cards import reservation_card
from .storage import Conflict, empty_state
from google_calendar import service


class TrialStore:
    """Never writes into the live reservation-state calendar event."""
    def __init__(self):
        self.state, self.version = empty_state(), 0

    def read(self):
        return deepcopy(self.state), self.version

    def write(self, state, version):
        if version != self.version:
            raise Conflict
        self.state, self.version = deepcopy(state), version + 1


def run(calendar_store, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise core.BookingError("確認ボタンから操作してください")
    token = os.getenv("GLANZ_LINE_CHANNEL_ACCESS_TOKEN", "")
    line.bot_identity(token)
    at = core.now()
    start = (at + timedelta(days=2)).replace(hour=3, minute=0, second=0, microsecond=0).isoformat()
    slot = core.validated_slot({"menu": core.PRIVATE, "instructor": "大村 尊", "starts_at": start})
    trial = TrialStore()
    trial.state["slots"][slot["id"]] = slot
    identity = {"display_name": "【動作確認用・実予約ではありません】", "nonce": request_id,
                "user_hash": line.signed_value("preflight-user-v1", request_id)}
    payload = {"menu": slot["menu"], "instructor": slot["instructor"], "starts_at": start}
    booking = core.reserve(trial, payload, identity, at=at)
    repeated = core.reserve(trial, payload, identity, at=at)
    if repeated["id"] != booking["id"] or len(trial.state["bookings"]) != 1:
        raise RuntimeError("Duplicate check failed")
    if core.available_slots(trial.state, slot["menu"], slot["instructor"], at=at)[0]["remaining"] != 0:
        raise RuntimeError("Capacity check failed")
    checks = {"booking": True, "duplicate_prevention": True, "occupied_capacity": True}
    event_id = "61" + hashlib.sha256(booking["id"].encode()).hexdigest()[:40]
    calendar_id = calendar_store.calendar_id()
    events = service().events()
    # Leave the test visibly cancelled, even if a later validation fails.
    try:
        calendar_store.project(booking, slot)
        event = events.get(calendarId=calendar_id, eventId=event_id).execute()
        if event.get("extendedProperties", {}).get("private", {}).get("glanz_status") != "confirmed" or event.get("transparency", "opaque") != "opaque":
            raise RuntimeError("Calendar booking readback failed")
        checks["calendar_booking"] = True
    finally:
        booking = core.cancel_booking(trial, booking["id"], at=at, user_hash=identity["user_hash"])
        calendar_store.project(booking, slot)
    event = events.get(calendarId=calendar_id, eventId=event_id).execute()
    if event.get("extendedProperties", {}).get("private", {}).get("glanz_status") != "cancelled" or event.get("transparency") != "transparent":
        raise RuntimeError("Calendar cancellation readback failed")
    if core.available_slots(trial.state, slot["menu"], slot["instructor"], at=at)[0]["remaining"] != 1:
        raise RuntimeError("Released capacity check failed")
    checks.update(cancellation=True, calendar_cancellation=True, restored_capacity=True)
    cards = line.BookingCards(lambda: {"menus": {v: {} for v in line.MENU_IDS.values()}},
                              lambda args: jsonify(core.available_slots(trial.state, args["menu"], args["instructor"], at=at)))
    value = {**slot, **booking}
    messages = [cards.menus(), cards.dates("private30", "takeru"), cards.times("private30", "takeru", start[:10]),
                line.flex("予約内容の確認", [line.card("ご予約内容", "動作確認用", [line.action("確定", "book", m="private30", i="takeru", s=start, n=request_id, k="0"*64)])]),
                line.flex("予約の確認", [reservation_card(value, "予約中 1件目", [line.action("キャンセルする", "cancel", b=booking["id"], k="0"*64)])])]
    line.line_api("/message/validate/reply", token, {"messages": messages})
    checks["line_card_format"] = True
    return {"checks": checks, "test_event_id": event_id, "checked_at": at.isoformat(),
            "line_delivery_tested": False, "real_devices_tested": False,
            "note": "実際のLINEでの送受信と、iPhone・Android実機での操作確認は別途必要です。"}
