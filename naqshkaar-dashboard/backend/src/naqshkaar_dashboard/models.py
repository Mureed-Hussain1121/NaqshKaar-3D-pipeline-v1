"""Tables the dashboard owns. All live in schema `studio` of the scraper's database.

Two references cross into the scraper's schema `public`, and both are deliberate:
  * generation_jobs.product_id and assets.product_id -> public.products(id). The scraper never
    deletes a product (it only deactivates it), so this foreign key can never block the scraper.
    It is declared in the migration only, so the ORM never needs the scraper's tables loaded.
  * job_inputs.product_image_id has NO foreign key on purpose: the scraper deletes image rows that
    leave a product on every re-scrape. The picture itself is copied into our storage when the job
    is created, so a job never depends on that row still existing.

No relationship is lazy="joined": an eager join turns a FOR UPDATE query into an outer join, which
PostgreSQL rejects (that exact bug stopped the v1 studio's worker from ever qualifying a model).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SCHEMA = "studio"

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

KEY_SCOPES = ("worker", "admin")
JOB_STATUSES = ("queued", "claimed", "running", "uploaded", "succeeded", "failed", "cancelled")
ACTIVE_JOB_STATUSES = ("queued", "claimed", "running")
ASSET_STATUSES = (
    "received",  # the worker's GLB is stored; nothing checked yet (Phase 2 stops here)
    "checking",  # qualification is running (Phase 4)
    "in_review",  # automatic checks passed; a person must look at it
    "needs_correction",  # a required automatic check failed
    "approved",  # a person accepted it
    "rejected",  # a person refused it
    "stale",  # the product's dimensions changed after it was checked
)
INPUT_ROLES = ("primary", "gallery", "cutout")
MAX_CANDIDATES = 8


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING)


class ApiKey(Base):
    """Keys for GPU workers (scope worker) and for administration (scope admin). Only a hash is
    stored; the key itself is shown once, when it is created."""

    __tablename__ = "api_keys"
    __table_args__ = (CheckConstraint(_in("scope", KEY_SCOPES), name="scope"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _now()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GenerationEngine(Base):
    """An image-to-3D model a worker can run. `max_input_images` is data, not code: TRELLIS.2 takes
    one picture, TRELLIS up to four. Change it here if your engine build accepts more."""

    __tablename__ = "engines"
    __table_args__ = (CheckConstraint("max_input_images BETWEEN 1 AND 8", name="max_input_images"),)

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    supports_multi_image: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    max_input_images: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    min_vram_gb: Mapped[int | None] = mapped_column(SmallInteger)
    default_params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    sort_order: Mapped[int] = mapped_column(Integer, server_default=text("100"))
    notes: Mapped[str | None] = mapped_column(Text)


class Worker(Base):
    """A GPU (or test) worker that has connected. Online = seen within worker_online_seconds."""

    __tablename__ = "workers"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    engines: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    hostname: Mapped[str | None] = mapped_column(Text)
    gpu_name: Mapped[str | None] = mapped_column(Text)
    gpu_vram_gb: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    version: Mapped[str | None] = mapped_column(Text)
    api_key_id: Mapped[int | None] = mapped_column(
        ForeignKey("studio.api_keys.id", ondelete="SET NULL")
    )
    first_seen_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()


class GenerationJob(Base):
    """One request to turn a product's pictures into a GLB with one engine.

    queued -> claimed -> running -> uploaded -> succeeded
                 '-- error or lost heartbeat --> queued again until max_attempts, then failed
    queued / claimed / running -> cancelled (by a person)
    """

    __tablename__ = "generation_jobs"
    __table_args__ = (
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        CheckConstraint("progress BETWEEN 0 AND 100", name="progress"),
        CheckConstraint(f"candidates BETWEEN 1 AND {MAX_CANDIDATES}", name="candidates"),
        Index("ix_generation_jobs_queue", "status", "priority", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )  # fmt: skip
    product_id: Mapped[int] = mapped_column(BigInteger, index=True)  # FK in the migration
    piece: Mapped[str | None] = mapped_column(Text)  # of a set (parts.py); None: the product itself, a set's main piece
    engine_code: Mapped[str] = mapped_column(ForeignKey("studio.engines.code"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'queued'"))
    priority: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # 1: pictures as the store has them, one model back. 2: one cut-out, several candidates back.
    protocol: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    candidates: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    picture_id: Mapped[int | None] = mapped_column(
        ForeignKey("studio.product_pictures.id", ondelete="SET NULL")
    )
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("2"))
    worker_id: Mapped[str | None] = mapped_column(
        ForeignKey("studio.workers.id", ondelete="SET NULL")
    )
    progress: Mapped[float] = mapped_column(Float, server_default=text("0"))
    # The size the model will be scaled to, copied from the product when the job was created, so a
    # later change of the product's dimensions is visible as a difference rather than lost.
    target_width_cm: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    target_depth_cm: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    target_height_cm: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    dimension_source: Mapped[str | None] = mapped_column(Text)
    runtime_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    error_message: Mapped[str | None] = mapped_column(Text)
    log: Mapped[str] = mapped_column(Text, server_default=text("''"))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # in the bin (services/bin.py)
    deleted_by: Mapped[str | None] = mapped_column(Text)

    inputs: Mapped[list[JobInput]] = relationship(
        order_by="JobInput.position", cascade="all, delete-orphan", lazy="selectin"
    )
    assets: Mapped[list[Asset]] = relationship(
        back_populates="job", lazy="selectin", order_by="Asset.candidate"
    )

    @property
    def asset(self) -> Asset | None:
        """The candidate a person should look at first (the only one for a protocol 1 job)."""
        return min(self.assets, key=candidate_order, default=None)


class ProductPicture(Base):
    """One of the store's pictures of a product, judged for 3D use, and its cut-out.

    The original file is kept as the store serves it. The mask has the original's size, so a person can
    brush on it; the cut-out is the product alone (RGBA), cropped, and is what a worker receives."""

    __tablename__ = "product_pictures"
    __table_args__ = (
        UniqueConstraint("product_id", "source_url"),
        Index("ix_product_pictures_chosen", "product_id", text("coalesce(piece, '')"), unique=True, postgresql_where=text("chosen")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(BigInteger)  # FK in the migration
    piece: Mapped[str | None] = mapped_column(Text)  # of a set (parts.py); None: the product itself, a set's main piece
    source_url: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    listed: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))  # still on the page
    stored_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    width_px: Mapped[int | None] = mapped_column(Integer)
    height_px: Mapped[int | None] = mapped_column(Integer)
    scores: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    score: Mapped[float | None] = mapped_column(Float)
    mask_path: Mapped[str | None] = mapped_column(Text)
    cutout_path: Mapped[str | None] = mapped_column(Text)
    cutout_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    chosen: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    chosen_by: Mapped[str | None] = mapped_column(Text)  # None: preselected by the dashboard
    accepted_by: Mapped[str | None] = mapped_column(Text)  # a person accepted this cut-out
    ai_mark: Mapped[str | None] = mapped_column(Text)  # named | probable: an AI made it (services/questions.py)
    confirmed: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))  # a person's answers
    error: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text, server_default=text("'store'"))  # store | upload | set: cut out of the set's photo
    file_name: Mapped[str | None] = mapped_column(Text)  # as the person called it; only shown, never a path
    added_by: Mapped[str | None] = mapped_column(Text)
    mark: Mapped[str | None] = mapped_column(Text)  # side: another side of it | not_this: something else
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # in the bin (services/bin.py)
    deleted_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SelectedProduct(Base):
    """The products the team is working on now, in order (the first sixty). Only a list: it decides nothing."""

    __tablename__ = "selected_products"

    product_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # FK in the migration
    position: Mapped[int] = mapped_column(Integer)
    added_at: Mapped[datetime] = _now()


class JobInput(Base):
    """A picture given to the engine, copied into our storage as PNG when the job was created."""

    __tablename__ = "job_inputs"
    __table_args__ = (CheckConstraint(_in("role", INPUT_ROLES), name="role"),)

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studio.generation_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    product_image_id: Mapped[int | None] = mapped_column(BigInteger)  # no FK, see module docstring
    source_url: Mapped[str] = mapped_column(Text)
    stored_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    width_px: Mapped[int] = mapped_column(Integer)
    height_px: Mapped[int] = mapped_column(Integer)
    view_angle: Mapped[str] = mapped_column(Text, server_default=text("'unknown'"))
    role: Mapped[str] = mapped_column(Text, server_default=text("'gallery'"))


class Asset(Base):
    """A GLB for a product: one candidate of a job (job_id set), or made here from its listed size
    and a photo (a rug, a mirror, a picture: no job)."""

    __tablename__ = "assets"
    __table_args__ = (
        CheckConstraint(_in("status", ASSET_STATUSES), name="status"),
        UniqueConstraint("job_id", "candidate", name="uq_assets_job_id_candidate"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )  # fmt: skip
    product_id: Mapped[int] = mapped_column(BigInteger, index=True)  # FK in the migration
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio.generation_jobs.id", ondelete="SET NULL")
    )
    candidate: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    picture_id: Mapped[int | None] = mapped_column(
        ForeignKey("studio.product_pictures.id", ondelete="SET NULL")
    )
    piece: Mapped[str | None] = mapped_column(Text)  # of a set (parts.py); None: the product itself, a set's main piece
    engine_code: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'received'"))
    glb_path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    target_width_cm: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    target_depth_cm: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    target_height_cm: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    runtime_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    worker_web_path: Mapped[str | None] = mapped_column(Text)  # the light file a v2 worker sent
    worker_scores: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # What the app gets: the fitted model made light (webmodel.py).
    web_path: Mapped[str | None] = mapped_column(Text)
    web_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    web_triangles: Mapped[int | None] = mapped_column(Integer)
    web_version: Mapped[str | None] = mapped_column(Text)  # of webmodel/ when it was made; an older one is not used
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Checks (services/assets.py): the file scaled to the product's real size, and how it went.
    fit_path: Mapped[str | None] = mapped_column(Text)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    fitted_extents_m: Mapped[dict[str, float] | None] = mapped_column(JSONB)
    scale_factors: Mapped[dict[str, float] | None] = mapped_column(JSONB)
    distortion: Mapped[float | None] = mapped_column(Float)
    yaw_deg: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))  # chosen by a person
    auto_yaw_deg: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    triangles: Mapped[int | None] = mapped_column(Integer)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    check_error: Mapped[str | None] = mapped_column(Text)
    # Review by a person
    review_note: Mapped[str | None] = mapped_column(Text)
    reject_reason: Mapped[str | None] = mapped_column(Text)
    stretch_confirmed_by: Mapped[str | None] = mapped_column(Text)
    front_confirmed_by: Mapped[str | None] = mapped_column(Text)  # its size cannot tell front from back
    photo_match: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # photo_match.py: view, overlap, colours
    paint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # a colour correction a person accepted
    bedding: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))  # on a bed's app file (services/dress.py)
    # {by, at, notes, exactly_this_product}: the notes a person saw when approving it anyway
    approved_with: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reviewed_by: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uploaded_by: Mapped[str | None] = mapped_column(Text)  # a GLB a person brought
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # in the bin (services/bin.py)
    deleted_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    job: Mapped[GenerationJob | None] = relationship(back_populates="assets", lazy="selectin")


_LOOK_AT_FIRST = (
    "approved", "in_review", "received", "checking", "needs_correction", "stale", "rejected",
)  # fmt: skip


def candidate_order(asset: Asset) -> tuple[int, float, int]:
    """Best first: what a person decided, then what passed, then the highest score."""
    score = (asset.metrics or {}).get("score")
    return _LOOK_AT_FIRST.index(asset.status), -(score or 0.0), asset.candidate or 0


class DashboardSession(Base):
    """A browser signed in with an admin key. The browser holds only a random token in an HttpOnly
    cookie; this table holds its hash. Revoking the admin key ends its sessions at once."""

    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    api_key_id: Mapped[int] = mapped_column(ForeignKey("studio.api_keys.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProductEdit(Base):
    """What a person changed about a product, beside the store's data (view studio.products). An empty column means "as
    the store says". For an added product (store `own`) only `version`, the bin and accepted reasons are used: its row
    in public.products is ours."""

    __tablename__ = "product_edits"

    product_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # FK in the migration
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)  # '' = taken away
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    price_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    in_stock: Mapped[bool | None] = mapped_column(Boolean)
    category_id: Mapped[int | None] = mapped_column(Integer)
    width_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))  # the three of them together
    depth_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    color: Mapped[str | None] = mapped_column(Text)
    material: Mapped[str | None] = mapped_column(Text)
    product_url: Mapped[str | None] = mapped_column(Text)
    components: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))  # [] = one piece
    # {field: {by, at, was}}: `was` is the store's value then, so a later change by the store is noticed
    about: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    accepted_reasons: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    updated_by: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[str | None] = mapped_column(Text)


class Activity(Base):
    """Who did what, when, and what it was before."""

    __tablename__ = "activity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    who: Mapped[str] = mapped_column(Text)
    what: Mapped[str] = mapped_column(Text)  # a code, services/history.py
    product_id: Mapped[int | None] = mapped_column(BigInteger, index=True)  # no FK: history outlives what it is about
    ref: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    before: Mapped[Any] = mapped_column(JSONB(none_as_null=True))
    after: Mapped[Any] = mapped_column(JSONB(none_as_null=True))


class Setting(Base):
    """What a person set on the Settings page. Never a key or a password."""

    __tablename__ = "settings"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


TASK_STATUSES = ("queued", "running", "done", "failed", "cancelled")


class Task(Base):
    """Long work the dashboard does itself, one at a time (services/tasks.py). `finished_items` is why it can be stopped
    at any point and go on without doing anything twice."""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(_in("status", TASK_STATUSES), name="status"),
        Index("ix_tasks_queue", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    key: Mapped[str | None] = mapped_column(Text)  # the same work asked for twice is one task
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'queued'"))
    progress: Mapped[float] = mapped_column(Float, server_default=text("0"))
    message: Mapped[str | None] = mapped_column(Text)
    finished_items: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


PUBLICATION_STATUSES = ("published", "failed", "skipped")
# what was done to the row in Supabase; the latest one that worked says how the product stands there
PUBLICATION_ACTIONS = ("publish", "refresh", "hide", "show", "delete")


class Publication(Base):
    """One attempt to put a product into Supabase. A row with supabase_id and status 'published' is
    proof that THIS dashboard created that Supabase row; rows without such proof (entered by hand)
    are never overwritten."""

    __tablename__ = "publications"
    __table_args__ = (
        CheckConstraint(_in("status", PUBLICATION_STATUSES), name="status"),
        CheckConstraint(_in("action", PUBLICATION_ACTIONS), name="action"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(Text, server_default=text("'publish'"))
    product_id: Mapped[int] = mapped_column(BigInteger, index=True)  # FK in the migration
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studio.assets.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(Text)
    supabase_id: Mapped[str | None] = mapped_column(Text)
    model_path: Mapped[str | None] = mapped_column(Text)
    model_sha256: Mapped[str | None] = mapped_column(Text)  # turning a model rewrites its file, not its id
    thumbnail_path: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    published_by: Mapped[str | None] = mapped_column(Text)
    # files uploaded but not (or no longer) used by a row: the next try takes them away (services/publish.py)
    leftovers: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = _now()
