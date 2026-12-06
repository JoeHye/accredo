"""Dead-citation checks against the Department of Education rescission notice (91 FR 79690).

POST /api/v1/compliance/citations/check          {"text": "..."} -> findings for one piece of text
                                                  (a user question, pasted SER or catalog text)
GET  /api/applications/<id>/citation-check       every saved narrative of an application (SER)

Both require a signed-in user; the application route uses the same owner/member check as the
wizard. Findings are advisory: nothing is blocked or rewritten.
"""
import logging

from flask import Blueprint, jsonify, request
from flask_login import login_required
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.guidance import ANCHORS, NOTICE, check_citations
from app.models import Criterion, Response

logger = logging.getLogger(__name__)

citation_bp = Blueprint("citations", __name__)

MAX_TEXT_CHARS = 200_000


def _notice():
    return {"citation": NOTICE["citation"], "document_number": NOTICE["document_number"],
            "publication_date": NOTICE["publication_date"], "url": NOTICE["url"],
            "documents_rescinded": NOTICE["stated_count"]}


@citation_bp.route("/api/v1/compliance/citations/check", methods=["POST"])
@login_required
def check_text():
    body = request.get_json(silent=True)
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip():
        return jsonify({"status": "error", "code": "invalid_text", "error": "Send JSON {\"text\": \"...\"}"}), 400
    if len(text) > MAX_TEXT_CHARS:
        return jsonify({"status": "error", "code": "text_too_long",
                        "error": f"Text is limited to {MAX_TEXT_CHARS} characters"}), 400
    result = check_citations(text)
    logger.info(f"Citation check: {len(result['rescinded'])} rescinded, {len(result['anchors'])} anchored citation(s)")
    return jsonify({"notice": _notice(), **result,
                    "accsc_anchor": ANCHORS["ACCSC Standards of Accreditation"]}), 200


@citation_bp.route("/api/applications/<int:application_id>/citation-check", methods=["GET"])
@login_required
def check_application(application_id):
    from app.wizard_routes import verify_application_ownership
    app_record, err_resp, err_code = verify_application_ownership(application_id)
    if err_resp:
        return err_resp, err_code
    try:
        rows = (db.session.query(Response, Criterion)
                .join(Criterion, Criterion.id == Response.criterion_id)
                .filter(Response.application_id == application_id)
                .filter(Response.narrative_text.isnot(None))
                .order_by(Criterion.sort_order)
                .all())
    except SQLAlchemyError as e:
        logger.error(f"Database error during citation check for application {application_id}: {e}", exc_info=True)
        return jsonify({"status": "error", "code": "database_error", "error": "Could not load narratives"}), 500
    items = []
    for response, criterion in rows:
        if not response.narrative_text.strip():
            continue
        result = check_citations(response.narrative_text)
        if result["rescinded"] or result["anchors"]:
            items.append({"criterion_id": criterion.id, "item_number": criterion.item_number,
                          "section_code": criterion.section_code, "subsection_code": criterion.subsection_code,
                          **result})
    return jsonify({"application_id": application_id, "notice": _notice(),
                    "narratives_checked": sum(1 for r, _ in rows if r.narrative_text.strip()),
                    "dead_citations": sum(len(i["rescinded"]) for i in items),
                    "items": items}), 200
