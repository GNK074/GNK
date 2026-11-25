from datetime import datetime, timedelta, timezone

from app.market_data import index_ticker
from test_auth import client
from test_gnk_paper import login, traders

PATH = '/api/v1/gnk/market/indices'


def test_signed_in_ticker_lists_indices_without_inventing_quotes(traders, monkeypatch):
    c = traders
    monkeypatch.setattr(index_ticker, 'config', index_ticker.TickerSettings(feed_url=''))
    assert c.get(PATH).status_code == 401
    login(c, 0)
    data = c.get(PATH).json()
    assert not data['configured']
    assert [row['name'] for row in data['indices']] == [
        'Nifty 50', 'Nifty Next 50', 'Nifty Bank', 'India VIX', 'Fin Nifty', 'Sensex', 'Bankex',
    ]
    assert all(row['status'] == 'unavailable' and 'value' not in row for row in data['indices'])


def test_feed_updates_calculates_changes_and_preserves_stale_quotes(traders, monkeypatch):
    c = traders
    login(c, 0)
    now = datetime.now(timezone.utc)
    local_cache = index_ticker.TickerCache()
    monkeypatch.setattr(index_ticker, 'cache', local_cache)
    monkeypatch.setattr(index_ticker, 'config', index_ticker.TickerSettings(feed_url='https://indices.example/quotes'))
    httpx = index_ticker.httpx
    client_class = httpx.Client
    calls = []
    body = {'quotes': [
        {'code': 'NIFTY_50', 'value': '105', 'previous_close': '100', 'as_of': now.isoformat(), 'delay_seconds': 0},
        {'code': 'SENSEX', 'value': '190', 'previous_close': '200',
         'as_of': (now - timedelta(minutes=15)).isoformat(), 'delay_seconds': 900},
    ]}

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=body) if len(calls) == 1 else httpx.Response(503)

    monkeypatch.setattr(httpx, 'Client', lambda **options: client_class(
        transport=httpx.MockTransport(respond), **options,
    ))
    data = c.get(PATH).json()
    quotes = {item['code']: item for item in data['indices']}
    assert data['configured']
    assert (quotes['NIFTY_50']['status'], quotes['NIFTY_50']['change'], quotes['NIFTY_50']['change_percent']) == (
        'live', '5', '5.00',
    )
    assert (quotes['SENSEX']['status'], quotes['SENSEX']['change'], quotes['SENSEX']['change_percent']) == (
        'delayed', '-10', '-5.00',
    )
    assert quotes['BANKEX']['status'] == 'unavailable'
    assert c.get(PATH).json() == data
    assert len(calls) == 1

    local_cache.next_refresh = 0
    after_failure = {item['code']: item for item in c.get(PATH).json()['indices']}
    assert after_failure['NIFTY_50']['status'] == after_failure['SENSEX']['status'] == 'stale'
    assert after_failure['NIFTY_50']['value'] == '105'
