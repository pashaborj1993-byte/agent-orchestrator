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

export const API_URL: string = import.meta.env.VITE_API_URL ?? "/api";

export class ApiError extends Error {
  constructor(
    public status: number,
    public body: { detail?: unknown; task?: Task },
  ) {
    super(typeof body.detail === "string" ? body.detail : `HTTP ${status}`);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...init?.headers },
  });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new ApiError(resp.status, body);
  return body as T;
}

export const api = {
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
