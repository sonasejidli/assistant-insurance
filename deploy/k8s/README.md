# Kubernetes manifests

Optional. Docker Compose stays the way to run the application on one computer; these files are for when it has to run on a cluster. They are rendered and checked against the Kubernetes schemas in CI. **They have never been applied to a cluster**, so treat the numbers in them as starting values.

```
deploy/k8s/
  base/                 API, workers per queue, relay, frontend, Ingress, policies, settings
  jobs/                 migrate and prepare-index, run once per release before the rollout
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
