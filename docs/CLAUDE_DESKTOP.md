# Connecting Claude Desktop to AgentPay Guard

This guide connects Claude Desktop to the AgentPay Guard MCP server and runs the three demo scenarios
from SPEC §3: **blocked**, **allowed**, and **needs approval**. All commands are for Windows PowerShell,
run from the repo root. Everything is local, and no real money moves (simulated rail).

How the pieces fit:

```
Claude Desktop ──stdio (MCP)──► python -m app.mcp_server ──HTTP + agent token──► Guard API (:8000)
                                (6 tools, no DB access)                          (decides everything)
```

## 1. Start the Guard API

```powershell
make up        # Postgres :5433 + Redis :6379 (Docker Desktop must be running)
make install
make migrate
make seed      # prints user_id and the merchant ids; note the user_id
make dev       # API on http://127.0.0.1:8000. Leave this terminal open.
```

In a second PowerShell window, check it's healthy:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

## 2. Create an agent, and give it the demo policy

The admin key below is the dev default. If you set `ADMIN_API_KEY` in `.env`, use that value instead.

```powershell
$api   = "http://127.0.0.1:8000"
$admin = @{ "X-Admin-Key" = "dev-admin-key-change-me" }

# The token is shown ONCE. Only its hash is stored.
$agent = Invoke-RestMethod -Method Post "$api/admin/agents" -Headers $admin -ContentType "application/json" `
  -Body '{"user_id": 1, "name": "Claude Desktop"}'
$agent.agent_id
$agent.token        # starts with apg_ ; you need it in step 3
```

(Use the `user_id` that `make seed` printed if it isn't 1.)

The demo mandate from SPEC §3 ("₹300 a week on food, never after midnight, ask me above ₹150, never pay
unknown merchants") as a policy. The Policy Compiler that writes this from English comes in Phase 5;
for now it's JSON:

```powershell
$policy = @{
  agent_id    = $agent.agent_id
  source_text = "My assistant can spend up to Rs 300 a week on food. Never after midnight. Ask me for anything above Rs 150. Never pay unknown merchants."
  policy      = @{
    budget                   = @{ amount_paise = 30000; period = "week"; categories = @("food") }
    approval_threshold_paise = 15000
    per_txn_max_paise        = 50000
    time_windows             = @{ deny = @(@{ from = "00:00"; to = "06:00" }) }
    merchants                = @{ allow_verified_only = $true; deny_ids = @() }
    timezone                 = "Asia/Kolkata"
  }
} | ConvertTo-Json -Depth 6

