"""Source markers and the format rules of a cited answer."""

import re

from App.modules.rag.domain.answers.templates import ReplyTemplates
from App.modules.rag.domain.legal.passages import citation_for, citation_matches, usable_hits


NOT_FOUND = "Not found in the database."
NO_RELEVANT_INFORMATION = "NO_RELEVANT_INFORMATION"
PARTIAL_PREFIX = "PARTIAL\n"
CLARIFY_PREFIX = "CLARIFY\n"
SOURCE_MARKER = re.compile(r"\[S([1-9]\d*)\]")
BRACKETED = re.compile(r"\[[^\[\]]*\]")
FULL_CITATION = re.compile(
    r"\[(?P<title>[^\[\]\n]+?)(?:,\s*No\.\s*[^,\[\]\n]+)?,\s*Article\s+"
    r"(?P<article>\d+(?:[.-]\d+)*),\s*clause\s+(?P<clause>\d+(?:[.-]\d+)*)\s*\]",
    re.IGNORECASE,
)


def cited_indexes(answer: str, hits: list[dict]) -> list[int] | None:
    if not isinstance(answer, str) or not answer.strip() or answer.strip() == NOT_FOUND:
        return None
    labels = BRACKETED.findall(answer)
    indexes = []
    for label in labels:
        marker = SOURCE_MARKER.fullmatch(label)
        if marker:
            index = int(marker[1]) - 1
            if index >= len(hits):
                return None
            indexes.append(index)
        elif re.fullmatch(r"\[S\d+\]", label, re.IGNORECASE):
            return None
        else:
            citation = FULL_CITATION.fullmatch(label)
            if citation:
                matches = [index for index, hit in enumerate(hits) if citation_matches(hit, **citation.groupdict())]
                if len(matches) == 1:
                    indexes.append(matches[0])
    return list(dict.fromkeys(indexes)) or None


def cited_sentences(answer: str, max_markers: int = 2) -> bool:
    if any(not SOURCE_MARKER.fullmatch(label) for label in BRACKETED.findall(answer)):
        return False
    body = re.sub(r"(?m)^\s*(?:\d+[.)]|[-*]) +", "", answer.strip())
    sentences = re.split(r"(?<=[.!?])\s+(?!\[S[1-9]\d*\])|(?<=\])\s+(?=[^\[\s.,;:!?])|\n+", body)
    for sentence in filter(str.strip, sentences):
        trailing = re.search(r"(?:\[S[1-9]\d*\]\s*)+[.!?]*$", sentence.strip())
        markers = SOURCE_MARKER.findall(sentence)
        if not trailing or not 1 <= len(markers) <= max_markers:
            return False
        if SOURCE_MARKER.findall(trailing[0]) != markers or not re.search(r"\w", sentence[:trailing.start()]):
            return False
    return True


def format_answer(answer: str, hits: list[dict], language: str = "az", *, templates: ReplyTemplates,
                  max_sources: int = 3) -> dict:
    if isinstance(answer, str) and answer.startswith(CLARIFY_PREFIX):
        if clarification := clarification_question(answer):
            return {"answer": clarification, "sources": [], "warnings": [], "intent": "clarification"}
        return {"answer": NOT_FOUND, "sources": [], "warnings": []}
    hits = usable_hits(hits)
    indexes = cited_indexes(answer, hits)
    if indexes is None or len(indexes) > max_sources:
        return {"answer": NOT_FOUND, "sources": [], "warnings": []}
    sources = [{"id": f"S{index + 1}", "document_number": index + 1,
                **citation_for(hits[index]), "text": hits[index]["text"]} for index in sorted(indexes)]
    if answer.startswith(PARTIAL_PREFIX):
        answer = templates.limited_answer(language, answer.removeprefix(PARTIAL_PREFIX))
    return {"answer": answer, "sources": sources, "warnings": []}


def clarification_question(answer: str) -> str | None:
    if not isinstance(answer, str) or not answer.startswith(CLARIFY_PREFIX):
        return None
    question = answer.removeprefix(CLARIFY_PREFIX).strip()
    if (question.endswith("?") and question.count("?") == 1 and len(question) <= 300
            and "\n" not in question and "\r" not in question and not re.search(r"[\[\]<>]", question)
            and re.search(r"[^\W\d_]", question)):
        return question
    return None


def check_generated_answer(answer: str, hits: list[dict], included: set[int], *, max_sources: int = 3,
                           required_parts: set[str] | None = None,
                           source_parts: list[set[str]] | None = None) -> tuple[str | None, str | None]:
    """Return the accepted answer, or None with the reason for rejecting it."""
    if answer.startswith(CLARIFY_PREFIX):
        return (answer, None) if clarification_question(answer) else (None, "invalid_clarification")
    indexes = cited_indexes(answer, hits)
    if not indexes:
        return None, "missing_or_invalid_source_markers"
    if len(indexes) > max_sources:
        return None, "too_many_distinct_sources"
    if not included.issuperset(indexes):
        return None, "source_omitted_from_generator_context"
    if answer.startswith(PARTIAL_PREFIX):
        points = [line.strip() for line in answer.removeprefix(PARTIAL_PREFIX).splitlines() if line.strip()]
        valid = 1 <= len(points) <= 3 and all(
            point.startswith("- ") and len(SOURCE_MARKER.findall(point)) == 1 and cited_sentences(point, 1)
            for point in points
        )
        return (PARTIAL_PREFIX + "\n".join(points), None) if valid else (None, "invalid_partial_format")
    if required_parts:
        rows = {}
        for line in answer.splitlines():
            if not line.strip():
                continue
            match = re.match(r"^Q([1-3])\.\s+(.+)$", line.strip())
            if not match or (part := f"Q{match[1]}") not in required_parts or part in rows:
                return None, "invalid_multipart_line"
            indexes = cited_indexes(match[2], hits)
            if not indexes or not cited_sentences(match[2]) or not source_parts or not any(part in source_parts[i] for i in indexes):
                return None, "invalid_multipart_citation_or_attribution"
            rows[part] = match[2]
        if rows.keys() == required_parts:
            return "\n".join(f"{part[1:]}. {rows[part]}" for part in sorted(rows)), None
        return None, "missing_multipart_lines"
    return (answer, None) if cited_sentences(answer) else (None, "invalid_sentence_citation_format")
