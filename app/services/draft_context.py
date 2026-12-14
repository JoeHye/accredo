"""Context for the AI Draft-Assist prompt (POST /api/applications/<id>/responses/<criterion_id>/draft).

gather(...) collects, for one criterion of one application:
  * the institution profile (app/grounding.py), as labeled facts;
  * the exhibits uploaded in that criterion's subsection: filename, size and upload date, plus a PII-masked text
    excerpt for PDF/DOCX files (app/services/exhibit_text.py; images and .doc are metadata only);
  * related non-empty answers: the same subsection, then Section I (institutional profile and
    management), each cut to ANSWER_CHARS;
  * the most relevant sections of the embedded Title 34 CFR index for the question (the citation
    scanner's retriever), and the 91 FR 79690 notice with the high-risk rescinded documents the model
    must not cite.

Every source reports its outcome in `summary` (returned to the browser as `context`), so a missing piece
is visible rather than silently left out: an exhibit that could not be read says why, and the CFR lookup
says ok / not_configured / index_empty / error. A failed CFR lookup or exhibit read never blocks the draft.
"""
import logging
from dataclasses import dataclass, field
from typing import List, Optional

from app.services import pii
from app.services.registry import RegistryError

logger = logging.getLogger(__name__)

ANSWER_CHARS = 400
MAX_SAME_SUBSECTION = 6
MAX_SECTION_I = 6
MAX_EXHIBITS = 3
EXHIBIT_EXCERPT_CHARS = 1500
CFR_TOP_K = 4
CFR_EXCERPT_CHARS = 600
TEXT_EXHIBIT_TYPES = ("pdf", "docx")


@dataclass
class DraftContext:
    facts: List[str] = field(default_factory=list)
    exhibits: List[dict] = field(default_factory=list)
    same_subsection: List[dict] = field(default_factory=list)
    section_one: List[dict] = field(default_factory=list)
    cfr_status: str = "not_needed"
    cfr_reason: Optional[str] = None
    cfr_hits: List[dict] = field(default_factory=list)
    notice: Optional[dict] = None
    prohibited: List[dict] = field(default_factory=list)
    registry_status: str = "ok"

    @property
    def summary(self):
        return {
            "profile_facts": len(self.facts),
            "exhibits": [{"filename": e["filename"], "text": e["text_status"]} for e in self.exhibits],
            "related_answers": {"same_subsection": len(self.same_subsection), "section_i": len(self.section_one)},
            "cfr": {"status": self.cfr_status, "reason": self.cfr_reason,
                    "citations": [h["citation"] for h in self.cfr_hits]},
            "rescinded_guidance_notice": self.notice["citation"] if self.notice else None,
            "registry": self.registry_status,
            "prohibited_guidance_ids": [p["id"] for p in self.prohibited],
        }


