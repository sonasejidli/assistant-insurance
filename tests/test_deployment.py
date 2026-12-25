"""The files that run the application: Compose with its overlays, the gateway, the alert rules and the Kubernetes manifests.

They are read as text and data. Nothing is started here: scripts/smoke_test.py does that.
"""

import importlib.util
from pathlib import Path
import re
import sys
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
# The images this repository builds.
BUILT = ("Dockerfile", "frontend/Dockerfile", "deploy/nginx/Dockerfile", "deploy/postgres/Dockerfile")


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
        elif item["kind"] == "CronJob":
            yield name, item["kind"], item["metadata"]["name"], item["spec"]["jobTemplate"]["spec"]["template"]["spec"], item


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

    def test_the_gateway_opens_a_new_connection_to_the_api_for_every_request(self):
        """On a connection that was kept open, one POST in 11,385 was answered 502 while a container was replaced.
        The line has to be there: without it nginx keeps connections open (since 1.29.7). scripts/smoke_test.py
        counts the open connections of a running gateway."""
        upstream = re.search(r"upstream api \{([^}]+)\}", directives("deploy/nginx/gateway.conf"))
        self.assertIsNotNone(upstream)
        self.assertEqual(re.findall(r"keepalive\s+(\S+);", upstream.group(1)), ["0"])

    def test_the_gateway_looks_the_api_up_again_soon_after_a_lookup_failed(self):
        """After a restore every API container is new. With the default of 30 seconds the gateway answered 502 with the
        old addresses although the containers were ready. scripts/smoke_test.py measures how long it takes."""
        upstream = re.search(r"upstream api \{([^}]+)\}", directives("deploy/nginx/gateway.conf"))
        self.assertIsNotNone(upstream)
        self.assertEqual(re.findall(r"resolver_timeout\s+(\S+);", upstream.group(1)), ["5s"])

    def test_the_request_id_of_the_browser_reaches_the_api_unchanged(self):
        """The page sends an id with every question and shows no answer that comes back with another one."""
        for path in ("deploy/nginx/gateway.conf", "frontend/nginx.conf", "deploy/k8s/base/frontend-nginx.yaml"):
            with self.subTest(path=path):
                self.assertNotRegex(directives(path), r"(?i)proxy_set_header\s+X-Request-ID")
                self.assertNotRegex(directives(path), r"(?i)proxy_hide_header\s+X-Request-ID")

    def test_requests_are_limited_in_size_and_time_and_instances_that_fail_are_left_out(self):
        gateway = directives("deploy/nginx/gateway.conf")
        for setting in (r"client_max_body_size \d+m;", r"proxy_connect_timeout \d+s;", r"proxy_read_timeout \d+s;",
                        r"proxy_send_timeout \d+s;", r"max_fails=\d+ fail_timeout=\d+s", r"server api:8000 resolve"):
            with self.subTest(setting=setting):
                self.assertRegex(gateway, setting)

    def test_the_logs_of_the_gateways_hold_no_query_strings(self):
        """Neither the address as it was sent nor the page the person came from, which has a query string of its own."""
        for path in ("deploy/nginx/gateway.conf", "frontend/nginx.conf", "deploy/k8s/base/frontend-nginx.yaml"):
            with self.subTest(path=path):
                config = directives(path)
                formats = dict(re.findall(r"log_format (\w+) ([^;]+);", config))
                self.assertTrue(formats)
                for line in formats.values():
                    for word in ("$request ", "$request'", '$request"', "$args", "$request_uri", "$query_string", "$http_referer"):
                        self.assertNotIn(word, line)
                # The format that nginx brings writes them, and it is used wherever no other is named.
                written = re.findall(r"access_log (\S+)(?: (\w+))?;", config)
                self.assertTrue(any(target != "off" for target, _ in written))
                for target, name in written:
                    self.assertTrue(target == "off" or name in formats, (target, name))
                # Messages about a request repeat its first line, query string included.
                self.assertRegex(config, r"server \{[^}]*error_log \S+ crit;")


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
                    if image.startswith("insurance-assistant-"):  # built here, and named after the release
                        self.assertRegex(image, r"^insurance-assistant-(english|gateway|backup):\$\{IMAGE_TAG:-dev\}$")
                    else:
                        self.assertRegex(image, r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
        self.assertNotIn(":latest", text("docker-compose.yml"))
        for path in BUILT:
            for line in re.findall(r"(?m)^FROM .+$", text(path)):
                with self.subTest(file=path):
                    self.assertRegex(line, r"@sha256:[0-9a-f]{64}")

    def test_every_image_that_is_built_takes_the_security_fixes_and_is_scanned(self):
        """A pinned base image never changes, so without this step a fix of a system package would never arrive."""
        workflow = text(".github/workflows/regression.yml")
        for path in BUILT:
            with self.subTest(file=path):
                self.assertRegex(text(path), r"apt-get upgrade -y|apk upgrade --no-cache")
        for image in ("english", "frontend", "gateway", "backup"):
            with self.subTest(image=image):
                self.assertRegex(workflow, rf"for image in [^\n]*insurance-assistant-{image}:ci")
        self.assertIn("--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1", workflow)
        # Nothing that serves requests runs an image as it comes from a registry.
        self.assertEqual(self.services["gateway"]["build"], {"context": "./deploy/nginx"})
        self.assertNotIn("volumes", self.services["gateway"])
        self.assertIn("COPY gateway.conf /etc/nginx/conf.d/default.conf", text("deploy/nginx/Dockerfile"))

    def test_ci_checks_with_the_images_that_run(self):
        """An image that CI and Compose both name is the same one, version and content."""
        pinned = r"([\w./-]+):([\w.-]+@sha256:[0-9a-f]{64})"
        used = {}
        for path in ["docker-compose.yml", *(item.relative_to(ROOT).as_posix() for item in (DEPLOY / "compose").glob("*.yml"))]:
            used.update(re.findall(pinned, text(path)))
        ci = dict(re.findall(pinned, text(".github/workflows/regression.yml")))
        self.assertLessEqual({"otel/opentelemetry-collector-contrib", "prom/prometheus", "aquasec/trivy",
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

    def test_the_smoke_test_never_reads_the_settings_of_an_installation(self):
        """Not by an instruction that only newer versions of Compose follow: the file itself is another one."""
        read = [service["env_file"] for service in self.services.values() if "env_file" in service]
        self.assertEqual(read, [["${APP_ENV_FILE:-App/.env}"]] * 3)
        self.assertIn('"APP_ENV_FILE": "tests/smoke/no-settings.env"', text("scripts/smoke_test.py"))
        settings = [line for line in text("tests/smoke/no-settings.env").splitlines() if line.strip() and not line.startswith("#")]
        self.assertEqual(settings, [])
        self.assertNotIn("!reset []\n  read_only", text("deploy/compose/smoke.yml"))
        for name, service in compose("deploy/compose/smoke.yml")["services"].items():
            with self.subTest(service=name):
                self.assertNotIn("env_file", service)

    def test_the_smoke_test_indexes_a_few_invented_texts(self):
        """Encoding the documents of the image took longer than the 30 minutes that one command of the test may take."""
        services = compose("deploy/compose/smoke.yml")["services"]
        for name in ("api", "worker"):  # the command that builds the index runs as the service "api"
            with self.subTest(service=name):
                self.assertEqual(services[name]["environment"]["INDEX_TEXT_DIR"], "/smoke/index")
                self.assertIn("./tests/smoke/index:/smoke/index:ro", services[name]["volumes"])
        texts = sorted((ROOT / "tests/smoke/index").iterdir())
        self.assertTrue(texts)
        self.assertEqual({path.suffix for path in texts}, {".txt"})
        self.assertLess(sum(path.stat().st_size for path in texts), 20_000)
        for path in texts:
            self.assertIn("Bu mətn uydurmadır", path.read_text(encoding="utf-8"), path.name)
        # The searches of the test have to find something: its question is answered by one of the texts.
        question = re.search(r'^QUESTION = "(.+)"$', text("scripts/smoke_test.py"), re.MULTILINE)
        self.assertIsNotNone(question)
        words = {word.strip("?,.").casefold() for word in question.group(1).split()}
        self.assertTrue(any(len(words & {word.strip("?,.:").casefold() for word in path.read_text(encoding="utf-8").split()}) >= 5
                            for path in texts))

    def test_a_command_of_the_smoke_test_that_takes_too_long_is_a_failed_check(self):
        """Not a crash: the run of 25 December 2026 ended with a traceback and without one result."""
        spec = importlib.util.spec_from_file_location("smoke_test", ROOT / "scripts/smoke_test.py")
        smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(smoke)
        with self.assertRaises(smoke.Failed) as failed:
            smoke.finished([sys.executable, "-c", "import time; time.sleep(30)", "-p", smoke.PROJECT, "-f", "smoke.yml"], 0.5)
        message = str(failed.exception)
        self.assertTrue(message.startswith("Not finished after 0.5 s and stopped: "), message)
        self.assertTrue(message.endswith("-c import time; time.sleep(30)"), message)  # without the words every command has
        self.assertEqual(smoke.finished([sys.executable, "-c", "print('done')"], 30).stdout.strip(), "done")
        # Every command of Compose goes through it.
        self.assertEqual(text("scripts/smoke_test.py").count("done = finished(command, "), 2)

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


class BackupTests(unittest.TestCase):
    """Copies of the database and the way back from one. scripts/smoke_test.py runs both against a real stack."""

    def setUp(self):
        self.script = text("deploy/postgres/backup.sh")
        self.service = compose("deploy/compose/backup.yml")["services"]["backup"]

    def test_the_programs_that_copy_are_never_older_than_the_server(self):
        server = compose("docker-compose.yml")["services"]["postgres"]["image"]
        self.assertIn(f"FROM {server}\n", text("deploy/postgres/Dockerfile"))

    def test_the_container_runs_without_root_and_writes_only_the_copies(self):
        dockerfile = text("deploy/postgres/Dockerfile")
        self.assertRegex(dockerfile, r"(?m)^USER postgres$")
        self.assertIn("rm /usr/local/bin/gosu", dockerfile)
        self.assertIs(self.service["read_only"], True)
        self.assertEqual((self.service["cap_drop"], self.service["security_opt"]), (["ALL"], ["no-new-privileges:true"]))
        self.assertEqual(self.service["volumes"], ["${BACKUP_PATH:-postgres-backups}:/backups"])
        self.assertEqual(self.service["healthcheck"]["test"], ["CMD", "backup.sh", "fresh"])
        # A script with Windows line endings does not start in the container.
        self.assertNotIn(b"\r", (ROOT / "deploy/postgres/backup.sh").read_bytes())
        self.assertRegex(text(".gitattributes"), r"(?m)^deploy/\*\* text eol=lf$")

    def test_no_password_is_an_argument_of_a_program(self):
        """Arguments can be read by every user of the computer. PostgreSQL and gpg take what is secret another way."""
        self.assertEqual({name for name in self.service["environment"] if name.startswith("PG")},
                         {"PGHOST", "PGUSER", "PGPASSWORD", "PGDATABASE"})
        self.assertNotIn("command", self.service)
        self.assertNotRegex(self.script, r"--dbname|postgres(ql)?://|DATABASE_URL")
        self.assertNotRegex(self.script, r"--passphrase[ =]")
        self.assertIn('--passphrase-file "$PASS"', self.script)

    def test_a_copy_is_read_back_before_older_ones_are_deleted(self):
        made = self.script[self.script.index("\nmake() {"):self.script.index("\nonce() {")]
        steps = [made.index(step) for step in ("pg_dump --format=custom", 'pg_restore --file=/dev/null', 'mv "$part"', "-exec rm -f")]
        self.assertEqual(steps, sorted(steps))
        self.assertIn("set -eu\nset -o pipefail\numask 077\n", self.script)

    def test_a_restore_never_deletes_the_database_in_use(self):
        dropped = [line.strip() for line in self.script.splitlines() if "DROP DATABASE" in line]
        executed = [line for line in dropped if not line.startswith("echo ")]
        # Only the database that the restore itself created a moment ago, when it could not be completed.
        self.assertEqual(executed, ["""printf '\\\\connect "%s"\\nDROP DATABASE IF EXISTS "%s";\\n' "$MAINTENANCE" "$1" | sql || true"""])
        self.assertEqual(re.findall(r'discard "\$(\w+)"', self.script), ["new", "new", "new"])
        self.assertRegex(self.script, r'(?s)BEGIN;.*ALTER DATABASE "%s" RENAME TO "%s";.*ALTER DATABASE "%s" RENAME TO "%s";\\nCOMMIT;')

    def test_kubernetes_makes_one_copy_at_a_time_and_restores_only_by_hand(self):
        objects = dict(documents(K8S / "backup"))
        job = objects["backup/cronjob.yaml"]
        self.assertEqual((job["spec"]["concurrencyPolicy"], job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"]),
                         ("Forbid", ["once"]))
        listed = yaml.safe_load(text("deploy/k8s/backup/kustomization.yaml"))["resources"]
        self.assertEqual(listed, ["storage.yaml", "cronjob.yaml"])
        restore = objects["backup/restore.example.yaml"]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertEqual(restore, ["restore", "REPLACE_WITH_THE_NAME_OF_A_COPY"])  # next to the database in use unless someone adds --replace
        secret = objects["backup/secret.example.yaml"]["stringData"]
        self.assertEqual((secret["PGUSER"], secret["PGPASSWORD"], secret["BACKUP_PASSPHRASE"]), ("USER", "PASSWORD", ""))

    def test_ci_checks_the_overlay_and_the_manifests(self):
        workflow = text(".github/workflows/regression.yml")
        self.assertRegex(workflow, r'for overlay in [^\n]*\bbackup\b')
        # Each of these overlays is checked alone with the base file, so none may change a service that another one brings.
        alone = re.search(r'for overlay in "" ([\w ]+); do', workflow).group(1).split()
        self.assertLessEqual({"replication", "observability", "backup", "smoke"}, set(alone))
        own = set(compose("docker-compose.yml")["services"])
        for name in alone:
            overlay = compose(f"deploy/compose/{name}.yml")["services"]
            with self.subTest(overlay=name):
                self.assertFalse([service for service, settings in overlay.items()
                                  if service not in own and "image" not in settings and "build" not in settings])
        self.assertRegex(workflow, r"for name in [^\n]*\bbackup\b")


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
