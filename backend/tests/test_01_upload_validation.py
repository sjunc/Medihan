"""1단계: 업로드 검증. 파일 이름이 아니라 실제 내용으로 판단하는지 확인한다."""

import io

import pymupdf
import pytest
from PIL import Image

from app.services.upload_validation import (
    MAX_PDF_PAGES,
    MAX_UPLOAD_BYTES,
    iter_pdf_page_files,
    validate_upload,
)


def image(fmt="PNG", size=(200, 100)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, format=fmt)
    return buffer.getvalue()


def pdf(pages=1):
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    return doc.tobytes()


def test_valid_image_and_pdf():
    assert validate_upload(image(), "a.png").kind == "image"
    info = validate_upload(pdf(3), "a.pdf")
    assert (info.kind, info.pages) == ("pdf", 3)


@pytest.mark.parametrize(
    "data, name, message",
    [
        (b"", "a.png", "빈 파일"),
        (b"x" * (MAX_UPLOAD_BYTES + 1), "a.png", "최대"),
        (b"hello", "a.txt", "지원"),
        (image("JPEG"), "a.png", "일치하지 않습니다"),
        (b"not a pdf", "a.pdf", "일치하지 않습니다"),
        (b"%PDF-1.4 broken", "a.pdf", "열 수 없는 PDF"),
        (b"notanimage", "a.png", "읽을 수 없습니다"),
    ],
)
def test_rejects_bad_files(data, name, message):
    with pytest.raises(ValueError, match=message):
        validate_upload(data, name)


def test_pdf_page_limit():
    with pytest.raises(ValueError, match="페이지"):
        validate_upload(pdf(MAX_PDF_PAGES + 1), "a.pdf")


def test_windows_path_filename_is_reduced_to_basename():
    assert validate_upload(image(), "C:\\Users\\me\\scan.PNG").filename == "scan.PNG"


def test_pdf_split_into_single_pages():
    pages = list(iter_pdf_page_files(pdf(3)))
    assert len(pages) == 3
    assert all(len(pymupdf.open(stream=p, filetype="pdf")) == 1 for p in pages)
