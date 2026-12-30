# app/models.py
from datetime import datetime, date, timezone
from app import db
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy.dialects.sqlite import JSON as SQLiteJSON
from sqlalchemy.dialects.postgresql import JSONB

# none_as_null: Python None is stored as SQL NULL, not the JSON literal null. The PostgreSQL CHECK
# constraints from migration 0002 (jsonb_typeof(...) = 'array' / 'object') accept SQL NULL only.
JSONType = JSONB(none_as_null=True).with_variant(SQLiteJSON(none_as_null=True), "sqlite")

class Users(db.Model, UserMixin):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    portfolios = db.relationship("Portfolio", backref="owner", lazy=True)
    application_memberships = db.relationship("ApplicationMember", backref="user", cascade="all, delete-orphan", lazy=True)
    subsection_assignments = db.relationship("SubsectionAssignment", backref="assigned_user", cascade="all, delete-orphan", lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)

class StandardPack(db.Model):
    __tablename__ = "standard_packs"

    id = db.Column(db.String(100), primary_key=True)
    accrediting_body = db.Column(db.String(100), nullable=False)
    application_type = db.Column(db.String(50), nullable=False)
    version_effective_date = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    criteria = db.relationship("Criterion", backref="standard_pack", cascade="all, delete-orphan", lazy=True)
    applications = db.relationship("Application", backref="standard_pack", lazy=True)

class Criterion(db.Model):
    __tablename__ = "criteria"

    id = db.Column(db.String(100), primary_key=True)
    standard_pack_id = db.Column(db.String(100), db.ForeignKey("standard_packs.id"), nullable=False)
    parent_id = db.Column(db.String(100), db.ForeignKey("criteria.id"), nullable=True)
    section_code = db.Column(db.String(50), nullable=False)
    section_name = db.Column(db.String(255), nullable=False)
    subsection_code = db.Column(db.String(50), nullable=True)
    subsection_name = db.Column(db.String(255), nullable=True)
    item_number = db.Column(db.String(50), nullable=False)
    question_text = db.Column(db.Text, nullable=False)
    answer_type = db.Column(db.String(50), nullable=False)
    required = db.Column(db.Boolean, default=True, nullable=False)
    table_columns = db.Column(JSONType, nullable=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)

    sub_criteria = db.relationship("Criterion", backref=db.backref("parent", remote_side=[id]), cascade="all, delete-orphan")
    responses = db.relationship("Response", backref="criterion", cascade="all, delete-orphan", lazy=True)

class Portfolio(db.Model):
    __tablename__ = "portfolios"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    owner_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    institution_name = db.Column(db.String(255), nullable=True)
    founding_year = db.Column(db.Integer, nullable=True)
    mission_statement = db.Column(db.Text, nullable=True)
    # Editable institution profile (app/grounding.py validates it; migration 0006). The three columns
    # above are kept in step with the profile's fields of the same name.
    grounding_profile = db.Column(JSONType, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    applications = db.relationship("Application", backref="portfolio", cascade="all, delete-orphan", lazy=True)

class Application(db.Model):
    __tablename__ = "applications"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    portfolio_id = db.Column(db.Integer, db.ForeignKey("portfolios.id"), nullable=False)
    standard_pack_id = db.Column(db.String(100), db.ForeignKey("standard_packs.id"), nullable=False)
    status = db.Column(db.String(50), nullable=False, default="draft")
    due_date = db.Column(db.Date, nullable=True)
    enforce_assignments = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    responses = db.relationship("Response", backref="application", cascade="all, delete-orphan", lazy=True)
    status_history = db.relationship("StatusHistory", backref="application", cascade="all, delete-orphan", lazy=True)
    members = db.relationship("ApplicationMember", backref="application", cascade="all, delete-orphan", lazy=True,
                              primaryjoin="Application.id == ApplicationMember.application_id",
                              foreign_keys="ApplicationMember.application_id")
    subsection_assignments = db.relationship("SubsectionAssignment", backref="application", cascade="all, delete-orphan", lazy=True)

    __table_args__ = (
        # Target of application_members' composite foreign key (migration 0007).
        db.UniqueConstraint("id", "portfolio_id", name="uq_applications_id_portfolio"),
    )


def _member_portfolio_id(context):
    """The application's own portfolio_id, for an ApplicationMember created without one."""
    application_id = context.get_current_parameters()["application_id"]
    return context.connection.execute(
        db.select(Application.portfolio_id).where(Application.id == application_id)).scalar()


class ApplicationMember(db.Model):
    __tablename__ = "application_members"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # The application's school, kept equal to it by the composite foreign key. The row-level security
    # policy on portfolios reads it (migration 0007).
    portfolio_id = db.Column(db.Integer, nullable=False, default=_member_portfolio_id)
    role = db.Column(db.String(50), nullable=False, default="editor")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("application_id", "user_id", name="uq_application_member"),
        db.ForeignKeyConstraint(["application_id", "portfolio_id"], ["applications.id", "applications.portfolio_id"],
                                name="fk_application_members_application_portfolio", onupdate="CASCADE"),
        db.Index("ix_application_members_user_portfolio", "user_id", "portfolio_id"),
    )

