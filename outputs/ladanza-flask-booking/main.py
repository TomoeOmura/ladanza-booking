from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import unicodedata
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, g, jsonify, request, send_from_directory
import sys
import ladanza_staff
import ladanza_bulk
from booking_guard import serialized

from line_notification import send_line_admin_notification
from line_booking import line_booking_request_key, public_url as line_public_url, register_line_booking
import ticket_integration
from studio_sessions import (
    CLOSED_DATES, JANUARY, LAST_PUBLISHED_DAY, LUNCH_DAY, PUBLISHED,
    published_settings, session_details,
)
from google_calendar import (
    calendar_for,
    cancel_booking_event,
    create_event,
    find_booking_by_number,
    find_bookings_by_phone_hash,
    find_bookings_by_line_user_hash,
    get_event,
    list_calendar_events,
    load_calendar_settings,
    save_calendar_settings,
    test_calendar_connection,
    update_booking_contact,
)

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")
app = Flask(__name__, static_folder=None)
JST = ZoneInfo("Asia/Tokyo")

DEFAULT_MENUS = {
    "個人レッスン 60分": {"duration": 60, "capacity": 1},
    "個人レッスン 30分": {"duration": 30, "capacity": 1},
    "無料体験 20分": {"duration": 20, "capacity": 1},
    "初心者パック 30分": {"duration": 30, "capacity": 1},
    "初級パック 30分": {"duration": 30, "capacity": 1},
    "サロン": {"duration": 30, "capacity": 10},
    "チャーター 30分": {"duration": 30, "capacity": 6},
    "テーマパークダンス 60分": {"duration": 60, "capacity": 15},
    "社会人サークル 60分": {"duration": 60, "capacity": 10},
}
TIME_SLOTS = [f"{hour:02d}:{minute:02d}" for hour in range(10, 22) for minute in (0, 30)]
DEFAULT_WEEKLY_SLOTS = {str(day): (TIME_SLOTS.copy() if day < 6 else []) for day in range(7)}
PRIVATE_INSTRUCTORS = ["大村 尊", "大村 友恵", "廣瀬 裕貴"]
GROUP_INSTRUCTOR = "スタジオ主催"
INSTRUCTORS = PRIVATE_INSTRUCTORS + [GROUP_INSTRUCTOR]
GROUP_SCHEDULES = {
    "サロン": "サロン",
    "チャーター 30分": "チャーター",
    "テーマパークダンス 60分": "テーマパークダンス",
    "社会人サークル 60分": "社会人サークル",
}
SCHEDULE_RESOURCES = PRIVATE_INSTRUCTORS + list(GROUP_SCHEDULES.values())
DEFAULT_INSTRUCTOR_SLOTS = {name: deepcopy(DEFAULT_WEEKLY_SLOTS) for name in SCHEDULE_RESOURCES}
DEFAULT_INSTRUCTOR_SLOTS["テーマパークダンス"] = {str(day): [] for day in range(7)}
DEFAULT_INSTRUCTOR_SLOTS["社会人サークル"] = {str(day): (["19:30"] if day == 2 else []) for day in range(7)}
DEFAULT_SETTINGS = {
    "open_time": "10:00", "close_time": "22:00", "slot_interval": 30,
    "closed_weekdays": [6], "weekly_slots": DEFAULT_WEEKLY_SLOTS,
    "instructor_slots": DEFAULT_INSTRUCTOR_SLOTS,
    "date_overrides": {name: {} for name in SCHEDULE_RESOURCES}, "menus": DEFAULT_MENUS,
}

_settings_cache: dict | None = None
_settings_cache_until: datetime | None = None


def token_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def contact_digest(kind: str, value: str) -> str:
    return token_digest(f"{kind}:{value}")


def reservation_token(event_id: str, request_key: str) -> str:
    """Create a repeatable opaque token from the browser's random request key."""
    raw = event_id.encode("ascii") + b"." + request_key.encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def event_id_from_request(request_key: str) -> str:
    return "1d" + hashlib.sha256(request_key.encode("utf-8")).hexdigest()[:40]


def event_id_from_token(token: str) -> str | None:
    try:
        padding = "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(token + padding)
        event_id_bytes, request_key_bytes = raw.split(b".", 1)
        event_id = event_id_bytes.decode("ascii")
        request_key = request_key_bytes.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if not re.fullmatch(r"1d[0-9a-f]{40}", event_id):
        return None
    return event_id if 20 <= len(request_key) <= 100 else None


def parse_start(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=JST)
    return parsed.astimezone(JST)


def event_private(event: dict) -> dict:
    return event.get("extendedProperties", {}).get("private", {})


def event_window(event: dict) -> tuple[datetime, datetime]:
    def parse(value: dict) -> datetime:
        if value.get("dateTime"):
            return parse_start(value["dateTime"])
        return datetime.combine(date.fromisoformat(value["date"]), time.min, JST)
    return parse(event["start"]), parse(event["end"])


def event_is_active(event: dict) -> bool:
    private = event_private(event)
    return (event.get("status") != "cancelled"
            and private.get("status", "confirmed") != "cancelled"
            and event.get("transparency") != "transparent")


def event_instructor(event: dict) -> str | None:
    tagged = event_private(event).get("instructor")
    if tagged:
        return tagged
    for line in (event.get("description") or "").splitlines():
        if line.startswith("講師:"):
            return line.split(":", 1)[1].strip() or None
    return None


def description_value(event: dict, label: str) -> str:
    prefix = f"{label}:"
    for line in (event.get("description") or "").splitlines():
        if line.startswith(prefix):
            return line.split(":", 1)[1].strip()
    return ""


def normalize_phone(value: object) -> str:
    return re.sub(r"[\s\-‐‑‒–—―−ー()]", "", unicodedata.normalize("NFKC", str(value)))


def normalize_lookup_payload(payload: dict) -> tuple[str, str, str] | None:
    booking_id = str(payload.get("reservation_number", "")).strip().upper().replace(" ", "")
    if re.fullmatch(r"[0-9A-F]{8}", booking_id):
        booking_id = "LD-" + booking_id
    contact = str(payload.get("contact", "")).strip()
    if not re.fullmatch(r"LD-[0-9A-F]{8}", booking_id) or not contact:
        return None
    if "@" in contact:
        email = contact.lower()
        if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return None
        return booking_id, "email", email
    phone = normalize_phone(contact)
    if not re.fullmatch(r"[0-9]{10,11}", phone):
        return None
    return booking_id, "phone", phone


def normalize_lookup_phone(payload: dict) -> str | None:
    phone = normalize_phone(payload.get("contact", ""))
    return phone if re.fullmatch(r"[0-9]{10,11}", phone) else None


def lookup_contact_matches(event: dict, kind: str, value: str) -> bool:
    private = event_private(event)
    stored_hash = private.get(f"{kind}_hash", "")
    if stored_hash:
        return hmac.compare_digest(stored_hash, contact_digest(kind, value))
    if kind == "email":
        stored = description_value(event, "メール").lower()
    else:
        stored = normalize_phone(description_value(event, "電話"))
    return bool(stored) and hmac.compare_digest(stored, value)


