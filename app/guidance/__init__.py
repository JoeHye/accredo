"""Regulatory baselines for citation checking.

Two sources of truth, both loaded once at import:

* app/data/rescinded_guidance_91fr79690.json: the 118 Department of Education guidance documents listed in
  "Notice of the Rescission of Guidance Documents", FR Doc. 2026-24677, 91 FR 79690
  (Dec. 4, 2026), built by scripts/build_rescinded_guidance.py from the Federal Register text.
  Each is RESCINDED / NON-BINDING: the Department no longer relies on it as its
  interpretation, policy or enforcement position.
* ANCHORS: surviving authority Accredo points users to, each with how it was verified.

check_citations(text) finds references to rescinded documents (formal identifiers such as
GEN-22-05, OCTAE Program Memo 24-3, OCR-00046, a cited FR page, or a document's full title)
and references to anchored regulations (34 CFR 602.20 / 602.22), so that an SER narrative, an
AI draft or a user's question that leans on dead guidance is flagged with what to rely on
instead. Matching is deliberately literal: a vague mention ("the 2024 Title IX guidance") is
not flagged, because guessing which document was meant would put words in the user's mouth.
"""
import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA = os.path.join(os.path.dirname(_HERE), "data", "rescinded_guidance_91fr79690.json")

with open(_DATA, encoding="utf-8") as _f:
    REGISTRY = json.load(_f)

NOTICE = REGISTRY["notice"]
STATUS_LABEL = REGISTRY["status_label"]
ENTRIES = REGISTRY["entries"]
NOTICE_CITE = f"{NOTICE['citation']} (FR Doc. {NOTICE['document_number']}, {NOTICE['publication_date']})"

# ---------- surviving authority ----------

ANCHORS = {
    "34 CFR 602.22": {
        "citation": "34 CFR 602.22",
        "title": "Substantive changes and other reporting requirements",
        "status": "in force",
        "summary": ("An institutional accreditor must require the institution to obtain the agency's approval of "
                    "a substantive change before the change is included in the scope of accreditation. "
                    "Substantive changes include the addition of a new location or branch campus (with review of "
                    "fiscal and administrative capability, except as provided in 602.22(c)) and a significant "
                    "departure in programs or method of delivery from those last evaluated."),
        "pending_change": ("Amended by final rule FR Doc. 2026-22174, 91 FR 68626 (Oct. 30, 2026), "
                           "effective 2027-07-01; the summary above is the text in force before that date."),
        "source": "https://www.ecfr.gov/current/title-34/subtitle-B/chapter-VI/part-602/subpart-B/section-602.22",
        "verified": "eCFR text as of 2026-12-03; amendment checked on federalregister.gov",
    },
    "34 CFR 602.20": {
        "citation": "34 CFR 602.20",
        "title": "Enforcement of standards",
        "status": "in force",
        "summary": ("On a finding of noncompliance the accreditor must give a written, reasonable timeline to come "
                    "into compliance, not exceeding the lesser of four years or 150 percent of the length of the "
                    "program (or the institution's longest program); it may grant a good cause extension only under "
                    "its written policies; if compliance is not achieved in that period it must take adverse "
                    "action, and it must have a policy for immediate adverse action when warranted."),
        "pending_change": ("Amended by final rule FR Doc. 2026-22174, 91 FR 68626 (Oct. 30, 2026), "
                           "effective 2027-07-01; the summary above is the text in force before that date."),
        "source": "https://www.ecfr.gov/current/title-34/subtitle-B/chapter-VI/part-602/subpart-B/section-602.20",
        "verified": "eCFR text as of 2026-12-03; amendment checked on federalregister.gov",
    },
    "ACCSC Standards of Accreditation": {
        "citation": "ACCSC Standards of Accreditation",
        "title": "Accrediting Commission of Career Schools and Colleges, Standards of Accreditation (current edition)",
        "status": "in force (edition not verified)",
        "summary": ("The institution's accreditation standards. Accredo's criteria packs cite them directly."),
        "pending_change": None,
        "source": "https://www.accsc.org/",
        "verified": ("NOT VERIFIED: the July 1, 2026 edition date could not be confirmed (accsc.org refused "
                     "automated access on 2026-12-06). Confirm the edition before citing a date."),
    },
    "ACCSC SDO decision letter (2026-10-21)": {
        "citation": "Senior Department Official decision letter on ACCSC recognition, dated 2026-10-21",
        "title": "SDO decision letter (requirements under 34 CFR 602.20 and 602.22)",
        "status": "unverified",
        "summary": None,
        "pending_change": None,
        "source": None,
        "verified": ("NOT VERIFIED: the letter was not available to check (ed.gov refused automated access on "
                     "2026-12-06). Accredo states no requirement from it until the letter is attached."),
    },
}

