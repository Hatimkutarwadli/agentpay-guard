# Progress — read this first in every new session

_Last updated: 2026-12-11_

## Current phase
**Phase 9 (Ship): DONE in code**, CI green (confirmed 2026-12-11). Needs Hatim: create the VM and run
`deploy/deploy.sh`, set up the anchors repo, record the voice-over, make the repo public (see below).
**Phase 8 (Approval Predictor): DONE** (2026-12-10; committed). CI result to be confirmed by Hatim.
**Phase 7 (RAG Explainer): DONE**, CI green (confirmed 2026-12-10).
**Phase 5 (Policy Compiler): DONE** (live eval run 2026-12-10: 94% exact, must-reject 5/6; fix D5.10).
**Phase 6 (Dashboard): DONE**, CI green (confirmed 2026-12-10). The demo now compiles the mandate live.
**Phase 4 (MCP server + demo store): DONE in code**, CI green. One item needs Hatim: run the 3 demo
scenarios from **Claude Desktop** using `docs/CLAUDE_DESKTOP.md`.
**Next:** all 9 phases are built. Remaining work is Hatim's manual steps under "Waiting on Hatim".

Repo: https://github.com/Hatimkutarwadli/agentpay-guard (private, remote `origin`, branch `main`).
Phases 0–2 done, CI green (Phase 2 confirmed by Hatim 2026-12-07).

## Decisions made
1. **Tooling:** uv + GNU make (winget, in `%LOCALAPPDATA%\Microsoft\WinGet\Links`).
2. **Spec fixes:** all 14 review findings folded into SPEC.md (DESIGN.md S1–S6).
3. **GitHub:** private repo, made public before applying.
4. **Branch:** `main`.
5. Postgres host port **5433** (a local Windows Postgres holds 5432).
6. Phase 1 design: DESIGN.md D1.1–D1.12.
7. Phase 2 scope (Hatim, 2026-12-07): (A) payment_requests + decide-and-hold moved into Phase 2;
   (B) pending requests hold money; (C) owner endpoints use `ADMIN_API_KEY`; (D) over budget = block.
   Design: DESIGN.md D2.1–D2.12.
8. Phase 3 (Hatim, 2026-12-07): (A) job queue = the payment_requests table (SKIP LOCKED), not Redis;
   (B) Razorpay adapter tested against a mocked server only (RazorpayX Payouts); (C) keep state names,
   add settled/failed. Design: DESIGN.md D3.1–D3.11 (D3.10 revocation at execution, D3.11 code-review fixes).
9. Phase 4 (Hatim, 2026-12-10, "Go"): (A) mcp SDK v2 `MCPServer`; (B) split-payment rule (same merchant,
   15 min, added together for the approval threshold); (C) dev-only movable clock; (D) six tools.
   Design: DESIGN.md D4.1–D4.9 (D4.9 review fixes).

## Phase 2 acceptance status (all checked by running)
- [x] 30+ policy test cases pass: `test_policy_engine.py` has 44 tests (36 table-driven rule cases,
      plus determinism, reasons citing numbers, naive-time rejection, rupee formatting).
- [x] Revoked tokens fail immediately: `test_revoked_token_fails_on_the_very_next_request`, and on the
      real dev server (revoke → next `/v1/limits` is 401).
- [x] Expired approvals can't be executed: `test_expired_approval_cannot_be_executed` (and the hold is
      released), plus approving after the 15 min expiry fails.
- [x] Extra checks: 20 parallel ₹100 vs ₹300 budget → exactly 3 allowed (`test_budget_race.py`; fails
      with the per-agent lock removed); prompt-injection purposes give identical decisions; Redis down → 503.
- [x] Full suite: **214 passed** in the Linux container (2026-12-07). `make lint` clean.
      Not re-run on Windows this phase (slow because of antivirus; CI runs Linux).

