# Insurance Assistant

Insurance Assistant answers questions about Azerbaijani insurance law from a local collection of legal texts, and shows the law, article and clause that each answer rests on. It also prepares insurance claims for a human expert: four AI agents read the claim, the contract and the law, code computes a recommendation, and only the decision of the expert counts. Both parts work on the same problem: a language model alone invents citations and approves what it should not, so every quote, date and amount is checked in code.

**This is a portfolio project, not a real insurance system.** Every claim, contract, policy number, customer, insurer record and account in the code, the tests and the examples is invented. No data of a real person or company is used, and nothing here pays, denies or decides a real claim. The documents in `data/` are published legal and press texts (their sources are listed in `data/source-urls.md`) and are there to test the search.

**This project is not a source of legal advice.** Check answers against authoritative, up-to-date sources. [Limitations](#limitations) lists what the project does not do.

## Contents

- [Features](#features)
- [How a claim travels](#how-a-claim-travels)
- [Architecture](#architecture)
- [The decision rule](#the-decision-rule)
- [Technologies](#technologies)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [Tests](#tests)
- [Limitations](#limitations)
- [Security and privacy](#security-and-privacy)
- [More documentation](#more-documentation)

## Features

### Questions and search in legal texts

- `POST /ask` answers a question from the indexed texts, and `POST /search` returns the passages without an answer. The browser interface uses the same FastAPI endpoints.
- LangGraph retrieval runs query preprocessing, BM25, multilingual vector search, reciprocal rank fusion, cross-encoder reranking, and context selection before answer generation.
- Exact article lookup, insurance type/law/topic filters, and role-aware English/Azerbaijani query expansion.
- Azerbaijani law-aware article and clause chunks, heuristic metadata, local cross-references, and separated editorial notes.
- Answers with cited law, article, and clause where available, and warnings for certain provisions delegating details to an executive authority.
- Selectable Azerbaijani, Russian, and English responses and topic prompts for exclusions, tariffs, claims, limits, rights and duties, comparisons, and scenarios.
- Clickable citations open indexed passages in a modal, with a PDF-page link when the page can be identified.
- Text and PDF documents with several versions of one law, listed by `GET /documents`.
- Answers by an OpenRouter model, or optionally by Gemini. Optional caches in Redis for search results and reranker scores.
- Optional Langfuse tracing for search and answer generation.

Details: [docs/search.md](docs/search.md).

### Claim analysis by agents

Off by default (`AGENTS_ENABLED`). A LangGraph workflow runs four agents one after the other, and each may use only its own tools:

| Agent | What it does |
|---|---|
| **Claims** | Extracts events, dates, amounts and missing documents from the claim. |
| **Policy** | Checks the contract: the period, the terms and the exclusions. Asks the insurer's system for the record of the policy. |
| **Legal** | Searches the index of this application, only in laws that fit the type of insurance. References are copied from the index, never written by the model. |
| **Risk** | Compares everything, looks for contradictions and for earlier claims of the same policy. |

A quote, a date or an amount that the code cannot find in the text is dropped. The recommendation is computed in code, not written by a model.

### Review by an expert

- The workflow stops before the decision and waits in PostgreSQL, also across a restart.
- A reviewer sees the findings, the sources, the risks and the recommendation, and chooses `approve`, `edit` or `reject`. Only then is a decision recorded.
- Submitters do not see risk signals, the recommendation or the comment of the expert, and reviewers cannot decide on their own claims.
- The frontend has screens for all of this at `/claims`, in Azerbaijani.

### MCP integration

- The agents reach an insurer's system only through [MCP](https://modelcontextprotocol.io) servers that are listed in a JSON file. Three tools are used: `get_policy`, `get_claim_documents` and `find_related_claims`.
- Each agent may call only the tools that the file allows it, and a reply in an unexpected form is refused as a whole.
- No server is included in the application. `tests/agents/demo_insurer/server.py` is a stand-in with invented data for the tests.

Details of the agents, the review and MCP: [docs/claims.md](docs/claims.md).

### Around them

- Accounts with sign-up, sign-in and sessions in PostgreSQL. The right to review claims is given by a command.
- Events with an outbox, retries, dead letters and a circuit breaker, so that no claim and no decision is lost when a part fails.
- An Nginx gateway in front of several API containers, a read replica, backups, metrics, traces and alerts, and Kubernetes manifests: [docs/operations.md](docs/operations.md).
- Docker Compose setup with a health check.

## How a claim travels

1. **Submit.** A signed-in user sends a description, the documents as text and the contract with `POST /claims/analyses`, or through the form at `/claims`. The API answers 202 with an `id`.
2. **Save.** The API writes the claim and the event `claim.submitted` to PostgreSQL in one transaction, so neither exists without the other.
3. **Queue.** The relay publishes the event to RabbitMQ, and a worker takes it. A failed attempt is repeated after 10, 60 and 300 seconds, and agents that had finished do not run again.
4. **Claims agent.** Extracts events, dates, amounts and missing documents. With a claim reference it fetches the documents of the claim through MCP.
5. **Policy agent.** Reads the contract and, with a policy number, asks the insurer's system for the record of the policy.
6. **Legal agent.** Searches the legal texts for the provisions that fit the claim.
7. **Risk agent.** Looks for contradictions between the claim, the contract and the law, and for earlier claims of the policy.
8. **Recommendation.** Code applies [the decision rule](#the-decision-rule): approve with an amount, deny, ask the claimant for information, or leave the case open for the expert.
9. **Expert.** The workflow pauses with the status `awaiting_review`. A reviewer approves, edits or rejects with `POST /claims/analyses/{id}/decision`.
10. **Decision.** The review and the event `review.recorded` are saved in one transaction, the worker lets the workflow finish, and the decision is recorded. Nothing is paid or sent.

```mermaid
flowchart TD
    submit["1. Claim is submitted"] --> save["2. Claim and event are saved together"]
    save --> queue["3. Event goes through RabbitMQ to a worker"]
    queue --> claims["4. Claims agent: events, dates, amounts"]
    claims --> policy["5. Policy agent: contract and insurer's record"]
    policy --> legal["6. Legal agent: search in the legal texts"]
    legal --> risk["7. Risk agent: contradictions, earlier claims"]
    risk --> rule["8. Recommendation, computed in code"]
    rule --> expert{"9. Expert: approve, edit or reject"}
    expert --> decision["10. Decision is recorded"]
```

`GET /claims/analyses/{id}` shows the status, the findings, the sources, the recommendation and the decision at every step.

## Architecture

One backend, built as a modular monolith with three modules. Claim analysis runs in the background, away from the request.

```mermaid
flowchart LR
    browser([Browser]) --> frontend["Frontend<br/>React, port 8002"]
    frontend --> gateway["Gateway<br/>Nginx, port 8000"]
    gateway --> api
    subgraph api["API containers (FastAPI), one modular monolith"]
        users["users<br/>accounts, sessions"]
        rag["rag<br/>questions, search, index"]
        agents["agents<br/>claims, expert decisions"]
    end
    users --> postgres[("PostgreSQL")]
    agents --> postgres
    rag --> qdrant[("Qdrant<br/>vector index")]
    rag --> redis[("Redis<br/>score cache, optional")]
    rag --> llm{{"OpenRouter or Gemini"}}
    postgres -- outbox --> relay["Relay"]
    relay --> rabbit[("RabbitMQ")]
    rabbit --> worker["Worker<br/>LangGraph: claims, policy, legal, risk"]
    worker --> postgres
    worker --> qdrant
    worker --> llm
    worker -. "MCP, optional" .-> insurer["Insurer's system"]
```

- The API saves a claim and an outbox event in one transaction and answers at once. The relay publishes the event, and a worker runs the agents.
- The agents stop before the decision. An expert approves, edits or rejects the recommendation, and only then is a decision recorded.
- The relay, the worker and RabbitMQ run only with the `agents` profile. Without it the application answers questions and searches as before.
- Modules never import each other, and dependencies inside a module point inward (presentation and infrastructure, then application, then domain). `tests/test_architecture.py` fails when an import crosses a boundary.

[docs/architecture.md](docs/architecture.md) describes the modules and their layers, and [docs/operations.md](docs/operations.md) how to run and scale the containers.

## The decision rule

**The text can stop an approval, but it can never give one by itself. A doubtful case goes to the expert.**

- **Only the insurer's record approves.** The period, the deductible, the limit for property and the currency that decide come from the fields of the record that `get_policy` returns. Without a period in a record, no claim is found covered.
- **The text only stops.** What the model reads in the contract (period, limit, deductible) is kept apart as unverified and shown to the expert. It never approves a claim and never sets an amount. An exclusion or a denying clause whose quote stands in the contract can still lead to a recommendation to deny.
- **The model never has the last word.** Dates, limits and the recommendation are computed in code, and a decision exists only after the expert has made it.

The recommendation is one of `approve`, `deny` and `request_information`, or none. With none, the expert gets the reasons:

| Reason | When |
|---|---|
| `policy_period_unknown` | No insurer's record states the period of the contract |
| `contract_differs_from_record` | The model read another period or deductible in the text than the record states |
| `event_outside_recorded_period` | Only the period of the record leaves the event out. The record alone never denies |
| `event_date_not_confirmed` | The quote of the date does not state that day |
| `claim_exceeds_unverified_limit` | The text states a limit below the claimed amount, or in another currency |
| `claim_exceeds_property_limit` | The claim is higher than the record's limit for property. The limit never cuts an amount by itself |
| `currency_unclear` | The amount or its currency is missing, or differs from the currency of the record |
| a risk of high severity, or a contradiction of medium severity that the model found | The texts contradict each other, so the amount or the date stays open |
| `<agent>_agent_failed` | An agent failed after every attempt |

`deny` follows from a contract that does not cover the event: an exclusion or a denying clause that is quoted from it, or a period that leaves the event out by the days of the record and by the days found in the text alike. `request_information` follows from missing information or documents, or from a policy number that the insurer does not know. A recommendation to approve names the claimed amount. The deductible is never subtracted: the reason `deductible_not_subtracted` leaves it to the expert.

## Technologies

| Part | Used |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic, Uvicorn |
| Agents and retrieval workflow | LangGraph, LangChain with OpenRouter, optional Google Gen AI SDK (Gemini) |
| Search | Sentence Transformers (`intfloat/multilingual-e5-large`), a cross-encoder reranker (`BAAI/bge-reranker-v2-m3`), BM25 (`rank_bm25`), Qdrant 1.18 |
| Data | PostgreSQL 18 with Alembic migrations and psycopg 3, Redis 8 |
| Events | RabbitMQ 4.4 with pika, outbox table in PostgreSQL |
| Insurer's system | MCP Python SDK (client) |
| Frontend | React 19, TanStack Start and Router, Tailwind CSS 4, Vite, Vitest |
| Operation | Docker Compose, Nginx 1.31 gateway, OpenTelemetry, Prometheus, Jaeger, optional Langfuse, Kubernetes manifests |
| Quality | unittest, Pyright, GitHub Actions, Trivy image scan, k6 load test |

Every Python package is pinned by version and hash in `App/requirements.lock`, and the images of the servers are pinned by digest.

## Project structure

```text
App/
  main.py            ASGI entry point (uvicorn App.main:app)
  bootstrap.py       Composition root: connects the modules
  prepare_index.py   Command that prepares the vector index and cleans up old ones
  migrate.py         Command that creates and updates the database tables
  worker.py          Background processes of claim analysis: the worker, the relay and the commands for their queues
  modules/
    users/           Accounts and sessions
    rag/             Questions, search, documents and the vector index
    agents/          Claim analysis by agents with approval by an expert
  shared/            Errors, environment loading, the PostgreSQL pool and telemetry used by every module, no business logic
  config/            Terminology, reply templates and release policy (JSON)
  static/            Built-in web page
frontend/            React interface
evaluation/          Benchmarks, reviews and answer scoring
data/                Legal documents and source versions
tests/               Tests, in one folder per module and layer
deploy/              Gateway, read replica, backup, monitoring and smoke-test overlays for Compose, and Kubernetes manifests
scripts/             Smoke test and load test of the running application
docs/                Detailed documentation, see below
Dockerfile           Application image definition
docker-compose.yml   Local container configuration
```

Inside a module:

```text
module.py            Public interface. Builds the module and is the only file other code imports.
domain/              Business rules (standard library only)
application/         Use cases and the ports they depend on
infrastructure/      Adapters for storage, models and settings
presentation/        FastAPI routes and request schemas
```

## Getting started

### Requirements

- Docker and Docker Compose.
- An OpenRouter API key and a model available to your OpenRouter account.
- Internet access to build the image and to generate answers through OpenRouter.

### Environment variables

Settings are read from `App/.env`, which Git ignores. Write the values without quotes and never commit them.

| Variable | Needed | Meaning |
|---|---|---|
| `OPENROUTER_API_KEY` | always | Key of the model provider, for answers and for the agents |
| `POSTGRES_PASSWORD` | always | Password of the database that Compose creates. Letters and digits |
| `LLM_MODEL`, `EMBED_MODEL`, `RERANK_MODEL` | optional | The answer model, the embedding model and the reranker. Each has a default |
| `AGENTS_ENABLED` | for claim analysis | `1` turns claim analysis on |
| `RABBITMQ_PASSWORD` | for claim analysis | Password of the broker. Letters and digits |
| `MCP_SERVERS_FILE` | optional | JSON file with the MCP servers of an insurer. The file names the variable that holds a token and holds no secret itself |
| `LLM_GENERATION_PROVIDER`, `GEMINI_API_KEY` | optional | Answers by Gemini instead of OpenRouter |
| `LANGFUSE_TRACING_ENABLED`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | optional | Tracing without the text of requests and answers |

Compose sets the addresses of PostgreSQL, Redis, Qdrant and RabbitMQ by itself. Every other setting has a default and is listed in [docs/search.md](docs/search.md), [docs/claims.md](docs/claims.md) and [docs/configuration.md](docs/configuration.md).

### Start

1. Create `App/.env` with the two variables that are always needed:

   ```dotenv
   OPENROUTER_API_KEY=
   POSTGRES_PASSWORD=
   ```

2. From the project root, build the application, prepare the vector index and start:

   ```sh
   docker compose --env-file App/.env build
   docker compose --env-file App/.env run --rm api python -m App.prepare_index
   docker compose --env-file App/.env up -d
   ```

   The first build downloads Python dependencies and the models. Preparing the first index encodes every document and can take about 20 minutes on a CPU. Later runs reuse it.

3. Open `http://127.0.0.1:8002/` for the frontend. The previous interface remains at `http://localhost:8000/`, with interactive API documentation at `http://localhost:8000/docs` and readiness at `http://localhost:8000/health`. Startup loads the model and checks the index, which takes about 30 seconds; the frontend reports errors until the backend is ready.

To inspect logs or stop the application:

```sh
docker compose --env-file App/.env logs -f api
docker compose --env-file App/.env down
```

### Switch claim analysis on

1. Add `AGENTS_ENABLED=1` and a value for `RABBITMQ_PASSWORD` to `App/.env`.
2. Start the application with the `agents` profile, which adds RabbitMQ, the relay and the worker:

   ```sh
   docker compose --env-file App/.env --profile agents up -d
   ```

3. Sign up in the frontend, then let that account review claims:

   ```sh
   docker compose --env-file App/.env run --rm api python -m App.migrate --grant-reviewer expert@example.com
   ```

4. Open `http://127.0.0.1:8002/claims`, submit an invented claim and decide on it with the reviewer's account.

Without an MCP server no claim can be recommended for approval, so every claim goes to the expert. [docs/claims.md](docs/claims.md) describes how to connect a server.

## Tests

### Kinds

| Kind | Where | Tests |
|---|---|---|
| Search and answers: rules, use cases with prepared model replies, Qdrant, cache, routes | `tests/rag` | 354 |
| Claim analysis: rules, agents with prepared model replies, graph, events, broker, routes | `tests/agents` | 301 |
| of them: the agents against a stand-in MCP server of an insurer | `tests/agents/demo_insurer` | 22 |
| Accounts | `tests/users` | 17 |
| Database pool, telemetry and model tracing | `tests/shared` | 58 |
| Evaluation tools | `tests/evaluation_tools` | 70 |
| Architecture rules: boundaries of modules and layers | `tests/test_architecture.py` | 18 |
| Deployment files: Compose, gateway, pinned images, Kubernetes | `tests/test_deployment.py` | 37 |
| Frontend components and screens | `frontend/src/test` | 61 |
| Smoke test: the whole application with two of everything, while parts of it are killed | `scripts/smoke_test.py` | separate |

No test calls a model provider: the tests use prepared model replies. Tests that need PostgreSQL, RabbitMQ, Redis or Qdrant are skipped when their server is not given, and CI gives all of them.

### How to run

In a Python 3.12 environment with the packages of `App/requirements.lock`:

```sh
python -m unittest discover -s tests
```

The frontend tests, in `frontend/`:

```sh
bun install --frozen-lockfile
bun run test
```

[docs/testing.md](docs/testing.md) describes the type check, the tests with real servers, the smoke test, the load test and the retrieval evaluations. GitHub Actions runs the backend tests with all servers, the type check, the checks of the deployment files, the image build with a vulnerability scan, the frontend tests and, on pull requests, the smoke test (`.github/workflows/regression.yml`).

### Results

850+ backend tests. Run on 25 December 2026 on the application code of this commit, and only runs that were made are listed:

| Check | Result |
|---|---|
| Backend tests in the application image, without network and without servers | 855 tests, OK. 123 skipped because they need a server, 1 expected failure |
| Backend tests with PostgreSQL 18, RabbitMQ 4.4.2, Redis 8 and Qdrant 1.18.0 | 855 tests, OK. 8 skipped because they need a read replica, 1 expected failure |
| Backend tests in GitHub Actions on `main` (commit `723223b`), with all servers and a read replica | 855 tests, OK. 4 skipped, 1 expected failure |
| Types of the backend, Pyright 1.1.414 | 0 errors |
| Frontend tests, Vitest | 61 tests in 6 files, passed |

The expected failure is a known defect: a limit that the model reports as a deductible is shown to the expert as an unverified deductible.

### The 7,000-case comparison

The rules of claim analysis were compared once on 7,000 invented cases with prepared model replies, many of them with a deliberate mistake of the model. No model was called. The script is not part of the repository.

| Record of the insurer | Cases | Wrongly approved | Approved with a wrong amount | Left to the expert | Claimant asked | Right |
|---|---|---|---|---|---|---|
| None, or without terms | 2,800 | 0 | 0 | 1,612 | 96 | 1,092 |
| Terms agree with the contract | 1,400 | 0 | 37 | 445 | 20 | 898 |
| Terms differ from the contract | 2,800 | 10 | 0 | 1,574 | 86 | 1,130 |

The 10 wrong approvals are cases of a record that ends later than the contract, where the model did not report the period of the text. The 37 wrong amounts come from the amount and limit checks that [docs/claims.md](docs/claims.md#limitations) lists. The price of these rules is the work of the expert: more than half of all cases are left to a person, also where the model read everything correctly.

## Limitations

This is a portfolio project. It shows an architecture and its tests, and it is not fit to handle real claims.

- **The policy data is invented.** All claims, contracts, policies, customers and insurer records are invented, and the project was never run on real ones.
- **The comparison uses synthetic data.** The 7,000 cases and the evaluation sets of the search are invented or small, so their numbers say nothing about accuracy on real claims and questions.
- **The web form has no policy number.** The tools of an insurer's system are asked only for claims that arrive through the API, so every claim from the web form goes to the expert.
- **No real insurance system is connected.** No MCP server is included. The only server is a stand-in for the tests, and it was never checked against a system of an insurer.
- The record of the insurer is trusted. A wrong record can lead to a wrong recommendation, as the 10 cases above show.
- There is no file upload: documents and contracts are pasted as text.
- The legal texts in `data/` are copies that were fetched once and may be out of date.
- The type check of the frontend (`tsc --noEmit`) reports 30 errors. CI runs the frontend tests, not the type check.

The full list, with the limits of the date, amount and quote checks, is in [docs/claims.md](docs/claims.md#limitations).

## Security and privacy

- Keep `App/.env` and API keys private. The repository's `.gitignore` excludes environment files, but ignored files already tracked by Git remain tracked; check before pushing.
- Questions and retrieved document excerpts are sent to OpenRouter for answer generation. Do not use sensitive documents unless that data sharing is appropriate.
- Accounts exist, but questions, search and documents do not require signing in. Outside claim analysis, no role-based access control, administrative upload/re-index panel, audit log, or PII masking is implemented. Do not expose this service publicly or use it for sensitive information. Adding files and restarting the application remains a manual administrative operation.
- Events, queues and the log lines of the worker and the relay hold ids, codes and error types, never text of a claim, an email address or the address of the broker. RabbitMQ's management pages are published on this computer only. Choose a strong `RABBITMQ_PASSWORD`.
- Claim analysis sends the claim, the contract and the documents to OpenRouter. Email addresses, phone, card and account numbers, identity codes and number plates are removed first by pattern. Names, addresses and health details are not, so check that the provider may receive them. The full text is stored in PostgreSQL without a deletion period.
- Feedback collection, a reviewed production golden-question dataset, and automated RAGAS evaluation are not implemented. Citation-label validation is not a factuality evaluation.
- The example texts are test material. Review both the documents and generated answers before relying on them.

## More documentation

| Page | Holds |
|---|---|
| [docs/search.md](docs/search.md) | The fields of `/ask` and `/search`, retrieval and reranking settings, the index, documents and versions, the reranker cache, Gemini, the evaluation scripts |
| [docs/claims.md](docs/claims.md) | Routes of claim analysis, the agents, the tools and fields of an MCP server, events, queues and workers, the full list of limitations |
| [docs/architecture.md](docs/architecture.md) | Modules, layers, the rules that the architecture test checks, and how the modular monolith was built |
| [docs/configuration.md](docs/configuration.md) | The accounts database, scaling settings, tracing and other settings, updating dependencies |
| [docs/testing.md](docs/testing.md) | Every kind of test and how to run it, and the results of the last run |
| [docs/operations.md](docs/operations.md) | Running, scaling, failover, backup and restore, updating, monitoring |
| [deploy/k8s/README.md](deploy/k8s/README.md) | The Kubernetes manifests |
