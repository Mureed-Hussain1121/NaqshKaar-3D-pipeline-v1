"""The FastAPI application. Run with:  naqshkaar-dashboard serve   (or uvicorn naqshkaar_dashboard.main:app)"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from naqshkaar_dashboard import __version__, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine, session_scope
from naqshkaar_dashboard.routers import jobs as jobs_router
from naqshkaar_dashboard.routers import worker as worker_router
from naqshkaar_dashboard.services import jobs

log = logging.getLogger("naqshkaar_dashboard")


def sweep_stale_jobs() -> int:
    with session_scope() as session:
        return jobs.requeue_stale_jobs(session)


async def _housekeeping(interval: int) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            requeued = await asyncio.to_thread(sweep_stale_jobs)
            if requeued:
                log.warning("re-queued %d job(s) whose worker stopped sending heartbeats", requeued)
        except Exception:  # noqa: BLE001 - the sweep must outlive a database hiccup
            log.exception("stale-job sweep failed; will try again")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        with get_engine().connect() as conn:
            for problem in scraper.verify_contract(conn):
                log.error("scraper database: %s", problem)
    except SQLAlchemyError as exc:
        log.error("cannot reach the database: %s", str(exc).splitlines()[0])
    interval = get_settings().housekeeping_seconds
    task = asyncio.create_task(_housekeeping(interval)) if interval > 0 else None
    yield
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def create_app() -> FastAPI:
    app = FastAPI(title="Naqshkaar 3D dashboard", version=__version__, lifespan=lifespan)
    app.include_router(worker_router.router)
    app.include_router(jobs_router.router)

    @app.get("/api/health", tags=["meta"])
    def health():
        try:
            with get_engine().connect() as conn:
                problems = scraper.verify_contract(conn)
        except SQLAlchemyError as exc:
            return {"ok": False, "database": str(exc).splitlines()[0], "contract": []}
        return {"ok": not problems, "database": "ok", "contract": problems, "version": __version__}

    return app


app = create_app()