## What exists after Phase 2 (where to look)
- `app/agents/`: tokens (hashed, scoped, expiring, revocable) and authentication.
- `app/policy/`: `model.py` (strict Pydantic policy), `periods.py`, `engine.py` (pure `evaluate()`), `service.py` (draft → confirm → active).
- `app/payments/`: `models.py` (payment_requests, approvals), `service.py` (`submit`, `approve`, `reject`,
  `expire_due`, `begin_execution`, `remaining_budget`).
- `app/api/`: `agent_routes.py` (`/v1/...`, bearer token), `admin_routes.py` (`/admin/...`, `X-Admin-Key`), `deps.py`.
- `app/ratelimit.py`, `app/merchants.py` (demo merchants), `app/seed.py`.
- Migration `0003_agents_policies_approvals.py`.

## What Phase 3 added
- `app/rails/`: `base.py` (Rail interface, statuses, errors), `simulated.py` (SimulatedRail + verifier),
  `razorpay.py` (RazorpayX Payouts, test keys only), `__init__.py` (build from settings; only the active
  rail gets a webhook verifier).
- `app/payments/execution.py` (state machine, `apply_rail_status`, `record_webhook`),
  `app/payments/executor.py` (worker: claim/execute, reconcile, loop), `app/api/webhook_routes.py`.
- Migration `0004_execution.py` (payment_attempts, webhook_events, settled/failed states).

## Phase 3 acceptance status (all checked by running)
- [x] Duplicate webhooks don't double-settle: `test_10_parallel_copies_of_the_same_webhook_settle_once`
      (1 applied, 9 duplicates, exactly 1 settle entry), `test_same_outcome_under_a_new_event_id_is_no_change`.
- [x] Out-of-order webhooks don't double-settle: `test_every_delivery_order_ends_settled_once` (all 6 orders)
      and `test_failed_payment_in_any_order_releases_once`.
- [x] A failed payment releases its hold: `test_failed_payment_releases_the_hold` (wallet back to ₹1,000,
      spend ₹0, budget used back to 0).
- [x] Real dev server with the worker on: ₹120 settled and a declined ₹50.13 failed in ~1.4 s, no manual
      steps; dev chain verifies.
- [x] Full suite in the Linux container: **273 passed** (2026-12-10); Phase 3 tests 3 runs in a row green. `make lint` clean.

## How Phase 3 was built (parallel sessions, 2026-12-10)
Hatim asked for 2–3 sessions at once. Rules used so nothing broke: each session owned different files
(docs session: DESIGN/INTERVIEW_PREP/README; review session: read-only; main session: code + SPEC/CLAUDE/
PROGRESS), and only the main session ran tests (the test DB is wiped between tests, so two runs at once
would corrupt each other). The review found 8 issues, all checked and fixed with tests (DESIGN D3.11).

## What Phase 4 added
- `app/mcp_server/` (`server.py`: 6 tools on `MCPServer`; `__main__.py`: `python -m app.mcp_server`,
  stdio, token from `AGENTPAY_AGENT_TOKEN`, API from `AGENTPAY_API_URL`). A thin HTTP client of the API.
- New agent endpoints: `GET /v1/payment-requests?limit=`, `GET /v1/merchants`,
  `GET /v1/merchants/{id}/catalogue`; every payment response has `merchant_name`, `summary`,
  `execution.failure_code`; never `purpose` or raw rail text.
- `app/policy/engine.py`: split rule (`SPLIT_WINDOW`, rule `approval_threshold_paise.split`).
- `app/devclock.py` + `POST /admin/dev/clock` (only with `APP_ENV=dev` and `DEV_CLOCK_ENABLED=true`;
  `make dev` sets the latter via `backend/dev.env`).
- `app/merchants.py`: catalogues, `SAFE_NAME` checked at seeding and on every read.
- `docs/CLAUDE_DESKTOP.md`: step-by-step Claude Desktop setup + the 3 scenarios.
- No migration (dev DB stays at 0004).

