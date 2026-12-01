"""Authenticated broker management. All provider calls are profile-only."""
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException as HTTPClientError, HTTPSConnection
from urllib.parse import urlencode
from datetime import timedelta, timezone
from types import SimpleNamespace
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.brokers import account_readers
from app.brokers.individual.catalog import SETUP
from app.brokers.individual.verifiers import VERIFIERS, UpstoxProfileError, ValidationError
from app.brokers.management_models import ManagedBrokerAccount as Account, ManagedBrokerEvent as Event, ManagedDhanApp
from app.core.config import digest, ident, now, settings
from app.database.session import db
from app.models.identity import Audit
from app.security.authentication import auth, limit
from app.security.encryption import open_credentials, seal_credentials
from app.security.mfa_recovery import step_up

router = APIRouter(prefix='/api/v1/brokers', tags=['Broker Management'])
CONSENT_VERSION = 'broker-profile-v2'
CONSENT = (
    'I authorize GNK Algo to store my encrypted API credentials and verify my broker account identity and session. '
    'Broker terms apply to my API use. Trading carries financial risk. This connection is for profile checks. '
    'Disconnecting erases GNK’s stored session credentials. GNK attempts to revoke Kite and Upstox API sessions. For DhanHQ, manage the token through Dhan Web.'
)
DIRECTORY = {
    'dhan': ('DhanHQ', SETUP['dhan']['docs']),
    'zerodha': ('Zerodha Kite', SETUP['zerodha']['docs']),
    'upstox': ('Upstox', SETUP['upstox']['docs']),
    'angelone': ('Angel One', SETUP['angelone']['docs']),
    'fyers': ('FYERS', SETUP['fyers']['docs']),
    'groww': ('Groww', SETUP['groww']['docs']),
    '5paisa': ('5paisa', SETUP['5paisa']['docs']),
    'aliceblue': ('Alice Blue', SETUP['aliceblue']['docs']),
    'kotakneo': ('Kotak Neo', SETUP['kotakneo']['docs']),
    'shoonya': ('Shoonya', SETUP['shoonya']['docs']),
}
PROFILE_ADAPTERS = DIRECTORY.keys() & VERIFIERS.keys()


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Proof(Input):
    current_password: SecretStr = Field(min_length=1, max_length=256)
    code: SecretStr = Field(min_length=6, max_length=6)


class BrokerCredentials(Input):
    access_token: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    app_key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    user_id: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    encryption_key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    request_token: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    app_id: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    mobile_number: SecretStr | None = Field(default=None, min_length=1, max_length=16)
    totp_code: SecretStr | None = Field(default=None, min_length=6, max_length=6)
    jwt_token: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)


class ConnectionDetails(Input):
    broker: str = Field(max_length=30)
    client_id: str = Field(default='', max_length=100)
    nickname: str = Field(default='', max_length=80)
    credentials: BrokerCredentials
    consent_version: Literal['broker-profile-v2']
    consent_accepted: Literal[True]


class Preferences(Proof):
    nickname: str = Field(max_length=80)
    make_default: bool = False


def approved(broker):
    return broker in PROFILE_ADAPTERS and broker in {item.strip() for item in settings.broker_management_approved.split(',')}


def feature():
    if not settings.broker_management_enabled:
        raise HTTPException(404, 'Broker Management is unavailable')


def lookup(s, user_id, account_id, lock=False):
    query = select(Account).where(Account.id == account_id, Account.user_id == user_id, Account.removed_at.is_(None))
    account = s.scalar(query.with_for_update() if lock else query)
    if account is None:
        raise HTTPException(404, 'Broker account was not found')
    return account


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def status(account):
    if account.status == 'DISCONNECTED':
        return account.status
    if not approved(account.broker):
        return 'DISABLED'
    if account.expires_at:
        remaining = utc(account.expires_at) - now()
        if remaining <= timedelta():
            return 'SESSION_EXPIRED'
        warning = timedelta(minutes=3) if account.broker == 'kotakneo' else timedelta(hours=1)
        if account.status == 'CONNECTED' and remaining <= warning:
            return 'SESSION_EXPIRING'
    return account.status


def public(account):
    return {
        'id': account.id, 'broker': account.broker, 'name': DIRECTORY[account.broker][0],
        'client_id': account.masked_client_id, 'nickname': account.nickname,
        'status': status(account), 'is_default': account.default_slot == 1,
        'expires_at': utc(account.expires_at), 'verified_at': utc(account.verified_at),
        'created_at': utc(account.created_at), 'profile': account.profile,
    }


