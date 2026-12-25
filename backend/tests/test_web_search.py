import httpx
import pytest

from orchestrator.tools.web_search import WebSearch

FOUND = {
    "query": {"search": [{"title": "Brandenburg Gate", "snippet": "A <b>gate</b> &amp; more"}]}
}


def client(*replies: httpx.Response) -> httpx.AsyncClient:
    left = list(replies)
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: left.pop(0)))


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    seen: list[float] = []

    async def sleep(s: float) -> None:
        seen.append(s)

    monkeypatch.setattr("orchestrator.tools.web_search.asyncio.sleep", sleep)
    return seen


async def test_waits_as_long_as_asked_and_tries_again(waits: list[float]) -> None:
    busy = httpx.Response(429, headers={"retry-after": "5"})
    out = await WebSearch(client(busy, httpx.Response(200, json=FOUND)))("gate")
    assert out == (
        "- Brandenburg Gate (https://en.wikipedia.org/wiki/Brandenburg_Gate): A gate & more"
    )
    assert waits == [6]


async def test_gives_up_after_three_tries(waits: list[float]) -> None:
    busy = [httpx.Response(429, headers={"retry-after": "900"}) for _ in range(3)]
    with pytest.raises(httpx.HTTPStatusError):
        await WebSearch(client(*busy))("gate")
    assert waits == [10, 10]
