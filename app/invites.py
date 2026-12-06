"""Single-use invite / password-setup links: nobody but the invited person ever knows their password.

An admin runs `scripts/create_invite.py --email someone@school.edu`, which creates the user (no password)
if absent and prints https://<service>/invite/<token>. The token is 32 random bytes (urlsafe); only its
SHA-256 is stored, it expires 48 hours after issue, and it is consumed by one conditional UPDATE, so two
concurrent submissions cannot both set a password. Issuing a new invite deletes the user's unused ones.
An invite for a user who already has a password is refused unless `reset=True` (a deliberate reset).
"""
import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import update

from app import db
from app.models import InviteToken, Users

logger = logging.getLogger(__name__)

INVITE_TTL = timedelta(hours=48)
MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_CHARS = 256
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class InviteError(Exception):
    """code: bad_email, has_password, invalid_token, expired, used, weak_password."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _now():
    return datetime.now(timezone.utc)


def _aware(value):
    # SQLite returns naive datetimes; every stored value is UTC.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_invite(email, base_url, reset=False, now=None):
    """Return (user, url, expires_at, created). Commits."""
    now = now or _now()
    email = (email or "").strip().lower()
    if not _EMAIL_RE.match(email) or len(email) > 255:
        raise InviteError("bad_email", "A valid email address is required")
    user = Users.query.filter_by(email=email).first()
    created = user is None
    if created:
        user = Users(email=email)
        db.session.add(user)
        db.session.flush()
    elif user.password_hash and not reset:
        raise InviteError("has_password", f"{email} already has a password; pass --reset to send a reset link")
    InviteToken.query.filter(InviteToken.user_id == user.id, InviteToken.used_at.is_(None)).delete(
        synchronize_session=False)
    token = secrets.token_urlsafe(32)
    expires_at = now + INVITE_TTL
    db.session.add(InviteToken(user_id=user.id, token_hash=hash_token(token), created_at=now,
                               expires_at=expires_at))
    db.session.commit()
    logger.info(f"Invite issued for user {user.id} ({'new' if created else 'existing'} user), "
                f"expires {expires_at.isoformat()}")
    return user, f"{base_url.rstrip('/')}/invite/{token}", expires_at, created


def find_invite(token, now=None):
    """The usable invite for this token, or InviteError(invalid_token / used / expired)."""
    now = now or _now()
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        raise InviteError("invalid_token", "This invite link is not valid")
    invite = InviteToken.query.filter_by(token_hash=hash_token(token)).first()
    if invite is None:
        raise InviteError("invalid_token", "This invite link is not valid")
    if invite.used_at is not None:
        raise InviteError("used", "This invite link has already been used")
    if _aware(invite.expires_at) <= now:
        raise InviteError("expired", "This invite link has expired")
    return invite


def check_password_policy(password, email):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_CHARS:
        raise InviteError("weak_password", f"Use at least {MIN_PASSWORD_CHARS} characters")
    if len(password) > MAX_PASSWORD_CHARS:
        raise InviteError("weak_password", f"Use at most {MAX_PASSWORD_CHARS} characters")
    if password.strip().lower() == email.lower():
        raise InviteError("weak_password", "The password must not be your email address")


def accept_invite(token, password, now=None):
    """Consume the invite and set the password in one transaction; return the user. Commits."""
    now = now or _now()
    invite = find_invite(token, now)
    user = db.session.get(Users, invite.user_id)
    check_password_policy(password, user.email)
    consumed = db.session.execute(
        update(InviteToken)
        .where(InviteToken.id == invite.id, InviteToken.used_at.is_(None))
        .values(used_at=now)
        .execution_options(synchronize_session=False))
    if consumed.rowcount != 1:
        db.session.rollback()
        raise InviteError("used", "This invite link has already been used")
    user.set_password(password)
    db.session.commit()
    logger.info(f"Invite accepted: password set for user {user.id}")
    return user
