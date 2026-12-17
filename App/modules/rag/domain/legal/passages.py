"""Identity, selection and citation fields of indexed passages."""

from urllib.parse import quote


def passage_id(hit):
    return (hit.get("metadata") or {}).get("chunk_id")


def passage_key(hit: dict) -> tuple:
    meta = hit.get("metadata") or {}
    return meta.get("document_id") or hit["doc"], meta.get("chunk_id") or hit["text"]


def passage_url(filename: str, index: int) -> str:
    return f"/documents/{quote(filename, safe='')}/preview/{index}"


def usable_hits(hits: list[dict]) -> list[dict]:
    return [hit for hit in hits if isinstance(hit.get("doc"), str) and hit["doc"].strip()
            and isinstance(hit.get("text"), str) and hit["text"].strip()]


def distinct_evidence(hits: list[dict]):
    identities = set()
    passages = set()
    for index, hit in enumerate(usable_hits(hits)):
        info = hit.get("metadata") or {}
        document = info.get("document_id") or hit["doc"]
        chunk_id = info.get("chunk_id")
        identity = (document, chunk_id)
        key = (document, info.get("article_number") or info.get("article"), info.get("clause"),
               " ".join(hit["text"].split()))
        if key in passages or (chunk_id and identity in identities):
            continue
        passages.add(key)
        if chunk_id:
            identities.add(identity)
        yield index, hit


def surrounding_evidence(hits: list[dict], documents: list[dict], limit: int = 4, *, references: bool = True) -> list[dict]:
    primary = [hit for _, hit in distinct_evidence(hits)]
    if not documents or limit < 1:
        return primary
    by_name = {document["doc"]: document["chunks"] for document in documents}
    surrounding = []
    for hit in primary[:3]:
        chunks = by_name.get(hit["doc"], [])
        info = hit.get("metadata") or {}
        chunk_id = info.get("chunk_id")
        index = next((i for i, chunk in enumerate(chunks) if chunk is hit or (
            chunk_id and (chunk.get("metadata") or {}).get("chunk_id") == chunk_id
        )), None)
        if index is None:
            continue
        clause = info.get("clause")
        article = info.get("article_number") or info.get("article")
        for position in (index - 1, index + 1):
            if not 0 <= position < len(chunks):
                continue
            neighbor = chunks[position].get("metadata") or {}
            neighbor_clause = neighbor.get("clause")
            related_clause = clause == neighbor_clause or (
                clause and neighbor_clause
                and (clause.startswith(f"{neighbor_clause}.") or neighbor_clause.startswith(f"{clause}."))
            )
            if article and article == (neighbor.get("article_number") or neighbor.get("article")) and related_clause:
                surrounding.append(chunks[position])
        for reference in hit.get("references", []) if references else ():
            target = reference.get("target_chunk")
            if isinstance(target, int) and 0 <= target < len(chunks):
                surrounding.append(chunks[target])
    additions = [hit for index, hit in distinct_evidence([*primary, *surrounding]) if index >= len(primary)]
    return [*primary, *additions[:limit]]


def citation_for(hit: dict) -> dict:
    metadata = hit.get("metadata") or {}
    citation = {"doc": hit["doc"]}
    for field in ("law_name", "law_number", "article", "clause", "document_id", "document_name",
                  "document_type", "page_number", "section_title", "article_number", "chunk_id"):
        if metadata.get(field):
            citation[field] = metadata[field]
    return citation


def source_attributes(hit: dict, index: int) -> dict:
    metadata = hit.get("metadata") or {}
    attributes = {"id": f"S{index + 1}", "title": metadata.get("law_name") or hit["doc"],
                  "doc_no": metadata.get("law_number") or "",
                  "article": metadata.get("article_number") or metadata.get("article") or "",
                  "clause": metadata.get("clause") or ""}
    references = ", ".join(dict.fromkeys(str(reference["target"]) for reference in hit.get("references", [])
                                         if reference.get("target")))
    optional = {"document": metadata.get("document_name") or (hit["doc"] if metadata.get("law_name") else None),
                "page": metadata.get("page_number"), "section": metadata.get("section_title"),
                "chunk_id": metadata.get("chunk_id"), "references": references}
    return {**attributes, **{key: value for key, value in optional.items() if value}}


def citation_matches(hit: dict, title: str, article: str, clause: str) -> bool:
    attributes = source_attributes(hit, 0)
    def normalize(value, azerbaijani=False):
        value = " ".join(str(value).split())
        if azerbaijani:
            value = value.replace("I", "ı").replace("İ", "i")
        return value.casefold()

    return all(any(normalize(attributes[field], locale) == normalize(value, locale)
                   for locale in (False, True))
               for field, value in (("title", title), ("article", article), ("clause", clause)))
