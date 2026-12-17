"""Opt-in final response boundary around the hardened verifier."""

from collections.abc import Callable
from contextlib import nullcontext
import json
import logging
from time import perf_counter

from App.modules.rag.application.capture import current, recording
from App.modules.rag.application.options import AnswerOptions
from App.modules.rag.application.ports import LegalCatalogs
from App.modules.rag.domain.answers import release, retrieved_sources
from App.modules.rag.domain.answers.templates import ReplyTemplates
from App.shared.application.errors import ApplicationError


log = logging.getLogger(__name__)


def trusted_profile(command, profiles: dict) -> dict:
    """Only deployment configuration can establish a trusted question profile."""
    if (command.history or command.case_dates or command.filters or command.article or command.compare_laws
            or command.mode != "question"):
        return {}
    return profiles.get(command.question.strip(), {})


class ReleaseGate:
    def __init__(self, options: AnswerOptions, catalogs: LegalCatalogs, check_serializable: Callable[[dict], object],
                 templates: ReplyTemplates):
        self.options = options
        self.catalogs = catalogs
        self.check_serializable = check_serializable
        self.templates = templates

    def check_configuration(self) -> None:
        profiles, policy = self.catalogs.verified_release()
        if not profiles or not policy.get("witnesses"):
            raise RuntimeError("Verified release configuration is incomplete")
        self.catalogs.source_authority()

    def verify(self, command, capture: dict, documents: list[dict]):
        profiles, policy = self.catalogs.verified_release()
        return release.verifier_projection(trusted_profile(command, profiles), capture, documents, policy)

    def enforce(self, command, documents: Callable[[], list[dict]], answer: Callable[[], dict]) -> dict:
        """Run `answer` and return only what the verifier supports. Documents are read only when there is something to verify."""
        if not self.options.verified_release_enabled():
            return answer()
        existing = current.get()
        with (nullcontext(existing) if existing is not None else recording()) as capture:
            started = perf_counter()
            response, result, audit, conflicts = {}, None, {}, []
            phase = "request"
            failure = None
            phase_started = started
            stage_ms = {}
            try:
                response = answer()
                stage_ms[phase] = round((perf_counter() - phase_started) * 1000, 2)
                if capture.get("decision_reason") in {"social_response", "out_of_scope"} or (
                    capture.get("decision_reason") == "clarification" and not capture.get("release_rendered")
                    and not capture["generation_attempts"]
                ):
                    if self.options.retrieved_sources_enabled():
                        retrieved_sources.annotate(response, capture, command.question, capture.get("release_language", "az"))
                    self.check_serializable(response)
                    return response
                phase = "verification"
                phase_started = perf_counter()
                result, audit, conflicts = self.verify(command, capture, documents())
                if not isinstance(result, dict) or result["verified_mode"] not in (None, "FULL", "PARTIAL", "NOT_FOUND"):
                    raise ValueError("Invalid verifier decision")
                stage_ms[phase] = round((perf_counter() - phase_started) * 1000, 2)
                phase = "release"
                phase_started = perf_counter()
                final = release.release(response, capture.get("mode"), result, capture.get("source_authority", {}), conflicts,
                                        capture.get("release_language", "az"), templates=self.templates,
                                        trusted_notices=audit.get("trusted_missing_information", []),
                                        unresolved_parts=audit.get("unresolved_parts", []))
                stage_ms[phase] = round((perf_counter() - phase_started) * 1000, 2)
                phase = "serialization"
                phase_started = perf_counter()
                if self.options.retrieved_sources_enabled():
                    retrieved_sources.annotate(final, capture, command.question, capture.get("release_language", "az"))
                self.check_serializable(final)
                stage_ms[phase] = round((perf_counter() - phase_started) * 1000, 2)
            except Exception as exc:
                if phase == "request" and isinstance(exc, ApplicationError):
                    raise
                failure = {"stage": phase, "error_type": type(exc).__name__}
                stage_ms[phase] = round((perf_counter() - phase_started) * 1000, 2)
                final = release.abstain_on_failure(capture.get("release_language", "az"))
            generated_mode = capture.get("mode")
            capture["verified_release"] = {"generated": response, "generated_mode": generated_mode,
                                           "generated_citations": capture.get("citation_passages", {}), "verifier": result,
                                           "citation_canonicalization": audit, "final": final, "enabled": True,
                                           "conflicts": conflicts, "language": capture.get("release_language", "az"),
                                           "stage_ms": stage_ms}
            if failure:
                capture["verified_release"]["failure"] = failure
            capture.update(answer=final["answer"], mode=final["answer_mode"], decision_reason="verified_release")
            capture["citation_passages"] = {source["id"]: source["passage_id"] for source in final["sources"]}
            if self.options.metrics_log_enabled():
                gate = final["release_gate"]
                log.info("verified_release %s", json.dumps({
                    "request_id": capture.get("trace_id"), "release_version": 1,
                    "generated_mode": generated_mode, "verified_mode": gate["verified_mode"],
                    "final_mode": final["answer_mode"], "reason": gate["verifier_reason"],
                    "retained": len(gate["released_claims"]), "removed": len(gate["removed_claim_ids"]),
                    "released_citations": len(final["sources"]),
                    "candidate_count": len(capture.get("ranked_passage_ids") or []),
                    "conflicts": len(conflicts) if isinstance(conflicts, list) else 0, "stage_ms": stage_ms,
                    "failure_stage": failure["stage"] if failure else None,
                    "elapsed_ms": round((perf_counter() - started) * 1000, 2),
                }))
            return final
