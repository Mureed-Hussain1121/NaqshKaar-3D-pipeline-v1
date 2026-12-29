"""Database engine and sessions."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from naqshkaar_dashboard.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request. Routes commit explicitly."""
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    """A session that commits on success and rolls back on error."""
    with Session(engine or get_engine(), expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


@event.listens_for(Session, "do_orm_execute")
def _leave_the_bin_out(state: ORMExecuteState) -> None:
    """What is in the bin (services/bin.py) is not there for anybody, unless a query asks for it:
    `.execution_options(include_deleted=True)`. Loaded relations (a job's models) are filtered too."""
    if not state.is_select or state.is_column_load or state.execution_options.get("include_deleted"):
        return
    from naqshkaar_dashboard.models import Asset, GenerationJob, ProductPicture

    state.statement = state.statement.options(
        *(with_loader_criteria(kind, kind.deleted_at.is_(None), include_aliases=True) for kind in (Asset, GenerationJob, ProductPicture))
    )
