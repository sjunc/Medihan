"""4단계: 근거 조회. 질병코드·용어·날짜·KDCA 공식 정보. 로컬 조회가 실패해도 분석이 멈추지 않는지도 확인한다."""

import pytest

import app.services.kcd_lookup as kcd
import app.services.kdca_rag as kr
from app.services.document_facts import compute_document_facts, unreadable_dates
from app.services.glossary_lookup import lookup_glossary
from app.services.kcd_lookup import find_codes, lookup_kcd_codes

# ---- 질병코드 (로컬 KCD-9 표) ----

def test_known_code_is_resolved_with_and_without_dot():
    for text in ("병명 I10", "병명 (I10)"):
        assert [c["code"] for c in lookup_kcd_codes(text)["codes"]] == ["I10"]
    assert lookup_kcd_codes("상병 E11.9")["codes"][0]["code"] == "E119"


def test_unknown_code_is_reported_not_guessed():
    result = lookup_kcd_codes("코드 Z99")
    assert result["codes"] == [] or result["codes"][0]["code"] == "Z99"
    result = lookup_kcd_codes("코드 Q00")  # 존재하지 않을 가능성이 높은 임의 코드
    assert all("name" in c for c in result["codes"])


def test_codes_are_deduplicated_in_order():
    assert find_codes("I10 그리고 E11.9 다시 I10") == ["I10", "E119"]


def test_codes_inside_words_are_ignored():
    assert find_codes("ABC123 보고서번호A100x") == []


def test_missing_kcd_table_degrades_to_unmatched(monkeypatch, tmp_path):
    """코드표가 없거나 손상돼도 예외 없이 모든 코드를 unmatched로 돌려준다."""
    for content in (None, "{깨진 json", "[1, 2]"):
        path = tmp_path / "kcd.json"
        if content is not None:
            path.write_text(content, encoding="utf-8")
        monkeypatch.setattr(kcd, "KCD9_JSON", path)
        kcd._load_table.cache_clear()
        result = lookup_kcd_codes("I10")
        assert result == {"codes": [], "unmatched_codes": ["I10"]}
    kcd._load_table.cache_clear()


# ---- 입·퇴원 기간 (LLM이 틀리기 쉬워 코드로 계산) ----

@pytest.mark.parametrize(
    "text, expected",
    [
        ("입원일: 2026-03-01 퇴원일: 2026-03-05", "3월 1일부터 3월 5일까지, 4박 5일"),
        ("입원일 2026.03.01 퇴원일 2026.03.01", "3월 1일 당일 입원·퇴원"),
        ("입원일 2026년 12월 30일 퇴원일 2027년 1월 2일", "12월 30일부터 1월 2일까지, 3박 4일"),
    ],
)
def test_hospital_stay_is_computed(text, expected):
    assert compute_document_facts(text) == {"입원기간": expected}


@pytest.mark.parametrize("text", ["입원일 2026-03-05 퇴원일 2026-03-01", "입원일 2026-13-45 퇴원일 2026-03-01", "진단서", ""])
def test_invalid_dates_yield_no_facts(text):
    assert compute_document_facts(text) == {}


@pytest.mark.parametrize(
    "text, broken",
    [
        ("검진일자 | 2013년04월04일 | 검진기관기호 | 11100095", []),
        ("검진일 | 2026-11-20", []),
        ("검진일자 | 2013년 4월 4일", []),
        ("검진일자 | 2013년0 왼0일 | 검진기관기호", ["검진일자"]),  # 실제 서류에서 OCR이 월·일을 깨뜨린 경우
        ("정상A | 판정일 | 2013년어월10일", ["판정일"]),
        ("검진일 | 2026년13월45일", ["검진일"]),  # 달력에 없는 날짜
        ("검진일 | 확인불가", []),  # 연도조차 없으면 날짜로 보지 않는다
        ("검진기관기호 | 11100095 | 2013 년도", []),  # 라벨 없는 숫자는 날짜가 아니다
    ],
)
def test_unreadable_dates_are_flagged_not_guessed(text, broken):
    """OCR이 읽지 못한 날짜가 '0월 0일'처럼 사실인 듯 보고되지 않도록 걸러 낸다."""
    assert unreadable_dates(text) == broken
    facts = compute_document_facts(text)
    assert ("읽을 수 없는 날짜" in facts) == bool(broken)


