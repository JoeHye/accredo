"""Migration 0007 on SQLite: application_members.portfolio_id is added, backfilled and removed; no RLS there."""
import os

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.database import REPO_ROOT

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")


def test_existing_members_are_backfilled_and_survive_a_downgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config(ALEMBIC_INI)
    command.upgrade(cfg, "0006_portfolio_grounding")
    engine = sa.create_engine(url)
    with engine.begin() as c:
        c.execute(sa.text("INSERT INTO users (id, email) VALUES (1, 'o@example.edu'), (2, 'm@example.edu')"))
        c.execute(sa.text("INSERT INTO standard_packs (id, accrediting_body, application_type, version_effective_date) "
                          "VALUES ('pk', 'ACCSC', 'initial', '2026-01-01')"))
        c.execute(sa.text("INSERT INTO portfolios (id, owner_user_id, name) VALUES (7, 1, 'P'), (8, 1, 'Q')"))
        c.execute(sa.text("INSERT INTO applications (id, portfolio_id, standard_pack_id, status, enforce_assignments) "
                          "VALUES (70, 7, 'pk', 'draft', 0), (80, 8, 'pk', 'draft', 0)"))
        c.execute(sa.text("INSERT INTO application_members (application_id, user_id, role) VALUES (80, 2, 'editor')"))

    def rows(sql):
        with engine.connect() as c:
            return [tuple(r) for r in c.execute(sa.text(sql))]

    command.upgrade(cfg, "head")
    assert rows("SELECT application_id, user_id, portfolio_id FROM application_members") == [(80, 2, 8)]
    command.check(cfg)
    command.downgrade(cfg, "0006_portfolio_grounding")
    assert rows("SELECT application_id, user_id FROM application_members") == [(80, 2)]
    assert "portfolio_id" not in {c["name"] for c in sa.inspect(engine).get_columns("application_members")}
    command.upgrade(cfg, "head")
    assert rows("SELECT portfolio_id FROM application_members") == [(8,)]
    engine.dispose()
