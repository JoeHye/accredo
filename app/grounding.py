"""The institution profile that grounds AI drafts (portfolios.grounding_profile, migration 0006).

GET  /api/applications/<id>/grounding   owner or member: the profile of the application's portfolio
PUT  /api/applications/<id>/grounding   owner only: replace the whole profile (Pydantic-validated)

The profile belongs to the portfolio, so every application of that owner shares it. institution_name,
founding_year and mission_statement also live in their own portfolio columns (the report cover page and
Guided Setup use them): a PUT writes both, and a GET reads those three from the columns, so a profile
saved before this feature (or by Guided Setup) still shows its values.
"""
import logging
from datetime import date
from typing import List, Literal, Optional

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app import db

logger = logging.getLogger(__name__)

grounding_bp = Blueprint("grounding", __name__)

LEADERSHIP_ROLES = {
    "alo": "Accreditation Liaison Officer (ALO)",
    "campus_director": "Campus Director",
    "academic_dean": "Academic Dean / Director of Education",
    "financial_aid": "Financial Aid Director",
    "career_services": "Career Services Director",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CampusLocation(_Strict):
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=1, max_length=50)


class Program(_Strict):
    name: str = Field(min_length=1, max_length=255)
    credential: Optional[str] = Field(default=None, max_length=100)
    clock_hours: Optional[int] = Field(default=None, ge=0, le=20000)
    credit_hours: Optional[float] = Field(default=None, ge=0, le=1000)
    delivery_mode: Optional[Literal["Residential", "Blended", "Distance"]] = None


class Leader(_Strict):
    name: Optional[str] = Field(default=None, max_length=255)
    email: Optional[str] = Field(default=None, max_length=255)


class KeyLeadership(_Strict):
    alo: Leader = Leader()
    campus_director: Leader = Leader()
    academic_dean: Leader = Leader()
    financial_aid: Leader = Leader()
    career_services: Leader = Leader()


class GroundingProfile(_Strict):
    institution_name: Optional[str] = Field(default=None, max_length=255)
    founding_year: Optional[int] = Field(default=None, ge=1800, le=date.today().year + 1)
    mission_statement: Optional[str] = Field(default=None, max_length=5000)
    campus_locations: List[CampusLocation] = Field(default_factory=list, max_length=25)
    state_licensing_agency: Optional[str] = Field(default=None, max_length=255)
    accreditation_type: Optional[Literal["Initial", "Renewal"]] = None
    programs: List[Program] = Field(default_factory=list, max_length=100)
    key_leadership: KeyLeadership = KeyLeadership()
    institutional_notes: Optional[str] = Field(default=None, max_length=4000)


def _blank_to_none(value):
    """Empty strings from the form mean 'not given'."""
    if isinstance(value, str):
        return value if value.strip() else None
    if isinstance(value, list):
        return [_blank_to_none(v) for v in value]
    if isinstance(value, dict):
        return {k: _blank_to_none(v) for k, v in value.items()}
    return value


def profile_of(portfolio):
    """The portfolio's profile as a validated plain dict; the three columns win over the JSON copy."""
    stored = dict(portfolio.grounding_profile or {}) if portfolio else {}
    if portfolio:
        stored["institution_name"] = portfolio.institution_name
        stored["founding_year"] = portfolio.founding_year
        stored["mission_statement"] = portfolio.mission_statement
    try:
        return GroundingProfile.model_validate(stored).model_dump(mode="json")
    except ValidationError as e:
        # Stored data that no longer validates is reported, never silently dropped field by field.
        logger.error(f"Portfolio {getattr(portfolio, 'id', None)} grounding_profile does not validate: {e}")
        raise


def has_content(profile):
    return any([
        profile.get("institution_name"), profile.get("founding_year"), profile.get("mission_statement"),
        profile.get("campus_locations"), profile.get("state_licensing_agency"), profile.get("accreditation_type"),
        profile.get("programs"), profile.get("institutional_notes"),
        any((p or {}).get("name") for p in (profile.get("key_leadership") or {}).values()),
    ])