# OCR guidance interpreted these statutes and regulations, which are untouched by the notice.
_CIVIL_RIGHTS_AUTHORITY = {
    "Title IX": ["Title IX of the Education Amendments of 1972, 20 U.S.C. 1681", "34 CFR part 106"],
    "Title VI": ["Title VI of the Civil Rights Act of 1964, 42 U.S.C. 2000d", "34 CFR part 100"],
}
_SUPERSEDING = {
    "GEN-25-05": "Dear Colleague Letter GEN-25-05 (Aug. 19, 2025), which the notice names as replacing it",
    "GEN-25-03": "Dear Colleague Letter GEN-25-03 (May 1, 2025), which the notice names as replacing it",
}
_GENERAL_AUTHORITY = ("the governing statute and regulations (Title 34 CFR) and the current ACCSC Standards of "
                      "Accreditation")


def surviving_authority(entry):
    """What to rely on instead, using only what the notice itself says plus untouched statutes."""
    out = [_SUPERSEDING.get(s, f"Dear Colleague Letter {s}") for s in entry["superseded_by"]]
    if entry["id"] in ("GEN-22-10", "GEN-22-11"):
        out.append("34 CFR 600.11 (change or addition of accrediting agencies), which GEN-25-03 applies")
    if entry["id"] in ("GEN-22-05", "GEN-24-03"):
        out.append("the HEA requirement to distribute voter registration forms, 20 U.S.C. 1094(a)(23)")
    if entry["office"] == "OCR":
        for statute, authority in _CIVIL_RIGHTS_AUTHORITY.items():
            if statute in entry["title"] or statute in entry["reason"]:
                out += [a for a in authority if a not in out]
    out.append(_GENERAL_AUTHORITY)
    return out


# ---------- matching ----------

def _norm(text):
    text = re.sub(r"(\w)-\s+(\w)", r"\1-\2", text)          # rejoin wrapped hyphens
    text = re.sub(r"[‘’“”`']", "", text)
    text = re.sub(r"[^0-9a-z]+", " ", text.lower())
    return f" {text.strip()} "


def _title_key(title):
    title = re.sub(r"\[OCR-\s?\d+\]", "", title)
    title = re.sub(r"\(\d+ FR [\d-]+\)", "", title)
    title = re.sub(r"^\s*(\d{4}\s+)?", "", title)                # leading year label added by the notice
    title = re.sub(r"^(GEN-\d{2}-\d{2}|Program Memo \d{2}-\d{1,2}:?)\s*", "", title)
    # Document-type labels the notice adds ("2013 Pamphlet: ... Guide"); institutions cite the name itself.
    title = re.sub(_TYPE_LABEL, "", title, flags=re.I)
    title = re.sub(r"\s+(Guide|Resource)\s*$", "", title, flags=re.I)
    return _norm(title)


_TYPE_LABEL = (r"^\s*(Pamphlet|Publication|Dear Colleague Letter|Fact Sheet|Guide|Resource|Federal Register Notice|"
               r"Questions and Answers|Q&A|Letter|Memo|Notice)\s*:\s*")


_MIN_TITLE_KEY = 24  # shorter titles ("Good Jobs principles") are too generic to match on their own

_ID_PATTERNS = (
    (re.compile(r"\bGEN[\s\-‐-–]?(\d{2})[\s\-‐-–](\d{2})\b", re.I),
     lambda m: f"GEN-{m.group(1)}-{m.group(2)}"),
    (re.compile(r"\b(?:OCTAE\s+)?Program\s+Memo(?:randum)?\s*(?:No\.?\s*)?(\d{2})[\-‐-–](\d{1,2})\b", re.I),
     lambda m: f"OCTAE-PM-{m.group(1)}-{int(m.group(2))}"),
    (re.compile(r"\bOCR[\s\-]?(\d{5})\b", re.I), lambda m: f"OCR-{m.group(1)}"),
)
_FR_IN_TITLE = re.compile(r"\((\d+) FR (\d+)-\d+\)")
_FR_CITE = re.compile(r"\b(\d{2,3})\s*(?:FR|Fed\.?\s*Reg\.?)\s*(\d{3,6})\b", re.I)
_CFR_CITE = re.compile(
    r"\b34\s*C\.?\s*F\.?\s*R\.?\s*(?:§{1,2}|sec(?:tion)?\.?|part)?\s*(602)\.(20|22)(?!\d|\.\d)", re.I)

