import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Task } from "../api/client";
import { App } from "../App";
import { ToastProvider } from "../components/Toasts";
import { FakeEventSource } from "./setup";

function makeTask(over: Partial<Task> = {}): Task {
  return {
    id: "t1",
    task: "Research quantum things",
    status: "awaiting_human",
    plan: { rationale: "r", subtasks: [] },
    results: [],
    answer: null,
    error: null,
    escalation: {
      reason: "low_confidence",
      threshold: 0.6,
      items: [{ index: 0, worker: "researcher", instruction: "look", content: "maybe", confidence: 0.3 }],
    },
    attempts: 1,
    version: 4,
    cost_usd: 0,
    created_at: "2026-12-15T10:00:00Z",
    updated_at: "2026-12-15T10:00:00Z",
    ...over,
  };
}

const ME = {
  email: "ada@example.com",
  spent_usd: 1.25,
  budget_usd: 5,
  resets_at: "2027-01-01T00:00:00Z",
  max_active_tasks: 3,
  models: [{ model: "model-x", calls: 7, input_tokens: 1000, output_tokens: 500, cost_usd: 1.25 }],
};
let me: () => Response;

type Handler = (url: string, init?: RequestInit) => Promise<Response> | Response;
let handler: Handler;

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

/** A response we resolve by hand, to look at the UI while the request is in flight. */
function deferred() {
  let resolve!: (r: Response) => void;
  const promise = new Promise<Response>((r) => (resolve = r));
  return { promise, resolve };
}

beforeEach(() => {
  me = () => json(ME);
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) =>
    Promise.resolve(String(input).endsWith("/me") ? me() : handler(String(input), init)),
  );
});

function renderApp() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <App />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe("submitting a task", () => {
  it("shows the task at once, then swaps in the server's copy", async () => {
    const post = deferred();
    handler = (url, init) => {
      if (url.endsWith("/tasks?limit=50")) return json([]);
      if (url.endsWith("/tasks") && init?.method === "POST") return post.promise;
      return json(makeTask({ id: "real-1", status: "queued", task: "Write a haiku", version: 1 }));
    };
    renderApp();
    await screen.findByText(/No tasks yet/);

    await userEvent.type(screen.getByLabelText("New task"), "Write a haiku");
    await userEvent.click(screen.getByRole("button", { name: "Start task" }));

    // Before the server answers: already listed, marked pending, and the box is cleared.
    const list = screen.getByRole("list");
    expect(within(list).getByText("Write a haiku")).toBeInTheDocument();
    expect(within(list).getByText(/Queued …/)).toBeInTheDocument();
    expect(screen.getByLabelText("New task")).toHaveValue("");

    await act(async () =>
      post.resolve(json(makeTask({ id: "real-1", status: "queued", task: "Write a haiku", version: 1 }), 202)),
    );
    await waitFor(() => expect(within(list).queryByText(/Queued …/)).not.toBeInTheDocument());
    expect(within(list).getByText("Queued")).toBeInTheDocument();
  });

  it("rolls back and explains when the queue is full (429)", async () => {
    handler = (url, init) => {
      if (url.endsWith("/tasks?limit=50")) return json([]);
      if (init?.method === "POST") return json({ detail: "queue is full" }, 429);
      return json({}, 404);
    };
    renderApp();
    await screen.findByText(/No tasks yet/);
    await userEvent.type(screen.getByLabelText("New task"), "Write a haiku");
    await userEvent.click(screen.getByRole("button", { name: "Start task" }));

    expect(await screen.findByText(/queue is full/i)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/No tasks yet/)).toBeInTheDocument());
  });
});

