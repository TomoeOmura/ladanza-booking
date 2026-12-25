import os
import unittest
from copy import deepcopy
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError
from httplib2 import Response
import calendar_transfer as transfer
import google_calendar as calendar

SOURCE = 'old@example.com'
TARGET = 'destination@group.calendar.google.com'


def http_error(status):
    return HttpError(Response({'status': str(status)}), b'{"error":{"message":"synthetic error"}}')


class Request:
    def __init__(self, api, method, args):
        self.api, self.method, self.args, self.headers = api, method, args, {}
    def add_response_callback(self, callback):
        pass
    def execute(self):
        return self.api.execute(self.method, self.args, self.headers)


class MemoryCalendar:
    def __init__(self):
        self.data = {SOURCE: {}, TARGET: {}}
        self.names = {SOURCE: 'La Danza｜サロン・グループ', TARGET: 'La Danza 予約用'}
        self.calls, self.version, self.after = [], 0, None
    def events(self):
        return self
    def calendars(self):
        return self
    def __getattr__(self, method):
        return lambda **args: Request(self, method, args)
    def put(self, cid, event):
        self.version += 1
        value = deepcopy(event)
        value['etag'] = f'"v{self.version}"'
        self.data[cid][value['id']] = value
        return deepcopy(value)
    def execute(self, method, args, headers):
        cid, eid = args['calendarId'], args.get('eventId')
        self.calls.append((method, deepcopy(args), dict(headers)))
        if method == 'get' and not eid:
            return {'id': cid, 'summary': self.names[cid]}
        if method == 'list':
            rows = [deepcopy(x) for x in self.data[cid].values() if x.get('status') != 'cancelled']
            if args.get('timeMin'):
                rows = [x for x in rows if x['end']['dateTime'] > args['timeMin']]
            if args.get('timeMax'):
                rows = [x for x in rows if x['start']['dateTime'] < args['timeMax']]
            if args.get('privateExtendedProperty'):
                k, v = args['privateExtendedProperty'].split('=', 1)
                rows = [x for x in rows if transfer.private(x).get(k) == v]
            offset = int(args.get('pageToken') or 0)
            result = {'items': rows[offset:offset + 2]}
            if len(rows) > offset + 2:
                result['nextPageToken'] = str(offset + 2)
            return result
        previous = self.data[cid].get(eid)
        if method in {'get', 'update', 'patch', 'delete'} and previous is None:
            raise http_error(404)
        if headers.get('If-Match') and headers['If-Match'] != previous['etag']:
            raise http_error(412)
        if method == 'get':
            return deepcopy(previous)
        if cid == SOURCE and method in {'insert', 'update', 'patch'} and args['body'].get('visibility') == 'private':
            raise http_error(403)  # Existing source calendar uses writerWithoutPrivateAccess.
        if method == 'insert':
            if args['body']['id'] in self.data[cid] and self.data[cid][args['body']['id']].get('status') != 'cancelled':
                raise http_error(409)
            result = self.put(cid, args['body'])
        elif method in {'update', 'patch'}:
            value = deepcopy(previous) if method == 'patch' else {'id': eid}
            value.update(deepcopy(args['body']))
            result = self.put(cid, value)
        elif method == 'delete':
            result = self.put(cid, {**previous, 'status': 'cancelled'})
        else:
            raise AssertionError(method)
        if self.after:
            self.after(method, args)
        return result


def booking(eid='1d' + 'a' * 40, source='ladanza-booking'):
    return {'id': eid, 'summary': 'La Danza｜個人レッスン 60分｜検証用',
            'description': '講師: 大村 友恵\nお名前: 検証用\n電話: 未取得（LINE予約）',
            'start': {'dateTime': '2035-01-16T21:00:00+09:00', 'timeZone': 'Asia/Tokyo'},
            'end': {'dateTime': '2035-01-16T22:00:00+09:00', 'timeZone': 'Asia/Tokyo'},
            'extendedProperties': {'private': {'source': source, 'status': 'confirmed',
                'instructor': '大村 友恵', 'menu': '個人レッスン 60分', 'capacity': '1',
                'booking_id': 'LD-TEST', 'token_hash': 'stored-token-hash', 'request_key_hash': 'stored-request-hash',
                'line_user_hash': 'a' * 64, 'line_nonce': 'b' * 32, 'party_size': '1'}}}


