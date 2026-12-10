import { useState, type FormEvent } from "react";
import { api, ApiError, clearKey, setKey, type Items, type User } from "../api";
import { Button, ErrorBox } from "../components/ui";

/** The owner types the admin key. It is kept in sessionStorage only (gone when the tab closes). */
export function Login({ onLogin, message }: { onLogin: () => void; message?: string | null }) {
  const [key, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setKey(key.trim());
    try {
      await api<Items<User>>("GET", "/admin/users"); // proves the key works
      onLogin();
    } catch (err) {
      clearKey();
      setError(
        err instanceof ApiError && (err.status === 401 || err.status === 403)
          ? "That key was not accepted."
          : "Could not reach the API. Is `make dev` running?",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto mt-24 max-w-sm">
      <h1 className="mb-1 text-xl font-semibold">AgentPay Guard</h1>
      <p className="mb-4 text-sm text-slate-600">Owner dashboard. Enter the admin key to continue.</p>
      {message && <div className="mb-3"><ErrorBox>{message}</ErrorBox></div>}
      <form onSubmit={submit} className="space-y-3">
        <label className="block text-sm font-medium">
          Admin key
          <input
            type="password"
            autoComplete="off"
            value={key}
            onChange={(e) => setValue(e.target.value)}
            className="mt-1 block w-full rounded border border-slate-300 px-2 py-1.5"
          />
        </label>
        {error && <ErrorBox>{error}</ErrorBox>}
        <Button type="submit" disabled={!key.trim() || busy}>
          Log in
        </Button>
      </form>
      <p className="mt-6 text-xs text-slate-500">
        The key stays in this tab only (sessionStorage) and is sent as a header, never in a URL.{" "}
        <a className="underline" href="#/anchors">Public ledger anchors</a> need no key.
      </p>
    </div>
  );
}
