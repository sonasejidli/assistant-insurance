"""Filters and narrow rules that locate a provision by its stated legal scope."""

import re

from App.modules.rag.domain.language.lexical import normalize
from App.modules.rag.domain.legal.documents import applies_on


TOPIC_TERMS = {
    "tariff": ("tarif", "sığorta haqq", "premium", "tariff"),
    "exclusion": ("istisna", "exclusion", "excluded"),
    "deadline": ("müddət", "vaxt", "gün ərzində", "deadline", "time limit"),
}


def matches_filters(chunk: dict, filters: dict | None) -> bool:
    if not filters:
        return True
    metadata = chunk.get("metadata") or {}
    if filters.get("as_of") and not applies_on(metadata, filters["as_of"]):
        return False
    insurance_type = filters.get("insurance_type")
    if insurance_type and normalize(insurance_type.strip()) != normalize(metadata.get("insurance_type") or ""):
        return False
    law = filters.get("law")
    if law:
        law = normalize(law.strip())
        fields = (metadata.get("law_name") or "", metadata.get("law_number") or "", chunk["doc"])
        if not any(law in normalize(field) for field in fields):
            return False
    topic = filters.get("topic")
    if topic:
        text = normalize(" ".join((metadata.get("article_title") or "", chunk["text"])))
        if metadata.get("category") != topic and not any(normalize(term) in text for term in TOPIC_TERMS[topic]):
            return False
    return True


def provision_candidates(question, chunks, eligible):
    """Recognize directly stated provisions for narrowly named legal requests."""
    query = normalize(question).strip(" ?.!;")
    definition = re.fullmatch(r"(?:azərbaycan respublikasının )?mülki məcəllədə (.{5,90}?) nədir", query)
    motor_base = (re.search(r"\b(?:avtomobil|avtonəqliyyat)\w*\b", query)
                  and re.search(r"\bicbari\b", query) and re.search(r"\bbaza (?:sığorta )?haqq\w*\b", query))
    auditor_nonpayment = (re.search(r"\bauditor\w*\b", query) and re.search(r"\bimtina\w*\b", query)
                          and re.search(r"\bhaqq\w*\s+(?:ödənilmə|ödəmə)", query))
    if not (definition or motor_base or auditor_nonpayment):
        return []
    selected = []
    for index in eligible:
        chunk = chunks[index]
        info = chunk.get("metadata") or {}
        name = normalize(info.get("law_name") or "")
        if not info.get("clause"):
            continue
        text = re.sub(r"^\d+(?:[.\-–]\d+)+[.)]?\s+", "", normalize(chunk["text"]))
        if definition:
            matches = ("mülki məcəllə" in name and text.startswith(definition[1] + " ")
                       and re.search(r"\b(?:razılaşmadır|müqavilədir|başa düşülür|hesab edilir)\b", text))
        elif motor_base:
            matches = (info.get("legal_document_type") == "regulation" and "icbari sığorta haqqı" in name
                       and re.match(r"baza sığorta haqqı\s+\d+(?:[.,]\d+)?\s+manat\b", text))
        else:
            matches = ("auditor" in name and "peşə məsuliyyəti" in name
                       and re.match(r"sığortalı\s+sığorta haqqını\s+ödəmədikdə\b", text))
        if matches:
            selected.append(index)
    return selected if len(selected) == 1 else []


def scoped_obligations(question, chunks, eligible):
    """Locate independently stated rules by requested legal scope and operative text."""
    query = normalize(question)
    occupational = bool(re.search(r"\b(?:iş qəza|istehsalat)", query))
    compulsory = "icbari sığorta" in query and not occupational and "tibbi" not in query
    slots = ()
    if occupational and re.search(r"\b(?:işəgötürən|sığortalı)\w*", query) and re.search(r"(?:məlumat|xəbər) ver", query):
        slots = (r"hadisəsinin baş verməsi tarixindən.*?iş günü ərzində sığortaçıya.*?məlumat vermək",)
    elif occupational and re.search(r"gecik\w*.*müraciət|müraciət.*gecik", query):
        slots = (r"sığorta tələbini.*?hüququ yarandıqdan sonra.*?gec təqdim.*?əvvəlki.*?il",)
    elif occupational and "sığorta haqqı" in query and re.search(r"hesabla\w*", query):
        slots = (r"peşə riskinin.*?sığorta tarifləri.*?faizdən artıq olmamaq", r"əmək\s*haqqı fondunun sığorta tarifinə hasili")
    elif compulsory and re.search(r"gecik\w*.*müraciət|iddia müddəti", query):
        slots = (r"iddia müddəti.*?bildiyi və ya bilməli olduğu tarixdən.*?il müddətində",)
    elif compulsory and re.search(r"son(?:uncu)? sənəd\w*|sənədlərdən sonuncu", query) and re.search(r"müddət|nə vaxt|nə qədər", query):
        slots = (r"sənədlərdən sonuncusunun.*?iş günündən gec olmayaraq.*?ödəniş",)
    if not slots:
        return None
    scoped = []
    for i in eligible:
        meta = chunks[i].get("metadata") or {}
        if occupational and meta.get("insurance_type") == "occupational" or (
            compulsory and normalize(meta.get("law_name") or "") == "icbari sığortalar haqqında"
        ):
            scoped.append(i)
    matches = [[i for i in scoped if re.search(pattern, normalize(chunks[i]["text"]))] for pattern in slots]
    if any(len(group) != 1 for group in matches):
        return []
    selected = [group[0] for group in matches]
    return selected if len({chunks[i]["doc"] for i in selected}) == 1 else []
