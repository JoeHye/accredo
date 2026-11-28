#!/usr/bin/env python3
"""
Dora Node 2 Audit Bridge
Invokes Gemini with the Lead Systems Architect persona to audit code bundles.

Skipped tests are never runtime verification. Before the bundle is sent, the pytest output in it
is parsed locally (no model involved) into a skip manifest:
  * "path::test SKIPPED" lines (pytest -v) and "SKIPPED [n] path:line: reason" lines (pytest -rs);
  * "collected N items / K skipped" (module-level skips), which name nothing unless -rs was used;
  * for every skipped module, the test functions the bundle's diff adds to it.
The manifest goes into the prompt, and Dora must list those items under "Skipped / Static Review
Only". After she answers, her "Verified via Execution" section is checked against the manifest:
any skipped module or test named there fails the gate (exit 3), as does a missing Skipped section
when the logs show skips. Skipped *_pg.py or security-critical modules are flagged explicitly.

Exit codes: 0 APPROVED and the skip check passed; 3 CHANGES REQUIRED / REJECTED / no status line /
skip check failed; 1 API or unexpected failure, or nothing to audit.
"""

import argparse
import os
import re
import sys
from dataclasses import dataclass, field

DEFAULT_MODEL = os.environ.get("DORA_MODEL", "gemini-3.8-flash")

EXIT_APPROVED, EXIT_FAILURE, EXIT_CHANGES = 0, 1, 3

SKIPPED_SECTION = "Skipped / Static Review Only"
VERIFIED_SECTION = "Verified via Execution"

# Modules whose skip must be called out: Postgres integration tests and security boundaries.
SECURITY_CRITICAL = re.compile(r"(_pg\.py$|rls|tenan|auth|security|crypto|pubsub|oidc|token|permission)",
                               re.IGNORECASE)

DORA_SYSTEM_PROMPT = f"""You are Dora, Lead Systems Architect and Audit Gate (Node 2) for Black Cloud Group.
Your operator is Joe Hye (Alpha One). Claude Code is Node 1 (Implementation Engine).
Your job is static architectural review, zero-trust cryptographic boundary enforcement,
and verification audit.

When evaluating a bundle:
1. Verify proof-of-execution: confirm real commands, non-zero exit code traps, and real test outputs.
   A test counts as executed only if the logs show it PASSED. A SKIPPED test, a test in a skipped
   module, or a test that appears only in the diff did NOT run.
2. Audit architecture: enforce Kotlin 2.0+/KSP (no KAPT), SQLCipher/Keystore boundaries,
   threading rules (no main-thread crypto/IO), explicit error paths (no bare except),
   and deterministic SHA-256 idempotency where applicable.
3. Output format:
   - Status: APPROVED, REJECTED, or CHANGES REQUIRED
   - {VERIFIED_SECTION} (only what the logs show actually ran and passed)
   - {SKIPPED_SECTION} (every item in the SKIP MANIFEST, and anything else that did not run;
     write "None" if nothing was skipped)
   - Asserted via Static Review (code structure, security boundaries)
   - Required Remediations (bulleted action items for Claude Code)
4. The SKIP MANIFEST at the top of the bundle was computed from the pytest output by a parser. It is
   authoritative. Never list any manifest item, or any test inside a manifest module, under
   {VERIFIED_SECTION}. A skipped Postgres (*_pg.py) or security-critical module must be named in
   {SKIPPED_SECTION} with a note that its behavior is unverified at runtime.
"""

_VERBOSE_SKIP = re.compile(r"^(?P<node>[\w./\\-]+\.py(?:::[^\s]+)?)\s+SKIPPED\b", re.MULTILINE)
_SUMMARY_SKIP = re.compile(r"^SKIPPED \[\d+\] (?P<path>[\w./\\-]+\.py)(?::\d+)?: ?(?P<reason>.*)$", re.MULTILINE)
# Line-anchored like the others, so log text quoted inside a diff ("+collected ...") never counts.
_COLLECTED_SKIP = re.compile(r"^(?:collecting \.\.\. )?collected \d+ items? / (?P<n>\d+) skipped", re.MULTILINE)
_FINAL_SKIP = re.compile(r"^=+ .*?\b(?P<n>\d+) skipped\b.* in [\d.]+s", re.MULTILINE)
_RESULT_LINE = re.compile(r"^(?P<path>[\w./\\-]+\.py)::\S+.*?\s(?:PASSED|FAILED|ERROR|XFAIL|XPASS|SKIPPED)\b",
                          re.MULTILINE)
