import { useState } from "react";
import { TaskDetail } from "./components/TaskDetail";
import { TaskForm } from "./components/TaskForm";
import { TaskList } from "./components/TaskList";
import { useLiveEvents } from "./hooks/useLiveEvents";
import { useTaskList } from "./hooks/useTasks";

export function App() {
  const [selected, setSelected] = useState<string | null>(null);
  const { data: tasks = [], isError } = useTaskList();
  const { connected, progress } = useLiveEvents();
  const waiting = tasks.filter((t) => t.status === "awaiting_human").length;

  return (
    <div className="app">
      <header className="top">
        <h1>Agent Orchestrator</h1>
        <span className={`live ${connected ? "on" : "off"}`}>
          {connected ? "● live" : "○ reconnecting"}
        </span>
        {waiting > 0 && <span className="badge badge-awaiting_human">{waiting} need review</span>}
      </header>
      <main className="layout">
        <aside className="sidebar">
          <TaskForm onCreated={setSelected} />
          {isError && <p className="error">Cannot reach the API.</p>}
          <TaskList tasks={tasks} selected={selected} progress={progress} onSelect={setSelected} />
        </aside>
        <section className="content">
          {selected ? (
            <TaskDetail id={selected} step={progress[selected]} />
          ) : (
            <p className="muted">Select a task to see its plan, tool calls and answer.</p>
          )}
        </section>
      </main>
    </div>
  );
}
