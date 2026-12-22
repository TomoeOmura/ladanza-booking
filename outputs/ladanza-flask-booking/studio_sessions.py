"""La Danza's published studio sessions, in local (Japan) time.

The morning/afternoon and evening starts are independent reservations. The
labels are session starts, never a sequence of half-hour admission slots.
"""
from datetime import date, timedelta

CLOSED_DATES = frozenset(date(2026, 12, 28) + timedelta(days=i) for i in range(7))
JANUARY = (2027, 1)
CHARTER_DAY = date(2027, 1, 7)
LUNCH_DAY = date(2027, 1, 18)
LAST_PUBLISHED_DAY = date(2027, 1, 31)

# Each row contains the start times, duration in minutes, and total capacity.
# Keep the recurring settings and existing calendar events untouched.
PUBLISHED = {
    "サロン": {
        date(2027, 1, 4):  (("19:00",), 120, 10),
        date(2027, 1, 6):  (("12:00", "19:00"), 120, 10),
        date(2027, 1, 11): (("13:00", "19:00"), 120, 10),
        date(2027, 1, 13): (("12:00",), 120, 10),
        date(2027, 1, 18): (("19:00",), 120, 10),
        date(2027, 1, 20): (("12:00", "19:00"), 120, 10),
        date(2027, 1, 25): (("13:00", "19:00"), 120, 10),
        date(2027, 1, 27): (("12:00",), 120, 10),
    },
    "チャーター": {
        CHARTER_DAY: (("20:00",), 120, 6),
        LUNCH_DAY: (("12:30",), 120, 10),
    },
    "社会人サークル": {
        date(2027, 1, 13): (("19:30",), 60, 10),
        date(2027, 1, 27): (("19:30",), 60, 10),
    },
}


def session_details(resource, day, label):
    row = PUBLISHED.get(resource, {}).get(day)
    if not row or label not in row[0]:
        return {}
    if resource == "サロン":
        special = day == LUNCH_DAY and label == "19:00"
        return {"title": "夜サロン" if label == "19:00" else "昼サロン",
                "attendants": "大村・廣瀬・友恵" if special else "大村・友恵",
                "fee": "一般 2,500円 ／ 会員 2,200円" if special else "一般 1,800円 ／ 会員 1,500円"}
    if resource == "チャーター":
        lunch = day == LUNCH_DAY
        return {"title": "ランチチャーター" if lunch else "チャーターデー",
                "attendants": "廣瀬先生" if lunch else "大村・友恵",
                "fee": "入場料　一般 3,500円 ／ 会員 3,200円",
                "note": "チャーター料は別途かかります。"}
    return {"title": "社会人サークル", "fee": "初回 1,000円 ／ 通常 1,500円"}


def published_settings():
    return {
        "closed_dates": sorted(day.isoformat() for day in CLOSED_DATES),
        "sessions": {
            name: {day.isoformat(): {"starts": starts, "duration": duration, "capacity": capacity}
                   for day, (starts, duration, capacity) in dates.items()}
            for name, dates in PUBLISHED.items()
        },
        "month": LAST_PUBLISHED_DAY.strftime("%Y-%m"),
    }
