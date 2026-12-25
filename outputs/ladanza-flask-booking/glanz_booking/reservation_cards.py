"""Owner-bound reservation carousels, cancellation and legacy-link claims."""
from __future__ import annotations

import hmac
import re
from datetime import date

from . import core
from .line_booking import action, card, flex, signed_value, text

PAGE_SIZE = 10


def user_hash(user_id):
    if not isinstance(user_id, str) or not re.fullmatch(r"U[0-9a-fA-F]{32}", user_id):
        raise ValueError("invalid LINE user")
    return signed_value("line-user-v1", user_id)


def reservation_action(label, step, bid, user_id):
    result = action(label, step, b=bid, k=signed_value("line-reservation-v1", user_id, bid, step))
    result["displayText"] = label
    return result


def reservation_card(value, title, actions=(), *, note="", confirm=False):
    day = date.fromisoformat(value["starts_at"][:10])
    when = f"{day.year}年{day.month}月{day.day}日（{'月火水木金土日'[day.weekday()]}）{value['starts_at'][11:16]}"
    menu = value["menu"] if value["instructor"] == "スタジオ主催" else value["instructor"] + "先生 個人レッスン"
    body = [text(title, size="md", weight="bold", color="#28B54A"),
            {"type": "separator", "margin": "lg"},
            text("〈日時〉", margin="lg"),
            text(when, size="xl", weight="bold", color="#444444", margin="sm"),
            text("〈予約内容〉", margin="xl"),
            text(menu, size="xl", weight="bold", color="#444444", margin="sm"),
            text(value["name"] + " 様 ／ " + str(value.get("party_size", 1)) + "名", size="sm", margin="md")]
    if note:
        body.append(text(note, size="sm", color="#666666", margin="lg"))
    footer = []
    for target in actions:
        destructive = target["label"].startswith("キャンセル")
        footer.append({"type": "button", "style": "primary" if destructive or confirm else "link",
                       "color": "#EF5357" if destructive else "#205B49", "height": "md", "action": target})
    footer.append(text("Dance Lab. Glänz", size="xxs", color="#AAAAAA", align="end", margin="md"))
    return {"type": "bubble", "size": "mega",
            "body": {"type": "box", "layout": "vertical", "paddingAll": "xl", "contents": body},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "lg", "contents": footer}}


