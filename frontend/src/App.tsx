import { useEffect, useState } from "react";
import { clearKey, getKey, LOGOUT_EVENT } from "./api";
import { DevClock } from "./components/DevClock";
import { Activity } from "./pages/Activity";
import { Agents } from "./pages/Agents";
import { Anchors } from "./pages/Anchors";
import { Approvals } from "./pages/Approvals";
import { Ask } from "./pages/Ask";
import { Ledger } from "./pages/Ledger";
import { Login } from "./pages/Login";
import { Policy } from "./pages/Policy";

const TABS = {
  approvals: { label: "Approvals", page: Approvals },
  agents: { label: "Agents", page: Agents },
  policy: { label: "Policy", page: Policy },
  activity: { label: "Activity", page: Activity },
  ledger: { label: "Ledger", page: Ledger },
  ask: { label: "Ask", page: Ask },
} as const;
type Tab = keyof typeof TABS;

function useHash(): string {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const on = () => setHash(window.location.hash);
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export function App() {
  const hash = useHash();
  const [loggedIn, setLoggedIn] = useState(() => getKey() !== null);
  const [logoutMessage, setLogoutMessage] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("approvals");

  useEffect(() => {
    const on = (e: Event) => {
      setLoggedIn(false);
      setLogoutMessage((e as CustomEvent<string | null>).detail);
    };
    window.addEventListener(LOGOUT_EVENT, on);
    return () => window.removeEventListener(LOGOUT_EVENT, on);
  }, []);

  if (hash === "#/anchors") return <Anchors />;
  if (!loggedIn)
    return (
      <Login
        message={logoutMessage}
        onLogin={() => {
          setLogoutMessage(null);
          setLoggedIn(true);
        }}
      />
    );

  const Page = TABS[tab].page;
  return (
    <div className="min-h-screen">
      <header className="bg-slate-900 text-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-3">
          <h1 className="font-semibold">AgentPay Guard — owner dashboard</h1>
          <DevClock />
          <div className="flex items-center gap-3 text-sm">
            <a className="text-slate-300 underline" href="#/anchors">Public anchors</a>
            <button className="rounded border border-slate-500 px-2 py-0.5" onClick={() => clearKey()}>
              Log out
            </button>
          </div>
        </div>
        <nav className="mx-auto flex max-w-6xl gap-1 px-4" role="tablist" aria-label="Sections">
          {(Object.keys(TABS) as Tab[]).map((t) => (
            <button
              key={t}
              role="tab"
              aria-selected={t === tab}
              onClick={() => setTab(t)}
              className={`rounded-t px-3 py-1.5 text-sm ${t === tab ? "bg-slate-50 text-slate-900" : "text-slate-300 hover:text-white"}`}
            >
              {TABS[t].label}
            </button>
          ))}
        </nav>
      </header>
      <main className="mx-auto max-w-6xl p-4">
        <Page />
      </main>
    </div>
  );
}
