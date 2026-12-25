# Architecture of the code

Part of the [Insurance Assistant](../README.md). This page describes how the backend is divided into modules and layers, and how it got there.

## Overview

One backend, built as a modular monolith with three modules. Claim analysis runs in the background, away from the request.

![The modular monolith](images/modular-monolith.png)

- The API saves a claim and an outbox event in one transaction and answers at once. The relay publishes the event, and a worker runs the agents.
- The agents stop before the decision. An expert approves, edits or rejects the recommendation, and only then is a decision recorded.
- The relay, the worker and RabbitMQ run only with the `agents` profile. Without it the application answers questions and searches as before.
- Modules never import each other, and dependencies inside a module point inward (presentation and infrastructure, then application, then domain). `tests/test_architecture.py` fails when an import crosses a boundary.

![How a claim is analyzed](images/claim-analysis.png)

![How the work leaves the API](images/events.png)

![Running several of each](images/scaling.png)

The four diagrams are drawn in the SVG files beside the pictures in `docs/images`.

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

The backend is a modular monolith: one deployment, split into modules that each have their own layers.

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
scripts/             Smoke test and load test of the running application, conformance check of the MCP connection
docs/operations.md   How to run, scale, fail over, update and monitor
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

Dependencies point inward: presentation and infrastructure use application and domain, application uses domain, and domain uses neither. Modules never import each other. Every module may import `shared`, so `tests/test_architecture.py` lists the technical files allowed there and fails on any other. If one module needs something from another, `bootstrap.py` passes it in. That is how `agents` gets the legal search of `rag` and the signed-in account of `users`. The worker process is built there too, by `create_worker()`. `rag/prepare_index.py` is the second public file of `rag`.

To add a module, create its folder, add it to `bootstrap.py` and register it in `PUBLIC` in `tests/test_architecture.py`. To remove one, undo the same three steps and delete its tests. The architecture test fails when an import crosses a module or layer boundary.

`rag.QuestionAnswering` holds everything one application needs: its settings, terminology, reply templates, use cases and retriever. `create_app()` builds a new one each time, so several applications can run in one process without sharing a retriever. The retriever and the Redis cache open at startup and are released at shutdown, and the cache is also released when the retriever fails to open or close. The embedding and reranker models are large and only read, so each is loaded once per process and shared. Settings come from the environment of the process, so they are the same for every application in it. Scripts and tests reach the objects of `App.main` through `evaluation/application.py`.

`tests/test_architecture.py` also checks that:

- the domain uses only listed parts of the standard library, with no dynamic imports and no file, network, database or environment access
- each storage client, model SDK and the RabbitMQ client stays in the adapter folder that owns it, so the domain and the use cases of `agents` know events and ports but no broker
- `main.py`, `bootstrap.py` and the `module.py` files it calls contain wiring only: no calculations, comparisons of values or other decisions
- every port is listed in `PORTS` with its implementation, and their members, arguments and types agree. Pyright checks the types in full.

## How the modular monolith was built

The backend began as one folder of Python files in which routes, business rules, storage and model calls were mixed. It was rebuilt in small steps, each in its own commit, without changing the API.

**1. Separate the layers** (`2a6d502`). Every file went into `domain`, `application`, `infrastructure` or `presentation`. Business rules moved out of the routes, the model client and the retriever.

**2. Enforce the layers with a test** (`436994e`). `tests/test_architecture.py` reads the imports of every file and fails when one points outward.

**3. Split the layers into modules** (`ba60ec9`). The code was divided by business capability: `users`, `rag` and a premium calculator, `premiums`, which has since been removed. Each module got its own layers. Only code that every module needs went to `shared`.

**4. Give each module one entrance** (`ba60ec9`). `module.py` builds the module and hides everything behind it. This is the one in `users`:

```python
def create_router() -> APIRouter:
    return AccountRoutes(Accounts(PostgresAccounts(database_url)), always_secure=secure_cookie).router()
```

**5. Connect the modules in one place** (`ba60ec9`). The calculator showed a legal notice that belongs to `rag`. Instead of importing `rag`, it received the function from `App/bootstrap.py`:

```python
app.include_router(users.create_router())
app.include_router(rag.create_router())
app.include_router(premiums.create_router(rag.disclaimer))
```

The architecture test now checks module boundaries as well as layers.

**6. Move the remaining rules inward** (`56be339`). The email rule, the minimum password length and the session age moved to `users/domain`, so the routes, schemas and use cases share one definition.

**7. Put storage behind a port** (`29bd7f5`). The use cases depend on an interface in `users/application/ports.py`:

```python
class AccountRepository(Protocol):
    """Opens transactions. Leaving the block commits, and an exception rolls everything back."""

    def open(self) -> AbstractContextManager[AccountStore]: ...
```

`PostgresAccounts` in `users/infrastructure` implements it. PostgreSQL replaced SQLite there, and the tests use storage in memory.

**8. Add the cache as an adapter** (`f8e1d69`). Redis keeps reranker scores. Only `rag/infrastructure/cache` uses the Redis client, and searches work without it.

**9. Pass in what was still fetched** (`32ba8d5`, `2e1cdb1`). Adapters take their configuration from the settings files instead of the environment. Use cases receive the retriever instead of getting it from a route.

**10. Remove hidden setup.** Importing the catalogs used to load the JSON files into global objects that the domain read. Now `module.py` loads the terminology and templates and passes them to the code that uses them.

To confirm that behavior stayed the same, 1,570 recorded requests were replayed after the module split and again after step 9. Both runs matched the original responses.

Run the boundary check with:

```bash
python -m unittest tests.test_architecture
```