def public_menu_name(menu: str) -> str:
    if menu == "社会人サークル 60分":
        return "社会人サークル"
    return "チャーター" if menu == "チャーター 30分" else menu


def lookup_response(event: dict) -> dict:
    private = event_private(event)
    return {
        "reservation_number": private.get("booking_id") or reservation_number(event["id"]),
        "menu": public_menu_name(private.get("menu", "")),
        "instructor": private.get("instructor", ""),
        "starts_at": private.get("starts_at") or event["start"].get("dateTime"),
        "duration_minutes": int(private.get("duration") or 0),
        "status": private.get("status", "confirmed"),
    }


def overlaps(start: datetime, end: datetime, other_start: datetime, other_end: datetime) -> bool:
    return start < other_end and end > other_start


def booking_people(event: dict | None) -> int:
    try:
        value = int(event_private(event or {}).get("party_size", 1))
        return value if 1 <= value <= 100 else 1
    except (ValueError, TypeError):
        return 1


def matching_group_event(event: dict, menu: str, instructor: str, start: datetime) -> bool:
    private = event_private(event)
    if private.get("source") != "ladanza-booking" or not event_is_active(event):
        return False
    event_start, _ = event_window(event)
    return (private.get("booking_kind") == "group" and private.get("menu") == menu
            and event_instructor(event) == instructor and event_start == start)


def event_blocks(event: dict, instructor: str, start: datetime, end: datetime,
                 group_menu: str | None = None) -> bool:
    if not event_is_active(event):
        return False
    other_start, other_end = event_window(event)
    if not overlaps(start, end, other_start, other_end):
        return False
    assigned = event_instructor(event)
    if assigned and assigned != instructor:
        return False
    if group_menu and matching_group_event(event, group_menu, instructor, start):
        return False
    # This verified recurring Calendar entry announces the Wednesday salon;
    # it is neither an attendee reservation nor a studio closure. Exempt only
    # that series for the exact salon session, retaining all other conflicts
    # and the marker's block on private lessons/other group menus.
    salon_series = "7cbiobt34vhr1k7j5i639psh22"
    series = event.get("recurringEventId") or event.get("id", "").split("_", 1)[0]
    if (group_menu == "サロン" and instructor == GROUP_INSTRUCTOR
            and series == salon_series and event.get("summary") == "サロン"
            and not event_private(event).get("source")
            and not event_private(event).get("booking_kind")
            and other_start == start and other_end == end):
        return False
    return True


def normalize_settings(settings: dict) -> dict:
    settings = deepcopy(settings or DEFAULT_SETTINGS)
    if "weekly_slots" not in settings:
        closed = settings.get("closed_weekdays", [6])
        settings["weekly_slots"] = {str(day): (TIME_SLOTS.copy() if day not in closed else []) for day in range(7)}
    stored_slots = settings.get("instructor_slots", {})
    legacy_group_slots = stored_slots.get(GROUP_INSTRUCTOR, settings["weekly_slots"])
    settings["instructor_slots"] = {
        name: deepcopy(stored_slots.get(
            name,
            (DEFAULT_INSTRUCTOR_SLOTS[name] if name in {"テーマパークダンス", "社会人サークル"}
             else legacy_group_slots if name in {"サロン", "チャーター"}
             else settings["weekly_slots"]),
        ))
        for name in SCHEDULE_RESOURCES
    }
    stored_overrides = settings.get("date_overrides", {})
    legacy_group_overrides = stored_overrides.get(GROUP_INSTRUCTOR, {})
    settings["date_overrides"] = {
        name: deepcopy(stored_overrides.get(
            name,
            legacy_group_overrides if name in {"サロン", "チャーター", "テーマパークダンス"} else {},
        ))
        for name in SCHEDULE_RESOURCES
    }
    stored_menus = settings.get("menus", {})
    if "初級パック 30分" not in stored_menus and "初級パック30分" in stored_menus:
        stored_menus["初級パック 30分"] = stored_menus["初級パック30分"]
    if "サロン" not in stored_menus and "サロン・グループ" in stored_menus:
        stored_menus["サロン"] = {
            "duration": stored_menus["サロン・グループ"].get("duration", 30),
            "capacity": 10,
        }
    settings["menus"] = {
        name: deepcopy(stored_menus.get(name, defaults))
        for name, defaults in DEFAULT_MENUS.items()
    }
    settings.setdefault("recurrence_rules", {})
    return settings


def schedule_resource(menu_name: str, instructor: str) -> str:
    """Return the admin schedule used by a booking without changing stored event tags."""
    if instructor == GROUP_INSTRUCTOR:
        return GROUP_SCHEDULES[menu_name]
    return instructor


def get_settings(force: bool = False) -> dict:
    global _settings_cache, _settings_cache_until
    now = datetime.now(JST)
    if not force and _settings_cache is not None and _settings_cache_until and now < _settings_cache_until:
        return deepcopy(_settings_cache)
    stored = load_calendar_settings(calendar_for("スタジオ主催"))
    _settings_cache = normalize_settings(stored or DEFAULT_SETTINGS)
    _settings_cache_until = now + timedelta(seconds=60)
    return deepcopy(_settings_cache)


def set_settings(settings: dict) -> None:
    global _settings_cache, _settings_cache_until
    save_calendar_settings(calendar_for("スタジオ主催"), settings)
    _settings_cache = deepcopy(settings)
    _settings_cache_until = datetime.now(JST) + timedelta(seconds=60)


def clock(value: str) -> time:
    return time.fromisoformat(value)


def schedule_labels(target: date, settings: dict, resource: str) -> list[str]:
    """Apply the studio calendar before checking the selected instructor."""
    if target in CLOSED_DATES:
        return []
    labels = resource_labels(target, settings, resource)
    overrides = settings.get('admin_slots', {}).get(resource, {}).get(target.isoformat(), {})
    if ladanza_bulk.calendar_allowed(sys.modules[__name__], resource, target):
        labels = sorted((set(labels) | {t for t, v in overrides.items() if v.get('enabled')})
                        - {t for t, v in overrides.items() if not v.get('enabled')})
    if resource not in PRIVATE_INSTRUCTORS:
        return labels
    # Remove occupied half-hours even if nobody has registered for a session yet.
    # slot_window_enabled also checks every part of a 60-minute lesson.
    blocked = set()
    for name in ("サロン", "チャーター"):
        row = PUBLISHED[name].get(target) if (target.year, target.month) == JANUARY else None
        custom = settings.get('admin_slots', {}).get(name, {}).get(target.isoformat(), {})
        for label in schedule_labels(target, settings, name):
            explicit = custom.get(label)
            if not row and not explicit:
                continue
            duration = explicit['duration'] if explicit else row[1]
            start = datetime.combine(target, clock(label), JST)
            for offset in range(0, duration, 30):
                blocked.add((start + timedelta(minutes=offset)).strftime("%H:%M"))
    return [label for label in labels if label not in blocked]


