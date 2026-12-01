"""서류 원문·검진 판정·근거 자료·대화 내용을 LLM이 읽고 보고서 내용을 직접 작성한다 (LCEL + 구조화 출력)."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional

from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from app.config import openai_model

logger = logging.getLogger(__name__)

MAX_DOCUMENT_CHARS = 6000
MAX_CHAT_TURNS = 20
MAX_TURN_CHARS = 1200


class KeyFinding(BaseModel):
    item: str = Field(description="검사 항목 또는 병명. 서류에 적힌 표기 그대로")
    value: str = Field(default="", description="서류에 적힌 수치와 단위. 수치가 없으면 빈 문자열")
    status: str = Field(default="", description="판정. 입력된 판정(evaluations)이나 서류에 있는 값만 사용")
    explanation: str = Field(description="일반인이 이해할 수 있는 한두 문장 설명")


class TermNote(BaseModel):
    term: str = Field(description="병명 또는 약 이름. 서류 표기 그대로")
    kind: str = Field(description="'질병' 또는 '약'")
    meaning: str = Field(description="무엇인지, 약이면 무슨 목적의 약인지 쉬운 말로")


class ReportContent(BaseModel):
    document_type: str = Field(description="서류 종류. 예: 건강검진 결과통보서, 진단서, 처방전")
    headline: str = Field(description="서류 전체 상황을 한 문장으로. 높은 수치가 있으면 항목과 함께 짚는다")
    summary: List[str] = Field(description="핵심 요약 3~5개 항목. 짧은 문장")
    key_findings: List[KeyFinding] = Field(default_factory=list, description="주의가 필요한 항목부터 정렬한 핵심 수치·소견")
    terms: List[TermNote] = Field(
        default_factory=list,
        description="서류에 나온 병명과 약 이름을 하나도 빠짐없이 한 항목씩. 병명은 어떤 병인지, 약은 무슨 목적의 약인지 쉬운 말로. 서류에 병명·약이 없을 때만 빈 목록",
    )
    qa_highlights: List[str] = Field(
        default_factory=list, description="대화에서 사용자가 궁금해한 점과 답변 중 보고서에 도움이 되는 내용. 없으면 빈 목록"
    )
    next_steps: List[str] = Field(default_factory=list, description="권장 행동. 근거 자료에 있는 내용과 진료과 안내 위주")
    questions_for_doctor: List[str] = Field(default_factory=list, description="진료 시 의사에게 물어볼 질문 2~4개")


_SYSTEM = (
    "당신은 의료 서류 해설 서비스 '메디한'의 보고서 작성자입니다. 아래 자료를 종합해 환자 본인이 보관·공유할 보고서의 내용을 작성합니다.\n"
    "원칙:\n"
    "1. 서류에 적힌 사실(병명·수치·날짜·약·용법)만 사용합니다. 없는 내용은 만들지 않고, 서류의 표현보다 강하거나 약하게 바꾸지 않습니다.\n"
    "2. 수치와 판정은 [evaluations]와 서류에 있는 값을 그대로 옮깁니다. 서류에 수치가 없으면 정상 여부를 판단하지 않습니다.\n"
    "3. '[개인정보_마스킹됨]'은 가려진 개인정보이므로 언급하지 않습니다.\n"
    "4. 병명·약은 일상어로 풀어 쓰되 서류 표기를 함께 보여 줍니다. 약의 부작용·병용 금기는 서류에 없으면 단정하지 않습니다.\n"
    "5. 생활관리·제도 설명은 [references]에 있는 내용만 근거로 씁니다. 없는 제도·금액은 쓰지 않습니다.\n"
    "6. [conversation]은 사용자와 AI의 대화입니다. 대화의 마지막 답변만 옮기지 말고, 서류 전체를 먼저 정리한 뒤 대화에서 확인된 궁금증과 답을 qa_highlights에 요약합니다. 대화가 없으면 qa_highlights는 비웁니다.\n"
    "7. 서류에 병명이나 약이 있으면 terms에 모두 넣습니다. 서류에 적힌 용법(1회량·횟수·일수)이 있으면 meaning에 함께 씁니다.\n"
    "8. 의학적 진단이나 처방 변경을 권하지 않고, 판단이 필요한 내용은 담당 의사 상담으로 안내합니다.\n"
)

_PROMPT = ChatPromptTemplate.from_messages(
    [
        ("system", _SYSTEM),
        (
            "human",
            "[document_text]\n{document}\n\n[evaluations]\n{evaluations}\n\n[recommended_departments]\n{departments}\n\n"
            "[references]\n{references}\n\n[conversation]\n{conversation}",
        ),
    ]
)


def _trim(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _conversation(chat_history: List[Dict[str, str]], summary_text: str) -> str:
    turns = [t for t in (chat_history or []) if t.get("content")][-MAX_CHAT_TURNS:]
    lines = [f"{'사용자' if t.get('role') == 'user' else 'AI'}: {_trim(t['content'], MAX_TURN_CHARS)}" for t in turns]
    if not lines and summary_text:
        lines = [f"AI: {_trim(summary_text, MAX_TURN_CHARS)}"]
    return "\n".join(lines) or "(대화 없음)"


def _references(rag_sources: List[Dict[str, Any]]) -> str:
    items = [
        {"title": s.get("title"), "source": s.get("source"), "content": _trim(str(s.get("content") or ""), 500)}
        for s in (rag_sources or [])[:8]
        if s.get("content")
    ]
    return json.dumps(items, ensure_ascii=False) if items else "(없음)"


def write_report(payload: Dict[str, Any], api_key: str = "") -> Optional[ReportContent]:
    """LLM으로 보고서 내용을 작성한다. 키가 없거나 호출·파싱에 실패하면 None을 돌려 호출부가 폴백을 쓰게 한다."""
    key = (api_key or os.getenv("OPENAI_API_KEY") or "").strip()
    document = _trim(str(payload.get("document_text") or ""), MAX_DOCUMENT_CHARS)
    evaluations = payload.get("evaluations") or []
    if not key or not (document or evaluations or payload.get("summary_text")):
        return None

    try:
        llm = ChatOpenAI(model=openai_model(), api_key=key, temperature=0.2, timeout=60, max_retries=1)
        chain = _PROMPT | llm.with_structured_output(ReportContent)
        return chain.invoke(
            {
                "document": document or "(서류 원문 없음)",
                "evaluations": json.dumps(evaluations, ensure_ascii=False) if evaluations else "(없음)",
                "departments": ", ".join(payload.get("recommended_departments") or []) or "(없음)",
                "references": _references(payload.get("rag_sources") or []),
                "conversation": _conversation(payload.get("chat_history") or [], str(payload.get("summary_text") or "")),
            }
        )
    except Exception:
        logger.warning("LLM 보고서 작성 실패. 기본 형식으로 대체합니다.", exc_info=True)
        return None
