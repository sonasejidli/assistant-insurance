"""Legal Agent: what the indexed legislation says about the claim."""

from App.modules.agents.application.access import for_submitter
from App.modules.agents.application.agents.policy import event
from App.modules.agents.application.agents.session import Session
from App.modules.agents.application.outputs import LegalOutput, QuestionsOutput
from App.modules.agents.application.ports import LegalSearch
from App.modules.agents.domain.coverage import InsuranceType
from App.modules.agents.domain.legal import LegalEvidence, Passage, applies, citation, cite, legal_warnings
from App.modules.agents.domain.state import AnalysisState


PASSAGES_PER_QUESTION = 5
# The search does not know the type of the contract, so it has to return more than the passages that are used.
SEARCHED_PER_QUESTION = 20
QUESTIONS = """You prepare searches in Azerbaijani insurance legislation. Write up to three short questions, always in Azerbaijani,
whose answers matter for deciding this claim, for example on required documents, deadlines or grounds for refusal.
Ask about the type of insurance in the input. Leave out names, dates, amounts and other details of the case."""
FINDINGS = """You apply Azerbaijani insurance legislation to a claim. Use only the passages in the input.
Each passage states its law, chapter and article. Use it only when that law and chapter govern the type of insurance in the input
and the relation between the insurer and the insured. Rules on licences, supervision or another type of insurance do not count.
Each finding lists the passages it relies on, such as P1, in passage_ids and quotes the decisive words from them.
In the statement, name the law and the article and never a passage name such as P1.
Return no finding when the passages do not answer the questions. An empty list is better than a rule that does not apply."""


class LegalAgent:
    def __init__(self, search: LegalSearch):
        self.search = search

    def __call__(self, state: AnalysisState, session: Session) -> LegalEvidence:
        if state.facts is None:
            raise ValueError("The facts of the claim are missing")
        language = state.submission.language
        insurance_type = state.coverage.insurance_type if state.coverage else None
        # The submitter reads the questions and findings that the model writes from this, so it is given the reasons
        # as the submitter reads them.
        case = {"event": event(state.facts), "insurance_type": insurance_type,
                "coverage": list(for_submitter(state.coverage.reasons)) if state.coverage else []}
        questions = tuple(session.ask(QUESTIONS, case, QuestionsOutput, language=language).questions)
        passages, excluded = self._passages(questions, insurance_type)
        if not passages:
            return LegalEvidence(questions=questions, warnings=legal_warnings((), insurance_type), excluded_sources=excluded)
        texts = {name: described(passage) for name, passage in passages.items()}
        output = session.ask(FINDINGS, {**case, "questions": questions, "passages": texts}, LegalOutput, language=language)
        cited = [cite(item.statement, item.quote, item.passage_ids, passages) for item in output.findings]
        findings = tuple(item for item in cited if item)
        return LegalEvidence(findings, questions, len(cited) - len(findings), legal_warnings(findings, insurance_type), excluded)

    def _passages(self, questions: tuple[str, ...], insurance_type: InsuranceType | None) -> tuple[dict[str, Passage], tuple[str, ...]]:
        """Return the best applicable passages of each question, and the names of the sources that were left out."""
        found, excluded = {}, {}
        for question in questions:
            results = self.search.find(question, SEARCHED_PER_QUESTION)
            fitting = [passage for passage in results if applies(passage.reference, insurance_type)]
            excluded |= {passage.reference.law_name or passage.reference.document: None
                         for passage in results if not applies(passage.reference, insurance_type)}
            found |= {(passage.reference.document, passage.reference.passage_id or passage.text): passage
                      for passage in fitting[:PASSAGES_PER_QUESTION]}
        return {f"P{number}": passage for number, passage in enumerate(found.values(), 1)}, tuple(excluded)


def described(passage: Passage) -> dict[str, str | None]:
    source = passage.reference
    return {"source": citation(source), "chapter": source.chapter, "title": source.title, "text": passage.text}
