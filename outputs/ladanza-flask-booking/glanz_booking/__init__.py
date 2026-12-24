"""Separate account, calendar, URLs and secret for Glänz on the existing server."""
from __future__ import annotations

import csv
import hmac
import io
import os
import re
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from flask import Blueprint, Response, current_app, jsonify, request, send_from_directory

from . import core
from .line_booking import MENU_IDS, bot_identity, line_profile, public_url, register_line_booking
from .reservation_cards import ReservationCards
from .storage import CalendarStore, StateError, transact
from .migration import validate_import

BASE = Path(__file__).resolve().parent


def create_blueprint(store=None):
    store = store or CalendarStore()
    bp = Blueprint("glanz_booking", __name__)

    def admin():
        configured = os.getenv("GLANZ_ADMIN_TOKEN") or os.getenv("ADMIN_TOKEN", "")
        supplied = request.headers.get("Authorization", "")
        return bool(configured) and hmac.compare_digest(supplied, "Bearer " + configured)

    def require_admin():
        if not admin():
            raise core.BookingError("管理用パスワードを確認してください", 401)

    def secret():
        return os.getenv("GLANZ_LINE_CHANNEL_SECRET", "")

    def details(state, booking):
        slot = state["slots"][booking["slot_id"]]
        token = core.token_for(booking, secret())
        return {"id": booking["id"], "reservation_number": "GZ-" + booking["id"][:10].upper(),
                "name": booking["name"], "menu": slot["menu"], "instructor": slot["instructor"],
                "starts_at": slot["starts_at"], "status": booking["status"], "session": slot["session"],
                "source": booking["source"], "party_size": booking.get("party_size", 1), "can_cancel": core.cancellable(slot, core.now()),
                "cancel_deadline": "前日22:00まで" if slot["menu"] == core.SALON else "開始時刻まで",
                "reservation_url": public_url() + "/reservation.html?token=" + token,
                "line_linked": bool(booking.get("user_hash")),
                "legacy_claim_url": ("https://line.me/R/oaMessage/@145eaybu/?" + quote("[予約の引き継ぎ] " + token)
                                     if booking["source"] == "pochico" else None)}

    def project(state, booking):
        if not hasattr(store, "project"):
            return True
        try:
            store.project(booking, state["slots"][booking["slot_id"]])
            return True
        except Exception as exc:
            current_app.logger.warning("Glanz calendar display pending (%s)", type(exc).__name__)
            return False

    @bp.errorhandler(core.BookingError)
    def booking_error(exc):
        return jsonify({"detail": str(exc)}), exc.status

    @bp.errorhandler(StateError)
    def state_error(exc):
        current_app.logger.warning("Glanz stored data could not be verified")
        return jsonify({"detail": "予約データを読み込めません。管理者による確認が必要です"}), 503

    @bp.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @bp.get("/")
    def home():
        return send_from_directory(BASE, "index.html")

    @bp.get("/admin")
    def admin_page():
        return send_from_directory(BASE, "admin.html")

    @bp.get("/reservation.html")
    def reservation_page():
        return send_from_directory(BASE, "reservation.html")

    @bp.get("/privacy")
    def privacy():
        return send_from_directory(BASE, "privacy.html")

    @bp.get("/health")
    def health():
        return {"ok": True, "account": "@145eaybu", "enabled": os.getenv("GLANZ_LINE_BOOKING_ENABLED", "false").lower() == "true"}

    def slot_response(args):
        state, _ = store.read()
        return jsonify(core.available_slots(state, args.get("menu"), args.get("instructor")))

    @bp.get("/api/slots")
    def slots():
        try:
            return slot_response(request.args)
        except Exception:
            return jsonify({"detail": "現在、空き状況を確認できません"}), 503

    def book(payload, identity):
        try:
            booking = core.reserve(store, payload, identity)
            state, _ = store.read()
            project(state, booking)
            return jsonify(details(state, booking))
        except core.BookingError as exc:
            return current_app.make_response(booking_error(exc))
        except Exception as exc:
            current_app.logger.warning("Glanz reservation failed (%s)", type(exc).__name__)
            return current_app.make_response((jsonify({"detail": "予約結果を確認できません。同じ確定ボタンを押してください"}), 503))

    register_line_booking(bp, settings_provider=lambda: {"menus": {v: {} for v in MENU_IDS.values()}},
                          slots_provider=slot_response, booking_provider=book, admin_required=admin,
                          lookup_provider=ReservationCards(store, details, project, secret))

    @bp.get("/api/reservations/<token>")
    def get_reservation(token):
        try:
            state, _ = store.read()
            booking = core.authenticate(state, token, secret())
            if not booking:
                raise core.BookingError("予約が見つかりません。専用リンクを確認してください", 404)
            return details(state, booking)
        except core.BookingError:
            raise
        except Exception:
            return jsonify({"detail": "予約を確認できません。しばらくしてからお試しください"}), 503

    @bp.post("/api/reservations/<token>/cancel")
    def cancel_reservation(token):
        if request.headers.get("Origin") and request.headers["Origin"] != public_url().split("/glanz")[0]:
            raise core.BookingError("この操作は確認画面から行ってください", 403)
        try:
            state, _ = store.read()
            booking = core.authenticate(state, token, secret())
            if not booking:
                raise core.BookingError("予約が見つかりません", 404)
            booking = core.cancel_booking(store, booking["id"])
            state, _ = store.read()
            project(state, booking)
            return {"ok": True, "status": "cancelled"}
        except core.BookingError:
            raise
        except Exception:
            return jsonify({"detail": "キャンセル結果を確認できません。同じリンクで状態をご確認ください"}), 503

    @bp.get("/api/admin/state")
    def admin_state():
        require_admin()
        state, etag = store.read()
        bookings = []
        for booking in state["bookings"].values():
            value = details(state, booking)
            value["memo"] = booking.get("memo", "")
            bookings.append(value)
        return {"slots": list(state["slots"].values()), "bookings": bookings, "migration": state["migration"], "revision": etag}

    @bp.post("/api/admin/slots")
    def admin_slots():
        require_admin()
        try:
            return {"slots": core.save_slots(store, request.get_json()["slots"])}
        except (KeyError, TypeError, ValueError):
            raise core.BookingError("予約枠の入力内容を確認してください")

    @bp.post("/api/admin/bookings/<bid>/cancel")
    def admin_cancel(bid):
        require_admin()
        booking = core.cancel_booking(store, bid, admin=True)
        state, _ = store.read()
        project(state, booking)
        return {"ok": True}

    @bp.post("/api/admin/sync-calendar")
    def sync_calendar():
        require_admin()
        state, _ = store.read()
        future = [b for b in state["bookings"].values() if core.moment(state["slots"][b["slot_id"]]["starts_at"]) > core.now()]
        successes = sum(project(state, b) for b in future)
        return {"succeeded": successes, "pending": len(future) - successes}

    @bp.post("/api/admin/link-legacy")
    def link_legacy():
        require_admin()
        args = request.get_json(silent=True) or {}
        offset = args.get("offset", 0)
        if type(offset) is not int or not 0 <= offset <= 5000:
            raise core.BookingError("照合の開始位置を確認してください")
        state, _ = store.read()
        identifiers = sorted({b.get("legacy_user_id", "") for b in state["bookings"].values() if b.get("source") == "pochico"})
        try:
            bot = bot_identity(os.getenv("GLANZ_LINE_CHANNEL_ACCESS_TOKEN", ""))
        except Exception:
            raise core.BookingError("グランツのLINE接続を確認できません", 503)
        verified = {}
        for identifier in identifiers[offset:offset + 4]:
            match = re.fullmatch(r"L(U[0-9a-f]{32})-(U[0-9a-f]{32})", identifier)
            if not match or match[1] != bot["userId"]:
                continue
            try:
                verified[identifier] = line_profile(match[2])["user_hash"]
            except Exception:
                # Different-provider IDs, blocked users and unavailable profiles are not guessed.
                continue
        core.link_verified_legacy(store, verified)
        state, _ = store.read()
        legacy = [b for b in state["bookings"].values() if b.get("source") == "pochico"]
        linked = sum(bool(b.get("user_hash")) for b in legacy)
        return {"customers_checked": min(offset + 4, len(identifiers)), "total_customers": len(identifiers),
                "bookings_linked": linked, "bookings_unlinked": len(legacy) - linked,
                "next_offset": offset + 4 if offset + 4 < len(identifiers) else None}

    @bp.post("/api/admin/import")
    def admin_import():
        require_admin()
        if os.getenv("GLANZ_LINE_BOOKING_ENABLED", "false").lower() == "true":
            raise core.BookingError("受付開始後は移行データを上書きできません", 409)
        imported = validate_import(request.get_json())
        def update(state):
            if any(b["source"] != "pochico" for b in state["bookings"].values()):
                raise core.BookingError("新規予約があるため上書きできません", 409)
            # Keep issued cancellation links stable across the final pre-cutover refresh.
            for bid, booking in imported["bookings"].items():
                if bid in state["bookings"]:
                    booking["access_nonce"] = state["bookings"][bid]["access_nonce"]
                    old = state["bookings"][bid]
                    if old.get("legacy_user_id") == booking.get("legacy_user_id"):
                        for key in ("user_hash", "linked_at", "link_method"):
                            if key in old:
                                booking[key] = old[key]
            state.clear()
            state.update(deepcopy(imported))
            return {"slots": len(state["slots"]), "bookings": len(state["bookings"])}
        try:
            return transact(store, update)
        except StateError:
            if not hasattr(store, "recover_truncated_import"):
                raise
            return store.recover_truncated_import(imported)

    @bp.get("/api/admin/export")
    def admin_export():
        require_admin()
        state, _ = store.read()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["予約番号", "お名前", "予約日時", "予約内容", "状態", "確認・キャンセルリンク"])
        for booking in sorted(state["bookings"].values(), key=lambda b: state["slots"][b["slot_id"]]["starts_at"]):
            v = details(state, booking)
            name = v["name"]
            if name.startswith(("=", "+", "-", "@", "\t", "\r")):
                name = "'" + name
            writer.writerow([v["reservation_number"], name, v["starts_at"], v["menu"] + " " + v["instructor"], v["status"], v["reservation_url"]])
        return Response("\ufeff" + output.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=glanz-reservations.csv"})

    return bp
