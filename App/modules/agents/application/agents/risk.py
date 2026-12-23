"""Risk Agent: contradictions and warning signs across the claim and the other findings."""

from collections.abc import Callable

from App.modules.agents.application.agents.claims import claim_data, claim_texts
from App.modules.agents.application.agents.session import Session, tool_result
from App.modules.agents.application.outputs import RelatedClaims, RisksOutput
from App.modules.agents.application.ports import ToolGateway
from App.modules.agents.domain.grounding import quoted
from App.modules.agents.domain.risk import RelatedClaim, Risk, RiskAssessment, rule_risks
from App.modules.agents.domain.state import AnalysisState


TASK = """You look for contradictions in an insurance claim: statements, dates or amounts that differ between the description
and the documents, or signs that a document was changed. Report only what the quotes show. These are hints for an expert,
so never accuse anyone of fraud."""


class RiskAgent:
    def __init__(self, tools: ToolGateway, early_claim_days: Callable[[], int]):
        self.tools = tools
        self.early_claim_days = early_claim_days

    def __call__(self, state: AnalysisState, session: Session) -> RiskAssessment:
        """A check that cannot run becomes a risk itself, so the results of the other checks are not lost."""
        related: tuple[RelatedClaim, ...] = ()
        found: list[Risk] = []
        try:
            related = self._related(state)
        except Exception as exc:
            session.note(exc)
            found.append(Risk("related_claims_not_checked", "high", "rule"))
        try:
            found.extend(self._contradictions(state, session))
        except Exception as exc:
            session.note(exc)
            found.append(Risk("contradictions_not_checked", "high", "rule"))
        rules = rule_risks(state.facts, state.coverage, state.legal, related, early_claim_days=self.early_claim_days(),
                           contract_submitted=bool(state.submission.policy_text))
        return RiskAssessment((*rules, *found))

    def _related(self, state: AnalysisState) -> tuple[RelatedClaim, ...]:
        claim = state.submission
        if claim.policy_number is None:
            return ()
        result = self.tools.call("risk", "find_related_claims", {"policy_number": claim.policy_number})
        if result is None:
            return ()
        return tuple(item for item in tool_result("find_related_claims", RelatedClaims, result).claims if item.reference != claim.claim_reference)

    @staticmethod
    def _contradictions(state: AnalysisState, session: Session) -> list[Risk]:
        claim = state.submission
        documents = (*claim.documents, *(state.facts.retrieved_documents if state.facts else ()))
        output = session.ask(TASK, claim_data(claim, documents), RisksOutput, language=claim.language)
        texts = claim_texts(claim, documents)
        return [Risk(item.kind, item.severity, "model", item.explanation, tuple(item.quotes))
                for item in output.risks if all(quoted(quote, texts) for quote in item.quotes)]