class SubsectionAssignment(db.Model):
    __tablename__ = "subsection_assignments"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id"), nullable=False)
    section_code = db.Column(db.String(50), nullable=False)
    subsection_code = db.Column(db.String(50), nullable=True)
    assigned_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("application_id", "section_code", "subsection_code", name="uq_subsection_assignment"),
    )

class Response(db.Model):
    __tablename__ = "responses"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id"), nullable=False)
    criterion_id = db.Column(db.String(100), db.ForeignKey("criteria.id"), nullable=False)
    narrative_text = db.Column(db.Text, nullable=True)
    not_applicable = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("application_id", "criterion_id", name="uq_application_criterion"),
    )

    evidence_documents = db.relationship("EvidenceDocument", backref="response", cascade="all, delete-orphan", lazy=True)
    table_rows = db.relationship("TableRowData", backref="response", cascade="all, delete-orphan", lazy=True)

class TableRowData(db.Model):
    __tablename__ = "table_row_data"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    response_id = db.Column(db.Integer, db.ForeignKey("responses.id"), nullable=False)
    row_index = db.Column(db.Integer, nullable=False, default=0)
    row_data = db.Column(JSONType, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class EvidenceDocument(db.Model):
    __tablename__ = "evidence_documents"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    response_id = db.Column(db.Integer, db.ForeignKey("responses.id"), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    gcs_path = db.Column(db.String(1024), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)
    file_size_bytes = db.Column(db.Integer, nullable=False)

class StatusHistory(db.Model):
    __tablename__ = "status_histories"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id"), nullable=False)
    previous_status = db.Column(db.String(50), nullable=True)
    new_status = db.Column(db.String(50), nullable=False)
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)
    note = db.Column(db.Text, nullable=True)


def _utcnow():
    return datetime.now(timezone.utc)


class ComplianceEvent(db.Model):
    """Statutory events pushed by Reg2Brief over Pub/Sub. message_id is the idempotency key."""
    __tablename__ = "compliance_events"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    message_id = db.Column(db.String(255), nullable=False)
    subscription = db.Column(db.String(255), nullable=True)
    publish_time = db.Column(db.DateTime(timezone=True), nullable=True)
    event_type = db.Column(db.String(100), nullable=False)
    document_number = db.Column(db.String(64), nullable=False)
    occurred_at = db.Column(db.DateTime(timezone=True), nullable=False)
    payload = db.Column(JSONType, nullable=False)
    attributes = db.Column(JSONType, nullable=True)
    received_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utcnow)

    __table_args__ = (
        db.UniqueConstraint("message_id", name="uq_compliance_events_message_id"),
    )


class InviteToken(db.Model):
    """Single-use password-setup link (app/invites.py). Only the SHA-256 of the token is stored."""
    __tablename__ = "invite_tokens"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utcnow)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    used_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        db.UniqueConstraint("token_hash", name="uq_invite_tokens_token_hash"),
    )


# ---------- 91 FR 79690 registry, Title 34 CFR index, citation scan audit (migration 0005) ----------

class RescindedGuidanceRegistry(db.Model):
    """One version of the rescinded-guidance registry: one Federal Register rescission notice."""
    __tablename__ = "rescinded_guidance_registries"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    notice_document_number = db.Column(db.String(32), nullable=False)
    citation = db.Column(db.String(64), nullable=False)
    title = db.Column(db.String(500), nullable=False)
    publication_date = db.Column(db.Date, nullable=False)
    notice_url = db.Column(db.String(500), nullable=False)
    stated_count = db.Column(db.Integer, nullable=False)
    source_sha256 = db.Column(db.String(64), nullable=False)
    status_label = db.Column(db.String(64), nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    loaded_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utcnow)

    __table_args__ = (
        db.UniqueConstraint("notice_document_number", name="uq_rescinded_registries_notice"),
    )


