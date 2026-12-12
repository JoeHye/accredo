"""The versioned rescinded-guidance registry in the database (rescinded_guidance_* tables).

PostgreSQL gets its rows from migration 0005. SQLite (local runs, tests) builds its schema with
create_all(), so create_app() calls `seed_if_empty()`, which loads the same seed file under the same
SHA-256 pin. `active_registry()` returns the newest active version and its entries as plain dicts,
cached per process until the active version changes.
"""
import hashlib
import json
import logging
import os
import threading
from datetime import date

from app import db
from app.models import RescindedGuidanceEntry, RescindedGuidanceRegistry

logger = logging.getLogger(__name__)

SEED_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data",
                         "rescinded_guidance_91fr79690.json")
SEED_SHA256 = "738681ddb7e194580aea3bb0ff0123505f2c446c73473164997730829c030b38"  # = migration 0005


class RegistryError(Exception):
    pass


def load_seed():
    with open(SEED_PATH, "rb") as f:
        raw = f.read().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != SEED_SHA256:
        raise RegistryError(f"{SEED_PATH} has SHA-256 {digest}, expected {SEED_SHA256}")
    return json.loads(raw.decode("utf-8"))


def seed_if_empty():
    if db.session.query(RescindedGuidanceRegistry.id).first() is not None:
        return False
    data = load_seed()
    n = data["notice"]
    reg = RescindedGuidanceRegistry(
        notice_document_number=n["document_number"], citation=n["citation"], title=n["title"],
        publication_date=date.fromisoformat(n["publication_date"]), notice_url=n["url"],
        stated_count=n["stated_count"], source_sha256=SEED_SHA256, status_label=data["status_label"], active=True)
    db.session.add(reg)
    db.session.flush()
    for e in data["entries"]:
        db.session.add(RescindedGuidanceEntry(
            registry_id=reg.id, guidance_id=e["id"], notice_table=e["table"], notice_row=e["row"],
            office=e["office"], office_name=e["office_name"], title=e["title"], identifiers=list(e["identifiers"]),
            rescission=e["rescission"], previously_rescinded_by=e["previously_rescinded_by"],
            superseded_by=list(e["superseded_by"]), reason=e["reason"], source_urls=list(e["source_urls"])))
    db.session.commit()
    logger.info(f"Seeded rescinded-guidance registry {n['document_number']} with {len(data['entries'])} entries")
    return True


_cache = {"key": None, "value": None}
_lock = threading.Lock()


def active_registry():
    """(notice dict, [entry dict, ...]) for the newest active registry version; RegistryError if none."""
    reg = (RescindedGuidanceRegistry.query.filter_by(active=True)
           .order_by(RescindedGuidanceRegistry.publication_date.desc(), RescindedGuidanceRegistry.id.desc()).first())
    if reg is None:
        raise RegistryError("No active rescinded-guidance registry is loaded")
    key = (reg.id, reg.source_sha256, reg.loaded_at)
    with _lock:
        if _cache["key"] == key:
            return _cache["value"]
    rows = (RescindedGuidanceEntry.query.filter_by(registry_id=reg.id)
            .order_by(RescindedGuidanceEntry.notice_table, RescindedGuidanceEntry.notice_row).all())
    if len(rows) != reg.stated_count:
        raise RegistryError(f"Registry {reg.notice_document_number} has {len(rows)} entries; "
                            f"the notice lists {reg.stated_count}")
    notice = {"document_number": reg.notice_document_number, "citation": reg.citation, "title": reg.title,
              "publication_date": reg.publication_date.isoformat(), "url": reg.notice_url,
              "stated_count": reg.stated_count, "status_label": reg.status_label}
    entries = [{"id": r.guidance_id, "table": r.notice_table, "row": r.notice_row, "office": r.office,
                "office_name": r.office_name, "title": r.title, "identifiers": list(r.identifiers),
                "rescission": r.rescission, "previously_rescinded_by": r.previously_rescinded_by,
                "superseded_by": list(r.superseded_by), "reason": r.reason, "source_urls": list(r.source_urls)}
               for r in rows]
    value = (notice, entries)
    with _lock:
        _cache["key"], _cache["value"] = key, value
    return value
