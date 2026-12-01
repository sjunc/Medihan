"""9단계: API 전체 흐름. 업로드 → OCR·마스킹 → 채팅(분석) → 병원 → 리포트 → 다운로드. 외부 서비스는 가짜."""

import io
import json

import pymupdf
import pytest
from conftest import box
from PIL import Image

import app.agent.tools as tools
import app.main as main
import app.services.report_exporter as rx

FORM_ALL = {"mask_name": "true", "mask_rrn": "true", "mask_age": "true", "mask_contact": "true"}
FORM_NONE = {k: "false" for k in FORM_ALL}

DOC_BOXES = [
    box(30, 40, "건강검진 결과통보서", w=300),
    box(30, 80, "성"), box(80, 80, "명"), box(150, 80, "홍길동"),
    box(30, 120, "주민등록번호"), box(200, 120, "800101-1234567"),
    box(30, 160, "수축기혈압"), box(200, 160, "152"), box(300, 160, "mmHg"),
    box(30, 200, "이완기혈압"), box(200, 200, "96"), box(300, 200, "mmHg"),
    box(30, 240, "공복혈당"), box(200, 240, "138"), box(300, 240, "mg/dL"),
    box(30, 280, "병명:"), box(130, 280, "본태성 고혈압 (I10)", w=260),
]


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path, fake_ocr, no_network):
    fake_ocr(DOC_BOXES)
    monkeypatch.setattr(rx, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(rx, "write_report", lambda payload, api_key="": None)
    monkeypatch.setattr(main.RAG_SERVICE, "search", lambda **kw: [])
    monkeypatch.setattr(tools.RAG_SERVICE, "search", lambda **kw: [])
    monkeypatch.setattr(tools, "web_search", lambda q, max_results=5: [])
    fake_hospitals = lambda departments, location, limit=6: {  # noqa: E731
        "hospitals": [{"title": f"{location} 병원", "snippet": "", "url": "https://h.kr", "department": departments[0]}] if departments and location else [],
        "notice": "ok",
    }
    monkeypatch.setattr(tools, "search_hospitals", fake_hospitals)
    monkeypatch.setattr(main, "search_web_hospitals", fake_hospitals)


def pdf_bytes(pages):
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=300, height=300)
    return doc.tobytes()


def post_file(client, data, name, form=FORM_ALL):
    return client.post("/api/preprocess", files={"file": (name, data, "application/octet-stream")}, data=form)


# ---- 상태 ----

def test_health_and_rag_status(client):
    health = client.get("/api/health").json()
    assert health["status"] == "ok" and health["openai_configured"] is False
    assert {"files", "chunk_count", "embedding_mode"} <= set(client.get("/api/rag/status").json())


# ---- /api/preprocess ----

def test_preprocess_image_masks_and_extracts(client, png_bytes):
    result = post_file(client, png_bytes(), "a.png").json()
    assert result["masked_count"] == 2 and result["page_count"] == 1
    assert result["metrics"] == {"systolic_bp": 152, "diastolic_bp": 96, "fasting_glucose": 138}
    assert all(leak not in result["safe_text"] for leak in ("홍길동", "800101"))
    assert "본태성 고혈압" in result["safe_text"]
    assert result["masked_image"].startswith("data:image/png;base64,")


def test_preprocess_pdf_returns_every_page(client):
    result = post_file(client, pdf_bytes(2), "a.pdf").json()
    assert result["page_count"] == 2 and len(result["pages"]) == 2
    assert result["masked_count"] == 4 and "[페이지 2]" in result["safe_text"]
    assert {i["page"] for i in result["masked_items"]} == {1, 2}


def test_manual_mode_runs_ocr_only(client, png_bytes):
    """수동 마스킹을 끝낸 파일은 서버가 다시 가리지 않고 OCR만 한다."""
    result = post_file(client, png_bytes(), "a.png", form=FORM_NONE).json()
    assert result["masked_count"] == 0 and "홍길동" in result["safe_text"] and result["metrics"]


@pytest.mark.parametrize(
    "data, name, status",
    [(b"hello", "a.txt", 400), (b"", "a.png", 400), (b"x" * (13 * 1024 * 1024), "a.png", 400), (b"%PDF-1.4 broken", "a.pdf", 400)],
)
def test_preprocess_rejects_bad_uploads(client, data, name, status):
    response = post_file(client, data, name)
    assert response.status_code == status and isinstance(response.json()["detail"], str)


def test_preprocess_ocr_crash_is_a_clean_500(client, png_bytes, monkeypatch):
    import app.services.ocr_masking as om

    def boom():
        raise RuntimeError("model download failed")

    monkeypatch.setattr(om, "get_ocr_reader", boom)
    response = post_file(client, png_bytes(), "a.png")
    assert response.status_code == 500 and "model download" not in response.text  # 내부 오류 내용을 노출하지 않는다


# ---- /api/chat ----

