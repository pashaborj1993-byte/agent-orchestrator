"""Client for the sandbox container (sandbox/server.py). One request per connection."""

import asyncio
import json

TIMEOUT_S = 30.0  # the sandbox stops code after 5 s; the rest is time spent waiting for a slot
MAX_REPLY = 1024 * 1024


class SandboxClient:
    def __init__(self, socket_path: str) -> None:
        self._path = socket_path

    async def __call__(self, code: str) -> str:
        """Raises if the sandbox is unavailable. Never falls back to running code here."""
        async with asyncio.timeout(TIMEOUT_S):
            reader, writer = await asyncio.open_unix_connection(self._path, limit=MAX_REPLY)
            try:
                writer.write(json.dumps({"code": code}).encode() + b"\n")
                await writer.drain()
                reply = json.loads(await reader.readline())
            finally:
                writer.close()
        return str(reply["output"])
