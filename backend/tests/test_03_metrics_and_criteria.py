"""3단계: 수치 추출 → 판정. 실제 서류에서 발견된 오인식·열 순서 문제를 회귀 테스트로 고정한다."""

import pytest

from app.services.health_criteria import evaluate_metrics
from app.services.metric_extractor import extract_health_metrics


@pytest.mark.parametrize(
    "text, expected",
    [
        # 기본 형태
        ("공복혈당 138 mg/dL", {"fasting_glucose": 138}),
        ("혈압 148/92 mmHg", {"systolic_bp": 148, "diastolic_bp": 92}),
        ("수축기혈압 | 152 | mmHg\n이완기혈압 | 96 | mmHg", {"systolic_bp": 152, "diastolic_bp": 96}),
        # 항목 | 참고치 | 결과 순서: 참고치를 결과로 읽으면 안 된다
        ("LDL 콜레스테롤 | 130 미만 | 120 | mg/dL", {"ldl_cholesterol": 120}),
        ("HDL 콜레스테롤 | 60 이상 | 38 | mg/dL", {"hdl_cholesterol": 38}),
        ("LDL 콜레스테롤 | 0~129 | 120", {"ldl_cholesterol": 120}),
        ("공복혈당 | 정상(A) 100미만 | 정상(B) 100~125 | 138 | mg/dL", {"fasting_glucose": 138}),
        ("혈압(수축기/이완기) | 120미만/80미만 | 118/76 | mmHg", {"systolic_bp": 118, "diastolic_bp": 76}),
        # 수축기·이완기가 두 칸으로 나뉘고 라벨이 오인식된 실제 서류
        ("고현압 | 현안 ( 최괴/ 최저) | 110 | 70 | Fdi | IX 미만/ & 미만", {"systolic_bp": 110, "diastolic_bp": 70}),
        # 실제 OCR 라벨 오인식
        ("반험 등 | 혈 색 소 | 16.6 | gldL", {"hemoglobin": 16.6}),
        ("당소병 | 공 빚 현 당 | 109 | ngJdL", {"fasting_glucose": 109}),
        ("고렇압 , | 콤플래스데물 | 205 | mgldl", {"total_cholesterol": 205}),
        ("동미경화 | 트리글리세라이드 | 93 | nglaL", {"triglycerides": 93}),
        ("AST(SGOT) | 21 | UL | 4 이라", {"ast": 21}),
        ("간장짚환 | NT(SGPT) | 23 | UL | 3 이라", {"alt": 23}),
        ("신사구체여과율 (GFR) | 84 mLnin | 60 이상", {"egfr": 84}),
    ],
)
def test_extracts_value_not_reference(text, expected):
    assert extract_health_metrics(text) == expected


def test_unit_text_is_not_mistaken_for_ldl_label():
    """단위 mg/dL이 'mgldl'로 읽혀도 그 안의 'ldl'을 LDL 라벨로 착각하면 안 된다 (실제 서류에서 LDL=40으로 잘못 추출됨)."""
    assert "ldl_cholesterol" not in extract_health_metrics("HDL 콜레스테롤 | 66 | mgldl | 60 이상 | 40 이하")


@pytest.mark.parametrize(
    "text",
    [
        "LDL 콜레스테롤 | 130 미만 | | mg/dL",  # 결과 칸이 비어 있으면 참고치를 대신 쓰지 않는다
        "AST | 40 이하 | U/L",
        "공복혈당 | 13 | mg/dL",  # 생리적 범위 밖
        "혈압 | 1520 | mmHg",
        "체중 | 72.4 | kg",  # 대상 항목이 아님
        "",
    ],
)
def test_returns_nothing_rather_than_wrong_value(text):
    assert extract_health_metrics(text) == {}


def test_reread_callback_fills_missing_value_only():
    calls = []

    def reread(line):
        calls.append(line)
        return "공복혈당 | 138 | mg/dL"

    assert extract_health_metrics("공복혈당 | mg/dL", reread_line=reread) == {"fasting_glucose": 138}
    assert calls == ["공복혈당 | mg/dL"]
    calls.clear()
    extract_health_metrics("공복혈당 | 138 | mg/dL", reread_line=reread)
    assert calls == []  # 이미 읽은 값은 다시 읽지 않는다


def test_reread_cannot_override_a_good_value():
    assert extract_health_metrics("공복혈당 | 138 | mg/dL", reread_line=lambda _: "공복혈당 | 99") == {"fasting_glucose": 138}


# ---- 판정 ----

def band(metrics, key, **kw):
    result = evaluate_metrics(metrics, **kw)
    return next(e for e in result["evaluations"] if e["key"] == key)


@pytest.mark.parametrize(
    "glucose, severity",
    [(99, "normal"), (100, "warning"), (125, "warning"), (126, "high"), (138, "high")],
)
def test_glucose_boundaries(glucose, severity):
    assert band({"fasting_glucose": glucose}, "fasting_glucose")["severity"] == severity


@pytest.mark.parametrize(
    "sbp, dbp, severity",
    [(119, 79, "normal"), (120, 70, "warning"), (110, 80, "warning"), (140, 70, "high"), (110, 90, "high")],
)
def test_blood_pressure_uses_either_value(sbp, dbp, severity):
    assert band({"systolic_bp": sbp, "diastolic_bp": dbp}, "blood_pressure")["severity"] == severity


def test_blood_pressure_needs_both_values():
    assert evaluate_metrics({"systolic_bp": 150})["evaluations"] == []


def test_departments_and_confirm_exam_collected_without_duplicates():
    result = evaluate_metrics({"systolic_bp": 152, "diastolic_bp": 96, "fasting_glucose": 138})
    assert result["high_risk_count"] == 2 and result["abnormal_count"] == 2
    assert "고혈압" in result["confirm_exam_eligible"] and "당뇨병" in result["confirm_exam_eligible"]
    depts = result["recommended_departments"]
    assert len(depts) == len(set(depts)) and "내과" in depts


def test_all_normal_has_no_departments():
    result = evaluate_metrics({"fasting_glucose": 90, "systolic_bp": 110, "diastolic_bp": 70})
    assert result["abnormal_count"] == 0 and result["recommended_departments"] == []


def test_string_and_garbage_values_are_tolerated():
    assert band({"fasting_glucose": "138"}, "fasting_glucose")["severity"] == "high"
    assert evaluate_metrics({"fasting_glucose": "abc", "ldl_cholesterol": None})["evaluations"] == []
