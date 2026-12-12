"""Title 34 CFR from the eCFR versioner API into normalized Markdown sections and embedded chunks.

    EcfrClient            GETs titles.json, full/<date>/title-34.xml?part=N, versions/title-34.json?part=N
                          and structure/<date>/title-34.json; or reads the same files from a fixtures folder.
    parse_part()          one part's XML -> SectionRecord per section/appendix, deterministic Markdown
    chunk_section()       paragraphs packed into chunks of <= MAX_CHUNK_CHARS that never cross a section
    ingest()              fetch, parse, upsert cfr_sections/cfr_chunks, embed; one commit per part

Hierarchy kept on every section: Title -> Subtitle -> Chapter -> (Subchapter: none in Title 34 today) ->
Part -> Subpart -> (subject group) -> Section, and the citation "34 CFR § 602.22".

`effective_date` is the date of the section's latest substantive eCFR version on or before the snapshot
date, ignoring the versions eCFR creates on the day it adds a pending-amendment link (the text did not
change then); `ecfr_snapshot_date` is the eCFR issue date the text was taken from. eCFR's "Link to an amendment
published at ..." notes (amendments published but not yet in force, e.g. 91 FR 68723 for Part 602,
effective 2027-07-01) are kept in `pending_amendments`; the text stored is the text in force.

Network: every request retries 429/5xx/connection errors/timeouts on the 2s/4s/8s schedule
(app/services/retry.py; a 429 Retry-After is used as given, capped at 60 s); any other 4xx raises
EcfrError at once. No silent fallback: a part with no sections, or a failed embedding batch, raises and
that part's whole commit is rolled back.
"""
import hashlib
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional

import requests

from app.services import retry

logger = logging.getLogger(__name__)

BASE_URL = "https://www.ecfr.gov"
USER_AGENT = "accredo-cfr-ingestor/1.0"
REQUEST_TIMEOUT = (10, 60)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER = 60.0
TITLE = 34
PRIORITY_PARTS = ("600", "602", "668")
OPTIONAL_PARTS = ("106", "100")
MAX_CHUNK_CHARS = 1800


