"""portfolios.grounding_profile: the editable institution profile that grounds AI drafts.

One nullable JSON column (JSONB on PostgreSQL, JSON on SQLite). Its shape is validated by the
Pydantic model in app/grounding.py on every write; PostgreSQL also gets a CHECK that the value is a
JSON object (SQL NULL passes, so existing rows need no backfill). institution_name, founding_year and
mission_statement stay in their own columns (the report cover page reads them); the API keeps both in
step.

A SQLite database built by create_all() already has the column: it is adopted, not re-added.

Revision ID: 0006_portfolio_grounding
Revises: 0005_cfr_scanner
Create Date: 2026-12-14
"""
import logging

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_portfolio_grounding"
down_revision = "0005_cfr_scanner"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

CHECK_NAME = "ck_portfolios_grounding_profile_object"


def upgrade():
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("portfolios")}
    if "grounding_profile" in columns:
        if bind.dialect.name != "sqlite":
            raise RuntimeError("0006_portfolio_grounding: portfolios.grounding_profile already exists outside "
                               "Alembic; on PostgreSQL the schema is owned by migrations.")
        log.info("0006_portfolio_grounding: SQLite column already created by create_all; adopting it.")
        return
    if bind.dialect.name == "postgresql":
        op.add_column("portfolios", sa.Column("grounding_profile", postgresql.JSONB(), nullable=True))
        op.create_check_constraint(CHECK_NAME, "portfolios", "jsonb_typeof(grounding_profile) = 'object'")
    else:
        op.add_column("portfolios", sa.Column("grounding_profile", sa.JSON(), nullable=True))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_constraint(CHECK_NAME, "portfolios", type_="check")
    with op.batch_alter_table("portfolios") as batch:
        batch.drop_column("grounding_profile")