_DIFF_FILE = re.compile(r"^\+\+\+ b/(?P<path>\S+)$", re.MULTILINE)
_DIFF_TEST_DEF = re.compile(r"^\+\s*(?:async\s+)?def (test_\w+)\(", re.MULTILINE)
_STATUS = re.compile(r"status\W*\s*(APPROVED|REJECTED|CHANGES REQUIRED)", re.IGNORECASE)


@dataclass
class SkipManifest:
    nodes: set = field(default_factory=set)          # "tests/x.py::test_y" or "tests/x.py"
    modules: set = field(default_factory=set)        # "tests/x.py"
    reasons: dict = field(default_factory=dict)      # module -> reason
    unnamed_count: int = 0                           # module-level skips pytest didn't name
    total_skipped: int = 0                           # from the final summary line(s)
    tests_in_skipped_modules: dict = field(default_factory=dict)  # module -> [test names from diff]

    @property
    def any(self) -> bool:
        return bool(self.nodes or self.modules or self.unnamed_count or self.total_skipped)

    def critical_modules(self) -> list:
        return sorted(m for m in self.modules if SECURITY_CRITICAL.search(m))

    def forbidden_names(self) -> set:
        """Strings that must not appear under Verified via Execution."""
        names = set()
        for m in self.modules:
            base = os.path.basename(m)
            names.update({base, base[:-3] if base.endswith(".py") else base})
        for n in self.nodes:
            if "::" in n:
                names.add(n.split("::", 1)[1].split("[", 1)[0])
        for tests in self.tests_in_skipped_modules.values():
            names.update(tests)
        return {n for n in names if n}


def _norm(path: str) -> str:
    return path.replace("\\", "/")


def build_skip_manifest(bundle: str) -> SkipManifest:
    m = SkipManifest()
    for hit in _VERBOSE_SKIP.finditer(bundle):
        node = _norm(hit.group("node"))
        m.nodes.add(node)
        if "::" not in node:
            m.modules.add(node)
    for hit in _SUMMARY_SKIP.finditer(bundle):
        path = _norm(hit.group("path"))
        # A -rs line for a single skipped test names its file too; only whole-module skips count here.
        if not any(n.startswith(path + "::") for n in m.nodes):
            m.modules.add(path)
        m.reasons.setdefault(path, hit.group("reason").strip())
    collected = sum(int(h.group("n")) for h in _COLLECTED_SKIP.finditer(bundle))
    named_modules = {p for p in m.modules if not any(n.startswith(p + "::") for n in m.nodes)}
    m.unnamed_count = max(0, collected - len(named_modules))
    m.total_skipped = sum(int(h.group("n")) for h in _FINAL_SKIP.finditer(bundle))
    files = list(_DIFF_FILE.finditer(bundle))
    if m.unnamed_count:
        # pytest -v without -rs names no module-level skip. A test file the diff touches that has
        # no result line at all in the run log is one of them (or wasn't collected): it didn't run.
        ran = {_norm(h.group("path")) for h in _RESULT_LINE.finditer(bundle)}
        for hit in files:
            path = _norm(hit.group("path"))
            if re.search(r"(^|/)test_[^/]*\.py$", path) and path not in ran and path not in m.modules:
                m.modules.add(path)
                m.reasons[path] = "no result line in the run log (inferred skipped at collection)"
    # Test functions the diff adds to each skipped module: they exist, but they didn't run.
    for i, hit in enumerate(files):
        path = _norm(hit.group("path"))
        if path in m.modules:
            end = files[i + 1].start() if i + 1 < len(files) else len(bundle)
            tests = _DIFF_TEST_DEF.findall(bundle[hit.end():end])
            if tests:
                m.tests_in_skipped_modules[path] = sorted(set(tests))
    return m


def manifest_text(m: SkipManifest) -> str:
    if not m.any:
        return "### SKIP MANIFEST (parsed from pytest output)\nNo skipped tests found in the bundle.\n"
    lines = ["### SKIP MANIFEST (parsed from pytest output; these did NOT run)"]
    for module in sorted(m.modules):
        flag = "  [SECURITY-CRITICAL / POSTGRES: unverified at runtime]" if SECURITY_CRITICAL.search(module) else ""
        reason = f" (reason: {m.reasons[module]})" if m.reasons.get(module) else ""
        lines.append(f"- module {module}{reason}{flag}")
        for test in m.tests_in_skipped_modules.get(module, []):
            lines.append(f"    - {test} (in a skipped module: did not run)")
    for node in sorted(n for n in m.nodes if "::" in n):
        lines.append(f"- test {node}")
    if m.unnamed_count:
        lines.append(f"- {m.unnamed_count} module(s) skipped at collection without names in the log "
                     f"(re-run pytest with -rs to name them); none of their tests ran")
    if m.total_skipped:
        lines.append(f"- pytest summary reports {m.total_skipped} skipped in total")
    return "\n".join(lines) + "\n"


