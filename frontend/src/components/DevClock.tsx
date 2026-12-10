import { useState } from "react";
import { api, ApiError, errorText, type AppClock, type DevClock as Clock } from "../api";
import { useLoad } from "../hooks";

function local(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "Asia/Kolkata",
  });
}

/** Dev-only demo aid: move the app's clock. Hidden when the server has no demo clock. */
export function DevClock() {
  const app = useLoad(() => api<AppClock>("GET", "/admin/clock"), null, 5000);
  const [hidden, setHidden] = useState(false);
  const [clock, setClock] = useState<Clock | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (hidden || app.data?.dev_clock === false) return null;

  async function set(body: object) {
    setError(null);
    try {
      setClock(await api<Clock>("POST", "/admin/dev/clock", body));
      await app.reload();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setHidden(true);
      else setError(errorText(err));
    }
  }

  const btn = "rounded border border-slate-500 px-2 py-0.5 hover:bg-slate-700";
  return (
    <div className="flex items-center gap-2 text-xs" aria-label="Demo clock">
      <span className="text-slate-300">
        Demo clock{app.data ? `: ${local(app.data.now)}` : clock ? `: ${clock.now_local}` : ""}
      </span>
      <button className={btn} onClick={() => void set({ at_local: "21:00" })}>21:00</button>
      <button className={btn} onClick={() => void set({ at_local: "01:00" })}>01:00</button>
      <button className={btn} onClick={() => void set({ offset_minutes: 0 })}>Real time</button>
      {error && <span className="text-red-300">{error}</span>}
    </div>
  );
}
