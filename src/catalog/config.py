"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Settings:
    github_token: str = os.getenv("GEMS_GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN", "")
    database_path: Path = Path(os.getenv("GEMS_DATABASE_PATH", "data/catalog.db"))
    base_url: str = os.getenv("GEMS_BASE_URL", "http://127.0.0.1:8000")
    min_quality_score: float = float(os.getenv("GEMS_MIN_QUALITY_SCORE", "35.0"))
    max_stars_gem: int = int(os.getenv("GEMS_MAX_STARS_GEM", "50"))
    graphql_batch_size: int = int(os.getenv("GEMS_GRAPHQL_BATCH_SIZE", "20"))
    default_lang: str = os.getenv("GEMS_DEFAULT_LANG", "ru")
    auto_sync_enabled: bool = os.getenv("GEMS_AUTO_SYNC_ENABLED", "true").lower() in {"1", "true", "yes"}
    auto_sync_interval_seconds: int = int(os.getenv("GEMS_AUTO_SYNC_INTERVAL_SECONDS", "60"))
    auto_sync_batches: int = int(os.getenv("GEMS_AUTO_SYNC_BATCHES", "20"))
    auto_sync_batch_pause_seconds: float = float(os.getenv("GEMS_AUTO_SYNC_BATCH_PAUSE", "1.5"))
    auto_sync_backfill: bool = os.getenv("GEMS_AUTO_SYNC_BACKFILL", "true").lower() in {"1", "true", "yes"}
    api_max_hourly_usage_pct: int = int(os.getenv("GEMS_API_MAX_HOURLY_USAGE_PCT", "45"))
    backfill_days: int = int(os.getenv("GEMS_BACKFILL_DAYS", "180"))
    recheck_ttl_days: int = int(os.getenv("GEMS_RECHECK_TTL_DAYS", "14"))
    ai_enabled: bool = os.getenv("GEMS_AI_ENABLED", "true").lower() in {"1", "true", "yes"}
    ai_base_url: str = os.getenv("GEMS_AI_BASE_URL", "http://127.0.0.1:8080/v1")
    ai_api_key: str = os.getenv("GEMS_AI_API_KEY", "")
    ai_model: str = os.getenv("GEMS_AI_MODEL", "")
    ai_min_quality_score: float = float(os.getenv("GEMS_AI_MIN_QUALITY_SCORE", "0.0"))
    ai_weight: float = float(os.getenv("GEMS_AI_WEIGHT", "0.50"))
    ai_pause_seconds: float = float(os.getenv("GEMS_AI_PAUSE_SECONDS", "1.5"))


settings = Settings()
