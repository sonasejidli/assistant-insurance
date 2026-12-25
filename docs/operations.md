# Operations

How to run, scale, fail over, update, roll back and monitor the application. The [README](../README.md) explains what the application does; this page is for the person who keeps it running.

**What has been checked and how.** Everything on this page was run with Docker Compose on one computer: two API containers, two workers and two relays behind the gateway, a PostgreSQL primary with a streaming replica, Redis, RabbitMQ, Qdrant and the monitoring stack (`scripts/smoke_test.py`). Nothing here has run on a cluster, across machines or under real traffic. The Kubernetes files are checked against the schemas only. [What is not production-ready](#what-is-not-production-ready) lists the gaps.

## What runs

```
browser ── frontend (nginx) ── gateway (nginx) ──┬── api ──┐
                                                 └── api ──┤        ┌── PostgreSQL primary ──► replica (lists only)
                                                           ├────────┤── Qdrant (search index)
              relay ─┬─ reads the outbox ──────────────────┤        ├── Redis (cache only)
              relay ─┘        │ publishes                  │        └── RabbitMQ (quorum queues)
                              ▼                            │
                          RabbitMQ ── claims.analysis ─────┼── worker ─┬─ agents ── model provider
                                   └─ claims.finalization ─┘   worker ─┘
```

| Process | Command | State it keeps | Safe to run several |
| --- | --- | --- | --- |
| `api` | `uvicorn App.main:app` | None. Sessions, claims and decisions are in PostgreSQL. | Yes |
| `worker` | `python -m App.worker analysis` | None. LangGraph checkpoints are in PostgreSQL. | Yes. An event is handled once: receipt and change in one transaction. |
| `relay` | `python -m App.worker relay` | None | Yes. Each reserves its events with `FOR UPDATE SKIP LOCKED`. |
| `migrate` | `python -m App.migrate` | — | Runs once per release and ends. Never part of an API start. |
| `prepare_index` | `python -m App.prepare_index` | — | Runs once per release and ends. The API never builds the index. |
| `gateway` | nginx, built from `deploy/nginx` with its configuration inside | None | One in Compose. On Kubernetes the Service does its work. |
| `backup` | `backup.sh every`, built from `deploy/postgres`. Only with `deploy/compose/backup.yml` | The copies of the database, on its volume | One. A second one would wait for the first. |

Workers, relay and RabbitMQ belong to claim analysis and exist only with `AGENTS_ENABLED=1` and the Compose profile `agents`.

## Run

```sh
# Questions and search only
docker compose --env-file App/.env up -d --build

# First start, and after the texts or the models changed
docker compose --env-file App/.env run --rm api python -m App.prepare_index

# With claim analysis (AGENTS_ENABLED=1, RABBITMQ_PASSWORD and a model name in LLM_MODEL in App/.env)
docker compose --env-file App/.env --profile agents up -d
```

The frontend is on port 8002 and the gateway on port 8000, as the API was before. API containers publish no port of their own.

Give every release its own image tag. The tag becomes `APP_REVISION` in the image, which names the build in the telemetry and in the cache keys:

```sh
IMAGE_TAG=2026.12.1 docker compose --env-file App/.env build
IMAGE_TAG=2026.12.1 docker compose --env-file App/.env --profile agents up -d
```

Optional parts are overlays, added with `-f`:

| Overlay | Adds |
| --- | --- |
| `deploy/compose/replication.yml` | A streaming read replica; the API reads lists of claims from it |
| `deploy/compose/observability.yml` | OpenTelemetry Collector, Jaeger (port 16686) and Prometheus (port 9090), and switches the telemetry on |
| `deploy/compose/smoke.yml` | Only for `scripts/smoke_test.py` |

```sh
docker compose --env-file App/.env -f docker-compose.yml -f deploy/compose/replication.yml \
  -f deploy/compose/observability.yml --profile agents up -d
```

The replica overlay changes the start command of the primary (`pg_hba.conf` and kept WAL), so the primary restarts once when the overlay is added.

### Settings

All settings come from the environment. None is in an image. [Configuration](configuration.md#environment-variables) lists the earlier ones; these are new:

| Setting | Default | Meaning |
| --- | --- | --- |
| `IMAGE_TAG` | `dev` | Tag of the image, and `APP_REVISION` inside it |
| `DB_POOL_SIZE` | 4 | Most connections a process keeps per module, see [connections](#connections-to-postgresql) |
| `DATABASE_READ_URL` | unset | A read replica. Only lists of claims are read there |
| `DATABASE_READ_MAX_LAG_SECONDS` | 2 | A replica further behind than this is not used |
| `WORKER_QUEUES` | `analysis,finalization` | The queues a worker takes work from |
| `EVENT_PREFETCH` | `AGENT_WORKERS` | Events a worker holds at a time |
| `SEARCH_CACHE_TTL_SECONDS` | 300 | How long a search result is kept in Redis. 0 switches the cache off |
| `SEARCH_CACHE_WAIT_SECONDS` | 5 | Longest wait for the same search that already runs elsewhere |
| `OPENROUTER_API_BASE` | unset | Another address for the model provider. HTTPS, or a name inside the own network |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Where traces, metrics and logs go. Unset means no telemetry |
| `OTEL_TRACES_SAMPLER_ARG` | 1 | Share of requests that are traced (with `OTEL_TRACES_SAMPLER=parentbased_traceidratio`) |
| `OTEL_LOGS_EXPORTER` | unset | `otlp` also sends the logs to the collector |
| `LOG_FORMAT` | text | `json` writes one JSON object per line with `trace_id` and `span_id` |
| `LANGFUSE_CAPTURE_CONTENT` | 0 | 1 sends prompts and answers of the agents to Langfuse, masked. See [Langfuse](#langfuse) |
| `LANGFUSE_SAMPLE_RATE` | 1 | Share of agent runs that are sent to Langfuse |

## Scale

```sh
docker compose --env-file App/.env --profile agents up -d --scale api=3 --scale worker=4 --scale relay=2
```

- **API.** The gateway looks the service name up every five seconds, so added and removed containers are noticed without a restart. After every API container was away at once (a restore, for example), it can answer 502 for a few seconds more, until its next lookup: ask `/readyz` through the gateway before you let requests in. It leaves a container alone for ten seconds after two failures.
- **Workers.** A worker runs `AGENT_WORKERS` analyses at a time (default 2) and holds `EVENT_PREFETCH` events. To scale the two queues separately, run two groups of workers with `WORKER_QUEUES=analysis` and `WORKER_QUEUES=finalization`; the Kubernetes files do. An analysis waits for a language model most of the time, so scale by the length of `claims.analysis`, not by CPU.
- **Relay.** One is enough for throughput. A second one is there so that events keep flowing while one is replaced.
- **Gateway.** It opens a new connection to the API for every request (`keepalive 0`). On a connection that was kept open, a `POST` could leave at the moment the API closed it and was answered 502. A request that changes something is never sent twice. nginx repeats a request on another container only when the first could not be reached or answered 502 or 503, and never a `POST` that was already sent. The frontend's nginx and the Kubernetes frontend repeat nothing.

### What one container needs

Measured with `docker stats` during the smoke test on one computer (28 logical CPUs, Docker with 15.5 GiB). They are starting values.

| Container | Memory at rest | Memory at work | Start | Notes |
| --- | --- | --- | --- | --- |
| `api` | 0.9 GiB | 1.4 to 1.9 GiB | 25 s | Loads the embedding model and the reranker. A search that is not in the cache keeps four cores busy (`OMP_NUM_THREADS`). |
| `worker` | 0.9 GiB | 1.2 to 1.5 GiB | 25 s | Loads the same models for the legal search. |
| `relay` | 0.13 GiB | 0.13 GiB | a few seconds | |
| `gateway` | 25 MiB | 25 MiB | at once | |

The image holds 6.5 GB of files: 4.3 GB are the two models and 1.9 GB the Python packages. It is 3.4 GB to pull (compressed). Docker Desktop lists it with 10.2 GB because it keeps the compressed layers beside the unpacked ones. The models are in the image on purpose, so that a container starts without a download; that is also why it cannot be small.

### Connections to PostgreSQL

Every process pools its connections itself (`psycopg_pool`): one connection is kept open and up to `DB_POOL_SIZE` are opened under load. The worker also opens two connections outside the pool for every event it works on: one holds the advisory lock of the claim for the whole analysis, and one belongs to the LangGraph checkpoints.

| Process | Most connections to the primary | How |
| --- | --- | --- |
| `api` | 8 <!-- connections: api=8 --> | accounts pool 4 + claims pool 4 |
| `worker` | 8 <!-- connections: worker=8 --> | pool 4 + 2 × `AGENT_WORKERS` (2) |
| `relay` | 4 <!-- connections: relay=4 --> | pool 4 |

`max_connections` of the primary has to be at least

```
api × 8 + workers × 8 + relays × 4 + a reserve for migrations, monitoring and a person (about 10)
```

- Compose with 2 API containers, 2 workers and 1 relay: 16 + 16 + 4 = 36. The default of PostgreSQL (100) is enough.
- Measured in the smoke test with 2 of each: at most 6 per worker, 5 per API container and 3 per relay, 22 in all.
- A copy of the database ([Back up and restore](#back-up-and-restore)) uses one more while it is made, out of the reserve.
- Kubernetes at the largest numbers in `deploy/k8s` (6 API, 6 + 3 workers, 2 relays): **128** <!-- connections: primary=128 --> to the primary and **24** <!-- connections: replica=24 --> to the replica. That is more than the default of 100. Raise `max_connections` to 150, or set `DB_POOL_SIZE=2` (then 82), before scaling that far. A test compares these numbers with the settings and the manifests.

Do not put a pooler in **transaction** mode (PgBouncer `pool_mode=transaction`, or a managed proxy that works that way) in front of the workers. The advisory lock belongs to a session, and in transaction mode the next statement may run in another session, so two workers could analyze the same claim. Session mode is fine but saves nothing over the pools the application already has.

## Health

| Address | Answers | Use it for |
| --- | --- | --- |
| `GET /livez` | 200 while the process answers. Asks nothing else. | Restart decisions (liveness) |
| `GET /readyz` | 200 while the search index is usable, 503 otherwise. Names the database as `ok`, `unavailable` or `not_checked`. | Taking a container out of rotation (readiness) |
| `GET /health` | As before | The Compose health check, people |
| `GET /gateway/health` | 200 from the gateway itself | The gateway |

A database that is away does not make the API unready: questions and search still work without it, and taking every container out of rotation would turn a partial failure into a complete one.

Workers and relays have no port. They touch `/tmp/claims-worker.alive` while they are connected and working, and the health check (`python -m App.worker health`, or the check in the Compose file) fails when the file is older than a minute.

## Fail over

What happens when a part fails, and what to do. "Checked" means the smoke test or an integration test does exactly this.

| Fails | What users see | The application | You |
| --- | --- | --- | --- |
| One API container | Nothing for requests that are safe to repeat. A `POST` that the container was working on fails with 502 and is not repeated. | The gateway uses the others at once. *Checked.* | Compose restarts a crashed container; a killed one comes back with `up -d`. |
| One worker | Nothing. | Its events go back to the queue, another worker continues at the last finished agent. *Checked.* | — |
| One relay | Nothing. | Another relay publishes; a duplicate is handled once. *Checked.* | — |
| RabbitMQ | Claims and decisions are still accepted and wait. | They stay in the outbox and are published when the broker is back. *Checked.* | Bring the broker back. |
| Redis | Searches are slower. | Every search runs; the cache is used again 5 seconds after Redis is back. *Checked.* | — |
| Read replica, or it falls behind | Nothing. | Lists are read from the primary. *Checked.* | Alert `ReplicaNotUsed`. |
| PostgreSQL primary | Sign-in, claims and decisions fail with 500. Questions and search work. | Reconnects by itself; in the test it was normal 2 to 3 seconds after the server was back, at the latest after 15. *Checked with a server that is stopped for ten seconds, not with a failover to another server.* | See below. |
| Qdrant | Questions and search fail; `/readyz` answers 503. | Reconnects by itself. | Bring it back. |
| Model provider | Answers and analyses fail or wait. | Analyses are retried (10, 60, 300 seconds), then go to the dead letters; a circuit breaker stops the attempts while the provider is down. | `python -m App.worker dlq replay` when it is back. |

### High availability

Compose runs one of each stateful service on one computer. That is not high availability. For production, each needs more than one copy on more than one machine, and this is what the application expects of them:

**PostgreSQL.** Use a managed service (Amazon RDS or Aurora, Google Cloud SQL, Azure Database for PostgreSQL) or an operator on Kubernetes (CloudNativePG, Crunchy PGO) with at least one standby and automatic failover. This repository does not include Patroni or another failover manager, and the replica of the Compose overlay is **not promoted automatically**.

- `DATABASE_URL` must be an address that always leads to the current primary: the writer endpoint of the service, or the `-rw` Service of the operator. After a failover the pools reconnect by themselves within 15 seconds; requests in between fail and are not repeated.
- `DATABASE_READ_URL` is the reader endpoint. A replica that is away or more than `DATABASE_READ_MAX_LAG_SECONDS` behind is not used.
- Only lists of claims are read from the replica. Sessions, a single claim, the state of a workflow and decisions are always read from the primary, so an old copy never decides anything. A decision is checked again inside its own transaction on the primary.
- With asynchronous replication a failover can lose the last transactions that the standby had not received. For claims and decisions that is a real loss. Use synchronous replication (`synchronous_commit=on` with a synchronous standby, or the equivalent setting of the service) if that is not acceptable.
- Manual promotion of the Compose replica, for an emergency only: `docker compose exec postgres-replica pg_ctl promote -D "$PGDATA"`, then point `DATABASE_URL` at it and recreate the containers. The old primary must not come back as a primary.

**RabbitMQ.** All queues are already declared as quorum queues, so they are replicated as soon as the broker is a cluster of three nodes (managed: Amazon MQ, CloudAMQP; on Kubernetes: the RabbitMQ Cluster Operator). `RABBITMQ_URL` takes one address, so put the cluster behind one name. Publisher confirms and manual acknowledgements are in use; relays and workers reconnect by themselves.

**Redis.** It is a cache only, and nothing is lost with it. A single Redis with a restart policy is enough for correctness. For a steadier response time use a managed Redis with a replica. `REDIS_URL` takes one address; Sentinel and cluster addresses are not supported by the current client setup.

**Qdrant.** The collection is created with the defaults of the server (one shard, replication factor 1). For a cluster set `replication_factor` to 2 or more on the collection, or use Qdrant Cloud. This was not tried. The index can always be rebuilt from the texts with `prepare_index`, so a lost Qdrant means downtime, not data loss.

**Gateway.** One nginx container is a single point of failure in Compose. On Kubernetes the Service and the Ingress controller replace it.

## Back up and restore

Claims, decisions, the audit trail, accounts, sessions, the events and the progress of the agents exist only in PostgreSQL. The search index does not need a copy: `prepare_index` builds it again from the texts. Redis is a cache.

**What you get.** `deploy/compose/backup.yml` adds a container that makes a copy of the whole database every 24 hours and keeps seven days of them. A copy is one consistent moment (`pg_dump`, custom format). Before it is kept it is read back completely, and only then are older copies deleted, so a database that cannot be copied never costs the copies there are.

**What you do not get.** A restore brings back the moment of the copy. Everything after it is lost: with the defaults up to a day of claims and decisions. If that is too much, shorten the interval, and for a way back to any second use the point-in-time recovery of a managed PostgreSQL or WAL archiving (pgBackRest, Barman). Neither is part of this repository. The read replica is not a backup: a deleted row is deleted there a moment later.

```sh
C="docker compose --env-file App/.env -f docker-compose.yml -f deploy/compose/backup.yml"   # add --profile agents if you use it
$C up -d --build             # also starts the container that makes the copies
$C run --rm backup once      # a copy now, for example before an update
$C run --rm backup list
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `BACKUP_INTERVAL_HOURS` | 24 | Time between two copies. It is the most you can lose. |
| `BACKUP_KEEP_DAYS` | 7 | Copies older than this are deleted after the next good copy. |
| `BACKUP_PASSPHRASE` | unset | With it every copy is encrypted (AES-256, gpg) and can only be read with it. Keep it somewhere else than the copies: without it they are worthless. |
| `BACKUP_PATH` | the volume `postgres-backups` | A folder for the copies instead. It has to be writable by user 70. |

- **Carry the copies away.** By default they are in a Docker volume on the same computer as the database. That protects against a mistake, a bad update or a damaged table, and not against the loss of the computer or its disk. Point `BACKUP_PATH` at storage that is elsewhere, or copy the files away (`docker compose cp backup:/backups ./somewhere`).
- **A copy is as sensitive as the database.** It holds the text of every claim, e-mail addresses and the hashes of passwords. Set `BACKUP_PASSPHRASE` before copies leave the computer.
- **Watch it.** The container is `unhealthy` in `docker compose ps` when the newest copy is older than two intervals. Nothing sends that anywhere: there is no Alertmanager here.
- A copy needs one more connection to the primary while it is made, and reads without blocking writes. Do not run `migrate` at the same moment.

### Restore

Try this before you need it. Without `--replace` the copy is loaded into a new database next to the one in use, which changes nothing for the application and shows that the copy can be read and how long it takes:

```sh
$C run --rm backup restore database-20261218T011500Z.dump
```

To go back to a copy:

```sh
# 1. Stop what uses the database. PostgreSQL refuses the next step while anything is connected.
$C stop api worker relay
# 2. Load the copy and put it in the place of the database. What the database held is kept as insurance_replaced_<time>.
$C run --rm backup restore database-20261218T011500Z.dump --replace
# 3. Only with claim analysis: let the relay publish the events of unfinished analyses again.
$C run --rm relay python -m App.worker republish
# 4. Start. The migrations run first, in case the copy is from an older release.
$C up -d
# 5. When everything works, remove the old database. The restore printed its name.
$C exec postgres psql -U insurance -d postgres -c 'DROP DATABASE "insurance_replaced_<time>"'
```

What to expect afterwards:

- **Step 2 is all or nothing.** The copy is loaded into a new database first, its tables are counted, and then both names change in one transaction. If anything fails before that, the database in use is as it was. Nothing in the script deletes it; step 5 is yours.
- **Step 3 is why analyses do not get stuck.** The copy says "published" for events that the queues delivered long ago, to workers whose results are now gone. `republish` makes the relay send the event of every analysis that still runs or is being finished. An event is handled once, so sending one twice does no harm.
- Claims and decisions made after the copy are gone, and so are accounts created after it. People who signed in before the copy stay signed in.
- Events of claims that no longer exist may still be in a queue. Workers refuse them and they end among the dead letters: `python -m App.worker dlq list`. Do not replay those.
- The read replica follows the restore by itself.
- Roles and passwords of the server are not in a copy. For a new server, create the account of the application first (Compose does). Restore into the same PostgreSQL version or a newer one.
- The disk needs room for the database twice until step 5.

On Kubernetes, `deploy/k8s/backup` holds the same as a CronJob with a volume, and a template of a restore Job: see [deploy/k8s/README.md](../deploy/k8s/README.md#back-up-and-restore).

## Update and roll back

```sh
export IMAGE_TAG=2026.12.2
docker compose --env-file App/.env build
# 1. Tables. Migrations only add, so the version that still runs keeps working.
docker compose --env-file App/.env run --rm migrate
# 2. Index. Does nothing when texts, models and embedding settings did not change.
docker compose --env-file App/.env run --rm api python -m App.prepare_index
# 3. The containers.
docker compose --env-file App/.env --profile agents up -d --scale api=2 --scale worker=2
```

Compose recreates all containers of a service at the same moment, so there is a gap of about a minute while the new API containers load their models. To update without a gap, replace them one after the other (`docker stop` one, `up -d --scale`, wait for healthy, then the next) or use Kubernetes, which does that by itself. A container that is asked to stop finishes its requests first: the API within 50 seconds, a worker within `WORKER_SHUTDOWN_SECONDS` (120). What a worker does not finish is delivered again.

A message of a new release carries a `traceparent` header that an older worker ignores, so old and new containers can run side by side during an update.

**Roll back** by starting the previous tag:

```sh
IMAGE_TAG=2026.12.1 docker compose --env-file App/.env --profile agents up -d --scale api=2 --scale worker=2
```

- **Database.** Leave it. Older code ignores added columns. There is no command that takes a migration back: each migration has a `downgrade` that Alembic can run, but nothing here calls it, and it was not tried. If a migration itself is wrong, fix it with a new migration.
- **Index.** `prepare_index` builds a new collection next to the one in use and then switches an alias. The old collection stays until `prepare_index --cleanup --delete`, so do the cleanup only when the release has proven itself. The previous code finds its own index again because the name of a collection contains the fingerprint of its settings.
- **Cache.** Keys contain the release and the index, so two releases never read each other's entries. Nothing has to be flushed.
- **Claim analyses.** A release that reads the terms of the insurer's record (`get_policy` with `found`, `start`, `end`, `deductible`, `property_limit`) stores things that an older release does not know. The older release still loads and finishes such analyses, but it shows the reason `policy_not_found` to the submitter as it is, it drops `property_limit` when it saves a finding again and then recommends an amount without it, and it does not raise the risks `event_outside_recorded_period` and `contract_for_unknown_policy`. The same holds while old and new containers run side by side. The command of step 3 replaces the API and the workers at once, so that state lasts only as long as the restart. Where containers are replaced one after the other, as described above, do the API containers first and the workers after them. Before a roll back let the analyses that are running reach the review.

## Monitor

```sh
docker compose --env-file App/.env -f docker-compose.yml -f deploy/compose/observability.yml --profile agents up -d
```

Jaeger is on http://127.0.0.1:16686 and Prometheus on http://127.0.0.1:9090. Both listen on this computer only and have no sign-in. In production send the telemetry to your own collector by setting `OTEL_EXPORTER_OTLP_ENDPOINT`.

**Traces.** One trace leads from the request of the browser through the outbox, the relay and RabbitMQ to the worker and its agents, model calls and database transactions. The trace context is saved in the outbox and travels in the `traceparent` header of the message. A decision of the expert is a trace of its own and has the same `correlation_id` (the id of the analysis) as the analysis.

**Logs.** `LOG_FORMAT=json` writes one object per line with `trace_id`, `span_id` and, in workers, `correlation_id`. Use it in production: in the text format, a request that ends in an unexpected error prints the error with its text, which can hold what a person sent. In JSON only the type of the error is written.

**Request lines.** Three places write one line per request, and none writes the query string:

| Where | A line holds | Never |
| --- | --- | --- |
| API (`App.access`) | Method, route as a pattern, status, duration: `GET /claims/analyses/{analysis_id} 200 12 ms` | The query string, the values in the path, the address of the caller. Health probes write no line. |
| Gateway | Address of the caller, method, path, status, the API container that answered | The query string, the page the person came from, the browser |
| Frontend nginx | Address of the caller, method, path, status | The same |

The request log of the web server itself (uvicorn) is switched off, because it writes the query string and the caller. nginx repeats the whole first line of a request, query string included, in every message about that request (an API container that could not be reached, a body that was too large). Those messages are therefore limited to critical ones in both proxies; a failed request is still in the request line with its status, and the gateway line names the container and what it answered. An Ingress controller in front has a log of its own, which is yours to configure.

Lines about outgoing requests (`HTTP Request: POST http://qdrant:6333/...`) name the address that the application called. It puts nothing a person sent into those addresses, and keys travel in headers.

**What traces, metrics and the JSON logs never hold:** the text of a question, a claim, a contract or an answer, e-mail addresses, the query string of a request, and the text of an exception (only its type). When the reply of an MCP tool is refused, the log line `agent_tool_reply_refused` names the tool, the fields of the reply and the rules they broke (`end: date_not_iso`), never a value. Spans name the route (`POST /claims/analyses`), not the address that was asked. The telemetry that the web framework would add by itself is switched off, because it records query strings and the values of refused requests.

### Metrics and alerts

| Metric (Prometheus name) | Shows |
| --- | --- |
| `http_server_request_duration_seconds` | Requests by route, method and status: latency and error rate |
| `claims_queue_messages{queue,state}` | Events ready, in work, waiting for a retry and dead |
| `claims_events_processed_total{outcome}` | Handled, retried, dead-lettered and duplicate events |
| `claims_outbox_waiting`, `claims_outbox_lag_seconds` | Events not yet published and the age of the oldest |
| `db_replica_staleness_seconds`, `db_replica_usable`, `db_reads_total{target}` | How far the replica is behind and who answers the lists |
| `search_cache_requests_total{outcome}` | `hit`, `miss`, `shared` and `uncacheable` searches |
| `cache_failures_total` | Failed calls to Redis |
| `llm_requests_total{module,outcome}`, `llm_request_duration_seconds` | Calls of language models |
| `agents_tool_calls_total{tool,outcome}` | Calls of MCP tools. A reply that the server gave and the application refused for its form counts as `ok`; it shows in the log line `agent_tool_reply_refused` |
| `rabbitmq_*` | The broker's own numbers, scraped from RabbitMQ |

`deploy/observability/alerts.yml` holds the rules. Prometheus evaluates them; **nothing sends a notification yet**, because no Alertmanager is configured. The thresholds are starting values.

| Alert | Fires when | First look |
| --- | --- | --- |
| `ApiErrorRateHigh` | More than 5 % of the requests answer 5xx for 5 minutes | Logs of the API, `/readyz`, the database |
| `ApiSlow` | p95 of a route above 10 s for 10 minutes, `/ask` excepted because it waits for a model | CPU of the API containers; add one. A search that is not in the cache takes seconds of CPU |
| `ApiSilent` | No API reports requests | Are the containers and the collector up |
| `QueueBacklog` | More than 50 events wait | Add workers; is the model provider slow |
| `EventsRetried` | More than 10 retries in 15 minutes | `python -m App.worker status`, logs of the workers |
| `DeadLetters` | A dead-letter queue is not empty | `python -m App.worker dlq list`, then `dlq replay` |
| `OutboxLag` | The oldest unpublished event is older than a minute | Is a relay running; is RabbitMQ reachable |
| `BrokerDown` | Prometheus cannot reach RabbitMQ | The broker |
| `ReplicaNotUsed`, `ReplicaStale` | Lists are read from the primary; the replica is more than 10 s behind | Replication on the database |
| `CacheFailing` | Calls to Redis fail | Redis. Search still works |
| `SearchCacheHitRatioLow` | Fewer than 10 % hits over 30 minutes with real traffic | Expected after a release; otherwise the TTL |
| `ModelErrorRateHigh` | More than 20 % of the model calls fail | The provider, the key, the balance |
| `ToolServerFailing` | Calls of an MCP tool fail. It does not fire for replies that are refused for their form | The tool server |

### Langfuse

Langfuse shows a run of the agents as a tree: one span per agent, the model calls with duration and token counts, under the same trace id as the OpenTelemetry trace.

| Setting | Effect |
| --- | --- |
| `LANGFUSE_TRACING_ENABLED=1` with `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (HTTPS) | On. Off by default. |
| `LANGFUSE_CAPTURE_CONTENT=0` (default) | Names, durations, token counts and models only. Every prompt and answer is replaced by `[hidden]`. |
| `LANGFUSE_CAPTURE_CONTENT=1` | Prompts and answers are sent. E-mail addresses, numbers of five or more digits and codes that look like identifiers are masked, and fields that describe a person are hidden. |
| `LANGFUSE_SAMPLE_RATE` | Share of runs that are sent, 0 to 1 |

Read this before switching content on: masking by pattern does not recognize names, addresses or the story of a claim. With content on, claim text leaves the application for the Langfuse server. Decide that with whoever is responsible for data protection, and prefer a Langfuse you host yourself. The cost shown in Langfuse comes from its own price list for the model, not from the provider's invoice.

## Checks

| Check | Command | When it runs |
| --- | --- | --- |
| Unit and integration tests, including the replica and Redis-down tests | `python -B -m unittest discover -s tests` | CI, every push |
| Deployment files (Compose, gateway, backup, alert rules, Kubernetes, connection numbers) | `python -m unittest tests.test_deployment` | CI, every push |
| Compose, nginx, collector, Prometheus rules; kubeconform on the rendered manifests | job `deployment` | CI, every push |
| Image build and Trivy scan (fixable HIGH and CRITICAL, secrets) | job `images` | CI, every push |
| Smoke test | `python scripts/smoke_test.py --build --with replication,observability` | CI on pull requests and by hand |
| Load test | see below | By hand |
| MCP conformance of the connection to tool servers | `python scripts/mcp_conformance.py` | By hand |

All four images are built here and scanned: the application, the frontend, the gateway and the one that makes the copies of the database. When Trivy fails because a base image got a fix, rebuild: each Dockerfile installs the system updates of the day. The gateway used to run the nginx image as it comes, which had nine fixable HIGH findings in busybox; built this way it has none. When it names a Python package, raise it in `App/requirements.lock` ([Configuration](configuration.md#updating-dependencies)).

### Smoke test

`scripts/smoke_test.py` starts a separate Compose project (`ia-smoke`) with invented data and a stand-in for the model provider, so it costs nothing and sends nothing out. It kills an API container, a worker and a relay while requests and analyses run, stops and replaces an API container, restarts PostgreSQL, stops Redis and RabbitMQ, makes a copy of the database and restores it after data was lost, and checks after each step that nothing was lost or done twice. The last run:

Run of 19 December 2026 with `--with replication,observability`: **44 checks passed, none failed.**

| Step | Result |
| --- | --- |
| Start | 2 API containers, 2 workers and 2 relays, without root on a read-only file system; migrations ran once as a job |
| Gateway | 40 requests were answered by both API containers; a session created on one is valid on the other |
| Search cache | First search 13 s, the same search afterwards 7 ms, from either container |
| An API container is killed | 1701 requests. Of the 1697 that are safe to repeat, 0 failed; the slowest took 1.5 s. 1 search that the killed container was working on failed with 502 and was not sent again |
| An API container is stopped and replaced | 6746 requests, 2689 of them `POST`: 0 failed |
| A worker and a relay are killed during 8 analyses | All 8 claims analyzed after 36 s. Each agent ran once per claim; only the step the killed worker was in ran again (2 of 42 model calls) |
| Decisions | 8 decisions made final; a second decision is refused with 409 and one by the claimant with 403 |
| Ledger | Every claim once, one decision each, outbox and all 10 queues empty, every event handled exactly once |
| PostgreSQL away for 17 s | 6 requests that need it failed (answered 500); `/health` and `/readyz` kept answering; normal as soon as it was back; workers and relays reconnected |
| Redis stopped | Search gives the same answer; the cache is used again after Redis is back |
| RabbitMQ stopped | A claim is accepted and waits in the outbox; analyzed once the broker is back |
| Copy of the database | Made and read back in 5 s: 12 tables, with one analysis in it that no worker had started |
| Restore | After the copy an account and a claim were added and all decisions deleted. A restore under the running application was refused and changed nothing. With the application stopped, every table had the rows of the copy again; the late account and claim were gone and earlier sessions still valid; the database from before was kept under another name; the unfinished analysis was published again and analyzed; the replica followed. 40 s from stopping the application to running again |
| Read replica | Streaming; lists complete; lists still answered with the replica stopped |
| Monitoring | 11 of 11 expected metrics in Prometheus, 2536 of 2547 searches counted as cache hits, 14 alert rules loaded, one trace from the request to the worker's model calls |
| Privacy | No text of a claim, password or secret in the traces or in 24,555 log lines of all containers. A word sent in a query string is in no log; all 8,337 request lines of the API name a route and nothing else |

The run builds its search index from the few short invented texts in `tests/smoke/index`, not from the documents in the image: encoding those took a CI runner 21 minutes in one run and more than the 30 minutes that one command of the test may take in another. With the invented texts the index took 13 seconds and the whole run 7 minutes on a developer's computer. A command that takes longer than its limit is a failed check that names the command. The numbers in the table above are from an earlier run with the documents of the image. The stand-in answers every model call after one second, so the times say nothing about a real model. The database of the test is small (30 kB as a copy): the times of a copy and a restore say that the steps work, not how long they take with real data.

### MCP conformance

`scripts/mcp_conformance.py` checks the connection that the agents open to an MCP server with the conformance tests of the protocol, [`@modelcontextprotocol/conformance`](https://github.com/modelcontextprotocol/conformance) in version 0.2.0. For every run that tool starts a test server on this computer and starts the script again as the client. The client connects with `connect()` of `App/modules/agents/infrastructure/mcp/gateway.py`, the function every tool call of the agents goes through. It needs Node.js with `npx` and the Python environment of the application, and takes between a quarter of a minute and two minutes, depending on the computer. The first run downloads the tool from the npm registry, so it needs access to the internet. No server of an insurer, no model and no key is used.

```sh
python scripts/mcp_conformance.py                          # all six runs
python scripts/mcp_conformance.py --scenario tools_call --verbose
```

Run of 23 December 2026: **6 of 6 runs passed.**

| Scenario | Protocol version | Checks passed | What it looks at |
| --- | --- | --- | --- |
| `initialize` | 2025-11-25 | 1 of 1 | The handshake that opens a connection |
| `tools_call` | 2025-11-25 | 2 of 2 | A tool call after the handshake, and every message sent against the schema of the protocol |
| `tools_call` | 2026-07-28 | 2 of 2 | The same call without a handshake, as the newest version works |
| `request-metadata` | 2026-07-28 | 5 of 5 | The version header and the description of the client in every request, and the second try when the server refuses the first version |
| `http-standard-headers` | 2026-07-28 | 3 of 3 | The `Mcp-Method` and `Mcp-Name` headers of a tool call and the `Mcp-Method` header of the request for the list of tools |
| `json-schema-ref-no-deref` | 2026-07-28 | 1 of 1 | A reference to an address in the description of a tool is not fetched |

The tool calls a run passed when no check failed, also when the client sent nothing and no check ran. The script therefore asks for the number of checks in the table and fails a run that has fewer. A run that gives no result within five minutes is stopped and counts as failed; the client gives up by itself after twenty seconds.

The application is a client of MCP servers and has no MCP server of its own. The server tests of the tool (`npx @modelcontextprotocol/conformance server --url ...`) need the address of an MCP server and do not apply to the API: port 8000 has no `/mcp` route. The other client scenarios of the tool are not run. Four need a client written for them, which calls certain tools in a certain order or sends back what it received: `http-custom-headers`, `http-invalid-tool-headers`, `json-schema-2020-12-preservation` and `sep-2322-client-request-state`. The rest test what the application does not use: authorization flows, questions from the server to the user, resuming a stream and the skills extension. Also not covered by this check: a server started as a command (`command` in the servers file), the `Authorization` header, and what the gateway does with a reply. `tests/agents/infrastructure/test_mcp_gateway.py` covers those against servers of its own.

### Load test

```sh
python scripts/smoke_test.py --image-tag TAG --keep         # a stack to test against
docker run --rm -i --network ia-smoke_default -e BASE_URL=http://gateway:8000 grafana/k6:2.4.0 run - < scripts/load_test.js
docker compose -p ia-smoke down --volumes
```

It sends 20 repeated searches and 20 page requests per second and two streams of searches that were never asked before. It asks no language model.

Baseline of 18 December 2026, two API containers with `OMP_NUM_THREADS=4` on one computer with 28 logical CPUs, everything on the same machine:

| Requests | Rate | Median | p95 | Failed |
| --- | --- | --- | --- | --- |
| Repeated searches (from the cache) | 20 per second | 6 ms | 7 ms | 0 of 1,200 |
| Page requests (session, list of claims, health) | 20 per second | 7 ms | 12 ms | 0 of 1,200 |
| New searches, two at a time | as fast as they are answered | 25.6 s | 27.5 s | 0 of 6 |

**A search that is not in the cache takes 15 to 17 seconds when it runs alone and longer when several run.** Nearly all of that is the reranker (`BAAI/bge-reranker-v2-m3`) on the processor: about 0.65 s per candidate passage with four threads. This was so before the cache and is the reason for it. One API container answers about four new searches per minute. More containers help only as far as there are free processor cores (four per container); a GPU or a smaller reranker would change the number itself.

Read it as a reference for "did a change make it slower", not as a capacity statement: the load generator, the databases and the application shared one computer, and answers of a language model, which take seconds, are not part of it.

## What is not production-ready

- **Nothing ran on a cluster.** The Kubernetes files pass the schema check and the tests of this repository. Probes, memory limits, autoscaling, the KEDA trigger and the network policy have never been applied.
- **No automatic failover of PostgreSQL was exercised.** The application was tested against a restart of the primary and against a replica that lags or disappears, not against a promotion.
- **Stateful services are single in Compose**, and so is the gateway.
- **No Alertmanager.** Alerts are evaluated and shown, not delivered.
- **Langfuse was tested against the SDK with captured output, not against a Langfuse server.**
- **No rate limiting** on sign-in, questions or claims, at the gateway or in the application.
- **TLS** ends in front of the application (Ingress or your own proxy). The Compose file serves plain HTTP on the computer.
- **Backups are copies at intervals, on the same computer unless you move them.** Up to a day of work is lost with the defaults, there is no recovery to a point in time, and a failed copy shows only as an unhealthy container. A restore was exercised with Compose in the smoke test, never on a managed PostgreSQL or a cluster.
- **Old rows** in `outbox_events` and `processed_events` are never removed.
- **The baseline** is from one computer and excludes the language model.
