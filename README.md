# Insurance Assistant

Answers questions about Azerbaijani insurance law from local legal texts, with the law, article and clause cited. It also prepares insurance claims for a human expert: four AI agents read the claim, code computes a recommendation, and only the expert decides.

**A portfolio project, not a real insurance system.** All claims, contracts, policies and insurer records are invented, and no answer is legal advice.

## Architecture

### The modular monolith

<img src="docs/images/modular-monolith.png" width="94%" alt="The modular monolith: frontend, gateway, the users, agents and rag modules with their layers, and the services they use">

### How a claim is analyzed

Only the insurer's record can lead to an approval. A doubtful case goes to the expert.

<img src="docs/images/claim-analysis.png" width="72%" alt="How a claim is analyzed: claims, policy, legal and risk agents, a recommendation, and the pause for the expert">

### How the work leaves the API

<img src="docs/images/events.png" width="72%" alt="How the work leaves the API: outbox in PostgreSQL, relay, RabbitMQ queues, worker, retries and dead letters">

### Running several of each

<img src="docs/images/scaling.png" width="60%" alt="Running several of each: frontend, gateway, stateless containers from one image, and the stateful services">

### MCP Inspector

The stand-in server `tests/agents/demo_insurer/server.py` in MCP Inspector, answering `get_policy`.

<img src="docs/images/mcp-inspector.png" width="40%" alt="MCP Inspector connected to the stand-in server, with its three tools and the reply of get_policy">

## What is implemented, and what is not

**Implemented**

- **Legal questions** (`rag` module): `POST /ask` and `POST /search`. A LangGraph workflow runs BM25, multilingual vector search in Qdrant, rank fusion and a cross-encoder reranker. Answers in Azerbaijani, Russian or English name the law, article and clause where the index knows them, and an answer whose source labels match no retrieved passage is rejected.
- **Claim analysis** (`agents` module): four agents in a LangGraph workflow. Code checks every quote, computes the recommendation, pauses for the expert and records the decision. Off by default.
- **Events and workers**: an outbox table in PostgreSQL, a relay, RabbitMQ queues with retries after 10, 60 and 300 seconds and dead letters, a worker on which a repeated event changes nothing, a circuit breaker, and commands to replay.
- **Insurer's system** (MCP): a client through which each agent may call only the tools listed for it (`get_policy`, `get_claim_documents`, `find_related_claims`). A reply in another form is refused. A stand-in server with invented data for the tests.
- **Accounts** (`users` module): sign-up, sign-in, a session cookie, and a reviewer right that a command grants.
- **Web interface**: React, with a chat whose citations open the indexed passage, sign-in, and claims screens in Azerbaijani to submit, follow and review.
- **Operation**: Docker Compose, an Nginx gateway before several API containers, several workers and relays, a read replica, backups, traces and metrics with OpenTelemetry, 14 alert rules, and Kubernetes manifests.
- **Tests**: 855 backend and 61 frontend tests, a test that enforces the module boundaries, Pyright, an image scan and a smoke test, all green in GitHub Actions.

**Not done, or not known**

- **Legal questions**: how often an answer is right is unknown, because no label of the real questions has an expert's approval. A source label proves that the passage exists, not that it supports the sentence. The legal texts were fetched once and may be out of date.
- **Claim analysis**: see the next section. A decision is only recorded: nothing is paid or sent.
- **Insurer's system**: no real server, and none is included. The conformance check (pull request #7) is not merged.
- **Accounts**: email addresses are not verified, and questions and search need no login.
- **Web interface**: the claim form has no policy number and no file upload, so its claims all go to the expert. `tsc` reports 30 type errors.
- **Operation**: everything ran on one computer, never on a cluster. One of each stateful service. Alerts are shown, not delivered. No rate limiting.
- **Tests**: no test calls a real model. DeepEval left no result, and RAGAS is not implemented.

## The AI agents: current state

**Why they are here.** To prepare a claim for the expert, and to show how agents fit into a modular monolith without giving a model the decision. A model only reads and quotes. Code checks each quote, computes the recommendation and stops for the expert.

