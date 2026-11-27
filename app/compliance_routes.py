"""POST /api/v1/compliance/events/ingest: Google Cloud Pub/Sub push endpoint for Reg2Brief
statutory events.

Request: a Pub/Sub push envelope
    {"message": {"data": "<base64 JSON>", "messageId": "...", "publishTime": "...",
                 "attributes": {...}}, "subscription": "projects/.../subscriptions/..."}
authenticated by the push subscription's OIDC token (app/pubsub_auth.py).

Responses
    204  stored, or a duplicate messageId (already stored): Pub/Sub acks the message.
    400  malformed envelope, base64, JSON, or event schema.
    401  missing or invalid OIDC token.
    500  database error (logged as compliance_event_store_failed): Pub/Sub retries.
    503  push auth not configured, or Google's certificates unreachable: Pub/Sub retries.
Pub/Sub acks only 102/200/201/202/204; every other status, 400 included, is redelivered with
backoff until the subscription's max delivery attempts, then goes to the dead-letter topic
(reg2brief-statutory-events-dlq once it exists). 400 marks the message as not worth retrying in
the logs; it is the dead-letter policy that stops the redelivery.
"""
import base64
import binascii
import json
import logging
from datetime import datetime, timezone
from typing import Annotated, Dict, Optional

from flask import Blueprint, current_app, jsonify, request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.models import ComplianceEvent
from app.pubsub_auth import AuthNotConfiguredError, CertFetchError, PubSubPushVerifier, TokenRejectedError

logger = logging.getLogger(__name__)

compliance_bp = Blueprint("compliance", __name__)

VERIFIER_EXTENSION = "pubsub_push_verifier"


# ---------- schemas ----------

class PushMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data: Annotated[str, StringConstraints(min_length=1)]
    message_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] = Field(
        alias="messageId")
    publish_time: Optional[AwareDatetime] = Field(default=None, alias="publishTime")
    attributes: Optional[Dict[str, str]] = None


class PushEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: PushMessage
    subscription: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    delivery_attempt: Optional[int] = Field(default=None, alias="deliveryAttempt")


class StatutoryEvent(BaseModel):
    """Proposed contract for Reg2Brief's publisher (none exists yet). Extra fields are kept: the
    whole decoded payload is stored, so a publisher can add fields without breaking ingest."""
    model_config = ConfigDict(extra="allow")

    event_type: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    document_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    occurred_at: AwareDatetime


# ---------- helpers ----------

def log_event(level, event, **fields):
    """One JSON object per log message, also attached as extra={"event", "fields"}."""
    logger.log(level, json.dumps({"event": event, **fields}, default=str),
               extra={"event": event, "fields": fields})


def _error(status, code, message):
    return jsonify({"status": "error", "code": code, "error": message}), status


def _verifier():
    verifier = current_app.extensions.get(VERIFIER_EXTENSION)
    if verifier is None:
        verifier = PubSubPushVerifier.from_env()
        current_app.extensions[VERIFIER_EXTENSION] = verifier
    return verifier


def _insert_statement(values):
    dialect = db.session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql.insert
    elif dialect == "sqlite":
        insert = sqlite.insert
    else:
        raise RuntimeError(f"compliance event ingest does not support the {dialect} dialect")
    table = ComplianceEvent.__table__
    return (insert(table).values(**values)
            .on_conflict_do_nothing(index_elements=[table.c.message_id])
            .returning(table.c.id))


class MalformedPush(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _parse(body):
    if not isinstance(body, dict):
        raise MalformedPush("invalid_envelope", "Body must be a Pub/Sub push envelope (JSON object)")
    try:
        envelope = PushEnvelope.model_validate(body)
    except ValidationError as e:
        raise MalformedPush("invalid_envelope", f"Invalid Pub/Sub envelope: {e.error_count()} error(s)") from e
    try:
        raw = base64.b64decode(envelope.message.data, validate=True)
    except (binascii.Error, ValueError) as e:
        raise MalformedPush("invalid_base64", "message.data is not valid base64") from e
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise MalformedPush("invalid_json", "message.data is not UTF-8 JSON") from e
    if not isinstance(payload, dict):
        raise MalformedPush("invalid_schema", "Event payload must be a JSON object")
    try:
        event = StatutoryEvent.model_validate(payload)
    except ValidationError as e:
        fields = sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()})
        raise MalformedPush("invalid_schema", f"Event payload failed validation: {', '.join(fields)}") from e
    return envelope, payload, event


# ---------- route ----------

@compliance_bp.route("/api/v1/compliance/events/ingest", methods=["POST"])
def ingest_compliance_event():
    try:
        claims = _verifier().verify(request.headers.get("Authorization"))
    except AuthNotConfiguredError:
        log_event(logging.ERROR, "pubsub_push_auth_not_configured",
                  detail="PUBSUB_PUSH_AUDIENCE and PUBSUB_PUSH_SERVICE_ACCOUNT must both be set")
        return _error(503, "auth_not_configured", "Push authentication is not configured")
    except CertFetchError as e:
        log_event(logging.ERROR, "pubsub_push_auth_unavailable", error=str(e))
        return _error(503, "auth_unavailable", "Could not verify the push token right now")
    except TokenRejectedError as e:
        log_event(logging.WARNING, "pubsub_push_auth_rejected", code=e.code, reason=str(e))
        return _error(401, e.code, "Unauthorized")

    try:
        envelope, payload, event = _parse(request.get_json(silent=True))
    except MalformedPush as e:
        log_event(logging.WARNING, "compliance_event_rejected", code=e.code, reason=str(e),
                  message_id=_peek_message_id())
        return _error(400, e.code, str(e))

    msg = envelope.message
    values = {
        "message_id": msg.message_id,
        "subscription": envelope.subscription,
        "publish_time": msg.publish_time,
        "event_type": event.event_type,
        "document_number": event.document_number,
        "occurred_at": event.occurred_at.astimezone(timezone.utc),
        "payload": payload,
        "attributes": msg.attributes,
        "received_at": datetime.now(timezone.utc),
    }
    try:
        inserted_id = db.session.execute(_insert_statement(values)).scalar_one_or_none()
        db.session.commit()
    except SQLAlchemyError as e:
        db.session.rollback()
        log_event(logging.ERROR, "compliance_event_store_failed", message_id=msg.message_id,
                  subscription=envelope.subscription, delivery_attempt=envelope.delivery_attempt,
                  error_type=type(e).__name__, error=str(getattr(e, "orig", None) or e)[:300])
        return _error(500, "store_failed", "Could not store the event; it will be retried")

    log_event(logging.INFO, "compliance_event_stored" if inserted_id is not None else "compliance_event_duplicate",
              message_id=msg.message_id, event_type=event.event_type, document_number=event.document_number,
              delivery_attempt=envelope.delivery_attempt, push_service_account=claims.get("email"))
    return "", 204


def _peek_message_id():
    body = request.get_json(silent=True)
    if isinstance(body, dict) and isinstance(body.get("message"), dict):
        mid = body["message"].get("messageId")
        if isinstance(mid, str):
            return mid[:255]
    return None
