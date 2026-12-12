"""Settings, read from environment variables and backend/.env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# src/naqshkaar_dashboard/config.py -> backend/ is two levels above the package folder.
BACKEND_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # The scraper's PostgreSQL. The dashboard reads its tables (schema public) and owns only the
    # `studio` schema in the same database.
    database_url: str = "postgresql+psycopg://catalogue:change-me@127.0.0.1:5433/catalogue"
    test_database_url: str | None = None

    # Downloaded input pictures and generated models live here.
    data_dir: Path = BACKEND_ROOT / "data"

    # Generation jobs
    job_max_attempts: int = 2
    job_stale_minutes: int = (
        20  # a worker silent for this long loses its job (it heartbeats every 30 s)
    )
    worker_online_seconds: int = 90
    housekeeping_seconds: int = 60  # 0 disables the background stale-job sweep (tests)
    max_mesh_upload_mb: int = 200

    # Downloading the store's pictures when a job is created
    image_user_agent: str = (
        "Naqshkaar-Dashboard/0.1 (3D studio; contact: your-team-email@example.com)"
    )
    image_timeout_seconds: float = 30.0
    max_input_image_mb: int = 25

    # The web UI
    frontend_dist: Path = BACKEND_ROOT.parent / "frontend" / "dist"
    session_days: int = 7  # how long a sign-in lasts


@lru_cache
def get_settings() -> Settings:
    return Settings()
