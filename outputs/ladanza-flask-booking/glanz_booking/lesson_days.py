"""Add a teacher's monthly availability without replacing existing slots."""
from datetime import date, timedelta
import re

from . import core, staff
from .storage import transact


def lesson_slots(payload):
    if not isinstance(payload, dict):
        raise core.BookingError("先生・対象月・受付日を確認してください")
    teacher, month, days = (payload.get(k) for k in ("instructor", "month", "days"))
    if not isinstance(teacher, str) or teacher not in core.TEACHERS:
        raise core.BookingError("先生を選んでください")
    if not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise core.BookingError("対象月を選んでください")
    try:
        date.fromisoformat(month + "-01")
    except ValueError:
        raise core.BookingError("対象月を確認してください")
    if not isinstance(days, list) or not 1 <= len(days) <= 31:
        raise core.BookingError("受付日を1〜31日選んでください")
    seen, slots = set(), []
    at = core.now()
    for item in days:
        if not isinstance(item, dict):
            raise core.BookingError("受付日と時間を確認してください")
        day, start, end = (item.get(k) for k in ("date", "start", "end"))
        if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
            raise core.BookingError("受付日を確認してください")
        try:
            date.fromisoformat(day)
        except ValueError:
            raise core.BookingError("受付日を確認してください")
        if day[:7] != month or day in seen:
            raise core.BookingError("選んだ月の受付日を、重複せずに指定してください")
        seen.add(day)
        if any(not isinstance(t, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):(00|30)", t) for t in (start, end)):
            raise core.BookingError(day + "：時間は30分単位で指定してください")
        if end <= start:
            raise core.BookingError(day + "：終了時間は開始時間より後にしてください")
        current = core.moment(day + "T" + start + ":00+09:00")
        until = core.moment(day + "T" + end + ":00+09:00")
        if current <= at:
            raise core.BookingError(day + "：これからの受付時間を指定してください")
        while current < until:
            slots.append(core.validated_slot({"menu": core.PRIVATE, "instructor": teacher,
                         "starts_at": current.isoformat(), "duration": 30, "capacity": 1}))
            current += timedelta(minutes=30)
    return slots


def save_lesson_days(store, actor, payload):
    slots = lesson_slots(payload)

    def update(state):
        added = existing = 0
        for slot in slots:
            staff.authorize(state, actor, slot)
            if slot["id"] in state["slots"]:
                existing += 1
            else:
                state["slots"][slot["id"]] = slot
                state.setdefault("staff_lesson_slots", []).append(slot["id"])
                added += 1
        return {"created": added, "existing": existing, "total": len(slots), "days": len(payload["days"])}

    return transact(store, update)
