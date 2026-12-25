# Insurance Assistant

Answers questions about Azerbaijani insurance law from local legal texts, with the law, article and clause cited. It also prepares insurance claims for a human expert: four AI agents read the claim, code computes a recommendation, and only the expert decides.

**A portfolio project, not a real insurance system.** All claims, contracts, policies and insurer records are invented, and no answer is legal advice.

## Demo

<img src="docs/media/demo.webp" width="94%" alt="Recording of the chat: questions on insurance law, answers with their sources, a source opened as the indexed passage and as the page of the law">

The chat in 1 min 35 s, without sound: an answer names its sources, a source opens the indexed passage and the page of the law, and a question without enough evidence in the texts is not answered. To see it in full size, download [the video](docs/media/demo.mp4) (MP4, 4.5 MB).

## Architecture

### The modular monolith

<img src="docs/images/modular-monolith.png" width="94%" alt="The modular monolith: frontend, gateway, the users, agents and rag modules with their layers, and the services they use">

### How a claim is analyzed

Only the insurer's record can lead to an approval. A doubtful case goes to the expert.

<img src="docs/images/claim-analysis.png" width="72%" alt="How a claim is analyzed: claims, policy, legal and risk agents, a recommendation, and the pause for the expert">

### How the work leaves the API

<img src="docs/images/events.png" width="72%" alt="How the work leaves the API: outbox in PostgreSQL, relay, RabbitMQ queues, worker, retries and dead letters">

### Running several of each, and MCP Inspector

<img src="docs/images/scaling.png" width="57%" alt="Running several of each: frontend, gateway, stateless containers from one image, and the stateful services"> <img src="docs/images/mcp-inspector.png" width="41%" alt="MCP Inspector connected to the stand-in server, with its three tools and the reply of get_policy">

Right: the stand-in server `tests/agents/demo_insurer/server.py` answers `get_policy` in MCP Inspector.

## What is implemented, and what is not

**Implemented**

- **Legal questions** (`rag` module): BM25, vector search in Qdrant, rank fusion and a cross-encoder reranker, in a LangGraph workflow. Answers name the law, article and clause where the index knows them, and one whose source labels match no retrieved passage is rejected.
- **Claim analysis** (`agents` module): four agents in a LangGraph workflow. Code checks every quote, computes the recommendation, pauses for the expert and records the decision. Off by default.
- **Events and workers**: an outbox table in PostgreSQL, a relay, RabbitMQ queues with retries and dead letters, a worker on which a repeated event changes nothing, and a circuit breaker.
- **Insurer's system** (MCP): a client through which each agent may call only the tools listed for it, a stand-in server with invented data for the tests, and a check of the client with the protocol's conformance tests: 6 of 6 runs passed, by hand.
- **Accounts and web interface**: sign-up, sign-in and a reviewer right. A React interface with a chat whose citations open the indexed passage, and claims screens in Azerbaijani.
- **Operation**: Docker Compose, an Nginx gateway before several API containers, several workers and relays, a read replica, backups, OpenTelemetry, 14 alert rules and Kubernetes manifests.
- **Tests**: 879 backend and 61 frontend tests, a test that enforces the module boundaries, Pyright, an image scan and a smoke test, all green in GitHub Actions.

**Not done, or not known:** how often an answer is right, as no label of the real questions has an expert's approval · a cited passage is proved to exist, not to support the sentence · no real insurer's system, only invented data · the claim form has no policy number and no file upload, so its claims all go to the expert · never run on a cluster · email addresses are not verified · no test calls a real model · DeepEval left no result, and RAGAS is not implemented.

## The AI agents: current state

**Why they are here.** To prepare a claim for the expert, and to show how agents fit into a modular monolith without giving a model the decision: a model only reads and quotes, and code checks each quote and computes the recommendation.

- **Claims** extracts the event, its date, the claimed amount and the documents that are missing.
- **Policy** reads the contract and the insurer's record. Only the fields of the record decide.
- **Legal** searches the legal texts for the provisions that fit the type of insurance.
- **Risk** looks for contradictions, earlier claims of the policy and an event soon after its start.

**Do they work?** Yes, when switched on with `AGENTS_ENABLED=1`. They are off by default. In CI, 301 tests cover claim analysis with prepared model replies, and the smoke test sends claims through all four agents and the expert's decision with a stand-in model. With a real model they ran by hand on invented claims on 17 and 19 December 2026: every agent answered, and an analysis took 76 to 89 seconds. The first run showed that Legal cited laws of another type of insurance, which was fixed. The rule that only the insurer's record approves came on 25 December 2026 and has run only with prepared replies.

**Limits.** How often the agents are right was never measured. No insurer's system is connected, so no claim gets a recommendation to approve. A quote must stand in the text, but nothing checks that it means what the model says. Legal does not know whether a provision is still in force, and the Civil Code is not in the default index. Claims, contracts and documents go to the model provider: email addresses and phone, card, bank account and identity numbers are replaced first, names are not. More in [claims](docs/claims.md#limitations).

## What was measured, and why

- **BM25 settings**, to choose `k1` and `b`: nDCG@3 0.803 → 0.949, held-out 1.000 → 0.954.
- **Embedding model**, E5-large or E5-base: held-out MRR@3 0.875 against 0.812, Recall@3 equal.
- **Reranker**, does it help: right passage first in 5 of 9 without it, 8 with it, 9 when it also sees the law's name.
- **108 fixture questions**, to notice a changed ranking in CI: Recall@5 0.948, MRR@20 0.941.
- **164 real questions with draft labels**, to see what the search finds in the laws: Recall@10 0.658, MRR@20 0.531 for the fused search. Not final: no label has an expert's approval.
- **DeepEval** (Faithfulness, Answer Relevancy, G-Eval), to score whether answers are supported and correct: no result was kept, the expected answers had no review, and the script was removed.
- **Claim rules on 7,000 invented cases**, to count wrong approvals: 10, and 37 wrong amounts.
- **Smoke test**, is anything lost when containers are killed: 47 of 47 checks, on one computer.

The first four used synthetic or mostly synthetic sets, so they show how settings were chosen, not quality.

## Run it

Put `OPENROUTER_API_KEY` and `POSTGRES_PASSWORD` into `App/.env`, run this, and open `http://127.0.0.1:8002/`:

```sh
docker compose --env-file App/.env build
docker compose --env-file App/.env run --rm api python -m App.prepare_index
docker compose --env-file App/.env up -d
```

Claim analysis also needs `AGENTS_ENABLED=1`, the name of a model in `LLM_MODEL`, `RABBITMQ_PASSWORD` and `--profile agents`. Tests: `python -m unittest discover -s tests`. Details: [search](docs/search.md), [claims](docs/claims.md), [architecture](docs/architecture.md), [configuration](docs/configuration.md), [tests](docs/testing.md), [operations](docs/operations.md).
