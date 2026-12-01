# GNK Algo Broker Management

## Repository analysis

Baseline `c117846` from `GNK074/GNK` main. GNK uses React/Vite and FastAPI, PostgreSQL via SQLAlchemy and Alembic, Redis, strict session cookies, CSRF, MFA, tenant context and an audit-backed notification inbox. Before this change the workspace redirected the proposed broker URL, while the source retained individual broker verifiers and legacy broker records used elsewhere. The feature adds a separate profile connection store to avoid changing those contracts, migrating existing account credentials or sharing these sessions with execution.

The Tradevia dashboard was unavailable through the public fetch. The implementation uses the existing GNK theme and official broker API documentation.

## Architecture and security

1. The authenticated workspace loads a ten-broker directory and owner-scoped connection records. The feature and enabled integrations are opt-in configuration. Availability means an operator allowlisted a coded integration.
2. A connection needs versioned consent, the signed-in GNK session, and CSRF proof. The broker profile must establish the expected user ID and a usable expiry before credentials are stored. Dhan supplies its token validity. Kite and Upstox use their documented daily cutoff estimates, with manual rechecks never extending the recorded cutoff. Display timezone is Asia/Kolkata.
3. Manual tokens enter via request bodies. Managed account responses expose a masked ID, sanitized segment and permission labels, timestamps, and health state. The store uses the existing MultiFernet encryption keyring and records the key version. Credential envelopes bind the owner and account. PostgreSQL row policies and explicit owner predicates apply to accounts and events. Global broker identity uniqueness uses a SHA-256 account identifier fingerprint and returns a generic conflict.
4. Optional Upstox hosted authorization uses the broker's authorization-code flow. Redis stores an encrypted, expiring ticket keyed by a hash of state and the random Secure HttpOnly browser cookie. GETDEL atomically consumes the ticket. The callback rechecks the originating GNK session, provider configuration and selected account. Server-side exchange and profile verification precede persistence. The callback redirects to a fixed relative path with a result and, on success, an opaque GNK record ID.
5. Account checks use bounded upstream timeouts and Redis rate limits. Disconnect clears the local credential and default transactionally, then attempts Kite or Upstox API-session revocation. DhanHQ users can manage their tokens through Dhan Web. A failed revocation leaves the account disconnected and tells the user to revoke manually. Remove clears the fingerprint and nickname and retains the audit events. No order, position or strategy action is performed.
6. Account events hold consent acceptance time and connection activity. Existing GNK notification inbox receives connection, failure, replacement and disconnection events. Provider error bodies stay out of user-facing responses.

## Configuration and broker setup

Use a separate staging database and Redis instance. Apply GNK's existing secret-management process for its JWT and field encryption keys. Keep previous field keys available while records are still encrypted with them. A managed key service and rewrapping job are outstanding.

