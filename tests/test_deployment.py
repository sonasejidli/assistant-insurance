"""The files that run the application: Compose with its overlays, the gateway, the alert rules and the Kubernetes manifests.

They are read as text and data. Nothing is started here: scripts/smoke_test.py does that.
"""

from pathlib import Path
import re
import unittest
from unittest.mock import patch
import os

import yaml

from App.modules.agents.infrastructure import settings as agent_settings
from App.modules.users.infrastructure import settings as user_settings


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
K8S = DEPLOY / "k8s"
# Kubernetes at its largest, as the autoscalers in the manifests allow it.
LARGEST = {"api": 6, "worker-analysis": 6, "worker-finalization": 3, "relay": 2}


def text(path):
    return (ROOT / path).read_text(encoding="utf-8")


class ComposeLoader(yaml.SafeLoader):
    """Reads Compose files, which mark what an overlay replaces with !override and !reset."""


ComposeLoader.add_multi_constructor("!", lambda loader, _suffix, node: (
    loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else
    loader.construct_mapping(node) if isinstance(node, yaml.MappingNode) else loader.construct_scalar(node)))


def compose(path):
    return yaml.load(text(path), ComposeLoader)


def directives(path):
    """An nginx file without its comments."""
    return "\n".join(line.split("#")[0] for line in text(path).splitlines())


def documents(folder):
    """Every Kubernetes object written below a folder, except the kustomization files themselves."""
    found = []
    for path in sorted(folder.rglob("*.yaml")):
        if path.name != "kustomization.yaml":
            found += [(path.relative_to(K8S).as_posix(), item) for item in yaml.safe_load_all(path.read_text(encoding="utf-8")) if item]
    return found


def workloads(folder=K8S):
    """(file, kind, name, pod template) of everything that runs containers."""
    for name, item in documents(folder):
        if item["kind"] in {"Deployment", "Job"}:
            yield name, item["kind"], item["metadata"]["name"], item["spec"]["template"]["spec"], item


