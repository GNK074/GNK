"""Upstox authorization code exchange using a browser-bound Redis ticket."""
import json
import secrets
from datetime import datetime
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from cryptography.fernet import InvalidToken
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import Field, SecretStr
from redis import RedisError
from sqlalchemy.orm import Session

from app.brokers.management import (
    CONSENT_VERSION, ConnectionDetails, Input, approved, connect, feature, lookup, router,
)
from app.core.config import SECRET, digest, expired, now, settings
from app.database.session import db
from app.database.tenancy import set_context
from app.models.identity import LoginSession, User
from app.security.authentication import auth, cache, limit
from app.security.encryption import decrypt, encrypt

CALLBACK = '/api/v1/brokers/upstox/callback'
BROWSER_COOKIE = '__Secure-gnk-broker-oauth'


class Start(Input):
    client_id: str = Field(min_length=1, max_length=100)
    nickname: str = Field(default='', max_length=80)
    account_id: str | None = Field(default=None, max_length=36)
    consent_version: str
    consent_accepted: bool


def callback_registration_url():
    origin = urlsplit(settings.frontend_url)
    if (origin.scheme == 'https' and origin.hostname and not origin.username
            and not origin.query and not origin.fragment and origin.path in ('', '/')):
        return settings.frontend_url.rstrip('/') + CALLBACK
    return None


def oauth_ready():
    return bool(approved('upstox') and callback_registration_url() and settings.broker_upstox_oauth_key
                and settings.broker_upstox_oauth_secret.get_secret_value())


def redirect_uri():
    return callback_registration_url()


@router.post('/upstox/authorize', dependencies=[Depends(feature)])
def authorize(data: Start, request: Request, response: Response, user=Depends(auth), s: Session = Depends(db)):
    if not oauth_ready():
        raise HTTPException(404, 'Upstox hosted authorization is unavailable')
    if not data.consent_accepted or data.consent_version != CONSENT_VERSION:
        raise HTTPException(422, 'Review the current consent before continuing')
    if data.account_id and lookup(s, user.id, data.account_id).broker != 'upstox':
        raise HTTPException(422, 'Select an Upstox account')
    try:
        claims = jwt.decode(request.cookies['access'], SECRET, algorithms=['HS256'],
                            audience='gnk-web', issuer='gnk-api')
    except jwt.InvalidTokenError:
        raise HTTPException(401, 'Please sign in again') from None
    limit(request, 'broker-connect', user.id)
    state = secrets.token_urlsafe(32)
    browser = secrets.token_urlsafe(32)
    ttl = settings.broker_callback_state_ttl_seconds
    record = {
        'session_id': claims['sid'], 'user_id': user.id, 'client_id': data.client_id,
        'nickname': data.nickname, 'account_id': data.account_id, 'consent': CONSENT_VERSION,
        'accepted_at': now().isoformat(), 'redirect_uri': redirect_uri(), 'app_key': settings.broker_upstox_oauth_key,
    }
    try:
        saved = cache.set('broker:upstox:' + digest(state + ':' + browser), encrypt(json.dumps(record)), ex=ttl, nx=True)
    except RedisError:
        saved = False
    if not saved:
        raise HTTPException(503, 'Could not start broker authentication. Try again.')
    response.set_cookie(BROWSER_COOKIE, browser, max_age=ttl, path=CALLBACK,
                        secure=True, httponly=True, samesite='lax')
    query = urlencode({'response_type': 'code', 'client_id': record['app_key'],
                       'redirect_uri': record['redirect_uri'], 'state': state})
    return {'authorization_url': 'https://api.upstox.com/v2/login/authorization/dialog?' + query}


def consume_ticket(state, browser):
    if not state or not browser or len(state) != 43 or len(browser) != 43:
        return None
    encoded = cache.getdel('broker:upstox:' + digest(state + ':' + browser))
    return json.loads(decrypt(encoded.decode())) if encoded else None


def exchange(record, code):
    with httpx.Client(timeout=12, follow_redirects=False) as client:
        response = client.post('https://api.upstox.com/v2/login/authorization/token', data={
            'code': code, 'grant_type': 'authorization_code', 'client_id': record['app_key'],
            'client_secret': settings.broker_upstox_oauth_secret.get_secret_value(),
            'redirect_uri': record['redirect_uri'],
        }, headers={'Accept': 'application/json'})
        response.raise_for_status()
        token = response.json()['access_token']
    if not isinstance(token, str):
        raise ValueError()
    return token


@router.get('/upstox/callback', dependencies=[Depends(feature)], include_in_schema=False)
def callback(request: Request, s: Session = Depends(db)):
    outcome = 'failed'
    account_id = None
    clear_cookie = False
    try:
        limit(request, 'broker-oauth-callback')
        # A Secure cookie is mandatory. The outer TLS proxy terminates HTTPS.
        if not oauth_ready():
            raise ValueError()
        query = request.query_params
        if len(query.getlist('state')) != 1 or len(query.getlist('code')) > 1:
            raise ValueError()
        record = consume_ticket(query.get('state'), request.cookies.get(BROWSER_COOKIE))
        if not record:
            raise ValueError()
        clear_cookie = True
        if record['redirect_uri'] != redirect_uri() or record['app_key'] != settings.broker_upstox_oauth_key or record['consent'] != CONSENT_VERSION:
            raise ValueError()
        user = s.get(User, record['user_id'])
        login = s.get(LoginSession, record['session_id'])
        if not user or not user.active or not user.verified or not login or login.user_id != user.id or login.revoked or not login.mfa_complete or expired(login.expires):
            raise ValueError()
        code = query.get('code')
        if query.get('error') or not code or len(code) > 2048:
            outcome = 'cancelled'
        else:
            set_context(s, user.id)
            account = lookup(s, user.id, record['account_id'], lock=True) if record['account_id'] else None
            token = exchange(record, code)
            data = ConnectionDetails(broker='upstox', client_id=record['client_id'], nickname=record['nickname'],
                              credentials={'access_token': SecretStr(token)},
                              consent_version=CONSENT_VERSION, consent_accepted=True)
            account_id = connect(s, user.id, data, account, datetime.fromisoformat(record['accepted_at']))['id']
            outcome = 'connected'
    except (HTTPException, RedisError, httpx.HTTPError, InvalidToken, ValueError, KeyError, TypeError):
        s.rollback()
    result = {'broker_auth': outcome}
    if account_id:
        result['account'] = account_id
    response = RedirectResponse('/user/brokers?' + urlencode(result), status_code=303)
    if clear_cookie:
        response.delete_cookie(BROWSER_COOKIE, path=CALLBACK, secure=True, httponly=True, samesite='lax')
    return response