class ReservationCards:
    def __init__(self, store, details, project, secret):
        self.store, self.details, self.project, self.secret = store, details, project, secret

    def mine(self, user_id, selection):
        owner = user_hash(user_id)
        page = selection.get("p", "0")
        if not isinstance(page, str) or not re.fullmatch(r"\d{1,4}", page):
            raise ValueError("invalid reservation page")
        state, _ = self.store.read()
        bookings = sorted((b for b in state["bookings"].values()
                           if b.get("user_hash") == owner and b["status"] == "confirmed"
                           and core.moment(state["slots"][b["slot_id"]]["starts_at"]) > core.now()),
                          key=lambda b: (state["slots"][b["slot_id"]]["starts_at"], b["id"]))
        if not bookings:
            return flex("ご予約の確認", [card("ご予約の確認", "このLINEアカウントで表示できる今後の予約はありません。", [action("予約する", "start")],
                        note="切り替え前にポチコで取った予約は、管理者が引き継いでいます。以前の予約の確認・変更・キャンセルは、このトークでスタッフへお知らせください。予約の取り直しは不要です。")])
        page = min(int(page), (len(bookings) - 1) // PAGE_SIZE)
        start = page * PAGE_SIZE
        bubbles = []
        for index, booking in enumerate(bookings[start:start + PAGE_SIZE], start=start + 1):
            value = self.details(state, booking)
            actions = [reservation_action("キャンセルする", "cancel", booking["id"], user_id)] if value["can_cancel"] else []
            note = "キャンセル受付：" + value["cancel_deadline"]
            if not value["can_cancel"]:
                note = "キャンセル期限を過ぎています。変更は公式LINEのチャットへご連絡ください。"
            bubbles.append(reservation_card(value, f"予約中 {index}件目", actions, note=note))
        navigation = []
        if page:
            navigation.append(action("前の予約を見る", "mine", p=str(page - 1)))
        if start + PAGE_SIZE < len(bookings):
            navigation.append(action("次の予約を見る", "mine", p=str(page + 1)))
        if navigation:
            bubbles.append(card("ご予約は全" + str(len(bookings)) + "件です", "続きはこちらからご確認ください。", navigation, note=""))
        return flex("ご予約の確認", bubbles)

    def cancellation(self, user_id, selection):
        owner = user_hash(user_id)
        bid, code, step = selection.get("b", ""), selection.get("k", ""), selection["a"]
        if (not re.fullmatch(r"[a-f0-9]{32}", bid) or not re.fullmatch(r"[a-f0-9]{64}", code)
                or not hmac.compare_digest(code, signed_value("line-reservation-v1", user_id, bid, step))):
            raise ValueError("invalid reservation action")
        state, _ = self.store.read()
        booking = state["bookings"].get(bid)
        if not booking or booking.get("user_hash") != owner:
            raise core.BookingError("このLINEアカウントの予約を確認できません。予約確認から開き直してください。", 403)
        value = self.details(state, booking)
        back = action("予約一覧に戻る", "mine")
        if booking["status"] == "cancelled":
            return flex("キャンセル済みです", [reservation_card(value, "キャンセル済みです", [back])])
        if not value["can_cancel"]:
            raise core.BookingError("キャンセル受付期限を過ぎています。公式LINEのチャットへご連絡ください。", 409)
        if step == "cancel":
            return flex("キャンセルの確認", [reservation_card(value, "この予約をキャンセルしますか？",
                        [reservation_action("キャンセルを確定", "cancel_confirm", bid, user_id), back],
                        note=f"{value.get('party_size', 1)}名分の予約を取り消します。")])
        booking = core.cancel_booking(self.store, bid, user_hash=owner)
        state, _ = self.store.read()
        self.project(state, booking)
        return flex("キャンセルしました", [reservation_card(self.details(state, booking), "キャンセルしました", [back],
                    note="キャンセルを受け付けました。")])

    def claim(self, user_id, selection):
        owner = user_hash(user_id)
        token = selection.get("t", "")
        state, _ = self.store.read()
        booking = core.authenticate(state, token, self.secret())
        if not booking or booking.get("source") not in {"pochico", "staff"}:
            raise core.BookingError("引き継ぐ予約を確認できません。お届けした専用リンクから開いてください。", 404)
        if booking.get("user_hash") and booking["user_hash"] != owner:
            raise core.BookingError("この予約は別のLINEアカウントに登録済みです。公式LINEのチャットへご連絡ください。", 409)
        if booking.get("user_hash") == owner:
            return self.mine(user_id, {})
        if selection["a"] == "claim_confirm":
            code = selection.get("k", "")
            if not re.fullmatch(r"[a-f0-9]{64}", code) or not hmac.compare_digest(code, signed_value("line-claim-v1", user_id, token)):
                raise ValueError("invalid legacy claim")
            core.claim_booking(self.store, token, self.secret(), owner)
            return self.mine(user_id, {})
        target = action("予約一覧に追加", "claim_confirm", t=token, k=signed_value("line-claim-v1", user_id, token))
        target["displayText"] = "以前の予約を一覧に追加"
        return flex("以前の予約を引き継ぐ", [reservation_card(self.details(state, booking), "以前の予約を引き継ぐ", [target],
                    note="この予約を、いま操作しているLINEアカウントの予約一覧に追加します。", confirm=True)])

    def __call__(self, user_id, selection):
        try:
            if selection["a"] == "mine":
                return self.mine(user_id, selection)
            if selection["a"] in {"cancel", "cancel_confirm"}:
                return self.cancellation(user_id, selection)
            return self.claim(user_id, selection)
        except core.BookingError as exc:
            return flex("ご予約の確認", [card("ご予約の確認", str(exc), [action("予約一覧に戻る", "mine")], note="")])
