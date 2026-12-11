# AgentPay Guard — Build Spec

## 1. One-line pitch
A guardrail and payment layer for AI agents: agents can pay on your behalf through an MCP
tool, but only inside plain-English spending mandates you set. Every payment is recorded in
a tamper-evident double-entry ledger, and you can revoke access at any time.

## 2. Why this matters (for the README)
Agentic payments are arriving: Google's Agent Payments Protocol (AP2), NPCI's plans for AI
agents to make UPI payments, and Razorpay + NPCI bringing agentic payments to Claude. The
hard problems are authorization, limits, accountability and trust. This project builds that
trust layer.

## 3. Core user story (the demo)
1. Hatim types a mandate: *"My assistant can spend up to ₹300 a week on food. Never after
   midnight. Ask me for anything above ₹150. Never pay unknown merchants."*
2. The Policy Compiler turns it into a structured policy and shows it back in plain
   language. Hatim confirms it, and only then does it become active.
3. In Claude Desktop (connected to the AgentPay MCP server), Hatim says: "Order me a
   sandwich and a cold coffee from SnackKart."
4. The agent calls `request_payment`. The policy engine decides:
   - ₹120 at 9 pm → **allowed**, executed, and recorded in the ledger.
   - ₹220 → **needs approval**, so a pending request appears on the dashboard and Hatim taps Approve.
   - ₹120 at 1 am → **blocked**, with an explanation citing the rule that blocked it.
5. Hatim opens the ledger page: every payment, its policy decision and its hash-chain status.
6. Hatim revokes the agent's token, and its next request fails immediately.

## 4. Architecture

```
Claude Desktop / any agent
        │  (MCP over stdio or HTTP)
        ▼
  MCP Server ──► Guard API (FastAPI)
                   ├─ Agent auth (scoped, expiring, revocable tokens)
                   ├─ Policy Engine (deterministic)  ◄── Policy Compiler (LLM, propose-only)
                   ├─ Approval Service (pending → approved/rejected/expired)
                   ├─ Payment Orchestrator (state machine, idempotency)
                   │      └─ Rail adapters: SimulatedRail | RazorpayTestRail
                   ├─ Ledger (double-entry, append-only, hash-chained)
                   ├─ Explainer (RAG over rules + merchant policies)
                   └─ Approval Predictor (ML, opt-in auto-approve)
        ▼
  PostgreSQL (+pgvector, job queue)   Redis (rate limits)   React dashboard
```

## 5. Data model (starting point; refine in DESIGN.md)
- `users(id, name, created_at)`
- `agents(id, user_id, name, token_hash, scopes[], expires_at, revoked_at)`
- `merchants(id, name, category, verified bool, refund_policy_doc_id)`
- `policies(id, user_id, agent_id, version, source_text, compiled_json, status[draft|active|archived], confirmed_at)`
- `payment_requests(id, agent_id, merchant_id, amount_paise, purpose, idempotency_key UNIQUE(agent_id, key), decision[allow|needs_approval|block], decision_reasons jsonb, state, created_at)`
- `approvals(id, payment_request_id, status[pending|approved|rejected|expired], decided_by[user|model], model_score, decided_at, expires_at)`
- `accounts(id, user_id, code, type[asset|liability|equity|expense|income])` — e.g. `wallet`, `wallet_held`, `agent_spend:<agent>`, `funding`
- `journal_entries(id, seq BIGINT UNIQUE, idempotency_key UNIQUE, request_hash, payment_request_id, created_at, prev_hash, entry_hash)`
- `postings(id, journal_entry_id, account_id, amount_paise CHECK > 0, direction[debit|credit])`
- `daily_anchors(date, last_seq, root_hash)` — fingerprint of the chain, also **published outside the DB**

Notes (from the spec review, 2026-12-05; reasons in DESIGN.md):
- **`seq` is gapless and assigned under a lock.** It is not `BIGSERIAL`, because sequences leave gaps on
  rollback and their order can differ from commit order. Every ledger write takes one chain-head lock
  (`pg_advisory_xact_lock`), reads the last `(seq, entry_hash)`, and writes `seq + 1`. Writes to the
  chain are serialized on purpose.
