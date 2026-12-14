"""Reset the alpha workspace: remove every SER application, its answers and its exhibit files.

    python scripts/reset_alpha_workspace.py                       # dry run (default): report only
    python scripts/reset_alpha_workspace.py --execute --expect-applications N [--expect-exhibits M]

Removed (all rows): citation_scan_logs, evidence_documents (and their stored files), table_row_data,
responses, status_histories, subsection_assignments, application_members, applications.

Kept, and checked unchanged before the commit: users, portfolios, invite_tokens, standard_packs,
criteria, cfr_sections, cfr_chunks, rescinded_guidance_registries, rescinded_guidance_entries,
compliance_events. Portfolio cover-page fields (institution name, founding year, mission) are kept.

Order under --execute:
1. Re-read everything and require --expect-applications (and --expect-exhibits, if given) to match,
   so a run never removes more than the dry run showed.
2. Delete every evidence_documents.gcs_path file (gs:// or local). A file that is already missing
   counts as deleted; a transient storage error is retried (2/4/8 s +/-20%); any other storage
   error stops the run before a single row is deleted. A gs:// path outside
   applications/<its application id>/exhibits/ (or a local path outside the upload folder) stops
   the run before any file is deleted.
3. Delete the rows in one transaction, check the kept tables' counts are unchanged and the removed
   tables are empty, then commit. Any mismatch rolls the whole transaction back.

On PostgreSQL the work runs in the RLS system context (tenancy.system_context), so every tenant's
rows are seen. Exit codes: 0 done (or dry run), 1 aborted (nothing deleted from the database).
"""
import argparse
import logging
import os
import re
import sys

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

logger = logging.getLogger("reset_alpha_workspace")

# Children before parents, so foreign keys hold at every statement.
REMOVED_TABLES = (
    "citation_scan_logs",
    "evidence_documents",
    "table_row_data",
    "responses",
    "status_histories",
    "subsection_assignments",
    "application_members",
    "applications",
)
KEPT_TABLES = (
    "users",
    "portfolios",
    "invite_tokens",
    "standard_packs",
    "criteria",
    "cfr_sections",
    "cfr_chunks",
    "rescinded_guidance_registries",
    "rescinded_guidance_entries",
    "compliance_events",
)
TRANSIENT_STORAGE_CODES = {"storage_unavailable"}
_EXHIBIT_PATH = re.compile(r"^applications/(\d+)/exhibits/[^/]+$")


class ResetAborted(Exception):
    pass


def table_counts(session, tables):
    from sqlalchemy import text
    return {t: session.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one() for t in tables}


def snapshot(session):
    """Everything the report prints, read in the current transaction."""
    from sqlalchemy import text
    apps = session.execute(text(
        "SELECT a.id, a.portfolio_id, a.status, a.created_at, "
        "(SELECT COUNT(*) FROM responses r WHERE r.application_id = a.id) AS responses "
        "FROM applications a ORDER BY a.id")).all()
    docs = session.execute(text(
        "SELECT e.id, r.application_id, e.gcs_path, e.file_size_bytes "
        "FROM evidence_documents e JOIN responses r ON r.id = e.response_id ORDER BY e.id")).all()
    users = session.execute(text("SELECT id, email FROM users ORDER BY id")).all()
    return {
        "applications": [dict(r._mapping) for r in apps],
        "exhibits": [dict(r._mapping) for r in docs],
        "users": [dict(r._mapping) for r in users],
        "removed_counts": table_counts(session, REMOVED_TABLES),
        "kept_counts": table_counts(session, KEPT_TABLES),
    }


def print_report(snap, out=print):
    out("== Applications (to remove) ==")
    for a in snap["applications"]:
        out(f"  application id={a['id']} portfolio_id={a['portfolio_id']} status={a['status']} "
            f"created_at={a['created_at']} responses={a['responses']}")
    if not snap["applications"]:
        out("  (none)")
    out("== Exhibits (files to delete) ==")
    for d in snap["exhibits"]:
        out(f"  evidence id={d['id']} application_id={d['application_id']} bytes={d['file_size_bytes']} "
            f"path={d['gcs_path']}")
    if not snap["exhibits"]:
        out("  (none)")
    out("== Users (kept) ==")
    for u in snap["users"]:
        out(f"  user id={u['id']} email={u['email']}")
    out("== Row counts: removed tables ==")
    for t, n in snap["removed_counts"].items():
        out(f"  {t}: {n}")
    out("== Row counts: kept tables ==")
    for t, n in snap["kept_counts"].items():
        out(f"  {t}: {n}")


def local_upload_dir():
    """The development upload folder, resolved the way exhibit_routes.upload_file_storage does."""
    import app.exhibit_routes as ex
    return os.path.abspath(os.environ.get("EXHIBIT_UPLOAD_DIR") or os.path.join(
        os.path.abspath(os.path.dirname(ex.__file__)), "..", "instance", "exhibits"))


