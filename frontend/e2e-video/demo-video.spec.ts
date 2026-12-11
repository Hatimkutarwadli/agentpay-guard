/**
 * The demo video. Owner steps are real clicks; the agent's payments are the same HTTP calls the
 * MCP server makes for Claude Desktop, shown on screen as captions. Scene numbers match
 * docs/DEMO_SCRIPT.md (the voice-over).
 */
import { copyFileSync, mkdirSync } from "node:fs";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const ADMIN_KEY = process.env.AGENTPAY_ADMIN_KEY ?? "dev-admin-key-change-me";
const ADMIN = { "X-Admin-Key": ADMIN_KEY };
const MANDATE =
  "My assistant can spend up to ₹300 a week on food. Never after midnight. " +
  "Ask me for anything above ₹150. Never pay unknown merchants.";

/** A caption bar at the bottom of the page (the dev server has no CSP; the prod one would block it). */
async function caption(page: Page, text: string, holdMs = 2500) {
  await page.evaluate((t) => {
    let el = document.getElementById("demo-caption");
    if (!el) {
      el = document.createElement("div");
      el.id = "demo-caption";
      el.setAttribute(
        "style",
        "position:fixed;left:0;right:0;bottom:0;z-index:9999;pointer-events:none;padding:14px 24px;background:rgba(15,23,42,.92);" +
          "color:#fff;font:600 20px system-ui,sans-serif;text-align:center",
      );
      document.body.appendChild(el);
    }
    el.textContent = t;
  }, text);
  await page.waitForTimeout(holdMs);
}

async function tab(page: Page, name: string) {
  await page.getByRole("tab", { name }).click();
  await page.waitForTimeout(800);
}

async function pay(api: APIRequestContext, token: string, merchantId: number, paise: number, key: string) {
  const r = await api.post("/v1/payment-requests", {
    headers: { Authorization: `Bearer ${token}` },
    data: { merchant_id: merchantId, amount_paise: paise, purpose: "demo order", idempotency_key: key },
  });
  expect(r.ok(), await r.text()).toBeTruthy();
  return (await r.json()) as { payment_request_id: number; decision: string; state: string };
}

async function settled(api: APIRequestContext, token: string, id: number) {
  await expect
    .poll(async () => (await (await api.get(`/v1/payment-requests/${id}`, { headers: { Authorization: `Bearer ${token}` } })).json()).state, {
      timeout: 20_000,
    })
    .toBe("settled");
}

