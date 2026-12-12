"""Alembic environment. Everything the dashboard creates lives in schema `studio`, including
Alembic's own version table, so it can never collide with the scraper's migrations in `public`."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.models import SCHEMA, Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to):
    # Autogenerate must only ever see our own schema: never propose changes to the scraper's tables.
    if type_ == "table":
        return obj.schema == SCHEMA
    return True


def run_migrations_online() -> None:
    url = config.attributes.get("database_url") or get_settings().database_url
    engine = create_engine(url)
    with engine.connect() as connection:
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table_schema=SCHEMA,
            include_schemas=True,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline migrations are not supported; run against the database.")
run_migrations_online()
