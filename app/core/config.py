"""
Centralised application settings.

All configuration is sourced from environment variables (see `.env.example`).
Never hardcode secrets — this module only defines shape + defaults for local dev.
"""

from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # ── App ──────────────────────────────────────────────────────────────
    APP_NAME: str = "Mendyr"
    ENVIRONMENT: str = "local"  # local | dev | staging | production
    DEBUG: bool = True
    API_V1_PREFIX: str = "/api/v1"
    SECRET_KEY: str
    ALLOWED_HOSTS: list[str] = ["*"]
    CORS_ORIGINS: list[str] = ["http://localhost:3000"]

    # ── Database ─────────────────────────────────────────────────────────
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "mendyr"
    POSTGRES_PASSWORD: str = "mendyr"
    POSTGRES_DB: str = "mendyr"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_ECHO: bool = False
    # Hosted Postgres (Supabase, RDS, etc.) requires TLS on the wire.
    POSTGRES_SSL_REQUIRED: bool = False
    # Supabase's "Transaction" pooler (PgBouncer, port 6543) doesn't support asyncpg's
    # prepared-statement cache — every reused statement name collides across pooled
    # connections. Set this when POSTGRES_PORT points at that pooler; leave off for a direct
    # connection or the "Session" pooler (port 5432), both of which support prepared statements.
    DB_DISABLE_PREPARED_STATEMENT_CACHE: bool = False

    @computed_field  # type: ignore[misc]
    @property
    def SQLALCHEMY_DATABASE_URI(self) -> str:
        # URL-encode user/password — a raw password containing '@', ':', '/', etc. (common in
        # generated DB passwords, e.g. Supabase's) would otherwise be misparsed as part of the
        # host, silently connecting to the wrong hostname or failing DNS resolution entirely.
        user = quote(self.POSTGRES_USER, safe="")
        password = quote(self.POSTGRES_PASSWORD, safe="")
        return (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @computed_field  # type: ignore[misc]
    @property
    def SQLALCHEMY_SYNC_DATABASE_URI(self) -> str:
        """Sync driver URL — used by Alembic migrations."""
        user = quote(self.POSTGRES_USER, safe="")
        password = quote(self.POSTGRES_PASSWORD, safe="")
        base = (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )
        return f"{base}?sslmode=require" if self.POSTGRES_SSL_REQUIRED else base

    # ── Redis / Celery ───────────────────────────────────────────────────
    # Set false to run without a Redis instance at all: rate limiting falls back to an
    # in-process (single-worker-process-only) store. Fine for early local/dev use;
    # Celery worker/beat still need real Redis to run
    # (background jobs just won't be sent anywhere if you're not running those processes).
    REDIS_ENABLED: bool = True
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    # ── Auth ─────────────────────────────────────────────────────────────
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Also set both tokens as httponly cookies (in addition to the response body), so browser
    # clients — the Next.js frontend never reads/stores a token, it's cookie-only — can rely
    # on them without storing anything in JS-accessible storage. Native/API clients keep using
    # the response-body tokens as an Authorization: Bearer header instead (see
    # `_client_platform` in app/api/v1/endpoints/auth.py); this flag gates both cookies.
    REFRESH_TOKEN_COOKIE_ENABLED: bool = True
    REFRESH_TOKEN_COOKIE_NAME: str = "refresh_token"
    ACCESS_TOKEN_COOKIE_NAME: str = "access_token"

    # The browser app (mendyr.app) and the Capacitor shells (https://localhost on Android,
    # capacitor://localhost on iOS) are all served from a *different site* than this API, so
    # their session cookies are third-party ones. Browsers only send those when the cookie is
    # `SameSite=None; Secure` — a `lax` cookie is silently never sent on a cross-site request,
    # which reads as "logged in, then instantly logged out". Deployments where the API and the
    # frontend share a site (and local dev over plain HTTP) keep the stricter `lax` default.
    SESSION_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    # None → derive from ENVIRONMENT (secure only in production), preserving the original
    # behaviour; set explicitly to force it either way.
    SESSION_COOKIE_SECURE: bool | None = None

    @computed_field  # type: ignore[misc]
    @property
    def session_cookie_secure(self) -> bool:
        """Whether session cookies carry the `Secure` flag.

        `SameSite=None` is only honoured on a `Secure` cookie — browsers drop the cookie
        outright otherwise — so `none` implies secure no matter how the flag is set. That's a
        browser invariant, not a preference, so it's encoded here rather than left to whoever
        writes the env file to get right.
        """
        explicit = (
            self.is_production if self.SESSION_COOKIE_SECURE is None else self.SESSION_COOKIE_SECURE
        )
        return explicit or self.SESSION_COOKIE_SAMESITE == "none"

    # ── Marketplace rules ────────────────────────────────────────────────
    PLATFORM_COMMISSION_PCT: float = 20
    GST_PCT: float = 18
    DEFAULT_SEARCH_RADIUS_KM: float = 12
    MAX_SEARCH_RADIUS_KM: float = 30
    BOOKING_OFFER_TTL_SECONDS: int = 60
    BOOKING_MAX_OFFER_ROUNDS: int = 4
    # Defaults for the `booking.rules` / `pricing` configs (see app/core/config_registry.py);
    # the admin portal overrides them, as it does the booking horizon and KYC auto-approval.
    FREE_CANCELLATION_WINDOW_MINUTES: int = 60
    CANCELLATION_FEE_PCT: float = 25
    VISIT_CHECKIN_GEOFENCE_METERS: int = 300
    # Geofenced check-in needs the professional's live GPS at the patient's door. Off for the
    # web prototype, where "Start visit" is a plain button; when on, check-in must include a
    # location within VISIT_CHECKIN_GEOFENCE_METERS of the booking address.
    VISIT_GEOFENCE_ENABLED: bool = False
    # Weekly availability slots are wall-clock times in this zone. A booking's UTC start time
    # is converted to it before being compared against a professional's timings.
    MARKET_TIMEZONE: str = "Asia/Kolkata"

    # ── Payments ─────────────────────────────────────────────────────────
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""

    # ── SMS ──────────────────────────────────────────────────────────────
    SMS_PROVIDER: str = "console"  # console | msg91 | twilio
    MSG91_AUTH_KEY: str = ""
    MSG91_SENDER_ID: str = "MENDYR"
    MSG91_OTP_TEMPLATE_ID: str = ""

    # ── Push ─────────────────────────────────────────────────────────────
    FCM_PROJECT_ID: str = ""
    FCM_CREDENTIALS_JSON: str = ""

    # ── Storage ──────────────────────────────────────────────────────────
    # Any S3-compatible object store. Filebase (private object storage, NOT its IPFS
    # endpoint): S3_ENDPOINT_URL=https://s3.filebase.io, S3_REGION=auto. AWS: leave the
    # endpoint empty and set the region. The bucket must be private — files are only ever
    # reached through short-lived presigned URLs.
    S3_BUCKET: str = "mendyr-dev"
    S3_REGION: str = "ap-south-1"
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    S3_ENDPOINT_URL: str | None = None
    # "path" (bucket in the URL path) works on every S3-compatible provider; "auto" lets
    # boto pick virtual-hosted style, which AWS prefers.
    S3_ADDRESSING_STYLE: Literal["auto", "path", "virtual"] = "path"
    # How long an upload URL stays valid.
    PRESIGNED_URL_TTL_SECONDS: int = 900
    # How long a link to view a document stays valid — short, since these are medical/KYC files.
    DOWNLOAD_URL_TTL_SECONDS: int = 300
    UPLOAD_MAX_BYTES: int = 10 * 1024 * 1024

    # ── Gemini AI (Document Intelligence & Care Triage) ──────────────────
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    # Enables mock AI responses in non-production environments when true or key is blank.
    GEMINI_MOCK_ENABLED: bool = True

    # ── Maps ─────────────────────────────────────────────────────────────
    GOOGLE_MAPS_API_KEY: str = ""
    # Address <-> coordinates lookups use OpenStreetMap's free Nominatim service. Its usage
    # policy (https://operations.osmfoundation.org/policies/nominatim/) allows ~1 request/second
    # and requires a User-Agent identifying the app — fine for the prototype; move to a paid
    # geocoder before real traffic.
    NOMINATIM_URL: str = "https://nominatim.openstreetmap.org"
    NOMINATIM_USER_AGENT: str = "Mendyr/0.1 (+https://mendyr.app)"

    # ── Observability ────────────────────────────────────────────────────
    SENTRY_DSN: str = ""
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = False

    @computed_field  # type: ignore[misc]
    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"


@lru_cache
def get_settings() -> Settings:
    """Settings are cached — env is read once per process."""
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