def _cut(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def related_answers(db, application, criterion):
    from app.models import Criterion, Response
    rows = (db.session.query(Response, Criterion)
            .join(Criterion, Criterion.id == Response.criterion_id)
            .filter(Response.application_id == application.id,
                    Response.criterion_id != criterion.id,
                    Response.narrative_text.isnot(None))
            .order_by(Criterion.sort_order, Criterion.id).all())
    same, section_one = [], []
    for resp, crit in rows:
        if not (resp.narrative_text or "").strip():
            continue
        item = {"criterion_id": crit.id, "section_code": crit.section_code,
                "subsection_code": crit.subsection_code, "question": _cut(crit.question_text, 200),
                "answer": _cut(resp.narrative_text, ANSWER_CHARS)}
        if crit.section_code == criterion.section_code and crit.subsection_code == criterion.subsection_code:
            if len(same) < MAX_SAME_SUBSECTION:
                same.append(item)
        elif crit.section_code == "I" and len(section_one) < MAX_SECTION_I:
            section_one.append(item)
    return same, section_one


def exhibits_for(db, application, criterion, read_text):
    """Exhibits uploaded in the criterion's subsection (files attach to exhibit-type questions, drafts are
    for narrative ones, so the subsection is the unit that links them), newest first."""
    from app.models import Criterion, EvidenceDocument, Response
    from app.services.exhibit_text import ExhibitTextError
    docs = (db.session.query(EvidenceDocument, Criterion)
            .join(Response, Response.id == EvidenceDocument.response_id)
            .join(Criterion, Criterion.id == Response.criterion_id)
            .filter(Response.application_id == application.id,
                    Criterion.section_code == criterion.section_code,
                    Criterion.subsection_code == criterion.subsection_code
                    if criterion.subsection_code is not None else Criterion.subsection_code.is_(None))
            .order_by(EvidenceDocument.uploaded_at.desc(), EvidenceDocument.id.desc()).all())
    out = []
    for doc, crit in docs[:MAX_EXHIBITS]:
        item = {"id": doc.id, "filename": doc.filename, "size_bytes": doc.file_size_bytes,
                "uploaded_at": doc.uploaded_at.date().isoformat() if doc.uploaded_at else None,
                "criterion_item": crit.item_number, "excerpt": None, "text_status": "metadata_only"}
        ext = doc.filename.rsplit(".", 1)[-1].lower() if "." in doc.filename else ""
        if ext in TEXT_EXHIBIT_TYPES:
            try:
                item["excerpt"] = _cut(pii.sanitize(read_text(doc)).text, EXHIBIT_EXCERPT_CHARS)
                item["text_status"] = "excerpt"
            except ExhibitTextError as e:
                logger.warning(f"Draft context: exhibit {doc.id} text unavailable ({e.code})")
                item["text_status"] = f"unavailable: {e.code}"
        out.append(item)
    if len(docs) > MAX_EXHIBITS:
        logger.info(f"Draft context: {len(docs) - MAX_EXHIBITS} older exhibit(s) in subsection "
                    f"{criterion.section_code}.{criterion.subsection_code} left out")
    return out


def cfr_references(criterion, retriever):
    """(status, reason, hits) from the embedded 34 CFR index for this question."""
    from app.services.embeddings import EmbeddingError
    if retriever is None:
        return "not_configured", "No embedding service is configured", []
    query = f"{criterion.section_name or ''} {criterion.subsection_name or ''}: {criterion.question_text}".strip()
    try:
        result = retriever.search([("q", query, None)], CFR_TOP_K)
    except EmbeddingError as e:
        logger.error(f"Draft context: 34 CFR retrieval failed ({e.code}): {e.message}")
        return "error", f"{e.code}: {e.message}", []
    hits = [dict(h, excerpt=_cut(h["excerpt"], CFR_EXCERPT_CHARS)) for h in result.hits.get("q", [])]
    return result.status, result.reason, hits


def prohibited_guidance():
    """(notice, [high-risk rescinded entries]) from the active database registry version."""
    from app.guidance import HIGH_RISK
    from app.services.registry import active_registry
    notice, entries = active_registry()
    by_id = {e["id"]: e for e in entries}
    items = []
    for gid in HIGH_RISK:
        e = by_id.get(gid)
        if e:
            items.append({"id": gid, "title": e["title"], "office": e["office"],
                          "identifiers": list(e["identifiers"])[:3], "superseded_by": list(e["superseded_by"])})
    return notice, items


def gather(db, application, criterion, portfolio, retriever, read_text):
    from app.grounding import facts_for_prompt, profile_of
    ctx = DraftContext()
    ctx.facts = facts_for_prompt(profile_of(portfolio)) if portfolio else []
    ctx.same_subsection, ctx.section_one = related_answers(db, application, criterion)
    ctx.exhibits = exhibits_for(db, application, criterion, read_text)
    ctx.cfr_status, ctx.cfr_reason, ctx.cfr_hits = cfr_references(criterion, retriever)
    try:
        ctx.notice, ctx.prohibited = prohibited_guidance()
    except RegistryError as e:
        logger.error(f"Draft context: rescinded-guidance registry unavailable: {e}")
        ctx.registry_status = "unavailable"
    return ctx


ANTI_FABRICATION = (
    "Use only names, dates, numbers, programs and locations that appear in the institution profile, exhibits "
    "or answers above. Never invent or guess at: dollar amounts, staff or faculty names, specific dates, "
    "percentages or statistics, policy or regulation citations, or page/document references. Where specific "
    "information is needed but not provided, write a bracketed placeholder such as '[specific amount]' "
    "rather than a plausible-sounding value."
)


def build_prompt(criterion, sub_criteria, ctx, tone_instruction, guidance_mode):
    """The full Draft-Assist prompt. Pure: everything it uses is passed in."""
    blocks = [
        "You are an expert compliance consultant assisting an educational institution in drafting its ACCSC "
        "accreditation Self-Evaluation Report (SER).",
        ("This question asks for external regulatory, statutory, or state-specific legal facts that Accredo's "
         "internal data cannot supply." if guidance_mode else
         "Write a professional, thorough starting narrative answer for the following accreditation criterion, "
         "grounded in the institution's own facts below."),
        f"Criterion ({criterion.section_code}{('.' + criterion.subsection_code) if criterion.subsection_code else ''}"
        f" item {criterion.item_number}): {criterion.question_text}",
    ]
    if sub_criteria:
        blocks.append("Sub-criteria to address:\n" + "\n".join(f"- Item {sc.item_number}: {sc.question_text}"
                                                               for sc in sub_criteria))
    if ctx.facts:
        blocks.append("INSTITUTION PROFILE (facts supplied by the school):\n" + "\n".join(f"- {f}" for f in ctx.facts))
    else:
        blocks.append("INSTITUTION PROFILE: none supplied yet. Use placeholders such as [Institution Name].")
    if ctx.exhibits:
        lines = []
        for e in ctx.exhibits:
            head = (f"- {e['filename']} (item {e['criterion_item']}, {round((e['size_bytes'] or 0) / 1024)} KB, "
                    f"uploaded {e['uploaded_at'] or 'unknown'})")
            if e["excerpt"]:
                head += f"\n  Excerpt (personal data masked): {e['excerpt']}"
            elif e["text_status"] != "metadata_only":
                head += f"\n  (text not available: {e['text_status'].split(': ', 1)[-1]})"
            lines.append(head)
        blocks.append("EXHIBITS UPLOADED IN THIS SUBSECTION (reference them by filename where relevant):\n"
                      + "\n".join(lines))
    if ctx.same_subsection:
        blocks.append("RELATED ANSWERS ALREADY GIVEN IN THIS SUBSECTION (stay consistent with them):\n" + "\n".join(
            f"- [{a['question']}]: {a['answer']}" for a in ctx.same_subsection))
    if ctx.section_one:
        blocks.append("SECTION I ANSWERS (institutional profile and management; stay consistent):\n" + "\n".join(
            f"- [{a['question']}]: {a['answer']}" for a in ctx.section_one))
    if ctx.cfr_hits:
        snap = ctx.cfr_hits[0].get("ecfr_snapshot_date")
        blocks.append(
            f"BINDING FEDERAL REGULATIONS (Title 34 CFR, eCFR as of {snap}; cite these by section number when a "
            "federal requirement is relevant, and only these):\n" + "\n".join(
                f"- {h['citation']} {h['heading']}: {h['excerpt']}" for h in ctx.cfr_hits))
    if ctx.notice:
        prohibited = "\n".join(
            f"- {p['id']}: {p['title']}" + (f" (identifiers: {', '.join(p['identifiers'])})" if p["identifiers"] else "")
            for p in ctx.prohibited)
        blocks.append(
            f"RESCINDED GUIDANCE: the Department of Education rescinded {ctx.notice['stated_count']} guidance "
            f"documents in {ctx.notice['citation']} (FR Doc. {ctx.notice['document_number']}, "
            f"{ctx.notice['publication_date']}). Do not cite, quote or rely on any of them, including Dear "
            "Colleague Letters, OCTAE Program Memoranda and OCR guidance listed there. Cite the statute, the "
            "34 CFR section, or the ACCSC Standards of Accreditation instead. High-risk examples:\n" + prohibited)
    blocks.append(f"Tone guidance: {tone_instruction}")
    if guidance_mode:
        blocks.append(
            "Instructions:\n"
            "- Do not attempt to draft an answer. Instead, generate a short bulleted 'what to research and include' "
            "guidance list (3-5 bullets) specific to this question.\n"
            "- Explicitly do NOT invent or guess at any actual regulation, citation, or legal requirement; only "
            "describe the SHAPE of information needed. You may point to the 34 CFR sections listed above.\n"
            f"- {ANTI_FABRICATION}")
    else:
        blocks.append(
            "Instructions:\n"
            "- Write in the institution's voice using the profile facts above; keep it editable.\n"
            f"- {ANTI_FABRICATION}\n"
            "- Provide structured paragraphs that the compliance team can review, refine, and complete.")
    return "\n\n".join(blocks)
