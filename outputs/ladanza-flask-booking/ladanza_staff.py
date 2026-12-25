"""La Danza's own staff accounts; no Glanz credentials or calendar state are used."""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import secrets
import threading
import time
import zlib
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError
from itsdangerous import BadSignature, URLSafeSerializer, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash
import google_calendar as calendar

JST = ZoneInfo('Asia/Tokyo')
STATE_ID = '1ada0a57aff20261225'
SOURCE = 'ladanza-staff-accounts'
SESSION_SECONDS = 12 * 60 * 60
_attempts = OrderedDict()
_attempt_lock = threading.Lock()


class StaffError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Conflict(Exception):
    pass


class AccountStore:
    def read(self):
        event = calendar.get_event(calendar.calendar_for('スタジオ主催'), STATE_ID)
        if event is None:
            return {'staff_accounts': {}}, None
        private = event.get('extendedProperties', {}).get('private', {})
        try:
            count = int(private['parts'])
            if event.get('status') == 'cancelled' or private.get('source') != SOURCE or not 1 <= count <= 30:
                raise ValueError
            encoded = ''.join(private[f'data_{i:02d}'] for i in range(count))
            if len(encoded) > 27000:
                raise ValueError
            inflater = zlib.decompressobj()
            raw = inflater.decompress(base64.b64decode(encoded, validate=True), 100001)
            if len(raw) > 100000 or not inflater.eof or inflater.unused_data:
                raise ValueError
            state = json.loads(raw)
            if not isinstance(state.get('staff_accounts'), dict) or len(state['staff_accounts']) > 50:
                raise ValueError
            return state, event['etag']
        except (KeyError, TypeError, ValueError, zlib.error) as exc:
            raise StaffError('スタッフ設定を読み取れません。管理者にご連絡ください', 503) from exc

    def write(self, state, etag):
        encoded = base64.b64encode(zlib.compress(json.dumps(state, ensure_ascii=False, separators=(',', ':')).encode(), 9)).decode()
        chunks = [encoded[i:i + 900] for i in range(0, len(encoded), 900)]
        if len(chunks) > 30:
            raise StaffError('スタッフ設定の保存容量を超えました', 409)
        private = {'source': SOURCE, 'parts': str(len(chunks)), **{f'data_{i:02d}': v for i, v in enumerate(chunks)}}
        body = {'id': STATE_ID, 'summary': '【La Danzaスタッフ設定】編集しないでください',
                'description': 'スタッフのログイン設定です。削除・変更しないでください。',
                'start': {'dateTime': '2000-01-01T00:00:00+09:00'}, 'end': {'dateTime': '2000-01-01T00:01:00+09:00'},
                'visibility': 'private', 'transparency': 'transparent', 'reminders': {'useDefault': False},
                'extendedProperties': {'private': private}}
        events = calendar.service().events()
        options = {'calendarId': calendar.calendar_for('スタジオ主催'), 'body': body, 'sendUpdates': 'none'}
        operation = events.update(eventId=STATE_ID, **options) if etag else events.insert(**options)
        if etag:
            operation.headers['If-Match'] = etag
        try:
            calendar.assert_calendar_writable(options['calendarId'])
            saved = operation.execute()
        except HttpError as exc:
            if exc.resp.status in (409, 412):
                raise Conflict from exc
            raise
        if saved.get('extendedProperties', {}).get('private') != private:
            raise StaffError('スタッフ設定の保存結果を確認できません。再読み込みしてください', 503)


store = AccountStore()


def transact(update):
    for _ in range(5):
        state, etag = store.read()
        changed = deepcopy(state)
        result = update(changed)
        if changed == state:
            return result
        try:
            store.write(changed, etag)
            return result
        except Conflict:
            continue
    raise StaffError('スタッフ設定が更新されています。再読み込みしてください', 409)


def owner(header):
    expected = os.getenv('ADMIN_TOKEN', '')
    return bool(expected) and hmac.compare_digest(header.encode(), expected.encode())


def serializer():
    key = os.getenv('ADMIN_TOKEN', '')
    if not key:
        raise StaffError('管理者の接続設定を確認してください', 503)
    return URLSafeTimedSerializer(key, salt='ladanza-staff-session-v1')


def public(account):
    return {**{k: account.get(k) for k in ('id', 'username', 'name', 'role', 'enabled', 'version')}, 'pending': bool(account.get('invite_nonce'))}


