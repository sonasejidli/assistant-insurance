"""Answer a question from indexed evidence, or explain why no answer can be given."""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
import logging

from App.modules.rag.application.capture import current, decision, record
from App.modules.rag.application.options import AnswerOptions
from App.modules.rag.application.ports import DraftModel, FailureReporter, LegalCatalogs, Retriever, RetrieverProvider
from App.modules.rag.application.services.evidence import assemble_evidence, surrounding_evidence
from App.modules.rag.application.services.free_text_answers import AnswerFormatError
from App.modules.rag.application.services.query_planning import QueryPlanner
from App.modules.rag.application.services.release_gate import ReleaseGate
from App.modules.rag.application.services.structured_answers import LegalAnswer, abstention, canonical_references
from App.modules.rag.application.tracing import RequestTracer, event
from App.modules.rag.domain.answers import retrieved_sources
from App.modules.rag.domain.answers.citations import NOT_FOUND, PARTIAL_PREFIX, cited_indexes, format_answer
from App.modules.rag.domain.answers.limits import extract_limits
from App.modules.rag.domain.answers.recovery import answer_recovery
from App.modules.rag.domain.answers.salary import HEALTH_SALARY_CLAUSE, salary_health_answer, salary_insurance_request
from App.modules.rag.domain.answers.templates import ReplyTemplates
from App.modules.rag.domain.language.detection import detect_language
from App.modules.rag.domain.language.lexical import article_numbers
from App.modules.rag.domain.legal import source_authority
from App.modules.rag.domain.legal.evidence import EvidencePackage
from App.modules.rag.domain.legal.passages import citation_for, passage_id, passage_key, passage_url, usable_hits
from App.modules.rag.domain.query.planning import Part, QueryPlan
from App.modules.rag.domain.query.resolution import QueryResolution, follow_up_clarification
from App.shared.application.errors import InvalidRequest


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AskCommand:
    question: str
    filters: dict = field(default_factory=dict)
    article: str | None = None
    language: str = "auto"
    mode: str = "question"
    history: list[str] = field(default_factory=list)
    compare_laws: list[str] = field(default_factory=list)
    case_dates: dict = field(default_factory=dict)


@dataclass
class Turn:
    """What is known about one question while it is being answered."""

    command: AskCommand
    text: str
    language: str
    filters: dict
    release_enabled: bool
    requested_articles: list[str]
    resolution: QueryResolution
    plan: QueryPlan
    timeline: dict | None
    experiments: dict[str, bool] = field(default_factory=dict)
    salary_request: tuple[Decimal, bool] | None = None
    hits: list[dict] = field(default_factory=list)
    comparison_groups: list[list[dict]] = field(default_factory=list)
    associations: dict = field(default_factory=dict)
    parts: tuple[Part, ...] = ()
    documents: list[dict] = field(default_factory=list)
    package: EvidencePackage | None = None
    authority: dict | None = None
    structured_generation: bool = False

    @property
    def comparison_docs(self):
        return [{hit["doc"] for hit in group} for group in self.comparison_groups]

    @property
    def subquestions(self):
        return {part.id: part.question for part in self.parts} if len(self.parts) > 1 else None


