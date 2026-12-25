"""Web search. Uses Wikipedia's public search API: free, no key, good enough for a demo."""

import asyncio
import html
import re

import httpx

from orchestrator import __version__

_TAG = re.compile(r"<[^>]+>")


class WebSearch:
    URL = "https://en.wikipedia.org/w/api.php"

    def __init__(self, client: httpx.AsyncClient, k: int = 5) -> None:
        self._client, self._k = client, k

    async def __call__(self, query: str) -> str:
        for attempt in range(3):
            resp = await self._client.get(
                self.URL,
                params={
                    "action": "query", "list": "search", "srsearch": query,
                    "srlimit": self._k, "format": "json",
                },
                headers={"User-Agent": f"agent-orchestrator/{__version__} (self-hosted)"},
            )  # fmt: skip
            # Servers in a cloud share addresses, so Wikipedia often asks to wait a few seconds.
            wait = resp.headers.get("retry-after", "")
            if resp.status_code != 429 or attempt == 2 or not wait.isdigit():
                break
            await asyncio.sleep(min(int(wait) + 1, 10))
        resp.raise_for_status()
        hits = resp.json().get("query", {}).get("search", [])
        if not hits:
            return "No results."
        lines = []
        for h in hits:
            snippet = html.unescape(_TAG.sub("", h.get("snippet", "")))
            url = "https://en.wikipedia.org/wiki/" + h["title"].replace(" ", "_")
            lines.append(f"- {h['title']} ({url}): {snippet}")
        return "\n".join(lines)