def event(s, account, name, consent=None, timestamp=None):
    s.add(Event(account_id=account.id, user_id=account.user_id, event=name,
                consent_version=consent, created_at=timestamp or now()))
    if name in {'connected', 'connection_failed', 'credentials_updated', 'disconnected'}:
        s.add(Audit(user_id=account.user_id, event='broker_' + name))


def verify(broker, credentials):
    try:
        session = VERIFIERS[broker]().validate(credentials)
        supplied_id = credentials['client_id']
        if broker == 'upstox' and supplied_id and session.account_identifier.upper() != supplied_id.upper():
            raise UpstoxProfileError('The Upstox API access token belongs to a different user ID. Enter the matching UCC or leave the optional field blank.')
        if ((broker != 'upstox' and session.account_identifier != supplied_id)
                or not session.expires_at or session.expires_at <= now()):
            raise ValidationError()
        return session
    except UpstoxProfileError as error:
        raise HTTPException(error.status, str(error)) from None
    except (ValidationError, KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(422, 'The broker profile could not be verified. Check the account ID and token, or try again later.') from None


def authenticate_action(request, s, user, proof):
    limit(request, 'broker-sensitive', user.id)
    proof_values = SimpleNamespace(current_password=proof.current_password.get_secret_value(),
                                   code=proof.code.get_secret_value())
    step_up(s, user, proof_values)
    # Consume the authenticator counter even when later broker verification fails.
    s.commit()


def connect(s, user_id, data, account=None, accepted_at=None):
    accepted_at = accepted_at or now()
    if not approved(data.broker):
        raise HTTPException(409, 'This broker integration is not available')
    if account and data.broker != account.broker:
        raise HTTPException(422, 'The broker cannot be changed')
    required = {field['name'] for field in SETUP[data.broker]['fields']} - {'client_id'}
    credentials = {key: value.get_secret_value().strip() for key, value in data.credentials.model_dump(exclude_none=True).items()}
    client_id = data.client_id.strip()
    if data.broker == 'kotakneo':
        client_id = client_id.upper()
    if data.broker == 'upstox' and credentials.get('access_token', '').lower().startswith('bearer '):
        credentials['access_token'] = credentials['access_token'][7:].strip()
    if required != credentials.keys() or (not client_id and data.broker != 'upstox') or any(not value or len(value) > 4096 or not value.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in value) for value in credentials.values()):
        raise HTTPException(422, 'Enter all required broker credentials')
    try:
        verified = verify(data.broker, dict(credentials, client_id=client_id))
    except HTTPException:
        if account:
            event(s, account, 'connection_failed')
        else:
            s.add(Audit(user_id=user_id, event='broker_connection_failed'))
        s.commit()
        raise
    client_id = verified.account_identifier
    identity = digest(client_id)
    if account and identity != account.broker_identity:
        raise HTTPException(422, 'Reconnect using the original broker account')
    creating = account is None
    if creating:
        account = Account(id=ident(), user_id=user_id, broker=data.broker, broker_identity=identity,
                          masked_client_id='••••' + (client_id[-4:] if len(client_id) > 4 else ''))
        s.add(account)
    account.nickname = data.nickname.strip()
    account.status = 'CONNECTED'
    account.verified_at = now()
    account.profile = verified.profile
    account.expires_at = verified.expires_at
    account.ciphertext = seal_credentials(user_id, account.id, dict(verified.credentials, client_id=client_id))
    account.key_version = settings.encryption_key_version
    try:
        s.flush()
        event(s, account, 'consent_accepted', CONSENT_VERSION, accepted_at)
        event(s, account, 'connected' if creating else 'credentials_updated')
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, 'This broker account cannot be registered again') from None
    return public(account)


@router.get('', dependencies=[Depends(feature)])
def directory(user=Depends(auth)):
    from app.brokers.dhan.managed_consent import callback_url as dhan_callback_url
    from app.brokers.management_oauth import callback_registration_url, oauth_ready
    from app.brokers.postbacks import postback_ready

    return {'consent': CONSENT, 'consent_version': CONSENT_VERSION, 'items': [
        {'id': broker, 'name': name, 'docs': docs, 'available': approved(broker),
         'oauth': oauth_ready(broker),
         'callback_url': callback_registration_url(broker) if oauth_ready(broker) else None,
         'callback_registration_url': callback_registration_url(broker),
         'postback_supported': postback_ready(broker),
         **({'app_consent_callback_url': dhan_callback_url()} if broker == 'dhan' else {}),
         'setup': SETUP[broker] if approved(broker) else None}
        for broker, (name, docs) in DIRECTORY.items()
    ]}


