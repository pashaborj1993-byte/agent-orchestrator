"""Runs a few tasks with REAL models and reports quality, time and cost. This spends money.

Set the keys and a hard limit in .env first, never in a chat or in a commit:

    ANTHROPIC_API_KEY=...            and/or  OPENAI_API_KEY=...
    LLM_PROVIDERS=anthropic          or      openai
    TOTAL_MONTHLY_BUDGET_USD=2

    docker compose up --build -d --wait
    python3 scripts/real_model_test.py --yes-spend-money

Every task has an answer that can be checked, so a fluent wrong answer counts as a failure.
"""

import argparse
import sys
import time

TASKS = [
    # (task, texts of which at least one must be in the answer)
    ("Use Python to compute the 30th Fibonacci number, with F(1) = F(2) = 1. Give the number.",
     ["832040", "832,040"]),
    ("What is 17.5% of 2,340, and what is that divided by 7? Give both numbers.", ["58.5"]),
    ("Write a Python function that merges two sorted lists, test it on [1,4,9] and [2,3,10], "
     "and show the merged list.", ["[1, 2, 3, 4, 9, 10]"]),
    ("Research which year the Brandenburg Gate was completed and who designed it. "
     "Answer in one sentence.", ["Langhans"]),
    ("Compare Redis and PostgreSQL as a job queue for a two-person startup. Recommend one, "
     "in at most 150 words.", ["Redis", "Postgres"]),
]  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--yes-spend-money", action="store_true", required=True)
    parser.add_argument("--url", default="http://localhost:3000/api")
    parser.add_argument("--signup-code", default="")
    args = parser.parse_args()
    sys.argv = [sys.argv[0], "--url", args.url, "--signup-code", args.signup_code]
    from e2e import Browser

    user = Browser()
    user.sign_up()
    passed = 0
    for text, wanted in TASKS:
        start = time.monotonic()
        status, task = user.call("POST", "/tasks", {"task": text})
        reviewed = False
        while status in (200, 202) and task["status"] in ("queued", "running", "awaiting_human"):
            time.sleep(1)
            status, task = user.call("GET", f"/tasks/{task['id']}")
            if status == 200 and task["status"] == "awaiting_human":
                reviewed = True
                body = {"action": "approve", "version": task["version"]}
                status, task = user.call("POST", f"/tasks/{task['id']}/review", body)
        if status != 200:
            print(f"STOPPED: {task}")
            break
        ok = task["status"] == "completed" and any(w in (task["answer"] or "") for w in wanted)
        passed += ok
        print(
            f"{'ok  ' if ok else 'FAIL'} {time.monotonic() - start:5.0f} s  ${task['cost_usd']:.4f}"
            f"{'  (asked for review)' if reviewed else ''}  {text[:60]}"
        )
        if not ok:
            print(f"     {task['error'] or task['answer']}")
    _, me = user.call("GET", "/me")
    for m in me["models"]:
        print(f"{m['model']}: {m['calls']} calls, {m['input_tokens']} + {m['output_tokens']} tokens")
    print(f"{passed} of {len(TASKS)} correct, ${me['spent_usd']:.4f} in total")
    sys.exit(passed != len(TASKS))


if __name__ == "__main__":
    main()
