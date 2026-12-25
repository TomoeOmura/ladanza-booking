"""Operator-only Calendar relocation; no public migration endpoint or credentials.

First deploy routing-aware workers, then run this CLI during service startup.
The original calendar holds a private routing record. Copies retain event IDs
and every booking/settings private property; source removal is recoverable.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time

from googleapiclient.errors import HttpError

ROUTE_ID = '1ada0aca1e0da20261225'
ROUTE_SOURCE = 'ladanza-calendar-location'
OWNED_SOURCES = {'ladanza-booking', 'ladanza-booking-settings', 'ladanza-staff-accounts'}
ORIGIN_KEY = 'transfer_origin_calendar'
HASH_KEY = 'transfer_original_hash'
FIELDS = ('id', 'summary', 'description', 'start', 'end', 'status', 'transparency',
          'visibility', 'extendedProperties', 'reminders', 'location', 'colorId')


class TransferError(RuntimeError):
    pass


def private(event):
    return (event or {}).get('extendedProperties', {}).get('private', {})


def get(api, calendar_id, event_id):
    try:
        return api.events().get(calendarId=calendar_id, eventId=event_id).execute()
    except HttpError as exc:
        if exc.resp.status in (404, 410):
            return None
        raise


def location(api, root):
    row = get(api, root, ROUTE_ID)
    if row is None:
        return None
    p = private(row)
    if (row.get('status') == 'cancelled' or p.get('source') != ROUTE_SOURCE
            or p.get('state') not in {'source', 'copying', 'active'}):
        raise TransferError('カレンダーの接続設定を確認できません')
    if p['state'] != 'source' and (not p.get('destination') or p['destination'] == root):
        raise TransferError('カレンダーの保存先が正しくありません')
    return row


def resolve(api, root):
    row = location(api, root)
    if os.getenv('LADANZA_CALENDAR_ROUTING') == 'required' and (
            row is None or private(row)['state'] != 'active'):
        raise TransferError('予約カレンダーの接続設定を確認できません')
    if row is None or private(row)['state'] == 'source':
        return root
    if private(row)['state'] == 'copying':
        raise TransferError('予約カレンダーを切り替え中です。少し待ってお試しください')
    return private(row)['destination']


def assert_writable(api, root, calendar_id):
    if calendar_id != resolve(api, root):
        raise TransferError('予約の保存先が更新されました。もう一度お試しください')


def list_events(api, calendar_id, **filters):
    rows, token = [], None
    while True:
        page = api.events().list(calendarId=calendar_id, showDeleted=False,
                                 maxResults=2500, pageToken=token, **filters).execute()
        rows.extend(e for e in page.get('items', []) if e.get('status') != 'cancelled')
        token = page.get('nextPageToken')
        if not token:
            return rows


def owned(row):
    return private(row).get('source') in OWNED_SOURCES


def body(row):
    value = {k: deepcopy(row[k]) for k in FIELDS if k in row}
    value.setdefault('status', 'confirmed')
    value.setdefault('transparency', 'opaque')
    value.setdefault('visibility', 'default')
    value.setdefault('reminders', {'useDefault': True})
    props = value.get('extendedProperties', {}).get('private', {})
    props.pop(ORIGIN_KEY, None)
    props.pop(HASH_KEY, None)
    return value


def fingerprint(row):
    return hashlib.sha256(json.dumps(body(row), ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def copy_body(row, source):
    result = body(row)
    result.setdefault('extendedProperties', {}).setdefault('private', {}).update(
        {ORIGIN_KEY: source, HASH_KEY: fingerprint(row)})
    return result


def matched_copy(source_row, target_row, source):
    return (bool(target_row) and target_row.get('status') != 'cancelled'
            and private(target_row).get(ORIGIN_KEY) == source
            and private(target_row).get(HASH_KEY) == fingerprint(source_row)
            and body(target_row) == body(source_row))


def rolled_back_copy(source_row, target_row, source):
    """Only recover a cancelled copy whose complete original content is proven."""
    if not target_row or target_row.get('status') != 'cancelled' or not target_row.get('etag'):
        return False
    restored = deepcopy(target_row)
    restored['status'] = source_row.get('status', 'confirmed')
    return matched_copy(source_row, restored, source)


def validate_event(row):
    if (not row.get('etag') or not re.fullmatch(r'[0-9a-v]{5,1024}', row.get('id', ''))
            or row.get('eventType', 'default') != 'default' or row.get('recurrence')
            or row.get('recurringEventId') or row.get('attendees') or row.get('conferenceData')
            or not row.get('start') or not row.get('end')):
        raise TransferError('個別に確認が必要な予約・設定があるため移行を停止しました')


def plan(api, source, destination, expected_name='La Danza 予約用'):
    if not destination.endswith('@group.calendar.google.com') or source == destination:
        raise TransferError('移動元と移動先を確認してください')
    if destination == os.getenv('GLANZ_CALENDAR_ID') or source == os.getenv('GLANZ_CALENDAR_ID'):
        raise TransferError('グランツのカレンダーは変更できません')
    origin = api.calendars().get(calendarId=source).execute()
    target = api.calendars().get(calendarId=destination).execute()
    if target.get('summary') != expected_name:
        raise TransferError('移動先のカレンダー名が一致しません')
    route = location(api, source)
    if route and private(route)['state'] != 'source' and private(route)['destination'] != destination:
        raise TransferError('別のカレンダーへの切り替えが記録されています')
    rows = [e for e in list_events(api, source) if owned(e)]
    targets = {e['id']: e for e in list_events(api, destination)}
    conflicts = 0
    for row in rows:
        validate_event(row)
        existing = targets.get(row['id'])
        if existing and not matched_copy(row, existing, source):
            conflicts += 1
    return {'source_name': origin.get('summary'), 'destination_name': target['summary'],
            'bookings': sum(private(e).get('source') == 'ladanza-booking' for e in rows),
            'settings': sum(private(e).get('source') == 'ladanza-booking-settings' for e in rows),
            'staff_records': sum(private(e).get('source') == 'ladanza-staff-accounts' for e in rows),
            'conflicts': conflicts, 'rows': rows, 'route': route}


def set_route(api, source, destination, state, previous, **extra):
    payload = {'id': ROUTE_ID, 'summary': '【La Danzaカレンダー接続設定】編集しないでください',
               'description': '予約システムの保存先です。削除・変更しないでください。',
               'start': {'dateTime': '2000-01-01T00:00:00+09:00'},
               'end': {'dateTime': '2000-01-01T00:01:00+09:00'},
               # This record contains no customer data or credentials. Inherit
               # the existing calendar ACL so a limited writer can maintain it.
               # Routing values remain private extended properties.
               'visibility': 'default', 'transparency': 'transparent',
               'reminders': {'useDefault': False},
               'extendedProperties': {'private': {'source': ROUTE_SOURCE, 'state': state,
                   'destination': destination, 'updated_at': datetime.now(timezone.utc).isoformat(),
                   **{k: str(v) for k, v in extra.items()}}}}
    events = api.events()
    op = (events.update(calendarId=source, eventId=ROUTE_ID, body=payload, sendUpdates='none')
          if previous else events.insert(calendarId=source, body=payload, sendUpdates='none'))
    if previous:
        op.headers['If-Match'] = previous['etag']
    saved = op.execute()
    check = get(api, source, ROUTE_ID)
    if not check or private(check) != private(payload) or not saved.get('etag'):
        raise TransferError('カレンダー接続設定の保存を確認できません')
    return check


def remove_unchanged(api, calendar_id, row):
    op = api.events().delete(calendarId=calendar_id, eventId=row['id'], sendUpdates='none')
    op.headers['If-Match'] = row['etag']
    op.execute()


def cleanup(api, source, destination):
    removed, retained = 0, 0
    for row in list_events(api, source):
        if not owned(row):
            continue
        copied = get(api, destination, row['id'])
        # Destination may already have been legitimately cancelled/edited after
        # activation. Its immutable transfer receipt proves the original copy.
        if (not copied or private(copied).get(ORIGIN_KEY) != source
                or private(copied).get(HASH_KEY) != fingerprint(row)):
            retained += 1
            continue
        try:
            remove_unchanged(api, source, row)
            removed += 1
        except HttpError as exc:
            if exc.resp.status in (404, 410):
                continue
            if exc.resp.status == 412:
                retained += 1
            else:
                raise
    return {'source_removed': removed, 'source_retained': retained}


def apply(api, source, destination, *, pause=time.sleep, report=lambda **_: None):
    existing_route = location(api, source)
    if existing_route and private(existing_route)['state'] == 'active':
        if private(existing_route)['destination'] != destination:
            raise TransferError('別のカレンダーが使用されています')
        return {'state': 'active', **cleanup(api, source, destination)}
    report(stage='preflight')
    checked = plan(api, source, destination)
    if checked['conflicts']:
        raise TransferError('移動先に同じ番号で異なる内容の予定があります')
    report(stage='gating')
    gate = set_route(api, source, destination, 'copying', checked['route'])
    activated = False
    created = []
    try:
        # Drain requests which entered before the gate. Mutating helpers also
        # recheck this gate immediately before their Calendar write.
        pause(10)
        checked = plan(api, source, destination)
        if checked['conflicts']:
            raise TransferError('移動先の予定が変更されました')
        rows = checked['rows']
        report(stage='copying', count=len(rows))
        for index, row in enumerate(rows):
            current = get(api, source, row['id'])
            if not current or current.get('etag') != row['etag']:
                raise TransferError('移動元の予定が更新されました')
            copied = get(api, destination, row['id'])
            if copied is None or rolled_back_copy(row, copied, source):
                created.append(row)
                if copied is None:
                    op = api.events().insert(calendarId=destination, body=copy_body(row, source),
                                             sendUpdates='none')
                else:
                    op = api.events().update(calendarId=destination, eventId=row['id'],
                                             body=copy_body(row, source), sendUpdates='none')
                    op.headers['If-Match'] = copied['etag']
                op.execute()
                copied = get(api, destination, row['id'])
            if not matched_copy(row, copied, source):
                raise TransferError('予約・キャンセル情報の引き継ぎを確認できません')
            if (index + 1) % 25 == 0:
                report(stage='copied', count=index + 1)
        report(stage='verifying')
        latest = [e for e in list_events(api, source) if owned(e)]
        if {e['id']: e['etag'] for e in latest} != {e['id']: e['etag'] for e in rows}:
            raise TransferError('移動中に予約が更新されたため切り替えを中止しました')
        for row in rows:
            if not matched_copy(row, get(api, destination, row['id']), source):
                raise TransferError('移動先が更新されたため切り替えを中止しました')
        # Fail closed if activation succeeded but the response was lost.
        report(stage='activating')
        set_route(api, source, destination, 'active', gate, transferred=len(rows))
        activated = True
        report(stage='cleanup')
        return {'state': 'active', 'transferred': len(rows), **cleanup(api, source, destination)}
    except Exception:
        current_route = location(api, source)
        if current_route and private(current_route)['state'] == 'active':
            raise
        if not activated:
            report(stage='restoring_source')
            for row in created:
                copied = get(api, destination, row['id'])
                if matched_copy(row, copied, source):
                    remove_unchanged(api, destination, copied)
            if current_route and private(current_route)['state'] == 'copying':
                set_route(api, source, destination, 'source', current_route)
            report(stage='source_restored')
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).with_name('.env'))
    from google_calendar import service
    api, source = service(), os.environ['GOOGLE_CALENDAR_ID']
    def report(**status):
        print('LADANZA_CALENDAR_TRANSFER_PROGRESS ' + json.dumps(status), flush=True)
    try:
        result = apply(api, source, args.destination, report=report) if args.apply else plan(api, source, args.destination)
        print('LADANZA_CALENDAR_TRANSFER ' + json.dumps(
            {k: v for k, v in result.items() if k not in {'rows', 'route'}}, ensure_ascii=False), flush=True)
    except Exception as exc:
        # Never print a raw Google error, event contents, phone number or token.
        detail = str(exc) if isinstance(exc, TransferError) else type(exc).__name__
        if isinstance(exc, HttpError):
            detail += ' http_status=' + str(exc.resp.status)
            try:
                reasons = [e.get('reason', '') for e in json.loads(exc.content).get('error', {}).get('errors', [])]
                detail += ' reasons=' + ','.join(r for r in reasons if re.fullmatch(r'[A-Za-z]{1,60}', r))
            except (ValueError, TypeError, AttributeError):
                pass
        print('LADANZA_CALENDAR_TRANSFER_FAILED ' + detail, flush=True)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
