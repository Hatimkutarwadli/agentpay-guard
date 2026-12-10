// Thin client for the AgentPay Guard API. The admin key lives in sessionStorage only (gone
// when the tab closes), is sent as a header (never in a URL), and is dropped on 401/403.

export const KEY_STORAGE = "agentpay.adminKey";
export const LOGOUT_EVENT = "agentpay:logout";

export const getKey = (): string | null => sessionStorage.getItem(KEY_STORAGE);
export const setKey = (key: string): void => sessionStorage.setItem(KEY_STORAGE, key);
export function clearKey(reason?: string): void {
  sessionStorage.removeItem(KEY_STORAGE);
  window.dispatchEvent(new CustomEvent(LOGOUT_EVENT, { detail: reason ?? null }));
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  readonly body: unknown;
  constructor(status: number, body: unknown) {
    const detail = (body as { detail?: unknown } | null)?.detail ?? body;
    super(typeof detail === "string" ? detail : `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
    this.body = body;
  }
}

export async function api<T>(
  method: "GET" | "POST" | "PUT",
  path: string,
  body?: unknown,
  opts: { auth?: boolean } = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.auth !== false) {
    const key = getKey();
    if (key) headers["X-Admin-Key"] = key;
  }
  const r = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!r.ok) {
    if (opts.auth !== false && (r.status === 401 || r.status === 403)) {
      clearKey("Your admin key was not accepted. Please log in again.");
    }
    throw new ApiError(r.status, data);
  }
  return data as T;
}

// --- Types (the API contract) -----------------------------------------------------------------

export type Decision = "allow" | "needs_approval" | "block";

export interface Reason {
  rule: string;
  decision: Decision;
  detail: string;
}

export interface Payment {
  payment_request_id: number;
  merchant_id: number;
  merchant_name: string | null;
  amount_paise: number;
  decision: Decision;
  state: string;
  summary: string;
  reasons: Reason[];
  approval: null | {
    id: number;
    status: string;
    expires_at: string;
    execute_before: string | null;
  };
  execution: null | {
    rail: string;
    status: string;
    provider_ref: string | null;
    failure_code: string | null;
  };
  replayed: boolean;
  created_at: string;
  updated_at: string;
}

/** What only the owner sees about an approval: who decided, and the predictor's score. */
export interface OwnerApproval {
  id: number;
  status: string;
  expires_at: string;
  execute_before: string | null;
  decided_by?: "user" | "model" | "system" | null;
  note?: string | null;
  model_score?: number | null;
  model_version?: string | null;
}

/** Payments as the owner sees them: with the agent's own note, which is untrusted text. */
export interface OwnerPayment extends Payment {
  agent_id?: number;
  purpose_untrusted: string;
  note?: string | null;
  approval: OwnerApproval | null;
}

export type AutoMode = "off" | "shadow" | "auto";

export interface AutoApprove {
  agent_id: number;
  mode: AutoMode;
  threshold: number | null;
  cap_paise: number;
  updated_at: string | null;
  limits: { min_threshold: number | null; max_cap_paise: number };
  model: null | {
    version: string;
    card: {
      data?: string;
      trained_at?: string;
      target_precision?: number;
      test_synthetic?: { precision?: number; recall?: number; interruptions_avoided?: number };
    };
  };
}

export interface User {
  id: number;
  name: string;
}

export interface Agent {
  agent_id: number;
  user_id: number;
  name: string;
  token_prefix: string;
  scopes: string[];
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  active: boolean;
  active_policy_id: number | null;
}

export interface NewAgent {
  agent_id: number;
  token: string;
  token_prefix: string;
  scopes: string[];
  expires_at: string;
}

export interface Budget {
  period: string;
  period_start: string;
  period_end: string;
  limit_paise: number;
  used_paise: number;
  remaining_paise: number;
}

export type Limits =
  | { active_policy: false; message: string }
  | { active_policy: true; policy_id: number; policy: unknown; budget?: Budget };

export interface PolicyRecord {
  policy_id: number;
  agent_id: number;
  version: number;
  status: "draft" | "active" | "archived";
  source_text: string;
  created_at: string;
  confirmed_at: string | null;
  policy: unknown;
  summary: string[];
}

export interface CompileResult {
  policy_id: number;
  version: number;
  status: "draft";
  policy: unknown;
  summary: string[];
  assumed: string[];
  not_enforced: string[];
  warnings: string[];
  attempts: number;
}

export interface CompileRejection {
  message: string;
  problems: string[];
  not_enforced: string[];
  attempts: number;
}

export interface Posting {
  account_code: string;
  direction: "debit" | "credit";
  amount_paise: number;
}

export interface LedgerEntry {
  seq: number;
  kind: "funding" | "hold" | "settle" | "release" | "reversal";
  created_at: string;
  payment_request_id: number | null;
  entry_hash: string;
  prev_hash: string;
  postings: Posting[];
}

export interface LedgerPage {
  items: LedgerEntry[];
  next_before_seq: number | null;
}

export interface ChainReport {
  ok: boolean;
  entries_checked: number;
  head_seq: number;
  head_hash: string;
  first_bad_seq: number | null;
  reason: string | null;
  elapsed_ms: number;
}

export interface Anchor {
  anchor_date: string;
  last_seq: number;
  root_hash: string;
  created_at: string;
}

export interface DevClock {
  offset_minutes: number;
  now: string;
  now_local: string;
}

/** GET /admin/clock: the app's own "now" (the dev demo clock may have moved it). */
export interface AppClock {
  now: string;
  dev_clock: boolean;
  offset_minutes: number | null;
}

export interface Citation {
  id: string;
  title: string;
  issuer: string;
  section: string;
  source_type: "regulation" | "merchant_policy" | "product" | "decision_record";
  url: string | null;
  date: string | null;
  quote: string;
}

export interface Explanation {
  answered: boolean;
  answer: string | null;
  citations: Citation[];
  refusal: string | null;
  gate: string | null;
}

export interface Items<T> {
  items: T[];
}

/** Human-readable message for any error thrown by `api`. Server text is shown as text only. */
export function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    const d = err.detail;
    if (typeof d === "string") return d;
    if (d && typeof d === "object" && "message" in d) return String((d as { message: unknown }).message);
    return `Request failed (HTTP ${err.status}).`;
  }
  return err instanceof Error ? err.message : String(err);
}
