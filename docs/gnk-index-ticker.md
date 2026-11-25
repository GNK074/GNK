# GNK dashboard index ticker

The signed-in dashboard reads `GET /api/v1/gnk/market/indices`. It displays
Nifty 50, Nifty Next 50, Nifty Bank, India VIX, Fin Nifty, Sensex and Bankex.
With no configured feed each index shows an unavailable placeholder.

## Connect a market-data feed

Set `GNK_INDEX_FEED_URL` to an HTTPS snapshot endpoint authorized to supply
all seven indices for display in GNK. Set `GNK_INDEX_FEED_TOKEN` if the endpoint
requires a bearer token. These are backend environment settings. GNK does not
use a brokerage account for this feed.

The endpoint must return an object with a `quotes` array. Each quote supplies
`code`, `value`, `previous_close`, `as_of` (a timezone-aware quote timestamp),
and `delay_seconds` (zero for undelayed quotes). Valid codes are
`NIFTY_50`, `NIFTY_NEXT_50`, `NIFTY_BANK`, `INDIA_VIX`, `FIN_NIFTY`,
`SENSEX`, and `BANKEX`.

GNK derives points and percentage change from the prior close. The dashboard
polls every five seconds when visible and configured. Values older than their
declared delay plus a 30-second freshness allowance are stale. An upstream
failure preserves the last good values and marks them stale. Missing indices
display placeholders.
