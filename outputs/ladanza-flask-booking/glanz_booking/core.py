"""Glänz booking rules. Only explicitly published slots can be booked."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .storage import transact

JST = ZoneInfo("Asia/Tokyo")
TEACHERS = {"大村 尊", "大村 友恵", "村松 樹", "別當 純也", "廣瀬 裕貴"}
SALON = "サロンドグランツ"
PRIVATE = "個人レッスン 30分"


class BookingError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def moment(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Timezone is required")
    return parsed.astimezone(JST)


def now():
    return datetime.now(JST)


def slot_id(menu, teacher, starts_at):
    return hashlib.sha256((menu + "|" + teacher + "|" + moment(starts_at).isoformat()).encode()).hexdigest()[:32]


def validated_slot(payload):
    menu, teacher = payload.get("menu"), payload.get("instructor")
    if not ((menu == SALON and teacher == "スタジオ主催") or (menu == PRIVATE and teacher in TEACHERS)):
        raise BookingError("予約メニューを確認してください")
    start = moment(str(payload.get("starts_at", "")))
    capacity = int(payload.get("capacity", 20 if menu == SALON else 1))
    duration = int(payload.get("duration", 30))
    if not 1 <= capacity <= 100 or (menu == PRIVATE and capacity != 1) or duration not in (30, 60, 90, 120, 150, 180, 210, 240):
        raise BookingError("定員・所要時間を確認してください")
    if start.second or start.microsecond or start.minute not in (0, 30):
        raise BookingError("開始時刻は30分単位で指定してください")
    if menu == PRIVATE and duration != 30:
        raise BookingError("個人レッスンの予約枠は30分です")
    details = payload.get("session", {})
    if not isinstance(details, dict) or any(k not in {"title", "fee", "note", "attendants"} for k in details):
        raise BookingError("案内の項目を確認してください")
    if any(not isinstance(v, str) or len(v) > 500 for v in details.values()):
        raise BookingError("案内は各500文字以内で入力してください")
    return {"id": slot_id(menu, teacher, start.isoformat()), "menu": menu, "instructor": teacher,
            "starts_at": start.isoformat(), "capacity": capacity, "duration": duration,
            "enabled": payload.get("enabled", True) is True, "session": details}


def roster(state, sid):
    return [b for b in state["bookings"].values() if b["slot_id"] == sid and b["status"] == "confirmed"]


def occupied(state, sid):
    return sum(b.get("party_size", 1) for b in roster(state, sid))


def booking_deadline(slot):
    start = moment(slot["starts_at"])
    deadline = start
    if slot["instructor"] == "大村 友恵":
        deadline = start - timedelta(hours=5)
    elif slot["instructor"] == "別當 純也":
        deadline = (start - timedelta(days=1)).replace(hour=22, minute=0)
    return deadline


def bookable(slot, at):
    return slot["enabled"] and at < booking_deadline(slot)


def cancellable(slot, at):
    deadline = moment(slot["starts_at"])
    if slot["menu"] == SALON:
        deadline = (deadline - timedelta(days=1)).replace(hour=22, minute=0)
    return at < deadline


def available_slots(state, menu, teacher, at=None):
    at = at or now()
    result = []
    for slot in state["slots"].values():
        if slot["menu"] != menu or slot["instructor"] != teacher or not bookable(slot, at):
            continue
        remaining = max(0, slot["capacity"] - occupied(state, slot["id"]))
        result.append({**slot, "remaining": remaining, "available": remaining > 0})
    return sorted(result, key=lambda x: x["starts_at"])


def reserve(store, payload, identity, at=None):
    at = at or now()
    if (not isinstance(identity, dict) or not re.fullmatch(r"[0-9a-f]{64}", identity.get("user_hash", ""))
            or not re.fullmatch(r"[0-9a-f]{32}", identity.get("nonce", ""))):
        raise BookingError("LINEから予約してください", 403)
    name = identity.get("display_name", "")
    if not name or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise BookingError("LINEの表示名を確認できません")
    sid = slot_id(payload.get("menu", ""), payload.get("instructor", ""), payload.get("starts_at", ""))
    bid = hashlib.sha256((identity["user_hash"] + "|" + sid + "|" + identity["nonce"]).encode()).hexdigest()[:32]

    def update(state):
        if bid in state["bookings"]:
            return state["bookings"][bid]
        slot = state["slots"].get(sid)
        if not slot:
            raise BookingError("この予約枠は現在公開されていません", 409)
        for existing in roster(state, sid):
            if existing.get("user_hash") == identity["user_hash"]:
                return existing
        if not bookable(slot, at) or occupied(state, sid) >= slot["capacity"]:
            raise BookingError("満席または受付時間外です。別の日時をお選びください", 409)
        start, end = moment(slot["starts_at"]), moment(slot["starts_at"]) + timedelta(minutes=slot["duration"])
        for other in state["bookings"].values():
            if other["status"] != "confirmed" or other.get("user_hash") != identity["user_hash"]:
                continue
            other_slot = state["slots"][other["slot_id"]]
            other_start = moment(other_slot["starts_at"])
            if start < other_start + timedelta(minutes=other_slot["duration"]) and end > other_start:
                raise BookingError("同じ時間にご予約があります。「予約確認」からご確認ください", 409)
        booking = {"id": bid, "slot_id": sid, "name": name, "user_hash": identity["user_hash"],
                   "status": "confirmed", "access_nonce": secrets.token_hex(24), "source": "line",
                   "created_at": at.isoformat(), "privacy_consent_at": at.isoformat(), "party_size": 1}
        state["bookings"][bid] = booking
        return booking
    return transact(store, update)


def token_for(booking, secret):
    if not secret:
        raise RuntimeError("Glanz LINE secret missing")
    mac = hmac.new(secret.encode(), ("glanz-reservation-v1|" + booking["id"] + "|" + booking["access_nonce"]).encode(), hashlib.sha256).hexdigest()
    return booking["id"] + "." + mac


def authenticate(state, token, secret):
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}\.[0-9a-f]{64}", token):
        return None
    booking = state["bookings"].get(token[:32])
    return booking if booking and hmac.compare_digest(token_for(booking, secret), token) else None


def cancel_booking(store, bid, at=None, *, admin=False, user_hash=None):
    at = at or now()
    def update(state):
        booking = state["bookings"].get(bid)
        if not booking:
            raise BookingError("予約が見つかりません", 404)
        if user_hash is not None and booking.get("user_hash") != user_hash:
            raise BookingError("このLINEアカウントの予約ではありません", 403)
        if booking["status"] == "cancelled":
            return booking
        slot = state["slots"][booking["slot_id"]]
        if not admin and not cancellable(slot, at):
            raise BookingError("キャンセル受付期限を過ぎています。グランツ公式LINEのチャットへご連絡ください", 409)
        booking.update(status="cancelled", cancelled_at=at.isoformat(), version=booking.get("version", 0) + 1,
                       updated_at=at.isoformat())
        return booking
    return transact(store, update)


def claim_booking(store, token, secret, user_hash):
    if not re.fullmatch(r"[0-9a-f]{64}", user_hash):
        raise BookingError("LINEから引き継いでください", 403)
    def update(state):
        booking = authenticate(state, token, secret)
        if not booking or booking.get("source") not in {"pochico", "staff"}:
            raise BookingError("引き継ぐ予約を確認できません", 404)
        if booking.get("user_hash") and booking["user_hash"] != user_hash:
            raise BookingError("この予約は別のLINEアカウントに登録済みです", 409)
        if not booking.get("user_hash"):
            booking.update(user_hash=user_hash, linked_at=now().isoformat(), link_method="private-reservation-link")
        return booking
    return transact(store, update)


def link_verified_legacy(store, verified):
    """Only called after the exact imported ID was resolved by this LINE bot."""
    if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in verified.values()):
        raise BookingError("LINEの本人照合結果を確認できません", 403)
    def update(state):
        count = 0
        for booking in state["bookings"].values():
            owner = verified.get(booking.get("legacy_user_id"))
            if booking.get("source") != "pochico" or not owner:
                continue
            if booking.get("user_hash") and booking["user_hash"] != owner:
                continue
            if not booking.get("user_hash"):
                booking.update(user_hash=owner, linked_at=now().isoformat(), link_method="verified-line-profile")
            count += 1
        return count
    return transact(store, update)


def save_slots(store, payloads, *, authorize=None):
    if not isinstance(payloads, list) or not 1 <= len(payloads) <= 500:
        raise BookingError("予約枠は1〜500件で指定してください")
    slots = [validated_slot(p) for p in payloads]
    def update(state):
        for slot in slots:
            if authorize:
                authorize(state, slot)
            old = state["slots"].get(slot["id"])
            if old and occupied(state, slot["id"]) > slot["capacity"]:
                raise BookingError("予約済み人数より少ない定員には変更できません", 409)
            state["slots"][slot["id"]] = slot
        return slots
    return transact(store, update)

