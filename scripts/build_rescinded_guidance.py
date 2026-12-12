"""Build app/data/rescinded_guidance_91fr79690.json from the Federal Register text of
"Notice of the Rescission of Guidance Documents", Department of Education,
FR Doc. 2026-24677, 91 FR 79690 (Dec. 4, 2026).

The source is the GPO plain-text rendering saved in app/guidance/sources/fr-2026-24677.txt
(from https://www.federalregister.gov/documents/full_text/text/2026/12/04/2026-24677.txt).
It holds two fixed-width tables: Table 1 (rescinded before Dec. 4, 2026) and Table 2
(rescinded by this notice). The notice states there are 118 documents; this script refuses
to write anything if it does not parse exactly 118 rows.

    python scripts/build_rescinded_guidance.py            # rewrite the JSON
    python scripts/build_rescinded_guidance.py --check    # exit 1 if the JSON is stale
"""
import argparse
import hashlib
import html
import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(REPO, "app", "guidance", "sources", "fr-2026-24677.txt")
OUTPUT = os.path.join(REPO, "app", "data", "rescinded_guidance_91fr79690.json")

NOTICE = {
    "document_number": "2026-24677",
    "citation": "91 FR 79690",
    "title": "Notice of the Rescission of Guidance Documents",
    "agency": "Department of Education",
    "publication_date": "2026-12-04",
    "url": "https://www.federalregister.gov/documents/2026/12/04/2026-24677/notice-of-the-rescission-of-guidance-documents",
    "stated_count": 118,
}

RULE = re.compile(r"^-{40,}$")
FOOTNOTE = re.compile(r"^\\(\d+)\\ ")
HEADER = re.compile(r"^\s+Guidance title\s+Reason for rescission")
PAGE = re.compile(r"^\[\[Page \d+\]\]$")
OFFICE = re.compile(r"^\s{6,}(Office[A-Za-z ,&]*?) \(([A-Z]+)\)\s*$")
TABLE = re.compile(r"^\s+Table (\d)--")
FN_REF = re.compile(r"\\(\d+)\\")
URL = re.compile(r"https?://[^\s<>\"]+")
LEFT_WIDTH = 31


class ParseError(Exception):
    pass


def _clean(text):
    text = re.sub(r"\s+", " ", text).strip()
    # Fixed-width wrapping splits hyphenated words ("Work- Study", "OCR- 00075"); rejoin them.
    return re.sub(r"(\w)- (\w)", r"\1-\2", text)


def parse(raw_text):
    lines = html.unescape(re.sub(r"<[^>]+>", "", raw_text)).splitlines()
    rows, footnotes = [], {}
    table = office = current = fn_cur = None
    in_footnotes = rows_done = False

    def flush():
        nonlocal current
        if current is not None:
            rows.append(current)
        current = None

    for raw in lines:
        line = raw.rstrip()
        if TABLE.match(line):
            flush()
            table = int(TABLE.match(line).group(1))
            in_footnotes = rows_done = False
            continue
        if table is None:
            continue
        if line.startswith("BILLING CODE"):
            break
        fm = FOOTNOTE.match(line)
        if fm:
            flush()
            in_footnotes = rows_done = True
            fn_cur = int(fm.group(1))
            footnotes[fn_cur] = line[fm.end():]
            continue
        if in_footnotes and line.startswith("  ") and fn_cur is not None:
            footnotes[fn_cur] += " " + line.strip()
            continue
        in_footnotes = False
        if rows_done or not line.strip() or PAGE.match(line) or HEADER.match(line) or RULE.match(line):
            continue
        om = OFFICE.match(line)
        if om:
            flush()
            office = (om.group(2), om.group(1).strip())
            continue
        left, right = line[:LEFT_WIDTH], line[LEFT_WIDTH:]
        if left[:1] != " ":
            if office is None:
                raise ParseError(f"row before any office header: {line!r}")
            flush()
            current = {"table": table, "office": office[0], "office_name": office[1],
                       "title": left, "reason": right}
        elif current is not None:
            current["title"] += " " + left
            current["reason"] += " " + right

    flush()
    return rows, footnotes


IDENT_PATTERNS = (
    ("GEN", re.compile(r"\bGEN-(\d{2})-(\d{2})\b", re.I), lambda m: f"GEN-{m.group(1)}-{m.group(2)}"),
    ("OCTAE_PM", re.compile(r"\bProgram Memo (\d{2})-(\d{1,2})\b"), lambda m: f"OCTAE-PM-{m.group(1)}-{m.group(2)}"),
    ("OCR", re.compile(r"\[OCR-(\d{5})\]"), lambda m: f"OCR-{m.group(1)}"),
)


def build(raw_text):
    rows, footnotes = parse(raw_text)
    if len(rows) != NOTICE["stated_count"]:
        raise ParseError(f"parsed {len(rows)} rows; the notice lists {NOTICE['stated_count']}")
    entries, seen_ids = [], set()
    for n, row in enumerate(rows, 1):
        title_refs = [int(x) for x in FN_REF.findall(row["title"])]
        reason_refs = [int(x) for x in FN_REF.findall(row["reason"])]
        title = _clean(FN_REF.sub("", row["title"])).rstrip(".")
        reason = _clean(FN_REF.sub("", row["reason"]))
        identifiers = []
        for _kind, pattern, fmt in IDENT_PATTERNS:
            identifiers += [fmt(m) for m in pattern.finditer(title)]
        superseded_by = sorted({f"GEN-{a}-{b}" for a, b in re.findall(r"Gen-(\d{2})-(\d{2})", reason, re.I)}
                               - set(identifiers))
        previously = re.search(r"previously rescinded by OCTAE memorandum (\d{2}-\d)", reason, re.I)
        source_urls = [u.rstrip(".,)") for ref in title_refs for u in URL.findall(footnotes.get(ref, ""))]
        entry_id = identifiers[0] if identifiers else f"FR-2026-24677-{n:03d}"
        if entry_id in seen_ids:
            raise ParseError(f"duplicate identifier {entry_id}")
        seen_ids.add(entry_id)
        entries.append({
            "id": entry_id,
            "row": n,
            "identifiers": identifiers,
            "title": title,
            "office": row["office"],
            "office_name": row["office_name"],
            "table": row["table"],
            "rescission": ("rescinded before 2026-12-04; listed in 91 FR 79690 Table 1" if row["table"] == 1
                           else "rescinded by 91 FR 79690 (2026-12-04), Table 2"),
            "previously_rescinded_by": f"OCTAE Program Memorandum {previously.group(1)}" if previously else None,
            "superseded_by": superseded_by,
            "reason": reason,
            "source_urls": source_urls,
            "reason_source_urls": [u.rstrip(".,)") for ref in reason_refs for u in URL.findall(footnotes.get(ref, ""))],
        })
    return {
        "notice": NOTICE,
        "source_sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
        "status_label": "RESCINDED / NON-BINDING",
        "entries": entries,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the JSON differs from a fresh build")
    args = ap.parse_args()
    with open(SOURCE, encoding="utf-8") as f:
        data = build(f.read())
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    if args.check:
        with open(OUTPUT, encoding="utf-8") as f:
            current = f.read()
        if current != text:
            print("rescinded_guidance_91fr79690.json is stale; run scripts/build_rescinded_guidance.py", file=sys.stderr)
            return 1
        print(f"rescinded_guidance_91fr79690.json is current ({len(data['entries'])} entries)")
        return 0
    with open(OUTPUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"wrote {OUTPUT}: {len(data['entries'])} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