# Common informal names for high-risk entries, matched literally like titles (case and punctuation
# ignored). Each must name exactly one document; generic phrases ("Title IX guidance") are not aliases.
ALIASES = {
    "GEN-22-05": ["Dear Colleague Letter 22-05", "DCL 22-05", "voter registration Dear Colleague Letter"],
    "OCTAE-PM-24-3": ["OCTAE Memo 24-3"],     # not "PM 24-3": that also reads as a time and date
    "OCTAE-PM-24-6": ["OCTAE Memo 24-6"],
    "FR-2026-24677-039": ["OCR AI discrimination guide", "Avoiding the Discriminatory Use of AI"],
    "OCR-00046": ["2008 race in admissions Dear Colleague Letter"],
    "FR-2026-24677-060": ["English Learner Toolkit", "EL Toolkit"],
}

# High-risk entries for career colleges and OCR/OCTAE-facing policies, indexed explicitly so a finding says
# why it matters. Every ID must exist in the registry (tests check). The notice lists no HEA Title IV
# student-aid pandemic waivers: its pandemic entries are OCTAE/OESE fiscal and program flexibilities and
# the 2009 H1N1 guidance (which covers postsecondary institutions), indexed here as pandemic waivers.
HIGH_RISK = {
    "GEN-22-05": "career_college_title_iv",
    "FR-2026-24677-055": "pandemic_waiver", "FR-2026-24677-053": "pandemic_waiver",
    "FR-2026-24677-040": "pandemic_waiver", "FR-2026-24677-083": "pandemic_waiver",
    "FR-2026-24677-107": "pandemic_waiver", "OCTAE-PM-20-3": "pandemic_waiver",
    "OCTAE-PM-20-4": "pandemic_waiver", "OCTAE-PM-20-5": "pandemic_waiver",
    "OCTAE-PM-24-3": "octae_program_memo", "OCTAE-PM-24-6": "octae_program_memo",
    "FR-2026-24677-033": "title_ix_2024_enjoined", "FR-2026-24677-034": "title_ix_2024_enjoined",
    "FR-2026-24677-035": "title_ix_2024_enjoined", "FR-2026-24677-036": "title_ix_2024_enjoined",
    "FR-2026-24677-037": "title_ix_2024_enjoined",
    "FR-2026-24677-013": "race_conscious_aid_admissions", "OCR-00026": "race_conscious_aid_admissions",
    "OCR-00046": "race_conscious_aid_admissions", "OCR-00047": "race_conscious_aid_admissions",
    "FR-2026-24677-030": "race_conscious_aid_admissions",
    "FR-2026-24677-060": "english_learner", "FR-2026-24677-031": "english_learner",
    "FR-2026-24677-089": "english_learner",
    "FR-2026-24677-039": "ai_discrimination",
}


class Matcher:
    """Literal matcher over one list of registry entries (the JSON file or a database registry version)."""

    def __init__(self, entries, aliases=None):
        self.entries = list(entries)
        self.by_id, self.by_fr, self.by_title = {}, {}, []
        known = {e["id"] for e in self.entries}
        for e in self.entries:
            for i in e["identifiers"]:
                self.by_id[i] = e
            for vol, page in _FR_IN_TITLE.findall(e["title"]):
                self.by_fr[f"{vol} FR {page}"] = e
            key = _title_key(e["title"])
            if len(key.strip()) >= _MIN_TITLE_KEY:
                self.by_title.append((key, e, "title"))
        for gid, names in (ALIASES if aliases is None else aliases).items():
            if gid not in known:
                raise ValueError(f"alias for unknown registry entry {gid}")
            entry = next(e for e in self.entries if e["id"] == gid)
            for name in names:
                self.by_title.append((_norm(name), entry, "alias"))

    def find(self, text):
        """[(entry, start, end, match_type, matched_text)] with exact spans where the text has one."""
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        found, taken = [], []

        def add(entry, start, end, how):
            if any(start < e and s < end for s, e in taken):
                return
            taken.append((start, end))
            found.append((entry, start, end, how, text[start:end]))

        for pattern, canon in _ID_PATTERNS:
            for m in pattern.finditer(text):
                entry = self.by_id.get(canon(m))
                if entry:
                    add(entry, m.start(), m.end(), "identifier")
        for m in _FR_CITE.finditer(text):
            entry = self.by_fr.get(f"{m.group(1)} FR {m.group(2)}")
            if entry:
                add(entry, m.start(), m.end(), "federal_register_citation")
        norm_text, index = _norm_with_index(text)
        for key, entry, how in self.by_title:
            pos = norm_text.find(key)
            while pos != -1:
                start, end = index[pos + 1], index[pos + len(key) - 2] + 1
                add(entry, start, end, how)
                pos = norm_text.find(key, pos + 1)
        found.sort(key=lambda f: f[1])
        return found