- **Idempotency at the ledger level.** `journal_entries.idempotency_key` is UNIQUE, so the ledger is
  safe even before `payment_requests` exists (Phase 1). `request_hash` is a hash of the request
  payload. Same key + same payload → return the original result. Same key + different payload →
  **409 Conflict**. The same rule applies to `payment_requests(agent_id, idempotency_key)`.
- **Holds (reservations).** Money moves in two steps, so the budget can't be overspent by
  concurrent or pending requests:
  - *hold* (when a request is decided **allow** or **needs_approval**, so pending requests reserve
    budget too; decided 2026-12-07): debit `wallet_held`, credit `wallet`
  - *settle* (rail confirms): debit `agent_spend:<agent>`, credit `wallet_held`
  - *release* (rail fails, approval rejected or expired): debit `wallet`, credit `wallet_held`
  - Funding the wallet in the demo: debit `wallet`, credit `funding` (equity).

## 6. Policy format (deterministic)
Compiled policies are JSON validated with a JSON Schema / Pydantic model. Example:

```json
{
  "budget": {"amount_paise": 30000, "period": "week", "categories": ["food"]},
  "approval_threshold_paise": 15000,
  "time_windows": {"deny": [{"from": "00:00", "to": "06:00", "tz": "Asia/Kolkata"}]},
  "merchants": {"allow_verified_only": true, "deny_ids": []},
  "per_txn_max_paise": 50000
}
```

The engine returns `allow | needs_approval | block` plus a list of reasons
(`[{"rule": "time_windows.deny", "detail": "..."}]`). It is pure: same inputs → same output.
Budget usage is computed from the ledger, not a cached counter (or a counter checked against
the ledger in tests).

Evaluation rules (decided 2026-12-05):
- **Purity.** The engine is a pure function `evaluate(policy, request, merchant, usage, now)`.
  The caller reads `usage` from the ledger. The engine itself does no I/O.
- **Usage = settled spend + active holds** in the current period, so pending approvals and
  in-flight payments count against the budget.
- **No race on the budget.** The check and the hold happen in one transaction, under a per-agent
  lock. Two concurrent requests can never both see the same "remaining" amount.
- **Periods** (`day | week | month`) are calendar periods in the policy's timezone. A week starts
  Monday 00:00. Calendar periods were chosen over rolling windows because the user can read them
  ("₹180 left this week").
- **Time windows** may cross midnight (`22:00 → 02:00`). `from` is inclusive, `to` is exclusive.
- **Precedence:** if any rule says block → block. Otherwise, if any says needs_approval →
  needs_approval. Otherwise allow. All matching reasons are returned, not just the first.
- **Going over `per_txn_max_paise` → block.** Going over `approval_threshold_paise` → needs_approval.
- **Going over the budget → block**, not needs_approval: "up to ₹300 a week" is a hard limit (decided 2026-12-07).
- **No active policy → block.** A merchant id not in our DB → block.
- **Category and verified status come from the merchant record** in our DB, never from the agent's
  `purpose` text. Only seed data or an admin sets `merchants.verified`.
- **One active policy per agent.** Confirming a new version archives the old one.
- **Approval re-check.** When the user approves, the engine runs again with fresh usage, the current
  policy and the token status. If the payment would now be blocked, the approval fails.
- **Rate limits** live in Redis. If Redis is unreachable, requests are **blocked** (fail closed).
- **Strict amounts.** `amount_paise` must be a JSON integer greater than 0. `120.0` and `"120"` are rejected.

## 7. MCP tools (what agents see)
- `get_spending_limits()` → current policy summary and remaining budget
- `request_payment(merchant_id, amount_paise, purpose, idempotency_key)` → decision + payment_request_id
- `get_payment_status(payment_request_id)`
- `list_recent_payments(limit)`
- `list_merchants()` and `get_catalogue(merchant_id)` (added in Phase 4 for the demo store)

Agents never see payment credentials. Tool descriptions must tell the agent that blocked
payments must not be retried with modified amounts to slip under limits. (The engine also
enforces this with per-period budgets and rate limits.)

