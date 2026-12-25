import json
import os
import unittest
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from googleapiclient.errors import HttpError
from httplib2 import Response
import main
import google_calendar
import ladanza_desk as desk
import ladanza_staff as staff
import test_main as booking_fixtures


class MemoryAccounts:
    def __init__(self):
        self.state = {'staff_accounts': {}}
        self.version = 0
    def read(self):
        return deepcopy(self.state), str(self.version)
    def write(self, state, version):
        if version != str(self.version):
            raise staff.Conflict
        self.state = deepcopy(state)
        self.version += 1


class DeskApiTests(unittest.TestCase):
    _save_settings = booking_fixtures.BookingApiTests._save_settings
    _list_events = booking_fixtures.BookingApiTests._list_events
    _find_booking = booking_fixtures.BookingApiTests._find_booking
    _find_bookings_by_phone_hash = booking_fixtures.BookingApiTests._find_bookings_by_phone_hash
    _update_contact = booking_fixtures.BookingApiTests._update_contact
    _cancel_event = booking_fixtures.BookingApiTests._cancel_event
    _future_start = booking_fixtures.BookingApiTests._future_start
    _payload = booking_fixtures.BookingApiTests._payload

    def _create_event(self, calendar, start, end, booking, event_id=None):
        result = booking_fixtures.BookingApiTests._create_event(self, calendar, start, end, booking, event_id)
        result['summary'] = 'La Danza｜' + booking['menu'] + '｜' + booking['name']
        result['description'] += '\nお名前: ' + booking['name']
        if booking.get('source') == 'staff':
            result['extendedProperties']['private'].update(party_size=str(booking['party_size']), staff_name=booking['staff_name'], staff_id=booking['staff_id'], desk_request_hash=booking['desk_request_hash'])
            if booking.get('staff_memo'):
                result['description'] += desk.MEMO_MARKER + booking['staff_memo']
        self.events[event_id] = deepcopy(result)
        return result

    def setUp(self):
        booking_fixtures.BookingApiTests.setUp(self)
        self.memory = MemoryAccounts()
        self.patch_store = patch.object(staff, 'store', self.memory)
        self.patch_store.start()
        staff._attempts.clear()
        self.calendar = MagicMock()
        self.calendar.events.return_value.patch.side_effect = self._patch_operation
        self.patch_client = patch.object(google_calendar, 'service', return_value=self.calendar)
        self.patch_client.start()
        self.owner = {'X-Admin-Token': os.environ['ADMIN_TOKEN']}
        self.start = self._future_start(16)
        self.day = self.start[:10]
        self.url = '/api/admin/desk?from=' + self.day + '&to=' + self.day
        self.count = 0
        self.force_conflict = False

    def tearDown(self):
        booking_fixtures.BookingApiTests.tearDown(self)

    def _patch_operation(self, **kwargs):
        operation = MagicMock()
        operation.headers = {}
        def execute():
            stored = self.events[kwargs['eventId']]
            if self.force_conflict or operation.headers.get('If-Match') != stored['etag']:
                raise HttpError(Response({'status': '412'}), b'{}')
            self.assertEqual(kwargs['sendUpdates'], 'none')
            stored.update(deepcopy(kwargs['body']))
            stored['etag'] += '-updated'
            return deepcopy(stored)
        operation.execute.side_effect = execute
        return operation

    def account(self, name='テスト スタッフ', username='staff-test'):
        response = self.client.post('/api/admin/staff', headers=self.owner, json={'name': name, 'username': username, 'password': 'test-password-for-fixture', 'role': 'owner', 'enabled': True})
        self.assertEqual(response.status_code, 200, response.get_json())
        a = response.get_json()
        login = self.client.post('/api/admin/login', json={'username': username, 'password': 'test-password-for-fixture'})
        self.assertEqual(login.status_code, 200, login.get_json())
        return a, {'X-Admin-Token': login.get_json()['token']}

    def payload(self, **changes):
        self.count += 1
        result = {'resource': '大村 尊', 'menu': '個人レッスン 30分', 'starts_at': self.start, 'name': '受付 テスト', 'party_size': 1, 'memo': 'テストのメモ\n2行目', 'request_id': f'{self.count:032x}'}
        result.update(changes)
        return result

    def create(self, payload=None, headers=None):
        r = self.client.post('/api/admin/desk/bookings', headers=headers or self.owner, json=payload or self.payload())
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()['booking']

    def test_bulk_calendar_preview_history_preserves_bookings_and_stopped_slots(self):
        day = (datetime.now(main.JST).date() + timedelta(days=70)).isoformat()
        self.saved_settings['instructor_slots']['大村 尊'] = {str(i): [] for i in range(7)}
        self.saved_settings['date_overrides']['大村 尊'][day] = ['16:00', '16:30']
        main._settings_cache = None
        booking = self.create(self.payload(starts_at=day+'T16:00:00+09:00'))
        initial = deepcopy(self.events)
        weekday = str(datetime.fromisoformat(day).weekday())
        plan = {'instructor': '大村 尊', 'from': day, 'to': day, 'excluded_dates': [],
                'weekdays': {weekday: [{'time': '16:00', 'capacity': 1}, {'time': '17:00', 'capacity': 1}]}}
        before = deepcopy(self.saved_settings)
        preview = self.client.post('/api/admin/bulk-lessons/preview', headers=self.owner, json=plan)
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual((preview.json['created'], preview.json['existing']), (1, 1))
        self.assertEqual(self.saved_settings, before)
        saved = self.client.post('/api/admin/bulk-lessons', headers=self.owner, json={**plan, 'revision': preview.json['revision']})
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(self.events, initial)
        history = self.client.get('/api/admin/bulk-lessons/history', headers=self.owner).json['history']
        self.assertEqual(history[0]['configuration'], {**plan, 'weekdays': {str(i): plan['weekdays'].get(str(i), []) for i in range(7)}})
        self.assertIn('17:00', main.schedule_labels(datetime.fromisoformat(day).date(), main.get_settings(), '大村 尊'))
        stale = self.client.post('/api/admin/bulk-lessons', headers=self.owner, json={**plan, 'revision': preview.json['revision']})
        self.assertEqual(stale.status_code, 409)
        state = self.client.get('/api/admin/desk?from='+day+'&to='+day, headers=self.owner).json
        stopped = self.client.post('/api/admin/desk/slots', headers=self.owner, json={'revision': state['settings_revision'], 'slots': [{'resource':'大村 尊','starts_at':day+'T17:00:00+09:00','duration':30,'capacity':1,'enabled':False}]})
        self.assertEqual(stopped.status_code, 200, stopped.json)
        review = self.client.post('/api/admin/bulk-lessons/preview', headers=self.owner, json=plan).json
        self.assertEqual((review['created'], review['existing']), (0, 2))
        repeated = self.client.post('/api/admin/bulk-lessons', headers=self.owner, json={**plan, 'revision': review['revision']})
        self.assertEqual(repeated.status_code, 200)
        self.assertNotIn('17:00', main.schedule_labels(datetime.fromisoformat(day).date(), main.get_settings(), '大村 尊'))
        self.assertEqual(self.events, initial)
        self.assertEqual(self.client.post('/api/admin/bulk-lessons/preview', json=plan).status_code, 401)
        self.assertEqual(self.client.post('/api/admin/bulk-lessons/preview', headers=self.owner, json={**plan,'instructor':'村松 樹'}).status_code, 400)

    def test_slot_group_duration_capacity_and_toggle_share_booking_rules(self):
        day = (datetime.now(main.JST).date() + timedelta(days=10)).isoformat()
        # Avoid special published and year-end dates for a new standalone salon.
        while datetime.fromisoformat(day).date() in main.CLOSED_DATES or datetime.fromisoformat(day).date() in main.PUBLISHED['サロン']:
            day = (datetime.fromisoformat(day).date()+timedelta(days=1)).isoformat()
        settings = self.client.get('/api/admin/settings',headers=self.owner).json
        slot={'resource':'サロン','starts_at':day+'T12:30:00+09:00','duration':120,'capacity':12,'enabled':True,'fee':'3,300円','note':'テスト'}
        added=self.client.post('/api/admin/desk/slots',headers=self.owner,json={'revision':settings['revision'],'slots':[slot]})
        self.assertEqual(added.status_code,200,added.json)
        choices=self.client.get('/api/admin/desk/choices?resource=サロン&menu=サロン&date='+day,headers=self.owner).json
        option=next(r for r in choices['slots'] if r['starts_at']==slot['starts_at'])
        self.assertEqual((option['duration'],option['remaining']),(120,12))
        self.assertNotIn('12:30',main.schedule_labels(datetime.fromisoformat(day).date(),main.get_settings(),'大村 友恵'))
        booking=self.create(self.payload(resource='サロン',menu='サロン',starts_at=slot['starts_at'],party_size=3))
        events=deepcopy(self.events)
        too_small=self.client.post('/api/admin/desk/slots',headers=self.owner,json={'revision':added.json['revision'],'slots':[{**slot,'capacity':2}]})
        self.assertEqual(too_small.status_code,409)
        stop=self.client.post('/api/admin/desk/slots',headers=self.owner,json={'revision':added.json['revision'],'slots':[{**slot,'enabled':False}]})
        self.assertEqual(stop.status_code,200,stop.json)
        state=self.client.get('/api/admin/desk?from='+day+'&to='+day,headers=self.owner).json
        row=next(r for r in state['rows'] if r['resource']=='サロン' and r['starts_at']==slot['starts_at'])
        self.assertEqual((row['state'],row['booked'],row['capacity']),('stopped',3,12))
        self.assertEqual(self.events,events)
        reopened=self.client.post('/api/admin/desk/slots',headers=self.owner,json={'revision':stop.json['revision'],'slots':[slot]})
        self.assertEqual(reopened.status_code,200,reopened.json)
        self.assertEqual(self.events,events)
        options=self.client.get('/api/admin/desk/choices?resource=サロン&menu=サロン&date='+day,headers=self.owner).json['slots']
        self.assertEqual(next(s for s in options if s['starts_at']==slot['starts_at'])['remaining'],9)

    def test_bulk_rejects_duplicate_times_excluded_dates_and_preserves_day_off(self):
        day=(datetime.now(main.JST).date()+timedelta(days=75)).isoformat()
        weekday=str(datetime.fromisoformat(day).weekday())
        plan={'instructor':'廣瀬 裕貴','from':day,'to':day,'excluded_dates':[],'weekdays':{weekday:[{'time':'16:00','capacity':1}]}}
        self.saved_settings['date_overrides']['廣瀬 裕貴'][day]=[]
        main._settings_cache=None
        self.assertEqual(self.client.post('/api/admin/bulk-lessons/preview',headers=self.owner,json=plan).status_code,400)
        del self.saved_settings['date_overrides']['廣瀬 裕貴'][day];main._settings_cache=None
        for bad in [{**plan,'excluded_dates':['1900-01-01']},{**plan,'weekdays':{weekday:[{'time':'16:00','capacity':1}]*2}},{**plan,'weekdays':{weekday:[{'time':'09:00','capacity':1}]}}]:
            self.assertEqual(self.client.post('/api/admin/bulk-lessons/preview',headers=self.owner,json=bad).status_code,400)


    def test_accounts_separate_all_resources_revocation_and_no_hash_leak(self):
        a, headers = self.account()
        self.assertEqual(a['role'], 'reception')
        self.assertNotIn('password', json.dumps(a))
        settings = self.client.get('/api/admin/settings', headers=headers)
        self.assertEqual(settings.status_code, 200)
        self.assertEqual(set(settings.json['instructor_slots']), set(main.SCHEDULE_RESOURCES))
        self.assertNotIn('staff_accounts', settings.json)
        self.assertIn('no-store', settings.headers['Cache-Control'])
        self.assertEqual(self.client.get('/api/admin/staff', headers=headers).status_code, 403)
        for instructor in main.PRIVATE_INSTRUCTORS:
            booking = self.create(self.payload(resource=instructor), headers)
            self.assertEqual(booking['instructor'], instructor)
        state = self.client.get(self.url, headers=headers)
        self.assertEqual(state.status_code, 200)
        self.assertEqual(len(state.json['bookings']), 3)
        for key in ['token_hash', 'phone_hash', 'line_user_hash', 'password_hash']:
            self.assertNotIn(key, json.dumps(state.json))
        disabled = self.client.post('/api/admin/staff/' + a['id'], headers=self.owner, json={'username': a['username'], 'name': a['name'], 'enabled': False, 'expected_version': a['version']})
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.client.get(self.url, headers=headers).status_code, 401)
        self.assertEqual(self.client.get(self.url, headers={'X-Admin-Token': 'staff.not-a-ladanza-session'}).status_code, 401)

    def test_login_password_changes_duplicate_accounts_and_fail_closed(self):
        a, headers = self.account()
        bad = self.client.post('/api/admin/login', json={'username': a['username'], 'password': 'incorrect-password'})
        self.assertEqual(bad.status_code, 401)
        changed = self.client.post('/api/admin/password', headers=headers, json={'current_password': 'test-password-for-fixture', 'new_password': 'new-password-for-fixture'})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.client.get(self.url, headers=headers).status_code, 401)
        new_headers = {'X-Admin-Token': changed.json['token']}
        self.assertEqual(self.client.get(self.url, headers=new_headers).status_code, 200)
        duplicate = self.client.post('/api/admin/staff', headers=self.owner, json={'username': a['username'], 'name': '別の人', 'password': 'test-password-for-fixture'})
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(len(self.memory.state['staff_accounts']), 1)
        self.assertNotIn('new-password-for-fixture', json.dumps(self.memory.state))
        for _ in range(10):
            self.client.post('/api/admin/login', json={'username': 'bad-account', 'password': 'invalid'})
        self.assertEqual(self.client.post('/api/admin/login', json={'username': 'bad-account', 'password': 'invalid'}).status_code, 429)

    def test_auth_required_and_private_responses(self):
        for path in [self.url, '/api/admin/staff', '/api/admin/desk/choices?date=' + self.day + '&resource=大村 尊']:
            self.assertEqual(self.client.get(path).status_code, 401)
        for path in ['/api/admin/desk/bookings', '/api/admin/staff']:
            self.assertEqual(self.client.post(path, json=self.payload()).status_code, 401)
        self.assertEqual(self.events, {})
        self.assertEqual(self.memory.state['staff_accounts'], {})

    def test_group_people_capacity_public_availability_and_cancel(self):
        p = self.payload(resource='サロン', menu='サロン', party_size=2)
        b = self.create(p)
        again = self.client.post('/api/admin/desk/bookings', headers=self.owner, json=p)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(len(self.events), 1)
        state = self.client.get(self.url, headers=self.owner).json
        row = next(r for r in state['rows'] if r['resource'] == 'サロン' and r['starts_at'] == self.start)
        self.assertEqual((row['booked'], row['remaining']), (2, 8))
        public = self.client.get('/api/slots?menu=サロン&instructor=スタジオ主催&days=31').json
        selected = next(r for r in public if r['starts_at'] == self.start)
        self.assertEqual((selected['booked'], selected['remaining']), (2, 8))
        edited = self.client.post('/api/admin/desk/bookings/' + b['id'], headers=self.owner, json={**p, 'party_size': 9, 'expected_revision': b['revision']})
        self.assertEqual(edited.status_code, 200)
        full = self.client.post('/api/admin/desk/bookings', headers=self.owner, json=self.payload(resource='サロン', menu='サロン', party_size=2))
        self.assertEqual(full.status_code, 409)
        public_created = self.client.post('/api/bookings', json=self._payload(menu='サロン', instructor=main.GROUP_INSTRUCTOR, start=self.start))
        self.assertEqual(public_created.status_code, 201)
        public_full = self.client.post('/api/bookings', json=self._payload(menu='サロン', instructor=main.GROUP_INSTRUCTOR, start=self.start))
        self.assertEqual(public_full.status_code, 409)
        cancel = self.client.post('/api/admin/desk/bookings/' + b['id'] + '/cancel', headers=self.owner, json={'expected_revision': edited.json['booking']['revision']})
        self.assertEqual(cancel.status_code, 200)
        row = next(r for r in self.client.get(self.url, headers=self.owner).json['rows'] if r['id'] == row['id'])
        self.assertEqual((row['booked'], row['remaining']), (1, 9))

    def test_long_private_overlap_and_failed_move_preserves_source(self):
        p = self.payload(menu='個人レッスン 60分')
        b = self.create(p)
        half = (main.parse_start(self.start) + timedelta(minutes=30)).isoformat()
        other = self.client.post('/api/admin/desk/bookings', headers=self.owner, json=self.payload(starts_at=half))
        self.assertEqual(other.status_code, 409)
        rows = self.client.get(self.url, headers=self.owner).json['rows']
        target = next(r for r in rows if r['resource'] == '大村 尊' and r['starts_at'] == half)
        self.assertEqual(target['booking_ids'], [b['id']])
        self.assertEqual(target['remaining'], 0)
        next_start = (main.parse_start(self.start) + timedelta(hours=1)).isoformat()
        occupied = self.create(self.payload(starts_at=next_start))
        before = deepcopy(self.events[b['id']])
        blocked = self.client.post('/api/admin/desk/bookings/' + b['id'], headers=self.owner, json={**p, 'starts_at': next_start, 'expected_revision': b['revision']})
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(self.events[b['id']], before)

    def test_edit_keeps_links_identity_memo_and_existing_duration(self):
        created = self.client.post('/api/bookings', json=self._payload(menu='個人レッスン 60分', start=self.start)).json
        token = parse_qs(urlparse(created['reservation_url']).query)['token'][0]
        old = self.events[created['id']]
        old['extendedProperties']['private'].update(line_user_hash='a' * 64, line_nonce='b' * 32, recovery_token_hash='c' * 64)
        old_private = deepcopy(old['extendedProperties']['private'])
        self.saved_settings['menus']['個人レッスン 60分']['duration'] = 30
        main._settings_cache = None
        payload = self.payload(menu='個人レッスン 60分', name='変更 テスト') | {'expected_revision': old['etag']}
        changed = self.client.post('/api/admin/desk/bookings/' + created['id'], headers=self.owner, json=payload)
        self.assertEqual(changed.status_code, 200, changed.json)
        saved = self.events[created['id']]
        for key in ['token_hash', 'request_key_hash', 'line_user_hash', 'line_nonce', 'recovery_token_hash', 'booking_id']:
            self.assertEqual(saved['extendedProperties']['private'][key], old_private[key])
        self.assertEqual(saved['extendedProperties']['private']['duration'], '60')
        self.assertEqual(changed.json['booking']['memo'], payload['memo'])
        self.assertEqual(self.client.get('/api/reservations/' + token).status_code, 200)
        self.assertEqual(saved['extendedProperties']['private']['line_original_starts_at'], self.start)
        cancel = self.client.post('/api/admin/desk/bookings/' + created['id'] + '/cancel', headers=self.owner, json={'expected_revision': saved['etag']})
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(self.client.get('/api/reservations/' + token).json['status'], 'cancelled')

    def test_stale_revision_calendar_conflict_and_closed_slots(self):
        p = self.payload();b = self.create(p)
        self.saved_settings['date_overrides']['大村 尊'][self.day] = []
        state = self.client.get(self.url, headers=self.owner).json
        row = next(r for r in state['rows'] if b['id'] in r['booking_ids'])
        self.assertEqual(row['state'], 'stopped')
        # Rename without reopening a closed slot; increasing or moving still needs availability.
        updated = self.client.post('/api/admin/desk/bookings/' + b['id'], headers=self.owner, json={**p, 'name': '別名 テスト', 'expected_revision': b['revision']})
        self.assertEqual(updated.status_code, 200)
        stale = self.client.post('/api/admin/desk/bookings/' + b['id'], headers=self.owner, json={**p, 'expected_revision': b['revision']})
        self.assertEqual(stale.status_code, 409)
        self.force_conflict = True
        conflict = self.client.post('/api/admin/desk/bookings/' + b['id'], headers=self.owner, json={**p, 'expected_revision': updated.json['booking']['revision']})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(desk.booking_summary(main, self.events[b['id']])['customer_name'], '別名 テスト')

    def test_external_calendar_blocks_without_becoming_editable(self):
        start = main.parse_start(self.start)
        self.events['external'] = {'id': 'external', 'summary': 'スタジオ予定', 'etag': 'e1', 'start': {'dateTime': start.isoformat()}, 'end': {'dateTime': (start + timedelta(hours=1)).isoformat()}}
        state = self.client.get(self.url, headers=self.owner).json
        row = next(r for r in state['rows'] if r['starts_at'] == self.start)
        self.assertEqual(row['state'], 'blocked')
        self.assertEqual(row['remaining'], 0)
        self.assertEqual(row['calendar_notes'], ['スタジオ予定'])
        self.assertEqual(state['bookings'], [])
        self.assertEqual(self.client.post('/api/admin/desk/bookings/external/cancel', headers=self.owner, json={'expected_revision': 'e1'}).status_code, 404)

    def test_staff_and_public_competing_for_last_private_slot(self):
        original = self._create_event
        def slow_create(*args, **kwargs):
            time.sleep(0.05)
            return original(*args, **kwargs)
        staff_payload = self.payload()
        public_payload = self._payload(start=self.start)
        def submit(is_staff):
            with main.app.test_client() as client:
                response = client.post('/api/admin/desk/bookings' if is_staff else '/api/bookings',
                                       headers=self.owner if is_staff else {}, json=staff_payload if is_staff else public_payload)
                return response.status_code
        with patch.object(main, 'create_event', side_effect=slow_create), ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, [True, False]))
        self.assertEqual(sorted(results), [201, 409])
        self.assertEqual(len(self.events), 1)

    def test_invitation_activation_expiry_reissue_and_existing_account_protection(self):
        _, receptionist = self.account()
        payload = {'name': '招待テスト', 'username': 'invite-test'}
        self.assertEqual(self.client.post('/api/admin/staff/invite', headers=receptionist, json=payload).status_code, 403)
        invited = self.client.post('/api/admin/staff/invite', headers=self.owner, json=payload)
        self.assertEqual(invited.status_code, 200, invited.json)
        account = invited.json
        self.assertFalse(account['enabled'])
        token = urlparse(account['invitation']['url']).fragment
        checked = self.client.post('/api/admin/invitations/inspect', json={'token': token})
        self.assertEqual(checked.json['username'], 'invite-test')
        self.assertIn('no-store', checked.headers['Cache-Control'])
        self.assertNotIn('invite_nonce', json.dumps(checked.json))
        renewed = self.client.post('/api/admin/staff/' + account['id'] + '/invite', headers=self.owner, json={**payload, 'expected_version': account['version']})
        self.assertEqual(renewed.status_code, 200)
        self.assertEqual(self.client.post('/api/admin/invitations/inspect', json={'token': token}).status_code, 400)
        token = urlparse(renewed.json['invitation']['url']).fragment
        password = 'invite-test-password'
        activated = self.client.post('/api/admin/invitations/activate', json={'token': token, 'password': password})
        self.assertEqual(activated.status_code, 200, activated.json)
        self.assertTrue(activated.json['enabled'])
        self.assertFalse(activated.json['pending'])
        self.assertEqual(self.client.post('/api/admin/invitations/activate', json={'token': token, 'password': 'replayed-password'}).status_code, 400)
        self.assertEqual(self.client.post('/api/admin/login', json={'username': 'invite-test', 'password': password}).status_code, 200)
        self.assertNotIn(password, json.dumps(self.memory.state))
        self.assertEqual(self.client.post('/api/admin/staff/' + account['id'] + '/invite', headers=self.owner, json={**payload, 'expected_version': activated.json['version']}).status_code, 409)
        pending = self.client.post('/api/admin/staff/invite', headers=self.owner, json={'name': '期限テスト', 'username': 'expiry-test'}).json
        self.memory.state['staff_accounts'][pending['id']]['invite_expires_at'] = '2000-01-01T00:00:00+09:00'
        self.assertEqual(self.client.post('/api/admin/invitations/activate', json={'token': urlparse(pending['invitation']['url']).fragment, 'password': password}).status_code, 400)

    def test_input_range_validation_and_retry_payload_conflict(self):
        for change in [{'party_size': True}, {'party_size': 2}, {'name': '名前\n電話: malicious'}, {'starts_at': 'bad'}, {'menu': 'unknown'}, {'resource': 'unknown'}]:
            r = self.client.post('/api/admin/desk/bookings', headers=self.owner, json=self.payload(**change))
            self.assertEqual(r.status_code, 400, (change, r.json))
        self.assertEqual(self.client.get('/api/admin/desk?from=2027-01-01&to=2028-01-01', headers=self.owner).status_code, 400)
        self.assertEqual(self.client.get('/api/admin/desk?from=2027-01-01&to=2026-12-01', headers=self.owner).status_code, 400)
        p = self.payload();self.create(p)
        self.assertEqual(self.client.post('/api/admin/desk/bookings', headers=self.owner, json={**p, 'name': '別の人'}).status_code, 409)
        self.assertEqual(len(self.events), 1)


