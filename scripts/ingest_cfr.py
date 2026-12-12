"""Ingest Title 34 CFR from the eCFR versioner API into cfr_sections / cfr_chunks (app/services/cfr_ingestor.py).

    python scripts/ingest_cfr.py                        # Parts 600, 602, 668 at eCFR's latest issue date
    python scripts/ingest_cfr.py --include-optional     # also Parts 106 (Title IX) and 100 (Title VI)
    python scripts/ingest_cfr.py --parts 602 --date 2026-12-08
    python scripts/ingest_cfr.py --fixtures tests/fixtures/ecfr --no-embed    # offline, no Vertex

Embeddings use Vertex AI (CFR_EMBEDDING_MODEL, GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION). --no-embed
stores sections and chunks only; the scanner then reports semantic.status=index_empty until they are
embedded by a later run. Re-running is idempotent: unchanged sections are kept, missing embeddings filled.
Exit codes: 0 done, 1 eCFR or embedding failure (the failing part is rolled back; earlier parts stay).
"""
import argparse
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv=None):
    from app.services.cfr_ingestor import OPTIONAL_PARTS, PRIORITY_PARTS
    parser = argparse.ArgumentParser(description="Ingest Title 34 CFR parts from eCFR")
    parser.add_argument("--parts", default=",".join(PRIORITY_PARTS))
    parser.add_argument("--include-optional", action="store_true", help=f"add Parts {', '.join(OPTIONAL_PARTS)}")
    parser.add_argument("--date", type=date.fromisoformat, default=None, help="eCFR snapshot (YYYY-MM-DD)")
    parser.add_argument("--fixtures", default=None, help="read eCFR files from this folder instead of the API")
    parser.add_argument("--no-embed", action="store_true")
    args = parser.parse_args(argv)
    parts = [p.strip() for p in args.parts.split(",") if p.strip()]
    if args.include_optional:
        parts += [p for p in OPTIONAL_PARTS if p not in parts]

    from app import create_app
    from app.services.cfr_ingestor import EcfrClient, EcfrError, ingest
    from app.services.embeddings import EmbeddingError, VertexEmbedder

    app = create_app()
    with app.app_context():
        embedder = None if args.no_embed else VertexEmbedder()
        try:
            snapshot, summaries = ingest(parts, EcfrClient(fixtures_dir=args.fixtures), embedder=embedder,
                                         snapshot_date=args.date)
        except EcfrError as e:
            print(f"ERROR eCFR {e.code}: {e.message}")
            return 1
        except EmbeddingError as e:
            print(f"ERROR embeddings {e.code}: {e.message}")
            return 1
    for s in summaries:
        print(f"PART {s.part} snapshot {snapshot}: {s.sections} sections ({s.sections_new} new, "
              f"{s.sections_unchanged} unchanged), {s.chunks} chunks, {s.embedded} embedded")
    if args.no_embed:
        print("Embeddings skipped (--no-embed): semantic retrieval stays unavailable until a run embeds them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
