"""Private, durable Glänz state with Calendar ETag compare-and-swap."""
from __future__ import annotations

import base64
import json
import os
import zlib
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib

from googleapiclient.errors import HttpError
from google_calendar import service

STATE_ID = "61a026e5e771060001"
MARKER = "GLANZ_BOOKING_V1\n"


class Conflict(Exception):
    pass


def empty_state():
    return {"version": 1, "slots": {}, "bookings": {}, "migration": None}


def encode(state):
    raw = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 1_000_000:
        raise ValueError("Booking archive required")
    value = MARKER + base64.b64encode(zlib.compress(raw, 9)).decode()
    if len(value) > 300_000:
        raise ValueError("Booking archive required")
    return value


def decode(value):
    if not value.startswith(MARKER):
        raise ValueError("Unrecognized calendar state")
    inflater = zlib.decompressobj()
    raw = inflater.decompress(base64.b64decode(value[len(MARKER):], validate=True), 1_000_001)
    if len(raw) > 1_000_000 or not inflater.eof:
        raise ValueError("Invalid calendar state")
    state = json.loads(raw)
    if state.get("version") != 1 or not isinstance(state.get("slots"), dict) or not isinstance(state.get("bookings"), dict):
        raise ValueError("Invalid calendar state")
    return state


class CalendarStore:
    def calendar_id(self):
        value = os.getenv("GLANZ_CALENDAR_ID", "")
        if not value or value == os.getenv("GOOGLE_CALENDAR_ID"):
            raise RuntimeError("A separate Glanz calendar must be configured")
        return value

    def read(self):
        try:
            event = service().events().get(calendarId=self.calendar_id(), eventId=STATE_ID).execute()
        except HttpError as exc:
            if exc.resp.status == 404:
                return empty_state(), None
            raise
        if event.get("status") == "cancelled":
            raise RuntimeError("Booking state is unavailable")
        return decode(event.get("description", "")), event["etag"]

    def write(self, state, etag):
        events = service().events()
        body = {"description": encode(state)}
        if etag is None:
            body.update({"id": STATE_ID, "summary": "【グランツ予約システム設定】編集しないでください",
                         "start": {"dateTime": "2000-01-01T00:00:00+09:00"},
                         "end": {"dateTime": "2000-01-01T00:01:00+09:00"},
                         "transparency": "transparent", "visibility": "private",
                         "extendedProperties": {"private": {"source": "glanz-booking-state"}}})
            operation = events.insert(calendarId=self.calendar_id(), body=body, sendUpdates="none")
        else:
            operation = events.patch(calendarId=self.calendar_id(), eventId=STATE_ID, body=body, sendUpdates="none")
            operation.headers["If-Match"] = etag
        try:
            return operation.execute()
        except HttpError as exc:
            if exc.resp.status in (409, 412):
                raise Conflict from exc
            raise

    def project(self, booking, slot):
        """Calendar display is a projection; CAS state above remains authoritative."""
        event_id = booking.get("legacy_calendar_event_id") or "61" + hashlib.sha256(booking["id"].encode()).hexdigest()[:40]
        events = service().events()
        try:
            old = events.get(calendarId=self.calendar_id(), eventId=event_id).execute()
        except HttpError as exc:
            if exc.resp.status != 404 or booking.get("legacy_calendar_event_id"):
                raise
            old = None
        if old and old.get("status") == "cancelled":
            raise RuntimeError("Calendar event was removed; review manually")
        start = datetime.fromisoformat(slot["starts_at"])
        cancelled = booking["status"] == "cancelled"
        content = ("【キャンセル】" if cancelled else "") + booking["name"] + "｜" + (slot["menu"] if slot["instructor"] == "スタジオ主催" else slot["instructor"] + " 個人レッスン")
        body = {"summary": content, "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": (start + timedelta(minutes=slot["duration"])).isoformat()},
                "transparency": "transparent" if cancelled else "opaque",
                "extendedProperties": {"private": {**(old or {}).get("extendedProperties", {}).get("private", {}),
                                                    "glanz_booking_id": booking["id"], "glanz_status": booking["status"]}}}
        if not old:
            body.update(id=event_id, description="グランツ予約管理より登録。人数: " + str(booking.get("party_size", 1)), visibility="private")
            operation = events.insert(calendarId=self.calendar_id(), body=body, sendUpdates="none")
        else:
            if all(old.get(k) == v for k, v in body.items()):
                return
            operation = events.patch(calendarId=self.calendar_id(), eventId=event_id, body=body, sendUpdates="none")
            operation.headers["If-Match"] = old["etag"]
        operation.execute()


def transact(store, update):
    for _ in range(5):
        state, etag = store.read()
        updated = deepcopy(state)
        result = update(updated)
        if updated == state:
            return result
        try:
            store.write(updated, etag)
            return result
        except Conflict:
            continue
    raise RuntimeError("Calendar is busy; retry the same operation")
