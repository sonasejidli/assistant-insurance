"""Plan retrieval without changing the public request or citation schemas."""

from collections.abc import Callable
import re
from dataclasses import dataclass, field

from App.modules.rag.domain.language.azerbaijani import normalize_az
from App.modules.rag.domain.language.terminology import InsuranceTerminology
from App.modules.rag.domain.query.intent import SOCIAL_INTENTS, Intent, classify_intent_rule
from App.modules.rag.domain.query.resolution import QueryResolution, is_follow_up


LEGAL = re.compile(r"\b(?:qanun\w*|maddə\w*|hüquq\w*|iddia\s+müddət\w*|konfidensial\w*|law|article|statute)\b", re.I)
SOCIAL = re.compile(r"(?:necəsən|necə\s+gedir|işlər\s+necədir|how are you|как дела)[?.! ]*", re.I)
BARE_INSURANCE = re.compile(r"(?:sığorta|sigorta|insurance|страхование)(?:\s+(?:haqqında|barədə))?[?.! ]*", re.I)
UNSCOPED_COMPULSORY_COVERAGE = re.compile(r"icbari\s+sığorta\s+(?:nəyi|nələri)\s+əhatə\s+edir[?.! ]*")
PART_BOUNDARY = re.compile(r"\?\s+|[,;]\s*(?:və\s+)?(?=(?:hansı|necə|nə vaxt|nə qədər|kim)\b)|\s+və\s+(?=(?:hansı|necə|nə vaxt|nə qədər|kim)\b)", re.I)
TASKS = tuple((name, re.compile(pattern, re.I)) for name, pattern in (
    ("calculation", r"hesablan\w*|hesablamaq|məbləğ\w*"),
    ("documents", r"sənəd\w*"), ("exclusion", r"imtina\w*|istisna\w*"),
    ("deadline", r"müddət\w*|nə\s+vaxt"), ("payment", r"ödəniş\w*"),
))
DEPENDENT = re.compile(r"\b(?:əgər|yaxud|və ya|istisna olmaqla|şərtilə)\b", re.I)
QUALIFIERS = tuple(re.compile(pattern) for pattern in (
    r"\b(?:yalnız|ancaq|təkcə)\b", r"\b(?:deyil\w*|yox\w*|olmadan|edilmir\w*|ödənilmir\w*|(?:edil|ödənil)mə(?:di|yən|yib|məsi)\w*)\b",
    r"\b(?:istisna\w*|imtina\w*)\b", r"\b(?:əvvəl|qabaq)\b", r"\bsonra\b",
))
TOPICS = (
    ("occupational", r"\biş\s+qəza\w*|\bistehsalat\w*", (("insurance_type", "occupational"),)),
    ("compulsory", r"\bicbari\b|\bavtoicbari\w*", (("insurance_type", "compulsory"),)),
    ("medical", r"\btibbi sığorta\w*|\bicbari tibbi\b", (("insurance_type", "medical"),)),
    ("agricultural", r"\baqrar\b", (("insurance_type", "agricultural"),)),
    ("privacy", r"\b(?:şəxsi|fərdi|sağlamlıq|tibbi) məlumat\w*|\bməxfilik\b", (("law", "sığorta fəaliyyəti"), ("law", "fərdi məlumatlar"))),
    ("reinsurance", r"\btəkrarsığorta\w*", (("law", "sığorta fəaliyyəti"),)),
    ("casco", r"\bkasko\w*|\bcasco\b", ()),
)
SCOPES = re.compile(r"\b(?:iş\s+qəza\w*(?:\s+sığorta\w*)?|istehsalat\w*(?:\s+risk\w*)?|"
                    r"icbari\s+(?:tibbi\s+)?sığorta\w*|auditor\s+(?:sığorta\w*|peşə\s+məsuliyyət\w*)|kasko\w*)\b", re.I)
QUESTION = r"(?:hansı|necə|nə vaxt\w*|nə qədər\w*|kim)"
V2_BOUNDARY = re.compile(rf"\?\s+|(?:[,;]\s*(?:və\s+)?|\s+və\s+)(?={QUESTION}\b)", re.I)
FORMAL = (
    (r"\b(?:pul(?:u|umu)?|pulu)\s+(?:ala|ver|almaq)|\bödəmə\s+pul\w*", "sığorta ödənişi"),
    (r"\b(?:işdə\s+qəza|iş\s+qəza\w*|istehsalat\s+risk\w*)\b", "istehsalatda bədbəxt hadisə peşə əmək qabiliyyətinin itirilməsi"),
    (r"\b(?:gecik\w*|nə vaxta qədər|nə qədər müddət\w*)\b", "müraciət müddəti"),
    (r"\b(?:şəxsi\s+məlumat\w*|sağlamlıq\s+məlumat\w*)\b", "fərdi məlumatlar konfidensiallıq"),
)


