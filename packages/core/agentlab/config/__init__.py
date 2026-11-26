"""AgentLab configuration package.

Exposes the global :class:`Settings` object and :func:`get_settings` singleton,
plus the submodule :mod:`~agentlab.config.quality_gate` for quality-gate
thresholds.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """AgentLab global configuration."""

    # Application
    app_name: str = "AgentLab"
    app_env: str = "development"
    debug: bool = True

    # Database
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "agentlab"
    postgres_password: str = "agentlab"
    postgres_db: str = "agentlab"

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    recording_ttl_seconds: int = Field(default=86400, ge=0)

    # Celery
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"

    # Storage
    data_dir: Path = Field(default=Path("./data"))

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_prefix: str = "/api/v1"

    # Worker
    worker_concurrency: int = 4
    experiment_timeout_seconds: int = 600
    run_timeout_seconds: int = 120

    # Phase 3 — 数据安全与实验预算
    # 逗号分隔的工具白名单 / 黑名单；写操作工具默认拒绝
    tool_allowlist: str = "search_pois,lookup_documents"
    tool_denylist: str = ""
    redaction_enabled: bool = True
    default_max_runs: int = 200
    default_max_cost_usd: float = 5.0
    default_max_duration_seconds: int = 1800
    default_max_tokens: int | None = None

    # Langfuse (optional)
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def database_url(self) -> str:
        """Build async PostgreSQL connection URL."""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def sync_database_url(self) -> str:
        """Build sync PostgreSQL connection URL (for Alembic)."""
        return (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()


__all__ = ["Settings", "get_settings"]
