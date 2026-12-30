# app/wizard_routes.py
import os
import glob
import logging
import difflib
import json
from datetime import datetime
from flask import Blueprint, jsonify, request, render_template, send_file
from flask_login import login_required, current_user
from sqlalchemy.exc import SQLAlchemyError
from app import db
from app.models import Application, StandardPack, Criterion, Response, EvidenceDocument, Portfolio, TableRowData, ApplicationMember, Users, SubsectionAssignment
from app.report_generator import generate_report

import httpx
from google import genai
from app.guidance import check_citations
from app.services import draft_context
from app.services import application_cleanup, retry
from pydantic import ValidationError
from google.genai import errors as genai_errors
from google.genai import types as genai_types

logger = logging.getLogger(__name__)

wizard_bp = Blueprint("wizard", __name__, template_folder="templates", static_folder="static")

GEMINI_MODEL_NAME = "gemini-2.5-flash"
DRAFT_MAX_OUTPUT_TOKENS = 8000
DRAFT_REQUEST_TIMEOUT_MS = 120000

SECTION_TONE_GUIDANCE = {
    "I": "Emphasize policy, process, and organizational structure.",
    "II": "Emphasize curriculum design, learning objectives, and educational rationale.",
    "III": "Emphasize faculty qualifications, credentials, and oversight processes.",
    "IV": "Emphasize transparency, accuracy, and ethical practice in recruitment/advertising.",
    "V": "Emphasize fairness, consistency, and documentation in admissions decisions.",
    "VI": "Emphasize student support, accessibility, and responsiveness of services.",
    "VII": "Emphasize measurable outcomes, tracking, and evidence-based assessment.",
}

def get_report_output_dir():
    report_dir = os.environ.get("REPORT_OUTPUT_DIR")
    if not report_dir:
        base_dir = os.path.abspath(os.path.dirname(__file__))
        report_dir = os.path.join(base_dir, "..", "instance", "reports")
    else:
        report_dir = os.path.abspath(report_dir)
    return report_dir

def verify_application_ownership(application_id):
    try:
        app_record = db.session.get(Application, application_id)
        if not app_record:
            return None, jsonify({"error": "Application not found"}), 404
        is_owner = app_record.portfolio and app_record.portfolio.owner_user_id == current_user.id
        is_member = ApplicationMember.query.filter_by(
            application_id=application_id, user_id=current_user.id
        ).first() is not None
        if not is_owner and not is_member:
            return None, jsonify({"error": "Forbidden", "message": "You do not have access to this application"}), 403
        return app_record, None, None
    except Exception as e:
        logger.error(f"Error verifying application ownership for app {application_id}: {str(e)}", exc_info=True)
        return None, jsonify({"error": "Internal server error"}), 500

def check_edit_permission(application_id, section_code, subsection_code):
    # Call AFTER verify_application_ownership already succeeded.
    # Returns (True, None, None) if editing is allowed, or 
    # (False, error_response, status_code) if blocked.
    app_record = db.session.get(Application, application_id)
    if not app_record.enforce_assignments:
        return True, None, None
    if app_record.portfolio.owner_user_id == current_user.id:
        return True, None, None  # owner can always edit regardless of assignment
    assignment = SubsectionAssignment.query.filter_by(
        application_id=application_id, section_code=section_code, subsection_code=subsection_code
    ).first()
    if not assignment:
        return True, None, None  # unassigned subsections stay open to anyone with access
    if assignment.assigned_user_id != current_user.id:
        return False, jsonify({"error": "Forbidden", "message": "This section is assigned to another team member"}), 403
    return True, None, None

TABLE_MAX_ROWS = 500
TABLE_MAX_CELL_CHARS = 2000


def normalize_table_columns(raw):
    """Criterion.table_columns as [{"key", "label", "required"}].

    Accepts a list of strings, a list of {"key", "label", "required"} objects (label defaults to key and
    vice versa), or either form JSON-encoded as a string. Anything malformed yields [] (logged), so a bad
    pack value shows "no columns configured" instead of raising.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            logger.error(f"table_columns is a string that is not valid JSON: {raw[:100]!r}")
            return []
    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.error(f"table_columns must be a list, got {type(raw).__name__}")
        return []
    columns, seen = [], set()
    for i, col in enumerate(raw):
        if isinstance(col, str):
            key, label, required = col, col, False
        elif isinstance(col, dict):
            key = col.get("key") or col.get("label")
            label = col.get("label") or key
            required = col.get("required") is True
        else:
            key = None
        if not isinstance(key, str) or not key.strip() or not isinstance(label, str):
            logger.error(f"table_columns entry {i} is malformed: {col!r}")
            return []
        if key in seen:
            logger.error(f"table_columns has duplicate key {key!r}")
            return []
        seen.add(key)
        columns.append({"key": key, "label": label, "required": required})
    return columns


def _cell_has_text(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and bool(value.strip())


def table_row_has_data(row_data, columns=None):
    """True if at least one cell has non-blank text. With columns, only those columns' keys count."""
    if not isinstance(row_data, dict):
        return False
    keys = [c["key"] for c in columns] if columns is not None else list(row_data)
    return any(_cell_has_text(row_data.get(k)) for k in keys)


def is_table_response_complete(criterion, table_data):
    """Completion rule for table_rows answers (shared by every completion aggregator and the save route).

    table_data is a list of row dicts keyed by column key. Complete only if at least one row is valid:
    when columns are marked required, every required column has non-blank text; otherwise at least one
    defined column does. Keys that are not defined columns, blank or whitespace cells, and non-dict rows
    are ignored. A criterion with no usable columns is never complete.
    """
    if not isinstance(table_data, list) or not table_data:
        return False
    columns = normalize_table_columns(criterion.table_columns)
    if not columns:
        return False
    required = [c for c in columns if c["required"]]
    for row in table_data:
        if not isinstance(row, dict):
            continue
        if required:
            if all(_cell_has_text(row.get(c["key"])) for c in required):
                return True
        elif table_row_has_data(row, columns):
            return True
    return False


def table_has_data(response_id, criterion):
    """Stored rows for a response, checked with is_table_response_complete."""
    rows = TableRowData.query.filter_by(response_id=response_id).order_by(TableRowData.row_index).all()
    return is_table_response_complete(criterion, [r.row_data for r in rows])