def facts_for_prompt(profile):
    """The profile as labeled lines for the AI prompt (only fields that are set)."""
    lines = []
    if profile.get("institution_name"):
        lines.append(f"Institution name: {profile['institution_name']}")
    if profile.get("founding_year"):
        lines.append(f"Founded: {profile['founding_year']}")
    if profile.get("accreditation_type"):
        lines.append(f"ACCSC application type: {profile['accreditation_type']}")
    if profile.get("campus_locations"):
        lines.append("Campus locations: " + "; ".join(f"{c['city']}, {c['state']}" for c in profile["campus_locations"]))
    if profile.get("state_licensing_agency"):
        lines.append(f"State licensing agency: {profile['state_licensing_agency']}")
    if profile.get("mission_statement"):
        lines.append(f"Mission statement: {profile['mission_statement']}")
    for p in profile.get("programs") or []:
        parts = [p["name"]]
        if p.get("credential"):
            parts.append(p["credential"])
        if p.get("clock_hours") is not None:
            parts.append(f"{p['clock_hours']} clock hours")
        if p.get("credit_hours") is not None:
            parts.append(f"{p['credit_hours']:g} credit hours")
        if p.get("delivery_mode"):
            parts.append(f"{p['delivery_mode']} delivery")
        lines.append("Program: " + ", ".join(parts))
    for key, label in LEADERSHIP_ROLES.items():
        person = (profile.get("key_leadership") or {}).get(key) or {}
        if person.get("name"):
            lines.append(f"{label}: {person['name']}")
    if profile.get("institutional_notes"):
        lines.append(f"Additional institutional notes: {profile['institutional_notes']}")
    return lines


def _error(status, code, message, **extra):
    return jsonify({"status": "error", "code": code, "error": message, **extra}), status


@grounding_bp.route("/api/applications/<int:application_id>/grounding", methods=["GET"])
@login_required
def get_grounding(application_id):
    from app.wizard_routes import verify_application_ownership
    app_record, err_resp, err_code = verify_application_ownership(application_id)
    if err_resp:
        return err_resp, err_code
    portfolio = app_record.portfolio
    try:
        profile = profile_of(portfolio)
    except ValidationError:
        return _error(500, "profile_invalid", "The saved institution profile could not be read")
    return jsonify({"application_id": application_id, "portfolio_id": portfolio.id,
                    "can_edit": portfolio.owner_user_id == current_user.id,
                    "profile": profile}), 200


@grounding_bp.route("/api/applications/<int:application_id>/grounding", methods=["PUT"])
@login_required
def put_grounding(application_id):
    from app.wizard_routes import verify_application_ownership
    app_record, err_resp, err_code = verify_application_ownership(application_id)
    if err_resp:
        return err_resp, err_code
    portfolio = app_record.portfolio
    if portfolio.owner_user_id != current_user.id:
        return _error(403, "owner_only", "Only the application owner can edit the institution profile")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error(400, "invalid_json", "Send the profile as a JSON object")
    try:
        profile = GroundingProfile.model_validate(_blank_to_none(body.get("profile", body)))
    except ValidationError as e:
        return _error(400, "invalid_profile", "The institution profile has invalid fields",
                      details=[{"loc": list(err["loc"]), "msg": err["msg"]} for err in e.errors()])
    data = profile.model_dump(mode="json")
    try:
        portfolio.grounding_profile = data
        portfolio.institution_name = data["institution_name"]
        portfolio.founding_year = data["founding_year"]
        portfolio.mission_statement = data["mission_statement"]
        db.session.commit()
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error saving grounding profile for portfolio {portfolio.id}: {e}", exc_info=True)
        return _error(500, "database_error", "The institution profile could not be saved")
    logger.info(f"Saved grounding profile for portfolio {portfolio.id} (application {application_id}, "
                f"{len(data['programs'])} program(s), {len(data['campus_locations'])} location(s))")
    return jsonify({"application_id": application_id, "portfolio_id": portfolio.id, "can_edit": True,
                    "profile": data}), 200