class AskQuestion:
    def __init__(self, *, options: AnswerOptions, planner: QueryPlanner, answer_question: Callable[..., str],
                 generate_legal_answer: Callable[..., tuple[str, LegalAnswer]], draft_model: DraftModel,
                 catalogs: LegalCatalogs, report_failure: FailureReporter, tracer: RequestTracer, release_gate: ReleaseGate,
                 retriever: RetrieverProvider, templates: ReplyTemplates):
        self.options = options
        self.planner = planner
        self.answer_question = answer_question
        self.generate_legal_answer = generate_legal_answer
        self.draft_model = draft_model
        self.catalogs = catalogs
        self.report_failure = report_failure
        self.tracer = tracer
        self.release_gate = release_gate
        self.retriever = retriever
        self.templates = templates

    def __call__(self, command: AskCommand, *, client_request_id: str | None = None) -> dict:
        return self.release_gate.enforce(command, self._documents, lambda: self.tracer.run(
            "ask", lambda: self.answer(command), client_request_id=client_request_id,
        ))

    def _documents(self) -> list[dict]:
        return getattr(self.retriever(), "documents", [])

    def answer(self, command: AskCommand) -> dict:
        turn = self._open_turn(command)
        if (reply := self._reply_without_evidence(turn)) is not None:
            return reply
        try:
            ranking_limit = self._retrieve(turn, self.retriever())
        except InvalidRequest:
            raise
        except Exception as exc:
            event("retrieval_error", error_type=type(exc).__name__)
            decision(None, "internal_error")
            return answer_recovery("internal_error", turn.language)
        turn.hits = usable_hits(turn.hits)
        self._record_retrieval(turn, ranking_limit)
        if not turn.hits:
            return self._no_evidence(turn)
        turn.documents = self._documents()
        self._assemble(turn)
        try:
            answer, structured = self._generate(turn)
        except AnswerFormatError:
            decision(None, "verification_failed")
            return answer_recovery("verification_failed", turn.language)
        except Exception as exc:
            status = self.report_failure(exc, "generation")
            decision(None, status)
            return answer_recovery(status, turn.language)
        if structured and structured.delivery_failure:
            decision("NOT_FOUND", structured.delivery_failure)
            return answer_recovery(structured.delivery_failure, turn.language)
        return self._present(turn, answer, structured)

    def clarification(self, language: str, answer: str | None = None) -> dict:
        answer = answer or self.templates.get_clarification(language)
        structured = (abstention(language, self.templates).model_copy(update={"answer": answer}).model_dump(exclude={"answer"})
                      if self.options.structured_answers else {})
        return {"answer": answer, "sources": [], "warnings": [], "disclaimer": "", **structured,
                "limits": [], "previews": [], "related_articles": [], "quick_replies": [],
                "intent": "clarification", "language": language}

    # Understanding the question

    def _open_turn(self, command: AskCommand) -> Turn:
        record(query=command.question)
        text = command.question.strip()
        if not text:
            raise InvalidRequest("Please enter a message.")
        language = detect_language(text) if command.language == "auto" else command.language
        filters = dict(command.filters)
        release_enabled = self.options.verified_release_enabled()
        authority_enabled = self.options.source_authority_enabled() or release_enabled
        if release_enabled:
            record(release_language=language)
        timeline = self._timeline(command, text, filters) if authority_enabled else None
        force_insurance = command.mode != "question" or bool(filters or command.article or command.compare_laws)
        requested_articles = [command.article] if command.article else article_numbers(text)
        resolution = self.planner.resolve_request(text, command.history, direct_article=bool(requested_articles))
        plan = self.planner.plan_query(resolution, language, forced=force_insurance, direct=bool(requested_articles),
                                       **({"preserve_explicit_parts": True} if release_enabled else {}))
        if current.get() is not None:
            record(normalized_query=resolution.normalized, standalone_query=resolution.standalone,
                   planned_parts={part.id: part.question for part in plan.parts}, route=plan.intent)
        log.debug("Query intent %s", plan.intent, extra={"event": "query_intent", "query_intent": plan.intent})
        event("intent", intent=plan.intent, part_count=len(plan.parts), filter_fields=sorted(filters))
        turn = Turn(command, text, language, filters, release_enabled, requested_articles, resolution, plan, timeline)
        if language == "az" and not force_insurance and not requested_articles:
            turn.salary_request = salary_insurance_request(text)
        return turn

    @staticmethod
    def _timeline(command: AskCommand, text: str, filters: dict) -> dict:
        dates = dict(command.case_dates)
        reference_from_filter = bool(filters.get("as_of") and "requested_reference_date" not in dates)
        if filters.get("as_of") and dates.setdefault("requested_reference_date", filters["as_of"]) != filters["as_of"]:
            raise InvalidRequest("The requested reference dates disagree.")
        timeline = source_authority.case_timeline(**dates, current_requested=source_authority.requests_current_law(text))
        if reference_from_filter:
            timeline["date_provenance"]["requested_reference_date"]["input_field"] = "filters.as_of"
        return timeline

    def _reply_without_evidence(self, turn: Turn) -> dict | None:
        plan, language = turn.plan, turn.language
        empty = {"sources": [], "warnings": [], "disclaimer": "", "limits": [], "previews": [], "related_articles": []}
        if plan.intent == "ambiguous_question":
            decision(None, "clarification")
            return self.clarification(language, follow_up_clarification(turn.resolution.original, language, self.templates))
        if intent := plan.social_response:
            decision(None, "social_response")
            opening = self.templates.get_opening(language)
            answer = opening["greeting"] if intent == "greeting" else self.templates.get_intent_template(language, intent)
            follow_up = [opening["follow_up"]] if intent == "greeting" else []
            return {"answer": answer, **empty, "quick_replies": [],
                    "intent": "general_conversation" if intent == "conversation" else intent,
                    "follow_up_messages": follow_up, "language": language}
        if plan.intent == "out_of_scope":
            decision(None, "out_of_scope")
            return {"answer": self.templates.get_intent_template(language, "out_of_scope"), **empty,
                    "quick_replies": self.templates.get_examples(language)[:2], "intent": plan.intent, "language": language}
        if len(turn.text) < 3:
            raise InvalidRequest("Please enter a question of at least 3 characters.")
        if len(turn.requested_articles) > 50:
            raise InvalidRequest("Please ask about at most 50 articles at a time.")
        return None

    # Finding evidence

    def _retrieve(self, turn: Turn, retriever: Retriever) -> int | None:
        """Fill in the hits. Return the ranking limit, or None when the hits were not ranked together."""
        command, top_k = turn.command, self.options.top_k
        options = {}
        if len(turn.requested_articles) > top_k:
            options["k"] = len(turn.requested_articles)
        if turn.filters:
            options["filters"] = turn.filters
        if command.article:
            options["article"] = command.article
        turn.experiments = self.planner.query_experiments()
        if turn.release_enabled and len(turn.plan.parts) > 1:
            turn.experiments = {**turn.experiments, "decompose_parts": True}
        search_query = turn.resolution if turn.resolution.standalone != turn.text else turn.text
        if turn.salary_request is not None:
            hits = retriever.lookup_article(HEALTH_SALARY_CLAUSE, {"insurance_type": "medical"})
            turn.hits = hits if len(hits) == 1 else []
            return None
        if command.mode == "comparison":
            self._retrieve_comparison(turn, retriever, search_query, options)
            return None
        if not turn.requested_articles and any(turn.experiments.values()):
            limit = max(top_k, len(turn.plan.parts))
            turn.hits, _, turn.associations, turn.parts = self.planner.retrieve_plan(
                retriever, turn.plan, k=limit, filters=turn.filters, **turn.experiments)
            return limit
        turn.hits, _ = retriever.search(search_query, **options)
        return options.get("k", top_k)

    @staticmethod
    def _retrieve_comparison(turn: Turn, retriever: Retriever, search_query, options: dict) -> None:
        laws = turn.command.compare_laws
        if len(laws) != 2 or laws[0].casefold() == laws[1].casefold():
            raise InvalidRequest("Comparison requires two different law names or numbers.")
        hits = []
        for law in laws:
            extra = {"k": options["k"]} if "k" in options else {}
            law_hits, _ = retriever.search(search_query, filters={**turn.filters, "law": law},
                                           article=turn.command.article, **extra)
            law_hits = usable_hits(law_hits)
            if not law_hits:
                turn.comparison_groups.append([])
                continue
            if any(hit["doc"] in {existing["doc"] for existing in hits} for hit in law_hits):
                raise InvalidRequest("Law filters overlap; use more specific names or numbers.")
            turn.comparison_groups.append(law_hits)
            hits.extend(law_hits)
        turn.hits = hits

    @staticmethod
    def _record_retrieval(turn: Turn, ranking_limit: int | None) -> None:
        if current.get() is None:
            return
        record(ranked_passage_ids=[passage_id(hit) for hit in turn.hits], retrieval_limit=ranking_limit,
               executed_parts={part.id: part.question for part in turn.parts},
               retrieved_assignments=[{"passage_id": passage_id(hit),
                                       "parts": sorted(turn.associations.get(passage_key(hit), ()))} for hit in turn.hits])

    def _no_evidence(self, turn: Turn) -> dict:
        record(generation_path="no_evidence")
        decision("NOT_FOUND", "no_usable_retrieval")
        event("empty_retrieval")
        log.info("Answer evidence: retrieval returned no usable passages")
        reply = {"answer": self.templates.limited_answer(turn.language), "sources": [], "warnings": [],
                 "answer_mode": "NOT_FOUND", "evidence_status": "insufficient"}
        if self.options.structured_answers:
            reply.update(abstention(turn.language, self.templates).model_dump(exclude={"answer"}))
        if turn.timeline is not None:
            reply["source_authority"] = source_authority.annotate([], [], [], turn.timeline, self.catalogs.source_authority())
        reply.update(disclaimer=self.templates.get_disclaimer_footer(turn.language), limits=[], previews=[], related_articles=[])
        return reply

    def _assemble(self, turn: Turn) -> None:
        """Add related provisions to the hits and bind each one to its provenance."""
        options, parts, provision = self.options, turn.parts, turn.experiments["provision"]
        hits = turn.hits
        if turn.comparison_groups:
            # Give each law an early slot when the generation budget is tight.
            hits = [hit for group in turn.comparison_groups for hit in group[:1]]
            hits.extend(hit for group in turn.comparison_groups for hit in group[1:])
        turn.structured_generation = options.structured_answers or self.draft_model.enabled()
        if (options.legal_evidence or turn.structured_generation or options.legal_retrieval_v2 or provision
                or options.staged_legal_sources or turn.timeline is not None):
            package = turn.package = assemble_evidence(
                turn.resolution.standalone, hits, turn.documents, associations=turn.associations,
                part_ids=[part.id for part in parts] if len(parts) > 1 else (),
                part_questions=turn.subquestions if options.legal_retrieval_v2 or provision else None,
                critical_groups=provision, multipart_coverage=options.legal_multipart_coverage,
                filters=turn.filters or None, expand=turn.salary_request is None,
            )
            hits = package.hits
            if turn.timeline is not None:
                turn.authority = source_authority.annotate(hits, package.items, turn.documents, turn.timeline,
                                                           self.catalogs.source_authority())
                record(source_authority=turn.authority)
                if current.get() is not None and options.retrieved_sources_enabled():
                    record(retrieved_sources=retrieved_sources.source_cards(package.items, turn.authority))
        elif turn.salary_request is None:
            hits = surrounding_evidence(hits, turn.documents)
        turn.hits = hits
        if current.get() is not None:
            package = turn.package if turn.structured_generation or options.legal_multipart_coverage else None
            record(assembled_evidence=[
                {"passage_id": passage_id(hit), "text": hit["text"],
                 "parts": sorted(package.items[i]["subquestions"] if package
                                 else turn.associations.get(passage_key(hit), ()))}
                for i, hit in enumerate(hits)
            ])

    # Writing the answer

    def _generate(self, turn: Turn) -> tuple[str, LegalAnswer | None]:
        command, package, parts = turn.command, turn.package, turn.parts
        if turn.salary_request is not None:
            record(generation_path="deterministic_calculation")
            return self._calculate_salary_contribution(turn, *turn.salary_request)
        if turn.authority is not None or turn.structured_generation or (package and package.conflicts):
            record(generation_path="structured")
            checked = turn.authority is not None or self.draft_model.enabled()
            return self.generate_legal_answer(
                turn.resolution.original, package, turn.language, history=turn.resolution.context,
                subquestions=turn.subquestions, required_articles=turn.requested_articles, comparison_docs=turn.comparison_docs,
                **({"authority": turn.authority, "judge": True} if checked else {}))
        record(generation_path="legacy")
        part_options = {}
        if len(parts) > 1:
            part_options["subquestions"] = turn.subquestions
            part_options["source_parts"] = ([set(item["subquestions"]) for item in package.items]
                                            if package and self.options.legal_multipart_coverage else
                                            [turn.associations.get(passage_key(hit), set()) for hit in turn.hits])
        return self.answer_question(turn.resolution.original, turn.hits, language=turn.language, mode=command.mode,
                                    history=list(turn.resolution.context), **part_options), None

    def _calculate_salary_contribution(self, turn: Turn, salary: Decimal, explicit_health: bool) -> tuple[str, LegalAnswer | None]:
        if turn.authority is not None and not turn.authority["sources"][0]["eligible_normative"]:
            answer = NOT_FOUND
        else:
            answer = salary_health_answer(salary, explicit_health, turn.hits[0]["text"]) or NOT_FOUND
        if not self.options.structured_answers:
            return answer, None
        items = turn.package.items if turn.package else []
        if answer == NOT_FOUND or not items or not items[0]["passage_id"] or not items[0]["document_id"]:
            return NOT_FOUND, abstention(turn.language, self.templates)
        return answer, LegalAnswer(
            answer=answer, references=canonical_references(items[:1]),
            limitations=[] if explicit_health else ["Hesablama yalnız icbari tibbi sığortaya aiddir."],
            evidence_status="sufficient" if explicit_health else "partial",
            confidence="medium" if explicit_health else "low",
        )

    # Presenting the answer

    def _present(self, turn: Turn, answer: str, structured: LegalAnswer | None) -> dict:
        package, hits, parts = turn.package, turn.hits, turn.parts
        result = format_answer(answer, hits, turn.language, templates=self.templates,
                               max_sources=8 if package and package.required_part_passages else 6 if len(parts) > 1 else 3)
        if turn.release_enabled:
            record(release_rendered=answer)
        if result.get("intent") == "clarification":
            decision(None, "clarification")
            reply = self.clarification(turn.language, result["answer"])
            if turn.authority is not None:
                reply["source_authority"] = turn.authority
            return reply
        indexes = cited_indexes(answer, hits) or []
        if result["answer"] == NOT_FOUND or not self._covers_request(turn, answer, structured, indexes):
            result = {"answer": NOT_FOUND, "sources": [], "warnings": []}
            indexes = []
        result["limits"] = extract_limits([hits[index] for index in indexes])
        result["disclaimer"] = self.templates.get_disclaimer_footer(turn.language)
        result["previews"] = []
        result["related_articles"] = []
        self._link_sources(turn, result, indexes)
        if result["answer"] == NOT_FOUND:
            decision("NOT_FOUND", "insufficient_evidence")
            result["answer"] = self.templates.limited_answer(turn.language)
            result.update(answer_mode="NOT_FOUND", evidence_status="insufficient")
            event("insufficient_evidence")
        else:
            partial = answer.startswith(PARTIAL_PREFIX) or (structured and structured.evidence_status == "partial")
            decision("PARTIAL" if partial else "FULL", "accepted_answer")
        if package:
            self._describe_evidence(turn, package, result, structured)
        if structured:
            self._describe_structured(result, structured)
        if current.get() is not None:
            record(citation_passages={source["id"]: passage_id(hits[source["document_number"] - 1])
                                      for source in result["sources"]})
        if turn.authority is not None:
            result["source_authority"] = turn.authority
        return result

    @staticmethod
    def _covers_request(turn: Turn, answer: str, structured: LegalAnswer | None, indexes: list[int]) -> bool:
        """A complete answer cites every requested part, article and law."""
        if answer.startswith(PARTIAL_PREFIX):
            return True
        package, hits = turn.package, turn.hits
        if turn.experiments["provision"] and package and len(turn.parts) > 1 and structured is None:
            cited_ids = {package.items[i]["passage_id"] for i in indexes}
            if package.missing_parts or any(not ids <= cited_ids for ids in package.required_part_passages.values()):
                return False
        cited_articles = all(any((hits[index].get("metadata") or {}).get("clause" if "." in number else "article") == number
                                 for index in indexes) for number in turn.requested_articles)
        cited_documents = {hits[index]["doc"] for index in indexes}
        return cited_articles and all(group.intersection(cited_documents) for group in turn.comparison_docs)

    @staticmethod
    def _link_sources(turn: Turn, result: dict, indexes: list[int]) -> None:
        for cited_index in indexes:
            hit = turn.hits[cited_index]
            document = next((item for item in turn.documents if item["doc"] == hit["doc"]), None)
            if not document:
                continue
            identity = [index for index, chunk in enumerate(document["chunks"]) if chunk is hit]
            equal = [index for index, chunk in enumerate(document["chunks"]) if chunk == hit] if not identity else identity
            if len(equal) != 1:
                continue
            index = equal[0]
            chunk = document["chunks"][index]
            url = passage_url(hit["doc"], index)
            next(source for source in result["sources"] if source["id"] == f"S{cited_index + 1}")["url"] = url
            preview = {"source": citation_for(hit), "url": url}
            if preview not in result["previews"]:
                result["previews"].append(preview)
            for reference in chunk.get("references", []) if not turn.package else ():
                target = reference.get("target_chunk")
                if isinstance(target, int) and 0 <= target < len(document["chunks"]):
                    related = {"article": reference["target"], "doc": hit["doc"],
                               "url": passage_url(hit["doc"], target)}
                    if related not in result["related_articles"]:
                        result["related_articles"].append(related)

    @staticmethod
    def _describe_evidence(turn: Turn, package: EvidencePackage, result: dict, structured: LegalAnswer | None) -> None:
        parts = turn.parts
        for link in package.relationships:
            target = next(item for item in package.items if item["passage_id"] == link["included_target_passage_id"])
            related = {"article": link["referenced_article_id"], "doc": target["document_reference"], "url": target["source_url"]}
            if related not in result["related_articles"]:
                result["related_articles"].append(related)
        result["evidence"] = {"source_count": len({item["document_id"] for item in package.items}),
                              "relationships": package.relationships, "conflicts": package.conflicts,
                              "missing_parts": sorted(package.missing_parts)}
        if len(parts) > 1:
            available = {item["passage_id"] for item in package.items}
            result["evidence"]["part_coverage"] = {part.id: {
                "candidate_passage_ids": [item["passage_id"] for item in package.items if part.id in item["subquestions"]],
                "required_passage_ids": sorted(package.required_part_passages.get(part.id, ())),
                "missing_required_passage_ids": sorted(package.required_part_passages.get(part.id, set()) - available),
                "supported_claim": part.id in structured.answered_parts if structured else None,
            } for part in parts}

    @staticmethod
    def _describe_structured(result: dict, structured: LegalAnswer) -> None:
        result.update(structured.model_dump(exclude={"answer"}))
        document_count = len({item.document_id for item in structured.references})
        result["evidence"]["support_mode"] = (
            "conflicting" if structured.evidence_status == "conflicting" else
            "insufficient" if not document_count else "multiple_sources" if document_count > 1 else "single_source"
        )
        if structured.evidence_status == "conflicting":
            decision(None, "conflicting")
            result["answer"] = structured.answer
            record(conflicting_references=result["references"])
            result["references"] = []