@router.get('/accounts', dependencies=[Depends(feature)])
def accounts(user=Depends(auth), s: Session = Depends(db)):
    rows = s.scalars(select(Account).where(Account.user_id == user.id, Account.removed_at.is_(None))
                     .order_by(Account.created_at.desc()))
    return {'items': [public(account) for account in rows]}


@router.post('/accounts', status_code=201, dependencies=[Depends(feature)])
def create(data: ConnectionDetails, request: Request, user=Depends(auth), s: Session = Depends(db)):
    limit(request, 'broker-connect', user.id)
    return connect(s, user.id, data)


@router.get('/accounts/{account_id}', dependencies=[Depends(feature)])
@router.get('/accounts/{account_id}/health', dependencies=[Depends(feature)])
def get_account(account_id: str, user=Depends(auth), s: Session = Depends(db)):
    return public(lookup(s, user.id, account_id))


@router.post('/accounts/{account_id}/reconnect', dependencies=[Depends(feature)])
def reconnect(account_id: str, data: ConnectionDetails, request: Request, user=Depends(auth), s: Session = Depends(db)):
    lookup(s, user.id, account_id)
    limit(request, 'broker-connect', user.id)
    return connect(s, user.id, data, lookup(s, user.id, account_id, lock=True))


@router.post('/accounts/{account_id}/validate', dependencies=[Depends(feature)])
def validate(account_id: str, request: Request, user=Depends(auth), s: Session = Depends(db)):
    limit(request, 'broker-check', user.id)
    account = lookup(s, user.id, account_id, lock=True)
    if account.broker == 'kotakneo':
        raise HTTPException(409, 'Reconnect with a fresh Kotak Neo authenticator code to verify again')
    if status(account) in {'DISABLED', 'DISCONNECTED', 'SESSION_EXPIRED'}:
        raise HTTPException(409, 'Reconnect an available broker before checking its session')
    try:
        credentials = open_credentials(user.id, account.id, account.ciphertext)
    except Exception:
        raise HTTPException(503, 'Stored credentials are unavailable. Reconnect to replace them.') from None
    if account.broker == '5paisa':
        result = account_readers.five_paisa_funds(credentials)
        if result.get('code') == 'SESSION_EXPIRED':
            account.status = 'SESSION_EXPIRED'
            event(s, account, 'connection_failed')
            s.commit()
            raise HTTPException(409, 'Reconnect your 5paisa account using a fresh request token')
        if 'data' not in result:
            raise HTTPException(503, '5paisa session verification is temporarily unavailable')
        account.verified_at = now()
        event(s, account, 'verified')
        s.commit()
        return public(account)
    try:
        verified = verify(account.broker, credentials)
        if account.broker == 'upstox' and digest(verified.account_identifier) != account.broker_identity:
            raise HTTPException(422, 'Reconnect using the original broker account')
    except HTTPException as error:
        if error.status_code in {429, 503}:
            raise
        account.status = 'CONNECTION_FAILED'
        event(s, account, 'connection_failed')
        s.commit()
        raise
    account.expires_at = min(utc(account.expires_at), verified.expires_at)
    account.verified_at = now()
    account.status = 'CONNECTED'
    account.profile = verified.profile
    event(s, account, 'verified')
    s.commit()
    return public(account)


@router.patch('/accounts/{account_id}', dependencies=[Depends(feature)])
def update_preferences(account_id: str, data: Preferences, request: Request, user=Depends(auth), s: Session = Depends(db)):
    lookup(s, user.id, account_id)
    authenticate_action(request, s, user, data)
    if data.make_default:
        s.execute(update(Account).where(Account.user_id == user.id, Account.default_slot == 1).values(default_slot=None))
    account = lookup(s, user.id, account_id, lock=True)
    account.nickname = data.nickname.strip()
    if data.make_default:
        if status(account) not in {'CONNECTED', 'SESSION_EXPIRING'}:
            raise HTTPException(409, 'Verify this broker before making it the default')
        account.default_slot = 1
    event(s, account, 'preferences_updated')
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, 'The default changed concurrently. Refresh and try again.') from None
    return public(account)


def clear_connection(s, account, *, remove=False):
    if account.broker == 'dhan':
        setup = s.scalar(select(ManagedDhanApp).where(
            ManagedDhanApp.user_id == account.user_id,
            ManagedDhanApp.client_identity == account.broker_identity,
        ).with_for_update())
        if setup:
            if remove:
                s.delete(setup)
            else:
                setup.attempt_id = None
    credentials = None
    revocation = 'not_needed'
    if account.ciphertext:
        revocation = 'manual'
        if account.broker in {'upstox', 'zerodha'}:
            revocation = 'failed'
            try:
                credentials = open_credentials(account.user_id, account.id, account.ciphertext)
            except Exception:
                pass
    if account.status == 'DISCONNECTED' and not remove and not account.ciphertext:
        return revocation, credentials
    account.ciphertext = account.key_version = account.expires_at = account.default_slot = None
    account.status = 'DISCONNECTED'
    account.profile = {}
    if remove:
        account.removed_at = now()
        account.broker_identity = None
        account.masked_client_id = '••••'
        account.nickname = ''
    event(s, account, 'removed' if remove else 'disconnected')
    return revocation, credentials


