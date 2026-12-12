"""Title 34 CFR ingestion: eCFR client retries and errors, XML -> Markdown normalization, chunking, the
idempotent upsert into cfr_sections/cfr_chunks, embeddings, and the Vertex embedder's retry loop.
Offline: eCFR responses come from tests/fixtures/ecfr (real API output, see its README) or mocks."""
import os
from datetime import date
from types import SimpleNamespace

import pytest
import requests

from app import create_app, db
from app.models import CfrChunk, CfrSection
from app.services import cfr_ingestor, embeddings, retry
from app.services.cfr_ingestor import (MAX_CHUNK_CHARS, EcfrClient, EcfrError, chunk_section, ingest, parse_part,
                                       part_ancestry)
from app.services.embeddings import EmbeddingError, VertexEmbedder
from tests._fakes import FailingEmbedder, HashingEmbedder

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ecfr")
SNAPSHOT = date(2026, 12, 8)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(retry, "sleep", slept.append)
    return slept


@pytest.fixture
def client():
    return EcfrClient(fixtures_dir=FIXTURES)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    a = create_app()
    a.config["TESTING"] = True
    return a


def records(client, part):
    return parse_part(client.part_xml(part, SNAPSHOT), part, SNAPSHOT, client.part_versions(part),
                      part_ancestry(client.structure(SNAPSHOT), part))


def by_section(recs, number):
    return next(r for r in recs if r.section == number)


# ---------- parsing and normalization ----------

def test_602_22_keeps_full_hierarchy_citation_and_dates(client):
    r = by_section(records(client, "602"), "602.22")
    assert r.citation == "34 CFR § 602.22"
    assert r.heading == "Substantive changes and other reporting requirements."
    assert [(h["level"], h["identifier"]) for h in r.hierarchy] == [
        ("title", "34"), ("subtitle", "B"), ("chapter", "VI"), ("part", "602"), ("subpart", "B"),
        ("subject_group", r.hierarchy[5]["identifier"]), ("section", "602.22")]
    assert r.level("subchapter") is None          # Title 34 has no subchapters
    assert r.ecfr_snapshot_date == SNAPSHOT
    # eCFR adds a version on 2026-10-30 only to link the pending amendment; the text dates from 2022-10-20.
    assert r.effective_date == date(2022, 10, 20)
    assert r.pending_amendments == ["Link to an amendment published at 91 FR 68723, Oct. 30, 2026."]
    md = r.markdown
    assert md.startswith("# 34 CFR § 602.22 Substantive changes and other reporting requirements.\n")
    assert "Title 34 > Subtitle B > Chapter VI > Part 602 > Subpart B > § 602.22" in md
    assert "Current text effective: 2022-10-20 · eCFR snapshot: 2026-12-08" in md
    assert "Pending amendment (not yet in force): Link to an amendment published at 91 FR 68723" in md
    assert "(a)(1) If the agency accredits institutions" in md
    assert "_[84 FR 58922, Nov. 1, 2019, as amended at 87 FR 63692, Oct. 20, 2022]_" in md


def test_668_43_and_106_40(client):
    r = by_section(records(client, "668"), "668.43")
    assert r.citation == "34 CFR § 668.43" and r.subpart == "D"
    assert r.effective_date == date(2024, 7, 11)
    assert len(r.pending_amendments) == 2
    t9 = by_section(records(client, "106"), "106.40")
    assert [(h["level"], h["identifier"]) for h in t9.hierarchy][:4] == [
        ("title", "34"), ("subtitle", "B"), ("chapter", "I"), ("part", "106")]
    assert "*Pregnancy and related conditions.*" in t9.markdown


def test_all_parts_parse_and_skip_reserved(client):
    counts = {p: len(records(client, p)) for p in ("600", "602", "668", "106", "100")}
    assert counts["602"] >= 30 and counts["600"] >= 20 and counts["106"] >= 40 and counts["100"] >= 10
    assert counts["668"] == 4          # trimmed fixture: 668.14, 668.41-668.43
    for p in ("600", "602", "106", "100"):
        for r in records(client, p):
            assert r.paragraphs and "[Reserved]" not in r.heading
            assert r.citation.startswith("34 CFR")


def test_normalization_is_deterministic(client):
    a, b = records(client, "602"), records(client, "602")
    assert [r.content_sha256 for r in a] == [r.content_sha256 for r in b]
    assert len({r.citation for r in a}) == len(a)


def test_chunks_never_cross_a_section_and_respect_the_size_cap(client):
    for p in ("602", "668", "106"):
        for r in records(client, p):
            chunks = chunk_section(r)
            assert chunks
            header = chunks[0].split("\n", 1)[0]
            assert header.startswith(f"{r.citation} ")
            for c in chunks:
                assert c.startswith(header + "\n") and len(c) <= MAX_CHUNK_CHARS
            body = "".join(c.split("\n", 1)[1] for c in chunks).replace("\n", "").replace(" ", "")
            assert body == "".join(r.paragraphs).replace(" ", "")


