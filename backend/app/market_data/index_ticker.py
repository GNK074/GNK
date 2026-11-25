"""Read-only GNK ticker backed by an operator-configured index data feed."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security.authentication import auth

router = APIRouter(prefix='/api/v1/gnk/market', tags=['GNK market indices'])

INDICES = (
    ('NIFTY_50', 'Nifty 50'), ('NIFTY_NEXT_50', 'Nifty Next 50'),
    ('NIFTY_BANK', 'Nifty Bank'), ('INDIA_VIX', 'India VIX'),
    ('FIN_NIFTY', 'Fin Nifty'), ('SENSEX', 'Sensex'), ('BANKEX', 'Bankex'),
)
INDEX_CODES = frozenset(code for code, _ in INDICES)
POLL_SECONDS = 5
FRESH_SECONDS = 30


class TickerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='GNK_INDEX_', extra='ignore')
    feed_url: SecretStr = SecretStr('')
    feed_token: SecretStr = SecretStr('')


class Quote(BaseModel):
    code: str
    value: Decimal = Field(gt=0, max_digits=14, decimal_places=6)
    previous_close: Decimal = Field(gt=0, max_digits=14, decimal_places=6)
    as_of: AwareDatetime
    delay_seconds: int = Field(ge=0, le=86400)


def feed_quotes(config: TickerSettings) -> dict[str, Quote]:
    url = config.feed_url.get_secret_value()
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError('Invalid index feed URL')
    token = config.feed_token.get_secret_value()
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
        with client.stream('GET', url, headers=headers) as response:
            response.raise_for_status()
            body = bytearray()
            for block in response.iter_bytes(chunk_size=4096):
                body.extend(block)
                if len(body) > 65536:
                    raise ValueError('Index feed response too large')
    payload = json.loads(body)
    if not isinstance(payload, dict) or not isinstance(payload.get('quotes'), list):
        raise ValueError('Invalid index feed payload')

    quotes = {}
    now = datetime.now(timezone.utc)
    for item in payload['quotes']:
        if not isinstance(item, dict) or not isinstance(item.get('code'), str) or item['code'] not in INDEX_CODES:
            continue
        try:
            quote = Quote.model_validate(item)
        except ValidationError:
            continue
        age = (now - quote.as_of).total_seconds()
        if age < -5 or quote.code in quotes:
            raise ValueError('Ambiguous or future-dated index feed')
        quotes[quote.code] = quote
    if not quotes:
        raise ValueError('Index feed returned no valid quotes')
    return quotes


class TickerCache:
    def __init__(self):
        self.lock = Lock()
        self.next_refresh = 0.0
        self.quotes: dict[str, Quote] = {}
        self.available = False

    def refresh(self, config: TickerSettings) -> tuple[dict[str, Quote], bool]:
        with self.lock:
            started = monotonic()
            if started >= self.next_refresh:
                try:
                    incoming = feed_quotes(config)
                    for code, quote in incoming.items():
                        old = self.quotes.get(code)
                        if old is None or quote.as_of >= old.as_of:
                            self.quotes[code] = quote
                    self.available = True
                except (httpx.HTTPError, ValueError, httpx.InvalidURL):
                    self.available = False
                self.next_refresh = started + POLL_SECONDS
            return self.quotes.copy(), self.available


config = TickerSettings()
cache = TickerCache()


def format_quote(code: str, name: str, quote: Quote | None, available: bool, now: datetime) -> dict:
    if quote is None:
        return {'code': code, 'name': name, 'status': 'unavailable'}
    age = now - quote.as_of
    if not available or age > timedelta(seconds=quote.delay_seconds + FRESH_SECONDS):
        status = 'stale'
    else:
        status = 'delayed' if quote.delay_seconds else 'live'
    change = quote.value - quote.previous_close
    return {
        'code': code, 'name': name, 'status': status, 'value': str(quote.value),
        'change': str(change), 'change_percent': str((change * 100 / quote.previous_close).quantize(Decimal('0.01'))),
        'as_of': quote.as_of,
    }


@router.get('/indices')
def indices(user=Depends(auth)):
    configured = bool(config.feed_url.get_secret_value())
    quotes, available = cache.refresh(config) if configured else ({}, False)
    now = datetime.now(timezone.utc)
    return {
        'configured': configured,
        'refresh_seconds': POLL_SECONDS,
        'indices': [format_quote(code, name, quotes.get(code), available, now) for code, name in INDICES],
    }
