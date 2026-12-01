"""6단계: LangGraph 에이전트. 의도 분류 → 판정 → 근거 → (정책/병원) → 해설 → (리포트). LLM·검색은 가짜로 대체한다."""

import json

import pytest

import app.agent.graph as g
import app.agent.tools as tools

DOC = "건강검진 결과통보서\n병명: 본태성 고혈압 (I10)\n공복혈당 | 138 | mg/dL\n수축기혈압 | 152 | mmHg\n이완기혈압 | 96 | mmHg"
METRICS = {"systolic_bp": 152, "diastolic_bp": 96, "fasting_glucose": 138}


from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage


class FakeLLM(GenericFakeChatModel):
    """실제 LCEL 체인(prompt | llm | parser) 안에서 동작하는 가짜 모델. 받은 메시지를 기록하고 정해진 답을 돌려준다."""

    def __init__(self, *args, **kwargs):
        super().__init__(messages=iter(()))

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.outputs import ChatGeneration, ChatResult

        FakeLLM.prompts.append(messages)
        if FakeLLM.fail:
            raise RuntimeError(FakeLLM.fail)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=FakeLLM.answer))])


FakeLLM.prompts, FakeLLM.answer, FakeLLM.fail = [], "가짜 해설", ""


def sent(index=-1):
    """마지막으로 모델에 전달된 메시지를 (system, human 본문, history 텍스트)로 돌려준다."""
    msgs = FakeLLM.prompts[index]
    system = next(m.content for m in msgs if m.type == "system")
    human = [m for m in msgs if m.type == "human"][-1].content
    history = [m.content for m in msgs[1:-1]]
    return system, human, history


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    FakeLLM.prompts, FakeLLM.answer, FakeLLM.fail = [], "가짜 해설", ""
    monkeypatch.setattr(g, "ChatOpenAI", FakeLLM)
    monkeypatch.setattr(g, "retrieve_kdca_sources", lambda **kw: [])
    monkeypatch.setattr(tools.RAG_SERVICE, "search", lambda **kw: [])
    monkeypatch.setattr(tools, "web_search", lambda q, max_results=5: [{"title": "정책", "body": "지원", "href": "https://x.kr"}])
    monkeypatch.setattr(
        tools,
        "search_hospitals",
        lambda departments, location, limit=6: {
            "hospitals": [{"title": f"{location} {departments[0]} 병원", "snippet": "", "url": "https://h.kr", "department": departments[0]}] if departments and location else [],
            "notice": "ok" if location else "지역을 입력해 주세요.",
        },
    )


def state(**kw):
    return {"safe_text": DOC, "metrics": dict(METRICS), "chat_history": [], "executed_nodes": [], **kw}


def run(**kw):
    return g.MEDIHAN_GRAPH.invoke(state(**kw))


# ---- 의도 분류 ----

@pytest.mark.parametrize(
    "action, message, expected",
    [
        ("hospital_recommend", "", "hospital_recommend"),  # 버튼이 우선
        ("auto", "", "analyze"),  # 서류만 있고 질문 없음
        ("auto", "영등포구 근처 병원 추천해줘", "hospital_recommend"),
        ("auto", "확진검사 비용 지원되나요", "policy_search"),
        ("auto", "3줄로 요약해줘", "summarize"),
        ("auto", "보고서 저장해줘", "export_report"),
        ("auto", "소금은 얼마나 줄여야 해?", "chat"),
    ],
)
def test_intent_routing_without_llm_key(action, message, expected):
    assert g.router_node({"action_type": action, "user_message": message, "safe_text": DOC})["intent"] == expected


def test_llm_intent_label_is_validated():
    FakeLLM.answer = "  Policy_Search \n"
    assert g._classify_intent("아무 질문", "sk-x") == "policy_search"
    FakeLLM.answer = "엉뚱한 답"
    assert g._classify_intent("아무 질문", "sk-x") is None  # 모르는 라벨은 버려 키워드 규칙으로 넘어간다


def test_router_extracts_typed_metrics_from_message():
    out = g.router_node({"action_type": "auto", "user_message": "공복혈당 128 혈압 142/90 괜찮을까요?"})
    assert out["metrics"] == {"fasting_glucose": 128, "systolic_bp": 142, "diastolic_bp": 90}


@pytest.mark.parametrize(
    "message, region",
    [
        ("영등포구 근처 병원 추천해줘", "영등포구"),
        ("서울시 구로구에서 갈 만한 병원", "서울시 구로구"),
        ("성남시 분당구 병원", "성남시 분당구"),
        ("병원 추천해줘", ""),
        ("서울시 병원 추천", ""),
        ("", ""),
    ],
)
def test_region_extraction(message, region):
    assert g._extract_region(message) == region


# ---- 판정과 근거 ----

def test_metric_eval_node_collects_results():
    out = g.metric_eval_node(state())
    assert len(out["evaluations"]) == 2 and "고혈압" in out["confirm_exam_eligible"]
    assert out["recommended_departments"]


