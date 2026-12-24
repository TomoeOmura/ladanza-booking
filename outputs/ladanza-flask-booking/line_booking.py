"""LINE chat selection backed by the same availability rules as the booking form."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from collections import OrderedDict
from datetime import date
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from flask import jsonify, request

MENU_IDS = {
    "private60": "個人レッスン 60分", "private30": "個人レッスン 30分",
    "beginner": "初心者パック 30分", "elementary": "初級パック 30分",
    "salon": "サロン", "charter": "チャーター 30分",
    "theme": "テーマパークダンス 60分", "circle": "社会人サークル 60分",
}
TEACHER_IDS = {"takeru": "大村 尊", "tomoe": "大村 友恵", "hirose": "廣瀬 裕貴", "studio": "スタジオ主催"}
GROUP_IDS = {"salon", "charter", "theme", "circle"}
LABELS = {"charter": "チャーター", "theme": "テーマパークダンス", "circle": "社会人サークル"}
PREFIX = "ld1:"
WEBHOOK_PATH = "/line/webhook"
EXPECTED_ACCOUNT = "@232hclqj"
API_ROOT = "https://api.line.me/v2/bot"
MAX_BUTTONS = 14
_identity_cache = {}
_delivered = OrderedDict()
_cache_lock = Lock()


class AvailabilityError(Exception):
    pass


def enabled():
    return os.getenv("LINE_BOOKING_ENABLED", "false").lower() in {"true", "1", "yes"}


def public_url():
    value = os.getenv("PUBLIC_URL", "https://ladanza-booking.onrender.com").rstrip("/")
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
        raise ValueError("LINE account does not match La Danza")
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
    contents = [text("La Danza", color="#205B49", weight="bold"), text(title, size="xl", weight="bold", color="#111111")]
    if subtitle:
        contents.append(text(subtitle))
    contents += [{"type": "separator", "margin": "md"}, *rows, text(note, size="xs", color="#777777")]
    result = {"type": "bubble", "size": "mega", "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": contents}}
    if footer:
        result["footer"] = {"type": "box", "layout": "vertical", "contents": [button(footer, True)]}
    return result


def flex(title, bubbles):
    return {"type": "flex", "altText": "La Danza｜" + title,
            "contents": bubbles[0] if len(bubbles) == 1 else {"type": "carousel", "contents": bubbles}}


def label_day(value):
    day = date.fromisoformat(value)
    return f"{day.month}/{day.day}（{'月火水木金土日'[day.weekday()]}）"


def parse_action(value):
    if not isinstance(value, str) or not value.startswith(PREFIX) or len(value) > 300:
        raise ValueError("invalid selection")
    items = parse_qs(value[len(PREFIX):], strict_parsing=True, max_num_fields=6)
    if any(len(v) != 1 for v in items.values()) or set(items) - {"a", "m", "i", "d", "s"}:
        raise ValueError("invalid selection")
    return {key: values[0] for key, values in items.items()}


class BookingCards:
    def __init__(self, settings_provider, slots_provider):
        self.settings_provider = settings_provider
        self.slots_provider = slots_provider

    def menus(self):
        menus = self.settings_provider()["menus"]
        actions = [action(LABELS.get(key, name), "menu", m=key) for key, name in MENU_IDS.items() if name in menus]
        if not actions:
            raise AvailabilityError("no configured menus")
        return flex("レッスンを選ぶ", [card("ご予約メニュー", "ご希望のレッスン・サロンをお選びください。", actions)])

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
        if not days:
            return flex("空き日程", [card("現在、空き日程がありません", label, [action("空き状況を再確認", "dates", m=menu, i=teacher)], footer=action("メニューを選び直す", "start"))])
        bubbles = []
        for offset in range(0, len(days), MAX_BUTTONS):
            page = days[offset:offset + MAX_BUTTONS]
            period = page[0][:4] + "年 " + label_day(page[0]) + "〜" + label_day(page[-1])
            bubbles.append(card("予約日程を選ぶ", label + "\n" + period,
                                [action(label_day(day), "times", m=menu, i=teacher, d=day) for day in page],
                                columns=2, footer=action("メニューを選び直す", "start")))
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

    def confirm(self, menu, teacher, starts_at):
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
        uri = public_url() + "/?" + urlencode({"source": "line", "line_booking": "1", "menu": MENU_IDS[menu], "instructor": TEACHER_IDS[teacher], "starts_at": starts_at})
        return flex("ご予約内容を確認", [card("ご予約内容", label,
                    [{"type": "uri", "label": "お名前・電話番号の入力へ", "uri": uri}], footer=back,
                    note="続く画面でお客様情報を入力し、内容を確認して「予約を確定する」を押してください。")])

    def respond(self, selection):
        step = selection.get("a")
        if step == "start":
            return self.menus()
        menu = selection.get("m")
        if menu not in MENU_IDS:
            raise ValueError("invalid menu")
        if step == "menu":
            if menu in GROUP_IDS:
                return self.dates(menu, "studio")
            return flex("講師を選ぶ", [card("講師を選ぶ", MENU_IDS[menu],
                        [action(name, "dates", m=menu, i=key) for key, name in TEACHER_IDS.items() if key != "studio"],
                        footer=action("メニューを選び直す", "start"))])
        teacher = selection.get("i")
        if step == "dates":
            return self.dates(menu, teacher)
        if step == "times":
            return self.times(menu, teacher, selection.get("d", ""))
        if step == "confirm":
            return self.confirm(menu, teacher, selection.get("s", ""))
        raise ValueError("invalid step")


def event_selection(event):
    if event.get("mode") == "standby" or event.get("source", {}).get("type") != "user":
        return None
    if event.get("type") == "message":
        message = event.get("message", {})
        if message.get("type") == "text" and message.get("text", "").strip() == "レッスン予約":
            return {"a": "start"}
    elif event.get("type") == "postback":
        value = event.get("postback", {}).get("data", "")
        if isinstance(value, str) and value.startswith(PREFIX):
            return parse_action(value)
    return None


def register_line_booking(app, *, settings_provider, slots_provider, admin_required):
    cards = BookingCards(settings_provider, slots_provider)

    @app.get("/api/admin/line-booking/status")
    def line_booking_status():
        if not admin_required():
            return jsonify({"detail": "認証が必要です"}), 401
        token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
        result = {"enabled": enabled(), "secret_configured": bool(os.getenv("LINE_CHANNEL_SECRET")),
                  "token_configured": bool(token), "expected_account": EXPECTED_ACCOUNT, "webhook_path": WEBHOOK_PATH}
        if request.args.get("verify") == "1" and token:
            try:
                info = bot_identity(token)
                result.update({"account_verified": True, "display_name": info.get("displayName", "")})
            except Exception:
                result["account_verified"] = False
        return jsonify(result)

    @app.post(WEBHOOK_PATH)
    def line_booking_webhook():
        secret = os.getenv("LINE_CHANNEL_SECRET", "")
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
        if not events or not enabled():
            return jsonify({"ok": True})
        token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
        failed = False
        for event in events:
            try:
                selection = event_selection(event)
            except (ValueError, TypeError, AttributeError):
                selection = {"a": "invalid"}
            if selection is None or not event.get("replyToken"):
                continue
            key = event.get("webhookEventId") or event["replyToken"]
            with _cache_lock:
                cutoff = time.monotonic() - 600
                while _delivered and (next(iter(_delivered.values())) < cutoff or len(_delivered) > 2048):
                    _delivered.popitem(last=False)
                if key in _delivered:
                    continue
            try:
                if not token:
                    raise ValueError("missing access token")
                info = bot_identity(token)
                if payload.get("destination") != info["userId"]:
                    return jsonify({"detail": "Unexpected LINE account"}), 403
                try:
                    message = cards.respond(selection)
                except ValueError:
                    message = {"type": "text", "text": "選択内容を確認できません。「レッスン予約」を押して選び直してください。"}
                except Exception as exc:
                    app.logger.warning("LINE availability unavailable (%s)", type(exc).__name__)
                    message = {"type": "text", "text": "現在、空き状況を確認できません。時間をおいて「レッスン予約」からお試しください。"}
                send_reply(token, event["replyToken"], message)
                with _cache_lock:
                    _delivered[key] = time.monotonic()
            except Exception as exc:
                app.logger.warning("LINE booking reply failed (%s)", type(exc).__name__)
                failed = True
        return jsonify({"ok": not failed}), 503 if failed else 200
