import type { QueryClient } from "@tanstack/react-query";
import type { Task } from "../api/client";

export const keys = {
  me: ["me"] as const,
  list: ["tasks"] as const,
  task: (id: string) => ["tasks", id] as const,
};

/**
 * Put a task into the cache, unless the cache already holds a newer confirmed version.
 * Server data always replaces optimistic (pending) data.
 */
export function upsertTask(qc: QueryClient, task: Task, opts: { force?: boolean } = {}) {
  const accept = (old: Task | undefined) =>
    opts.force || !old || old.pending || task.version >= old.version;

  qc.setQueryData<Task>(keys.task(task.id), (old) => (accept(old) ? task : old));
  qc.setQueryData<Task[]>(keys.list, (old = []) => {
    const i = old.findIndex((t) => t.id === task.id);
    if (i === -1) return [task, ...old];
    if (!accept(old[i])) return old;
    const next = old.slice();
    next[i] = task;
    return next;
  });
}

export function removeTask(qc: QueryClient, id: string) {
  qc.setQueryData<Task[]>(keys.list, (old = []) => old.filter((t) => t.id !== id));
  qc.removeQueries({ queryKey: keys.task(id) });
}

export function cachedTask(qc: QueryClient, id: string): Task | undefined {
  return (
    qc.getQueryData<Task>(keys.task(id)) ??
    qc.getQueryData<Task[]>(keys.list)?.find((t) => t.id === id)
  );
}