def resource_labels(target: date, settings: dict, resource: str) -> list[str]:
    if resource == "チャーター" and target != LUNCH_DAY and (target.weekday() != 3 or target.day > 7):
        return []
    if resource == "社会人サークル" and target < date(2026, 10, 14):
        return []
    overrides = settings["date_overrides"].get(resource, {})
    # Nov 30: Omura Takeru accepts private lessons from 18:00.
    if resource == "大村 尊" and target == date(2026, 11, 30):
        return [label for label in TIME_SLOTS if "18:00" <= label < settings["close_time"]]
    # Dec 21 salon: daytime 13:00–15:00 and evening 19:00–21:00 only.
    if resource == "サロン" and target == date(2026, 12, 21):
        return ["13:00", "13:30", "14:00", "14:30", "19:00", "19:30", "20:00", "20:30"]
    if target.isoformat() in overrides:
        return overrides[target.isoformat()]
    if (target.year, target.month) == JANUARY and resource in PUBLISHED:
        row = PUBLISHED[resource].get(target)
        return list(row[0]) if row else []
    if resource == "社会人サークル" and (target.weekday() != 2 or (target.day - 1) // 7 + 1 not in (2, 4)):
        return []
    weeks = settings.get("recurrence_rules", {}).get(resource, {}).get(str(target.weekday()))
    if weeks is not None and (target.day - 1) // 7 + 1 not in weeks:
        return []
    return settings["instructor_slots"].get(resource, {}).get(str(target.weekday()), [])


def slot_window_enabled(start: datetime, duration: int, settings: dict, instructor: str) -> bool:
    explicit = ladanza_bulk.entry(settings, instructor, start.date(), start.strftime('%H:%M'))
    if explicit and instructor not in PRIVATE_INSTRUCTORS:
        return bool(explicit.get('enabled')) and start.strftime('%H:%M') in schedule_labels(start.date(), settings, instructor)
    # 2026-11-30: close only the daytime salon (13:00–15:00).
    if (instructor == "サロン" and start.date() == date(2026, 11, 30)
            and overlaps(start, start + timedelta(minutes=duration),
                         datetime(2026, 11, 30, 13, tzinfo=JST),
                         datetime(2026, 11, 30, 15, tzinfo=JST))):
        return False
    if instructor in {"テーマパークダンス", "社会人サークル"} or start.date() in PUBLISHED.get(instructor, {}):
        enabled = set(schedule_labels(start.date(), settings, instructor))
        return start.strftime("%H:%M") in enabled
    cursor, end = start, start + timedelta(minutes=duration)
    while cursor < end:
        enabled = set(schedule_labels(cursor.date(), settings, instructor))
        if cursor.strftime("%H:%M") not in enabled:
            return False
        cursor += timedelta(minutes=30)
    return True


def session_limits(resource: str, day: date, menu: dict, settings=None, label=None) -> tuple[int, int]:
    """Use the same duration and seat limit for display, booking and admin."""
    explicit = ladanza_bulk.entry(settings or {}, resource, day, label) if label else None
    if explicit and resource not in PRIVATE_INSTRUCTORS:
        return explicit['duration'], explicit['capacity']
    row = PUBLISHED.get(resource, {}).get(day)
    if row:
        return row[1], row[2]
    if resource == "サロン" and day == date(2026, 12, 21):
        return 120, int(menu["capacity"])
    return int(menu["duration"]), int(menu["capacity"])


def valid_business_start(start: datetime, duration: int, settings: dict, instructor: str) -> bool:
    return (start.second == start.microsecond == 0 and start.minute in (0, 30)
            and slot_window_enabled(start, duration, settings, instructor))


def staff_actor():
    if not hasattr(g, "ladanza_actor"):
        try:
            g.ladanza_actor = ladanza_staff.authenticate(request.headers.get("X-Admin-Token", ""))
        except ladanza_staff.StaffError:
            raise
        except Exception as exc:
            app.logger.error("Staff authentication lookup failed error_type=%s", type(exc).__name__)
            raise ladanza_staff.StaffError("ログイン設定を確認できません。少し待ってお試しください", 503) from exc
    return g.ladanza_actor


def admin_required() -> bool:
    try:
        staff_actor()
        return True
    except ladanza_staff.StaffError as exc:
        if exc.status == 401:
            return False
        raise


@app.errorhandler(ladanza_staff.StaffError)
def staff_error(exc):
    return jsonify({"detail": str(exc)}), exc.status


def reservation_number(event_id: str) -> str:
    return "LD-" + event_id[-8:].upper()


def booking_response(event: dict, public_url: str, raw_token: str | None = None) -> dict:
    private = event_private(event)
    response = {"id": event["id"],
                "reservation_number": private.get("booking_id") or reservation_number(event["id"]),
                "starts_at": private.get("starts_at") or event["start"]["dateTime"],
                "status": "confirmed" if event_is_active(event) else "cancelled"}
    if raw_token:
        response["reservation_url"] = f"{public_url}/reservation.html?token={raw_token}"
    return response


@app.get("/")
def index():
    return send_from_directory(BASE, "index.html")


@app.get("/reservation.html")
def reservation_file():
    return send_from_directory(BASE, "reservation.html")


@app.get("/reservation-lookup")
@app.get("/reservation-lookup.html")
def reservation_lookup_file():
    return send_from_directory(BASE, "reservation-lookup.html")


@app.get("/reservation-tools.js")
@app.get("/reservation-tools.css")
@app.get("/reservation-lookup.js")
@app.get("/line-booking-prefill.js")
def reservation_assets():
    return send_from_directory(BASE, request.path.lstrip("/"))


@app.get("/admin")
def admin_page():
    return send_from_directory(BASE, "admin.html")


@app.get("/admin-icons/<filename>")
def admin_icon(filename):
    if filename not in {
        "booking-v1-180.png", "booking-v1-192.png", "booking-v1-512.png",
        "ladanza-v2-180.png", "ladanza-v2-192.png", "ladanza-v2-512.png",
    }:
        return jsonify({"detail": "Not found"}), 404
    return send_from_directory(BASE / "icons", filename)


@app.get("/admin.webmanifest")
def admin_manifest():
    return send_from_directory(BASE, "admin.webmanifest", mimetype="application/manifest+json")


@app.get("/admin-desk.js")
@app.get("/admin-desk.css")
@app.get("/admin-ladanza-theme.css")
@app.get("/admin-practice.js")
@app.get("/admin-parity.js")
@app.get("/admin-parity.css")
@app.get("/staff-start.js")
def admin_desk_asset():
    return send_from_directory(BASE, request.path.rsplit("/", 1)[-1])


@app.get("/staff/start")
def staff_start():
    response = send_from_directory(BASE, "staff-start.html")
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/admin/practice")
def admin_practice():
    return send_from_directory(BASE, "admin-practice.html")


@app.get("/admin-bookings.js")
def admin_bookings_script():
    return send_from_directory(BASE, "admin-bookings.js")


@app.get("/admin-bookings.css")
def admin_bookings_styles():
    return send_from_directory(BASE, "admin-bookings.css")


@app.get("/admin-settings.js")
def admin_settings_script():
    return send_from_directory(BASE, "admin-settings.js")


@app.get("/admin-workspace.css")
def admin_workspace_styles():
    return send_from_directory(BASE, "admin-workspace.css")


@app.get("/privacy")
def privacy_page():
    return send_from_directory(BASE, "privacy.html")


@app.get("/schedule")
@app.get("/schedule.html")
def schedule_page():
    return send_from_directory(BASE, "schedule.html")


@app.get("/schedule-assets/<filename>")
def schedule_asset(filename):
    if filename not in {"ladanza-2027-01.png", "ladanza-2027-01.pdf",
                        "ladanza-2026-12.png", "ladanza-2026-12.pdf"}:
        return jsonify({"detail": "Not found"}), 404
    return send_from_directory(BASE / "schedule-assets", filename)


@app.get("/health")
def health():
    return {"ok": True, "storage": "google-calendar"}


@app.get("/api/slots")
def slots():
    return slot_response(request.args)


def slot_response(args):
    try:
        settings = get_settings()
    except Exception:
        app.logger.exception("Calendar-backed settings lookup failed")
        return jsonify({"detail": "予約設定を取得できません。時間をおいてお試しください"}), 503
    instructor = args.get("instructor") or GROUP_INSTRUCTOR
    menu_name = args.get("menu") or ("サロン" if instructor == GROUP_INSTRUCTOR else "個人レッスン 30分")
    menu = settings["menus"].get(menu_name)
    if not menu or instructor not in INSTRUCTORS:
        return jsonify({"detail": "メニューまたは講師が正しくありません"}), 400
    is_group = int(menu["capacity"]) > 1
    if (is_group and instructor != GROUP_INSTRUCTOR) or (not is_group and instructor == GROUP_INSTRUCTOR):
        return jsonify({"detail": "メニューと講師の組み合わせが正しくありません"}), 400
    schedule = schedule_resource(menu_name, instructor)
    now = datetime.now(JST)
    max_days = 62 if menu_name == "サロン" else 31
    if schedule == "社会人サークル":
        # Include the published January 27 meeting without opening later months early.
        max_days = min(62, max(31, (LAST_PUBLISHED_DAY - now.date()).days + 1))
    try:
        days = min(max(int(args.get("days", 31)), 1), max_days)
    except ValueError:
        return jsonify({"detail": "表示日数が正しくありません"}), 400
    opening, closing_time = time(10, 0), time(22, 0)
    range_start = datetime.combine(now.date(), opening, JST)
    range_end = datetime.combine(now.date() + timedelta(days=days), closing_time, JST)
    try:
        events = list_calendar_events(calendar_for(instructor), range_start, range_end)
    except Exception:
        app.logger.exception("Google Calendar availability lookup failed")
        return jsonify({"detail": "空き状況を取得できません。時間をおいてお試しください"}), 503
    result, slot_id = [], 1
    for offset in range(days):
        target = now.date() + timedelta(days=offset)
        closing = datetime.combine(target, closing_time, JST)
        labels = schedule_labels(target, settings, schedule)
        for label in labels:
            duration, capacity = session_limits(schedule, target, menu, settings, label)
            if menu_name == "サロン" and target == date(2026, 12, 21) and label not in {"13:00", "19:00"}:
                continue
            cursor = datetime.combine(target, clock(label), JST)
            end = cursor + timedelta(minutes=duration)
            if end > closing or not slot_window_enabled(cursor, duration, settings, schedule):
                continue
            matching = [event for event in events if is_group and matching_group_event(event, menu_name, instructor, cursor)]
            blocked = any(event_blocks(event, instructor, cursor, end, menu_name if is_group else None) for event in events)
            booked = sum(booking_people(event) for event in matching) if is_group else (1 if blocked else 0)
            available = cursor > now and not blocked and booked < capacity
            details = session_details(schedule, target, label)
            explicit = ladanza_bulk.entry(settings, schedule, target, label)
            if explicit and schedule not in PRIVATE_INSTRUCTORS:
                details = {**(details or {}), 'fee': explicit.get('fee', ''), 'note': explicit.get('note', '')}
            result.append({"id": slot_id, "instructor": instructor, "starts_at": cursor.isoformat(),
                           "duration_minutes": duration, "capacity": capacity,
                           "booked": booked, "remaining": max(capacity - booked, 0),
                           "available": available, **({"session": details} if details else {})})
            slot_id += 1
    return jsonify(result)


@app.post("/api/bookings")
def book():
    return register_booking(request.get_json(silent=True) or {})


@serialized
def register_booking(payload, *, line_identity=None):
    """Only the verified webhook supplies line_identity; JSON fields cannot opt in."""
    if not isinstance(payload, dict):
        return jsonify({"detail": "入力内容を確認してください"}), 400
    payload = dict(payload)
    if line_identity is not None:
        if (not re.fullmatch(r"[0-9a-f]{64}", str(line_identity.get("user_hash", "")))
                or not re.fullmatch(r"[0-9a-f]{32}", str(line_identity.get("nonce", "")))):
            return jsonify({"detail": "LINEの予約情報を確認できません"}), 400
        payload.update(name=line_identity["display_name"], phone="", source="line", privacy_consent=True)
        payload["request_key"] = line_booking_request_key(
            line_identity["user_hash"], payload.get("menu", ""), payload.get("instructor", ""),
            payload.get("starts_at", ""), line_identity["nonce"])
    try:
        settings = get_settings()
    except Exception:
        app.logger.exception("Calendar-backed settings lookup failed")
        return jsonify({"detail": "予約設定を取得できません。時間をおいてお試しください"}), 503
    required = ("menu", "instructor", "starts_at", "name", "request_key")
    if line_identity is None:
        required += ("phone",)
    if any(not str(payload.get(key, "")).strip() for key in required):
        return jsonify({"detail": "入力項目が不足しています"}), 400
    menu = settings["menus"].get(payload["menu"])
    instructor = str(payload["instructor"]).strip()
    if not menu or instructor not in INSTRUCTORS:
        return jsonify({"detail": "メニューまたは講師が正しくありません"}), 400
    is_group = int(menu["capacity"]) > 1
    if (is_group and instructor != GROUP_INSTRUCTOR) or (not is_group and instructor == GROUP_INSTRUCTOR):
        return jsonify({"detail": "メニューと講師の組み合わせが正しくありません"}), 400
    schedule = schedule_resource(str(payload["menu"]), instructor)
    if payload.get("privacy_consent") is not True:
        return jsonify({"detail": "個人情報の取り扱いへの同意が必要です"}), 400
    name = str(payload["name"]).strip()
    phone = normalize_phone(payload["phone"])
    request_key = str(payload["request_key"]).strip()
    if len(name) > 80 or (line_identity is None and not re.fullmatch(r"[0-9]{10,11}", phone)):
        return jsonify({"detail": "お名前と電話番号を確認してください"}), 400
    if len(request_key) < 20 or len(request_key) > 100:
        return jsonify({"detail": "予約情報を再読み込みしてください"}), 400
    try:
        start = parse_start(payload["starts_at"])
    except (TypeError, ValueError):
        return jsonify({"detail": "日時が正しくありません"}), 400
    duration, capacity = session_limits(schedule, start.date(), menu, settings, start.strftime('%H:%M'))
    if start.date() in CLOSED_DATES:
        return jsonify({"detail": "12月28日〜1月3日は年末年始のお休みです。別の日をお選びください。"}), 400
    if payload["menu"] == "サロン" and start.date() == date(2026, 12, 21) and start.strftime("%H:%M") not in {"13:00", "19:00"}:
        return jsonify({"detail": "この日のサロンは13時と19時の2枠のみです"}), 400
    end = start + timedelta(minutes=duration)
    if (not valid_business_start(start, duration, settings, schedule)
            or end > datetime.combine(start.date(), clock(settings["close_time"]), JST)
            or start <= datetime.now(JST)):
        return jsonify({"detail": "営業時間外、定休日、または過去の日時です"}), 400
    source = str(payload.get("source", "website")).lower()
    source = source if source in {"website", "line"} else "website"
    public_url = line_public_url() if line_identity is not None else os.getenv("PUBLIC_URL", request.url_root.rstrip("/"))
    request_hash = token_digest(request_key)
    phone_hash = contact_digest("phone", phone) if phone else ""
    event_id = event_id_from_request(request_key)
    calendar_id = calendar_for(instructor)
    try:
        token = reservation_token(event_id, request_key)
        existing = get_event(calendar_id, event_id)
        if existing and event_private(existing).get("request_key_hash") == request_hash:
            return jsonify(booking_response(existing, public_url, token)), 200
        if payload["menu"] == "無料体験 20分":
            if line_identity is not None:
                return jsonify({"detail": "無料体験は専用の予約フォームからお申し込みください"}), 400
            previous = find_bookings_by_phone_hash(calendar_id, phone_hash, upcoming_only=False)
            already_used = any(
                event_is_active(event) and event_private(event).get("menu") == "無料体験 20分"
                for event in previous
            )
            if already_used:
                return jsonify({"detail": "20分無料体験はお1人様1回までです。この電話番号ではすでにご利用済みです"}), 409
        events = list_calendar_events(calendar_id, start, end)
        if line_identity is not None:
            for event in events:
                private = event_private(event)
                if (event_is_active(event) and private.get("source") == "ladanza-booking"
                        and private.get("line_user_hash") == line_identity["user_hash"]
                        and private.get("menu") == payload["menu"] and private.get("instructor") == instructor
                        and private.get("starts_at") == start.isoformat() and private.get("line_nonce")):
                    original_key = line_booking_request_key(line_identity["user_hash"], private.get("line_original_menu", payload["menu"]),
                                                            private.get("line_original_instructor", instructor),
                                                            private.get("line_original_starts_at", private["starts_at"]), private["line_nonce"])
                    original_token = reservation_token(event["id"], original_key)
                    return jsonify(booking_response(event, public_url, original_token)), 200
        matching = [event for event in events if is_group and matching_group_event(event, payload["menu"], instructor, start)]
        if any(event_blocks(event, instructor, start, end, payload["menu"] if is_group else None) for event in events):
            return jsonify({"detail": "この講師は同じ時間帯に別の予約があります"}), 409
        if is_group and sum(booking_people(event) for event in matching) >= capacity:
            return jsonify({"detail": "この回は満員です"}), 409
        consent_at = datetime.now(JST).isoformat()
        event_payload = {"menu": payload["menu"], "instructor": instructor, "name": name,
                         "phone": phone, "capacity": capacity,
                         "duration": duration, "booking_id": reservation_number(event_id),
                         "request_key_hash": request_hash, "token_hash": token_digest(token),
                         "phone_hash": phone_hash,
                         "privacy_consent_at": consent_at, "source": source}
        if line_identity is not None:
            event_payload.update(line_user_hash=line_identity["user_hash"], line_nonce=line_identity["nonce"],
                                 name_source="line_display_name")
        created = create_event(calendar_id, start, end, event_payload, event_id=event_id)
    except Exception:
        try:
            existing = get_event(calendar_id, event_id)
            if existing and event_private(existing).get("request_key_hash") == request_hash:
                return jsonify(booking_response(existing, public_url, token)), 200
        except Exception:
            pass
        app.logger.exception("Google Calendar booking registration failed")
        return jsonify({"detail": "予約を登録できませんでした。時間をおいてお試しください"}), 503
    app.logger.info("Booking confirmed event_id=%s instructor=%s start=%s", event_id, instructor, start.isoformat())
    if source == "line":
        try:
            send_line_admin_notification(
                name=name + "（LINE表示名）" if line_identity is not None else name,
                phone="未取得（LINE予約）" if line_identity is not None else phone,
                menu=session_details(schedule, start.date(), start.strftime("%H:%M")).get("title", str(payload["menu"])),
                starts_at=start,
                instructor=instructor,
                participants=event_private(created).get("participants"),
                reservation_number=reservation_number(event_id),
            )
        except Exception as exc:
            app.logger.error(
                "LINE admin notification failed event_id=%s error_type=%s",
                event_id,
                type(exc).__name__,
            )
    return jsonify(booking_response(created, public_url, token)), 201


def settings_revision(settings: dict) -> str:
    value = {key: item for key, item in settings.items() if key != "revision"}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@app.get("/api/admin/settings")
def admin_settings_get():
    if not admin_required():
        return jsonify({"detail": "認証に失敗しました"}), 401
    try:
        settings = get_settings(force=True)
        return jsonify({**settings, "revision": settings_revision(settings), "published": published_settings(), "actor": staff_actor()})
    except Exception:
        app.logger.exception("Calendar-backed settings lookup failed")
        return jsonify({"detail": "設定を取得できませんでした"}), 503


@app.after_request
def protect_admin_responses(response):
    if request.path.startswith(("/api/admin/", "/api/integrations/", "/api/reservations/")) or request.path in {"/api/bookings", "/reservation.html"}:
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get(ticket_integration.INTEGRATION_PATH)
def ticket_daily_totals():
    now = datetime.now(JST)
    if not ticket_integration.authorized(request.headers, now):
        return jsonify({"detail": "認証に失敗しました"}), 401
    start = datetime.combine(now.date(), time.min, JST)
    try:
        events = list_calendar_events(calendar_for(GROUP_INSTRUCTOR), start, start + timedelta(days=1))
        return jsonify(ticket_integration.daily_totals(events, now))
    except Exception:
        app.logger.exception("Ticket integration daily totals lookup failed")
        return jsonify({"detail": "本日の予約人数を確認できません"}), 503


def daily_event_summary(event: dict) -> dict:
    """Return only display fields, never calendar metadata or verification tokens."""
    private = event_private(event)
    start, end = event_window(event)
    is_booking = private.get("source") == "ladanza-booking"
    cancelled = event.get("status") == "cancelled" or private.get("status") == "cancelled"
    menu = public_menu_name(private.get("menu", "")) if is_booking else ""
    name = description_value(event, "お名前") if is_booking else ""
    # Older app reservations may keep their name/menu only in the event title.
    title = str(event.get("summary") or "名称未設定の予定")
    parts = title.split("｜", 2)
    if is_booking and len(parts) == 3 and parts[0] == "La Danza":
        menu = menu or public_menu_name(parts[1])
        name = name or parts[2]
    return {
        "kind": "booking" if is_booking else "calendar",
        "event_id": event.get("id", "") if is_booking else "",
        "title": menu if is_booking else title,
        "customer_name": name,
        "instructor": event_instructor(event) or "",
        "resource": GROUP_SCHEDULES.get(private.get("menu"), event_instructor(event) or "") if is_booking else event_instructor(event) or "",
        "menu": menu,
        "starts_at": start.isoformat(),
        "ends_at": end.isoformat(),
        "all_day": "date" in event.get("start", {}),
        "status": "cancelled" if cancelled else "confirmed",
        "reservation_number": (private.get("booking_id") or reservation_number(event["id"])) if is_booking else "",
    }


def admin_availability(target: date, settings: dict, events: list[dict], now: datetime) -> list[dict]:
    """Use the public booking conflict/capacity rules for the admin's free times."""
    result = []
    for resource in SCHEDULE_RESOURCES:
        group_menu = next((menu for menu, name in GROUP_SCHEDULES.items() if name == resource), None)
        instructor = GROUP_INSTRUCTOR if group_menu else resource
        menu = settings["menus"][group_menu or "個人レッスン 30分"]
        labels = schedule_labels(target, settings, resource)
        free = []
        for label in labels:
            duration, capacity = session_limits(resource, target, menu, settings, label)
            if group_menu == "サロン" and target == date(2026, 12, 21) and label not in {"13:00", "19:00"}:
                continue
            start = datetime.combine(target, clock(label), JST)
            end = start + timedelta(minutes=duration)
            if start <= now or end > datetime.combine(target, time(22), JST):
                continue
            if not slot_window_enabled(start, duration, settings, resource):
                continue
            booked = sum(booking_people(event) for event in events if matching_group_event(event, group_menu, instructor, start)) if group_menu else 0
            blocked = any(event_blocks(event, instructor, start, end, group_menu) for event in events)
            if not blocked and booked < capacity:
                free.append({"start": label, "end": end.strftime("%H:%M"), "remaining": capacity - booked})
        status = "available" if free else "closed" if not labels else "ended" if target < now.date() else "unavailable"
        result.append({"resource": resource, "status": status, "group": bool(group_menu), "slots": free})
    return result


def overview_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("status") != "cancelled"
            and event_private(event).get("source") not in {"ladanza-booking-settings", ladanza_staff.SOURCE}]


