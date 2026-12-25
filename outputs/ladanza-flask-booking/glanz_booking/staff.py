"""Staff accounts, scoped access and atomic desk bookings."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import timedelta

from itsdangerous import BadSignature, URLSafeSerializer, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from . import core
from .storage import transact

ROLES = {"reception": "受付担当", "teacher": "担当講師", "viewer": "閲覧のみ"}
SESSION_SECONDS = 12 * 60 * 60
_attempts = OrderedDict()
_attempt_lock = threading.Lock()


def owner_secret():
    return os.getenv("GLANZ_ADMIN_TOKEN") or os.getenv("ADMIN_TOKEN", "")


def is_owner(header):
    expected = owner_secret()
    return bool(expected) and hmac.compare_digest(header.encode(), ("Bearer " + expected).encode())


def serializer():
    if not owner_secret():
        raise core.BookingError("管理者の接続設定を確認してください", 503)
    return URLSafeTimedSerializer(owner_secret(), salt="glanz-staff-session-v1")


def public_account(account):
    return {**{k: account.get(k) for k in ("id", "username", "name", "role", "instructor", "enabled", "version")},
            "pending": bool(account.get("invite_nonce"))}


def resolve(state, actor):
    if actor.get("role") == "owner":
        return {"id": "owner", "name": "管理者", "role": "owner", "instructor": ""}
    account = state.get("staff_accounts", {}).get(actor.get("id"))
    if not account or not account.get("enabled") or account.get("version") != actor.get("version"):
        raise core.BookingError("ログインし直してください", 401)
    return public_account(account)


def authenticate(store, header):
    if is_owner(header):
        return {"id": "owner", "name": "管理者", "role": "owner", "instructor": ""}
    if not header.startswith("Bearer staff.") or len(header) > 2048:
        raise core.BookingError("ログイン情報を確認してください", 401)
    try:
        actor = serializer().loads(header[len("Bearer staff."):], max_age=SESSION_SECONDS)
        if not isinstance(actor, dict) or set(actor) != {"id", "version"}:
            raise BadSignature("Invalid staff session")
    except BadSignature:
        raise core.BookingError("ログインの有効期限が切れました。ログインし直してください", 401)
    state, _ = store.read()
    return resolve(state, actor)


def session(account):
    return "staff." + serializer().dumps({"id": account["id"], "version": account["version"]})


def login(store, username, password, address):
    if not isinstance(username, str) or not isinstance(password, str) or len(username) > 40 or len(password) > 200:
        raise core.BookingError("ログインIDとパスワードを確認してください", 401)
    username = username.strip().lower()
    # Bounded, per-worker throttling. No passwords, tokens or message content are kept.
    keys = ("ip:" + (address or "unknown"), "user:" + username)
    current = time.monotonic()
    with _attempt_lock:
        for key in keys:
            count, started = _attempts.get(key, (0, current))
            if current - started >= 600:
                count, started = 0, current
            if count >= 10:
                raise core.BookingError("ログイン試行が続いています。10分ほど待ってからお試しください", 429)
            _attempts[key] = (count + 1, started)
            _attempts.move_to_end(key)
        while len(_attempts) > 2000:
            _attempts.popitem(last=False)
    state, _ = store.read()
    account = next((a for a in state.get("staff_accounts", {}).values() if a["username"] == username), None)
    if not account or not account.get("enabled") or not check_password_hash(account["password_hash"], password):
        raise core.BookingError("ログインIDとパスワードを確認してください", 401)
    with _attempt_lock:
        for key in keys:
            _attempts.pop(key, None)
    return {"token": session(account), "actor": public_account(account), "expires_in": SESSION_SECONDS}


def allowed(actor, slot, *, write=False):
    if write and actor["role"] == "viewer":
        return False
    return actor["role"] != "teacher" or (slot["menu"] == core.PRIVATE and slot["instructor"] == actor.get("instructor"))


def authorize(state, actor, slot, *, write=True):
    current = resolve(state, actor)
    if not allowed(current, slot, write=write):
        raise core.BookingError("この予約を操作する権限がありません", 403)
    return current


def validate_password(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 200 or value.isspace():
        raise core.BookingError("パスワードは10〜200文字で設定してください")
    return generate_password_hash(value)


def save_account(store, payload, account_id=None):
    if not isinstance(payload, dict):
        raise core.BookingError("スタッフの入力内容を確認してください")
    username = payload.get("username", "")
    if not isinstance(username, str):
        raise core.BookingError("ログインIDを確認してください")
    username = username.strip().lower()
    name = clean_text(payload.get("name"), "お名前", 80)
    role, instructor = payload.get("role"), payload.get("instructor", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,39}", username) or role not in ROLES:
        raise core.BookingError("ログインIDは半角英数字など3〜40文字、権限は一覧から選んでください")
    if role == "teacher" and instructor not in core.TEACHERS:
        raise core.BookingError("担当する先生を選んでください")
    instructor = instructor if role == "teacher" else ""
    hashed = validate_password(payload.get("password")) if not account_id or payload.get("password") else None
    new_id = account_id or secrets.token_hex(16)
    def update(state):
        accounts = state.setdefault("staff_accounts", {})
        old = accounts.get(new_id)
        if account_id and not old:
            raise core.BookingError("スタッフが見つかりません", 404)
        if old and payload.get("expected_version") != old["version"]:
            raise core.BookingError("スタッフ設定が更新されています。読み直してください", 409)
        if not old and len(accounts) >= 50:
            raise core.BookingError("スタッフは50名まで登録できます")
        if any(a["username"] == username and a["id"] != new_id for a in accounts.values()):
            raise core.BookingError("このログインIDは使われています", 409)
        account = {"id": new_id, "username": username, "name": name, "role": role,
                   "instructor": instructor, "enabled": payload.get("enabled", True) is True,
                   "version": (old or {}).get("version", 0) + 1,
                   "password_hash": hashed or old["password_hash"], "updated_at": core.now().isoformat()}
        accounts[new_id] = account
        return public_account(account)
    return transact(store, update)


def change_password(store, actor, payload):
    new_hash = validate_password(payload.get("new_password"))
    old_password = payload.get("current_password", "")
    if not isinstance(old_password, str) or len(old_password) > 200:
        raise core.BookingError("現在のパスワードを確認してください")
    def update(state):
        current = resolve(state, actor)
        if current["role"] == "owner":
            raise core.BookingError("管理者パスワードはサーバー設定で管理しています", 403)
        account = state["staff_accounts"][current["id"]]
        if not check_password_hash(account["password_hash"], old_password):
            raise core.BookingError("現在のパスワードを確認してください", 403)
        account.update(password_hash=new_hash, version=account["version"] + 1, updated_at=core.now().isoformat())
        return {"token": session(account), "actor": public_account(account)}
    return transact(store, update)


def invite_serializer():
    if not owner_secret():
        raise core.BookingError("管理者の接続設定を確認してください", 503)
    return URLSafeSerializer(owner_secret(), salt="glanz-staff-invitation-v1")


def invitation(account):
    if not account.get("invite_nonce"):
        return None
    from .line_booking import public_url
    token = invite_serializer().dumps({"id": account["id"], "nonce": account["invite_nonce"]})
    return {"url": public_url() + "/staff/start#" + token, "expires_at": account["invite_expires_at"]}


def invite_account(store, payload, account_id=None):
    if not isinstance(payload, dict):
        raise core.BookingError("お名前とログインIDを確認してください")
    name = clean_text(payload.get("name"), "お名前", 80)
    username = clean_text(payload.get("username"), "ログインID", 40).lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,39}", username):
        raise core.BookingError("ログインIDは半角英数字など3〜40文字で入力してください")
    new_id, nonce = account_id or secrets.token_hex(16), secrets.token_hex(24)
    def update(state):
        accounts = state.setdefault("staff_accounts", {})
        old = accounts.get(new_id)
        if account_id and (not old or not old.get("invite_nonce")):
            raise core.BookingError("初回設定済みです。スタッフの設定から変更してください", 409)
        if old and payload.get("expected_version") != old["version"]:
            raise core.BookingError("スタッフ設定が更新されています。読み直してください", 409)
        if not old and len(accounts) >= 50:
            raise core.BookingError("スタッフは50名まで登録できます")
        if any(a["username"] == username and a["id"] != new_id for a in accounts.values()):
            raise core.BookingError("このログインIDは使われています", 409)
        account = {"id": new_id, "username": username, "name": name, "role": "reception", "instructor": "",
                   "enabled": False, "version": (old or {}).get("version", 0) + 1,
                   "password_hash": "", "invite_nonce": nonce,
                   "invite_expires_at": (core.now() + timedelta(days=7)).isoformat(), "updated_at": core.now().isoformat()}
        accounts[new_id] = account
        return {**public_account(account), "invitation": invitation(account)}
    return transact(store, update)


def invitation_payload(token):
    if not isinstance(token, str) or len(token) > 1000:
        raise core.BookingError("初回設定リンクを確認してください")
    try:
        item = invite_serializer().loads(token)
        if not isinstance(item, dict) or set(item) != {"id", "nonce"} or not all(isinstance(v, str) for v in item.values()):
            raise ValueError
        return item
    except (BadSignature, ValueError, TypeError) as exc:
        raise core.BookingError("初回設定リンクが無効、使用済み、または期限切れです。管理者に再発行をご依頼ください") from exc


def invited_account(state, token):
    item = invitation_payload(token)
    account = state.get("staff_accounts", {}).get(item["id"])
    if (not account or not account.get("invite_nonce")
            or not hmac.compare_digest(item["nonce"], account["invite_nonce"])
            or core.moment(account["invite_expires_at"]) <= core.now()):
        raise core.BookingError("初回設定リンクが無効、使用済み、または期限切れです。管理者に再発行をご依頼ください")
    return account


def inspect_invitation(store, token):
    invitation_payload(token)
    account = invited_account(store.read()[0], token)
    return {"name": account["name"], "username": account["username"], "expires_at": account["invite_expires_at"]}


def activate_invitation(store, token, password):
    invitation_payload(token)
    invited_account(store.read()[0], token)
    hashed = validate_password(password)
    def update(state):
        account = invited_account(state, token)
        account.update(password_hash=hashed, enabled=True, version=account["version"] + 1, updated_at=core.now().isoformat())
        account.pop("invite_nonce")
        account.pop("invite_expires_at")
        return public_account(account)
    return transact(store, update)


def clean_text(value, label, maximum, *, required=True):
    if not isinstance(value, str):
        raise core.BookingError(label + "を確認してください")
    value = value.strip()
    if (required and not value) or len(value) > maximum or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise core.BookingError(label + "は" + str(maximum) + "文字以内で入力してください")
    return value


def fields(payload):
    if not isinstance(payload, dict):
        raise core.BookingError("予約の入力内容を確認してください")
    name = clean_text(payload.get("name"), "お名前", 80)
    memo = clean_text(payload.get("memo", ""), "スタッフ用メモ", 500, required=False)
    party_size = payload.get("party_size")
    if type(party_size) is not int or not 1 <= party_size <= 100:
        raise core.BookingError("人数は1〜100名で入力してください")
    sid = payload.get("slot_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{32}", sid):
        raise core.BookingError("予約する日時を選んでください")
    return {"slot_id": sid, "name": name, "party_size": party_size, "memo": memo}


def writable():
    if os.getenv("GLANZ_LINE_BOOKING_ENABLED", "false").lower() != "true":
        raise core.BookingError("移行準備中です。予約の追加・変更・キャンセルは本番切り替え後に利用できます", 409)


def check_booking(state, actor, values, old=None):
    slot = state["slots"].get(values["slot_id"])
    if not slot:
        raise core.BookingError("予約枠が見つかりません。最新の空きを確認してください", 409)
    current = authorize(state, actor, slot)
    if old:
        authorize(state, actor, state["slots"][old["slot_id"]])
    moving = not old or old["slot_id"] != slot["id"]
    increasing = not old or values["party_size"] > old.get("party_size", 1)
    if (moving or increasing) and (not slot["enabled"] or core.moment(slot["starts_at"]) <= core.now()):
        raise core.BookingError("開始済みまたは受付停止中の枠です。別の枠を選んでください", 409)
    existing = old.get("party_size", 1) if old and not moving else 0
    if core.occupied(state, slot["id"]) - existing + values["party_size"] > slot["capacity"]:
        raise core.BookingError("人数が空き枠を超えています。最新の空きを確認してください", 409)
    if slot["menu"] == core.PRIVATE and values["party_size"] != 1:
        raise core.BookingError("個人レッスンは1枠1件で登録してください")
    # Preserve verified LINE ownership; never infer it from a typed customer name.
    if old and old.get("user_hash") and moving:
        start = core.moment(slot["starts_at"])
        end = start + timedelta(minutes=slot["duration"])
        for other in state["bookings"].values():
            if other["id"] == old["id"] or other["status"] != "confirmed" or other.get("user_hash") != old["user_hash"]:
                continue
            other_slot = state["slots"][other["slot_id"]]
            other_start = core.moment(other_slot["starts_at"])
            if start < other_start + timedelta(minutes=other_slot["duration"]) and end > other_start:
                raise core.BookingError("このお客様は同じ時間に別の予約があります", 409)
    return current


def audit(booking, actor, action, before=None):
    snapshot = {k: booking.get(k) for k in ("slot_id", "name", "party_size", "memo", "status")}
    record = {"at": core.now().isoformat(), "actor": actor["name"], "actor_id": actor["id"],
              "action": action, "before": before, "after": snapshot}
    booking["history"] = (booking.get("history", []) + [record])[-20:]
    booking["version"] = booking.get("version", 0) + 1
    booking["updated_at"] = record["at"]


def create_booking(store, actor, payload):
    writable()
    values = fields(payload)
    request_id = payload.get("request_id", "")
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f-]{32,36}", request_id):
        raise core.BookingError("入力画面を開き直してください")
    bid = hashlib.sha256(("glanz-desk|" + actor["id"] + "|" + request_id).encode()).hexdigest()[:32]
    def update(state):
        if bid in state["bookings"]:
            booking = state["bookings"][bid]
            authorize(state, actor, state["slots"][booking["slot_id"]])
            return booking
        current = check_booking(state, actor, values)
        booking = {"id": bid, **values, "status": "confirmed", "source": "staff",
                   "access_nonce": secrets.token_hex(24), "created_at": core.now().isoformat()}
        audit(booking, current, "予約を追加")
        state["bookings"][bid] = booking
        return booking
    return transact(store, update)


def edit_booking(store, actor, bid, payload):
    writable()
    values = fields(payload)
    def update(state):
        booking = state["bookings"].get(bid)
        if not booking:
            raise core.BookingError("予約が見つかりません", 404)
        authorize(state, actor, state["slots"][booking["slot_id"]])
        if booking["status"] != "confirmed":
            raise core.BookingError("キャンセル済みの予約は変更できません", 409)
        if payload.get("expected_version") != booking.get("version", 0):
            raise core.BookingError("ほかの操作で予約が更新されています。一覧を更新して確認してください", 409)
        current = check_booking(state, actor, values, booking)
        before = {k: booking.get(k) for k in ("slot_id", "name", "party_size", "memo", "status")}
        if any(booking.get(k, "") != v for k, v in values.items()):
            booking.update(values)
            audit(booking, current, "予約を変更", before)
        return booking
    return transact(store, update)


def cancel_booking(store, actor, bid, expected_version):
    writable()
    def update(state):
        booking = state["bookings"].get(bid)
        if not booking:
            raise core.BookingError("予約が見つかりません", 404)
        current = authorize(state, actor, state["slots"][booking["slot_id"]])
        if booking["status"] == "cancelled":
            return booking
        if expected_version != booking.get("version", 0):
            raise core.BookingError("予約が更新されています。一覧を更新して確認してください", 409)
        before = {k: booking.get(k) for k in ("slot_id", "name", "party_size", "memo", "status")}
        booking.update(status="cancelled", cancelled_at=core.now().isoformat())
        audit(booking, current, "予約をキャンセル", before)
        return booking
    return transact(store, update)

