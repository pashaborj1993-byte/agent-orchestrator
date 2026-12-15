import type { Task } from "../api/client";
import type { Progress } from "../hooks/useLiveEvents";
import { StatusBadge } from "./StatusBadge";

interface Props {
  tasks: Task[];
  selected: string | null;
  progress: Progress;
  onSelect: (id: string) => void;
}

export function TaskList({ tasks, selected, progress, onSelect }: Props) {
  if (tasks.length === 0) return <p className="muted">No tasks yet. Start one above.</p>;
  return (
    <ul className="task-list">
      {tasks.map((t) => (
        <li key={t.id}>
          <button
            className={`task-item${t.id === selected ? " selected" : ""}${t.pending ? " pending" : ""}`}
            onClick={() => onSelect(t.id)}
          >
            <span className="task-text">{t.task}</span>
            <span className="task-meta">
              <StatusBadge status={t.status} pending={t.pending} />
              {t.status === "running" && progress[t.id] && (
                <span className="muted small">step: {progress[t.id]}</span>
              )}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
