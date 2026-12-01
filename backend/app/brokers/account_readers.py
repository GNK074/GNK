"""Explicit read-only account operations for managed broker sessions."""
from concurrent.futures import ThreadPoolExecutor
import json
from decimal import Decimal

import httpx

KITE = 'https://api.kite.trade'
UPSTOX = 'https://api.upstox.com/v2'
FIVE_PAISA = 'https://openapi.5paisa.com/VendorsAPI/Service1.svc'
PATHS = {
    'zerodha': (KITE, ['/orders', '/portfolio/positions', '/trades', '/portfolio/holdings', '/user/margins']),
    'upstox': (UPSTOX, ['/order/retrieve-all', '/portfolio/short-term-positions', '/order/trades/get-trades-for-day',
                       '/portfolio/long-term-holdings', '/user/get-funds-and-margin']),
    '5paisa': (FIVE_PAISA, ['/V4/OrderBook', '/V3/NetPositionNetWise', '/V1/TradeBook', '/V3/Holding', '/V4/Margin']),
}
SECTIONS = ('orders', 'positions', 'trades', 'holdings', 'funds')
COMMON = {
    'orders': dict(orderId='order_id', transactionType='transaction_type', quantity='quantity', price='price',
                   orderStatus='status', productType='product', orderType='order_type'),
    'positions': dict(netQty='quantity', productType='product', realizedProfit='realised',
                      unrealizedProfit='unrealised', buyAvg='buy_price', sellAvg='sell_price'),
    'trades': dict(orderId='order_id', exchangeTradeId='trade_id', transactionType='transaction_type',
                   tradedQuantity='quantity', tradedPrice='average_price', exchangeTime='exchange_timestamp'),
    'holdings': dict(exchange='exchange', totalQty='quantity', avgCostPrice='average_price'),
}
FIVE_FIELDS = {
    'orders': dict(tradingSymbol='ScripName', orderId='BrokerOrderId', transactionType='BuySell',
                   quantity='Qty', price='Rate', orderStatus='OrderStatus', productType='DelvIntra'),
    'positions': dict(tradingSymbol='ScripName', netQty='NetQty', productType='OrderFor',
                      realizedProfit='BookedPL', buyAvg='BuyAvgRate', sellAvg='SellAvgRate'),
    'trades': dict(tradingSymbol='ScripName', orderId='ExchOrderID', exchangeTradeId='ExchangeTradeID',
                   transactionType='BuySell', tradedQuantity='Qty', tradedPrice='Rate', exchangeTime='ExchangeTradeTime'),
    'holdings': dict(tradingSymbol='Symbol', exchange='Exch', totalQty='Quantity', avgCostPrice='AvgRate'),
    'funds': dict(availableBalance='NetAvailableMargin', utilizedAmount='MarginUtilized',
                  collateralAmount='CollateralValueAfterHairCut'),
}
FIVE_DATA = dict(zip(SECTIONS, ('OrderBookDetail', 'NetPositionDetail', 'TradeBookDetail', 'Data', 'EquityMargin')))


def project(row, fields):
    return {key: row[field] for key, field in fields.items()
            if isinstance(row.get(field), (str, int, Decimal)) and not isinstance(row[field], bool)}


def normalize(broker, section, response):
    if broker == '5paisa':
        body = response['body']
        if body['Status'] == 9:
            return {'code': 'SESSION_EXPIRED', 'error': 'Reconnect the broker account.'}
        if str(response['head']['status']) != '0':
            raise ValueError()
        if body['Status'] == 1 and section != 'funds':
            return {'data': []}
        if body['Status'] != 0:
            raise ValueError()
        rows = body[FIVE_DATA[section]]
        fields = FIVE_FIELDS[section]
        if section == 'funds':
            if not isinstance(rows, list) or len(rows) != 1:
                raise ValueError()
            return {'data': project(rows[0], fields)}
    else:
        if response['status'] != 'success':
            raise ValueError()
        rows = response['data']
        if section == 'funds':
            equity = rows['equity']
            if broker == 'zerodha':
                available = project(equity['available'], {'collateralAmount': 'collateral'})
                return {'data': {**available, **project(equity, {'availableBalance': 'net'}),
                                 **project(equity['utilised'], {'utilizedAmount': 'debits'})}}
            return {'data': project(equity, dict(availableBalance='available_margin', utilizedAmount='used_margin'))}
        if broker == 'zerodha' and section == 'positions':
            rows = rows['net']
        symbol = 'tradingsymbol' if broker == 'zerodha' else 'trading_symbol'
        fields = {**COMMON[section], 'tradingSymbol': symbol}
        if broker == 'zerodha' and section == 'trades':
            fields['exchangeTime'] = 'fill_timestamp'
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError()
    return {'data': [project(row, fields) for row in rows]}


def fetch(client, broker, section, url, headers, body):
    try:
        with client.stream('POST' if body else 'GET', url, headers=headers, json=body) as response:
            if response.status_code == 401:
                return {'code': 'SESSION_EXPIRED', 'error': 'Reconnect the broker account.'}
            if response.status_code == 403:
                return {'error': 'The broker denied access to this information.'}
            if response.status_code == 429:
                return {'error': 'The broker rate limit was reached.'}
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_bytes():
                payload.extend(chunk)
                if len(payload) > 8_000_000:
                    raise ValueError()
        return normalize(broker, section, json.loads(payload, parse_float=Decimal))
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        return {'error': 'Broker data is temporarily unavailable.'}


def five_paisa_funds(credentials):
    return snapshot('5paisa', credentials, sections=('funds',))['funds']


def snapshot(broker, credentials, transport=None, sections=SECTIONS):
    base, paths = PATHS[broker]
    token = credentials['access_token']
    headers = {'Accept': 'application/json', 'Authorization': 'Bearer ' + token}
    body = None
    if broker == 'zerodha':
        headers.update({'X-Kite-Version': '3', 'Authorization': 'token ' + credentials['api_key'] + ':' + token})
    if broker == '5paisa':
        body = {'head': {'key': credentials['app_key']}, 'body': {'ClientCode': credentials['client_id']}}
    with httpx.Client(transport=transport, timeout=httpx.Timeout(12, connect=5),
                      follow_redirects=False, trust_env=False) as client, ThreadPoolExecutor(max_workers=3) as executor:
        pending = {section: executor.submit(fetch, client, broker, section, base + path, headers, body)
                   for section, path in zip(SECTIONS, paths) if section in sections}
        return {section: future.result() for section, future in pending.items()}
