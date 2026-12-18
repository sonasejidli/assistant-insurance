"""A stand-in for the model provider, so that tests of the running application send no text to anyone.

It answers the chat requests of the OpenRouter SDK with the reply that fits the schema named in the system message,
the same replies the unit tests of the agents use for the claim in tests/agents/support.py.

    python -m tests.smoke.model_stub            # port 8080, STUB_DELAY_SECONDS between request and reply
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import threading
import time

from tests.agents.support import CLAIM, replies


# The index of a real installation holds other passages than the unit tests, so the legal agent states nothing here.
REPLIES = replies(LegalOutput={"findings": []})
# The claim these replies fit, as the API takes it. Their quotes are checked against its text.
BODY = {"description": CLAIM.description, "policy_text": CLAIM.policy_text, "language": CLAIM.language,
        "documents": [{"name": item.name, "text": item.text} for item in CLAIM.documents]}


class Stub(ThreadingHTTPServer):
    """delay: seconds before every reply. failures: statuses to answer first, one per request. seen: schema names."""

    daemon_threads = True

    def __init__(self, address=("127.0.0.1", 0), *, delay=0.0, failures=()):
        super().__init__(address, Handler)
        self.delay, self.failures, self.seen = delay, list(failures), []

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/api/v1"

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self


class Handler(BaseHTTPRequestHandler):
    server: Stub
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass  # the requests hold the text of the claim

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        """/claim: the claim to submit. Anything else: how often each schema was asked for, to see what ran twice."""
        if self.path == "/claim":
            return self.answer(200, BODY)
        self.answer(200, {name: self.server.seen.count(name) for name in sorted(set(filter(None, self.server.seen)))})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        time.sleep(self.server.delay)
        if self.server.failures:
            status = self.server.failures.pop(0)
            return self.answer(status, {"error": {"code": status, "message": "stub failure"}})
        system = next((message["content"] for message in request["messages"] if message["role"] == "system"), "")
        if not isinstance(system, str):
            system = " ".join(part.get("text", "") for part in system)
        names = re.findall(r'"title": "(\w+Output)"', system)
        self.server.seen.append(names[-1] if names else None)
        text = json.dumps(REPLIES[names[-1]]) if names else "ok"
        self.answer(200, {
            "id": "stub-1", "object": "chat.completion", "created": int(time.time()), "model": request.get("model", "stub"),
            "system_fingerprint": None,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        })


if __name__ == "__main__":
    stub = Stub(("0.0.0.0", int(os.getenv("STUB_PORT") or 8080)), delay=float(os.getenv("STUB_DELAY_SECONDS") or 0))
    print("model stub ready", flush=True)
    stub.serve_forever()
