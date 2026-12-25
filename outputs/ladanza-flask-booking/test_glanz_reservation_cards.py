import base64
import hashlib
import hmac
import json
import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from glanz_booking import core
from glanz_booking import line_booking as line
import test_glanz_booking as fixtures

AT = fixtures.AT

USER = 'U' + 'a' * 32
OTHER = 'U' + 'c' * 32
BOT = 'U' + 'b' * 32


def actions(value):
    if isinstance(value, dict):
        if value.get('type') in {'postback', 'uri'} and 'label' in value:
            yield value
        for child in value.values():
            yield from actions(child)
    elif isinstance(value, list):
        for child in value:
            yield from actions(child)


class ReservationCardsTests(unittest.TestCase):
    tearDown = fixtures.GlanzTests.tearDown

    def booking(self, day=4, *, user=USER, legacy=False, name='テスト表示名', party_size=1):
        slot = core.validated_slot({'menu': core.SALON, 'instructor': 'スタジオ主催',
                                   'starts_at': f'2027-01-{day:02d}T12:30:00+09:00', 'capacity': 20})
        self.store.state['slots'][slot['id']] = slot
        value = core.reserve(self.store, slot, {'user_hash': line.signed_value('line-user-v1', user),
                                             'nonce': f'{day:032x}', 'display_name': name}, AT)
        booking = self.store.state['bookings'][value['id']]
        booking['party_size'] = party_size
        if legacy:
            booking.update(source='pochico', legacy_user_id='L'+user+'-'+BOT, legacy_id='original-'+str(day))
            booking.pop('user_hash')
        return booking

    def message(self, value, user=USER):
        replies = []
        def api(path, token, payload=None):
            self.assertEqual(token, 'test-glanz-token')
            if path == '/info':
                return {'basicId': '@145eaybu', 'userId': BOT}
            if path == '/message/reply':
                replies.append(payload['messages'][0])
                return {}
            raise AssertionError('Reservation lookup must not require an extra profile request: '+path)
        event = ({'type': 'postback', 'postback': {'data': value}}
                 if value.startswith(line.PREFIX) else {'type': 'message', 'message': {'type': 'text', 'text': value}})
        event.update(source={'type': 'user', 'userId': user}, replyToken='test-'+str(self.sequence))
        self.sequence += 1
        body = json.dumps({'destination': BOT, 'events': [event]}).encode()
        signature = base64.b64encode(hmac.new(b'test-glanz-secret', body, hashlib.sha256).digest()).decode()
        with patch.object(line, 'line_api', side_effect=api):
            result = self.client.post('/glanz/line/webhook', data=body, headers={'X-Line-Signature': signature})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(replies), 1)
        return replies[0]

    def setUp(self):
        fixtures.GlanzTests.setUp(self)
        self.sequence = 0

    def test_cards_match_reference_and_include_proxy_party_size(self):
        first = self.booking(name='テストA・テストB', party_size=2)
        first['source'] = 'pochico'
        self.booking(day=5)
        reply = self.message('[予約を確認]')
        self.assertEqual(reply['contents']['type'], 'carousel')
        self.assertEqual(len(reply['contents']['contents']), 2)
        rendered = json.dumps(reply, ensure_ascii=False)
        for expected in ['予約中 1件目', '予約中 2件目', '2027年1月4日（月）12:30', 'サロンドグランツ', '2名', '#EF5357']:
            self.assertIn(expected, rendered)
        self.assertNotIn('予約確認・キャンセル', rendered)
        self.assertTrue(all(a['type'] == 'postback' for a in actions(reply)))

    def test_cancel_needs_confirmation_is_owner_bound_and_replay_safe(self):
        booking = self.booking(party_size=2)
        show = next(actions(self.message('予約確認')))['data']
        self.message(show, user=OTHER)
        self.assertEqual(self.store.state['bookings'][booking['id']]['status'], 'confirmed')
        preview = self.message(show)
        self.assertIn('2名分', json.dumps(preview, ensure_ascii=False))
        self.assertEqual(self.store.state['bookings'][booking['id']]['status'], 'confirmed')
        confirm = next(a['data'] for a in actions(preview) if a['label'] == 'キャンセルを確定')
        self.message(confirm, user=OTHER)
        self.assertEqual(self.store.state['bookings'][booking['id']]['status'], 'confirmed')
        reply = self.message(confirm)
        self.assertIn('キャンセルしました', reply['altText'])
        self.assertEqual(core.occupied(self.store.state, booking['slot_id']), 0)
        self.assertIn('キャンセル済み', self.message(confirm)['altText'])
        self.assertEqual(len(self.store.state['bookings']), 1)

    def test_stale_cancel_button_respects_deadline(self):
        booking = self.booking()
        show = next(actions(self.message('予約確認')))['data']
        confirm = next(a['data'] for a in actions(self.message(show)) if a['label'] == 'キャンセルを確定')
        with patch('glanz_booking.core.now', return_value=core.moment('2027-01-03T22:00:00+09:00')):
            reply = self.message('予約確認')
            self.assertEqual(list(actions(reply)), [])
            self.assertIn('期限', json.dumps(self.message(confirm), ensure_ascii=False))
        self.assertEqual(self.store.state['bookings'][booking['id']]['status'], 'confirmed')

    def test_pagination_keeps_all_reservations_reachable(self):
        for day in range(4, 17):
            self.booking(day)
        first = self.message('予約確認')
        self.assertEqual(len(first['contents']['contents']), 11)
        next_page = next(a['data'] for a in actions(first) if a['label'] == '次の予約を見る')
        second = self.message(next_page)
        text = json.dumps(second, ensure_ascii=False)
        self.assertIn('予約中 11件目', text)
        self.assertIn('予約中 13件目', text)
        self.assertNotIn('予約中 1件目', text)
        self.assertTrue(any(a['label'] == '前の予約を見る' for a in actions(second)))

    def test_private_claim_links_only_that_booking_and_never_reassigns(self):
        booking = self.booking(legacy=True)
        other_booking = self.booking(5, legacy=True)
        token = core.token_for(booking, 'test-glanz-secret')
        preview = self.message('[予約の引き継ぎ] '+token)
        self.assertNotIn('user_hash', self.store.state['bookings'][booking['id']])
        confirm = next(actions(preview))['data']
        self.assertLessEqual(len(confirm), 300)
        self.message(confirm, user=OTHER)
        self.assertNotIn('user_hash', self.store.state['bookings'][booking['id']])
        self.assertIn('予約中 1件目', json.dumps(self.message(confirm), ensure_ascii=False))
        self.assertNotIn('user_hash', self.store.state['bookings'][other_booking['id']])
        self.message('[予約の引き継ぎ] '+token, user=OTHER)
        self.assertEqual(self.store.state['bookings'][booking['id']]['user_hash'], line.signed_value('line-user-v1', USER))

    def test_legacy_profile_verification_uses_exact_ids_and_bot_scope(self):
        good = self.booking(legacy=True)
        wrong_bot = self.booking(5, legacy=True)
        wrong_bot['legacy_user_id'] = 'L'+USER+'-'+'U'+'d'*32
        unavailable = self.booking(6, legacy=True, user=OTHER)
        reversed_id = self.booking(7, legacy=True)
        reversed_id['legacy_user_id'] = 'L'+BOT+'-'+USER
        checked = []
        def api(path, token, payload=None):
            checked.append(path)
            if path == '/info': return {'basicId': '@145eaybu', 'userId': BOT}
            if path == '/profile/'+USER: return {'userId': USER, 'displayName': '名前が変更されてもIDで照合'}
            if path == '/profile/'+OTHER: raise OSError('profile unavailable')
            raise AssertionError(path)
        self.assertEqual(self.client.post('/glanz/api/admin/link-legacy', json={}).status_code, 401)
        with patch.object(line, 'line_api', side_effect=api):
            result = self.client.post('/glanz/api/admin/link-legacy', json={'offset': 0}, headers={'Authorization': 'Bearer test-admin'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()['bookings_linked'], 1)
        self.assertEqual(result.get_json()['bookings_unlinked'], 3)
        self.assertEqual(self.store.state['bookings'][good['id']]['name'], 'テスト表示名')
        self.assertEqual(sorted(path for path in checked if path.startswith('/profile/')), ['/profile/'+USER, '/profile/'+OTHER])
        for booking in (wrong_bot, unavailable, reversed_id):
            self.assertNotIn('user_hash', self.store.state['bookings'][booking['id']])

    def test_cancel_rechecks_owner_after_concurrent_state_change(self):
        booking = self.booking()
        owner = line.signed_value('line-user-v1', USER)
        def change_owner(state):
            state['bookings'][booking['id']]['user_hash'] = line.signed_value('line-user-v1', OTHER)
        self.store.concurrent = change_owner
        with self.assertRaises(core.BookingError):
            core.cancel_booking(self.store, booking['id'], AT, user_hash=owner)
        self.assertEqual(self.store.state['bookings'][booking['id']]['status'], 'confirmed')

    def test_final_import_preserves_verified_identity_and_private_link(self):
        booking = self.booking(legacy=True)
        self.store.state['migration'] = {'source': 'pochico'}
        imported = deepcopy(self.store.state)
        booking['legacy_calendar_event_id'] = 'verified-original-calendar-event'
        token = core.token_for(booking, 'test-glanz-secret')
        core.claim_booking(self.store, token, 'test-glanz-secret', line.signed_value('line-user-v1', USER))
        with patch.dict(os.environ, {'GLANZ_LINE_BOOKING_ENABLED': 'false'}):
            response = self.client.post('/glanz/api/admin/import', json=imported, headers={'Authorization': 'Bearer test-admin'})
        self.assertEqual(response.status_code, 200)
        current = self.store.state['bookings'][booking['id']]
        self.assertEqual(current['user_hash'], line.signed_value('line-user-v1', USER))
        self.assertEqual(core.token_for(current, 'test-glanz-secret'), token)
        self.assertEqual(current['legacy_calendar_event_id'], 'verified-original-calendar-event')


if __name__ == '__main__':
    unittest.main()