@app.get("/api/admin/month")
def admin_month_bookings():
    if not admin_required():
        return jsonify({"detail": "認証に失敗しました"}), 401
    value = request.args.get("month", "")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}", value):
            raise ValueError
        first = date.fromisoformat(value + "-01")
        following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        start, end = datetime.combine(first, time.min, JST), datetime.combine(following, time.min, JST)
    except (ValueError, OverflowError):
        return jsonify({"detail": "年月を確認してください"}), 400
    try:
        settings = get_settings()
        events = overview_events(list_calendar_events(calendar_for(GROUP_INSTRUCTOR), start, end))
        now, days = datetime.now(JST), []
        for offset in range((following - first).days):
            target = first + timedelta(days=offset)
            day_start = datetime.combine(target, time.min, JST)
            day_events = [event for event in events if overlaps(day_start, day_start + timedelta(days=1), *event_window(event))]
            counts = {}
            for event in day_events:
                row = daily_event_summary(event)
                bucket = counts.setdefault(row["resource"], {"bookings": 0, "calendar": 0, "cancelled": 0})
                bucket["cancelled" if row["status"] == "cancelled" else "bookings" if row["kind"] == "booking" else "calendar"] += 1
            availability = admin_availability(target, settings, day_events, now)
            days.append({"date": target.isoformat(), "counts": counts,
                         "availability": {row["resource"]: row["status"] for row in availability}})
    except Exception:
        app.logger.exception("Monthly booking overview lookup failed")
        return jsonify({"detail": "月の予約状況を取得できませんでした。再読み込みしてください"}), 503
    return jsonify({"month": value, "days": days, "updated_at": now.isoformat(), "timezone": "Asia/Tokyo"})


