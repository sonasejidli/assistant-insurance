"""Starts a separate copy of the application and checks that it keeps working while parts of it are killed.

    python scripts/smoke_test.py --image-tag TAG      # insurance-assistant-english:TAG has to exist; the others are built
    python scripts/smoke_test.py --build              # build it first
    python scripts/smoke_test.py --with replication,observability --report smoke.json --keep

It runs two API containers, two workers and two relays behind the gateway as the Compose project "ia-smoke", with its
own volumes and ports, so an installation that runs on the same computer is not touched. All data is invented:
the search index is built from the few short texts in tests/smoke/index, not from the documents in the image, and
tests/smoke/model_stub.py answers in place of the model provider. Needs Docker with Compose and nothing but Python.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "ia-smoke"
OVERLAYS = {"replication": "deploy/compose/replication.yml", "observability": "deploy/compose/observability.yml"}
SCALED = ("--scale", "api=2", "--scale", "worker=2", "--scale", "relay=2", "gateway", "api", "relay", "worker")
QUESTION = "Sığorta hadisəsi baş verdikdə sığortalı hansı sənədləri təqdim etməlidir?"
# One line of the gateway log. A request that went to a second container lists both, separated by commas.
LINE = re.compile(r'"(?P<method>\w+) (?P<path>\S+)" (?P<status>\d+) .* upstream=(?P<upstream>.*?) '
                  r'upstream_status=(?P<statuses>.*?) upstream_sent=(?P<sent>.*)$')
METRICS = ("http_server_request_duration_seconds_bucket", "llm_requests_total", "db_reads_total",
           "search_cache_requests_total", "cache_failures_total", "claims_events_published_total",
           "claims_events_processed_total", "claims_event_duration_seconds_bucket", "claims_queue_messages",
           "claims_outbox_waiting", "claims_outbox_lag_seconds")
SERVICES = ("insurance-assistant-api", "insurance-assistant-relay", "insurance-assistant-worker")
# What the API writes about a request, in the text and in the JSON format of its log. A line can begin with a progress
# bar of a model library, which ends without a line break.
REQUEST = re.compile(r'App\.access(?::|", "message": ")([^"\n]*)')
# All of it: a method, a route with the names of its parts in place of their values, a status and a duration.
ROUTE = re.compile(r"[A-Z_]+ (unmatched|/[A-Za-z0-9_/{}.-]*) \d{3} \d+ ms")
# How many rows every table of the application holds.
ROWS = "SELECT " + ", ".join(f"(SELECT count(*) FROM {table})" for table in (
    "accounts", "sessions", "claim_analyses", "claim_reviews", "outbox_events", "processed_events"))


class Failed(Exception):
    """The test cannot go on."""


class Stack:
    """The Compose project of the test."""

    def __init__(self, tag, overlays, port, reuse=False):
        self.files = ["docker-compose.yml", "deploy/compose/backup.yml", "deploy/compose/smoke.yml",
                      *(OVERLAYS[name] for name in overlays)]
        self.port = port
        # New passwords for every run. A run that continues on earlier volumes has to use the ones they were made with.
        self.secrets = {"POSTGRES_PASSWORD": reuse and earlier("postgres", "POSTGRES_PASSWORD") or secrets.token_hex(16),
                        "RABBITMQ_PASSWORD": reuse and earlier("rabbitmq", "RABBITMQ_DEFAULT_PASS") or secrets.token_hex(16)}
        # The settings file of an installation, App/.env, is replaced by one without settings.
        self.environment = {**self.secrets, "IMAGE_TAG": tag, "SMOKE_PORT": str(port), "JAEGER_PORT": str(port + 1),
                            "PROMETHEUS_PORT": str(port + 2), "APP_ENV_FILE": "tests/smoke/no-settings.env"}

    def compose(self, *arguments, check=True, timeout=1800):
        command = ["docker", "compose", "-p", PROJECT, *(part for name in self.files for part in ("-f", name)),
                   "--profile", "agents", *arguments]
        done = finished(command, timeout, cwd=ROOT, env={**os.environ, **self.environment})
        if check and done.returncode:
            raise Failed(f"docker compose {' '.join(arguments[:4])} failed:\n{done.stderr[-2000:]}")
        return done.stdout

    def attempt(self, *arguments):
        """A command that may fail: its exit code and everything it wrote."""
        command = ["docker", "compose", "-p", PROJECT, *(part for name in self.files for part in ("-f", name)),
                   "--profile", "agents", *arguments]
        done = finished(command, 1800, cwd=ROOT, env={**os.environ, **self.environment})
        return done.returncode, done.stdout + done.stderr

    def up(self, *services):
        self.compose("up", "-d", "--wait", "--wait-timeout", "600", *services)

    def containers(self, service):
        return self.compose("ps", "-q", "--status", "running", service).split()

    def kill(self, service, signal="KILL"):
        """Kill one container of a service the way a crash or a lost machine does, and return its id."""
        victim = self.containers(service)[0]
        docker("kill", "--signal", signal, victim)
        return victim

    def sql(self, statement, service="postgres"):
        return self.compose("exec", "-T", service, "psql", "-U", "insurance", "-d", "insurance", "-At", "-c", statement).strip()

    def inside(self, code):
        """Run Python in the network of the project and return what it printed."""
        return self.compose("exec", "-T", "model", "python", "-c", code)

    def gateway_log(self):
        return [found.groupdict() for line in self.compose("logs", "--no-log-prefix", "gateway").splitlines()
                if (found := LINE.search(line))]

    def kept_open(self):
        """The connections from the gateway to an API container that are open at this moment."""
        gateway = self.containers("gateway")[0]
        lines = [line.split() for line in docker("exec", gateway, "netstat", "-tn").splitlines() if "ESTABLISHED" in line]
        # Proto, Recv-Q, Send-Q, local address, foreign address, state. The check of its own health asks 127.0.0.1.
        return [line[4] for line in lines if line[4].endswith(":8000") and not line[4].startswith("127.")]

    def queues(self):
        rows = self.compose("exec", "-T", "rabbitmq", "rabbitmqctl", "-q", "--no-table-headers", "list_queues", "name",
                            "messages").splitlines()
        return {row.split()[0]: int(row.split()[1]) for row in rows if len(row.split()) == 2 and row.split()[1].isdigit()}


def earlier(service, variable):
    """A variable of a container of an earlier run, or nothing."""
    done = subprocess.run(["docker", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", f"{PROJECT}-{service}-1"],
                          capture_output=True, text=True)
    return next((line.split("=", 1)[1] for line in done.stdout.splitlines() if line.startswith(variable + "=")), None)


def finished(command, timeout, **settings):
    """Run a command to its end. One that takes longer is a failed check that names the command, not a crash of this
    script: a crash writes no result, and next to a pull request nothing would say what happened."""
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              **settings)
    except subprocess.TimeoutExpired:
        words = [word for word in command if word not in {"-p", PROJECT, "-f", "--profile", "agents"} and not word.endswith(".yml")]
        raise Failed(f"Not finished after {timeout} s and stopped: {' '.join(words)[:300]}") from None


def docker(*arguments):
    done = subprocess.run(["docker", *arguments], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise Failed(f"docker {' '.join(arguments[:2])} failed: {done.stderr[-500:]}")
    return done.stdout.strip()


class Client:
    """Requests through the gateway, with the session of one account."""

    def __init__(self, base, cookie=None):
        self.base, self.cookie = base, cookie

    def __call__(self, method, path, body=None, timeout=60):
        headers = {"Content-Type": "application/json", **({"Cookie": self.cookie} if self.cookie else {})}
        request = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(), headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                if cookie := reply.headers.get("Set-Cookie"):
                    self.cookie = cookie.split(";")[0]
                return reply.status, json.loads(reply.read() or b"null")
        except urllib.error.HTTPError as error:
            text = error.read()
            try:
                return error.code, json.loads(text or b"null")
            except ValueError:
                return error.code, None
        except Exception as error:  # refused, reset or timed out
            return type(error).__name__, None


class Load:
    """Sends requests from several threads until it is stopped, and keeps the result of every one."""

    def __init__(self, client, requests):
        self.results, self.stopped = [], threading.Event()
        self.threads = [threading.Thread(target=self.run, args=(Client(client.base, client.cookie), make), daemon=True)
                        for make in requests]

    def run(self, client, make):
        number = 0
        while not self.stopped.is_set():
            number += 1
            method, path, body = make(number)
            started = time.time()
            status, _ = client(method, path, body, timeout=150)
            self.results.append({"at": started, "seconds": time.time() - started, "method": method, "path": path,
                                 "status": status})
            time.sleep(0.02)

    def __enter__(self):
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.stopped.set()
        for thread in self.threads:
            thread.join(160)

    def failures(self, method=None, path=None, since=0.0):
        return [item for item in self.results if item["status"] != 200 and item["at"] >= since
                and method in {None, item["method"]} and path in {None, item["path"]}]


def request_log_problems(api, everything, word):
    """What is wrong with the request lines, given the logs of the API, the logs of all containers and a word that was
    sent in a query string and in the path of an address that does not exist."""
    requests = REQUEST.findall(api)
    return [problem for problem, found in (
        ("a request line of the API holds more than a route", [line for line in requests if not ROUTE.fullmatch(line)][:3]),
        ("the API wrote the word that was sent", word in api),
        ("a log holds the query string", f"?next={word}" in everything or f"word={word}" in everything),
        ("the list of claims has no line", not any(line.startswith("GET /claims/analyses 200 ") for line in requests)),
        ("the address that does not exist has no line", not any(line.startswith("GET unmatched 404 ") for line in requests)),
        # The line of the server itself, which names the caller and the query string.
        ("the server wrote request lines of its own", re.search(r'- \\?"(GET|POST|HEAD) /', api)),
    ) if found]


def annotation(item, hidden):
    """A failed check as GitHub shows it next to the pull request. The log of a job can only be read after signing in."""
    text = f"{item['check']}: {item['detail']}"[-3000:]
    for secret in hidden:
        text = text.replace(secret, "***")
    return "::error title=Smoke test::" + text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def reads(number):
    """What a signed-in page asks for: all safe to repeat."""
    return [("GET", "/auth/session", None), ("GET", "/claims/analyses?limit=20", None), ("GET", "/health", None)][number % 3]


def searches(prefix):
    """A different question every time, so every search really runs. On a processor that takes many seconds, which
    makes it likely that the container that is killed is working on one."""
    return lambda number: ("POST", "/search", {"question": f"{QUESTION} ({prefix} {number})", "limit": 3})


class SmokeTest:
    def __init__(self, stack, claims):
        self.stack, self.claims = stack, claims
        self.base = f"http://127.0.0.1:{stack.port}"
        self.results, self.numbers = [], {}
        self.passwords = {"claimant": secrets.token_urlsafe(18), "reviewer": secrets.token_urlsafe(18)}
        self.run_id = secrets.token_hex(4)
        # A search of this run only, so that it is not in the cache yet.
        self.search = {"question": f"{QUESTION} ({self.run_id})", "limit": 5}
        self.claimant, self.reviewer = Client(self.base), Client(self.base)
        self.body, self.seen = {}, 0

    def check(self, name, passed, detail=""):
        self.results.append({"check": name, "passed": bool(passed), "detail": str(detail)})
        print(f"  {'PASS' if passed else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)

    def new_log(self):
        """The lines the gateway wrote since the last call."""
        lines = self.stack.gateway_log()
        new, self.seen = lines[self.seen:], len(lines)
        return new

    def wait(self, what, ready, seconds, pause=1.0):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if value := ready():
                return value
            time.sleep(pause)
        raise Failed(f"Timed out after {seconds} s: {what}")

    def statuses(self, ids):
        return {analysis: self.reviewer("GET", f"/claims/analyses/{analysis}")[1] or {} for analysis in ids}

    def submit(self, count):
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(lambda _: Client(self.base, self.claimant.cookie)("POST", "/claims/analyses", self.body),
                                    range(count)))
        return answers

    def settle(self, ids, leaving, seconds):
        """Wait until no claim is in one of the given statuses any more and return the last answers."""
        return self.wait(f"claims leave {leaving}",
                         lambda: (shown := self.statuses(ids)) and all(item.get("status") not in {*leaving, None}
                                                                        for item in shown.values()) and shown, seconds, 2.0)

    # ---- the phases -------------------------------------------------------------------------------------------------

    def start(self, overlays):
        started = time.time()
        extra = (["postgres-replica"] if "replication" in overlays else []) + (
            ["otel-collector", "jaeger", "prometheus"] if "observability" in overlays else [])
        self.stack.up("postgres", "qdrant", "redis", "rabbitmq", "model", *extra)
        self.numbers["infrastructure_seconds"] = round(time.time() - started)
        started = time.time()
        # The API never builds the index. One command does, once, before any API container starts.
        # It encodes every passage, which takes minutes, so it gets more processor threads than a container that serves.
        threads = max(4, min(16, os.cpu_count() or 4))
        self.stack.compose("run", "--rm", "-T", "-e", "RAG_REQUIRE_PREPARED_INDEX=0", "-e", f"OMP_NUM_THREADS={threads}",
                           "api", "python", "-m", "App.prepare_index")
        self.numbers["index_seconds"] = round(time.time() - started)
        started = time.time()
        self.stack.up(*SCALED)
        self.numbers["application_seconds"] = round(time.time() - started)
        self.body = json.loads(self.stack.inside(
            "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/claim').read().decode())"))

    def instances(self):
        counts = {name: len(self.stack.containers(name)) for name in ("api", "worker", "relay")}
        self.check("2 API containers, 2 workers and 2 relays run", counts == {"api": 2, "worker": 2, "relay": 2}, counts)
        ids = [item for name in ("api", "worker", "relay") for item in self.stack.containers(name)]
        states = [json.loads(docker("inspect", "--format", "{{json .HostConfig.ReadonlyRootfs}}", item)) for item in ids]
        users = {docker("exec", item, "id", "-u") for item in ids}
        self.check("they run without root on a read-only file system", all(states) and users == {"10001"}, f"uid {users}")
        migrations = self.stack.compose("ps", "-a", "--format", "json", "migrate")
        self.check("migrations ran once, as a job that ended", '"ExitCode":0' in migrations and '"State":"exited"' in migrations)

    def balancing(self):
        self.new_log()
        answers = [Client(self.base)("GET", "/readyz")[0] for _ in range(40)]
        upstreams = {line["upstream"] for line in self.new_log() if line["path"] == "/readyz"}
        self.check("the gateway spreads requests over both API containers", answers == [200] * 40 and len(upstreams) == 2,
                   f"{len(upstreams)} containers answered 40 requests")
        time.sleep(1)
        open_now = self.stack.kept_open()
        self.numbers["gateway_connections_kept_open"] = len(open_now)
        self.check("the gateway keeps no connection to the API open between requests", not open_now,
                   f"{len(open_now)} open after 40 requests")
        # The page sends an id with every question and shows no answer that comes back with another id.
        # A greeting is answered without a language model.
        sent = f"smoke-{self.run_id}"
        request = urllib.request.Request(self.base + "/ask", json.dumps({"question": "Salam"}).encode(),
                                         {"Content-Type": "application/json", "X-Request-ID": sent}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=120) as reply:
                returned = reply.headers.get("X-Request-ID")
        except Exception as error:  # refused, failed or timed out
            returned = type(error).__name__
        self.check("an answer comes back with the request id that the page sent", returned == sent,
                   f"sent {sent}, got {returned}")

    def accounts(self):
        emails = {name: f"smoke-{name}-{self.run_id}@example.com" for name in self.passwords}
        created = [client("POST", "/auth/register", {"email": emails[name], "password": self.passwords[name]})[0]
                   for name, client in (("claimant", self.claimant), ("reviewer", self.reviewer))]
        self.stack.compose("run", "--rm", "-T", "migrate", "python", "-m", "App.migrate", "--grant-reviewer", emails["reviewer"])
        self.new_log()
        sessions = [self.reviewer("GET", "/auth/session") for _ in range(20)]
        upstreams = {line["upstream"] for line in self.new_log() if line["path"] == "/auth/session"}
        self.check("a session that one container created is valid on the other",
                   created == [201, 201] and all(status == 200 and body["reviewer"] for status, body in sessions)
                   and len(upstreams) == 2, f"20 requests, {len(upstreams)} containers")

    def cached(self):
        return len(self.stack.compose("exec", "-T", "redis", "redis-cli", "--scan", "--pattern", "rag:search:1:*").split())

    def cache_hits(self):
        """How often Redis found what it was asked for, since it started."""
        stats = self.stack.compose("exec", "-T", "redis", "redis-cli", "info", "stats")
        return int(re.search(r"keyspace_hits:(\d+)", stats).group(1))

    def search_cache(self):
        body = self.search
        before, timed = self.cache_hits(), []
        for _ in range(8):
            started = time.time()
            status, answer = Client(self.base)("POST", "/search", body)
            timed.append((status, json.dumps(answer and answer.get("hits"), sort_keys=True), time.time() - started))
        same = len({hits for _, hits, _ in timed}) == 1 and all(status == 200 for status, _, _ in timed)
        first, later = timed[0][2], statistics.median(item[2] for item in timed[2:])
        self.numbers["search_first_ms"], self.numbers["search_cached_ms"] = round(first * 1000), round(later * 1000)
        self.answer = timed[0][1]
        hits = self.cache_hits() - before
        self.check("a repeated search is answered from Redis with the same result, on either container",
                   same and hits >= 7 and self.cached() >= 1 and json.loads(self.answer),
                   f"first {first * 1000:.0f} ms, then {later * 1000:.0f} ms; {hits} of 7 repeats found in Redis")

    def crash_of_an_api_container(self):
        self.new_log()
        with Load(self.reviewer, [reads, reads, reads, searches("a"), searches("b")]) as load:
            time.sleep(6)
            killed = time.time()
            self.stack.kill("api")
            time.sleep(16)
        lines = self.new_log()
        safe, unsafe = load.failures("GET"), load.failures("POST")
        total = len(load.results)
        self.numbers["api_crash"] = {
            "requests": total, "failed_reads": len(safe), "failed_searches": len(unsafe),
            "slowest_read_seconds": round(max(item["seconds"] for item in load.results if item["method"] == "GET"), 1)}
        self.check("no request that is safe to repeat failed when an API container was killed", not safe,
                   f"{sum(item['method'] == 'GET' for item in load.results)} GET requests, {len(safe)} failed")
        late = [item for item in unsafe if item["at"] > killed + 5]
        self.check("only searches that the killed container was working on failed", len(unsafe) <= 2 and not late,
                   f"{len(unsafe)} of {sum(item['method'] == 'POST' for item in load.results)} POST requests, statuses "
                   f"{sorted({str(item['status']) for item in unsafe})}")
        # A POST may go to a second container only if the first one got nothing of it.
        twice = [line for line in lines if line["method"] == "POST" and "," in line["upstream"]
                 and any(int(sent) for sent in re.split(r"[,:]\s*", line["sent"])[:-1] if sent.isdigit())]
        moved = [line for line in lines if line["method"] == "GET" and "," in line["upstream"]]
        self.check("the gateway sent no POST request a second time", not twice,
                   f"{sum(line['method'] == 'POST' for line in lines)} POST lines; {len(moved)} GET requests moved to the other container")
        self.stack.up(*SCALED)
        self.wait("both API containers answer again", lambda: self.spread(), 120)
        self.check("the replaced API container takes requests again", True)

    def spread(self):
        self.new_log()
        for _ in range(20):
            Client(self.base)("GET", "/readyz")
        return len({line["upstream"] for line in self.new_log() if line["path"] == "/readyz" and line["status"] == "200"}) == 2

    def rolling_restart(self):
        """What an update does: a container is asked to stop, finishes its requests, and a new one takes its place."""
        self.new_log()
        # Searches that are in the cache: POST requests that are quick, so that many of them meet the stop.
        repeated = lambda _: ("POST", "/search", self.search)  # noqa: E731
        with Load(self.reviewer, [reads, reads, reads, repeated, repeated]) as load:
            time.sleep(5)
            victim = self.stack.containers("api")[0]
            docker("stop", "--time", "60", victim)
            time.sleep(5)
            self.stack.up(*SCALED)
            time.sleep(5)
        failed, posts = load.failures(), sum(item["method"] == "POST" for item in load.results)
        self.numbers["rolling_restart"] = {"requests": len(load.results), "posts": posts, "failed": len(failed)}
        self.check("no request at all failed while an API container was stopped and replaced", not failed and posts > 50,
                   f"{len(load.results)} requests, {posts} of them POST, {len(failed)} failed "
                   f"{sorted({str(item['status']) for item in failed})}")

    def jobs(self):
        stats = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/').read().decode())"
        before = json.loads(self.stack.inside(stats))
        started = time.time()
        answers = self.submit(self.claims)
        ids = [body["id"] for status, body in answers if status == 202]
        self.check(f"{self.claims} claims are accepted at once", len(ids) == self.claims,
                   f"{(time.time() - started) * 1000 / self.claims:.0f} ms per claim")
        time.sleep(3)
        self.stack.kill("worker")
        self.stack.kill("relay")
        shown = self.settle(ids, {"running"}, 420)
        self.numbers["analysis_seconds"] = round(time.time() - started)
        states = sorted({(item["status"], (item.get("job") or {}).get("status")) for item in shown.values()})
        self.check("every claim was analyzed although a worker and a relay were killed meanwhile",
                   states == [("awaiting_review", "succeeded")], f"{states} after {self.numbers['analysis_seconds']} s")
        after = json.loads(self.stack.inside(stats))
        calls = {name: after[name] - before.get(name, 0) for name in after}
        self.numbers["model_calls"] = calls
        # The killed worker held at most AGENT_WORKERS (2) claims, and only the step it was in may run again.
        self.check("agents that had finished did not run again for the claims of the killed worker",
                   all(self.claims <= count <= self.claims + 2 for count in calls.values()), calls)
        self.stack.up(*SCALED)
        decision = {"action": "edit", "outcome": "approve", "amount": "1100.50", "currency": "AZN", "comment": "smoke test"}
        decided = [self.reviewer("POST", f"/claims/analyses/{analysis}/decision", decision)[0] for analysis in ids]
        again = self.reviewer("POST", f"/claims/analyses/{ids[0]}/decision", {"action": "reject"})[0]
        stranger = self.claimant("POST", f"/claims/analyses/{ids[1]}/decision", {"action": "reject"})[0]
        self.check("the expert decides every claim; a second decision and a decision by the claimant are refused",
                   decided == [202] * len(ids) and again == 409 and stranger in {403, 404}, f"{again}, {stranger}")
        shown = self.settle(ids, {"awaiting_review", "finalizing"}, 180)
        self.check("every decision became final", {item["status"] for item in shown.values()} == {"completed"})
        self.ledger(ids)

    def ledger(self, ids):
        """Nothing is lost, nothing waits and nothing was handled twice."""
        count, these = len(ids), ", ".join(f"'{analysis}'" for analysis in ids)
        rows = self.stack.sql(f"SELECT status, count(*) FROM claim_analyses WHERE id IN ({these}) GROUP BY 1 ORDER BY 1")
        waiting = self.stack.sql("SELECT count(*) FROM outbox_events WHERE published_at IS NULL")
        receipts = self.stack.sql("SELECT count(*), count(DISTINCT (consumer, event_id)) FROM processed_events")
        reviews = self.stack.sql(f"SELECT count(*) FROM claim_reviews WHERE analysis_id IN ({these})")
        total, distinct = receipts.split("|")
        self.wait("the queues are empty", lambda: not any(self.stack.queues().values()), 60)
        queues = self.stack.queues()
        self.check("the database holds every claim once and one decision each", rows == f"completed|{count}" and reviews == str(count),
                   f"{rows}, {reviews} decisions")
        self.check("no event waits in the outbox, in a queue or among the dead letters",
                   waiting == "0" and not any(queues.values()), f"{len(queues)} queues empty")
        self.check("every event was handled exactly once", total == distinct and int(total) >= 2 * count, f"{total} receipts")

    def database_away(self):
        """The primary is away for ten seconds, as during a failover, and then answers at the same address again."""
        with Load(self.reviewer, [reads, reads, reads]) as load:
            time.sleep(3)
            self.stack.compose("stop", "postgres")
            away = time.time()
            ready = [Client(self.base)("GET", "/readyz") for _ in range(3)]
            time.sleep(10)
            self.stack.compose("start", "postgres")
            self.wait("PostgreSQL accepts connections", lambda: self.stack.compose(
                "exec", "-T", "postgres", "pg_isready", "-h", "127.0.0.1", "-U", "insurance", check=False).strip().endswith("accepting connections"), 60, 0.5)
            back = time.time()
            time.sleep(25)
        failed = load.failures(since=away)
        last = max((item["at"] + item["seconds"] for item in failed), default=back)
        health = load.failures(path="/health")
        self.numbers["database_away"] = {"seconds_away": round(back - away, 1), "failed_requests": len(failed),
                                         "seconds_until_normal": round(max(0.0, last - back), 1)}
        self.check("requests that need the database failed while it was away, and only those", failed and not health,
                   f"{len(failed)} of {len(load.results)} requests, statuses {sorted({str(item['status']) for item in failed})}")
        self.check("the API stayed ready for questions and search meanwhile",
                   all(status == 200 for status, _ in ready) and {body["status"] for _, body in ready} == {"degraded"},
                   f"/readyz answers 200 with {sorted({body['status'] for _, body in ready if body})}")
        self.check("once PostgreSQL was back the API worked again by itself", last - back <= 20 and not load.failures(since=back + 20),
                   f"normal {max(0.0, last - back):.1f} s after it was back")
        status, body = self.submit(1)[0]
        shown = self.settle([body["id"]], {"running"}, 240) if status == 202 else {}
        self.check("workers and relays also found the database again", [item["status"] for item in shown.values()] == ["awaiting_review"])

    def cache_away(self):
        body = self.search
        self.stack.compose("stop", "redis")
        answers = [Client(self.base)("POST", "/search", body) for _ in range(4)]
        same = all(status == 200 and json.dumps(answer.get("hits"), sort_keys=True) == self.answer for status, answer in answers)
        self.check("search gives the same answer without Redis", same, f"statuses {[status for status, _ in answers]}")
        self.stack.compose("start", "redis")
        self.wait("searches are cached again", lambda: Client(self.base)("POST", "/search", body)[0] == 200 and self.cached() >= 1, 60)
        self.check("the cache is used again once Redis is back, without a restart", True)

    def broker_away(self):
        self.stack.compose("stop", "rabbitmq")
        status, body = self.submit(1)[0]
        waiting = self.stack.sql("SELECT count(*) FROM outbox_events WHERE published_at IS NULL")
        self.check("a claim is accepted while RabbitMQ is away and waits in the outbox", status == 202 and waiting == "1")
        self.stack.up("rabbitmq")
        shown = self.settle([body["id"]], {"running"}, 300) if status == 202 else {}
        self.check("it is analyzed once RabbitMQ is back", [item["status"] for item in shown.values()] == ["awaiting_review"])

    def replication(self):
        state = self.stack.sql("SELECT state || '/' || sync_state FROM pg_stat_replication")
        recovering = self.stack.sql("SELECT pg_is_in_recovery()", "postgres-replica")
        self.check("the replica follows the primary", state == "streaming/async" and recovering == "t", state)
        lists = [self.reviewer("GET", "/claims/analyses?limit=50") for _ in range(10)]
        complete = all(status == 200 and len(body["analyses"]) >= self.claims for status, body in lists)
        self.stack.compose("stop", "postgres-replica")
        without = [self.reviewer("GET", "/claims/analyses?limit=50")[0] for _ in range(10)]
        self.stack.compose("start", "postgres-replica")
        self.check("lists of claims are complete, and still answered when the replica is away", complete and without == [200] * 10)

    def observability(self):
        prometheus, jaeger = f"http://127.0.0.1:{self.stack.port + 2}", f"http://127.0.0.1:{self.stack.port + 1}"

        def names():
            return set(Client(prometheus)("GET", "/api/v1/label/__name__/values")[1]["data"])
        try:
            self.wait("the metrics arrive", lambda: set(METRICS) <= names(), 90, 5)
        except Failed:
            pass
        found = names()
        self.check("Prometheus holds the metrics of the API, the workers and the relays", set(METRICS) <= found,
                   f"missing {sorted(set(METRICS) - found)}" if set(METRICS) - found else f"{len(METRICS)} of {len(METRICS)}")

        def value(query):
            result = Client(prometheus)("GET", "/api/v1/query?query=" + urllib.parse.quote(query))[1]["data"]["result"]
            return float(result[0]["value"][1]) if result else None
        hits = value('sum(search_cache_requests_total{outcome="hit"})')
        asked = value("sum(search_cache_requests_total)")
        self.numbers["search_cache"] = {"hits": hits, "requests": asked}
        self.check("searches answered from the cache are counted", bool(hits) and bool(asked), f"{hits:.0f} of {asked:.0f}" if hits and asked else "")
        self.check("RabbitMQ reports its queues to Prometheus", value('up{job="rabbitmq"}') == 1.0)
        rules = Client(prometheus)("GET", "/api/v1/rules")[1]["data"]["groups"]
        alerts = [rule for group in rules for rule in group["rules"]]
        self.numbers["alerts_firing"] = sorted(rule["name"] for rule in alerts if rule["state"] == "firing")
        self.check("the alert rules are loaded and can be evaluated", len(alerts) >= 14 and all(rule["health"] in {"ok", "unknown"} for rule in alerts),
                   f"{len(alerts)} rules, firing: {self.numbers['alerts_firing'] or 'none'}")
        now = datetime.now(timezone.utc)
        query = urllib.parse.urlencode({
            "query.service_name": "insurance-assistant-worker", "query.search_depth": 200,
            "query.start_time_min": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "query.start_time_max": (now + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")})
        found = Client(jaeger)("GET", "/api/v3/traces?" + query, timeout=120)[1]["result"]["resourceSpans"]
        services, names = {}, {}
        for resource in found:
            service = next(item["value"]["stringValue"] for item in resource["resource"]["attributes"] if item["key"] == "service.name")
            for span in (span for scope in resource["scopeSpans"] for span in scope["spans"]):
                services.setdefault(span["traceId"], set()).add(service)
                names.setdefault(span["traceId"], set()).add(span["name"])
        whole = [trace for trace, seen in services.items() if seen >= set(SERVICES)]
        path = {"POST /claims/analyses", "publish claim.submitted", "process claims.analysis", "llm openrouter", "postgres transaction"}
        self.check("one trace leads from the request over the relay and the broker to the worker and its model calls",
                   any(path <= names[trace] for trace in whole), f"{len(whole)} of {len(services)} traces of the worker")
        text = json.dumps(found, ensure_ascii=False)
        self.check("the traces hold no text of a claim", not [marker for marker in self.markers() if marker in text])

    def backup_and_restore(self):
        """A copy of the database, a loss after it, and the way back as docs/operations.md describes it."""
        backup = ("run", "--rm", "-T", "backup")
        # In the copy, one analysis waits for a worker: its event is published and no worker runs.
        self.stack.compose("stop", "worker")
        status, body = self.submit(1)[0]
        if status != 202:
            raise Failed(f"The claim was not accepted: {status}")
        unfinished = body["id"]
        self.wait("the event of the claim is published",
                  lambda: self.stack.sql("SELECT count(*) FROM outbox_events WHERE published_at IS NULL") == "0", 60)
        before = self.stack.sql(ROWS)
        waiting = self.stack.sql("SELECT count(*) FROM claim_analyses WHERE status IN ('running', 'finalizing')")
        started = time.time()
        made = self.stack.compose(*backup, "once")
        copy = re.search(r"Copy (\S+): (\d+) bytes, (\d+) tables", made)
        listed = self.stack.compose(*backup, "list")
        fresh, _ = self.stack.attempt(*backup, "fresh")
        self.numbers["backup"] = {"seconds": round(time.time() - started, 1), "bytes": int(copy.group(2)) if copy else None}
        self.check("a copy of the database is made, read back and listed", copy and copy.group(1) in listed and fresh == 0, made.strip())
        if not copy:
            raise Failed("There is no copy to restore")
        name = copy.group(1)

        # After the copy: the worker analyzes the claim, a person registers, a claim arrives, and decisions are deleted by mistake.
        self.stack.up(*SCALED)
        self.settle([unfinished], {"running"}, 240)
        late, password = Client(self.base), secrets.token_urlsafe(18)
        late("POST", "/auth/register", {"email": f"late-{self.run_id}@example.com", "password": password})
        lost = self.submit(1)[0][1]["id"]
        self.settle([lost], {"running"}, 240)
        self.stack.sql("DELETE FROM claim_reviews")

        code, output = self.stack.attempt(*backup, "restore", name, "--replace")
        left = self.stack.sql("SELECT count(*) FROM pg_database WHERE datname <> 'insurance' AND datname LIKE 'insurance\\_%'")
        self.check("a restore under the running application is refused and changes nothing",
                   code != 0 and "Nothing was replaced" in output and self.stack.sql("SELECT count(*) FROM claim_reviews") == "0"
                   and left == "0", output.strip().splitlines()[-1] if output.strip() else code)

        started = time.time()
        self.stack.compose("stop", "api", "worker", "relay")
        code, output = self.stack.attempt(*backup, "restore", name, "--replace")
        after = self.stack.sql(ROWS)
        kept = self.stack.sql("SELECT count(*) FROM pg_database WHERE datname LIKE 'insurance\\_replaced\\_%'")
        self.check("with the application stopped, the database is again what it was when the copy was made",
                   code == 0 and after == before, f"rows {after}" if after == before else f"{before} became {after}: {output[-300:]}")
        self.check("what the database held before the restore is kept under another name", kept == "1")
        again = self.stack.compose("run", "--rm", "-T", "relay", "python", "-m", "App.worker", "republish")
        self.stack.up(*SCALED)
        self.numbers["restore_seconds"] = round(time.time() - started)
        # Every API container was away, so the gateway has to look their addresses up again before it reaches one.
        # What an operator does after a restore: ask until the gateway answers, for at most 30 seconds.
        back, reached = time.time(), False
        while not reached and time.time() - back < 30:
            reached = Client(self.base)("GET", "/readyz")[0] == 200 or time.sleep(0.5) or False
        self.numbers["gateway_after_restore_seconds"] = round(time.time() - back, 1)
        self.check("the gateway reaches the API again within 30 s after all its containers were replaced", reached,
                   f"waited {self.numbers['gateway_after_restore_seconds']} s")

        session = self.claimant("GET", "/auth/session")[0]
        gone = (late("GET", "/auth/session")[0], Client(self.base)("POST", "/auth/login", {
            "email": f"late-{self.run_id}@example.com", "password": password})[0], self.reviewer("GET", f"/claims/analyses/{lost}")[0])
        self.check("the application runs on it: earlier sessions are valid, and what came after the copy is gone",
                   session == 200 and gone == (401, 401, 404), f"session {session}; late account and claim {gone}")
        shown = self.settle([unfinished], {"running"}, 240)
        self.check("the analysis that was unfinished in the copy is published again and analyzed",
                   waiting != "0" and again.startswith(f"{waiting} events")
                   and [item["status"] for item in shown.values()] == ["awaiting_review"], again.strip())
        if "postgres-replica" in self.stack.compose("ps", "--services"):
            primary = self.stack.sql(ROWS)
            self.wait("the replica follows", lambda: self.stack.sql(ROWS, "postgres-replica") == primary, 60)
            self.check("the replica followed the restore", True, f"rows {primary}")

    def markers(self):
        return [self.body["description"][:40], "050 123 45 67", self.body["policy_text"][:40], self.body["documents"][0]["text"][:30]]

    def privacy(self):
        # A query string with a word that nothing else writes, to an address that exists and to one that does not.
        word = f"asked{secrets.token_hex(6)}"
        for path in (f"/claims/analyses?limit=1&word={word}", f"/nowhere/{word}?next={word}"):
            self.reviewer("GET", path)
        try:  # the API writes its line after the answer has left
            self.wait("the API wrote the line of the last request", lambda: "GET unmatched 404" in self.stack.compose(
                "logs", "--no-color", "--no-log-prefix", "--since", "2m", "api"), 20)
        except Failed:
            pass  # the check below reports it
        logs = self.stack.compose("logs", "--no-color")
        hidden = self.markers() + list(self.passwords.values()) + list(self.stack.secrets.values())
        found = [index for index, marker in enumerate(hidden) if marker in logs]
        self.check("no log holds text of a claim, a password or a secret", not found,
                   f"{len(logs.splitlines())} lines of all containers")
        api = self.stack.compose("logs", "--no-color", "--no-log-prefix", "api")
        wrong = request_log_problems(api, logs, word)
        self.check("no log holds a query string, and the API names routes and not addresses", not wrong,
                   "; ".join(wrong) or f"{len(REQUEST.findall(api))} request lines of the API")

    def run(self, overlays):
        phases = [self.instances, self.balancing, self.accounts, self.search_cache, self.crash_of_an_api_container,
                  self.rolling_restart, self.jobs, self.database_away, self.cache_away, self.broker_away,
                  self.backup_and_restore]
        phases += [self.replication] if "replication" in overlays else []
        phases += [self.observability] if "observability" in overlays else []
        print("Starting the stack", flush=True)
        self.start(overlays)
        for phase in [*phases, self.privacy]:
            print(phase.__name__.replace("_", " "), flush=True)
            started = time.time()
            try:
                phase()
            except Failed as error:
                self.check(phase.__name__.replace("_", " "), False, error)
            except Exception as error:  # a mistake in this script must not hide the phases after it
                self.check(phase.__name__.replace("_", " "), False, f"{type(error).__name__}: {error}")
            self.numbers.setdefault("phase_seconds", {})[phase.__name__] = round(time.time() - started)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--image-tag", default="smoke", help="tag of insurance-assistant-english to test (default smoke)")
    parser.add_argument("--build", action="store_true", help="build the image first")
    parser.add_argument("--with", dest="overlays", default="", help="also start: replication,observability")
    parser.add_argument("--claims", type=int, default=8, help="how many claims to analyze (default 8)")
    parser.add_argument("--port", type=int, default=58080, help="port of the gateway on this computer; the next two are used too")
    parser.add_argument("--report", help="write the results to this JSON file")
    parser.add_argument("--logs", help="write the logs of all containers to this file before they are removed")
    parser.add_argument("--keep", action="store_true", help="leave the stack running at the end")
    parser.add_argument("--no-reset", action="store_true", help="keep the volumes of an earlier run, which saves building the index")
    args = parser.parse_args()
    overlays = [name for name in args.overlays.split(",") if name]
    if unknown := set(overlays) - set(OVERLAYS):
        raise SystemExit(f"Unknown: {', '.join(sorted(unknown))}")
    stack = Stack(args.image_tag, overlays, args.port, reuse=args.no_reset)
    test = SmokeTest(stack, args.claims)
    started = time.time()
    try:
        if args.build:
            print("Building the image", flush=True)
            stack.compose("build", "api", "gateway", "backup", timeout=3600)
        if not args.no_reset:
            stack.compose("down", "--volumes", "--remove-orphans")
        test.run(overlays)
    except Failed as error:
        test.check("the test ran to its end", False, error)
    finally:
        if args.logs:
            Path(args.logs).write_text(stack.compose("logs", "--no-color", check=False), encoding="utf-8")
        if not args.keep:
            stack.compose("down", "--volumes", "--remove-orphans", check=False)
    failed = [item for item in test.results if not item["passed"]]
    report = {"image_tag": args.image_tag, "overlays": overlays, "seconds": round(time.time() - started),
              "passed": len(test.results) - len(failed), "failed": len(failed), "checks": test.results, "numbers": test.numbers}
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{report['passed']} checks passed, {report['failed']} failed, in {report['seconds']} s")
    if os.getenv("GITHUB_ACTIONS") == "true":
        for item in failed:
            print(annotation(item, stack.secrets.values()), flush=True)
    print(json.dumps(test.numbers, indent=2, ensure_ascii=False))
    sys.exit(1 if failed or not test.results else 0)


if __name__ == "__main__":
    main()
