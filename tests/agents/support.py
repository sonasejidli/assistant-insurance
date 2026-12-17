"""A claim, the replies of a model to it, and stand-ins for the adapters of the agents module."""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
import json
import re

from langgraph.checkpoint.memory import InMemorySaver

from App.modules.agents.application.agents.team import AgentTeam
from App.modules.agents.application.ports import ModelReply
from App.modules.agents.domain.claim import Document, Submission
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.rag.legal_search import RagLegalSearch


POLICY = """Insurance contract. Valid from 01.01.2026 to 31.12.2026. The limit is 5 000 AZN.
The insurer covers damage to the vehicle caused by a collision. Damage caused during racing is excluded."""
CLAIM = Submission(
    description="On 12.05.2026 my car was hit in a car park in Baku. The repair costs 1 200,50 AZN. "
                "I reported it on 13.05.2026. Call me on 050 123 45 67.",
    documents=(Document("police.txt", "Police report of 12.05.2026: collision, nobody was injured."),),
    policy_text=POLICY, language="en",
)
HIT = {"doc": "law.pdf", "text": "58.1. The insurer pays after it receives the police report.",
       "metadata": {"chunk_id": "passage-1", "law_name": "Insurance activity", "law_number": "1-Q", "article_number": "58",
                    "clause": "58.1", "page_number": 34, "is_current": None, "legal_document_type": "law", "insurance_type": None,
                    "chapter": {"number": "5", "title": "Payment"}, "article_title": "Documents"}}
REPLIES = {
    "ClaimsOutput": {
        "summary": "A parked car was damaged.",
        "event_type": {"value": "collision", "quote": "my car was hit in a car park"},
        "event_date": {"value": "2026-05-12", "quote": "On 12.05.2026"},
        "notification_date": {"value": "2026-05-13", "quote": "I reported it on 13.05.2026"},
        "claimed_amount": {"value": "1200.50", "currency": "azn", "quote": "The repair costs 1 200,50 AZN"},
        "documents_mentioned_but_not_attached": []},
    "PolicyOutput": {
        "opinion": "covered", "insurance": {"value": "voluntary", "quote": "Insurance contract."}, "clause": "The insurer covers damage to the vehicle caused by a collision.",
        "start": {"value": "2026-01-01", "quote": "Valid from 01.01.2026"},
        "end": {"value": "2026-12-31", "quote": "to 31.12.2026"},
        "limit": {"value": 5000, "currency": "AZN", "quote": "The limit is 5 000 AZN"},
        "exclusions": [{"quote": "Damage caused during racing is excluded.", "explanation": "Nobody raced.", "applies": False}]},
    "QuestionsOutput": {"questions": ["Hansı sənədlər tələb olunur?"]},
    "LegalOutput": {"findings": [{"statement": "A police report is needed.", "quote": "after it receives the police report",
                                  "passage_ids": ["P1"]}]},
    "RisksOutput": {"risks": []},
}


def replies(**changes):
    """The replies above with some fields replaced, for example replies(PolicyOutput={"clause": None})."""
    result = deepcopy(REPLIES)
    for name, fields in changes.items():
        result[name].update(fields)
    return result


class FakeModel:
    """Answers with the reply for the requested schema. An exception in its place is raised."""

    def __init__(self, answers=None):
        self.answers = answers or replies()
        self.requests = []

    def generate(self, system, content):
        name = re.findall(r'"title": "(\w+Output)"', system)[-1]
        self.requests.append((name, content))
        answer = self.answers[name]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return ModelReply(answer if isinstance(answer, str) else json.dumps(answer), 100, 20)

    @property
    def names(self):
        return [name for name, _ in self.requests]


class FakeTools:
    def __init__(self, **results):
        self.results = results
        self.calls = []

    def call(self, agent, tool, arguments):
        self.calls.append((agent, tool, arguments))
        result = self.results.get(tool)
        if isinstance(result, Exception):
            raise result
        return result


class FakeSearch:
    def __init__(self, *hits):
        self.hits = list(hits)
        self.questions = []

    def __call__(self, question, limit):
        self.questions.append((question, limit))
        return {"hits": self.hits}


def make_team(model=None, tools=None, search=None, log=None, early_claim_days=30):
    return AgentTeam(model or FakeModel(), RagLegalSearch(search or FakeSearch(HIT)), tools or FakeTools(), log or (lambda *_: None),
                     lambda: early_claim_days)


def make_workflow(team=None, saver=None):
    saver = saver or InMemorySaver()
    return LangGraphWorkflow(team or make_team(), lambda: nullcontext(saver))


class MemoryAnalyses:
    def __init__(self):
        self.rows = {}

    def create(self, analysis):
        self.rows[analysis.id] = analysis

    def get(self, analysis_id):
        return self.rows.get(analysis_id)

    def find(self, *, submitted_by, status, limit):
        return [row for row in reversed(self.rows.values())
                if submitted_by in {None, row.submitted_by} and status in {None, row.status}][:limit]

    def update(self, analysis_id, status, *, expected, state=None, error=None):
        row = self.rows[analysis_id]
        if row.status != expected:
            return False
        self.rows[analysis_id] = replace(row, status=status, state=state or row.state, error=error)
        return True

    def record_review(self, analysis_id, review):
        row = self.rows[analysis_id]
        return self.update(analysis_id, "finalizing", expected="awaiting_review", state=replace(row.state, review=review))

    def unfinished(self):
        return [(row.id, row.status) for row in self.rows.values() if row.status in {"running", "finalizing"}]

    @contextmanager
    def lock(self, analysis_id, *, wait=False):
        yield True
