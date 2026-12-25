import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api/client";
import { keys } from "../hooks/cache";

export function SignIn() {
  const qc = useQueryClient();
  const [isNew, setIsNew] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await (isNew ? api.signUp(email, password, code) : api.signIn(email, password));
      await qc.refetchQueries({ queryKey: keys.me });
    } catch (err) {
      const known = err instanceof ApiError && err.status !== 422;
      setError(known ? err.message : "Check the email address and password, then try again.");
      setBusy(false);
    }
  }

  return (
    <form className="sign-in" onSubmit={onSubmit}>
      <h1>{isNew ? "Create your account" : "Sign in"}</h1>
      <p className="muted small">Agent Orchestrator. Your tasks are visible only to you.</p>
      <label>
        Email
        <input
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
      </label>
      <label>
        {isNew ? "Password (at least 10 characters)" : "Password"}
        <input
          type="password"
          autoComplete={isNew ? "new-password" : "current-password"}
          required
          minLength={isNew ? 10 : undefined}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      {isNew && (
        <label>
          Sign-up code (if you were given one)
          <input value={code} autoComplete="off" onChange={(e) => setCode(e.target.value)} />
        </label>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button type="submit" disabled={busy}>
        {isNew ? "Create account" : "Sign in"}
      </button>
      <button
        type="button"
        className="link"
        onClick={() => {
          setIsNew(!isNew);
          setError("");
        }}
      >
        {isNew ? "I already have an account" : "Create an account"}
      </button>
    </form>
  );
}