def resolve(state, actor):
    if actor.get('role') == 'owner':
        return {'id': 'owner', 'name': '管理者', 'role': 'owner'}
    found = state.get('staff_accounts', {}).get(actor.get('id'))
    if not found or not found.get('enabled') or found.get('version') != actor.get('version'):
        raise StaffError('ログインし直してください', 401)
    return public(found)


def authenticate(header):
    if owner(header):
        return {'id': 'owner', 'name': '管理者', 'role': 'owner'}
    if not header.startswith('ldstaff.') or len(header) > 2048:
        raise StaffError('ログイン情報を確認してください', 401)
    try:
        actor = serializer().loads(header[8:], max_age=SESSION_SECONDS)
        if not isinstance(actor, dict) or set(actor) != {'id', 'version'}:
            raise BadSignature('Invalid session')
    except BadSignature as exc:
        raise StaffError('ログインの有効期限が切れました。ログインし直してください', 401) from exc
    return resolve(store.read()[0], actor)


def session(account):
    return 'ldstaff.' + serializer().dumps({'id': account['id'], 'version': account['version']})


def login(username, password, address):
    if not isinstance(username, str) or not isinstance(password, str) or len(username) > 40 or len(password) > 200:
        raise StaffError('ログインIDとパスワードを確認してください', 401)
    username = username.strip().lower()
    keys = ('ip:' + (address or 'unknown'), 'user:' + username)
    current = time.monotonic()
    with _attempt_lock:
        for key in keys:
            count, started = _attempts.get(key, (0, current))
            if current - started >= 600:
                count, started = 0, current
            if count >= 10:
                raise StaffError('ログイン試行が続いています。10分ほど待ってからお試しください', 429)
            _attempts[key] = (count + 1, started)
            _attempts.move_to_end(key)
        while len(_attempts) > 2000:
            _attempts.popitem(last=False)
    state, _ = store.read()
    account = next((a for a in state['staff_accounts'].values() if a['username'] == username), None)
    if not account or not account.get('enabled') or not check_password_hash(account['password_hash'], password):
        raise StaffError('ログインIDとパスワードを確認してください', 401)
    with _attempt_lock:
        for key in keys:
            _attempts.pop(key, None)
    return {'token': session(account), 'actor': public(account), 'expires_in': SESSION_SECONDS}


def clean(value, label, maximum, *, required=True, multiline=False):
    if not isinstance(value, str):
        raise StaffError(label + 'を確認してください')
    value = value.strip()
    if (required and not value) or len(value) > maximum or any(ord(c) < 32 and not (multiline and c in '\n\t') for c in value):
        raise StaffError(label + 'は' + str(maximum) + '文字以内で入力してください')
    return value


def password_hash(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 200 or value.isspace():
        raise StaffError('パスワードは10〜200文字で設定してください')
    return generate_password_hash(value)


def save_account(payload, account_id=None):
    if not isinstance(payload, dict):
        raise StaffError('スタッフの入力内容を確認してください')
    username = clean(payload.get('username'), 'ログインID', 40).lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,39}', username):
        raise StaffError('ログインIDは半角英数字など3〜40文字で入力してください')
    name = clean(payload.get('name'), 'お名前', 80)
    hashed = password_hash(payload.get('password')) if not account_id or payload.get('password') else None
    new_id = account_id or secrets.token_hex(16)
    def update(state):
        accounts = state['staff_accounts']
        old = accounts.get(new_id)
        if account_id and not old:
            raise StaffError('スタッフが見つかりません', 404)
        if old and payload.get('expected_version') != old['version']:
            raise StaffError('スタッフ設定が更新されています。再読み込みしてください', 409)
        if not old and len(accounts) >= 50:
            raise StaffError('スタッフは50名まで登録できます')
        if any(a['username'] == username and a['id'] != new_id for a in accounts.values()):
            raise StaffError('このログインIDは使われています', 409)
        account = {'id': new_id, 'username': username, 'name': name, 'role': 'reception',
                   'enabled': payload.get('enabled', True) is True, 'version': (old or {}).get('version', 0) + 1,
                   'password_hash': hashed or old['password_hash'], 'updated_at': datetime.now(JST).isoformat()}
        accounts[new_id] = account
        return public(account)
    return transact(update)


