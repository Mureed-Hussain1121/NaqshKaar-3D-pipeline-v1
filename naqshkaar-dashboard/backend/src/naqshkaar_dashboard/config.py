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
    image_user_agent: str = "Naqshkaar-Dashboard/0.2 (student project; obeys robots.txt)"
    image_timeout_seconds: float = 30.0
    max_input_image_mb: int = 25

    # Checking generated models (services/assets.py)
    distortion_warn: float = 1.08  # stretched more than this: a person compares both shapes first
    distortion_fail: float = 1.15  # more than this: the app shows a box, whoever approves the model (its own rule)
    # From here to the light file: notes for the person who reviews, never a reason to refuse a model
    colour_warn: float = 12.0  # distance in Lab between the model's colours and the photo's
    colour_fail: float = 35.0
    black_fail: float = 0.4  # this much more black paint on the model than in the photo
    sharpness_warn: float = 0.2
    loose_warn: float = 0.003  # share of the surface in pieces that touch nothing
    loose_fail: float = 0.05  # said in stronger words
    photo_match_warn: float = 0.8  # outline covers less of the photo's than this: a person looks closer
    paint_match_min: float = 0.85  # and from here on a correction of the paint may be offered
    metal_share_fix: float = 0.25  # more metal than this on a product that is not metal: taken away

    # The light file the app loads (webmodel/web.mjs)
    webmodel_dir: Path = BACKEND_ROOT.parent / "webmodel"
    web_triangles: int = 90_000  # between 60,000 and 100,000
    web_triangles_max: int = 100_000
    web_texture_px: int = 2048
    web_surface_px: int = 1024  # metal and roughness: nobody sees the difference, a phone's memory does
    web_quality: int = 98  # WebP; 88 kept only 42 % of a sofa's weave
    web_detail_min: float = 0.9  # share of the colour's fine detail the light file must keep
    web_warn_mb: float = 6.0  # the aim is about 5 MB
    web_fail_mb: float = 15.0  # the app refuses anything larger

    # Pictures and cut-outs (services/pictures.py)
    picture_gap_seconds: float = 5.0  # between two downloads from the same store
    picture_min_px: int = 1000  # the shortest side; never lowered to reach a number
    cutout_model: Path = BACKEND_ROOT / "data" / "models" / "birefnet-lite.onnx"
    cutouts_per_product: int = 2  # about 35 s each on a laptop
    pictures_per_product: int = 20  # looked at per product: all of them, in practice
    cutout_free_gb: float = 2.5  # memory that must be free before the remover starts; it takes up to 5 GB with the page file
    light_free_gb: float = 0.7  # and before a file for the app is made or a model is checked by a task
    candidates: int = 2  # models made per job; the best one is shown first
    default_engine: str = "trellis2"
    checking_stuck_minutes: int = 10  # a check that never finished (crash) is tried again

    # Publishing to Supabase (services/publish.py). The SERVICE-ROLE key: keep it in backend/.env only.
    supabase_url: str = ""
    supabase_service_key: str = ""
    supabase_bucket: str = "naqshkaar-products"
    supabase_table: str = "products"
    # true after running docs/supabase/001_publish_support.sql: also send source_product_id,
    # dimension_source and dimension_confidence (columns Naqshkaar ignores, useful for checks)
    publish_config: Path = BACKEND_ROOT / "config" / "supabase.yaml"
    contract_dir: Path = BACKEND_ROOT.parent / "contract" / "catalogue-product" / "v1"
    # Every file is read by Naqshkaar's own code before it is uploaded (services/app_check.py). The app's
    # repository next to this one; its Python runs as a separate process.
    app_repo: Path = BACKEND_ROOT.parents[2] / "Naqshkaar-FYP"
    app_check: str = "required"  # "off" only in tests

    # The web UI
    frontend_dist: Path = BACKEND_ROOT.parent / "frontend" / "dist"
    session_days: int = 7  # how long a sign-in lasts


@lru_cache
def get_settings() -> Settings:
    return Settings()
