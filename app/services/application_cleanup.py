"""Removing SER applications and their stored exhibit files.

Shared by DELETE /api/applications/<id> (one application, its owner) and
scripts/reset_alpha_workspace.py (every application, an operator).

Exhibit files live at gs://<bucket>/applications/<application id>/exhibits/<name> (or, in local
development, directly in the upload folder). Every path is checked against that shape before
anything is deleted, so a bad row can never point a delete at another application's files.

delete_application() order, all inside the caller's transaction (the caller commits or rolls back):
1. Read the application's exhibit paths and check them.
2. Detach citation_scan_logs (application_id -> NULL; the scan audit trail is kept) and delete the
   rows children first: evidence_documents, table_row_data, responses, status_histories,
   subsection_assignments, application_members, applications. Children go first because the
   PostgreSQL row-level security policies decide a child row's visibility by its parent's
   existence (migration 0002); deleting the application first would hide its children.
3. Delete each recorded exhibit file, then sweep gs://<bucket>/applications/<id>/exhibits/ for
   files no row points to (uploads whose database insert failed). A file that is already missing
   counts as deleted; a transient storage error (storage_unavailable) is retried 2/4/8 s +/-20%.
   Any other storage error raises CleanupAborted, and the caller's rollback keeps every row, so a
   retry later finds the same rows and treats files already removed as deleted.
"""
import logging
import os
import re

from sqlalchemy import text

logger = logging.getLogger(__name__)

TRANSIENT_STORAGE_CODES = {"storage_unavailable"}
_EXHIBIT_PATH = re.compile(r"^applications/(\d+)/exhibits/[^/]+$")

# Per-application deletes, children before parents (see the module docstring).
_RESPONSES_OF_APP = "SELECT id FROM responses WHERE application_id = :app_id"
APPLICATION_DELETES = (
    ("evidence_documents", f"DELETE FROM evidence_documents WHERE response_id IN ({_RESPONSES_OF_APP})"),
    ("table_row_data", f"DELETE FROM table_row_data WHERE response_id IN ({_RESPONSES_OF_APP})"),
    ("responses", "DELETE FROM responses WHERE application_id = :app_id"),
    ("status_histories", "DELETE FROM status_histories WHERE application_id = :app_id"),
    ("subsection_assignments", "DELETE FROM subsection_assignments WHERE application_id = :app_id"),
    ("application_members", "DELETE FROM application_members WHERE application_id = :app_id"),
    ("applications", "DELETE FROM applications WHERE id = :app_id"),
)


class CleanupAborted(Exception):
    """A delete was stopped. `code` and `status` are for API answers; the message may name storage
    paths, so it goes to logs and operator output, never to an HTTP response."""

    def __init__(self, message, code="cleanup_aborted", status=500):
        super().__init__(message)
        self.code = code
        self.status = status


def exhibit_prefix(application_id):
    return f"applications/{int(application_id)}/exhibits/"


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
        raise CleanupAborted("exhibit paths outside their application's exhibit storage: " + "; ".join(bad),
                             code="exhibit_path_outside_application", status=409)


def _with_retry(action, what, delays_fn, sleep_fn, out):
    """Run action(); retry transient storage errors on the shared schedule, raise anything else."""
    from app.exhibit_routes import StorageError
    waits = list(delays_fn())
    while True:
        try:
            return action()
        except StorageError as e:
            if e.code in TRANSIENT_STORAGE_CODES and waits:
                wait = waits.pop(0)
                out(f"  transient storage error [{e.code}] on {what}; retrying in {wait:.1f}s")
                sleep_fn(wait)
                continue
            raise CleanupAborted(f"storage error [{e.code}] deleting {what}; no rows were deleted",
                                 code=e.code, status=e.status) from e


def delete_files(exhibits, delete_fn, delays_fn, sleep_fn, out=print):
    """Delete each stored file; transient errors are retried, anything else stops the run."""
    for d in exhibits:
        _with_retry(lambda: delete_fn(d["gcs_path"]), f"evidence {d['id']} ({d['gcs_path']})",
                    delays_fn, sleep_fn, out)
        out(f"  deleted file for evidence {d['id']}: {d['gcs_path']}")


def list_gcs_exhibits(bucket_name, prefix):
    """gs:// paths of every object under prefix in bucket_name. Storage errors are classified."""
    from app.exhibit_routes import GCS_TIMEOUT_SECONDS, StorageError, classify_storage_exception
    try:
        from google.cloud import storage
        blobs = storage.Client().list_blobs(bucket_name, prefix=prefix, timeout=GCS_TIMEOUT_SECONDS)
        return [f"gs://{bucket_name}/{b.name}" for b in blobs]
    except StorageError:
        raise
    except Exception as e:
        classified = classify_storage_exception(e)
        logger.error(f"GCS list failed [{classified.code}] gs://{bucket_name}/{prefix}: {type(e).__name__}: {e}",
                     exc_info=True)
        raise classified from e


def application_exhibits(session, application_id):
    rows = session.execute(text(
        "SELECT e.id, e.gcs_path, r.application_id FROM evidence_documents e "
        "JOIN responses r ON r.id = e.response_id WHERE r.application_id = :app_id ORDER BY e.id"),
        {"app_id": application_id}).all()
    return [{"id": r[0], "gcs_path": r[1], "application_id": r[2]} for r in rows]


def delete_application(session, application_id, *, delete_fn, list_fn, delays_fn, sleep_fn, bucket=None,
                       out=None):
    """Delete one application's rows and files inside the caller's transaction (see module docstring).

    Returns {"rows_deleted": {table: n}, "citation_scan_logs_detached": n,
             "exhibit_files_deleted": n, "orphan_files_swept": n}. The caller must commit on return and
    roll back on any exception.
    """
    out = out or (lambda line: logger.info(line))
    exhibits = application_exhibits(session, application_id)
    check_paths(exhibits, {application_id})

    params = {"app_id": application_id}
    detached = session.execute(text(
        "UPDATE citation_scan_logs SET application_id = NULL WHERE application_id = :app_id"), params).rowcount
    rows_deleted = {}
    for table, sql in APPLICATION_DELETES:
        rows_deleted[table] = session.execute(text(sql), params).rowcount
    if rows_deleted["applications"] != 1:
        raise CleanupAborted(f"application {application_id} was not deleted (0 rows: missing or not visible)",
                             code="application_not_found", status=404)

    delete_files(exhibits, delete_fn, delays_fn, sleep_fn, out)

    swept = 0
    if bucket:
        recorded = {d["gcs_path"] for d in exhibits}
        prefix = exhibit_prefix(application_id)
        listed = _with_retry(lambda: list_fn(bucket, prefix), f"listing gs://{bucket}/{prefix}",
                             delays_fn, sleep_fn, out)
        for path in listed:
            if path in recorded:
                continue
            if not path.startswith(f"gs://{bucket}/{prefix}"):
                raise CleanupAborted(f"listed object outside {prefix}: {path}",
                                     code="exhibit_path_outside_application", status=409)
            _with_retry(lambda: delete_fn(path), f"orphan {path}", delays_fn, sleep_fn, out)
            out(f"  deleted orphaned exhibit file {path}")
            swept += 1

    return {"rows_deleted": rows_deleted, "citation_scan_logs_detached": detached,
            "exhibit_files_deleted": len(exhibits), "orphan_files_swept": swept}