@app.get("/api/admin/bookings")
def admin_daily_bookings():
    if not admin_required():
        return jsonify({"detail": "認証に失敗しました"}), 401
    value = request.args.get("date", "")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        target = date.fromisoformat(value)
        start = datetime.combine(target, time.min, JST)
        end = start + timedelta(days=1)
    except (ValueError, OverflowError):
        return jsonify({"detail": "日付を確認してください"}), 400
    try:
        events = overview_events(list_calendar_events(calendar_for(GROUP_INSTRUCTOR), start, end))
        rows = []
        for event in events:
            # Skip deleted events and the application's settings record.
            private = event_private(event)
            if event.get("status") == "cancelled" or private.get("source") == "ladanza-booking-settings":
                continue
            event_start, event_end = event_window(event)
            if overlaps(start, end, event_start, event_end):
                rows.append(daily_event_summary(event))
        rows.sort(key=lambda row: (row["starts_at"], row["instructor"], row["customer_name"]))
        availability = admin_availability(target, get_settings(), events, datetime.now(JST))
    except Exception:
        app.logger.exception("Daily booking overview lookup failed")
        return jsonify({"detail": "予約状況を取得できませんでした。再読み込みしてください"}), 503
    return jsonify({"date": target.isoformat(), "timezone": "Asia/Tokyo",
                    "updated_at": datetime.now(JST).isoformat(), "events": rows, "availability": availability})