test("demo video", async ({ page, request: api }, info) => {
  const run = Date.now().toString(36);
  page.on("dialog", (d) => void d.accept());
  // The token is hidden on camera (text made invisible): a token must never appear in a published video.
  page.on("load", () =>
    void page
      .addStyleTag({ content: 'input[aria-label="New agent token"]{color:transparent!important;background:#e2e8f0!important}' })
      .catch(() => {}),
  );
  await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: 0 } });

  try {
    // Scene 1: the owner.
    await page.goto("/");
    await caption(page, "AgentPay Guard: AI agents can pay for you, only inside rules you write", 3500);
    await page.getByLabel("Admin key").fill(ADMIN_KEY);
    await page.getByRole("button", { name: "Log in" }).click();

    // Scene 2: an agent gets its own revocable token.
    await tab(page, "Agents");
    await caption(page, "1. Give the shopping agent its own token (shown once, stored only as a hash)");
    await page.getByLabel("Agent name").fill(`shopping-agent-${run}`);
    await page.getByRole("button", { name: "Create agent" }).click();
    const token = await page.getByLabel("New agent token").inputValue();
    await page.waitForTimeout(1500);
    await page.getByRole("button", { name: "Done" }).click();
    const agents = (await (await api.get("/admin/agents", { headers: ADMIN })).json()).items;
    const agentId: number = agents.find((a: { name: string }) => a.name === `shopping-agent-${run}`).agent_id;

    // Scene 3: English → policy draft → confirm.
    await tab(page, "Policy");
    await caption(page, "2. Write the rules in plain English. An LLM proposes a policy; you confirm it");
    await page.getByRole("combobox", { name: /^Agent/ }).selectOption(String(agentId));
    await page.getByLabel("Describe the rules in plain English").fill(MANDATE);
    await page.waitForTimeout(2500); // time to read the mandate
    // Live Gemini: now and then its draft fails validation and is refused (422, nothing stored).
    // That is the safety net working; for the recording, just ask again (at most 3 times).
    const compiled = page.getByRole("region", { name: "Compiled policy" });
    for (let attempt = 1; attempt <= 3; attempt++) {
      await page.getByRole("button", { name: "Compile" }).click();
      await expect(compiled.or(page.getByRole("alert"))).toBeVisible({ timeout: 90_000 });
      if (await compiled.isVisible()) break;
      console.log(`compile attempt ${attempt} refused:`, await page.getByRole("alert").innerText());
    }
    await expect(compiled).toBeVisible();
    await caption(page, "The summary is written by code, not the LLM. Nothing is enforced until you confirm", 4000);
    await page.getByRole("button", { name: "Confirm this policy" }).click();
    await expect(page.getByText("Spending cap: ₹300 per week, only at merchants in: food.").first()).toBeVisible();
    await page.waitForTimeout(1500);

    const merchants = (await (await api.get("/v1/merchants", { headers: { Authorization: `Bearer ${token}` } })).json())
      .items as { id: number; name: string }[];
    const snack = merchants.find((m) => m.name === "SnackKart")!.id;

    // Scene 4: allowed.
    const r1 = await api.post("/admin/dev/clock", { headers: ADMIN, data: { at_local: "21:00" } });
    const nine: number = (await r1.json()).offset_minutes;
    await tab(page, "Activity");
    await caption(page, "3. 9 pm: the agent (Claude Desktop, via MCP) buys lunch for ₹120");
    const lunch = await pay(api, token, snack, 12_000, `v-lunch-${run}`);
    await settled(api, token, lunch.payment_request_id);
    await page.reload();
    await tab(page, "Activity");
    await expect(page.getByText("₹120 to SnackKart: PAID (settled).").first()).toBeVisible();
    await caption(page, "Inside the rules: allowed, paid, and recorded in the ledger", 3000);

    // Scene 5: blocked at 1 am, and why.
    await api.post("/admin/dev/clock", { headers: ADMIN, data: { at_local: "01:00" } });
    const late = await pay(api, token, snack, 12_000, `v-late-${run}`);
    await page.reload();
    await tab(page, "Activity");
    await expect(page.getByText("₹120 to SnackKart: BLOCKED", { exact: false }).first()).toBeVisible();
    await caption(page, "4. 1 am: another ₹120. Blocked by deterministic code, not by the AI");
    await page.getByRole("button", { name: `Explain payment ${late.payment_request_id}` }).click();
    await expect(page.getByText("Policy engine decision record").first()).toBeVisible({ timeout: 90_000 });
    await caption(page, '"Why?" is answered from the engine\'s own record, with sources', 4500);

    // Scene 6: needs approval.
    await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: nine + 7 * 24 * 60 } });
    const party = await pay(api, token, snack, 22_000, `v-party-${run}`);
    await tab(page, "Approvals");
    await caption(page, "5. Next week: ₹220 is above ₹150, so the money is held and you're asked");
    const card = page.getByRole("article", { name: `Payment ${party.payment_request_id}` });
    await expect(card).toBeVisible();
    await page.waitForTimeout(1500);
    await card.getByRole("button", { name: `Approve payment ${party.payment_request_id}` }).click();
    await settled(api, token, party.payment_request_id);
    await caption(page, "Approved: the policy is checked again at that moment, then it's paid");

    // Scene 7: opt-in auto-approve for routine payments.
    await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: nine + 14 * 24 * 60 } });
    await tab(page, "Agents");
    const form = page.getByRole("form", { name: `Auto-approve for agent ${agentId}` });
    await form.scrollIntoViewIfNeeded();
    await caption(page, "6. Optional: let a small ML model approve routine payments, under your cap");
    await form.getByRole("radio", { name: "Auto" }).check();
    await form.getByLabel("Cap per payment (₹)").fill("200");
    await form.getByRole("button", { name: `Save auto-approve for agent ${agentId}` }).click();
    await page.waitForTimeout(1200);
    const routine = await pay(api, token, snack, 17_000, `v-routine-${run}`);
    await tab(page, "Activity");
    await expect(page.getByText("₹170 to SnackKart").first()).toBeVisible();
    await caption(
      page,
      routine.state === "authorized"
        ? "₹170 snack order: auto-approved by the model, with its score logged"
        : "₹170 snack order: the model wasn't confident enough, so you're asked",
      4000,
    );

    // Scene 8: the ledger proves itself.
    await tab(page, "Ledger");
    await page.getByRole("button", { name: "Verify chain" }).click();
    await expect(page.getByText(/Chain OK: \d+ entries/)).toBeVisible();
    await caption(page, "7. Every rupee is double-entry and hash-chained: editing history is detected", 3500);

    // Scene 9: revoke.
    await tab(page, "Agents");
    await page.getByRole("button", { name: `Revoke agent ${agentId}` }).click();
    await caption(page, "8. Revoke the agent: its very next request fails", 3000);
    expect((await api.get("/v1/limits", { headers: { Authorization: `Bearer ${token}` } })).status()).toBe(401);
    await caption(page, "AgentPay Guard: AI proposes and explains. Code decides whether money moves.", 4000);
  } finally {
    await api.post("/admin/dev/clock", { headers: ADMIN, data: { offset_minutes: 0 } });
    await page.close();
    const video = page.video();
    if (video) {
      mkdirSync("../docs/demo", { recursive: true });
      copyFileSync(await video.path(), "../docs/demo/agentpay-guard-demo.webm");
      info.annotations.push({ type: "video", description: "docs/demo/agentpay-guard-demo.webm" });
    }
  }
});
