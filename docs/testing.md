# Tests

Part of the [Insurance Assistant](../README.md). This page describes how to run every kind of test and what the last runs gave.

## Kinds of tests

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
| The MCP conformance script: its client, how it judges a run, how it starts and stops the tool | `tests/test_mcp_conformance.py` | 24 |
| Frontend components and screens | `frontend/src/test` | 61 |
| Smoke test: the whole application with two of everything, while parts of it are killed | `scripts/smoke_test.py` | separate |
| MCP conformance: the connection of the agents against the conformance tests of the protocol | `scripts/mcp_conformance.py` | separate |

No test calls a model provider: the tests use prepared model replies. Tests that need PostgreSQL, RabbitMQ, Redis or Qdrant are skipped when their server is not given, and CI gives all of them.

## How to run them

For a small synthetic retrieval smoke evaluation with the configured embedding and reranking models, run `python evaluation/evaluate_rag.py`. Without a Qdrant server, set `QDRANT_MODE=memory` and `APP_ENV=development` first. It prints per-query rankings, mean recall@3 and MRR@3; `--k` changes the cutoff. The seven examples are synthetic and are not a representative legal benchmark, so these metrics do not establish production accuracy or factual grounding. The evaluation does not call the generation API. Build a reviewed, representative set of real queries and source passages to measure production quality.

In a Python environment with the application's dependencies and PyTorch installed, run:

```sh
python -m unittest discover -s tests
```

Check the types with [Pyright](https://github.com/microsoft/pyright) 1.1.414, as CI does. `pyrightconfig.json` covers all of `App`:

```sh
pip install pyright==1.1.414
pyright
```

The account tests run on storage in memory, and the Qdrant tests in memory and on a temporary local path. To run the account tests on PostgreSQL as well, start a disposable server and set `DATABASE_TEST_URL`. Each test uses its own schema:

```powershell
docker run --rm -d --name postgres-test -e POSTGRES_PASSWORD=test -p 127.0.0.1:15432:5432 postgres:18-alpine
$env:DATABASE_TEST_URL = "postgresql://postgres:test@127.0.0.1:15432/postgres"
python -m unittest tests.users.test_accounts
docker stop postgres-test
```

The same variable runs the tests of the agents module on PostgreSQL (`python -m unittest discover -s tests/agents -t .`). They use prepared model replies and never call a provider. `REDIS_TEST_URL` does the same for the cache tests in `tests/rag/infrastructure/test_score_cache.py`.

The event tests publish, consume, retry, dead-letter and replay on a real broker, and one of them kills a worker process in the middle of an analysis. Start a disposable RabbitMQ beside the PostgreSQL server and set `RABBITMQ_TEST_URL`. The tests empty the claim queues of that broker, so never point them at one that is in use. `RABBITMQ_TEST_CONTAINER` lets one test cut every connection:

```powershell
docker run --rm -d --name rabbitmq-test --hostname rabbitmq-test -e RABBITMQ_DEFAULT_USER=test -e RABBITMQ_DEFAULT_PASS=test -p 127.0.0.1:15673:5672 rabbitmq:4.4.2-management-alpine
$env:RABBITMQ_TEST_URL = "amqp://test:test@127.0.0.1:15673/%2F"
$env:RABBITMQ_TEST_CONTAINER = "rabbitmq-test"
python -m unittest discover -s tests/agents -t .
docker stop rabbitmq-test
```

For a Qdrant server, start one and set `QDRANT_TEST_URL` (and `QDRANT_TEST_API_KEY` if it needs a key):

```powershell
docker run --rm -d --name qdrant-test -p 127.0.0.1:16333:6333 qdrant/qdrant:v1.18.0
$env:QDRANT_TEST_URL = "http://127.0.0.1:16333"
python -m unittest discover -s tests/rag/infrastructure -t . -p "test_qdrant*.py"
docker stop qdrant-test
```

The tests of the read replica need a primary with a streaming replica. Start the pair as a Compose project of its own and set both variables; without them the tests are skipped:

```powershell
$env:POSTGRES_PASSWORD = "repltest"
docker compose -p ia-repl -f docker-compose.yml -f deploy/compose/replication.yml -f deploy/compose/replication.test.yml up -d --wait postgres postgres-replica
$env:REPLICATION_PRIMARY_TEST_URL = "postgresql://insurance:repltest@127.0.0.1:55433/insurance"
$env:REPLICATION_REPLICA_TEST_URL = "postgresql://insurance:repltest@127.0.0.1:55434/insurance"
python -m unittest tests.shared.test_postgres tests.agents.infrastructure.test_postgres_analyses
docker compose -p ia-repl -f docker-compose.yml -f deploy/compose/replication.yml -f deploy/compose/replication.test.yml down --volumes
```

`python scripts/smoke_test.py --build` starts the whole application a second time under the project name `ia-smoke` with two API containers, two workers and two relays, kills and restarts parts of it and checks that no request and no claim is lost. It uses invented data, a search index of a few short invented texts (`tests/smoke/index`) and a stand-in for the model provider. `scripts/load_test.js` is a k6 load test for that stack. `python scripts/mcp_conformance.py` checks the connection of the agents to MCP servers with the conformance tests of the protocol. [docs/operations.md](operations.md#checks) describes all three.

Tests that need a server carry the `@integration` marker from `tests/integration.py`. Without the server's variable they are skipped. CI sets `INTEGRATION_TESTS_REQUIRED=1`, which turns a missing or unreachable server into a failure.

## Results of the last run

Run on 25 December 2026 on Windows 11, with Python 3.12, on the application code of this commit (commit `bc86cd3`; the commits after it changed documentation and added the MCP conformance script with its 24 tests, which the first three rows do not count). Only runs that were made are listed. No run called a model provider: the tests use prepared model replies.

| Check | Command | Result |
|---|---|---|
| Backend tests in the application image, without network and without servers | `python -m unittest discover -s tests` | 855 tests, OK. 123 skipped because they need a server, 1 expected failure |
| Backend tests with PostgreSQL 18, RabbitMQ 4.4.2, Redis 8 and Qdrant 1.18.0 | the same, with the four `*_TEST_URL` variables | 855 tests, OK. 8 skipped because they need a read replica, 1 expected failure |
| Backend tests in GitHub Actions on `main` (commit `723223b`), with the four servers and a read replica | the same, in the job `backend` | 855 tests, OK. 4 skipped, 1 expected failure |
| Backend tests with the 24 tests of the MCP conformance script, on Windows without servers | `python -m unittest discover -s tests` | 879 tests, OK. 124 skipped: 123 need a server and 1 needs Linux. 1 expected failure |
| The same in GitHub Actions on the pull request that brought the script (commit `83dec8b`) | the same, in the job `backend` | 879 tests, OK. 4 skipped, 1 expected failure |
| MCP conformance of the connection of the agents | `python scripts/mcp_conformance.py` | 6 of 6 runs passed, 14 of 14 checks |
| Types of the backend | `pyright` 1.1.414 | 0 errors |
| Frontend tests | `vitest run` | 61 tests in 6 files, passed |
| Rules of claim analysis on 7,000 invented cases | a script outside the repository | see [Limitations](claims.md#limitations) |

The expected failure is the known defect that [Limitations](claims.md#limitations) describes. Not run by hand for this commit: the tests of the read replica, `scripts/smoke_test.py`, the k6 load test, the retrieval evaluations and anything that needs a paid model. GitHub Actions ran the smoke test on the pull request that brought this code, and it passed.