@pytest.fixture
def uploaded(client, png_bytes):
    return post_file(client, png_bytes(), "a.png").json()


def chat(client, uploaded, **kw):
    body = {"safe_text": uploaded["safe_text"], "metrics": uploaded["metrics"], "gender": uploaded["gender"], **kw}
    response = client.post("/api/chat", json=body)
    assert response.status_code == 200
    return response.json()


def test_analyze_after_upload(client, uploaded):
    result = chat(client, uploaded, action_type="analyze")
    assert result["intent"] == "analyze" and len(result["evaluations"]) == 2
    assert result["llm_mode"] == "standard_rule"  # 키 없음 → 조회 결과만
    assert "I10" in result["assistant_reply"] and result["confirm_exam_eligible"]


def test_hospital_via_message_opens_panel(client, uploaded):
    result = chat(client, uploaded, action_type="auto", user_message="영등포구 근처 병원 추천해줘")
    assert result["intent"] == "hospital_recommend" and result["hospitals"]
    assert result["right_panel_tab"] == "hospitals" and result["open_right_panel"]


def test_chat_without_upload_uses_typed_numbers(client):
    result = client.post("/api/chat", json={"user_message": "공복혈당 128이고 혈압이 142/90인데 괜찮을까요?"}).json()
    assert {e["key"] for e in result["evaluations"]} == {"fasting_glucose", "blood_pressure"}


def test_chat_validates_body(client):
    assert client.post("/api/chat", json={"chat_history": "not a list"}).status_code == 422


# ---- 리포트 / 다운로드 ----

def test_export_then_download(client, uploaded):
    files = client.post("/api/export", json={"metrics": uploaded["metrics"], "document_text": uploaded["safe_text"], "summary_text": "요약", "chat_history": [{"role": "user", "content": "질문"}]}).json()["files"]
    assert set(files) == {"docx", "pdf", "png"}
    download = client.get(files["pdf"]["url"])
    assert download.status_code == 200 and download.content.startswith(b"%PDF")


def test_export_chat_intent_returns_files(client, uploaded):
    assert set(chat(client, uploaded, action_type="export_report")["report_files"]) == {"docx", "pdf", "png"}


def test_export_rejects_unknown_format(client):
    assert client.post("/api/export", json={"formats": ["exe"]}).status_code == 400
    assert client.post("/api/export", json={"formats": []}).status_code == 400


def test_download_requires_valid_token_and_stays_in_folder(client, uploaded, tmp_path):
    files = client.post("/api/export", json={"metrics": uploaded["metrics"], "formats": ["png"]}).json()["files"]
    name = files["png"]["filename"]
    assert client.get(f"/api/download/{name}").status_code == 403  # 토큰 없음
    assert client.get(f"/api/download/{name}?token=1.bad").status_code == 403
    assert client.get("/api/download/..%2Fsecret.pdf?token=x").status_code in (403, 404)
    (tmp_path / "medihan_report_missing.pdf").write_bytes(b"x")
    (tmp_path / "medihan_report_missing.pdf").unlink()
    from app.services.download_links import sign_download_url

    assert client.get(sign_download_url("medihan_report_missing.pdf")).status_code == 404  # 서명은 맞지만 파일이 없음


# ---- /api/hospitals ----

def test_hospitals_endpoint(client):
    assert client.post("/api/hospitals", json={"departments": ["내과"], "location": "마포구"}).json()["hospitals"]
    assert client.post("/api/hospitals", json={"departments": [], "location": "마포구"}).json()["hospitals"] == []


# ---- 보안 설정 ----

def test_runtime_key_change_and_reindex_are_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv("MEDIHAN_ALLOW_RUNTIME_API_KEY", raising=False)
    monkeypatch.delenv("MEDIHAN_ALLOW_RAG_REINDEX", raising=False)
    assert client.post("/api/SetApiKey", json={"api_key": "sk-x"}).status_code == 403
    assert client.post("/api/rag/reindex").status_code == 403


def test_api_key_is_never_returned_in_full(client, monkeypatch):
    monkeypatch.setenv("MEDIHAN_ALLOW_RUNTIME_API_KEY", "true")
    secret = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
    try:
        response = client.post("/api/SetApiKey", json={"api_key": secret}).json()
        assert secret not in json.dumps(response) and response["openai_configured"] is True
        assert secret not in json.dumps(client.get("/api/health").json())
    finally:
        client.post("/api/SetApiKey", json={"api_key": ""})


def test_cors_allows_only_configured_origins(client):
    ok = client.options("/api/chat", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
    bad = client.options("/api/chat", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "access-control-allow-origin" not in bad.headers


def test_image_upload_without_ocr_dependencies_reports_size_limits(client):
    huge = io.BytesIO()
    Image.new("RGB", (6000, 4000), "white").save(huge, format="PNG")
    response = post_file(client, huge.getvalue(), "big.png")
    assert response.status_code == 400 and "해상도" in response.json()["detail"]
