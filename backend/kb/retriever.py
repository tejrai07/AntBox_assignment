"""Policy retrieval interface and BM25 implementation (Phase 2 Hybrid-ready)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pydantic import BaseModel
from rank_bm25 import BM25Okapi

from backend.config import KB_MIN_RELEVANCE_SCORE
from backend.kb.chunker import PolicyChunk, load_all_policy_chunks


_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "how", "i", "if", "in", "is", "it", "may", "my", "of",
    "on", "or", "our", "should", "that", "the", "their", "this", "to", "what",
    "when", "where", "which", "who", "will", "with", "you", "your", "about",
    "please", "tell", "me", "policy", "rule", "rules",
}

_TOKEN_RE = re.compile(r"[a-z0-9_§]+")


def tokenize(text: str) -> list[str]:
    """Normalize and tokenize text for BM25 keyword retrieval."""
    tokens = _TOKEN_RE.findall(text.lower())
    filtered = [t for t in tokens if t not in _STOPWORDS and len(t) > 1]
    return filtered or tokens


class RetrievedChunk(BaseModel):
    """A single retrieved policy section paired with its relevance score."""

    chunk_id: str
    doc_id: str
    doc_title: str
    section_id: str
    section_title: str
    citation: str
    effective_date: str
    text: str
    score: float


class RetrievalResult(BaseModel):
    """Structured output returned by any BaseRetriever implementation."""

    query: str
    chunks: list[RetrievedChunk]
    top_score: float
    below_threshold: bool
    threshold_used: float


class BaseRetriever(ABC):
    """Abstract retriever interface enabling drop-in Phase 2 Hybrid + RRF swaps."""

    @abstractmethod
    def search(self, query: str, top_k: int = 5) -> RetrievalResult:
        """Retrieve top-k relevant policy sections for a query."""
        raise NotImplementedError


class BM25Retriever(BaseRetriever):
    """Section-level BM25 keyword retriever with relevance threshold calibration."""

    def __init__(
        self,
        chunks: list[PolicyChunk] | None = None,
        min_relevance_score: float = KB_MIN_RELEVANCE_SCORE,
    ) -> None:
        self.chunks = chunks if chunks is not None else load_all_policy_chunks()
        self.min_relevance_score = min_relevance_score
        self._corpus_tokens = [
            tokenize(f"{c.doc_title} {c.section_id} {c.section_title} {c.effective_date} {c.text}")
            for c in self.chunks
        ]
        self._bm25 = BM25Okapi(self._corpus_tokens) if self._corpus_tokens else None

    def search(self, query: str, top_k: int = 5) -> RetrievalResult:
        if not self.chunks or self._bm25 is None:
            return RetrievalResult(
                query=query,
                chunks=[],
                top_score=0.0,
                below_threshold=True,
                threshold_used=self.min_relevance_score,
            )

        q_tokens = tokenize(query)
        scores = self._bm25.get_scores(q_tokens)

        ranked_indices = sorted(
            range(len(self.chunks)),
            key=lambda idx: float(scores[idx]),
            reverse=True,
        )[:top_k]

        retrieved: list[RetrievedChunk] = []
        for idx in ranked_indices:
            score = round(float(scores[idx]), 4)
            if score <= 0.0:
                continue
            chunk = self.chunks[idx]
            retrieved.append(
                RetrievedChunk(
                    chunk_id=chunk.chunk_id,
                    doc_id=chunk.doc_id,
                    doc_title=chunk.doc_title,
                    section_id=chunk.section_id,
                    section_title=chunk.section_title,
                    citation=chunk.citation,
                    effective_date=chunk.effective_date,
                    text=chunk.text,
                    score=score,
                )
            )

        top_score = retrieved[0].score if retrieved else 0.0
        below_threshold = top_score < self.min_relevance_score

        return RetrievalResult(
            query=query,
            chunks=retrieved,
            top_score=top_score,
            below_threshold=below_threshold,
            threshold_used=self.min_relevance_score,
        )


_DEFAULT_RETRIEVER: BM25Retriever | None = None


def get_retriever() -> BaseRetriever:
    """Return a cached singleton retriever instance."""
    global _DEFAULT_RETRIEVER
    if _DEFAULT_RETRIEVER is None:
        _DEFAULT_RETRIEVER = BM25Retriever()
    return _DEFAULT_RETRIEVER


def search_policy(query: str, top_k: int = 5) -> RetrievalResult:
    """Execute policy retrieval via the active BaseRetriever implementation."""
    return get_retriever().search(query=query, top_k=top_k)
