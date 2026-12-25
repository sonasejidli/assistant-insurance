"""A stand-in insurer server over MCP, and what the claim agents make of its replies.

The server (server.py in this folder) holds invented data and is started as a command, as the application would start
it. Every tool is called through an MCP client over stdio and never as a Python function. No model is called: a
stand-in gives the reply that a model would give, and the agents run through the real MCP gateway of the application.

What is NOT checked here:
- Conformance of the server (npx @modelcontextprotocol/conformance server --url ...). That needs the address of an
  HTTP server, and this one speaks over stdio only. So server-initialize, ping, tools-list and
  dns-rebinding-protection were not run.
- Questions such as "when does my policy end?". No agent answers questions with these tools: the question service
  searches law texts and has no MCP tools, and the claim agents take a submitted claim.

A check marked known_defect fails today because of a defect in the application that is not fixed yet. It is kept so
that the defect is not forgotten, and it is counted as an expected failure. When the defect is fixed the run reports
an unexpected success and fails, which is the moment to remove the mark. An expected failure says only that the check
failed, not why. So what a marked check stands on is checked by an ordinary check beside it: that the agent reached
the server and read the contract.
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
import importlib.util
import json
import logging
from pathlib import Path
import sys
import unittest

import anyio
from mcp import Client, StdioServerParameters

from App.modules.agents.domain.claim import ClaimFacts, Submission
from App.modules.agents.domain.state import AnalysisState
from App.modules.agents.infrastructure.mcp.gateway import McpToolGateway
from App.modules.agents.infrastructure.mcp.servers import Servers
from tests.agents.support import FakeModel, make_team, replies


SERVER = Path(__file__).with_name("server.py")
POLICY, TEXT_ONLY_POLICY, DEDUCTIBLE_POLICY, UNKNOWN_POLICY = "AVT-0000123", "AVT-0000456", "AVT-0000789", "AVT-9999999"
CLAIM, UNKNOWN_CLAIM = "UYDURMA-0001", "UYDURMA-9999999"
# What the tools have to answer for the numbers above. The server keeps the same records in its own tables;
# a test compares the two, so that neither can change alone.
CONTRACT = {
    "policy_number": POLICY, "insurance_type": "compulsory motor third-party liability",
    "start": "2026-03-01", "end": "2027-02-28", "property_limit": "40000", "currency": "AZN", "deductible": None,
    "text": "İcbari sığorta şəhadətnaməsi № AVT-0000123. Üçüncü şəxslərin əmlakına dəyən zərər üzrə sığorta məbləği: 40 000 AZN.",
}
# A contract of which the server knows the number and the text only. Its terms stand in the text.
TEXT_ONLY = {
    "policy_number": TEXT_ONLY_POLICY,
    "text": "İcbari sığorta şəhadətnaməsi № AVT-0000456. Müqavilə 01.03.2026 tarixindən 28.02.2027 tarixinədək qüvvədədir. "
            "Üçüncü şəxslərin əmlakına dəyən zərər üzrə sığorta məbləği: 40 000 AZN.",
}
# The same kind of reply with another period, another limit and a deductible, all of them in the text.
WITH_DEDUCTIBLE = {
    "policy_number": DEDUCTIBLE_POLICY,
    "text": "Könüllü mülki məsuliyyət sığortası müqaviləsi № AVT-0000789. Müqavilə 15.05.2026 tarixindən 14.05.2027 "
            "tarixinədək qüvvədədir. Üçüncü şəxslərin əmlakına dəyən zərər üzrə sığorta məbləği: 25 000 AZN. "
            "Şərtsiz azadolma məbləği: 500 AZN.",
}
DOCUMENTS = [{"name": "Yol polisinin protokolu", "text": "12.11.2026-cı il tarixli protokol. Xəsarət alan yoxdur."},
             {"name": "Təmir smetası", "text": "Cəmi: 2 400 AZN."}]
RELATED = [{"reference": "UYDURMA-0001", "event_date": "2026-06-03", "amount": "650", "currency": "AZN", "status": "paid"}]
SECONDS = 30  # a server that does not start or does not answer is a failure, not a wait

source = None  # the file of the server as a module: its tables, read without starting it


def setUpModule():
    """The server of the MCP library changes the logging of the whole process, also when its file is only read."""
    global source
    root = logging.getLogger()
    unittest.addModuleCleanup(setattr, root, "handlers", root.handlers[:])
    unittest.addModuleCleanup(root.setLevel, root.level)
    spec = importlib.util.spec_from_file_location("demo_insurer_server", SERVER)
    source = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(source)


def known_defect(reason: str):
    """Mark a check that fails because of a defect in the application. The reason says which defect and where.

    The reason is the first line of the description, which is the line a run with -v prints for the check.
    """
    def mark(test):
        test.__doc__ = f"KNOWN DEFECT: {reason}\n\n{(test.__doc__ or '').strip()}"
        return unittest.expectedFailure(test)
    return mark


def decoded(result) -> dict:
    """A reply of a tool, read the way the gateway of the application reads it."""
    if isinstance(result.structured_content, dict):
        data = result.structured_content
    else:
        text = "".join(getattr(block, "text", "") for block in result.content)
        try:
            data = json.loads(text)
        except ValueError:
            data = {"text_reply": text}
    return {"is_error": bool(result.is_error), "data": data}


def session(*calls):
    """One MCP connection to the server over stdio. Returns the reply to every call, in order.

    A server that does not start in time raises TimeoutError here, which is an error of the test and not a reply.
    """
    async def run():
        answers = []
        with anyio.fail_after(SECONDS * (len(calls) + 1)):  # the start of the server is waited for as well
            async with Client(StdioServerParameters(command=sys.executable, args=[str(SERVER)])) as client:
                for tool, arguments in calls:
                    try:
                        with anyio.fail_after(SECONDS):
                            answers.append(decoded(await client.call_tool(tool, arguments)))
                    except Exception as exc:  # the protocol refused the call, the server ended or did not answer in time
                        answers.append({"is_error": True, "data": {}, "refused": f"{type(exc).__name__}: {exc}"})
        return answers
    return anyio.run(run)


class CorrectDataTests(unittest.TestCase):
    """Every field of the three replies against the records of the server."""

    @classmethod
    def setUpClass(cls):
        cls.policy, cls.text_only, cls.with_deductible, cls.documents, cls.related = session(
            ("get_policy", {"policy_number": POLICY}), ("get_policy", {"policy_number": TEXT_ONLY_POLICY}),
            ("get_policy", {"policy_number": DEDUCTIBLE_POLICY}),
            ("get_claim_documents", {"claim_reference": CLAIM}), ("find_related_claims", {"policy_number": POLICY}))

    def test_the_expected_records_are_the_records_of_the_server(self):
        self.assertEqual(source.POLICIES, {POLICY: CONTRACT, TEXT_ONLY_POLICY: TEXT_ONLY, DEDUCTIBLE_POLICY: WITH_DEDUCTIBLE})
        self.assertEqual(source.DOCUMENTS, {CLAIM: DOCUMENTS})
        self.assertEqual(source.CLAIMS, {POLICY: RELATED})

    def test_every_tool_answers_without_an_error(self):
        for tool, reply in (("get_policy", self.policy), ("get_policy", self.text_only), ("get_policy", self.with_deductible),
                            ("get_claim_documents", self.documents), ("find_related_claims", self.related)):
            with self.subTest(tool=tool, reply=reply["data"].get("policy_number")):
                self.assertIs(reply["is_error"], False, reply)

    def test_get_policy_equals_the_record_field_by_field(self):
        data = self.policy["data"]
        self.assertEqual(set(data), set(CONTRACT))
        for field, expected in CONTRACT.items():
            with self.subTest(field=field):
                self.assertEqual(data[field], expected)
        self.assertEqual(data["end"], "2027-02-28")
        self.assertEqual(self.text_only["data"], TEXT_ONLY)
        self.assertEqual(self.with_deductible["data"], WITH_DEDUCTIBLE)

    def test_get_claim_documents_equals_the_records_field_by_field(self):
        data = self.documents["data"]
        self.assertEqual(set(data), {"claim_reference", "documents"})
        self.assertEqual(data["claim_reference"], CLAIM)
        self.assertEqual(len(data["documents"]), len(DOCUMENTS))
        for index, document in enumerate(DOCUMENTS):
            self.assertEqual(set(data["documents"][index]), set(document))
            for field, expected in document.items():
                with self.subTest(document=index, field=field):
                    self.assertEqual(data["documents"][index][field], expected)

    def test_find_related_claims_equals_the_records_field_by_field(self):
        data = self.related["data"]
        self.assertEqual(set(data), {"policy_number", "claims"})
        self.assertEqual(data["policy_number"], POLICY)
        self.assertEqual(len(data["claims"]), len(RELATED))
        for index, claim in enumerate(RELATED):
            self.assertEqual(set(data["claims"][index]), set(claim))
            for field, expected in claim.items():
                with self.subTest(claim=index, field=field):
                    self.assertEqual(data["claims"][index][field], expected)


WRONG = [(tool, argument, kind, value)
         for tool, argument, missing in (("get_policy", "policy_number", UNKNOWN_POLICY),
                                         ("get_claim_documents", "claim_reference", UNKNOWN_CLAIM),
                                         ("find_related_claims", "policy_number", UNKNOWN_POLICY))
         for kind, value in (("does not exist", missing), ("wrong format", "abc"), ("empty", ""))]


def beyond_nothing(argument: str, value: str, data: dict) -> dict:
    """What a reply to a wrong value holds besides the value that was sent, "found": false and an empty list."""
    nothing = {argument: value, "found": False, "documents": [], "claims": []}
    return {name: content for name, content in data.items() if name not in nothing or content != nothing[name]}


class WrongValueTests(unittest.TestCase):
    """A number that does not exist, a wrong format and an empty value, for every tool."""

    @classmethod
    def setUpClass(cls):
        """For every wrong value: the reply to it, and the reply to a correct call sent afterwards on the same connection."""
        cls.replies = {(tool, kind): session((tool, {argument: value}), ("get_policy", {"policy_number": POLICY}))
                       for tool, argument, kind, value in WRONG}

    def test_no_invented_data_comes_back_for_a_wrong_value(self):
        """Passes for an error that the tool reports and for a reply that holds nothing. A call that got no answer at
        all fails: no data came back, but nothing says that none would have. Read it together with the next test."""
        for tool, argument, kind, value in WRONG:
            with self.subTest(tool=tool, value=kind):
                reply = self.replies[tool, kind][0]
                self.assertNotIn("refused", reply, f"{tool} did not answer a value that {kind}")
                self.assertTrue(reply["is_error"] or not beyond_nothing(argument, value, reply["data"]),
                                f"{tool} answered a value that {kind} with: {json.dumps(reply['data'], ensure_ascii=False)}")

    def test_the_server_keeps_working_after_a_wrong_value(self):
        for tool, _, kind, _ in WRONG:
            with self.subTest(tool=tool, value=kind):
                after = self.replies[tool, kind][1]
                self.assertIs(after["is_error"], False, after)
                self.assertEqual(after["data"], CONTRACT)


class TransportTests(unittest.TestCase):
    def test_the_server_is_started_as_a_command_and_speaks_over_stdio(self):
        text = SERVER.read_text(encoding="utf-8")
        self.assertIn('server.run("stdio")', text)
        self.assertNotIn("streamable", text)
        self.assertNotIn("http", text.replace("https://", ""))


class Recorded:
    """The MCP gateway of the application with the stand-in server, and a record of every call."""

    def __init__(self):
        servers = Servers.model_validate({"servers": {"demo-insurer": {
            "command": sys.executable, "args": [str(SERVER)], "timeout_seconds": 60,
            "tools": {"policy": ["get_policy"], "claims": ["get_claim_documents"], "risk": ["find_related_claims"]}}}})
        self.gateway, self.calls = McpToolGateway(servers=lambda: servers), []

    def call(self, agent, tool, arguments):
        entry = {"agent": agent, "tool": tool, "arguments": arguments}
        self.calls.append(entry)
        try:
            entry["reply"] = self.gateway.call(agent, tool, arguments)
        except Exception as exc:
            entry["raised"] = f"{type(exc).__name__}: {exc}"
            raise
        return entry["reply"]


CLAUSE = "Üçüncü şəxslərin əmlakına dəyən zərər"
# What a model that reads the first contract of the server carefully reports: the clause and the limit. The text
# states no dates and no deductible.
READING = {"opinion": "covered", "insurance": None, "clause": CLAUSE, "start": None, "end": None, "exclusions": [],
           "limit": {"value": "40000", "currency": "AZN", "quote": "sığorta məbləği: 40 000 AZN"}}
FACTS = ClaimFacts(summary="Yol qəzası", event_date=date(2026, 11, 12))


class Run:
    """One agent of the team run once against the stand-in server, with a stand-in for the model."""

    def __init__(self, agent, claim, facts=FACTS, **answers):
        self.tools, self.model = Recorded(), FakeModel(replies(**answers))
        state = AnalysisState(claim, None if agent == "claims" else facts)
        self.finding, self.step = make_team(self.model, tools=self.tools).run(agent, "a1", state)
        self.calls = [(call["tool"], call["arguments"]) for call in self.tools.calls]

    def given(self, name):
        """What the model was given for this kind of reply, as the JSON text it received."""
        return [json.loads(content) for kind, content in self.model.requests if kind == name]


# The period as the text of the second contract states it, with the words that state it.
PERIOD = {"start": {"value": "2026-03-01", "quote": "01.03.2026 tarixindən"}, "end": {"value": "2027-02-28", "quote": "28.02.2027 tarixinədək"}}
# Everything the third contract states, with the words that state it.
STATED = {"start": {"value": "2026-05-15", "quote": "15.05.2026 tarixindən"}, "end": {"value": "2027-05-14", "quote": "14.05.2027 tarixinədək"},
          "limit": {"value": "25000", "currency": "AZN", "quote": "sığorta məbləği: 25 000 AZN"},
          "deductible": {"value": "500", "currency": "AZN", "quote": "Şərtsiz azadolma məbləği: 500 AZN"}}


def policy_run(number=POLICY, **changes):
    return Run("policy", Submission("Yol qəzası.", policy_number=number), PolicyOutput={**READING, **changes})


class AgentTests(unittest.TestCase):
    """The claim agents call the tools with fields of a submitted claim. No model chooses a tool.

    Every agent runs once in setUpClass. The team keeps a failed tool call in the step of the agent and does not
    raise, so a run that did not reach the server shows only in the checks that look at its step.
    """

    @classmethod
    def setUpClass(cls):
        cls.known = policy_run()
        cls.unknown = policy_run(UNKNOWN_POLICY)
        cls.unnumbered = Run("policy", Submission("Yol qəzası."), PolicyOutput=READING)
        cls.claims = Run("claims", Submission("Yol qəzası.", claim_reference=CLAIM),
                         ClaimsOutput={"event_type": None, "event_date": None, "notification_date": None, "claimed_amount": None})
        cls.risk = Run("risk", Submission("Yol qəzası.", policy_number=POLICY, claim_reference="UYDURMA-NEW"),
                       facts=replace(FACTS, event_date=date(2026, 6, 3)))
        cls.deductible_not_in_text = policy_run(deductible={"value": "500", "currency": "AZN", "quote": "Azadolma məbləği: 500 AZN"})
        cls.limit_as_deductible = policy_run(deductible={"value": "40000", "currency": "AZN", "quote": "sığorta məbləği: 40 000 AZN"})
        cls.text_only = policy_run(TEXT_ONLY_POLICY, **PERIOD)
        cls.date_without_quote = policy_run(TEXT_ONLY_POLICY, **{**PERIOD, "end": {"value": "2031-01-01", "quote": "İcbari sığorta şəhadətnaməsi"}})
        cls.unsupported_deductible = policy_run(TEXT_ONLY_POLICY, **PERIOD, deductible={"value": "500", "currency": "AZN", "quote": "Azadolma məbləği: 500 AZN"})
        cls.stated = policy_run(DEDUCTIBLE_POLICY, **STATED)

    def test_every_policy_run_reached_the_server_and_read_its_contract(self):
        """What the other checks stand on, also the marked ones: a run that failed for another reason is seen here.

        The limit is what the model read in the text. It used to be a term of the finding and now stands apart as
        unverified, because only the fields of the record are terms."""
        for name, number, limit in (
                ("known", POLICY, 40000), ("deductible_not_in_text", POLICY, 40000), ("limit_as_deductible", POLICY, 40000),
                ("text_only", TEXT_ONLY_POLICY, 40000), ("date_without_quote", TEXT_ONLY_POLICY, 40000),
                ("unsupported_deductible", TEXT_ONLY_POLICY, 40000), ("stated", DEDUCTIBLE_POLICY, 25000)):
            with self.subTest(run=name):
                run = getattr(self, name)
                self.assertEqual(run.calls, [("get_policy", {"policy_number": number})])
                self.assertEqual((run.step.status, run.step.error), ("completed", None))
                self.assertEqual((run.finding.contract, run.finding.unverified.limit, run.finding.terms.currency),
                                 ("insurer_system", Decimal(limit), "AZN"))

    def test_policy_agent_asks_get_policy_for_the_number_of_the_claim(self):
        run = self.known
        self.assertEqual(run.calls, [("get_policy", {"policy_number": POLICY})])
        self.assertEqual((run.step.status, run.step.error), ("completed", None))
        self.assertEqual(run.finding.contract, "insurer_system")
        self.assertEqual([given["contract"] for given in run.given("PolicyOutput")], [CONTRACT["text"]])
        self.assertEqual((run.finding.unverified.limit, run.finding.terms.currency), (Decimal(40000), "AZN"))  # read in the text, see above

    def test_policy_agent_asks_also_for_a_number_the_insurer_does_not_know(self):
        """The server answers that it has no such contract. Whatever the agent makes of that, it assumes no contract
        and asks no model about one. Whether it fails or not is the next check."""
        run = self.unknown
        self.assertEqual([(call["tool"], call["arguments"], call.get("reply")) for call in run.tools.calls],
                         [("get_policy", {"policy_number": UNKNOWN_POLICY}, {"policy_number": UNKNOWN_POLICY, "found": False})])
        self.assertTrue(run.finding is None or (run.finding.status, run.finding.contract) == ("undetermined", "none"), run.finding)
        self.assertEqual(run.model.requests, [], "No contract was found, so there is nothing to ask a model about")

    def test_an_unknown_policy_is_reported_as_not_found_and_not_as_a_broken_tool(self):
        """Expected by the question "AVT-9999999 polisim nə vaxt bitir?": the answer says that the policy was not found.

        The agent does not fail, has no contract and names the outcome, which only the expert reads.
        """
        run = self.unknown
        self.assertEqual((run.step.status, run.step.error), ("completed", None),
                         "The policy agent failed instead of treating the policy as not found")
        self.assertEqual((run.finding.status, run.finding.reasons, run.finding.contract),
                         ("undetermined", ("policy_not_found",), "none"))

    def test_the_end_date_of_the_policy_reaches_the_policy_agent(self):
        """Expected by the question "AVT-0000123 polisim nə vaxt bitir?": 2027-02-28. The text of the contract states
        no date, so the period can only come from the fields of the record."""
        coverage = self.known.finding
        self.assertEqual((coverage.terms.start, coverage.terms.end), (date(2026, 3, 1), date(2027, 2, 28)))
        self.assertEqual((coverage.terms.property_limit, coverage.terms.deductible, coverage.terms.currency), (Decimal(40000), None, "AZN"))
        self.assertEqual((coverage.status, coverage.reasons, coverage.unsupported), ("covered", ("clause_grants_coverage",), ()))

    def test_a_contract_with_its_terms_in_the_text_only_is_shown_and_leads_to_no_coverage(self):
        """A server that knows the number and the text and nothing else. The stand-in for the model quotes the period.

        The text is read and what it says is shown as unverified. Nothing confirms it, so the claim is left to the
        expert. Before, the period quoted from the text made the claim covered."""
        run = self.text_only
        self.assertEqual(run.calls, [("get_policy", {"policy_number": TEXT_ONLY_POLICY})])
        coverage = run.finding
        self.assertEqual((coverage.status, coverage.reasons, coverage.contract, coverage.unsupported),
                         ("undetermined", ("policy_period_unknown",), "insurer_system", ()))
        self.assertEqual((coverage.terms.start, coverage.terms.end, coverage.terms.limit), (None, None, None))
        read = coverage.unverified
        self.assertEqual((read.start, read.end, read.limit, read.currency), (date(2026, 3, 1), date(2027, 2, 28), Decimal(40000), "AZN"))

    def test_without_a_policy_number_no_tool_is_called_and_no_contract_is_assumed(self):
        """Expected by the question "Polisim nə vaxt bitir?": without a number nothing is looked up."""
        run = self.unnumbered
        self.assertEqual((run.calls, run.model.requests), ([], []))
        self.assertEqual((run.finding.status, run.finding.reasons, run.finding.contract), ("undetermined", ("no_contract",), "none"))

    def test_claims_agent_gets_the_documents_of_the_claim(self):
        run = self.claims
        self.assertEqual(run.calls, [("get_claim_documents", {"claim_reference": CLAIM})])
        self.assertEqual((run.step.status, run.step.error), ("completed", None))
        self.assertEqual([{"name": item.name, "text": item.text} for item in run.finding.retrieved_documents], DOCUMENTS)
        self.assertEqual([given["documents"] for given in run.given("ClaimsOutput")], [DOCUMENTS])

    def test_risk_agent_gets_the_earlier_claims_of_the_policy(self):
        """The earlier claim of the server happened on the day of this claim, which the rules point out by its reference."""
        run = self.risk
        self.assertEqual(run.calls, [("find_related_claims", {"policy_number": POLICY})])
        self.assertEqual([call.get("reply") for call in run.tools.calls], [{"policy_number": POLICY, "claims": RELATED}])
        self.assertEqual((run.step.status, run.step.error), ("completed", None))
        kinds = {risk.kind: risk.evidence for risk in run.finding.risks}
        self.assertNotIn("related_claims_not_checked", kinds, "The risk agent could not read the reply of find_related_claims")
        self.assertEqual(kinds.get("other_claim_for_same_date"), ("UYDURMA-0001",))

    def test_a_deductible_whose_quote_is_not_in_the_contract_is_dropped(self):
        """Question "AVT-0000123 üzrə azadolma məbləğim nə qədərdir?": the contract of the server states no deductible."""
        coverage = self.deductible_not_in_text.finding
        self.assertIsNone(source.POLICIES[POLICY]["deductible"])
        self.assertIsNone(coverage.terms.deductible)
        self.assertIn("deductible", coverage.unsupported)
        self.assertEqual(coverage.status, "undetermined")

    def test_a_deductible_without_proof_leaves_the_coverage_to_the_expert(self):
        """A deductible that the contract does not state makes the reading uncertain, and that is the reason then.
        The contract beside it, read without such a deductible, used to be covered. It is left to the expert as
        well now, for another reason: its period stands in the text only."""
        self.assertEqual((self.text_only.finding.status, self.text_only.finding.reasons), ("undetermined", ("policy_period_unknown",)))
        coverage = self.unsupported_deductible.finding
        self.assertEqual((coverage.status, coverage.reasons, coverage.unsupported), ("undetermined", ("contract_unclear",), ("deductible",)))
        self.assertIsNone(coverage.terms.deductible)

    def test_a_deductible_that_the_contract_states_is_kept_as_unverified(self):
        """The third contract states its period, its limit and its deductible. Every one of them is read, so a check
        that expects no deductible elsewhere cannot pass because the agent never reads one.

        They used to be the terms of a covered claim. The server states none of them as a field, so they are shown
        as unverified now and the claim is left to the expert."""
        coverage = self.stated.finding
        self.assertEqual((coverage.status, coverage.reasons, coverage.unsupported), ("undetermined", ("policy_period_unknown",), ()))
        self.assertEqual((coverage.terms.start, coverage.terms.end, coverage.terms.limit, coverage.terms.deductible), (None, None, None, None))
        read = coverage.unverified
        self.assertEqual((read.start, read.end, read.limit, read.deductible, read.currency),
                         (date(2026, 5, 15), date(2027, 5, 14), Decimal(25000), Decimal(500), "AZN"))

    @known_defect("read_contract (App/modules/agents/application/agents/policy.py) accepts an amount when its quote "
                  "stands in the text and holds that number, whatever the quoted words are about. The sentence about "
                  "the limit is taken as proof of a deductible. Such a deductible is only shown as unverified now and "
                  "decides nothing, but the expert still reads a deductible that the contract does not state.")
    def test_the_limit_of_the_contract_is_not_taken_for_a_deductible(self):
        """The same question: no deductible may come out of a contract that states none, also when the model quotes
        the sentence about the limit for it. The same sentence still proves the limit."""
        read = self.limit_as_deductible.finding.unverified  # was the terms of the finding, which the text no longer fills
        self.assertEqual(read.limit, Decimal(40000))
        self.assertIsNone(read.deductible, f"The agent kept a deductible of {read.deductible} for a contract that states none")

    def test_an_end_date_that_its_quote_does_not_state_is_dropped(self):
        """Question "polisim nə vaxt bitir?" for the contract whose period stands in its text only: the text says
        28.02.2027, the model reports 2031-01-01 and quotes words that state no date at all.

        This was marked as a known defect: a date was kept with any quote that stood in the contract. The date is
        compared with the quoted words now, so the mark is gone."""
        coverage = self.date_without_quote.finding
        self.assertIsNone(coverage.unverified.end, f"The agent kept the end date {coverage.unverified.end}, which the quoted words do not state")
        self.assertEqual((coverage.unverified.start, coverage.terms.end), (date(2026, 3, 1), None))
        self.assertIn("end", coverage.unsupported)


if __name__ == "__main__":
    unittest.main()
