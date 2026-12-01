"""프리미엄 다중 포맷(Word .docx / PDF .pdf / 요약 카드 Image .png) 보고서 생성기."""

from __future__ import annotations

import logging
import textwrap
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.config import first_existing_font, korean_font_candidates
from app.services.report_writer import ReportContent, write_report

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parents[2]
REPORTS_DIR = BASE_DIR / "generated_reports"


def _register_pdf_font() -> str:
    """ReportLab이 실제로 열 수 있는 한글 폰트를 등록한다. 일부 시스템 폰트(AppleSDGothicNeo.ttc 등)는 열 수 없어 다음 후보로 넘어간다."""
    font_name = "MedihanGothic"
    if font_name in pdfmetrics.getRegisteredFontNames():
        return font_name

    for font_path in korean_font_candidates():
        if not Path(font_path).exists():
            continue
        try:
            pdfmetrics.registerFont(TTFont(font_name, font_path))
            return font_name
        except Exception:
            continue
    logger.warning("PDF용 한글 폰트를 찾지 못해 기본 폰트를 사용합니다. MEDIHAN_FONT_PATH에 TTF 폰트를 지정하세요.")
    return "Helvetica"


def _load_pil_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = first_existing_font()
    if font_path:
        try:
            return ImageFont.truetype(font_path, size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _evaluation_rows(evaluations: List[Dict[str, Any]]) -> List[List[str]]:
    return [
        [
            str(ev.get("item", "")),
            f"{ev.get('value', '')} {ev.get('unit', '')}".strip(),
            str(ev.get("reference", "")),
            str(ev.get("status", "")),
            str(ev.get("department", "-")),
        ]
        for ev in evaluations
    ]


def _fallback_content(payload: Dict[str, Any]) -> ReportContent:
    """LLM을 쓸 수 없을 때 대화 답변과 조회된 판정으로 만든 기본 내용이다."""
    lines = [ln.replace("**", "").lstrip("#- ").strip() for ln in str(payload.get("summary_text", "")).splitlines()]
    return ReportContent(
        document_type="의료 서류",
        headline="AI 보고서 작성을 사용할 수 없어 대화 내용과 판정 결과를 그대로 정리했습니다.",
        summary=[ln for ln in lines if ln][:12],
    )


def _hospital_lines(hospitals: List[Dict[str, Any]]) -> List[str]:
    return [
        f"[{h.get('department', '')}] {h.get('title') or h.get('name', '')}"
        + (f" - {h['url']}" if h.get("url") else "")
        for h in hospitals
    ]


def generate_word_report(payload: Dict[str, Any], content: ReportContent, out_path: Path) -> Path:
    """Word(.docx) 보고서를 만든다."""
    doc = Document()
    normal = doc.styles["Normal"]
    font_path = first_existing_font()
    if font_path:
        normal.font.name = Path(font_path).stem
    normal.font.size = Pt(10.5)

    title = doc.add_heading("메디한(Medihan) 의료 서류 해설 리포트", level=0)
    for run in title.runs:
        run.font.color.rgb = RGBColor(15, 76, 129)
    meta = doc.add_paragraph()
    meta.add_run(f"{content.document_type} | 생성 일시: {datetime.now():%Y-%m-%d %H:%M}\n").bold = True
    meta.add_run("개인정보는 가려진 상태로 작성되었습니다.")

    doc.add_heading("한눈에 보기", level=1)
    doc.add_paragraph(content.headline).runs[0].bold = True
    for line in content.summary:
        doc.add_paragraph(line, style="List Bullet")

    evaluations = payload.get("evaluations") or []
    if evaluations:
        doc.add_heading("검진 수치 판정", level=1)
        table = doc.add_table(rows=1, cols=5)
        table.style = "Table Grid"
        for cell, head in zip(table.rows[0].cells, ["검사항목", "측정 수치", "참고치", "판정", "권고 진료과"]):
            cell.text = head
            cell.paragraphs[0].runs[0].bold = True
        for row in _evaluation_rows(evaluations):
            for cell, value in zip(table.add_row().cells, row):
                cell.text = value

    if content.key_findings:
        doc.add_heading("주요 결과 해설", level=1)
        for f in content.key_findings:
            para = doc.add_paragraph(style="List Bullet")
            para.add_run(f"{f.item} {f.value} {('· ' + f.status) if f.status else ''}".strip()).bold = True
            doc.add_paragraph(f.explanation)

    if content.terms:
        doc.add_heading("병명·약 설명", level=1)
        for t in content.terms:
            para = doc.add_paragraph(style="List Bullet")
            para.add_run(f"[{t.kind}] {t.term}: ").bold = True
            para.add_run(t.meaning)

    if content.qa_highlights:
        doc.add_heading("질문과 답변 정리", level=1)
        for line in content.qa_highlights:
            doc.add_paragraph(line, style="List Bullet")

    for heading, items in (("앞으로 할 일", content.next_steps), ("진료 때 물어볼 질문", content.questions_for_doctor)):
        if items:
            doc.add_heading(heading, level=1)
            for line in items:
                doc.add_paragraph(line, style="List Bullet")

    sources = payload.get("rag_sources") or []
    if sources:
        doc.add_heading("참고 근거 자료", level=1)
        for src in sources:
            para = doc.add_paragraph(style="List Bullet")
            para.add_run(f"{src.get('title', '')} ").bold = True
            para.add_run(f"({src.get('source', '')})")

    hospitals = payload.get("hospitals") or []
    if hospitals:
        doc.add_heading("병원 관련 인터넷 검색 결과", level=1)
        doc.add_paragraph("인터넷 검색 결과이며 의료기관의 진료 가능 여부를 보증하지 않습니다.")
        for line in _hospital_lines(hospitals):
            doc.add_paragraph(line, style="List Bullet")

    doc.add_paragraph("\n※ 본 보고서는 이해를 돕기 위한 참고 자료이며 원본 서류와 담당 의사의 설명이 우선입니다.").runs[0].italic = True
    doc.save(str(out_path))
    return out_path


def _pdf_styles(font_name: str) -> Dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()["Normal"]

    def style(name: str, **kw: Any) -> ParagraphStyle:
        return ParagraphStyle(name, parent=base, fontName=font_name, textColor=colors.HexColor(kw.pop("color", "#1E293B")), **kw)

    return {
        "title": style("MedihanTitle", fontSize=18, leading=24, color="#0F4C81", spaceAfter=6),
        "h2": style("MedihanH2", fontSize=13, leading=18, color="#0F4C81", spaceBefore=12, spaceAfter=6),
        "lead": style("MedihanLead", fontSize=11, leading=17, spaceAfter=6),
        "body": style("MedihanBody", fontSize=9.5, leading=14.5, spaceAfter=4),
        "cell": style("MedihanCell", fontSize=8.5, leading=11.5),
    }


def generate_pdf_report(payload: Dict[str, Any], content: ReportContent, out_path: Path) -> Path:
    """PDF(.pdf) 보고서를 만든다."""
    st = _pdf_styles(_register_pdf_font())
    doc = SimpleDocTemplate(str(out_path), pagesize=A4, rightMargin=40, leftMargin=40, topMargin=44, bottomMargin=40)

    def para(text: str, style: str = "body", bullet: bool = False) -> Paragraph:
        return Paragraph(("• " if bullet else "") + escape(text), st[style])

    story: List[Any] = [
        para("메디한(Medihan) 의료 서류 해설 리포트", "title"),
        para(f"{content.document_type} | 생성 일시: {datetime.now():%Y-%m-%d %H:%M} | 개인정보는 가려진 상태입니다."),
        Spacer(1, 6),
        para("한눈에 보기", "h2"),
        para(content.headline, "lead"),
        *[para(line, bullet=True) for line in content.summary],
    ]

    evaluations = payload.get("evaluations") or []
    if evaluations:
        story.append(para("검진 수치 판정", "h2"))
        rows = [["검사항목", "측정값", "참고치", "판정", "권고 진료과"]] + _evaluation_rows(evaluations)
        table = Table([[Paragraph(escape(c), st["cell"]) for c in row] for row in rows], colWidths=[125, 95, 115, 80, 95])
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8F0F8")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(table)

    if content.key_findings:
        story.append(para("주요 결과 해설", "h2"))
        for f in content.key_findings:
            story.append(para(f"{f.item} {f.value} {('· ' + f.status) if f.status else ''}".strip(), bullet=True))
            story.append(para(f.explanation))

    if content.terms:
        story.append(para("병명·약 설명", "h2"))
        story += [para(f"[{t.kind}] {t.term}: {t.meaning}", bullet=True) for t in content.terms]

    for heading, items in (
        ("질문과 답변 정리", content.qa_highlights),
        ("앞으로 할 일", content.next_steps),
        ("진료 때 물어볼 질문", content.questions_for_doctor),
    ):
        if items:
            story.append(para(heading, "h2"))
            story += [para(line, bullet=True) for line in items]

    sources = payload.get("rag_sources") or []
    if sources:
        story.append(para("참고 근거 자료", "h2"))
        story += [para(f"{s.get('title', '')} ({s.get('source', '')})", bullet=True) for s in sources]

    hospitals = payload.get("hospitals") or []
    if hospitals:
        story.append(para("병원 관련 인터넷 검색 결과", "h2"))
        story.append(para("인터넷 검색 결과이며 의료기관의 진료 가능 여부를 보증하지 않습니다."))
        story += [para(line, bullet=True) for line in _hospital_lines(hospitals)]

    story.append(Spacer(1, 10))
    story.append(para("※ 본 보고서는 이해를 돕기 위한 참고 자료이며 원본 서류와 담당 의사의 설명이 우선입니다."))
    doc.build(story)
    return out_path


_STATUS_COLORS = {
    "high": ((254, 226, 226), (185, 28, 28)),
    "warning": ((254, 243, 199), (180, 83, 9)),
    "normal": ((220, 252, 231), (22, 101, 52)),
}


def generate_image_card_report(payload: Dict[str, Any], content: ReportContent, out_path: Path) -> Path:
    """가족 공유용 요약 카드 이미지(.png)를 만든다."""
    width, height = 1080, 1700
    img = Image.new("RGB", (width, height), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title, f_sub, f_h2, f_body, f_small = (_load_pil_font(n) for n in (38, 22, 26, 22, 19))

    draw.rectangle([(0, 0), (width, 165)], fill=(15, 76, 129))
    draw.text((54, 38), "메디한(Medihan) 서류 해설 한눈에 보기", fill=(255, 255, 255), font=f_title)
    draw.text((54, 96), f"{content.document_type} | {datetime.now():%Y-%m-%d %H:%M}", fill=(186, 230, 253), font=f_sub)

    def block(y: int, heading: str, lines: List[str], limit: int, per_line: int = 40) -> int:
        draw.text((54, y), heading, fill=(15, 76, 129), font=f_h2)
        y += 44
        shown = 0
        for line in lines:
            for wrapped in textwrap.wrap(line, width=per_line) or [""]:
                if shown >= limit:
                    return y
                draw.text((78, y), wrapped, fill=(30, 41, 59), font=f_small)
                y += 30
                shown += 1
            y += 6
        return y

    y = block(195, "핵심 요약", [content.headline, *content.summary], limit=9)
    y += 14

    evaluations = (payload.get("evaluations") or [])[:6]
    if evaluations:
        draw.text((54, y), "검진 수치", fill=(15, 76, 129), font=f_h2)
        y += 44
        for ev in evaluations:
            bg, fg = _STATUS_COLORS.get(str(ev.get("severity")), _STATUS_COLORS["normal"])
            draw.rounded_rectangle([(54, y), (width - 54, y + 66)], radius=14, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
            draw.text((80, y + 20), str(ev.get("item", "")), fill=(15, 23, 42), font=f_body)
            draw.text((440, y + 20), f"{ev.get('value', '')} {ev.get('unit', '')}".strip(), fill=(30, 41, 59), font=f_body)
            draw.rounded_rectangle([(740, y + 12), (1000, y + 54)], radius=12, fill=bg)
            draw.text((762, y + 22), str(ev.get("status", ""))[:12], fill=fg, font=f_small)
            y += 78
        y += 10

    terms = [f"[{t.kind}] {t.term}: {t.meaning}" for t in content.terms[:4]]
    if terms:
        y = block(y, "병명·약", terms, limit=6)
        y += 10
    follow = content.next_steps[:3] or content.questions_for_doctor[:3]
    if follow:
        y = block(y, "앞으로 할 일", follow, limit=5)

    height = y + 130
    img = img.crop((0, 0, width, height))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(0, height - 84), (width, height)], fill=(226, 232, 240))
    draw.text((54, height - 54), "메디한(Medihan) | 참고용 해설 · 원본 서류와 담당 의사의 설명이 우선입니다", fill=(71, 85, 105), font=f_small)
    img.save(out_path, format="PNG")
    return out_path


def generate_reports_bundle(
    payload: Dict[str, Any], formats: List[str] | None = None, api_key: str = ""
) -> Dict[str, Dict[str, str]]:
    """LLM이 보고서 내용을 작성한 뒤 형식별로 렌더링한다. 파일명은 고유하고 다운로드 URL은 만료된다."""
    from uuid import uuid4

    from app.services.download_links import cleanup_report_files, sign_download_url

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    cleanup_report_files(REPORTS_DIR)
    target_formats = formats if formats is not None else ["docx", "pdf", "png"]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]

    content = write_report(payload, api_key=api_key) or _fallback_content(payload)
    results: Dict[str, Dict[str, str]] = {}
    if "docx" in target_formats:
        name = f"medihan_report_{stamp}.docx"
        generate_word_report(payload, content, REPORTS_DIR / name)
        results["docx"] = {
            "filename": name,
            "label": "Word 보고서 (.docx)",
            "url": sign_download_url(name),
        }

    if "pdf" in target_formats:
        name = f"medihan_report_{stamp}.pdf"
        generate_pdf_report(payload, content, REPORTS_DIR / name)
        results["pdf"] = {
            "filename": name,
            "label": "PDF 결과지 (.pdf)",
            "url": sign_download_url(name),
        }

    if "png" in target_formats:
        name = f"medihan_report_{stamp}.png"
        generate_image_card_report(payload, content, REPORTS_DIR / name)
        results["png"] = {
            "filename": name,
            "label": "요약 카드 이미지 (.png)",
            "url": sign_download_url(name),
        }

    return results