class EcfrError(Exception):
    """code: http_error, unavailable, bad_response, empty_part, fixture_missing."""

    def __init__(self, code, message, status=None, url=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.url = url


# ---------- client ----------

class EcfrClient:
    def __init__(self, base_url=BASE_URL, session=None, fixtures_dir=None):
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.fixtures_dir = fixtures_dir

    def _fixture(self, name):
        path = os.path.join(self.fixtures_dir, name)
        if not os.path.exists(path):
            raise EcfrError("fixture_missing", f"eCFR fixture {name} not found in {self.fixtures_dir}")
        with open(path, encoding="utf-8") as f:
            return f.read()

    def _get(self, path, params=None):
        url = f"{self.base_url}{path}"
        waits = retry.delays()
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = self.session.get(url, params=params, timeout=REQUEST_TIMEOUT,
                                        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
            except (requests.ConnectionError, requests.Timeout) as e:
                if attempt <= len(waits):
                    logger.warning(f"eCFR {path} {type(e).__name__} (attempt {attempt}); retrying")
                    retry.sleep(waits[attempt - 1])
                    continue
                raise EcfrError("unavailable", f"eCFR unreachable after {attempt} attempts: {type(e).__name__}",
                                url=url) from e
            if resp.status_code == 200:
                return resp.text
            if resp.status_code in RETRYABLE_STATUS and attempt <= len(waits):
                wait = waits[attempt - 1]
                if resp.status_code == 429:
                    try:
                        wait = min(float(resp.headers.get("Retry-After", "")), MAX_RETRY_AFTER)
                    except ValueError:
                        pass
                logger.warning(f"eCFR {path} HTTP {resp.status_code} (attempt {attempt}); retrying in {wait:.1f}s")
                retry.sleep(wait)
                continue
            code = "unavailable" if resp.status_code in RETRYABLE_STATUS else "http_error"
            raise EcfrError(code, f"eCFR returned HTTP {resp.status_code} for {path}", status=resp.status_code,
                            url=url)

    def _json(self, text, what):
        try:
            return json.loads(text)
        except ValueError as e:
            raise EcfrError("bad_response", f"eCFR {what} is not valid JSON") from e

    def title_info(self, title=TITLE):
        text = self._fixture("titles.json") if self.fixtures_dir else self._get("/api/versioner/v1/titles.json")
        for t in self._json(text, "titles.json").get("titles", []):
            if t.get("number") == title:
                return t
        raise EcfrError("bad_response", f"eCFR titles.json has no Title {title}")

    def part_xml(self, part, on, title=TITLE):
        if self.fixtures_dir:
            return self._fixture(f"part-{part}.xml")
        return self._get(f"/api/versioner/v1/full/{on.isoformat()}/title-{title}.xml", params={"part": part})

    def part_versions(self, part, title=TITLE):
        text = (self._fixture(f"versions-{part}.json") if self.fixtures_dir
                else self._get(f"/api/versioner/v1/versions/title-{title}.json", params={"part": part}))
        return self._json(text, f"versions for part {part}")

    def structure(self, on, title=TITLE):
        text = (self._fixture("structure.json") if self.fixtures_dir
                else self._get(f"/api/versioner/v1/structure/{on.isoformat()}/title-{title}.json"))
        return self._json(text, "structure")


def part_ancestry(structure, part):
    """[{"level", "identifier", "label"}] from the title down to (not including) the part."""
    def walk(node, path):
        if node.get("type") == "part" and node.get("identifier") == part:
            return path
        for child in node.get("children") or []:
            found = walk(child, path + [node])
            if found is not None:
                return found
        return None
    path = walk(structure, [])
    if path is None:
        raise EcfrError("bad_response", f"Part {part} is not in the eCFR structure")
    return [{"level": n["type"], "identifier": n["identifier"], "label": (n.get("label_description") or "").strip()}
            for n in path]


# ---------- parsing ----------

@dataclass
class SectionRecord:
    citation: str
    part: str
    subpart: Optional[str]
    section: str
    heading: str
    hierarchy: List[dict]
    paragraphs: List[str]
    pending_amendments: List[str]
    effective_date: Optional[date]
    ecfr_snapshot_date: date
    footer: List[str] = field(default_factory=list)
    markdown: str = ""
    content_sha256: str = ""

    def level(self, name):
        for h in self.hierarchy:
            if h["level"] == name:
                return h["identifier"]
        return None


def _text(el, emphasis=True):
    parts = []

    def rec(node):
        if node.text:
            parts.append(node.text)
        for child in node:
            if emphasis and child.tag in ("E", "I"):
                inner = re.sub(r"\s+", " ", "".join(child.itertext())).strip()
                if inner:
                    parts.append(f"*{inner}*")
            elif child.tag in ("SU", "FTREF"):
                parts.append(f"[{''.join(child.itertext()).strip()}]")
            else:
                rec(child)
            if child.tail:
                parts.append(child.tail)
    rec(el)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _table_markdown(table):
    rows = []
    for tr in table.iter("TR"):
        cells = [_text(c).replace("|", "\\|") for c in tr if c.tag in ("TD", "TH")]
        if cells:
            rows.append(cells)
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return ["\n".join(out)]


def _body(el):
    """(paragraphs, pending_amendments, footer) for one section or appendix element."""
    paragraphs, pending, footer = [], [], []
    for child in el:
        tag = child.tag
        if tag == "HEAD":
            continue
        if tag == "XREF":
            note = _text(child, emphasis=False)
            if note:
                pending.append(note)
        elif tag in ("P", "FP"):
            t = _text(child)
            if t:
                paragraphs.append(t)
        elif tag in ("HD1", "HD2", "HD3", "HED"):
            t = _text(child)
            if t:
                paragraphs.append(f"**{t}**")
        elif tag == "EXTRACT":
            inner, _, _ = _body(child)
            paragraphs += ["> " + p for p in inner]
        elif tag in ("TABLE", "GPOTABLE"):
            paragraphs += _table_markdown(child)
        elif tag == "DIV":
            tables = list(child.iter("TABLE"))
            if tables:
                for t in tables:
                    paragraphs += _table_markdown(t)
            else:
                inner, inner_pending, inner_footer = _body(child)
                paragraphs += inner
                pending += inner_pending
                footer += inner_footer
        elif tag in ("SECAUTH", "PARAUTH", "CITA", "APPRO"):
            t = _text(child, emphasis=False)
            if t:
                footer.append(t)
        elif tag == "EDNOTE":
            t = _text(child, emphasis=False)
            if t:
                footer.append(f"Editorial note: {t}")
        elif tag == "FTNT":
            t = _text(child)
            if t:
                footer.append(f"Footnote: {t}")
        else:
            t = _text(child)
            if t:
                paragraphs.append(t)
    return paragraphs, pending, footer


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _note_dates(notes):
    """Publication dates in eCFR amendment-link notes ("... at 91 FR 68723, Oct. 30, 2026.")."""
    out = set()
    for note in notes:
        for mon, day, year in re.findall(r"\b([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}), (\d{4})", note):
            if mon.lower() in _MONTHS:
                out.add(date(int(year), _MONTHS[mon.lower()], int(day)))
    return out


def _version_dates(versions, snapshot):
    by_id = {}
    for v in versions.get("content_versions", []):
        if v.get("removed") or not v.get("substantive"):
            continue
        d = date.fromisoformat(v["date"])
        if d <= snapshot:
            by_id.setdefault(v["identifier"], set()).add(d)
    return by_id


def _effective(dates, pending_notes):
    """Latest substantive version date, ignoring versions eCFR created only to add a pending-amendment link
    (dated the amendment's publication day; the codified text did not change then)."""
    skip = _note_dates(pending_notes)
    kept = [d for d in (dates or ()) if d not in skip]
    return max(kept) if kept else None


def parse_part(xml_text, part, snapshot, versions, ancestry, title=TITLE):
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ET.ParseError as e:
        raise EcfrError("bad_response", f"Part {part} XML does not parse: {e}") from e
    part_el = root if root.get("TYPE") == "PART" else root.find(".//DIV5[@TYPE='PART']")
    if part_el is None or part_el.get("N") != part:
        raise EcfrError("bad_response", f"eCFR XML for part {part} has no matching PART element")
    effective = _version_dates(versions, snapshot)
    part_label = re.sub(r"\s+", " ", _text(part_el.find("HEAD"), emphasis=False)) if part_el.find("HEAD") is not None else f"Part {part}"
    base = list(ancestry) + [{"level": "part", "identifier": part, "label": part_label}]
    records = []

    def visit(el, hierarchy, subpart):
        for child in el:
            kind = child.get("TYPE")
            if child.tag == "DIV6" and kind == "SUBPART":
                head = child.find("HEAD")
                visit(child, hierarchy + [{"level": "subpart", "identifier": child.get("N"),
                                           "label": _text(head, emphasis=False) if head is not None else ""}],
                      child.get("N"))
            elif child.tag == "DIV7" and kind == "SUBJGRP":
                head = child.find("HEAD")
                visit(child, hierarchy + [{"level": "subject_group", "identifier": child.get("N"),
                                           "label": _text(head, emphasis=False) if head is not None else ""}],
                      subpart)
            elif child.tag == "DIV8" and kind == "SECTION":
                number = child.get("N")
                head = _text(child.find("HEAD"), emphasis=False) if child.find("HEAD") is not None else ""
                heading = re.sub(r"^§+\s*" + re.escape(number) + r"\s*", "", head).strip() or head
                paragraphs, pending, footer = _body(child)
                if not paragraphs or re.fullmatch(r"\[?Reserved\]?\.?", heading.strip(), re.I):
                    continue
                records.append(SectionRecord(
                    citation=f"{title} CFR § {number}", part=part, subpart=subpart, section=number,
                    heading=heading, hierarchy=hierarchy + [{"level": "section", "identifier": number,
                                                             "label": heading}],
                    paragraphs=paragraphs, pending_amendments=pending, footer=footer,
                    effective_date=_effective(effective.get(number), pending), ecfr_snapshot_date=snapshot))
            elif child.tag == "DIV9" and kind == "APPENDIX":
                head = _text(child.find("HEAD"), emphasis=False) if child.find("HEAD") is not None else ""
                paragraphs, pending, footer = _body(child)
                if not paragraphs:
                    continue
                label = re.match(r"(Appendix [A-Z0-9]+)", head)
                ident = label.group(1) if label else (child.get("N") or "Appendix")
                # eCFR writes "Appendix A to Subpart D of Part 668"; one part can have an Appendix A per subpart.
                where = f"Part {part}, Subpart {subpart}" if subpart else f"Part {part}"
                citation = f"{title} CFR {where}, {ident}"
                records.append(SectionRecord(
                    citation=citation[:64], part=part, subpart=subpart, section=ident[:32], heading=head,
                    hierarchy=hierarchy + [{"level": "appendix", "identifier": ident, "label": head}],
                    paragraphs=paragraphs, pending_amendments=pending, footer=footer,
                    effective_date=_effective(effective.get(child.get("N") or ident), pending),
                    ecfr_snapshot_date=snapshot))

    visit(part_el, base, None)
    seen = set()
    for r in records:
        if r.citation in seen:  # would make the upsert overwrite one section with another
            raise EcfrError("bad_response", f"Part {part} has two elements cited as {r.citation}")
        seen.add(r.citation)
    for r in records:
        r.markdown = render_markdown(r)
        r.content_sha256 = hashlib.sha256(r.markdown.encode("utf-8")).hexdigest()
    return records


def _crumb(h):
    names = {"title": "Title", "subtitle": "Subtitle", "chapter": "Chapter", "subchapter": "Subchapter",
             "part": "Part", "subpart": "Subpart"}
    if h["level"] == "section":
        return f"§ {h['identifier']}"
    if h["level"] in ("subject_group",):
        return h["label"]
    if h["level"] == "appendix":
        return h["identifier"]
    return f"{names.get(h['level'], h['level'].title())} {h['identifier']}"


def render_markdown(r):
    lines = [f"# {r.citation} {r.heading}".rstrip(), "",
             " > ".join(_crumb(h) for h in r.hierarchy if h["level"] != "subject_group"), ""]
    meta = [f"eCFR snapshot: {r.ecfr_snapshot_date.isoformat()}"]
    if r.effective_date:
        meta.insert(0, f"Current text effective: {r.effective_date.isoformat()}")
    lines += [" · ".join(meta), ""]
    for note in r.pending_amendments:
        lines += [f"Pending amendment (not yet in force): {note}", ""]
    for p in r.paragraphs:
        lines += [p, ""]
    for f in r.footer:
        lines += [f"_{f}_", ""]
    return "\n".join(lines).rstrip() + "\n"


def chunk_section(r, max_chars=MAX_CHUNK_CHARS):
    """Chunk texts for one section: each starts with the citation header and never crosses the section."""
    sub = f", Subpart {r.subpart}" if r.subpart else ""
    header = f"{r.citation} {r.heading} (34 CFR Part {r.part}{sub})\n"
    budget = max(200, max_chars - len(header))
    pieces = []
    for p in r.paragraphs:
        if len(p) <= budget:
            pieces.append(p)
            continue
        sentence, buf = re.split(r"(?<=[.;:])\s+", p), ""
        for s in sentence:
            while len(s) > budget:  # a single run-on sentence: hard split
                if buf:
                    pieces.append(buf)
                    buf = ""
                pieces.append(s[:budget])
                s = s[budget:]
            if len(buf) + len(s) + 1 > budget and buf:
                pieces.append(buf)
                buf = s
            else:
                buf = f"{buf} {s}".strip()
        if buf:
            pieces.append(buf)
    chunks, buf = [], ""
    for piece in pieces:
        if buf and len(buf) + len(piece) + 2 > budget:
            chunks.append(header + buf)
            buf = piece
        else:
            buf = f"{buf}\n\n{piece}" if buf else piece
    if buf:
        chunks.append(header + buf)
    return chunks


# ---------- ingest ----------

@dataclass
class PartSummary:
    part: str
    sections: int = 0
    sections_new: int = 0
    sections_unchanged: int = 0
    chunks: int = 0
    embedded: int = 0


def ingest(parts, client, embedder=None, snapshot_date=None):
    """Fetch, parse and store each part at one eCFR snapshot date. Returns (snapshot, [PartSummary])."""
    from app import db
    from app.models import CfrChunk, CfrSection

    info = client.title_info()
    latest = date.fromisoformat(info["latest_issue_date"])
    snapshot = snapshot_date or latest
    if snapshot > latest:
        raise EcfrError("bad_response", f"Snapshot {snapshot} is after eCFR's latest Title 34 issue {latest}")
    structure = client.structure(snapshot)
    summaries = []
    for part in parts:
        ancestry = part_ancestry(structure, part)
        records = parse_part(client.part_xml(part, snapshot), part, snapshot, client.part_versions(part), ancestry)
        if not records:
            raise EcfrError("empty_part", f"eCFR returned no sections for 34 CFR Part {part} on {snapshot}")
        summary = PartSummary(part=part, sections=len(records))
        pending_embed = []
        try:
            for r in records:
                row = CfrSection.query.filter_by(citation=r.citation, ecfr_snapshot_date=snapshot).first()
                if row is not None and row.content_sha256 == r.content_sha256:
                    summary.sections_unchanged += 1
                    chunks = CfrChunk.query.filter_by(section_id=row.id).order_by(CfrChunk.chunk_index).all()
                else:
                    if row is not None:
                        CfrChunk.query.filter_by(section_id=row.id).delete(synchronize_session=False)
                        db.session.delete(row)
                        db.session.flush()
                    row = CfrSection(
                        citation=r.citation, title_number=TITLE, subtitle=r.level("subtitle"),
                        chapter=r.level("chapter"), subchapter=r.level("subchapter"), part=r.part,
                        subpart=r.subpart, section=r.section, heading=r.heading, hierarchy=r.hierarchy,
                        markdown=r.markdown, effective_date=r.effective_date, ecfr_snapshot_date=snapshot,
                        pending_amendments=r.pending_amendments, content_sha256=r.content_sha256)
                    db.session.add(row)
                    db.session.flush()
                    chunks = [CfrChunk(section_id=row.id, chunk_index=i, text=t)
                              for i, t in enumerate(chunk_section(r))]
                    db.session.add_all(chunks)
                    summary.sections_new += 1
                summary.chunks += len(chunks)
                if embedder is not None:
                    pending_embed += [c for c in chunks if c.embedding is None or c.embedding_model != embedder.model]
            if pending_embed:
                vectors = embedder.embed([c.text for c in pending_embed], task="RETRIEVAL_DOCUMENT")
                for c, v in zip(pending_embed, vectors):
                    c.embedding, c.embedding_model = v, embedder.model
                summary.embedded = len(pending_embed)
            db.session.commit()
        except Exception:
            db.session.rollback()
            logger.error(f"CFR ingest of Part {part} rolled back")
            raise
        logger.info(f"CFR ingest Part {part} @ {snapshot}: {summary.sections} sections "
                    f"({summary.sections_new} new, {summary.sections_unchanged} unchanged), "
                    f"{summary.chunks} chunks, {summary.embedded} embedded")
        summaries.append(summary)
    return snapshot, summaries
