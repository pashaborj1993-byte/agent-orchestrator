export type TaskStatus =
  | "queued"
  | "running"
  | "awaiting_human"
  | "completed"
  | "failed"
  | "cancelled";

export interface ToolCall {
  tool: string;
  input: string;
  output: string;
}

export interface WorkerResult {
  index: number;
  worker: string;
  instruction: string;
  content: string;
  confidence: number;
  tool_calls: ToolCall[];
}

export interface Escalation {
  reason: string;
  threshold: number;
  items: Omit<WorkerResult, "tool_calls">[];
  decision?: { action: ReviewAction; feedback: string | null };
}

export interface Task {
  id: string;
  task: string;
  status: TaskStatus;
  plan: { rationale: string; subtasks: { worker: string; instruction: string }[] } | null;
  results: WorkerResult[];
  answer: string | null;
  error: string | null;
  escalation: Escalation | null;
  attempts: number;
  version: number;
  cost_usd: number;
  created_at: string;
  updated_at: string;
  /** Client-only: set while the server has not confirmed this state yet. */
  pending?: boolean;
}

export type ReviewAction = "approve" | "revise" | "reject";

export interface TaskEvent {
  type: string;
  task_id: string;
  status: TaskStatus;
  version: number;
  node?: string;
}

export interface Me {
  email: string;
  spent_usd: number;
  budget_usd: number;
  resets_at: string;
  max_active_tasks: number;
  models: {
    model: string;
    calls: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
  }[];
}

export const API_URL: string = import.meta.env.VITE_API_URL ?? "/api";

export class ApiError extends Error {
  constructor(
    public status: number,
    public body: { detail?: unknown; task?: Task },
  ) {
    super(typeof body.detail === "string" ? body.detail : `HTTP ${status}`);
  }
}

let onSignedOut = () => {};
/** Called whenever the server says the session is over, whichever request noticed it. */
export function setOnSignedOut(fn: () => void) {
  onSignedOut = fn;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...init?.headers },
  });
  const body = await resp.json().catch(() => ({}));
  if (resp.status === 401) onSignedOut();
  if (!resp.ok) throw new ApiError(resp.status, body);
  return body as T;
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const api = {
  me: () => request<Me>("/me"),
  signIn: (email: string, password: string) =>
    request<unknown>("/auth/signin", post({ email, password })),
  signUp: (email: string, password: string, code: string) =>
    request<unknown>("/auth/signup", post({ email, password, code })),
  signOut: () => request<unknown>("/auth/signout", { method: "POST" }),
  list: () => request<Task[]>("/tasks?limit=50"),
  get: (id: string) => request<Task>(`/tasks/${id}`),
  submit: (task: string) =>
    request<Task>("/tasks", { method: "POST", body: JSON.stringify({ task }) }),
  review: (id: string, version: number, action: ReviewAction, feedback?: string) =>
    request<Task>(`/tasks/${id}/review`, {
      method: "POST",
      body: JSON.stringify({ action, version, feedback: feedback || null }),
    }),
  cancel: (id: string, version: number) =>
    request<Task>(`/tasks/${id}/cancel`, {
      method: "POST",
      body: JSON.stringify({ version }),
    }),
};
