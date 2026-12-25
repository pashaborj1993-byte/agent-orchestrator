import type { Task } from "../api/client";
import { useCancel, useTask } from "../hooks/useTasks";
import { usd } from "../format";
import { ReviewPanel } from "./ReviewPanel";
import { StatusBadge } from "./StatusBadge";

export function TaskDetail({ id, step }: { id: string; step?: string }) {
  const { data: task } = useTask(id);
  const cancel = useCancel();
  if (!task) return <p className="muted">Loading…</p>;

  const cancellable =
    !task.pending && (task.status === "queued" || task.status === "awaiting_human");

  return (
    <article className="detail">
      <header className="detail-head">
        <h2>{task.task}</h2>
        <div className="detail-meta">
          <StatusBadge status={task.status} pending={task.pending} />
          {task.status === "running" && step && <span className="muted small">step: {step}</span>}
          {task.cost_usd > 0 && <span className="muted small">cost: {usd(task.cost_usd)}</span>}
          {cancellable && (
            <button className="link" onClick={() => cancel.mutate({ task })}>
              Cancel
            </button>
          )}
        </div>
      </header>

      {task.status === "awaiting_human" && !task.pending && <ReviewPanel task={task} />}
      {task.error && <pre className="error">{task.error}</pre>}

      {task.answer && (
        <section>
          <h3>Answer</h3>
          <div className="answer">{task.answer}</div>
        </section>
      )}

      {task.plan && (
        <section>
          <h3>Plan</h3>
          <p className="muted">{task.plan.rationale}</p>
          <Results task={task} />
        </section>
      )}
    </article>
  );
}

function Results({ task }: { task: Task }) {
  return (
    <ol className="results">
      {task.results.map((r) => (
        <li key={r.index}>
          <div className="review-head">
            <strong>{r.worker}</strong>
            <span className="confidence">{Math.round(r.confidence * 100)}% sure</span>
          </div>
          <p className="muted small">{r.instruction}</p>
          {r.tool_calls.map((c, i) => (
            <details key={i} className="tool">
              <summary>
                🔧 {c.tool}({c.input.length > 60 ? `${c.input.slice(0, 60)}…` : c.input})
              </summary>
              <pre>{c.output}</pre>
            </details>
          ))}
          <pre>{r.content}</pre>
        </li>
      ))}
    </ol>
  );
}
