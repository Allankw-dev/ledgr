import logging
import os

from pydantic import model_validator
from pydantic_settings import BaseSettings


def env_file_from_environment() -> str | None:
    """Which file the settings are read from, besides the environment: backend/.env unless LEDGR_ENV_FILE says
    otherwise. LEDGR_ENV_FILE="" reads no file at all; the test suite sets that (tests/conftest.py) so a developer's
    real credentials in .env never reach a test run."""
    return os.environ.get("LEDGR_ENV_FILE", ".env") or None


class Settings(BaseSettings):
    # Supabase Postgres connection string (use the Session pooler URI —
    # SQLAlchemy doesn't need the pgbouncer transaction-mode URL the way
    # Prisma does, since it manages its own connection pool)
    database_url: str

    # Runtime connection for serving requests, using the restricted ledgr_app
    # role created by sql/enable_rls.sql — this role cannot bypass Row-Level
    # Security, unlike the role above (which owns the tables and is used for
    # migrations). Falls back to database_url if not set, so the app still
    # runs before RLS is set up — but the second security wall only takes
    # effect once this is configured.
    app_database_url: str | None = None

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    # Access tokens are short-lived; the frontend silently swaps in a new one
    # using a rotating refresh token (see services/refresh_token_service.py).
    jwt_expires_minutes: int = 15
    refresh_expires_days: int = 30  # idle lifetime of a refresh token (slides forward on every use)
    refresh_absolute_days: int = 90  # hard cap on one sign-in, however often it refreshes
    refresh_reuse_grace_seconds: int = 30  # two tabs refreshing at once must not look like theft
    email_change_expires_minutes: int = 30

    # --- Durable job queue (core/jobs.py) ------------------------------------
    job_max_attempts: int = 5
    job_poll_seconds: float = 2.0  # idle sleep between polls
    job_batch_size: int = 10  # (superseded by job_concurrency: a worker claims that many at a time)
    # Jobs a worker runs AT ONCE. Almost every job is "wait for the SMS/email provider's reply", so
    # running them one after another capped a worker at ~1-2 messages a second — a 5,000-parent
    # announcement took over an hour. Threads are the right tool for waiting on the network.
    # Keep it modest: each running job briefly borrows a database connection.
    job_concurrency: int = 8
    job_visibility_timeout_seconds: int = 300  # a 'running' job older than this is re-claimed
    # Run a queue worker inside every API process. Fine for one small server;
    # for several instances run `python -m app.worker` separately and set this false.
    run_job_worker: bool = True

    # --- Cache (core/cache.py) ---------------------------------------------
    cache_default_ttl_seconds: int = 30

    cors_origins: str = "http://localhost:5173"

    # Base URL of the deployed frontend — used to build links inside emails
    # (password reset, guardian invites) that need to point back at the app
    # rather than the API. Defaults to the local Vite dev server.
    frontend_url: str = "http://localhost:5173"
    # Public HTTPS address of THIS API (e.g. https://ledgr-api.onrender.com). Optional. When set, optional emails carry
    # a one-click List-Unsubscribe header that mail apps (Gmail, Apple Mail) show as an "Unsubscribe" button; when
    # unset they still carry the unsubscribe link in the footer.
    api_public_url: str | None = None

    # WebAuthn (fingerprint / Face ID / Windows Hello login). rp_id must be
    # exactly the domain the frontend is served from, no scheme/port — the
    # browser refuses to complete a ceremony if this doesn't match. For a
    # real deployment this becomes your real domain, e.g. "app.ledgr.co";
    # "localhost" only works for local dev over http.
    webauthn_rp_id: str = "localhost"
    webauthn_rp_name: str = "Ledgr"

    # Phase 2 — M-Pesa Daraja
    mpesa_base_url: str | None = None  # override for local testing, e.g. Pesa Playground — see mpesa_service.py
    mpesa_consumer_key: str | None = None
    mpesa_consumer_secret: str | None = None
    mpesa_shortcode: str | None = None
    mpesa_passkey: str | None = None
    mpesa_callback_url: str | None = None  # public HTTPS URL Safaricom calls back to
    # C2B — for payments made directly to the paybill, not via our STK push.
    # Registered ONCE with Safaricom via scripts/register_c2b_urls.py, not
    # called by the app itself, but read here for that script to use.
    mpesa_c2b_validation_url: str | None = None
    mpesa_c2b_confirmation_url: str | None = None

    # AI assistant — powers the parent chatbot and the bursar's "Ask Ledgr" assistant.
    # Set ONE of the two keys. AI_PROVIDER "auto" uses Gemini when GEMINI_API_KEY is
    # set, otherwise Claude when ANTHROPIC_API_KEY is set; force one with "gemini"/"anthropic".
    ai_provider: str = "auto"
    gemini_api_key: str | None = None
    # Google retires Gemini models regularly. If this name stops working the app looks up
    # a current Flash model automatically (see services/llm.py) and logs which one to set.
    gemini_model: str = "gemini-3.1-flash-lite"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-4-6"

    # "Sign in with Google" — the OAuth client ID Google issues; ID tokens are
    # verified against this as the audience. No client secret needed since
    # this flow only ever handles a frontend-obtained ID token, never a
    # server-side authorization-code exchange.
    google_client_id: str | None = None

    # Email. Many hosts (Render's free tier, among others) block outbound SMTP ports
    # 25/465/587, so mail is sent over HTTPS (port 443) through a provider's API when a
    # key is set. EMAIL_PROVIDER "auto" picks Brevo if BREVO_API_KEY is set, else Resend if
    # RESEND_API_KEY is set, else SMTP if the SMTP_* settings are complete. Force one with
    # "brevo" / "resend" / "smtp".
    email_provider: str = "auto"
    brevo_api_key: str | None = None
    resend_api_key: str | None = None
    # The From address. Must be a sender/domain verified with the provider. Falls back to
    # SMTP_FROM_EMAIL / SMTP_FROM_NAME so existing setups keep working.
    email_from_email: str | None = None
    email_from_name: str | None = None

    # Email via SMTP (only works where outbound SMTP isn't blocked), SMS via Africa's Talking
    smtp_host: str | None = None
    smtp_port: int = 587  # 465 = implicit TLS (SMTP_SSL), anything else = STARTTLS
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    smtp_from_name: str = "Ledgr"

    africastalking_username: str | None = None
    africastalking_api_key: str | None = None
    africastalking_sandbox: bool = True

    # --- Scale & reliability -------------------------------------------------
    # Shared rate-limit counters. Without this, every worker/instance keeps its
    # own in-memory counters (limits multiply by worker count and reset on every
    # restart). Example: redis://default:password@host:6379
    redis_url: str | None = None

    # Per-process DB pool sizes. Total connections = workers x (pool_size +
    # max_overflow) for each engine, so keep these small when running several
    # workers against Supabase's pooler (Nano allows ~15 per user/db).
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout: int = 15  # seconds to wait for a free connection before failing fast
    db_pool_recycle: int = 1800  # recycle connections older than 30 min
    system_db_pool_size: int = 3
    system_db_max_overflow: int = 5

    # Threads available to sync route handlers (FastAPI's default is 40).
    threadpool_size: int = 80
    # Threads for fire-and-forget work (SMS/email after a payment, etc).
    background_workers: int = 8

    # Which peers may set the client IP via X-Forwarded-For. Rate limiting is
    # per client IP, so behind a proxy/load balancer this must trust the proxy
    # (or be "*" when the proxy is the only thing that can reach the server).
    # Leave as 127.0.0.1 for local dev. Never use "*" if the app is directly
    # exposed to the internet — clients could spoof their IP.
    forwarded_allow_ips: str = "127.0.0.1"

    # --- M-Pesa webhook protection ------------------------------------------
    # Safaricom does not sign its callbacks, so ANYONE who can reach these URLs
    # can POST a fake "payment received". Put a long random secret on the
    # callback URLs you give Safaricom (e.g. MPESA_CALLBACK_URL=https://api.example.com/api/payments/mpesa/callback?token=SECRET,
    # and register the C2B URLs with ?token=SECRET too) and set it here.
    # REQUIRED when ENVIRONMENT=production.
    mpesa_callback_secret: str | None = None
    # Optional extra layer: comma-separated Safaricom source IPs allowed to call
    # the webhooks (take the current list from Safaricom's Daraja docs).
    mpesa_allowed_ips: str | None = None

    # How long a user's active/token-version state is cached per worker before
    # being re-read from the DB. This is the longest a deactivation or a
    # password reset can take to cut off an already-issued token.
    user_state_cache_seconds: int = 30
    # bcrypt checks allowed at once per worker process (core/security.py). 1 suits Render's 0.5-1 CPU plans.
    password_hash_concurrency: int = 1

    # The platform operator (SUPER_ADMIN) can switch schools off and change where a school's M-Pesa money goes,
    # so the platform routes refuse an operator whose two-factor sign-in is not switched on. Leave this ON.
    # Setting it to false is only for local development.
    platform_require_2fa: bool = True

    # --- Chat attachments (photos / files in class group chats) --------------
    # Production: set SUPABASE_URL + SUPABASE_SERVICE_KEY and create a PRIVATE
    # bucket (default name below) — files then live in Supabase Storage and
    # every download is a short-lived signed URL. With those unset, files are
    # written to UPLOAD_DIR on local disk, which is fine for development but
    # is wiped on most hosts at every deploy (Render's free plan included).
    # So outside development, uploads are REFUSED without Supabase Storage,
    # unless UPLOADS_PERSISTENT_DISK=true says UPLOAD_DIR is on a disk that
    # survives deploys (for example a mounted Render persistent disk).
    supabase_url: str | None = None
    supabase_service_key: str | None = None  # server-side only — NEVER expose to the frontend
    supabase_storage_bucket: str = "chat-attachments"
    upload_dir: str = "uploads"
    uploads_persistent_disk: bool = False
    max_upload_mb: int = 10
    attachment_url_ttl_seconds: int = 300

    # --- Private (teacher <-> parent) chat encryption at rest ----------------
    # Comma-separated key ring, "version:base64(32 bytes)". New messages are
    # encrypted with the HIGHEST version; every listed version can still decrypt.
    # Generate one:  python -c "import secrets,base64; print('1:'+base64.b64encode(secrets.token_bytes(32)).decode())"
    # To rotate: add "2:<new key>" (keep the old entry) and restart.
    # LOSE THE KEY = LOSE THE MESSAGES: back it up in a password manager.
    # REQUIRED when ENVIRONMENT=production.
    message_encryption_keys: str | None = None

    # Set to false on all but ONE instance so the daily reminder sweep is not
    # started by every worker.
    run_scheduler: bool = True

    # Optional error monitoring (https://sentry.io) — unset = disabled.
    sentry_dsn: str | None = None
    sentry_traces_sample_rate: float = 0.05
    environment: str = "development"

    # Monitoring
    log_level: str = "INFO"
    slow_request_ms: int = 1500
    # Enables GET /health/status?token=... (queue backlog, dead jobs, scheduler). Unset = endpoint hidden.
    monitor_token: str | None = None
    # Healthchecks.io-style URL pinged after each daily reminder sweep, so a sweep that silently never runs alerts you.
    sweep_heartbeat_url: str | None = None

    @property
    def hosted_on_render(self) -> bool:
        """Render sets RENDER=true on every service it runs. We use it as a second opinion on ENVIRONMENT."""
        return bool(os.environ.get("RENDER"))

    @property
    def is_production_like(self) -> bool:
        """True anywhere that is NOT plainly a developer's machine: ENVIRONMENT is anything but "development",
        or the process is running on Render. Used for the SAFE defaults that cannot take the site down (API
        docs hidden, database TLS required, CORS wildcard refused), so forgetting to set ENVIRONMENT=production
        can't leave a live server in development mode. The hard startup checks below still key off
        ENVIRONMENT == "production" exactly, because failing a deploy over a missing variable would be an outage."""
        return self.environment != "development" or self.hosted_on_render

    @property
    def file_storage_backend(self) -> str:
        """Where uploaded files go: "supabase", "local", or "none" (uploads refused).

        "none" only happens outside development with no Supabase Storage and no persistent disk declared: saving
        there would look like it worked and then lose the file at the next deploy or restart."""
        if self.supabase_url and self.supabase_service_key:
            return "supabase"
        if not self.is_production_like or self.uploads_persistent_disk:
            return "local"
        return "none"

    @property
    def cors_origin_list(self) -> list[str]:
        """CORS_ORIGINS split into clean origins: spaces and a trailing slash would otherwise make a
        correct-looking origin silently never match."""
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @model_validator(mode="after")
    def _production_sanity_checks(self):
        log = logging.getLogger("ledgr.security")
        # The token algorithm is only ever one of the HMAC family: the app signs with one shared secret, so an
        # asymmetric or "none" setting could only be a mistake (or tampering) and must stop the boot.
        if self.jwt_algorithm not in ("HS256", "HS384", "HS512"):
            raise ValueError("JWT_ALGORITHM must be HS256, HS384 or HS512")
        if self.is_production_like:
            if "*" in self.cors_origin_list:
                raise ValueError("CORS_ORIGINS must list your real site(s); '*' is not allowed outside development")
            insecure = [o for o in self.cors_origin_list if o.startswith("http://") and "localhost" not in o and "127.0.0.1" not in o]
            if insecure:
                log.warning("SECURITY: CORS_ORIGINS contains non-HTTPS origins: %s", ", ".join(insecure))
        if self.is_production_like and self.mpesa_shortcode and "api.safaricom.co.ke" not in (self.mpesa_base_url or ""):
            log.warning(
                "M-PESA: a shortcode is configured but MPESA_BASE_URL is %r, so every STK push goes to Safaricom's "
                "SANDBOX (no real phone is prompted, no real money moves). For real payments set "
                "MPESA_BASE_URL=https://api.safaricom.co.ke",
                self.mpesa_base_url,
            )
        if bool(self.supabase_url) != bool(self.supabase_service_key):
            log.warning(
                "FILES: only one of SUPABASE_URL and SUPABASE_SERVICE_KEY is set, so Supabase Storage is not used. "
                "Set both."
            )
        if self.file_storage_backend == "none":
            log.error(
                "FILES: no durable file storage, so chat photos and files are REFUSED. Set SUPABASE_URL and "
                "SUPABASE_SERVICE_KEY (and create the private bucket: sql/storage_bucket.sql), or set "
                "UPLOADS_PERSISTENT_DISK=true if UPLOAD_DIR is on a disk that survives deploys."
            )
        if self.hosted_on_render and self.environment != "production":
            log.error(
                "SECURITY: running on Render with ENVIRONMENT=%r. Set ENVIRONMENT=production in the Render "
                "dashboard: it switches on the startup checks for secrets, the M-Pesa webhook secret and "
                "message encryption keys.",
                self.environment,
            )
        # Fail at startup, not at 2am: a weak JWT secret lets anyone forge
        # admin tokens, and open M-Pesa webhooks let anyone forge payments.
        if self.environment == "production":
            if len(self.jwt_secret) < 32:
                raise ValueError("JWT_SECRET must be at least 32 characters when ENVIRONMENT=production")
            if not self.mpesa_callback_secret or len(self.mpesa_callback_secret) < 24:
                raise ValueError("MPESA_CALLBACK_SECRET (24+ chars) is required when ENVIRONMENT=production")
            if not self.message_encryption_keys:
                raise ValueError("MESSAGE_ENCRYPTION_KEYS is required when ENVIRONMENT=production")
        if self.message_encryption_keys:
            import base64

            for part in self.message_encryption_keys.split(","):
                version, _, b64 = part.strip().partition(":")
                try:
                    ok = version.isdigit() and len(base64.b64decode(b64, validate=True)) == 32
                except Exception:  # noqa: BLE001
                    ok = False
                if not ok:
                    raise ValueError('MESSAGE_ENCRYPTION_KEYS entries must look like "1:<base64 of 32 random bytes>"')
        return self

    class Config:
        env_file = env_file_from_environment()


settings = Settings()  # type: ignore[call-arg]
