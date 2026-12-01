"""Dhan app-key setup and browser consent for managed broker accounts."""
import json
import secrets
from datetime import datetime
from http.client import HTTPException as TransportError, HTTPSConnection
from urllib.parse import urlencode, urlsplit

import jwt
from cryptography.fernet import InvalidToken
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import Field, SecretStr
from redis import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.ip_management import public_address
from app.brokers.management import (
    CONSENT_VERSION, Account, ConnectionDetails, Input, approved, connect, feature,
    lookup, router, status,
)
from app.brokers.management_models import ManagedDhanApp
from app.core.config import SECRET, digest, expired, ident, now, settings
from app.database.session import db
from app.database.tenancy import set_context
from app.models.identity import LoginSession, User
from app.security.authentication import auth, cache, limit
from app.security.encryption import decrypt, encrypt, open_credentials, seal_credentials

HOST = 'auth.dhan.co'
CALLBACK = '/api/v1/brokers/dhan/consent/callback'
PUBLIC_CALLBACK_PATH = '/api/broker/callback/'
COOKIE = '__Secure-gnk-dhan-consent'
TICKET_PREFIX = 'broker:dhan:consent:'


def callback_url():
    origin = urlsplit(settings.frontend_url)
    if (settings.dhan_oauth_enabled and approved('dhan') and origin.scheme == 'https'
            and origin.hostname and not origin.username and not origin.query and not origin.fragment
            and origin.path in ('', '/')):
        default = settings.frontend_url.rstrip('/') + CALLBACK
        if not settings.dhan_oauth_callback_url:
            return default
        # The alias forwards to the app origin, which owns the consent cookie.
        alias = f'https://app.{origin.hostname}{PUBLIC_CALLBACK_PATH}'
        if settings.dhan_oauth_callback_url == alias:
            return alias
    return None


def available():
    if not callback_url():
        raise HTTPException(404, 'Dhan consent setup is unavailable')


class AppDetails(Input):
    client_id: str = Field(pattern=r'^[0-9]{1,30}$')
    app_id: SecretStr = Field(min_length=1, max_length=512)
    app_secret: SecretStr = Field(min_length=1, max_length=512)
    nickname: str = Field(default='', max_length=80)
    account_id: str | None = Field(default=None, max_length=36)
    setup_id: str | None = Field(default=None, max_length=36)


class Consent(Input):
    consent_version: str
    consent_accepted: bool


def find_setup(s, user_id, *, setup_id=None, identity=None, lock=False):
    match = ManagedDhanApp.id == setup_id if setup_id else ManagedDhanApp.client_identity == identity
    query = select(ManagedDhanApp).where(ManagedDhanApp.user_id == user_id, match)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return s.scalar(query)


def owned_setup(s, user_id, setup_id, *, lock=False):
    setup = find_setup(s, user_id, setup_id=setup_id, lock=lock)
    if not setup:
        raise HTTPException(404, 'Saved Dhan app not found')
    return setup


def existing_account(s, user_id, identity, *, lock=False):
    query = select(Account).where(Account.user_id == user_id, Account.broker == 'dhan',
                                  Account.broker_identity == identity, Account.removed_at.is_(None))
    return s.scalar(query.with_for_update() if lock else query)


def describe(setup, account=None):
    return {
        'id': setup.id, 'client_id': setup.masked_client_id, 'nickname': setup.nickname,
        'account_id': account.id if account else None,
        'status': status(account) if account else 'INACTIVE',
        'expires_at': account.expires_at if account else None,
    }


@router.get('/dhan/setups', dependencies=[Depends(feature), Depends(available)])
def setups(response: Response, user=Depends(auth), s: Session = Depends(db)):
    response.headers['Cache-Control'] = 'no-store'
    saved = s.scalars(select(ManagedDhanApp).where(ManagedDhanApp.user_id == user.id)
                      .order_by(ManagedDhanApp.nickname, ManagedDhanApp.id))
    accounts = {account.broker_identity: account for account in s.scalars(select(Account).where(
        Account.user_id == user.id, Account.broker == 'dhan', Account.removed_at.is_(None)))}
    return {
        'items': [describe(item, accounts.get(item.client_identity)) for item in saved],
        'execution_ip': 'configured_unverified' if public_address(settings.broker_egress_ip) else 'not_configured',
    }


