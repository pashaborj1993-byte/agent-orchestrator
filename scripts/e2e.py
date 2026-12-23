"""Checks a running stack from the outside, through the web server, like a browser would.

    LLM_PROVIDERS=mock docker compose up --build -d --wait
    python3 scripts/e2e.py                      # needs only Python

Uses the offline mock model, so it costs nothing.
"""

import argparse
import http.cookiejar
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

args = argparse.ArgumentParser()
args.add_argument("--url", default="http://localhost:3000/api")
args.add_argument("--signup-code", default="")
ARGS = args.parse_args()


class Browser:
    def __init__(self) -> None:
        self.email = f"e2e-{uuid.uuid4().hex[:8]}@example.com"
        self.cookies = http.cookiejar.CookieJar()
        self._open = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies)
        ).open

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        req = urllib.request.Request(ARGS.url + path, method=method)
        if body is not None:
            req.data = json.dumps(body).encode()
            req.add_header("content-type", "application/json")
        try:
            with self._open(req, timeout=20) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as err:
            status, raw = err.code, err.read()
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw.decode(errors="replace")

    def sign_up(self) -> None:
        body = {"email": self.email, "password": "a long password", "code": ARGS.signup_code}
        status, reply = self.call("POST", "/auth/signup", body)
        assert status == 201, reply

    def run(self, task: str, until: str) -> dict[str, Any]:
        status, t = self.call("POST", "/tasks", {"task": task})
        assert status == 202, t
        return self.wait(t["id"], until)

    def wait(self, task_id: str, until: str) -> dict[str, Any]:
        for _ in range(120):
            _, t = self.call("GET", f"/tasks/{task_id}")
            if t["status"] == until:
                return t
            assert t["status"] in ("queued", "running"), t
            time.sleep(0.5)
        raise AssertionError(f"still {t['status']}, expected {until}")

    def listen(self, seen: list[dict[str, Any]]) -> None:
        resp = self._open(ARGS.url + "/events", timeout=60)
        assert resp.readline().startswith(b": connected")

        def read() -> None:
            for line in resp:
                if line.startswith(b"data:"):
                    seen.append(json.loads(line[5:]))

        threading.Thread(target=read, daemon=True).start()


def main() -> None:
    ada, bob = Browser(), Browser()
    assert ada.call("GET", "/tasks")[0] == 401
    ada.sign_up()
    bob.sign_up()
    print("ok: two accounts created; nothing is visible without one")

    ada_sees: list[dict[str, Any]] = []
    bob_sees: list[dict[str, Any]] = []
    ada.listen(ada_sees)
    bob.listen(bob_sees)

    done = ada.run("Write Python code to sum a list", "completed")
    [coder] = [r for r in done["results"] if r["worker"] == "coder"]
    [tool] = [c for c in coder["tool_calls"] if c["tool"] == "run_python"]
    assert tool["output"].strip() == "42", tool
    print("ok: a task ran through the queue, and its code ran in the sandbox")

    paused = ada.run("Research something uncertain about dark matter", "awaiting_human")
    review = {"action": "revise", "feedback": "Mention WIMPs", "version": paused["version"]}
    status, reply = ada.call("POST", f"/tasks/{paused['id']}/review", review)
    assert status == 200, reply
    assert "Mention WIMPs" in ada.wait(paused["id"], "completed")["answer"]
    print("ok: it stopped for a human, and continued with the notes")

    assert bob.call("GET", "/tasks") == (200, [])
    assert bob.call("GET", f"/tasks/{done['id']}")[0] == 404
    assert bob.call("POST", f"/tasks/{done['id']}/cancel", {"version": 1})[0] == 404
    time.sleep(0.5)
    assert ada_sees and not bob_sees, (len(ada_sees), len(bob_sees))
    print("ok: the other account sees none of it, live updates included")

    _, me = ada.call("GET", "/me")
    assert me["email"] == ada.email and me["models"][0]["calls"] > 0
    print("ok: usage is counted")

    for path in ("/metrics", "//metrics", "/x/../metrics", "/%6detrics", "/metrics/"):
        assert "orchestrator_" not in str(ada.call("GET", path)[1]), path
    print("ok: monitoring data is not public")

    assert ada.call("POST", "/auth/signout")[0] == 204
    assert ada.call("GET", "/me")[0] == 401
    print("ok: signed out")


if __name__ == "__main__":
    main()
