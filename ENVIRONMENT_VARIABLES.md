# Environment configuration

Use infrastructure/env/development.conf.example for development and infrastructure/env/production.conf.example for reviewed production setup. Never commit real .env profiles. APP_ENV is canonical; legacy ENVIRONMENT is accepted. JWT_SECRET_KEY is canonical; legacy JWT_SECRET is accepted. Keep aliases consistent. The synchronous SQLAlchemy stack intentionally uses postgresql+psycopg, not asyncpg.

Required: an independent 32+ character JWT secret and a valid FIELD_ENCRYPTION_KEY. Production also requires independent SECRET_KEY, HTTPS origins, debug=false, secure cookies, MFA, startup connectivity checks, real TLS SMTP credentials and authenticated Redis. Keep LIVE_TRADING_ENABLED=false for this release. The GNK live-order endpoint has no execution connection, and the workspace exposes status and history only. Paper trading defaults true. CORS defaults to FRONTEND_URL and accepts an explicit comma-separated allowlist.

Pool options: DB_POOL_SIZE, DB_MAX_OVERFLOW, DB_POOL_TIMEOUT, DB_POOL_RECYCLE; REDIS_MAX_CONNECTIONS. Session lifetime options: ACCESS_TOKEN_EXPIRE_MINUTES and REFRESH_TOKEN_EXPIRE_DAYS. Field rotation: FIELD_ENCRYPTION_PREVIOUS_KEYS (comma-separated decrypt-only keys), ENCRYPTION_KEY_VERSION. JWT algorithm is restricted to HS256.

Production Compose uses file-mounted owner/runtime DB and Redis passwords: POSTGRES_PASSWORD_FILE, APP_DB_PASSWORD_FILE, REDIS_PASSWORD_FILE on the host. It overrides DATABASE_PASSWORD_FILE/REDIS_PASSWORD_FILE to container paths. DATABASE_URL has no embedded runtime password in production. These passwords cannot be replaced by hashes in a database client configuration; PostgreSQL stores SCRAM verifiers internally, while the client must have its original authentication secret. User login passwords are Argon2 hashes, and broker credentials are Fernet ciphertext.

validate_environment.sh runs validation inside a container and checks DB/Redis; infrastructure/env/validation.py can validate a host profile with --file when dependencies are installed. Error values are suppressed. Host secret-file paths and container secret-file paths differ; validate in the intended runtime context. Unused broker/monitoring/market-data variables do not activate unimplemented features.


## Broker Management and live trading

Production reads its private central profile at /opt/GNK/.env via Docker Compose. For a directory-only rollout set BROKER_MANAGEMENT_ENABLED=true and leave BROKER_MANAGEMENT_APPROVED empty. Allowlist only broker identifiers with reviewed approval. This release implements profile verification for dhan, zerodha, and upstox. The seven directory-only entries remain Coming Soon. Upstox hosted authorization additionally needs BROKER_UPSTOX_OAUTH_KEY, BROKER_UPSTOX_OAUTH_SECRET from the runtime secret manager, and an exact registered HTTPS callback. Broker account tokens are stored per account as encrypted data.

Paper trading has its own flag. Before real-money activation the execution path, broker-specific server flags, current broker approvals, a registered and verified egress IP, approved account and fresh credentials, reconciliation, kill switch, and risk controls all require verification. Upstox requires reviewed LIVE_EXECUTION_REFERENCE and verified LIVE_TICK_SIZE_MULTIPLIER. Dhan requires reviewed DHAN_EXECUTION_REFERENCE, verified DHAN_TICK_SIZE_MULTIPLIER and the private stream service. Keep execution flags disabled when readiness is incomplete.
