"""Text embeddings on Vertex AI (google-genai), the one network embedder.

`VertexEmbedder.embed(texts, task)` returns one vector per text. 429, 5xx and timeouts are retried on the
shared 2s/4s/8s schedule (app/services/retry.py); any other API error, or a reply with the wrong number of
vectors, raises `EmbeddingError` at once. There is no fallback model: the model name is stored with every
vector, and the retriever only compares vectors from the same model.

Settings: CFR_EMBEDDING_MODEL (default text-embedding-005), GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION.
"""
import logging
import os

from app.services import retry

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "text-embedding-005"
DIMENSIONS = 768
BATCH_SIZE = 16          # keeps a request well under the model's per-request token limit
REQUEST_TIMEOUT_MS = 30_000
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class EmbeddingError(Exception):
    """code: not_configured, upstream_error, timeout, bad_response. `message` is safe to show users."""

    def __init__(self, code, message, status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def configured_model():
    return os.environ.get("CFR_EMBEDDING_MODEL", "").strip() or DEFAULT_MODEL


class VertexEmbedder:
    def __init__(self, model=None, project=None, location=None, client=None):
        self.model = model or configured_model()
        self._project = project or os.environ.get("GOOGLE_CLOUD_PROJECT")
        self._location = location or os.environ.get("GOOGLE_CLOUD_LOCATION")
        self._client = client

    def _get_client(self):
        if self._client is None:
            if not self._project or not self._location:
                raise EmbeddingError("not_configured",
                                     "Embeddings need GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION")
            from google import genai
            from google.genai import types as genai_types
            self._client = genai.Client(vertexai=True, project=self._project, location=self._location,
                                        http_options=genai_types.HttpOptions(timeout=REQUEST_TIMEOUT_MS))
        return self._client

    def embed(self, texts, task="RETRIEVAL_DOCUMENT"):
        texts = list(texts)
        out = []
        for i in range(0, len(texts), BATCH_SIZE):
            out.extend(self._embed_batch(texts[i:i + BATCH_SIZE], task))
        return out

    def _embed_batch(self, batch, task):
        import httpx
        from google.genai import errors as genai_errors
        from google.genai import types as genai_types
        client = self._get_client()
        waits = retry.delays()
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = client.models.embed_content(
                    model=self.model, contents=batch,
                    config=genai_types.EmbedContentConfig(task_type=task, output_dimensionality=DIMENSIONS))
            except genai_errors.APIError as e:
                if e.code in RETRYABLE_STATUS and attempt <= len(waits):
                    logger.warning(f"Embedding call failed with HTTP {e.code} (attempt {attempt}); retrying")
                    retry.sleep(waits[attempt - 1])
                    continue
                raise EmbeddingError("upstream_error", f"The embedding service returned HTTP {e.code}",
                                     status=e.code) from e
            except (TimeoutError, httpx.TimeoutException) as e:
                if attempt <= len(waits):
                    logger.warning(f"Embedding call timed out (attempt {attempt}); retrying")
                    retry.sleep(waits[attempt - 1])
                    continue
                raise EmbeddingError("timeout", "The embedding service timed out") from e
            vectors = [list(e.values or []) for e in (resp.embeddings or [])]
            if len(vectors) != len(batch) or any(len(v) != DIMENSIONS for v in vectors):
                raise EmbeddingError("bad_response",
                                     f"The embedding service returned {len(vectors)} vectors for {len(batch)} texts")
            return vectors
