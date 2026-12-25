import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Me } from "./api/client";
import { SignIn } from "./components/SignIn";
import { TaskDetail } from "./components/TaskDetail";
import { TaskForm } from "./components/TaskForm";
import { TaskList } from "./components/TaskList";
import { UsageMeter } from "./components/UsageMeter";
import { useLiveEvents } from "./hooks/useLiveEvents";
import { signedOut, useMe } from "./hooks/useMe";
import { useTaskList } from "./hooks/useTasks";

export function App() {
  const me = useMe();
  if (me.data) return <Workspace me={me.data} />;
  if (me.data === null) return <SignIn />;
  return <p className="splash muted">{me.isError ? "Cannot reach the API. Retrying…" : "Loading…"}</p>;
}

function Workspace({ me }: { me: Me }) {
  const qc = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const { data: tasks = [], isError } = useTaskList();
  const { connected, progress } = useLiveEvents();
  // A refused task leaves the list again, so there is nothing to show for it.
  const refused = selected?.startsWith("temp-") && !tasks.some((t) => t.id === selected);
  const waiting = tasks.filter((t) => t.status === "awaiting_human").length;

  return (
    <div className="app">
      <header className="top">
        <h1>Agent Orchestrator</h1>
        <span className={`live ${connected ? "on" : "off"}`}>
          {connected ? "● live" : "○ reconnecting"}
        </span>
        {waiting > 0 && <span className="badge badge-awaiting_human">{waiting} need review</span>}
        <UsageMeter me={me} />
        <span className="muted small account">{me.email}</span>
        <button className="link" onClick={() => api.signOut().finally(() => signedOut(qc))}>
          Sign out
        </button>
      </header>
      <main className="layout">
        <aside className="sidebar">
          <TaskForm onCreated={setSelected} />
          {isError && <p className="error">Cannot reach the API.</p>}
          <TaskList tasks={tasks} selected={selected} progress={progress} onSelect={setSelected} />
        </aside>
        <section className="content">
          {selected && !refused ? (
            <TaskDetail id={selected} step={progress[selected]} />
          ) : (
            <p className="muted">Select a task to see its plan, tool calls and answer.</p>
          )}
        </section>
      </main>
    </div>
  );
}
