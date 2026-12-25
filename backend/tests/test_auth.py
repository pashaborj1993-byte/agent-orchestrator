"""Accounts, and that one user can never reach another user's data."""

import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import PASSWORD, sign_up
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from orchestrator.auth import SESSION_CACHE_S
from orchestrator.config import get_settings
from orchestrator.store.models import LoginSession, User

NOBODY = uuid.UUID(int=0)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/me"), ("GET", "/tasks"), ("GET", f"/tasks/{NOBODY}"), ("GET", "/events"),
        ("GET", "/queue"), ("POST", "/tasks"), ("POST", "/tasks/run"),
        ("POST", f"/tasks/{NOBODY}/review"), ("POST", f"/tasks/{NOBODY}/cancel"),
    ],
)  # fmt: skip
def test_everything_needs_signing_in(anonymous: TestClient, method: str, path: str) -> None:
    body = {"task": "a task", "version": 1, "action": "approve"} if method == "POST" else None
    assert anonymous.request(method, path, json=body).status_code == 401


def test_only_these_routes_are_public(anonymous: TestClient) -> None:
    """A new route has to be protected, or added here on purpose."""
    public = {
        "/health/live", "/health/ready", "/metrics", "/auth/signup", "/auth/signin",
        "/auth/signout",
    }  # fmt: skip
    for path, methods in anonymous.get("/openapi.json").json()["paths"].items():
        for method in methods:
            if path in public:
                continue
            url = path.replace("{task_id}", str(NOBODY))
            body = {"task": "a task", "version": 1, "action": "approve"}
            resp = anonymous.request(method, url, json=body if method == "post" else None)
            assert resp.status_code == 401, f"{method} {path} is open to everyone"


def test_sign_up_in_out(anonymous: TestClient) -> None:
    sign_up(anonymous, "Ada@Example.com")
    assert anonymous.get("/me").json()["email"] == "ada@example.com"
    cookie = anonymous.cookies["orchestrator_session"]
    assert anonymous.post("/auth/signout").status_code == 204
    assert anonymous.get("/me").status_code == 401
    # The old cookie is dead on the server too, not just forgotten by the browser.
    anonymous.cookies.set("orchestrator_session", cookie)
    assert anonymous.get("/me").status_code == 401
    anonymous.cookies.clear()

    creds = {"email": "ada@example.com", "password": PASSWORD}
    resp = anonymous.post("/auth/signin", json=creds)
    assert resp.status_code == 204
    header = resp.headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header
    assert anonymous.get("/me").status_code == 200


def test_wrong_password_and_unknown_email_look_the_same(client: TestClient) -> None:
    a = client.post("/auth/signin", json={"email": "ada@example.com", "password": "wrong"})
    b = client.post("/auth/signin", json={"email": "bob@example.com", "password": "wrong"})
    assert (a.status_code, a.json()) == (b.status_code, b.json()) == (401, a.json())


