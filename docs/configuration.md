# Configuration

Part of the [Insurance Assistant](../README.md). This page lists the settings that the README leaves out: the accounts database, the dependencies, scaling and the remaining variables. [operations.md](operations.md) is the guide for running the application.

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
