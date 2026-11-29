"""Receive Dhan token-scoped delivery notices without trusting order data."""
import json
import re
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from redis import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.brokers.management import Account, Input, approved, feature, lookup, status
from app.core.config import digest, now, settings
from app.database.session import db
from app.database.tenancy import set_context
from app.models.identity import User
from app.security.authentication import auth, cache, limit

router = APIRouter(tags=['Broker postback'])
LIFETIME = 30 * 86400
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
CLIENT = re.compile(r'[0-9]{1,30}')


class Registration(Input):
    client_id: str = Field(pattern=r'^[0-9]{1,30}$')


def postback_ready():
    origin = urlsplit(settings.frontend_url)
    return (approved('dhan') and origin.scheme == 'https' and bool(origin.hostname)
            and not origin.username and not origin.query and not origin.fragment
            and origin.path in ('', '/'))


def hook_key(user_id, identity):
    return f'gnk:dhan-postback:account:{user_id}:{identity}'


@router.post('/api/v1/brokers/dhan/postback-url', dependencies=[Depends(feature)])
def generate(data: Registration, request: Request, user=Depends(auth)):
    if not postback_ready():
        raise HTTPException(404, 'DhanHQ postbacks are unavailable')
    limit(request, 'broker-postback-registration', user.id)
    identity = digest(data.client_id)
    key = hook_key(user.id, identity)
    token = secrets.token_urlsafe(32)
    token_hash = digest(token)
    try:
        with cache.pipeline(transaction=True) as pipe:
            pipe.set('gnk:dhan-postback:token:' + token_hash, user.id + ':' + identity, ex=LIFETIME)
            pipe.set(key, token_hash, ex=LIFETIME)
            pipe.execute()
    except RedisError:
        raise HTTPException(503, 'Could not create a postback URL. Try again.') from None
    return {'url': settings.frontend_url.rstrip('/') + '/api/broker/postback/' + token + '/', 'valid_days': 30}



@router.get('/api/v1/brokers/accounts/{account_id}/postback-status', dependencies=[Depends(feature)])
def postback_status(account_id: str, user=Depends(auth), s: Session = Depends(db)):
    account = lookup(s, user.id, account_id)
    if account.broker != 'dhan' or not account.broker_identity or not postback_ready():
        raise HTTPException(404, 'DhanHQ postbacks are unavailable')
    try:
        active = cache.get(hook_key(user.id, account.broker_identity))
        last = cache.get('gnk:dhan-postback:last:' + active.decode()) if active else None
    except RedisError:
        raise HTTPException(503, 'Postback temporarily unavailable') from None
    return {'last_received_at': last.decode() if last else None}


def receive(token, body, s):
    client_id = body.get('dhanClientId') if isinstance(body, dict) else None
    if not isinstance(client_id, str) or not CLIENT.fullmatch(client_id):
        raise HTTPException(400, 'Invalid DhanHQ delivery')
    identity = digest(client_id)
    token_hash = digest(token)
    try:
        address = cache.get('gnk:dhan-postback:token:' + token_hash)
        if not address:
            raise HTTPException(404, 'Postback unavailable')
        user_id, bound_identity = address.decode().split(':', 1)
        if identity != bound_identity or cache.get(hook_key(user_id, identity)) != token_hash.encode():
            raise HTTPException(404, 'Postback unavailable')
        set_context(s, user_id)
        user = s.get(User, user_id)
        account = s.scalar(select(Account).where(
            Account.broker == 'dhan', Account.user_id == user_id,
            Account.broker_identity == identity, Account.removed_at.is_(None),
        ))
        if not user or not user.active or not user.verified or account is None or status(account) not in {'CONNECTED', 'SESSION_EXPIRING'}:
            raise HTTPException(404, 'Postback unavailable')
        # Dhan payloads are advisory. Keep only arrival time, never order details.
        cache.set('gnk:dhan-postback:last:' + token_hash, now().isoformat(), ex=LIFETIME)
    except RedisError:
        raise HTTPException(503, 'Postback temporarily unavailable') from None


@router.post('/api/broker/postback/{token}/', dependencies=[Depends(feature)], include_in_schema=False)
async def postback(token: str, request: Request, s: Session = Depends(db)):
    if not postback_ready() or not TOKEN.fullmatch(token):
        raise HTTPException(404, 'Postback unavailable')
    await run_in_threadpool(limit, request, 'broker-postback')
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            raise HTTPException(413, 'Postback payload is too large')
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, 'Invalid DhanHQ delivery') from None
    await run_in_threadpool(receive, token, body, s)
    return Response(status_code=204)
