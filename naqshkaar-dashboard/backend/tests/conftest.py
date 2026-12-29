"""Fixtures: a real PostgreSQL test database, stand-ins for the scraper's tables, a fake store.

Safety: tests only ever touch a database whose name ends in `_test`. The scraper's tables are
replaced by stand-ins built from naqshkaar_dashboard.scraper, i.e. with exactly the columns of the
contract, so a query that reaches for a column outside the contract fails here, not in production.
"""

from __future__ import annotations

import io
import itertools
from collections.abc import Callable, Iterator

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, create_engine, insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from naqshkaar_dashboard import scraper, seeds
from naqshkaar_dashboard.config import BACKEND_ROOT, get_settings
from naqshkaar_dashboard.db import get_engine
from naqshkaar_dashboard.models import ApiKey, GenerationEngine
from naqshkaar_dashboard.security import display_prefix, generate_key, hash_key

STUDIO_TABLES = (
    "studio.publications, studio.sessions, studio.assets, studio.job_inputs, studio.generation_jobs, "
    "studio.product_pictures, studio.selected_products, studio.workers, studio.tasks, "
    "studio.product_edits, studio.activity, studio.settings, "
    "studio.engines, studio.api_keys"
)
STUB_TABLES = "public.scrape_runs, public.product_images, public.products, public.categories, public.stores"


def _test_url() -> str:
    settings = get_settings()
    if settings.test_database_url:
        return settings.test_database_url
    url = make_url(settings.database_url)
    return url.set(database=f"{url.database}_dashboard_test").render_as_string(hide_password=False)


def _ensure_database(url: str) -> None:
    target = make_url(url)
    if not (target.database or "").endswith("_test"):
        raise RuntimeError(
            f"refusing to run tests on {target.database!r}: the name must end in _test"
        )
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": target.database}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def test_url() -> str:
    return _test_url()


@pytest.fixture(scope="session")
def engine(test_url) -> Iterator[Engine]:
    """A freshly built test database: scraper stand-ins, then the real studio migrations."""
    try:
        _ensure_database(test_url)
    except OperationalError as exc:
        pytest.skip(f"PostgreSQL is not reachable ({str(exc).splitlines()[0]}); start it first")
    eng = create_engine(test_url)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS studio CASCADE"))
        conn.execute(text(f"DROP TABLE IF EXISTS {STUB_TABLES} CASCADE"))
    scraper.scraper_meta.create_all(eng)
    cfg = Config()  # no ini file: keeps alembic's logging setup out of the test run
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    cfg.attributes["database_url"] = test_url
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Engine:
    """Empty tables, the seeded engines, one store and one category, before every test."""
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {STUDIO_TABLES}, {STUB_TABLES} RESTART IDENTITY CASCADE"))
        conn.execute(insert(GenerationEngine.__table__), seeds.ENGINES)
        conn.execute(insert(scraper.stores).values(id=1, slug="habitt", name="Habitt"))
        conn.execute(
            insert(scraper.categories).values(
                id=1, name="Sofas", slug="sofa", parent_id=None, placement_type="floor"
            )
        )
        for table in ("stores", "categories"):  # the rows above took their numbers themselves
            conn.execute(text(f"SELECT setval(pg_get_serial_sequence('public.{table}', 'id'), 1)"))
    return engine


# ------------------------------------------------------------------------------ a fake store


def picture(
    fmt: str = "JPEG", size=(64, 48), mode: str = "RGB", exif_rotate: bool = False
) -> bytes:
    img = Image.new(mode, size, (200, 30, 30, 128) if mode == "RGBA" else (200, 30, 30))
    out = io.BytesIO()
    if exif_rotate:
        exif = Image.Exif()
        exif[0x0112] = 6  # "rotate 90 degrees clockwise to display"
        img.save(out, format=fmt, exif=exif)
    else:
        img.save(out, format=fmt)
    return out.getvalue()


class FakeStore:
    """Answers picture requests by file name: missing* -> 404, text* -> HTML, alpha* -> RGBA PNG,
    rotated* -> JPEG with an EXIF rotation, anything else -> a 64x48 JPEG."""

    def __init__(self):
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        name = request.url.path.rsplit("/", 1)[-1]
        if name.startswith("missing"):
            return httpx.Response(404)
        if name.startswith("text"):
            return httpx.Response(200, text="<html>not a picture</html>")
        if name.startswith("alpha"):
            return httpx.Response(200, content=picture("PNG", mode="RGBA"))
        if name.startswith("rotated"):
            return httpx.Response(200, content=picture(exif_rotate=True))
        return httpx.Response(200, content=picture())


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


# ------------------------------------------------------------------------------ never the live project


@pytest.fixture(autouse=True)
def no_live_supabase(monkeypatch) -> Iterator[None]:
    """backend/.env may hold the real SERVICE-ROLE key. A test once published a fake sofa with it.
    Environment variables win over .env, so blank ones hide the key from every test; and a client
    without a fake transport cannot send anything even if a key gets through."""
    from naqshkaar_dashboard import supabase

    monkeypatch.setenv("SUPABASE_URL", "")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "")
    real_init = supabase.Supabase.__init__

    def guarded(self, url, key, bucket, table, transport=None):
        def refuse(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"a test tried to reach {request.url.host}")

        real_init(self, url, key, bucket, table, transport or httpx.MockTransport(refuse))

    monkeypatch.setattr(supabase.Supabase, "__init__", guarded)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def quick_web_model(request, monkeypatch) -> None:
    """Most tests do not need Node to make the light file (3 s each): they get the fitted model back as it is.
    Tests marked `node` run the real tool."""
    if request.node.get_closest_marker("node"):
        return
    from naqshkaar_dashboard import webmodel

    def same(data: bytes):
        import trimesh

        scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
        lo, hi = scene.bounds
        count = sum(len(g.faces) for g in scene.geometry.values())
        return data, {"triangles": count, "bytes": len(data), "min": lo.tolist(), "max": hi.tolist(), "textures": [],
                      "version": webmodel.version()}  # fmt: skip

    monkeypatch.setattr(webmodel, "build", same)
    monkeypatch.setattr(webmodel, "missing", lambda: None)


