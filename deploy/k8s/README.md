# Kubernetes manifests

Optional. Docker Compose stays the way to run the application on one computer; these files are for when it has to run on a cluster. They are rendered and checked against the Kubernetes schemas in CI. **They have never been applied to a cluster**, so treat the numbers in them as starting values.

```
deploy/k8s/
  base/                 API, workers per queue, relay, frontend, Ingress, policies, settings
  jobs/                 migrate and prepare-index, run once per release before the rollout
  backup/               optional: a copy of the database every night, and a template of a restore
  overlays/keda/        base + workers scaled by queue length (needs KEDA)
  overlays/example/     what an installation sets: images, host, settings
  secret.example.yaml   the keys of the Secret; never applied by kustomize
```

## What is not here

PostgreSQL, Redis, RabbitMQ and Qdrant are not deployed by these files. Use a managed service or an operator for each and put their addresses into the ConfigMap and the Secret. [docs/operations.md](../../docs/operations.md#high-availability) says what each of them has to provide.

## What runs

| Workload | Replicas | Scaled by | Notes |
| --- | --- | --- | --- |
| `api` | 2 to 6 | HorizontalPodAutoscaler, CPU 70 % | Readiness `/readyz`, liveness `/livez`. One container is replaced at a time and the old one finishes its requests. |
| `worker-analysis` | 0 in the base; 1 to 6 with KEDA | length of `claims.analysis` | Runs the agents. `WORKER_QUEUES=analysis`. |
| `worker-finalization` | 0 in the base; 1 to 3 with KEDA | length of `claims.finalization` | Makes decisions final. `WORKER_QUEUES=finalization`. |
| `relay` | 0 in the base; 2 in the example | by hand | Several are safe. |
| `frontend` | 2 | by hand | Serves the pages and hands `/api/` to the `api` Service. Never repeats a request. |

Claim analysis is off in the base (`AGENTS_ENABLED=0`), so its three workloads have no replicas there. The example overlay switches it on.

The Service spreads requests over the API containers that are ready, so there is no gateway container here. The frontend never sends a request a second time, and an Ingress controller in front of it must not either: check that its retry setting leaves out POST (ingress-nginx does by default).

## First installation

```sh
# 1. The namespace and the settings
kubectl apply -f deploy/k8s/base/namespace.yaml
kubectl -n insurance-assistant create secret generic insurance-assistant --from-literal=DATABASE_URL=... # see secret.example.yaml

# 2. Tables and search index, once per release, before any container of that release starts
kubectl apply -k deploy/k8s/jobs
kubectl -n insurance-assistant wait --for=condition=complete --timeout=60m job/migrate job/prepare-index

# 3. The application (your copy of overlays/example)
kubectl apply -k deploy/k8s/overlays/example
kubectl -n insurance-assistant rollout status deployment/api
```

The jobs read the ConfigMap, which step 3 creates. For the very first installation apply `base/configmap.yaml` together with the namespace.

## Update and roll back

1. Set the new image tag in your overlay and in `jobs/kustomization.yaml`. A tag names one build: never `latest`.
2. `kubectl -n insurance-assistant delete job migrate prepare-index --ignore-not-found`, then apply and wait for the jobs as above. Migrations only add, so the version that still runs keeps working. `prepare-index` builds the new index next to the one in use and switches when it is complete; it does nothing when the texts and models did not change.
3. Apply the overlay. Kubernetes replaces the containers one at a time.

To roll back, `kubectl -n insurance-assistant rollout undo deployment/api deployment/worker-analysis deployment/worker-finalization deployment/relay`, or apply the previous tag. Leave the database as it is: older code ignores the added columns. [docs/operations.md](../../docs/operations.md#update-and-roll-back) covers the index.

## Back up and restore

A managed PostgreSQL has backups of its own that reach back to any second. Use those first. `deploy/k8s/backup` is a second way back that does not depend on the provider: a CronJob that makes a copy of the database every night at 01:15 UTC on a volume, reads it back and keeps seven days. [docs/operations.md](../../docs/operations.md#back-up-and-restore) says what a copy holds and what a restore loses.

```sh
kubectl -n insurance-assistant create secret generic postgres-backup --from-literal=PGHOST=... # see backup/secret.example.yaml
kubectl apply -k deploy/k8s/backup          # set the image and its tag in backup/kustomization.yaml first
kubectl -n insurance-assistant create job --from=cronjob/postgres-backup backup-now     # a copy now
kubectl -n insurance-assistant logs job/backup-now                                      # prints the name of the copy
```

Give the volume a storage class that is not on the disks of the database, and set `BACKUP_PASSPHRASE` in the Secret: a copy holds everything the database holds. A failed run is a failed Job; alert on it with what the cluster has (for example `kube_job_failed` of kube-state-metrics).

To restore, copy `backup/restore.example.yaml`, put the name of a copy into its arguments, and apply it. As it is, it loads the copy into a new database next to the one in use, which is the way to try a restore. To go back to a copy:

1. Scale to zero what uses the database, and wait until the pods are gone: `kubectl -n insurance-assistant scale deployment api worker-analysis worker-finalization relay --replicas=0`. With KEDA, pause the ScaledObjects first (annotation `autoscaling.keda.sh/paused-replicas: "0"`), or it starts the workers again.
2. Add `"--replace"` to the arguments and apply the Job. PostgreSQL refuses it while anything is connected, and then nothing is changed. What the database held is kept under the name the Job prints.
3. Run the `migrate` job, then scale up again or apply the overlay.
4. Only with claim analysis: `kubectl -n insurance-assistant exec deploy/relay -- python -m App.worker republish`. It lets the events of unfinished analyses be published again; until then those analyses wait.
5. Drop the old database when everything works.

None of this was run on a cluster.

## Check the files

```sh
kubectl kustomize deploy/k8s/overlays/example > rendered.yaml
docker run --rm -v "$PWD:/m:ro" ghcr.io/yannh/kubeconform:v0.8.0 -strict -summary -kubernetes-version 1.33.0 \
  -schema-location default \
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  /m/rendered.yaml
python -m unittest tests.test_deployment
```

## Before the first real use

- Memory requests and limits come from measurements on one computer with Docker. Measure again on the cluster.
- The connection numbers in [docs/operations.md](../../docs/operations.md#connections-to-postgresql) assume the largest replica counts in these files. Change both together.
- The namespace enforces the `restricted` Pod Security Standard. The containers run without root on a read-only file system, which the smoke test checks with Compose.
- `network-policy.yaml` only limits who may reach the API and the workers. Outgoing traffic is open, because the addresses belong to the installation.
- TLS ends at the Ingress. The Secret `insurance-assistant-tls` and the Ingress class belong to the cluster.
