"""Assemble indexed provisions into request-local, provenance-preserving evidence."""

from App.modules.rag.application.tracing import event, retrieval_trace, stage_timing
from App.modules.rag.domain.legal import passages
from App.modules.rag.domain.legal.evidence import (
    EvidencePackage, cover_obligations, evidence_items, expand_references, index_passages, qualification_groups,
    version_conflicts,
)
from App.modules.rag.domain.legal.passages import distinct_evidence


surrounding_evidence = stage_timing("surrounding_evidence", capture_only=True)(passages.surrounding_evidence)


@stage_timing("evidence_assembly")
def assemble_evidence(question, hits, documents, *, associations=None, part_ids=(), part_questions=None, expand=True,
                      critical_groups=False, multipart_coverage=False, filters=None):
    by_id = index_passages(documents)
    primary = [hit for _, hit in distinct_evidence(hits)]
    associations = associations or {}
    grouped, required, grouped_parts = (qualification_groups(primary, by_id, associations, part_questions or {},
                                                              scoped=multipart_coverage)
                                        if expand and critical_groups else ([], {}, {}))
    extras, links = expand_references(question, primary, by_id) if expand else ([], [])
    combined = surrounding_evidence([*primary, *grouped, *extras], documents, references=False) if expand else primary
    unresolved = set()
    if expand and multipart_coverage and part_questions:
        combined, unresolved = cover_obligations(combined, by_id, part_questions, filters, required, grouped_parts, links)
    combined_ids = {(hit.get("metadata") or {}).get("chunk_id") for hit in combined}
    links = [link for link in links if {link["source_passage_id"], link["included_target_passage_id"]} <= combined_ids]
    items, covered_parts = evidence_items(
        combined, primary, extras, links, by_id, associations=associations, grouped_parts=grouped_parts, required=required,
        part_questions=part_questions, multipart_coverage=multipart_coverage, scores=retrieval_trace.get() or {},
    )
    conflicts = version_conflicts(items)
    event("evidence_context", passage_ids=[item["passage_id"] for item in items],
          links=[(link["source_passage_id"], link["included_target_passage_id"]) for link in links], conflicts=len(conflicts))
    lacking = {part for part, ids in required.items() if not ids <= combined_ids}
    return EvidencePackage(combined, items, links, conflicts, (set(part_ids) - covered_parts) | lacking | unresolved, required)
