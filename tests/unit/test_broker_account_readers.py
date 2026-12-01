import json

import httpx
import pytest

from app.brokers import account_readers


@pytest.mark.parametrize(('broker', 'host', 'paths', 'authorization'), [
    ('zerodha', 'api.kite.trade', ['/orders', '/portfolio/positions', '/trades',
                                  '/portfolio/holdings', '/user/margins'], 'token kite-key:secret'),
    ('upstox', 'api.upstox.com', ['/v2/order/retrieve-all', '/v2/portfolio/short-term-positions',
                                  '/v2/order/trades/get-trades-for-day', '/v2/portfolio/long-term-holdings',
                                  '/v2/user/get-funds-and-margin'], 'Bearer secret'),
    ('5paisa', 'openapi.5paisa.com', ['/V4/OrderBook', '/V3/NetPositionNetWise', '/V1/TradeBook',
                                     '/V3/Holding', '/V4/Margin'], 'Bearer secret'),
])
def test_account_reader_only_calls_the_documented_read_operations(broker, host, paths, authorization):
    seen = set()
    section_paths = {path: section for path, section in zip(paths, account_readers.SECTIONS)}

    def respond(request):
        path = request.url.path.removeprefix('/VendorsAPI/Service1.svc')
        seen.add(path)
        section = section_paths[path]
        assert request.url.host == host
        assert request.headers['authorization'] == authorization
        if broker == '5paisa':
            assert request.method == 'POST'
            assert json.loads(request.content) == {'head': {'key': 'app-key'}, 'body': {'ClientCode': 'client-code'}}
            rows = {
                'orders': ('OrderBookDetail', [{'ScripName': 'EXAMPLE', 'BrokerOrderId': 5}]),
                'positions': ('NetPositionDetail', [{'ScripName': 'EXAMPLE', 'NetQty': -2}]),
                'trades': ('TradeBookDetail', [{'ScripName': 'EXAMPLE', 'Qty': 3}]),
                'holdings': ('Data', [{'Symbol': 'EXAMPLE', 'Quantity': 4}]),
                'funds': ('EquityMargin', [{'NetAvailableMargin': 100}]),
            }
            key, data = rows[section]
            return httpx.Response(200, json={'head': {'status': '0'}, 'body': {'Status': 0, key: data}})
        assert request.method == 'GET'
        if broker == 'zerodha':
            assert request.headers['x-kite-version'] == '3'
        symbol = 'tradingsymbol' if broker == 'zerodha' else 'trading_symbol'
        data = [{symbol: 'EXAMPLE', 'quantity': 3, 'order_id': 'external-order', 'secret': 'must not leak'}]
        if section == 'positions':
            data = [{symbol: 'EXAMPLE', 'quantity': -2}]
            if broker == 'zerodha':
                data = {'net': data, 'day': data}
        if section == 'funds':
            equity = {'net': 100, 'available': {}, 'utilised': {}} if broker == 'zerodha' else {'available_margin': 100}
            data = {'equity': equity}
        return httpx.Response(200, json={'status': 'success', 'data': data})

    snapshot = account_readers.snapshot(broker, dict(access_token='secret', api_key='kite-key',
                                                     app_key='app-key', client_id='client-code'),
                                        transport=httpx.MockTransport(respond))
    assert seen == set(paths)
    assert snapshot['orders']['data'][0]['tradingSymbol'] == 'EXAMPLE'
    assert snapshot['orders']['data'][0]['orderId'] in ('external-order', 5)
    assert snapshot['positions']['data'] == [{'tradingSymbol': 'EXAMPLE', 'netQty': -2}]
    assert snapshot['trades']['data'][0]['tradedQuantity'] == 3
    assert snapshot['funds']['data']['availableBalance'] == 100
    assert 'secret' not in repr(snapshot)


def test_five_paisa_distinguishes_no_records_from_invalid_session():
    def respond(request):
        status = 9 if request.url.path.endswith('/V4/Margin') else 1
        return httpx.Response(200, json={'head': {'status': '0'}, 'body': {'Status': status}})

    snapshot = account_readers.snapshot('5paisa', dict(access_token='x', app_key='x', client_id='x'),
                                        transport=httpx.MockTransport(respond))
    assert snapshot['orders'] == {'data': []}
    assert snapshot['funds']['code'] == 'SESSION_EXPIRED'
