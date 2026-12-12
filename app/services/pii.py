"""Mask personal data before narrative or exhibit text is scanned, sent to the embedding API, or logged.

Masking is same-length (each masked character becomes "X", separators kept), so every span offset the
scanner reports still points at the same place in the caller's original text. What is masked:

  email addresses, US Social Security numbers, US phone numbers, payment-card-like digit runs
  (13-19 digits, Luhn-valid), and dates written right after "DOB" / "date of birth" / "born".

Regulatory citations are never touched: "34 CFR 668.43", "91 FR 79690", "GEN-22-05", "OCR-00046" and
"20 U.S.C. 1094" do not have the shape of any pattern above (tests pin this). This is a pattern masker,
not a guarantee: names and street addresses are not detected.
"""
import re
from dataclasses import dataclass, field
from typing import Dict

_PATTERNS = (
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ssn", re.compile(r"(?<![\w-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-])")),
    ("phone", re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-])")),
    ("dob", re.compile(r"(?i)\b(?:DOB|date of birth|born(?: on)?)\s*[:\-]?\s*"
                       r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})")),
    ("card", re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")),
)


def _luhn_ok(digits):
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _mask(s):
    return re.sub(r"[A-Za-z0-9]", "X", s)


@dataclass
class Sanitized:
    text: str
    counts: Dict[str, int] = field(default_factory=dict)

    @property
    def total(self):
        return sum(self.counts.values())


def sanitize(text):
    """Return Sanitized(text with PII masked to the same length, {kind: count})."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    chars = list(text)
    counts = {}
    for kind, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            start, end = m.span(1) if kind == "dob" else m.span()
            if kind == "card":
                digits = re.sub(r"\D", "", m.group(0))
                if not (13 <= len(digits) <= 19 and _luhn_ok(digits)):
                    continue
            if all(c == "X" or not c.isalnum() for c in chars[start:end]):
                continue  # already masked by an earlier pattern
            chars[start:end] = _mask(text[start:end])
            counts[kind] = counts.get(kind, 0) + 1
    out = "".join(chars)
    assert len(out) == len(text)
    return Sanitized(out, counts)
