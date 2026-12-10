import type { ReactNode } from "react";
import type { Decision, Reason } from "../api";

// Every string from the server is rendered as React text (escaped automatically). Nothing in
// this app uses dangerouslySetInnerHTML or innerHTML (CLAUDE.md rule 5).

const STATE_COLOURS: Record<string, string> = {
  settled: "bg-green-100 text-green-800",
  authorized: "bg-sky-100 text-sky-800",
  executing: "bg-sky-100 text-sky-800",
  pending_approval: "bg-amber-100 text-amber-800",
  blocked: "bg-red-100 text-red-800",
  failed: "bg-red-100 text-red-800",
  rejected: "bg-red-100 text-red-800",
  expired: "bg-slate-200 text-slate-700",
  active: "bg-green-100 text-green-800",
  draft: "bg-amber-100 text-amber-800",
  archived: "bg-slate-200 text-slate-700",
  revoked: "bg-red-100 text-red-800",
};

export function Badge({ value }: { value: string }) {
  const colour = STATE_COLOURS[value] ?? "bg-slate-100 text-slate-700";
  return (
    <span className={`inline-block rounded px-2 py-0.5 text-xs font-medium ${colour}`}>
      {value.replace(/_/g, " ")}
    </span>
  );
}

const DECISION_COLOURS: Record<Decision, string> = {
  allow: "text-green-700",
  needs_approval: "text-amber-700",
  block: "text-red-700",
};

export function Reasons({ reasons }: { reasons: Reason[] }) {
  if (!reasons?.length) return null;
  return (
    <ul className="mt-1 space-y-0.5 text-sm" aria-label="Policy reasons">
      {reasons.map((r, i) => (
        <li key={i}>
          <span className={`font-medium ${DECISION_COLOURS[r.decision] ?? ""}`}>{r.rule}</span>
          {": "}
          {r.detail}
        </li>
      ))}
    </ul>
  );
}

/** Text written by an AI agent: shown as inert, plainly-labelled text, never as markup. */
export function UntrustedNote({ text }: { text: string }) {
  if (!text) return null;
  return (
    <div className="mt-2 rounded border border-dashed border-slate-300 bg-slate-50 p-2 text-sm">
      <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">
        Agent's note (unverified)
      </div>
      <p className="whitespace-pre-wrap break-words text-slate-700" data-testid="untrusted-note">
        {text}
      </p>
    </div>
  );
}

export function ErrorBox({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="rounded border border-red-300 bg-red-50 p-3 text-sm text-red-800">
      {children}
    </div>
  );
}

export function Notice({ children }: { children: ReactNode }) {
  return (
    <div role="status" className="rounded border border-sky-300 bg-sky-50 p-3 text-sm text-sky-900">
      {children}
    </div>
  );
}

export function Card({ children }: { children: ReactNode }) {
  return <div className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">{children}</div>;
}

export function Button({
  children,
  onClick,
  disabled,
  kind = "primary",
  type = "button",
  label,
}: {
  children: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  kind?: "primary" | "danger" | "secondary";
  type?: "button" | "submit";
  label?: string;
}) {
  const styles = {
    primary: "bg-indigo-600 text-white hover:bg-indigo-700",
    danger: "bg-red-600 text-white hover:bg-red-700",
    secondary: "bg-white text-slate-800 border border-slate-300 hover:bg-slate-100",
  }[kind];
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      className={`rounded px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50 ${styles}`}
    >
      {children}
    </button>
  );
}

export const shortHash = (h: string) => h.slice(0, 8);

export function when(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("en-IN");
}
