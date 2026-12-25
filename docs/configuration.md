# Configuration

Part of the [Insurance Assistant](../README.md). This page lists the settings that the README leaves out: the accounts database, the dependencies, scaling and the remaining variables. [operations.md](operations.md) is the guide for running the application.

## Getting started

### Requirements

- Docker and Docker Compose.
- An OpenRouter API key and a model available to your OpenRouter account.
- Internet access to build the image and to generate answers through OpenRouter.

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

1. Add `AGENTS_ENABLED=1`, a value for `RABBITMQ_PASSWORD` and the name of an OpenRouter model in `LLM_MODEL` to `App/.env`. The agents have no default model: without a name in `LLM_MODEL` or `AGENT_LLM_MODEL`, the API and the worker stop at startup with `AGENTS_ENABLED needs OPENROUTER_API_KEY and AGENT_LLM_MODEL or LLM_MODEL`.
2. Start the application with the `agents` profile, which adds RabbitMQ, the relay and the worker:

   ```sh
   docker compose --env-file App/.env --profile agents up -d
   ```

3. Sign up in the frontend, then let that account review claims:

   ```sh
   docker compose --env-file App/.env run --rm api python -m App.migrate --grant-reviewer expert@example.com
   ```

4. Open `http://127.0.0.1:8002/claims`, submit an invented claim and decide on it with the reviewer's account.

Without an MCP server no claim can be recommended for approval, so every claim goes to the expert. [docs/claims.md](claims.md) describes how to connect a server.

## Environment variables

Settings are read from `App/.env`, which Git ignores. Write the values without quotes and never commit them.

| Variable | Needed | Meaning |
|---|---|---|
| `OPENROUTER_API_KEY` | always | Key of the model provider, for answers and for the agents |
| `POSTGRES_PASSWORD` | always | Password of the database that Compose creates. Letters and digits |
| `LLM_MODEL`, `EMBED_MODEL`, `RERANK_MODEL` | optional | The answer model, the embedding model and the reranker. Each has a default |
| `AGENTS_ENABLED` | for claim analysis | `1` turns claim analysis on |
| `LLM_MODEL` or `AGENT_LLM_MODEL` | for claim analysis | The model of the agents. The default of the answer model does not apply to them |
| `RABBITMQ_PASSWORD` | for claim analysis | Password of the broker. Letters and digits |
| `MCP_SERVERS_FILE` | optional | JSON file with the MCP servers of an insurer. The file names the variable that holds a token and holds no secret itself |
| `LLM_GENERATION_PROVIDER`, `GEMINI_API_KEY` | optional | Answers by Gemini instead of OpenRouter |
| `LANGFUSE_TRACING_ENABLED`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | optional | Tracing without the text of requests and answers |

Compose sets the addresses of PostgreSQL, Redis, Qdrant and RabbitMQ by itself. Every other setting has a default and is listed in [docs/search.md](search.md), [docs/claims.md](claims.md) and [docs/configuration.md](configuration.md).

## Accounts database

Accounts and sessions are stored in PostgreSQL. Compose starts it with a persistent `postgres-storage` volume and runs `python -m App.migrate` before the API, which brings the tables up to date. For a standalone API, set `DATABASE_URL` (for example `postgresql://user:password@host:5432/insurance`, with special characters in the password percent-encoded) and run that command yourself. The API does not start without `DATABASE_URL`. If the database is unreachable, sign-in and sign-up fail and questions keep working.

PostgreSQL applies `POSTGRES_PASSWORD` only when it creates the volume. Changing it later also needs `ALTER USER` in the database.

Earlier versions kept accounts in a SQLite file in the `account-storage` volume. Copy them once, after the new version has started:

```sh
docker compose --env-file App/.env run --rm -v app_account-storage:/old:ro api python -m App.migrate --import-sqlite /old/accounts.sqlite3
```

Passwords and sessions keep working, and repeating the command adds nothing twice. The old volume is not changed.

To back the database up:

```sh
docker compose --env-file App/.env exec -T postgres pg_dump -U insurance insurance > accounts.sql
```

Each module keeps its own migrations, for example in `App/modules/users/infrastructure/migrations/versions/`.

## Scaling, failover and monitoring

The API, the workers and the relay keep no state of their own, so each can run in several containers. An nginx gateway on port 8000 spreads the requests over the API containers and never sends a request that changes something a second time:

```sh
docker compose --env-file App/.env --profile agents up -d --scale api=2 --scale worker=2 --scale relay=2
```

[docs/operations.md](operations.md) is the guide for running the application: scaling and the number of database connections it needs, the read replica (`deploy/compose/replication.yml`), what happens when a part fails, copies of the database and restoring one (`deploy/compose/backup.yml`), updating and rolling back, and the monitoring stack with its metrics and alerts (`deploy/compose/observability.yml`). Kubernetes manifests are in [deploy/k8s](../deploy/k8s/README.md); they are checked against the schemas and were never applied to a cluster.

