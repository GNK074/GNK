"""Receive broker delivery notices without trusting order data."""
import hmac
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
CLIENT = re.compile(r'[A-Za-z0-9_-]{1,100}')
DHAN_CLIENT = re.compile(r'[0-9]{1,30}')
SUPPORTED = {'dhan', 'zerodha', 'upstox'}


class Registration(Input):
    client_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')


def postback_ready(broker='dhan'):
    origin = urlsplit(settings.frontend_url)
    return (broker in SUPPORTED and approved(broker)
            and (broker != 'zerodha' or bool(settings.broker_zerodha_oauth_secret.get_secret_value()))
            and origin.scheme == 'https' and bool(origin.hostname)
            and not origin.username and not origin.query and not origin.fragment
            and origin.path in ('', '/'))


def hook_key(user_id, identity, broker):
    return f'gnk:{broker}-postback:account:{user_id}:{identity}'


@router.post('/api/v1/brokers/{broker}/postback-url', dependencies=[Depends(feature)])
def generate(broker: str, data: Registration, request: Request, user=Depends(auth)):
    if not postback_ready(broker):
        raise HTTPException(404, 'Postbacks are unavailable for this broker')
    if broker == 'dhan' and not DHAN_CLIENT.fullmatch(data.client_id):
        raise HTTPException(422, 'Enter a numeric DhanHQ client ID')
    limit(request, 'broker-postback-registration', user.id)
    identity = digest(data.client_id)
    key = hook_key(user.id, identity, broker)
    token = secrets.token_urlsafe(32)
    token_hash = digest(token)
    try:
        with cache.pipeline(transaction=True) as pipe:
            pipe.set(f'gnk:{broker}-postback:token:' + token_hash, user.id + ':' + identity, ex=LIFETIME)
            pipe.set(key, token_hash, ex=LIFETIME)
            pipe.execute()
    except RedisError:
        raise HTTPException(503, 'Could not create a postback URL. Try again.') from None
    path = '/api/broker/postback/' + (f'{broker}/' if broker != 'dhan' else '')
    return {'url': settings.frontend_url.rstrip('/') + path + token + '/', 'valid_days': 30}



@router.get('/api/v1/brokers/accounts/{account_id}/postback-status', dependencies=[Depends(feature)])
def postback_status(account_id: str, user=Depends(auth), s: Session = Depends(db)):
    account = lookup(s, user.id, account_id)
    if not account.broker_identity or not postback_ready(account.broker):
        raise HTTPException(404, 'Postbacks are unavailable for this broker')
    try:
        active = cache.get(hook_key(user.id, account.broker_identity, account.broker))
        last = cache.get(f'gnk:{account.broker}-postback:last:' + active.decode()) if active else None
    except RedisError:
        raise HTTPException(503, 'Postback temporarily unavailable') from None
    return {'last_received_at': last.decode() if last else None}


def delivery_identity(broker, body):
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid broker delivery')
    if broker == 'dhan':
        client_id = body.get('dhanClientId')
        pattern = DHAN_CLIENT
    else:
        client_id = body.get('user_id') or (body.get('userId') if broker == 'upstox' else None)
        pattern = CLIENT
    if not isinstance(client_id, str) or not pattern.fullmatch(client_id):
        raise HTTPException(400, 'Invalid broker delivery')
    if broker == 'zerodha':
        order_id, timestamp, checksum = (body.get(key) for key in ('order_id', 'order_timestamp', 'checksum'))
        if not all(isinstance(value, str) and value and value.isascii() for value in (order_id, timestamp, checksum)):
            raise HTTPException(400, 'Invalid broker delivery')
        expected = digest(order_id + timestamp + settings.broker_zerodha_oauth_secret.get_secret_value())
        if not hmac.compare_digest(expected, checksum):
            raise HTTPException(404, 'Postback unavailable')
    return client_id


def receive(broker, token, body, s):
    client_id = delivery_identity(broker, body)
    identity = digest(client_id)
    token_hash = digest(token)
    try:
        address = cache.get(f'gnk:{broker}-postback:token:' + token_hash)
        if not address:
            raise HTTPException(404, 'Postback unavailable')
        user_id, bound_identity = address.decode().split(':', 1)
        if identity != bound_identity or cache.get(hook_key(user_id, identity, broker)) != token_hash.encode():
            raise HTTPException(404, 'Postback unavailable')
        set_context(s, user_id)
        user = s.get(User, user_id)
        account = s.scalar(select(Account).where(
            Account.broker == broker, Account.user_id == user_id,
            Account.broker_identity == identity, Account.removed_at.is_(None),
        ))
        if not user or not user.active or not user.verified or account is None or status(account) not in {'CONNECTED', 'SESSION_EXPIRING'}:
            raise HTTPException(404, 'Postback unavailable')
        # Deliveries are advisory. Keep only arrival time, never order details.
        cache.set(f'gnk:{broker}-postback:last:' + token_hash, now().isoformat(), ex=LIFETIME)
    except RedisError:
        raise HTTPException(503, 'Postback temporarily unavailable') from None


@router.post('/api/broker/postback/{token}/', dependencies=[Depends(feature)], include_in_schema=False)
async def postback(token: str, request: Request, s: Session = Depends(db)):
    return await receive_http('dhan', token, request, s)


@router.post('/api/broker/postback/{broker}/{token}/', dependencies=[Depends(feature)], include_in_schema=False)
async def broker_postback(broker: str, token: str, request: Request, s: Session = Depends(db)):
    return await receive_http(broker, token, request, s)


async def receive_http(broker, token, request, s):
    if not postback_ready(broker) or not TOKEN.fullmatch(token):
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
        raise HTTPException(400, 'Invalid broker delivery') from None
    await run_in_threadpool(receive, broker, token, body, s)
    return Response(status_code=204)
