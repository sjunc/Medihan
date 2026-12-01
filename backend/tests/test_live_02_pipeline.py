"""라이브 2: 실제 서류 이미지로 EasyOCR·OpenAI·DuckDuckGo·KDCA를 모두 거치는 전 구간 흐름. `pytest -m live`로만 실행된다.

기준 이미지(live_assets/real_checkup.png)는 2013년 일반건강검진 결과표다. 정답은 이미지를 눈으로 읽은 값이다.
"""

import json

import pytest
from conftest import key, require
from fastapi.testclient import TestClient

pytestmark = pytest.mark.live

TRUTH = {"systolic_bp": 110, "diastolic_bp": 70, "hemoglobin": 16.6, "fasting_glucose": 109, "total_cholesterol": 205,
         "hdl_cholesterol": 66, "triglycerides": 93, "ldl_cholesterol": 120, "egfr": 84, "ast": 21, "alt": 23, "ggt": 24}
FORM = {"mask_name": "true", "mask_rrn": "true", "mask_age": "true", "mask_contact": "true"}


@pytest.fixture(scope="module")
def api():
    import app.main as main

    return TestClient(main.app)


@pytest.fixture(scope="module")
def ocr(api, real_image):
    """실제 EasyOCR 결과를 한 번만 만들어 여러 테스트가 공유한다 (수 초 소요)."""
    return api.post("/api/preprocess", files={"file": ("real.png", real_image, "image/png")}, data=FORM).json()


def test_real_ocr_masks_name_and_resident_number(ocr):
    categories = sorted(item["category"] for item in ocr["masked_items"])
    assert "name" in categories and "rrn" in categories
    assert "771225" not in ocr["safe_text"] and "홍길동" not in ocr["safe_text"]
    assert "건강" in ocr["safe_text"] or "검진" in ocr["safe_text"]  # 의료 내용은 남아 있다


def test_real_ocr_metrics_are_correct_never_wrong(ocr):
    """읽은 값은 틀리면 안 된다. 못 읽어 비는 것은 허용하되 정답률은 80% 이상이어야 한다."""
    metrics = ocr["metrics"]
    wrong = {k: (TRUTH[k], v) for k, v in metrics.items() if k in TRUTH and TRUTH[k] != v}
    assert not wrong, f"잘못 읽은 수치: {wrong}"
    assert not {k for k in metrics if k not in TRUTH}, f"서류에 없는 수치가 추출됨: {metrics}"
    correct = sum(metrics.get(k) == v for k, v in TRUTH.items())
    assert correct / len(TRUTH) >= 0.8, f"정답 {correct}/{len(TRUTH)}: {metrics}"


def test_ocr_only_mode_on_real_image(api, real_image):
    result = api.post("/api/preprocess", files={"file": ("real.png", real_image, "image/png")}, data={k: "false" for k in FORM}).json()
    assert result["masked_count"] == 0 and result["metrics"]


def test_real_analysis_with_openai(real_keys, api, ocr):
    require("OPENAI_API_KEY")
    result = api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "analyze"}).json()
    assert result["llm_mode"] == "openai", result["llm_error"]
    reply = result["assistant_reply"]
    assert "핵심 요약" in reply and "상세 설명" in reply and reply.index("핵심 요약") < reply.index("상세 설명")
    assert "109" in reply or "공복혈당" in reply  # 서류의 실제 수치를 짚는다
    assert "771225" not in reply and "홍길동" not in reply


def test_real_unreadable_date_is_not_reported_as_fact(api, ocr):
    """이 서류의 검진일(2013-04-04)은 OCR이 '2013년0 왼0일'로 깨뜨린다. 해설이 '0월 0일'을 사실처럼 말하면 안 된다."""
    result = api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "analyze"}).json()
    reply = result["assistant_reply"]
    assert "0월 0일" not in reply and "0월0일" not in reply, "읽지 못한 날짜가 사실처럼 출력되었습니다"
    assert "날짜" not in reply or "읽지 못" in reply or "원본" in reply  # 날짜를 언급한다면 읽지 못했음을 밝힌다