| Setting | Default | Meaning |
| --- | --- | --- |
| `IMAGE_TAG` | `dev` | Tag of the image. Inside it, `APP_REVISION` names the build in telemetry and cache keys |
| `DB_POOL_SIZE` | 4 | Most PostgreSQL connections a process keeps per module |
| `DATABASE_READ_URL`, `DATABASE_READ_MAX_LAG_SECONDS` | unset, 2 | A read replica for lists of claims, and how far behind it may be. Everything else, and every decision, uses `DATABASE_URL` |
| `WORKER_QUEUES`, `EVENT_PREFETCH` | `analysis,finalization`, `AGENT_WORKERS` | The queues a worker serves and the events it holds at a time |
| `SEARCH_CACHE_TTL_SECONDS`, `SEARCH_CACHE_WAIT_SECONDS` | 300, 5 | Search results are kept in Redis under a key that names the build, the index and every retrieval setting. 0 switches it off. Without Redis every search simply runs |
| `OPENROUTER_API_BASE` | unset | Another address for the model provider of the agents: HTTPS, or a name inside the own network |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Sends traces, metrics and logs to an OpenTelemetry collector. Unset means none |
| `LOG_FORMAT` | text | `json` writes one object per line with `trace_id` and `span_id` |
| `LANGFUSE_CAPTURE_CONTENT`, `LANGFUSE_SAMPLE_RATE` | 0, 1 | Whether prompts and answers of the agents go to Langfuse (masked), and the share of runs that is sent |

`GET /livez` answers while the process runs, and `GET /readyz` answers 503 while the search index is unusable. `GET /health` is unchanged.

## Other settings

To opt in to metadata-only Langfuse tracing, set `LANGFUSE_TRACING_ENABLED=true`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and optionally an HTTPS `LANGFUSE_BASE_URL` in `App/.env`. The exporter sends stage timings, scores, source IDs, and validation outcomes. It omits raw request and answer text. With claim analysis on, each run of the agents is traced as well: one span per agent and model call with durations and token counts, and no content unless `LANGFUSE_CAPTURE_CONTENT=1` (see [docs/operations.md](operations.md#langfuse)). Configure project access and retention under the [observability deployment guidance](../evaluation/platform_readiness.md#observability-and-privacy) before enabling export.

After changing other environment settings, recreate the container to load them:

```sh
docker compose --env-file App/.env up -d --force-recreate
```

To inspect logs or stop the application:

```sh
docker compose --env-file App/.env logs -f api
docker compose --env-file App/.env down
```

## Updating dependencies

`App/requirements.txt` lists the direct dependencies and `App/requirements.lock` pins every package by version and hash. Docker and CI install only from the lock, so a rebuild keeps the same embedding behavior and index. To update packages, change `requirements.txt` if needed and regenerate the lock:

```sh
cd App
uv pip compile requirements.txt --upgrade --python-version 3.12 --python-platform x86_64-manylinux_2_28 --torch-backend cpu --generate-hashes --no-annotate --custom-compile-command "see README: Updating dependencies" -o requirements.lock
```

Use `--upgrade-package NAME` instead of `--upgrade` to change one package. A new version of torch, transformers, tokenizers or sentence-transformers needs a new index. Keep `qdrant-client` on the version of the Qdrant image in `docker-compose.yml` and `.github/workflows/regression.yml`. The images of PostgreSQL, Redis, Qdrant and RabbitMQ are pinned by digest in both files, and a test compares them.

## Security and privacy

- Keep `App/.env` and API keys private. The repository's `.gitignore` excludes environment files, but ignored files already tracked by Git remain tracked; check before pushing.
- Questions and retrieved document excerpts are sent to OpenRouter for answer generation. Do not use sensitive documents unless that data sharing is appropriate.
- Accounts exist, but questions, search and documents do not require signing in. Outside claim analysis, no role-based access control, administrative upload/re-index panel, audit log, or PII masking is implemented. Do not expose this service publicly or use it for sensitive information. Adding files and restarting the application remains a manual administrative operation.
- Events, queues and the log lines of the worker and the relay hold ids, codes and error types, never text of a claim, an email address or the address of the broker. RabbitMQ's management pages are published on this computer only. Choose a strong `RABBITMQ_PASSWORD`.
- Claim analysis sends the claim, the contract and the documents to OpenRouter. Email addresses, phone, card and account numbers, identity codes and number plates are removed first by pattern. Names, addresses and health details are not, so check that the provider may receive them. The full text is stored in PostgreSQL without a deletion period.
- Feedback collection, a reviewed production golden-question dataset, and automated RAGAS evaluation are not implemented. Citation-label validation is not a factuality evaluation.
- The example texts are test material. Review both the documents and generated answers before relying on them.