## 8. AI components
| Component | Type | Rule |
|---|---|---|
| Policy Compiler | LLM, structured output | Outputs JSON matching the schema. Shown back to the user in plain English. Inactive until confirmed. Any value the user didn't state (e.g. "after midnight" → `06:00` end time) is marked **assumed** in the summary so the user sees it before confirming. |
| Explainer | RAG | Answers "why was this blocked?" or "can I get a refund?" using the policy, NPCI/RBI public docs and merchant refund policies. Must cite sources. Retrieved text (including merchant-written refund policies) goes into the prompt only as delimited, quoted data. The explainer has no tools and no effect on any decision. |
| Approval Predictor | ML (logistic regression or gradient boosting) | Only acts in the `needs_approval` zone, only if the user opts in, only when confidence ≥ threshold and amount ≤ cap. Every auto-approval is logged with its score. It never overrides a block. The user delegates this narrow decision explicitly and can turn it off. Metrics measured on synthetic data are labelled as such. |
| Demo Shopping Agent | Claude Desktop via MCP | Untrusted client, like any other agent. |

## 9. Phases (build in order; stop wherever time runs out)

### Phase 0 — Setup (½ day)
Repo layout, Docker Compose (Postgres + pgvector, Redis), FastAPI skeleton, Alembic, pytest,
Makefile, CI, `docs/DESIGN.md`.
**Done when:** `make test` passes in CI, and `/health` returns OK.

### Phase 1 — Ledger core (1.5 days) ★ most important
Accounts, journal entries, postings, the balance invariant, integer paise, append-only
enforcement (DB triggers or permissions), hash chain (`entry_hash = sha256(prev_hash + canonical_json(entry))`),
chain verification, daily anchors.
`canonical_json(entry)` **includes the entry's postings** (sorted by account and direction), so
changing a posting amount breaks the chain. Daily anchors are also exported to a place outside the
database (a JSON file committed to a separate git repo or gist). Without that, someone with DB access
could recompute every hash, or delete the newest rows, and `verify_chain()` would still pass.
**Done when:**
- A property test (hypothesis) shows random valid transactions always keep the books balanced.
- Concurrency test: **500 parallel requests with the same idempotency key produce exactly 1 posting.**
- Tampering test: editing any old row makes `verify_chain()` fail and report the first bad seq.

### Phase 2 — Agents, policies, approvals (1.5 days)
Scoped agent tokens (hashed, expiring, revocable), the policy engine, the approval state
machine with expiry, rate limits.
Also in Phase 2 (moved from Phase 3, decided 2026-12-07): the `payment_requests` record and
"decide + hold" in one transaction under a per-agent lock, because approvals need something to
approve and the budget check must be atomic with the hold. Owner-side endpoints are protected by a
single `ADMIN_API_KEY` (no user login: single-user demo). Phase 3 keeps execution on the rail,
settle/release and webhooks.
**Done when:** a table-driven test suite of 30+ policy cases passes, revoked tokens fail
immediately, and expired approvals can't be executed.

### Phase 3 — Payment orchestration + rails (1 day)
Payment state machine (`requested → decided → (pending_approval) → executing → settled | failed`),
the `SimulatedRail` with mock merchants and webhooks, and a `RazorpayTestRail` adapter
behind the same interface. SimulatedRail is the primary rail. Razorpay is built for merchants
collecting payments, so its adapter is a best-effort demo, and its webhooks need a tunnel
(e.g. ngrok) to reach a local machine. Webhook signature verification and idempotent webhook handling.
**Done when:** duplicate and out-of-order webhooks don't double-settle, and a failed payment
releases its hold (wallet balance back to where it was, no spend recorded).
Decided 2026-12-07 (details in DESIGN.md D3.x):
- **(A) The job queue is the `payment_requests` table** (workers claim rows with
  `FOR UPDATE SKIP LOCKED`), not Redis. Redis is used for rate limits only.
- **(B) Razorpay is tested against a mocked server.** The adapter uses RazorpayX **Payouts** (we pay
  merchants; Orders are for collecting). A live test-mode run needs test keys + a tunnel and is optional.
- **(C) State names:** `authorized` plays "decided"; the request states are
  `blocked | pending_approval | authorized | rejected | expired | executing | settled | failed`.
- Revoking an agent also stops its authorized payments that haven't been sent yet (found 2026-12-10).

