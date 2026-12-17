"""Binding rules between a drafted claim and its cited evidence."""

import re

from App.modules.rag.domain.language.azerbaijani import normalize_az


NUMBERS = re.compile(r"(?<!\w)\d+(?:[.,:/–-]\d+)*(?!\d)")
UNIVERSAL_NEGATIVE = re.compile(r"\b(?:qanunvericilikdə|qanunda|heç bir qanun\w*|never|no legal (?:requirement|obligation)|"
                                r"no law|the law does not require|законом не предусмотрено)\b.*"
                                r"(?:yoxdur|mövcud deyil|nəzərdə tutulma\w*|tələb edilmir)|"
                                r"\b(?:no legal (?:requirement|obligation)|no law requires|the law does not require|законом не предусмотрено)\b|"
                                r"\b(?:heç bir|belə bir)\s+(?:öhdəlik|tələb|məhdudiyyət|qayda)\w*\s+(?:yoxdur|mövcud deyil)")
MEASURE = re.compile(r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(?:(iş|təqvim)\s+)?(gün\w*|ay\w*|il\w*|manat\w*|azn\b|faiz\w*|%)")
ARTICLE_MENTION = re.compile(r"\b(?:maddə\s+(\d+(?:[.-]\d+)*)|(\d+(?:[.-]\d+)*)(?:-c[ıiuü])?\s+(?:maddə|bənd)\w*)", re.I)
CONFLICT = {"az": "Mənbələrdə fərqli hüquqi müddəalar var. Hansının bu suala tətbiq edildiyini müəyyən etmək üçün kifayət qədər əsas yoxdur.",
            "en": "The sources contain differing provisions. The available evidence does not establish which applies to the question.",
            "ru": "В источниках приведены разные положения. По этим материалам нельзя установить, какое из них применимо к вопросу."}
INCOMPLETE = {"az": "Seçilmiş mənbələr sualın bütün hissələri üzrə kifayət qədər hüquqi əsas vermir.",
              "en": "The selected sources do not establish every part of the answer.",
              "ru": "В выбранных источниках недостаточно оснований для ответа на все части вопроса."}


def numbered_values(text):
    return {value.replace(",", ".").replace("–", "-") for value in NUMBERS.findall(text)}


def measures(text):
    result = set()
    for number, modifier, unit in MEASURE.findall(normalize_az(text)):
        canonical = "faiz" if unit == "%" else "manat" if unit == "azn" else next(
            prefix for prefix in ("gün", "ay", "il", "manat", "faiz") if unit.startswith(prefix))
        result.add((number.replace(",", "."), modifier, canonical))
    return result


def strict_bindings(claim, sources):
    evidence_measures = set().union(*(measures(source["original_text"]) for source in sources))
    if not measures(claim.text) <= evidence_measures:
        return False
    anchors = {source.get(field) for source in sources for field in ("article", "paragraph", "clause", "subparagraph")}
    return all((left or right) in anchors for left, right in ARTICLE_MENTION.findall(claim.text))


def claim_is_bound(claim, evidence, required_parts, *, strict=False):
    if not claim.text.strip() or UNIVERSAL_NEGATIVE.search(normalize_az(claim.text)):
        return False
    if any(marker not in evidence for marker in claim.source_ids):
        return False
    sources = [evidence[marker] for marker in claim.source_ids]
    if required_parts and (claim.part not in required_parts or not any(claim.part in s["subquestions"] for s in sources)):
        return False
    return (numbered_values(claim.text) <= set().union(*(numbered_values(s["original_text"]) for s in sources))
            and (not strict or strict_bindings(claim, sources)))


def supporting_stages(items):
    ranks = [score for item in items for score in item["retrieval_scores"]]
    if any(score.get("match_type") == "article" for score in ranks):
        return 4
    return sum(any(score.get(field) is not None for score in ranks)
               for field in ("bm25_rank", "dense_parent_rank", "rrf_score", "reranker_score"))


def uncovered_group_parts(required, claims, evidence):
    used = {}
    for claim in claims:
        if claim.part:
            used.setdefault(claim.part, set()).update(evidence[marker]["passage_id"] for marker in claim.source_ids)
    return {part for part, ids in required.items() if not ids <= used.get(part, set())}
