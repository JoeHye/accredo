"""Pub/Sub statutory-event inbox; message_id (Pub/Sub messageId) is the idempotency key.

Revision ID: 0003_compliance_events
Revises: 0002_jsonb_checks_rls
Create Date: 2026-11-26
"""
import logging

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

revision = "0003_compliance_events"
down_revision = "0002_jsonb_checks_rls"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

JSON_T = postgresql.JSONB(astext_type=sa.Text()).with_variant(sqlite.JSON(), "sqlite")


def upgrade():
    bind = op.get_bind()
    if "compliance_events" in sa.inspect(bind).get_table_names():
        if bind.dialect.name != "sqlite":
            raise RuntimeError("0003_compliance_events: table compliance_events already exists outside "
                               "Alembic; on PostgreSQL the schema is owned by migrations.")
        # Local SQLite databases are still built by create_all() at app startup.
        log.info("0003_compliance_events: SQLite table already created by create_all; adopting it.")
        return
    op.create_table(
        "compliance_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("message_id", sa.String(length=255), nullable=False),
        sa.Column("subscription", sa.String(length=255), nullable=True),
        sa.Column("publish_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("document_number", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSON_T, nullable=False),
        sa.Column("attributes", JSON_T, nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", name="uq_compliance_events_message_id"),
    )
    if bind.dialect.name == "postgresql":
        # SQL NULL passes a CHECK, so the nullable attributes column stays optional.
        op.create_check_constraint("ck_compliance_events_payload_object", "compliance_events",
                                   "jsonb_typeof(payload) = 'object'")
        op.create_check_constraint("ck_compliance_events_attributes_object", "compliance_events",
                                   "jsonb_typeof(attributes) = 'object'")


def downgrade():
    op.drop_table("compliance_events")
