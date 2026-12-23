import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, API_URL, type TaskEvent } from "../api/client";
import { cachedTask, keys, upsertTask } from "./cache";

export type Progress = Record<string, string>; // task id -> latest graph node

const SETTLED = new Set(["completed", "failed", "awaiting_human"]);

/** Subscribe to server-sent events and refresh tasks that changed. */
export function useLiveEvents(): { connected: boolean; progress: Progress } {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  const [progress, setProgress] = useState<Progress>({});

  useEffect(() => {
    let source: EventSource;
    let retry: ReturnType<typeof setTimeout>;

    function open() {
      source = new EventSource(`${API_URL}/events`);
      source.onopen = () => setConnected(true);
      source.onerror = () => {
        setConnected(false);
        // After a dropped connection EventSource reconnects by itself. After an error page
        // (API restarting, signed out) it gives up, so check the session and try again.
        if (source.readyState === EventSource.CLOSED) {
          qc.invalidateQueries({ queryKey: keys.me });
          retry = setTimeout(open, 5000);
        }
      };
      source.addEventListener("task", onTask);
    }

    function onTask(e: Event) {
      const ev: TaskEvent = JSON.parse((e as MessageEvent).data);
      if (ev.type === "progress") {
        if (ev.node) setProgress((p) => ({ ...p, [ev.task_id]: ev.node! }));
        return; // progress doesn't change the stored task
      }
      if (SETTLED.has(ev.status)) qc.invalidateQueries({ queryKey: keys.me }); // cost changed
      const cached = cachedTask(qc, ev.task_id);
      if (cached && !cached.pending && cached.version >= ev.version) {
        return; // we already have this (or a newer) version
      }
      api.get(ev.task_id).then((t) => upsertTask(qc, t), () => undefined);
    }

    open();
    return () => {
      clearTimeout(retry);
      source.close();
    };
  }, [qc]);

  return { connected, progress };
}