def calculate_completeness(application_id):
    app_record = db.session.get(Application, application_id)
    if not app_record:
        raise ValueError("Application not found")

    pack_id = app_record.standard_pack_id
    all_criteria = Criterion.query.filter_by(standard_pack_id=pack_id).order_by(Criterion.sort_order, Criterion.id).all()
    responses = Response.query.filter_by(application_id=application_id).all()
    response_map = {r.criterion_id: r for r in responses}

    subsections_map = {}
    for c in all_criteria:
        key = (c.section_code, c.subsection_code)
        if key not in subsections_map:
            subsections_map[key] = []
        subsections_map[key].append(c)

    subsection_na_map = {}
    for key, crits in subsections_map.items():
        all_na = True if crits else False
        for c in crits:
            resp = response_map.get(c.id)
            if not resp or not resp.not_applicable:
                all_na = False
                break
        subsection_na_map[key] = all_na

    total_required = len(all_criteria)
    completed = 0
    incomplete_criteria = []

    for c in all_criteria:
        sub_key = (c.section_code, c.subsection_code)
        is_sub_na = subsection_na_map.get(sub_key, False)
        resp = response_map.get(c.id)

        has_narrative = resp and resp.narrative_text and resp.narrative_text.strip() != ""
        criterion_na = resp and resp.not_applicable

        has_exhibit = False
        if c.answer_type == "exhibit" and resp:
            exhibit_count = EvidenceDocument.query.filter_by(response_id=resp.id).count()
            has_exhibit = exhibit_count > 0

        has_table_rows = False
        if c.answer_type == "table_rows" and resp:
            has_table_rows = table_has_data(resp.id, c)

        is_complete = has_narrative or is_sub_na or criterion_na or has_exhibit or has_table_rows

        if is_complete:
            completed += 1
        else:
            incomplete_criteria.append({
                "criterion_id": c.id,
                "section_code": c.section_code,
                "section_name": c.section_name,
                "subsection_code": c.subsection_code,
                "subsection_name": c.subsection_name,
                "item_number": c.item_number,
                "answer_type": c.answer_type,
                "required": bool(c.required),
                "question_text": c.question_text
            })

    percentage = round((completed / total_required * 100), 1) if total_required > 0 else 100.0

    return {
        "total_required": total_required,
        "completed": completed,
        "percentage": percentage,
        "incomplete_criteria": incomplete_criteria
    }

@wizard_bp.route("/wizard", methods=["GET"])
@login_required
def wizard_page():
    return render_template("wizard.html")

@wizard_bp.route("/api/standard-packs", methods=["GET"])
@login_required
def list_standard_packs():
    """The loaded accreditation standards, for the onboarding card's Initial / Renewal choice."""
    try:
        packs = StandardPack.query.order_by(StandardPack.accrediting_body, StandardPack.application_type).all()
    except SQLAlchemyError as e:
        logger.error(f"Database error listing standard packs: {e}", exc_info=True)
        return jsonify({"error": "Database error listing standard packs"}), 500
    return jsonify([{"id": p.id, "accrediting_body": p.accrediting_body, "application_type": p.application_type,
                     "version_effective_date": p.version_effective_date.isoformat()} for p in packs]), 200


@wizard_bp.route("/api/applications", methods=["GET"])
@login_required
def get_user_applications():
    try:
        portfolios = Portfolio.query.filter_by(owner_user_id=current_user.id).all()
        portfolio_ids = [p.id for p in portfolios]
        
        owned_apps = Application.query.filter(Application.portfolio_id.in_(portfolio_ids)).all() if portfolio_ids else []
        
        member_rows = ApplicationMember.query.filter_by(user_id=current_user.id).all()
        member_app_ids = [m.application_id for m in member_rows]
        member_apps = Application.query.filter(Application.id.in_(member_app_ids)).all() if member_app_ids else []

        seen_ids = set()
        combined_apps = []
        for app in owned_apps + member_apps:
            if app.id not in seen_ids:
                seen_ids.add(app.id)
                combined_apps.append(app)
        # Newest first, id as the tiebreak: the wizard opens apps[0], so the order must be fixed.
        combined_apps.sort(key=lambda a: (a.created_at or datetime.min, a.id), reverse=True)

        result = [{
            "id": app.id,
            "portfolio_id": app.portfolio_id,
            "standard_pack_id": app.standard_pack_id,
            "status": app.status,
            "due_date": app.due_date.isoformat() if app.due_date else None,
            "institution_name": app.portfolio.institution_name if app.portfolio else None,
            "founding_year": app.portfolio.founding_year if app.portfolio else None,
            "mission_statement": app.portfolio.mission_statement if app.portfolio else None,
            "enforce_assignments": bool(app.enforce_assignments),
            "is_owner": bool(app.portfolio and app.portfolio.owner_user_id == current_user.id),
            "created_at": app.created_at.isoformat(),
            "updated_at": app.updated_at.isoformat() if app.updated_at else None
        } for app in combined_apps]
        return jsonify(result), 200
    except Exception as e:
        logger.error(f"Error fetching user applications for user {current_user.id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error"}), 500


def _owned_application(application_id):
    """(application, None) for the portfolio owner, else (None, (json, status)). Members are refused."""
    app_record = db.session.get(Application, application_id)
    if not app_record:
        return None, (jsonify({"error": "application_not_found", "message": "Application not found."}), 404)
    if not app_record.portfolio or app_record.portfolio.owner_user_id != current_user.id:
        return None, (jsonify({"error": "forbidden",
                               "message": "Only the application owner may delete this application."}), 403)
    return app_record, None


