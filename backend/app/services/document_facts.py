"""LLM이 틀리기 쉬운 날짜를 코드로 처리한다: 입·퇴원 기간 계산, 그리고 OCR이 깨뜨린 날짜 표시를 걸러 낸다."""

from __future__ import annotations

import re
from datetime import date
from typing import Dict, List, Optional

_DATE_LABELS = ("검진일자", "검진일", "발급일", "판정일", "진단일", "작성일", "발행일", "수술일", "입원일", "퇴원일")
_YEAR_MONTH_DAY = re.compile(r"((?:19|20)\d{2})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})\s*일?")


def _find_date(text: str, label: str) -> Optional[date]:
    m = re.search(label + r"[^\d]{0,12}" + _YEAR_MONTH_DAY.pattern, text.replace("|", " "))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def unreadable_dates(text: str) -> List[str]:
    """연도는 읽혔는데 월·일이 깨진 날짜 라벨을 돌려준다. ('검진일자 | 2013년0 왼0일' → '검진일자')

    라벨 뒤 칸에 연도가 있고, 그 칸이 정상적인 '연-월-일' 형태가 아니거나 월·일 값이 달력에 없는 경우다.
    이런 날짜를 LLM이 '2013년 0월 0일'처럼 그대로 옮기면 사실이 아닌 값이 사용자에게 보인다.
    """
    broken: List[str] = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("|")]
        for i, cell in enumerate(cells[:-1]):
            label = next((name for name in _DATE_LABELS if cell.replace(" ", "").startswith(name)), None)
            value = cells[i + 1]
            if not label or not re.search(r"(?:19|20)\d{2}", value):
                continue
            m = _YEAR_MONTH_DAY.fullmatch(value.replace(" ", ""))
            valid = False
            if m:
                try:
                    date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                    valid = True
                except ValueError:
                    pass
            if not valid and label not in broken:
                broken.append(label)
    return broken


def compute_document_facts(text: str) -> Dict[str, str]:
    facts: Dict[str, str] = {}
    start, end = _find_date(text, "입원일"), _find_date(text, "퇴원일")
    if start and end and end >= start:
        nights = (end - start).days
        if not nights:
            facts["입원기간"] = f"{start.month}월 {start.day}일 당일 입원·퇴원"
        else:
            facts["입원기간"] = f"{start.month}월 {start.day}일부터 {end.month}월 {end.day}일까지, {nights}박 {nights + 1}일"
    broken = unreadable_dates(text)
    if broken:
        facts["읽을 수 없는 날짜"] = ", ".join(broken) + " (OCR이 월·일을 읽지 못함)"
    return facts
