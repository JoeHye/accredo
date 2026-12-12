"""Test doubles for the CFR index and scanner. No network."""
import hashlib
import math
import re

from app.services.embeddings import DIMENSIONS

_STOP = {"the", "of", "and", "a", "an", "to", "in", "for", "or", "on", "by", "with", "is", "are", "be", "that",
         "this", "its", "as", "at", "from", "under", "cfr", "any", "must", "shall", "which", "if", "not", "it"}


class HashingEmbedder:
    """Deterministic bag-of-stems vectors: exercises the retrieval plumbing, not semantic quality."""

    def __init__(self, model="fake-hash-embedder"):
        self.model = model
        self.calls = []

    def _vec(self, text):
        v = [0.0] * DIMENSIONS
        for tok in re.findall(r"[a-z]{3,}", text.lower()):
            if tok in _STOP:
                continue
            stem = tok[:6]
            v[int(hashlib.sha256(stem.encode()).hexdigest(), 16) % DIMENSIONS] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts, task="RETRIEVAL_DOCUMENT"):
        texts = list(texts)
        self.calls.append((task, len(texts)))
        return [self._vec(t) for t in texts]


class FailingEmbedder(HashingEmbedder):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def embed(self, texts, task="RETRIEVAL_DOCUMENT"):
        raise self.error
