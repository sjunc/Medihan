"""5단계: RAG. 임시 지식베이스(작은 PDF)로 색인·검색·재색인·폴백을 확인한다. 임베딩은 로컬 방식을 쓴다."""

import json

import pymupdf
import pytest

import app.services.rag_service as rs


def write_pdf(path, pages):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 100), text, fontsize=11)
    doc.save(str(path))


@pytest.fixture
def kb(tmp_path, monkeypatch):
    """임시 지식베이스를 가리키는 새 RAG 엔진."""
    base = tmp_path / "knowledge_base"
    base.mkdir()
    monkeypatch.setattr(rs, "KNOWLEDGE_BASE_DIR", base)
    monkeypatch.setattr(rs, "CHROMA_DIR", base / "chroma_db")
    monkeypatch.setattr(rs, "OCR_CACHE_DIR", base / "ocr_cache")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    write_pdf(base / "diabetes_guide.pdf", ["diabetes fasting glucose 126 diagnosis criteria insulin", "hypoglycemia symptoms sweating shaking"])
    write_pdf(base / "hypertension_guide.pdf", ["hypertension blood pressure 140 90 salt intake 6g per day"])
    return rs.ProductionMedicalRAG(), base


def test_empty_knowledge_base_is_harmless(tmp_path, monkeypatch):
    base = tmp_path / "kb"
    base.mkdir()
    monkeypatch.setattr(rs, "KNOWLEDGE_BASE_DIR", base)
    monkeypatch.setattr(rs, "CHROMA_DIR", base / "chroma_db")
    engine = rs.ProductionMedicalRAG()
    assert engine.ensure_indexed() == 0
    assert engine.search("당뇨") == []
    assert engine.get_status()["file_count"] == 0


def test_indexing_and_status(kb):
    engine, _ = kb
    count = engine.ensure_indexed()
    status = engine.get_status()
    assert count >= 3 and status["chunk_count"] == count and status["file_count"] == 2
    assert "Local" in status["embedding_mode"]


def test_search_finds_relevant_document_with_page(kb):
    engine, _ = kb
    hits = engine.search("fasting glucose diagnosis", top_k=3)
    assert hits and "diabetes_guide" in hits[0]["source_file"]
    assert hits[0]["page"] == 1 and hits[0]["score"] >= 1.5
    assert {"id", "title", "source", "category", "content", "score"} <= set(hits[0])


def test_irrelevant_query_is_filtered_by_threshold(kb):
    engine, _ = kb
    assert engine.search("zzzz qqqq unrelated words", top_k=3) == []


def test_category_filter(kb, monkeypatch):
    engine, base = kb
    write_pdf(base / "확진검사_policy.pdf", ["confirmatory test cost support medical aid"])
    assert rs._infer_category("확진검사_policy.pdf") == "정부정책"
    assert rs._infer_category("함께해요_당뇨병관리.pdf") == "질병정보"
    assert rs._infer_category("other.pdf") == "의학기준"
    hits = engine.search("confirmatory test cost", category="정부정책", top_k=3)
    assert hits and all(h["category"] == "정부정책" for h in hits)
    assert engine.search("confirmatory test cost", category="질병정보", top_k=3) == []


def test_korean_filename_is_categorized_regardless_of_unicode_form():
    import unicodedata

    assert rs._infer_category(unicodedata.normalize("NFD", "확진검사.pdf")) == "정부정책"


def test_reindex_picks_up_new_file(kb):
    engine, base = kb
    before = engine.ensure_indexed()
    write_pdf(base / "new.pdf", ["cholesterol statin lipid lowering"])
    assert engine.ensure_indexed() > before
    assert engine.search("cholesterol statin", top_k=2)


def test_ensure_indexed_is_idempotent(kb):
    engine, _ = kb
    first = engine.ensure_indexed()
    assert engine.ensure_indexed() == first == engine.ensure_indexed(force=True)


def test_broken_pdf_is_skipped(kb):
    engine, base = kb
    (base / "broken.pdf").write_bytes(b"%PDF-1.4 garbage")
    assert engine.ensure_indexed() >= 3  # 정상 파일은 계속 색인된다


def test_scanned_page_uses_ocr_and_caches_result(kb, monkeypatch):
    engine, base = kb
    write_pdf(base / "scan.pdf", [""])  # 텍스트 레이어가 없는 쪽
    calls = []
    monkeypatch.setattr(rs, "_ocr_page", lambda page: calls.append(1) or "scanned hypertension salt restriction")
    docs = rs.load_knowledge_documents()
    scanned = [d for d in docs if d.metadata["source_file"] == "scan.pdf"]
    assert scanned and "scanned hypertension" in scanned[0].page_content
    cache = json.loads((base / "ocr_cache" / "scan.json").read_text(encoding="utf-8"))
    assert cache["pages"]["1"].startswith("scanned")
    rs.load_knowledge_documents()
    assert len(calls) == 1  # 두 번째 로딩은 캐시를 쓴다


def test_changed_file_invalidates_ocr_cache(kb, monkeypatch):
    _, base = kb
    write_pdf(base / "scan.pdf", [""])
    monkeypatch.setattr(rs, "_ocr_page", lambda page: "first")
    rs.load_knowledge_documents()
    write_pdf(base / "scan.pdf", ["", ""])  # 파일이 바뀜(쪽 수·크기 변경)
    monkeypatch.setattr(rs, "_ocr_page", lambda page: "second")
    docs = [d for d in rs.load_knowledge_documents() if d.metadata["source_file"] == "scan.pdf"]
    assert {d.page_content for d in docs} == {"second"}


def test_openai_embedding_failure_falls_back_to_local(kb, monkeypatch):
    """잘못된 API 키로 임베딩이 실패해도 로컬 임베딩으로 색인·검색이 계속된다."""
    engine, _ = kb

    class BrokenEmbeddings:
        def __init__(self, *a, **k):
            pass

        def embed_documents(self, texts):
            raise RuntimeError("invalid api key")

        embed_query = embed_documents

    monkeypatch.setattr(rs, "OpenAIEmbeddings", BrokenEmbeddings)
    assert engine.ensure_indexed(api_key="sk-bad") >= 3
    assert "Fallback" in engine._active_mode
    assert engine.search("hypertension salt", top_k=2, api_key="sk-bad")


def test_local_embedding_is_deterministic_and_normalized():
    emb = rs.KoreanMedicalLocalEmbedding()
    a, b = emb.embed_query("고혈압 혈압"), emb.embed_query("고혈압 혈압")
    assert a == b and abs(sum(x * x for x in a) - 1) < 1e-6
    assert emb.embed_query("") == [0.0] * emb.dim
