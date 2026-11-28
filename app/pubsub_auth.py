"""Verify the OIDC token Google Cloud Pub/Sub attaches to authenticated push requests.

Pub/Sub signs a Google ID token for the subscription's push service account and sends it as
`Authorization: Bearer <jwt>`. We check the signature against Google's published certificates,
the audience (PUBSUB_PUSH_AUDIENCE), the issuer, and that `email` is the expected, verified
service account (PUBSUB_PUSH_SERVICE_ACCOUNT). Either setting unset means every request is
refused (fail closed).

Certificates are cached for their Cache-Control max-age and refetched once when a token names
a key id the cache doesn't have (Google rotates keys). Fetching uses a timeout and a short
retry with exponential backoff and jitter; a fetch that still fails is a CertFetchError, which
the route answers with 503 so Pub/Sub retries the delivery.
"""
import base64
import json
import logging
import os
import random
import re
import threading
import time

import requests
from google.auth import exceptions as google_auth_exceptions
from google.auth import jwt as google_jwt

logger = logging.getLogger(__name__)

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v1/certs"
GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
CLOCK_SKEW_SECONDS = 10
FETCH_TIMEOUT = (3.05, 5)  # connect, read (seconds)
FETCH_ATTEMPTS = 3
FETCH_BACKOFF_BASE = 0.25  # seconds; 0.25, 0.5 between the three attempts, +/-20% jitter
DEFAULT_CERT_TTL = 300
MIN_CERT_TTL = 60
MAX_CERT_TTL = 24 * 3600


class AuthNotConfiguredError(Exception):
    """PUBSUB_PUSH_AUDIENCE or PUBSUB_PUSH_SERVICE_ACCOUNT is unset."""


class CertFetchError(Exception):
    """Google's signing certificates could not be fetched (transient; retry the delivery)."""


class TokenRejectedError(Exception):
    """The request's token is missing, malformed, badly signed, or for the wrong caller."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _backoff(attempt):
    delay = FETCH_BACKOFF_BASE * (2 ** attempt)
    return delay * random.uniform(0.8, 1.2)


def _max_age(cache_control):
    match = re.search(r"max-age=(\d+)", cache_control or "")
    ttl = int(match.group(1)) if match else DEFAULT_CERT_TTL
    return max(MIN_CERT_TTL, min(ttl, MAX_CERT_TTL))


def fetch_google_certs(session=None, url=GOOGLE_CERTS_URL, sleep=time.sleep):
    """Return ({kid: pem}, ttl_seconds). Raises CertFetchError after FETCH_ATTEMPTS failures."""
    http = session or requests
    last_error = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            resp = http.get(url, timeout=FETCH_TIMEOUT)
            if resp.status_code != 200:
                raise CertFetchError(f"HTTP {resp.status_code} from the certificate endpoint")
            certs = resp.json()
            if not isinstance(certs, dict) or not certs or not all(isinstance(v, str) for v in certs.values()):
                raise CertFetchError("certificate endpoint returned an unexpected document")
            return certs, _max_age(resp.headers.get("Cache-Control"))
        except (requests.RequestException, ValueError, CertFetchError) as e:
            last_error = e
            logger.warning(json.dumps({"event": "pubsub_oidc_cert_fetch_failed", "attempt": attempt + 1,
                                       "of": FETCH_ATTEMPTS, "error_type": type(e).__name__}))
            if attempt + 1 < FETCH_ATTEMPTS:
                sleep(_backoff(attempt))
    raise CertFetchError(f"could not fetch Google signing certificates: {type(last_error).__name__}")


class GoogleCertCache:
    def __init__(self, fetch=fetch_google_certs, clock=time.monotonic):
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._certs = None
        self._expires_at = 0.0

    def get(self, force_refresh=False):
        with self._lock:
            if force_refresh or self._certs is None or self._clock() >= self._expires_at:
                certs, ttl = self._fetch()
                self._certs = certs
                self._expires_at = self._clock() + ttl
            return self._certs


def _unverified_kid(token):
    try:
        header_b64 = token.split(".", 1)[0]
        header = json.loads(base64.urlsafe_b64decode(header_b64 + "=" * (-len(header_b64) % 4)))
    except (ValueError, IndexError) as e:
        raise TokenRejectedError("malformed_token", "Bearer token is not a JWT") from e
    if not isinstance(header, dict):
        raise TokenRejectedError("malformed_token", "Bearer token is not a JWT")
    return header.get("kid")


class PubSubPushVerifier:
    def __init__(self, audience, service_account, cert_cache=None):
        self.audience = audience
        self.service_account = service_account
        self.cert_cache = cert_cache or GoogleCertCache()

    @classmethod
    def from_env(cls, cert_cache=None):
        return cls(os.environ.get("PUBSUB_PUSH_AUDIENCE", "").strip() or None,
                   os.environ.get("PUBSUB_PUSH_SERVICE_ACCOUNT", "").strip() or None,
                   cert_cache=cert_cache)

    def verify(self, authorization_header):
        """Return the verified claims. Raises AuthNotConfiguredError, TokenRejectedError or CertFetchError."""
        if not self.audience or not self.service_account:
            raise AuthNotConfiguredError("PUBSUB_PUSH_AUDIENCE and PUBSUB_PUSH_SERVICE_ACCOUNT must both be set")
        scheme, _, token = (authorization_header or "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise TokenRejectedError("missing_token", "Authorization: Bearer <token> is required")

        kid = _unverified_kid(token)
        certs = self.cert_cache.get()
        if kid is not None and kid not in certs:
            certs = self.cert_cache.get(force_refresh=True)  # key rotation
        try:
            claims = google_jwt.decode(token, certs=certs, audience=self.audience,
                                       clock_skew_in_seconds=CLOCK_SKEW_SECONDS)
        except (ValueError, google_auth_exceptions.GoogleAuthError) as e:
            raise TokenRejectedError("invalid_token", f"token verification failed: {type(e).__name__}") from e

        if claims.get("iss") not in GOOGLE_ISSUERS:
            raise TokenRejectedError("invalid_issuer", "token was not issued by Google")
        email = claims.get("email")
        if not isinstance(email, str) or email.lower() != self.service_account.lower():
            raise TokenRejectedError("wrong_service_account", "token is for a different service account")
        if claims.get("email_verified") is not True:
            raise TokenRejectedError("unverified_email", "token email is not verified")
        return claims
