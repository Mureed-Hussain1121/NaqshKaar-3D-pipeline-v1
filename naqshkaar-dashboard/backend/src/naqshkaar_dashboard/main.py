"""The FastAPI application. Run with:  naqshkaar-dashboard serve   (or uvicorn naqshkaar_dashboard.main:app)"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.exc import SQLAlchemyError

from naqshkaar_dashboard import __version__, machine, scraper
from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_engine, session_scope
from naqshkaar_dashboard.routers import catalogue as catalogue_router
from naqshkaar_dashboard.routers import flow as flow_router
from naqshkaar_dashboard.routers import jobs as jobs_router
from naqshkaar_dashboard.routers import models as models_router
from naqshkaar_dashboard.routers import office as office_router
from naqshkaar_dashboard.routers import products as products_router
from naqshkaar_dashboard.routers import session as session_router
from naqshkaar_dashboard.routers import stores as stores_router
from naqshkaar_dashboard.routers import tasks as tasks_router
from naqshkaar_dashboard.routers import worker as worker_router
from naqshkaar_dashboard.services import (  # noqa: F401 - bulk, make and upkeep add their tasks
    assets,
    bin,
    bulk,
    flow,
    jobs,
    make,
    stores,
    tasks,
    upkeep,
)
from naqshkaar_dashboard.storage import get_storage

log = logging.getLogger("naqshkaar_dashboard")


def sweep_stale_jobs() -> int:
    with session_scope() as session:
        assets.release_stuck_checks(session)
        flow.refresh_sizes(session)
        requeued = jobs.requeue_stale_jobs(session)
        bin.sweep(session, get_storage())
        stores.start_due(session)
    # a job may be completed after its last model was checked: look at every sweep, not only after a check
    flow.after_checks(get_engine(), get_storage())
    return requeued


def check_new_models() -> int:
    if not machine.HEAVY.acquire(blocking=False):
        return 0  # a task is cutting out or making a file: one heavy thing at a time
    try:
        checked = assets.check_pending(get_engine(), get_storage(), limit=1)
    finally:
        machine.HEAVY.release()
    if checked:
        flow.after_checks(get_engine(), get_storage())
    return checked


async def _housekeeping(interval: int) -> None:
    """Every few seconds: check models workers have uploaded. Every `interval`: requeue jobs whose
    worker went silent, and retry checks a crash left unfinished."""
    loop = asyncio.get_running_loop()
    last_sweep = loop.time()
    while True:
        await asyncio.sleep(min(5, interval))
        try:
            checked = await asyncio.to_thread(check_new_models)
            if checked:
                log.info("checked %d new model(s)", checked)
            if loop.time() - last_sweep >= interval:
                last_sweep = loop.time()
                requeued = await asyncio.to_thread(sweep_stale_jobs)
                if requeued:
                    log.warning("re-queued %d job(s) whose worker stopped sending heartbeats", requeued)
        except Exception:  # noqa: BLE001 - housekeeping must outlive a database hiccup
            log.exception("housekeeping failed; will try again")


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
    runner = tasks.Runner(get_engine(), get_storage()) if interval > 0 else None
    if runner:
        runner.start()
    yield
    if runner:
        runner.stopping.set()
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def create_app() -> FastAPI:
    app = FastAPI(title="Naqshkaar 3D dashboard", version=__version__, lifespan=lifespan)
    app.include_router(worker_router.router)
    app.include_router(session_router.router)
    app.include_router(products_router.router)
    app.include_router(catalogue_router.router)
    app.include_router(flow_router.router)
    app.include_router(jobs_router.router)
    app.include_router(models_router.router)
    app.include_router(tasks_router.router)
    app.include_router(office_router.router)
    app.include_router(stores_router.router)

    @app.get("/api/health", tags=["meta"])
    def health():
        try:
            with get_engine().connect() as conn:
                problems = scraper.verify_contract(conn)
        except SQLAlchemyError as exc:
            return {"ok": False, "database": str(exc).splitlines()[0], "contract": []}
        return {"ok": not problems, "database": "ok", "contract": problems, "version": __version__}

    _serve_web_ui(app)
    return app


def _serve_web_ui(app: FastAPI) -> None:
    """The built web UI (frontend/dist), from the same address as the API. Any path that is not a
    file is answered with index.html, so a reload on /generate/12 still opens the app."""
    dist = get_settings().frontend_dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def web_ui(path: str):
        if path.startswith("api/") or path == "api":
            raise HTTPException(404, "No such API endpoint")
        index = dist / "index.html"
        if not index.is_file():
            raise HTTPException(
                404, "The web UI is not built. Run: cd frontend; npm install; npm run build"
            )
        # Checked before the disk is touched: on Windows, looking at \\host\share already signs in at that computer.
        if path and not (path.startswith("/") or set(path) & {"\\", ":", "\0"}):
            target = (dist / path).resolve()
            if dist in target.parents and target.is_file():
                return FileResponse(target)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


app = create_app()
