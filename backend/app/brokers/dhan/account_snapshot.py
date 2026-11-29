"""Read the signed-in user's Dhan account without writing to either ledger."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from time import sleep

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.brokers.dhan.client import DhanClient, DhanError
from app.brokers.management import feature, lookup, status
from app.core.config import now
from app.database.session import db
from app.security.authentication import auth, limit
from app.security.encryption import open_credentials

router = APIRouter(prefix='/api/v1/brokers', tags=['Broker Management'])

FIELDS = {
    'orders': ('orderId', 'tradingSymbol', 'transactionType', 'quantity', 'price', 'orderStatus', 'productType', 'orderType'),
    'positions': ('tradingSymbol', 'positionType', 'netQty', 'productType', 'buyAvg', 'sellAvg', 'realizedProfit', 'unrealizedProfit'),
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
        return {'error': messages.get(error.code, 'Dhan data is temporarily unavailable.')}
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


@router.get('/accounts/{account_id}/dhan-snapshot', dependencies=[Depends(feature)])
def dhan_snapshot(account_id: str, request: Request, user=Depends(auth), s: Session = Depends(db)):
    account = lookup(s, user.id, account_id)
    if account.broker != 'dhan' or status(account) not in {'CONNECTED', 'SESSION_EXPIRING'}:
        raise HTTPException(409, 'Connect or reconnect your DhanHQ account in Broker Management.')
    limit(request, 'dhan-account-snapshot', user.id)
    try:
        credentials = open_credentials(user.id, account.id, account.ciphertext)
        client_id, token = credentials['client_id'], credentials['access_token']
    except Exception:
        raise HTTPException(409, 'Stored Dhan credentials are unavailable. Reconnect the account.') from None
    s.rollback()
    sections = snapshot(client_id, token)
    return {'as_of': now(), 'sections': sections}
