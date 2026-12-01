"""2단계: OCR 결과에서 개인정보를 찾아 가리는 로직. OCR 엔진은 가짜 박스로 대체한다."""

from conftest import box

from app.services.ocr_masking import (
    PLACEHOLDER,
    _merge_split_labels,
    _scrub_text,
    process_document,
)

ALL = dict(mask_name=True, mask_rrn=True, mask_age=True, mask_contact=True)
NONE = dict(mask_name=False, mask_rrn=False, mask_age=False, mask_contact=False)


def run(png, fake_ocr, boxes, **options):
    fake_ocr(boxes)
    return process_document(png(), "a.png", **(options or ALL))


def categories(result):
    return sorted(item["category"] for item in result["masked_items"])


def test_label_then_value_is_masked(png_bytes, fake_ocr):
    result = run(png_bytes, fake_ocr, [box(30, 60, "성명"), box(130, 60, "홍길동"), box(30, 100, "진단일"), box(130, 100, "2026-11-20")])
    assert categories(result) == ["name"]
    assert "홍길동" not in result["safe_text"] and PLACEHOLDER in result["safe_text"]
    assert "2026-11-20" in result["safe_text"]


def test_split_label_is_merged_and_masked(png_bytes, fake_ocr):
    """'성 | 명'처럼 칸이 나뉜 양식에서도 이름이 가려져야 한다."""
    result = run(png_bytes, fake_ocr, [box(30, 60, "성", w=20), box(80, 60, "명", w=20), box(150, 60, "홍길동")])
    assert categories(result) == ["name"]
    assert "홍길동" not in result["safe_text"]


def test_split_label_merge_ignores_non_labels():
    items = [
        {"text": "성", "row": 0, "bounds": (0, 0, 10, 10), "bbox": []},
        {"text": "장", "row": 0, "bounds": (20, 0, 30, 10), "bbox": []},
        {"text": "성", "row": 1, "bounds": (0, 30, 10, 40), "bbox": []},
        {"text": "명", "row": 2, "bounds": (0, 60, 10, 70), "bbox": []},
    ]
    assert [i["text"] for i in _merge_split_labels(items)] == ["성", "장", "성", "명"]


def test_resident_number_and_phone_detected_by_shape_without_label(png_bytes, fake_ocr):
    result = run(png_bytes, fake_ocr, [box(30, 60, "800101-1234567"), box(30, 100, "010-1234-5678")])
    assert categories(result) == ["contact", "rrn"]
    assert "800101" not in result["safe_text"] and "010-1234" not in result["safe_text"]


def test_partially_masked_resident_number(png_bytes, fake_ocr):
    result = run(png_bytes, fake_ocr, [box(30, 60, "주민등록번호"), box(200, 60, "771225-*******")])
    assert "771225" not in result["safe_text"]


def test_medical_content_is_not_masked(png_bytes, fake_ocr):
    boxes = [box(30, 60, "병명:"), box(130, 60, "본태성 고혈압 (I10)"), box(30, 100, "치료내용:"), box(160, 100, "약물치료 시작")]
    result = run(png_bytes, fake_ocr, boxes)
    assert result["masked_count"] == 0
    assert "본태성 고혈압" in result["safe_text"] and "약물치료" in result["safe_text"]


def test_selected_categories_only(png_bytes, fake_ocr):
    boxes = [box(30, 60, "성명"), box(130, 60, "홍길동"), box(30, 100, "주민등록번호"), box(200, 100, "800101-1234567")]
    result = run(png_bytes, fake_ocr, boxes, **{**NONE, "mask_name": True})
    assert categories(result) == ["name"]
    assert "800101-1234567" in result["safe_text"]


def test_ocr_only_mode_masks_nothing(png_bytes, fake_ocr):
    """수동 마스킹을 마친 파일은 서버가 다시 탐지하거나 가리지 않는다."""
    result = run(png_bytes, fake_ocr, [box(30, 60, "성명"), box(130, 60, "홍길동")], **NONE)
    assert result["masked_count"] == 0 and "홍길동" in result["safe_text"]


def test_masked_image_differs_only_when_masked(png_bytes, fake_ocr):
    masked = run(png_bytes, fake_ocr, [box(30, 60, "성명"), box(130, 60, "홍길동")])
    plain = run(png_bytes, fake_ocr, [box(30, 60, "성명"), box(130, 60, "홍길동")], **NONE)
    assert masked["masked_image"] != masked["original_image"]
    assert plain["masked_image"] == plain["original_image"]


def test_gender_detection(png_bytes, fake_ocr):
    assert run(png_bytes, fake_ocr, [box(30, 60, "성별:"), box(130, 60, "남")])["gender"] == "male"
    assert run(png_bytes, fake_ocr, [box(30, 60, "성별:"), box(130, 60, "여")])["gender"] == "female"
    assert run(png_bytes, fake_ocr, [box(30, 60, "검진일")])["gender"] == "unknown"


def test_final_text_scrub_catches_missed_numbers():
    text = "번호 800101-1234567 연락 010-1234-5678"
    cleaned = _scrub_text(text, {"rrn": True, "contact": True})
    assert "800101" not in cleaned and "010-1234" not in cleaned
    assert _scrub_text(text, {"rrn": False, "contact": False}) == text


def test_empty_file_rejected(fake_ocr):
    fake_ocr([])
    import pytest

    with pytest.raises(ValueError):
        process_document(b"", "a.png")
