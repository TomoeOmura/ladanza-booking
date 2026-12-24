"""Calendar persistence regression tests, including server-side truncation."""
import json
import os
import random
import unittest
from copy import deepcopy
from unittest.mock import patch

from flask import Flask
from googleapiclient.errors import HttpError
from httplib2 import Response

from glanz_booking import create_blueprint, core
from glanz_booking.storage import CalendarStore, Conflict, StateError, STATE_ID, MARKER, MANIFEST_MARKER, CHUNK_MARKER, encode, empty_state


def http_error(code):
    return HttpError(Response({'status': str(code)}), b'{}')


class Operation:
    def __init__(self, callback):
        self.headers = {}
        self.callback = callback

    def execute(self):
        return self.callback(self.headers)


class Batch:
    def __init__(self, callback):
        self.callback, self.operations = callback, {}

    def add(self, operation, request_id):
        self.operations[request_id] = operation

    def execute(self):
        # Calendar batches do not promise execution order.
        for key, operation in reversed(list(self.operations.items())):
            try:
                result = operation.execute()
            except Exception as error:
                self.callback(key, None, error)
            else:
                self.callback(key, result, None)


class Calendar:
    def __init__(self):
        self.records, self.revision = {}, 0
        self.chunk_limit = 8192
        self.before_root_patch = None

    def events(self):
        return self

    def new_batch_http_request(self, callback):
        return Batch(callback)

    def get(self, calendarId, eventId):
        def execute(_):
            if eventId not in self.records:
                raise http_error(404)
            return deepcopy(self.records[eventId])
        return Operation(execute)

    def save(self, event_id, body):
        self.revision += 1
        result = {**deepcopy(self.records.get(event_id, {})), **deepcopy(body), 'etag': str(self.revision), 'status': 'confirmed'}
        limit = self.chunk_limit if result['description'].startswith(CHUNK_MARKER) else 8192
        result['description'] = result['description'][:limit]
        self.records[event_id] = result
        return deepcopy(result)

    def insert(self, calendarId, body, sendUpdates):
        assert calendarId == 'test-glanz' and sendUpdates == 'none'
        def execute(_):
            if body['id'] in self.records:
                raise http_error(409)
            return self.save(body['id'], body)
        return Operation(execute)

    def patch(self, calendarId, eventId, body, sendUpdates):
        assert calendarId == 'test-glanz' and sendUpdates == 'none'
        def execute(headers):
            if self.before_root_patch:
                callback, self.before_root_patch = self.before_root_patch, None
                callback()
            if headers.get('If-Match') != self.records[eventId]['etag']:
                raise http_error(412)
            return self.save(eventId, body)
        return Operation(execute)


def archive():
    rng = random.Random(8319)
    state = empty_state()
    state['migration'] = {'source': 'pochico'}
    slot = core.validated_slot({'menu': core.SALON, 'instructor': 'スタジオ主催', 'starts_at': '2027-01-04T12:30:00+09:00', 'capacity': 100})
    state['slots'][slot['id']] = slot
    for number in range(60):
        bid = f'{number:032x}'
        state['bookings'][bid] = {'id': bid, 'slot_id': slot['id'], 'name': f'テスト{number}', 'status': 'confirmed', 'source': 'pochico', 'access_nonce': rng.randbytes(24).hex(), 'memo': rng.randbytes(120).hex(), 'party_size': 1}
    return state


class CalendarPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.calendar = Calendar()
        self.env = patch.dict(os.environ, {'GLANZ_CALENDAR_ID': 'test-glanz', 'GOOGLE_CALENDAR_ID': 'test-ladanza', 'GLANZ_LINE_BOOKING_ENABLED': 'false', 'GLANZ_LINE_CHANNEL_SECRET': 'test-secret', 'ADMIN_TOKEN': 'test-admin'})
        self.env.start()
        self.api = patch('glanz_booking.storage.service', return_value=self.calendar)
        self.api.start()
        self.store = CalendarStore()
        self.data = archive()

    def tearDown(self):
        self.api.stop()
        self.env.stop()

    def test_large_state_roundtrip_through_8192_character_limit(self):
        self.assertGreater(len(encode(self.data)), 8192)
        self.store.write(self.data, None)
        self.assertEqual(self.store.read()[0], self.data)
        self.assertTrue(self.calendar.records[STATE_ID]['description'].startswith(MANIFEST_MARKER))
        self.assertTrue(all(len(e['description']) < 8192 for e in self.calendar.records.values()))
        self.assertTrue(all(e['visibility'] == 'private' and e['transparency'] == 'transparent' for e in self.calendar.records.values()))

    def test_small_v1_still_readable(self):
        value = empty_state()
        self.store.write(value, None)
        self.assertTrue(self.calendar.records[STATE_ID]['description'].startswith(MARKER))
        self.assertEqual(self.store.read()[0], value)

    def test_projection_updates_name_people_time_without_duplicate_or_lost_notes(self):
        booking = deepcopy(next(iter(self.data['bookings'].values())))
        booking.update(legacy_calendar_event_id='legacy-event', name='変更後のお客様', party_size=2, memo='電話で日時変更')
        slot = deepcopy(next(iter(self.data['slots'].values())))
        self.calendar.save('legacy-event', {'description':'元の受付メモ','summary':'変更前','visibility':'private'})
        self.store.project(booking, slot)
        saved = self.calendar.records['legacy-event']
        self.assertIn('変更後のお客様', saved['summary'])
        self.assertIn('人数: 2', saved['description'])
        self.assertIn('元の受付メモ', saved['description'])
        booking.update(party_size=3, memo='人数を変更')
        slot['starts_at']='2027-01-06T12:30:00+09:00'
        self.store.project(booking, slot)
        saved = self.calendar.records['legacy-event']
        self.assertEqual(saved['description'].count('【グランツ予約管理】'),1)
        self.assertIn('人数: 3',saved['description'])
        self.assertNotIn('人数: 2',saved['description'])
        self.assertEqual(saved['start']['dateTime'],slot['starts_at'])
        self.assertEqual(set(self.calendar.records),{'legacy-event'})

    def test_incomplete_chunk_does_not_replace_existing_root(self):
        self.store.write(empty_state(), None)
        original = deepcopy(self.calendar.records[STATE_ID])
        self.calendar.chunk_limit = 100
        with self.assertRaises(StateError):
            self.store.write(self.data, original['etag'])
        self.assertEqual(self.calendar.records[STATE_ID], original)
        self.assertEqual(self.store.read()[0], empty_state())

    def test_missing_or_changed_chunk_never_returns_partial_state(self):
        self.store.write(self.data, None)
        chunk = next(k for k in self.calendar.records if k != STATE_ID)
        self.calendar.records[chunk]['description'] += 'changed'
        with self.assertRaises(StateError):
            self.store.read()

    def test_conflicting_root_keeps_competing_committed_state(self):
        self.store.write(self.data, None)
        _, etag = self.store.read()
        changed = deepcopy(self.data)
        changed['bookings'][next(iter(changed['bookings']))]['status'] = 'cancelled'
        self.calendar.before_root_patch = lambda: self.store.write(changed, etag)
        with self.assertRaises(Conflict):
            self.store.write(self.data, etag)
        self.assertEqual(self.store.read()[0], changed)

    def test_exact_original_import_repairs_truncated_v1(self):
        self.calendar.save(STATE_ID, {'description': encode(self.data)})
        with self.assertRaises(StateError):
            self.store.read()
        self.assertEqual(self.store.recover_truncated_import(self.data), {'slots': 1, 'bookings': 60})
        self.assertEqual(self.store.read()[0], self.data)

    def test_recovery_rejects_different_file_or_live_intake(self):
        self.calendar.save(STATE_ID, {'description': encode(self.data)})
        changed = deepcopy(self.data)
        changed['bookings'][next(iter(changed['bookings']))]['name'] = '変更後'
        with self.assertRaises(StateError):
            self.store.recover_truncated_import(changed)
        with patch.dict(os.environ, {'GLANZ_LINE_BOOKING_ENABLED': 'true'}):
            with self.assertRaises(StateError):
                self.store.recover_truncated_import(self.data)

    def test_authenticated_import_recovers_without_changing_private_links(self):
        app = Flask(__name__)
        app.register_blueprint(create_blueprint(self.store), url_prefix='/glanz')
        client = app.test_client()
        self.calendar.save(STATE_ID, {'description': encode(self.data)})
        self.assertEqual(client.post('/glanz/api/admin/import', json=self.data).status_code, 401)
        self.assertEqual(client.get('/glanz/api/admin/state', headers={'Authorization': 'Bearer test-admin'}).status_code, 503)
        # Preserve the same JSON key ordering as the original import file.
        response = client.post('/glanz/api/admin/import', data=json.dumps(self.data), content_type='application/json', headers={'Authorization': 'Bearer test-admin'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'slots': 1, 'bookings': 60})
        response = client.get('/glanz/api/admin/state', headers={'Authorization': 'Bearer test-admin'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()['bookings']), 60)
        self.assertEqual(self.store.read()[0], self.data)


if __name__ == '__main__':
    unittest.main()
