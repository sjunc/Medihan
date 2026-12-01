"""테스트 공통 설정. 외부 서비스(OpenAI·DuckDuckGo·KDCA)와 무거운 OCR 엔진은 가짜로 바꿔 빠르고 결정적으로 돌린다."""

import os
import sys
from pathlib import Path

import pytest
from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")


class FakeOCR:
    """EasyOCR readtext를 흉내 낸다. (bbox, text, conf) 목록을 그대로 돌려준다."""

    def __init__(self, boxes):
        self.boxes = boxes

    def readtext(self, image, detail=1, paragraph=False):
        if detail == 0:
            return [text for _, text, _ in self.boxes]
        return self.boxes


def box(x, y, text, w=None, h=20, conf=0.95):
    """(x, y)에서 시작하는 OCR 박스를 만든다. 폭은 글자 수에 비례한다."""
    w = w or max(len(text), 1) * 14
    return ([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], text, conf)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """개발자의 .env(실제 API 키 등)와 무관하게 같은 결과가 나오도록, 모든 테스트를 '키 없음' 상태에서 시작한다.
    app.main을 import하면 load_dotenv가 .env를 환경변수에 올리므로 매 테스트마다 다시 지운다."""
    for name in ("OPENAI_API_KEY", "KDCA_API_KEY", "KDCA_AI_CONTEXT_ENABLED", "KDCA_AUTO_SEARCH_ENABLED", "MEDIHAN_ALLOW_RUNTIME_API_KEY", "MEDIHAN_ALLOW_RAG_REINDEX"):
        monkeypatch.delenv(name, raising=False)
    import sys

    main = sys.modules.get("app.main")
    if main is not None:
        main.RUNTIME_CONFIG["openai_api_key"] = ""


@pytest.fixture
def png_bytes():
    """OCR을 가짜로 쓰는 테스트에 넣을 빈 이미지."""
    import io

    from PIL import Image

    def make(width=900, height=700):
        buffer = io.BytesIO()
        Image.new("RGB", (width, height), "white").save(buffer, format="PNG")
        return buffer.getvalue()

    return make


@pytest.fixture
def fake_ocr(monkeypatch):
    """원하는 OCR 결과를 주입한다: fake_ocr([box(...), ...])"""
    import app.services.ocr_masking as om

    def install(boxes):
        monkeypatch.setattr(om, "get_ocr_reader", lambda: FakeOCR(boxes))

    return install


@pytest.fixture
def no_network(monkeypatch):
    """웹 검색·KDCA 호출을 막는다. 호출되면 실패하도록 해 의도치 않은 외부 통신을 잡는다."""
    import app.services.kdca_rag as kr
    import app.services.web_search as ws

    def blocked(*args, **kwargs):
        raise AssertionError("테스트 중 외부 통신이 발생했습니다")

    monkeypatch.setattr(ws, "DDGS", blocked)
    monkeypatch.setattr(kr, "fetch_kdca_content", blocked)


@pytest.fixture
def client(monkeypatch):
    """OpenAI 키 없이 FastAPI 앱을 띄운다 (RAG는 로컬 임베딩으로 동작)."""
    from fastapi.testclient import TestClient

    import app.main as main  # noqa: F401 (import 시 .env가 로드되므로 환경 정리를 다시 한다)

    for name in ("OPENAI_API_KEY", "KDCA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    main.RUNTIME_CONFIG["openai_api_key"] = ""
    return TestClient(main.app)


# ---- 라이브 테스트(`pytest -m live`) 공통 ----

ENV = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
ASSETS = Path(__file__).resolve().parent / "live_assets"


def key(name):
    return (ENV.get(name) or "").strip()


def require(name):
    """키가 없으면 실패가 아니라 건너뛴다."""
    if not key(name):
        pytest.skip(f".env에 {name}이 없습니다")
    return key(name)


@pytest.fixture
def real_keys(monkeypatch):
    """테스트 동안만 실제 키를 환경에 올린다 (autouse 초기화 이후에 적용)."""
    for name in ("OPENAI_API_KEY", "KDCA_API_KEY"):
        if key(name):
            monkeypatch.setenv(name, key(name))
    main = sys.modules.get("app.main")
    if main is not None and key("OPENAI_API_KEY"):
        main.RUNTIME_CONFIG["openai_api_key"] = key("OPENAI_API_KEY")


@pytest.fixture(scope="session")
def real_image():
    path = ASSETS / "real_checkup.png"
    if not path.exists():
        pytest.skip("live_assets/real_checkup.png 가 없습니다")
    return path.read_bytes()
