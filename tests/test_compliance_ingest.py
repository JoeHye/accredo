"""POST /api/v1/compliance/events/ingest (Pub/Sub push): storage, idempotency, 400/500 paths, OIDC auth.

SQLite; tokens are real RS256 JWTs signed by a key generated per test session, verified by the
production verifier against an injected certificate cache (no network).
"""
import base64
import json
import logging
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import crypt, jwt as google_jwt
from sqlalchemy.exc import OperationalError

from app import create_app, db
from app.compliance_routes import VERIFIER_EXTENSION
from app.models import ComplianceEvent
from app.pubsub_auth import (CertFetchError, GoogleCertCache, PubSubPushVerifier, fetch_google_certs)

URL = "/api/v1/compliance/events/ingest"
AUDIENCE = "https://accredo.example.test/api/v1/compliance/events/ingest"
PUSH_SA = "reg2brief-pubsub-push@gen-lang-client-0949219454.iam.gserviceaccount.com"
SUBSCRIPTION = "projects/accredo-test/subscriptions/reg2brief-statutory-events-accredo"


def _keypair(kid):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, kid)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    private_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    return (crypt.RSASigner.from_string(private_pem, key_id=kid),
            cert.public_bytes(serialization.Encoding.PEM).decode(), private_pem)


@pytest.fixture(scope="session")
def keys():
    return {kid: _keypair(kid) for kid in ("google-key-1", "google-key-2", "attacker-key")}


def make_token(keys, kid="google-key-1", **overrides):
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": AUDIENCE, "email": PUSH_SA, "email_verified": True,
              "sub": "1234567890", "iat": now, "exp": now + 3600}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return google_jwt.encode(keys[kid][0], claims).decode()


class FakeFetch:
    """Stands in for fetch_google_certs: serves the given key ids, counts calls."""

    def __init__(self, keys, kids=("google-key-1",), error=None):
        self.keys, self.kids, self.error, self.calls = keys, list(kids), error, 0

    def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return {kid: self.keys[kid][1] for kid in self.kids}, 300


@pytest.fixture
def env(tmp_path, monkeypatch, keys):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE", "PUBSUB_PUSH_AUDIENCE", "PUBSUB_PUSH_SERVICE_ACCOUNT"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True
    fetch = FakeFetch(keys)
    app.extensions[VERIFIER_EXTENSION] = PubSubPushVerifier(AUDIENCE, PUSH_SA, GoogleCertCache(fetch=fetch))
    return app, fetch


def event_payload(**overrides):
    payload = {"event_type": "statutory_change", "document_number": "2026-23101",
               "occurred_at": "2026-11-26T12:15:00Z", "agency_ids": ["education-department"],
               "title": "Program Integrity Rule", "source": "reg2brief"}
    payload.update(overrides)
    return payload


def envelope(data_bytes=None, message_id="msg-1001", payload=None, **message_overrides):
    if data_bytes is None:
        data_bytes = json.dumps(payload if payload is not None else event_payload()).encode()
    message = {"data": base64.b64encode(data_bytes).decode(), "messageId": message_id, "message_id": message_id,
               "publishTime": "2026-11-26T12:15:01.123Z", "attributes": {"schema": "statutory-event/v1"}}
    message.update(message_overrides)
    return {"message": message, "subscription": SUBSCRIPTION, "deliveryAttempt": 1}


def push(app, keys, body, token=None, **kw):
    headers = {"Authorization": f"Bearer {token or make_token(keys)}"}
    if isinstance(body, (bytes, str)):
        return app.test_client().post(URL, data=body, headers=headers, content_type="application/json", **kw)
    return app.test_client().post(URL, json=body, headers=headers, **kw)


def stored(app):
    with app.app_context():
        return ComplianceEvent.query.order_by(ComplianceEvent.id).all()


def log_events(caplog):
    return [getattr(r, "event", None) for r in caplog.records]


# ---------- valid ingestion ----------