def _confirmed_id(value):
    """The confirm_application_id from the request body as an int, or None (bools and junk refused)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


DELETE_ERROR_MESSAGES = {
    "exhibit_path_outside_application": "This application has an attachment stored outside its own folder, "
                                        "so nothing was deleted. Please contact support.",
    "storage_unavailable": "File storage is temporarily unavailable, so nothing was deleted. "
                           "Please try again in a minute.",
    "application_not_found": "Application not found.",
}


@wizard_bp.route("/api/applications/<int:application_id>/delete-preview", methods=["GET"])
@login_required
def application_delete_preview(application_id):
    """What deleting this application would remove (owner only)."""
    try:
        app_record, err = _owned_application(application_id)
        if err:
            return err
        responses = Response.query.filter_by(application_id=application_id).all()
        response_ids = [r.id for r in responses]
        exhibits = (EvidenceDocument.query.filter(EvidenceDocument.response_id.in_(response_ids)).count()
                    if response_ids else 0)
        table_rows = (TableRowData.query.filter(TableRowData.response_id.in_(response_ids)).count()
                      if response_ids else 0)
        return jsonify({
            "application_id": application_id,
            "status": app_record.status,
            "created_at": app_record.created_at.isoformat() if app_record.created_at else None,
            "responses": len(responses),
            "answered": sum(1 for r in responses if r.narrative_text and r.narrative_text.strip()),
            "exhibits": exhibits,
            "table_rows": table_rows,
            "members": ApplicationMember.query.filter_by(application_id=application_id).count(),
            "assignments": SubsectionAssignment.query.filter_by(application_id=application_id).count(),
        }), 200
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error previewing delete of application {application_id}: {e}", exc_info=True)
        return jsonify({"error": "database_error", "message": "The application could not be read. Please try again."}), 500


@wizard_bp.route("/api/applications/<int:application_id>", methods=["DELETE"])
@login_required
def delete_application(application_id):
    """Delete one application, its answers, exhibits (rows and stored files) and team rows. Owner only.

    The body must repeat the id: {"confirm_application_id": <id>}. The portfolio (institution
    profile) is kept. Error answers never include storage paths or bucket names.
    """
    # exhibit_routes imports this module, so its storage helpers are imported here, not at the top.
    from app.exhibit_routes import StorageError, _gcs_bucket_name, delete_file_storage
    data = request.get_json(silent=True) or {}
    try:
        _app_record, err = _owned_application(application_id)
        if err:
            return err
        if _confirmed_id(data.get("confirm_application_id")) != application_id:
            return jsonify({"error": "confirmation_mismatch",
                            "message": "Type the application ID to confirm the delete."}), 400
        bucket = _gcs_bucket_name()
        result = application_cleanup.delete_application(
            db.session, application_id, delete_fn=delete_file_storage,
            list_fn=application_cleanup.list_gcs_exhibits, delays_fn=retry.delays, sleep_fn=retry.sleep,
            bucket=bucket)
        db.session.commit()
    except application_cleanup.CleanupAborted as e:
        db.session.rollback()
        logger.error(f"Delete of application {application_id} by user {current_user.id} aborted [{e.code}]: {e}")
        message = DELETE_ERROR_MESSAGES.get(e.code, "The application could not be deleted. Please try again.")
        return jsonify({"error": e.code, "message": message}), e.status
    except StorageError as e:
        db.session.rollback()
        return jsonify({"error": e.code, "message": e.message}), e.status
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error deleting application {application_id}: {type(e).__name__}", exc_info=True)
        return jsonify({"error": "database_error",
                        "message": "The application could not be deleted. Nothing was removed. Please try again."}), 500

    logger.info(f"Application {application_id} deleted by user {current_user.id}",
                extra={"event": "application_deleted", "fields": {
                    "user_id": current_user.id, "application_id": application_id, **{
                        k: result[k] for k in ("exhibit_files_deleted", "orphan_files_swept",
                                               "citation_scan_logs_detached")},
                    "rows_deleted": result["rows_deleted"]}})
    return jsonify({"deleted_application_id": application_id, **result}), 200


def _mark_subsection_not_applicable(application_id, section_code, subsection_code, not_applicable_val=True):
    app_record = db.session.get(Application, application_id)
    if not app_record:
        raise ValueError("Application not found")
    pack_id = app_record.standard_pack_id

    all_crit_ids = []
    def gather_ids(c):
        all_crit_ids.append(c.id)
        for sc in c.sub_criteria:
            gather_ids(sc)

    top_criteria = Criterion.query.filter_by(
        standard_pack_id=pack_id,
        section_code=section_code,
        subsection_code=subsection_code,
        parent_id=None
    ).all()

    if not top_criteria:
        raise ValueError("No criteria found for this subsection")

    for c in top_criteria:
        gather_ids(c)

    now = datetime.utcnow()
    responses = Response.query.filter_by(application_id=application_id).all()
    resp_map = {r.criterion_id: r for r in responses}

    for cid in all_crit_ids:
        resp = resp_map.get(cid)
        if resp:
            resp.not_applicable = not_applicable_val
            resp.updated_at = now
        else:
            new_resp = Response(
                application_id=application_id,
                criterion_id=cid,
                narrative_text="",
                not_applicable=not_applicable_val,
                created_at=now,
                updated_at=now
            )
            db.session.add(new_resp)


# A portfolio is one school. A user can own several; every application of a school shares its profile.
SCHOOL_PROFILE_FIELDS = ("institution_name", "founding_year", "mission_statement")


def _has_saved_profile(portfolio):
    """True once a school has any profile data; from then on only the Institution Profile screen edits it."""
    return bool(portfolio.institution_name or portfolio.founding_year is not None
                or portfolio.mission_statement or portfolio.grounding_profile)


def _school_json(portfolio, application_count):
    return {"id": portfolio.id, "institution_name": portfolio.institution_name, "name": portfolio.name,
            "has_profile": _has_saved_profile(portfolio), "application_count": application_count}


def _owned_schools():
    """[(portfolio, number of applications)] for the signed-in user, oldest first."""
    portfolios = Portfolio.query.filter_by(owner_user_id=current_user.id).order_by(Portfolio.id).all()
    return [(p, Application.query.filter_by(portfolio_id=p.id).count()) for p in portfolios]


def _choose_school(data):
    """(portfolio or None for a new school, None), else (None, (json, status)).

    {"portfolio_id": <id>} uses a school the user owns; {"new_school": true} adds one. With neither, the
    only automatic choices are the user's first school and a single school that is still blank. Anything
    else is refused with the list: guessing would file one school's report under another's profile.
    """
    portfolio_id, new_school = data.get("portfolio_id"), data.get("new_school", False)
    if not isinstance(new_school, bool) or (portfolio_id is not None and (
            new_school or isinstance(portfolio_id, bool) or not isinstance(portfolio_id, int))):
        return None, (jsonify({"error": "invalid_school_choice",
                               "details": "Send either portfolio_id (a number) or new_school: true."}), 400)
    if new_school:
        return None, None
    if portfolio_id is not None:
        # The same answer whether the school does not exist or belongs to someone else.
        portfolio = Portfolio.query.filter_by(id=portfolio_id, owner_user_id=current_user.id).first()
        if not portfolio:
            return None, (jsonify({"error": "school_not_found", "details": "You do not have a school with that id."}), 404)
        return portfolio, None
    schools = _owned_schools()
    if not schools:
        return None, None
    if len(schools) == 1 and schools[0][1] == 0 and not _has_saved_profile(schools[0][0]):
        return schools[0][0], None
    return None, (jsonify({"error": "school_choice_required",
                           "details": "Choose one of your schools, or add a new one.",
                           "available_schools": [_school_json(p, n) for p, n in schools]}), 409)


@wizard_bp.route("/api/schools", methods=["GET"])
@login_required
def list_schools():
    """The schools the signed-in user owns, including any without an application."""
    try:
        return jsonify([_school_json(p, n) for p, n in _owned_schools()]), 200
    except SQLAlchemyError as e:
        logger.error(f"Database error listing schools for user {current_user.id}: {e}", exc_info=True)
        return jsonify({"error": "Database error listing schools"}), 500


@wizard_bp.route("/api/applications", methods=["POST"])
@login_required
def create_application():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or not isinstance(data.get("onboarding") or {}, dict):
        return jsonify({"error": "invalid_json", "details": "Send the application as a JSON object."}), 400
    requested_pack_id = data.get("standard_pack_id")
    portfolio_name = data.get("name")
    onboarding_data = data.get("onboarding")

    try:
        if requested_pack_id:
            pack = db.session.get(StandardPack, requested_pack_id)
            if not pack:
                return jsonify({
                    "error": "StandardPack not found",
                    "details": f"No StandardPack exists with id '{requested_pack_id}'."
                }), 400
        else:
            all_packs = StandardPack.query.all()
            if len(all_packs) == 0:
                return jsonify({
                    "error": "No StandardPack available",
                    "details": "No accreditation standard has been loaded into the system yet."
                }), 400
            elif len(all_packs) > 1:
                return jsonify({
                    "error": "standard_pack_id is required",
                    "details": "Multiple StandardPacks exist; specify which one to use.",
                    "available_standard_packs": [
                        {"id": p.id, "accrediting_body": p.accrediting_body, "application_type": p.application_type}
                        for p in all_packs
                    ]
                }), 400
            pack = all_packs[0]

        portfolio, refusal = _choose_school(data)
        if refusal:
            return refusal
        profile_fields = {k: v for k in SCHOOL_PROFILE_FIELDS
                          if (v := (onboarding_data or {}).get(k)) not in (None, "")}
        if portfolio and profile_fields and _has_saved_profile(portfolio):
            return jsonify({"error": "school_profile_exists",
                            "details": "This school already has a profile. Edit it under Institution Profile."}), 409
        if not portfolio:
            portfolio = Portfolio(
                owner_user_id=current_user.id,
                name=portfolio_name or profile_fields.get("institution_name") or f"{current_user.email}'s Portfolio"
            )
            db.session.add(portfolio)
            db.session.flush()
            logger.info(f"Created new Portfolio {portfolio.id} for user {current_user.id}")

        for field, value in profile_fields.items():
            setattr(portfolio, field, value)

        new_application = Application(
            portfolio_id=portfolio.id,
            standard_pack_id=pack.id,
            status="draft"
        )
        db.session.add(new_application)
        db.session.commit()
        logger.info(f"Created new Application {new_application.id} for user {current_user.id} against StandardPack {pack.id}")

        if onboarding_data:
            distance_ed = onboarding_data.get("offers_distance_education")
            if distance_ed is False:
                for sec, sub in [("IX", "A"), ("IX", "B"), ("IX", "C"), ("IX", "D"), ("IX", "E"), ("IX", "F"), ("IX", "G"), ("IX", "H")]:
                    try:
                        _mark_subsection_not_applicable(new_application.id, sec, sub, True)
                        db.session.commit()
                    except Exception as sub_err:
                        db.session.rollback()
                        logger.error(f"Failed to mark subsection {sec}/{sub} N/A during onboarding: {str(sub_err)}", exc_info=True)

            offers_esl = onboarding_data.get("offers_esl")
            if offers_esl is False:
                try:
                    _mark_subsection_not_applicable(new_application.id, "V", "E", True)
                    db.session.commit()
                except Exception as sub_err:
                    db.session.rollback()
                    logger.error(f"Failed to mark subsection V/E N/A during onboarding: {str(sub_err)}", exc_info=True)

            offers_grad = onboarding_data.get("offers_graduate_degrees")
            if offers_grad is False:
                try:
                    _mark_subsection_not_applicable(new_application.id, "V", "D", True)
                    db.session.commit()
                except Exception as sub_err:
                    db.session.rollback()
                    logger.error(f"Failed to mark subsection V/D N/A during onboarding: {str(sub_err)}", exc_info=True)

        return jsonify({
            "id": new_application.id,
            "portfolio_id": new_application.portfolio_id,
            "standard_pack_id": new_application.standard_pack_id,
            "status": new_application.status,
            "due_date": new_application.due_date.isoformat() if new_application.due_date else None,
            "institution_name": new_application.portfolio.institution_name if new_application.portfolio else None,
            "founding_year": new_application.portfolio.founding_year if new_application.portfolio else None,
            "mission_statement": new_application.portfolio.mission_statement if new_application.portfolio else None,
            "created_at": new_application.created_at.isoformat(),
            "updated_at": new_application.updated_at.isoformat() if new_application.updated_at else None
        }), 201

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error creating application for user {current_user.id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error creating application", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error creating application for user {current_user.id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500

@wizard_bp.route("/api/applications/<int:application_id>/due-date", methods=["PUT"])
@login_required
def update_application_due_date(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        data = request.get_json(silent=True) or {}
        date_val = data.get("due_date")

        parsed_date = None
        if date_val:
            try:
                parsed_date = datetime.strptime(date_val, "%Y-%m-%d").date()
            except ValueError:
                return jsonify({
                    "error": "Bad Request",
                    "message": "Invalid date format, expected YYYY-MM-DD"
                }), 400

        app_record.due_date = parsed_date
        app_record.updated_at = datetime.utcnow()
        db.session.commit()
        logger.info(f"Updated due_date for application {application_id} to {parsed_date}")

        return jsonify({
            "application_id": application_id,
            "due_date": app_record.due_date.isoformat() if app_record.due_date else None
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error updating due date for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error updating due date", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error updating due date for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500

@wizard_bp.route("/api/applications/<int:application_id>/subsections", methods=["GET"])
@login_required
def get_subsections(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        pack = db.session.get(StandardPack, app_record.standard_pack_id)
        if not pack:
            return jsonify({"error": "StandardPack not found for application"}), 404

        criteria = Criterion.query.filter_by(standard_pack_id=pack.id).all()

        subsections_map = {}
        for c in criteria:
            key = (c.section_code, c.section_name, c.subsection_code, c.subsection_name)
            if key not in subsections_map:
                subsections_map[key] = []
            subsections_map[key].append(c)

        responses = Response.query.filter_by(application_id=application_id).all()
        response_map = {r.criterion_id: r for r in responses}

        result = []
        for (sec_code, sec_name, sub_code, sub_name), crits in subsections_map.items():
            answered_count = 0
            all_not_applicable = True if len(crits) > 0 else False

            for c in crits:
                resp = response_map.get(c.id)
                is_na = resp and resp.not_applicable if resp else False
                if not is_na:
                    all_not_applicable = False

                has_narrative = resp and resp.narrative_text and resp.narrative_text.strip() != ""
                has_exhibit = False
                if c.answer_type == "exhibit" and resp:
                    has_exhibit = EvidenceDocument.query.filter_by(response_id=resp.id).count() > 0

                has_table_rows = False
                if c.answer_type == "table_rows" and resp:
                    has_table_rows = table_has_data(resp.id, c)

                if has_narrative or is_na or has_exhibit or has_table_rows:
                    answered_count += 1

            result.append({
                "section_code": sec_code,
                "section_name": sec_name,
                "subsection_code": sub_code,
                "subsection_name": sub_name,
                "criterion_count": len(crits),
                "answered_count": answered_count,
                "is_not_applicable": all_not_applicable if crits else False
            })

        return jsonify(result), 200

    except Exception as e:
        logger.error(f"Error fetching subsections for application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/subsections/<section_code>/<subsection_code>", methods=["GET"])
@login_required
def get_subsection_criteria(application_id, section_code, subsection_code):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        pack_id = app_record.standard_pack_id

        criteria = Criterion.query.filter_by(
            standard_pack_id=pack_id,
            section_code=section_code,
            subsection_code=subsection_code,
            parent_id=None
        ).order_by(Criterion.sort_order).all()

        responses = Response.query.filter_by(application_id=application_id).all()
        response_map = {r.criterion_id: r for r in responses}

        def serialize_criterion(c):
            resp = response_map.get(c.id)
            sub_crits = Criterion.query.filter_by(parent_id=c.id).order_by(Criterion.sort_order).all()
            return {
                "id": c.id,
                "section_code": c.section_code,
                "section_name": c.section_name,
                "subsection_code": c.subsection_code,
                "subsection_name": c.subsection_name,
                "item_number": c.item_number,
                "question_text": c.question_text,
                "answer_type": c.answer_type,
                "required": c.required,
                "table_columns": c.table_columns,
                "sort_order": c.sort_order,
                "response": {
                    "narrative_text": resp.narrative_text if resp else "",
                    "not_applicable": resp.not_applicable if resp else False,
                    "updated_at": resp.updated_at.isoformat() if resp and resp.updated_at else None
                },
                "sub_criteria": [serialize_criterion(sc) for sc in sub_crits]
            }

        serialized = [serialize_criterion(c) for c in criteria]

        subsection_not_applicable = False
        if criteria:
            all_na = True
            for c in criteria:
                resp = response_map.get(c.id)
                if not resp or not resp.not_applicable:
                    all_na = False
                    break
            subsection_not_applicable = all_na

        return jsonify({
            "section_code": section_code,
            "subsection_code": subsection_code,
            "is_not_applicable": subsection_not_applicable,
            "criteria": serialized
        }), 200

    except Exception as e:
        logger.error(f"Error fetching subsection criteria for app {application_id}, sec {section_code}, sub {subsection_code}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/responses/<criterion_id>", methods=["PUT"])
@login_required
def upsert_response(application_id, criterion_id):
    data = request.get_json() or {}
    narrative_text = data.get("narrative_text", "")

    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        criterion = db.session.get(Criterion, criterion_id)
        if not criterion:
            return jsonify({"error": "Criterion not found"}), 404

        edit_ok, edit_resp, edit_code = check_edit_permission(application_id, criterion.section_code, criterion.subsection_code)
        if not edit_ok:
            return edit_resp, edit_code

        existing_resp = Response.query.filter_by(
            application_id=application_id,
            criterion_id=criterion_id
        ).first()

        now = datetime.utcnow()

        if existing_resp:
            logger.info(f"Updating existing Response for app {application_id}, criterion {criterion_id}")
            existing_resp.narrative_text = narrative_text
            existing_resp.updated_at = now
            db.session.commit()
            action = "updated"
        else:
            logger.info(f"Creating new Response for app {application_id}, criterion {criterion_id}")
            new_resp = Response(
                application_id=application_id,
                criterion_id=criterion_id,
                narrative_text=narrative_text,
                not_applicable=False,
                created_at=now,
                updated_at=now
            )
            db.session.add(new_resp)
            db.session.commit()
            action = "created"

        return jsonify({
            "criterion_id": criterion_id,
            "action": action,
            "saved_at": now.isoformat()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error during response upsert (app {application_id}, criterion {criterion_id}): {str(e)}", exc_info=True)
        return jsonify({"error": "Database error during save", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error during response upsert (app {application_id}, criterion {criterion_id}): {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/responses/<criterion_id>/table-rows", methods=["GET"])
@login_required
def get_table_rows(application_id, criterion_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        criterion = db.session.get(Criterion, criterion_id)
        if not criterion:
            return jsonify({"error": "Criterion not found"}), 404

        if criterion.answer_type != "table_rows":
            return jsonify({"error": "Criterion does not accept table rows"}), 400

        resp = Response.query.filter_by(
            application_id=application_id,
            criterion_id=criterion_id
        ).first()

        rows = []
        if resp:
            table_rows = TableRowData.query.filter_by(response_id=resp.id).order_by(TableRowData.row_index).all()
            rows = [{"id": r.id, "row_index": r.row_index, "row_data": r.row_data} for r in table_rows]

        raw_columns = criterion.table_columns
        return jsonify({
            # A plain list is passed through as stored; anything else (e.g. a JSON string) is normalized.
            "table_columns": raw_columns if isinstance(raw_columns, list) else normalize_table_columns(raw_columns),
            "rows": rows
        }), 200

    except Exception as e:
        logger.error(f"Error fetching table rows for app {application_id}, criterion {criterion_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "The table could not be loaded. Please refresh and try again.", "code": "internal_error"}), 500


@wizard_bp.route("/api/applications/<int:application_id>/responses/<criterion_id>/table-rows", methods=["PUT"])
@login_required
def save_table_rows(application_id, criterion_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return jsonify({"error": "Request body must be JSON with a 'rows' list.", "code": "invalid_payload"}), 400
    rows_data = data["rows"]
    if len(rows_data) > TABLE_MAX_ROWS:
        return jsonify({"error": f"A table can have at most {TABLE_MAX_ROWS} rows.", "code": "too_many_rows"}), 400

    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        criterion = db.session.get(Criterion, criterion_id)
        if not criterion:
            return jsonify({"error": "Criterion not found"}), 404

        edit_ok, edit_resp, edit_code = check_edit_permission(application_id, criterion.section_code, criterion.subsection_code)
        if not edit_ok:
            return edit_resp, edit_code

        if criterion.answer_type != "table_rows":
            return jsonify({"error": "This question does not accept table rows.", "code": "not_a_table_criterion"}), 400

        columns = normalize_table_columns(criterion.table_columns)
        if not columns:
            logger.error(f"Table criterion {criterion_id} has no usable table_columns; cannot save rows")
            return jsonify({"error": "This table has no columns configured. Please contact support.",
                            "code": "table_not_configured"}), 422

        clean_rows = []
        for i, row in enumerate(rows_data, start=1):
            if not isinstance(row, dict):
                return jsonify({"error": f"Row {i} is not valid.", "code": "invalid_row"}), 400
            unknown = set(row) - {c["key"] for c in columns}
            if unknown:
                return jsonify({"error": f"Row {i} has unknown column(s): {', '.join(sorted(map(str, unknown)))}.",
                                "code": "unknown_column"}), 400
            cleaned = {}
            for column in columns:
                col = column["key"]
                value = row.get(col, "")
                if value is None:
                    value = ""
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    value = str(value)
                if not isinstance(value, str):
                    return jsonify({"error": f"Row {i}, column '{col}' must be text.", "code": "invalid_cell"}), 400
                if len(value) > TABLE_MAX_CELL_CHARS:
                    return jsonify({"error": f"Row {i}, column '{col}' is longer than {TABLE_MAX_CELL_CHARS} characters.",
                                    "code": "cell_too_long"}), 400
                cleaned[col] = value
            if table_row_has_data(cleaned, columns):  # fully blank rows are not stored
                clean_rows.append(cleaned)

        resp = Response.query.filter_by(
            application_id=application_id,
            criterion_id=criterion_id
        ).first()

        now = datetime.utcnow()
        if not resp:
            resp = Response(
                application_id=application_id,
                criterion_id=criterion_id,
                narrative_text="",
                not_applicable=False,
                created_at=now,
                updated_at=now
            )
            db.session.add(resp)
            db.session.flush()

        TableRowData.query.filter_by(response_id=resp.id).delete()

        saved_rows = []
        for idx, row_dict in enumerate(clean_rows):
            new_row = TableRowData(
                response_id=resp.id,
                row_index=idx,
                row_data=row_dict
            )
            db.session.add(new_row)
            saved_rows.append({
                "row_index": idx,
                "row_data": row_dict
            })

        resp.updated_at = now
        db.session.commit()
        logger.info(f"Successfully updated table rows for app {application_id}, criterion {criterion_id}")

        is_complete = is_table_response_complete(criterion, clean_rows)
        return jsonify({
            "status": "saved",
            "criterion_id": criterion_id,
            "rows": saved_rows,
            "is_complete": is_complete,
            "complete": is_complete,  # older name, kept for existing clients
            "saved_at": now.isoformat()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error during table rows update (app {application_id}, criterion {criterion_id}): {str(e)}", exc_info=True)
        return jsonify({"error": "The table could not be saved. Please try again.", "code": "database_error"}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error during table rows update (app {application_id}, criterion {criterion_id}): {str(e)}", exc_info=True)
        return jsonify({"error": "The table could not be saved. Please try again.", "code": "internal_error"}), 500


@wizard_bp.route("/api/applications/<int:application_id>/responses/<criterion_id>/draft", methods=["POST"])
@login_required
def draft_narrative_response(application_id, criterion_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        criterion = db.session.get(Criterion, criterion_id)
        if not criterion:
            return jsonify({"error": "Criterion not found"}), 404

        edit_ok, edit_resp, edit_code = check_edit_permission(application_id, criterion.section_code, criterion.subsection_code)
        if not edit_ok:
            return edit_resp, edit_code

        if criterion.answer_type != "narrative":
            return jsonify({
                "error": "Invalid answer type",
                "details": f"AI drafting is only supported for narrative criteria. Criterion {criterion_id} has answer_type '{criterion.answer_type}'."
            }), 400

        project_id = os.environ.get("GOOGLE_CLOUD_PROJECT")
        location = os.environ.get("GOOGLE_CLOUD_LOCATION")

        if not project_id or not location:
            logger.warning(f"AI drafting requested for app {application_id}, criterion {criterion_id}, but GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_LOCATION is not configured.")
            return jsonify({
                "error": "AI drafting is not configured",
                "details": "Missing required environment variables GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_LOCATION."
            }), 503

        # Grounding: institution profile, the subsection's exhibits, related answers (same subsection and
        # Section I), the 34 CFR index and the 91 FR 79690 prohibitions (app/services/draft_context.py).
        from app.citation_scan_routes import _retriever
        from app.services.exhibit_text import exhibit_text
        portfolio = db.session.get(Portfolio, app_record.portfolio_id)
        try:
            ctx = draft_context.gather(db, app_record, criterion, portfolio, _retriever(), exhibit_text)
        except ValidationError:
            return jsonify({"error": "The saved institution profile could not be read",
                            "code": "profile_invalid"}), 500

        tone_instruction = SECTION_TONE_GUIDANCE.get(criterion.section_code, "Use clear, professional, policy-appropriate language.")

        # Unknowable-fact detection & trigger phrases
        trigger_phrases = [
            "state specific", "state law", "state requirement", "licensure requirement",
            "legal requirement", "government requirement", "regulation", "statute",
            "code section", "citation"
        ]
        q_text_lower = criterion.question_text.lower()
        is_guidance_mode = any(phrase in q_text_lower for phrase in trigger_phrases)

        sub_crits = Criterion.query.filter_by(parent_id=criterion.id).order_by(Criterion.sort_order).all()
        prompt = draft_context.build_prompt(criterion, sub_crits, ctx, tone_instruction, is_guidance_mode)
        logger.info(f"Draft context for app {application_id}, criterion {criterion_id}: {json.dumps(ctx.summary)}")

        try:
            client = genai.Client(
                vertexai=True,
                project=project_id,
                location=location,
                http_options=genai_types.HttpOptions(timeout=DRAFT_REQUEST_TIMEOUT_MS),
            )
            # Thinking is disabled so hidden reasoning tokens cannot consume the output budget and truncate drafts.
            response = client.models.generate_content(
                model=GEMINI_MODEL_NAME,
                contents=prompt,
                config=genai_types.GenerateContentConfig(
                    max_output_tokens=DRAFT_MAX_OUTPUT_TOKENS,
                    thinking_config=genai_types.ThinkingConfig(thinking_budget=0),
                ),
            )

            if not response or not response.candidates:
                block_reason = getattr(getattr(response, "prompt_feedback", None), "block_reason", None)
                logger.warning(f"Gemini returned no candidates (block_reason: {block_reason}) for app {application_id}, criterion {criterion_id}")
                return jsonify({
                    "error": "AI generation blocked",
                    "details": f"The model returned no draft (block reason: {block_reason}).",
                    "block_reason": str(block_reason)
                }), 422

            candidate = response.candidates[0]
            finish_reason = getattr(candidate, "finish_reason", None)
            if finish_reason != genai_types.FinishReason.STOP:
                safety_ratings = getattr(candidate, "safety_ratings", None)
                logger.warning(f"Gemini generation non-STOP finish_reason: {finish_reason}, safety_ratings: {safety_ratings} for app {application_id}, criterion {criterion_id}")
                return jsonify({
                    "error": "AI generation interrupted",
                    "details": f"Model generation stopped with finish reason: {finish_reason}",
                    "finish_reason": str(finish_reason)
                }), 422

            raw_text = (response.text or "").strip()
            if not raw_text:
                logger.error(f"Gemini returned STOP with empty text for app {application_id}, criterion {criterion_id}")
                return jsonify({
                    "error": "AI generation returned no text",
                    "details": "The model finished without producing a draft. Please try again."
                }), 502
            
            if is_guidance_mode:
                draft_text = "GUIDANCE (this requires information Accredo cannot supply — please research and replace this with your actual answer):\n\n" + raw_text
            else:
                draft_text = raw_text

            generated_at = datetime.utcnow().isoformat()

            # Post-process: flag any guidance rescinded by 91 FR 79690 the model cited anyway.
            citation_warnings = check_citations(draft_text)["rescinded"]
            if citation_warnings:
                logger.warning(f"AI draft for app {application_id}, criterion {criterion_id} cites "
                               f"{len(citation_warnings)} rescinded guidance document(s): "
                               f"{sorted({w['guidance_id'] for w in citation_warnings})}")

            logger.info(f"Successfully generated AI draft for app {application_id}, criterion {criterion_id} (Guidance mode: {is_guidance_mode})")
            return jsonify({
                "criterion_id": criterion_id,
                "draft_text": draft_text,
                "generated_at": generated_at,
                "citation_warnings": citation_warnings,
                "context": ctx.summary
            }), 200

        except genai_errors.APIError as g_err:
            logger.error(f"Gemini API error (HTTP {g_err.code}) during drafting for app {application_id}, criterion {criterion_id}: {str(g_err)}", exc_info=True)
            return jsonify({
                "error": "Upstream AI service error",
                "details": str(g_err),
                "upstream_status": g_err.code
            }), 502
        except (TimeoutError, httpx.TimeoutException) as t_err:
            logger.error(f"Gemini request timed out for app {application_id}, criterion {criterion_id}: {str(t_err)}", exc_info=True)
            return jsonify({
                "error": "AI drafting request timed out",
                "details": str(t_err)
            }), 504
        except Exception as ai_err:
            logger.error(f"Unexpected error calling Gemini for app {application_id}, criterion {criterion_id}: {str(ai_err)}", exc_info=True)
            return jsonify({
                "error": "Failed to generate AI draft",
                "details": str(ai_err)
            }), 502

    except Exception as e:
        logger.error(f"Unexpected error in draft route for app {application_id}, criterion {criterion_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error during AI drafting", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:target_application_id>/clone-from/<int:source_application_id>", methods=["POST"])
@login_required
def clone_from_application(target_application_id, source_application_id):
    try:
        target_app, err_resp, err_code = verify_application_ownership(target_application_id)
        if err_resp:
            return err_resp, err_code

        source_app, err_resp, err_code = verify_application_ownership(source_application_id)
        if err_resp:
            return err_resp, err_code

        if source_app.portfolio_id != target_app.portfolio_id:
            return jsonify({
                "error": "different_school",
                "message": "Answers can only be cloned between applications of the same school."
            }), 409

        target_responses = Response.query.filter_by(application_id=target_application_id).all()
        if any(r.narrative_text and r.narrative_text.strip() for r in target_responses):
            return jsonify({
                "error": "Conflict",
                "message": "Target application already contains non-empty responses. Cloning is only permitted into an empty application."
            }), 409

        source_criteria = Criterion.query.filter_by(standard_pack_id=source_app.standard_pack_id).all()
        source_responses = Response.query.filter_by(application_id=source_application_id).all()
        source_resp_map = {r.criterion_id: r for r in source_responses if r.narrative_text and r.narrative_text.strip()}

        source_crits_by_sub = {}
        for sc in source_criteria:
            if sc.answer_type == "narrative" and sc.id in source_resp_map:
                key = (sc.section_code, sc.subsection_code)
                if key not in source_crits_by_sub:
                    source_crits_by_sub[key] = []
                source_crits_by_sub[key].append(sc)

        target_criteria = Criterion.query.filter_by(standard_pack_id=target_app.standard_pack_id).all()
        cloned_criteria = []
        now = datetime.utcnow()

        target_resp_map = {r.criterion_id: r for r in target_responses}

        for tc in target_criteria:
            if tc.answer_type != "narrative":
                continue

            key = (tc.section_code, tc.subsection_code)
            candidates = source_crits_by_sub.get(key, [])
            if not candidates:
                continue

            best_match = None
            best_ratio = 0.0

            for sc in candidates:
                ratio = difflib.SequenceMatcher(None, tc.question_text, sc.question_text).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_match = sc

            if best_match and best_ratio > 0.75:
                source_resp = source_resp_map[best_match.id]
                existing_target_resp = target_resp_map.get(tc.id)
                if existing_target_resp:
                    existing_target_resp.narrative_text = source_resp.narrative_text
                    existing_target_resp.updated_at = now
                else:
                    new_target_resp = Response(
                        application_id=target_application_id,
                        criterion_id=tc.id,
                        narrative_text=source_resp.narrative_text,
                        not_applicable=False,
                        created_at=now,
                        updated_at=now
                    )
                    db.session.add(new_target_resp)
                    target_resp_map[tc.id] = new_target_resp

                cloned_criteria.append({
                    "target_criterion_id": tc.id,
                    "source_criterion_id": best_match.id,
                    "similarity": round(best_ratio, 3)
                })

        db.session.commit()
        logger.info(f"Successfully cloned {len(cloned_criteria)} criteria from app {source_application_id} to app {target_application_id}")

        return jsonify({
            "cloned_criteria": cloned_criteria,
            "total_cloned": len(cloned_criteria),
            "total_target_criteria": len(target_criteria)
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error during clone from app {source_application_id} to {target_application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error during clone", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error during clone from app {source_application_id} to {target_application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error during clone", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/share", methods=["POST"])
@login_required
def share_application(application_id):
    try:
        app_record = db.session.get(Application, application_id)
        if not app_record:
            return jsonify({"error": "Application not found"}), 404
        if not app_record.portfolio or app_record.portfolio.owner_user_id != current_user.id:
            return jsonify({"error": "Forbidden", "message": "Only the application owner may share this application"}), 403

        data = request.get_json() or {}
        email = data.get("email")
        if not email:
            return jsonify({"error": "Email is required"}), 400

        user_to_share = Users.query.filter_by(email=email).first()
        if not user_to_share:
            return jsonify({"error": "User not found", "message": f"No registered user exists with email '{email}'."}), 404

        if user_to_share.id == current_user.id or (app_record.portfolio and app_record.portfolio.owner_user_id == user_to_share.id):
            return jsonify({"error": "Conflict", "message": "Cannot share an application with its owner."}), 409

        existing_member = ApplicationMember.query.filter_by(
            application_id=application_id, user_id=user_to_share.id
        ).first()
        if existing_member:
            return jsonify({"error": "Conflict", "message": "User is already a member of this application."}), 409

        new_member = ApplicationMember(
            application_id=application_id,
            user_id=user_to_share.id,
            role="editor"
        )
        db.session.add(new_member)
        db.session.commit()
        logger.info(f"User {user_to_share.id} ({email}) added as member to application {application_id}")

        return jsonify({
            "user_id": user_to_share.id,
            "email": user_to_share.email,
            "role": new_member.role
        }), 201

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error sharing application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error sharing application", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error sharing application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/members", methods=["GET"])
@login_required
def get_application_members(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        owner = app_record.portfolio.owner if app_record.portfolio else None
        owner_info = {
            "user_id": owner.id if owner else None,
            "email": owner.email if owner else None,
            "role": "owner"
        }

        members = ApplicationMember.query.filter_by(application_id=application_id).all()
        members_info = [{
            "user_id": m.user_id,
            "email": m.user.email if m.user else None,
            "role": m.role
        } for m in members]

        return jsonify([owner_info] + members_info), 200

    except Exception as e:
        logger.error(f"Error retrieving members for application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/members/<int:user_id>", methods=["DELETE"])
@login_required
def remove_application_member(application_id, user_id):
    try:
        app_record = db.session.get(Application, application_id)
        if not app_record:
            return jsonify({"error": "Application not found"}), 404
        if not app_record.portfolio or app_record.portfolio.owner_user_id != current_user.id:
            return jsonify({"error": "Forbidden", "message": "Only the application owner may modify membership"}), 403

        if app_record.portfolio.owner_user_id == user_id:
            return jsonify({"error": "Bad Request", "message": "Cannot remove the application owner."}), 400

        member = ApplicationMember.query.filter_by(
            application_id=application_id, user_id=user_id
        ).first()
        if not member:
            return jsonify({"error": "Membership not found"}), 404

        db.session.delete(member)
        db.session.commit()
        logger.info(f"Removed user {user_id} from application {application_id}")

        return jsonify({"message": "Member removed successfully", "user_id": user_id}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error removing member {user_id} from application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error removing member", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error removing member {user_id} from application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/assignments", methods=["PUT"])
@login_required
def upsert_assignment(application_id):
    try:
        app_record = db.session.get(Application, application_id)
        if not app_record:
            return jsonify({"error": "Application not found"}), 404
        if not app_record.portfolio or app_record.portfolio.owner_user_id != current_user.id:
            return jsonify({"error": "Forbidden", "message": "Only the application owner may manage assignments"}), 403

        data = request.get_json(silent=True) or {}
        section_code = data.get("section_code")
        subsection_code = data.get("subsection_code")
        assigned_user_id = data.get("assigned_user_id")

        if not section_code or assigned_user_id is None:
            return jsonify({"error": "Bad Request", "message": "section_code and assigned_user_id are required"}), 400

        owner_id = app_record.portfolio.owner_user_id
        is_owner = (assigned_user_id == owner_id)
        is_member = ApplicationMember.query.filter_by(
            application_id=application_id, user_id=assigned_user_id
        ).first() is not None

        if not is_owner and not is_member:
            return jsonify({"error": "Bad Request", "message": "Assigned user must be the application owner or an application member"}), 400

        assignment = SubsectionAssignment.query.filter_by(
            application_id=application_id,
            section_code=section_code,
            subsection_code=subsection_code
        ).first()

        now = datetime.utcnow()
        if assignment:
            assignment.assigned_user_id = assigned_user_id
            action = "updated"
        else:
            assignment = SubsectionAssignment(
                application_id=application_id,
                section_code=section_code,
                subsection_code=subsection_code,
                assigned_user_id=assigned_user_id
            )
            db.session.add(assignment)
            action = "created"

        db.session.commit()
        logger.info(f"Successfully {action} assignment for app {application_id}, sec {section_code}, sub {subsection_code} to user {assigned_user_id}")

        return jsonify({
            "id": assignment.id,
            "application_id": assignment.application_id,
            "section_code": assignment.section_code,
            "subsection_code": assignment.subsection_code,
            "assigned_user_id": assignment.assigned_user_id,
            "created_at": assignment.created_at.isoformat()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error during assignment upsert for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error saving assignment", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error during assignment upsert for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/assignments", methods=["GET"])
@login_required
def get_assignments(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        assignments = db.session.query(SubsectionAssignment, Users).join(
            Users, SubsectionAssignment.assigned_user_id == Users.id
        ).filter(SubsectionAssignment.application_id == application_id).all()

        result = [{
            "id": asm.id,
            "section_code": asm.section_code,
            "subsection_code": asm.subsection_code,
            "assigned_user_id": asm.assigned_user_id,
            "email": usr.email,
            "created_at": asm.created_at.isoformat()
        } for asm, usr in assignments]

        return jsonify(result), 200

    except Exception as e:
        logger.error(f"Error fetching assignments for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/assignments/<int:assignment_id>", methods=["DELETE"])
@login_required
def delete_assignment(application_id, assignment_id):
    try:
        app_record = db.session.get(Application, application_id)
        if not app_record:
            return jsonify({"error": "Application not found"}), 404
        if not app_record.portfolio or app_record.portfolio.owner_user_id != current_user.id:
            return jsonify({"error": "Forbidden", "message": "Only the application owner may delete assignments"}), 403

        assignment = SubsectionAssignment.query.filter_by(
            id=assignment_id, application_id=application_id
        ).first()
        if not assignment:
            return jsonify({"error": "Assignment not found"}), 404

        db.session.delete(assignment)
        db.session.commit()
        logger.info(f"Successfully deleted assignment ID {assignment_id} for app {application_id}")

        return jsonify({"message": "Assignment deleted successfully", "assignment_id": assignment_id}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error deleting assignment {assignment_id} for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error deleting assignment", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error deleting assignment {assignment_id} for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/assignment-mode", methods=["PUT"])
@login_required
def update_assignment_mode(application_id):
    try:
        app_record = db.session.get(Application, application_id)
        if not app_record:
            return jsonify({"error": "Application not found"}), 404
        if not app_record.portfolio or app_record.portfolio.owner_user_id != current_user.id:
            return jsonify({"error": "Forbidden", "message": "Only the application owner may update assignment mode"}), 403

        data = request.get_json(silent=True) or {}
        if "enforce_assignments" not in data:
            return jsonify({"error": "Bad Request", "message": "enforce_assignments field is required"}), 400

        enforce_val = bool(data.get("enforce_assignments"))
        app_record.enforce_assignments = enforce_val
        app_record.updated_at = datetime.utcnow()
        db.session.commit()
        logger.info(f"Updated enforce_assignments for application {application_id} to {enforce_val}")

        return jsonify({
            "application_id": application_id,
            "enforce_assignments": app_record.enforce_assignments
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error updating assignment mode for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Database error updating assignment mode", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error updating assignment mode for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/subsections/<section_code>/<subsection_code>/not-applicable", methods=["PUT"])
@login_required
def set_subsection_not_applicable(application_id, section_code, subsection_code):
    data = request.get_json() or {}
    not_applicable_val = data.get("not_applicable", True)

    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        edit_ok, edit_resp, edit_code = check_edit_permission(application_id, section_code, subsection_code)
        if not edit_ok:
            return edit_resp, edit_code

        pack_id = app_record.standard_pack_id

        all_crit_ids = []
        def gather_ids(c):
            all_crit_ids.append(c.id)
            for sc in c.sub_criteria:
                gather_ids(sc)

        top_criteria = Criterion.query.filter_by(
            standard_pack_id=pack_id,
            section_code=section_code,
            subsection_code=subsection_code,
            parent_id=None
        ).all()

        if not top_criteria:
            return jsonify({"error": "No criteria found for this subsection"}), 404

        for c in top_criteria:
            gather_ids(c)

        now = datetime.utcnow()

        responses = Response.query.filter_by(application_id=application_id).all()
        resp_map = {r.criterion_id: r for r in responses}

        for cid in all_crit_ids:
            resp = resp_map.get(cid)
            if resp:
                resp.not_applicable = not_applicable_val
                resp.updated_at = now
            else:
                new_resp = Response(
                    application_id=application_id,
                    criterion_id=cid,
                    narrative_text="",
                    not_applicable=not_applicable_val,
                    created_at=now,
                    updated_at=now
                )
                db.session.add(new_resp)

        db.session.commit()
        logger.info(f"Successfully set not_applicable={not_applicable_val} for subsection {section_code}/{subsection_code}, app {application_id}")

        return jsonify({
            "section_code": section_code,
            "subsection_code": subsection_code,
            "not_applicable": not_applicable_val,
            "saved_at": now.isoformat()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error setting subsection not-applicable (app {application_id}, sec {section_code}, sub {subsection_code}): {str(e)}", exc_info=True)
        return jsonify({"error": "Database error", "details": str(e)}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error setting subsection not-applicable: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/completeness", methods=["GET"])
@login_required
def get_completeness(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        comp_data = calculate_completeness(application_id)
        return jsonify(comp_data), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        logger.error(f"Error calculating completeness for app {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/report/generate", methods=["POST"])
@login_required
def generate_application_report(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        pdf_path = generate_report(application_id)
        comp_data = calculate_completeness(application_id)
        generated_at = datetime.utcnow().isoformat()

        return jsonify({
            "application_id": application_id,
            "report_path": pdf_path,
            "generated_at": generated_at,
            "completeness_percentage": comp_data["percentage"]
        }), 200

    except Exception as e:
        logger.error(f"Failed to generate report for application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Report generation failed", "details": str(e)}), 500


@wizard_bp.route("/api/applications/<int:application_id>/report/download", methods=["GET"])
@login_required
def download_application_report(application_id):
    try:
        app_record, err_resp, err_code = verify_application_ownership(application_id)
        if err_resp:
            return err_resp, err_code

        report_dir = get_report_output_dir()
        if not os.path.exists(report_dir):
            return jsonify({"error": "No reports generated yet. Please generate a report first."}), 404

        pattern = os.path.join(report_dir, f"application_{application_id}_report_*.pdf")
        report_files = glob.glob(pattern)

        if not report_files:
            return jsonify({"error": "No reports generated yet for this application. Please generate one first."}), 404

        latest_report = max(report_files, key=os.path.getmtime)
        absolute_path = os.path.abspath(latest_report)

        logger.info(f"Serving latest report for application {application_id} from {absolute_path}")
        return send_file(absolute_path, as_attachment=True, download_name=os.path.basename(absolute_path))

    except Exception as e:
        logger.error(f"Error downloading report for application {application_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error during report download", "details": str(e)}), 500
