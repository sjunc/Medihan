"""DuckDuckGo 기반 병원 관련 인터넷 검색 서비스.

지역명과 진료과를 결합하여 검색한다.
검색 결과에 존재하지 않는 병원 정보는 생성하지 않는다.
의료문서 원문과 환자의 검진 수치는 전송하지 않는다.
"""

from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urlsplit

from duckduckgo_search import DDGS


logger = logging.getLogger(__name__)

PROVIDER = "duckduckgo"
SOURCE = "DuckDuckGo 웹 검색"


class HospitalSearchError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 502,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code


def _department(value: str) -> str:
    """진료과 표기를 검색에 적합한 문자열로 변환한다."""

    clean = re.sub(
        r"\([^)]*\)",
        "",
        str(value or ""),
    )

    clean = re.sub(
        r"[^0-9A-Za-z가-힣\s]",
        " ",
        clean,
    )

    return " ".join(clean.split())[:40]


def _clean_text(value: str, max_length: int) -> str:
    """검색 결과의 불필요한 공백을 정리한다."""

    return " ".join(
        str(value or "").split()
    )[:max_length]


def _valid_url(value: str) -> str:
    """HTTP 또는 HTTPS 검색 결과 링크만 허용한다."""

    url = str(value or "").strip()

    if not url or len(url) > 2048:
        return ""

    if any(char.isspace() for char in url):
        return ""

    try:
        parsed = urlsplit(url)

        if parsed.scheme not in ("http", "https"):
            return ""

        if not parsed.hostname:
            return ""

        if parsed.username or parsed.password:
            return ""

        return url

    except ValueError:
        return ""


def _search_web(
    query: str,
    max_results: int = 10,
) -> list[dict]:
    """DuckDuckGo 검색 결과를 실제로 조회한다."""

    try:
        results = []

        with DDGS() as ddgs:
            for result in ddgs.text(
                query,
                region="kr-kr",
                safesearch="moderate",
                max_results=max_results,
            ):
                if isinstance(result, dict):
                    results.append(result)

        return results

    except Exception as exc:
        # 검색어 또는 의료 개인정보는 로그에 기록하지 않는다.
        logger.warning(
            "Hospital web search failed: %s",
            type(exc).__name__,
        )

        raise HospitalSearchError(
            "인터넷 병원 검색에 실패했습니다. "
            "잠시 후 다시 검색해 주세요.",
            503,
        ) from None


def search_hospitals(
    *,
    departments: list[str],
    location: str = "",
    latitude: float | None = None,
    longitude: float | None = None,
    radius: int = 5000,
    limit: int = 10,
) -> dict:
    """지역명과 진료과를 이용해 병원 관련 웹페이지를 검색한다.

    latitude, longitude, radius는 기존 API 호출과의
    호환성을 위해 유지하지만 검색에는 사용하지 않는다.

    반환되는 항목은 검증된 개별 의료기관 목록이 아닌
    실제 인터넷 검색 결과이다.
    """

    depts = list(
        dict.fromkeys(
            filter(
                None,
                (
                    _department(dept)
                    for dept in (departments or [])
                ),
            )
        )
    )[:2]

    region = _clean_text(location, 70)

    max_results = max(
        1,
        min(int(limit), 15),
    )

    response = {
        "location": region,
        "recommended_departments": depts,
        "mode": "region",
        "provider": PROVIDER,
        "radius_m": None,
        "hospitals": [],
        "notice": "",
    }

    if not depts:
        response["notice"] = (
            "진료과를 선택하거나 직접 입력해 주세요."
        )
        return response

    if not region:
        response["notice"] = (
            "검색할 지역명을 입력해 주세요. "
            "인터넷 검색은 GPS 좌표를 지원하지 않습니다."
        )
        return response

    records: dict[str, dict] = {}

    failed_searches = 0

    for dept in depts:
        query = f"{region} {dept} 병원 의원"

        try:
            web_results = _search_web(
                query,
                max_results=max_results,
            )

        except HospitalSearchError:
            failed_searches += 1
            continue

        for result in web_results:
            title = _clean_text(
                result.get("title", ""),
                200,
            )

            snippet = _clean_text(
                result.get("body", ""),
                600,
            )

            url = _valid_url(
                result.get("href", "")
            )

            if not title or not url:
                continue

            # 동일한 URL의 중복 등록 방지.
            if url in records:
                continue

            result_id = hashlib.sha256(
                url.encode("utf-8")
            ).hexdigest()[:20]

            domain = urlsplit(url).hostname or ""

            records[url] = {
                "id": f"web::{result_id}",

                # 기존 프런트 및 보고서 구조 호환.
                # name에는 병원명이 아닌 검색 결과 제목을 넣는다.
                "name": title,
                "title": title,

                "department": dept,
                "address": "",
                "phone": "",
                "distance_m": None,

                "category": "병원 관련 웹 검색",
                "url": url,
                "snippet": snippet,
                "domain": domain,

                "reason": (
                    f"'{region} {dept}' 검색어로 "
                    "조회된 인터넷 검색 결과입니다."
                ),

                "source": SOURCE,
            }

    # 모든 검색 요청에 실패한 경우.
    if failed_searches == len(depts):
        raise HospitalSearchError(
            "병원 검색 서버에 연결하지 못했습니다. "
            "잠시 후 다시 검색해 주세요.",
            503,
        )

    response["hospitals"] = list(
        records.values()
    )[:max_results]

    if not records:
        response["notice"] = (
            "관련 검색 결과를 찾지 못했습니다. "
            "지역명이나 진료과를 바꿔 검색해 주세요."
        )

    else:
        response["notice"] = (
            "DuckDuckGo 인터넷 검색 결과입니다. "
            "병원 관련 소개 글이나 의료기관 목록이 "
            "포함될 수 있습니다. "
            "실제 위치, 진료과, 전화번호, 운영시간 및 "
            "접수 가능 여부는 원문에서 확인해 주세요."
        )

        if failed_searches:
            response["notice"] += (
                " 일부 진료과의 검색 요청은 실패했습니다."
            )

    return response