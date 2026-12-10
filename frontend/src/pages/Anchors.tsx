import { api, errorText, type Anchor, type Items } from "../api";
import { ErrorBox, when } from "../components/ui";
import { useLoad } from "../hooks";

/** Public page: no admin key needed (and none is sent). */
export function Anchors() {
  const anchors = useLoad(() => api<Items<Anchor>>("GET", "/public/anchors", undefined, { auth: false }));
  return (
    <div className="mx-auto max-w-3xl space-y-3 p-6">
      <h1 className="text-xl font-semibold">AgentPay Guard: public ledger anchors</h1>
      <p className="text-sm text-slate-700">
        Every day the ledger publishes one fingerprint: "at the end of this day, entry #N had hash H". Anyone
        can keep a copy, so if the ledger were ever rewritten, its hashes would stop matching these.
      </p>
      {anchors.error != null && <ErrorBox>{errorText(anchors.error)}</ErrorBox>}
      {anchors.data?.items.length === 0 && <p className="text-sm text-slate-600">No anchors yet.</p>}
      <table className="w-full border-collapse bg-white text-sm">
        <thead>
          <tr className="border-b border-slate-200 text-left text-slate-500">
            <th className="p-2">Day</th>
            <th className="p-2">Last entry</th>
            <th className="p-2">Root hash</th>
            <th className="p-2">Recorded</th>
          </tr>
        </thead>
        <tbody>
          {anchors.data?.items.map((a) => (
            <tr key={a.anchor_date} className="border-b border-slate-100">
              <td className="p-2">{a.anchor_date}</td>
              <td className="p-2">#{a.last_seq}</td>
              <td className="p-2 break-all font-mono text-xs">{a.root_hash}</td>
              <td className="p-2">{when(a.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs"><a className="underline" href="#/">Owner dashboard</a></p>
    </div>
  );
}