def test_long_paragraph_is_split_on_sentences():
    r = cfr_ingestor.SectionRecord(citation="34 CFR § 1.1", part="1", subpart=None, section="1.1", heading="Test.",
                                   hierarchy=[], paragraphs=["Sentence number one is here. " * 200],
                                   pending_amendments=[], effective_date=None, ecfr_snapshot_date=SNAPSHOT)
    chunks = chunk_section(r, max_chars=500)
    assert len(chunks) > 5 and all(len(c) <= 500 for c in chunks)


APPENDIX_XML = """<DIV5 N="668" TYPE="PART"><HEAD>PART 668</HEAD>
<DIV6 N="B" TYPE="SUBPART"><HEAD>Subpart B</HEAD>
<DIV9 N="Appendix A" TYPE="APPENDIX"><HEAD>Appendix A to Subpart B of Part 668\u2014Audit Standards</HEAD><P>Audit text.</P></DIV9>
</DIV6>
<DIV6 N="D" TYPE="SUBPART"><HEAD>Subpart D</HEAD>
<DIV9 N="Appendix A" TYPE="APPENDIX"><HEAD>Appendix A to Subpart D of Part 668\u2014Crime Definitions</HEAD><P>Crime text.</P></DIV9>
</DIV6></DIV5>"""


def test_appendices_of_different_subparts_get_distinct_citations():
    recs = parse_part(APPENDIX_XML, "668", SNAPSHOT, {}, [])
    assert [r.citation for r in recs] == ["34 CFR Part 668, Subpart B, Appendix A",
                                          "34 CFR Part 668, Subpart D, Appendix A"]


def test_duplicate_citations_in_a_part_are_refused():
    xml = APPENDIX_XML.replace('<DIV6 N="D" TYPE="SUBPART">', '<DIV6 N="B" TYPE="SUBPART">')
    with pytest.raises(EcfrError, match="two elements cited as"):
        parse_part(xml, "668", SNAPSHOT, {}, [])


def test_bad_xml_and_missing_part(client):
    with pytest.raises(EcfrError) as e:
        parse_part("<DIV5 N='602' TYPE='PART'><unclosed>", "602", SNAPSHOT, {}, [])
    assert e.value.code == "bad_response"
    with pytest.raises(EcfrError) as e:
        parse_part(client.part_xml("602", SNAPSHOT), "600", SNAPSHOT, {}, [])
    assert e.value.code == "bad_response"
    with pytest.raises(EcfrError):
        part_ancestry(client.structure(SNAPSHOT), "999")


# ---------- client: retries and typed errors ----------

class FakeSession:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, params))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body, hdrs = item if len(item) == 3 else (*item, {})
        return SimpleNamespace(status_code=status, text=body, headers=hdrs)


def test_client_retries_5xx_then_succeeds(no_sleep):
    s = FakeSession([(503, ""), (502, ""), (200, '{"titles": [{"number": 34, "latest_issue_date": "2026-12-08"}]}')])
    assert EcfrClient(session=s).title_info()["number"] == 34
    assert len(s.calls) == 3 and len(no_sleep) == 2
    assert 1.6 <= no_sleep[0] <= 2.4 and 3.2 <= no_sleep[1] <= 4.8


def test_client_uses_retry_after_capped_at_60(no_sleep):
    s = FakeSession([(429, "", {"Retry-After": "7"}), (429, "", {"Retry-After": "600"}), (200, "<x/>")])
    assert EcfrClient(session=s).part_xml("602", SNAPSHOT) == "<x/>"
    assert no_sleep == [7.0, 60.0]
    assert s.calls[0] == ("https://www.ecfr.gov/api/versioner/v1/full/2026-12-08/title-34.xml", {"part": "602"})


def test_client_404_is_definite(no_sleep):
    s = FakeSession([(404, "not found")])
    with pytest.raises(EcfrError) as e:
        EcfrClient(session=s).part_versions("999")
    assert e.value.code == "http_error" and e.value.status == 404 and no_sleep == []


def test_client_gives_up_after_four_attempts(no_sleep):
    s = FakeSession([requests.ConnectionError("down")] * 4)
    with pytest.raises(EcfrError) as e:
        EcfrClient(session=s).structure(SNAPSHOT)
    assert e.value.code == "unavailable" and len(s.calls) == 4 and len(no_sleep) == 3
    s = FakeSession([(503, "")] * 4)
    with pytest.raises(EcfrError) as e:
        EcfrClient(session=s).structure(SNAPSHOT)
    assert e.value.code == "unavailable" and e.value.status == 503


def test_client_rejects_bad_json(no_sleep):
    with pytest.raises(EcfrError) as e:
        EcfrClient(session=FakeSession([(200, "<html>")])).title_info()
    assert e.value.code == "bad_response"


def test_retry_schedule_bounds():
    lo, hi = retry.delays(rng=lambda: 0.0), retry.delays(rng=lambda: 1.0)
    assert lo == pytest.approx([1.6, 3.2, 6.4]) and hi == pytest.approx([2.4, 4.8, 9.6])