@dataclass(frozen=True)
class Part:
    id: str
    question: str


@dataclass(frozen=True)
class Route:
    topics: tuple[str, ...]
    subjects: tuple[str, ...]
    document_categories: tuple[str, ...]
    filters: tuple[tuple[str, str], ...]
    confidence: float


@dataclass(frozen=True)
class QueryPlan:
    resolution: QueryResolution
    intent: str
    parts: tuple[Part, ...]
    social_response: str | None = None


@dataclass(frozen=True)
class GeneratedQueries:
    alternatives: tuple[str, ...] = ()
    hypothesis: str | None = None
    status: str = field(default="disabled", compare=False)


def decompose(question: str) -> tuple[str, ...]:
    clauses = PART_BOUNDARY.split(question.strip())
    if not 2 <= len(clauses) <= 3 or DEPENDENT.search(question):
        return (question,)
    tasks = ["deadline" if re.search(r"\bnə vaxt\b", clause, re.I) else
             next((name for name, pattern in TASKS if pattern.search(clause)), None) for clause in clauses]
    if None in tasks or len(set(tasks)) != len(tasks):
        return (question,)
    if re.search(r"\b(?:bu|həmin|onun)\b", " ".join(clauses[1:]), re.I):
        return (question,)
    heading = re.split(r"\b(?:necə|hansı|nə vaxt|nə qədər|kim)\b", clauses[0], maxsplit=1, flags=re.I)[0].strip()
    if len(heading.split()) < 2:
        return (question,)
    return (clauses[0].rstrip(" ?") + "?", *(f"{heading} üzrə {clause.rstrip(' ?')}?" for clause in clauses[1:]))


def decompose_v2(question: str) -> tuple[str, ...]:
    if re.search(r"\b(?:əgər|istisna olmaqla|şərtilə)\b", question, re.I):
        return (question,)
    paired = re.match(rf"^({SCOPES.pattern})\s+və\s+({SCOPES.pattern})\s+(.+?\b{QUESTION}\b.+)$", question, re.I)
    if paired:
        return tuple(f"{paired[i]} {paired[3]}" for i in (1, 2))
    clauses = V2_BOUNDARY.split(question.strip())
    if not 2 <= len(clauses) <= 3:
        return (question,)
    scope = SCOPES.search(clauses[0])
    if not scope or not all(re.search(rf"\b{QUESTION}\b", clause, re.I) for clause in clauses):
        return decompose(question)
    result = [clauses[0].rstrip(" ?") + "?"]
    for clause in clauses[1:]:
        if re.search(r"\b(?:bu halda|həmin halda|onun şərti)\b", clause, re.I):
            return (question,)
        prefix = "" if SCOPES.search(clause) else scope[0] + " "
        result.append(prefix + clause.rstrip(" ?") + "?")
    return tuple(result)


def formal_variant(question):
    terms = [formal for pattern, formal in FORMAL if re.search(pattern, normalize_az(question)) and formal not in normalize_az(question)]
    return f"{question} {' '.join(terms[:2])}" if terms and len(question) <= 300 else None


def decompose_provisions(question):
    tariff = re.fullmatch(r"(.+?\bicbari sığorta)\s+(.+?hesablanması qaydası)\s+və\s+baza (?:sığorta )?haqqı[?. ]*", question, re.I)
    if tariff:
        scope, calculation = tariff.groups()
        return f"{scope} {calculation} necədir?", f"{scope} üzrə baza sığorta haqqı nə qədərdir?"
    return decompose_v2(question)


def provision_variant(question):
    text = normalize_az(question)
    for pattern, terms in (
        (r"son(?:uncu)? sənəd\w*", "sənədlərdən sonuncusunun təqdim edildiyi sığorta ödənişi"),
        (r"(?:xəbər|məlumat) ver\w*", "sığorta hadisəsinin baş verməsi tarixindən sığortaçıya məlumat vermək"),
        (r"\bicbari sığorta\w*.*gecikmiş müraciət", "iddia müddəti sığorta tələbi"),
        (r"\biş qəza\w*.*gecikmiş müraciət", "sığorta tələbini sığorta ödənişini almaq hüququ yarandıqdan sonra"),
    ):
        if re.search(pattern, text):
            return f"{question} {terms}"
    return formal_variant(question)


