"""BM25 index over normalised legal tokens."""

from math import log1p

from rank_bm25 import BM25Okapi

from App.modules.rag.domain.language.lexical import lexical_tokens
from App.modules.rag.domain.language.terminology import InsuranceTerminology
from App.modules.rag.domain.legal.documents import searchable_text
from App.modules.rag.infrastructure.config.settings import BM25_B, BM25_K1


class RetrievalBM25(BM25Okapi):
    @classmethod
    def from_chunks(cls, chunks: list[dict], terminology: InsuranceTerminology, *, k1: float = BM25_K1, b: float = BM25_B):
        def tokens(chunk: dict) -> list[str]:
            text = searchable_text(chunk)
            return lexical_tokens(text, terminology.direct_concepts(text), metadata=chunk.get("metadata")) or [""]

        return cls([tokens(chunk) for chunk in chunks], k1=k1, b=b)

    def _calc_idf(self, nd):
        # Positive BM25 IDF keeps common terms searchable even in small corpora.
        self.idf = {
            term: log1p((self.corpus_size - frequency + 0.5) / (frequency + 0.5))
            for term, frequency in nd.items()
        }
