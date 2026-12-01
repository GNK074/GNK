from datetime import timedelta

import fakeredis
import httpx
import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.brokers import management as broker, management_oauth as oauth, postbacks
from app.brokers.dhan import account_snapshot, managed_consent as dhan_consent
from app.brokers.individual.verifiers import DhanVerifier, UpstoxVerifier
from app.core.config import now, settings
from app.database.session import db
from app.execution.gnk_live import router as live_trading
from app.models.identity import Audit, LoginSession, User
from app.models.trading import PlatformControl, RiskConfiguration
from app.notifications.inbox import router as inbox
from app.security.authentication import cookies


@pytest.fixture
def workspace(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    for model in (User, LoginSession, Audit, broker.Account, broker.Event, broker.ManagedDhanApp, RiskConfiguration, PlatformControl):
        model.__table__.create(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as s:
        for name in ('alice', 'bob'):
            s.add(User(id=name, email=name + '@example.test', password='fixture', name=name, verified=True))
            s.add(LoginSession(id=name, user_id=name, refresh_hash=name, csrf=name, agent='test',
                               expires=now() + timedelta(minutes=15), mfa_complete=True))

    def session():
        with factory() as s:
            yield s

    app = FastAPI()
    app.include_router(broker.router)
    app.include_router(account_snapshot.router)
    app.include_router(live_trading)
    app.include_router(postbacks.router)
    app.include_router(inbox)
    app.dependency_overrides[db] = session
    monkeypatch.setattr(settings, 'broker_management_enabled', True)
    monkeypatch.setattr(settings, 'broker_management_approved', 'upstox')
    monkeypatch.setattr(settings, 'frontend_url', 'https://example.test')
    monkeypatch.setattr(settings, 'broker_upstox_oauth_key', 'mock-app')
    monkeypatch.setattr(settings, 'broker_upstox_oauth_secret', broker.SecretStr('mock-secret'))
    monkeypatch.setattr(broker, 'limit', lambda *args: None)
    monkeypatch.setattr(broker, 'step_up', lambda *args: None)
    monkeypatch.setattr(oauth, 'limit', lambda *args: None)
    monkeypatch.setattr(oauth, 'cache', fakeredis.FakeRedis())
    monkeypatch.setattr(dhan_consent, 'limit', lambda *args: None)
    monkeypatch.setattr(dhan_consent, 'cache', fakeredis.FakeRedis())
    monkeypatch.setattr(postbacks, 'limit', lambda *args: None)
    monkeypatch.setattr(postbacks, 'cache', fakeredis.FakeRedis())

    def profile(request):
        assert request.method == 'GET' and str(request.url) == 'https://api.upstox.com/v2/user/profile'
        token = request.headers['Authorization']
        if token == 'Bearer timeout':
            raise httpx.ReadTimeout('private upstream details')
        if token == 'Bearer throttled':
            return httpx.Response(429, json={'error': 'private upstream details'})
        if token != 'Bearer test-provider-token':
            return httpx.Response(401)
        return httpx.Response(200, json={'status': 'success', 'data': {'user_id': 'ABCD1234', 'is_active': True}})

    monkeypatch.setitem(broker.VERIFIERS, 'upstox', lambda: UpstoxVerifier(transport=httpx.MockTransport(profile)))

    def browser(name):
        client = TestClient(app, base_url='https://example.test')
        with factory() as s:
            response = Response()
            cookies(response, s.get(User, name), s.get(LoginSession, name), 'fixture-refresh')
        for header in response.headers.getlist('set-cookie'):
            key, value = header.split(';')[0].split('=', 1)
            client.cookies.set(key, value, path='/api/v1')
        client.headers['X-CSRF-Token'] = name
        return client

    yield factory, browser
    engine.dispose()


BASE = '/api/v1/brokers'
PROOF = {'current_password': 'test-password', 'code': '123456'}
DETAILS = {'client_id': 'ABCD1234', 'nickname': 'Personal', 'consent_accepted': True,
           'consent_version': broker.CONSENT_VERSION}
PAYLOAD = dict(**DETAILS, broker='upstox', credentials={'access_token': 'test-provider-token'})


def test_owner_mfa_routes_encryption_and_revoke(workspace, monkeypatch):
    factory, browser = workspace
    alice, bob = browser('alice'), browser('bob')
    assert len(alice.get(BASE).json()['items']) == 10
    assert alice.post(BASE + '/accounts', headers={'X-CSRF-Token': 'wrong'}, json=PAYLOAD).status_code == 403
    response = alice.post(BASE + '/accounts', json=PAYLOAD)
    assert response.status_code == 201
    assert 'test-provider-token' not in response.text
    account = response.json()
    assert account['client_id'] == '••••1234'
    path = BASE + '/accounts/' + account['id']
    assert bob.get(path).status_code == 404
    assert bob.get(path + '/history').status_code == 404
    assert bob.get(BASE + '/accounts').json() == {'items': []}
    assert bob.post(BASE + '/accounts', json=PAYLOAD).status_code == 409
    assert alice.post(path + '/validate').status_code == 200
    assert alice.patch(path, json=dict(PROOF, nickname='Primary', make_default=True)).json()['is_default']
    assert alice.get(path + '/history').json()['items'][-1]['consent_version'] == broker.CONSENT_VERSION
    assert 'A broker account was connected.' in alice.get('/api/v1/notifications').text
    with factory() as s:
        stored = s.get(broker.Account, account['id'])
        assert stored.ciphertext and 'test-provider-token' not in stored.ciphertext
        with pytest.raises(ValueError):
            broker.open_credentials('bob', stored.id, stored.ciphertext)
    monkeypatch.setattr(broker, 'revoke_upstox', lambda token: 'revoked' if token == 'test-provider-token' else 'failed')
    assert alice.post(path + '/disconnect', headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert bob.post(path + '/disconnect').status_code == 404
    assert alice.post(path + '/disconnect').json() == {'status': 'DISCONNECTED', 'revocation': 'revoked'}
    assert alice.post(path + '/validate').status_code == 409
    with factory() as s:
        stored = s.get(broker.Account, account['id'])
        assert stored.ciphertext is None and stored.default_slot is None
    assert alice.request('DELETE', path, json=PROOF).status_code == 200
    assert alice.get(path).status_code == 404


@pytest.mark.parametrize(('token', 'status_code', 'message'), [
    ('invalid', 422, 'rejected the access token'),
    ('timeout', 503, 'could not be reached'),
    ('throttled', 429, 'limiting verification requests'),
])
def test_failed_provider_verification_does_not_create_account(workspace, token, status_code, message):
    factory, browser = workspace
    response = browser('alice').post(BASE + '/accounts', json=dict(PAYLOAD, credentials={'access_token': token}))
    assert response.status_code == status_code
    assert message in response.json()['detail']
    assert 'private upstream details' not in response.text
    with factory() as s:
        assert s.scalar(select(broker.Account)) is None


def test_expired_and_disabled_are_reported(workspace, monkeypatch):
    factory, browser = workspace
    alice = browser('alice')
    account = alice.post(BASE + '/accounts', json=PAYLOAD).json()
    path = BASE + '/accounts/' + account['id']
    with factory.begin() as s:
        s.get(broker.Account, account['id']).expires_at = now() - timedelta(seconds=1)
    assert alice.get(path + '/health').json()['status'] == 'SESSION_EXPIRED'
    assert alice.post(path + '/validate').status_code == 409
    monkeypatch.setattr(settings, 'broker_management_approved', '')
    assert alice.get(path).json()['status'] == 'DISABLED'


def oauth_state(client):
    from urllib.parse import parse_qs, urlsplit

    response = client.post(BASE + '/upstox/authorize', json=DETAILS)
    assert response.status_code == 200
    assert 'HttpOnly' in response.headers['set-cookie'] and 'Secure' in response.headers['set-cookie']
    return parse_qs(urlsplit(response.json()['authorization_url']).query)['state'][0]


def test_oauth_browser_binding_and_replay(workspace, monkeypatch):
    _, browser = workspace
    alice, bob = browser('alice'), browser('bob')
    exchanged = []
    monkeypatch.setattr(oauth, 'exchange', lambda record, code: exchanged.append(code) or 'test-provider-token')
    state = oauth_state(alice)
    path = BASE + '/upstox/callback'
    location = lambda client, **query: client.get(path, params=query, follow_redirects=False).headers['location']
    assert location(bob, state=state, code='code').endswith('=failed')
    assert location(alice, state='x' * 43, code='code').endswith('=failed')
    assert '?broker_auth=connected&account=' in location(alice, state=state, code='code')
    assert location(alice, state=state, code='code').endswith('=failed')
    assert exchanged == ['code']


def test_oauth_cancel_and_revoked_gnk_session(workspace, monkeypatch):
    factory, browser = workspace
    alice = browser('alice')
    path = BASE + '/upstox/callback'
    state = oauth_state(alice)
    assert alice.get(path, params={'state': state, 'error': 'access_denied'}, follow_redirects=False).headers['location'].endswith('=cancelled')
    state = oauth_state(alice)
    with factory.begin() as s:
        s.get(LoginSession, 'alice').revoked = True
    assert alice.get(path, params={'state': state, 'code': 'code'}, follow_redirects=False).headers['location'].endswith('=failed')


def test_real_step_up_rejects_a_reused_code(workspace, monkeypatch):
    import time

    from app.security.authentication import hasher
    from app.security.encryption import encrypt
    from app.security.mfa import totp
    from app.security.mfa_recovery import step_up

    factory, browser = workspace
    alice = browser('alice')
    monkeypatch.setattr(broker, 'step_up', step_up)
    secret = 'JBSWY3DPEHPK3PXP'
    with factory.begin() as s:
        user = s.get(User, 'alice')
        user.password = hasher.hash('test-password')
        user.mfa_enabled = True
        user.mfa_secret = encrypt(secret)
    created = alice.post(BASE + '/accounts', json=PAYLOAD)
    assert created.status_code == 201
    path = BASE + '/accounts/' + created.json()['id']
    payload = {'nickname': 'Edited', 'current_password': 'test-password',
               'code': totp(secret, int(time.time() // 30))}
    assert alice.patch(path, json=dict(payload, current_password='wrong')).status_code == 401
    assert alice.patch(path, json=payload).status_code == 200
    reused = alice.patch(path, json=payload)
    assert reused.status_code == 401
    assert 'already been used' in reused.text


def test_oauth_expired_ticket_never_exchanges_a_code(workspace, monkeypatch):
    _, browser = workspace
    alice = browser('alice')
    state = oauth_state(alice)
    keys = oauth.cache.keys('broker:upstox:*')
    assert len(keys) == 1 and oauth.cache.ttl(keys[0]) > 0
    oauth.cache.pexpire(keys[0], 0)

    def unexpected_exchange(*args):
        pytest.fail('Expired OAuth ticket must not reach the broker')

    monkeypatch.setattr(oauth, 'exchange', unexpected_exchange)
    response = alice.get(BASE + '/upstox/callback', params={'state': state, 'code': 'code'}, follow_redirects=False)
    assert response.headers['location'].endswith('=failed')


def test_dhan_snapshot_is_owner_scoped_and_read_only(workspace, monkeypatch):
    from app.brokers.dhan.client import DhanClient
    from app.security.encryption import seal_credentials

    factory, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    monkeypatch.setattr(account_snapshot, 'limit', lambda *args: None)
    monkeypatch.setattr(account_snapshot, 'sleep', lambda *args: None)
    with factory.begin() as s:
        s.add(broker.Account(id='dhan-owned', user_id='alice', broker='dhan', status='CONNECTED',
                             masked_client_id='••••7787', expires_at=now() + timedelta(minutes=30),
                             ciphertext=seal_credentials('alice', 'dhan-owned',
                                                         {'client_id': 'test7787', 'access_token': 'private-token'})))

    requests = []
    def respond(request):
        assert request.method == 'GET'
        assert request.headers['access-token'] == 'private-token'
        requests.append(request.url.path)
        if request.url.path == '/v2/positions':
            return httpx.Response(403, json={'error': 'private-error'})
        if request.url.path == '/v2/fundlimit':
            return httpx.Response(200, json={'availabelBalance': 42, 'dhanClientId': 'private-id'})
        return httpx.Response(200, json=[{'tradingSymbol': 'TEST', 'accessToken': 'private-token'}])

    monkeypatch.setattr(account_snapshot, 'DhanClient', lambda client_id, token: DhanClient(
        client_id, token, transport=httpx.MockTransport(respond)))
    path = BASE + '/accounts/dhan-owned/dhan-snapshot'
    alice, bob = browser('alice'), browser('bob')
    assert bob.get(path).status_code == 404
    assert not requests
    result = alice.get(path)
    assert result.status_code == 200
    assert 'private-' not in result.text
    sections = result.json()['sections']
    assert set(sections) == {'orders', 'positions', 'trades', 'holdings', 'funds'}
    assert sections['holdings']['data'] == [{'tradingSymbol': 'TEST'}]
    assert sections['funds']['data'] == {'availabelBalance': 42}
    assert 'error' in sections['positions']
    assert set(requests) == {'/v2/orders', '/v2/positions', '/v2/trades', '/v2/holdings', '/v2/fundlimit'}
    with factory.begin() as s:
        s.get(broker.Account, 'dhan-owned').expires_at = now() - timedelta(seconds=1)
    requests.clear()
    assert alice.get(path).status_code == 409
    assert not requests


def test_dhan_sync_reuses_managed_connection_and_reports_account_risk(workspace, monkeypatch):
    from app.brokers.dhan.client import DhanClient
    from app.security.encryption import seal_credentials

    factory, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    monkeypatch.setattr(account_snapshot, 'limit', lambda *args: None)
    monkeypatch.setattr(account_snapshot, 'sleep', lambda *args: None)
    with factory.begin() as s:
        for account_id, owner, default_slot in [('first', 'alice', None), ('primary', 'alice', 1),
                                                ('other-user', 'bob', 1)]:
            s.add(broker.Account(
                id=account_id, user_id=owner, broker='dhan', status='CONNECTED',
                default_slot=default_slot, masked_client_id='masked',
                ciphertext=seal_credentials(owner, account_id, {
                    'client_id': account_id, 'access_token': 'token-' + account_id,
                }),
            ))
        s.add(RiskConfiguration(user_id='alice', max_quantity=17, kill_switch=True))

    tokens = []
    external_order = {'orderId': 'external-1', 'orderStatus': 'TRADED'}
    position = {'netQty': -2, 'realizedProfit': '-2.75', 'unrealizedProfit': '5.25'}
    unavailable = {}

    def respond(request):
        assert request.method == 'GET'
        tokens.append(request.headers['access-token'])
        path = request.url.path
        if path in unavailable:
            return httpx.Response(unavailable[path])
        data = {'/v2/orders': [external_order], '/v2/positions': [position],
                '/v2/fundlimit': {'availabelBalance': 420}}
        return httpx.Response(200, json=data.get(path, []))

    monkeypatch.setattr(account_snapshot, 'DhanClient', lambda client_id, token: DhanClient(
        client_id, token, transport=httpx.MockTransport(respond)))
    path = BASE + '/dhan/account-sync'
    assert browser('bob').get(path, params={'account_id': 'primary'}).status_code == 404
    assert not tokens
    alice = browser('alice')
    response = alice.get(path)
    assert response.status_code == 200, response.text
    assert 'token-' not in response.text
    result = response.json()
    assert result['account_id'] == 'primary'
    assert {row['id'] for row in result['accounts']} == {'first', 'primary'}
    assert tokens == ['token-primary'] * 5
    snapshot = result['snapshot']
    assert snapshot['sections']['orders']['data'] == [external_order]
    assert snapshot['sections']['positions']['data'] == [position]
    assert snapshot['risk']['realized_pnl'] == '-2.75'
    assert snapshot['risk']['unrealized_pnl'] == '5.25'
    assert snapshot['risk']['limits']['max_quantity'] == '17'
    assert snapshot['risk']['user_stop'] and snapshot['risk']['platform_stop']

    assert alice.get('/api/v1/gnk/live/status').json()['enabled'] is False

    unavailable['/v2/positions'] = 403
    tokens.clear()
    external_order['orderId'] = 'external-2'
    response = alice.get(path, params={'account_id': 'first'})
    assert response.status_code == 200, response.text
    assert tokens == ['token-first'] * 5
    snapshot = response.json()['snapshot']
    assert snapshot['sections']['orders']['data'] == [external_order]
    assert 'error' in snapshot['sections']['positions']
    assert snapshot['risk']['realized_pnl'] is None

    unavailable['/v2/orders'] = 401
    response = alice.get(path)
    assert response.status_code == 409
    assert 'snapshot' not in response.json()

    def disconnect_during_read(*args):
        with factory.begin() as s:
            s.get(broker.Account, 'primary').status = 'DISCONNECTED'
        return {}

    monkeypatch.setattr(account_snapshot, 'snapshot', disconnect_during_read)
    assert alice.get(path).status_code == 409
    with factory.begin() as s:
        s.get(broker.Account, 'first').expires_at = now() - timedelta(seconds=1)
    assert alice.get(path).json() == {'accounts': [], 'account_id': None, 'snapshot': None}


def test_bulk_disconnect_clears_only_the_signed_in_users_connections(workspace, monkeypatch):
    from app.security.encryption import seal_credentials

    factory, browser = workspace
    with factory.begin() as s:
        for user, provider in [('alice', 'dhan'), ('alice', 'zerodha'), ('bob', 'upstox')]:
            account_id = user + '-' + provider
            s.add(broker.Account(id=account_id, user_id=user, broker=provider, status='CONNECTED',
                                 masked_client_id='••••7787', expires_at=now() + timedelta(minutes=30),
                                 default_slot=1 if provider == 'dhan' else None,
                                 ciphertext=seal_credentials(user, account_id,
                                                             {'access_token': provider + '-token', 'api_key': 'fixture'})))
    revoked = []

    def revoke_zerodha(api_key, token):
        with factory() as s:
            assert s.get(broker.Account, 'alice-zerodha').ciphertext is None
        revoked.append((api_key, token))
        return 'revoked'

    monkeypatch.setattr(broker, 'revoke_zerodha', revoke_zerodha)
    alice = browser('alice')
    path = BASE + '/accounts/disconnect-all'
    assert alice.post(path, headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert alice.post(path).json() == dict(disconnected=2, revoked=1, manual=1, failed=0)
    assert alice.post(path).json() == dict(disconnected=0, revoked=0, manual=0, failed=0)
    assert revoked == [('fixture', 'zerodha-token')]
    with factory() as s:
        assert s.get(broker.Account, 'alice-dhan').default_slot is None
        assert s.get(broker.Account, 'bob-upstox').ciphertext is not None


def test_dhan_postback_rotation_and_owner_bound_delivery(workspace, monkeypatch):
    from urllib.parse import urlsplit

    from app.core.config import digest

    factory, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    alice, bob = browser('alice'), browser('bob')
    client_id = '1234567787'
    endpoint = BASE + '/dhan/postback-url'
    assert alice.post(endpoint, json={'client_id': client_id}, headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    first = alice.post(endpoint, json={'client_id': client_id})
    assert first.status_code == 200
    old_path = urlsplit(first.json()['url']).path
    path = urlsplit(alice.post(endpoint, json={'client_id': client_id}).json()['url']).path
    assert path != old_path and path.startswith('/api/broker/postback/')
    body = {'dhanClientId': client_id, 'orderId': 'private-field'}
    assert bob.post(path, json=body).status_code == 404

    with factory.begin() as s:
        s.add(broker.Account(id='test-dhan', user_id='alice', broker='dhan', status='CONNECTED',
                             broker_identity=digest(client_id), masked_client_id='••••7787',
                             expires_at=now() + timedelta(hours=1)))
    assert bob.post(old_path, json=body).status_code == 404
    assert bob.post(path, json={'dhanClientId': '555'}).status_code == 404
    assert bob.post(path, content=b'x' * 17000).status_code == 413
    assert bob.post(path, json=body).status_code == 204
    assert not any(b'private-field' in (postbacks.cache.get(key) or b'') for key in postbacks.cache.keys())
    status_route = BASE + '/accounts/test-dhan/postback-status'
    assert alice.get(status_route).json()['last_received_at']
    assert bob.get(status_route).status_code == 404

    assert alice.post(BASE + '/accounts/test-dhan/disconnect').status_code == 200
    assert bob.post(path, json=body).status_code == 404


def test_upstox_registration_url_is_available_before_hosted_approval(workspace, monkeypatch):
    _, browser = workspace
    alice = browser('alice')
    monkeypatch.setattr(settings, 'broker_upstox_oauth_key', '')
    result = alice.get(BASE).json()
    upstox = next(row for row in result['items'] if row['id'] == 'upstox')
    assert upstox['callback_registration_url'] == 'https://example.test/api/v1/brokers/upstox/callback'
    assert upstox['callback_url'] is None and not upstox['oauth']
    assert alice.post(BASE + '/upstox/authorize', json=DETAILS).status_code == 404
    monkeypatch.setattr(settings, 'frontend_url', 'http://localhost:8080')
    items = alice.get(BASE).json()['items']
    assert not any(row['callback_registration_url'] for row in items)


def test_kite_hosted_callback_is_browser_bound_and_stores_verified_token(workspace, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from app.brokers.individual.verifiers import ZerodhaVerifier

    _, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', 'zerodha')
    monkeypatch.setattr(settings, 'broker_zerodha_oauth_key', 'kite-test-key')
    monkeypatch.setattr(settings, 'broker_zerodha_oauth_secret', broker.SecretStr('kite-test-secret'))
    monkeypatch.setattr(oauth, 'exchange', lambda record, code: 'kite-token')
    monkeypatch.setitem(broker.VERIFIERS, 'zerodha', lambda: ZerodhaVerifier(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={'status': 'success', 'data': {'user_id': 'ABCD1234'}}))))
    alice, bob = browser('alice'), browser('bob')
    started = alice.post(BASE + '/zerodha/authorize', json=DETAILS)
    assert started.status_code == 200
    authorization = urlsplit(started.json()['authorization_url'])
    assert authorization.netloc == 'kite.zerodha.com'
    state = parse_qs(parse_qs(authorization.query)['redirect_params'][0])['state'][0]
    route = BASE + '/zerodha/callback'
    params = {'state': state, 'request_token': 'kite-request'}
    assert 'broker_auth=failed' in bob.get(route, params=params, follow_redirects=False).headers['location']
    success = alice.get(route, params=params, follow_redirects=False)
    assert 'broker_auth=connected' in success.headers['location']
    assert 'kite-request' not in success.headers['location']
    assert 'broker_auth=failed' in alice.get(route, params=params, follow_redirects=False).headers['location']


@pytest.mark.parametrize('provider', ['zerodha', 'upstox'])
def test_additional_postback_requires_matching_broker_and_account(workspace, monkeypatch, provider):
    from urllib.parse import urlsplit

    from app.core.config import digest

    factory, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', 'zerodha,upstox')
    monkeypatch.setattr(settings, 'broker_zerodha_oauth_secret', broker.SecretStr('app-secret'))
    alice = browser('alice')
    with factory.begin() as session:
        session.add(broker.Account(id='test-account', user_id='alice', broker=provider, status='CONNECTED',
                                   broker_identity=digest('ABC123'), masked_client_id='••••C123',
                                   expires_at=now() + timedelta(hours=1)))
    registration = alice.post(BASE + '/' + provider + '/postback-url', json={'client_id': 'ABC123'})
    assert registration.status_code == 200
    path = urlsplit(registration.json()['url']).path
    assert path.startswith('/api/broker/postback/' + provider + '/')
    body = {'user_id': 'ABC123'}
    if provider == 'zerodha':
        body.update(order_id='order', order_timestamp='time', checksum='wrong')
        assert alice.post(path, json=body).status_code == 404
        body['checksum'] = digest('ordertimeapp-secret')
    assert alice.post(path, json=dict(body, user_id='WRONG')).status_code == 404
    assert alice.post(path, json=body).status_code == 204
    assert alice.get(BASE + '/accounts/test-account/postback-status').json()['last_received_at']

def test_shared_sync_selects_only_the_signed_in_users_broker(workspace, monkeypatch):
    from app.brokers import account_readers
    from app.security.encryption import seal_credentials

    factory, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan,zerodha,upstox')
    monkeypatch.setattr(account_snapshot, 'limit', lambda *args: None)
    with factory.begin() as s:
        for user, provider in [('alice', 'zerodha'), ('alice', 'upstox'), ('bob', 'dhan')]:
            s.add(broker.Account(
                id=provider, user_id=user, broker=provider, masked_client_id='masked', status='CONNECTED',
                default_slot=1 if provider == 'zerodha' else None,
                ciphertext=seal_credentials(user, provider, {'access_token': provider, 'api_key': 'kite'}),
            ))

    def read(provider, credentials):
        assert credentials['access_token'] == provider
        sections = {key: {'data': []} for key in account_readers.SECTIONS}
        sections['orders']['data'] = [{'orderId': provider + '-external'}]
        return sections

    monkeypatch.setattr(account_readers, 'snapshot', read)
    alice = browser('alice')
    path = BASE + '/account-sync'
    assert alice.get(path, params={'account_id': 'dhan'}).status_code == 404
    response = alice.get(path)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['account_id'] == 'zerodha'
    assert {account['broker'] for account in result['accounts']} == {'zerodha', 'upstox'}
    response = alice.get(path, params={'account_id': 'upstox'})
    assert response.json()['snapshot']['sections']['orders']['data'] == [{'orderId': 'upstox-external'}]
    assert alice.get(BASE + '/dhan/account-sync', params={'account_id': 'zerodha'}).status_code == 409

def test_five_paisa_connects_and_reuses_exchanged_session_for_reads(workspace, monkeypatch):
    from app.brokers import account_readers
    from app.brokers.individual.verifiers import FivePaisaVerifier

    _, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', '5paisa')
    monkeypatch.setattr(account_snapshot, 'limit', lambda *args: None)

    def exchange(request):
        assert request.method == 'POST'
        assert request.url.path.endswith('/GetAccessToken')
        return httpx.Response(200, json={'head': {'Status': 0}, 'body': {
            'Status': 0, 'ClientCode': '50000123', 'AccessToken': 'test-session',
        }})

    monkeypatch.setitem(broker.VERIFIERS, '5paisa', lambda: FivePaisaVerifier(
        transport=httpx.MockTransport(exchange)))

    def read(provider, credentials, sections=account_readers.SECTIONS):
        assert provider == '5paisa'
        assert credentials == {'app_key': 'app-key', 'access_token': 'test-session', 'client_id': '50000123'}
        return {section: {'data': {'availableBalance': 100} if section == 'funds' else []}
                for section in sections}

    monkeypatch.setattr(account_readers, 'snapshot', read)
    alice = browser('alice')
    response = alice.post(BASE + '/accounts', json={
        **DETAILS, 'broker': '5paisa', 'client_id': '50000123',
        'credentials': {'app_key': 'app-key', 'user_id': 'api-user',
                        'encryption_key': 'private-key', 'request_token': 'single-use'},
    })
    assert response.status_code == 201, response.text
    account_id = response.json()['id']
    assert alice.post(f'{BASE}/accounts/{account_id}/validate').status_code == 200
    response = alice.get(BASE + '/account-sync')
    assert response.status_code == 200, response.text
    assert response.json()['account_id'] == account_id
    assert response.json()['snapshot']['sections']['funds']['data'] == {'availableBalance': 100}
    assert 'test-session' not in response.text


def test_upstox_uses_verified_ucc_when_optional_field_is_blank(workspace):
    factory, browser = workspace
    alice = browser('alice')
    path = BASE + '/accounts'
    wrong = alice.post(path, json=dict(PAYLOAD, client_id='another-user'))
    assert wrong.status_code == 422
    assert 'different user ID' in wrong.json()['detail']
    response = alice.post(path, json=dict(PAYLOAD, client_id='', credentials={
        'access_token': 'Bearer test-provider-token',
    }))
    assert response.status_code == 201, response.text
    account = response.json()
    assert account['client_id'].endswith('1234')
    assert alice.post(path + '/' + account['id'] + '/validate').status_code == 200
    with factory() as session:
        from app.security.encryption import open_credentials
        row = session.get(broker.Account, account['id'])
        assert open_credentials('alice', row.id, row.ciphertext)['client_id'] == 'ABCD1234'

def test_dhan_app_consent_saves_encrypted_setup_and_uses_one_time_callback(workspace, monkeypatch):
    factory, browser = workspace
    monkeypatch.setattr(settings, 'dhan_oauth_enabled', True)
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    alice, bob = browser('alice'), browser('bob')
    calls = []

    def dhan_request(method, path, query, credentials):
        assert credentials == {'client_id': '12345678', 'app_id': 'fixture-key', 'app_secret': 'fixture-secret'}
        calls.append((method, path, query))
        if method == 'POST':
            return {'status': 'success', 'consentAppId': 'fixture-consent'}
        return {'dhanClientId': '12345678', 'accessToken': 'fixture-access-token'}

    def profile(request):
        assert request.url.path == '/v2/profile'
        assert request.headers['access-token'] == 'fixture-access-token'
        return httpx.Response(200, json={'dhanClientId': '12345678', 'tokenValidity': (now() + timedelta(hours=1)).isoformat()})

    monkeypatch.setattr(dhan_consent, 'dhan_request', dhan_request)
    monkeypatch.setitem(broker.VERIFIERS, 'dhan', lambda: DhanVerifier(transport=httpx.MockTransport(profile)))
    catalog = alice.get(BASE).json()['items']
    assert next(item for item in catalog if item['id'] == 'dhan')['app_consent_callback_url'] == 'https://example.test' + dhan_consent.CALLBACK
    payload = {'client_id': '12345678', 'app_id': 'fixture-key', 'app_secret': 'fixture-secret', 'nickname': 'Personal'}
    saved = alice.put(BASE + '/dhan/setup', json=payload)
    assert saved.status_code == 200
    assert 'fixture-key' not in saved.text and 'fixture-secret' not in saved.text and '12345678' not in saved.text
    draft = saved.json()
    setup_id = draft['id']
    assert draft['status'] == 'INACTIVE'
    assert alice.get(BASE + '/dhan/setups').json()['items'] == [draft]
    assert bob.get(BASE + '/dhan/setups').json()['items'] == []
    assert bob.delete(BASE + '/dhan/setup/' + setup_id).status_code == 404
    with factory() as s:
        setup = s.get(broker.ManagedDhanApp, setup_id)
        assert 'fixture-secret' not in setup.ciphertext
        assert s.scalar(select(broker.Account)) is None

    consent = {'consent_accepted': True, 'consent_version': broker.CONSENT_VERSION}
    start_url = BASE + '/dhan/setup/' + setup_id + '/authorize'
    assert bob.post(start_url, json=consent).status_code == 404
    assert alice.post(start_url, json=dict(consent, consent_accepted=False)).status_code == 422
    start = alice.post(start_url, json=consent)
    assert start.json()['authorization_url'] == 'https://auth.dhan.co/login/consentApp-login?consentAppId=fixture-consent'
    proof_cookie = start.cookies.get(dhan_consent.COOKIE)
    callback = dhan_consent.CALLBACK + '?tokenId=fixture-token-id'
    assert 'broker_auth=failed' in bob.get(callback, follow_redirects=False).headers['location']
    assert len(calls) == 1
    completed = alice.get(callback, follow_redirects=False)
    assert completed.status_code == 303 and 'broker_auth=connected' in completed.headers['location']
    assert 'fixture-token-id' not in completed.headers['location']
    assert completed.headers['referrer-policy'] == 'no-referrer'
    alice.cookies.set(dhan_consent.COOKIE, proof_cookie, path=dhan_consent.CALLBACK)
    assert 'broker_auth=failed' in alice.get(callback, follow_redirects=False).headers['location']
    assert calls == [
        ('POST', '/app/generate-consent', {'client_id': '12345678'}),
        ('GET', '/app/consumeApp-consent', {'tokenId': 'fixture-token-id'}),
    ]
    account = alice.get(BASE + '/accounts').json()['items'][0]
    assert account['status'] in {'CONNECTED', 'SESSION_EXPIRING'}
    assert account['nickname'] == 'Personal'
    assert alice.get(BASE + '/dhan/setups').json()['items'][0]['account_id'] == account['id']

    assert alice.post(start_url, json=consent).status_code == 200
    assert alice.post(BASE + '/accounts/' + account['id'] + '/disconnect').status_code == 200
    assert 'broker_auth=failed' in alice.get(callback, follow_redirects=False).headers['location']
    assert calls[-1][0] == 'POST'
    assert alice.get(BASE + '/dhan/setups').json()['items'][0]['status'] == 'DISCONNECTED'
    assert alice.request('DELETE', BASE + '/accounts/' + account['id'], json=PROOF).status_code == 200
    assert alice.get(BASE + '/dhan/setups').json()['items'] == []


def test_dhan_consent_rejects_changed_setup_and_other_broker_identity(workspace, monkeypatch):
    _, browser = workspace
    monkeypatch.setattr(settings, 'dhan_oauth_enabled', True)
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    calls = []

    def dhan_request(method, path, query, credentials):
        calls.append(method)
        if method == 'POST':
            return {'status': 'success', 'consentAppId': 'fixture-consent'}
        return {'dhanClientId': '99999999', 'accessToken': 'fixture-access-token'}

    monkeypatch.setattr(dhan_consent, 'dhan_request', dhan_request)
    alice = browser('alice')
    payload = {'client_id': '12345678', 'app_id': 'fixture-key', 'app_secret': 'fixture-secret'}
    draft = alice.put(BASE + '/dhan/setup', json=payload).json()
    start_url = BASE + '/dhan/setup/' + draft['id'] + '/authorize'
    consent = {'consent_accepted': True, 'consent_version': broker.CONSENT_VERSION}
    assert alice.post(start_url, json=consent).status_code == 200
    assert alice.put(BASE + '/dhan/setup', json=dict(payload, app_secret='new-secret', setup_id=draft['id'])).status_code == 200
    callback = dhan_consent.CALLBACK + '?tokenId=fixture-token-id'
    assert 'broker_auth=failed' in alice.get(callback, follow_redirects=False).headers['location']
    assert calls == ['POST']
    assert alice.post(start_url, json=consent).status_code == 200
    assert 'broker_auth=failed' in alice.get(callback, follow_redirects=False).headers['location']
    assert calls == ['POST', 'POST', 'GET']
    assert alice.get(BASE + '/accounts').json()['items'] == []
    assert alice.delete(BASE + '/dhan/setup/' + draft['id']).json() == {'status': 'REMOVED'}
    assert alice.get(BASE + '/dhan/setups').json()['items'] == []

def test_extended_broker_profiles_match_provider_identity(monkeypatch):
    from app.brokers.individual.verifiers import AliceBlueVerifier, GrowwVerifier, KotakNeoVerifier, ShoonyaVerifier
    import jwt

    alice_token = jwt.encode({'exp': now() + timedelta(hours=2)}, 'fixture-key-that-is-at-least-32-characters', algorithm='HS256')
    requests = []

    def provider(request):
        requests.append((request.method, request.url.host, request.url.path))
        if request.url.host == 'api.groww.in':
            assert request.headers['X-API-VERSION'] == '1.0'
            return httpx.Response(200, json={'status': 'SUCCESS', 'payload': {'ucc': '123456', 'active_segments': ['CASH']}})
        if request.url.host == 'a3.aliceblueonline.com':
            assert request.headers['Authorization'] == 'Bearer ' + alice_token
            return httpx.Response(200, json={'status': 'Ok', 'result': [{'clientId': 'A12345', 'accountStatus': 'Activated', 'exchanges': ['NSE']}]})
        if request.url.host == 'api.shoonya.com':
            assert request.read() == b'jData={}'
            return httpx.Response(200, json={'stat': 'Ok', 'actid': 'AB1234', 'exarr': ['NFO']})
        assert request.headers['neo-fin-key'] == 'neotradeapi'
        assert request.headers['Authorization'] == 'fixture-app-token'
        return httpx.Response(200, json={'data': {'status': 'success', 'kType': 'View',
            'token': 'fixture-view-token', 'sid': 'fixture-view-id', 'ucc': 'AB**'}})

    transport = httpx.MockTransport(provider)
    for name, adapter, identity, token in (
        ('groww', GrowwVerifier, '123456', 'fixture-access-token'),
        ('aliceblue', AliceBlueVerifier, 'A12345', alice_token),
        ('shoonya', ShoonyaVerifier, 'AB1234', 'fixture-access-token'),
    ):
        monkeypatch.setitem(broker.VERIFIERS, name, lambda adapter=adapter: adapter(transport=transport))
        assert broker.verify(name, {'client_id': identity, 'access_token': token}).account_identifier == identity
        with pytest.raises(broker.HTTPException) as wrong_identity:
            broker.verify(name, {'client_id': 'WRONG', 'access_token': token})
        assert wrong_identity.value.status_code == 422

    kotak = KotakNeoVerifier(transport=transport)
    details = {'client_id': 'AB12', 'mobile_number': '+919000000000',
               'totp_code': '123456', 'access_token': 'fixture-app-token'}
    result = kotak.validate(details)
    assert result.account_identifier == 'AB12'
    assert result.credentials == {'view_token': 'fixture-view-token', 'view_session_id': 'fixture-view-id'}
    with pytest.raises(broker.ValidationError, match='different account'):
        kotak.validate(dict(details, client_id='CD12'))
    assert requests[::2] == [
        ('GET', 'api.groww.in', '/v1/user/detail'),
        ('GET', 'a3.aliceblueonline.com', '/open-api/od/v1/profile'),
        ('POST', 'api.shoonya.com', '/NorenWClientAPI/UserDetails'),
        ('POST', 'mis.kotaksecurities.com', '/login/1.0/tradeApiLogin'),
    ]


def test_directory_can_allowlist_all_ten_brokers(workspace, monkeypatch):
    _, browser = workspace
    monkeypatch.setattr(settings, 'broker_management_approved', ','.join(broker.DIRECTORY))
    items = browser('alice').get(BASE).json()['items']
    assert len(items) == 10
    assert all(item['available'] and item['setup']['fields'] for item in items)


def test_dhan_callback_update_requires_resaving_credentials(workspace, monkeypatch):
    _, browser = workspace
    monkeypatch.setattr(settings, 'dhan_oauth_enabled', True)
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    alice = browser('alice')
    data = {'client_id': '12345678', 'app_id': 'fixture-key', 'app_secret': 'fixture-secret'}
    setup = alice.put(BASE + '/dhan/setup', json=data).json()
    consent = {'consent_accepted': True, 'consent_version': broker.CONSENT_VERSION}
    authorize_url = BASE + '/dhan/setup/' + setup['id'] + '/authorize'

    alias = 'https://app.example.test/api/broker/callback/'
    monkeypatch.setattr(settings, 'dhan_oauth_callback_url', alias)
    assert dhan_consent.callback_url() == alias
    assert alice.post(authorize_url, json=consent).status_code == 409
    assert alice.put(BASE + '/dhan/setup', json=data).status_code == 409
    assert alice.put(BASE + '/dhan/setup', json=dict(data, app_id='new-gnk-key')).status_code == 200
    monkeypatch.setattr(dhan_consent, 'dhan_request', lambda *args: {'status': 'success', 'consentAppId': 'fake'})
    started = alice.post(authorize_url, json=consent)
    assert started.status_code == 200
    cookie = started.headers['set-cookie']
    assert 'Path=' + dhan_consent.CALLBACK in cookie
    assert 'Domain=' not in cookie
    monkeypatch.setattr(settings, 'dhan_oauth_callback_url', 'https://unrelated.example/api/broker/callback/')
    assert dhan_consent.callback_url() is None

def test_dhan_access_token_connects_and_reconnects_with_app_consent_enabled(workspace, monkeypatch):
    _, browser = workspace
    monkeypatch.setattr(settings, 'dhan_oauth_enabled', True)
    monkeypatch.setattr(settings, 'broker_management_approved', 'dhan')
    requests = []

    def profile(request):
        assert request.url.host == 'api.dhan.co'
        assert request.method == 'GET' and request.url.path == '/v2/profile'
        requests.append(request.headers['access-token'])
        return httpx.Response(200, json={
            'dhanClientId': '12345678', 'tokenValidity': (now() + timedelta(hours=2)).isoformat(),
        })

    transport = httpx.MockTransport(profile)
    monkeypatch.setitem(broker.VERIFIERS, 'dhan', lambda: DhanVerifier(transport=transport))
    alice = browser('alice')
    payload = dict(DETAILS, broker='dhan', client_id='12345678', credentials={'access_token': 'initial-test-token'})
    connected = alice.post(BASE + '/accounts', json=payload)
    assert connected.status_code == 201
    account = connected.json()
    assert account['status'] == 'CONNECTED'
    assert 'initial-test-token' not in connected.text
    assert alice.get(BASE + '/dhan/setups').json()['items'] == []

    renewed = alice.post(BASE + '/accounts/' + account['id'] + '/reconnect',
                         json=dict(payload, credentials={'access_token': 'renewed-test-token'}))
    assert renewed.status_code == 200
    assert renewed.json()['id'] == account['id']
    assert requests == ['initial-test-token', 'renewed-test-token']
