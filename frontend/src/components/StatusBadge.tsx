import type { TaskStatus } from "../api/client";

const LABEL: Record<TaskStatus, string> = {
  queued: "Queued",
  running: "Running",
  awaiting_human: "Needs review",
  completed: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function StatusBadge({ status, pending }: { status: TaskStatus; pending?: boolean }) {
  return (
    <span className={`badge badge-${status}${pending ? " badge-pending" : ""}`}>
      {LABEL[status]}
      {pending ? " …" : ""}
    </span>
  );
}
