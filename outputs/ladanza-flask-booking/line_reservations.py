"""Private reservation cards reached only through the verified La Danza webhook."""
from __future__ import annotations

import hmac
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from line_booking import action, flex, public_url, signed_value, text

JST = ZoneInfo("Asia/Tokyo")
PAGE_SIZE = 10
BRAND = "#742C45"


class ReservationError(Exception):
    pass


def postback(label, step, **values):
    target = action(label, step, **values)
    target["displayText"] = label
    return target


def control(target, *, danger=False, secondary=False):
    return {"type": "button", "action": target, "style": "link" if secondary else "primary",
            "color": "#D64550" if danger else BRAND, "height": "md"}


def web_lookup():
    return {"type": "uri", "label": "Webで取った予約を確認", "uri": public_url() + "/reservation-lookup?openExternalBrowser=1"}


def notice(title, message, actions=None):
    return flex(title, [{"type": "bubble", "size": "mega",
        "body": {"type": "box", "layout": "vertical", "spacing": "lg", "contents": [
            text("La Danza｜ラダンツァ", size="sm", color=BRAND, weight="bold"),
            text(title, size="xl", color="#333333", weight="bold"), text(message)]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            control(target, secondary=True) for target in (actions or [postback("予約一覧を更新", "my")])]},
    }])


def when(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("reservation timezone missing")
    return stamp.astimezone(JST)


def reservation_bubble(row, title, controls, *, note=None):
    stamp = when(row["starts_at"])
    date_label = f"{stamp.year}年{stamp.month}月{stamp.day}日（{'月火水木金土日'[stamp.weekday()]}）{stamp:%H:%M}"
    teacher = row.get("instructor", "")
    is_private = teacher and teacher != "スタジオ主催"
    content = [text(title, size="md", weight="bold", color=BRAND),
               {"type": "separator", "margin": "lg"},
               text("〈日時〉", size="sm", margin="lg"),
               text(date_label, size="xl", weight="bold", color="#333333"),
               text("〈予約内容〉", size="sm", margin="xl"),
               text(teacher + "先生" if is_private else row["title"], size="xl", weight="bold", color="#333333")]
    if is_private:
        content.append(text(row["menu"], size="sm"))
    content.append(text(f"ご予約人数：{row.get('party_size', 1)}名", size="sm"))
    if note:
        content.append(text(note, size="sm", color="#8A3E2B", margin="lg"))
    content.append(text("La Danza｜ラダンツァ", size="xs", color=BRAND, margin="xl"))
    return {"type": "bubble", "size": "mega",
            "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": content},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": controls},
            "styles": {"footer": {"separator": True}}}