class CalendarTransferTests(unittest.TestCase):
    def setUp(self):
        self.api = MemoryCalendar()
        self.original = self.api.put(SOURCE, booking())
        self.env = patch.dict(os.environ, {'GOOGLE_CALENDAR_ID': SOURCE, 'LADANZA_CALENDAR_ROUTING': 'true'})
        self.env.start()
        self.addCleanup(self.env.stop)
    def apply(self):
        return transfer.apply(self.api, SOURCE, TARGET, pause=lambda _: None)
    def test_plan_is_read_only_and_paginates_settings_and_accounts(self):
        self.api.put(SOURCE, booking('1ada0a5e7710a5', 'ladanza-booking-settings'))
        self.api.put(SOURCE, booking('1ada0a57aff20261225', 'ladanza-staff-accounts'))
        p = transfer.plan(self.api, SOURCE, TARGET)
        self.assertEqual((p['bookings'], p['settings'], p['staff_records'], p['conflicts']), (1, 1, 1, 0))
        self.assertTrue(all(c[0] in {'get', 'list'} for c in self.api.calls))
    def test_ids_line_ownership_tokens_and_settings_survive_and_old_copy_is_recoverable(self):
        settings = booking('1ada0a5e7710a5', 'ladanza-booking-settings')
        settings['extendedProperties']['private'].update(parts='2', data_00='a' * 900, data_01='b' * 900)
        self.api.put(SOURCE, settings)
        result = self.apply()
        self.assertEqual((result['transferred'], result['source_removed']), (2, 2))
        copied = self.api.data[TARGET][self.original['id']]
        self.assertEqual(transfer.body(copied), transfer.body(self.original))
        self.assertEqual(self.api.data[SOURCE][self.original['id']]['status'], 'cancelled')
        self.assertEqual(transfer.private(self.api.data[TARGET][settings['id']])['data_01'], 'b' * 900)
        self.assertEqual(transfer.resolve(self.api, SOURCE), TARGET)
    def test_line_lookup_and_cancellation_use_destination_after_transfer(self):
        self.apply()
        with patch.object(calendar, 'service', return_value=self.api):
            self.assertEqual(calendar.calendar_for('大村 友恵'), TARGET)
            rows = calendar.find_bookings_by_line_user_hash(TARGET, 'a' * 64)
            self.assertEqual([r['id'] for r in rows], [self.original['id']])
            saved = calendar.cancel_booking_event(TARGET, rows[0])
            self.assertEqual(transfer.private(saved)['status'], 'cancelled')
            self.assertEqual(transfer.private(saved)['token_hash'], 'stored-token-hash')
    def test_collision_does_not_switch_or_change_either_booking(self):
        collision = deepcopy(self.original)
        collision['summary'] = '既存の別の予定'
        self.api.put(TARGET, collision)
        with self.assertRaises(transfer.TransferError): self.apply()
        self.assertIsNone(transfer.get(self.api, SOURCE, transfer.ROUTE_ID))
        self.assertEqual(self.api.data[TARGET][collision['id']]['summary'], '既存の別の予定')
    def test_migration_gate_and_stale_calendar_reject_booking_writes(self):
        gate = transfer.set_route(self.api, SOURCE, TARGET, 'copying', None)
        with patch.object(calendar, 'service', return_value=self.api):
            with self.assertRaises(transfer.TransferError): calendar.calendar_for('大村 友恵')
            with self.assertRaises(transfer.TransferError): calendar.cancel_booking_event(SOURCE, self.original)
        self.assertEqual(transfer.private(self.api.data[SOURCE][self.original['id']])['status'], 'confirmed')
        transfer.set_route(self.api, SOURCE, TARGET, 'active', gate)
        with self.assertRaises(transfer.TransferError): transfer.assert_writable(self.api, SOURCE, SOURCE)
    def test_changed_source_during_copy_rolls_back_target_and_reopens_original(self):
        def edit(method, args):
            if method == 'insert' and args['calendarId'] == TARGET:
                self.api.after = None
                row = deepcopy(self.original)
                row['summary'] = 'スタッフが変更済み'
                self.api.put(SOURCE, row)
        self.api.after = edit
        with self.assertRaises(transfer.TransferError): self.apply()
        self.assertEqual(transfer.resolve(self.api, SOURCE), SOURCE)
        self.assertEqual(self.api.data[SOURCE][self.original['id']]['summary'], 'スタッフが変更済み')
        self.assertFalse(transfer.list_events(self.api, TARGET))
    def test_lost_copy_response_is_reconciled_without_losing_original(self):
        def failure(method, args):
            if method == 'insert' and args['calendarId'] == TARGET:
                self.api.after = None
                raise OSError('connection lost after write')
        self.api.after = failure
        with self.assertRaises(OSError): self.apply()
        self.assertEqual(transfer.resolve(self.api, SOURCE), SOURCE)
        self.assertEqual(transfer.body(self.api.data[SOURCE][self.original['id']]), transfer.body(self.original))
        self.assertFalse(transfer.list_events(self.api, TARGET))
        self.apply()
        self.assertEqual(transfer.resolve(self.api, SOURCE), TARGET)
        self.assertEqual(len(transfer.list_events(self.api, TARGET)), 1)
    def test_partial_copy_restart_reuses_verified_copy(self):
        transfer.set_route(self.api, SOURCE, TARGET, 'copying', None)
        self.api.put(TARGET, transfer.copy_body(self.original, SOURCE))
        self.apply()
        self.assertEqual(len([e for e in transfer.list_events(self.api, TARGET) if transfer.owned(e)]), 1)
    def test_completed_retry_preserves_later_cancellation_and_does_not_duplicate(self):
        self.apply()
        with patch.object(calendar, 'service', return_value=self.api):
            calendar.cancel_booking_event(TARGET, self.api.data[TARGET][self.original['id']])
        result = self.apply()
        self.assertEqual(result['source_removed'], 0)
        self.assertEqual(transfer.private(self.api.data[TARGET][self.original['id']])['status'], 'cancelled')
    def test_unknown_or_deleted_route_never_falls_back_silently(self):
        self.api.put(SOURCE, {'id': transfer.ROUTE_ID, 'status': 'cancelled'})
        with self.assertRaises(transfer.TransferError): transfer.resolve(self.api, SOURCE)
    def test_required_routing_rejects_missing_record_and_uses_active_destination(self):
        with patch.dict(os.environ, {'LADANZA_CALENDAR_ROUTING': 'required'}):
            with self.assertRaises(transfer.TransferError): transfer.resolve(self.api, SOURCE)
            self.apply()
            with patch.object(calendar, 'service', return_value=self.api):
                self.assertEqual(calendar.calendar_for('大村 友恵'), TARGET)
            self.api.data[SOURCE].pop(transfer.ROUTE_ID)
            with self.assertRaises(transfer.TransferError): transfer.resolve(self.api, SOURCE)
    def test_manual_closures_remain_in_original_and_continue_to_block(self):
        manual = booking('abcdef')
        manual.pop('extendedProperties')
        self.api.put(SOURCE, manual)
        self.apply()
        with patch.object(calendar, 'service', return_value=self.api):
            jst = ZoneInfo('Asia/Tokyo')
            rows = calendar.list_calendar_events(TARGET, datetime(2035, 1, 16, tzinfo=jst), datetime(2035, 1, 17, tzinfo=jst))
        self.assertEqual({e['id'] for e in rows}, {manual['id'], self.original['id']})
        self.assertNotIn(manual['id'], self.api.data[TARGET])
    def test_wrong_named_target_and_glanz_calendar_fail_before_writes(self):
        self.api.names[TARGET] = '別のカレンダー'
        with self.assertRaises(transfer.TransferError): self.apply()
        self.api.names[TARGET] = 'La Danza 予約用'
        with patch.dict(os.environ, {'GLANZ_CALENDAR_ID': TARGET}):
            with self.assertRaises(transfer.TransferError): self.apply()
        self.assertTrue(all(c[0] in {'get', 'list'} for c in self.api.calls))


if __name__ == '__main__':
    unittest.main()
