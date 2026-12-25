"""Authenticated staff desk over the existing La Danza Calendar reservations."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time, timedelta
import hashlib
import json
import re
from functools import wraps

from flask import Blueprint, jsonify, request
from googleapiclient.errors import HttpError

import google_calendar as calendar
import ladanza_staff as staff
import ladanza_bulk as bulk
from booking_guard import serialized

MEMO_MARKER = '\n\n【La Danzaスタッフメモ】\n'


def booking_summary(m, event):
    result = m.daily_event_summary(event)
    p = m.event_private(event)
    result.update(id=event['id'], revision=event.get('etag', ''), menu_key=p.get('menu', ''),
                  party_size=m.booking_people(event), memo=(event.get('description') or '').split(MEMO_MARKER, 1)[1] if MEMO_MARKER in (event.get('description') or '') else '',
                  updated_by=p.get('staff_name', ''), updated_at=p.get('staff_updated_at', ''))
    return result


def resource_menu(m, settings, resource, selected=None):
    if resource not in m.SCHEDULE_RESOURCES:
        raise staff.StaffError('先生・サロンを選んでください')
    group_menu = next((menu for menu, name in m.GROUP_SCHEDULES.items() if name == resource), None)
    menu = selected or group_menu or '個人レッスン 30分'
    if menu not in settings['menus'] or (group_menu and menu != group_menu) or (not group_menu and menu in m.GROUP_SCHEDULES):
        raise staff.StaffError('メニューを選び直してください')
    return menu, m.GROUP_INSTRUCTOR if group_menu else resource, bool(group_menu)


def valid_range(m, args):
    try:
        first = date.fromisoformat(args.get('from', ''))
        last = date.fromisoformat(args.get('to', ''))
        if not 0 <= (last - first).days <= 61:
            raise ValueError
        return first, last, datetime.combine(first, time.min, m.JST), datetime.combine(last + timedelta(days=1), time.min, m.JST)
    except (ValueError, TypeError, OverflowError):
        raise staff.StaffError('開始日と終了日を62日以内の期間で選んでください')


def table_state(m, args):
    first, last, start, end = valid_range(m, args)
    settings = m.get_settings(force=True)
    events = m.overview_events(m.list_calendar_events(m.calendar_for(m.GROUP_INSTRUCTOR), start, end))
    events = [e for e in events if m.event_private(e).get('source') != staff.SOURCE]
    bookings = [e for e in events if m.event_private(e).get('source') == 'ladanza-booking']
    now = datetime.now(m.JST)
    rows = {}
    def add(resource, cursor, duration, capacity, enabled, group):
        key = resource + '|' + cursor.isoformat()
        if key not in rows:
            rows[key] = {'id': key, 'resource': resource, 'starts_at': cursor.isoformat(), 'duration': duration,
                         'capacity': capacity, 'enabled': enabled, 'group': group, 'booking_ids': [], 'calendar_notes': []}
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        for resource in m.SCHEDULE_RESOURCES:
            menu, instructor, group = resource_menu(m, settings, resource)
            for label in m.schedule_labels(day, settings, resource):
                duration, capacity = m.session_limits(resource, day, settings['menus'][menu], settings, label)
                if menu == 'サロン' and day == date(2026, 12, 21) and label not in {'13:00', '19:00'}:
                    continue
                cursor = datetime.combine(day, m.clock(label), m.JST)
                if cursor + timedelta(minutes=duration) > datetime.combine(day, m.clock(settings['close_time']), m.JST):
                    continue
                if m.slot_window_enabled(cursor, duration, settings, resource):
                    add(resource, cursor, duration, capacity, True, group)
            for label, value in settings.get('admin_slots', {}).get(resource, {}).get(day.isoformat(), {}).items():
                if not value.get('enabled'):
                    add(resource, datetime.combine(day, m.clock(label), m.JST), value['duration'], value['capacity'], False, group)
    for event in bookings:
        row = booking_summary(m, event)
        cursor, finish = m.event_window(event)
        if not start <= cursor < end:
            continue
        resource = row['resource']
        p = m.event_private(event)
        add(resource, cursor, int((finish - cursor).total_seconds() / 60), max(1, int(p.get('capacity') or 1)), False, p.get('booking_kind') == 'group')
    for row in rows.values():
        cursor = m.parse_start(row['starts_at'])
        finish = cursor + timedelta(minutes=row['duration'])
        instructor = m.GROUP_INSTRUCTOR if row['group'] else row['resource']
        group_menu = next((menu for menu, name in m.GROUP_SCHEDULES.items() if name == row['resource']), None)
        members = []
        for event in bookings:
            p = m.event_private(event)
            e_start, e_end = m.event_window(event)
            same = p.get('menu') == group_menu and e_start == cursor if row['group'] else m.event_instructor(event) == instructor and m.overlaps(cursor, finish, e_start, e_end)
            if same:
                members.append(event)
        row['booking_ids'] = [e['id'] for e in members]
        row['booked'] = sum(m.booking_people(e) for e in members if m.event_is_active(e)) if row['group'] else int(any(m.event_is_active(e) for e in members))
        blocking = [e for e in events if m.event_blocks(e, instructor, cursor, finish, group_menu)]
        row['calendar_notes'] = [m.daily_event_summary(e)['title'] for e in blocking if m.event_private(e).get('source') != 'ladanza-booking']
        row['blocked'] = bool(blocking)
        row['remaining'] = 0 if row['blocked'] else max(0, row['capacity'] - row['booked'])
        row['state'] = ('stopped' if not row['enabled'] else 'ended' if cursor <= now else 'full' if row['booked'] >= row['capacity'] else 'blocked' if row['blocked'] else 'available')
        row['session'] = bulk.entry(settings, row['resource'], cursor.date(), cursor.strftime('%H:%M')) or {}
    return {'from': first.isoformat(), 'to': last.isoformat(), 'rows': sorted(rows.values(), key=lambda r: (r['starts_at'], r['resource'])),
            'bookings': [booking_summary(m, event) for event in bookings], 'updated_at': now.isoformat(),
            'settings_revision': m.settings_revision(settings)}


def reservation(m, event_id):
    if not re.fullmatch(r'[a-z0-9_-]{5,128}', event_id):
        raise staff.StaffError('予約が見つかりません', 404)
    event = m.get_event(m.calendar_for(m.GROUP_INSTRUCTOR), event_id)
    if not event or event.get('status') == 'cancelled' or m.event_private(event).get('source') != 'ladanza-booking':
        raise staff.StaffError('予約が見つかりません', 404)
    return event


def choices(m, args):
    settings = m.get_settings(force=True)
    resource = args.get('resource', '')
    menu, instructor, group = resource_menu(m, settings, resource, args.get('menu'))
    try:
        day = date.fromisoformat(args.get('date', ''))
    except ValueError:
        raise staff.StaffError('予約日を選んでください')
    start, end = datetime.combine(day, time.min, m.JST), datetime.combine(day + timedelta(days=1), time.min, m.JST)
    excluded = args.get('exclude', '')
    old = reservation(m, excluded) if excluded else None
    events = [e for e in m.list_calendar_events(m.calendar_for(instructor), start, end) if e.get('id') != excluded]
    now = datetime.now(m.JST)
    result = []
    for label in m.schedule_labels(day, settings, resource):
        duration, capacity = m.session_limits(resource, day, settings['menus'][menu], settings, label)
        if menu == 'サロン' and day == date(2026, 12, 21) and label not in {'13:00', '19:00'}:
            continue
        cursor = datetime.combine(day, m.clock(label), m.JST)
        finish = cursor + timedelta(minutes=duration)
        if cursor <= now or finish > datetime.combine(day, m.clock(settings['close_time']), m.JST) or not m.slot_window_enabled(cursor, duration, settings, resource):
            continue
        occupied = sum(m.booking_people(e) for e in events if group and m.matching_group_event(e, menu, instructor, cursor))
        if occupied < capacity and not any(m.event_blocks(e, instructor, cursor, finish, menu if group else None) for e in events):
            result.append({'starts_at': cursor.isoformat(), 'duration': duration, 'remaining': capacity - occupied})
    if old:
        p = m.event_private(old)
        old_start = m.event_window(old)[0]
        if old_start.date() == day and p.get('menu') == menu and m.event_instructor(old) == instructor:
            found = next((r for r in result if r['starts_at'] == old_start.isoformat()), None)
            if found:
                found['current'] = True
            else:
                result.append({'starts_at': old_start.isoformat(), 'duration': int(p.get('duration') or settings['menus'][menu]['duration']), 'current': True, 'remaining': m.booking_people(old)})
    return {'slots': sorted(result, key=lambda r: r['starts_at']), 'group': group}


def values(m, payload):
    if not isinstance(payload, dict):
        raise staff.StaffError('入力内容を確認してください')
    settings = m.get_settings(force=True)
    resource = payload.get('resource', '')
    menu, instructor, group = resource_menu(m, settings, resource, payload.get('menu'))
    name = staff.clean(payload.get('name'), 'お名前', 80)
    memo = staff.clean(payload.get('memo', ''), 'スタッフ用メモ', 500, required=False, multiline=True)
    count = payload.get('party_size', 1)
    if type(count) is not int or not 1 <= count <= 100 or (not group and count != 1):
        raise staff.StaffError('人数を確認してください。個人レッスンは1枠1名です')
    try:
        start = m.parse_start(payload.get('starts_at', ''))
    except (ValueError, TypeError, AttributeError):
        raise staff.StaffError('予約時間を選んでください')
    duration, capacity = m.session_limits(resource, start.date(), settings['menus'][menu], settings, start.strftime('%H:%M'))
    return {'resource': resource, 'menu': menu, 'instructor': instructor, 'group': group, 'name': name, 'memo': memo,
            'party_size': count, 'start': start, 'duration': duration, 'capacity': capacity}, settings


def validate_slot(m, value, settings, old=None):
    start = value['start']
    p = m.event_private(old) if old else {}
    unchanged = bool(old and start == m.event_window(old)[0] and value['menu'] == p.get('menu') and value['instructor'] == m.event_instructor(old))
    if old and not m.event_is_active(old):
        raise staff.StaffError('キャンセル済みの予約は変更できません', 409)
    if unchanged:
        value['duration'] = int((m.event_window(old)[1] - start).total_seconds() / 60)
    end = start + timedelta(minutes=value['duration'])
    if not unchanged or value['party_size'] > m.booking_people(old):
        if (start <= datetime.now(m.JST) or start.date() in m.CLOSED_DATES or not m.valid_business_start(start, value['duration'], settings, value['resource'])
                or end > datetime.combine(start.date(), m.clock(settings['close_time']), m.JST)
                or (value['menu'] == 'サロン' and start.date() == date(2026, 12, 21) and start.strftime('%H:%M') not in {'13:00', '19:00'})):
            raise staff.StaffError('開始済み・受付停止中、または受付時間外です。別の時間を選んでください', 409)
    events = [e for e in m.list_calendar_events(m.calendar_for(value['instructor']), start, end) if not old or e.get('id') != old['id']]
    if not unchanged or value['party_size'] > m.booking_people(old):
        if any(m.event_blocks(e, value['instructor'], start, end, value['menu'] if value['group'] else None) for e in events):
            raise staff.StaffError('同じ時間帯に別の予約・予定があります。最新の状況を確認してください', 409)
        used = sum(m.booking_people(e) for e in events if value['group'] and m.matching_group_event(e, value['menu'], value['instructor'], start))
        if used + value['party_size'] > value['capacity']:
            raise staff.StaffError('人数が空き枠を超えています。最新の状況を確認してください', 409)
        if p.get('line_user_hash') and any(m.event_is_active(e) and m.event_private(e).get('line_user_hash') == p['line_user_hash'] for e in events):
            raise staff.StaffError('このお客様は同じ時間帯に別の予約があります', 409)
    return end


def patch_booking(m, old, body):
    if not old.get('etag'):
        raise staff.StaffError('予約の更新情報を確認できません。再読み込みしてください', 409)
    calendar_id = m.calendar_for(m.GROUP_INSTRUCTOR)
    operation = calendar.service().events().patch(calendarId=calendar_id, eventId=old['id'], body=body, sendUpdates='none')
    operation.headers['If-Match'] = old['etag']
    calendar.assert_calendar_writable(calendar_id)
    return operation.execute()


def changed_body(m, old, value, actor, end):
    private = dict(m.event_private(old))
    if private.get('line_nonce'):
        for key in ('menu', 'instructor', 'starts_at'):
            private.setdefault('line_original_' + key, private.get(key, ''))
    private.update(menu=value['menu'], instructor=value['instructor'], starts_at=value['start'].isoformat(), duration=str(value['duration']),
                   capacity=str(value['capacity']), booking_kind='group' if value['group'] else 'private', party_size=str(value['party_size']),
                   staff_name=actor['name'], staff_id=actor['id'], staff_updated_at=datetime.now(m.JST).isoformat())
    original = (old.get('description') or '').split(MEMO_MARKER, 1)[0]
    lines = [line for line in original.splitlines() if not line.startswith(('お名前:', '講師:', '人数:'))]
    lines.extend(['講師: ' + value['instructor'], 'お名前: ' + value['name'], '人数: ' + str(value['party_size'])])
    description = '\n'.join(lines) + (MEMO_MARKER + value['memo'] if value['memo'] else '')
    if len(description) > 7000:
        raise staff.StaffError('カレンダーの説明が長いため更新できません。管理者にご連絡ください')
    return {'summary': 'La Danza｜' + value['menu'] + '｜' + value['name'], 'description': description,
            'start': {'dateTime': value['start'].isoformat(), 'timeZone': 'Asia/Tokyo'},
            'end': {'dateTime': end.isoformat(), 'timeZone': 'Asia/Tokyo'}, 'extendedProperties': {'private': private}}


def create_blueprint(m):
    bp = Blueprint('ladanza_desk', __name__)
    def require(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            m.staff_actor()
            try:
                return function(*args, **kwargs)
            except staff.StaffError:
                raise
            except HttpError as exc:
                if exc.resp.status in (409, 412):
                    raise staff.StaffError('別の画面で更新されています。最新の状況を読み込んでください', 409) from exc
                m.app.logger.error('La Danza staff Calendar request failed status=%s', exc.resp.status)
                raise staff.StaffError('保存または読み込みの結果を確認できません。再読み込みしてください', 503) from exc
            except Exception as exc:
                m.app.logger.error('La Danza staff request failed error_type=%s', type(exc).__name__)
                raise staff.StaffError('処理結果を確認できません。再読み込みしてください', 503) from exc
        return wrapped

    def owner_only():
        if m.staff_actor()['role'] != 'owner':
            raise staff.StaffError('スタッフのログイン設定は管理者が行います', 403)

    @bp.post('/api/admin/login')
    def login():
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            raise staff.StaffError('入力内容を確認してください')
        try:
            return staff.login(payload.get('username'), payload.get('password'), request.remote_addr)
        except staff.StaffError:
            raise
        except Exception as exc:
            m.app.logger.error('La Danza staff login failed error_type=%s', type(exc).__name__)
            raise staff.StaffError('ログイン設定を読み込めません。少し待ってお試しください', 503) from exc

    @bp.get('/api/admin/staff')
    @require
    def accounts():
        owner_only()
        return {'accounts': [{**staff.public(a), 'invitation': staff.invitation(a)} for a in staff.store.read()[0]['staff_accounts'].values()]}

    @bp.post('/api/admin/staff')
    @bp.post('/api/admin/staff/<account_id>')
    @require
    def save_account(account_id=None):
        owner_only()
        return staff.save_account(request.get_json(silent=True), account_id)

    @bp.post('/api/admin/staff/invite')
    @bp.post('/api/admin/staff/<account_id>/invite')
    @require
    def invite(account_id=None):
        owner_only()
        return staff.invite_account(request.get_json(silent=True), account_id)

    @bp.post('/api/admin/invitations/inspect')
    @bp.post('/api/admin/invitations/activate')
    def activation():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise staff.StaffError('招待リンクを確認してください')
        try:
            if request.path.endswith('/activate'):
                return staff.activate_invitation(payload.get('token'), payload.get('password'))
            return staff.inspect_invitation(payload.get('token'))
        except staff.StaffError:
            raise
        except Exception as exc:
            m.app.logger.error('La Danza invitation failed error_type=%s', type(exc).__name__)
            raise staff.StaffError('招待の確認結果を取得できません。少し待ってお試しください', 503) from exc

    @bp.post('/api/admin/password')
    @require
    def password():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise staff.StaffError('入力内容を確認してください')
        return staff.change_password(m.staff_actor(), payload)

    @bp.get('/api/admin/desk')
    @require
    def state():
        return {**table_state(m, request.args), 'actor': m.staff_actor()}

    @bp.get('/api/admin/desk/choices')
    @require
    def available_choices():
        return choices(m, request.args)

    @bp.get('/api/admin/bulk-lessons/history')
    @require
    def bulk_history():
        return {'history': m.get_settings(force=True).get('bulk_history', [])}

    @bp.post('/api/admin/bulk-lessons/preview')
    @require
    def bulk_preview():
        return bulk.bulk_plan(m, request.get_json(silent=True), m.get_settings(force=True))[2]

    @bp.post('/api/admin/bulk-lessons')
    @serialized
    @require
    def bulk_save():
        return bulk.apply_bulk(m, request.get_json(silent=True))

    @bp.post('/api/admin/desk/slots')
    @serialized
    @require
    def slots_save():
        return bulk.save_slots(m, request.get_json(silent=True))

    @bp.post('/api/admin/desk/bookings')
    @serialized
    @require
    def create():
        payload = request.get_json(silent=True)
        value, settings = values(m, payload)
        actor = m.staff_actor()
        request_id = payload.get('request_id', '')
        if not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f-]{32,36}', request_id):
            raise staff.StaffError('入力画面を開き直してください')
        request_key = 'desk-' + actor['id'] + '-' + request_id
        event_id = m.event_id_from_request(request_key)
        request_hash = m.token_digest(request_key)
        fingerprint = hashlib.sha256(json.dumps({k: value[k] for k in ('resource', 'menu', 'name', 'memo', 'party_size')} | {'start': value['start'].isoformat()}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        existing = m.get_event(m.calendar_for(m.GROUP_INSTRUCTOR), event_id)
        if existing:
            if m.event_private(existing).get('desk_request_hash') != fingerprint:
                raise staff.StaffError('この入力画面の予約は登録済みです。最新の状況を確認してください', 409)
            return {'booking': booking_summary(m, existing)}, 200
        end = validate_slot(m, value, settings)
        token = m.reservation_token(event_id, request_key)
        booking = {'menu': value['menu'], 'instructor': value['instructor'], 'name': value['name'], 'phone': '',
                   'capacity': value['capacity'], 'duration': value['duration'], 'booking_id': m.reservation_number(event_id),
                   'request_key_hash': request_hash, 'token_hash': m.token_digest(token), 'phone_hash': '', 'privacy_consent_at': '',
                   'source': 'staff', 'party_size': value['party_size'], 'staff_memo': value['memo'], 'staff_name': actor['name'],
                   'staff_id': actor['id'], 'desk_request_hash': fingerprint}
        try:
            created = m.create_event(m.calendar_for(value['instructor']), value['start'], end, booking, event_id=event_id)
        except Exception:
            existing = m.get_event(m.calendar_for(m.GROUP_INSTRUCTOR), event_id)
            if existing and m.event_private(existing).get('desk_request_hash') == fingerprint:
                return {'booking': booking_summary(m, existing)}, 200
            raise
        return {'booking': booking_summary(m, created)}, 201

    @bp.post('/api/admin/desk/bookings/<event_id>')
    @serialized
    @require
    def edit(event_id):
        payload = request.get_json(silent=True)
        value, settings = values(m, payload)
        old = reservation(m, event_id)
        if not payload.get('expected_revision') or payload['expected_revision'] != old.get('etag'):
            raise staff.StaffError('別の画面で予約が更新されています。最新の内容を確認してください', 409)
        end = validate_slot(m, value, settings, old)
        saved = patch_booking(m, old, changed_body(m, old, value, m.staff_actor(), end))
        return {'booking': booking_summary(m, saved)}

    @bp.post('/api/admin/desk/bookings/<event_id>/cancel')
    @serialized
    @require
    def cancel(event_id):
        payload = request.get_json(silent=True) or {}
        old = reservation(m, event_id)
        if not isinstance(payload, dict) or not payload.get('expected_revision') or payload['expected_revision'] != old.get('etag'):
            raise staff.StaffError('別の画面で予約が更新されています。最新の内容を確認してください', 409)
        if m.event_private(old).get('status') == 'cancelled':
            return {'booking': booking_summary(m, old)}
        private = dict(m.event_private(old))
        actor = m.staff_actor()
        private.update(status='cancelled', cancelled_at=datetime.now(m.JST).isoformat(), staff_name=actor['name'], staff_id=actor['id'], staff_updated_at=datetime.now(m.JST).isoformat())
        saved = patch_booking(m, old, {'summary': '【キャンセル済み】' + (old.get('summary') or 'La Danza予約'),
                                      'transparency': 'transparent', 'extendedProperties': {'private': private}})
        return {'booking': booking_summary(m, saved)}
    return bp
