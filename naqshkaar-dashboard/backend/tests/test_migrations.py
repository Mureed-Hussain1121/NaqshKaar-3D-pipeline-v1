"""Revision 0004 can be taken back and applied again, and refuses to when that would lose models."""

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from naqshkaar_dashboard.config import BACKEND_ROOT


@pytest.fixture
def cfg(db, test_url):
    config = Config()
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    config.attributes["database_url"] = test_url
    yield config
    command.upgrade(config, "head")


def test_down_and_up_again_gives_the_same_tables(db, cfg):
    def shape():
        found = inspect(db)
        return {t: sorted((c["name"], str(c["type"]), c["nullable"]) for c in found.get_columns(t, "studio"))
                for t in found.get_table_names("studio")}  # fmt: skip

    before = shape()
    command.downgrade(cfg, "0003")
    assert "product_pictures" not in shape() and "candidate" not in dict((c[0], c) for c in shape()["assets"])
    command.upgrade(cfg, "head")
    assert shape() == before


def test_going_back_never_drops_extra_candidates(db, cfg, make_product):
    product = make_product()
    with db.begin() as conn:
        conn.execute(text("INSERT INTO studio.assets (product_id, candidate, glb_path, size_bytes, sha256) "
                          "VALUES (:i, 1, 'x', 1, 'x')"), {"i": product["id"]})  # fmt: skip
    with pytest.raises(RuntimeError, match="not deleted for you"):
        command.downgrade(cfg, "0003")