def plan_query(resolution: QueryResolution, language: str, terminology: InsuranceTerminology, *,
               classify: Callable[[str, str], Intent], forced: bool = False, direct: bool = False, reliability: bool = False, provision: bool = False,
               preserve_explicit_parts: bool = False) -> QueryPlan:
    original = resolution.original
    rule = classify_intent_rule(original, terminology)
    if rule in SOCIAL_INTENTS:
        return QueryPlan(resolution, "greeting" if rule == "greeting" else "general_conversation", (), rule)
    if SOCIAL.fullmatch(original):
        return QueryPlan(resolution, "general_conversation", (), "conversation")
    if rule == "out_of_scope" and not direct:
        return QueryPlan(resolution, rule, ())
    if resolution.standalone is None or (not forced and (
        BARE_INSURANCE.fullmatch(original) or UNSCOPED_COMPULSORY_COVERAGE.fullmatch(normalize_az(original))
    )):
        return QueryPlan(resolution, "ambiguous_question", ())
    standalone = resolution.standalone
    candidate = ("insurance_question" if forced or direct or resolution.context else
                 rule or classify_intent_rule(standalone, terminology) or classify(standalone, language))
    if candidate in SOCIAL_INTENTS:
        return QueryPlan(resolution, "greeting" if candidate == "greeting" else "general_conversation", (), candidate)
    if candidate == "out_of_scope":
        return QueryPlan(resolution, candidate, ())
    splitter = decompose_provisions if provision else decompose_v2 if reliability else decompose
    questions = (standalone,) if direct else splitter(standalone)
    if preserve_explicit_parts and not direct and standalone.rstrip().endswith("?"):
        explicit = tuple(segment.strip() + "?" for segment in standalone.rstrip().split("?")[:-1] if segment.strip())
        if 2 <= len(explicit) <= 3:
            questions = explicit
    if len(questions) > 1:
        intent = "multi_part_question"
    elif is_follow_up(original):
        intent = "follow_up_question"
    else:
        intent = "legal_question" if direct or LEGAL.search(standalone) else "insurance_question"
    parts = tuple(Part(f"Q{i}", question) for i, question in enumerate(questions, 1))
    return QueryPlan(resolution, intent, parts)


def route_query(question: str) -> Route:
    normalized = normalize_az(question)
    matches = [(name, filters) for name, pattern, filters in TOPICS if re.search(pattern, normalized)]
    names = tuple(name for name, _ in matches)
    filters = tuple(dict.fromkeys(item for _, items in matches for item in items))
    subjects = tuple(name for name, pattern in TASKS if pattern.search(normalized))
    categories = []
    if filters or LEGAL.search(normalized):
        categories.append("legislation")
    if "calculation" in subjects and set(names) & {"occupational", "medical", "compulsory"}:
        categories.append("regulations")
    if "casco" in names:
        categories.append("reference_material")
    return Route(names, subjects, tuple(categories), filters, 0.9 if len(filters) == 1 else 0.65 if filters else 0.25)


def accepted_rewrites(question: str, proposed: list, hypothetical) -> GeneratedQueries:
    """Keep generated queries that preserve the numbers, topics and qualifiers of the question."""
    source = normalize_az(question).strip(" ?.!;")
    seen = {source}
    result = []
    source_numbers = re.findall(r"\d+(?:[.,-]\d+)*", question)
    source_topics = set(route_query(question).topics)

    def validate(candidate):
        if not isinstance(candidate, str) or not 6 <= len(candidate.strip()) <= 360:
            return None
        normalized = normalize_az(" ".join(candidate.split())).strip(" ?.!;")
        if normalized in seen or re.findall(r"\d+(?:[.,-]\d+)*", candidate) != source_numbers:
            return None
        if set(route_query(normalized).topics) != source_topics:
            return None
        if any(bool(pattern.search(source)) != bool(pattern.search(normalized)) for pattern in QUALIFIERS):
            return None
        seen.add(normalized)
        return " ".join(candidate.split())

    for candidate in proposed:
        if validated := validate(candidate):
            result.append(validated)
    hypothesis = validate(hypothetical)
    return GeneratedQueries(tuple(result), hypothesis, "accepted" if result or hypothesis else "all_rejected")
