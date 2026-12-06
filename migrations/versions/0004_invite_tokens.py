"""Single-use invite / password-setup tokens (SHA-256 hash only), 48-hour expiry set by app/invites.py.

Revision ID: 0004_invite_tokens
Revises: 0003_compliance_events
Create Date: 2026-12-06
"""
import logging

from alembic import op
import sqlalchemy as sa

revision = "0004_invite_tokens"
down_revision = "0003_compliance_events"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")


def upgrade():
    bind = op.get_bind()
    if "invite_tokens" in sa.inspect(bind).get_table_names():
        if bind.dialect.name != "sqlite":
            raise RuntimeError("0004_invite_tokens: table invite_tokens already exists outside Alembic; "
                               "on PostgreSQL the schema is owned by migrations.")
        log.info("0004_invite_tokens: SQLite table already created by create_all; adopting it.")
        return
    op.create_table(
        "invite_tokens",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_invite_tokens_token_hash"),
    )


def downgrade():
    op.drop_table("invite_tokens")
