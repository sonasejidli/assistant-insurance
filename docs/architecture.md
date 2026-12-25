# Architecture of the code

Part of the [Insurance Assistant](../README.md). This page describes how the backend is divided into modules and layers, and how it got there.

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
scripts/             Smoke test and load test of the running application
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
