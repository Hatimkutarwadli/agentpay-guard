import { useRef, useState } from "react";
import { ModelNote } from "../components/AutoApprove";
import { api, ApiError, errorText, type OwnerPayment } from "../api";
import { Badge, Button, Card, ErrorBox, Notice, Reasons, UntrustedNote } from "../components/ui";
import { useLoad, useServerNow } from "../hooks";
import { rupees } from "../money";

export const POLL_MS = 3000;

function countdown(expiresAt: string, now: number): string {
  const ms = new Date(expiresAt).getTime() - now;
  if (ms <= 0) return "expired";
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} left`;
}

export function Approvals() {
  const pending = useLoad(() => api<OwnerPayment[]>("GET", "/admin/approvals"), null, POLL_MS);
  const now = useServerNow(POLL_MS); // the app's clock, not the browser's
  const [busy, setBusy] = useState<number | null>(null);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  // A ref, not only `busy` state: two very fast clicks can both run before React re-renders
  // with the buttons disabled, and the second POST would come back as a confusing 409.
  const inFlight = useRef(false);

  async function decide(p: OwnerPayment, action: "approve" | "reject") {
    if (!p.approval || inFlight.current) return;
    inFlight.current = true;
    setBusy(p.approval.id);
    setResult(null);
    try {
      const r = await api<OwnerPayment>("POST", `/admin/approvals/${p.approval.id}/${action}`);
      setResult({ ok: true, text: r.summary });
    } catch (err) {
      // 409: the state changed under us (expired, or the re-check at approval time failed).
      if (err instanceof ApiError && err.status === 409 && err.body && typeof err.body === "object") {
        const b = err.body as Partial<OwnerPayment>;
        setResult({ ok: false, text: [b.summary, b.note].filter(Boolean).join(" ") || errorText(err) });
      } else {
        setResult({ ok: false, text: errorText(err) });
      }
    } finally {
      inFlight.current = false;
      setBusy(null);
      await pending.reload();
    }
  }

  return (
    <section aria-labelledby="approvals-h" className="space-y-3">
      <h2 id="approvals-h" className="text-lg font-semibold">Pending approvals</h2>
      {result && (result.ok ? <Notice>{result.text}</Notice> : <ErrorBox>{result.text}</ErrorBox>)}
      {pending.error != null && <ErrorBox>{errorText(pending.error)}</ErrorBox>}
      {pending.data?.length === 0 && <p className="text-sm text-slate-600">Nothing waiting for you.</p>}
      {pending.data?.map((p) => (
        <Card key={p.payment_request_id}>
          <article aria-label={`Payment ${p.payment_request_id}`}>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <div>
                <span className="text-lg font-semibold">{rupees(p.amount_paise)}</span>{" "}
                <span className="text-slate-700">to {p.merchant_name ?? `merchant ${p.merchant_id}`}</span>{" "}
                <Badge value={p.state} />
              </div>
              {p.approval && (
                <span className="text-sm text-slate-500">{countdown(p.approval.expires_at, now)}</span>
              )}
            </div>
            <p className="mt-1 text-sm">{p.summary}</p>
            <Reasons reasons={p.reasons} />
            <ModelNote approval={p.approval} />
            <UntrustedNote text={p.purpose_untrusted} />
            <div className="mt-3 flex gap-2">
              <Button
                label={`Approve payment ${p.payment_request_id}`}
                disabled={busy !== null}
                onClick={() => void decide(p, "approve")}
              >
                Approve
              </Button>
              <Button
                kind="danger"
                label={`Reject payment ${p.payment_request_id}`}
                disabled={busy !== null}
                onClick={() => void decide(p, "reject")}
              >
                Reject
              </Button>
            </div>
          </article>
        </Card>
      ))}
    </section>
  );
}
