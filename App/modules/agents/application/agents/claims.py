"""Claims Agent: what happened, when, how much is claimed and what is missing."""

from App.modules.agents.application.agents.session import Session, tool_result
from App.modules.agents.application.outputs import ClaimDocuments, ClaimsOutput
from App.modules.agents.application.ports import ToolGateway
from App.modules.agents.domain.claim import ClaimFacts, Document, Submission, missing_information
from App.modules.agents.domain.grounding import quoted, quotes_amount, quotes_date
from App.modules.agents.domain.redaction import redact
from App.modules.agents.domain.state import AnalysisState


TASK = """You read insurance claims. Extract the facts of the claim from its description and documents.
event_date is the day of the damage. notification_date is the day the insurer was told. claimed_amount is the total the claimant asks for.
List documents that the text says exist or are enclosed but that are not among the document names."""


class ClaimsAgent:
    def __init__(self, tools: ToolGateway):
        self.tools = tools

    def __call__(self, state: AnalysisState, session: Session) -> ClaimFacts:
        claim = state.submission
        retrieved = self._retrieve(claim)
        documents = (*claim.documents, *retrieved)
        output = session.ask(TASK, claim_data(claim, documents), ClaimsOutput, language=claim.language)
        texts = claim_texts(claim, documents)
        supported = {name: fact.value for name in ("event_date", "notification_date")
                     if (fact := getattr(output, name)) and quotes_date(fact.quote, fact.value, texts)}
        if output.event_type and quoted(output.event_type.quote, texts):
            supported["event_type"] = output.event_type.value
        money = output.claimed_amount
        if money and quotes_amount(money.quote, money.value, texts):
            supported.update(claimed_amount=money.value, currency=money.currency)
        unsupported = tuple(name for name in ("event_type", "event_date", "notification_date", "claimed_amount")
                            if getattr(output, name) and name not in supported)
        names = tuple(item.name for item in documents)
        return ClaimFacts(
            summary=output.summary, **supported, documents=names,
            missing_documents=tuple(dict.fromkeys(output.documents_mentioned_but_not_attached)),
            missing_information=missing_information({**supported, "documents": names}),
            unsupported=unsupported, retrieved_documents=retrieved,
        )

    def _retrieve(self, claim: Submission) -> tuple[Document, ...]:
        if claim.claim_reference is None:
            return ()
        result = self.tools.call("claims", "get_claim_documents", {"claim_reference": claim.claim_reference})
        return () if result is None else tuple(tool_result("get_claim_documents", ClaimDocuments, result).documents)


def claim_data(claim: Submission, documents: tuple[Document, ...]) -> dict:
    return {"description": claim.description, "documents": [{"name": item.name, "text": item.text} for item in documents]}


def claim_texts(claim: Submission, documents: tuple[Document, ...]) -> list[str]:
    """The texts as the model saw them. Quotes are looked up here."""
    return [redact(text) for text in (claim.description, *(item.text for item in documents))]
