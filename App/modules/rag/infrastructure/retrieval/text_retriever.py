"""Build the retrieval indexes and run the retrieval steps with LangGraph."""

from dataclasses import asdict

from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from App.modules.rag.application.options import RetrievalSettings
from App.modules.rag.application.ports import Cache
from App.modules.rag.application.services.retrieval import Candidate, HybridRetrieval, SearchState
from App.modules.rag.domain.fingerprint import fingerprint
from App.modules.rag.domain.language.terminology import InsuranceTerminology
from App.modules.rag.domain.legal.documents import embedding_passage_text
from App.modules.rag.infrastructure.config.settings import (
    CONTEXTUAL_HEADERS, LEGAL_MULTIPART_COVERAGE, LEGAL_PROVISION_RETRIEVAL, TOP_K, retrieval_settings,
)
from App.modules.rag.infrastructure.persistence.corpus import load_chunks
from App.modules.rag.infrastructure.retrieval.bm25 import RetrievalBM25
from App.modules.rag.infrastructure.retrieval.embeddings import embed, embedding_configuration, plan_passages
from App.modules.rag.infrastructure.retrieval.qdrant_index import QdrantIndex, qdrant_mode
from App.modules.rag.infrastructure.retrieval.reranker import configuration as rerank_configuration, rerank_documents
from App.modules.rag.infrastructure.telemetry.langchain import tracing_config
from App.modules.rag.infrastructure.telemetry.startup import startup_stage


class TracedPipeline:
    """Runs the compiled graph with the trace metadata of the current request."""

    def __init__(self, graph: CompiledStateGraph):
        self.graph = graph

    def invoke(self, state: dict, /) -> dict:
        return self.graph.invoke(state, config=tracing_config())


class TextRetriever(HybridRetrieval[QdrantIndex]):
    """Retrieval over the packaged corpus, with the steps run as a LangGraph pipeline."""

    default_limit = TOP_K
    provision_retrieval = LEGAL_PROVISION_RETRIEVAL or LEGAL_MULTIPART_COVERAGE
    multipart_coverage = LEGAL_MULTIPART_COVERAGE

    score_cache: Cache | None = None

    def __init__(self, settings: RetrievalSettings | None = None, *, terminology: InsuranceTerminology,
                 build_index: bool | None = None, score_cache: Cache | None = None):
        self.terminology = terminology
        self.score_cache = score_cache
        with startup_stage("retrieval_configuration"):
            self.settings = settings if settings is not None else retrieval_settings()
            qdrant_mode()  # reject wrong settings before the slow model load
        with startup_stage("corpus_discovery_parsing_and_chunking"):
            self.chunks = load_chunks()
        self.documents = getattr(self.chunks, "documents", [])
        with startup_stage("embedding_model"):
            configuration = embedding_configuration()
        with startup_stage("embedding_input_preparation", chunks=len(self.chunks)):
            texts = [embedding_passage_text(chunk, contextual=CONTEXTUAL_HEADERS) for chunk in self.chunks]
            passages = (plan_passages(self.chunks, texts, contextual=True) if CONTEXTUAL_HEADERS
                        else plan_passages(self.chunks, texts))
        self.vector_index = QdrantIndex(self.chunks, texts, embed, configuration=configuration, passages=passages,
                                        build=build_index)
        try:
            with startup_stage("bm25_and_graph"):
                self.bm25 = RetrievalBM25.from_chunks(self.chunks, terminology)
                self.graph = self._build_graph()
            # The name of the collection is derived from the texts and the embedding model. With the settings of the
            # search and of the reranker it names everything that decides what a question finds.
            self.version = fingerprint([self.vector_index.collection, asdict(self.settings), self.default_limit,
                                        self.provision_retrieval, self.multipart_coverage, rerank_configuration()])
        except Exception:
            self.close()
            raise

    def _build_graph(self) -> TracedPipeline:
        graph = StateGraph(SearchState)
        stages = {
            "preprocess": self._preprocess,
            "exact_lookup": self._exact_lookup,
            "bm25": self._bm25,
            "vector_search": self._vector_search,
            "rrf": self._fuse,
            "rerank": self._rerank,
            "select_context": self._select_context,
        }
        for name, node in stages.items():
            graph.add_node(name, RunnableLambda(node))
        graph.add_edge(START, "preprocess")
        graph.add_conditional_edges(
            "preprocess",
            lambda state: ["exact_lookup"] if state["articles"] else ["bm25", "vector_search"],
            ["exact_lookup", "bm25", "vector_search"],
        )
        graph.add_edge("exact_lookup", END)
        graph.add_edge(["bm25", "vector_search"], "rrf")
        graph.add_edge("rrf", "rerank")
        graph.add_edge("rerank", "select_context")
        graph.add_edge("select_context", END)
        return TracedPipeline(graph.compile())

    def embed(self, texts: list[str], kind: str):
        return embed(texts, kind=kind)

    def rerank(self, question: str, documents: list[Candidate]) -> list[Candidate]:
        return rerank_documents(question, documents, **({"cache": self.score_cache} if self.score_cache else {}))