## Phase 4 acceptance status
- [x] MCP server exposing the tools: 6 tools listed by a real stdio client (`python -m app.mcp_server`
      launched as a subprocess, the way Claude Desktop launches it) against the real dev server:
      ₹120 → allow → settled in under 10 s; ₹99,999 → blocked with a reason; injected purpose never echoed.
- [x] The 3 scenarios via the in-memory MCP client: `test_demo_allow_then_settled`,
      `test_demo_needs_approval_then_owner_approves`, `test_demo_blocked_at_1am_with_the_reason`.
- [x] SnackKart catalogue: `get_catalogue` (smoke + `test_merchants_and_catalogue`).
- [x] Claude Desktop config snippet: `docs/CLAUDE_DESKTOP.md`.
- [ ] **End to end from Claude Desktop: Hatim to run** (`docs/CLAUDE_DESKTOP.md`).
- [x] Full suite in the Linux container: **337 passed** (2026-12-10). `ruff check` + `ruff format` clean.
      Dev chain verifies (19 entries).

## Open question for Hatim (Phase 4)
- **Demo numbers (DESIGN D4.8):** ₹120 + ₹220 = ₹340 is over the ₹300 weekly demo budget, so the three
  SPEC §3 scenarios only work in the order the guide uses (block → ₹120 → ₹220 a week later via the dev
  clock). Keep that, or raise the demo budget (e.g. ₹500/week) in SPEC §3?

## Phase 5 plan (accepted 2026-12-10)
`POST /admin/policies/compile {agent_id, text}` → Gemini proposes JSON → `Policy.parse` (strict) →
stored as a DRAFT only if valid → owner confirms with the existing `/confirm`. Invalid → 422, nothing stored.
Open decisions for Hatim:
- (A) The plain-English summary is built by deterministic code from the validated policy, not by the LLM.
- (B) "Assumed" values: the LLM lists them, AND a code check marks any amount/time not found in the
  user's text as assumed (don't trust the LLM to self-report).
- (C) Call Gemini's REST API with httpx (already a dependency), not the google-genai SDK.
- (D) Invalid output: one retry with the validation error, then reject.
- (E) Clauses the schema can't express ("no alcohol") are returned as "NOT enforced" in the summary;
  merchant names → `deny_ids` using our merchant list, passed as quoted data.
- (F) Eval: 50 hand-written mandates in `backend/evals/`, `make eval-compiler` against the real API;
  exact match + field-level score + valid-output rate in the README. Hatim spot-checks ~10.
Needs: `GEMINI_API_KEY` in `.env` (AI Studio, free tier). Model name in config, verified live.

## What Phase 5 added (so far)
- `app/compiler/`: `llm.py` (GeminiLLM over REST, `LLMUnavailable`), `prompt.py` (system prompt,
  `OUTPUT_SCHEMA` mirroring Policy), `grounding.py` (code check for assumed values), `summary.py`
  (deterministic summary + warnings), `service.py` (`compile_mandate`: check, one retry, reject;
  must have a spending cap), `scoring.py` (eval metrics), `eval_run.py` (`make eval-compiler`).
- `POST /admin/policies/compile {agent_id, text}` → 201 draft | 422 rejected (nothing stored) |
  503 no key / Gemini down | 404 unknown agent (checked before calling the LLM).
- `backend/evals/`: 50 mandates + merchants + README (written by a separate session).
  Hatim to spot-check m01, m03, m05, m09, m12, m33, m34, m39, m45, m49.
- Settings: `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-3.5-flash-lite`, NOT yet verified
  against the live API), `GEMINI_BASE_URL`, `GEMINI_TIMEOUT_S`. Tests force `gemini_api_key=None`.
- No migration (policies.source_text already existed).

## Phase 5 acceptance status
- [x] Invalid output is rejected, never applied: `test_invalid_output_is_rejected_and_nothing_is_stored`,
      13 cases in `test_bad_answers_are_rejected_with_a_reason`, `test_two_bad_answers_are_rejected...`.
