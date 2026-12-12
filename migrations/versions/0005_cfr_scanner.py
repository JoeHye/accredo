"""Rescinded-guidance registry (seeded with 91 FR 79690), Title 34 CFR section index, and the
tenant-isolated citation scan audit log.

* rescinded_guidance_registries / rescinded_guidance_entries: versioned registry; this revision loads the
  118 documents of FR Doc. 2026-24677 from app/data/rescinded_guidance_91fr79690.json, refusing to run
  if that file is not the exact content it was written for (SHA-256 of the LF-normalized bytes). A later
  notice is a new revision, not an edit of this file.
* cfr_sections / cfr_chunks: filled by scripts/ingest_cfr.py, not here.
* citation_scan_logs: PostgreSQL gets ENABLE + FORCE row-level security, a row visible only to its tenant
  (app.current_tenant_id) or in system context (app.rls_system), plus JSONB shape CHECKs.

Revision ID: 0005_cfr_scanner
Revises: 0004_invite_tokens
Create Date: 2026-12-11
"""
import hashlib
import json
import logging
import os
from datetime import date

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

revision = "0005_cfr_scanner"
down_revision = "0004_invite_tokens"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

JSON_T = postgresql.JSONB(astext_type=sa.Text()).with_variant(sqlite.JSON(), "sqlite")
TZ = sa.DateTime(timezone=True)

SEED_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         "app", "data", "rescinded_guidance_91fr79690.json")
SEED_SHA256 = "738681ddb7e194580aea3bb0ff0123505f2c446c73473164997730829c030b38"

TABLES = ("rescinded_guidance_registries", "rescinded_guidance_entries", "cfr_sections", "cfr_chunks",
          "citation_scan_logs")

JSON_CHECKS = (
    ("rescinded_guidance_entries", "identifiers", "array"),
    ("rescinded_guidance_entries", "superseded_by", "array"),
    ("rescinded_guidance_entries", "source_urls", "array"),
    ("cfr_sections", "hierarchy", "array"),
    ("cfr_sections", "pending_amendments", "array"),
    ("cfr_chunks", "embedding", "array"),
    ("citation_scan_logs", "flagged_guidance_ids", "array"),
    ("citation_scan_logs", "surviving_cfr_refs", "array"),
)
SCAN_LOG_POLICY = "accredo_rls_system() OR tenant_id = accredo_current_tenant_id()"


