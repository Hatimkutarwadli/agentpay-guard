import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setKey } from "../api";
import { mockFetch, payment } from "../test/fetchMock";
import { Approvals } from "./Approvals";

beforeEach(() => setKey("test-admin-key"));

test("agent-written text is shown as literal text, never as HTML", async () => {
  const evil = '<img src=x onerror=alert(1)><script>alert("x")</script>';
  mockFetch(({ url }) => (url === "/admin/approvals" ? { json: [payment({ purpose_untrusted: evil })] } : undefined));
  const { container } = render(<Approvals />);
  const note = await screen.findByTestId("untrusted-note");
  expect(note).toHaveTextContent(evil);
  expect(container.querySelector("img")).toBeNull();
  expect(container.querySelector("script")).toBeNull();
  expect(screen.getByText("Agent's note (unverified)")).toBeInTheDocument();
});

test("approve posts to the right URL with the admin key, then refreshes the list", async () => {
  let pending = [payment()];
  const calls = mockFetch(({ method, url }) => {
    if (method === "GET" && url === "/admin/approvals") return { json: pending };
    if (method === "POST" && url === "/admin/approvals/3/approve") {
      pending = [];
      return { json: payment({ state: "authorized", summary: "₹220 to SnackKart: approved, about to be paid." }) };
    }
    return undefined;
  });
  render(<Approvals />);
  expect(await screen.findByText("₹220")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Approve payment 7" }));
  expect(await screen.findByText("₹220 to SnackKart: approved, about to be paid.")).toBeInTheDocument();
  expect(await screen.findByText("Nothing waiting for you.")).toBeInTheDocument();
  const post = calls.find((c) => c.method === "POST")!;
  expect(post.url).toBe("/admin/approvals/3/approve");
  expect(post.headers["X-Admin-Key"]).toBe("test-admin-key");
});

test("a 409 (expired or re-check failed) shows the server's summary and note", async () => {
  mockFetch(({ method, url }) => {
    if (method === "GET" && url === "/admin/approvals") return { json: [payment()] };
    if (method === "POST")
      return { status: 409, json: payment({ state: "rejected", summary: "₹220 to SnackKart: REJECTED.", note: "re-check at approval time failed" }) };
    return undefined;
  });
  render(<Approvals />);
  await userEvent.click(await screen.findByRole("button", { name: "Approve payment 7" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "₹220 to SnackKart: REJECTED. re-check at approval time failed",
  );
});

test("the expiry countdown uses the app's clock, not the browser's", async () => {
  // The demo clock is a week ahead; the approval expires 10 minutes after the APP's now.
  const serverNow = Date.now() + 7 * 24 * 3600_000;
  const expires = new Date(serverNow + 10 * 60_000).toISOString();
  mockFetch(({ url }) => {
    if (url === "/admin/approvals") return { json: [payment({ approval: { id: 3, status: "pending", expires_at: expires, execute_before: null } })] };
    if (url === "/admin/clock") return { json: { now: new Date(serverNow).toISOString(), dev_clock: true, offset_minutes: 10080 } };
    return undefined;
  });
  render(<Approvals />);
  expect(await screen.findByText(/^(10:00|9:5\d) left$/)).toBeInTheDocument(); // not "10090:00 left"
});