@router.put('/dhan/setup', dependencies=[Depends(feature), Depends(available)])
def save_setup(data: AppDetails, request: Request, response: Response, user=Depends(auth), s: Session = Depends(db)):
    limit(request, 'broker-dhan-setup', user.id)
    response.headers['Cache-Control'] = 'no-store'
    keys = {'app_id': data.app_id.get_secret_value().strip(), 'app_secret': data.app_secret.get_secret_value().strip()}
    if any(not value or any(not 33 <= ord(char) <= 126 for char in value) for value in keys.values()):
        raise HTTPException(422, 'Enter a valid Dhan app key and secret')
    identity = digest(data.client_id)
    account = lookup(s, user.id, data.account_id, lock=True) if data.account_id else existing_account(s, user.id, identity, lock=True)
    if account and (account.broker != 'dhan' or account.broker_identity != identity):
        raise HTTPException(422, 'Use the original Dhan client ID to reconnect')
    setup = (owned_setup(s, user.id, data.setup_id, lock=True) if data.setup_id
             else find_setup(s, user.id, identity=identity, lock=True))
    if setup and setup.client_identity != identity:
        raise HTTPException(422, 'Use the original Dhan client ID to change this app')
    if setup and settings.dhan_oauth_callback_url:
        try:
            previous = open_credentials(user.id, setup.id, setup.ciphertext)
        except (InvalidToken, KeyError, TypeError, ValueError):
            previous = {}
        if (previous.get('registered_callback') != callback_url()
                and previous.get('app_id') == keys['app_id']):
            raise HTTPException(409, 'Generate a new GNK Algo API key in Dhan Web with the callback shown here.')
    if setup is None:
        setup = ManagedDhanApp(id=ident(), user_id=user.id, client_identity=identity,
                              masked_client_id='••••' + (data.client_id[-4:] if len(data.client_id) > 4 else ''))
        s.add(setup)
    setup.ciphertext = seal_credentials(user.id, setup.id, dict(keys, client_id=data.client_id, registered_callback=callback_url()))
    setup.nickname = data.nickname.strip()
    setup.attempt_id = None
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, 'The saved Dhan app changed. Reload and try again.') from None
    return describe(setup, account)


@router.delete('/dhan/setup/{setup_id}', dependencies=[Depends(feature), Depends(available)])
def delete_setup(setup_id: str, request: Request, user=Depends(auth), s: Session = Depends(db)):
    limit(request, 'broker-dhan-setup', user.id)
    s.delete(owned_setup(s, user.id, setup_id, lock=True))
    s.commit()
    return {'status': 'REMOVED'}


def dhan_request(method, path, query, credentials):
    # Use the fixed HTTPS origin without logging request targets containing tokenId.
    connection = HTTPSConnection(HOST, timeout=12)
    try:
        headers = {key: credentials[key] for key in ('app_id', 'app_secret')}
        connection.request(method, path + '?' + urlencode(query), headers=headers)
        response = connection.getresponse()
        body = response.read(65537)
        if response.status != 200 or len(body) > 65536:
            raise ValueError('Dhan request failed')
        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError('Invalid Dhan response')
        return result
    finally:
        connection.close()


@router.post('/dhan/setup/{setup_id}/authorize', dependencies=[Depends(feature), Depends(available)])
def authorize(setup_id: str, data: Consent, request: Request, response: Response, user=Depends(auth), s: Session = Depends(db)):
    if not data.consent_accepted or data.consent_version != CONSENT_VERSION:
        raise HTTPException(422, 'Review the current consent before continuing')
    limit(request, 'broker-dhan-consent', user.id)
    try:
        claims = jwt.decode(request.cookies['access'], SECRET, algorithms=['HS256'],
                            audience='gnk-web', issuer='gnk-api')
    except (KeyError, jwt.InvalidTokenError):
        raise HTTPException(401, 'Please sign in again') from None
    setup = owned_setup(s, user.id, setup_id, lock=True)
    try:
        credentials = open_credentials(user.id, setup.id, setup.ciphertext)
        registered_callback = credentials.pop('registered_callback', None)
        if ((registered_callback or settings.dhan_oauth_callback_url)
                and registered_callback != callback_url()):
            raise HTTPException(409, 'Register the current callback in Dhan Web, then save the GNK app credentials again.')
        result = dhan_request('POST', '/app/generate-consent', {'client_id': credentials['client_id']}, credentials)
        consent_id = result.get('consentAppId')
        if result.get('status') != 'success' or not isinstance(consent_id, str) or not 1 <= len(consent_id) <= 200:
            raise ValueError('Dhan consent was rejected')
    except (InvalidToken, KeyError, OSError, TransportError, ValueError):
        raise HTTPException(502, 'Dhan could not start login. Verify your app credentials and try again.') from None

    nonce = secrets.token_urlsafe(32)
    setup.attempt_id = digest(nonce)
    ticket = {'session_id': claims['sid'], 'user_id': user.id, 'setup_id': setup.id,
              'client_identity': setup.client_identity, 'accepted_at': now().isoformat(),
              'consent': CONSENT_VERSION, 'callback_url': callback_url()}
    ttl = settings.broker_callback_state_ttl_seconds
    try:
        saved = cache.set(TICKET_PREFIX + setup.attempt_id, encrypt(json.dumps(ticket)), ex=ttl, nx=True)
    except RedisError:
        saved = False
    if not saved:
        raise HTTPException(503, 'Could not start Dhan login. Try again.')
    s.commit()
    response.headers['Cache-Control'] = 'no-store'
    response.set_cookie(COOKIE, nonce, max_age=ttl, path=CALLBACK, secure=True, httponly=True, samesite='lax')
    return {'authorization_url': 'https://' + HOST + '/login/consentApp-login?' + urlencode({'consentAppId': consent_id})}