def test_valid_push_is_stored_and_returns_204(env, keys, caplog):
    app, _ = env
    caplog.set_level(logging.INFO)
    resp = push(app, keys, envelope())
    assert resp.status_code == 204 and resp.data == b""
    [row] = stored(app)
    assert row.message_id == "msg-1001"
    assert row.event_type == "statutory_change" and row.document_number == "2026-23101"
    assert row.subscription == SUBSCRIPTION
    assert row.payload == event_payload()          # whole payload kept, extra fields included
    assert row.attributes == {"schema": "statutory-event/v1"}
    assert row.occurred_at.replace(tzinfo=None) == datetime(2026, 11, 26, 12, 15)
    assert "compliance_event_stored" in log_events(caplog)


def test_ingest_needs_no_user_session(env, keys):
    """The route is authenticated by the push token, not Flask-Login (no redirect, no 401 from login)."""
    app, _ = env
    assert push(app, keys, envelope()).status_code == 204


# ---------- idempotency ----------

def test_duplicate_message_id_returns_204_and_keeps_first_copy(env, keys, caplog):
    app, _ = env
    caplog.set_level(logging.INFO)
    assert push(app, keys, envelope()).status_code == 204
    redelivery = envelope(payload=event_payload(title="changed on redelivery"))
    assert push(app, keys, redelivery).status_code == 204
    [row] = stored(app)
    assert row.payload["title"] == "Program Integrity Rule"
    assert "compliance_event_duplicate" in log_events(caplog)


def test_distinct_message_ids_are_distinct_rows(env, keys):
    app, _ = env
    assert push(app, keys, envelope(message_id="a")).status_code == 204
    assert push(app, keys, envelope(message_id="b")).status_code == 204
    assert [r.message_id for r in stored(app)] == ["a", "b"]


def test_message_id_has_a_unique_constraint():
    constraints = {c.name: [col.name for col in c.columns]
                   for c in ComplianceEvent.__table__.constraints if hasattr(c, "columns")}
    assert constraints["uq_compliance_events_message_id"] == ["message_id"]


# ---------- 400: malformed envelope, base64, JSON, schema ----------

def _without(d, key):
    d = dict(d)
    d.pop(key)
    return d


MALFORMED = [
    ("not JSON at all", b"this is not json", "invalid_envelope"),
    ("envelope is a list", b"[1, 2]", "invalid_envelope"),
    ("no message", {"subscription": SUBSCRIPTION}, "invalid_envelope"),
    ("no messageId", {"message": _without(envelope()["message"], "messageId")}, "invalid_envelope"),
    ("empty messageId", envelope(message_id=""), "invalid_envelope"),
    ("no data", {"message": _without(envelope()["message"], "data")}, "invalid_envelope"),
    ("data not base64", envelope(data="%%%not-base64%%%"), "invalid_base64"),
    ("data base64 with bad padding", envelope(data="abc"), "invalid_base64"),
    ("data not UTF-8", envelope(data_bytes=b"\xff\xfe\xfa"), "invalid_json"),
    ("data not JSON", envelope(data_bytes=b"{not json"), "invalid_json"),
    ("payload is a JSON list", envelope(data_bytes=b"[1,2,3]"), "invalid_schema"),
    ("missing event_type", envelope(payload=_without(event_payload(), "event_type")), "invalid_schema"),
    ("blank document_number", envelope(payload=event_payload(document_number="  ")), "invalid_schema"),
    ("naive occurred_at", envelope(payload=event_payload(occurred_at="2026-11-26T12:15:00")), "invalid_schema"),
    ("occurred_at not a date", envelope(payload=event_payload(occurred_at="yesterday")), "invalid_schema"),
]


@pytest.mark.parametrize("label,body,code", MALFORMED, ids=[m[0] for m in MALFORMED])
def test_malformed_push_returns_400_and_stores_nothing(env, keys, caplog, label, body, code):
    app, _ = env
    caplog.set_level(logging.INFO)
    resp = push(app, keys, body)
    assert resp.status_code == 400, (label, resp.get_json())
    assert resp.get_json()["code"] == code
    assert stored(app) == []
    assert "compliance_event_rejected" in log_events(caplog)