class ReservationCards:
    def __init__(self, reservations_provider, cancel_provider):
        self.reservations_provider = reservations_provider
        self.cancel_provider = cancel_provider

    def read(self, user_hash, event_id=None):
        if self.reservations_provider is None:
            raise ReservationError("予約内容を確認できません。時間をおいて、もう一度お試しください。")
        response = self.reservations_provider(user_hash, event_id)
        result = response.get_json()
        if not isinstance(result, dict) or response.status_code >= 400:
            raise ReservationError((result or {}).get("detail", "予約内容を確認できませんでした。"))
        return result

    def listing(self, user_hash, page):
        if not re.fullmatch(r"[0-9]{1,3}", str(page)):
            raise ValueError("invalid reservation page")
        rows = self.read(user_hash).get("bookings")
        if not isinstance(rows, list):
            raise ReservationError("予約内容を確認できません。時間をおいて、もう一度お試しください。")
        if not rows:
            return notice("今後の予約はありません", "このLINEで取った今後の予約は見つかりませんでした。Webフォームで取った予約は、下のボタンから確認できます。",
                          [postback("予約一覧を更新", "my"), postback("新しく予約する", "start"), web_lookup()])
        page = min(int(page), (len(rows) - 1) // PAGE_SIZE)
        offset = page * PAGE_SIZE
        bubbles = [reservation_bubble(row, f"予約中 {offset + index + 1}件目", [
            control(postback("キャンセルする", "cancel_view", e=row["event_id"]), danger=True),
            control(postback("予約一覧を更新", "my"), secondary=True)])
            for index, row in enumerate(rows[offset:offset + PAGE_SIZE])]
        if len(rows) > PAGE_SIZE:
            actions = []
            if page:
                actions.append(postback("前の予約を見る", "my", p=page - 1))
            if offset + PAGE_SIZE < len(rows):
                actions.append(postback("次の予約を見る", "my", p=page + 1))
            bubbles.append(notice(f"ご予約 全{len(rows)}件", f"{offset + 1}〜{min(offset + PAGE_SIZE, len(rows))}件目を表示しています。", actions)["contents"])
        return flex("予約を確認", bubbles)

    def preview_cancel(self, user_hash, event_id):
        if not re.fullmatch(r"[0-9a-v]{5,128}", str(event_id)):
            raise ValueError("invalid booking")
        row = self.read(user_hash, event_id)
        if row.get("status") == "cancelled":
            return notice("キャンセル済みです", "この予約はすでにキャンセルされています。")
        if when(row["starts_at"]) <= datetime.now(JST):
            return notice("開始時刻を過ぎています", "変更は公式LINEのチャットでお知らせください。")
        revision = row.get("revision", "")
        if not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise ReservationError("予約の更新情報を確認できません。時間をおいて、もう一度お試しください。")
        code = signed_value("line-cancel-v1", user_hash, event_id, revision)
        return flex("キャンセル内容を確認", [reservation_bubble(row, "キャンセルの確認", [
            control(postback("キャンセルを確定", "cancel_do", e=event_id, r=revision, k=code), danger=True),
            control(postback("予約を残す", "my"), secondary=True)],
            note="この予約をキャンセルします。よろしければ「キャンセルを確定」を押してください。")])

    def cancel(self, user_hash, selection):
        event_id, revision, code = selection.get("e", ""), selection.get("r", ""), selection.get("k", "")
        if (not re.fullmatch(r"[0-9a-v]{5,128}", event_id)
                or not re.fullmatch(r"[0-9a-f]{64}", revision)
                or not re.fullmatch(r"[0-9a-f]{64}", code)
                or not hmac.compare_digest(code, signed_value("line-cancel-v1", user_hash, event_id, revision))):
            raise ValueError("invalid cancellation confirmation")
        if self.cancel_provider is None:
            raise ReservationError("キャンセルを受け付けできません。公式LINEのチャットでお知らせください。")
        response = self.cancel_provider(user_hash, event_id, revision)
        result = response.get_json()
        if not isinstance(result, dict) or response.status_code >= 400 or result.get("status") != "cancelled":
            raise ReservationError((result or {}).get("detail", "キャンセル結果を確認できません。予約一覧を開き直してご確認ください。"))
        return notice("キャンセル済みです" if result.get("already_cancelled") else "キャンセルしました",
                      "ご予約のキャンセルを受け付けました。予約一覧から残りのご予約を確認できます。")

    def respond(self, selection, user_id):
        if not isinstance(user_id, str) or not re.fullmatch(r"U[0-9a-fA-F]{32}", user_id):
            raise ValueError("invalid LINE user")
        user_hash = signed_value("line-user-v1", user_id)
        try:
            if selection["a"] == "my":
                return self.listing(user_hash, selection.get("p", "0"))
            if selection["a"] == "cancel_view":
                return self.preview_cancel(user_hash, selection.get("e", ""))
            return self.cancel(user_hash, selection)
        except ReservationError as exc:
            return notice("予約内容をご確認ください", str(exc))
        except ValueError:
            return notice("予約一覧を開き直してください", "選択内容を確認できませんでした。下のボタンから最新の予約内容をご確認ください。")
        except Exception:
            return notice("予約内容を確認できません", "時間をおいて、もう一度「予約一覧を更新」を押してください。")
