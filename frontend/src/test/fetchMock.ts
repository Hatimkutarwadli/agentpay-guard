import { vi } from "vitest";

export interface Call {
  method: string;
  url: string;
  headers: Record<string, string>;
  body: unknown;
}

type Handler = (call: Call) => { status?: number; json?: unknown } | undefined;

/** Replace fetch with a router: `handler` returns {status, json} per call. Unhandled → 404. */
export function mockFetch(handler: Handler): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const call: Call = {
        method: init.method ?? "GET",
        url,
        headers: (init.headers ?? {}) as Record<string, string>,
        body: init.body ? JSON.parse(String(init.body)) : undefined,
      };
      calls.push(call);
      const r = handler(call) ?? { status: 404, json: { detail: "not mocked" } };
      return new Response(r.json === undefined ? "" : JSON.stringify(r.json), {
        status: r.status ?? 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  return calls;
}

export function payment(over: Record<string, unknown> = {}) {
  return {
    payment_request_id: 7,
    merchant_id: 1,
    merchant_name: "SnackKart",
    amount_paise: 22000,
    decision: "needs_approval",
    state: "pending_approval",
    summary: "₹220 to SnackKart: waiting for the owner to approve it on the dashboard. Not paid yet.",
    reasons: [{ rule: "approval_threshold_paise", decision: "needs_approval", detail: "₹220 is above ₹150" }],
    approval: { id: 3, status: "pending", expires_at: new Date(Date.now() + 600_000).toISOString(), execute_before: null },
    execution: null,
    replayed: false,
    created_at: "2026-12-10T15:30:00+00:00",
    updated_at: "2026-12-10T15:30:00+00:00",
    purpose_untrusted: "lunch",
    ...over,
  };
}