def test_password_guessing_is_slowed_down(client: TestClient) -> None:
    bad = {"email": "ada@example.com", "password": "wrong"}
    codes = [client.post("/auth/signin", json=bad).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    # The right password is refused as well, or guessing would still work.
    good = client.post("/auth/signin", json={**bad, "password": PASSWORD})
    assert good.status_code == 429 and "retry-after" in good.headers


@pytest.mark.parametrize(
    "body",
    [
        {"email": "ada@example.com", "password": "short"},
        {"email": "not-an-email", "password": PASSWORD},
    ],
)
def test_sign_up_rejects_bad_input(anonymous: TestClient, body: dict[str, str]) -> None:
    assert anonymous.post("/auth/signup", json=body).status_code == 422


def test_email_can_only_be_used_once(client: TestClient) -> None:
    resp = client.post("/auth/signup", json={"email": "ADA@example.com", "password": PASSWORD})
    assert resp.status_code == 409


def test_sign_up_code_and_closed_sign_up(
    anonymous: TestClient, settings_env: pytest.MonkeyPatch
) -> None:
    body = {"email": "ada@example.com", "password": PASSWORD}
    settings_env.setenv("SIGNUP_CODE", "letmein")
    get_settings.cache_clear()
    assert anonymous.post("/auth/signup", json=body).status_code == 403
    assert anonymous.post("/auth/signup", json={**body, "code": "letmein"}).status_code == 201

    settings_env.setenv("SIGNUP_ENABLED", "false")
    get_settings.cache_clear()
    body["email"] = "bob@example.com"
    assert anonymous.post("/auth/signup", json={**body, "code": "letmein"}).status_code == 403


def test_users_cannot_see_or_change_each_others_tasks(client: TestClient) -> None:
    task = client.post("/tasks", json={"task": "Research something uncertain"}).json()
    task = client.get(f"/tasks/{task['id']}").json()
    assert task["status"] == "awaiting_human"
    ada = dict(client.cookies)
    client.cookies.clear()
    sign_up(client, "bob@example.com")

    assert client.get("/tasks").json() == []
    url, seen = f"/tasks/{task['id']}", {"version": task["version"]}
    assert client.get(url).status_code == 404
    assert client.post(f"{url}/cancel", json=seen).status_code == 404
    review = client.post(f"{url}/review", json={"action": "approve", **seen})
    assert review.status_code == 404
    stale = client.post(f"{url}/review", json={"action": "approve", "version": 1})
    assert stale.status_code == 404 and "task" not in stale.json()  # no leak through a 409

    client.cookies.clear()
    client.cookies.update(ada)
    assert client.get(url).json()["version"] == task["version"]


def test_agents_recall_only_the_users_own_tasks(client: TestClient) -> None:
    client.post("/tasks", json={"task": "Write about the secret merger plan"})
    client.cookies.clear()
    sign_up(client, "bob@example.com")
    memory = client.app.state.service.memory  # type: ignore[attr-defined]
    seen: list[Any] = []
    search = memory.search

    async def spy(user_id: uuid.UUID, query: str, k: int = 3) -> Any:
        hits = await search(user_id, query, k)
        seen.append((user_id, hits))
        return hits

    memory.search = spy
    client.post("/tasks", json={"task": "Write about the secret merger plan"})
    [(_, hits)] = seen
    assert hits == []


def test_database_holds_no_usable_secrets(client: TestClient) -> None:
    async def rows() -> tuple[User, LoginSession]:
        async with async_sessionmaker(client.app.state.engine)() as s:  # type: ignore[attr-defined]
            user = (await s.scalars(select(User))).one()
            return user, (await s.scalars(select(LoginSession))).one()

    user, session = client.portal.call(rows)  # type: ignore[union-attr]
    assert PASSWORD not in user.password_hash and user.password_hash.startswith("scrypt$")
    assert client.cookies["orchestrator_session"] != session.token_hash


def test_disabled_user_is_signed_out(client: TestClient) -> None:
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    client.portal.call(accounts.set_disabled, "ada@example.com", True)  # type: ignore[union-attr]
    assert client.get("/me").status_code == 401
    creds = {"email": "ada@example.com", "password": PASSWORD}
    assert client.post("/auth/signin", json=creds).status_code == 401


def test_open_session_ends_soon_after_the_account_is_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    assert client.get("/me").status_code == 200  # the session is now remembered for a moment
    client.portal.call(accounts.set_disabled, "ada@example.com", True)  # type: ignore[union-attr]
    later = time.monotonic() + SESSION_CACHE_S
    monkeypatch.setattr("orchestrator.auth.time", SimpleNamespace(monotonic=lambda: later))
    assert client.get("/me").status_code == 401


def test_signing_out_works_at_once(client: TestClient) -> None:
    token = client.cookies["orchestrator_session"]
    assert client.get("/me").status_code == 200
    assert client.post("/auth/signout").status_code == 204
    client.cookies.set("orchestrator_session", token)  # as if someone had copied it
    assert client.get("/me").status_code == 401


def test_password_reset_ends_every_session(client: TestClient) -> None:
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    new = "another long password"
    client.portal.call(accounts.set_password, "ada@example.com", new)  # type: ignore[union-attr]
    assert client.get("/me").status_code == 401
    creds = {"email": "ada@example.com", "password": new}
    assert client.post("/auth/signin", json=creds).status_code == 204
