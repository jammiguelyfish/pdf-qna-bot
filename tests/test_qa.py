from langchain_core.documents import Document
from langchain_core.language_models.fake import FakeListLLM
from langchain_core.retrievers import BaseRetriever

from qa import PROMPT_TEMPLATE, build_chain


class _Fixed(BaseRetriever):
    docs: list

    def _get_relevant_documents(self, query, *, run_manager=None):
        return self.docs


class _RecordingLLM(FakeListLLM):
    prompts: list = []

    def _call(self, prompt, *args, **kwargs):
        self.prompts.append(prompt)
        return super()._call(prompt, *args, **kwargs)


def test_chain_puts_every_chunk_in_the_prompt_and_returns_sources():
    docs = [
        Document(page_content="Jan 15: Sagada", metadata={"page": 0}),
        Document(page_content="Jan 16: Baguio", metadata={"page": 1}),
    ]
    llm = _RecordingLLM(responses=["Sagada"], prompts=[])
    out = build_chain(llm, _Fixed(docs=docs)).invoke({"query": "Where on January 15?"})

    assert out == {"query": "Where on January 15?", "result": "Sagada", "source_documents": docs}
    assert llm.prompts == [
        PROMPT_TEMPLATE.format(context="Jan 15: Sagada\n\nJan 16: Baguio", question="Where on January 15?")
    ]


def test_chain_does_not_treat_braces_in_documents_as_template_fields():
    docs = [Document(page_content="Budget: {total} = 500", metadata={})]
    llm = _RecordingLLM(responses=["ok"], prompts=[])
    build_chain(llm, _Fixed(docs=docs)).invoke({"query": "What is {x}?"})
    assert "Budget: {total} = 500" in llm.prompts[0] and "What is {x}?" in llm.prompts[0]