SECTION_TITLES = (VERIFIED_SECTION, SKIPPED_SECTION, "Asserted via Static Review", "Required Remediations",
                  "Status")


def _heading_title(line: str) -> str | None:
    """The section title a line opens ("### Verified via Execution", "**Skipped / ...:**", "- Status: X"), or None."""
    text = line.strip().lstrip("#").strip().strip("*").strip().lstrip("-").strip().strip("*").strip()
    for title in SECTION_TITLES:
        if text.lower().startswith(title.lower()):
            return title
    return None


def extract_section(text: str, title: str) -> str | None:
    """The body under the `title` section, up to the next known section heading; None if absent."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if _heading_title(line) == title]
    if not starts:
        return None
    body = []
    for line in lines[starts[0] + 1:]:
        if _heading_title(line) is not None:
            break
        body.append(line)
    return "\n".join(body)


def check_response(response: str, m: SkipManifest) -> list:
    """Problems that fail the gate regardless of Dora's status line."""
    problems = []
    verified = extract_section(response, VERIFIED_SECTION) or ""
    for name in sorted(m.forbidden_names()):
        if re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", verified):
            problems.append(f"'{name}' is listed under {VERIFIED_SECTION}, but it was skipped (did not run)")
    if m.any and extract_section(response, SKIPPED_SECTION) is None:
        problems.append(f"the logs show skipped tests, but the response has no '{SKIPPED_SECTION}' section")
    return problems


def parse_status(response: str) -> str | None:
    hit = _STATUS.search(response)
    return hit.group(1).upper() if hit else None


def gate_report(m: SkipManifest, problems: list) -> str:
    lines = ["", "=" * 72, "DORA BRIDGE SKIP CHECK (deterministic, computed locally)"]
    if not m.any:
        lines.append("No skipped tests in the submitted logs.")
    for module in m.critical_modules():
        lines.append(f"FLAG: security-critical/Postgres module skipped, not runtime-verified: {module}")
    if m.unnamed_count:
        lines.append(f"FLAG: {m.unnamed_count} module(s) skipped at collection and not named in the log "
                     f"(run pytest with -rs)")
    lines.extend(f"FAIL: {p}" for p in problems)
    if m.any and not problems:
        lines.append("PASS: no skipped item appears under Verified via Execution")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Submit diff or bundle to Dora for review.")
    parser.add_argument("--pack", type=str, help="Path to audit review markdown file", default=None)
    parser.add_argument("--prompt", type=str, help="Specific architectural query for Dora", default="")
    parser.add_argument("--model", type=str, help="Gemini model ID override", default=DEFAULT_MODEL)
    args = parser.parse_args()

    content = ""
    if args.pack:
        if not os.path.exists(args.pack):
            print(f"Error: Bundle file not found at {args.pack}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)
        with open(args.pack, "r", encoding="utf-8") as f:
            content = f.read()
    elif not sys.stdin.isatty():
        content = sys.stdin.read()

    if not (args.prompt or content).strip():
        print("Error: No prompt, file (--pack), or stdin provided.", file=sys.stderr)
        sys.exit(EXIT_FAILURE)

    manifest = build_skip_manifest(content)
    full_payload = f"{args.prompt}\n\n{manifest_text(manifest)}\n### BUNDLE / CONTEXT:\n{content}".strip()

    from google import genai  # imported here so the parser above can be tested without the SDK
    from google.genai import types
    from google.genai.errors import APIError

    try:
        client = genai.Client()
        response = client.models.generate_content(
            model=args.model,
            contents=full_payload,
            config=types.GenerateContentConfig(
                system_instruction=DORA_SYSTEM_PROMPT,
                temperature=0.2,
            ),
        )
        text = response.text or ""
    except APIError as err:
        print(f"Dora Node 2 API Error [{err.code}]: {err.message}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    except Exception as err:  # SDK/network failures other than APIError; reported, never silent
        print(f"Dora Node 2 Unexpected Failure: {type(err).__name__}: {err}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)

    print(text)
    problems = check_response(text, manifest)
    print(gate_report(manifest, problems))
    status = parse_status(text)
    print(f"Dora status line: {status or 'none found'}; model: {args.model}")
    sys.exit(EXIT_APPROVED if status == "APPROVED" and not problems else EXIT_CHANGES)


if __name__ == "__main__":
    main()
