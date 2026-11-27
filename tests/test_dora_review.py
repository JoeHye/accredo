"""The Dora bridge's skip check: parsed locally, no Gemini call."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dora_review.py"
spec = importlib.util.spec_from_file_location("dora_review", SCRIPT)
dora = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dora)

DIFF = """diff --git a/tests/test_rls_pg.py b/tests/test_rls_pg.py
+++ b/tests/test_rls_pg.py
+def test_writes_into_another_tenant_are_rejected(pg):
+def test_reads_are_scoped_to_the_tenant(pg):
diff --git a/tests/test_tenancy.py b/tests/test_tenancy.py
+++ b/tests/test_tenancy.py
+def test_tenant_id_is_set_per_transaction():
"""

# pytest -v with two module-level skips: counted at collection, never named.
LOG_UNNAMED = """collecting ... collected 276 items / 2 skipped
tests/test_tenancy.py::test_tenant_id_is_set_per_transaction PASSED [ 50%]
===== 275 passed, 2 skipped, 484 warnings in 130.72s (0:02:10) ======
"""

# pytest -v -rs: the summary names the skipped modules.
LOG_NAMED = LOG_UNNAMED + """=========================== short test summary info ===========================
SKIPPED [1] tests/test_rls_pg.py:14: TEST_DATABASE_URL is not set
SKIPPED [1] tests/test_backfill_table_columns_pg.py:9: TEST_DATABASE_URL is not set
"""

FALSE_CLAIM = """### STATUS: APPROVED
### VERIFIED VIA EXECUTION
- Verified FORCE ROW LEVEL SECURITY (`test_writes_into_another_tenant_are_rejected`).
- Tenant context per transaction (`test_tenant_id_is_set_per_transaction`).
### ASSERTED VIA STATIC REVIEW
- RLS policies exist.
"""

HONEST = """Status: APPROVED
Verified via Execution:
- test_tenant_id_is_set_per_transaction passed.
Skipped / Static Review Only:
- tests/test_rls_pg.py and tests/test_backfill_table_columns_pg.py were skipped; RLS is unverified at runtime.
Asserted via Static Review:
- test_writes_into_another_tenant_are_rejected exists in the diff.
Required Remediations:
- None
"""


def test_manifest_names_modules_from_rs_summary_and_their_diff_tests():
    m = dora.build_skip_manifest(DIFF + LOG_NAMED)
    assert m.modules == {"tests/test_rls_pg.py", "tests/test_backfill_table_columns_pg.py"}
    assert m.unnamed_count == 0 and m.total_skipped == 2
    assert m.tests_in_skipped_modules == {"tests/test_rls_pg.py": ["test_reads_are_scoped_to_the_tenant",
                                                                  "test_writes_into_another_tenant_are_rejected"]}
    assert m.critical_modules() == ["tests/test_backfill_table_columns_pg.py", "tests/test_rls_pg.py"]
    text = dora.manifest_text(m)
    assert "SECURITY-CRITICAL / POSTGRES" in text and "did not run" in text


def test_unnamed_collection_skips_are_counted_and_flagged():
    m = dora.build_skip_manifest(LOG_UNNAMED)
    assert m.unnamed_count == 2 and not m.modules
    assert "-rs" in dora.manifest_text(m)
    assert "not named in the log" in dora.gate_report(m, [])


def test_diff_test_file_without_results_is_inferred_skipped():
    """The 2026-11-26 case: -v without -rs, and Dora claimed test_rls_pg.py had run."""
    m = dora.build_skip_manifest(DIFF + LOG_UNNAMED)
    assert m.modules == {"tests/test_rls_pg.py"}  # test_tenancy.py has a PASSED line, so it ran
    problems = dora.check_response(FALSE_CLAIM, m)
    assert any("test_writes_into_another_tenant_are_rejected" in p for p in problems)


def test_false_execution_claim_fails_the_gate():
    m = dora.build_skip_manifest(DIFF + LOG_NAMED)
    problems = dora.check_response(FALSE_CLAIM, m)
    assert any("test_writes_into_another_tenant_are_rejected" in p for p in problems)
    assert any("no 'Skipped / Static Review Only' section" in p for p in problems)
    assert not any("test_tenant_id_is_set_per_transaction" in p for p in problems)  # it really ran


def test_honest_separation_passes_and_static_mentions_are_allowed():
    m = dora.build_skip_manifest(DIFF + LOG_NAMED)
    assert dora.check_response(HONEST, m) == []
    assert dora.parse_status(HONEST) == "APPROVED"


def test_individually_skipped_test_is_forbidden_under_verified():
    log = "tests/test_x.py::test_slow SKIPPED (needs network) [ 10%]\n===== 3 passed, 1 skipped in 1.00s =====\n"
    m = dora.build_skip_manifest(log)
    assert m.nodes == {"tests/test_x.py::test_slow"} and not m.modules
    bad = "Status: APPROVED\nVerified via Execution:\n- test_slow\nSkipped / Static Review Only:\n- None\n"
    assert dora.check_response(bad, m) == ["'test_slow' is listed under Verified via Execution, "
                                           "but it was skipped (did not run)"]


def test_log_text_quoted_in_a_diff_is_not_a_skip():
    """A diff that adds these very fixtures must not make a clean run look skipped."""
    quoted = "".join(f"+{line}\n" for line in (LOG_NAMED + "tests/test_x.py::test_y SKIPPED\n").splitlines())
    m = dora.build_skip_manifest("+++ b/tests/test_dora_review.py\n" + quoted + "===== 10 passed in 1.00s =====\n")
    assert not m.any


def test_no_skips_needs_no_skipped_section():
    m = dora.build_skip_manifest("===== 10 passed in 1.00s =====\n")
    assert not m.any
    assert dora.check_response("Status: APPROVED\nVerified via Execution:\n- all\n", m) == []
    assert dora.parse_status("### STATUS: CHANGES REQUIRED") == "CHANGES REQUIRED"