@pytest.fixture(autouse=True)
def no_photo_comparison(request, monkeypatch) -> None:
    """Finding the photo's angle takes about 6 s a model. Tests marked `photo` do it."""
    if not request.node.get_closest_marker("photo"):
        from naqshkaar_dashboard.services import assets

        monkeypatch.setattr(assets, "_photo_comparison", lambda *args: None)


# ------------------------------------------------------------------------------ the app


@pytest.fixture(autouse=True)
def _never_the_real_data(test_url, tmp_path, monkeypatch) -> Iterator[None]:
    """Whatever fixtures a test asks for: no test reads or writes the real database or the real DATA_DIR."""
    monkeypatch.setenv("DATABASE_URL", test_url)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    get_engine.cache_clear()
    yield
    get_settings.cache_clear()
    get_engine.cache_clear()


class QuickRemover:
    """Every product fills the middle of its picture. The real remover needs 224 MB of weights and 5 GB of memory."""

    name, licence = "quick test remover", "none"
    calls = 0

    def masks(self, paths):
        from PIL import ImageDraw

        QuickRemover.calls += len(paths)
        out = []
        for path in paths:
            with Image.open(path) as img:
                mask, (w, h) = Image.new("L", img.size, 0), img.size
            ImageDraw.Draw(mask).rectangle((w * 0.2, h * 0.2, w * 0.8, h * 0.8), fill=255)
            out.append(mask)
        return out


@pytest.fixture
def env(db, test_url, tmp_path, monkeypatch, store) -> Iterator[None]:
    """Settings point at the test database and a temporary DATA_DIR; no background sweep, no real store, no real
    background remover."""
    from naqshkaar_dashboard.services import make, pictures

    def shop() -> pictures.PictureShop:
        return pictures.PictureShop(httpx.Client(transport=httpx.MockTransport(store)), 0.0)

    monkeypatch.setattr(make, "picture_shop", shop)
    monkeypatch.setattr(make, "background_remover", QuickRemover)
    monkeypatch.setattr("naqshkaar_dashboard.machine.short_of", lambda *a, **k: None)
    monkeypatch.setenv("DATABASE_URL", test_url)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOUSEKEEPING_SECONDS", "0")
    monkeypatch.setenv("APP_CHECK", "off")  # test_app_check.py asks the app itself
    monkeypatch.setenv("FRONTEND_DIST", str(tmp_path / "dist"))  # no built UI unless a test makes one
    get_settings.cache_clear()
    get_engine.cache_clear()
    yield
    get_engine().dispose()
    get_settings.cache_clear()
    get_engine.cache_clear()


@pytest.fixture
def app(env, store):
    from naqshkaar_dashboard.deps import image_client
    from naqshkaar_dashboard.main import create_app

    application = create_app()

    def fake_image_client() -> Iterator[httpx.Client]:
        with httpx.Client(transport=httpx.MockTransport(store)) as c:
            yield c

    application.dependency_overrides[image_client] = fake_image_client
    return application


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def _make_key(engine: Engine, scope: str, name: str) -> str:
    key = generate_key()
    with Session(engine) as s:
        s.add(ApiKey(name=name, scope=scope, prefix=display_prefix(key), key_hash=hash_key(key)))
        s.commit()
    return key


@pytest.fixture
def worker_key(db) -> str:
    return _make_key(db, "worker", "test worker")


@pytest.fixture
def admin_key(db) -> str:
    return _make_key(db, "admin", "test admin")


@pytest.fixture
def W(worker_key) -> dict[str, str]:
    return {"X-API-Key": worker_key}


@pytest.fixture
def A(admin_key) -> dict[str, str]:
    return {"X-API-Key": admin_key}


@pytest.fixture
def make_product(db) -> Callable[..., dict]:
    counter = itertools.count(1)

    def make(
        *,
        title: str = "Billy 2 Seater Sofa",
        width: float | None = 119.4,
        depth: float | None = 71.1,
        height: float | None = 71.1,
        active: bool = True,
        pictures: tuple[str, ...] = ("front.jpg", "side.jpg", "back.jpg"),
    ) -> dict:
        n = next(counter)
        with db.begin() as conn:
            product_id = conn.execute(
                insert(scraper.products)
                .values(
                    store_id=1, source_product_id=f"p{n}", title=title, category_id=1,
                    width_cm=width, depth_cm=depth, height_cm=height,
                    dimension_source="scraped_spec", dimension_confidence="high",
                    placement_type="floor", is_active=active, needs_review=False,
                    review_reasons=[], product_url=f"https://shop.test/products/p{n}",
                    attributes={}, currency="PKR", price=1000, model_status="needs_model",
                    needs_model_refresh=False,
                )
                .returning(scraper.products.c.id)
            ).scalar_one()  # fmt: skip
            image_ids = [
                conn.execute(
                    insert(scraper.product_images)
                    .values(
                        product_id=product_id,
                        source_url=f"https://shop.test/cdn/p{n}/{name}",
                        position=i,
                        is_primary=(i == 0),
                    )
                    .returning(scraper.product_images.c.id)
                ).scalar_one()  # fmt: skip
                for i, name in enumerate(pictures)
            ]
        return {"id": product_id, "image_ids": image_ids}

    return make
