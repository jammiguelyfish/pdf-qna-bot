from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from retrieval import build_hybrid_retriever, normalize_months, tokenize


def test_normalize_months_shortens_full_names_only():
    assert normalize_months("Where are we going on January 15?") == "where are we going on jan 15?"
    assert normalize_months("MARCH and Marching") == "mar and marching"  # whole words only


def test_tokenize_matches_pdf_and_question_spellings():
    assert "jan" in tokenize("Jan 15: Sagada") and "jan" in tokenize("January 15")
    assert tokenize("Day 3, Busan!") == ["day", "3", "busan"]


class _FakeDense(BaseRetriever):
    """Stands in for embeddings search: returns the wrong chunk first."""

    docs: list

    def _get_relevant_documents(self, query, *, run_manager=None):
        return self.docs


class _FakeStore:
    def __init__(self, docs):
        self._docs = docs

    def get(self, include=None):
        return {
            "documents": [d.page_content for d in self._docs],
            "metadatas": [d.metadata for d in self._docs],
        }

    def as_retriever(self, search_kwargs=None):
        # dense ranking puts the irrelevant chunks ahead of the right one
        return _FakeDense(docs=list(reversed(self._docs)))


def _store():
    return _FakeStore(
        [
            Document(page_content="Jan 15: Sagada to Baguio to Manila", metadata={"page": 0}),
            Document(page_content="Oct 20: East Coast Busan", metadata={"page": 1}),
            Document(page_content="Tokyo transit: get a Suica or PASMO card", metadata={"page": 2}),
            Document(page_content="Packing list and visa notes", metadata={"page": 3}),
        ]
    )


def test_hybrid_finds_a_date_written_differently_in_the_question():
    retriever = build_hybrid_retriever(_store(), k=2)
    pages = [d.metadata["page"] for d in retriever.invoke("Where are we going on January 15?")]
    assert 0 in pages


def test_hybrid_returns_at_most_k_documents():
    retriever = build_hybrid_retriever(_store(), k=3)
    assert len(retriever.invoke("Busan")) <= 3


def _docs(*texts):
    return [Document(page_content=t, metadata={"page": i}) for i, t in enumerate(texts)]


def test_fusion_scores_by_weighted_reciprocal_rank():
    from retrieval import RRF_C, FusionRetriever

    a = _FakeDense(docs=_docs("x", "y", "z"))
    b = _FakeDense(docs=_docs("z", "y"))
    fused = FusionRetriever(retrievers=[a, b], weights=[0.5, 0.5], k=3).invoke("q")
    # y: 0.5/(2+c) + 0.5/(2+c); z: 0.5/(3+c) + 0.5/(1+c); x: 0.5/(1+c)
    y = 1 / (2 + RRF_C)
    z = 0.5 / (3 + RRF_C) + 0.5 / (1 + RRF_C)
    assert z > y  # z wins by being first in b
    assert [d.page_content for d in fused] == ["z", "y", "x"]


def test_fusion_keeps_first_seen_order_on_ties_and_merges_duplicates():
    from retrieval import FusionRetriever

    a = _FakeDense(docs=_docs("p", "q"))
    b = _FakeDense(docs=_docs("q", "p"))
    fused = FusionRetriever(retrievers=[a, b], weights=[0.5, 0.5], k=4).invoke("anything")
    assert [d.page_content for d in fused] == ["p", "q"]  # equal scores: order of first appearance


def test_fusion_returns_at_most_k():
    from retrieval import FusionRetriever

    a = _FakeDense(docs=_docs("a", "b", "c", "d"))
    assert len(FusionRetriever(retrievers=[a], weights=[1.0], k=2).invoke("q")) == 2


def test_bm25_ranks_keyword_matches_first_and_handles_an_empty_index():
    from retrieval import BM25Retriever

    docs = _docs("Day 1: arrive in Seoul", "Day 5: Busan cable car", "Day 9: Jeju beach", "Packing list")
    top = BM25Retriever(docs=docs, k=2).invoke("Which cable car in Busan?")
    assert top[0].page_content == "Day 5: Busan cable car"
    assert len(top) == 2
    assert BM25Retriever(docs=[], k=2).invoke("Busan") == []