@app.put("/api/admin/settings")
@serialized
def admin_settings_put():
    if not admin_required():
        return jsonify({"detail": "認証に失敗しました"}), 401
    payload = request.get_json(silent=True) or {}
    try:
        current_settings = get_settings(force=True)
        if payload.get("revision") and payload["revision"] != settings_revision(current_settings):
            return jsonify({"detail": "別の画面で設定が更新されています。再読み込みしてから変更し直してください"}), 409
        instructor_slots = payload["instructor_slots"]
        date_overrides = payload.get("date_overrides", get_settings().get("date_overrides", {}))
        menus = payload["menus"]
        # An admin page opened before this release must not erase the new menu.
        if "社会人サークル" not in instructor_slots or "社会人サークル 60分" not in menus:
            current = get_settings()
            instructor_slots.setdefault("社会人サークル", current["instructor_slots"]["社会人サークル"])
            date_overrides.setdefault("社会人サークル", current["date_overrides"]["社会人サークル"])
            menus.setdefault("社会人サークル 60分", current["menus"]["社会人サークル 60分"])
        clean_instructors = {}
        for instructor in SCHEDULE_RESOURCES:
            weekly = instructor_slots[instructor]
            clean_weekly = {}
            for day in range(7):
                values = weekly.get(str(day), [])
                if not isinstance(values, list) or any(value not in TIME_SLOTS for value in values):
                    raise ValueError
                clean_weekly[str(day)] = sorted(set(values))
            clean_instructors[instructor] = clean_weekly
        clean_overrides = {}
        for instructor in SCHEDULE_RESOURCES:
            clean_dates = {}
            for date_key, values in date_overrides.get(instructor, {}).items():
                date.fromisoformat(date_key)
                if not isinstance(values, list) or any(value not in TIME_SLOTS for value in values):
                    raise ValueError
                clean_dates[date_key] = sorted(set(values))
            clean_overrides[instructor] = clean_dates
        clean_menus = {}
        for name in DEFAULT_MENUS:
            duration = int(menus[name]["duration"])
            capacity = int(menus[name].get("capacity", DEFAULT_MENUS[name]["capacity"]))
            if duration < 15 or duration > 180 or capacity < 1 or capacity > 15:
                raise ValueError
            clean_menus[name] = {"duration": duration, "capacity": capacity}
        rules = payload.get("recurrence_rules", current_settings.get("recurrence_rules", {}))
        clean_rules = {}
        if not isinstance(rules, dict):
            raise ValueError
        for resource, weekdays in rules.items():
            if resource not in SCHEDULE_RESOURCES or not isinstance(weekdays, dict):
                raise ValueError
            clean_rules[resource] = {}
            for day, weeks in weekdays.items():
                if day not in [str(i) for i in range(7)] or not isinstance(weeks, list) or not weeks:
                    raise ValueError
                if any(type(week) is not int or week not in range(1, 6) for week in weeks):
                    raise ValueError
                clean_rules[resource][day] = sorted(set(weeks))
    except (KeyError, TypeError, ValueError):
        return jsonify({"detail": "設定値を確認してください"}), 400
    legacy_weekly = clean_instructors[INSTRUCTORS[0]]
    closed = [day for day in range(7) if not legacy_weekly[str(day)]]
    clean = {"open_time": "10:00", "close_time": "22:00", "slot_interval": 30,
             "closed_weekdays": closed, "weekly_slots": legacy_weekly,
             "instructor_slots": clean_instructors, "date_overrides": clean_overrides,
             "menus": clean_menus, "recurrence_rules": clean_rules,
             "admin_slots": current_settings.get('admin_slots', {}),
             "bulk_history": current_settings.get('bulk_history', [])}
    # An explicit edit of a date replaces its slot overrides, while unrelated
    # dates and the bulk-entry history survive older admin pages saving settings.
    for resource in SCHEDULE_RESOURCES:
        before = current_settings.get('date_overrides', {}).get(resource, {})
        after = clean_overrides.get(resource, {})
        for day in set(before) | set(after):
            if before.get(day) != after.get(day):
                clean['admin_slots'].get(resource, {}).pop(day, None)
    try:
        set_settings(clean)
    except Exception:
        app.logger.exception("Calendar-backed settings update failed")
        return jsonify({"detail": "設定を保存できませんでした"}), 503
    return jsonify({**clean, "revision": settings_revision(clean), "published": published_settings()})


