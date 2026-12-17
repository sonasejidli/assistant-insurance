"""Policy Agent: whether the contract covers the claim."""

from App.modules.agents.application.agents.session import Session, tool_result
from App.modules.agents.application.outputs import PolicyOutput, PolicyRecord
from App.modules.agents.application.ports import ToolFailed, ToolGateway
from App.modules.agents.domain.claim import ClaimFacts, Submission
from App.modules.agents.domain.coverage import ContractSource, Coverage, Exclusion, PolicyTerms, assess_coverage
from App.modules.agents.domain.grounding import quoted, quotes_amount
from App.modules.agents.domain.redaction import redact
from App.modules.agents.domain.state import AnalysisState


TASK = """You check insurance contracts. Decide from the contract text alone whether it covers the event.
Quote the clause that grants or denies coverage. List every exclusion that could concern this event and say whether it applies.
Take start, end, limit and deductible from the contract. Answer "undetermined" when the contract does not settle the question."""


class PolicyAgent:
    def __init__(self, tools: ToolGateway):
        self.tools = tools

    def __call__(self, state: AnalysisState, session: Session) -> Coverage:
        claim, facts = state.submission, state.facts
        if facts is None:
            raise ValueError("The facts of the claim are missing")
        text, source = self._contract(claim)
        if text is None:
            return Coverage("undetermined", ("no_contract",), "none")
        output = session.ask(TASK, {"contract": text, "event": event(facts)}, PolicyOutput, language=claim.language)
        return read_contract(output, redact(text), facts, source)

    def _contract(self, claim: Submission) -> tuple[str | None, ContractSource]:
        """Prefer the insurer's own record to the copy that came with the claim."""
        if claim.policy_number:
            result = self.tools.call("policy", "get_policy", {"policy_number": claim.policy_number})
            if result is not None:
                record = tool_result(PolicyRecord, result)
                if record.policy_number != claim.policy_number:
                    raise ToolFailed("another_policy")
                return record.text, "insurer_system"
        return (claim.policy_text, "submitted") if claim.policy_text else (None, "none")


def read_contract(output: PolicyOutput, text: str, facts: ClaimFacts, source: ContractSource) -> Coverage:
    """Keep what the contract really says, and do not let anything unconfirmed lead to coverage."""
    days = {name: fact for name in ("start", "end") if (fact := getattr(output, name))}
    sums = {name: fact for name in ("limit", "deductible") if (fact := getattr(output, name))}
    confirmed = {name: fact for name, fact in days.items() if quoted(fact.quote, [text])}
    confirmed |= {name: fact for name, fact in sums.items() if quotes_amount(fact.quote, fact.value, [text])}
    applying = [item for item in output.exclusions if item.applies]
    exclusions = tuple(Exclusion(item.quote, item.explanation) for item in applying if quoted(item.quote, [text]))
    clause = output.clause if quoted(output.clause, [text]) else None
    insurance_type = output.insurance.value if output.insurance and quoted(output.insurance.quote, [text]) else None

    unsupported = [name for name in (*days, *sums) if name not in confirmed]
    if output.insurance and insurance_type is None:
        unsupported.append("insurance_type")
    if output.clause and clause is None:
        unsupported.append("clause")
    if len(exclusions) < len(applying):
        unsupported.append("exclusions")
    currencies = {fact.currency for name, fact in confirmed.items() if name in sums}
    uncertain = bool({"limit", "deductible", "exclusions"} & set(unsupported)) or len(currencies) > 1
    terms = PolicyTerms(**{name: fact.value for name, fact in confirmed.items()},
                        currency=next(iter(currencies)) if len(currencies) == 1 else None)
    return assess_coverage(facts, terms, opinion="undetermined" if uncertain else output.opinion, clause=clause,
                           exclusions=exclusions, contract=source, unsupported=tuple(unsupported),
                           insurance_type=insurance_type)


def event(facts: ClaimFacts) -> dict:
    return {"type": facts.event_type, "date": facts.event_date, "summary": facts.summary,
            "claimed_amount": facts.claimed_amount, "currency": facts.currency}