def test_real_question_is_grounded_in_pdf_knowledge(real_keys, api, ocr):
    require("OPENAI_API_KEY")
    result = api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "auto",
                                         "user_message": "고혈압이면 하루 소금은 얼마나 줄여야 해?"}).json()
    assert result["intent"] == "chat" and result["llm_mode"] == "openai"
    assert "6" in result["assistant_reply"]  # 고혈압 PDF의 '하루 6g 이하'
    assert any(".pdf" in s["source"].lower() for s in result["rag_sources"]), "PDF 근거가 검색되지 않았습니다"


def test_real_out_of_scope_question_is_declined(real_keys, api, ocr):
    require("OPENAI_API_KEY")
    reply = api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "auto",
                                        "user_message": "비트코인 지금 사야 해?"}).json()["assistant_reply"]
    assert "추천" not in reply.split("없")[0] or "드릴 수 없" in reply or "어렵" in reply or "의료" in reply


def test_real_hospital_search_from_message(real_keys, api, ocr):
    result = api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "auto",
                                         "user_message": "영등포구 근처 병원 추천해줘"}).json()
    assert result["intent"] == "hospital_recommend" and result["recommended_departments"]
    assert result["hospitals"], f"병원 검색 결과가 없습니다: {result['hospital_notice']}"
    assert all(h["url"].startswith("http") for h in result["hospitals"])
    assert result["right_panel_tab"] == "hospitals"
    names = " ".join(h["title"] for h in result["hospitals"])
    assert any(w in names for w in ("영등포", "병원", "의원", "내과"))  # 지역·진료 관련 결과 (엉뚱한 페이지가 아님)


def test_real_policy_search(real_keys, api, ocr):
    result = api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "auto",
                                         "user_message": "확진검사 비용 지원 받을 수 있어?"}).json()
    assert result["intent"] == "policy_search" and result["policy_results"]["rag_policies"]
    assert result["assistant_reply"]


def test_real_report_is_written_by_llm_not_copied(real_keys, api, ocr, tmp_path, monkeypatch):
    require("OPENAI_API_KEY")
    import docx

    import app.main as main
    import app.services.report_exporter as rx

    monkeypatch.setattr(rx, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path)
    history = [{"role": "user", "content": "이 서류 설명해줘"}, {"role": "assistant", "content": "건강검진 결과입니다."},
               {"role": "user", "content": "고혈압이면 소금은 얼마나 줄여?"}, {"role": "assistant", "content": "하루 6g 이하가 권장됩니다."}]
    files = api.post("/api/export", json={"metrics": ocr["metrics"], "document_text": ocr["safe_text"], "chat_history": history,
                                          "summary_text": history[-1]["content"]}).json()["files"]
    assert set(files) == {"docx", "pdf", "png"}
    text = "\n".join(p.text for p in docx.Document(str(tmp_path / files["docx"]["filename"])).paragraphs)
    assert "AI 보고서 작성을 사용할 수 없어" not in text, "LLM 작성이 폴백으로 대체되었습니다"
    assert "한눈에 보기" in text and "소금" in text and "6g" in text  # 대화 내용(소금 6g)이 정리되어 들어간다
    assert "건강검진 결과입니다." not in text  # 첫 답변을 그대로 붙인 것이 아니다
    assert text.count("6g") >= 1 and len(text) > 300  # 서류 전체를 다룬 보고서이지 마지막 답변 한 줄이 아니다
    download = api.get(files["pdf"]["url"])
    assert download.status_code == 200 and download.content.startswith(b"%PDF")


def test_real_chat_never_leaks_secrets(real_keys, api, ocr):
    body = json.dumps(api.post("/api/chat", json={"safe_text": ocr["safe_text"], "metrics": ocr["metrics"], "action_type": "analyze"}).json(), ensure_ascii=False)
    for secret_name in ("OPENAI_API_KEY", "KDCA_API_KEY"):
        if key(secret_name):
            assert key(secret_name) not in body