class AccountPersistenceTests(unittest.TestCase):
    def test_round_trip_cas_private_parts_and_corruption_fail_closed(self):
        account_store = staff.AccountStore()
        client = MagicMock()
        current = {'event': None}
        def save(**kwargs):
            op = MagicMock();op.headers = {}
            def execute():
                if current['event']:
                    self.assertEqual(op.headers['If-Match'], current['event']['etag'])
                current['event'] = {**deepcopy(kwargs['body']), 'etag': 'v-next'}
                return deepcopy(current['event'])
            op.execute.side_effect = execute
            return op
        client.events.return_value.insert.side_effect = save
        client.events.return_value.update.side_effect = save
        with patch.object(google_calendar, 'service', return_value=client), patch.object(google_calendar, 'get_event', side_effect=lambda *a: deepcopy(current['event'])), patch.object(google_calendar, 'calendar_for', return_value='ladanza-only'):
            self.assertEqual(account_store.read(), ({'staff_accounts': {}}, None))
            state = {'staff_accounts': {'id': {'name': 'テスト', 'password_hash': 'hashed-not-plaintext'}}}
            account_store.write(state, None)
            self.assertEqual(account_store.read()[0], state)
            self.assertEqual(current['event']['visibility'], 'private')
            self.assertEqual(current['event']['transparency'], 'transparent')
            state['staff_accounts']['id']['name'] = '更新'
            account_store.write(state, account_store.read()[1])
            self.assertEqual(account_store.read()[0], state)
            current['event']['extendedProperties']['private']['data_00'] = 'corrupt'
            with self.assertRaises(staff.StaffError):
                account_store.read()

    def test_staff_calendar_payload_keeps_party_size_and_audit(self):
        client = MagicMock()
        client.events.return_value.insert.return_value.execute.return_value = {'id': 'test-calendar-id'}
        booking = {'menu': 'サロン', 'instructor': 'スタジオ主催', 'name': '受付テスト', 'phone': '', 'capacity': 10, 'source': 'staff', 'party_size': 3, 'staff_name': '担当テスト', 'staff_id': 'staff-id', 'desk_request_hash': 'hash', 'staff_memo': 'メモ'}
        now = datetime.now(main.JST)
        with patch.object(google_calendar, 'service', return_value=client):
            google_calendar.create_event('ladanza-only', now, now + timedelta(minutes=30), booking, 'test-calendar-id')
        body = client.events.return_value.insert.call_args.kwargs['body']
        self.assertEqual(body['extendedProperties']['private']['party_size'], '3')
        self.assertEqual(body['extendedProperties']['private']['staff_name'], '担当テスト')
        self.assertIn(desk.MEMO_MARKER + 'メモ', body['description'])
        self.assertEqual(body['extendedProperties']['private']['privacy_consent_at'], '')


if __name__ == '__main__':
    unittest.main()
