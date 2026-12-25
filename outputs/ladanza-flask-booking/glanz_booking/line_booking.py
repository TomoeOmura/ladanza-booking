"""LINE chat selection backed by the same availability rules as the booking form."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import OrderedDict
from datetime import date, datetime, timezone
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from flask import current_app, jsonify, request

MENU_IDS = {"private30": "個人レッスン 30分", "salon": "サロンドグランツ"}
TEACHER_IDS = {"takeru": "大村 尊", "tomoe": "大村 友恵", "itsuki": "村松 樹", "betto": "別當 純也", "hirose": "廣瀬 裕貴", "studio": "スタジオ主催"}
GROUP_IDS = {"salon"}
LABELS = {"salon": "サロンドグランツ"}
PREFIX = "gz1:"
WEBHOOK_PATH = "/line/webhook"
EXPECTED_ACCOUNT = "@145eaybu"
API_ROOT = "https://api.line.me/v2/bot"
MAX_BUTTONS = 14
_identity_cache = {}
_delivered = OrderedDict()
_cache_lock = Lock()


class AvailabilityError(Exception):
    pass


class ProfileError(Exception):
    pass


def signed_value(purpose, *values):
    secret = os.getenv("GLANZ_LINE_CHANNEL_SECRET", "")
    if not secret:
        raise ValueError("LINE setup incomplete")
    body = json.dumps([purpose, *values], ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def line_booking_request_key(user_hash, menu, instructor, starts_at, nonce):
    return "line-" + signed_value("line-book-v1", user_hash, menu, instructor, starts_at, nonce)


def line_profile(user_id):
    if not isinstance(user_id, str) or not re.fullmatch(r"U[0-9a-fA-F]{32}", user_id):
        raise ValueError("invalid LINE user")
    try:
        profile = line_api("/profile/" + user_id, os.getenv("GLANZ_LINE_CHANNEL_ACCESS_TOKEN", ""))
        name = " ".join(profile.get("displayName", "").split())
        if profile.get("userId") != user_id or not name or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError("invalid LINE profile")
    except Exception as exc:
        raise ProfileError("LINE profile unavailable") from exc
    return {"display_name": name, "user_hash": signed_value("line-user-v1", user_id)}


def enabled():
    return os.getenv("GLANZ_LINE_BOOKING_ENABLED", "false").lower() in {"true", "1", "yes"}


def public_url():
    value = os.getenv("GLANZ_PUBLIC_URL", "https://ladanza-booking.onrender.com/glanz").rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("PUBLIC_URL must be a public HTTPS origin")
    return value


def verify_signature(body, supplied, secret):
    if not secret or not supplied:
        return False
    expected = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest())
    try:
        return hmac.compare_digest(expected, supplied.encode("ascii"))
    except (UnicodeError, AttributeError):
        return False


def line_api(path, token, payload=None):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    req = Request(API_ROOT + path, data=body, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def bot_identity(token):
    now = time.monotonic()
    with _cache_lock:
        cached = _identity_cache.get(token)
        if cached and now - cached[0] < 300:
            return cached[1]
    info = line_api("/info", token)
    if info.get("basicId") != EXPECTED_ACCOUNT or not info.get("userId"):
        raise ValueError("LINE account does not match Glänz")
    with _cache_lock:
        _identity_cache.clear()
        _identity_cache[token] = (now, info)
    return info


def send_reply(token, reply_token, message):
    return line_api("/message/reply", token, {"replyToken": reply_token, "messages": [message]})


def action(label, step, **values):
    return {"type": "postback", "label": label[:40], "data": PREFIX + urlencode({"a": step, **values}), "displayText": label + "を選択"}


def button(target, link=False):
    return {"type": "button", "action": target, "style": "link" if link else "primary",
            "color": "#205B49" if link else "#578BD5", "height": "sm", "flex": 1}


def text(value, **styles):
    return {"type": "text", "text": str(value), "wrap": True, "size": "md", "color": "#555555", **styles}


def card(title, subtitle, buttons, *, columns=1, footer=None, note="この画面ではまだ予約は確定していません。"):
    rows = []
    for offset in range(0, len(buttons), columns):
        row = [button(item) for item in buttons[offset:offset + columns]]
        if columns == 2 and len(row) == 1:
            row.append({"type": "box", "layout": "vertical", "contents": [], "flex": 1})
        rows.append({"type": "box", "layout": "horizontal", "spacing": "sm", "contents": row})
    contents = [text("Glänz", color="#205B49", weight="bold"), text(title, size="xl", weight="bold", color="#111111")]
    if subtitle:
        contents.append(text(subtitle))
    contents += [{"type": "separator", "margin": "md"}, *rows, text(note, size="xs", color="#777777")]
    result = {"type": "bubble", "size": "mega", "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": contents}}
    if footer:
        links = footer if isinstance(footer, list) else [footer]
        result["footer"] = {"type": "box", "layout": "vertical", "contents": [button(link, True) for link in links]}
    return result


def flex(title, bubbles):
    return {"type": "flex", "altText": "Glänz｜" + title,
            "contents": bubbles[0] if len(bubbles) == 1 else {"type": "carousel", "contents": bubbles}}


def label_day(value):
    day = date.fromisoformat(value)
    return f"{day.month}/{day.day}（{'月火水木金土日'[day.weekday()]}）"


def parse_action(value):
    if not isinstance(value, str) or not value.startswith(PREFIX) or len(value) > 300:
        raise ValueError("invalid selection")
    items = parse_qs(value[len(PREFIX):], strict_parsing=True, max_num_fields=6)
    if any(len(v) != 1 for v in items.values()) or set(items) - {"a", "m", "i", "d", "s", "n", "k", "b", "p", "t"}:
        raise ValueError("invalid selection")
    return {key: values[0] for key, values in items.items()}


class BookingCards:
    def __init__(self, settings_provider, slots_provider, booking_provider=None, lookup_provider=None):
        self.settings_provider = settings_provider
        self.slots_provider = slots_provider
        self.booking_provider = booking_provider
        self.lookup_provider = lookup_provider

    def menus(self, *, lessons_only=False):
        menus = self.settings_provider()["menus"]
        actions = []
        if any(name in menus for key, name in MENU_IDS.items() if key not in GROUP_IDS):
            actions.extend(action(name + "先生", "teacher", i=key)
                           for key, name in TEACHER_IDS.items() if key != "studio")
        if not lessons_only:
            actions.extend(action(LABELS.get(key, name), "menu", m=key)
                           for key, name in MENU_IDS.items() if key in GROUP_IDS and name in menus)
        if not actions:
            raise AvailabilityError("no configured menus")
        if lessons_only:
            return flex("先生を選ぶ", [card("先生を選ぶ", "ご希望の先生をお選びください。", actions)])
        return flex("ご予約先を選ぶ", [card("ご予約先を選ぶ", "ご希望の先生、またはサロンをお選びください。", actions)])

    def teacher_menus(self, teacher):
        if teacher not in TEACHER_IDS or teacher == "studio":
            raise ValueError("invalid teacher")
        return self.dates("private30", teacher)

    def available(self, menu, teacher):
        if menu not in MENU_IDS or teacher not in TEACHER_IDS or ((menu in GROUP_IDS) != (teacher == "studio")):
            raise ValueError("invalid menu or teacher")
        response = self.slots_provider({"menu": MENU_IDS[menu], "instructor": TEACHER_IDS[teacher], "days": "62"})
        if response.status_code != 200:
            raise AvailabilityError("availability unavailable")
        rows = response.get_json()
        if not isinstance(rows, list):
            raise AvailabilityError("invalid availability")
        return sorted((row for row in rows if row.get("available") is True), key=lambda row: row["starts_at"])

    def dates(self, menu, teacher):
        days = sorted({slot["starts_at"][:10] for slot in self.available(menu, teacher)})
        label = LABELS.get(menu, MENU_IDS[menu]) + "\n" + TEACHER_IDS[teacher]
        back = (action("先生・メニューを選び直す", "start") if menu in GROUP_IDS
                else action("先生を選び直す", "lessons"))
        if not days:
            return flex("空き日程", [card("現在、空き日程がありません", label, [action("空き状況を再確認", "dates", m=menu, i=teacher)], footer=back)])
        bubbles = []
        for offset in range(0, len(days), MAX_BUTTONS):
            page = days[offset:offset + MAX_BUTTONS]
            period = page[0][:4] + "年 " + label_day(page[0]) + "〜" + label_day(page[-1])
            bubbles.append(card("予約日程を選ぶ", label + "\n" + period,
                                [action(label_day(day), "times", m=menu, i=teacher, d=day) for day in page],
                                columns=2, footer=back))
        return flex("予約日程を選ぶ", bubbles)

    def times(self, menu, teacher, day):
        date.fromisoformat(day)
        slots = [slot for slot in self.available(menu, teacher) if slot["starts_at"][:10] == day]
        back = action("日付を選び直す", "dates", m=menu, i=teacher)
        label = LABELS.get(menu, MENU_IDS[menu]) + "\n" + label_day(day)
        if not slots:
            return flex("空き時間", [card("この日の空き枠はありません", label, [back])])
        bubbles = []
        for offset in range(0, len(slots), MAX_BUTTONS):
            actions = []
            for slot in slots[offset:offset + MAX_BUTTONS]:
                caption = slot["starts_at"][11:16] + "〜"
                if slot.get("capacity", 1) > 1:
                    caption += " 残" + str(slot["remaining"]) + "名"
                actions.append(action(caption, "confirm", m=menu, i=teacher, s=slot["starts_at"]))
            bubbles.append(card("予約時間を選ぶ", label, actions, columns=2, footer=back))
        return flex("予約時間を選ぶ", bubbles)

    def confirm(self, menu, teacher, starts_at, user_id=None):
        slot = next((s for s in self.available(menu, teacher) if s["starts_at"] == starts_at), None)
        back = action("日付を選び直す", "dates", m=menu, i=teacher)
        if slot is None:
            return flex("空き状況が変わりました", [card("この枠は現在予約できません", "別の日程をお選びください。", [back])])
        label = LABELS.get(menu, MENU_IDS[menu]) + "\n" + TEACHER_IDS[teacher] + "\n" + label_day(starts_at[:10]) + " " + starts_at[11:16] + "〜"
        details = slot.get("session", {})
        for key in ("title", "attendants", "fee", "note"):
            value = details.get(key)
            if value:
                label += "\n" + ("・".join(map(str, value)) if isinstance(value, list) else str(value))
        identity = line_profile(user_id)
        label += "\n予約のお名前：" + identity["display_name"] + "（LINE表示名）\n1名様"
        nonce = secrets.token_hex(16)
        code = signed_value("line-confirm-v1", user_id, menu, teacher, starts_at, nonce)
        return flex("ご予約内容を確認", [card("ご予約内容", label,
                    [action("確定", "book", m=menu, i=teacher, s=starts_at, n=nonce, k=code)],
                    footer=[{"type": "uri", "label": "個人情報の取り扱い", "uri": public_url() + "/privacy"}, back],
                    note="「確定」を押すと、個人情報の取り扱いに同意し、LINEの表示名で予約します。電話番号の入力は不要です。")])

    def book(self, selection, user_id):
        menu, teacher, starts_at = selection.get("m"), selection.get("i"), selection.get("s", "")
        nonce, code = selection.get("n", ""), selection.get("k", "")
        if (menu not in MENU_IDS or teacher not in TEACHER_IDS
                or ((menu in GROUP_IDS) != (teacher == "studio"))
                or not isinstance(user_id, str) or not re.fullmatch(r"U[0-9a-fA-F]{32}", user_id)
                or not re.fullmatch(r"[0-9a-f]{32}", nonce) or not re.fullmatch(r"[0-9a-f]{64}", code)
                or not hmac.compare_digest(code, signed_value("line-confirm-v1", user_id, menu, teacher, starts_at, nonce))):
            raise ValueError("invalid confirmation")
        identity = line_profile(user_id)
        identity["nonce"] = nonce
        back = action("日付を選び直す", "dates", m=menu, i=teacher)
        retry = action("確定を再確認", "book", m=menu, i=teacher, s=starts_at, n=nonce, k=code)
        try:
            response = self.booking_provider({"menu": MENU_IDS[menu], "instructor": TEACHER_IDS[teacher],
                                              "starts_at": starts_at}, identity)
            result = response.get_json()
        except Exception:
            response, result = None, {}
        if response is None or not isinstance(result, dict) or response.status_code >= 500:
            return flex("予約結果を確認できません", [card("予約結果を確認できません", "時間をおいて、下のボタンを押してください。", [retry],
                        note="同じボタンを押し直しても、予約は重複しません。")])
        if response.status_code not in {200, 201}:
            return flex("予約を受け付けできませんでした", [card("この枠は現在予約できません", result.get("detail", "別の日程をお選びください。"), [back])])
        if result.get("status") == "cancelled":
            return flex("この予約はキャンセル済みです", [card("キャンセル済みの予約です", "再予約する場合は日付を選び直してください。", [back], note="この操作で予約は追加されていません。")])
        uri = result.get("reservation_url", "")
        if result.get("status") != "confirmed" or not result.get("reservation_number") or not uri.startswith(public_url() + "/reservation.html?token="):
            raise AvailabilityError("booking confirmation unavailable")
        label = (LABELS.get(menu, MENU_IDS[menu]) + "\n" + TEACHER_IDS[teacher] + "\n" + label_day(starts_at[:10]) + " " + starts_at[11:16] + "〜"
                 + "\n予約番号：" + result["reservation_number"])
        return flex("予約が確定しました", [card("予約が確定しました", label,
                    [{"type": "uri", "label": "予約確認・キャンセル", "uri": uri}],
                    note="このメッセージを保管してください。電話番号を入力せず、上のボタンから予約を確認・キャンセルできます。")])

    def respond(self, selection, user_id=None):
        step = selection.get("a")
        if step in {"mine", "cancel", "cancel_confirm", "claim", "claim_confirm"} and self.lookup_provider:
            return self.lookup_provider(user_id, selection)
        if step == "start":
            return self.menus()
        if step == "lessons":
            return self.menus(lessons_only=True)
        if step == "teacher":
            return self.teacher_menus(selection.get("i"))
        menu = selection.get("m")
        if menu not in MENU_IDS:
            raise ValueError("invalid menu")
        if step == "menu":
            if menu in GROUP_IDS:
                return self.dates(menu, "studio")
            if "i" in selection:
                return self.dates(menu, selection["i"])
            # Earlier messages remain usable after switching to teacher-first selection.
            return flex("講師を選ぶ", [card("講師を選ぶ", MENU_IDS[menu],
                        [action(name, "dates", m=menu, i=key) for key, name in TEACHER_IDS.items() if key != "studio"],
                        footer=action("メニューを選び直す", "start"))])
        teacher = selection.get("i")
        if step == "dates":
            return self.dates(menu, teacher)
        if step == "times":
            return self.times(menu, teacher, selection.get("d", ""))
        if step == "confirm":
            return self.confirm(menu, teacher, selection.get("s", ""), user_id)
        if step == "book":
            return self.book(selection, user_id)
        raise ValueError("invalid step")


def event_selection(event):
    if event.get("mode") == "standby" or event.get("source", {}).get("type") != "user":
        return None
    if event.get("type") == "message":
        message = event.get("message", {})
        if message.get("type") == "text" and message.get("text", "").strip() == "グランツ接続確認":
            return {"a": "connection_test"}
        if message.get("type") == "text":
            claim = re.fullmatch(r"\[予約の引き継ぎ\]\s+([0-9a-f]{32}\.[0-9a-f]{64})", message.get("text", "").strip())
            if claim:
                return {"a": "claim", "t": claim[1]}
        if message.get("type") == "text" and message.get("text", "").strip() in {"予約確認", "[予約を確認]", "［予約を確認］"}:
            return {"a": "mine"}
        if message.get("type") == "text" and message.get("text", "").strip() in {"レッスン予約", "[レッスン予約]", "［レッスン予約］"}:
            return {"a": "lessons"}
        if message.get("type") == "text" and message.get("text", "").strip() in {"サロン予約", "[サロン予約]", "［サロン予約］"}:
            return {"a": "menu", "m": "salon"}
        if message.get("type") == "text" and message.get("text", "").strip() in {"予約", "予約する", "[予約を希望]", "［予約を希望］"}:
            return {"a": "start"}
    elif event.get("type") == "postback":
        value = event.get("postback", {}).get("data", "")
        if isinstance(value, str) and value.startswith(PREFIX):
            return parse_action(value)
    return None


def register_line_booking(app, *, settings_provider, slots_provider, admin_required, booking_provider=None, lookup_provider=None):
    cards = BookingCards(settings_provider, slots_provider, booking_provider, lookup_provider)
    last_webhook = {}

    @app.get("/api/admin/line-booking/status")
    def line_booking_status():
        if not admin_required():
            return jsonify({"detail": "認証が必要です"}), 401
        token = os.getenv("GLANZ_LINE_CHANNEL_ACCESS_TOKEN", "")
        result = {"enabled": enabled(), "secret_configured": bool(os.getenv("GLANZ_LINE_CHANNEL_SECRET")),
                  "token_configured": bool(token), "expected_account": EXPECTED_ACCOUNT, "webhook_path": WEBHOOK_PATH,
                  "last_webhook": dict(last_webhook) or None}
        if request.args.get("verify") == "1" and token:
            try:
                info = bot_identity(token)
                result.update({"account_verified": True, "display_name": info.get("displayName", "")})
            except Exception:
                result["account_verified"] = False
        return jsonify(result)

    @app.post(WEBHOOK_PATH)
    def line_booking_webhook():
        secret = os.getenv("GLANZ_LINE_CHANNEL_SECRET", "")
        if not secret:
            return jsonify({"detail": "LINE setup incomplete"}), 503
        if request.content_length and request.content_length > 262144:
            return jsonify({"detail": "Request too large"}), 413
        body = request.get_data()
        if len(body) > 262144:
            return jsonify({"detail": "Request too large"}), 413
        if not verify_signature(body, request.headers.get("X-Line-Signature", ""), secret):
            return jsonify({"detail": "Invalid signature"}), 403
        try:
            payload = json.loads(body)
            events = payload["events"]
            if not isinstance(events, list) or len(events) > 100 or any(not isinstance(e, dict) for e in events):
                raise ValueError("invalid events")
        except (ValueError, KeyError, TypeError):
            return jsonify({"detail": "Invalid payload"}), 400
        if not events:
            return jsonify({"ok": True})
        token = os.getenv("GLANZ_LINE_CHANNEL_ACCESS_TOKEN", "")
        try:
            info = bot_identity(token)
        except Exception:
            return jsonify({"detail": "LINE account could not be verified"}), 503
        if payload.get("destination") != info["userId"]:
            return jsonify({"detail": "Unexpected LINE account"}), 403
        # Keep only operational metadata, never message text, user IDs or reply tokens.
        last_webhook.clear()
        last_webhook.update(received_at=datetime.now(timezone.utc).isoformat(),
                            mode=events[-1].get("mode", "unknown"),
                            can_reply=bool(events[-1].get("replyToken")) and events[-1].get("mode") != "standby")
        failed = False
        for event in events:
            try:
                selection = event_selection(event)
            except (ValueError, TypeError, AttributeError):
                selection = {"a": "invalid"}
            if selection is None or not event.get("replyToken"):
                continue
            if not enabled() and selection.get("a") != "connection_test":
                continue
            key = event.get("webhookEventId") or event["replyToken"]
            with _cache_lock:
                cutoff = time.monotonic() - 600
                while _delivered and (next(iter(_delivered.values())) < cutoff or len(_delivered) > 2048):
                    _delivered.popitem(last=False)
                if key in _delivered:
                    continue
            try:
                try:
                    message = ({"type": "text", "text": "グランツの新しい予約システムとの接続を確認できました。この確認で予約は作成・変更されません。"}
                               if selection.get("a") == "connection_test" else
                               cards.respond(selection, user_id=event.get("source", {}).get("userId")))
                except ProfileError:
                    message = {"type": "text", "text": "LINEの表示名を確認できないため、この操作を進められません。時間をおいて、もう一度同じボタンを押してください。"}
                except ValueError:
                    message = {"type": "text", "text": "選択内容を確認できません。「レッスン予約」を押して選び直してください。"}
                except Exception as exc:
                    current_app.logger.warning("LINE availability unavailable (%s)", type(exc).__name__)
                    message = {"type": "text", "text": "現在、空き状況を確認できません。時間をおいて「レッスン予約」からお試しください。"}
                send_reply(token, event["replyToken"], message)
                with _cache_lock:
                    _delivered[key] = time.monotonic()
            except Exception as exc:
                current_app.logger.warning("LINE booking reply failed (%s)", type(exc).__name__)
                failed = True
        return jsonify({"ok": not failed}), 503 if failed else 200