def _norm_with_index(text):
    """_norm(text) plus, for each normalized character, the index of the original character it came from."""
    out, index = [" "], [0]
    prev_space = True
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "\u2018\u2019\u201c\u201d`'":
            i += 1
            continue
        if ch == "-" and i + 1 < n and text[i + 1].isspace():
            # rejoin "word-  word" wrapped hyphens the way _norm does
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if out[-1].isalnum() and j < n and text[j].isalnum():
                out.append(" "); index.append(i); prev_space = True
                i = j
                continue
        low = ch.lower()
        if ("0" <= low <= "9") or ("a" <= low <= "z"):
            out.append(low); index.append(i); prev_space = False
        elif not prev_space:
            out.append(" "); index.append(i); prev_space = True
        i += 1
    if not prev_space:
        out.append(" "); index.append(n)
    return "".join(out), index


_DEFAULT = Matcher(ENTRIES)
_BY_ID, _BY_FR = _DEFAULT.by_id, _DEFAULT.by_fr


@dataclass
class RescindedCitation:
    guidance_id: str
    matched_text: str
    start: int
    end: int
    match_type: str
    title: str
    office: str
    status: str
    rescission: str
    notice: str
    notice_url: str
    previously_rescinded_by: Optional[str]
    superseded_by: List[str]
    rely_instead_on: List[str]
    message: str
    source_urls: List[str] = field(default_factory=list)


@dataclass
class AnchorCitation:
    citation: str
    matched_text: str
    start: int
    end: int
    status: str
    summary: Optional[str]
    pending_change: Optional[str]
    source: Optional[str]
    verified: str


def _finding(entry, match_text, start, end, match_type):
    rely = surviving_authority(entry)
    return RescindedCitation(
        guidance_id=entry["id"], matched_text=match_text, start=start, end=end, match_type=match_type,
        title=entry["title"], office=entry["office"], status=STATUS_LABEL, rescission=entry["rescission"],
        notice=NOTICE_CITE, notice_url=NOTICE["url"], previously_rescinded_by=entry["previously_rescinded_by"],
        superseded_by=list(entry["superseded_by"]), rely_instead_on=rely,
        message=(f"Dead citation: \"{entry['title']}\" is {STATUS_LABEL} ({entry['rescission']}). "
                 f"Do not rely on it; cite {rely[0]} instead."),
        source_urls=list(entry["source_urls"]))


def check_citations(text, matcher=None):
    """Return {"rescinded": [...], "anchors": [...]} for one piece of text (dicts, JSON-ready)."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    rescinded, seen = [], set()
    for entry, start, end, how, matched in (matcher or _DEFAULT).find(text):
        if (entry["id"], how, matched) in seen:
            continue
        seen.add((entry["id"], how, matched))
        rescinded.append(_finding(entry, matched, start, end, how))

    anchors = []
    for m in _CFR_CITE.finditer(text):
        anchor = ANCHORS[f"34 CFR {m.group(1)}.{m.group(2)}"]
        anchors.append(AnchorCitation(citation=anchor["citation"], matched_text=m.group(0), start=m.start(),
                                      end=m.end(), status=anchor["status"], summary=anchor["summary"],
                                      pending_change=anchor["pending_change"], source=anchor["source"],
                                      verified=anchor["verified"]))
    return {"rescinded": [asdict(f) for f in rescinded], "anchors": [asdict(a) for a in anchors]}