def change_password(actor, payload):
    hashed = password_hash(payload.get('new_password'))
    previous = payload.get('current_password', '')
    if not isinstance(previous, str) or len(previous) > 200:
        raise StaffError('現在のパスワードを確認してください')
    def update(state):
        current = resolve(state, actor)
        if current['role'] == 'owner':
            raise StaffError('管理者パスワードはサーバー設定で管理しています', 403)
        account = state['staff_accounts'][current['id']]
        if not check_password_hash(account['password_hash'], previous):
            raise StaffError('現在のパスワードを確認してください', 403)
        account.update(password_hash=hashed, version=account['version'] + 1, updated_at=datetime.now(JST).isoformat())
        return {'token': session(account), 'actor': public(account)}
    return transact(update)


def invite_serializer():
    key = os.getenv('ADMIN_TOKEN', '')
    if not key:
        raise StaffError('管理者の接続設定を確認してください', 503)
    return URLSafeSerializer(key, salt='ladanza-staff-invitation-v1')


def invitation(account):
    if not account.get('invite_nonce'):
        return None
    value = invite_serializer().dumps({'id': account['id'], 'nonce': account['invite_nonce']})
    base = os.getenv('PUBLIC_URL', 'https://ladanza-booking.onrender.com').rstrip('/')
    return {'url': base + '/staff/start#' + value, 'expires_at': account['invite_expires_at']}


def invite_account(payload, account_id=None):
    if not isinstance(payload, dict):
        raise StaffError('お名前とログインIDを確認してください')
    name = clean(payload.get('name'), 'お名前', 80)
    username = clean(payload.get('username'), 'ログインID', 40).lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,39}', username):
        raise StaffError('ログインIDは半角英数字など3〜40文字で入力してください')
    new_id, nonce = account_id or secrets.token_hex(16), secrets.token_hex(24)
    def update(state):
        accounts = state['staff_accounts']
        old = accounts.get(new_id)
        if account_id and (not old or not old.get('invite_nonce')):
            raise StaffError('このスタッフの招待は完了済みです。設定画面を確認してください', 409)
        if old and payload.get('expected_version') != old['version']:
            raise StaffError('スタッフ設定が更新されています。再読み込みしてください', 409)
        if not old and len(accounts) >= 50:
            raise StaffError('スタッフは50名まで登録できます')
        if any(a['username'] == username and a['id'] != new_id for a in accounts.values()):
            raise StaffError('このログインIDは使われています', 409)
        account = {'id': new_id, 'username': username, 'name': name, 'role': 'reception', 'enabled': False,
                   'version': (old or {}).get('version', 0) + 1, 'password_hash': '', 'invite_nonce': nonce,
                   'invite_expires_at': (datetime.now(JST) + timedelta(days=7)).isoformat(),
                   'updated_at': datetime.now(JST).isoformat()}
        accounts[new_id] = account
        return {**public(account), 'invitation': invitation(account)}
    return transact(update)


def invitation_payload(token):
    if not isinstance(token, str) or len(token) > 1000:
        raise StaffError('招待リンクを確認してください', 400)
    try:
        item = invite_serializer().loads(token)
        if not isinstance(item, dict) or set(item) != {'id', 'nonce'} or not all(isinstance(v, str) for v in item.values()):
            raise ValueError
        return item
    except (BadSignature, ValueError, TypeError) as exc:
        raise StaffError('招待リンクが無効、使用済み、または期限切れです。管理者に再発行をご依頼ください', 400) from exc


def invited_account(state, token):
    if not isinstance(token, str) or len(token) > 1000:
        raise StaffError('招待リンクを確認してください', 400)
    try:
        item = invitation_payload(token)
        account = state['staff_accounts'].get(item['id'])
        if (not account or not account.get('invite_nonce') or not hmac.compare_digest(item.get('nonce', ''), account['invite_nonce'])
                or datetime.fromisoformat(account['invite_expires_at']) <= datetime.now(JST)):
            raise ValueError
    except (BadSignature, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise StaffError('招待リンクが無効、使用済み、または期限切れです。管理者に再発行をご依頼ください', 400) from exc
    return account


def inspect_invitation(token):
    invitation_payload(token)
    account = invited_account(store.read()[0], token)
    return {'name': account['name'], 'username': account['username'], 'expires_at': account['invite_expires_at']}


def activate_invitation(token, password):
    # Verify the invitation before remote reads, hashing or changing any account.
    invitation_payload(token)
    invited_account(store.read()[0], token)
    hashed = password_hash(password)
    def update(state):
        account = invited_account(state, token)
        account.update(password_hash=hashed, enabled=True, version=account['version'] + 1, updated_at=datetime.now(JST).isoformat())
        account.pop('invite_nonce')
        account.pop('invite_expires_at')
        return public(account)
    return transact(update)
