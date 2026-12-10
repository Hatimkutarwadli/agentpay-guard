import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setKey } from "../api";
import { mockFetch } from "../test/fetchMock";
import { Policy } from "./Policy";

const AGENTS = {
  items: [
    { agent_id: 1, user_id: 1, name: "shopper", token_prefix: "ap_x", scopes: [], created_at: "2026-12-10T00:00:00Z",
      expires_at: "2027-01-10T00:00:00Z", revoked_at: null, active: true, active_policy_id: null },
  ],
};

function routes(compile: { status: number; json: unknown }) {
  return mockFetch(({ method, url }) => {
    if (url === "/admin/agents") return { json: AGENTS };
    if (url === "/admin/policies?agent_id=1") return { json: { items: [] } };
    if (method === "POST" && url === "/admin/policies/compile") return compile;
    if (method === "POST" && url === "/admin/policies/9/confirm") return { json: { policy_id: 9, version: 1, status: "active" } };
    return undefined;
  });
}

async function compileText() {
  render(<Policy />);
  await screen.findByRole("option", { name: /shopper/ });
  await userEvent.type(screen.getByLabelText("Describe the rules in plain English"), "Up to ₹300 a week");
  await userEvent.click(screen.getByRole("button", { name: "Compile" }));
}

beforeEach(() => setKey("k"));

test("a compiled draft shows assumed values, warnings and NOT enforced, then confirms", async () => {
  const calls = routes({
    status: 201,
    json: {
      policy_id: 9, version: 1, status: "draft", policy: {}, attempts: 1,
      summary: ["Spending cap: ₹300 per week.", "No payments from 00:00 to 06:00 (assumed) (Asia/Kolkata time)."],
      assumed: ["time_windows.deny[0].to"],
      not_enforced: ["no alcohol"],
      warnings: ["No approval step: every payment inside the limits goes through on its own."],
    },
  });
  await compileText();
  const panel = await screen.findByRole("region", { name: "Compiled policy" });
  const assumed = within(panel).getByText("No payments from 00:00 to 06:00 (assumed) (Asia/Kolkata time).");
  expect(assumed).toHaveClass("bg-amber-100");
  expect(within(panel).getByRole("note", { name: "Warnings" })).toHaveTextContent("No approval step");
  expect(within(panel).getByRole("note", { name: "Not enforced" })).toHaveTextContent("no alcohol");
  await userEvent.click(within(panel).getByRole("button", { name: "Confirm this policy" }));
  expect(await screen.findByText("Policy #9 is now active.")).toBeInTheDocument();
  expect(calls.some((c) => c.method === "POST" && c.url === "/admin/policies/9/confirm")).toBe(true);
  expect(calls.find((c) => c.url === "/admin/policies/compile")!.body).toEqual({ agent_id: 1, text: "Up to ₹300 a week" });
});

test("a rejected compile shows the problems and that nothing was stored", async () => {
  routes({
    status: 422,
    json: { detail: { message: "The compiler's output was rejected; nothing was stored.", problems: ["no spending cap"], not_enforced: [], attempts: 2 } },
  });
  await compileText();
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("nothing was stored");
  expect(alert).toHaveTextContent("no spending cap");
  expect(screen.queryByRole("button", { name: "Confirm this policy" })).toBeNull();
});

test("503 says the compiler is unavailable", async () => {
  routes({ status: 503, json: { detail: "the policy compiler is not configured" } });
  await compileText();
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Compiler unavailable.");
  expect(alert).toHaveTextContent("the policy compiler is not configured");
});
