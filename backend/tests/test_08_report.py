"""8단계: 리포트. LLM이 내용을 작성하고(report_writer), docx/pdf/png로 렌더링한다(report_exporter)."""

import docx
import pymupdf
import pytest
from PIL import Image

import app.services.report_exporter as rx
import app.services.report_writer as rw
from app.services.download_links import (
    cleanup_report_files,
    sign_download_url,
    verify_download_token,
)

CONTENT = rw.ReportContent(
    document_type="진단서",
    headline="고혈압과 당뇨병 진단 서류입니다",
    summary=["본태성 고혈압 진단", "공복혈당이 기준보다 높은 상태"],
    key_findings=[rw.KeyFinding(item="공복혈당", value="138 mg/dL", status="질환의심(당뇨)", explanation="기준 100 미만보다 높습니다")],
    terms=[rw.TermNote(term="암로디핀정", kind="약", meaning="혈압을 낮추는 약, 1일 1회"), rw.TermNote(term="본태성 고혈압", kind="질병", meaning="뚜렷한 원인 없이 혈압이 높은 병")],
    qa_highlights=["소금은 하루 6g 이하가 권장됩니다"],
    next_steps=["3개월 후 재진"],
    questions_for_doctor=["약은 언제까지 먹나요?"],
)
PAYLOAD = {
    "document_text": "병명: 본태성 고혈압",
    "evaluations": [{"item": "공복혈당", "value": 138, "unit": "mg/dL", "reference": "100 미만", "status": "질환의심(당뇨)", "severity": "high", "department": "내과"}],
    "chat_history": [{"role": "user", "content": "소금은?"}, {"role": "assistant", "content": "6g 이하"}],
    "summary_text": "6g 이하",
    "rag_sources": [{"title": "고혈압 가이드", "source": "p.17", "content": "염분 6g"}],
    "hospitals": [{"title": "영등포 내과", "department": "내과", "url": "https://h.kr"}],
}


@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(rx, "REPORTS_DIR", tmp_path)
    return tmp_path


# ---- 내용 작성 (LLM) ----

