import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { setKey } from "../api";
import { mockFetch } from "../test/fetchMock";
import { AutoApproveCard, ModelNote } from "./AutoApprove";

beforeEach(() => setKey("test-admin-key"));
afterEach(() => vi.restoreAllMocks());

const settings = (over: Record<string, unknown> = {}) => ({
  agent_id: 4,
  mode: "off",
  threshold: 0.86,
  cap_paise: 20000,
  updated_at: null,
  limits: { min_threshold: 0.86, max_cap_paise: 100000 },
  model: {
    version: "v1",
    card: { data: "synthetic", test_synthetic: { precision: 0.917, interruptions_avoided: 0.219 } },
  },
  ...over,
});

test("shows the model's synthetic metrics and starts off", async () => {
  mockFetch(({ url }) => (url === "/admin/agents/4/auto-approve" ? { json: settings() } : undefined));
  render(<AutoApproveCard agentId={4} />);
  expect(await screen.findByText(/91.7% of its/)).toBeInTheDocument();
  expect(screen.getByText("synthetic")).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: "Off" })).toBeChecked();
});

test("turning on auto asks for confirmation and sends threshold and cap in paise", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  const calls = mockFetch(({ method, url, body }) => {
    if (url !== "/admin/agents/4/auto-approve") return undefined;
    return { json: method === "PUT" ? settings(body as Record<string, unknown>) : settings() };
  });
  render(<AutoApproveCard agentId={4} />);
  await userEvent.click(await screen.findByRole("radio", { name: "Auto" }));
  const cap = screen.getByLabelText("Cap per payment (₹)");
  await userEvent.clear(cap);
  await userEvent.type(cap, "250");
  await userEvent.click(screen.getByRole("button", { name: "Save auto-approve for agent 4" }));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("₹250"));
  const put = calls.find((c) => c.method === "PUT")!;
  expect(put.body).toEqual({ mode: "auto", threshold: 0.86, cap_paise: 25000 });
});

test("cancelling the confirmation sends nothing", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(false);
  const calls = mockFetch(({ url }) => (url === "/admin/agents/4/auto-approve" ? { json: settings() } : undefined));
  render(<AutoApproveCard agentId={4} />);
  await userEvent.click(await screen.findByRole("radio", { name: "Auto" }));
  await userEvent.click(screen.getByRole("button", { name: "Save auto-approve for agent 4" }));
  expect(calls.some((c) => c.method === "PUT")).toBe(false);
});

test("without a model only Off can be chosen", async () => {
  mockFetch(({ url }) =>
    url === "/admin/agents/4/auto-approve" ? { json: settings({ model: null }) } : undefined,
  );
  render(<AutoApproveCard agentId={4} />);
  expect(await screen.findByText(/No model is loaded/)).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: "Auto" })).toBeDisabled();
  expect(screen.getByRole("radio", { name: "Shadow" })).toBeDisabled();
});

test("model note says who approved and the score", () => {
  const base = { id: 1, status: "approved", expires_at: "", execute_before: null };
  const { rerender } = render(
    <ModelNote approval={{ ...base, decided_by: "model", model_score: 0.934, model_version: "v1" }} />,
  );
  expect(screen.getByTestId("model-note")).toHaveTextContent("Auto-approved by model v1 (score 0.93)");
  rerender(<ModelNote approval={{ ...base, status: "pending", model_score: 0.61 }} />);
  expect(screen.getByTestId("model-note")).toHaveTextContent("Model score 0.61: shadow mode, so you decide");
  rerender(<ModelNote approval={{ ...base, status: "pending" }} />);
  expect(screen.queryByTestId("model-note")).toBeNull();
});
