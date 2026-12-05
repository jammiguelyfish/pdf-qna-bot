"""Hybrid (dense + BM25) retrieval for the PDF Q&A bot.

Dense embeddings alone miss exact terms ("Busan") and differently spelled dates
("January 15" in the question vs "Jan 15" in the PDF). Fusing them with a BM25
keyword retriever fixes both, without changing how documents are chunked.
"""
import re
from typing import Any, Callable

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from rank_bm25 import BM25Okapi

RRF_C = 60  # the usual reciprocal-rank-fusion constant

_MONTHS = (
    "january february march april may june july "
    "august september october november december"
).split()


def normalize_months(text: str) -> str:
    """Lowercase and shorten full month names ('January' -> 'jan')."""
    text = text.lower()
    for month in _MONTHS:
        text = re.sub("(?<![a-z])" + month + "(?![a-z])", month[:3], text)
    return text


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", normalize_months(text))


class BM25Retriever(BaseRetriever):
    """Keyword retriever: the ``k`` best BM25 (Okapi) matches for the query."""

    docs: list[Document]
    k: int = 4
    preprocess_func: Callable[[str], list[str]] = tokenize
    vectorizer: Any = None

    def model_post_init(self, __context) -> None:
        if self.docs:  # BM25Okapi cannot be built from an empty corpus
            self.vectorizer = BM25Okapi([self.preprocess_func(d.page_content) for d in self.docs])

    def _get_relevant_documents(self, query, *, run_manager=None):
        if not self.docs:
            return []
        return self.vectorizer.get_top_n(self.preprocess_func(query), self.docs, n=self.k)


class _MonthNormalizedRetriever(BaseRetriever):
    """Normalizes month names in the query before delegating to ``base``."""

    base: BaseRetriever

    def _get_relevant_documents(self, query, *, run_manager=None):
        return self.base.invoke(normalize_months(query))


class FusionRetriever(BaseRetriever):
    """Weighted reciprocal rank fusion of several retrievers, best ``k`` kept.

    A chunk scores ``weight / (rank + 60)`` in every list it appears in; chunks
    are identified by their text. Ties keep the order in which the chunks were
    first seen, so results are repeatable.
    """

    retrievers: list[BaseRetriever]
    weights: list[float]
    k: int

    def _get_relevant_documents(self, query, *, run_manager=None):
        scores: dict[str, float] = {}
        first: dict[str, Document] = {}
        for retriever, weight in zip(self.retrievers, self.weights, strict=True):
            for rank, doc in enumerate(retriever.invoke(query), start=1):
                first.setdefault(doc.page_content, doc)
                scores[doc.page_content] = scores.get(doc.page_content, 0.0) + weight / (rank + RRF_C)
        ranked = sorted(first, key=lambda text: scores[text], reverse=True)  # stable
        return [first[text] for text in ranked[: self.k]]


def build_bm25_retriever(vectorstore, k: int = 4, where=None) -> BM25Retriever:
    """Keyword-only retriever over the chunks stored in ``vectorstore``.

    ``where`` is an optional Chroma metadata filter; it limits which chunks the
    keyword index is built from, just as it limits the dense search.
    """
    kwargs = {"where": where} if where else {}
    data = vectorstore.get(include=["documents", "metadatas"], **kwargs)
    docs = [
        Document(page_content=text, metadata=meta)
        for text, meta in zip(data["documents"], data["metadatas"])
    ]
    return BM25Retriever(docs=docs, k=k)


def build_hybrid_retriever(vectorstore, k: int = 4, candidates: int = 10, where=None) -> BaseRetriever:
    """Fuse dense and BM25 rankings (reciprocal rank fusion), return the top ``k``.

    Each retriever contributes ``candidates`` chunks so that a chunk ranked 5th
    by one of them can still win after fusion. ``where`` restricts both
    retrievers to the same subset of chunks.
    """
    bm25 = build_bm25_retriever(vectorstore, k=candidates, where=where)
    search_kwargs = {"k": candidates}
    if where:
        search_kwargs["filter"] = where
    dense = _MonthNormalizedRetriever(
        base=vectorstore.as_retriever(search_kwargs=search_kwargs)
    )
    return FusionRetriever(retrievers=[bm25, dense], weights=[0.5, 0.5], k=k)
