"""Locate an extracted passage in the pages of its PDF."""

from App.modules.rag.domain.legal.document_parser import ARTICLE, CLAUSE, clean_text, join_lines


def pdf_section_page(chunk: dict, pages: list[str]) -> int | None:
    cleaned_pages = [clean_text(text) for text in pages]
    flattened = [join_lines(text.splitlines()) for text in cleaned_pages]
    passage = join_lines(clean_text(chunk["text"]).splitlines())
    if not passage:
        return None

    matches = {i + 1 for i, text in enumerate(flattened) if passage in text}
    for i, (first, second) in enumerate(zip(flattened, flattened[1:])):
        if not first or not second:
            continue
        combined = f"{first} {second}"
        start = combined.find(passage, max(0, len(first) + 1 - len(passage)))
        if 0 <= start < len(first) and start + len(passage) > len(first) + 1:
            matches.add(i + 1)
    if matches:
        return next(iter(matches)) if len(matches) == 1 else None

    metadata = chunk.get("metadata") or {}
    heading = CLAUSE if metadata.get("clause") else ARTICLE
    identifier = metadata.get("clause") or metadata.get("article")
    if not identifier:
        return None
    for i, text in enumerate(cleaned_pages, start=1):
        if any(match[1] == identifier for line in text.splitlines() if (match := heading.match(line))):
            matches.add(i)
    return next(iter(matches)) if len(matches) == 1 else None