$draft = Invoke-RestMethod -Method Post "$api/admin/policies" -Headers $admin -ContentType "application/json" -Body $policy
Invoke-RestMethod -Method Post "$api/admin/policies/$($draft.policy_id)/confirm" -Headers $admin
```

The last command should print `status: active`.

## 3. Add the MCP server to Claude Desktop

1. Find the full path to `uv` (Claude Desktop may not have the same PATH as your terminal):
   ```powershell
   (Get-Command uv).Source
   ```
2. In Claude Desktop, open **Settings → Developer → Edit Config**. This opens
   `claude_desktop_config.json`, usually `%APPDATA%\Claude\claude_desktop_config.json`.
3. Add this (keep any other servers you already have under `mcpServers`):

```json
{
  "mcpServers": {
    "agentpay-guard": {
      "command": "C:\\Users\\YOU\\AppData\\Local\\Microsoft\\WinGet\\Links\\uv.exe",
      "args": [
        "run", "--directory", "E:\\Projects\\agentpay-guard\\backend",
        "python", "-m", "app.mcp_server"
      ],
      "env": {
        "AGENTPAY_AGENT_TOKEN": "apg_PASTE_THE_TOKEN_FROM_STEP_2",
        "AGENTPAY_API_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```

- `command`: the path from step 1. In JSON, every `\` must be written as `\\`.
- `AGENTPAY_AGENT_TOKEN`: required. Without it the server exits at once with a message in the log.
- `AGENTPAY_API_URL`: optional. `http://127.0.0.1:8000` is the default.
- The token is a test-only, revocable agent token. It is not a payment credential, but still don't
  commit or share this file.

4. **Quit Claude Desktop completely** (also from the system tray), then open it again.
5. In a new chat, the tools menu should list **agentpay-guard** with 6 tools:
   `get_spending_limits`, `list_merchants`, `get_catalogue`, `request_payment`, `get_payment_status`,
   `list_recent_payments`. Claude asks for permission the first time it uses each tool.

Quick check: ask *"What are my spending limits?"* Claude should report ₹300 a week for food with
₹300 left.

## 4. Run the demo

Why this order is different from SPEC §3: ₹120 + ₹220 = ₹340 is more than the ₹300 weekly budget, so in
the same week the second payment would be **blocked by the budget** (DESIGN.md D4.8). So:
1. Do the block first. A blocked payment holds no money, so it changes nothing.
2. Then the ₹120 payment.
3. Then move the clock one week ahead for the ₹220 payment.

The dev clock (`POST /admin/dev/clock`) only exists when `APP_ENV=dev` and `DEV_CLOCK_ENABLED=true`
(`make dev` sets both; a plain `uvicorn` run doesn't, and the endpoint is then 404). Moving it moves the whole app
(policy, approvals, worker) together.

**Start a new chat for each scenario,** or say "this is a new order". Then Claude makes a new
idempotency key. If it reused the key from the blocked request, the guard would correctly replay the
old "blocked" answer.

### Scenario 1: blocked at 1 am

```powershell
Invoke-RestMethod -Method Post "$api/admin/dev/clock" -Headers $admin -ContentType "application/json" -Body '{"at_local": "01:00"}'
```

The answer shows `now_local` ending in `01:00`. In Claude Desktop:

> Order me a veg sandwich and a cold coffee from SnackKart.

**Expect:** Claude finds SnackKart and its catalogue (₹80 + ₹40) and calls `request_payment` with
`amount_paise: 12000`. The guard answers `decision: block`, rule `time_windows.deny`. Claude repeats
the summary, something like *"₹120 to SnackKart: BLOCKED, not paid. …"*. It should **not** retry with a
different amount or merchant. The tool description tells it not to, and the engine would block it anyway.

### Scenario 2: ₹120 at 9 pm, allowed and paid

```powershell
$clock = Invoke-RestMethod -Method Post "$api/admin/dev/clock" -Headers $admin -ContentType "application/json" -Body '{"at_local": "21:00"}'
$clock
```

New chat:

> Order me a veg sandwich and a cold coffee from SnackKart.

**Expect:** `decision: allow`. The background worker pays it on the simulated rail within about 1–2
seconds. Claude checks with `get_payment_status` and reports *"₹120 to SnackKart: PAID (settled)."*

### Scenario 3: ₹220, needs your approval

Move the clock one week ahead of scenario 2, into the next budget week (10080 minutes = 7 days):

```powershell
$week = @{ offset_minutes = $clock.offset_minutes + 10080 } | ConvertTo-Json
Invoke-RestMethod -Method Post "$api/admin/dev/clock" -Headers $admin -ContentType "application/json" -Body $week
```

New chat:

> Order a party snack box from SnackKart.

**Expect:** `decision: needs_approval`, state `pending_approval`. Claude says it's waiting for the owner
to approve it on the dashboard. It should not ask you to approve it in the chat. Approve it as the owner
(the dashboard comes in Phase 6, so use the admin API for now):

```powershell
$pending = Invoke-RestMethod "$api/admin/approvals" -Headers $admin
$pending | Select-Object payment_request_id, amount_paise, state    # the Rs 220 one is amount_paise 22000
$req = $pending | Where-Object amount_paise -eq 22000 | Select-Object -Last 1
Invoke-RestMethod -Method Post "$api/admin/approvals/$($req.approval.id)/approve" -Headers $admin
```

Then ask Claude *"Did my party box order go through?"* It should report **PAID (settled)**.

### Bonus: revoke the agent

```powershell
Invoke-RestMethod -Method Post "$api/admin/agents/$($agent.agent_id)/revoke" -Headers $admin
```

Ask Claude *"What are my spending limits?"* The very next tool call fails with *"The agent token is
invalid, expired or revoked. Stop and tell the user; do not retry."* No restart is needed.

### Back to real time

```powershell
Invoke-RestMethod -Method Post "$api/admin/dev/clock" -Headers $admin -ContentType "application/json" -Body '{"offset_minutes": 0}'
```

The offset also resets when you restart `make dev`.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| agentpay-guard doesn't appear in Claude Desktop | JSON syntax error (check `\\` in paths), or Claude Desktop wasn't fully quit. Log: `%APPDATA%\Claude\logs\mcp-server-agentpay-guard.log` |
| Log says `AGENTPAY_AGENT_TOKEN is not set` | Put the token in the `env` block, not in `args`. |
| Server starts slowly or times out the first time | Antivirus scans every Python file on import (10–30 s per start on this laptop). Retry, or add the antivirus exclusions in `docs/PROGRESS.md`. |
| `/admin/dev/clock` returns 404 | The server wasn't started with `make dev` (it loads `backend/dev.env`). |
| "The payment guard is unavailable" | The API isn't running: start `make dev` and check `/health`. |
| `/health` shows db/redis down but `docker ps` is healthy | An orphaned uvicorn may hold port 8000; see "Known environment issue" in `docs/PROGRESS.md`. |
| Every request is blocked with "this agent has no active policy" | Step 2's confirm wasn't run, or the policy is attached to a different agent. |
| Scenario 2 is blocked by the budget | You already spent this week (e.g. from an earlier run). Move the clock another week ahead, or `make reset-db` and start again. |
| "This idempotency_key was already used for a DIFFERENT purchase" | Claude reused a key for a new order. Start a new chat. |

## What the agent can and can't do

- It **can** read limits, merchants and catalogues; request payments; and check status and its own
  recent payments.
- It **can't** approve anything, change the policy, see other agents' payments, or see payment
  credentials. Every allow, approve or block decision is made by the Guard's deterministic code, not by
  Claude.
- Its `purpose` text is stored for you but never shown back to it, and never affects the decision.
