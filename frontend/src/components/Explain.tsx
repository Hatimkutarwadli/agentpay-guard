import { useEffect, useRef, useState } from "react";
import { api, errorText, type Citation, type Explanation } from "../api";
import { Button, ErrorBox } from "./ui";

const SOURCE_LABEL: Record<Citation["source_type"], string> = {
  regulation: "RBI circular",
  merchant_policy: "Merchant's own policy (the merchant's claim)",
  product: "AgentPay Guard rules",
  decision_record: "Policy engine decision record",
};

/** Only http(s) links are rendered as links; anything else (e.g. "javascript:") stays text. */
export function safeHref(url: string | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

function Sources({ citations }: { citations: Citation[] }) {
  return (
    <ol className="mt-3 space-y-2 text-sm" aria-label="Sources">
      {citations.map((c, i) => {
        const href = safeHref(c.url);
        return (
          <li key={c.id} className="rounded border border-slate-200 bg-slate-50 p-2">
            <div className="font-medium">
              [{i + 1}] {href ? <a className="underline" href={href} target="_blank" rel="noreferrer noopener">{c.title}</a> : c.title}
            </div>
            <div className="text-xs text-slate-600">
              {SOURCE_LABEL[c.source_type] ?? c.source_type} · {c.issuer}
              {c.date ? ` · ${c.date}` : ""} · {c.section}
            </div>
            {/* Quoted source text: rendered as plain text, never as HTML. */}
            <blockquote className="mt-1 whitespace-pre-line border-l-2 border-slate-300 pl-2 text-xs text-slate-700">
              {c.quote}
            </blockquote>
          </li>
        );
      })}
    </ol>
  );
}

/** Ask the Explainer. With `paymentRequestId`, the answer can use that payment's decision record. */
export function ExplainPanel({
  paymentRequestId,
  initialQuestion = "",
  autoAsk = false,
}: {
  paymentRequestId?: number;
  initialQuestion?: string;
  autoAsk?: boolean;
}) {
  const [question, setQuestion] = useState(initialQuestion);
  const [result, setResult] = useState<Explanation | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const asked = useRef(false);

  async function ask(q: string) {
    if (!q.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      setResult(
        await api<Explanation>("POST", "/admin/explain", {
          question: q,
          payment_request_id: paymentRequestId ?? null,
        }),
      );
    } catch (e) {
      setResult(null);
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    // The ref stops React's StrictMode double-run from asking twice.
    if (autoAsk && !asked.current && initialQuestion) {
      asked.current = true;
      void ask(initialQuestion);
    }
    // Runs once, when the panel opens.
  }, []);

  return (
    <div className="space-y-2">
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void ask(question);
        }}
      >
        <label className="sr-only" htmlFor={`q-${paymentRequestId ?? "any"}`}>Question</label>
        <input
          id={`q-${paymentRequestId ?? "any"}`}
          className="flex-1 rounded border border-slate-300 px-2 py-1 text-sm"
          maxLength={500}
          value={question}
          placeholder="e.g. How long does a failed UPI refund take?"
          onChange={(e) => setQuestion(e.target.value)}
        />
        <Button type="submit" disabled={busy || !question.trim()}>{busy ? "Asking…" : "Ask"}</Button>
      </form>
      {error != null && <ErrorBox>{errorText(error)}</ErrorBox>}
      {result && (
        <div role="status" className="rounded border border-slate-200 bg-white p-3 text-sm">
          {result.answered ? (
            <>
              <p className="whitespace-pre-line">{result.answer}</p>
              <Sources citations={result.citations} />
            </>
          ) : (
            <p className="text-slate-700">{result.refusal}</p>
          )}
          <p className="mt-2 text-xs text-slate-500">
            Explanations are for information only. They never change a payment or a policy.
          </p>
        </div>
      )}
    </div>
  );
}