def _create_tables():
    op.create_table(
        "rescinded_guidance_registries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("notice_document_number", sa.String(length=32), nullable=False),
        sa.Column("citation", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("publication_date", sa.Date(), nullable=False),
        sa.Column("notice_url", sa.String(length=500), nullable=False),
        sa.Column("stated_count", sa.Integer(), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("status_label", sa.String(length=64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("loaded_at", TZ, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("notice_document_number", name="uq_rescinded_registries_notice"),
    )
    op.create_table(
        "rescinded_guidance_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("registry_id", sa.Integer(), nullable=False),
        sa.Column("guidance_id", sa.String(length=64), nullable=False),
        sa.Column("notice_table", sa.Integer(), nullable=False),
        sa.Column("notice_row", sa.Integer(), nullable=False),
        sa.Column("office", sa.String(length=16), nullable=False),
        sa.Column("office_name", sa.String(length=255), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("identifiers", JSON_T, nullable=False),
        sa.Column("rescission", sa.Text(), nullable=False),
        sa.Column("previously_rescinded_by", sa.Text(), nullable=True),
        sa.Column("superseded_by", JSON_T, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source_urls", JSON_T, nullable=False),
        sa.ForeignKeyConstraint(["registry_id"], ["rescinded_guidance_registries.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("registry_id", "guidance_id", name="uq_rescinded_entries_registry_guidance"),
    )
    op.create_table(
        "cfr_sections",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("citation", sa.String(length=64), nullable=False),
        sa.Column("title_number", sa.Integer(), nullable=False),
        sa.Column("subtitle", sa.String(length=16), nullable=True),
        sa.Column("chapter", sa.String(length=16), nullable=True),
        sa.Column("subchapter", sa.String(length=16), nullable=True),
        sa.Column("part", sa.String(length=16), nullable=False),
        sa.Column("subpart", sa.String(length=16), nullable=True),
        sa.Column("section", sa.String(length=32), nullable=False),
        sa.Column("heading", sa.Text(), nullable=False),
        sa.Column("hierarchy", JSON_T, nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column("ecfr_snapshot_date", sa.Date(), nullable=False),
        sa.Column("pending_amendments", JSON_T, nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("ingested_at", TZ, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("citation", "ecfr_snapshot_date", name="uq_cfr_sections_citation_snapshot"),
    )
    op.create_table(
        "cfr_chunks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("section_id", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", JSON_T, nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=True),
        sa.ForeignKeyConstraint(["section_id"], ["cfr_sections.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("section_id", "chunk_index", name="uq_cfr_chunks_section_index"),
    )
    op.create_table(
        "citation_scan_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=True),
        sa.Column("criterion_id", sa.String(length=100), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("evidence_document_id", sa.Integer(), nullable=True),
        sa.Column("registry_notice", sa.String(length=32), nullable=False),
        sa.Column("characters_scanned", sa.Integer(), nullable=False),
        sa.Column("pii_masked", sa.Integer(), nullable=False),
        sa.Column("flagged_count", sa.Integer(), nullable=False),
        sa.Column("flagged_guidance_ids", JSON_T, nullable=False),
        sa.Column("surviving_cfr_refs", JSON_T, nullable=False),
        sa.Column("semantic_status", sa.String(length=32), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )


def load_seed():
    """The seed file's parsed content, after checking it is byte-for-byte what this revision expects."""
    with open(SEED_PATH, "rb") as f:
        raw = f.read().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != SEED_SHA256:
        raise RuntimeError(f"0005: {SEED_PATH} has SHA-256 {digest}, expected {SEED_SHA256}. The 91 FR 79690 "
                           "seed must not change under an applied migration; add a new revision instead.")
    data = json.loads(raw.decode("utf-8"))
    if len(data["entries"]) != data["notice"]["stated_count"]:
        raise RuntimeError("0005: seed entry count does not match the notice's stated count")
    return data


def _seed(bind):
    if bind.execute(sa.text("SELECT count(*) FROM rescinded_guidance_registries")).scalar_one():
        log.info("0005: rescinded-guidance registry already seeded; leaving it as is.")
        return
    data = load_seed()
    n = data["notice"]
    from datetime import datetime, timezone
    registry_id = bind.execute(sa.text(
        "INSERT INTO rescinded_guidance_registries (notice_document_number, citation, title, publication_date, "
        "notice_url, stated_count, source_sha256, status_label, active, loaded_at) VALUES (:d, :c, :t, :p, :u, "
        ":n, :s, :l, :a, :at) RETURNING id"),
        {"d": n["document_number"], "c": n["citation"], "t": n["title"],
         "p": date.fromisoformat(n["publication_date"]), "u": n["url"], "n": n["stated_count"],
         "s": SEED_SHA256, "l": data["status_label"], "a": True,
         "at": datetime.now(timezone.utc)}).scalar_one()
    entries = sa.table(
        "rescinded_guidance_entries",
        sa.column("registry_id", sa.Integer), sa.column("guidance_id", sa.String),
        sa.column("notice_table", sa.Integer), sa.column("notice_row", sa.Integer),
        sa.column("office", sa.String), sa.column("office_name", sa.String), sa.column("title", sa.Text),
        sa.column("identifiers", JSON_T), sa.column("rescission", sa.Text),
        sa.column("previously_rescinded_by", sa.Text), sa.column("superseded_by", JSON_T),
        sa.column("reason", sa.Text), sa.column("source_urls", JSON_T))
    op.bulk_insert(entries, [
        {"registry_id": registry_id, "guidance_id": e["id"], "notice_table": e["table"], "notice_row": e["row"],
         "office": e["office"], "office_name": e["office_name"], "title": e["title"],
         "identifiers": list(e["identifiers"]), "rescission": e["rescission"],
         "previously_rescinded_by": e["previously_rescinded_by"], "superseded_by": list(e["superseded_by"]),
         "reason": e["reason"], "source_urls": list(e["source_urls"])}
        for e in data["entries"]])
    log.info("0005: seeded registry %s (%s) with %d entries.", n["document_number"], n["citation"],
             len(data["entries"]))


def upgrade():
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names()) & set(TABLES)
    if existing:
        if bind.dialect.name != "sqlite" or existing != set(TABLES):
            raise RuntimeError(f"0005: tables {sorted(existing)} already exist outside Alembic; on PostgreSQL "
                               "the schema is owned by migrations.")
        log.info("0005: SQLite tables already created by create_all; adopting them.")
    else:
        _create_tables()
    _seed(bind)
    if bind.dialect.name == "postgresql":
        for table, column, json_type in JSON_CHECKS:
            op.create_check_constraint(f"ck_{table}_{column}_{json_type}", table,
                                       f"jsonb_typeof({column}) = '{json_type}'")
        op.execute("ALTER TABLE citation_scan_logs ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE citation_scan_logs FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON citation_scan_logs FOR ALL "
                   f"USING ({SCAN_LOG_POLICY}) WITH CHECK ({SCAN_LOG_POLICY})")


def downgrade():
    for table in reversed(TABLES):
        op.drop_table(table)
