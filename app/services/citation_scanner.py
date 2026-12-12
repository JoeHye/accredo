"""Dual-layer citation scanner for SER narratives and exhibits (91 FR 79690 + Title 34 CFR).

scan(text) does, in order:
  1. PII masking (app/services/pii.py, same length, so spans still point into the caller's text).
  2. Layer A, deterministic: the active database registry version (app/services/registry.py) through the
     literal Matcher of app/guidance: identifiers (GEN-22-05, OCTAE Program Memo 24-3, OCR-00046), cited
     Federal Register pages, full titles and curated aliases. Every finding has exact offsets, the
     document's metadata, the notice's rescission rationale, and the authority the notice itself names.
  3. Layer B, semantic: for each flagged document, one query (its title, the notice's rationale, and the
     masked narrative around the citation) against the embedded 34 CFR index (cfr_chunks of the newest
     eCFR snapshot, same embedding model only), restricted to the parts that office's guidance sat
     under where that is known (OCR -> Parts 100/106; OUS/OS -> Parts 600/602/668). Hits are suggestions
     to re-anchor a policy, with their cosine score; they are not a legal determination.

The layers are independent: B never changes A's findings. B only runs when A flagged something, and its
outcome is always stated in `semantic.status`: ok | not_needed | not_configured | index_empty | error.
Nothing falls back silently; an embedding failure is reported (with its code) and A's findings stand.
"""
import logging
import math
import threading
from dataclasses import dataclass, field
from typing import List, Optional

from app import db
from app.guidance import HIGH_RISK, Matcher, surviving_authority
from app.services import pii
from app.services.embeddings import EmbeddingError
from app.services.registry import active_registry

logger = logging.getLogger(__name__)

OFFICE_PARTS = {"OCR": ("100", "106"), "OUS": ("600", "602", "668"), "OS": ("600", "602", "668")}
CONTEXT_CHARS = 250
EXCERPT_CHARS = 320


@dataclass
class SemanticResult:
    status: str
    reason: Optional[str] = None
    ecfr_snapshot_date: Optional[str] = None
    embedding_model: Optional[str] = None
    hits: dict = field(default_factory=dict)    # guidance_id -> [hit, ...]


@dataclass
class ScanOutput:
    notice: dict
    findings: List[dict]
    semantic: SemanticResult
    characters_scanned: int
    pii_masked: dict

    @property
    def flagged_ids(self):
        return sorted({f["guidance_id"] for f in self.findings})

    @property
    def surviving_cfr_refs(self):
        refs = []
        for hits in self.semantic.hits.values():
            for h in hits:
                if h["citation"] not in refs:
                    refs.append(h["citation"])
        return refs


# ---------- layer A ----------

_matcher_cache = {"key": None, "matcher": None}
_matcher_lock = threading.Lock()


def _matcher(entries):
    key = id(entries)
    with _matcher_lock:
        if _matcher_cache["key"] != key:
            _matcher_cache["key"], _matcher_cache["matcher"] = key, Matcher(entries)
        return _matcher_cache["matcher"]


def deterministic_findings(masked_text, notice, entries):
    out = []
    for entry, start, end, how, matched in _matcher(entries).find(masked_text):
        out.append({
            "guidance_id": entry["id"], "match_type": how, "matched_text": matched, "start": start, "end": end,
            "title": entry["title"], "office": entry["office"], "office_name": entry["office_name"],
            "status": notice["status_label"], "rescission": entry["rescission"],
            # Table 2 documents are rescinded by the notice itself; Table 1 ones were rescinded earlier
            # (e.g. OCTAE PM 24-3 by OCTAE PM 25-4) and are only listed in it, so no date is claimed for them.
            "rescission_date": notice["publication_date"] if entry["table"] == 2 else None,
            "notice_table": entry["table"], "notice_citation": notice["citation"],
            "notice_publication_date": notice["publication_date"], "risk_category": HIGH_RISK.get(entry["id"]),
            "rescission_rationale": entry["reason"], "previously_rescinded_by": entry["previously_rescinded_by"],
            "superseded_by": list(entry["superseded_by"]),
            "notice": f"{notice['citation']} (FR Doc. {notice['document_number']}, {notice['publication_date']})",
            "notice_url": notice["url"], "notice_named_authority": surviving_authority(entry),
            "source_urls": list(entry["source_urls"]),
        })
    return out


# ---------- layer B ----------

