"""DuckDuckGo 웹 검색 (정책·병원 검색이 함께 사용). 결과가 번갈아 비는 경우가 있어 몇 번 다시 시도한다."""

import logging
import time

from ddgs import DDGS

logger = logging.getLogger(__name__)

RETRIES = 4


def web_search(query: str, max_results: int = 5) -> list[dict]:
    """검색 결과(title, body, href)를 돌려준다. 끝내 실패하면 빈 목록."""
    for attempt in range(RETRIES):
        try:
            return DDGS().text(query, region="kr-kr", max_results=max_results)
        except Exception as exc:
            logger.info("검색 재시도 %d/%d: %s", attempt + 1, RETRIES, type(exc).__name__)
            time.sleep(0.5)
    return []
