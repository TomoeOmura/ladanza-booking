"""Validate a Pochico export without linking customers by display name."""
from __future__ import annotations

import hashlib
import json
import re
import secrets

from .core import PRIVATE, SALON, BookingError, validated_slot

MENU_MAP = {
    "サロンドグランツ": (SALON, "スタジオ主催"),
    "大村 尊 個人レッスン": (PRIVATE, "大村 尊"),
    "大村 友恵 個人レッスン": (PRIVATE, "大村 友恵"),
    "村松 樹 個人レッスン": (PRIVATE, "村松 樹"),
    "別當純也 個人レッスン": (PRIVATE, "別當 純也"),
    "廣瀬 裕貴 個人レッスン": (PRIVATE, "廣瀬 裕貴"),
}


def export_to_state(rows, csv_rows, *, jan9_at_1300=False):
    if rows.get("account", "@145eaybu") != "@145eaybu":
        raise BookingError("グランツ以外のデータです")
    state = {"version": 1, "slots": {}, "bookings": {}, "migration": {"source": "pochico", "captured_at": rows["captured_at"]}}
    id_map = {}
    expected = {}
    for row in rows["slots"][1:]:
        cells = row["cells"]
        raw_name = " ".join(cells[3].replace("公開中", "").strip().split())
        if raw_name not in MENU_MAP:
            raise BookingError("未対応の予約メニュー: " + raw_name)
        menu, teacher = MENU_MAP[raw_name]
        day = re.match(r"\d{4}/\d{2}/\d{2}", cells[1])[0].replace("/", "-")
        count, cap = map(int, re.match(r"(\d+)/(\d+)", cells[6]).groups())
        legacy_id = next(l["href"] for l in row["links"] if "/spot/" in l["href"]).split("/spot/")[1].split("/")[0]
        start, duration, details = cells[2], 30, {}
        if menu == SALON:
            details = {"fee": "お一人3,300円（税込）"}
        elif teacher != "廣瀬 裕貴":
            details = {"fee": "10分1,650円〜（税込）", "note": "1枠30分。40分・50分をご希望の場合は続けて2枠をご予約ください。"}
        if jan9_at_1300 and menu == SALON and day == "2027-01-09":
            start, cap, duration = "13:00", 20, 120
            details = {"fee": "お一人5,000円（税込）", "note": "開催時間13:00〜15:00。開始時刻変更を反映しています。"}
        slot = validated_slot({"menu": menu, "instructor": teacher, "starts_at": f"{day}T{start}:00+09:00",
                               "capacity": cap, "duration": duration, "session": details})
        if slot["id"] in state["slots"] and not (jan9_at_1300 and day == "2027-01-09" and menu == SALON):
            raise BookingError("重複する予約枠があります")
        state["slots"][slot["id"]] = slot
        id_map[legacy_id] = slot["id"]
        expected[legacy_id] = count
    actual = {sid: 0 for sid in id_map}
    for row in csv_rows:
        old_slot = row["予約枠ID"]
        if old_slot not in id_map:
            raise BookingError("予約に対応する予約枠がありません")
        if row["まとめて予約件数"] != "1":
            raise BookingError("複数名予約の確認が必要です")
        bid = hashlib.sha256(("pochico|" + row["予約ID"]).encode()).hexdigest()[:32]
        if bid in state["bookings"]:
            raise BookingError("予約IDが重複しています")
        actual[old_slot] += 1
        state["bookings"][bid] = {"id": bid, "slot_id": id_map[old_slot], "name": row["予約ユーザー名"],
                                  "status": "confirmed", "access_nonce": secrets.token_hex(24), "source": "pochico",
                                  "legacy_id": row["予約ID"], "legacy_slot_id": old_slot,
                                  "legacy_user_id": row["予約ユーザーID"], "memo": row.get("予約メモ", ""),
                                  "created_at": row["作成日時"], "original_date": row["予約日"], "original_time": row["開始時間"], "party_size": 1}
    if actual != expected:
        raise BookingError("予約枠の人数と予約CSVが一致しません。最新の両方を取得してください")
    return state


def validate_import(state):
    if state.get("version") != 1 or state.get("migration", {}).get("source") != "pochico":
        raise BookingError("移行ファイルを確認してください")
    if not isinstance(state.get("slots"), dict) or not isinstance(state.get("bookings"), dict):
        raise BookingError("移行ファイルを確認してください")
    if len(state["slots"]) > 5000 or len(state["bookings"]) > 5000:
        raise BookingError("移行件数が上限を超えています")
    for sid, slot in state["slots"].items():
        if validated_slot(slot) != slot or sid != slot["id"]:
            raise BookingError("予約枠の形式が正しくありません")
    for bid, booking in state["bookings"].items():
        if (not re.fullmatch(r"[0-9a-f]{32}", bid) or booking.get("id") != bid or booking.get("source") != "pochico"
                or booking.get("status") != "confirmed" or booking.get("slot_id") not in state["slots"]
                or not re.fullmatch(r"[0-9a-f]{48}", booking.get("access_nonce", ""))
                or not isinstance(booking.get("name"), str) or not 1 <= len(booking["name"]) <= 200
                or booking.get("user_hash") or type(booking.get("party_size", 1)) is not int or not 1 <= booking.get("party_size", 1) <= 100):
            raise BookingError("移行予約の形式が正しくありません")
    for sid, slot in state["slots"].items():
        if sum(b.get("party_size", 1) for b in state["bookings"].values() if b["slot_id"] == sid) > slot["capacity"]:
            raise BookingError("定員を超えた予約があります")
    return state
