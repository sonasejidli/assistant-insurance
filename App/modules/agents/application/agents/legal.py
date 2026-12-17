"""Legal Agent: what the indexed legislation says about the claim."""

from App.modules.agents.application.agents.policy import event
from App.modules.agents.application.agents.session import Session
from App.modules.agents.application.outputs import LegalOutput, QuestionsOutput
from App.modules.agents.application.ports import LegalSearch
from App.modules.agents.domain.legal import LegalEvidence, Passage, cite, legal_warnings
from App.modules.agents.domain.state import AnalysisState


PASSAGES_PER_QUESTION = 5
QUESTIONS = """You prepare searches in Azerbaijani insurance legislation. Write up to three short questions, always in Azerbaijani,
whose answers matter for deciding this claim, for example on required documents, deadlines or grounds for refusal.
Leave out names and other personal details."""
FINDINGS = """You apply Azerbaijani insurance legislation to a claim. Use only the passages in the input.
Each finding names the passages it relies on, such as P1, and quotes the decisive words from them.
Return no finding when the passages do not answer the questions."""


class LegalAgent:
    def __init__(self, search: LegalSearch):
        self.search = search

    def __call__(self, state: AnalysisState, session: Session) -> LegalEvidence:
        if state.facts is None:
            raise ValueError("The facts of the claim are missing")
        language = state.submission.language
        case = {"event": event(state.facts), "coverage": list(state.coverage.reasons) if state.coverage else []}
        questions = tuple(session.ask(QUESTIONS, case, QuestionsOutput, language=language).questions)
        passages = self._passages(questions)
        if not passages:
            return LegalEvidence(questions=questions, warnings=legal_warnings(()))
        texts = {name: passage.text for name, passage in passages.items()}
        output = session.ask(FINDINGS, {**case, "questions": questions, "passages": texts}, LegalOutput, language=language)
        cited = [cite(item.statement, item.quote, item.passage_ids, passages) for item in output.findings]
        findings = tuple(item for item in cited if item)
        return LegalEvidence(findings, questions, len(cited) - len(findings), legal_warnings(findings))

    def _passages(self, questions: tuple[str, ...]) -> dict[str, Passage]:
        found = {(passage.reference.document, passage.reference.passage_id or passage.text): passage
                 for question in questions for passage in self.search.find(question, PASSAGES_PER_QUESTION)}
        return {f"P{number}": passage for number, passage in enumerate(found.values(), 1)}
