import { useState, type FormEvent } from "react";
import { useSubmitTask } from "../hooks/useTasks";

export function TaskForm({ onCreated }: { onCreated: (id: string) => void }) {
  const [text, setText] = useState("");
  const submit = useSubmitTask(onCreated);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const value = text.trim();
    if (value.length < 3) return;
    submit.mutate(value, { onError: () => setText((now) => now || value) });
    setText(""); // optimistic: clear at once, the task is already in the list
  }

  return (
    <form className="task-form" onSubmit={onSubmit}>
      <textarea
        aria-label="New task"
        placeholder="Describe a task, e.g. Research Redis vs Postgres queues and write Python code for one"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) onSubmit(e);
        }}
        rows={3}
      />
      <button type="submit" disabled={text.trim().length < 3}>
        Start task
      </button>
    </form>
  );
}