def test_unreadable_date_does_not_hide_hospital_stay():
    facts = compute_document_facts("입원일: 2026-03-01 퇴원일: 2026-03-05\n검진일자 | 2013년0 왼0일")
    assert "입원기간" in facts and "검진일자" in facts["읽을 수 없는 날짜"]


# ---- 용어 사전 ----

def test_glossary_returns_list_and_tolerates_unmatched_text():
    assert lookup_glossary("전혀 관련 없는 문장") == []
    hits = lookup_glossary("진단명: 본태성 고혈압 (I10)")
    assert isinstance(hits, list) and all({"term", "details", "matched_by"} <= set(h) for h in hits)


# ---- KDCA 공식 정보 ----

def test_kdca_matches_by_condition_and_metric_names(no_network):
    sources = kr.retrieve_kdca_sources(message="", matched_conditions=["본태성 고혈압"], abnormal_metrics=["공복혈당"], limit=3)
    titles = [s["title"] for s in sources]
    assert "고혈압" in titles and all(s["url"].startswith("https://health.kdca.go.kr/") for s in sources)
    assert all(s["mode"] == "link_only" and s["content"] == "" for s in sources)  # 본문 사용 꺼짐 → 링크만


def test_kdca_returns_nothing_without_input_or_when_disabled(no_network, monkeypatch):
    assert kr.retrieve_kdca_sources(message="", matched_conditions=[], abnormal_metrics=[], glossary_terms=[]) == []
    monkeypatch.setenv("KDCA_AUTO_SEARCH_ENABLED", "false")
    assert kr.retrieve_kdca_sources(message="고혈압") == []


def test_kdca_limit_is_capped(no_network):
    assert len(kr.retrieve_kdca_sources(message="고혈압 당뇨병 비만 대사증후군", limit=99)) <= 3


@pytest.fixture
def kdca_body_enabled(monkeypatch):
    monkeypatch.setenv("KDCA_AI_CONTEXT_ENABLED", "true")
    monkeypatch.setenv("KDCA_API_KEY", "dummy")
    kr._cache.clear()
    monkeypatch.setattr(kr, "_failures", 0)
    monkeypatch.setattr(kr, "_blocked_until", 0.0)


def test_kdca_body_is_used_and_cached(kdca_body_enabled, monkeypatch):
    calls = []

    def fake_fetch(content_id):
        calls.append(content_id)
        return {"code": "S001", "title": "고혈압(공식)", "sections": [{"title": "정의", "text": "혈압이 높은 상태"}]}

    monkeypatch.setattr(kr, "fetch_kdca_content", fake_fetch)
    first = kr.retrieve_kdca_sources(message="고혈압", limit=1)[0]
    kr.retrieve_kdca_sources(message="고혈압", limit=1)
    assert first["mode"] == "official_excerpt" and "혈압이 높은" in first["content"]
    assert len(calls) == 1  # 두 번째 호출은 캐시


def test_kdca_failure_falls_back_to_link_and_trips_breaker(kdca_body_enabled, monkeypatch):
    """KDCA가 죽어도 분석은 계속되고(링크만 제공), 연속 실패하면 잠시 호출을 멈춘다."""
    calls = []

    def down(content_id):
        calls.append(content_id)
        raise TimeoutError

    monkeypatch.setattr(kr, "fetch_kdca_content", down)
    for _ in range(kr._FAILURE_LIMIT):
        sources = kr.retrieve_kdca_sources(message="고혈압", limit=1)
        assert sources and sources[0]["mode"] == "link_only"
    before = len(calls)
    kr.retrieve_kdca_sources(message="고혈압", limit=1)
    assert len(calls) == before  # 차단 중에는 호출하지 않는다


def test_kdca_non_success_code_is_not_cached(kdca_body_enabled, monkeypatch):
    monkeypatch.setattr(kr, "fetch_kdca_content", lambda cid: {"code": "E001"})
    assert kr.retrieve_kdca_sources(message="고혈압", limit=1)[0]["mode"] == "link_only"
    assert kr._cache == {}


def test_section_excerpt_respects_limits():
    long_sections = [{"title": f"s{i}", "text": "가" * 5000} for i in range(30)]
    excerpt = kr._section_excerpt(long_sections, max_chars=2400)
    assert 0 < len(excerpt) <= 2400
    assert kr._section_excerpt("not a list") == ""
