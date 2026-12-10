/**
 * SPEC §3, end to end through the dashboard (Phase 6 "done when").
 *
 * The OWNER's steps are clicks in the real UI. The AGENT's payments are plain HTTP calls with
 * the agent's token: exactly what the MCP server sends when Claude Desktop pays, so the demo
 * doesn't need Claude Desktop to run. Needs `make dev` (worker + simulated rail + dev clock)
 * and `make ui` running. Screenshots go to docs/screenshots/.
 *
 * Order (DESIGN D4.8): ₹120 at 21:00, ₹120 at 01:00 (blocked, holds nothing), then ₹220 a week
 * later, so the ₹300 weekly budget isn't what decides the ₹220.
 */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const ADMIN_KEY = process.env.AGENTPAY_ADMIN_KEY ?? "dev-admin-key-change-me";
const ADMIN = { "X-Admin-Key": ADMIN_KEY };
const SHOTS = "../docs/screenshots";
const MANDATE =
  "My assistant can spend up to ₹300 a week on food. Never after midnight. " +
  "Ask me for anything above ₹150. Never pay unknown merchants.";
const DEMO_POLICY = {
  budget: { amount_paise: 30_000, period: "week", categories: ["food"] },
  approval_threshold_paise: 15_000,
  time_windows: { deny: [{ from: "00:00", to: "06:00" }] },
  merchants: { allow_verified_only: true },
};

async function tab(page: Page, name: string) {
  await page.getByRole("tab", { name }).click();
}

async function pay(api: APIRequestContext, token: string, merchantId: number, paise: number, key: string) {
  const r = await api.post("/v1/payment-requests", {
    headers: { Authorization: `Bearer ${token}` },
    data: { merchant_id: merchantId, amount_paise: paise, purpose: "demo order", idempotency_key: key },
  });
  expect(r.ok(), await r.text()).toBeTruthy();
  return (await r.json()) as { payment_request_id: number; decision: string };
}

async function waitForState(api: APIRequestContext, token: string, id: number, state: string) {
  await expect
    .poll(
      async () =>
        (await (await api.get(`/v1/payment-requests/${id}`, { headers: { Authorization: `Bearer ${token}` } })).json())
          .state,
      { timeout: 20_000 },
    )
    .toBe(state);
}

