import { useState, type FormEvent } from "react";
import { api, errorText, type Agent, type Items, type Limits, type NewAgent, type User } from "../api";
import { Badge, Button, Card, ErrorBox, Notice, when } from "../components/ui";
import { AutoApproveCard } from "../components/AutoApprove";
import { useLoad } from "../hooks";
import { rupees } from "../money";

function status(a: Agent): string {
  if (a.revoked_at) return "revoked";
  return a.active ? "active" : "expired";
}

function BudgetBar({ agentId }: { agentId: number }) {
  const limits = useLoad(() => api<Limits>("GET", `/admin/agents/${agentId}/limits`), agentId);
  if (limits.error != null) return <span className="text-sm text-red-700">{errorText(limits.error)}</span>;
  const l = limits.data;
  if (!l) return null;
  if (!l.active_policy) return <span className="text-sm text-slate-500">No active policy: every payment is blocked.</span>;
  if (!l.budget) return <span className="text-sm text-slate-500">Policy #{l.policy_id}, no period budget.</span>;
  const b = l.budget;
  const usedPct = b.limit_paise ? Math.min(100, Math.round((b.used_paise * 100) / b.limit_paise)) : 0;
  return (
    <div className="text-sm">
      <div>
        {rupees(b.remaining_paise)} left of {rupees(b.limit_paise)} this {b.period}
      </div>
      <div
        className="mt-1 h-2 w-48 rounded bg-slate-200"
        role="progressbar"
        aria-label={`Budget used for agent ${agentId}`}
        aria-valuenow={usedPct}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div className="h-2 rounded bg-indigo-500" style={{ width: `${usedPct}%` }} />
      </div>
    </div>
  );
}

function NewAgentForm({ onCreated }: { onCreated: () => void }) {
  const users = useLoad(() => api<Items<User>>("GET", "/admin/users"));
  const [userId, setUserId] = useState<number | "">("");
  const [name, setName] = useState("");
  const [created, setCreated] = useState<NewAgent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const uid = userId === "" ? users.data?.items[0]?.id : userId;
    if (!uid) return setError("Pick a user first.");
    try {
      const a = await api<NewAgent>("POST", "/admin/agents", { user_id: uid, name: name.trim() });
      setCreated(a); // kept in component state only, never stored
      setName("");
      onCreated();
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <Card>
      <h3 className="mb-2 font-semibold">New agent</h3>
      <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <label className="text-sm">
          User
          <select
            className="mt-1 block rounded border border-slate-300 px-2 py-1.5"
            value={userId}
            onChange={(e) => setUserId(e.target.value ? Number(e.target.value) : "")}
          >
            {users.data?.items.map((u) => (
              <option key={u.id} value={u.id}>
                {u.name} (#{u.id})
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          Agent name
          <input
            className="mt-1 block rounded border border-slate-300 px-2 py-1.5"
            value={name}
            maxLength={100}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <Button type="submit" disabled={!name.trim()}>
          Create agent
        </Button>
      </form>
      {error && <div className="mt-2"><ErrorBox>{error}</ErrorBox></div>}
      {created && (
        <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-3 text-sm" role="status">
          <p className="font-semibold">
            Agent #{created.agent_id} created. Copy its token now: it is shown only once and only its
            hash is stored.
          </p>
          <div className="mt-2 flex gap-2">
            <input
              readOnly
              aria-label="New agent token"
              value={created.token}
              className="w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono text-xs"
            />
            <Button
              kind="secondary"
              onClick={() => {
                void navigator.clipboard?.writeText(created.token).then(() => setCopied(true));
              }}
            >
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button kind="secondary" onClick={() => setCreated(null)}>
              Done
            </Button>
          </div>
        </div>
      )}
    </Card>
  );
}

export function Agents() {
  const agents = useLoad(() => api<Items<Agent>>("GET", "/admin/agents"));
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function revoke(a: Agent) {
    if (!window.confirm(`Revoke agent "${a.name}" (#${a.agent_id})? Its next request will fail.`)) return;
    setError(null);
    try {
      await api("POST", `/admin/agents/${a.agent_id}/revoke`);
      setMessage(`Agent #${a.agent_id} revoked.`);
    } catch (err) {
      setError(errorText(err));
    }
    await agents.reload();
  }

  return (
    <section aria-labelledby="agents-h" className="space-y-3">
      <h2 id="agents-h" className="text-lg font-semibold">Agents</h2>
      <NewAgentForm onCreated={() => void agents.reload()} />
      {message && <Notice>{message}</Notice>}
      {error && <ErrorBox>{error}</ErrorBox>}
      {agents.error != null && <ErrorBox>{errorText(agents.error)}</ErrorBox>}
      {agents.data?.items.map((a) => (
        <Card key={a.agent_id}>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="font-medium">
                {a.name} <span className="text-slate-500">#{a.agent_id}</span> <Badge value={status(a)} />
              </div>
              <div className="text-xs text-slate-500">
                token {a.token_prefix}… · expires {when(a.expires_at)}
                {a.active_policy_id ? ` · policy #${a.active_policy_id}` : " · no active policy"}
              </div>
            </div>
            <BudgetBar agentId={a.agent_id} />
            {!a.revoked_at && (
              <Button kind="danger" label={`Revoke agent ${a.agent_id}`} onClick={() => void revoke(a)}>
                Revoke
              </Button>
            )}
          </div>
          {!a.revoked_at && <AutoApproveCard agentId={a.agent_id} />}
        </Card>
      ))}
    </section>
  );
}
