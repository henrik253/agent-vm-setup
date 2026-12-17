import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api";

export function Login() {
  const queries = useQueryClient();
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  const signIn = async (event: FormEvent) => {
    event.preventDefault();
    if (!password || busy) return;
    setBusy(true);
    setProblem("");
    try {
      await api.login(password);
      await queries.invalidateQueries({ queryKey: ["me"] });
    } catch (error) {
      setBusy(false);
      if (!(error instanceof ApiError)) setProblem("Signing in did not work. Try again.");
      else if (error.status === 401) setProblem("That is not the password.");
      else if (error.status === 429) setProblem(`Too many wrong attempts. Try again in ${error.retryAfter ?? 60} seconds.`);
      else setProblem(error.message);
    }
  };

  return (
    <main className="login">
      <form onSubmit={(event) => void signIn(event)}>
        <h1>Agent monitor</h1>
        <label htmlFor="password">Password</label>
        <input
          id="password"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          aria-describedby={problem ? "login-problem" : undefined}
          aria-invalid={Boolean(problem)}
          onChange={(event) => setPassword(event.target.value)}
        />
        {problem && (
          <p id="login-problem" className="login__problem" role="alert">
            {problem}
          </p>
        )}
        <button type="submit" className="button button--strong" disabled={busy || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
