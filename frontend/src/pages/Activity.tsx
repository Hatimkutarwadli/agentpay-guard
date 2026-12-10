import { api, errorText, type Items, type OwnerPayment } from "../api";
import { Badge, ErrorBox, UntrustedNote, when } from "../components/ui";
import { useLoad } from "../hooks";
import { rupees } from "../money";

export function Activity() {
  const payments = useLoad(() => api<Items<OwnerPayment>>("GET", "/admin/payment-requests?limit=50"), null, 5000);
  return (
    <section aria-labelledby="activity-h" className="space-y-3">
      <h2 id="activity-h" className="text-lg font-semibold">Recent payment requests</h2>
      {payments.error != null && <ErrorBox>{errorText(payments.error)}</ErrorBox>}
      {payments.data?.items.length === 0 && <p className="text-sm text-slate-600">No payment requests yet.</p>}
      <div className="overflow-x-auto">
        <table className="w-full border-collapse bg-white text-sm">
          <thead>
            <tr className="border-b border-slate-200 text-left text-slate-500">
              <th className="p-2">#</th>
              <th className="p-2">When</th>
              <th className="p-2">Agent</th>
              <th className="p-2">Merchant</th>
              <th className="p-2 text-right">Amount</th>
              <th className="p-2">State</th>
              <th className="p-2">Summary</th>
            </tr>
          </thead>
          <tbody>
            {payments.data?.items.map((p) => (
              <tr key={p.payment_request_id} className="border-b border-slate-100 align-top">
                <td className="p-2">{p.payment_request_id}</td>
                <td className="p-2 whitespace-nowrap">{when(p.created_at)}</td>
                <td className="p-2">{p.agent_id ?? "–"}</td>
                <td className="p-2">{p.merchant_name ?? `merchant ${p.merchant_id}`}</td>
                <td className="p-2 text-right">{rupees(p.amount_paise)}</td>
                <td className="p-2"><Badge value={p.state} /></td>
                <td className="p-2">
                  {p.summary}
                  <UntrustedNote text={p.purpose_untrusted} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
