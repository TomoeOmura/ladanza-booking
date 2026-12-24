"""Private, durable Glänz state with Calendar ETag compare-and-swap."""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import zlib
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib

from googleapiclient.errors import HttpError
from google_calendar import service

STATE_ID = "61a026e5e771060001"
MARKER = "GLANZ_BOOKING_V1\n"
MANIFEST_MARKER = "GLANZ_BOOKING_V2\n"
CHUNK_MARKER = "GLANZ_BOOKING_CHUNK_V1\n"
CHUNK_SIZE = 6000
MAX_ENCODED = 300_000


class Conflict(Exception):
    pass


class StateError(ValueError):
    pass


def empty_state():
    return {"version": 1, "slots": {}, "bookings": {}, "migration": None}


def encode(state):
    raw = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 1_000_000:
        raise ValueError("Booking archive required")
    value = MARKER + base64.b64encode(zlib.compress(raw, 9)).decode()
    if len(value) > MAX_ENCODED:
        raise ValueError("Booking archive required")
    return value


def decode(value):
    try:
        if not isinstance(value, str) or not value.startswith(MARKER) or len(value) > MAX_ENCODED:
            raise StateError("Unrecognized calendar state")
        inflater = zlib.decompressobj()
        raw = inflater.decompress(base64.b64decode(value[len(MARKER):], validate=True), 1_000_001)
        if len(raw) > 1_000_000 or not inflater.eof or inflater.unused_data:
            raise StateError("Invalid calendar state")
        state = json.loads(raw)
        if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("slots"), dict) or not isinstance(state.get("bookings"), dict):
            raise StateError("Invalid calendar state")
        return state
    except (binascii.Error, zlib.error, UnicodeError, json.JSONDecodeError) as exc:
        raise StateError("Invalid calendar state") from exc


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _event_body(event_id, description, *, chunk=False):
    return {"id": event_id, "description": description,
            "summary": "【グランツ予約システム設定】編集しないでください",
            "start": {"dateTime": "2000-01-01T00:00:00+09:00"},
            "end": {"dateTime": "2000-01-01T00:01:00+09:00"},
            "transparency": "transparent", "visibility": "private",
            "reminders": {"useDefault": False},
            "extendedProperties": {"private": {"source": "glanz-booking-chunk" if chunk else "glanz-booking-state"}}}


def _batch(client, operations, *, existing_ok=False):
    results, errors = {}, []
    def received(key, result, error):
        if error:
            if not (existing_ok and isinstance(error, HttpError) and error.resp.status == 409):
                errors.append(error)
        else:
            results[key] = result
    batch = client.new_batch_http_request(callback=received)
    for key, operation in operations.items():
        batch.add(operation, request_id=key)
    batch.execute()
    if errors:
        raise errors[0]
    return results