# ---------- 500: transient database errors ----------

def test_database_failure_returns_500_with_structured_log(env, keys, caplog):
    app, _ = env
    with app.app_context():
        ComplianceEvent.__table__.drop(db.engine)       # every INSERT now fails at the database
    caplog.set_level(logging.INFO)
    resp = push(app, keys, envelope(message_id="msg-db-down"))
    assert resp.status_code == 500
    assert resp.get_json()["code"] == "store_failed"
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "compliance_event_store_failed"]
    assert record.levelno == logging.ERROR
    assert record.fields["message_id"] == "msg-db-down"
    assert record.fields["error_type"] == "OperationalError"
    assert json.loads(record.getMessage())["event"] == "compliance_event_store_failed"


def test_operational_error_on_commit_returns_500_and_rolls_back(env, keys, monkeypatch):
    app, _ = env

    def broken_commit():
        raise OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))

    with app.app_context():
        monkeypatch.setattr(db.session, "commit", broken_commit)
        resp = push(app, keys, envelope(message_id="msg-commit-fails"))
    assert resp.status_code == 500
    monkeypatch.undo()
    assert stored(app) == []
    # The retry Pub/Sub sends after the 500 is stored normally.
    assert push(app, keys, envelope(message_id="msg-commit-fails")).status_code == 204
    assert [r.message_id for r in stored(app)] == ["msg-commit-fails"]


# ---------- auth rejection ----------

AUTH_REJECTIONS = [
    ("no Authorization header", None, "missing_token"),
    ("not a bearer token", "Basic dXNlcjpwYXNz", "missing_token"),
    ("garbage token", "Bearer not-a-jwt", "malformed_token"),
    ("wrong audience", {"aud": "https://someone-else.example/push"}, "invalid_token"),
    ("expired", {"iat": int(time.time()) - 7200, "exp": int(time.time()) - 3600}, "invalid_token"),
    ("wrong issuer", {"iss": "https://evil.example"}, "invalid_issuer"),
    ("other service account", {"email": "someone@other-project.iam.gserviceaccount.com"}, "wrong_service_account"),
    ("no email claim", {"email": None}, "wrong_service_account"),
    ("email not verified", {"email_verified": False}, "unverified_email"),
]


@pytest.mark.parametrize("label,auth,code", AUTH_REJECTIONS, ids=[a[0] for a in AUTH_REJECTIONS])
def test_bad_or_missing_token_returns_401_and_stores_nothing(env, keys, label, auth, code):
    app, _ = env
    if isinstance(auth, dict):
        headers = {"Authorization": f"Bearer {make_token(keys, **auth)}"}
    elif auth is None:
        headers = {}
    else:
        headers = {"Authorization": auth}
    resp = app.test_client().post(URL, json=envelope(), headers=headers)
    assert resp.status_code == 401, (label, resp.get_json())
    assert resp.get_json()["code"] == code
    assert stored(app) == []


def test_token_signed_by_unknown_key_is_rejected_after_one_refresh(env, keys):
    app, fetch = env
    resp = push(app, keys, envelope(), token=make_token(keys, kid="attacker-key"))
    assert resp.status_code == 401 and resp.get_json()["code"] == "invalid_token"
    assert fetch.calls == 2          # cached certs, then one forced refresh for the unknown kid
    assert stored(app) == []


def test_forged_kid_with_wrong_signature_is_rejected(env, keys):
    """A token claiming Google's kid but signed by another key fails signature verification."""
    app, _ = env
    forged_signer = crypt.RSASigner.from_string(keys["attacker-key"][2], key_id="google-key-1")
    now = int(time.time())
    token = google_jwt.encode(forged_signer, {"iss": "https://accounts.google.com", "aud": AUDIENCE, "email": PUSH_SA,
                                              "email_verified": True, "iat": now, "exp": now + 3600}).decode()
    resp = push(app, keys, envelope(), token=token)
    assert resp.status_code == 401
    assert stored(app) == []


