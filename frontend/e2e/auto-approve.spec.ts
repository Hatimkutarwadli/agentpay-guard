/**
 * Phase 8 through the dashboard: the owner opts an agent into auto-approve, and a routine
 * payment that needs approval is approved by the model, with the score shown to the owner.
 *
 * Owner steps are clicks; the agent's payments are plain HTTP with its token (as in
 * demo.spec.ts). The policy has no night-time window, so this runs at any hour. Needs
 * `make dev` and `make ui` (or the production stack: E2E_BASE_URL=http://127.0.0.1 and
 * AGENTPAY_ADMIN_KEY from .env.prod). Screenshots 10 and 11 go to docs/screenshots/.
 */
import { expect, test, type APIRequestContext } from "@playwright/test";

const ADMIN_KEY = process.env.AGENTPAY_ADMIN_KEY ?? "dev-admin-key-change-me";
const ADMIN = { "X-Admin-Key": ADMIN_KEY };
const SHOTS = "../docs/screenshots";
const POLICY = {
  budget: { amount_paise: 300_000, period: "week", categories: ["food"] },
  approval_threshold_paise: 15_000,
  merchants: { allow_verified_only: true },
};

async function pay(api: APIRequestContext, token: string, merchantId: number, paise: number) {
  const r = await api.post("/v1/payment-requests", {
    headers: { Authorization: `Bearer ${token}` },
    data: { merchant_id: merchantId, amount_paise: paise, purpose: "office snacks", idempotency_key: crypto.randomUUID() },
  });
  expect(r.ok(), await r.text()).toBeTruthy();
  return (await r.json()) as { payment_request_id: number; state: string; approval: { id: number } | null };
}

test("owner turns on auto-approve; a routine payment is approved by the model", async ({ page, request: api }) => {
  page.on("dialog", (d) => void d.accept()); // the "Let the model approve...?" confirmation
  await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: 0 } });

  const users = await (await api.get("/admin/users", { headers: ADMIN })).json();
  const agent = await (
    await api.post("/admin/agents", {
      headers: ADMIN,
      data: { user_id: users.items[0].id, name: `snack-buyer-${Date.now().toString(36)}` },
    })
  ).json();
  const token: string = agent.token;
  try {
    const policy = await (
      await api.post("/admin/policies", {
        headers: ADMIN,
        data: { agent_id: agent.agent_id, source_text: "e2e auto-approve", policy: POLICY },
      })
    ).json();
    await api.post(`/admin/policies/${policy.policy_id}/confirm`, { headers: ADMIN });
    const merchants = await (await api.get("/v1/merchants", { headers: { Authorization: `Bearer ${token}` } })).json();
    const snack = merchants.items.find((m: { name: string }) => m.name === "SnackKart").id;

    // History: the owner has approved routine SnackKart orders before. Amounts are chosen so a
    // fresh ₹1,000 demo wallet covers the whole spec (3 × ₹160 + ₹170 + ₹300 held + ₹170).
    for (let i = 0; i < 3; i++) {
      const p = await pay(api, token, snack, 16_000);
      expect(p.state).toBe("pending_approval");
      await api.post(`/admin/approvals/${p.approval!.id}/approve`, { headers: ADMIN });
    }

    // 1. Owner opts in on the Agents page.
    await page.goto("/");
    await page.getByLabel("Admin key").fill(ADMIN_KEY);
    await page.getByRole("button", { name: "Log in" }).click();
    await page.getByRole("tab", { name: "Agents" }).click();
    const card = page.getByRole("form", { name: `Auto-approve for agent ${agent.agent_id}` });
    await expect(card.getByText(/measured on/)).toBeVisible();
    await card.getByRole("radio", { name: "Auto" }).check();
    await card.getByLabel("Cap per payment (₹)").fill("250");
    await card.getByRole("button", { name: `Save auto-approve for agent ${agent.agent_id}` }).click();
    await expect(card.getByText("Auto-approve is auto.")).toBeVisible();
    await card.screenshot({ path: `${SHOTS}/10-auto-approve-settings.png` });

    // 2. A routine ₹170 order: approved by the model, no interruption.
    const routine = await pay(api, token, snack, 17_000);
    expect(routine.state).toBe("authorized");
    // 3. A ₹300 order is above the ₹250 cap: the owner is asked, whatever the score.
    const big = await pay(api, token, snack, 30_000);
    expect(big.state).toBe("pending_approval");

    // 4. The owner sees who approved, and the score.
    await page.getByRole("tab", { name: "Activity" }).click();
    const notes = page.getByTestId("model-note");
    await expect(notes.filter({ hasText: /Auto-approved by model v1 \(score 0\.\d\d\)/ }).first()).toBeVisible();
    await expect(notes.filter({ hasText: /above the cap/ }).first()).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/11-auto-approved.png`, fullPage: false });

    // 5. The owner rejects the ₹300 (its hold is released), then turns auto-approve off:
    //    the next payment goes to the owner again.
    await api.post(`/admin/approvals/${big.approval!.id}/reject`, { headers: ADMIN });
    await page.getByRole("tab", { name: "Agents" }).click();
    await card.getByRole("radio", { name: "Off" }).check();
    await card.getByRole("button", { name: `Save auto-approve for agent ${agent.agent_id}` }).click();
    await expect(card.getByText("Auto-approve is off.")).toBeVisible();
    expect((await pay(api, token, snack, 17_000)).state).toBe("pending_approval");
  } finally {
    await api.post(`/admin/agents/${agent.agent_id}/revoke`, { headers: ADMIN });
  }
});
