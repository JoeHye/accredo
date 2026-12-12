"""Citation scanner API (app/services/citation_scanner.py).

POST /api/v1/compliance/scan-citations        scan one SER narrative or one uploaded exhibit
GET  /api/v1/compliance/scan-citations/logs   the signed-in tenant's own scan audit rows

Request and response bodies are Pydantic v2 models. Every scan writes one `citation_scan_logs` row
(tenant_id, application_id, criterion_id, counts, flagged guidance IDs, surviving 34 CFR refs; never
the scanned text) and one JSON audit line on the `accredo.audit` logger. If the audit row cannot be
written the scan answers 500: an unaudited scan is not returned. On PostgreSQL the log table is under
FORCE row-level security, and the list route also filters on the signed-in user.
"""
import json
import logging
import os
from datetime import datetime, timezone
from typing import List, Optional

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.models import CitationScanLog, Criterion, EvidenceDocument, Response
from app.services.citation_scanner import SurvivingAuthorityRetriever, scan
from app.services.exhibit_text import ExhibitTextError, exhibit_text
from app.services.registry import RegistryError

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("accredo.audit")

scan_bp = Blueprint("citation_scan", __name__)

MAX_TEXT_CHARS = 200_000


# ---------- schemas ----------

class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: Optional[str] = Field(default=None, min_length=1, max_length=MAX_TEXT_CHARS)
    exhibit_id: Optional[int] = Field(default=None, gt=0)
    application_id: Optional[int] = Field(default=None, gt=0)
    criterion_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    top_k: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def _one_source(self):
        if (self.text is None) == (self.exhibit_id is None):
            raise ValueError("send exactly one of text or exhibit_id")
        if self.criterion_id and self.application_id is None and self.exhibit_id is None:
            raise ValueError("criterion_id needs application_id")
        return self


class CfrHit(BaseModel):
    citation: str
    heading: str
    part: str
    subpart: Optional[str]
    score: float
    effective_date: Optional[str]
    ecfr_snapshot_date: str
    pending_amendments: List[str]
    excerpt: str


class Finding(BaseModel):
    guidance_id: str
    match_type: str
    matched_text: str
    start: int
    end: int
    title: str
    office: str
    office_name: str
    status: str
    rescission: str
    rescission_date: Optional[str]
    notice_table: int
    notice_citation: str
    notice_publication_date: str
    risk_category: Optional[str]
    rescission_rationale: str
    previously_rescinded_by: Optional[str]
    superseded_by: List[str]
    notice: str
    notice_url: str
    notice_named_authority: List[str]
    source_urls: List[str]
    surviving_cfr: List[CfrHit] = []


class Semantic(BaseModel):
    status: str
    reason: Optional[str]
    ecfr_snapshot_date: Optional[str]
    embedding_model: Optional[str]


class ScanResponse(BaseModel):
    scan_id: int
    source: str
    application_id: Optional[int]
    criterion_id: Optional[str]
    evidence_document_id: Optional[int]
    notice: dict
    characters_scanned: int
    pii_masked: dict
    flagged_count: int
    flagged_guidance_ids: List[str]
    findings: List[Finding]
    semantic: Semantic
    surviving_cfr_refs: List[str]


class ScanLogOut(BaseModel):
    id: int
    application_id: Optional[int]
    criterion_id: Optional[str]
    source: str
    evidence_document_id: Optional[int]
    registry_notice: str
    characters_scanned: int
    pii_masked: int
    flagged_count: int
    flagged_guidance_ids: List[str]
    surviving_cfr_refs: List[str]
    semantic_status: str
    created_at: str


# ---------- helpers ----------

def _error(status, code, message, **extra):
    return jsonify({"status": "error", "code": code, "error": message, **extra}), status


def _retriever():
    """The configured surviving-authority retriever, or None (reported as semantic.status=not_configured)."""
    if "CITATION_RETRIEVER" in current_app.config:      # tests inject one (or None)
        return current_app.config["CITATION_RETRIEVER"]
    if not (os.environ.get("GOOGLE_CLOUD_PROJECT") and os.environ.get("GOOGLE_CLOUD_LOCATION")):
        return None
    from app.services.embeddings import VertexEmbedder
    return SurvivingAuthorityRetriever(VertexEmbedder())


# ---------- routes ----------