- `BROKER_MANAGEMENT_ENABLED=false` is the default.
- `BROKER_MANAGEMENT_APPROVED=` is empty by default. For staging with approved test accounts, set a comma-separated subset of `dhan,zerodha,upstox,5paisa,angelone,fyers,groww,aliceblue,kotakneo,shoonya`.
- For Upstox hosted authorization, set `BROKER_UPSTOX_OAUTH_KEY` and inject `BROKER_UPSTOX_OAUTH_SECRET` into the API environment through the staging secret manager. Register the exact HTTPS public callback, e.g. `https://staging.example.com/api/v1/brokers/upstox/callback`, matching `FRONTEND_URL` without a path. Do not enable this on an HTTP ingress. The browser requires a Secure cookie. Use Redis 6.2 or newer. Keep full callback query strings out of proxy, application and tracing logs.
- For DhanHQ app consent, keep `dhan` in `BROKER_MANAGEMENT_APPROVED`, set `DHAN_OAUTH_ENABLED=true`, and use an HTTPS `FRONTEND_URL`. In the user's Dhan API app, register the exact callback shown in GNK, for example `https://gnkalgo.com/api/v1/brokers/dhan/consent/callback`. The user saves their own app credentials in GNK and signs in at Dhan. Disconnect clears GNK's session token and cancels any pending login. Remove the saved app or the managed account to erase the saved app credentials. Dhan setup defaults to access-token verification. Choose Use Dhan app consent to start the optional broker redirect flow. [DhanHQ SDK authentication](https://github.com/dhan-oss/DhanHQ-py/blob/main/src/dhanhq/auth.py)
- For the GNK callback subdomain, install `infrastructure/nginx/gnkalgo-dhan-callback.conf` on the HTTPS host, test it with a synthetic callback, then set `DHAN_OAUTH_CALLBACK_URL=https://app.gnkalgo.com/api/broker/callback/`. This callback-only host forwards to the apex HTTPS endpoint, where the host-only browser cookie is checked. Configure the exact published URL on the user's Dhan API app. After a callback URL changes, save credentials for a Dhan app registered to the new address before starting another login.
- Angel One and FYERS reuse GNK profile checks. Angel One requires the verified server egress IP. Groww, Alice Blue and Shoonya call their official profile APIs with provider-issued tokens. Kotak Neo verifies a short-lived View session with a current authenticator code. Kotak reconnection requires a fresh code. GNK discards the code and mobile number after verification and does not request the broker MPIN.
- Zerodha Kite manual verification uses the user's Kite user ID, API key and token acquired through Kite Connect. [Kite Connect user API](https://kite.trade/docs/connect/v3/user/)
- Upstox accepts a user ID and token issued by Upstox. With hosted authorization configured, the GNK wizard redirects to Upstox and performs server-side exchange. [Upstox authentication](https://upstox.com/developer/api-documentation/authentication/) · [Upstox profile](https://upstox.com/developer/api-documentation/get-profile/) · [Upstox logout](https://upstox.com/developer/api-documentation/logout/)

## API

Prefix `/api/v1/brokers`, matching the existing cookie path and GNK API client. Authenticated mutations use GNK's CSRF header. Account preferences and removal take the current GNK password and authenticator code. Connect, reconnect, hosted authorization and disconnect use the signed-in GNK session and CSRF protection. Account IDs are GNK IDs.

| Method and path | Operation |
| --- | --- |
| GET `/` (without trailing slash) | Directory, eligibility, setup and consent version |
| GET, POST `/accounts` | List owner accounts or create a verified connection |
| GET, PATCH, DELETE `/accounts/{id}` | Masked account detail, nickname/default, or remove |
| POST `/accounts/{id}/validate` | Verify the existing token against the broker |
| POST `/accounts/{id}/reconnect` | Replace the token for the verified original broker identity |
| POST `/accounts/{id}/disconnect` | Clear local access and attempt supported broker revocation |
| POST `/accounts/disconnect-all` | Clear all of the signed-in user’s broker connections and report revocation outcomes |
| GET `/accounts/{id}/health`, `/accounts/{id}/history` | Current session state or recent audit events |
| POST `/upstox/authorize` | Create a single-use authorization request |
| GET `/upstox/callback` | Consume browser-bound state and verify an Upstox session |

See the generated FastAPI schema in a development environment for payload definitions. The callback is omitted from interactive API documentation.

## Broker Callback & Postback URLs

The Broker Management dialog lists all ten brokers and shows their callback and postback availability. It displays the exact Upstox and Zerodha Kite HTTPS callbacks for app registration before the app key and secret are configured. Hosted authorization starts only after the approved app credentials are configured. DhanHQ app consent shows its exact callback and optional postback in the Dhan setup dialog. Register the optional private postback URL in the Dhan API settings. The manual token flow uses the postback setting when generating the access token in Dhan Web. The URL expires in 30 days and regeneration replaces it for that user and client ID. A delivery is accepted only for a verified, active matching connection. GNK records arrival time without updating orders. Upstox uses a private postback URL registered in Developer Apps. Kite HTTPS postbacks require an approved platform app and the operator's Kite API secret for checksum validation. Register the generated private URL in that Kite app. Kite and Upstox register one webhook URL per developer app. GNK’s generated URLs are account-bound, so a shared developer app cannot use separate account URLs concurrently. Individual Kite apps can use their broker WebSocket for personal order updates.

The callback and postback URLs serve different purposes. The postback URL contains a secret in its path. Redact that path at every ingress and disable raw request logging in the application server. The GNK production HTTPS virtual host must skip access logging for postbacks and all hosted callbacks on both listeners. Verify with a synthetic request path before enabling delivery. Reload or recreate the Compose Nginx service when deploying the logging change.

## Production connection rollout

The central production profile at /opt/GNK/.env enables Broker Management with the allowlist `dhan,zerodha,upstox`. This makes the three implemented profile connection flows available to signed-in users. The other seven entries remain Coming Soon. Live trading stays disabled. Upstox uses manual token verification when hosted OAuth is unconfigured.

To return to directory-only mode, clear `BROKER_MANAGEMENT_APPROVED` in the private production profile and recreate the API container with the production Compose files. Verify the running directory and public health endpoint after changing the allowlist. Keep the production profile and broker credentials outside Git.

## DhanHQ account synchronization

Trading and Portfolio show a separate DhanHQ breakdown. Sync all refreshes orders, positions, fills, holdings, and fund limits for the selected connected Dhan account. The owner-scoped snapshot uses read-only broker requests and reports individual failures when other sections succeed. The paper ledger and live execution settings are independent of this view.

Authenticated API: GET /api/v1/brokers/accounts/{id}/dhan-snapshot.

## Staging and rollback

1. Use a clean checkout containing the feature commit. Build the API and frontend using the existing repository deployment instructions.
2. Back up the staging database. Use `alembic -c backend/alembic.ini upgrade head` with the staging migration role. Confirm revision `0014` and verify the runtime role can use the managed broker and Dhan app tables with forced tenant isolation.
3. Enable the feature for staging. First check empty and Coming Soon states with an empty allowlist. Test approved profile credentials only. Keep all trading execution out of the test.
4. Confirm consent, MFA, owner isolation between two signed-in users, expiry, revocation and callback redirects. Check all four themes and mobile widths in a browser. Verify redirect registration and log redaction at the actual HTTPS edge.
5. To disable the feature, set `BROKER_MANAGEMENT_ENABLED=false` and restart the API. To remove the schema, first disable the feature, take a backup and run `alembic -c backend/alembic.ini downgrade 0012` using the migration role. Downgrade destroys the managed connection and audit tables.

## Verification and unfinished scope

The frontend production build passed. The focused backend run passed all 26 tests. SQLite successfully upgraded to 0013, downgraded to 0012 and reapplied 0013.

The focused suite uses mocked broker transport and Redis, SQLite and GNK cookie/CSRF checks. A dedicated route test exercises the actual password and TOTP step-up and verifies recovery from a bad password and rejection of TOTP replay. The other route tests stub step-up. Validate PostgreSQL row policies, proxy behavior, real broker behavior, theme and mobile UAT, and production secret operations in staging.

The remaining implementation includes Dhan and Kite hosted login, any broker-required PKCE and partner-specific handshakes, seven Coming Soon integrations, fuller session state handling, background health checks and expiry notifications, email preferences and delivery, optional AI assistance, and an administrative approval/monitoring interface. Active provider approvals and GNK's regulatory status were not established. Before any production enablement, review broker contracts and approvals, NSE/BSE requirements, applicability of the SEBI retail-algo framework, and data-protection obligations. [SEBI circular and implementation timeline](https://www.sebi.gov.in/legal/circulars/sep-2025/extension-of-timeline-for-implementation-of-sebi-circular-dated-february-04-2025-on-safer-participation-of-retail-investors-in-algorithmic-trading-_96979.html)

## Remaining implementation sequence

Confirm partner contracts and callback capabilities. Add provider-specific authorization and revoke paths with sandbox tests. Add a scheduled health worker with per-broker rate limits, retry/backoff and circuit breaking, then deliver expiry and availability notifications. Add the approval UI and sanitized assistance. Complete PostgreSQL, ingress and broker sandbox testing followed by staging UAT and a separate release decision.

Kite hosted authorization needs BROKER_ZERODHA_OAUTH_KEY and BROKER_ZERODHA_OAUTH_SECRET plus exact HTTPS registration of /api/v1/brokers/zerodha/callback. Redact this callback at the outer Nginx edge before enabling Kite hosted authorization.