class RescindedGuidanceEntry(db.Model):
    __tablename__ = "rescinded_guidance_entries"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    registry_id = db.Column(db.Integer, db.ForeignKey("rescinded_guidance_registries.id", ondelete="CASCADE"),
                            nullable=False)
    guidance_id = db.Column(db.String(64), nullable=False)
    notice_table = db.Column(db.Integer, nullable=False)
    notice_row = db.Column(db.Integer, nullable=False)
    office = db.Column(db.String(16), nullable=False)
    office_name = db.Column(db.String(255), nullable=False)
    title = db.Column(db.Text, nullable=False)
    identifiers = db.Column(JSONType, nullable=False)
    rescission = db.Column(db.Text, nullable=False)
    previously_rescinded_by = db.Column(db.Text, nullable=True)
    superseded_by = db.Column(JSONType, nullable=False)
    reason = db.Column(db.Text, nullable=False)
    source_urls = db.Column(JSONType, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("registry_id", "guidance_id", name="uq_rescinded_entries_registry_guidance"),
    )


class CfrSection(db.Model):
    """One codified section (or appendix) of Title 34 CFR as of one eCFR snapshot date."""
    __tablename__ = "cfr_sections"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    citation = db.Column(db.String(64), nullable=False)          # "34 CFR § 602.22"
    title_number = db.Column(db.Integer, nullable=False)
    subtitle = db.Column(db.String(16), nullable=True)
    chapter = db.Column(db.String(16), nullable=True)
    subchapter = db.Column(db.String(16), nullable=True)         # Title 34 has none today
    part = db.Column(db.String(16), nullable=False)
    subpart = db.Column(db.String(16), nullable=True)
    section = db.Column(db.String(32), nullable=False)          # "602.22" or "Appendix A"
    heading = db.Column(db.Text, nullable=False)
    hierarchy = db.Column(JSONType, nullable=False)             # [{"level", "identifier", "label"}, ...]
    markdown = db.Column(db.Text, nullable=False)
    effective_date = db.Column(db.Date, nullable=True)          # latest substantive eCFR version <= snapshot
    ecfr_snapshot_date = db.Column(db.Date, nullable=False)
    pending_amendments = db.Column(JSONType, nullable=False)    # eCFR "Link to an amendment ..." notes
    content_sha256 = db.Column(db.String(64), nullable=False)
    ingested_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utcnow)

    __table_args__ = (
        db.UniqueConstraint("citation", "ecfr_snapshot_date", name="uq_cfr_sections_citation_snapshot"),
    )


class CfrChunk(db.Model):
    """A piece of one section (never crossing it), with its embedding."""
    __tablename__ = "cfr_chunks"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    section_id = db.Column(db.Integer, db.ForeignKey("cfr_sections.id", ondelete="CASCADE"), nullable=False)
    chunk_index = db.Column(db.Integer, nullable=False)
    text = db.Column(db.Text, nullable=False)
    embedding = db.Column(JSONType, nullable=True)
    embedding_model = db.Column(db.String(100), nullable=True)

    __table_args__ = (
        db.UniqueConstraint("section_id", "chunk_index", name="uq_cfr_chunks_section_index"),
    )


class CitationScanLog(db.Model):
    """Audit row for one scan (no narrative text is stored). Tenant-isolated by RLS on PostgreSQL."""
    __tablename__ = "citation_scan_logs"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id", ondelete="SET NULL"), nullable=True)
    criterion_id = db.Column(db.String(100), nullable=True)
    source = db.Column(db.String(16), nullable=False)            # "text" | "exhibit"
    evidence_document_id = db.Column(db.Integer, nullable=True)
    registry_notice = db.Column(db.String(32), nullable=False)
    characters_scanned = db.Column(db.Integer, nullable=False)
    pii_masked = db.Column(db.Integer, nullable=False)
    flagged_count = db.Column(db.Integer, nullable=False)
    flagged_guidance_ids = db.Column(JSONType, nullable=False)
    surviving_cfr_refs = db.Column(JSONType, nullable=False)
    semantic_status = db.Column(db.String(32), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_utcnow)