def test_rotated_google_key_is_picked_up_by_refresh(env, keys):
    app, fetch = env
    assert push(app, keys, envelope(message_id="before")).status_code == 204
    fetch.kids = ["google-key-2"]                    # Google rotated its signing key
    assert push(app, keys, envelope(message_id="after"), token=make_token(keys, kid="google-key-2")).status_code == 204
    assert fetch.calls == 2


@pytest.mark.parametrize("audience,account", [(None, PUSH_SA), (AUDIENCE, None), (None, None)])
def test_unset_auth_config_fails_closed_with_503(env, keys, audience, account):
    app, fetch = env
    app.extensions[VERIFIER_EXTENSION] = PubSubPushVerifier(audience, account, GoogleCertCache(fetch=fetch))
    resp = push(app, keys, envelope())
    assert resp.status_code == 503 and resp.get_json()["code"] == "auth_not_configured"
    assert stored(app) == []


def test_verifier_reads_its_config_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'env.db'}")
    monkeypatch.delenv("PUBSUB_PUSH_AUDIENCE", raising=False)
    monkeypatch.delenv("PUBSUB_PUSH_SERVICE_ACCOUNT", raising=False)
    app = create_app()
    resp = app.test_client().post(URL, json=envelope(), headers={"Authorization": "Bearer x.y.z"})
    assert resp.status_code == 503 and resp.get_json()["code"] == "auth_not_configured"

    monkeypatch.setenv("PUBSUB_PUSH_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("PUBSUB_PUSH_SERVICE_ACCOUNT", PUSH_SA)
    verifier = PubSubPushVerifier.from_env()
    assert (verifier.audience, verifier.service_account) == (AUDIENCE, PUSH_SA)


def test_certificate_outage_returns_503_so_pubsub_retries(env, keys):
    app, _ = env
    app.extensions[VERIFIER_EXTENSION] = PubSubPushVerifier(
        AUDIENCE, PUSH_SA, GoogleCertCache(fetch=FakeFetch(keys, error=CertFetchError("down"))))
    resp = push(app, keys, envelope())
    assert resp.status_code == 503 and resp.get_json()["code"] == "auth_unavailable"
    assert stored(app) == []


# ---------- certificate fetching ----------

class FakeResponse:
    def __init__(self, status_code=200, body=None, cache_control="public, max-age=19000"):
        self.status_code, self._body, self.headers = status_code, body, {"Cache-Control": cache_control}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def get(self, url, timeout):
        self.calls.append((url, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_cert_fetch_retries_with_backoff_then_succeeds():
    import requests
    sleeps = []
    session = FakeSession([requests.ConnectionError("reset"), FakeResponse(503, {}),
                           FakeResponse(200, {"k1": "-----BEGIN CERTIFICATE-----"})])
    certs, ttl = fetch_google_certs(session=session, sleep=sleeps.append)
    assert certs == {"k1": "-----BEGIN CERTIFICATE-----"} and ttl == 19000
    assert len(session.calls) == 3 and all(t == (3.05, 5) for _, t in session.calls)
    assert 0.2 <= sleeps[0] <= 0.3 and 0.4 <= sleeps[1] <= 0.6


def test_cert_fetch_gives_up_after_three_attempts():
    import requests
    session = FakeSession([requests.Timeout("slow")] * 3)
    with pytest.raises(CertFetchError):
        fetch_google_certs(session=session, sleep=lambda _: None)
    assert len(session.calls) == 3


def test_cert_fetch_rejects_unexpected_documents():
    session = FakeSession([FakeResponse(200, ValueError("bad json")), FakeResponse(200, []), FakeResponse(200, {})])
    with pytest.raises(CertFetchError):
        fetch_google_certs(session=session, sleep=lambda _: None)


def test_cert_cache_honors_ttl(keys):
    clock = [1000.0]
    fetch = FakeFetch(keys)
    cache = GoogleCertCache(fetch=fetch, clock=lambda: clock[0])
    cache.get()
    cache.get()
    assert fetch.calls == 1
    clock[0] += 301
    cache.get()
    assert fetch.calls == 2