describe("reviewing an escalated task", () => {
  async function openReview() {
    await userEvent.click(await screen.findByText("Research quantum things"));
    return screen.findByRole("region", { name: "Human review" });
  }

  it("moves the task to Queued the moment you approve", async () => {
    const review = deferred();
    handler = (url, init) => {
      if (url.endsWith("/review")) return review.promise;
      if (url.endsWith("/tasks?limit=50")) return json([makeTask()]);
      if (init?.method !== "POST") return json(makeTask());
      return json({}, 500);
    };
    renderApp();
    const panel = await openReview();
    await userEvent.click(within(panel).getByRole("button", { name: "Approve" }));

    // Optimistic: the review panel is gone and the status says Queued before the server replies.
    expect(screen.queryByRole("region", { name: "Human review" })).not.toBeInTheDocument();
    expect(screen.getAllByText(/Queued …/).length).toBeGreaterThan(0);

    const sent = JSON.parse(String(vi.mocked(fetch).mock.calls.find(([u]) => String(u).endsWith("/review"))![1]!.body));
    expect(sent).toEqual({ action: "approve", version: 4, feedback: null });

    await act(async () => review.resolve(json(makeTask({ status: "queued", version: 5 }))));
    expect(await screen.findByText(/Sent back to the agents/)).toBeInTheDocument();
  });

  it("on 409 adopts the server's state (someone else got there first)", async () => {
    handler = (url, init) => {
      if (url.endsWith("/review"))
        return json(
          { detail: "task changed since you loaded it", task: makeTask({ status: "cancelled", version: 5, escalation: null }) },
          409,
        );
      if (url.endsWith("/tasks?limit=50")) return json([makeTask()]);
      if (init?.method !== "POST") return json(makeTask());
      return json({}, 500);
    };
    renderApp();
    const panel = await openReview();
    await userEvent.click(within(panel).getByRole("button", { name: "Reject" }));

    expect(await screen.findByText(/Not applied: task changed/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText("Cancelled").length).toBeGreaterThan(0));
  });

  it("on a network error restores exactly what you had", async () => {
    handler = (url, init) => {
      if (url.endsWith("/review")) throw new TypeError("Failed to fetch");
      if (url.endsWith("/tasks?limit=50")) return json([makeTask()]);
      if (init?.method !== "POST") return json(makeTask());
      return json({}, 500);
    };
    renderApp();
    const panel = await openReview();
    await userEvent.click(within(panel).getByRole("button", { name: "Approve" }));

    expect(await screen.findByText(/Network error/)).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Human review" })).toBeInTheDocument();
  });

  it("revise needs notes and sends them", async () => {
    handler = (url, init) => {
      if (url.endsWith("/review")) return json(makeTask({ status: "queued", version: 5 }));
      if (url.endsWith("/tasks?limit=50")) return json([makeTask()]);
      if (init?.method !== "POST") return json(makeTask());
      return json({}, 500);
    };
    renderApp();
    const panel = await openReview();
    const revise = within(panel).getByRole("button", { name: "Revise with notes" });
    expect(revise).toBeDisabled();
    await userEvent.type(within(panel).getByLabelText("Reviewer notes"), "Use 2024 data");
    await userEvent.click(revise);
    const call = vi.mocked(fetch).mock.calls.find(([u]) => String(u).endsWith("/review"))!;
    expect(JSON.parse(String(call[1]!.body)).feedback).toBe("Use 2024 data");
  });
});

describe("live events", () => {
  it("refreshes a task when the server says it changed", async () => {
    let current = makeTask({ status: "running", escalation: null, version: 2 });
    handler = (url) => (url.endsWith("/tasks?limit=50") ? json([current]) : json(current));
    renderApp();
    await screen.findByText("Running");

    current = makeTask({ status: "completed", escalation: null, version: 3, answer: "42" });
    act(() => FakeEventSource.instances[0].emit("task", { type: "completed", task_id: "t1", status: "completed", version: 3 }));
    expect(await screen.findByText("Done")).toBeInTheDocument();
  });

  it("ignores events older than what is shown", async () => {
    handler = (url) => (url.endsWith("/tasks?limit=50") ? json([makeTask({ version: 9 })]) : json(makeTask({ version: 9 })));
    renderApp();
    await screen.findByText("Research quantum things");
    const before = vi.mocked(fetch).mock.calls.length;
    act(() => FakeEventSource.instances[0].emit("task", { type: "started", task_id: "t1", status: "running", version: 8 }));
    expect(vi.mocked(fetch).mock.calls.length).toBe(before);
  });
});

describe("signing in", () => {
  const signedOut = () => json({ detail: "sign in first" }, 401);

  it("shows the sign-in page, then the workspace", async () => {
    me = signedOut;
    handler = (url) => {
      if (url.endsWith("/auth/signin")) me = () => json(ME);
      return url.endsWith("/auth/signin") ? new Response(null, { status: 204 }) : json([]);
    };
    renderApp();
    await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "a long password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText(/No tasks yet/)).toBeInTheDocument();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
    expect(screen.getByText(/\$1\.25 of \$5\.00/)).toBeInTheDocument();
  });

  it("explains a wrong password and stays on the page", async () => {
    me = signedOut;
    handler = () => json({ detail: "Wrong email or password." }, 401);
    renderApp();
    await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password.");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
  });

  it("removes the previous user's tasks when the session ends", async () => {
    handler = (url) =>
      url.endsWith("/tasks?limit=50") ? json([makeTask()]) : json({ detail: "sign in first" }, 401);
    renderApp();
    await userEvent.click(await screen.findByText("Research quantum things"));
    // Opening the task answered 401: the session is over.
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("Research quantum things")).not.toBeInTheDocument();
  });

  it("says why a task was refused when the budget is used up", async () => {
    handler = (_url, init) =>
      init?.method === "POST"
        ? json({ detail: "You have used up your budget for this month." }, 402)
        : json([]);
    renderApp();
    await userEvent.type(await screen.findByLabelText("New task"), "Write a haiku");
    await userEvent.click(screen.getByRole("button", { name: "Start task" }));
    expect(await screen.findByText(/used up your budget/)).toBeInTheDocument();
    expect(screen.getByLabelText("New task")).toHaveValue("Write a haiku");
    expect(screen.getByText(/Select a task/)).toBeInTheDocument();
    expect(screen.queryByText("Loading…")).not.toBeInTheDocument();
  });
});
