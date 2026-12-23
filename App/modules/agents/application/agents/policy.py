"""Policy Agent: whether the contract covers the claim."""

from dataclasses import replace

from App.modules.agents.application.agents.session import Session, tool_result
from App.modules.agents.application.outputs import PolicyOutput, PolicyRecord
from App.modules.agents.application.ports import ToolFailed, ToolGateway
from App.modules.agents.domain.claim import ClaimFacts, Submission
from App.modules.agents.domain.coverage import ContractSource, Coverage, Exclusion, PolicyTerms, assess_coverage, outside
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
        record = self._record(claim)
        if record is not None and not record.found:
            # The insurer knows no contract with this number, so a copy that came with the claim proves nothing.
            return Coverage("undetermined", ("policy_not_found",), "none")
        text, source = self._contract(claim, record)
        if text is None:
            return Coverage("undetermined", ("no_contract",), "none")
        output = session.ask(TASK, {"contract": text, "event": event(facts)}, PolicyOutput, language=claim.language)
        return read_contract(output, redact(text), facts, source, recorded_terms(record))

    def _record(self, claim: Submission) -> PolicyRecord | None:
        """What the insurer's system has for the number of the claim. None when no number or no such system is there."""
        if not claim.policy_number:
            return None
        result = self.tools.call("policy", "get_policy", {"policy_number": claim.policy_number})
        if result is None:
            return None
        record = tool_result(PolicyRecord, result)
        if record.policy_number != claim.policy_number:
            raise ToolFailed("another_policy", ("PolicyRecord", "policy_number: another_policy"))
        return record

    @staticmethod
    def _contract(claim: Submission, record: PolicyRecord | None) -> tuple[str | None, ContractSource]:
        """Prefer the insurer's own record to the copy that came with the claim."""
        if record is not None:
            return record.text, "insurer_system"
        return (claim.policy_text, "submitted") if claim.policy_text else (None, "none")


def recorded_terms(record: PolicyRecord | None) -> PolicyTerms:
    """The terms that the insurer's system states as fields of their own.

    Its limit is the limit for damage to property and stays one: it never takes the place of the limit of the contract.
    """
    if record is None:
        return PolicyTerms()
    return PolicyTerms(start=record.start, end=record.end, deductible=record.deductible, currency=record.currency,
                       property_limit=record.property_limit)


def read_contract(output: PolicyOutput, text: str, facts: ClaimFacts, source: ContractSource,
                  recorded: PolicyTerms = PolicyTerms()) -> Coverage:
    """Keep what the contract really says, and do not let anything unconfirmed lead to coverage.

    A term that the insurer's system states counts before the same term read in the text. Where the model reports
    another value for it, quoted or not, the two sources disagree and coverage is left to the expert. Only an
    exclusion that stands in the contract, or a period in its text that leaves the event out, still denies it.

    The period of the record alone never denies a claim. Unless the dates found in the text put the event outside
    the contract as well, the expert decides.
    """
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
    read = {name: fact.value for name, fact in confirmed.items()}
    reported = {name: fact.value for name, fact in (days | sums).items()}
    stated = {name: value for name in ("start", "end", "deductible") if (value := getattr(recorded, name)) is not None}
    differing = {name for name, value in stated.items() if name in reported and reported[name] != value}
    currencies = {fact.currency for name, fact in confirmed.items() if name in sums}
    if recorded.currency:
        currencies.add(recorded.currency)
    uncertain = bool({"limit", "deductible", "exclusions"} & set(unsupported)) or len(currencies) > 1 or bool(differing)
    terms = PolicyTerms(**{**read, **stated}, currency=next(iter(currencies)) if len(currencies) == 1 else None,
                        property_limit=recorded.property_limit)
    coverage = assess_coverage(facts, terms, opinion="undetermined" if uncertain else output.opinion, clause=clause,
                               exclusions=exclusions, contract=source, unsupported=tuple(unsupported),
                               insurance_type=insurance_type)
    status, reasons = coverage.status, coverage.reasons
    if "event_outside_policy_period" in reasons and not outside(facts.event_date, read.get("start"), read.get("end")):
        status, reasons = "undetermined", ("event_outside_recorded_period",)
    elif differing and status != "not_covered":
        status, reasons = "undetermined", ()
    if differing:
        reasons = (*reasons, "contract_differs_from_record")
    return replace(coverage, status=status, reasons=reasons)


def event(facts: ClaimFacts) -> dict:
    return {"type": facts.event_type, "date": facts.event_date, "summary": facts.summary,
            "claimed_amount": facts.claimed_amount, "currency": facts.currency}
