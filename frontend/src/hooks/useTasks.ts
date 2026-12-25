/**
 * Data hooks. Every mutation is OPTIMISTIC: the UI changes the moment you click, and
 * rolls back if the server says no.
 *
 *   onMutate  -> snapshot cache, apply the expected result (marked `pending`)
 *   onError   -> 409: adopt the server's current task (someone else changed it)
 *                other errors: restore the snapshot
 *   onSuccess -> replace the optimistic data with the server's response
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, type ReviewAction, type Task } from "../api/client";
import { useToast } from "../components/Toasts";
import { cachedTask, keys, removeTask, upsertTask } from "./cache";

export function useTaskList() {
  return useQuery({ queryKey: keys.list, queryFn: api.list });
}

export function useTask(id: string | null) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: keys.task(id ?? "none"),
    queryFn: () => api.get(id!),
    enabled: !!id && !id.startsWith("temp-"),
    initialData: () => (id ? cachedTask(qc, id) : undefined),
  });
}

function describe(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.message === "queue is full") return "The queue is full. Try again in a few seconds.";
    if (err.status === 409) return `Not applied: ${err.message}. Showing the latest state.`;
    return err.message;
  }
  return "Network error. Your change was undone.";
}

export function useSubmitTask(onCreated?: (id: string) => void) {
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: (text: string) => api.submit(text),
    onMutate: async (text) => {
      await qc.cancelQueries({ queryKey: keys.list });
      const now = new Date().toISOString();
      const temp: Task = {
        id: `temp-${crypto.randomUUID()}`,
        task: text,
        status: "queued",
        plan: null,
        results: [],
        answer: null,
        error: null,
        escalation: null,
        attempts: 0,
        version: 0,
        cost_usd: 0,
        created_at: now,
        updated_at: now,
        pending: true,
      };
      upsertTask(qc, temp);
      onCreated?.(temp.id);
      return { tempId: temp.id };
    },
    onError: (err, _text, ctx) => {
      if (ctx) removeTask(qc, ctx.tempId);
      if (err instanceof ApiError && err.status === 402) void qc.invalidateQueries({ queryKey: keys.me });
      toast(describe(err), "error");
    },
    onSuccess: (task, _text, ctx) => {
      if (ctx) removeTask(qc, ctx.tempId);
      upsertTask(qc, task);
      onCreated?.(task.id);
    },
  });
}

/** Shared optimistic logic for actions on an existing task. */
function useTaskAction<V extends { task: Task }>(
  call: (vars: V) => Promise<Task>,
  predict: (task: Task, vars: V) => Task,
  successMessage: (vars: V) => string,
) {
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: call,
    onMutate: async (vars) => {
      await qc.cancelQueries({ queryKey: keys.list });
      const before = cachedTask(qc, vars.task.id) ?? vars.task;
      upsertTask(qc, { ...predict(before, vars), pending: true }, { force: true });
      return { before };
    },
    onError: (err, _vars, ctx) => {
      if (err instanceof ApiError && err.status === 409 && err.body.task) {
        upsertTask(qc, err.body.task, { force: true });
      } else if (ctx) {
        upsertTask(qc, ctx.before, { force: true });
      }
      toast(describe(err), "error");
    },
    onSuccess: (task, vars) => {
      upsertTask(qc, task, { force: true });
      toast(successMessage(vars), "ok");
    },
  });
}

export function useReview() {
  return useTaskAction(
    (v: { task: Task; action: ReviewAction; feedback?: string }) =>
      api.review(v.task.id, v.task.version, v.action, v.feedback),
    (t, v) => ({
      ...t,
      status: "queued",
      escalation: t.escalation && {
        ...t.escalation,
        decision: { action: v.action, feedback: v.feedback ?? null },
      },
    }),
    (v) => (v.action === "reject" ? "Rejected." : "Sent back to the agents."),
  );
}

export function useCancel() {
  return useTaskAction(
    (v: { task: Task }) => api.cancel(v.task.id, v.task.version),
    (t) => ({ ...t, status: "cancelled" }),
    () => "Cancelled.",
  );
}