- [x] Compiled policy is a draft until confirmed: `test_compiled_policy_is_a_draft_until_the_owner_confirms`.
- [x] A dropped rule is pointed out before confirming (review fix, D5.9).
- [x] Full suite in the Linux container: **421 passed** (2026-12-10). Lint clean.
- [ ] Eval accuracy (exact + field-level) in the README: needs the API key and `make eval-compiler`.
      Before the eval, make ONE live call to check the model name and that Gemini accepts
      OUTPUT_SCHEMA (additionalProperties/pattern/minimum); if it returns 400, simplify the schema.

## Phase 6 plan (accepted 2026-12-10, "go")
Open decisions for Hatim:
- (A) Auth: the owner types the admin key into the dashboard; kept in sessionStorage (gone when the
  tab closes). Real owner login is out of scope (written down as a known limit).
- (B) Vite dev server proxies /admin, /v1, /public to :8000: same origin, so no CORS setup.
- (C) React + TypeScript + Vite + Tailwind; plain fetch + a small polling hook; no state library, no UI kit.
- (D) New backend read endpoints: GET /admin/agents, /admin/agents/{id}/limits, /admin/policies?agent_id=
  (active + drafts, summary built by the Phase 5 code), /admin/payment-requests, /admin/ledger
  (paged entries + postings), /admin/ledger/verify (chain status + time taken); public GET /public/anchors.
- (E) Pages: Approvals (polls every 3 s), Agents (create → token shown once, revoke, remaining budget),
  Policy (type mandate → compile → summary/assumed/warnings → confirm), Activity + Ledger (chain badge),
  public Anchors page (no key).
- (F) Tests: pytest for new endpoints; Vitest + Testing Library for components (untrusted text shown as
  text, never as HTML); a Playwright script that runs the SPEC §3 demo through the UI (local only, not CI);
  CI gets a frontend job (typecheck, tests, build).

## What Phase 6 added
- `backend/app/api/dashboard_routes.py`: /admin/users, /admin/agents, /admin/agents/{id}/limits,
  /admin/policies, /admin/payment-requests, /admin/ledger, POST /admin/ledger/verify, /admin/clock,
  public /public/anchors. `app/seed.py --top-up` (`make top-up`, dev only).
- `frontend/`: React + TS + Vite + Tailwind dashboard (Approvals, Agents, Policy, Activity, Ledger,
  public Anchors), Vitest tests, `e2e/demo.spec.ts` (Playwright, local only), screenshots in
  `docs/screenshots/`. CI: new `frontend` job (npm ci, typecheck, test, build) on Node 24.
- Design: DESIGN.md D6.1–D6.8 (D6.7 review fixes).

## Phase 6 acceptance status (all checked by running)
- [x] Full SPEC §3 demo through the UI: `make ui-demo` passed 3 runs (≈7 s each), screenshots committed
      (agent token masked). Without a Gemini key the policy is entered as JSON and confirmed in the UI.
- [x] Backend: **444 passed** in the Linux container (21 new dashboard tests). Lint clean.
- [x] Frontend: 22 Vitest tests, typecheck and build pass.
- How to run the dashboard: `make dev` (terminal 1), `make ui` (terminal 2), open http://127.0.0.1:5173,
  admin key `dev-admin-key-change-me`. Each demo run spends ₹340 of the dev wallet: `make top-up`.

## Phase 7 plan (accepted 2026-12-10, "Go ahead")
Live checks done first: the key works; `gemini-3.5-flash-lite` and `gemini-embedding-001` both exist.
- **(A) Corpus:** about 10–15 short, verbatim excerpts from official RBI/NPCI public pages (failed-txn
  TAT/refund timelines, e-mandate/recurring rules, UPI dispute flow, RBI Ombudsman). Each excerpt
  carries its URL, issuer, title and date. Also refund policies for the seeded demo merchants (they're
  fictional, so we write them; one contains a prompt-injection line on purpose) and a short doc on
  how AgentPay Guard's own rules work. Stored as Markdown in `backend/corpus/`.
