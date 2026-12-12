"""Load and verify the 91 FR 79690 rescinded-guidance registry.

    python scripts/load_rescinded_registry.py            # seed if empty (idempotent), then verify the DB rows
    python scripts/load_rescinded_registry.py --verify-fr               # also check against the live Federal Register
    python scripts/load_rescinded_registry.py --verify-fr --offline     # same check against tests/fixtures/federal_register

The Federal Register check compares the notice metadata (document number, citation, publication date, title,
agency) with the seed, and the SHA-256 of the notice's raw text with the hash the seed was built from. It never
rewrites the seed: a mismatch exits 1 and says what differs (rebuild with scripts/build_rescinded_guidance.py).
PostgreSQL is seeded by migration 0005; on PostgreSQL this script only verifies.
"""
import argparse
import hashlib
import logging
import os
import random
import sys

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from app.services import retry  # noqa: E402

FR_API = "https://www.federalregister.gov/api/v1/documents/{number}.json"
FIXTURES = os.path.join(REPO, "tests", "fixtures", "federal_register")
SOURCE_TEXT = os.path.join(REPO, "app", "guidance", "sources", "fr-2026-24677.txt")
TIMEOUT = (10, 60)
logger = logging.getLogger("load_rescinded_registry")


class FederalRegisterError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _get(url, session, rng, sleep):
    """GET with 2/4/8 s +/-20% backoff on 429/5xx/connection errors; a 429 Retry-After is honored (<= 60 s)."""
    delays = retry.delays(rng)
    for attempt in range(len(delays) + 1):
        try:
            r = session.get(url, timeout=TIMEOUT, headers={"Accept-Encoding": "gzip"})
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == len(delays):
                raise FederalRegisterError("unavailable", f"{url}: {type(exc).__name__}") from exc
            wait = delays[attempt]
        else:
            if r.status_code == 200:
                return r
            if r.status_code != 429 and r.status_code < 500:
                raise FederalRegisterError("http_error", f"Federal Register returned HTTP {r.status_code} for {url}")
            if attempt == len(delays):
                raise FederalRegisterError("unavailable", f"Federal Register returned HTTP {r.status_code} for {url}")
            wait = delays[attempt]
            if r.status_code == 429 and r.headers.get("Retry-After", "").isdigit():
                wait = min(float(r.headers["Retry-After"]), 60.0)
        logger.warning(f"{url} attempt {attempt + 1} failed; retrying in {wait:.1f}s")
        sleep(wait)


def fetch_notice(number, offline=False, session=None, rng=None, sleep=None):
    """(metadata dict, raw text) for an FR document, from the API or the offline fixture."""
    if offline:
        import json
        path = os.path.join(FIXTURES, f"{number}.json")
        if not os.path.exists(path):
            raise FederalRegisterError("fixture_missing", f"no fixture {path}")
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        with open(SOURCE_TEXT, encoding="utf-8") as f:
            return meta, f.read()
    session = session or requests.Session()
    rng, sleep = rng or random.random, sleep or retry.sleep
    r = _get(FR_API.format(number=number), session, rng, sleep)
    try:
        meta = r.json()
        raw_url = meta["raw_text_url"]
    except (ValueError, KeyError, TypeError) as exc:
        raise FederalRegisterError("bad_response", f"Federal Register JSON for {number} is malformed") from exc
    return meta, _get(raw_url, session, rng, sleep).text


def compare(seed, meta, raw_text):
    """List of human-readable differences between the seed and the Federal Register record."""
    n = seed["notice"]
    problems = []
    for key in ("document_number", "citation", "publication_date", "title"):
        if str(meta.get(key)) != str(n[key]):
            problems.append(f"{key}: seed {n[key]!r}, Federal Register {meta.get(key)!r}")
    agencies = {a.get("name") for a in meta.get("agencies") or []}
    if "Education Department" not in agencies:
        problems.append(f"agency: Federal Register lists {sorted(agencies)}, expected Education Department")
    digest = hashlib.sha256(raw_text.replace("\r\n", "\n").encode("utf-8")).hexdigest()
    if digest != seed["source_sha256"]:
        problems.append(f"notice text SHA-256 {digest} differs from the seed's source {seed['source_sha256']}")
    return problems


def verify_db():
    """Differences between the active DB registry and the seed (empty list = identical)."""
    from app.services import registry
    seed = registry.load_seed()
    notice, entries = registry.active_registry()
    problems = []
    if notice["document_number"] != seed["notice"]["document_number"]:
        problems.append(f"active registry is {notice['document_number']}")
    want = {e["id"]: e for e in seed["entries"]}
    got = {e["id"]: e for e in entries}
    for gid in sorted(want.keys() - got.keys()):
        problems.append(f"missing entry {gid}")
    for gid in sorted(got.keys() - want.keys()):
        problems.append(f"unexpected entry {gid}")
    for gid in sorted(want.keys() & got.keys()):
        for key in ("table", "row", "office", "title", "identifiers", "reason", "superseded_by"):
            if want[gid][key] != got[gid][key]:
                problems.append(f"{gid}.{key} differs from the seed")
    return problems


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--verify-fr", action="store_true", help="also verify against the Federal Register")
    p.add_argument("--offline", action="store_true", help="use tests/fixtures/federal_register for --verify-fr")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    from app import create_app, db
    from app.services import registry
    app = create_app()
    problems = []
    with app.app_context():
        if db.engine.dialect.name == "sqlite":
            # create_app() already seeds an empty SQLite database; this call is the idempotent backstop.
            registry.seed_if_empty()
            print("SQLite: registry seeded (idempotent; existing rows are never rewritten)")
        else:
            print("PostgreSQL: rows come from migration 0005; verifying only")
        problems += verify_db()
        seed = registry.load_seed()
        print(f"registry {seed['notice']['citation']}: {len(seed['entries'])} entries in seed; "
              f"DB {'matches' if not problems else 'DIFFERS'}")
    if args.verify_fr:
        try:
            meta, raw = fetch_notice(seed["notice"]["document_number"], offline=args.offline)
        except FederalRegisterError as exc:
            print(f"ERROR Federal Register {exc.code}: {exc}", file=sys.stderr)
            return 1
        fr = compare(seed, meta, raw)
        print(f"Federal Register ({'offline fixture' if args.offline else 'live'}): "
              f"{'matches' if not fr else 'DIFFERS'}")
        problems += fr
    for line in problems:
        print(f"  - {line}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
