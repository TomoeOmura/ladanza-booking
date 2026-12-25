import base64
import hashlib
import hmac
import json
import os
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import patch

from flask import Flask

from glanz_booking import create_blueprint, core
from glanz_booking import line_booking as line
from glanz_booking.storage import Conflict, empty_state, encode, decode

AT = datetime(2026, 12, 24, 17, 0, tzinfo=core.JST)
START = "2027-01-04T12:30:00+09:00"


class MemoryStore:
    def __init__(self):
        self.state = empty_state()
        self.etag = 0
        self.concurrent = None

    def read(self):
        return deepcopy(self.state), str(self.etag)

    def write(self, state, etag):
        if self.concurrent:
            callback, self.concurrent = self.concurrent, None
            callback(self.state)
            self.etag += 1
        if str(self.etag) != etag:
            raise Conflict()
        self.state = deepcopy(state)
        self.etag += 1


def identity(user="a", nonce="b"):
    return {"user_hash": user * 64, "nonce": nonce * 32, "display_name": "テスト表示名"}


def salon(capacity=2):
    return core.validated_slot({"menu": core.SALON, "instructor": "スタジオ主催", "starts_at": START, "capacity": capacity})


class GlanzTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.slot = salon()
        self.store.state["slots"][self.slot["id"]] = self.slot
        self.env = patch.dict(os.environ, {"GLANZ_LINE_CHANNEL_SECRET": "test-glanz-secret", "GLANZ_LINE_CHANNEL_ACCESS_TOKEN": "test-glanz-token", "GLANZ_LINE_BOOKING_ENABLED": "true", "ADMIN_TOKEN": "test-admin"})
        self.env.start()
        self.clock = patch("glanz_booking.core.now", return_value=AT)
        self.clock.start()
        self.app = Flask(__name__)
        self.app.register_blueprint(create_blueprint(self.store), url_prefix="/glanz")
        self.client = self.app.test_client()
        line._identity_cache.clear()
        line._delivered.clear()

    def tearDown(self):
        self.clock.stop()
        self.env.stop()

    def reserve(self, who=None):
        return core.reserve(self.store, self.slot, who or identity(), AT)

    def test_encoding_roundtrip_and_bounds(self):
        self.assertEqual(decode(encode(self.store.state)), self.store.state)
        with self.assertRaises(ValueError):
            decode("other data")

    def test_only_explicit_slots(self):
        self.assertEqual(core.available_slots(self.store.state, core.PRIVATE, "大村 尊", AT), [])
        with self.assertRaises(core.BookingError):
            core.reserve(self.store, {**self.slot, "starts_at": "2027-01-05T12:30:00+09:00"}, identity(), AT)

    def test_double_click_and_new_confirmation_do_not_duplicate(self):
        a = self.reserve()
        self.assertEqual(self.reserve()["id"], a["id"])
        self.assertEqual(self.reserve(identity(nonce="c"))["id"], a["id"])
        self.assertEqual(len(self.store.state["bookings"]), 1)

    def test_capacity_last_seat_race_rechecks_new_state(self):
        self.store.state["slots"][self.slot["id"]]["capacity"] = 1
        def competitor(state):
            state["bookings"]["c" * 32] = {"id": "c" * 32, "slot_id": self.slot["id"], "status": "confirmed", "user_hash": "d" * 64}
        self.store.concurrent = competitor
        with self.assertRaises(core.BookingError) as err:
            self.reserve()
        self.assertEqual(err.exception.status, 409)
        self.assertEqual(len(self.store.state["bookings"]), 1)

    def test_cancel_retry_old_confirmation_and_new_booking(self):
        a = self.reserve()
        core.cancel_booking(self.store, a["id"], AT)
        core.cancel_booking(self.store, a["id"], AT)
        self.assertEqual(self.reserve()["status"], "cancelled")
        b = self.reserve(identity(nonce="c"))
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(len(core.roster(self.store.state, self.slot["id"])), 1)

    def test_teacher_and_salon_deadlines(self):
        t = core.validated_slot({"menu": core.PRIVATE, "instructor": "大村 友恵", "starts_at": START})
        start = core.moment(START)
        self.assertFalse(core.bookable(t, start-timedelta(hours=5)))
        self.assertTrue(core.bookable(t, start-timedelta(hours=5, seconds=1)))
        t["instructor"] = "別當 純也"
        self.assertFalse(core.bookable(t, start.replace(day=3,hour=22,minute=0)))
        self.assertFalse(core.cancellable(self.slot, start.replace(day=3,hour=22,minute=0)))

    def test_other_user_name_cannot_claim_booking(self):
        first = self.reserve()
        other = self.reserve(identity(user="c"))
        self.assertNotEqual(first["id"], other["id"])
        self.assertEqual(first["name"], other["name"])

    def test_overlapping_user_reservations_blocked(self):
        self.reserve()
        slot = core.validated_slot({"menu": core.PRIVATE, "instructor": "大村 尊", "starts_at": START})
        self.store.state["slots"][slot["id"]] = slot
        with self.assertRaises(core.BookingError):
            core.reserve(self.store, slot, identity(nonce="c"), AT)

    def test_legacy_booking_uses_private_cancel_link(self):
        b = self.reserve()
        self.store.state["bookings"][b["id"]].update(source="pochico", legacy_id="test", user_hash=None)
        token = core.token_for(b, "test-glanz-secret")
        self.assertEqual(self.client.get('/glanz/api/reservations/'+token).status_code, 200)
        response = self.client.post('/glanz/api/reservations/'+token+'/cancel')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.state["bookings"][b["id"]]["status"], "cancelled")
        self.assertEqual(self.client.get('/glanz/api/reservations/'+token[:-1]+'z').status_code, 404)

    def test_other_secret_rejected_and_get_never_cancels(self):
        b = self.reserve()
        bad = core.token_for(b, "ladanza-secret")
        self.assertEqual(self.client.get('/glanz/api/reservations/'+bad).status_code, 404)
        good = core.token_for(b, "test-glanz-secret")
        self.client.get('/glanz/api/reservations/'+good)
        self.assertEqual(self.store.state["bookings"][b["id"]]["status"], "confirmed")

    def test_admin_protection_and_no_customer_data_in_availability(self):
        self.reserve()
        self.assertEqual(self.client.get('/glanz/api/admin/state').status_code, 401)
        r = self.client.get('/glanz/api/admin/state', headers={"Authorization": "Bearer test-admin"})
        self.assertEqual(r.status_code, 200)
        body = self.client.get('/glanz/api/slots', query_string={"menu":core.SALON,"instructor":"スタジオ主催"}).get_data(as_text=True)
        self.assertNotIn("テスト表示名", body)
        self.assertNotIn("user_hash", body)
        self.assertNotIn("access_nonce", body)
        self.assertEqual(r.headers['Cache-Control'], 'no-store')

    def test_no_capacity_reduction_below_existing(self):
        self.reserve()
        self.reserve(identity(user="c"))
        with self.assertRaises(core.BookingError):
            core.save_slots(self.store, [{**self.slot, "capacity":1}])
        self.assertEqual(self.store.state["slots"][self.slot["id"]]["capacity"], 2)

    def test_proxy_booking_keeps_both_seats_and_cancels_together(self):
        booking = self.reserve()
        self.store.state["bookings"][booking["id"]].update(party_size=2, source="pochico")
        self.assertEqual(core.available_slots(self.store.state, core.SALON, "スタジオ主催", AT)[0]["remaining"], 0)
        with self.assertRaises(core.BookingError):
            self.reserve(identity(user="c"))
        core.cancel_booking(self.store, booking["id"], AT)
        self.assertEqual(core.available_slots(self.store.state, core.SALON, "スタジオ主催", AT)[0]["remaining"], 2)

    def test_projection_failure_does_not_lose_confirmed_reservation(self):
        self.store.project = lambda *_: (_ for _ in ()).throw(OSError('offline'))
        b = self.reserve()
        token = core.token_for(b, 'test-glanz-secret')
        self.assertEqual(self.client.post('/glanz/api/reservations/'+token+'/cancel').status_code, 200)
        self.assertEqual(self.client.get('/glanz/api/reservations/'+token).get_json()['status'], 'cancelled')

    def test_expired_and_cross_origin_cancel_blocked(self):
        b = self.reserve()
        token = core.token_for(b, 'test-glanz-secret')
        self.assertEqual(self.client.post('/glanz/api/reservations/'+token+'/cancel', headers={'Origin':'https://example.org'}).status_code, 403)
        with patch('glanz_booking.core.now', return_value=core.moment(START)):
            self.assertEqual(self.client.post('/glanz/api/reservations/'+token+'/cancel').status_code, 409)
        self.assertEqual(self.store.state['bookings'][b['id']]['status'], 'confirmed')

    def test_calendar_store_etag_and_calendar_isolation(self):
        from glanz_booking.storage import CalendarStore
        from unittest.mock import MagicMock
        with patch.dict(os.environ, {'GLANZ_CALENDAR_ID':'glanz-calendar','GOOGLE_CALENDAR_ID':'ladanza-calendar'}), patch('glanz_booking.storage.service') as mock:
            operation = MagicMock()
            mock.return_value.events.return_value.patch.return_value = operation
            operation.headers = {}
            operation.execute.return_value = {"description": encode(self.store.state)}
            CalendarStore().write(self.store.state, 'revision-1')
            self.assertEqual(operation.headers['If-Match'], 'revision-1')
            self.assertEqual(mock.return_value.events.return_value.patch.call_args.kwargs['calendarId'], 'glanz-calendar')
        with patch.dict(os.environ, {'GLANZ_CALENDAR_ID':'same','GOOGLE_CALENDAR_ID':'same'}):
            with self.assertRaises(RuntimeError):
                CalendarStore().calendar_id()

    def test_line_menu_and_time_confirm_end_to_end(self):
        userid = 'U'+'a'*32
        botid = 'U'+'b'*32
        replies=[]
        def fake_api(path, token, payload=None):
            self.assertEqual(token, 'test-glanz-token')
            if path == '/info':return {'basicId':'@145eaybu','userId':botid}
            if path == '/profile/'+userid:return {'userId':userid,'displayName':'テスト表示名'}
            if path == '/message/reply':replies.append(payload['messages'][0]);return {}
            raise AssertionError(path)
        def webhook(event):
            body=json.dumps({'destination':botid,'events':[{'source':{'type':'user','userId':userid},'replyToken':str(len(replies)),**event}]}).encode()
            sig=base64.b64encode(hmac.new(b'test-glanz-secret',body,hashlib.sha256).digest()).decode()
            return self.client.post('/glanz/line/webhook',data=body,headers={'X-Line-Signature':sig})
        with patch.object(line,'line_api',side_effect=fake_api):
            self.assertEqual(webhook({'type':'message','message':{'type':'text','text':'[予約を希望]'}}).status_code,200)
            self.assertIn('別當 純也先生',json.dumps(replies[-1],ensure_ascii=False))
            self.assertNotIn('La Danza',json.dumps(replies[-1]))
            self.assertEqual(webhook({'type':'postback','postback':{'data':line.action('時間','confirm',m='salon',i='studio',s=START)['data']}}).status_code,200)
            carddata=replies[-1]['contents']['body']['contents']
            confirm=next(x['contents'][0]['action']['data'] for x in carddata if x.get('layout')=='horizontal')
            self.assertLessEqual(len(confirm),300)
            self.assertEqual(webhook({'type':'postback','postback':{'data':confirm}}).status_code,200)
            self.assertIn('予約が確定しました',replies[-1]['altText'])
            self.assertEqual(len(self.store.state['bookings']),1)
            self.assertEqual(webhook({'type':'postback','postback':{'data':confirm}}).status_code,200)
            self.assertEqual(len(self.store.state['bookings']),1)
            self.assertEqual(webhook({'type':'message','message':{'type':'text','text':'[予約を確認]'}}).status_code,200)
            self.assertIn('キャンセルする',json.dumps(replies[-1],ensure_ascii=False))

    def test_rich_menu_buttons_open_separate_lesson_and_salon_screens(self):
        replies = []
        bot = 'U' + 'b' * 32
        def api(path, token, payload=None):
            if path == '/info':
                return {'basicId': '@145eaybu', 'userId': bot}
            if path == '/message/reply':
                replies.append(payload['messages'][0])
                return {}
            raise AssertionError(path)
        def post(event):
            event = {'source': {'type': 'user', 'userId': 'U' + 'a' * 32},
                     'replyToken': str(len(replies)), **event}
            body = json.dumps({'destination': bot, 'events': [event]}).encode()
            signature = base64.b64encode(hmac.new(b'test-glanz-secret', body, hashlib.sha256).digest()).decode()
            response = self.client.post('/glanz/line/webhook', data=body, headers={'X-Line-Signature': signature})
            self.assertEqual(response.status_code, 200)
            return replies[-1]
        def actions(message):
            return [item['contents'][0]['action'] for item in message['contents']['body']['contents']
                    if item.get('layout') == 'horizontal']
        before = deepcopy(self.store.state)
        with patch.object(line, 'line_api', side_effect=api):
            for title in ('レッスン予約', '[レッスン予約]', '［レッスン予約］'):
                lesson = post({'type': 'message', 'message': {'type': 'text', 'text': title}})
                self.assertEqual(lesson['altText'], 'Glänz｜先生を選ぶ')
                self.assertEqual([item['label'] for item in actions(lesson)],
                                 [name + '先生' for key, name in line.TEACHER_IDS.items() if key != 'studio'])
                self.assertNotIn(core.SALON, json.dumps(lesson, ensure_ascii=False))
            teacher_dates = post({'type': 'postback', 'postback': {'data': actions(lesson)[0]['data']}})
            back = teacher_dates['contents']['footer']['contents'][0]['action']['data']
            self.assertEqual(post({'type': 'postback', 'postback': {'data': back}}), lesson)
            for title in ('サロン予約', '[サロン予約]', '［サロン予約］'):
                salon_dates = post({'type': 'message', 'message': {'type': 'text', 'text': title}})
                self.assertEqual(salon_dates['altText'], 'Glänz｜予約日程を選ぶ')
                self.assertIn(core.SALON, json.dumps(salon_dates, ensure_ascii=False))
                self.assertEqual(line.parse_action(actions(salon_dates)[0]['data']),
                                 {'a': 'times', 'm': 'salon', 'i': 'studio', 'd': START[:10]})
                self.assertNotIn('個人レッスン', json.dumps(salon_dates, ensure_ascii=False))
            legacy = post({'type': 'message', 'message': {'type': 'text', 'text': '[予約を希望]'}})
            self.assertEqual(legacy['altText'], 'Glänz｜ご予約先を選ぶ')
            self.assertEqual(len(actions(legacy)), 6)
        self.assertEqual(self.store.state, before)

    def test_invalid_webhook_does_not_mutate(self):
        r=self.client.post('/glanz/line/webhook',json={'events':[]},headers={'X-Line-Signature':'invalid'})
        self.assertEqual(r.status_code,403)
        self.assertEqual(self.store.state['bookings'],{})

    def test_import_disabled_after_launch(self):
        r=self.client.post('/glanz/api/admin/import',json={},headers={'Authorization':'Bearer test-admin'})
        self.assertEqual(r.status_code,409)

    def test_prelaunch_connection_probe_reports_mode_without_booking(self):
        replies=[]
        bot='U'+'b'*32
        def api(path, token, payload=None):
            if path=='/info': return {'basicId':'@145eaybu','userId':bot}
            if path=='/message/reply': replies.append(payload); return {}
            raise AssertionError(path)
        def post(text, mode='active', destination=bot):
            event={'type':'message','mode':mode,'source':{'type':'user','userId':'U'+'a'*32},'message':{'type':'text','text':text}}
            if mode!='standby': event['replyToken']=text
            body=json.dumps({'destination':destination,'events':[event]}).encode()
            signature=base64.b64encode(hmac.new(b'test-glanz-secret',body,hashlib.sha256).digest()).decode()
            return self.client.post('/glanz/line/webhook',data=body,headers={'X-Line-Signature':signature})
        with patch.dict(os.environ,{'GLANZ_LINE_BOOKING_ENABLED':'false'}),patch.object(line,'line_api',side_effect=api):
            self.assertEqual(post('グランツ接続確認').status_code,200)
            self.assertEqual(len(replies),1)
            post('[予約を希望]')
            self.assertEqual(len(replies),1)
            self.assertEqual(self.store.state['bookings'],{})
            self.assertEqual(post('グランツ接続確認','standby').status_code,200)
            status=self.client.get('/glanz/api/admin/line-booking/status',headers={'Authorization':'Bearer test-admin'}).get_json()
            self.assertEqual(status['last_webhook']['mode'],'standby')
            self.assertFalse(status['last_webhook']['can_reply'])
            self.assertEqual(set(status['last_webhook']),{'received_at','mode','can_reply'})
            self.assertEqual(post('グランツ接続確認',destination='U'+'c'*32).status_code,403)
            self.assertEqual(len(replies),1)


if __name__ == '__main__':
    unittest.main()
