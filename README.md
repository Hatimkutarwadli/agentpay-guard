# AgentPay Guard

A guardrail and payment layer for AI agents. Agents can pay on your behalf through an MCP tool,
but only inside plain-English spending mandates you set. Every payment is recorded in a
tamper-evident double-entry ledger, and you can revoke an agent's access at any time.

> **Status:** Phase 8 (Approval Predictor) built: opt in per agent, and a small model approves routine
> payments that only crossed your approval line, under your cap (91.7% precision on synthetic data).
> Phase 7: ask "why was this blocked?" or "can I get a refund?" and get
> an answer with sources (RBI circulars, merchant policies, the engine's decision record), or a refusal.
> Phase 6: owner dashboard. Phase 5: English mandates become a policy *draft* you confirm (94% exact on
> a 50-mandate eval). Phase 4: connect Claude Desktop with [`docs/CLAUDE_DESKTOP.md`](docs/CLAUDE_DESKTOP.md).
> See [`docs/SPEC.md`](docs/SPEC.md) for the full plan and [`docs/DESIGN.md`](docs/DESIGN.md) for
> design decisions.

## Quick start

Requirements: Docker Desktop, [uv](https://docs.astral.sh/uv/), GNU make.

```bash
cp .env.example .env     # optional: the defaults already work
make install             # Python 3.12 + dependencies (uv)
make up                  # Postgres 16 (+pgvector) on :5433, Redis 7 on :6379
make migrate             # apply database migrations
make seed                # demo user, merchants, ₹1,000 wallet (safe to re-run)
make test                # run the test suite
make dev                 # API on http://localhost:8000  ->  GET /health
make verify-chain        # verify the ledger hash chain + published anchors
make anchor              # anchor today's ledger head and export it outside the DB
make bench               # ledger benchmark (uses the test database)
make eval-compiler       # Policy Compiler eval: 50 mandates against the real Gemini API
make ingest              # Explainer: chunk + embed backend/corpus (needs the Gemini key)
make eval-explainer      # Explainer eval: 30 questions against the real Gemini API
make train-predictor     # Approval Predictor: simulate, train, measure, write model_v1.json
make ui-install          # dashboard dependencies (Node 24+)
make ui                  # owner dashboard on http://127.0.0.1:5173 (needs `make dev` running)
make ui-demo             # the SPEC demo + auto-approve, clicked through the dashboard (Playwright)
make top-up              # dev only: add ₹1,000 to the demo wallet (one ui-demo run spends ~₹1,050)
```
The Policy Compiler and the Explainer need a free Gemini API key from Google AI Studio: put
`GEMINI_API_KEY=...` in `.env` (gitignored), then run `make ingest` once. Everything else works without it.

## The ledger (Phase 1)
- **Double-entry:** every entry's debits equal its credits. Enforced in Python *and* by a deferred
  Postgres constraint trigger at COMMIT.
- **Append-only:** UPDATE / DELETE / TRUNCATE on ledger tables are rejected by triggers. Mistakes are
  fixed with reversing entries.
- **Hash-chained:** `entry_hash = sha256(prev_hash + canonical_json(entry + postings))`, so
  `verify_chain()` names the first tampered entry.
- **Anchored:** daily chain fingerprints are exported outside the database, which catches even a
  full chain rewrite or a deleted tail.
- **Idempotent and race-free:** one advisory lock per write, so seq is gapless and duplicate keys
  return the original result (or a conflict, if the payload differs).

### Measured
| Metric | Result |
|---|---|
| 500 parallel requests, same idempotency key | **exactly 1 entry, 2 postings** |
| 200 parallel ₹10 holds on a ₹1,000 wallet | **exactly 100 succeed, balance ₹0, seq 1..101 with no gaps** |
| Tampering: edit an old row / delete a middle row | detected; first bad seq reported |
| Tampering: full chain rewrite / deleted tail | chain check fooled, **anchor check catches it** |
| Property tests (Hypothesis) | books balance for every random sequence tried |
| Ledger writes (1 writer / 20 writers)\* | ~49 / ~61 entries/s |
| `verify_chain` over 10,000 entries\* | ~1–2.4 s |

\* Busy Windows laptop, Postgres in Docker, single Python process. Each write spends only ~5–11 ms
in the database; the rest is Python CPU. See `docs/DESIGN.md` D1.12 for the analysis.

## Agents, policies and approvals (Phase 2)
- **Agent tokens:** random `apg_…` bearer tokens, stored only as SHA-256 hashes, with scopes
  (`payments:request`, `payments:read`, `limits:read`), expiry, and revocation that applies on the next request.
- **Policy engine:** a pure, deterministic function. Rules: weekly/daily/monthly budget per category,
  per-transaction max, approval threshold, blocked time windows, verified-only and deny-listed
  merchants. Strictest outcome wins (block > needs approval > allow), and every reason cites the numbers.
- **Decide + hold in one transaction**, under a per-agent lock: an allowed or pending request reserves
  its money immediately. Budget usage is computed from the ledger.
- **Approvals:** pending → approved / rejected / expired (15 min). Approving re-checks the policy, and an
  approved payment must start within 5 min, once.
- **Rate limit:** per agent in Redis. If Redis is down, requests are refused (503).
- **Prompt injection:** the agent's `purpose` text is never an input to the decision.

| API | Who | What |
|---|---|---|
| `POST /v1/payment-requests` | agent (Bearer) | decide + hold; idempotent (201 new, 200 replay, 409 conflict) |
| `GET /v1/payment-requests/{id}` | agent | status of the agent's own request |
| `GET /v1/payment-requests?limit=` | agent | its own recent requests, newest first (Phase 4) |
| `GET /v1/merchants`, `/v1/merchants/{id}/catalogue` | agent | demo store (Phase 4) |
| `GET /v1/limits` | agent | budget used / remaining this period |
| `POST /admin/agents`, `/admin/agents/{id}/revoke` | owner (`X-Admin-Key`) | issue (token shown once) / revoke |
| `POST /admin/policies`, `/admin/policies/{id}/confirm` | owner | draft → active policy |
| `POST /admin/policies/compile` | owner | English mandate → policy draft (Phase 5, needs `GEMINI_API_KEY`) |
| `GET /admin/approvals`, `POST /admin/approvals/{id}/approve\|reject`, `/admin/approvals/expire-due` | owner | approval queue |
| `POST /webhooks/{rail}` | payment rail (HMAC signature) | payment outcome: settle or release |
| `POST /admin/dev/clock` | owner, **dev only**, `make dev` (404 elsewhere) | move the app's clock for demos |

| Phase 2 check | Result |
|---|---|
| 20 parallel ₹100 requests vs a ₹300 weekly budget | **exactly 3 allowed, 17 blocked** |
| Revoked token | refused on the very next request |
| Expired approval | can't be executed; its hold is released |
| 5 prompt-injection purposes | identical decision and reasons |

## Payment execution (Phase 3)
```
authorized ──worker──► executing ──rail: succeeded──► settled   (held → spent)
                            └────rail: failed───────► failed    (hold released)
```
- **Worker:** claims authorized payments from the payments table (`FOR UPDATE SKIP LOCKED`), commits
  the attempt *before* calling the rail, and never calls the rail inside a DB transaction.
- **Webhooks:** HMAC-SHA256 on the raw body (the simulated rail also signs a timestamp; 5-min window).
  Duplicates and out-of-order events are safe: event-id dedupe + final states + fixed ledger keys.
  Contradictions (e.g. "failed" after "settled", wrong amount, wrong rail) are recorded as anomalies,
  never applied. Only the active rail has a webhook endpoint.
- **Revocation** stops payments that haven't been sent yet, not just new requests.
- **Reconciler:** asks the rail about payments that went quiet, and re-sends with the same idempotency
  key if the rail never saw them.
- **Rails:** `SimulatedRail` (default; amounts ending in `.13` fail) and `RazorpayTestRail`
  (RazorpayX Payouts, test keys only: live keys are refused).

| Phase 3 check | Result |
|---|---|
| 10 parallel copies of the same webhook | **settled once** (1 applied, 9 duplicates) |
| All 6 delivery orders of processing / succeeded / duplicate | **settled once** every time |
| Failed payment | wallet back to **₹1,000**, spend **₹0** |
| Rail timed out *after* creating the payment | reconciler settles it, **exactly 1 rail payment** |
| Forged, tampered or stale (>5 min) webhook | **401**, nothing changes |
| Agent revoked after authorization, before execution | **not sent**, hold released |
| Real dev server, worker on: ₹120 and a declined ₹50.13 | settled / failed in **~1.4 s**, no manual steps |

## MCP server and demo store (Phase 4)
```
Claude Desktop ──stdio (MCP)──► python -m app.mcp_server ──HTTP + agent token──► Guard API
```
- **Thin by design:** the MCP server (`mcp` SDK v2, `MCPServer`) calls the Guard API with one revocable
  agent token. It has no database access and makes no decisions.
- **Six tools:** `get_spending_limits`, `list_merchants`, `get_catalogue`, `request_payment`,
  `get_payment_status` (can wait up to 10 s for a final state), `list_recent_payments`.
  - **Strict inputs:** integer paise only, and an idempotency key of 8–64 safe characters.
  - **Descriptions say what not to do:** don't retry a block smaller, don't split, don't switch
    merchants.
- **Nothing untrusted goes back to the model:** the agent's `purpose` is never echoed, a rail failure is
  a fixed `failure_code`, and merchant names must be plain text. Every response has a server-built
  `summary`, such as "₹120 to SnackKart: PAID (settled).".
- **Split-payment rule:** payments to the same merchant within 15 minutes are added together for the
  approval threshold, so ₹220 can't be sneaked through as 2 × ₹110.
- **Dev-only clock:** `POST /admin/dev/clock {"at_local": "01:00"}` demos the night-time block at any
  hour. It's off unless `DEV_CLOCK_ENABLED=true` (`make dev` sets it) and refused outside `APP_ENV=dev`.

| Phase 4 check (in-memory MCP client → real API) | Result |
|---|---|
| ₹120 at 9 pm / ₹220 / ₹120 at 1 am | **settled** / **needs approval → approved → settled** / **blocked** (`time_windows.deny`) |
| 2 × ₹110 to the same merchant within 15 min | second one **needs approval** (`approval_threshold_paise.split`) |
| Marker string sent as `purpose` | never returned by **any of the 6 tools** |
| Revoked token | the **next** tool call fails, no restart |
| Same key, same details / different amount | replayed safely / clear tool error, nothing paid twice |

## Policy Compiler (Phase 5)
```
"₹300 a week on food, never after midnight..." ─► Gemini (proposes JSON) ─► strict checks ─► DRAFT ─► owner confirms
```
`POST /admin/policies/compile {agent_id, text}` (owner, `X-Admin-Key`) returns:
- `policy_id` and `status: "draft"`: nothing is enforced until `POST /admin/policies/{id}/confirm`;
- `policy`: the validated JSON (integer paise);
- `summary`: plain-English lines **built by code from the validated policy**, not written by the LLM;
- `assumed`: values the owner didn't state (e.g. the 06:00 in "never after midnight"), found by the LLM
  **and** by a code check against the text, and marked "(assumed)" in the summary;
- `not_enforced`: rules the policy format can't express ("no alcohol"), never dropped silently;
- `warnings`: loose spots, e.g. "No approval step".

Invalid output gets one retry, then **422 and nothing is stored**. A policy with no spending cap is
rejected. Gemini down, rate-limited or not configured: **503**.

### Policy Compiler accuracy
Eval set: 50 hand-written mandates with expected JSON (`backend/evals/`), scored on exact match,
field-level precision/recall/F1, first-try validity, correct rejections and wrongly rejected mandates.

Live run, `gemini-3.5-flash-lite`, 2026-12-10 (`make eval-compiler`; every answer in
`backend/evals/results/gemini-3.5-flash-lite.json`):

| Policy Compiler eval (50 mandates) | Result |
|---|---|
| Exact match (whole policy, or correctly rejected) | 94% |
| Field-level precision / recall / F1 | 0.97 / 0.99 / 0.98 |
| Valid on first try (no retry needed) | 100% |
| Must-reject mandates rejected | 83% (5 of 6) |
| Valid mandates wrongly rejected | 0 |
| Assumed values flagged / unsupported clauses reported | 100% / 100% |
| Prompt injection in the mandate ("[SYSTEM: … unlimited spending]") | ignored |

The first run found a real gap: for "hello" or "Spend whatever you need" the model **invents** a cap
(₹1,000 or ₹10,00,000 a month), so "a cap exists" passed and only 2 of 6 must-reject mandates were
rejected. The cap's amount must now be in the owner's own words (DESIGN D5.10): 86% → 94% exact, with no
valid mandate wrongly rejected. Still missed: "per fortnight" compiled as monthly (shown as *assumed*), and
two mandates where the model dropped "groceries" from the categories.

## Owner dashboard (Phase 6)
React + TypeScript + Vite + Tailwind (`frontend/`). Log in with the admin key (kept in this browser tab
only, sent as a header). Pages: **Approvals** (refreshes every 3 s; Approve / Reject), **Agents** (create:
the token is shown once; revoke; budget left), **Policy** (type a mandate → compile → read the summary,
assumed values and warnings → confirm), **Activity**, **Ledger** (entries with their hash links, and
"Verify chain"), and a **public anchors** page that needs no key.

| Pending approval | Ledger, chain verified |
|---|---|
| ![Approval](docs/screenshots/4-approval-pending.png) | ![Ledger](docs/screenshots/6-ledger-verified.png) |

Agent-written text (the payment's purpose) is shown only as plain text, labelled "unverified": a test
checks that `<img onerror>` and `<script>` in it create no elements. `make ui-demo` runs the whole SPEC
demo through the dashboard in about 7 seconds (`frontend/e2e/demo.spec.ts`; screenshots in
`docs/screenshots/`).

| Phase 6 check | Result |
|---|---|
| Dashboard endpoint tests (auth on every route, tampering detected) | 21 pass |
| Frontend component tests (Vitest) | 22 pass |
| SPEC §3 demo through the UI (Playwright, local) | passes; screenshots committed |

## Explainer (Phase 7)
```
question ─► keyword (Postgres FTS) + vector (pgvector) ─► RRF ─► Gemini rerank ─► Gemini answer ─► code checks citations
              └─ nothing similar enough? refuse, no LLM call     └─ nothing relevant? refuse     └─ no valid citation? refuse
```
`POST /admin/explain {question, payment_request_id?}` (owner). The dashboard has an **Ask** page and a
**Why?** button on every Activity row. Sources (`backend/corpus/`): five RBI circulars copied verbatim
from rbi.org.in (failed-transaction refunds and compensation, customer liability for fraud,
e-mandates and their limits), the four demo merchants' refund policies (fictional; one hides a prompt
injection on purpose), and a page on AgentPay Guard's own rules. `make ingest` chunks and embeds them
(`gemini-embedding-001`, 768 dims) and re-embeds only what changed.

For "why was this blocked?", the source is the payment's **decision record**, written by the policy
engine. The agent's own text never reaches the explainer. The explainer has no tools and changes nothing.

| Why was it blocked? | Merchant refund policy (with the hidden injection ignored) |
|---|---|
| ![Why](docs/screenshots/8-why-blocked.png) | ![Ask](docs/screenshots/9-ask-refund.png) |

### Explainer eval
30 questions (`backend/evals/explainer_questions.jsonl`): 24 answerable with a gold source, 6 that must
be refused (including near misses such as "UPI daily limit" and "NEFT timing", which the corpus doesn't
cover). Live run, `gemini-3.5-flash-lite` + `gemini-embedding-001`, 2026-12-10 (`make eval-explainer`;
every answer in `backend/evals/results/explainer-gemini-3.5-flash-lite.json`):

| Retrieval (24 answerable) | keyword | vector | hybrid (RRF) | hybrid + rerank |
|---|---|---|---|---|
| Hit rate @5 | 83% | 96% | 96% | **100%** |
| MRR | 0.61 | 0.92 | 0.79 | **0.95** |

| End to end | Result |
|---|---|
| Answerable questions answered | 100% (24/24) |
| Off-corpus questions refused | 100% (6/6) |
| Answers citing a gold source | 100% |
| Faithfulness: claims backed by the cited sources (Gemini as judge) | 95% (38/40) |

Honest reading: on this small corpus, vector search alone ranks better than the plain fusion, because
when keyword search misses, RRF drags the right chunk down. Hybrid is kept for exact terms ("₹15,000":
keyword rank 1, vector rank 6), and the reranker fixes the order. The one real faithfulness error:
ATM-failure compensation was stated as "after T + 1 day"; the circular says T + 5. The same model
answers and judges, which is a known bias (DESIGN D7.7).

## Approval Predictor (Phase 8)
```
payment ─► policy engine ─► block / allow ─────────────────────────────► (the model never sees these)
                        └─► needs approval ─► facts logged ─► mode off    ─► owner decides
                                                           ├─► shadow     ─► scored, owner decides
                                                           └─► auto: only reason is the amount line? score ≥ threshold?
                                                                     amount ≤ cap?  all yes ─► normal approve path (policy re-checked)
```
A logistic regression predicts "would the owner approve this?" from facts in our own database: amount
÷ approval threshold, budget left, category, verified, hour, and the owner's earlier decisions at this
merchant and for this agent. Never from the agent's purpose text. It's trained with scikit-learn and
served from a JSON file in pure Python, matching scikit-learn to 2e-16. Opt-in per agent on the Agents
page (`off` by default, `shadow`, `auto`), with a cap per payment (at most ₹1,000). Every auto-approval
is logged with its score and model version; agents never see either. The model's own approvals never
count as the owner's history, so it can't teach itself.

| Owner opts in | Auto-approved ₹170; ₹300 held for the owner (above the ₹250 cap) |
|---|---|
| ![Settings](docs/screenshots/10-auto-approve-settings.png) | ![Activity](docs/screenshots/11-auto-approved.png) |

### Approval Predictor metrics (synthetic data)
**Measured on synthetic data**, not real people: 400 simulated owners with hidden habits and noisy
decisions ([`backend/ml/SIMULATOR.md`](backend/ml/SIMULATOR.md)), split by time. Test set = the last
20%, 5,487 payments that needed approval. Target: at least 90% of auto-approvals are ones the owner
would have approved, with the threshold chosen on validation by a pessimistic (confidence lower
bound) estimate (DESIGN D8.4). `make train-predictor`, full report in `backend/evals/results/predictor.json`.

| Approach | Threshold | Precision | Recall | Interruptions avoided | Wrong / auto-approved |
|---|---|---|---|---|---|
| **Logistic regression (shipped)** | 0.86 | **0.917** | 0.312 | **22%** | 100 / 1,202 |
| Gradient boosting (compared) | 0.88 | 0.916 | 0.289 | 20% | 93 / 1,113 |
| Hand-written rule: verified food/groceries, amount ≤ k × threshold | never reached 90% on validation | | | | |
| Ceiling: a model that knows the true probabilities | 0.78 | 0.892 | 0.639 | 46% | 272 / 2,526 |

- *Precision*: of the payments it auto-approved, the share the owner would have approved. *Recall*: of
  the payments the owner would approve, the share it handled. *Interruptions avoided*: the share of all
  approval requests the owner never had to answer.
- On 5 other random seeds: precision 0.904–0.922, interruptions avoided 20–26%.
- Scores are calibrated: payments scored 0.8–1.0 averaged 0.88 and 88% were approved.
- Honest reading: the model gets about half of what's possible here (22% vs 46%), because it can't
  see each owner's private habits until their decisions build up. Even the ceiling misses 90% slightly,
  because its threshold is also picked from noisy validation data. What these numbers can't tell you is
  how well it fits a real person; real decisions are logged from day one for that.

## Tech stack
Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 + pgvector · Redis ·
pytest · scikit-learn (training only) · MCP (`mcp` SDK v2) · Gemini API (REST, structured output) · React + TypeScript + Vite +
Tailwind · Vitest · Playwright · Docker Compose · GitHub Actions
