"""Read the signed-in user's Dhan account without writing to either ledger."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from time import sleep

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.brokers import account_readers
from app.brokers.dhan.client import DhanClient, DhanError
from app.brokers.management import Account, feature, lookup, public, status
from app.core.config import now
from app.database.session import db
from app.models.trading import PlatformControl, RiskConfiguration
from app.security.authentication import auth, limit
from app.security.encryption import open_credentials

SUPPORTED = {'dhan', *account_readers.PATHS}
CONNECTED = {'CONNECTED', 'SESSION_EXPIRING'}
RISK_LIMITS = ('max_quantity', 'max_order_value', 'max_daily_orders', 'max_daily_loss', 'max_positions')

router = APIRouter(prefix='/api/v1/brokers', tags=['Broker Management'])

FIELDS = {
    'orders': ('orderId', 'securityId', 'exchangeSegment', 'remainingQuantity', 'filledQty', 'tradingSymbol', 'transactionType', 'quantity', 'price', 'orderStatus', 'productType', 'orderType'),
    'positions': ('securityId', 'exchangeSegment', 'tradingSymbol', 'positionType', 'netQty', 'productType', 'buyAvg', 'sellAvg', 'realizedProfit', 'unrealizedProfit'),
    'trades': ('orderId', 'exchangeTradeId', 'tradingSymbol', 'transactionType', 'tradedQuantity', 'tradedPrice', 'exchangeTime'),
    'holdings': ('tradingSymbol', 'exchange', 'totalQty', 'availableQty', 'avgCostPrice'),
    'funds': ('availabelBalance', 'availableBalance', 'utilizedAmount', 'withdrawableBalance', 'collateralAmount'),
}


def project(row, fields):
    return {key: row[key] for key in fields if isinstance(row.get(key), (str, int, Decimal))
            and not isinstance(row[key], bool)}


def fetch_section(client_id, token, section):
    try:
        payload = DhanClient(client_id, token).read(section)
        if section == 'funds' and isinstance(payload, dict):
            return {'data': project(payload, FIELDS[section])}
        if section != 'funds' and isinstance(payload, list) and all(isinstance(row, dict) for row in payload):
            return {'data': [project(row, FIELDS[section]) for row in payload]}
    except DhanError as error:
        messages = {
            'SESSION_EXPIRED': 'Your Dhan session expired. Reconnect the account.',
            'PERMISSION_DENIED': 'Dhan denied access to this information.',
            'RATE_LIMITED': 'Dhan is receiving too many requests. Try again shortly.',
        }
        return {'error': messages.get(error.code, 'Dhan data is temporarily unavailable.'), 'code': error.code}
    return {'error': 'Dhan returned an unexpected response.'}


def snapshot(client_id, token):
    with ThreadPoolExecutor(max_workers=3) as executor:
        first = ('orders', 'positions', 'trades')
        second = ('holdings', 'funds')
        pending = {section: executor.submit(fetch_section, client_id, token, section) for section in first}
        results = {section: future.result() for section, future in pending.items()}
        # The Dhan transport shares a per-account limit of four requests per second.
        sleep(1)
        pending = {section: executor.submit(fetch_section, client_id, token, section) for section in second}
        results.update({section: future.result() for section, future in pending.items()})
    return results


def read_account(s, user_id, account, request, broker_only=None):
    broker = account.broker
    if broker not in SUPPORTED or (broker_only and broker != broker_only) or status(account) not in CONNECTED:
        raise HTTPException(409, 'Connect or reconnect a supported account in Broker Management.')
    limit(request, 'dhan-account-snapshot' if broker == 'dhan' else 'broker-account-snapshot', user_id)
    try:
        account_id, ciphertext = account.id, account.ciphertext
        credentials = open_credentials(user_id, account_id, ciphertext)
        required = {'dhan': ('client_id',), 'zerodha': ('api_key',), '5paisa': ('app_key', 'client_id')}
        if not all(isinstance(credentials.get(key), str) and credentials[key]
                   for key in ('access_token', *required.get(broker, ()))):
            raise ValueError()
    except Exception:
        raise HTTPException(409, 'Stored broker credentials are unavailable. Reconnect the account.') from None
    s.rollback()
    sections = (snapshot(credentials['client_id'], credentials['access_token']) if broker == 'dhan'
                else account_readers.snapshot(broker, credentials))
    # Recheck after the network reads so disconnected or replaced credentials
    # cannot publish results from the previous connection.
    current = lookup(s, user_id, account_id)
    if current.ciphertext != ciphertext or status(current) not in CONNECTED:
        raise HTTPException(409, 'The broker connection changed. Refresh the broker account.')
    return {'as_of': now(), 'sections': sections}


def total(positions, field):
    if positions is None:
        return None
    try:
        values = [Decimal(str(row[field])) for row in positions]
        if all(value.is_finite() for value in values):
            return str(sum(values, Decimal(0)))
    except (KeyError, InvalidOperation):
        pass
    return None


def risk_summary(s, user_id, sections):
    positions = sections['positions'].get('data')
    orders = sections['orders'].get('data')
    limits = s.scalar(select(RiskConfiguration).where(RiskConfiguration.user_id == user_id))
    platform = s.get(PlatformControl, 'global')
    return {
        'position_rows': len(positions) if positions is not None else None,
        'order_rows': len(orders) if orders is not None else None,
        'realized_pnl': total(positions, 'realizedProfit'),
        'unrealized_pnl': total(positions, 'unrealizedProfit'),
        'limits': {
            key: str(getattr(limits, key) if limits else RiskConfiguration.__table__.c[key].default.arg)
            for key in RISK_LIMITS
        },
        'user_stop': limits.kill_switch if limits else False,
        'platform_stop': platform is None or platform.kill_switch,
    }


@router.get('/dhan/account-sync', dependencies=[Depends(feature)])
def synced_dhan_account(request: Request, account_id: str | None = None,
                        user=Depends(auth), s: Session = Depends(db)):
    return sync_accounts(s, user.id, account_id, request, broker_only='dhan')


@router.get('/account-sync', dependencies=[Depends(feature)])
def synced_broker_account(request: Request, account_id: str | None = None,
                          user=Depends(auth), s: Session = Depends(db)):
    return sync_accounts(s, user.id, account_id, request)


def sync_accounts(s, user_id, account_id, request, broker_only=None):
    supported = {broker_only} if broker_only else SUPPORTED
    accounts = s.scalars(select(Account).where(
        Account.user_id == user_id, Account.broker.in_(supported), Account.removed_at.is_(None),
    ).order_by(Account.created_at, Account.id)).all()
    eligible = {row.id: row for row in accounts if status(row) in CONNECTED}
    choices = [{key: value for key, value in public(row).items() if key != 'profile'}
               for row in eligible.values()]
    if account_id is not None:
        account = lookup(s, user_id, account_id)
    else:
        account = next((row for row in eligible.values() if row.default_slot == 1),
                       next(iter(eligible.values()), None))
    if account is None:
        return {'accounts': choices, 'account_id': None, 'snapshot': None}
    selected = account.id
    result = read_account(s, user_id, account, request, broker_only)
    if any(section.get('code') == 'SESSION_EXPIRED' for section in result['sections'].values()):
        raise HTTPException(409, 'The broker reports that the session expired. Reconnect the account.')
    result['risk'] = risk_summary(s, user_id, result['sections'])
    return {'accounts': choices, 'account_id': selected, 'snapshot': result}


@router.get('/accounts/{account_id}/dhan-snapshot', dependencies=[Depends(feature)])
def dhan_snapshot(account_id: str, request: Request, user=Depends(auth), s: Session = Depends(db)):
    user_id = user.id
    return read_account(s, user_id, lookup(s, user_id, account_id), request, broker_only='dhan')