| Agent | What it does | Tool of the insurer (MCP) |
|---|---|---|
| **Claims** | Extracts the event, its date, the claimed amount and the documents that the text mentions but that are not attached. | `get_claim_documents`, with a claim reference |
| **Policy** | Reads the contract: type of insurance, the clause that covers or denies, exclusions, period, limit and deductible. Only the fields of the insurer's record decide, and what the model reads is shown to the expert as unverified. | `get_policy`, with a policy number |
| **Legal** | Writes up to three questions, searches the legal texts with the search of the `rag` module, and states what the provisions that fit the type of insurance say. | none |
| **Risk** | Looks for statements, dates and amounts that contradict each other, and for earlier claims of the policy. Rules add signals, such as an event soon after the contract began. | `find_related_claims`, with a policy number |

A supervisor calls them in this order. A finding counts only when its quote stands in the text, and an agent that still fails after the retries leaves the case to the expert without a recommendation.

**Do they work?** Yes, when switched on. They are off unless `AGENTS_ENABLED=1` is set and Compose runs with the `agents` profile.

- **In CI.** 301 tests cover claim analysis with prepared model replies, 22 of them against the stand-in insurer's server. On every pull request the smoke test sends claims through all four agents and the expert's decision with a stand-in model, while a worker and a relay are killed.
- **With a real model, by hand.** On 17 and 19 December 2026, invented claims went through the API: every agent answered, and an analysis took 76 to 89 seconds. The first run showed that Legal cited laws of another type of insurance. That was fixed, and a test repeats the mistake.
- **Not repeated since.** The rule that only the insurer's record approves came on 25 December 2026, and that state has run only with prepared replies.

**Limits**

- **Accuracy is unknown.** How often the agents read a claim correctly was never measured. The comparison on 7,000 invented cases used prepared replies, so it measures the rules and not a model.
- **No insurer's system.** No server is included, and without a record no claim gets a recommendation to approve.
- **A quote is not understanding.** A quote must stand in the text, but nothing checks that it means what the model says.
- **Law.** Legal knows only the indexed texts and not whether a provision is still in force, so the expert is warned. For a voluntary motor contract it found no fitting provision in the run of 17 December: the Civil Code is not in the default index.
- **Privacy.** Every analysis sends the claim, the contract and the documents to the model provider, usually in five model calls. Email addresses and phone, card, bank account and identity numbers are replaced first. Names are not.
- **Assumption.** The 30 days that count as soon after the contract began (`AGENT_EARLY_CLAIM_DAYS`) were never confirmed by a business.

The rules and their known wrong results are in [claims](docs/claims.md#the-decision-rule).

## What was measured, and why

- **BM25 settings**, to choose `k1` and `b`: nDCG@3 0.803 → 0.949, held-out 1.000 → 0.954.
- **Embedding model**, E5-large or E5-base: held-out MRR@3 0.875 against 0.812, Recall@3 equal.
- **Reranker**, does it help, and does the name of the law help it: the right passage came first in 5 of 9 without it, in 8 with it, and in 9 when it also sees the name of the law.
- **Retrieval on a fixture of 108 labelled questions**, to compare configurations and to notice a changed ranking in CI: Recall@5 0.948, MRR@20 0.941.
- **Retrieval on the real texts, 164 questions with draft labels**, to see what the search finds in the indexed laws: Recall@10 0.658 and MRR@20 0.531 for the fused search, over the 150 questions that have a labelled passage. Not a final score, because no label has an expert's approval.
- **DeepEval** (Faithfulness, Answer Relevancy, G-Eval), to score whether answers are supported and correct: no result was kept, the expected answers had no review, and the script was removed.
- **Claim rules on 7,000 invented cases**, to count wrong approvals: 10, and 37 wrong amounts.
- **Smoke test**, is anything lost when containers are killed: 47 of 47 checks, on one computer.

The first four used sets that are synthetic, or mostly so: they show how settings were chosen, not answer quality.

## Run it

Put `OPENROUTER_API_KEY` and `POSTGRES_PASSWORD` into `App/.env`, run this, and open `http://127.0.0.1:8002/`:

```sh
docker compose --env-file App/.env build
docker compose --env-file App/.env run --rm api python -m App.prepare_index
docker compose --env-file App/.env up -d
```

Claim analysis also needs `AGENTS_ENABLED=1`, the name of a model in `LLM_MODEL`, `RABBITMQ_PASSWORD` and `--profile agents`. Tests: `python -m unittest discover -s tests`. Details: [search](docs/search.md), [claims](docs/claims.md), [architecture](docs/architecture.md), [configuration](docs/configuration.md), [tests](docs/testing.md), [operations](docs/operations.md).