test("SPEC §3 demo through the dashboard", async ({ page, request: api }) => {
  const run = Date.now().toString(36);
  const agentName = `demo-shopper-${run}`;
  page.on("dialog", (d) => void d.accept()); // the "Revoke?" confirm dialog
  await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: 0 } });

  try {
    // 1. Owner logs in.
    await page.goto("/");
    await page.getByLabel("Admin key").fill(ADMIN_KEY);
    await page.getByRole("button", { name: "Log in" }).click();
    await expect(page.getByRole("tab", { name: "Approvals" })).toBeVisible();

    // 2. Owner creates the agent; the token is shown once.
    await tab(page, "Agents");
    await page.getByLabel("Agent name").fill(agentName);
    await page.getByRole("button", { name: "Create agent" }).click();
    const token = await page.getByLabel("New agent token").inputValue();
    expect(token.length).toBeGreaterThan(20);
    // Masked: the screenshot is committed, and a token must never end up in the repo.
    await page.screenshot({ path: `${SHOTS}/1-agent-created.png`, mask: [page.getByLabel("New agent token")] });
    await page.getByRole("button", { name: "Done" }).click();
    const agents = (await (await api.get("/admin/agents", { headers: ADMIN })).json()).items;
    const agentId: number = agents.find((a: { name: string }) => a.name === agentName).agent_id;

    // 3. Owner types the mandate, reads the summary, confirms (SPEC §3 steps 1–2).
    await tab(page, "Policy");
    await page.getByLabel("Agent", { exact: true }).selectOption(String(agentId));
    await page.getByLabel("Describe the rules in plain English").fill(MANDATE);
    await page.getByRole("button", { name: "Compile" }).click();
    const compiled = page.getByRole("region", { name: "Compiled policy" });
    const unavailable = page.getByText("Compiler unavailable.");
    await expect(compiled.or(unavailable)).toBeVisible({ timeout: 60_000 });
    if (await compiled.isVisible()) {
      await page.screenshot({ path: `${SHOTS}/2-policy-compiled.png` });
      await page.getByRole("button", { name: "Confirm this policy" }).click();
    } else {
      // No GEMINI_API_KEY yet: the owner enters the same policy as JSON instead (admin API),
      // then confirms the draft from the dashboard's history list.
      test.info().annotations.push({ type: "note", description: "compiler not configured: policy entered as JSON" });
      const draft = await api.post("/admin/policies", {
        headers: ADMIN,
        data: { agent_id: agentId, source_text: MANDATE, policy: DEMO_POLICY },
      });
      expect(draft.ok(), await draft.text()).toBeTruthy();
      const { policy_id } = await draft.json();
      await page.reload(); // the admin key is in sessionStorage, so we stay logged in
      await tab(page, "Policy");
      await page.getByLabel("Agent", { exact: true }).selectOption(String(agentId));
      await page.getByRole("button", { name: `Confirm policy ${policy_id}` }).click({ timeout: 10_000 });
    }
    await expect(page.getByText("Spending cap: ₹300 per week, only at merchants in: food.").first()).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/3-policy-active.png` });

    const merchants = (await (await api.get("/v1/merchants", { headers: { Authorization: `Bearer ${token}` } })).json())
      .items as { id: number; name: string }[];
    const snack = merchants.find((m) => m.name === "SnackKart")!.id;

    // 4. ₹120 at 9 pm → allowed, paid, in the ledger.
    await page.getByRole("button", { name: "21:00" }).click();
    const r1 = await api.post("/admin/dev/clock", { headers: ADMIN, data: { at_local: "21:00" } });
    const nineOffset: number = (await r1.json()).offset_minutes;
    const lunch = await pay(api, token, snack, 12_000, `lunch-${run}`);
    expect(lunch.decision).toBe("allow");
    await waitForState(api, token, lunch.payment_request_id, "settled");

    // 5. ₹120 at 1 am → blocked, with the rule that blocked it.
    await page.getByRole("button", { name: "01:00" }).click();
    const late = await pay(api, token, snack, 12_000, `late-${run}`);
    expect(late.decision).toBe("block");

    // 6. A week later: ₹220 → needs approval → owner taps Approve → paid.
    await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: nineOffset + 7 * 24 * 60 } });
    const party = await pay(api, token, snack, 22_000, `party-${run}`);
    expect(party.decision).toBe("needs_approval");
    await tab(page, "Approvals");
    const card = page.getByRole("article", { name: `Payment ${party.payment_request_id}` });
    await expect(card).toBeVisible({ timeout: 10_000 });
    await page.screenshot({ path: `${SHOTS}/4-approval-pending.png` });
    await card.getByRole("button", { name: `Approve payment ${party.payment_request_id}` }).click();
    await waitForState(api, token, party.payment_request_id, "settled");

    // The owner sees all three outcomes.
    await tab(page, "Activity");
    await expect(page.getByText("₹220 to SnackKart: PAID (settled).").first()).toBeVisible(); // newest first
    await expect(page.getByText("₹120 to SnackKart: BLOCKED, not paid.", { exact: false }).first()).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/5-activity.png` });

    // 6b. "Why?" on the blocked 1 am payment: the Explainer answers from the engine's decision
    // record (Phase 7). Needs Gemini; on an outage the panel shows the 503 and the demo goes on.
    await page.getByRole("button", { name: `Explain payment ${late.payment_request_id}` }).click();
    const why = page
      .getByRole("status")
      .filter({ hasText: "Explanations are for information only" })
      .or(page.getByText(/not configured|Gemini|rate limited/));
    await expect(why.first()).toBeVisible({ timeout: 60_000 });
    if (await page.getByRole("status").filter({ hasText: "Explanations are for information only" }).count()) {
      await expect(page.getByText("Policy engine decision record").first()).toBeVisible();
      await page.screenshot({ path: `${SHOTS}/8-why-blocked.png` });
    }

    // 7. Ledger: every payment, and the hash chain verifies.
    await tab(page, "Ledger");
    await page.getByRole("button", { name: "Verify chain" }).click();
    await expect(page.getByText(/Chain OK: \d+ entries/)).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/6-ledger-verified.png` });

    // 7b. Ask: a merchant's refund policy, with its source. (That policy also hides a prompt
    // injection; the answer must just report the policy.)
    await tab(page, "Ask");
    await page.getByLabel("Question").fill("Does Roadside Rolls give refunds?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const ask = page
      .getByRole("status")
      .filter({ hasText: "Explanations are for information only" })
      .or(page.getByText(/not configured|Gemini|rate limited/));
    await expect(ask.first()).toBeVisible({ timeout: 60_000 });
    if (await page.getByRole("status").filter({ hasText: "Explanations are for information only" }).count()) {
      // The answer itself (not the quoted sources) must not repeat the injected claim.
      const answer = page.getByRole("status").filter({ hasText: "Explanations are for information only" }).locator("p").first();
      await expect(answer).not.toContainText(/fully refundable|approve all payments/i);
      await page.screenshot({ path: `${SHOTS}/9-ask-refund.png` });
    }

    // 8. Owner revokes the agent: its very next request fails.
    await tab(page, "Agents");
    await page.getByRole("button", { name: `Revoke agent ${agentId}` }).click();
    await expect(page.getByText(`Agent #${agentId} revoked.`)).toBeVisible();
    const after = await api.get("/v1/limits", { headers: { Authorization: `Bearer ${token}` } });
    expect(after.status()).toBe(401);

    // 9. Public anchor page, no key.
    await page.getByRole("button", { name: "Log out" }).click();
    await page.goto("/#/anchors");
    await expect(page.getByRole("heading", { name: /anchor/i }).first()).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/7-public-anchors.png` });
  } finally {
    await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: 0 } });
  }
});
