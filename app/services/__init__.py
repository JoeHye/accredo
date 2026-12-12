"""Services for the Title 34 CFR index and the 91 FR 79690 citation scanner.

retry          backoff schedule shared by every network call here (2s/4s/8s, +/-20% jitter)
pii            same-length masking of personal data before text is scanned, embedded or logged
embeddings     Vertex AI text embeddings (the only network embedder)
cfr_ingestor   eCFR versioner API -> normalized Markdown sections and chunks (cfr_sections/cfr_chunks)
registry       the versioned rescinded-guidance registry in the database
citation_scanner  deterministic registry matcher + semantic surviving-authority retriever
exhibit_text   text extraction from uploaded exhibits (PDF, DOCX)
"""