def check_paths(exhibits, app_ids):
    """Every stored path must be an exhibit of an application being removed: a gs:// object under
    applications/<its application id>/exhibits/, or a file directly in the local upload folder."""
    bad = []
    upload_dir = None
    for d in exhibits:
        path = d["gcs_path"] or ""
        if path.startswith("gs://"):
            m = _EXHIBIT_PATH.match(path[len("gs://"):].partition("/")[2])
            ok = bool(m) and int(m.group(1)) == d["application_id"] and d["application_id"] in app_ids
        else:
            upload_dir = upload_dir or local_upload_dir()
            ok = bool(path) and os.path.dirname(os.path.abspath(path)) == upload_dir
        if not ok:
            bad.append(f"evidence {d['id']}: {path}")
    if bad:
        raise ResetAborted("exhibit paths outside their application's exhibit storage: " + "; ".join(bad))


def delete_files(exhibits, delete_fn, delays_fn, sleep_fn, out=print):
    """Delete each stored file; transient errors are retried, anything else stops the run."""
    from app.exhibit_routes import StorageError
    for d in exhibits:
        waits = list(delays_fn())
        while True:
            try:
                delete_fn(d["gcs_path"])
                out(f"  deleted file for evidence {d['id']}: {d['gcs_path']}")
                break
            except StorageError as e:
                if e.code in TRANSIENT_STORAGE_CODES and waits:
                    wait = waits.pop(0)
                    out(f"  transient storage error [{e.code}] on evidence {d['id']}; retrying in {wait:.1f}s")
                    sleep_fn(wait)
                    continue
                raise ResetAborted(f"storage error [{e.code}] deleting evidence {d['id']} "
                                   f"({d['gcs_path']}); no rows were deleted") from e


def delete_rows(session):
    from sqlalchemy import text
    deleted = {}
    for t in REMOVED_TABLES:
        deleted[t] = session.execute(text(f"DELETE FROM {t}")).rowcount
    return deleted


def run(session, execute, expect_applications=None, expect_exhibits=None, delete_fn=None,
        delays_fn=None, sleep_fn=None, out=print):
    """Report, and under execute delete. Returns the snapshot before and (if executed) after."""
    before = snapshot(session)
    print_report(before, out)
    if not execute:
        session.rollback()
        out("DRY RUN: nothing was deleted. Re-run with --execute --expect-applications "
            f"{len(before['applications'])} --expect-exhibits {len(before['exhibits'])} to remove the above.")
        return before, None

    if expect_applications is None:
        raise ResetAborted("--execute needs --expect-applications N (the count the dry run showed)")
    if len(before["applications"]) != expect_applications:
        raise ResetAborted(f"expected {expect_applications} applications, found {len(before['applications'])}")
    if expect_exhibits is not None and len(before["exhibits"]) != expect_exhibits:
        raise ResetAborted(f"expected {expect_exhibits} exhibits, found {len(before['exhibits'])}")
    check_paths(before["exhibits"], {a["id"] for a in before["applications"]})

    out("== Deleting exhibit files ==")
    delete_files(before["exhibits"], delete_fn, delays_fn, sleep_fn, out)

    out("== Deleting rows (one transaction) ==")
    deleted = delete_rows(session)
    for t, n in deleted.items():
        out(f"  {t}: {n} deleted")
    after_removed = table_counts(session, REMOVED_TABLES)
    after_kept = table_counts(session, KEPT_TABLES)
    problems = [f"{t} still has {n} rows" for t, n in after_removed.items() if n]
    problems += [f"{t} changed {before['kept_counts'][t]} -> {n}"
                 for t, n in after_kept.items() if n != before["kept_counts"][t]]
    if problems:
        session.rollback()
        raise ResetAborted("verification failed, transaction rolled back: " + "; ".join(problems))
    session.commit()

    after = {"removed_counts": table_counts(session, REMOVED_TABLES),
             "kept_counts": table_counts(session, KEPT_TABLES)}
    session.rollback()
    out("== After commit: removed tables ==")
    for t, n in after["removed_counts"].items():
        out(f"  {t}: {n}")
    out("== After commit: kept tables (before -> after) ==")
    for t, n in after["kept_counts"].items():
        out(f"  {t}: {before['kept_counts'][t]} -> {n} {'OK' if n == before['kept_counts'][t] else 'CHANGED'}")
    out("RESET COMPLETE")
    return before, after


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="report only (default)")
    mode.add_argument("--execute", action="store_true", help="delete files and rows")
    p.add_argument("--expect-applications", type=int, help="required with --execute: the dry run's count")
    p.add_argument("--expect-exhibits", type=int, help="optional with --execute: the dry run's count")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    from app import create_app, db, tenancy
    from app.exhibit_routes import delete_file_storage
    from app.services import retry

    app = create_app()
    with app.app_context(), tenancy.system_context(db.session):
        try:
            run(db.session, args.execute, args.expect_applications, args.expect_exhibits,
                delete_fn=delete_file_storage, delays_fn=retry.delays, sleep_fn=retry.sleep)
        except ResetAborted as e:
            db.session.rollback()
            print(f"ABORTED: {e}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
