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

## What is done and what is not

**Done:** legal search and answers with checked citations · a modular monolith whose boundaries a test enforces · claim analysis by four agents, with the rules in code and the decision by an expert · outbox, RabbitMQ, retries and several containers of each process · an MCP client with a stand-in server · 855 backend and 61 frontend tests, green in CI.

**Not done:** accuracy on real questions is unknown · never run on a cluster · no real insurer's system, only invented data · the web form has no policy number and no file upload, so its claims all go to the expert · the MCP conformance check (pull request #7) is not merged · DeepEval left no result, and RAGAS is not implemented.

## What was measured, and why

- **BM25 settings**, to choose `k1` and `b`: nDCG@3 0.803 → 0.949, held-out 1.000 → 0.954.
- **Embedding model**, E5-large or E5-base: held-out MRR@3 0.875 against 0.812, Recall@3 equal.
- **Reranker**, does the name of the law help: right passage first in 5, then 8, then 9 of 9.
- **Retrieval on 108 and 164 labelled questions**, to compare configurations on the real texts: no final score, because the labels are drafts without an expert's approval.
- **DeepEval** (Faithfulness, Answer Relevancy, G-Eval), to score whether answers are supported and correct: no result was kept, the expected answers had no review, and the script was removed.
- **Claim rules on 7,000 invented cases**, to count wrong approvals: 10, and 37 wrong amounts.
- **Smoke test**, is anything lost when containers are killed: 47 of 47 checks, on one computer.

The first three used small synthetic sets: they show how settings were chosen, not answer quality.

## Run it

Put `OPENROUTER_API_KEY` and `POSTGRES_PASSWORD` into `App/.env`, run this, and open `http://127.0.0.1:8002/`:

```sh
docker compose --env-file App/.env build
docker compose --env-file App/.env run --rm api python -m App.prepare_index
docker compose --env-file App/.env up -d
```

Claim analysis also needs `AGENTS_ENABLED=1`, `RABBITMQ_PASSWORD` and `--profile agents`. Tests: `python -m unittest discover -s tests`. Details: [search](docs/search.md), [claims](docs/claims.md), [architecture](docs/architecture.md), [configuration](docs/configuration.md), [tests](docs/testing.md), [operations](docs/operations.md).
