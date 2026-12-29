import hmac
import logging
import os
from flask import Blueprint, jsonify, make_response, request, render_template, redirect, url_for
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy.exc import SQLAlchemyError
from app import db
from app.models import Users
from app.invites import InviteError, accept_invite, find_invite
logger = logging.getLogger(__name__)
auth_bp = Blueprint("auth", __name__, template_folder="templates")
@auth_bp.route("/", methods=["GET"])
def root():
    """accredoflow.com itself: the public landing page, or the wizard for a signed-in user."""
    if current_user.is_authenticated:
        return redirect(url_for("wizard.wizard_page"))
    return render_template("landing.html")
@auth_bp.route("/login", methods=["GET"])
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for("wizard.wizard_page"))
    return render_template("login.html")
def _registration_refusal(submitted):
    """Error code if sign-up must be refused, else None. Fails closed when ACCREDO_INVITE_CODE is unset or blank."""
    expected = os.environ.get("ACCREDO_INVITE_CODE", "").strip()
    if not expected:
        return "registration_disabled"
    # Bytes: compare_digest raises TypeError on a str with non-ASCII characters.
    if not isinstance(submitted, str) or not hmac.compare_digest(submitted.strip().encode("utf-8", "replace"),
                                                                 expected.encode("utf-8", "replace")):
        return "invalid_invite_code"
    return None


@auth_bp.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    # Checked before anything else, so a caller without the code cannot probe which emails exist.
    refusal = _registration_refusal(data.get("invite_code"))
    if refusal:
        logger.warning(f"Registration refused: {refusal}")
        return jsonify({"error": refusal}), 403
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters long"}), 400
    try:
        existing_user = Users.query.filter_by(email=email).first()
        if existing_user:
            return jsonify({"error": "Email is already registered"}), 409
        new_user = Users(email=email)
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()
        logger.info(f"Successfully registered new user: {email}")
        return jsonify({"message": "Registration successful. Please log in."}), 201
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error during user registration for {email}: {str(e)}", exc_info=True)
        return jsonify({"error": "Registration failed due to a server error. Please try again later."}), 500
    except Exception as e:
        db.session.rollback()
        logger.error(f"Unexpected error during user registration for {email}: {str(e)}", exc_info=True)
        return jsonify({"error": "Registration failed due to a server error. Please try again later."}), 500
@auth_bp.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    if not email or not password:
        return jsonify({"error": "Invalid email or password"}), 401
    try:
        user = Users.query.filter_by(email=email).first()
        if not user or not user.check_password(password):
            logger.warning(f"Failed login attempt for email: {email}")
            return jsonify({"error": "Invalid email or password"}), 401
        login_user(user)
        logger.info(f"User logged in successfully: {email}")
        return jsonify({"message": "Logged in successfully", "user": {"id": user.id, "email": user.email}}), 200
    except Exception as e:
        logger.error(f"Error during login for {email}: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error during login"}), 500
@auth_bp.route("/api/auth/logout", methods=["POST"])
def logout():
    if not current_user.is_authenticated:
        return jsonify({"error": "Bad Request", "message": "Not logged in"}), 400
    try:
        email = current_user.email
        logout_user()
        logger.info(f"User logged out successfully: {email}")
        return jsonify({"message": "Logged out successfully"}), 200
    except Exception as e:
        logger.error(f"Error during logout: {str(e)}", exc_info=True)
        return jsonify({"error": "Internal server error during logout"}), 500
@auth_bp.route("/api/auth/me", methods=["GET"])
@login_required
def me():
    return jsonify({
        "id": current_user.id,
        "email": current_user.email
    }), 200


# ---------- invite / password setup (app/invites.py) ----------

_INVITE_STATUS = {"invalid_token": 404, "used": 410, "expired": 410, "weak_password": 400}


def _private(resp):
    # The token is in the URL: keep it out of caches and Referer headers.
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@auth_bp.route("/invite", methods=["GET"])
def invite_help():
    return _private(make_response(render_template("invite.html", state="help")))


@auth_bp.route("/invite/<token>", methods=["GET"])
def invite_page(token):
    try:
        invite = find_invite(token)
    except InviteError as e:
        return _private(make_response(render_template("invite.html", state=e.code, error=e.message),
                                      _INVITE_STATUS[e.code]))
    user = db.session.get(Users, invite.user_id)
    return _private(make_response(render_template(
        "invite.html", state="ready", email=user.email, token=token,
        expires=invite.expires_at.strftime("%Y-%m-%d %H:%M UTC"))))


@auth_bp.route("/api/auth/accept-invite", methods=["POST"])
def accept_invite_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _private(jsonify({"error": "Send JSON {\"token\": ..., \"password\": ...}", "code": "bad_request"})), 400
    password, confirm = data.get("password"), data.get("password_confirm")
    if confirm is not None and confirm != password:
        return _private(jsonify({"error": "The passwords do not match", "code": "mismatch"})), 400
    try:
        user = accept_invite(data.get("token"), password)
    except InviteError as e:
        return _private(jsonify({"error": e.message, "code": e.code})), _INVITE_STATUS[e.code]
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.error(f"Database error while accepting an invite: {e}", exc_info=True)
        return _private(jsonify({"error": "Could not set the password. Please try again.", "code": "database_error"})), 500
    if current_user.is_authenticated:
        logout_user()
    login_user(user)
    return _private(jsonify({"message": "Password set", "redirect": "/wizard",
                             "user": {"id": user.id, "email": user.email}})), 200