### Phase 4 — MCP server + demo store (1 day)
MCP server (`mcp` SDK v2 `MCPServer`) exposing the 4 tools, a mock "SnackKart" merchant catalogue, and the Claude
Desktop config snippet.
**Done when:** the 3 demo scenarios from §3 (allow, needs approval, block) work end to end
from Claude Desktop.
Decided 2026-12-10 (details in DESIGN.md D4.x):
- **(A)** Built on the `mcp` SDK v2 (`MCPServer`); "FastMCP" was renamed in v2.
- **(B) Split-payment rule:** payments by the same agent to the same merchant within 15 minutes are
  added together for the approval threshold (rule `approval_threshold_paise.split`), so ₹220 can't
  be paid as 2 × ₹110 to avoid approval.
- **(C) Dev-only movable clock** (`POST /admin/dev/clock`, refused outside `APP_ENV=dev`) so the
  "₹120 at 1 am → blocked" demo can be shown at any time of day.
- **(D) Six tools:** the four in §7 plus `list_merchants` and `get_catalogue` for the demo store.
- Agent responses never contain the agent's `purpose` or the rail's raw failure text (a fixed
  `failure_code` instead), and carry a server-built `summary` line.

### Phase 5 — Policy Compiler (1 day)
English → policy JSON with schema validation, a plain-English summary for confirmation, and
an evaluation set of 50 English mandates with expected JSON.
**Done when:** eval accuracy is reported in the README (exact match plus field-level score),
and invalid output is rejected, never applied.
Decided 2026-12-10 (details in DESIGN.md D5.x):
- **(A)** The plain-English summary is built by code from the validated policy, never by the LLM.
- **(B)** "Assumed" values = the LLM's list plus a code check: any amount, time, period, category or
  merchant not found in the owner's text is marked assumed.
- **(C)** Gemini is called through its REST API with httpx (no SDK); the model name is in config.
- **(D)** Invalid output gets one retry with the problems listed, then is rejected (422, nothing stored).
- **(E)** Clauses the policy format can't express are listed as "NOT enforced"; merchants named in
  the mandate map to `deny_ids` using our own merchant list, passed to the LLM as quoted data.
- **(F)** Eval: 50 hand-written mandates (`backend/evals/`), `make eval-compiler`; metrics in the README.
- A compiled policy must have a spending cap (a budget or a per-payment max), or it is rejected.

### Phase 6 — Dashboard (1.5 days)
React app: pending approvals (approve/reject), active policies, remaining budget, agents
(revoke), ledger view with chain-verification status, and a public anchor page.
**Done when:** the full demo from §3 runs through the UI.
Decided 2026-12-10 (details in DESIGN.md D6.x):
- **(A)** The owner types the admin key; it's kept in sessionStorage and sent as a header. Real owner
  logins are out of scope (known limit).
- **(B)** In development the Vite server forwards API calls, so there is one origin and no CORS.
- **(C)** React + TypeScript + Vite + Tailwind; no state library or UI kit.
- **(D)** New owner endpoints (`/admin/users`, `/admin/agents`, `/admin/agents/{id}/limits`,
  `/admin/policies`, `/admin/payment-requests`, `/admin/ledger`, `/admin/ledger/verify`,
  `/admin/clock`) and the public `/public/anchors`.
- **(E)** Pages: Approvals, Agents, Policy, Activity, Ledger, public anchors.
- **(F)** Backend tests, Vitest component tests, and a Playwright script that runs the §3 demo
  through the UI (local only).

