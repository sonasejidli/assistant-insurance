"""Pack evidence, earlier questions and the question into a bounded prompt."""

from html import escape
import json

from App.modules.rag.application.capture import current, record
from App.modules.rag.application.tracing import stage_timing
from App.modules.rag.domain.legal.passages import distinct_evidence, passage_id, source_attributes


MESSAGE_OVERHEAD = 128


@stage_timing("generator_context_packing", capture_only=True)
def evidence_message(question: str, instructions: str, hits: list[dict], history: list[str], *,
                     context_window: int, max_output_tokens: int,
                     subquestions: dict[str, str] | None = None,
                     source_parts: list[set[str]] | None = None,
                     source_items: list[dict] | None = None) -> tuple[str, set[int]]:
    question = escape(question, quote=False)

    def render(sources: str, prior: str) -> str:
        parts = f"\n<requested_parts>{escape(json.dumps(subquestions, ensure_ascii=False))}</requested_parts>" if subquestions else ""
        return f"<context>\n{sources}\n</context>\n\n<previous_questions>\n{prior}\n</previous_questions>{parts}\n\nQuestion: {question}"

    # UTF-8 bytes provide a conservative budget for byte-based tokenizers across supported languages.
    remaining = (context_window - max_output_tokens - MESSAGE_OVERHEAD
                 - len(instructions.encode("utf-8")) - len(render("", "").encode("utf-8")))
    sources = []
    included = set()
    for index, hit in distinct_evidence(hits):
        attributes = source_attributes(hit, index)
        if source_parts and source_parts[index]:
            attributes["candidate_for"] = " ".join(sorted(source_parts[index]))
        text = hit["text"]
        if source_items:
            item = source_items[index]
            text = item["original_text"]
            attributes.pop("references", None)
            verified_targets = [ref["referenced_article_id"] for ref in item["cross_references"]
                                if ref["resolution_status"] == "verified" and ref["referenced_article_id"]]
            if verified_targets:
                attributes["references"] = ", ".join(dict.fromkeys(verified_targets))
            for field in ("document_id", "effective_date", "valid_until", "amendment_date", "declared_validity", "legal_hierarchy",
                          "authority_role", "authority_temporal_status"):
                if item.get(field):
                    attributes[field] = item[field]
        opening = " ".join(f'{name}="{escape(str(value), quote=True)}"' for name, value in attributes.items())
        source = f"<source {opening}>{escape(text, quote=False)}</source>"
        cost = len(source.encode("utf-8")) + (2 if sources else 0)
        if cost <= remaining:
            sources.append(source)
            included.add(index)
            remaining -= cost

    history_budget = min(remaining, context_window // 8)
    prior = []
    for item in reversed(history):
        escaped = escape(item, quote=False)
        cost = len(escaped.encode("utf-8")) + (1 if prior else 0)
        if cost <= history_budget:
            prior.append(escaped)
            history_budget -= cost
    if current.get() is not None:
        record(packed_sources=[{"id": f"S{i+1}", "passage_id": passage_id(hits[i]),
                                "parts": sorted(source_parts[i]) if source_parts else []} for i in sorted(included)])
    return render("\n\n".join(sources), "\n".join(reversed(prior))), included