class SurvivingAuthorityRetriever:
    """Cosine search over the embedded chunks of the newest eCFR snapshot, for one embedding model."""

    _cache = {"key": None, "rows": None}
    _lock = threading.Lock()

    def __init__(self, embedder):
        self.embedder = embedder

    def _index(self):
        from app.models import CfrChunk, CfrSection
        snapshot = db.session.query(db.func.max(CfrSection.ecfr_snapshot_date)).scalar()
        if snapshot is None:
            return None, []
        model = self.embedder.model
        stats = (db.session.query(db.func.count(CfrChunk.id), db.func.max(CfrChunk.id))
                 .join(CfrSection, CfrSection.id == CfrChunk.section_id)
                 .filter(CfrSection.ecfr_snapshot_date == snapshot, CfrChunk.embedding_model == model,
                         CfrChunk.embedding.isnot(None)).one())
        key = (snapshot, model, stats[0], stats[1])
        with self._lock:
            if self._cache["key"] == key:
                return snapshot, self._cache["rows"]
        rows = []
        q = (db.session.query(CfrChunk, CfrSection)
             .join(CfrSection, CfrSection.id == CfrChunk.section_id)
             .filter(CfrSection.ecfr_snapshot_date == snapshot, CfrChunk.embedding_model == model,
                     CfrChunk.embedding.isnot(None)))
        for chunk, section in q:
            vec = chunk.embedding
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            body = chunk.text.split("\n", 1)[1] if "\n" in chunk.text else chunk.text
            rows.append({"vec": [x / norm for x in vec], "citation": section.citation, "heading": section.heading,
                         "part": section.part, "subpart": section.subpart,
                         "effective_date": section.effective_date.isoformat() if section.effective_date else None,
                         "pending_amendments": list(section.pending_amendments),
                         "excerpt": body[:EXCERPT_CHARS]})
        with self._lock:
            self._cache["key"], self._cache["rows"] = key, rows
        return snapshot, rows

    def search(self, queries, top_k):
        """queries: [(key, text, parts or None)] -> SemanticResult with hits[key]."""
        snapshot, rows = self._index()
        if snapshot is None or not rows:
            return SemanticResult(status="index_empty",
                                  reason="No embedded 34 CFR sections; run scripts/ingest_cfr.py",
                                  embedding_model=self.embedder.model,
                                  ecfr_snapshot_date=snapshot.isoformat() if snapshot else None)
        vectors = self.embedder.embed([q[1] for q in queries], task="RETRIEVAL_QUERY")
        result = SemanticResult(status="ok", ecfr_snapshot_date=snapshot.isoformat(),
                                embedding_model=self.embedder.model)
        for (key, _, parts), qv in zip(queries, vectors):
            qn = math.sqrt(sum(x * x for x in qv)) or 1.0
            qv = [x / qn for x in qv]
            scored = []
            for r in rows:
                if parts and r["part"] not in parts:
                    continue
                scored.append((sum(a * b for a, b in zip(qv, r["vec"])), r))
            scored.sort(key=lambda t: -t[0])
            hits, seen = [], set()
            for score, r in scored:
                if r["citation"] in seen:
                    continue
                seen.add(r["citation"])
                hits.append({"citation": r["citation"], "heading": r["heading"], "part": r["part"],
                             "subpart": r["subpart"], "score": round(score, 4), "effective_date": r["effective_date"],
                             "ecfr_snapshot_date": snapshot.isoformat(),
                             "pending_amendments": r["pending_amendments"], "excerpt": r["excerpt"]})
                if len(hits) >= top_k:
                    break
            result.hits[key] = hits
        return result


def _query_for(finding, masked_text):
    lo = max(0, finding["start"] - CONTEXT_CHARS)
    hi = min(len(masked_text), finding["end"] + CONTEXT_CHARS)
    return (f"{finding['title']}. Rescinded because: {finding['rescission_rationale']} "
            f"Institution's narrative: {masked_text[lo:hi]}")


def scan(text, retriever=None, top_k=3):
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    notice, entries = active_registry()
    clean = pii.sanitize(text)
    findings = deterministic_findings(clean.text, notice, entries)
    if not findings:
        semantic = SemanticResult(status="not_needed", reason="No rescinded guidance was cited")
    elif retriever is None:
        semantic = SemanticResult(status="not_configured", reason="No embedding service is configured")
    else:
        queries, done = [], set()
        for f in findings:
            if f["guidance_id"] in done:
                continue
            done.add(f["guidance_id"])
            queries.append((f["guidance_id"], _query_for(f, clean.text), OFFICE_PARTS.get(f["office"])))
        try:
            semantic = retriever.search(queries, top_k)
        except EmbeddingError as e:
            logger.error(f"Surviving-authority retrieval failed ({e.code}): {e.message}")
            semantic = SemanticResult(status="error", reason=f"{e.code}: {e.message}",
                                      embedding_model=retriever.embedder.model)
    return ScanOutput(notice=notice, findings=findings, semantic=semantic, characters_scanned=len(text),
                      pii_masked=dict(clean.counts))