- **(B) Chunking:** split on headings/paragraphs, ~300–500 tokens with a small overlap. Metadata on each
  chunk: source type (regulation / merchant_policy / product), issuer, title, URL, section, date, merchant id.
- **(C) Search:** new `doc_chunks` table. Keyword search uses Postgres full-text search (`tsvector` + GIN
  index); vector search uses pgvector (768-dim `gemini-embedding-001`, HNSW index). The two result lists
  are merged with Reciprocal Rank Fusion. `make ingest` is idempotent: it only re-embeds chunks whose
  content hash changed.
- **(D) Rerank:** Gemini scores the top ~20 merged chunks. The chunk text goes in only as quoted data, and
  code validates the output (known ids only). No local cross-encoder, because that would pull in torch.
- **(E) Answer + refusal:** a deterministic gate runs first: no chunk above the relevance threshold →
  refuse without calling the LLM. Gemini returns JSON `{answerable, answer, citations[]}`. Code checks
  every citation is a retrieved chunk id, and refuses if there are none. For "why was this blocked?",
  the payment's own `decision_reasons` (written by the deterministic engine) is a trusted source. The
  agent's purpose text is not. The explainer has no tools and changes nothing.
- **(F) Surface + eval:** `POST /admin/explain {question, payment_request_id?}` plus an "Ask / Why?" panel
  in the dashboard. A 30-question eval (`make eval-explainer`) with gold source chunks, including
  ~6 questions that must be refused. Metrics: hit rate@5 and MRR for keyword vs vector vs hybrid vs
  hybrid+rerank, faithfulness (citations valid + Gemini judge, with its caveat), refusal accuracy. CI
  tests use a fake embedder and a fake LLM.

## What Phase 7 added
- Phase 5 fix first (D5.10): the spending cap's amount must be in the owner's words. Live eval:
  86% → 94% exact, must-reject 2/6 → 5/6, still 0 wrongly rejected.
