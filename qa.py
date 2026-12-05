"""
PDF Question Answering Script
Loads Chroma vector store, retrieves relevant chunks, and answers questions using Mistral via Ollama.
"""

import os

from langchain_ollama import OllamaLLM as Ollama

from retrieval import build_hybrid_retriever
from store import open_store

# Configuration
CHROMA_DIR = "./chroma_db"
LLM_MODEL = os.environ.get("LLM_MODEL", "mistral")
TOP_K = 4


# Strict RAG prompt to prevent hallucinations
PROMPT_TEMPLATE = """You are a helpful assistant that answers questions strictly based on the provided context.

Context from documents:
{context}

User Question: {question}

Instructions:
- Answer ONLY using information from the context above
- Do NOT use any external knowledge
- If the answer is not in the context, respond with exactly: "I don't know based on the provided document."
- Be concise and direct

Answer:"""


def load_vectorstore():
    """Open the persisted Chroma store (embeddings must match ingestion)."""
    return open_store(CHROMA_DIR)


class AnswerChain:
    """Retrieve the best chunks, put them all in the prompt, ask the model.

    ``invoke({"query": q})`` returns ``{"query", "result", "source_documents"}``,
    the same shape LangChain's RetrievalQA ("stuff" chain type) returned.
    """

    def __init__(self, llm, retriever, template=PROMPT_TEMPLATE):
        self.llm, self.retriever, self.template = llm, retriever, template

    def invoke(self, inputs, config=None):
        question = inputs["query"]
        docs = self.retriever.invoke(question, config)
        context = "\n\n".join(doc.page_content for doc in docs)
        answer = self.llm.invoke(self.template.format(context=context, question=question), config)
        if not isinstance(answer, str):  # a chat model returns a message
            answer = answer.content
        return {"query": question, "result": answer, "source_documents": docs}


def build_chain(llm, retriever):
    """The chain the bot answers with."""
    return AnswerChain(llm, retriever)


def main():
    """
    Main Q&A pipeline:
    1. Load Chroma vector database
    2. Accept user question
    3. Retrieve relevant chunks
    4. Generate answer using Mistral
    5. Display answer with sources
    """
    
    # Check if Chroma database exists
    if not os.path.exists(CHROMA_DIR):
        print(f"Error: Vector database not found at '{CHROMA_DIR}'.")
        print("Please run ingest.py first to process PDFs.")
        return
    
    print("Loading vector database...")
    
    vectorstore = load_vectorstore()
    
    print("Vector database loaded")
    
    # Initialize Ollama with Mistral
    print(f"Connecting to Ollama ({LLM_MODEL})...")
    llm = Ollama(
        model=LLM_MODEL,
        temperature=0
    )
    
    print("LLM ready")
    
    # Create retrieval QA chain
    qa_chain = build_chain(llm, build_hybrid_retriever(vectorstore, TOP_K))

    print("\n" + "="*60)
    print("PDF Q&A Bot Ready! (Type 'exit' or 'quit' to stop)")
    print("="*60 + "\n")
    
    # Interactive Q&A loop
    while True:
        # Get user question
        question = input("Your Question: ").strip()
        
        # Check for exit commands
        if question.lower() in ['exit', 'quit', 'q']:
            print("\nGoodbye!")
            break
        
        # Skip empty questions
        if not question:
            continue
        
        print("\n🔍 Searching documents and generating answer...\n")
        
        # Get answer from RAG chain
        result = qa_chain.invoke({"query": question})
        
        # Display answer
        print("Answer:")
        print("-" * 60)
        print(result['result'])
        print("-" * 60)
        
        # Display source documents
        print("\nSources:")
        source_docs = result['source_documents']
        
        if source_docs:
            for i, doc in enumerate(source_docs, 1):
                # Extract metadata
                source = doc.metadata.get('source', 'Unknown')
                page = doc.metadata.get('page', 'N/A')
                if isinstance(page, int):
                    page += 1  # PyPDF page numbers are 0-indexed
                
                # Clean up source path (show just filename)
                source_name = os.path.basename(source)
                
                print(f"  [{i}] {source_name} (Page {page})")
        else:
            print("  No sources found")
        
        print("\n" + "="*60 + "\n")


if __name__ == "__main__":
    main()