def test_rag_evidence_node_resolves_codes_and_survives_tool_failure(monkeypatch):
    out = g.rag_evidence_node(state(evaluations=g.metric_eval_node(state())["evaluations"]))
    assert [c["code"] for c in out["kcd_codes"]] == ["I10"]
    assert any(s["source"] == "KCD-9 상병마스터" for s in out["rag_sources"])

    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(tools, "lookup_kcd_codes", boom)
    monkeypatch.setattr(tools.RAG_SERVICE, "search", boom)
    out = g.rag_evidence_node(state())
    assert out["kcd_codes"] == [] and "rag_sources" in out  # 도구가 죽어도 노드는 끝난다


def test_kdca_failure_does_not_break_evidence(monkeypatch):
    def boom(**kw):
        raise TimeoutError

    monkeypatch.setattr(g, "retrieve_kdca_sources", boom)
    assert "rag_sources" in g.rag_evidence_node(state())


# ---- 그래프 경로 ----

def test_analyze_path_runs_all_evidence_nodes_in_order():
    out = run(action_type="analyze")
    assert out["intent"] == "analyze" and out["assistant_reply"]
    nodes = out["executed_nodes"]
    assert nodes[:3] == ["router_node", "metric_eval_node", "rag_evidence_node"] and nodes[-1] == "chat_summary_node"


def test_analyze_adds_policy_search_when_confirm_exam_needed():
    assert "policy_search_node" in run(action_type="analyze")["executed_nodes"]
    normal = run(action_type="analyze", metrics={"fasting_glucose": 90}, safe_text="공복혈당 90")
    assert "policy_search_node" not in normal["executed_nodes"]


def test_hospital_path_searches_before_explaining():
    out = run(action_type="hospital_recommend", location="구로구")
    nodes = out["executed_nodes"]
    assert nodes.index("premium_hospital_node") < nodes.index("chat_summary_node")
    assert out["hospitals"] and out["right_panel_tab"] == "hospitals" and out["open_right_panel"]


def test_hospital_region_from_message_when_input_empty():
    out = run(action_type="auto", user_message="영등포구 근처 병원 추천해줘")
    assert out["location"] == "영등포구" and out["hospitals"]


def test_hospital_without_region_asks_for_one():
    out = run(action_type="hospital_recommend")
    assert out["hospitals"] == [] and "지역" in out["hospital_notice"]


def test_report_path_generates_files_after_chat(monkeypatch):
    seen = {}

    def fake_report(report_payload_json):
        seen.update(json.loads(report_payload_json))
        return json.dumps({"docx": {"filename": "x.docx"}})

    monkeypatch.setattr(tools, "generate_reports_bundle", lambda payload, formats=None, api_key="": json.loads(fake_report(json.dumps(payload))))
    out = run(action_type="export_report", chat_history=[{"role": "user", "content": "이전 질문"}], user_message="보고서 저장")
    assert out["executed_nodes"][-1] == "premium_report_node" and out["report_files"]
    assert seen["document_text"] == DOC and seen["evaluations"] and seen["recommended_departments"]
    assert any(t["content"] == "이전 질문" for t in seen["chat_history"])  # 마지막 답변만이 아니라 대화 전체


# ---- 해설 (LLM) ----

def test_without_api_key_falls_back_to_lookup_results_only():
    out = run(action_type="analyze")
    assert out["llm_mode"] == "standard_rule"
    reply = out["assistant_reply"]
    assert "I10" in reply and "공복혈당" in reply and "API 키" in reply


def test_llm_prompt_receives_document_evaluations_and_history():
    out = run(action_type="auto", user_message="이어서 질문", api_key="sk-x", chat_history=[{"role": "user", "content": "첫 질문"}, {"role": "assistant", "content": "첫 답"}])
    assert out["llm_mode"] == "openai" and out["assistant_reply"] == "가짜 해설"
    system, human, history = sent()
    context = json.loads(human.split("[서류 원문 · 도구 조회 결과 · 의학 참고 자료]\n", 1)[1])
    assert "본태성" in context["document_text"] and context["evaluations"] and context["attention_items"]
    assert history == ["첫 질문", "첫 답"] and "이어서 질문" in human
    assert "핵심 요약" not in system  # 일반 질문에는 서류 분석 형식을 강제하지 않는다


def test_analysis_format_has_summary_then_detail():
    run(action_type="analyze", api_key="sk-x")
    prompt = sent()[0]
    assert prompt.index("핵심 요약") < prompt.index("상세 설명")
    assert "병명" in prompt and "약" in prompt


def test_llm_error_falls_back_and_reports_error():
    FakeLLM.fail = "quota exceeded"
    out = run(action_type="analyze", api_key="sk-x")
    assert out["llm_mode"] == "standard_rule" and "quota" in out["llm_error"] and out["assistant_reply"]


def test_hospital_search_results_are_given_to_llm():
    run(action_type="hospital_recommend", location="구로구", api_key="sk-x")
    system, human, _ = sent()
    hospital = json.loads(human.split("[서류 원문 · 도구 조회 결과 · 의학 참고 자료]\n", 1)[1])["hospital_search"]
    assert hospital["region"] == "구로구" and hospital["result_count"] == 1
    assert "만들지 마세요" in system  # 검색 결과에 없는 병원 정보를 지어내지 못하게 하는 규칙


def test_chat_without_document_still_answers():
    out = g.MEDIHAN_GRAPH.invoke({"user_message": "공복혈당 128 괜찮을까요?", "action_type": "auto", "executed_nodes": []})
    assert out["evaluations"] and out["assistant_reply"]
