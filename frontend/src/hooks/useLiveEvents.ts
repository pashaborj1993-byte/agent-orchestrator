import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, API_URL, type TaskEvent } from "../api/client";
import { cachedTask, upsertTask } from "./cache";

export type Progress = Record<string, string>; // task id -> latest graph node

/** Subscribe to server-sent events and refresh tasks that changed. */
export function useLiveEvents(): { connected: boolean; progress: Progress } {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  const [progress, setProgress] = useState<Progress>({});

  useEffect(() => {
    const source = new EventSource(`${API_URL}/events`);
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false); // EventSource reconnects by itself
    source.addEventListener("task", (e) => {
      const ev: TaskEvent = JSON.parse((e as MessageEvent).data);
      if (ev.type === "progress") {
        if (ev.node) setProgress((p) => ({ ...p, [ev.task_id]: ev.node! }));
        return; // progress doesn't change the stored task
      }
      const cached = cachedTask(qc, ev.task_id);
      if (cached && !cached.pending && cached.version >= ev.version) {
        return; // we already have this (or a newer) version
      }
      api.get(ev.task_id).then((t) => upsertTask(qc, t), () => undefined);
    });
    return () => source.close();
  }, [qc]);

  return { connected, progress };
}