def complete_consent(s, nonce, token_id):
    if not nonce or len(nonce) != 43:
        raise ValueError('Missing Dhan login proof')
    attempt = digest(nonce)
    encoded = cache.getdel(TICKET_PREFIX + attempt)
    if not encoded:
        raise ValueError('Dhan login proof expired')
    ticket = json.loads(decrypt(encoded.decode()))
    if ticket['consent'] != CONSENT_VERSION or ticket['callback_url'] != callback_url():
        raise ValueError('Dhan login configuration changed')
    user = s.get(User, ticket['user_id'])
    login = s.get(LoginSession, ticket['session_id'])
    if not user or not user.active or not user.verified or not login or login.user_id != user.id or login.revoked or not login.mfa_complete or expired(login.expires):
        raise ValueError('GNK session is unavailable')
    if token_id is None:
        return None
    set_context(s, user.id)
    account = existing_account(s, user.id, ticket['client_identity'], lock=True)
    setup = owned_setup(s, user.id, ticket['setup_id'], lock=True)
    if setup.attempt_id != attempt:
        raise ValueError('Dhan setup changed while signing in')

    credentials = open_credentials(user.id, setup.id, setup.ciphertext)
    credentials.pop('registered_callback', None)
    result = dhan_request('GET', '/app/consumeApp-consent', {'tokenId': token_id}, credentials)
    token = result.get('accessToken')
    client_id = credentials['client_id']
    if str(result.get('dhanClientId')) != client_id or not isinstance(token, str) or not token:
        raise ValueError('Dhan returned a different account or no access token')
    setup.attempt_id = None
    data = ConnectionDetails(broker='dhan', client_id=client_id, nickname=account.nickname if account else setup.nickname,
                             credentials={'access_token': SecretStr(token)}, consent_version=CONSENT_VERSION,
                             consent_accepted=True)
    return connect(s, user.id, data, account, datetime.fromisoformat(ticket['accepted_at']))['id']


@router.get('/dhan/consent/callback', dependencies=[Depends(feature), Depends(available)], include_in_schema=False)
def callback(request: Request, s: Session = Depends(db)):
    outcome = 'failed'
    result = {'provider': 'dhan'}
    try:
        limit(request, 'broker-dhan-callback')
        query = request.query_params
        tokens = query.getlist('tokenId')
        if len(tokens) > 1 or (tokens and (not tokens[0] or len(tokens[0]) > 2048)):
            raise ValueError('Invalid Dhan callback')
        account_id = complete_consent(s, request.cookies.get(COOKIE), tokens[0] if tokens and not query.get('error') else None)
        outcome = 'connected' if account_id else 'cancelled'
        if account_id:
            result['account'] = account_id
    except (HTTPException, RedisError, InvalidToken, KeyError, OSError, TransportError, TypeError, ValueError):
        s.rollback()
    result['broker_auth'] = outcome
    response = RedirectResponse('/user/brokers?' + urlencode(result), status_code=303,
                                headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
    response.delete_cookie(COOKIE, path=CALLBACK, secure=True, httponly=True, samesite='lax')
    return response
