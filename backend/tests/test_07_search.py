"""7단계: 웹 검색(병원·정책). DuckDuckGo는 호출마다 결과가 비는 일이 있어 재시도와 빈 입력 처리가 핵심이다."""

import pytest

import app.services.web_search as ws
from app.services.hospital_search import search_hospitals

RESULT = {"title": "영등포구 내과 병원 217곳", "body": "내과 의원 목록", "href": "https://my-doctor.io/x"}


class FakeDDGS:
    """호출 순서대로 결과를 돌려준다. Exception이면 던지고, 목록이면 그대로 돌려준다."""

    script = []
    queries = []

    def text(self, query, region=None, max_results=5, **kw):
        FakeDDGS.queries.append((query, region, max_results))
        step = FakeDDGS.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture(autouse=True)
def fake_ddgs(monkeypatch):
    FakeDDGS.script, FakeDDGS.queries = [], []
    monkeypatch.setattr(ws, "DDGS", FakeDDGS)
    monkeypatch.setattr(ws.time, "sleep", lambda s: None)


def test_returns_first_successful_result():
    FakeDDGS.script = [[RESULT]]
    assert ws.web_search("영등포구 내과 병원") == [RESULT]
    assert FakeDDGS.queries == [("영등포구 내과 병원", "kr-kr", 5)]  # 한국 지역 검색


def test_retries_when_search_intermittently_fails():
    """DuckDuckGo는 같은 검색어도 호출마다 비는 일이 있어 다시 시도해야 한다."""
    FakeDDGS.script = [RuntimeError("No results found"), RuntimeError("connection reset"), [RESULT]]
    assert ws.web_search("q") == [RESULT]
    assert len(FakeDDGS.queries) == 3


def test_gives_up_after_retries_without_raising():
    FakeDDGS.script = [RuntimeError("x")] * ws.RETRIES
    assert ws.web_search("q") == []
    assert len(FakeDDGS.queries) == ws.RETRIES


# ---- 병원 검색 ----

def test_hospital_query_is_region_department_hospital():
    FakeDDGS.script = [[RESULT]]
    result = search_hospitals(["내과"], "영등포구")
    assert FakeDDGS.queries[0][0] == "영등포구 내과 병원"
    hospital = result["hospitals"][0]
    assert hospital == {"title": RESULT["title"], "snippet": RESULT["body"], "url": RESULT["href"], "department": "내과"}


def test_at_most_two_departments_and_result_limit():
    FakeDDGS.script = [[RESULT] * 5, [RESULT] * 5, [RESULT] * 5]
    result = search_hospitals(["내과", "순환기내과", "가정의학과"], "구로구", limit=6)
    assert len(FakeDDGS.queries) == 2 and len(result["hospitals"]) == 6


@pytest.mark.parametrize(
    "departments, location, message",
    [([], "구로구", "진료과"), (["내과"], "", "지역"), (["내과"], "   ", "지역")],
)
def test_missing_input_does_not_search(departments, location, message):
    result = search_hospitals(departments, location)
    assert result["hospitals"] == [] and message in result["notice"] and FakeDDGS.queries == []


def test_no_results_gives_helpful_notice():
    FakeDDGS.script = [RuntimeError("x")] * ws.RETRIES
    result = search_hospitals(["내과"], "구로구")
    assert result["hospitals"] == [] and "검색 결과가 없습니다" in result["notice"]


def test_only_search_results_are_returned_never_invented():
    FakeDDGS.script = [[RESULT]]
    hospitals = search_hospitals(["내과"], "구로구")["hospitals"]
    assert {h["url"] for h in hospitals} == {RESULT["href"]}
    assert all("phone" not in h and "address" not in h for h in hospitals)
