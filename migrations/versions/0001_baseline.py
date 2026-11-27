"""Baseline: the schema db.create_all() built before migrations existed (commit 3126f4a).

Existing databases were built by create_all() at startup, so this revision adopts them: if every
baseline table already exists it creates nothing and Alembic records 0001_baseline (the same
effect as `alembic stamp 0001_baseline`). If none exist it creates them. If only some exist the
database is in a state nobody planned for, so it stops instead of guessing.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-26
"""
import logging

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

JSON_T = postgresql.JSONB(astext_type=sa.Text()).with_variant(sqlite.JSON(), "sqlite")

BASELINE_TABLES = (
    "users", "standard_packs", "criteria", "portfolios", "applications", "application_members",
    "subsection_assignments", "responses", "table_row_data", "evidence_documents", "status_histories",
)


def upgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    present = [t for t in BASELINE_TABLES if t in existing]
    if len(present) == len(BASELINE_TABLES):
        log.info("0001_baseline: all %d baseline tables exist (built by create_all); adopting them "
                 "without changes.", len(BASELINE_TABLES))
        return
    if present:
        missing = [t for t in BASELINE_TABLES if t not in existing]
        raise RuntimeError(
            "0001_baseline: the database has some baseline tables but not others "
            f"(present: {present}; missing: {missing}). Refusing to guess; repair the schema "
            "by hand, then run `alembic stamp 0001_baseline` and `alembic upgrade head`.")

    op.create_table(
        "standard_packs",
        sa.Column("id", sa.String(length=100), nullable=False),
        sa.Column("accrediting_body", sa.String(length=100), nullable=False),
        sa.Column("application_type", sa.String(length=50), nullable=False),
        sa.Column("version_effective_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_table(
        "criteria",
        sa.Column("id", sa.String(length=100), nullable=False),
        sa.Column("standard_pack_id", sa.String(length=100), nullable=False),
        sa.Column("parent_id", sa.String(length=100), nullable=True),
        sa.Column("section_code", sa.String(length=50), nullable=False),
        sa.Column("section_name", sa.String(length=255), nullable=False),
        sa.Column("subsection_code", sa.String(length=50), nullable=True),
        sa.Column("subsection_name", sa.String(length=255), nullable=True),
        sa.Column("item_number", sa.String(length=50), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("answer_type", sa.String(length=50), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("table_columns", JSON_T, nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["parent_id"], ["criteria.id"]),
        sa.ForeignKeyConstraint(["standard_pack_id"], ["standard_packs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "portfolios",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("owner_user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("institution_name", sa.String(length=255), nullable=True),
        sa.Column("founding_year", sa.Integer(), nullable=True),
        sa.Column("mission_statement", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "applications",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("portfolio_id", sa.Integer(), nullable=False),
        sa.Column("standard_pack_id", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("enforce_assignments", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["portfolio_id"], ["portfolios.id"]),
        sa.ForeignKeyConstraint(["standard_pack_id"], ["standard_packs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "application_members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=50), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_id", "user_id", name="uq_application_member"),
    )
    op.create_table(
        "responses",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("criterion_id", sa.String(length=100), nullable=False),
        sa.Column("narrative_text", sa.Text(), nullable=True),
        sa.Column("not_applicable", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"]),
        sa.ForeignKeyConstraint(["criterion_id"], ["criteria.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_id", "criterion_id", name="uq_application_criterion"),
    )
    op.create_table(
        "status_histories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.String(length=50), nullable=True),
        sa.Column("new_status", sa.String(length=50), nullable=False),
        sa.Column("changed_at", sa.DateTime(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "subsection_assignments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("section_code", sa.String(length=50), nullable=False),
        sa.Column("subsection_code", sa.String(length=50), nullable=True),
        sa.Column("assigned_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"]),
        sa.ForeignKeyConstraint(["assigned_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_id", "section_code", "subsection_code",
                            name="uq_subsection_assignment"),
    )
    op.create_table(
        "evidence_documents",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("response_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("gcs_path", sa.String(length=1024), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(), nullable=True),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["response_id"], ["responses.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "table_row_data",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("response_id", sa.Integer(), nullable=False),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("row_data", JSON_T, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["response_id"], ["responses.id"]),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade():
    for table in ("table_row_data", "evidence_documents", "subsection_assignments", "status_histories",
                  "responses", "application_members", "applications", "portfolios", "criteria",
                  "users", "standard_packs"):
        op.drop_table(table)