class GatewayTests(unittest.TestCase):
    """The load balancer in front of the API containers."""

    def test_a_request_that_changes_something_is_never_sent_twice(self):
        gateway, frontend = directives("deploy/nginx/gateway.conf"), directives("frontend/nginx.conf")
        kubernetes = directives("deploy/k8s/base/frontend-nginx.yaml")
        for name, config in (("gateway", gateway), ("frontend", frontend), ("kubernetes", kubernetes)):
            with self.subTest(config=name):
                # nginx repeats POST, PATCH and LOCK only when it is told to with this word.
                self.assertNotIn("non_idempotent", config)
        self.assertRegex(gateway, r"proxy_next_upstream error timeout http_502 http_503;")
        self.assertRegex(gateway, r"proxy_next_upstream_tries 2;")
        # Only one layer may try again. The other layers pass the answer on as it is.
        self.assertIn("proxy_next_upstream off;", frontend)
        self.assertIn("proxy_next_upstream off;", kubernetes)

    def test_requests_are_limited_in_size_and_time_and_instances_that_fail_are_left_out(self):
        gateway = directives("deploy/nginx/gateway.conf")
        for setting in (r"client_max_body_size \d+m;", r"proxy_connect_timeout \d+s;", r"proxy_read_timeout \d+s;",
                        r"proxy_send_timeout \d+s;", r"max_fails=\d+ fail_timeout=\d+s", r"server api:8000 resolve"):
            with self.subTest(setting=setting):
                self.assertRegex(gateway, setting)

    def test_the_logs_of_the_gateways_hold_no_query_strings(self):
        for path in ("deploy/nginx/gateway.conf", "deploy/k8s/base/frontend-nginx.yaml"):
            with self.subTest(path=path):
                formats = re.findall(r"log_format[^;]+;", text(path))
                self.assertTrue(formats)
                self.assertFalse(any(word in line for line in formats for word in ("$request ", '$request"', "$args", "$request_uri", "$query_string")))


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self.compose = yaml.safe_load(text("docker-compose.yml"))
        self.services = self.compose["services"]

    def test_the_api_can_run_in_several_containers(self):
        api = self.services["api"]
        self.assertNotIn("ports", api)  # a fixed port on the host would allow one container only
        self.assertNotIn("container_name", api)
        self.assertEqual(self.services["gateway"]["ports"], ["8000:8000"])
        self.assertEqual(self.services["frontend"]["depends_on"], ["gateway"])

    def test_migrations_are_a_job_of_their_own(self):
        self.assertEqual(self.services["migrate"]["command"], ["python", "-m", "App.migrate"])
        self.assertNotIn("restart", self.services["migrate"])
        for name in ("api", "relay", "worker"):
            with self.subTest(service=name):
                self.assertEqual(self.services[name]["depends_on"]["migrate"], {"condition": "service_completed_successfully"})
        self.assertNotIn("migrate", text("Dockerfile").split("CMD")[-1])

    def test_no_image_is_taken_by_a_name_that_can_change(self):
        files = ["docker-compose.yml", *(path.relative_to(ROOT).as_posix() for path in (DEPLOY / "compose").glob("*.yml"))]
        for path in files:
            for name, service in (compose(path).get("services") or {}).items():
                image = service.get("image")
                if image is None:
                    continue
                with self.subTest(file=path, service=name):
                    if image.startswith("insurance-assistant-english:"):
                        self.assertEqual(image, "insurance-assistant-english:${IMAGE_TAG:-dev}")
                    else:
                        self.assertRegex(image, r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
        self.assertNotIn(":latest", text("docker-compose.yml"))
        for line in re.findall(r"(?m)^FROM .+$", text("Dockerfile") + text("frontend/Dockerfile")):
            self.assertRegex(line, r"@sha256:[0-9a-f]{64}")

    def test_ci_checks_with_the_images_that_run(self):
        """An image that CI and Compose both name is the same one, version and content."""
        pinned = r"([\w./-]+):([\w.-]+@sha256:[0-9a-f]{64})"
        used = {}
        for path in ["docker-compose.yml", *(item.relative_to(ROOT).as_posix() for item in (DEPLOY / "compose").glob("*.yml"))]:
            used.update(re.findall(pinned, text(path)))
        ci = dict(re.findall(pinned, text(".github/workflows/regression.yml")))
        self.assertLessEqual({"nginx", "otel/opentelemetry-collector-contrib", "prom/prometheus", "aquasec/trivy",
                              "ghcr.io/yannh/kubeconform"}, set(ci))
        for name in set(ci) & set(used):
            with self.subTest(image=name):
                self.assertEqual(ci[name], used[name])
        # Nothing in CI is taken by a name alone.
        self.assertFalse(re.findall(r"docker run [^\n]*\s(?:ghcr\.io/|docker\.io/)?[a-z]+/[a-z-]+:[\w.]+(?!@)\s", text(".github/workflows/regression.yml")))

    def test_the_image_runs_without_root_and_stops_gracefully(self):
        dockerfile = text("Dockerfile")
        self.assertIn("USER appuser", dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)
        self.assertIn('"--timeout-graceful-shutdown", "50"', dockerfile)
        self.assertGreater(int(self.services["api"]["stop_grace_period"].rstrip("s")), 50)
        self.assertGreater(int(self.services["worker"]["stop_grace_period"].rstrip("s")), agent_settings.shutdown_seconds())
        self.assertNotRegex(dockerfile, r"(?i)(password|secret|api_key)\s*=")
        ignored = text(".dockerignore")
        for name in (".env", "tests", ".git"):
            self.assertRegex(ignored, rf"(?m)^(\*\*/)?{re.escape(name)}\b")

    def test_only_the_api_reads_from_the_replica(self):
        overlay = yaml.safe_load(text("deploy/compose/replication.yml"))["services"]
        self.assertIn("DATABASE_READ_URL", overlay["api"]["environment"])
        self.assertEqual(set(overlay), {"postgres", "postgres-replica", "api"})
        self.assertIn("pg_basebackup", text("deploy/postgres/replica.sh"))
        self.assertRegex(text("deploy/postgres/pg_hba.conf"), r"(?m)^host\s+replication\s+insurance\s+all\s+scram-sha-256$")

    def test_telemetry_is_off_unless_the_overlay_is_used(self):
        self.assertNotIn("OTEL_EXPORTER_OTLP_ENDPOINT", text("docker-compose.yml"))
        overlay = yaml.safe_load(text("deploy/compose/observability.yml"))
        for name in ("api", "relay", "worker"):
            self.assertEqual(overlay["services"][name]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"], "http://otel-collector:4318")
        self.assertNotIn("LANGFUSE", text("deploy/compose/observability.yml"))


class AlertTests(unittest.TestCase):
    """The alert rules ask for metrics that the application really reports."""

    def reported(self):
        """The names under which Prometheus stores what the code reports."""
        names = set()
        for path in (ROOT / "App").rglob("*.py"):
            if ".venv" in path.parts:
                continue
            source = path.read_text(encoding="utf-8")
            for kind, name, rest in re.findall(r'(?:telemetry\.)?\b(counter|histogram|gauge)\(\s*"([\w.]+)"([^\n]*)', source):
                base = name.replace(".", "_")
                seconds = kind == "histogram" or rest.rstrip().endswith('"s")')
                base += "_seconds" if seconds else ""
                names |= {f"{base}_bucket", f"{base}_count", f"{base}_sum"} if kind == "histogram" else {
                    f"{base}_total" if kind == "counter" else base}
        return names

    def test_every_metric_in_a_rule_is_reported_by_the_code(self):
        reported = self.reported()
        rules = [rule for group in yaml.safe_load(text("deploy/observability/alerts.yml"))["groups"] for rule in group["rules"]]
        self.assertGreaterEqual(len(rules), 10)
        functions = {"sum", "rate", "by", "max", "min", "increase", "histogram_quantile", "absent", "and", "le", "job",
                     "queue", "state", "outcome", "module", "tool", "db_pool", "http_route", "http_response_status_code",
                     "rabbitmq", "retry", "dead", "ready", "error", "hit", "shared", "m", "s"}
        for rule in rules:
            used = set(re.findall(r"[a-z_][a-z0-9_]*", re.sub(r'"[^"]*"', "", rule["expr"]))) - functions
            with self.subTest(alert=rule["alert"]):
                self.assertTrue(used)
                # "up" is what Prometheus itself reports about every address it asks.
                self.assertEqual(used - reported - {"up"}, set())
                self.assertIn("summary", rule["annotations"])
                self.assertIn(rule["labels"]["severity"], {"page", "ticket", "info"})

    def test_what_has_to_be_watched_has_a_rule(self):
        expressions = " ".join(rule["expr"] for group in yaml.safe_load(text("deploy/observability/alerts.yml"))["groups"]
                               for rule in group["rules"])
        for metric in ("http_server_request_duration_seconds_bucket", "http_server_request_duration_seconds_count",
                       "claims_queue_messages", 'outcome="retry"', 'state="dead"', "claims_outbox_lag_seconds",
                       "db_replica_staleness_seconds", "search_cache_requests_total", "llm_requests_total"):
            with self.subTest(metric=metric):
                self.assertIn(metric, expressions)

    def test_the_collector_sends_no_data_to_an_address_outside(self):
        collector = yaml.safe_load(text("deploy/observability/collector.yaml"))
        self.assertEqual(set(collector["service"]["pipelines"]), {"traces", "metrics", "logs"})
        endpoints = [exporter["endpoint"] for exporter in collector["exporters"].values() if "endpoint" in exporter]
        self.assertEqual(sorted(endpoints), ["0.0.0.0:8889", "jaeger:4317"])
        for pipeline in collector["service"]["pipelines"].values():
            self.assertEqual(pipeline["processors"][0], "memory_limiter")


class KubernetesTests(unittest.TestCase):
    def test_every_container_runs_restricted(self):
        for file, kind, name, pod, _ in workloads():
            with self.subTest(file=file, name=name):
                self.assertTrue(pod["securityContext"]["runAsNonRoot"])
                self.assertNotEqual(pod["securityContext"]["runAsUser"], 0)
                self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
                self.assertIs(pod["automountServiceAccountToken"], False)
                for container in pod["containers"]:
                    security = container["securityContext"]
                    self.assertEqual((security["allowPrivilegeEscalation"], security["readOnlyRootFilesystem"],
                                      security["capabilities"]), (False, True, {"drop": ["ALL"]}))
                    self.assertIn("memory", container["resources"]["requests"])
                    self.assertIn("cpu", container["resources"]["requests"])
                    self.assertIn("memory", container["resources"]["limits"])
                    self.assertNotIn(":", container["image"])  # the tag comes from the kustomization
        self.assertEqual(dict(documents(K8S / "base"))["base/namespace.yaml"]["metadata"]["labels"],
                         {"pod-security.kubernetes.io/enforce": "restricted"})

    def test_no_image_tag_is_latest_and_every_tag_is_set_in_one_place(self):
        for path in K8S.rglob("kustomization.yaml"):
            for image in yaml.safe_load(path.read_text(encoding="utf-8")).get("images", []):
                with self.subTest(file=path.relative_to(K8S).as_posix(), image=image["name"]):
                    self.assertNotIn(image["newTag"], {"latest", ""})

    def test_instances_are_checked_replaced_one_by_one_and_spread_out(self):
        budgets = {item["spec"]["selector"]["matchLabels"]["app.kubernetes.io/name"]
                   for _, item in documents(K8S / "base") if item["kind"] == "PodDisruptionBudget"}
        for file, kind, name, pod, item in workloads(K8S / "base"):
            container, = pod["containers"]
            with self.subTest(name=name):
                self.assertEqual(kind, "Deployment")
                self.assertIn("livenessProbe", container)
                if container["image"] == "insurance-assistant":  # loads models or connects before it can work
                    self.assertIn("startupProbe", container)
                self.assertEqual(item["spec"]["strategy"]["type"], "RollingUpdate")
                self.assertIn(name, budgets)
                self.assertEqual(pod["affinity"]["podAntiAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"][0]
                                 ["podAffinityTerm"]["topologyKey"], "kubernetes.io/hostname")
        api = next(item for _, _, name, _, item in workloads(K8S / "base") if name == "api")
        container, = api["spec"]["template"]["spec"]["containers"]
        self.assertEqual((container["livenessProbe"]["httpGet"]["path"], container["readinessProbe"]["httpGet"]["path"],
                          container["startupProbe"]["httpGet"]["path"]), ("/livez", "/readyz", "/livez"))
        self.assertEqual(api["spec"]["strategy"]["rollingUpdate"], {"maxUnavailable": 0, "maxSurge": 1})

    def test_a_stopping_instance_gets_time_to_finish(self):
        pods = {name: pod for _, _, name, pod, _ in workloads(K8S / "base")}
        wait = int(pods["api"]["containers"][0]["lifecycle"]["preStop"]["exec"]["command"][1])
        self.assertGreater(pods["api"]["terminationGracePeriodSeconds"], 50 + wait)
        for name in ("worker-analysis", "worker-finalization"):
            self.assertGreater(pods[name]["terminationGracePeriodSeconds"], agent_settings.shutdown_seconds())

    def test_every_queue_has_workers_of_its_own(self):
        queues = {}
        for _, _, name, pod, _ in workloads(K8S / "base"):
            environment = {item["name"]: item.get("value") for item in pod["containers"][0].get("env", [])}
            if "WORKER_QUEUES" in environment:
                queues[name] = environment["WORKER_QUEUES"]
                self.assertEqual(pod["containers"][0]["command"], ["python", "-m", "App.worker", "analysis"])
        self.assertEqual(queues, {"worker-analysis": "analysis", "worker-finalization": "finalization"})
        for value in queues.values():
            with patch.dict(os.environ, {"WORKER_QUEUES": value}):
                self.assertEqual(agent_settings.queues(), (value,))
        scaled = {item["spec"]["scaleTargetRef"]["name"]: item["spec"] for _, item in documents(K8S / "overlays")
                  if item["kind"] == "ScaledObject"}
        self.assertEqual({name: spec["triggers"][0]["metadata"]["queueName"] for name, spec in scaled.items()},
                         {"worker-analysis": "claims.analysis", "worker-finalization": "claims.finalization"})

    def test_claim_analysis_is_off_in_the_base(self):
        base = dict(documents(K8S / "base"))
        self.assertEqual(base["base/configmap.yaml"]["data"]["AGENTS_ENABLED"], "0")
        for _, _, name, _, item in workloads(K8S / "base"):
            if name.startswith("worker") or name == "relay":
                self.assertEqual(item["spec"]["replicas"], 0)

    def test_migrations_and_the_index_are_jobs_outside_the_deployments(self):
        jobs = {name: pod["containers"][0]["command"] for _, kind, name, pod, _ in workloads(K8S / "jobs") if kind == "Job"}
        self.assertEqual(jobs, {"migrate": ["python", "-m", "App.migrate"], "prepare-index": ["python", "-m", "App.prepare_index"]})
        prepare = next(pod for _, _, name, pod, _ in workloads(K8S / "jobs") if name == "prepare-index")
        # The command refuses to run while the setting that demands a prepared index is on.
        self.assertEqual(prepare["containers"][0]["env"], [{"name": "RAG_REQUIRE_PREPARED_INDEX", "value": "0"}])
        base = yaml.safe_load(text("deploy/k8s/base/kustomization.yaml"))["resources"]
        self.assertFalse([name for name in base if "migrate" in name or "job" in name])

    def test_no_secret_is_part_of_what_is_applied(self):
        for path in K8S.rglob("kustomization.yaml"):
            listed = yaml.safe_load(path.read_text(encoding="utf-8")).get("resources", [])
            self.assertFalse([name for name in listed if "secret" in name], path)
        self.assertFalse([name for name, item in documents(K8S / "base") if item["kind"] == "Secret"])
        example = yaml.safe_load(text("deploy/k8s/secret.example.yaml"))["stringData"]
        for name, value in example.items():
            with self.subTest(name=name):
                self.assertTrue(value == "" or "USER:PASSWORD@" in value)
        settings = dict(documents(K8S / "base"))["base/configmap.yaml"]["data"]
        self.assertFalse([name for name in settings if re.search(r"KEY|PASSWORD|SECRET|DATABASE_URL|RABBITMQ_URL", name)])


class ConnectionBudgetTests(unittest.TestCase):
    """How many connections PostgreSQL has to allow when every process is at its largest number."""

    def test_the_documented_number_follows_from_the_settings_and_the_manifests(self):
        settings = dict(documents(K8S / "base"))["base/configmap.yaml"]["data"]
        with patch.dict(os.environ, {"DB_POOL_SIZE": settings["DB_POOL_SIZE"], "AGENT_WORKERS": settings["AGENT_WORKERS"]}):
            pool, accounts, threads = agent_settings.db_pool_size(), user_settings.pool_size(), agent_settings.workers()
        api = accounts + pool                      # sessions, and claims and decisions
        worker = pool + 2 * threads                # per event in work: one connection for its lock, one for its checkpoints
        relay = pool
        primary = (LARGEST["api"] * api + (LARGEST["worker-analysis"] + LARGEST["worker-finalization"]) * worker
                   + LARGEST["relay"] * relay)
        replica = LARGEST["api"] * pool            # only the API reads lists there
        documented = dict(re.findall(r"<!-- connections: (\w+)=(\d+) -->", text("docs/operations.md")))
        self.assertEqual({name: int(value) for name, value in documented.items()},
                         {"api": api, "worker": worker, "relay": relay, "primary": primary, "replica": replica})

    def test_the_largest_numbers_are_those_of_the_autoscalers(self):
        found = {}
        for _, item in documents(K8S):
            if item["kind"] == "HorizontalPodAutoscaler":
                found[item["spec"]["scaleTargetRef"]["name"]] = item["spec"]["maxReplicas"]
                self.assertGreaterEqual(item["spec"]["minReplicas"], 2)
            elif item["kind"] == "ScaledObject":
                found[item["spec"]["scaleTargetRef"]["name"]] = item["spec"]["maxReplicaCount"]
        example = yaml.safe_load(text("deploy/k8s/overlays/example/kustomization.yaml"))
        relay = next(patch_ for patch_ in example["patches"] if patch_["target"]["name"] == "relay")
        found["relay"] = yaml.safe_load(relay["patch"])[0]["value"]
        self.assertEqual(found, LARGEST)


if __name__ == "__main__":
    unittest.main()
