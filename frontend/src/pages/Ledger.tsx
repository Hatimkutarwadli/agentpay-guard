import { useState } from "react";
import { api, errorText, type ChainReport, type LedgerEntry, type LedgerPage } from "../api";
import { Badge, Button, ErrorBox, shortHash, when } from "../components/ui";
import { useLoad } from "../hooks";
import { rupees } from "../money";

/** An entry's amount: total of its debit lines (every entry balances, so debits == credits). */
export const entryAmount = (e: LedgerEntry) =>
  e.postings.filter((p) => p.direction === "debit").reduce((sum, p) => sum + p.amount_paise, 0);

function ChainStatus({ report }: { report: ChainReport }) {
  if (report.ok)
    return (
      <div role="status" className="rounded border border-green-300 bg-green-50 p-3 text-sm text-green-800">
        Chain OK: {report.entries_checked} entries, head #{report.head_seq} ({shortHash(report.head_hash)}), verified in{" "}
        {Math.round(report.elapsed_ms)} ms
      </div>
    );
  return (
    <ErrorBox>
      Broken at #{report.first_bad_seq}: {report.reason}
    </ErrorBox>
  );
}

export function Ledger() {
  const [before, setBefore] = useState<number | null>(null);
  const page = useLoad(
    () => api<LedgerPage>("GET", `/admin/ledger?limit=50${before !== null ? `&before_seq=${before}` : ""}`),
    before,
  );
  const [report, setReport] = useState<ChainReport | null>(null);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);

  async function verify() {
    setVerifying(true);
    setVerifyError(null);
    try {
      setReport(await api<ChainReport>("POST", "/admin/ledger/verify"));
    } catch (err) {
      setVerifyError(errorText(err));
    } finally {
      setVerifying(false);
    }
  }

  return (
    <section aria-labelledby="ledger-h" className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 id="ledger-h" className="text-lg font-semibold">Ledger</h2>
        <Button onClick={() => void verify()} disabled={verifying}>
          {verifying ? "Verifying…" : "Verify chain"}
        </Button>
      </div>
      {report && <ChainStatus report={report} />}
      {verifyError && <ErrorBox>{verifyError}</ErrorBox>}
      {page.error != null && <ErrorBox>{errorText(page.error)}</ErrorBox>}
      <div className="overflow-x-auto">
        <table className="w-full border-collapse bg-white text-sm">
          <thead>
            <tr className="border-b border-slate-200 text-left text-slate-500">
              <th className="p-2">Seq</th>
              <th className="p-2">Kind</th>
              <th className="p-2">When</th>
              <th className="p-2">Payment</th>
              <th className="p-2 text-right">Amount</th>
              <th className="p-2">Lines</th>
              <th className="p-2">Hash chain</th>
            </tr>
          </thead>
          <tbody>
            {page.data?.items.map((e) => (
              <tr key={e.seq} className="border-b border-slate-100 align-top">
                <td className="p-2">{e.seq}</td>
                <td className="p-2"><Badge value={e.kind} /></td>
                <td className="p-2 whitespace-nowrap">{when(e.created_at)}</td>
                <td className="p-2">{e.payment_request_id ?? "–"}</td>
                <td className="p-2 text-right">{rupees(entryAmount(e))}</td>
                <td className="p-2 text-xs">
                  {e.postings.map((p, i) => (
                    <div key={i}>
                      {p.direction === "debit" ? "DR" : "CR"} {p.account_code} {rupees(p.amount_paise)}
                    </div>
                  ))}
                </td>
                <td className="p-2 font-mono text-xs" title={`${e.prev_hash} → ${e.entry_hash}`}>
                  {shortHash(e.prev_hash)} → {shortHash(e.entry_hash)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex gap-2">
        {before !== null && (
          <Button kind="secondary" onClick={() => setBefore(null)}>
            Newest
          </Button>
        )}
        {page.data?.next_before_seq != null && (
          <Button kind="secondary" onClick={() => setBefore(page.data!.next_before_seq)}>
            Older entries
          </Button>
        )}
      </div>
    </section>
  );
}