### Phase 7 — RAG Explainer (1 day)
Ingest NPCI/RBI public documents and merchant refund policies, chunked with metadata, using
hybrid search (keyword + pgvector) and reranking. Answers must cite sources.
**Done when:** a 30-question eval reports retrieval hit rate and answer faithfulness, and
the explainer refuses when no source supports an answer.
Decided 2026-12-10 (details in DESIGN.md D7.x):
- **(A)** Corpus: verbatim RBI circulars fetched from rbi.org.in, with URL, reference and date (NPCI's
  pages render with JavaScript and couldn't be fetched, so NPCI documents are not included); refund
  policies for the four demo merchants (fictional, labelled so; one contains a prompt injection on
  purpose); a page on AgentPay Guard's own rules, written from the engine code.
- **(B)** Chunks follow the document's structure (headings, numbered paragraphs, annex table rows),
  ~300 tokens, with metadata.
- **(C)** `doc_chunks` table: Postgres full-text search + pgvector (768-dim `gemini-embedding-001`,
  HNSW), fused with Reciprocal Rank Fusion. `make ingest` re-embeds only changed chunks.
- **(D)** Rerank with Gemini (scores 0-3); no local reranker model.
- **(E)** Three refusal gates: low similarity (no LLM call), no passage scored ≥ 2, no valid citation.
  "Why was this blocked?" uses the payment's decision record; the agent's purpose text is never used.
- **(F)** `POST /admin/explain`, an Ask page and a "Why?" button in the dashboard; a 30-question eval
  (`make eval-explainer`) with 6 questions that must be refused.

### Phase 8 — Approval Predictor (1 day)
Features: amount, category, hour, merchant, agent, distance from limits, past decisions.
Start with synthetic data from a documented simulator, then real usage. Report precision
at the chosen threshold.
**Done when:** auto-approve is opt-in, capped, logged, and its precision/recall is in the README.
Decided 2026-12-10 (details in DESIGN.md D8.x):
- **(A)** Logistic regression trained with scikit-learn (dev dependency); the server scores it in pure
  Python from a committed JSON file. Gradient boosting is measured for comparison only.
- **(B)** Synthetic owners from a documented simulator (`backend/ml/SIMULATOR.md`); split by time.
  Facts are logged on every pending approval so real decisions become training data (`--with-db`).
- **(C)** Features never include the agent's purpose or the merchant's name. Past-decision features
  count only the owner's own decisions, never the model's.
- **(D)** Per agent: `off` (default) / `shadow` / `auto`. Auto-approves only when the sole approval
  reason is the amount threshold (never the split rule), score ≥ threshold, and amount ≤ cap (cap at
  most `PREDICTOR_MAX_CAP_PAISE`, default ₹1,000), through the normal approve path with its re-check.
- **(E)** Precision target **90%** (changed from the planned 95% after measuring; DESIGN D8.4),
  threshold chosen on validation by a confidence lower bound; owners may only choose stricter.
- **(F)** Agents never see scores or who approved.

### Phase 9 — Ship (1 day)
Deploy (Docker Compose on a free VM), README with architecture diagram, measured metrics,
a 2-minute demo video and the threat model.
Decided 2026-12-11 (details in DESIGN.md D9.x):
- **(A)** Two images (API; dashboard + Caddy). Caddy does HTTPS and is the only service with
  published ports. `docker-compose.prod.yml` has its own project name and `.env.prod`.
- **(B)** Host: Oracle Cloud Always Free VM (GCP e2-micro fallback), `<ip>.sslip.io` hostname,
  `deploy/deploy.sh`. Daily anchors pushed to a separate public repo by cron.
- **(C)** The admin key stays private: no public demo key. Visitors get the README, the video and
  `/public/anchors`.
- **(D)** Demo merchant "Chai Point" renamed "Chai Corner" (no real brand names in the demo).
- **(E)** Decision latency measured by `backend/scripts/bench_decisions.py` (engine only, and the full
  request); the README shows the range across runs.
- **(F)** The demo video is recorded by Playwright with captions; Hatim adds the voice
  (`docs/DEMO_SCRIPT.md`). The Phase 8 precision target of 90% is confirmed.

## 10. Metrics to measure and put in the README
- Duplicate-request safety: N parallel duplicates → exactly 1 posting
- Policy decision latency (p50/p95)
- Policy Compiler accuracy on the 50-mandate eval set
- Explainer retrieval hit rate and faithfulness
- Approval Predictor precision at the threshold, and % of interruptions avoided
- Chain verification time for N entries

## 11. Threat model (README section)
Prompt injection via merchant text · agent retries to slip under limits · stolen agent
token · replayed webhooks · tampering with old ledger rows · LLM producing an over-broad
policy. For each: the mitigation and the test that proves it.

## 12. Out of scope
Real money, real UPI integration, KYC, multi-currency, mobile app.