@app.get("/api/admin/calendar-status")
def admin_calendar_status():
    if not admin_required():
        return jsonify({"detail": "認証に失敗しました"}), 401
    return jsonify({resource: test_calendar_connection(calendar_for(resource)) for resource in SCHEDULE_RESOURCES})


def reservation_event(token: str) -> dict | None:
    event_id = event_id_from_token(token)
    if not event_id:
        return None
    event = get_event(calendar_for("スタジオ主催"), event_id)
    if not event or event_private(event).get("source") != "ladanza-booking":
        return None
    private = event_private(event)
    digest = token_digest(token)
    if not any(stored and hmac.compare_digest(stored, digest)
               for stored in (private.get("token_hash", ""), private.get("recovery_token_hash", ""))):
        return None
    return event


@app.route("/api/admin/bookings/<event_id>/recovery", methods=["GET", "POST"])
def admin_booking_recovery(event_id):
    if not admin_required():
        return jsonify({"detail": "認証に失敗しました"}), 401
    try:
        event = get_event(calendar_for(GROUP_INSTRUCTOR), event_id)
        if not event or event_private(event).get("source") != "ladanza-booking" or event.get("status") == "cancelled":
            return jsonify({"detail": "対象の予約が見つかりません"}), 404
        revision = event.get("etag")
        if not revision:
            return jsonify({"detail": "予約の更新情報を取得できませんでした。再読み込みしてください"}), 503
        if request.method == "GET":
            return jsonify({**lookup_response(event), "customer_name": daily_event_summary(event)["customer_name"],
                            "phone": description_value(event, "電話"), "revision": revision})
        payload = request.get_json(silent=True) or {}
        if payload.get("identity_confirmed") is not True:
            return jsonify({"detail": "ご本人と予約内容を確認してから保存してください"}), 400
        phone = normalize_phone(payload.get("phone", ""))
        if not re.fullmatch(r"[0-9]{10,11}", phone):
            return jsonify({"detail": "電話番号を10桁または11桁の数字で入力してください"}), 400
        if payload.get("revision") != revision:
            return jsonify({"detail": "予約が更新されています。開き直してからご確認ください"}), 409
        token = reservation_token(event_id, secrets.token_urlsafe(32))
        updated = update_booking_contact(calendar_for(GROUP_INSTRUCTOR), event, phone,
                                         contact_digest("phone", phone), token_digest(token))
        public_url = os.getenv("PUBLIC_URL", request.url_root.rstrip("/"))
        return jsonify({"reservation_url": f"{public_url}/reservation.html?token={token}",
                        "revision": updated.get("etag", ""), "phone": phone})
    except Exception as exc:
        if getattr(getattr(exc, "resp", None), "status", None) == 412:
            return jsonify({"detail": "予約が更新されています。開き直してからご確認ください"}), 409
        app.logger.error("Booking recovery failed error_type=%s", type(exc).__name__)
        return jsonify({"detail": "保存結果を確認できませんでした。開き直して内容をご確認ください"}), 503


@app.get("/api/reservations/<token>")
def reservation(token):
    try:
        event = reservation_event(token)
    except Exception:
        app.logger.exception("Reservation lookup failed")
        return jsonify({"detail": "予約情報を取得できませんでした"}), 503
    if not event:
        return jsonify({"detail": "予約が見つかりません"}), 404
    private = event_private(event)
    return jsonify({"reservation_number": private.get("booking_id") or reservation_number(event["id"]),
                    "menu": public_menu_name(private.get("menu", "")), "instructor": private.get("instructor", ""),
                    "starts_at": private.get("starts_at") or event["start"].get("dateTime"),
                    "duration_minutes": int(private.get("duration") or 0),
                    "status": private.get("status", "confirmed")})


def lookup_event(payload: dict) -> dict | None:
    normalized = normalize_lookup_payload(payload)
    if not normalized:
        return None
    booking_id, kind, value = normalized
    event = find_booking_by_number(calendar_for("スタジオ主催"), booking_id)
    if not event or not lookup_contact_matches(event, kind, value):
        return None
    return event


@app.post("/api/reservations/lookup")
def reservation_lookup():
    payload = request.get_json(silent=True) or {}
    try:
        event = lookup_event(payload)
    except Exception:
        app.logger.exception("Reservation number lookup failed")
        return jsonify({"detail": "予約情報を取得できませんでした"}), 503
    if not event:
        return jsonify({"detail": "予約番号または連絡先が一致しません"}), 404
    return jsonify(lookup_response(event))