# ---------- ingest into the database ----------

def test_ingest_stores_sections_chunks_and_embeddings_idempotently(app, client):
    emb = HashingEmbedder()
    with app.app_context():
        snapshot, summaries = ingest(["602", "668"], client, embedder=emb)
        assert snapshot == SNAPSHOT
        assert [(s.part, s.sections_new, s.sections_unchanged) for s in summaries] == [
            ("602", summaries[0].sections, 0), ("668", 4, 0)]
        total_chunks = CfrChunk.query.count()
        assert total_chunks == sum(s.chunks for s in summaries) == sum(s.embedded for s in summaries)
        row = CfrSection.query.filter_by(citation="34 CFR § 602.22").one()
        assert row.ecfr_snapshot_date == SNAPSHOT and row.effective_date == date(2022, 10, 20)
        assert row.chapter == "VI" and row.subtitle == "B" and row.subchapter is None and row.subpart == "B"
        assert all(c.embedding_model == "fake-hash-embedder" and len(c.embedding) == 768
                   for c in CfrChunk.query.all())

        emb.calls.clear()
        _, again = ingest(["602", "668"], client, embedder=emb)
        assert all(s.sections_unchanged == s.sections and s.sections_new == 0 and s.embedded == 0 for s in again)
        assert CfrChunk.query.count() == total_chunks and emb.calls == []


def test_no_embed_then_embed_fills_missing_vectors(app, client):
    with app.app_context():
        ingest(["602"], client, embedder=None)
        assert CfrChunk.query.filter(CfrChunk.embedding.isnot(None)).count() == 0
        _, s = ingest(["602"], client, embedder=HashingEmbedder())
        assert s[0].sections_unchanged == s[0].sections and s[0].embedded == CfrChunk.query.count() > 0


def test_embedding_failure_rolls_back_the_part(app, client):
    with app.app_context():
        ingest(["600"], client, embedder=HashingEmbedder())
        before = CfrSection.query.count()
        with pytest.raises(EmbeddingError):
            ingest(["602"], client, embedder=FailingEmbedder(EmbeddingError("upstream_error", "HTTP 500", 500)))
        assert CfrSection.query.count() == before
        assert CfrSection.query.filter_by(part="602").count() == 0


def test_snapshot_after_latest_issue_is_refused(app, client):
    with app.app_context(), pytest.raises(EcfrError):
        ingest(["602"], client, snapshot_date=date(2027, 1, 1))


def test_empty_part_is_an_error(app, client, monkeypatch):
    monkeypatch.setattr(cfr_ingestor, "parse_part", lambda *a, **k: [])
    with app.app_context(), pytest.raises(EcfrError) as e:
        ingest(["602"], client)
    assert e.value.code == "empty_part"


def test_cli_offline_run(app, tmp_path, monkeypatch, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "ingest_cfr", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "ingest_cfr.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--fixtures", FIXTURES, "--parts", "602", "--include-optional", "--no-embed"]) == 0
    out = capsys.readouterr().out
    assert "PART 602 snapshot 2026-12-08" in out and "PART 106" in out and "PART 100" in out
    assert "Embeddings skipped" in out


# ---------- Vertex embedder retry loop (google-genai mocked) ----------

class FakeModels:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def embed_content(self, model, contents, config):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        n = len(contents) if item == "ok" else item
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * embeddings.DIMENSIONS) for _ in range(n)])


def _api_error(code):
    from google.genai import errors as genai_errors
    return genai_errors.APIError(code, {"error": {"code": code, "message": "x", "status": "X"}})


def test_vertex_embedder_retries_then_succeeds(no_sleep):
    models = FakeModels([_api_error(503), _api_error(429), "ok"])
    emb = VertexEmbedder(model="text-embedding-005", client=SimpleNamespace(models=models))
    assert len(emb.embed(["a", "b"])) == 2 and models.calls == 3 and len(no_sleep) == 2


def test_vertex_embedder_definite_and_malformed_errors(no_sleep):
    emb = VertexEmbedder(model="m", client=SimpleNamespace(models=FakeModels([_api_error(400)])))
    with pytest.raises(EmbeddingError) as e:
        emb.embed(["a"])
    assert e.value.code == "upstream_error" and e.value.status == 400 and no_sleep == []
    emb = VertexEmbedder(model="m", client=SimpleNamespace(models=FakeModels([1])))
    with pytest.raises(EmbeddingError) as e:
        emb.embed(["a", "b"])
    assert e.value.code == "bad_response"


def test_vertex_embedder_batches(no_sleep):
    models = FakeModels(["ok"] * 3)
    emb = VertexEmbedder(model="m", client=SimpleNamespace(models=models))
    assert len(emb.embed([str(i) for i in range(embeddings.BATCH_SIZE * 2 + 1)])) == embeddings.BATCH_SIZE * 2 + 1
    assert models.calls == 3


def test_vertex_embedder_needs_project(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    with pytest.raises(EmbeddingError) as e:
        VertexEmbedder().embed(["a"])
    assert e.value.code == "not_configured"
