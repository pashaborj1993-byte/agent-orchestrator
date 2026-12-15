import { useState } from "react";
import type { ReviewAction, Task } from "../api/client";
import { useReview } from "../hooks/useTasks";

export function ReviewPanel({ task }: { task: Task }) {
  const [feedback, setFeedback] = useState("");
  const review = useReview();
  const esc = task.escalation;
  if (!esc) return null;

  const act = (action: ReviewAction) =>
    review.mutate({ task, action, feedback: action === "revise" ? feedback : undefined });

  return (
    <section className="review" aria-label="Human review">
      <h3>The agents need your review</h3>
      <p className="muted">
        These results scored below {Math.round(esc.threshold * 100)}% confidence. Approve them,
        add notes the supervisor must follow, or reject the task.
      </p>
      {esc.items.map((item) => (
        <div key={item.index} className="review-item">
          <div className="review-head">
            <strong>{item.worker}</strong>
            <span className="confidence">{Math.round(item.confidence * 100)}% sure</span>
          </div>
          <p className="muted small">{item.instruction}</p>
          <pre>{item.content}</pre>
        </div>
      ))}
      <textarea
        aria-label="Reviewer notes"
        placeholder="Notes for the supervisor (required to revise)"
        value={feedback}
        onChange={(e) => setFeedback(e.target.value)}
        rows={2}
      />
      <div className="actions">
        <button onClick={() => act("approve")}>Approve</button>
        <button onClick={() => act("revise")} disabled={!feedback.trim()}>
          Revise with notes
        </button>
        <button className="danger" onClick={() => act("reject")}>
          Reject
        </button>
      </div>
    </section>
  );
}
