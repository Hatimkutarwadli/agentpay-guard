import { useState } from "react";
import {
  api,
  ApiError,
  errorText,
  type Agent,
  type CompileRejection,
  type CompileResult,
  type Items,
  type PolicyRecord,
} from "../api";
import { Badge, Button, Card, ErrorBox, Notice, when } from "../components/ui";
import { useLoad } from "../hooks";

export const MAX_MANDATE = 1000;

function Summary({ lines }: { lines: string[] }) {
  return (
    <ul className="list-disc space-y-0.5 pl-5 text-sm" aria-label="Policy summary">
      {lines.map((line, i) => (
        <li
          key={i}
          className={line.includes("(assumed)") ? "rounded bg-amber-100 px-1 font-medium" : undefined}
        >
          {line}
        </li>
      ))}
    </ul>
  );
}

type Outcome =
  | { kind: "ok"; result: CompileResult }
  | { kind: "rejected"; rejection: CompileRejection }
  | { kind: "unavailable"; detail: string }
  | { kind: "error"; detail: string };

function CompileOutcome({ outcome, onConfirm, busy }: { outcome: Outcome; onConfirm: () => void; busy: boolean }) {
  if (outcome.kind === "unavailable")
    return (
      <ErrorBox>
        <strong>Compiler unavailable.</strong> {outcome.detail}
      </ErrorBox>
    );
  if (outcome.kind === "error") return <ErrorBox>{outcome.detail}</ErrorBox>;
  if (outcome.kind === "rejected") {
    const r = outcome.rejection;
    return (
      <ErrorBox>
        <p className="font-semibold">{r.message}</p>
        <ul className="mt-1 list-disc pl-5">
          {r.problems.map((p, i) => (
            <li key={i}>{p}</li>
          ))}
        </ul>
        {r.not_enforced.length > 0 && <NotEnforced items={r.not_enforced} />}
      </ErrorBox>
    );
  }
  const r = outcome.result;
  return (
    <Card>
      <section aria-label="Compiled policy">
        <h3 className="mb-2 font-semibold">
          Draft policy #{r.policy_id} (v{r.version}) <Badge value="draft" />
        </h3>
        <Summary lines={r.summary} />
        {r.assumed.length > 0 && (
          <p className="mt-2 text-xs text-amber-800">
            Highlighted values were not in your text (assumed): check them before confirming.
          </p>
        )}
        {r.warnings.length > 0 && (
          <div role="note" aria-label="Warnings" className="mt-3 rounded border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900">
            <p className="font-semibold">Warnings</p>
            <ul className="list-disc pl-5">
              {r.warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </div>
        )}
        {r.not_enforced.length > 0 && <NotEnforced items={r.not_enforced} />}
        <div className="mt-4">
          <Button onClick={onConfirm} disabled={busy}>
            Confirm this policy
          </Button>
          <span className="ml-3 text-xs text-slate-500">Nothing changes until you confirm.</span>
        </div>
      </section>
    </Card>
  );
}

function NotEnforced({ items }: { items: string[] }) {
  return (
    <div role="note" aria-label="Not enforced" className="mt-3 rounded border border-red-300 bg-red-50 p-2 text-sm text-red-800">
      <p className="font-semibold">NOT enforced:</p>
      <ul className="list-disc pl-5">
        {items.map((n, i) => (
          <li key={i}>{n}</li>
        ))}
      </ul>
    </div>
  );
}

export function Policy() {
  const agents = useLoad(() => api<Items<Agent>>("GET", "/admin/agents"));
  const [picked, setPicked] = useState<number | null>(null);
  const agentId = picked ?? agents.data?.items.find((a) => a.active)?.agent_id ?? agents.data?.items[0]?.agent_id ?? null;
  const policies = useLoad(
    () => (agentId === null ? Promise.resolve({ items: [] }) : api<Items<PolicyRecord>>("GET", `/admin/policies?agent_id=${agentId}`)),
    agentId,
  );
  const [text, setText] = useState("");
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function compile() {
    if (agentId === null) return;
    setBusy(true);
    setOutcome(null);
    setMessage(null);
    try {
      const result = await api<CompileResult>("POST", "/admin/policies/compile", { agent_id: agentId, text });
      setOutcome({ kind: "ok", result });
    } catch (err) {
      if (err instanceof ApiError && err.status === 503) {
        setOutcome({ kind: "unavailable", detail: errorText(err) });
      } else if (err instanceof ApiError && err.status === 422 && err.detail && typeof err.detail === "object" && "problems" in err.detail) {
        setOutcome({ kind: "rejected", rejection: err.detail as CompileRejection });
      } else {
        setOutcome({ kind: "error", detail: errorText(err) });
      }
    } finally {
      setBusy(false);
    }
  }

  async function confirm(policyId: number) {
    setBusy(true);
    try {
      await api("POST", `/admin/policies/${policyId}/confirm`);
      setMessage(`Policy #${policyId} is now active.`);
      setOutcome(null);
      setText("");
    } catch (err) {
      setOutcome({ kind: "error", detail: errorText(err) });
    } finally {
      setBusy(false);
      await policies.reload();
      await agents.reload();
    }
  }

  const active = policies.data?.items.find((p) => p.status === "active");
  const history = policies.data?.items.filter((p) => p.status !== "active") ?? [];

  return (
    <section aria-labelledby="policy-h" className="space-y-3">
      <h2 id="policy-h" className="text-lg font-semibold">Spending policy</h2>
      {agents.error != null && <ErrorBox>{errorText(agents.error)}</ErrorBox>}
      <label className="block text-sm font-medium">
        Agent
        <select
          className="mt-1 block rounded border border-slate-300 px-2 py-1.5"
          value={agentId ?? ""}
          onChange={(e) => {
            setPicked(Number(e.target.value));
            setOutcome(null);
          }}
        >
          {agents.data?.items.map((a) => (
            <option key={a.agent_id} value={a.agent_id}>
              {a.name} (#{a.agent_id}){a.active ? "" : " – inactive"}
            </option>
          ))}
        </select>
      </label>

      {message && <Notice>{message}</Notice>}

      <Card>
        <h3 className="mb-2 font-semibold">Active policy</h3>
        {active ? (
          <>
            <p className="mb-1 text-xs text-slate-500">
              #{active.policy_id} v{active.version}, confirmed {active.confirmed_at ? when(active.confirmed_at) : "–"}
            </p>
            <Summary lines={active.summary} />
          </>
        ) : (
          <p className="text-sm text-slate-600">No active policy: every payment by this agent is blocked.</p>
        )}
      </Card>

      <Card>
        <label className="block text-sm font-medium">
          Describe the rules in plain English
          <textarea
            className="mt-1 block h-28 w-full rounded border border-slate-300 p-2"
            maxLength={MAX_MANDATE}
            value={text}
            placeholder="e.g. Up to ₹300 a week on food. Never after midnight. Ask me for anything above ₹150."
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        <div className="mt-2 flex items-center gap-3">
          <Button onClick={() => void compile()} disabled={busy || !text.trim() || agentId === null}>
            {busy ? "Working…" : "Compile"}
          </Button>
          <span className="text-xs text-slate-500">
            {text.length}/{MAX_MANDATE}. The AI only proposes a draft; you confirm it.
          </span>
        </div>
      </Card>

      {outcome && (
        <CompileOutcome
          outcome={outcome}
          busy={busy}
          onConfirm={() => outcome.kind === "ok" && void confirm(outcome.result.policy_id)}
        />
      )}

      {history.length > 0 && (
        <Card>
          <h3 className="mb-2 font-semibold">History</h3>
          <ul className="space-y-2">
            {history.map((p) => (
              <li key={p.policy_id} className="text-sm">
                <div>
                  #{p.policy_id} v{p.version} <Badge value={p.status} /> <span className="text-slate-500">{when(p.created_at)}</span>
                  {p.status === "draft" && (
                    <span className="ml-2">
                      <Button kind="secondary" disabled={busy} onClick={() => void confirm(p.policy_id)} label={`Confirm policy ${p.policy_id}`}>
                        Confirm
                      </Button>
                    </span>
                  )}
                </div>
                {p.source_text && <p className="text-xs italic text-slate-600">“{p.source_text}”</p>}
                <Summary lines={p.summary} />
              </li>
            ))}
          </ul>
        </Card>
      )}
    </section>
  );
}
