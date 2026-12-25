"""Runs untrusted Python snippets. This is the only thing in the sandbox container.

The container (see docker-compose.yml) has no network, a read-only filesystem, no secrets, and
limits on memory, CPU and processes. Workers reach it through a Unix socket on a shared volume.

Inside, every snippet gets a slot: its own Linux user and its own empty directory. The server
starts as root only so that it can switch to those users. A snippet therefore can't read, signal
or leave anything behind for another one, and can't open the socket. When it ends, everything
its user still runs is killed and its directory is deleted. If that ever fails, the whole
container stops and Docker starts a clean one.

Protocol: one JSON line in, {"code": "..."}; one JSON line out, {"output": "..."}.
Standard library only, so the image is nothing but Python and this file.
"""

import asyncio
import json
import os
import resource
import shutil
import signal
import sys
from pathlib import Path

SOCKET = os.environ.get("SANDBOX_SOCKET", "/run/sandbox/sandbox.sock")
CLIENT_GID = int(os.environ.get("SANDBOX_CLIENT_GID", "1000"))  # the workers' group
SLOTS = int(os.environ.get("SANDBOX_SLOTS", "4"))
WORKDIR = Path("/tmp")  # noqa: S108 - a private tmpfs in the container
FIRST_UID = 20_000
TIMEOUT_S = 5.0
MAX_OUTPUT = 8_000
MAX_REQUEST = 256 * 1024
MB = 1024 * 1024


def _limits() -> None:  # runs in the child, already as the slot's user
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_AS, (256 * MB, 256 * MB))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MB, MB))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_NPROC, (16, 16))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _processes_of(uid: int) -> bool:
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            try:
                if entry.stat().st_uid == uid:
                    # A zombie is already dead and waits for init to collect it.
                    state = Path(entry.path, "stat").read_text().rpartition(")")[2].split()[0]
                    if state != "Z":
                        return True
            except (FileNotFoundError, ProcessLookupError):
                continue
    return False


async def _kill_all(uid: int) -> None:
    """Kill every process of the slot's user, however it was started or detached."""
    for _ in range(50):
        if not _processes_of(uid):
            return
        pid = os.fork()
        if pid == 0:
            try:
                os.setresuid(uid, uid, uid)
                os.kill(-1, signal.SIGKILL)  # everything this user may signal: only its own
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        await asyncio.sleep(0.02)
    print(f"slot {uid} could not be cleaned; stopping the container", flush=True)
    os._exit(1)


async def _read_output(stream: asyncio.StreamReader) -> bytes:
    """Keep the first MAX_OUTPUT bytes and discard the rest, so output can't fill memory."""
    kept = b""
    while chunk := await stream.read(65536):
        kept += chunk[: MAX_OUTPUT - len(kept)]
    return kept


async def run(code: str, uid: int) -> str:
    home = WORKDIR / str(uid)
    home.mkdir(mode=0o700)
    os.chown(home, uid, uid)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-",  # code goes in on stdin: arguments are visible to others
            cwd=home,
            env={"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(home)},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            user=uid, group=uid, extra_groups=[],
            start_new_session=True,
            preexec_fn=_limits,
        )  # fmt: skip
        assert proc.stdin and proc.stdout
        output = asyncio.create_task(_read_output(proc.stdout))
        timed_out = False
        try:
            async with asyncio.timeout(TIMEOUT_S):
                try:
                    proc.stdin.write(code.encode())
                    await proc.stdin.drain()
                    proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                await proc.wait()
        except TimeoutError:
            timed_out = True
        await _kill_all(uid)  # also closes the output pipe if a detached child held it
        text = (await output).decode("utf-8", errors="replace")
        await proc.wait()
    finally:
        await _kill_all(uid)
        shutil.rmtree(home)
    if timed_out:
        return f"ERROR: timed out after {TIMEOUT_S:.0f}s\n{text}".rstrip()
    if proc.returncode in (-signal.SIGKILL, -signal.SIGXCPU):
        return f"ERROR: stopped for using too much CPU time or memory\n{text}".rstrip()
    if proc.returncode:
        return f"exit code {proc.returncode}\n{text}"
    return text or "(no output)"


async def main() -> None:
    slots: asyncio.Queue[int] = asyncio.Queue()
    for i in range(SLOTS):
        slots.put_nowait(FIRST_UID + i)
    # Directories everyone could write to would let one snippet leave files for the next.
    for shared in (WORKDIR, Path("/dev/shm"), Path("/dev/mqueue")):  # noqa: S108
        if shared.exists():
            shared.chmod(0o755)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            code = str(json.loads(await reader.readline())["code"])
            uid = await slots.get()
            try:
                output = await run(code, uid)
            finally:
                slots.put_nowait(uid)
            writer.write(json.dumps({"output": output}).encode() + b"\n")
            await writer.drain()
        except (ValueError, KeyError, TypeError, ConnectionError) as exc:
            print(f"bad request: {type(exc).__name__}", flush=True)
        finally:
            writer.close()

    Path(SOCKET).unlink(missing_ok=True)
    directory = Path(SOCKET).parent
    os.chown(directory, 0, CLIENT_GID)
    directory.chmod(0o750)
    server = await asyncio.start_unix_server(handle, SOCKET, limit=MAX_REQUEST)
    os.chown(SOCKET, 0, CLIENT_GID)
    os.chmod(SOCKET, 0o660)
    print(f"sandbox ready with {SLOTS} slots", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