- `backend/corpus/`: 5 verbatim RBI circulars (fetched from rbi.org.in; NPCI pages couldn't be fetched),
  4 fictional merchant refund policies (Roadside Rolls hides an injection on purpose), 1 product doc.
- `app/explainer/`: `corpus.py` (structure-aware chunking, 68 chunks), `embed.py` (Gemini + fake;
  vectors normalised), `ingest.py` (`make ingest`, idempotent by content hash), `search.py` (FTS +
  pgvector + RRF), `service.py` (rerank, 3 refusal gates, citation checks, decision record),
  `eval_run.py` (`make eval-explainer`, `--only` merges, `--rejudge`, `--report-only --threshold`).
- Migration 0005 (`doc_chunks`: tsvector GIN + vector(768) HNSW). `POST /admin/explain`.
- Dashboard: Ask page, "Why?" on Activity rows. e2e demo now also explains the 1 am block and asks
  about Roadside Rolls (screenshots 8 and 9). DESIGN D7.1–D7.7, INTERVIEW_PREP Phase 7.

## Phase 7 acceptance status (all checked by running)
- [x] 30-question eval reports retrieval hit rate and faithfulness: hit @5 keyword 83% / vector 96% /
      hybrid 96% / hybrid+rerank 100%; MRR 0.61 / 0.92 / 0.79 / 0.95; faithfulness 95% (38/40 claims).
- [x] Refuses when no source supports an answer: 6/6 off-corpus questions refused (3 by the similarity
      gate with no LLM call, 3 by the rerank gate); gate tests in `tests/test_explainer.py`.
- [x] Answers cite sources: 24/24 answerable answered, each citing a gold chunk.
- [x] Backend 484 tests pass (Linux container), lint clean; frontend 26 tests, typecheck, build;
      `make ui-demo` passes against the live stack (≈19 s with Gemini calls).
- Eval answers to read: `backend/evals/results/explainer-gemini-3.5-flash-lite.json`.

## Phase 8 plan (accepted 2026-12-10, "go"; one change during the build)
(A) logistic regression trained with scikit-learn, served in pure Python from a committed JSON file;
(B) synthetic owners from a documented simulator, split by time, facts logged for real data later;
(C) features from our DB only (never purpose text), only the owner's own past decisions count;
(D) per agent off / shadow / auto, four code checks, normal approve path; (E) threshold chosen on
validation; (F) endpoints + dashboard + tests. **Changed:** precision target 95% → 90% with a
confidence-lower-bound threshold, after measuring (DESIGN D8.4). Hatim should confirm he's happy
with that trade-off.

## What Phase 8 added
- `app/predictor/`: `features.py` (Facts + featurize, shared by training and serving), `model.py`
  (LinearModel: pure-Python scoring, contributions, strict file loading), `simulator.py` (documented in
  `backend/ml/SIMULATOR.md`), `train.py` (`make train-predictor`), `service.py` (`after_submit`: the one
  place a model may approve), `models.py` (AutoApproveSetting), `model_v1.json` (committed).
- Migration 0006: `auto_approve_settings` (CHECKs on mode/threshold/cap), `approvals.model_version`,
  `approvals.model_facts`, CHECK on `decided_by`. `payments.approve()` takes `decided_by` + `note`.
- `GET/PUT /admin/agents/{id}/auto-approve`; owner payment views show decided_by / score / note;
  agent responses never do. Config: `PREDICTOR_MODEL_FILE`, `PREDICTOR_MAX_CAP_PAISE` (₹1,000).
- Dashboard: auto-approve card on Agents; model note on Activity and Approvals. `e2e/auto-approve.spec.ts`
  (screenshots 10, 11). scikit-learn added to the dev dependency group only.

## Phase 8 acceptance status (all checked by running)
- [x] Opt-in: off by default (`test_off_by_default_but_facts_are_logged`), turning on needs explicit
      limits, off works on the next payment (`test_turning_it_off_works_on_the_next_payment`, live, e2e).
- [x] Capped: `test_cap_holds_even_with_a_perfect_score`; cap ≤ ₹1,000 and threshold ≥ 0.86 enforced by the API
      and by DB CHECKs; live: ₹300 held for the owner above the ₹250 cap.
- [x] Logged: score, model version, facts and note on the approval row; `decided_by='model'`.
- [x] Precision/recall in the README (synthetic, labelled): precision 0.917, recall 0.312, 22% of
      interruptions avoided at threshold 0.86; other seeds 0.904–0.922.
- [x] Never touches block/allow (`test_never_sees_blocked_or_allowed_payments`), never the split rule.
- [x] Backend **525 passed** (Linux container), lint clean; mutation checks: removing the cap check or
      counting model approvals as history each fails its test. Frontend 31 Vitest tests, typecheck, build;
      `make ui-demo` (both specs) passes live.

## Phase 9 plan (accepted 2026-12-11: "go, keep key private, rename Chai Point, 90% is fine")
(A) prod Dockerfiles + Caddy + `docker-compose.prod.yml`; (B) `docs/DEPLOY.md` + `deploy/deploy.sh` for
an Oracle Always Free VM, sslip.io hostname, anchors pushed to a public repo by cron; (C) decision
latency benchmark; (D) README rewritten for a recruiter (diagram, metrics); (E) threat model with test
names; (F) demo video recorded by Playwright + narration script. Also: CI builds the images; git
history scanned for secrets. Design: DESIGN.md D9.1–D9.9.

## What Phase 9 added
- `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/Caddyfile`, `docker-compose.prod.yml`,
  `.env.prod.example` (the real `.env.prod` is gitignored), `make prod-up / prod-seed / prod-logs / prod-down`.
- `deploy/deploy.sh` (first-time VM setup), `deploy/anchor-publish.sh` (daily cron), `docs/DEPLOY.md`.
- `backend/scripts/bench_decisions.py` (decision latency; run in the Linux container, wipes the TEST DB).
- `frontend/e2e-video/demo-video.spec.ts` + `playwright.video.config.ts` (`make demo-video`),
  `docs/DEMO_SCRIPT.md` (how to record + narration). Video output `docs/demo/*.webm` is gitignored.
- README rewritten (pitch, metrics table, Mermaid diagram, threat model); CI `images` job.
- "Chai Point" → "Chai Corner" (seed renames the old row in place); predictor check order split → cap → score.
- Demo database `agentpay_demo` (in the dev Postgres) is used only for recording the video.

## Phase 9 acceptance status (all checked by running, on the laptop)
- [x] Deploy: `make prod-up` on the laptop: 4 containers healthy; only Caddy publishes ports; CSP and
      other headers present; `/admin` without key → 401; dev clock off (404); API runs as `app`.
      `auto-approve.spec.ts` passes against it (`E2E_BASE_URL=http://127.0.0.1`); ingest + explainer
      answer with a citation; anchor + `verify` OK. **Not yet on a real VM** (needs Hatim's cloud account).
- [x] README with architecture diagram (Mermaid), measured metrics, threat model with test names.
- [x] Demo video: recorded (79 s, all 8 scenes checked frame by frame). **Voice-over + upload: Hatim.**
- [x] Decision latency: engine p50 ~5 µs / p95 ~11 µs; full request p50 28–64 ms / p95 102–172 ms.
- [x] Git history scanned for secrets: only placeholders and a fake `rzp_live_abc123` test value.
- [x] Tests: backend **526 passed** (Linux container), lint clean; frontend 31 Vitest tests, typecheck;
      `make ui-demo` (both specs) passes on the dev stack.

## Notes for Phase 5 (Policy Compiler)
- The compiler must produce the same `Policy` model the engine already uses (`app/policy/model.py`), as a
  DRAFT that the owner confirms (`/admin/policies` → `/confirm`). The LLM never activates a policy.
- The split rule needs no new policy field: it uses `approval_threshold_paise`.
- Gemini model names go in config (`app/config.py`), not code.

## Parallel sessions (how Phases 3–4 were built)
Main session: code, SPEC, CLAUDE.md, PROGRESS. Docs session: DESIGN, INTERVIEW_PREP, README, guides.
Reviewer session: read-only. An MCP session owned `app/mcp_server/` and its test only.
Two sessions never run tests on the same DB: the second uses `agentpay_test2` + Redis DB 2
(created by `infra/postgres-init/01-create-test-db.sql`; on an existing volume run
`docker exec <postgres> psql -U agentpay -c "CREATE DATABASE agentpay_test2 OWNER agentpay;"`).
Point it there with `-e TEST_DATABASE_URL=...agentpay_test2 -e TEST_REDIS_URL=redis://redis:6379/2`.

## Known environment issue (Hatim's laptop)
Windows Defender and Malwarebytes scan every Python file on import (10–30 s per `uv run`). Fix (Hatim,
needs admin): exclude `E:\Projects\agentpay-guard\backend\.venv` and `%LOCALAPPDATA%\uv`.
The Windows console can't print ₹ (cp1252): CLI output uses "Rs".
After the laptop sleeps, Docker Desktop's IPv6 (`::1`) port forwarding can break: dev URLs now use
`127.0.0.1` (2026-12-10). If `/health` says db/redis "down" but `docker ps` is healthy, also check for
**orphaned uvicorn processes** still holding port 8000 (killing only the reloader leaves its child alive):
`Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ? CommandLine -match 'spawn_main'`.

Fast test loop in Linux (used during development):
```
MSYS_NO_PATHCONV=1 docker run --rm --network agentpay-guard_default -v "E:/Projects/agentpay-guard:/repo" -w /repo/backend \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_LINK_MODE=copy -e HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hyp \
  -e TEST_DATABASE_URL=postgresql+asyncpg://agentpay:agentpay@postgres:5432/agentpay_test \
  -e TEST_REDIS_URL=redis://redis:6379/1 ghcr.io/astral-sh/uv:python3.12-bookworm-slim \
  sh -c "uv sync --locked -q && uv run pytest -q -p no:cacheprovider"
```

## Waiting on Hatim
- Commit history was rewritten on 2026-12-07 to remove Claude co-author trailers (force-pushed).
  Any other clone must `git fetch && git reset --hard origin/main`.
- Run the Claude Desktop demo (`docs/CLAUDE_DESKTOP.md`) and answer the demo-numbers question above.
- Optional: run `make train-predictor` yourself and compare with the README numbers (same seed → same data; ~40 s).
- Spot-check the 10 Phase 5 eval answers listed above (`backend/evals/mandates.jsonl`), and read the
  24 Explainer answers (`backend/evals/results/explainer-gemini-3.5-flash-lite.json`).
- **Phase 9 manual steps, in order** (CI green for `ae56c61`, confirmed by Hatim 2026-12-11):
  1. Make the GitHub repo public (history scanned 2026-12-11: no secrets). Do this first: the VM
     clones over HTTPS without a login.
  2. Create the Oracle Always Free VM and follow `docs/DEPLOY.md` (`deploy/deploy.sh` does the rest).
  3. Create the public anchors repo + deploy key, then install the cron line (`docs/DEPLOY.md`).
  4. Add the voice-over to `docs/demo/agentpay-guard-demo.webm` (`docs/DEMO_SCRIPT.md`), upload as
     Unlisted, put the link at the top of README.md (replace "_link added after recording_").
- Optional: run `make train-predictor` yourself and compare with the README numbers (same seed → same data; ~40 s).
- Spot-check the 10 Phase 5 eval answers listed above (`backend/evals/mandates.jsonl`), and read the
  24 Explainer answers (`backend/evals/results/explainer-gemini-3.5-flash-lite.json`).
- **Phase 9 manual steps, in order:**
  1. Confirm CI is green for the Phase 9 commit (new `images` job builds both Docker images).
  2. Create the Oracle Always Free VM and follow `docs/DEPLOY.md` (`deploy/deploy.sh` does the rest).
  3. Create the public anchors repo + deploy key, then install the cron line (`docs/DEPLOY.md`).
  4. Add the voice-over to `docs/demo/agentpay-guard-demo.webm` (`docs/DEMO_SCRIPT.md`), upload as
     Unlisted, put the link at the top of README.md (replace "_link added after recording_").
  5. Make the GitHub repo public (history scanned 2026-12-11: no secrets).
- Optional: antivirus exclusions; `winget install GitHub.cli` + `gh auth login` so Claude can watch CI.

## How to run
```
make up        # Postgres :5433 + Redis :6379 (Docker Desktop must be running)
make install   # uv sync
make migrate   # dev DB → 0006
make seed      # demo user + merchants + ₹1,000 (prints user_id and merchant ids)
make test
make dev       # http://127.0.0.1:8000/docs  (admin key: dev-admin-key-change-me; dev clock on)
cd backend && uv run python -m app.mcp_server   # MCP over stdio (needs AGENTPAY_AGENT_TOKEN); see docs/CLAUDE_DESKTOP.md
make verify-chain
make ingest    # Explainer corpus → doc_chunks (needs GEMINI_API_KEY)
make eval-compiler / make eval-explainer   # live evals (slow on the free tier: Gemini 503s are retried)
make train-predictor   # Approval Predictor: simulate + train + measure (~40 s, no API key needed)
make ui-demo   # needs make dev + make ui; run make top-up first (each run spends ~Rs 1,050)
make prod-up / prod-seed / prod-logs / prod-down   # production stack locally (needs .env.prod)
make demo-video   # re-record the demo video: see docs/DEMO_SCRIPT.md (uses the agentpay_demo DB)
# latency benchmark: in the Linux container command above, replace the pytest part with
#   uv run python scripts/bench_decisions.py
```
