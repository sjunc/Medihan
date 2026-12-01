"""실제 PDF 문서(스캔본은 OCR) 기반 LangChain + ChromaDB 영속형 RAG 서비스."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pymupdf
from langchain_chroma import Chroma
from langchain_community.document_loaders import PyMuPDFLoader
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import rag_min_score
from app.services.ocr_masking import get_ocr_reader

BASE_DIR = Path(__file__).resolve().parents[2]
KNOWLEDGE_BASE_DIR = BASE_DIR / "knowledge_base"
CHROMA_DIR = KNOWLEDGE_BASE_DIR / "chroma_db"

OPENAI_COLLECTION = "medihan_kb_openai"
LOCAL_COLLECTION = "medihan_kb_local"
OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"
OCR_CACHE_DIR = KNOWLEDGE_BASE_DIR / "ocr_cache"
MIN_TEXT_CHARS = 20

logger = logging.getLogger(__name__)


def knowledge_pdf_files() -> List[Path]:
    return [p for p in sorted(KNOWLEDGE_BASE_DIR.iterdir()) if p.is_file() and p.suffix.lower() == ".pdf"]


class KoreanMedicalLocalEmbedding(Embeddings):
    """API 키 미설정 환경에서도 동작하는 로컬 한국어 의료 키워드+바이그램 임베딩."""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> List[float]:
        vec = [0.0] * self.dim
        clean = re.sub(r"[^0-9a-zA-Z가-힣\s]", " ", text.lower())
        features: List[str] = []
        for tok in clean.split():
            features.append(tok)
            features.extend(tok[i : i + 2] for i in range(len(tok) - 1))
        for feat in features:
            digest = hashlib.md5(feat.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            vec[idx] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._embed_one(text) for text in texts]

    def embed_query(self, text: str) -> List[float]:
        return self._embed_one(text)


def _infer_category(filename: str) -> str:
    filename = unicodedata.normalize("NFC", filename)  # macOS 파일명은 자모 분리(NFD)로 저장된다
    if "확진검사" in filename:
        return "정부정책"
    if "고혈압" in filename or "당뇨" in filename:
        return "질병정보"
    return "의학기준"


def _file_signature(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_size}:{int(stat.st_mtime)}"


def _ocr_page(page: Any) -> str:
    """텍스트 레이어가 없는 스캔 페이지를 EasyOCR로 읽는다."""
    pix = page.get_pixmap(matrix=pymupdf.Matrix(2.0, 2.0), colorspace=pymupdf.csRGB)
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return "\n".join(get_ocr_reader().readtext(image, detail=0, paragraph=True)).strip()


def _scanned_page_texts(file_path: Path, empty_pages: List[int]) -> Dict[int, str]:
    """스캔 페이지의 OCR 결과를 파일별 JSON 캐시에 쪽 단위로 저장해 재시작·중단 후에도 이어서 읽는다."""
    OCR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = OCR_CACHE_DIR / f"{file_path.stem}.json"
    signature = _file_signature(file_path)
    cache: Dict[str, Any] = {"signature": signature, "pages": {}}
    if cache_path.exists():
        saved = json.loads(cache_path.read_text(encoding="utf-8"))
        if saved.get("signature") == signature:
            cache = saved

    pages: Dict[str, str] = cache["pages"]
    todo = [n for n in empty_pages if str(n) not in pages]
    if todo:
        with pymupdf.open(str(file_path)) as doc:
            for done, page_no in enumerate(todo, 1):
                pages[str(page_no)] = _ocr_page(doc[page_no - 1])
                if done % 10 == 0 or done == len(todo):
                    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                    logger.info("OCR %s: %d/%d쪽", file_path.name, done, len(todo))
    return {int(n): text for n, text in pages.items()}


def load_knowledge_documents() -> List[Document]:
    """knowledge_base 디렉토리 내 모든 PDF를 쪽 단위 LangChain Document로 로드한다. 스캔본은 OCR로 읽는다."""
    KNOWLEDGE_BASE_DIR.mkdir(parents=True, exist_ok=True)
    docs: List[Document] = []

    for file_path in knowledge_pdf_files():
        try:
            pages = PyMuPDFLoader(str(file_path)).load()
        except Exception:
            logger.exception("PDF를 읽지 못했습니다: %s", file_path.name)
            continue

        texts = {int(page.metadata.get("page", 0)) + 1: page.page_content.strip() for page in pages}
        empty_pages = [n for n, text in texts.items() if len(text) < MIN_TEXT_CHARS]
        if empty_pages:
            texts.update(_scanned_page_texts(file_path, empty_pages))

        for page_no, text in sorted(texts.items()):
            if not text:
                continue
            docs.append(
                Document(
                    page_content=text,
                    metadata={
                        "source_file": file_path.name,
                        "page": page_no,
                        "title": f"{file_path.stem} (p.{page_no})",
                        "source": f"{file_path.name} (p.{page_no})",
                        "category": _infer_category(file_path.name),
                    },
                )
            )
    return docs


class ProductionMedicalRAG:
    """실제 파일 기반 LangChain TextSplitter + 영속형 Chroma(langchain-chroma) RAG 엔진."""

    def __init__(self) -> None:
        KNOWLEDGE_BASE_DIR.mkdir(parents=True, exist_ok=True)
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=700,
            chunk_overlap=120,
            separators=["\n## ", "\n### ", "\n\n", "\n", ". ", " "],
        )
        self._last_signature: str = ""
        self._active_mode: str = "local"
        self._openai_unavailable = False  # OpenAI 임베딩이 실패하면 키가 바뀔 때까지 로컬 임베딩을 쓴다
        self._failed_key = ""

    def _kb_signature(self) -> str:
        return "|".join(f"{p.name}:{_file_signature(p)}" for p in knowledge_pdf_files())

    def _local_store(self) -> Chroma:
        return Chroma(
            collection_name=LOCAL_COLLECTION,
            embedding_function=KoreanMedicalLocalEmbedding(),
            persist_directory=str(CHROMA_DIR),
        )

    def _get_store(self, api_key: str = "") -> Tuple[Chroma, bool]:
        clean_key = (api_key or os.getenv("OPENAI_API_KEY") or "").strip()
        if clean_key != self._failed_key:
            self._openai_unavailable = False
        if clean_key and not self._openai_unavailable:
            try:
                store = Chroma(
                    collection_name=OPENAI_COLLECTION,
                    embedding_function=OpenAIEmbeddings(model=OPENAI_EMBEDDING_MODEL, api_key=clean_key),
                    persist_directory=str(CHROMA_DIR),
                )
                self._active_mode = f"OpenAIEmbeddings ({OPENAI_EMBEDDING_MODEL})"
                return store, True
            except Exception:
                pass
        self._active_mode = "Local Hybrid Vector (ChromaDB)"
        return self._local_store(), False

    @staticmethod
    def _count(store: Chroma) -> int:
        return store._collection.count()

    def ensure_indexed(self, force: bool = False, api_key: str = "") -> int:
        sig = self._kb_signature()
        store, is_openai = self._get_store(api_key=api_key)
        count = self._count(store)

        if not force and count > 0 and sig == self._last_signature:
            return count

        # 파일 변경이 있거나 강제 재인덱싱 시 컬렉션 재생성
        chunks = self.splitter.split_documents(load_knowledge_documents())
        if count > 0:
            try:
                store.delete_collection()
                store, is_openai = self._get_store(api_key=api_key)
            except Exception:
                pass

        if chunks and self._count(store) == 0:
            ids = [f"chunk_{i}_{hashlib.md5(c.page_content.encode('utf-8')).hexdigest()[:8]}" for i, c in enumerate(chunks)]
            try:
                store.add_documents(chunks, ids=ids)
            except Exception:
                # OpenAI 임베딩 실패(예: 잘못된 키) 시 로컬 컬렉션으로 자동 폴백
                if is_openai:
                    self._openai_unavailable = True
                    self._failed_key = (api_key or os.getenv("OPENAI_API_KEY") or "").strip()
                    store = self._local_store()
                    if self._count(store) == 0:
                        store.add_documents(chunks, ids=ids)
                    self._active_mode = "Local Hybrid Vector (ChromaDB Fallback)"
                    self._last_signature = sig
                    return self._count(store)

        self._last_signature = sig
        return self._count(store)

    def search(
        self,
        query: str,
        category: Optional[Any] = None,
        top_k: int = 3,
        api_key: str = "",
    ) -> List[Dict[str, Any]]:
        self.ensure_indexed(force=False, api_key=api_key)
        store, is_openai = self._get_store(api_key=api_key)
        if self._count(store) == 0:
            return []

        if isinstance(category, (list, tuple)):
            where_filter = {"category": {"$in": list(category)}}
        else:
            where_filter = {"category": category} if category else None
        n_res = min(max(top_k * 2, 5), self._count(store))
        try:
            results = store.similarity_search_with_score(query, k=n_res, filter=where_filter)
        except Exception:
            if not is_openai:
                return []
            store = self._local_store()
            if self._count(store) == 0:
                self.ensure_indexed(force=True, api_key="")
            results = store.similarity_search_with_score(
                query, k=min(n_res, self._count(store)), filter=where_filter
            )

        q_tokens = [t for t in re.split(r"[^0-9a-zA-Z가-힣]+", query.lower()) if len(t) >= 2]
        scored: List[Dict[str, Any]] = []
        for doc, dist in results:
            meta = doc.metadata
            content_lower = f"{meta.get('title', '')} {doc.page_content}".lower()
            kw_hits = sum(1 for tok in q_tokens if tok in content_lower)
            score = kw_hits * 1.5 + max(0.0, 2.0 - float(dist))
            scored.append(
                {
                    "id": doc.id,
                    "category": meta.get("category", "의학기준"),
                    "title": meta.get("title", meta.get("source_file", "문서")),
                    "source": meta.get("source", meta.get("source_file", "")),
                    "source_file": meta.get("source_file", ""),
                    "page": meta.get("page", 1),
                    "content": doc.page_content,
                    "score": round(score, 3),
                }
            )

        threshold = rag_min_score()
        scored = [d for d in scored if d["score"] >= threshold]
        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:top_k]

    def get_status(self, api_key: str = "") -> Dict[str, Any]:
        chunk_count = self.ensure_indexed(force=False, api_key=api_key)
        files = [
            {"filename": p.name, "ext": p.suffix.lower(), "size_kb": round(p.stat().st_size / 1024, 1)}
            for p in knowledge_pdf_files()
        ]
        return {
            "knowledge_base_dir": str(KNOWLEDGE_BASE_DIR),
            "files": files,
            "file_count": len(files),
            "chunk_count": chunk_count,
            "embedding_mode": self._active_mode,
        }


RAG_SERVICE = ProductionMedicalRAG()