def test_writer_returns_none_without_key_or_input(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert rw.write_report(PAYLOAD, api_key="") is None
    assert rw.write_report({}, api_key="sk-x") is None


def test_writer_sends_document_conversation_and_references(monkeypatch):
    captured = {}

    class FakeChain:
        def invoke(self, variables):
            captured.update(variables)
            return CONTENT

    class FakeModel:
        def __init__(self, *a, **k):
            pass

        def with_structured_output(self, schema):
            assert schema is rw.ReportContent
            return FakeChain()

    class FakePrompt:
        def __or__(self, chain):
            return chain

    monkeypatch.setattr(rw, "ChatOpenAI", FakeModel)
    monkeypatch.setattr(rw, "_PROMPT", FakePrompt())
    assert rw.write_report(PAYLOAD, api_key="sk-x") is CONTENT
    assert "본태성" in captured["document"] and "공복혈당" in captured["evaluations"]
    assert "사용자: 소금은?" in captured["conversation"] and "AI: 6g 이하" in captured["conversation"]  # 마지막 답변만이 아니라 대화 전체
    assert "고혈압 가이드" in captured["references"]


def test_writer_failure_returns_none(monkeypatch):
    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("api down")

    monkeypatch.setattr(rw, "ChatOpenAI", Boom)
    assert rw.write_report(PAYLOAD, api_key="sk-x") is None


def test_writer_trims_long_inputs():
    assert len(rw._trim("가" * 10000, 100)) == 101
    turns = [{"role": "user", "content": f"질문{i}"} for i in range(50)]
    assert rw._conversation(turns, "").count("\n") == rw.MAX_CHAT_TURNS - 1
    assert rw._conversation([], "") == "(대화 없음)"
    assert "AI:" in rw._conversation([], "마지막 답변")


# ---- 렌더링 ----

def test_all_three_formats_are_rendered(out_dir):
    for name, fn in (("a.docx", rx.generate_word_report), ("a.pdf", rx.generate_pdf_report), ("a.png", rx.generate_image_card_report)):
        path = fn(PAYLOAD, CONTENT, out_dir / name)
        assert path.exists() and path.stat().st_size > 1000


def test_docx_contains_llm_content_not_just_numbers_and_last_answer(out_dir):
    path = rx.generate_word_report(PAYLOAD, CONTENT, out_dir / "a.docx")
    text = "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    for expected in ("고혈압과 당뇨병 진단 서류입니다", "암로디핀정", "소금은 하루 6g 이하", "3개월 후 재진", "약은 언제까지", "고혈압 가이드", "영등포 내과"):
        assert expected in text


def test_pdf_has_readable_korean_text(out_dir):
    path = rx.generate_pdf_report(PAYLOAD, CONTENT, out_dir / "a.pdf")
    text = pymupdf.open(str(path))[0].get_text()
    assert "메디한" in text and "암로디핀정" in text and "138" in text  # 한글이 깨지지 않는다 (■로 그려지면 추출되지 않음)


def test_pdf_escapes_markup_characters(out_dir):
    risky = rw.ReportContent(document_type="x", headline="<b>혈압</b> & 혈당", summary=["a < b > c"])
    assert rx.generate_pdf_report({}, risky, out_dir / "r.pdf").exists()


def test_card_height_follows_content(out_dir):
    short = rx.generate_image_card_report({}, rw.ReportContent(document_type="x", headline="h", summary=["a"]), out_dir / "s.png")
    long = rx.generate_image_card_report(PAYLOAD, CONTENT, out_dir / "l.png")
    assert Image.open(short).height < Image.open(long).height <= 1700


def test_renders_without_any_input(out_dir):
    empty = rw.ReportContent(document_type="의료 서류", headline="h", summary=[])
    for fn, name in ((rx.generate_word_report, "e.docx"), (rx.generate_pdf_report, "e.pdf"), (rx.generate_image_card_report, "e.png")):
        assert fn({}, empty, out_dir / name).exists()


# ---- 묶음 생성과 폴백 ----

def test_bundle_uses_llm_content_when_available(out_dir, monkeypatch):
    monkeypatch.setattr(rx, "write_report", lambda payload, api_key="": CONTENT)
    files = rx.generate_reports_bundle(PAYLOAD)
    assert set(files) == {"docx", "pdf", "png"}
    assert all(f["url"].startswith("/api/download/") for f in files.values())
    text = "\n".join(p.text for p in docx.Document(str(out_dir / files["docx"]["filename"])).paragraphs)
    assert "고혈압과 당뇨병 진단 서류입니다" in text


def test_bundle_falls_back_when_llm_unavailable(out_dir, monkeypatch):
    monkeypatch.setattr(rx, "write_report", lambda payload, api_key="": None)
    files = rx.generate_reports_bundle({**PAYLOAD, "summary_text": "### 요약\n- 혈당이 높습니다"}, formats=["docx"])
    assert set(files) == {"docx"}
    text = "\n".join(p.text for p in docx.Document(str(out_dir / files["docx"]["filename"])).paragraphs)
    assert "혈당이 높습니다" in text and "###" not in text


def test_bundle_filenames_are_unique(out_dir, monkeypatch):
    monkeypatch.setattr(rx, "write_report", lambda payload, api_key="": CONTENT)
    first = rx.generate_reports_bundle(PAYLOAD, formats=["png"])
    second = rx.generate_reports_bundle(PAYLOAD, formats=["png"])
    assert first["png"]["filename"] != second["png"]["filename"]


# ---- 다운로드 링크 ----

def test_download_token_roundtrip_and_tamper_detection():
    url = sign_download_url("medihan_report_1.pdf")
    token = url.split("token=")[1]
    assert verify_download_token("medihan_report_1.pdf", token)
    assert not verify_download_token("medihan_report_2.pdf", token)  # 다른 파일
    assert not verify_download_token("medihan_report_1.pdf", token[:-3] + "000")
    assert not verify_download_token("medihan_report_1.pdf", "")
    assert not verify_download_token("../medihan_report_1.pdf", token)


def test_download_token_expires(monkeypatch):
    import app.services.download_links as dl

    token = sign_download_url("medihan_report_1.pdf").split("token=")[1]
    real = dl.time.time
    monkeypatch.setattr(dl.time, "time", lambda: real() + dl.TOKEN_TTL_SECONDS + 5)
    assert not verify_download_token("medihan_report_1.pdf", token)


@pytest.mark.parametrize("name", ["../x.pdf", "a/b.pdf", "x.exe", "x"])
def test_sign_rejects_bad_names(name):
    with pytest.raises(ValueError):
        sign_download_url(name)


def test_cleanup_removes_only_old_generated_reports(tmp_path):
    import os
    import time

    old = tmp_path / "medihan_report_old.pdf"
    fresh = tmp_path / "medihan_report_new.pdf"
    other = tmp_path / "notes.pdf"
    for f in (old, fresh, other):
        f.write_bytes(b"x")
    ancient = time.time() - 3 * 24 * 3600
    os.utime(old, (ancient, ancient))
    os.utime(other, (ancient, ancient))
    assert cleanup_report_files(tmp_path) == 1
    assert not old.exists() and fresh.exists() and other.exists()