@app.post("/api/reservations/lookup-all")
def reservation_lookup_all():
    payload = request.get_json(silent=True) or {}
    phone = normalize_lookup_phone(payload)
    if not phone:
        return jsonify({"detail": "電話番号を確認してください"}), 400
    try:
        events = find_bookings_by_phone_hash(
            calendar_for("スタジオ主催"), contact_digest("phone", phone)
        )
    except Exception:
        app.logger.exception("Reservation phone lookup failed")
        return jsonify({"detail": "予約情報を取得できませんでした"}), 503
    bookings = sorted((lookup_response(event) for event in events), key=lambda item: item["starts_at"])
    if not bookings:
        return jsonify({"detail": "この電話番号の今後の予約は見つかりませんでした"}), 404
    return jsonify({"bookings": bookings})


@app.post("/api/reservations/lookup/cancel")
def reservation_lookup_cancel():
    payload = request.get_json(silent=True) or {}
    try:
        event = lookup_event(payload)
        if not event:
            return jsonify({"detail": "予約番号または連絡先が一致しません"}), 404
        if event_private(event).get("status", "confirmed") != "cancelled":
            cancel_booking_event(calendar_for("スタジオ主催"), event)
    except Exception:
        app.logger.exception("Google Calendar lookup cancellation failed")
        return jsonify({"detail": "キャンセル処理を完了できませんでした。La Danzaへお問い合わせください"}), 503
    return {"ok": True, "status": "cancelled"}


@app.post("/api/reservations/<token>/cancel")
def cancel(token):
    try:
        event = reservation_event(token)
        if not event:
            return jsonify({"detail": "予約が見つかりません"}), 404
        if event_private(event).get("status", "confirmed") != "cancelled":
            cancel_booking_event(calendar_for("スタジオ主催"), event)
    except Exception:
        app.logger.exception("Google Calendar cancellation failed")
        return jsonify({"detail": "キャンセル処理を完了できませんでした。La Danzaへお問い合わせください"}), 503
    return {"ok": True, "status": "cancelled"}


def line_reservation_row(event):
    private = event_private(event)
    start, end = event_window(event)
    instructor = private.get("instructor", "")
    menu = private.get("menu", "")
    resource = schedule_resource(menu, instructor)
    title = session_details(resource, start.date(), start.strftime("%H:%M")).get("title")
    return {"event_id": event["id"], "menu": public_menu_name(menu), "instructor": instructor,
            "title": title or public_menu_name(menu), "starts_at": start.isoformat(), "ends_at": end.isoformat(),
            "party_size": booking_people(event), "status": private.get("status", "confirmed"),
            "revision": token_digest(event["etag"]) if event.get("etag") else ""}


def owned_line_reservation(event, user_hash):
    private = event_private(event) if event else {}
    stored = private.get("line_user_hash", "")
    return bool(stored and private.get("source") == "ladanza-booking"
                and hmac.compare_digest(stored, user_hash))


def line_reservations(user_hash, event_id=None):
    if not re.fullmatch(r"[0-9a-f]{64}", str(user_hash)):
        return jsonify({"detail": "LINEの予約情報を確認できません"}), 400
    try:
        if event_id is not None:
            if not re.fullmatch(r"[0-9a-v]{5,128}", str(event_id)):
                return jsonify({"detail": "このLINEの予約が見つかりません"}), 404
            event = get_event(calendar_for(GROUP_INSTRUCTOR), event_id)
            if not owned_line_reservation(event, user_hash) or event.get("status") == "cancelled":
                return jsonify({"detail": "このLINEの予約が見つかりません"}), 404
            return jsonify(line_reservation_row(event))
        events = find_bookings_by_line_user_hash(calendar_for(GROUP_INSTRUCTOR), user_hash)
        now = datetime.now(JST)
        rows = [line_reservation_row(event) for event in events
                if owned_line_reservation(event, user_hash) and event_is_active(event)
                and event_window(event)[0] > now]
        return jsonify({"bookings": sorted(rows, key=lambda row: (row["starts_at"], row["event_id"]))})
    except Exception as exc:
        app.logger.warning("LINE reservation lookup failed (%s)", type(exc).__name__)
        return jsonify({"detail": "予約内容を確認できませんでした。時間をおいて、もう一度お試しください"}), 503


@serialized
def cancel_line_reservation(user_hash, event_id, revision):
    if (not re.fullmatch(r"[0-9a-f]{64}", str(user_hash))
            or not re.fullmatch(r"[0-9a-v]{5,128}", str(event_id))
            or not re.fullmatch(r"[0-9a-f]{64}", str(revision))):
        return jsonify({"detail": "予約内容を開き直してください"}), 400
    try:
        event = get_event(calendar_for(GROUP_INSTRUCTOR), event_id)
        if not owned_line_reservation(event, user_hash) or event.get("status") == "cancelled":
            return jsonify({"detail": "このLINEの予約が見つかりません"}), 404
        if event_private(event).get("status") == "cancelled":
            return jsonify({"ok": True, "status": "cancelled", "already_cancelled": True})
        if not event.get("etag"):
            return jsonify({"detail": "予約の更新情報を確認できません。時間をおいてお試しください"}), 503
        if not hmac.compare_digest(revision, token_digest(event["etag"])):
            return jsonify({"detail": "予約内容が変更されています。予約一覧を開き直してからご確認ください"}), 409
        if event_window(event)[0] <= datetime.now(JST):
            return jsonify({"detail": "開始時刻を過ぎています。変更は公式LINEのチャットでお知らせください"}), 400
        cancel_booking_event(calendar_for(GROUP_INSTRUCTOR), event)
        return jsonify({"ok": True, "status": "cancelled"})
    except Exception as exc:
        if getattr(getattr(exc, "resp", None), "status", None) == 412:
            return jsonify({"detail": "予約内容が変更されています。予約一覧を開き直してからご確認ください"}), 409
        app.logger.warning("LINE reservation cancellation failed (%s)", type(exc).__name__)
        return jsonify({"detail": "キャンセル結果を確認できません。予約一覧を開き直してご確認ください"}), 503


register_line_booking(
    app,
    settings_provider=lambda: get_settings(),
    slots_provider=lambda args: app.make_response(slot_response(args)),
    booking_provider=lambda payload, identity: app.make_response(register_booking(payload, line_identity=identity)),
    reservations_provider=lambda user_hash, event_id=None: app.make_response(line_reservations(user_hash, event_id)),
    cancel_provider=lambda user_hash, event_id, revision: app.make_response(cancel_line_reservation(user_hash, event_id, revision)),
    admin_required=lambda: admin_required(),
)

from ladanza_desk import create_blueprint as create_ladanza_desk
app.register_blueprint(create_ladanza_desk(sys.modules[__name__]))

from glanz_booking import create_blueprint as create_glanz_blueprint
app.register_blueprint(create_glanz_blueprint(), url_prefix="/glanz")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8000")), debug=os.getenv("FLASK_DEBUG") == "1")



