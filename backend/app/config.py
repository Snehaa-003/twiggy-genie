"""Application settings loaded from environment variables / backend/.env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATASET_DIR = BACKEND_DIR.parent / "dataset"


class Settings(BaseSettings):
    """Typed runtime settings with Phase 1 locked defaults."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Database (Supabase PostgreSQL; SQLite allowed for local tests)
    database_url: str = Field(
        default=f"sqlite:///{(BACKEND_DIR / 'twiggy_genie_local.db').as_posix()}",
        description="Runtime SQLAlchemy database URL (Supabase pooler in production).",
    )
    direct_database_url: str | None = Field(
        default=None,
        description="Direct PostgreSQL URL for Alembic migrations (port 5432 on Supabase).",
    )

    # Dataset source of truth
    dataset_dir: Path = Field(
        default=DEFAULT_DATASET_DIR,
        description="Directory containing restaurants.json, dishes.json, and intents.json.",
    )

    # Auth / JWT locked defaults (24h web, 2h eval)
    jwt_secret: str = Field(default="dev-only-change-in-production")
    jwt_algorithm: str = Field(default="HS256")
    jwt_issuer: str = Field(default="twiggy-genie")
    jwt_web_expire_hours: int = Field(default=24, ge=1)
    jwt_eval_expire_hours: int = Field(default=2, ge=1)

    # Eval endpoint (open by default for automated challenge evaluation; rate-limited)
    eval_endpoint_enabled: bool = Field(default=True)
    eval_require_secret: bool = Field(default=False)
    eval_api_secret: str | None = Field(default=None)
    eval_rate_limit_per_minute: int = Field(default=120, ge=1)

    # Gemini & Agent (kept strictly server-side)
    gemini_api_key: str | None = Field(default=None)
    gemini_model: str = Field(default="gemini-3.5-flash-lite")
    gemini_timeout_seconds: float = Field(default=30.0, gt=0)
    gemini_max_retries: int = Field(default=2, ge=0, le=4)
    gemini_retry_base_seconds: float = Field(default=1.0, gt=0, le=10.0)
    agent_max_tool_steps: int = Field(default=8, ge=1, le=20)
    agent_max_search_calls: int = Field(default=3, ge=1, le=8)
    agent_max_history_messages: int = Field(default=20, ge=2, le=100)
    agent_max_message_length: int = Field(default=1000, ge=50, le=4000)
    mcp_server_url: str | None = Field(default=None)

    # Encryption key (Fernet base64) for pending multi-turn confirmation tokens
    confirmation_encryption_key: str | None = Field(default=None)

    # CORS (single URL or comma-separated list of allowed frontend origins)
    frontend_origin: str = Field(default="http://localhost:5173")

    # Locked Phase 1 commerce & guardrail rules
    enforce_open_hours_clock: bool = Field(default=False)
    delivery_fee_base: int = Field(default=25, ge=0)
    delivery_fee_per_km: int = Field(default=5, ge=0)
    delivery_fee_max: int = Field(default=60, ge=0)
    simulated_charge_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    high_value_order_threshold: int = Field(default=2000, ge=0)
    confirmation_ttl_minutes: int = Field(default=10, ge=1)
    lifecycle_speed_multiplier: int = Field(default=1, ge=1)

    @property
    def cors_origins(self) -> list[str]:
        """Parse comma-separated FRONTEND_ORIGIN values safely (strips trailing slashes)."""
        origins: list[str] = []
        for raw in (self.frontend_origin or "").split(","):
            cleaned = raw.strip().rstrip("/")
            if cleaned and cleaned != "*" and cleaned not in origins:
                origins.append(cleaned)
        return origins or ["http://localhost:5173"]

    @property
    def migration_database_url(self) -> str:
        """Prefer DIRECT_DATABASE_URL for Alembic; fall back to DATABASE_URL."""
        return self.direct_database_url or self.database_url

    @property
    def resolved_dataset_dir(self) -> Path:
        """Resolve DATASET_DIR relative to backend/ when given as a relative path."""
        path = self.dataset_dir
        return path if path.is_absolute() else (BACKEND_DIR / path).resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
