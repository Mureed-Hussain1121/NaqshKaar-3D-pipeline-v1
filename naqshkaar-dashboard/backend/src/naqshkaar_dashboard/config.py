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

    # Checking generated models (services/assets.py)
    distortion_warn: float = 1.15  # proportions stretched more than this: a person should look
    distortion_fail: float = 1.5  # more than this: the model does not match the product
    triangle_warn: int = 300_000  # heavy for a room planner in a browser
    model_warn_mb: int = 25  # large for Supabase's free 1 GB and for loading in a browser
    checking_stuck_minutes: int = 10  # a check that never finished (crash) is tried again

    # Publishing to Supabase (services/publish.py). The SERVICE-ROLE key: keep it in backend/.env only.
    supabase_url: str = ""
    supabase_service_key: str = ""
    supabase_bucket: str = "naqshkaar-products"
    supabase_table: str = "products"
    # true after running docs/supabase/001_publish_support.sql: also send source_product_id,
    # dimension_source and dimension_confidence (columns Naqshkaar ignores, useful for checks)
    supabase_extra_columns: bool = False
    publish_config: Path = BACKEND_ROOT / "config" / "supabase.yaml"

    # The web UI
    frontend_dist: Path = BACKEND_ROOT.parent / "frontend" / "dist"
    session_days: int = 7  # how long a sign-in lasts


@lru_cache
def get_settings() -> Settings:
    return Settings()
