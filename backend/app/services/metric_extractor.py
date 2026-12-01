"""OCR 텍스트에서 검진 수치를 추출한다. 오인식된 라벨은 퍼지 매칭하고, 값은 생리적 범위로 검증한다."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

_NUMBER = r"(\d{1,3}(?:[.,]\d{1,2})?)"
_GAP = r"[^\d]{0,14}?"

# 키 -> (라벨 정규식, 허용 범위). 라벨은 EasyOCR이 자주 틀리는 글자(혈→하/현/철, 콜레스테롤→플레스데록 등)를 포함한다.
_METRICS: Dict[str, Tuple[str, Tuple[float, float]]] = {
    "fasting_glucose": (r"공\s*\S?\s*[혈철헬헐현]\s*[당딩탕]|공복.{0,2}당|[혈철헬헐현]당", (30, 700)),
    "total_cholesterol": (r"(?:총|충|콤)\s*[^\d\s|]{1,2}\s*[래레]스.{0,4}|(?:총|충)\s*콜.{0,6}|^\s*콜레스테롤", (80, 600)),
    # LDL/HDL은 단위 'mg/dL'이 'mgldl'로 오인식될 때 그 안의 'ldl'을 라벨로 착각하지 않도록 영문자 경계를 둔다.
    "hdl_cholesterol": (r"(?<![A-Za-z])HDL(?![A-Za-z]).{0,12}?", (10, 150)),
    "ldl_cholesterol": (r"(?<![A-Za-z])[LD]DL(?![A-Za-z]).{0,12}?", (20, 400)),
    "triglycerides": (r"중성\s*지[방빙]|트리글리\S{0,4}이드", (20, 2000)),
    "ast": (r"(?<![A-Za-z])AST(?![A-Za-z])(?:\s*\(SGOT\))?|SGOT", (5, 1000)),
    "alt": (r"(?<![A-Za-z])ALT(?![A-Za-z])(?:\s*\(SGPT\))?|SGPT", (5, 1000)),
    "ggt": (r"감마\s*지[티터]피|r-?GTP|[γy]-?GTP", (5, 1500)),
    "egfr": (r"eGFR|신사구체\s*여과율|\(GFR\)", (5, 200)),
    "hemoglobin": (r"혈\s*색\s*[소스]|헤모글로빈", (3, 25)),
    "bmi": (r"체질\s*[량랑광당]\s*지수|(?<![A-Za-z])BMI(?![A-Za-z])", (10, 70)),
}
_BP_LABEL = r"[혈현][압합안]|[수쉬][축죽]기|BP"
_SYS_LABEL = r"[수쉬][축죽]기.{0,2}(?:혈[압합압]|[하현혈철].{0,1}[압합])?"
_DIA_LABEL = r"이[완안]기.{0,2}(?:혈[압합압]|[하현혈철].{0,1}[압합])?"
_SYS_RANGE, _DIA_RANGE = (70, 260), (40, 160)
_LDL_OR_HDL = re.compile(r"(?<![A-Za-z])(?:[LDH]DL)(?![A-Za-z])", re.IGNORECASE)


def _parse(value: str) -> float | int:
    number = float(value.replace(",", "."))
    return int(number) if number.is_integer() else round(number, 1)


def _in_range(value: float, bounds: Tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]


# 검진표는 '항목 | 참고치 | 결과 | 단위' 순서라서, 라벨 뒤 첫 숫자가 참고치일 수 있다.
_REFERENCE = re.compile(r"\d[\d.,]*\s*(?:미만|이상|이하|초과)|<\s*\d|>\s*\d|≤\s*\d|≥\s*\d|\d+\s*[~∼\-]\s*\d+|정상\s*[AB(]")
_UNIT = re.compile(r"mm\s*Hg|mg\s*[/l]?\s*d?L|[gG]\s*/?\s*d?L|U\s*[/lI]\s*L|kg|cm|mL|%", re.IGNORECASE)


def _value_cells(line: str, label: str) -> List[str]:
    """라벨 뒤 칸들 중 참고치(120 미만 등)와 단위만 있는 칸을 빼고, 숫자가 든 결과 후보 칸을 순서대로 돌려준다."""
    match = re.search(label, line, re.IGNORECASE)
    if not match:
        return []
    cells = [c.strip() for c in re.split(r"[|]", line[match.end():]) if c.strip()]
    values = []
    for cell in cells:
        if _REFERENCE.search(cell):
            continue
        number = re.match(rf"^[^\d]{{0,6}}{_NUMBER}(?!\d)", cell)
        if number:
            values.append(number.group(1))
    return values


def _first_number(line: str, label: str) -> Optional[str]:
    """라벨 뒤 칸 중 참고치가 아닌 첫 숫자(결과)를 돌려준다. 칸 구분 없이 이어진 줄은 기존처럼 라벨 뒤 첫 숫자를 쓴다."""
    if "|" in line:
        cells = _value_cells(line, label)
        return cells[0] if cells else None
    match = re.search(rf"(?:{label}){_GAP}{_NUMBER}", line, re.IGNORECASE)
    return match.group(1) if match else None


def _to_number(raw: Optional[str], bounds: Tuple[float, float]) -> Optional[float | int]:
    if raw is None:
        return None
    value = _parse(raw)
    return value if _in_range(value, bounds) else None


def find_label_lines(text: str) -> List[Tuple[str, str]]:
    """(수치 키, 줄) 쌍을 돌려준다. 값이 비어 있는 줄은 재인식 대상이 된다."""
    pairs: List[Tuple[str, str]] = []
    for line in text.splitlines():
        for key, (label, _) in _METRICS.items():
            if re.search(label, line, re.IGNORECASE):
                pairs.append((key, line))
        if re.search(_SYS_LABEL, line):
            pairs.append(("systolic_bp", line))
        if re.search(_DIA_LABEL, line):
            pairs.append(("diastolic_bp", line))
    return pairs


def extract_health_metrics(text: str, reread_line: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    """수치를 추출한다. reread_line이 주어지면 라벨만 있고 값이 없는 줄을 확대 재인식한 텍스트로 한 번 더 시도한다."""
    metrics: Dict[str, Any] = {}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()] or [text]

    for line in lines:
        clean = re.sub(r"(?<=\d),(?=\d{3}\b)", "", line)
        _extract_blood_pressure(clean, metrics, len(lines))
        for key, (label, bounds) in _METRICS.items():
            if key in metrics:
                continue
            if key == "total_cholesterol" and _LDL_OR_HDL.search(clean):
                continue
            value = _to_number(_first_number(clean, label), bounds)
            if value is not None:
                metrics[key] = value

    if reread_line is not None:
        for key, line in find_label_lines(text):
            if key in metrics:
                continue
            retry = reread_line(line)
            if retry:
                _extract_blood_pressure(retry, metrics, 1)
                if key in _METRICS:
                    label, bounds = _METRICS[key]
                    value = _to_number(_first_number(retry, label), bounds)
                    if value is not None:
                        metrics.setdefault(key, value)
    return metrics


def _blood_pressure_pair(line: str) -> Optional[Tuple[int, int]]:
    """'118/76' 형태의 결과 칸(또는 '110 | 70'처럼 두 칸)에서 혈압 쌍을 찾는다. 참고치 칸('120미만/80미만', '0~129')은 건너뛴다."""
    label = re.search(_BP_LABEL, line)
    if label and "|" in line:
        numbers = [c.strip() for c in line[label.end():].split("|") if re.fullmatch(r"\d{2,3}", c.strip())]
        if len(numbers) >= 2 and int(numbers[0]) > int(numbers[1]):
            return int(numbers[0]), int(numbers[1])
    if "|" in line:
        cells = [c.strip() for c in line.split("|")]
    else:
        cells = [line]
    for cell in cells:
        if _REFERENCE.search(cell) and not re.fullmatch(r"\D{0,6}\d{2,3}\s*/\s*\d{2,3}\D{0,8}", cell):
            continue
        match = re.search(r"(?<!\d)(\d{2,3})\s*/\s*(\d{2,3})(?!\d)", cell)
        if match and not re.search(r"미만|이상|이하|초과", cell):
            return int(match.group(1)), int(match.group(2))
    return None


def _extract_blood_pressure(line: str, metrics: Dict[str, Any], line_count: int) -> None:
    if "systolic_bp" not in metrics and (re.search(_BP_LABEL, line) or "mm" in line.lower() or line_count <= 2):
        pair = _blood_pressure_pair(line)
        if pair and _in_range(pair[0], _SYS_RANGE) and _in_range(pair[1], _DIA_RANGE):
            metrics["systolic_bp"], metrics["diastolic_bp"] = pair
            return
    for key, label, bounds in (
        ("systolic_bp", _SYS_LABEL, _SYS_RANGE),
        ("diastolic_bp", _DIA_LABEL, _DIA_RANGE),
    ):
        if key in metrics:
            continue
        value = _to_number(_first_number(line, label), bounds)
        if value is not None:
            metrics[key] = value