@scan_bp.route("/api/v1/compliance/scan-citations", methods=["POST"])
@login_required
def scan_citations():
    from app.wizard_routes import verify_application_ownership
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error(400, "invalid_json", "Send a JSON object")
    try:
        req = ScanRequest.model_validate(body)
    except ValidationError as e:
        return _error(400, "invalid_request", "Request does not match the schema",
                      details=[{"loc": list(err["loc"]), "msg": err["msg"]} for err in e.errors()])

    application_id, criterion_id, evidence_id, source = req.application_id, req.criterion_id, None, "text"
    try:
        if req.exhibit_id is not None:
            source, evidence_id = "exhibit", req.exhibit_id
            evidence = db.session.get(EvidenceDocument, req.exhibit_id)
            response = db.session.get(Response, evidence.response_id) if evidence else None
            if evidence is None or response is None:
                return _error(404, "exhibit_not_found", "Exhibit not found")
            if application_id is not None and application_id != response.application_id:
                return _error(400, "exhibit_application_mismatch", "The exhibit belongs to another application")
            application_id = response.application_id
            criterion_id = criterion_id or response.criterion_id
        if application_id is not None:
            _, err_resp, err_code = verify_application_ownership(application_id)
            if err_resp:
                return err_resp, err_code
        if criterion_id is not None and db.session.get(Criterion, criterion_id) is None:
            return _error(404, "criterion_not_found", "Criterion not found")
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error preparing a citation scan: {e}", exc_info=True)
        return _error(500, "database_error", "Could not load the scan target")

    if source == "exhibit":
        try:
            text = exhibit_text(evidence)
        except ExhibitTextError as e:
            logger.warning(f"Exhibit {evidence_id} not scannable ({e.code})")
            return _error(e.status, e.code, e.message)
    else:
        text = req.text

    try:
        out = scan(text, retriever=_retriever(), top_k=req.top_k)
    except RegistryError as e:
        logger.error(f"Citation scan unavailable: {e}")
        return _error(503, "registry_unavailable", "The rescinded-guidance registry is not loaded")
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error during a citation scan: {e}", exc_info=True)
        return _error(500, "database_error", "The scan could not read its reference data")

    now = datetime.now(timezone.utc)
    log_row = CitationScanLog(
        tenant_id=current_user.id, application_id=application_id, criterion_id=criterion_id, source=source,
        evidence_document_id=evidence_id, registry_notice=out.notice["document_number"],
        characters_scanned=out.characters_scanned, pii_masked=sum(out.pii_masked.values()),
        flagged_count=len(out.findings), flagged_guidance_ids=out.flagged_ids,
        surviving_cfr_refs=out.surviving_cfr_refs, semantic_status=out.semantic.status, created_at=now)
    try:
        db.session.add(log_row)
        db.session.commit()
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Citation scan audit row could not be written: {e}", exc_info=True)
        return _error(500, "audit_write_failed", "The scan could not be recorded, so its result is withheld")

    audit_logger.info(json.dumps({
        "event": "citation_scan", "scan_id": log_row.id, "tenant_id": current_user.id,
        "application_id": application_id, "criterion_id": criterion_id, "source": source,
        "evidence_document_id": evidence_id, "registry_notice": out.notice["document_number"],
        "flagged_count": len(out.findings), "flagged_guidance_ids": out.flagged_ids,
        "surviving_cfr_refs": out.surviving_cfr_refs, "semantic_status": out.semantic.status,
        "pii_masked": out.pii_masked, "timestamp": now.isoformat()}, sort_keys=True))

    findings = [dict(f, surviving_cfr=out.semantic.hits.get(f["guidance_id"], [])) for f in out.findings]
    body = ScanResponse(
        scan_id=log_row.id, source=source, application_id=application_id, criterion_id=criterion_id,
        evidence_document_id=evidence_id, notice=out.notice, characters_scanned=out.characters_scanned,
        pii_masked=out.pii_masked, flagged_count=len(out.findings), flagged_guidance_ids=out.flagged_ids,
        findings=findings,
        semantic=Semantic(status=out.semantic.status, reason=out.semantic.reason,
                          ecfr_snapshot_date=out.semantic.ecfr_snapshot_date,
                          embedding_model=out.semantic.embedding_model),
        surviving_cfr_refs=out.surviving_cfr_refs)
    return jsonify(body.model_dump(mode="json")), 200


@scan_bp.route("/api/v1/compliance/scan-citations/logs", methods=["GET"])
@login_required
def scan_logs():
    try:
        limit = min(max(int(request.args.get("limit", 50)), 1), 200)
    except ValueError:
        return _error(400, "invalid_limit", "limit must be an integer")
    try:
        rows = (CitationScanLog.query.filter(CitationScanLog.tenant_id == current_user.id)
                .order_by(CitationScanLog.id.desc()).limit(limit).all())
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error listing citation scan logs: {e}", exc_info=True)
        return _error(500, "database_error", "Could not load scan logs")
    items = [ScanLogOut(
        id=r.id, application_id=r.application_id, criterion_id=r.criterion_id, source=r.source,
        evidence_document_id=r.evidence_document_id, registry_notice=r.registry_notice,
        characters_scanned=r.characters_scanned, pii_masked=r.pii_masked, flagged_count=r.flagged_count,
        flagged_guidance_ids=list(r.flagged_guidance_ids), surviving_cfr_refs=list(r.surviving_cfr_refs),
        semantic_status=r.semantic_status,
        created_at=(r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)).isoformat(),
    ).model_dump(mode="json") for r in rows]
    return jsonify({"items": items}), 200
