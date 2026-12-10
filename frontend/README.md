# AgentPay Guard: owner dashboard (Phase 6)

React + TypeScript + Vite + Tailwind. Approvals, agents, policy (compile → confirm), activity, ledger
with chain verification, and a public anchors page (`#/anchors`, no key).

- Run: start the API (`make dev`, port 8000), then `npm install` and `npm run dev` here → http://localhost:5173
- The Vite dev server proxies `/admin`, `/v1`, `/public`, `/health` to `http://127.0.0.1:8000`, so the
  browser sees one origin: no CORS setup.
- Log in with the admin key (dev default: `dev-admin-key-change-me`). It is kept in **sessionStorage**
  (`agentpay.adminKey`, gone when the tab closes), sent as the `X-Admin-Key` header, never in a URL;
  a 401/403 drops it and returns to the login screen.
- Agent-written text (`purpose_untrusted`) is rendered as plain React text, never as HTML.
- `npm test` (Vitest), `npm run typecheck`, `npm run build`.
