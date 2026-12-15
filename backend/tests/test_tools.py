import pytest

from orchestrator.tools.base import Tool
from orchestrator.tools.calculator import evaluate
from orchestrator.tools.python_exec import run_python


@pytest.mark.parametrize(
    ("expr", "expected"),
    [("2 + 3 * 4", 14), ("(2 + 3) * 4", 20), ("-2 ** 2", -4), ("sqrt(16)", 4.0), ("10 % 3", 1)],
)
def test_calculator(expr: str, expected: float) -> None:
    assert evaluate(expr) == expected


@pytest.mark.parametrize(
    "expr",
    ["__import__('os').system('id')", "open('/etc/passwd')", "2 ** 99999", "x + 1", "[1, 2]"],
)
def test_calculator_rejects_unsafe_or_unsupported(expr: str) -> None:
    with pytest.raises((ValueError, SyntaxError)):
        evaluate(expr)


async def test_run_python_returns_stdout() -> None:
    assert (await run_python("print(sum(range(10)))")).strip() == "45"


async def test_run_python_reports_errors() -> None:
    out = await run_python("raise SystemExit(3)")
    assert out.startswith("exit code 3")


async def test_run_python_has_no_secrets_in_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    out = await run_python("import os; print(os.environ.get('OPENAI_API_KEY'))")
    assert out.strip() == "None"


async def test_run_python_times_out() -> None:
    out = await run_python("while True: pass")
    assert "timed out" in out or "exit code" in out  # CPU rlimit may kill it first


async def test_tool_errors_become_observations() -> None:
    async def boom(_: str) -> str:
        raise RuntimeError("nope")

    assert await Tool("t", "d", boom).run("x") == "ERROR: RuntimeError: nope"


async def test_tool_output_is_truncated() -> None:
    async def big(_: str) -> str:
        return "x" * 10_000

    out = await Tool("t", "d", big).run("")
    assert len(out) < 4100
    assert out.endswith("[truncated]")
