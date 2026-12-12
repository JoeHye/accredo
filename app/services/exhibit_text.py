"""Text of an uploaded exhibit, for the citation scanner.

Reads the stored file (gs:// object or local development path, as app/exhibit_routes.py stored it) and
extracts text from PDF (pypdf) and DOCX (python-docx, paragraphs and table cells). Legacy .doc and images
are refused with code `unsupported_type`: there is no OCR, and nothing pretends a scanned page was read.
A PDF whose pages yield no text (a scan) is refused with `no_text`.

GCS reads retry 429/5xx/connection errors on the 2s/4s/8s schedule; 403/404 are definite failures.
"""
import io
import logging
import os

from app.services import retry

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 200_000
GCS_TIMEOUT_SECONDS = 15


class ExhibitTextError(Exception):
    """code: unsupported_type, no_text, storage_not_found, storage_error, unreadable."""

    def __init__(self, code, message, status):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _read_gcs(path):
    from google.api_core import exceptions as gexc
    from google.cloud import storage
    bucket_name, _, blob_path = path[len("gs://"):].partition("/")
    waits = retry.delays()
    attempt = 0
    while True:
        attempt += 1
        try:
            return storage.Client().bucket(bucket_name).blob(blob_path).download_as_bytes(timeout=GCS_TIMEOUT_SECONDS)
        except gexc.NotFound as e:
            raise ExhibitTextError("storage_not_found", "The exhibit file is missing from storage", 404) from e
        except gexc.Forbidden as e:
            raise ExhibitTextError("storage_error", "The server is not allowed to read the exhibit file", 500) from e
        except (gexc.TooManyRequests, gexc.ServerError, gexc.ServiceUnavailable, ConnectionError, TimeoutError) as e:
            if attempt <= len(waits):
                logger.warning(f"GCS read of exhibit failed ({type(e).__name__}, attempt {attempt}); retrying")
                retry.sleep(waits[attempt - 1])
                continue
            raise ExhibitTextError("storage_error", "File storage is unavailable; try again shortly", 503) from e


def read_bytes(path):
    if path.startswith("gs://"):
        return _read_gcs(path)
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError as e:
        raise ExhibitTextError("storage_not_found", "The exhibit file is missing from storage", 404) from e
    except OSError as e:
        raise ExhibitTextError("storage_error", "The exhibit file could not be read", 500) from e


def extract_text(filename, data):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "pdf":
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
        try:
            reader = PdfReader(io.BytesIO(data))
            text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
        except (PdfReadError, ValueError, KeyError) as e:
            raise ExhibitTextError("unreadable", "The PDF could not be read", 422) from e
    elif ext == "docx":
        import docx
        try:
            d = docx.Document(io.BytesIO(data))
        except Exception as e:  # python-docx raises zipfile/lxml/ValueError variants for a bad file
            raise ExhibitTextError("unreadable", "The DOCX file could not be read", 422) from e
        parts = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    else:
        raise ExhibitTextError("unsupported_type",
                               f"Exhibits of type .{ext or '?'} cannot be scanned (PDF and DOCX only; no OCR)", 422)
    if not text.strip():
        raise ExhibitTextError("no_text", "No text could be extracted (a scanned image PDF has none)", 422)
    return text[:MAX_TEXT_CHARS]


def exhibit_text(evidence):
    """Text of an EvidenceDocument row; ExhibitTextError on any failure."""
    return extract_text(evidence.filename or os.path.basename(evidence.gcs_path), read_bytes(evidence.gcs_path))