class CalendarStore:
    def calendar_id(self):
        value = os.getenv("GLANZ_CALENDAR_ID", "")
        if not value or value == os.getenv("GOOGLE_CALENDAR_ID"):
            raise RuntimeError("A separate Glanz calendar must be configured")
        return value

    def read(self):
        client = service()
        try:
            event = client.events().get(calendarId=self.calendar_id(), eventId=STATE_ID).execute()
        except HttpError as exc:
            if exc.resp.status == 404:
                return empty_state(), None
            raise
        if event.get("status") == "cancelled":
            raise RuntimeError("Booking state is unavailable")
        value = event.get("description", "")
        if value.startswith(MANIFEST_MARKER):
            try:
                manifest = json.loads(value[len(MANIFEST_MARKER):])
                parts = manifest["parts"]
                if (not isinstance(parts, list) or not 1 <= len(parts) <= 50
                        or any(not isinstance(p, str) or not re.fullmatch(r"[0-9a-f]{64}", p) for p in parts)
                        or type(manifest["length"]) is not int or not 1 <= manifest["length"] <= MAX_ENCODED):
                    raise StateError("Invalid calendar manifest")
                operations = {p: client.events().get(calendarId=self.calendar_id(), eventId="61c" + p) for p in parts}
                chunks = _batch(client, operations)
                payloads = []
                for p in parts:
                    chunk = chunks[p]
                    text = chunk.get("description", "")
                    if chunk.get("status") == "cancelled" or not text.startswith(CHUNK_MARKER):
                        raise StateError("Missing calendar chunk")
                    payload = text[len(CHUNK_MARKER):]
                    if len(payload) > CHUNK_SIZE or _digest(payload) != p:
                        raise StateError("Invalid calendar chunk")
                    payloads.append(payload)
                value = "".join(payloads)
                if len(value) != manifest["length"] or _digest(value) != manifest["sha256"]:
                    raise StateError("Incomplete calendar state")
            except (KeyError, TypeError, json.JSONDecodeError) as exc:
                raise StateError("Invalid calendar manifest") from exc
        return decode(value), event["etag"]

    def write(self, state, etag):
        client = service()
        events = client.events()
        value = encode(state)
        if len(value) > CHUNK_SIZE:
            payloads = [value[i:i + CHUNK_SIZE] for i in range(0, len(value), CHUNK_SIZE)]
            parts = [_digest(p) for p in payloads]
            bodies = {p: _event_body("61c" + p, CHUNK_MARKER + payload, chunk=True) for p, payload in zip(parts, payloads)}
            # Immutable parts become visible only when the root ETag update succeeds.
            _batch(client, {p: events.insert(calendarId=self.calendar_id(), body=b, sendUpdates="none") for p, b in bodies.items()}, existing_ok=True)
            saved = _batch(client, {p: events.get(calendarId=self.calendar_id(), eventId="61c" + p) for p in bodies})
            if any(saved[p].get("status") == "cancelled" or saved[p].get("description") != b["description"] for p, b in bodies.items()):
                raise StateError("Calendar did not retain the complete state")
            value = MANIFEST_MARKER + json.dumps({"parts": parts, "length": len(value), "sha256": _digest(value)}, separators=(",", ":"))
        body = {"description": value}
        if etag is None:
            body = _event_body(STATE_ID, value)
            operation = events.insert(calendarId=self.calendar_id(), body=body, sendUpdates="none")
        else:
            operation = events.patch(calendarId=self.calendar_id(), eventId=STATE_ID, body=body, sendUpdates="none")
            operation.headers["If-Match"] = etag
        try:
            result = operation.execute()
            if result.get("description") != value:
                raise StateError("Calendar did not retain the complete state")
            return result
        except HttpError as exc:
            if exc.resp.status in (409, 412):
                raise Conflict from exc
            raise

    def recover_truncated_import(self, state):
        """Only repair the exact, still-disabled V1 import that Calendar truncated."""
        if os.getenv("GLANZ_LINE_BOOKING_ENABLED", "false").lower() == "true":
            raise StateError("Import recovery is unavailable after launch")
        event = service().events().get(calendarId=self.calendar_id(), eventId=STATE_ID).execute()
        value = event.get("description", "")
        expected = encode(state)
        if (event.get("status") == "cancelled" or not value.startswith(MARKER)
                or len(value) != 8192 or len(expected) <= len(value) or expected[:len(value)] != value):
            raise StateError("The original import file is required")
        self.write(state, event["etag"])
        return {"slots": len(state["slots"]), "bookings": len(state["bookings"])}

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
        marker = "\n\n【グランツ予約管理】\n"
        original_description = (old or {}).get("description", "").split(marker, 1)[0]
        description = original_description + marker + "人数: " + str(booking.get("party_size", 1))
        if booking.get("memo"):
            description += "\nスタッフ用メモ: " + booking["memo"]
        body = {"summary": content, "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": (start + timedelta(minutes=slot["duration"])).isoformat()},
                "description": description,
                "transparency": "transparent" if cancelled else "opaque",
                "extendedProperties": {"private": {**(old or {}).get("extendedProperties", {}).get("private", {}),
                                                    "glanz_booking_id": booking["id"], "glanz_status": booking["status"]}}}
        if not old:
            body.update(id=event_id, visibility="private", reminders={"useDefault": False})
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
