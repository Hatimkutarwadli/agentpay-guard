import { useEffect, useState, type FormEvent } from "react";
import { api, errorText, type AutoApprove, type AutoMode, type OwnerApproval } from "../api";
import { useLoad } from "../hooks";
import { rupees } from "../money";
import { Button, ErrorBox, Notice } from "./ui";

const pct = (x?: number) => (x == null ? "?" : `${Math.round(x * 1000) / 10}%`);

/** One line under a payment saying what the Approval Predictor did. Owner views only. */
export function ModelNote({ approval }: { approval: OwnerApproval | null }) {
  if (!approval) return null;
  const score = approval.model_score;
  if (approval.decided_by === "model") {
    return (
      <div className="mt-1 text-xs font-medium text-indigo-700" data-testid="model-note">
        Auto-approved by model {approval.model_version}
        {score != null && ` (score ${score.toFixed(2)})`}
      </div>
    );
  }
  if (score == null) return null;
  return (
    <div className="mt-1 text-xs text-slate-500" data-testid="model-note">
      Model score {score.toFixed(2)}: {approval.note ?? "shadow mode, so you decide"}
    </div>
  );
}

const MODES: { value: AutoMode; label: string; help: string }[] = [
  { value: "off", label: "Off", help: "You approve every payment that needs approval." },
  { value: "shadow", label: "Shadow", help: "The model scores each one and you still decide. See how it would do." },
  { value: "auto", label: "Auto", help: "The model approves for you when its score and the amount are inside your limits." },
];

/** The owner's opt-in for one agent. Off by default; the server enforces every limit again. */
export function AutoApproveCard({ agentId }: { agentId: number }) {
  const current = useLoad(() => api<AutoApprove>("GET", `/admin/agents/${agentId}/auto-approve`), agentId);
  const [mode, setMode] = useState<AutoMode>("off");
  const [threshold, setThreshold] = useState("");
  const [capRupees, setCapRupees] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const data = current.data;
  useEffect(() => {
    if (!data) return;
    setMode(data.mode);
    setThreshold(data.threshold != null ? String(data.threshold) : "");
    setCapRupees(String(data.cap_paise / 100));
  }, [data]);

  if (current.error != null) return <ErrorBox>{errorText(current.error)}</ErrorBox>;
  if (!data) return null;
  const min = data.limits.min_threshold;
  const test = data.model?.card.test_synthetic;

  async function save(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(null);
    const capPaise = Math.round(Number(capRupees) * 100);
    if (mode === "auto") {
      const ok = window.confirm(
        `Let the model approve payments up to ${rupees(capPaise)} for agent #${agentId} without asking you? ` +
          "Blocked payments are never affected, and you can turn this off at any time.",
      );
      if (!ok) return;
    }
    try {
      const body = mode === "off" ? { mode } : { mode, threshold: Number(threshold), cap_paise: capPaise };
      const r = await api<AutoApprove>("PUT", `/admin/agents/${agentId}/auto-approve`, body);
      setSaved(`Auto-approve is ${r.mode}.`);
      await current.reload();
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <form onSubmit={save} className="mt-3 border-t border-slate-100 pt-3 text-sm" aria-label={`Auto-approve for agent ${agentId}`}>
      <div className="font-medium">Auto-approve (Approval Predictor)</div>
      {data.model ? (
        <p className="text-xs text-slate-500">
          Model {data.model.version}, measured on <strong>synthetic</strong> data: {pct(test?.precision)} of its
          auto-approvals were ones the simulated owner approved, and it handled {pct(test?.interruptions_avoided)} of
          approval requests. It only ever sees payments your policy sent for approval.
        </p>
      ) : (
        <p className="text-xs text-slate-500">No model is loaded, so auto-approve can't be turned on.</p>
      )}
      <fieldset className="mt-2 flex flex-wrap gap-4">
        <legend className="sr-only">Mode</legend>
        {MODES.map((m) => (
          <label key={m.value} className="flex items-center gap-1" title={m.help}>
            <input
              type="radio"
              name={`mode-${agentId}`}
              value={m.value}
              checked={mode === m.value}
              disabled={m.value !== "off" && !data.model}
              onChange={() => setMode(m.value)}
            />
            {m.label}
          </label>
        ))}
      </fieldset>
      <p className="mt-1 text-xs text-slate-500">{MODES.find((m) => m.value === mode)?.help}</p>
      {mode !== "off" && (
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <label>
            Score threshold
            <input
              type="number"
              step="0.01"
              min={min ?? 0.5}
              max={0.99}
              value={threshold}
              onChange={(e) => setThreshold(e.target.value)}
              className="mt-1 block w-24 rounded border border-slate-300 px-2 py-1"
            />
          </label>
          <label>
            Cap per payment (₹)
            <input
              type="number"
              step="1"
              min={1}
              max={data.limits.max_cap_paise / 100}
              value={capRupees}
              onChange={(e) => setCapRupees(e.target.value)}
              className="mt-1 block w-28 rounded border border-slate-300 px-2 py-1"
            />
          </label>
          <span className="text-xs text-slate-500">
            lowest threshold allowed {min ?? "?"} · highest cap {rupees(data.limits.max_cap_paise)}
          </span>
        </div>
      )}
      <div className="mt-2">
        <Button type="submit" kind="secondary" label={`Save auto-approve for agent ${agentId}`}>
          Save
        </Button>
      </div>
      {error && <div className="mt-2"><ErrorBox>{error}</ErrorBox></div>}
      {saved && <div className="mt-2"><Notice>{saved}</Notice></div>}
    </form>
  );
}
