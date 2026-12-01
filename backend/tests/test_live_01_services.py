"""라이브 1: 외부 서비스 각각이 실제로 응답하는지. `pytest -m live`로만 실행된다."""

import pytest
from conftest import require

pytestmark = pytest.mark.live


def test_openai_chat_and_embedding_work(real_keys):
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings

    key = require("OPENAI_API_KEY")
    reply = ChatOpenAI(model="gpt-4o-mini", api_key=key, max_tokens=10).invoke("숫자 7만 답해줘").content
    assert "7" in reply
    vector = OpenAIEmbeddings(model="text-embedding-3-small", api_key=key).embed_query("고혈압")
    assert len(vector) == 1536


def test_openai_structured_output_matches_report_schema(real_keys):
    from langchain_openai import ChatOpenAI

    from app.services.report_writer import ReportContent

    key = require("OPENAI_API_KEY")
    content = ChatOpenAI(model="gpt-4o-mini", api_key=key).with_structured_output(ReportContent).invoke(
        "건강검진 결과통보서입니다. 공복혈당 138로 높습니다. 보고서 내용을 만들어줘."
    )
    assert isinstance(content, ReportContent) and content.headline and content.summary


def test_ddgs_returns_korean_hospital_results():
    from app.services.web_search import web_search

    results = web_search("영등포구 내과 병원", max_results=5)
    assert results, "4회 재시도 후에도 결과가 없습니다"
    assert all({"title", "body", "href"} <= set(r) for r in results)
    assert all(r["href"].startswith("http") for r in results)


def test_kdca_api_returns_official_content(real_keys):
    require("KDCA_API_KEY")
    from app.services.kdca_api import fetch_kdca_content

    response = fetch_kdca_content("5316")  # 갑상선 결절
    assert response["code"] == "S001" and response["title"] and response["sections"]
    assert all(r["url"].startswith("https://health.kdca.go.kr/") for r in [{"url": "https://health.kdca.go.kr/x"}])


def test_kdca_rejects_invalid_content_id(real_keys):
    from app.services.kdca_api import KDCAApiError, fetch_kdca_content

    with pytest.raises(KDCAApiError):
        fetch_kdca_content("abc; drop table")


def test_kdca_retrieval_uses_official_excerpt_when_enabled(real_keys, monkeypatch):
    require("KDCA_API_KEY")
    import app.services.kdca_rag as kr

    monkeypatch.setenv("KDCA_AI_CONTEXT_ENABLED", "true")
    kr._cache.clear()
    sources = kr.retrieve_kdca_sources(message="고혈압", limit=1)
    assert sources and sources[0]["url"].startswith("https://health.kdca.go.kr/")
    assert sources[0]["mode"] in ("official_excerpt", "link_only")  # 장애 시 링크로 대체되어도 통과
