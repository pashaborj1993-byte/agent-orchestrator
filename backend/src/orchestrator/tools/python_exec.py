"""Run a short Python snippet in a separate process ON THIS MACHINE. Development only.

It has CPU, memory and time limits and gets no environment variables, but it can still read
this machine's files and use its network. Real deployments use the sandbox container instead
(CODE_EXEC=sandbox, see sandbox/server.py); this runs only with CODE_EXEC=unsafe-local.
"""

import asyncio
import os
import sys
import tempfile

TIMEOUT_S = 5.0
MAX_OUTPUT = 8000


def _limit() -> None:  # runs in the child before exec (POSIX only)
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))


async def run_python(code: str) -> str:
    with tempfile.TemporaryDirectory() as cwd:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", code,
            cwd=cwd,
            env={"PATH": os.defpath, "PYTHONIOENCODING": "utf-8"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            preexec_fn=_limit if os.name == "posix" else None,  # noqa: PLW1509
        )  # fmt: skip
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return f"ERROR: timed out after {TIMEOUT_S:.0f}s"
    text = out.decode("utf-8", errors="replace")[:MAX_OUTPUT]
    return f"exit code {proc.returncode}\n{text}" if proc.returncode else text or "(no output)"
