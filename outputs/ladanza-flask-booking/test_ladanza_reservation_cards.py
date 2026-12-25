import base64
import hashlib
import hmac
import json
import os
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from googleapiclient.errors import HttpError
from httplib2 import Response
import google_calendar
import line_booking as line
import main
import test_main as fixtures

USER = 'U' + 'a' * 32
OTHER = 'U' + 'c' * 32
BOT = 'U' + 'b' * 32


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def target(message, label):
    return next(item['data'] for item in walk(message)
                if item.get('type') == 'postback' and item.get('label') == label)


class LaDanzaReservationCardsTests(unittest.TestCase):
    _save_settings = fixtures.BookingApiTests._save_settings
    _list_events = fixtures.BookingApiTests._list_events
    _find_booking = fixtures.BookingApiTests._find_booking
    _find_bookings_by_phone_hash = fixtures.BookingApiTests._find_bookings_by_phone_hash
    _create_event = fixtures.BookingApiTests._create_event
    _update_contact = fixtures.BookingApiTests._update_contact
    _cancel_event = fixtures.BookingApiTests._cancel_event
    _future_start = fixtures.BookingApiTests._future_start
    _payload = fixtures.BookingApiTests._payload
    _line_booking = fixtures.BookingApiTests._line_booking
    tearDown = fixtures.BookingApiTests.tearDown

    def setUp(self):
        fixtures.BookingApiTests.setUp(self)
        patch.dict(os.environ, {'LINE_CHANNEL_SECRET': 'test-reservation-secret',
                                'LINE_CHANNEL_ACCESS_TOKEN': 'test-reservation-token',
                                'LINE_BOOKING_ENABLED': 'true'}).start()
        line._delivered.clear()
        line._identity_cache.clear()
        self.sequence = 0
        # Deliberately return mixed events to verify the application also checks ownership.
        self.lookup = patch.object(main, 'find_bookings_by_line_user_hash',
                                   side_effect=lambda *_: deepcopy(list(self.events.values()))).start()

    def booking(self, index=1, *, user=USER, party_size=1, menu='サロン', instructor=main.GROUP_INSTRUCTOR):
        start = main.parse_start(self._future_start(16)) + timedelta(days=index - 1)
        event = {'id': '1d' + f'{index:040x}', 'etag': 'revision-' + str(index),
                 'summary': 'La Danza｜' + menu + '｜テストのお客様',
                 'description': 'お名前: テストのお客様\n電話: 00012345678\nスタッフメモ: 非公開メモ',
                 'start': {'dateTime': start.isoformat()}, 'end': {'dateTime': (start + timedelta(minutes=30)).isoformat()},
                 'extendedProperties': {'private': {
                     'source': 'ladanza-booking', 'status': 'confirmed', 'menu': menu, 'instructor': instructor,
                     'starts_at': start.isoformat(), 'booking_kind': 'group' if instructor == main.GROUP_INSTRUCTOR else 'private',
                     'party_size': str(party_size), 'duration': '30', 'capacity': '10',
                     'line_user_hash': line.signed_value('line-user-v1', user), 'line_nonce': '1' * 32,
                     'booking_id': 'LD-' + f'{index:08X}', 'token_hash': 'private-token-hash',
                 }}}
        self.events[event['id']] = event
        return event

    def message(self, value='予約確認', *, user=USER, source_type='user', mode=None):
        replies = []
        def api(path, token, payload=None):
            self.assertEqual(token, 'test-reservation-token')
            if path == '/info':
                return {'basicId': line.EXPECTED_ACCOUNT, 'userId': BOT}
            if path == '/message/reply':
                replies.append(payload['messages'][0])
                return {}
            raise AssertionError('Reservation lookup must not request a profile: ' + path)
        event = ({'type': 'postback', 'postback': {'data': value}} if value.startswith(line.PREFIX)
                 else {'type': 'message', 'message': {'type': 'text', 'text': value}})
        self.sequence += 1
        event.update(source={'type': source_type, 'userId': user}, replyToken='reply-' + str(self.sequence))
        if mode:
            event['mode'] = mode
        body = json.dumps({'destination': BOT, 'events': [event]}).encode()
        signature = base64.b64encode(hmac.new(b'test-reservation-secret', body, hashlib.sha256).digest()).decode()
        with patch.object(line, 'line_api', side_effect=api):
            response = self.client.post('/line/webhook', data=body, headers={'X-Line-Signature': signature})
        self.assertEqual(response.status_code, 200)
        return replies[0] if replies else None

    def test_reference_layout_and_only_owned_future_reservations(self):
        first = self.booking(party_size=2)
        self.booking(2, menu='個人レッスン 30分', instructor='大村 友恵')
        foreign = self.booking(3, user=OTHER)
        foreign['extendedProperties']['private']['menu'] = '他人の予約'
        cancelled = self.booking(4)
        cancelled['extendedProperties']['private']['status'] = 'cancelled'
        past = self.booking(5)
        past['start']['dateTime'] = (datetime.now(main.JST) - timedelta(days=1)).isoformat()
        web = self.booking(6)
        web['extendedProperties']['private'].pop('line_user_hash')
        reply = self.message('[予約を確認]')
        self.assertEqual(reply['contents']['type'], 'carousel')
        self.assertEqual(len(reply['contents']['contents']), 2)
        rendered = json.dumps(reply, ensure_ascii=False)
        for text in ['予約中 1件目', '予約中 2件目', 'サロン', '大村 友恵先生', '2名', '#D64550', 'La Danza｜ラダンツァ']:
            self.assertIn(text, rendered)
        for hidden in ['他人の予約', USER, '00012345678', 'private-token-hash', '非公開メモ', 'line_user_hash']:
            self.assertNotIn(hidden, rendered)
        self.assertTrue(all(item['type'] == 'postback' for item in walk(reply) if item.get('type') in {'uri', 'postback'}))
        self.assertEqual(line.parse_action(target(reply, 'キャンセルする'))['e'], first['id'])

    def test_keyword_aliases_and_ignore_group_standby(self):
        self.booking()
        for keyword in ['予約確認', '予約を確認', '［予約を確認］', '【予約確認】', '予約 確認', '予約確認・キャンセル']:
            self.assertIn('予約を確認', self.message(keyword)['altText'])
        calls = self.lookup.call_count
        self.assertIsNone(self.message(source_type='group'))
        self.assertIsNone(self.message(mode='standby'))
        self.assertEqual(self.lookup.call_count, calls)

    def test_cancellation_requires_confirmation_ownership_and_is_replay_safe(self):
        booking = self.booking(party_size=3)
        show = target(self.message(), 'キャンセルする')
        self.assertNotIn('キャンセルを確定', json.dumps(self.message(show, user=OTHER), ensure_ascii=False))
        preview = self.message(show)
        self.assertEqual(main.event_private(booking)['status'], 'confirmed')
        confirm = target(preview, 'キャンセルを確定')
        self.assertLessEqual(len(confirm), 300)
        self.assertIn('3名', json.dumps(preview, ensure_ascii=False))
        self.message(confirm, user=OTHER)
        self.assertEqual(main.event_private(booking)['status'], 'confirmed')
        with patch.object(main, 'cancel_booking_event', wraps=self._cancel_event) as cancel:
            self.assertIn('キャンセルしました', self.message(confirm)['altText'])
            self.assertIn('キャンセル済みです', self.message(confirm)['altText'])
            self.assertEqual(cancel.call_count, 1)
        self.assertIn('今後の予約はありません', self.message()['altText'])
        self.assertEqual(len(self.events), 1)

    def test_cancel_restores_capacity_and_preserves_original_web_link(self):
        with patch.object(main, 'send_line_admin_notification'):
            response = self._line_booking(menu='サロン', instructor=main.GROUP_INSTRUCTOR,
                                          start=self._future_start(16), user_hash=line.signed_value('line-user-v1', USER))
        self.assertEqual(response.status_code, 201)
        created = response.json
        self.events[created['id']]['extendedProperties']['private']['party_size'] = '3'
        def remaining():
            slots = self.client.get('/api/slots?menu=サロン&instructor=スタジオ主催&days=31').json
            return next(s['remaining'] for s in slots if s['starts_at'] == self._future_start(16))
        self.assertEqual(remaining(), 7)
        confirm = target(self.message(target(self.message(), 'キャンセルする')), 'キャンセルを確定')
        self.assertIn('キャンセルしました', self.message(confirm)['altText'])
        self.assertEqual(remaining(), 10)
        token = parse_qs(urlparse(created['reservation_url']).query)['token'][0]
        self.assertEqual(self.client.get('/api/reservations/' + token).json['status'], 'cancelled')

    def test_stale_confirmation_does_not_cancel_staff_edit(self):
        booking = self.booking()
        confirm = target(self.message(target(self.message(), 'キャンセルする')), 'キャンセルを確定')
        booking['etag'] = 'changed-by-staff'
        text = json.dumps(self.message(confirm), ensure_ascii=False)
        self.assertIn('予約内容が変更されています', text)
        self.assertEqual(main.event_private(booking)['status'], 'confirmed')

    def test_remote_conflict_and_uncertain_result_never_claim_success(self):
        booking = self.booking()
        confirm = target(self.message(target(self.message(), 'キャンセルする')), 'キャンセルを確定')
        for failure in [HttpError(Response({'status': '412'}), b'{}'), RuntimeError('network failed')]:
            with patch.object(main, 'cancel_booking_event', side_effect=failure):
                reply = self.message(confirm)
            self.assertNotIn('キャンセルしました', reply['altText'])
            self.assertEqual(main.event_private(booking)['status'], 'confirmed')

    def test_current_time_is_checked_even_for_old_cards(self):
        booking = self.booking()
        show = target(self.message(), 'キャンセルする')
        confirm = target(self.message(show), 'キャンセルを確定')
        booking['start']['dateTime'] = (datetime.now(main.JST) - timedelta(minutes=1)).isoformat()
        self.assertIn('開始時刻', json.dumps(self.message(confirm), ensure_ascii=False))
        self.assertIn('開始時刻', json.dumps(self.message(show), ensure_ascii=False))
        self.assertEqual(main.event_private(booking)['status'], 'confirmed')

    def test_pagination_all_twenty_three_bookings_are_reachable(self):
        for index in range(1, 24):
            self.booking(index)
        reply = self.message()
        found = []
        for page in range(3):
            self.assertLessEqual(len(reply['contents']['contents']), 12)
            self.assertLess(len(json.dumps(reply).encode()), 50_000)
            found.extend(line.parse_action(item['data'])['e'] for item in walk(reply)
                         if item.get('type') == 'postback' and item.get('label') == 'キャンセルする')
            if page < 2:
                reply = self.message(target(reply, '次の予約を見る'))
        self.assertEqual(len(set(found)), 23)
        self.assertIn('予約中 23件目', json.dumps(reply, ensure_ascii=False))
        self.assertIn('前の予約を見る', json.dumps(reply, ensure_ascii=False))

    def test_calendar_failure_is_not_reported_as_no_bookings(self):
        with patch.object(main, 'find_bookings_by_line_user_hash', side_effect=RuntimeError('offline')):
            reply = self.message()
        self.assertNotIn('今後の予約はありません', reply['altText'])
        self.assertIn('確認できません', json.dumps(reply, ensure_ascii=False))

    def test_website_reservations_are_not_claimed_by_same_display_name(self):
        booking = self.booking()
        booking['extendedProperties']['private'].pop('line_user_hash')
        reply = self.message()
        self.assertIn('このLINEで取った', json.dumps(reply, ensure_ascii=False))
        self.assertIn('/reservation-lookup?', json.dumps(reply))
        self.assertNotIn('キャンセルする', json.dumps(reply, ensure_ascii=False))

    def test_moved_booking_uses_latest_event_date_and_menu(self):
        booking = self.booking()
        changed = main.parse_start(booking['start']['dateTime']) + timedelta(days=10)
        booking['start']['dateTime'] = changed.isoformat()
        booking['extendedProperties']['private']['menu'] = 'チャーター 30分'
        reply = self.message()
        rendered = json.dumps(reply, ensure_ascii=False)
        self.assertIn(f'{changed.year}年{changed.month}月{changed.day}日', rendered)
        self.assertIn('チャーター', rendered)

    def test_google_query_paginates_and_filters_source_and_user(self):
        own = self.booking()
        other = self.booking(2, user=OTHER)
        wrong_source = deepcopy(own)
        wrong_source['extendedProperties']['private']['source'] = 'glanz-booking'
        api = MagicMock()
        api.events.return_value.list.return_value.execute.side_effect = [
            {'items': [other, wrong_source], 'nextPageToken': 'next'}, {'items': [own]}]
        user_hash = line.signed_value('line-user-v1', USER)
        with patch.object(google_calendar, 'service', return_value=api):
            result = google_calendar.find_bookings_by_line_user_hash('ladanza-calendar', user_hash)
        self.assertEqual(result, [own])
        calls = api.events.return_value.list.call_args_list
        self.assertEqual(calls[1].kwargs['pageToken'], 'next')
        for call in calls:
            self.assertEqual(call.kwargs['calendarId'], 'ladanza-calendar')
            self.assertEqual(call.kwargs['privateExtendedProperty'], 'line_user_hash=' + user_hash)
            self.assertIn('timeMin', call.kwargs)


if __name__ == '__main__':
    unittest.main()