def revoke(broker, pending):
    outcome, credentials = pending
    if not credentials:
        return outcome
    token = credentials.get('access_token')
    if not token:
        return 'failed'
    if broker == 'upstox':
        return revoke_upstox(token)
    api_key = credentials.get('api_key')
    return revoke_zerodha(api_key, token) if api_key else 'failed'


def record_revocation(s, account, outcome):
    if outcome in {'revoked', 'failed'}:
        event(s, account, 'broker_revoked' if outcome == 'revoked' else 'broker_revocation_failed')


@router.post('/accounts/{account_id}/disconnect', dependencies=[Depends(feature)])
def disconnect(account_id: str, request: Request, user=Depends(auth), s: Session = Depends(db)):
    limit(request, 'broker-disconnect', user.id)
    account = lookup(s, user.id, account_id, lock=True)
    pending = clear_connection(s, account)
    s.commit()
    outcome = revoke(account.broker, pending)
    record_revocation(s, account, outcome)
    s.commit()
    return {'status': 'DISCONNECTED', 'revocation': outcome}


@router.post('/accounts/disconnect-all', dependencies=[Depends(feature)])
def disconnect_all(request: Request, user=Depends(auth), s: Session = Depends(db)):
    limit(request, 'broker-disconnect', user.id)
    accounts = list(s.scalars(select(Account).where(
        Account.user_id == user.id, Account.removed_at.is_(None), Account.status != 'DISCONNECTED',
    ).order_by(Account.id).with_for_update()))
    pending = [clear_connection(s, account) for account in accounts]
    s.execute(update(ManagedDhanApp).where(ManagedDhanApp.user_id == user.id,
                                         ManagedDhanApp.attempt_id.is_not(None)).values(attempt_id=None))
    s.commit()
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(revoke, [account.broker for account in accounts], pending))
    for account, outcome in zip(accounts, results):
        record_revocation(s, account, outcome)
    s.commit()
    return {'disconnected': len(accounts), 'revoked': results.count('revoked'),
            'manual': results.count('manual'), 'failed': results.count('failed')}


@router.delete('/accounts/{account_id}', dependencies=[Depends(feature)])
def remove_account(account_id: str, data: Proof, request: Request, user=Depends(auth), s: Session = Depends(db)):
    lookup(s, user.id, account_id)
    authenticate_action(request, s, user, data)
    account = lookup(s, user.id, account_id, lock=True)
    pending = clear_connection(s, account, remove=True)
    s.commit()
    outcome = revoke(account.broker, pending)
    record_revocation(s, account, outcome)
    s.commit()
    return {'status': 'REMOVED', 'revocation': outcome}


def revoke_zerodha(api_key, token):
    # Kite requires query parameters. Use a fixed TLS host without HTTPX URL logging.
    connection = HTTPSConnection('api.kite.trade', timeout=8)
    try:
        query = urlencode({'api_key': api_key, 'access_token': token})
        connection.request('DELETE', '/session/token?' + query, headers={'X-Kite-Version': '3'})
        response = connection.getresponse()
        if response.status == 200:
            data = json.loads(response.read(8192))
            if data.get('status') == 'success' and data.get('data') is True:
                return 'revoked'
    except (HTTPClientError, OSError, ValueError, AttributeError):
        pass
    finally:
        connection.close()
    return 'failed'


def revoke_upstox(token):
    try:
        with httpx.Client(timeout=8, follow_redirects=False) as client:
            response = client.delete('https://api.upstox.com/v2/logout',
                                     headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
            response.raise_for_status()
            if response.json().get('data') is True:
                return 'revoked'
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return 'failed'


@router.get('/accounts/{account_id}/history', dependencies=[Depends(feature)])
def history(account_id: str, user=Depends(auth), s: Session = Depends(db)):
    lookup(s, user.id, account_id)
    rows = s.scalars(select(Event).where(Event.user_id == user.id, Event.account_id == account_id)
                     .order_by(Event.created_at.desc(), Event.id.desc()).limit(50))
    return {'items': [{'event': row.event, 'consent_version': row.consent_version, 'created_at': utc(row.created_at)}
                      for row in rows]}
