"""A claim, the replies of a model to it, and stand-ins for the adapters of the agents module."""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
import json
import re

from langgraph.checkpoint.memory import InMemorySaver

from App.modules.agents.application.agents.team import AgentTeam
from App.modules.agents.application.ports import ModelReply, Pending, PublishFailed
from App.modules.agents.domain.claim import Document, Submission
from App.modules.agents.domain.events import Delivery, envelope
from App.modules.agents.domain.state import Job
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.rag.legal_search import RagLegalSearch


POLICY = """Insurance contract. Valid from 01.01.2026 to 31.12.2026. The limit is 5 000 AZN.
The insurer covers damage to the vehicle caused by a collision. Damage caused during racing is excluded."""
CLAIM = Submission(
    description="On 12.05.2026 my car was hit in a car park in Baku. The repair costs 1 200,50 AZN. "
                "I reported it on 13.05.2026. Call me on 050 123 45 67.",
    documents=(Document("police.txt", "Police report of 12.05.2026: collision, nobody was injured."),),
    policy_text=POLICY, policy_number="P-1", language="en",
)
# What the stand-in for the insurer's system knows of the contract of that claim. Only the period that such a record
# states leads to coverage, so the claim above names a policy and FakeTools answers with this record unless a test
# gives another reply. Before the fields of the record decided, the claim carried the text of its contract only.
RECORD = {"policy_number": "P-1", "text": POLICY, "start": "2026-01-01", "end": "2026-12-31", "currency": "AZN"}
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
    """Answers a tool with the reply given for it. get_policy=None stands for a claim that no system knows."""

    def __init__(self, **results):
        self.results = {"get_policy": deepcopy(RECORD), **results}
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
    """Storage in memory. outbox holds the events that wait for the relay, and events all that were ever written."""

    def __init__(self):
        self.rows = {}
        self.outbox = []
        self.events = []
        self.receipts = set()

    def _write(self, events):
        written = [envelope(event) for event in events]
        self.outbox += written
        self.events += written

    def create(self, analysis, events=()):
        self.rows[analysis.id] = analysis
        self._write(events)

    def get(self, analysis_id):
        return self.rows.get(analysis_id)

    def find(self, *, submitted_by, status, limit):
        return [row for row in reversed(self.rows.values())
                if submitted_by in {None, row.submitted_by} and status in {None, row.status}][:limit]

    def update(self, analysis_id, status, *, expected, state=None, error=None, job=None, events=(), receipt=None):
        row = self.rows[analysis_id]
        if row.status != expected or receipt in self.receipts:
            return False
        if receipt:
            self.receipts.add(receipt)
        self.rows[analysis_id] = replace(row, status=status, state=state or row.state, error=error, job=job or row.job)
        self._write(events)
        return True

    def record_review(self, analysis_id, review, events=()):
        row = self.rows[analysis_id]
        return self.update(analysis_id, "finalizing", expected="awaiting_review", state=replace(row.state, review=review),
                           job=Job(), events=events)

    def track(self, analysis_id, job):
        self.rows[analysis_id] = replace(self.rows[analysis_id], job=job)

    def processed(self, receipt):
        return receipt in self.receipts

    @contextmanager
    def lock(self, analysis_id, *, wait=False):
        yield True


def deliver(repository, handlers, **delivery):
    """Do what the relay, the broker and a worker do together: hand every waiting event to its handler."""
    while repository.outbox:
        event = repository.outbox.pop(0)
        if handler := handlers.get(event.type):
            handler(Delivery(event, **delivery))


class MemoryOutbox:
    """Waiting events as [event, failed attempts, seconds until the next attempt]."""

    def __init__(self, *events):
        self.rows = [[event, 0, 0.0] for event in events]
        self.done = []

    @contextmanager
    def batch(self, limit):
        yield self
        self.rows = [row for row in self.rows if row[0].event_id not in self.done]

    @property
    def events(self):
        return [Pending(event, attempts) for event, attempts, wait in self.rows if wait <= 0]

    def published(self, event_id):
        self.done.append(event_id)

    def postponed(self, event_id, seconds, error):
        for row in self.rows:
            if row[0].event_id == event_id:
                row[1:] = [row[1] + 1, seconds]

    def waiting(self):
        return len(self.rows), 0.0

    def publish_unfinished(self):
        return 0


class FakePublisher:
    """Takes events, or fails for the event types listed in failing."""

    def __init__(self, *failing):
        self.failing = set(failing)
        self.published = []
        self.traces = []

    def publish(self, event, *, trace=None):
        if event.type in self.failing:
            raise PublishFailed("NackError")
        self.published.append(event)
        self.traces.append(trace)
