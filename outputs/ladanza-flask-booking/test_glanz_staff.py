import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from flask import Flask
from werkzeug.security import check_password_hash, generate_password_hash

from glanz_booking import create_blueprint, core, staff
from test_glanz_booking import AT, START, MemoryStore, identity, salon


class StaffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = generate_password_hash('test-staff-password')

    def setUp(self):
        self.store = MemoryStore()
        self.slot = salon(4)
        self.other = core.validated_slot({**self.slot, 'starts_at': '2027-01-06T12:30:00+09:00'})
        self.teacher_slot = core.validated_slot({'menu': core.PRIVATE, 'instructor': '村松 樹', 'starts_at': START})
        self.other_teacher = core.validated_slot({**self.teacher_slot, 'instructor': '大村 尊'})
        self.store.state['slots'] = {s['id']: s for s in [self.slot, self.other, self.teacher_slot, self.other_teacher]}
        self.env = patch.dict(os.environ, {'ADMIN_TOKEN': 'test-owner', 'GLANZ_ADMIN_TOKEN': '',
                                          'GLANZ_LINE_BOOKING_ENABLED': 'true', 'GLANZ_LINE_CHANNEL_SECRET': 'test-secret'})
        self.env.start()
        self.clock = patch('glanz_booking.core.now', return_value=AT)
        self.clock.start()
        self.app = Flask(__name__)
        self.app.register_blueprint(create_blueprint(self.store), url_prefix='/glanz')
        self.client = self.app.test_client()
        staff._attempts.clear()
        self.owner = {'id': 'owner', 'name': '管理者', 'role': 'owner'}
        self.owner_headers = {'Authorization': 'Bearer test-owner'}

    def tearDown(self):
        self.clock.stop()
        self.env.stop()

    def account(self, role='reception', username='staff-one', teacher=''):
        account = {'id': username, 'username': username, 'name': 'スタッフ一', 'role': role,
                   'instructor': teacher, 'enabled': True, 'version': 1, 'password_hash': self.password_hash}
        self.store.state.setdefault('staff_accounts', {})[username] = account
        return staff.public_account(account), {'Authorization': 'Bearer ' + staff.session(account)}

    def payload(self, **changes):
        return {'slot_id': self.slot['id'], 'name': '代理予約のお客様', 'party_size': 2,
                'memo': '電話で受付', 'request_id': 'a' * 32, **changes}

    def create(self, **changes):
        return staff.create_booking(self.store, self.owner, self.payload(**changes))

    def test_invitation_activation_grants_all_booking_access_and_is_single_use(self):
        response = self.client.post('/glanz/api/admin/staff/invite', json={'name': '受付担当', 'username': 'desk-invite'}, headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        account = response.json
        self.assertTrue(account['pending'])
        self.assertFalse(account['enabled'])
        self.assertNotIn('password_hash', account)
        token = account['invitation']['url'].split('#')[1]
        self.assertEqual(self.client.post('/glanz/api/admin/login', json={'username': 'desk-invite', 'password': 'any-password'}).status_code, 401)
        inspected = self.client.post('/glanz/api/admin/invitations/inspect', json={'token': token})
        self.assertEqual(inspected.json['username'], 'desk-invite')
        activated = self.client.post('/glanz/api/admin/invitations/activate', json={'token': token, 'password': 'test-invitation-password'})
        self.assertEqual(activated.status_code, 200)
        self.assertFalse(activated.json['pending'])
        self.assertEqual(activated.json['role'], 'reception')
        self.assertTrue(activated.json['enabled'])
        self.assertNotIn('invite_nonce', self.store.state['staff_accounts'][account['id']])
        login = self.client.post('/glanz/api/admin/login', json={'username': 'desk-invite', 'password': 'test-invitation-password'})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.client.post('/glanz/api/admin/invitations/activate', json={'token': token, 'password': 'changed-password'}).status_code, 400)
        self.assertTrue(staff.allowed(login.json['actor'], self.other_teacher, write=True))
        self.assertTrue(staff.allowed(login.json['actor'], self.slot, write=True))
        self.assertIsNone(staff.invitation(self.store.state['staff_accounts'][account['id']]))

    def test_invitation_reissue_expiry_and_privileged_routes(self):
        from datetime import timedelta
        payload = {'name': '受付担当', 'username': 'desk-invite'}
        _, staff_headers = self.account()
        for path in ['/staff/invite', '/staff/any/invite', '/preflight']:
            self.assertEqual(self.client.post('/glanz/api/admin' + path, json=payload).status_code, 401)
            self.assertEqual(self.client.post('/glanz/api/admin' + path, json=payload, headers=staff_headers).status_code, 401)
        account = staff.invite_account(self.store, payload)
        old_token = account['invitation']['url'].split('#')[1]
        account = staff.invite_account(self.store, {**payload, 'expected_version': account['version']}, account['id'])
        new_token = account['invitation']['url'].split('#')[1]
        self.assertNotEqual(old_token, new_token)
        with self.assertRaises(core.BookingError):
            staff.inspect_invitation(self.store, old_token)
        self.assertEqual(staff.inspect_invitation(self.store, new_token)['username'], 'desk-invite')
        with patch('glanz_booking.core.now', return_value=AT+timedelta(days=7)):
            with self.assertRaises(core.BookingError):
                staff.activate_invitation(self.store, new_token, 'test-new-password')
        with patch.object(self.store, 'read', side_effect=AssertionError('Invalid tokens must not read state')):
            self.assertEqual(self.client.post('/glanz/api/admin/invitations/inspect', json={'token': 'invalid'}).status_code, 400)
        self.assertEqual(self.client.post('/glanz/api/admin/invitations/activate', json={'token': new_token, 'password': 'test-new-password'}, headers={'Origin': 'https://other.test'}).status_code, 403)
        for path in ['/staff/start', '/staff-start.js']:
            response = self.client.get('/glanz'+path)
            self.assertEqual(response.status_code, 200)
            response.close()

    def test_authentication_required_and_password_never_returned(self):
        actor, headers = self.account()
        self.assertEqual(self.client.get('/glanz/api/admin/state').status_code, 401)
        self.assertEqual(self.client.post('/glanz/api/admin/bookings', json=self.payload()).status_code, 401)
        login = self.client.post('/glanz/api/admin/login', json={'username': 'staff-one', 'password': 'test-staff-password'})
        self.assertEqual(login.status_code, 200)
        self.assertNotIn('password', str(login.json))
        result = self.client.get('/glanz/api/admin/state', headers={'Authorization': 'Bearer ' + login.json['token']})
        self.assertEqual(result.json['actor']['role'], 'reception')
        self.assertNotIn('password_hash', result.get_data(as_text=True))
        self.assertEqual(self.client.post('/glanz/api/admin/login', json={'username': 'staff-one', 'password': 'bad'}).status_code, 401)

    def test_management_deadlines_match_booking_rules_without_changing_stored_slots(self):
        for teacher, expected in [('大村 友恵', '2027-01-04T11:00:00+09:00'),
                                  ('別當 純也', '2027-01-03T22:00:00+09:00'),
                                  ('村松 樹', '2027-01-04T16:00:00+09:00')]:
            slot = core.validated_slot({'menu': core.PRIVATE, 'instructor': teacher,
                                        'starts_at': '2027-01-04T16:00:00+09:00'})
            self.store.state['slots'][slot['id']] = slot
            self.assertEqual(core.booking_deadline(slot).isoformat(), expected)
            self.assertFalse(core.bookable(slot, core.moment(expected)))
        before = deepcopy(self.store.state)
        result = self.client.get('/glanz/api/admin/state', headers=self.owner_headers)
        self.assertEqual(result.status_code, 200)
        for slot in result.json['slots']:
            self.assertEqual(slot['booking_deadline'], core.booking_deadline(slot).isoformat())
        self.assertEqual(self.store.state, before)

    def test_login_throttled_and_invalid_sessions_rejected(self):
        self.account()
        for _ in range(10):
            self.client.post('/glanz/api/admin/login', json={'username': 'staff-one', 'password': 'wrong'})
        self.assertEqual(self.client.post('/glanz/api/admin/login', json={'username': 'staff-one', 'password': 'wrong'}).status_code, 429)
        self.assertEqual(self.client.get('/glanz/api/admin/state', headers={'Authorization': 'Bearer staff.invalid'}).status_code, 401)
        with patch.object(staff.URLSafeTimedSerializer, 'loads', side_effect=staff.BadSignature('expired')):
            self.assertEqual(self.client.get('/glanz/api/admin/state', headers={'Authorization': 'Bearer staff.invalid'}).status_code, 401)

    def test_reception_cannot_manage_accounts_or_export_bulk_links(self):
        _, headers = self.account()
        for path in ['/staff', '/export', '/line-booking/status']:
            self.assertEqual(self.client.get('/glanz/api/admin' + path, headers=headers).status_code, 401)
        for path in ['/staff', '/import', '/link-legacy', '/sync-calendar']:
            self.assertEqual(self.client.post('/glanz/api/admin' + path, json={}, headers=headers).status_code, 401)

    def test_regular_staff_can_manage_every_teacher_and_salon(self):
        actor,headers=self.account()
        for i,slot in enumerate([self.slot,self.teacher_slot,self.other_teacher]):
            response=self.client.post('/glanz/api/admin/bookings',json=self.payload(slot_id=slot['id'],party_size=1,request_id=f'{i:032x}'),headers=headers)
            self.assertEqual(response.status_code,200)
            booking=self.store.state['bookings'][response.json['booking_id']]
            edited=self.client.post('/glanz/api/admin/bookings/'+booking['id'],json=self.payload(slot_id=slot['id'],party_size=1,name='修正したお名前',expected_version=1),headers=headers)
            self.assertEqual(edited.status_code,200)
            cancelled=self.client.post('/glanz/api/admin/bookings/'+booking['id']+'/cancel',json={'expected_version':2},headers=headers)
            self.assertEqual(cancelled.status_code,200)

    def test_practice_and_assets_public_but_live_data_stays_protected(self):
        for path in ['/practice','/admin.js','/admin.css','/staff-demo.js']:
            response=self.client.get('/glanz'+path)
            self.assertEqual(response.status_code,200)
            response.close()
        response=self.client.get('/glanz/admin?demo=1')
        self.assertEqual(response.headers['X-Frame-Options'],'SAMEORIGIN')
        response.close()
        response=self.client.get('/glanz/admin')
        self.assertEqual(response.headers['X-Frame-Options'],'DENY')
        response.close()
        self.assertEqual(self.client.get('/glanz/api/admin/state?demo=1').status_code,401)

    def test_viewer_cannot_obtain_cancel_links_or_change_anything(self):
        booking = self.create()
        _, headers = self.account('viewer')
        response = self.client.get('/glanz/api/admin/state', headers=headers)
        self.assertEqual(response.status_code, 200)
        for key in ['reservation_url', 'legacy_claim_url', 'access_nonce', 'user_hash', 'password_hash']:
            self.assertNotIn(key, response.get_data(as_text=True))
        self.assertEqual(self.client.post('/glanz/api/admin/bookings', json=self.payload(request_id='b'*32), headers=headers).status_code, 403)
        self.assertEqual(self.client.post('/glanz/api/admin/bookings/'+booking['id']+'/cancel', json={'expected_version': 1}, headers=headers).status_code, 403)
        self.assertEqual(self.client.post('/glanz/api/admin/slots', json={'slots': [self.slot]}, headers=headers).status_code, 403)

    def test_teacher_scope_is_applied_to_reads_and_both_edit_sides(self):
        mine = self.create(slot_id=self.teacher_slot['id'], party_size=1)
        other = self.create(slot_id=self.other_teacher['id'], party_size=1, request_id='b'*32)
        actor, headers = self.account('teacher', teacher='村松 樹')
        response = self.client.get('/glanz/api/admin/state', headers=headers).json
        self.assertEqual([b['id'] for b in response['bookings']], [mine['id']])
        self.assertEqual([s['id'] for s in response['slots']], [self.teacher_slot['id']])
        for bid, target in [(mine['id'], self.other_teacher['id']), (other['id'], self.teacher_slot['id'])]:
            r = self.client.post('/glanz/api/admin/bookings/'+bid, json=self.payload(slot_id=target,party_size=1,expected_version=1), headers=headers)
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.post('/glanz/api/admin/slots', json={'slots':[self.other_teacher]},headers=headers).status_code,403)

    def test_create_double_submit_counts_people_and_does_not_infer_line_owner(self):
        first = self.create(user_hash='a'*64)
        repeated = self.create(user_hash='a'*64)
        self.assertEqual(first['id'], repeated['id'])
        self.assertEqual(core.occupied(self.store.state, self.slot['id']), 2)
        self.assertNotIn('user_hash', first)
        self.assertEqual(first['source'], 'staff')
        self.assertEqual(first['history'][0]['actor'], '管理者')
        self.assertEqual(len(self.store.state['bookings']), 1)

    def test_capacity_race_rechecks_latest_state(self):
        def concurrent(state):
            state['bookings']['b'*32] = {'id':'b'*32,'slot_id':self.slot['id'],'status':'confirmed','party_size':3}
        self.store.concurrent = concurrent
        with self.assertRaises(core.BookingError) as caught:
            self.create()
        self.assertEqual(caught.exception.status,409)
        self.assertEqual(core.occupied(self.store.state,self.slot['id']),3)

    def test_edit_preserves_id_private_link_and_line_binding(self):
        booking = self.create()
        original_token = core.token_for(booking, 'test-secret')
        self.store.state['bookings'][booking['id']]['user_hash'] = 'a'*64
        actor, headers = self.account()
        response = self.client.post('/glanz/api/admin/bookings/'+booking['id'],json=self.payload(slot_id=self.other['id'],name='変更後のお名前',party_size=3,memo='変更メモ',expected_version=1),headers=headers)
        self.assertEqual(response.status_code,200)
        changed = self.store.state['bookings'][booking['id']]
        self.assertEqual(changed['user_hash'],'a'*64)
        self.assertEqual(core.token_for(changed,'test-secret'),original_token)
        self.assertEqual(changed['version'],2)
        self.assertEqual(changed['history'][-1]['actor'],'スタッフ一')
        self.assertEqual(changed['history'][-1]['before']['party_size'],2)
        self.assertEqual(core.occupied(self.store.state,self.slot['id']),0)
        self.assertEqual(core.occupied(self.store.state,self.other['id']),3)
        public = self.client.get('/glanz/api/reservations/'+original_token).json
        self.assertEqual(public['name'],'変更後のお名前')
        self.assertNotIn('memo',public)
        self.assertNotIn('history',public)

    def test_failed_move_keeps_original_booking_and_seats(self):
        booking = self.create()
        self.create(slot_id=self.other['id'], party_size=4, request_id='b'*32)
        with self.assertRaises(core.BookingError):
            staff.edit_booking(self.store,self.owner,booking['id'],self.payload(slot_id=self.other['id'],expected_version=1))
        self.assertEqual(self.store.state['bookings'][booking['id']],booking)
        self.assertEqual(core.occupied(self.store.state,self.slot['id']),2)

    def test_move_conflict_does_not_lose_original_after_retry(self):
        booking=self.create()
        def concurrent(state):
            state['bookings']['b'*32]={'id':'b'*32,'slot_id':self.other['id'],'status':'confirmed','party_size':4}
        self.store.concurrent=concurrent
        with self.assertRaises(core.BookingError):
            staff.edit_booking(self.store,self.owner,booking['id'],self.payload(slot_id=self.other['id'],expected_version=1))
        self.assertEqual(self.store.state['bookings'][booking['id']]['slot_id'],self.slot['id'])

    def test_stale_edits_and_cancellations_do_not_overwrite_newer_changes(self):
        booking=self.create()
        staff.edit_booking(self.store,self.owner,booking['id'],self.payload(name='最新版',expected_version=1))
        with self.assertRaises(core.BookingError):
            staff.edit_booking(self.store,self.owner,booking['id'],self.payload(name='古い編集',expected_version=1))
        with self.assertRaises(core.BookingError):
            staff.cancel_booking(self.store,self.owner,booking['id'],1)
        self.assertEqual(self.store.state['bookings'][booking['id']]['name'],'最新版')
        core.cancel_booking(self.store,booking['id'])
        with self.assertRaises(core.BookingError):
            staff.edit_booking(self.store,self.owner,booking['id'],self.payload(expected_version=2))

    def test_staff_cancel_idempotent_and_recorded(self):
        booking=self.create()
        result=staff.cancel_booking(self.store,self.owner,booking['id'],1)
        self.assertEqual(staff.cancel_booking(self.store,self.owner,booking['id'],1),result)
        self.assertEqual(len(result['history']),2)
        self.assertEqual(core.occupied(self.store.state,self.slot['id']),0)

    def test_invalid_numbers_closed_past_and_unknown_slots_rejected(self):
        for change in [{'party_size':True},{'party_size':0},{'party_size':5},{'name':''},{'memo':'x'*501},{'slot_id':'z'*32},{'slot_id':self.teacher_slot['id'],'party_size':2}]:
            with self.assertRaises(core.BookingError):self.create(**change)
        self.store.state['slots'][self.slot['id']]['enabled']=False
        with self.assertRaises(core.BookingError):self.create()
        self.store.state['slots'][self.slot['id']]['enabled']=True
        with patch('glanz_booking.core.now',return_value=core.moment(START)):
            with self.assertRaises(core.BookingError):self.create()

    def test_existing_closed_slot_name_edit_allowed_but_increase_rejected(self):
        booking=self.create()
        self.store.state['slots'][self.slot['id']]['enabled']=False
        result=staff.edit_booking(self.store,self.owner,booking['id'],self.payload(name='修正した名前',expected_version=1))
        self.assertEqual(result['name'],'修正した名前')
        with self.assertRaises(core.BookingError):
            staff.edit_booking(self.store,self.owner,booking['id'],self.payload(party_size=3,expected_version=2))

    def test_bound_customer_overlap_rejected(self):
        booking=self.create()
        self.store.state['bookings'][booking['id']]['user_hash']='a'*64
        other=self.create(slot_id=self.other_teacher['id'],party_size=1,request_id='b'*32)
        self.store.state['bookings'][other['id']]['user_hash']='a'*64
        with self.assertRaises(core.BookingError):
            staff.edit_booking(self.store,self.owner,booking['id'],self.payload(slot_id=self.teacher_slot['id'],party_size=1,expected_version=1))

    def test_staff_booking_can_be_claimed_once_via_private_link(self):
        booking=self.create()
        token=core.token_for(booking,'test-secret')
        self.assertIsNotNone(self.client.get('/glanz/api/reservations/'+token).json['legacy_claim_url'])
        core.claim_booking(self.store,token,'test-secret','a'*64)
        with self.assertRaises(core.BookingError):core.claim_booking(self.store,token,'test-secret','b'*64)
        self.assertEqual(self.store.state['bookings'][booking['id']]['user_hash'],'a'*64)

    def test_account_hash_unique_id_and_immediate_revocation(self):
        body={'username':'desk-one','name':'受付一','role':'reception','password':'test-new-password','enabled':True}
        created=self.client.post('/glanz/api/admin/staff',json=body,headers=self.owner_headers)
        self.assertEqual(created.status_code,200)
        saved=self.store.state['staff_accounts'][created.json['id']]
        self.assertTrue(check_password_hash(saved['password_hash'],body['password']))
        self.assertNotIn('password',created.get_data(as_text=True))
        self.assertEqual(self.client.post('/glanz/api/admin/staff',json=body,headers=self.owner_headers).status_code,409)
        headers={'Authorization':'Bearer '+staff.session(saved)}
        updated=self.client.post('/glanz/api/admin/staff/'+saved['id'],json={**body,'password':'','enabled':False,'expected_version':1},headers=self.owner_headers)
        self.assertEqual(updated.status_code,200)
        self.assertEqual(self.client.get('/glanz/api/admin/state',headers=headers).status_code,401)
        self.assertEqual(self.client.post('/glanz/api/admin/staff',json={**body,'role':'owner'},headers=self.owner_headers).status_code,400)

    def test_password_change_revokes_existing_sessions(self):
        actor,headers=self.account()
        response=self.client.post('/glanz/api/admin/password',headers=headers,json={'current_password':'test-staff-password','new_password':'test-changed-password'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.client.get('/glanz/api/admin/state',headers=headers).status_code,401)
        self.assertEqual(self.client.get('/glanz/api/admin/state',headers={'Authorization':'Bearer '+response.json['token']}).status_code,200)

    def test_permission_change_is_rechecked_after_concurrent_write(self):
        actor,_=self.account()
        def concurrent(state):state['staff_accounts'][actor['id']].update(enabled=False,version=2)
        self.store.concurrent=concurrent
        with self.assertRaises(core.BookingError) as err:staff.create_booking(self.store,actor,self.payload())
        self.assertEqual(err.exception.status,401)
        self.assertEqual(self.store.state['bookings'],{})

    def test_prelaunch_desk_writes_blocked_and_import_keeps_staff(self):
        self.account()
        imported=deepcopy(self.store.state)
        imported.pop('staff_accounts')
        imported['migration']={'source':'pochico'}
        with patch.dict(os.environ,{'GLANZ_LINE_BOOKING_ENABLED':'false'}):
            self.assertEqual(self.client.post('/glanz/api/admin/bookings',json=self.payload(),headers=self.owner_headers).status_code,409)
            result=self.client.post('/glanz/api/admin/import',json=imported,headers=self.owner_headers)
            self.assertEqual(result.status_code,200)
        self.assertIn('staff-one',self.store.state['staff_accounts'])

    def test_calendar_failure_does_not_lose_saved_edit(self):
        booking=self.create()
        self.store.project=lambda *_:(_ for _ in ()).throw(OSError('offline'))
        response=self.client.post('/glanz/api/admin/bookings/'+booking['id'],json=self.payload(name='保存済み',expected_version=1),headers=self.owner_headers)
        self.assertEqual(response.status_code,200)
        self.assertFalse(response.json['calendar_synced'])
        self.assertEqual(self.store.state['bookings'][booking['id']]['name'],'保存済み')

    def test_sync_calendar_is_batched(self):
        self.store.state['slots'][self.slot['id']]['capacity']=20
        for i in range(6):self.create(request_id=f'{i:032x}')
        projected=[]
        self.store.project=lambda b,s:projected.append(b['id'])
        first=self.client.post('/glanz/api/admin/sync-calendar',json={'offset':0},headers=self.owner_headers)
        self.assertEqual(first.json,{'succeeded':4,'pending':0,'total':6,'next_offset':4})
        second=self.client.post('/glanz/api/admin/sync-calendar',json={'offset':4},headers=self.owner_headers)
        self.assertEqual(second.json['succeeded'],2)
        self.assertIsNone(second.json['next_offset'])
        self.assertEqual(len(set(projected)),6)


if __name__=='__main__':unittest.main()

