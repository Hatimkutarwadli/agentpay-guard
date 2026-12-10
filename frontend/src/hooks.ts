import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type AppClock } from "./api";

export interface Loaded<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
  reload: () => Promise<void>;
}

/** Load `fn()` now, and again every `intervalMs` if given. `key` re-runs it when it changes. */
export function useLoad<T>(fn: () => Promise<T>, key: unknown = null, intervalMs?: number): Loaded<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const alive = useRef(true);
  // Every load gets a number; only the NEWEST one may update the screen. Without this, a slow
  // answer for the previous key (e.g. agent A's policies) could land after agent B's and be
  // shown, and confirmed, under B's name.
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const run = ++latest.current;
    const current = () => alive.current && run === latest.current;
    try {
      const result = await fnRef.current();
      if (current()) {
        setData(result);
        setError(null);
      }
    } catch (e) {
      if (current()) setError(e);
    } finally {
      if (current()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    setLoading(true);
    void reload();
    if (!intervalMs) return () => void (alive.current = false);
    const id = window.setInterval(() => void reload(), intervalMs);
    return () => {
      alive.current = false;
      window.clearInterval(id);
    };
  }, [key, intervalMs, reload]);

  return { data, error, loading, reload };
}

/** The current time, updated every second (for countdowns). */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

/**
 * "Now" on the APP's clock, ticking every second. Approval expiry is measured on the server's
 * clock, which the dev demo clock can move days ahead, so the browser's own time would show
 * nonsense countdowns. We read the server's now and keep the difference (skew).
 */
export function useServerNow(intervalMs = 3000): number {
  const now = useNow();
  const clock = useLoad(() => api<AppClock>("GET", "/admin/clock"), null, intervalMs);
  const skew = useMemo(
    () => (clock.data ? new Date(clock.data.now).getTime() - Date.now() : 0),
    [clock.data],
  );
  return now + skew;
}
