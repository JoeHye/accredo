"""Row-level security on portfolios, and application_members.portfolio_id so its policy needs no recursion.

portfolios (one row per school) gets ENABLE + FORCE row-level security on PostgreSQL:
  tenant_isolation  the owner reads and writes their own schools; app.rls_system = 'on' sees all.
  member_read       a user invited to one of the school's applications may read it, never write it.

member_read has to know which schools a user was invited to. Asking applications would make the two
policies depend on each other (the applications policy reads portfolios), so application_members
now carries the application's portfolio_id. A composite foreign key to applications (id, portfolio_id)
keeps it equal to the application's own value, ON UPDATE CASCADE follows an application that moves to
another school, and a BEFORE INSERT trigger fills it in for writers that do not send it (hand-written
SQL, and the previous app version while a rollout is under way).

From here on a migration that reads or changes portfolios must set app.rls_system for its transaction,
as this one does for the backfill; otherwise it silently sees no rows.

SQLite gets the column, its foreign key and index; it has no row-level security. A database built by
create_all() already has them and is adopted.

Revision ID: 0007_portfolio_rls
Revises: 0006_portfolio_grounding
Create Date: 2026-12-30
"""
import logging

from alembic import op
import sqlalchemy as sa

revision = "0007_portfolio_rls"
down_revision = "0006_portfolio_grounding"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

UNIQUE_NAME = "uq_applications_id_portfolio"
FK_NAME = "fk_application_members_application_portfolio"
INDEX_NAME = "ix_application_members_user_portfolio"
BACKFILL = ("UPDATE application_members SET portfolio_id = (SELECT a.portfolio_id FROM applications a "
            "WHERE a.id = application_members.application_id)")

OWNER_EXPR = "accredo_rls_system() OR owner_user_id = accredo_current_tenant_id()"
MEMBER_EXPR = ("EXISTS (SELECT 1 FROM application_members m "
               "WHERE m.portfolio_id = portfolios.id AND m.user_id = accredo_current_tenant_id())")

TRIGGER_FUNCTION = """
CREATE FUNCTION accredo_member_portfolio() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.portfolio_id IS NULL THEN
        SELECT a.portfolio_id INTO NEW.portfolio_id FROM applications a WHERE a.id = NEW.application_id;
    END IF;
    RETURN NEW;
END $$
"""


def _upgrade_sqlite():
    with op.batch_alter_table("applications") as batch:
        batch.create_unique_constraint(UNIQUE_NAME, ["id", "portfolio_id"])
    with op.batch_alter_table("application_members") as batch:
        batch.add_column(sa.Column("portfolio_id", sa.Integer(), nullable=True))
    op.execute(BACKFILL)
    with op.batch_alter_table("application_members") as batch:
        batch.alter_column("portfolio_id", existing_type=sa.Integer(), nullable=False)
        batch.create_foreign_key(FK_NAME, "applications", ["application_id", "portfolio_id"],
                                 ["id", "portfolio_id"], onupdate="CASCADE")
    op.create_index(INDEX_NAME, "application_members", ["user_id", "portfolio_id"])


def _upgrade_postgresql():
    # Fail, rather than queue live requests behind a waiting ALTER TABLE.
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.create_unique_constraint(UNIQUE_NAME, "applications", ["id", "portfolio_id"])
    op.add_column("application_members", sa.Column("portfolio_id", sa.Integer(), nullable=True))
    # applications is under FORCE row-level security. Without this the backfill finds no rows, and adding
    # the foreign key fails: PostgreSQL's check of the existing members is subject to the policy too.
    op.execute("SELECT set_config('app.rls_system', 'on', true)")
    op.execute(BACKFILL)
    op.alter_column("application_members", "portfolio_id", nullable=False)
    op.create_foreign_key(FK_NAME, "application_members", "applications", ["application_id", "portfolio_id"],
                          ["id", "portfolio_id"], onupdate="CASCADE")
    op.execute("SELECT set_config('app.rls_system', '', true)")
    op.create_index(INDEX_NAME, "application_members", ["user_id", "portfolio_id"])
    op.execute(TRIGGER_FUNCTION)
    op.execute("CREATE TRIGGER trg_application_members_portfolio BEFORE INSERT ON application_members "
               "FOR EACH ROW EXECUTE FUNCTION accredo_member_portfolio()")
    op.execute("ALTER TABLE portfolios ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE portfolios FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation ON portfolios FOR ALL USING ({OWNER_EXPR}) WITH CHECK ({OWNER_EXPR})")
    op.execute(f"CREATE POLICY member_read ON portfolios FOR SELECT USING ({MEMBER_EXPR})")


def upgrade():
    bind = op.get_bind()
    present = "portfolio_id" in {c["name"] for c in sa.inspect(bind).get_columns("application_members")}
    if bind.dialect.name == "postgresql":
        if present:
            raise RuntimeError("0007_portfolio_rls: application_members.portfolio_id already exists outside "
                               "Alembic; on PostgreSQL the schema is owned by migrations.")
        _upgrade_postgresql()
    elif present:
        log.info("0007_portfolio_rls: SQLite column already created by create_all; adopting it.")
    else:
        _upgrade_sqlite()


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '10s'")
        op.execute("DROP POLICY member_read ON portfolios")
        op.execute("DROP POLICY tenant_isolation ON portfolios")
        op.execute("ALTER TABLE portfolios NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE portfolios DISABLE ROW LEVEL SECURITY")
        op.execute("DROP TRIGGER trg_application_members_portfolio ON application_members")
        op.execute("DROP FUNCTION accredo_member_portfolio()")
    op.drop_index(INDEX_NAME, table_name="application_members")
    with op.batch_alter_table("application_members") as batch:
        batch.drop_constraint(FK_NAME, type_="foreignkey")
        batch.drop_column("portfolio_id")
    with op.batch_alter_table("applications") as batch:
        batch.drop_constraint(UNIQUE_NAME, type_="unique")
