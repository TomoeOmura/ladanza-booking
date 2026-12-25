"""Add-only lesson availability from a reusable Monday–Sunday pattern."""
from copy import deepcopy
from datetime import date, timedelta
import re
from uuid import uuid4

from . import core, staff
from .storage import transact

MAX_SLOTS = 1500
HISTORY_PER_TEACHER = 10


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise core.BookingError("開始日・終了日・除外日を確認してください")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise core.BookingError("存在する日付を指定してください")


def lesson_pattern(payload):
    if not isinstance(payload, dict):
        raise core.BookingError("予約メニュー・期間・曜日別の時間を確認してください")
    teacher = payload.get("instructor")
    if not isinstance(teacher, str) or teacher not in core.TEACHERS:
        raise core.BookingError("先生を選んでください")
    start, end = _date(payload.get("from")), _date(payload.get("to"))
    if not 0 <= (end - start).days < 366:
        raise core.BookingError("開始日から終了日までを366日以内で指定してください")
    excluded = payload.get("excluded_dates", [])
    if not isinstance(excluded, list) or len(excluded) > 366:
        raise core.BookingError("除外日を確認してください")
    if any(not start <= _date(day) <= end for day in excluded):
        raise core.BookingError("除外日は選択した期間内で指定してください")
    if len(set(excluded)) != len(excluded):
        raise core.BookingError("同じ除外日が重複しています")
    weekdays = payload.get("weekdays")
    if not isinstance(weekdays, dict) or any(k not in {str(i) for i in range(7)} for k in weekdays):
        raise core.BookingError("月曜〜日曜の予約枠を確認してください")
    pattern = {}
    for weekday in range(7):
        rows = weekdays.get(str(weekday), [])
        if not isinstance(rows, list) or len(rows) > 48:
            raise core.BookingError("1曜日の時間は48枠以内で指定してください")
        times = set()
        for row in rows:
            if not isinstance(row, dict):
                raise core.BookingError("開始時間と枠数を確認してください")
            time = row.get("time")
            if not isinstance(time, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):(00|30)", time):
                raise core.BookingError("開始時間は30分単位で指定してください")
            if type(row.get("capacity")) is not int or row["capacity"] != 1:
                raise core.BookingError("個人レッスンは1枠1名で登録してください")
            if time in times:
                raise core.BookingError("同じ曜日に同じ開始時間が重複しています")
            times.add(time)
        pattern[str(weekday)] = [{"time": time, "capacity": 1} for time in sorted(times)]
    if not any(pattern.values()):
        raise core.BookingError("曜日別の予約枠を1つ以上追加してください")
    config = {"instructor": teacher, "from": start.isoformat(), "to": end.isoformat(),
              "excluded_dates": sorted(excluded), "weekdays": pattern}
    slots, skipped, excluded_days = [], 0, 0
    at = core.now()
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        rows = pattern[str(day.weekday())]
        if day.isoformat() in excluded:
            excluded_days += bool(rows)
            continue
        for row in rows:
            starts_at = day.isoformat() + "T" + row["time"] + ":00+09:00"
            if core.moment(starts_at) <= at:
                skipped += 1
                continue
            slots.append(core.validated_slot({"menu": core.PRIVATE, "instructor": teacher,
                         "starts_at": starts_at, "duration": 30, "capacity": 1}))
    if not slots:
        raise core.BookingError("登録できる枠がありません。期間・曜日・除外日を確認してください（過去の時間は登録しません）")
    if len(slots) > MAX_SLOTS:
        raise core.BookingError("1回に登録できる枠は1500枠までです。期間を短くしてください")
    return config, slots, {"skipped_past": skipped, "excluded_days": excluded_days}


def _summary(state, config, slots, skipped):
    dates = {}
    for slot in slots:
        day = slot["starts_at"][:10]
        row = dates.setdefault(day, {"date": day, "times": [], "created": 0, "existing": 0})
        row["times"].append(slot["starts_at"][11:16])
        row["existing" if slot["id"] in state["slots"] else "created"] += 1
    return {"instructor": config["instructor"], "from": config["from"], "to": config["to"],
            "days": len(dates), "total": len(slots), "dates": list(dates.values()),
            "created": sum(v["created"] for v in dates.values()),
            "existing": sum(v["existing"] for v in dates.values()), **skipped}


def preview_bulk_lessons(store, actor, payload):
    config, slots, skipped = lesson_pattern(payload)
    state, _ = store.read()
    staff.authorize(state, actor, slots[0])
    return _summary(state, config, slots, skipped)


def bulk_history(store, actor):
    state, _ = store.read()
    current = staff.resolve(state, actor)
    return {"history": [deepcopy(item) for item in state.get("lesson_bulk_history", [])
                        if staff.allowed(current, {"menu": core.PRIVATE,
                           "instructor": item["configuration"]["instructor"]})]}


def save_bulk_lessons(store, actor, payload):
    config, slots, skipped = lesson_pattern(payload)

    def update(state):
        current = staff.authorize(state, actor, slots[0])
        result = _summary(state, config, slots, skipped)
        for slot in slots:
            if slot["id"] not in state["slots"]:
                state["slots"][slot["id"]] = slot
                state.setdefault("staff_lesson_slots", []).append(slot["id"])
        history = state.setdefault("lesson_bulk_history", [])
        # A retry after a lost response must not add another history record.
        if not any(item["configuration"] == config for item in history):
            history.insert(0, {"id": uuid4().hex, "created_at": core.now().isoformat(),
                              "actor": current["name"], "total": result["total"],
                              "configuration": deepcopy(config)})
            counts, retained = {}, []
            for item in history:
                teacher = item["configuration"]["instructor"]
                counts[teacher] = counts.get(teacher, 0) + 1
                if counts[teacher] <= HISTORY_PER_TEACHER:
                    retained.append(item)
            state["lesson_bulk_history"] = retained
        return result

    return transact(store, update)
