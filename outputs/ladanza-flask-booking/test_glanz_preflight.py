"""Preflight must never change customer state or deliver LINE messages."""
import os
import unittest
from copy import deepcopy
from unittest.mock import patch
from flask import Flask
from glanz_booking import create_blueprint, core
from glanz_booking.storage import CalendarStore, STATE_ID, encode, empty_state
from test_glanz_booking import AT
from test_glanz_storage import Calendar

class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.calendar = Calendar()
        self.calendar.save(STATE_ID, {'description': encode(empty_state())})
        self.before = deepcopy(self.calendar.records[STATE_ID])
        self.env = patch.dict(os.environ, {'ADMIN_TOKEN':'test-admin', 'GLANZ_ADMIN_TOKEN':'', 'GLANZ_CALENDAR_ID':'test-glanz', 'GLANZ_LINE_CHANNEL_SECRET':'test-secret', 'GLANZ_LINE_CHANNEL_ACCESS_TOKEN':'test-token'})
        self.env.start()
        self.app = Flask(__name__)
        self.app.register_blueprint(create_blueprint(CalendarStore()), url_prefix='/glanz')
        self.client = self.app.test_client()
        self.patches = [patch('glanz_booking.core.now', return_value=AT), patch('glanz_booking.storage.service', return_value=self.calendar), patch('glanz_booking.preflight.service', return_value=self.calendar), patch('glanz_booking.preflight.line.bot_identity', return_value={'basicId':'@test'})]
        for p in self.patches: p.start()
    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.env.stop()
    def request(self):
        return self.client.post('/glanz/api/admin/preflight', json={'request_id':'1'*32}, headers={'Authorization':'Bearer test-admin'})
    def test_reserve_duplicate_cancel_and_projection_without_customer_mutation(self):
        with patch('glanz_booking.preflight.line.line_api', return_value={}) as api:
            response = self.request()
            self.assertEqual(response.status_code, 200, response.json)
            self.assertTrue(all(response.json['checks'].values()))
            self.assertFalse(response.json['line_delivery_tested'])
            self.assertFalse(response.json['real_devices_tested'])
            self.assertEqual(api.call_args.args[0], '/message/validate/reply')
            self.assertEqual(len(api.call_args.args[2]['messages']), 5)
            self.assertEqual(self.calendar.records[STATE_ID], self.before)
            event = self.calendar.records[response.json['test_event_id']]
            self.assertEqual(event['extendedProperties']['private']['glanz_status'], 'cancelled')
            self.assertEqual(event['transparency'], 'transparent')
            self.assertEqual(event['visibility'], 'private')
            self.assertEqual(event['reminders'], {'useDefault':False})
            self.assertIn('動作確認用', event['summary'])
            self.assertEqual(len(self.calendar.records), 2)
            repeated = self.request()
            self.assertEqual(repeated.status_code, 200, repeated.json)
            self.assertEqual(len(self.calendar.records), 2)
    def test_google_omitting_default_busy_value_is_accepted(self):
        original_get = self.calendar.get
        def without_default(**kwargs):
            operation = original_get(**kwargs)
            original_execute = operation.execute
            def execute():
                event = original_execute()
                if event.get('transparency') == 'opaque':
                    event.pop('transparency')
                return event
            operation.execute = execute
            return operation
        with patch.object(self.calendar, 'get', side_effect=without_default), patch('glanz_booking.preflight.line.line_api', return_value={}):
            response = self.request()
            self.assertEqual(response.status_code, 200, response.json)
            self.assertTrue(response.json['checks']['calendar_booking'])
            self.assertTrue(response.json['checks']['calendar_cancellation'])
    def test_line_validation_failure_keeps_test_cancelled_and_does_not_report_success(self):
        with patch('glanz_booking.preflight.line.line_api', side_effect=RuntimeError('test error')):
            response = self.request()
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('checks', response.json)
            self.assertEqual(self.calendar.records[STATE_ID], self.before)
            event = next(v for k,v in self.calendar.records.items() if k != STATE_ID)
            self.assertEqual(event['transparency'], 'transparent')
    def test_unauthorized_and_invalid_requests_do_not_touch_calendar(self):
        self.assertEqual(self.client.post('/glanz/api/admin/preflight', json={'request_id':'1'*32}).status_code, 401)
        self.assertEqual(self.client.post('/glanz/api/admin/preflight', json={'request_id':'bad'}, headers={'Authorization':'Bearer test-admin'}).status_code, 400)
        self.assertEqual(self.calendar.records, {STATE_ID:self.before})
