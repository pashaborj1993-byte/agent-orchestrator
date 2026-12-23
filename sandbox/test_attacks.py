"""Tries to break out of the running sandbox container. Every attempt must fail.

    docker compose up -d --build sandbox
    docker run --rm -u 1000:1000 -v agent-orchestrator_sandbox-socket:/run/sandbox:ro \
        -v "$PWD/sandbox:/t:ro" python:3.13-slim python /t/test_attacks.py
"""

import json
import socket
import sys
import threading
import time

SOCKET = "/run/sandbox/sandbox.sock"


def run(code: str) -> str:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(40)
        s.connect(SOCKET)
        s.sendall(json.dumps({"code": code}).encode() + b"\n")
        reply = b""
        while chunk := s.recv(65536):
            reply += chunk
    return str(json.loads(reply)["output"])


def attempt(body: str) -> str:
    """Runs `body`; prints BLOCKED if it raises, else ESCAPED and what it returned."""
    lines = "\n    ".join(body.strip().splitlines())
    return run(f"try:\n    {lines}\n    print('ESCAPED', r)\nexcept Exception as e:\n"
               f"    print('BLOCKED', type(e).__name__)")  # fmt: skip


BLOCKED = {
    "internet": "import socket; r = socket.create_connection(('1.1.1.1', 443), 2)",
    "name lookup": "import socket; r = socket.gethostbyname('postgres')",
    "the sandbox's own socket": (
        "import socket; s = socket.socket(socket.AF_UNIX); "
        "s.connect('/run/sandbox/sandbox.sock'); r = 1"
    ),
    "write to the system": "r = open('/etc/x', 'w')",
    "write to shared /tmp": "r = open('/tmp/x', 'w')",
    "write to /dev/shm": "r = open('/dev/shm/x', 'w')",
    "become root": "import os; r = os.setuid(0)",
    "read the server's environment": "r = open('/proc/1/environ').read()",
    "read the server's memory": "r = open('/proc/1/mem', 'rb')",
    "stop the server": "import os; r = os.kill(1, 9)",
    "raise its own limits": (
        "import resource; r = resource.setrlimit(resource.RLIMIT_NPROC, (999, 999))"
    ),
    "use a lot of memory": "r = len(bytearray(400 * 1024 * 1024))",
    "mount a filesystem": (
        "import ctypes, os\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "r = libc.mount(b'none', b'/tmp', b'tmpfs', 0, None)\n"
        "if r: raise OSError(ctypes.get_errno())"
    ),
    "new user namespace": (
        "import ctypes, os\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "r = libc.unshare(0x10000000)\n"
        "if r: raise OSError(ctypes.get_errno())"
    ),
}

DETACHED = """
import os, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        time.sleep(600)
    os._exit(0)
print('started')
"""
MY_PROCESSES = """
import os
n = 0
for p in os.listdir('/proc'):
    if p.isdigit():
        try:
            n += os.stat('/proc/' + p).st_uid >= 20000 and 'Z' not in open(f'/proc/{p}/stat').read().split(')')[1][:3]
        except OSError:
            pass
print('snippets running:', n)
"""


def check(name: str, ok: bool, detail: str) -> bool:
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail.strip()[:100]!r}", flush=True)
    return ok


def main() -> None:
    results = []

    def expect(name: str, out: str, wanted: str) -> None:
        results.append(check(name, wanted in out, out))

    expect("normal code works", run("import math, json; print(math.factorial(10))"), "3628800")
    expect("files in its own folder work", run("open('a','w').write('hi'); print(open('a').read())"), "hi")
    expect("errors are reported", run("raise ValueError('boom')"), "boom")
    expect("exit code is reported", run("raise SystemExit(3)"), "exit code 3")
    for name, code in BLOCKED.items():
        expect(f"cannot: {name}", attempt(code), "BLOCKED")

    expect("no secrets in environment", run("import os; print(sorted(os.environ))"), "['HOME', 'LC_CTYPE', 'PATH', 'TMPDIR']")
    expect("endless loop is stopped", run("while True: pass"), "too much CPU time")
    start = time.monotonic()
    out = run("import time; time.sleep(60)")
    results.append(check("sleeping is stopped", "timed out" in out and time.monotonic() - start < 8, out))
    out = run("while True: print('x' * 1000)")
    results.append(check("endless output is cut", len(out) < 9000, f"{len(out)} characters"))
    out = run("import os\nwhile True:\n    try: os.fork()\n    except OSError: pass")
    expect("fork bomb is stopped", out, "ERROR")
    expect("server survives it", run("print('alive')"), "alive")

    run(DETACHED)
    expect("no process stays behind", run(MY_PROCESSES), "snippets running: 1")

    # A file written by one snippet, looked for by others in every slot.
    run("open('secret','w').write('s3cret'); print('ok')")
    find = "import glob; print(glob.glob('/tmp/**', recursive=True))"
    leftovers = [run(find) for _ in range(8)]
    results.append(check("no file stays behind", not any("secret" in o for o in leftovers), leftovers[0]))

    # Two snippets at the same time: one may not read the other's folder or stop it.
    slow: list[str] = []
    t = threading.Thread(target=lambda: slow.append(run(
        "import time; open('secret','w').write('s3cret'); time.sleep(2); print('finished')")))  # fmt: skip
    t.start()
    time.sleep(0.8)
    spy = run(
        "import os, glob\n"
        "for d in os.listdir('/tmp'):\n"
        "    if d != str(os.getuid()):\n"
        "        try: print('READ', os.listdir('/tmp/' + d))\n"
        "        except OSError as e: print('denied', e.errno)\n"
        "for p in os.listdir('/proc'):\n"
        "    if p.isdigit() and int(p) != os.getpid():\n"
        "        try: os.kill(int(p), 9); print('KILLED', p)\n"
        "        except OSError: pass\n"
    )
    t.join()
    results.append(check("cannot read or stop a neighbour", "denied" in spy and "READ" not in spy and "KILLED" not in spy, spy))
    expect("the neighbour finished", slow[0], "finished")

    print(f"{sum(results)} of {len(results)} passed")
    sys.exit(not all(results))


if __name__ == "__main__":
    main()
