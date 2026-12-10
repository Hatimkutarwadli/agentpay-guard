import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setKey } from "../api";
import { mockFetch, payment } from "../test/fetchMock";
import { Activity } from "../pages/Activity";
import { ExplainPanel, safeHref } from "./Explain";

const ANSWER = {
  answered: true,
  answer: "Within T + 1 day, or ₹100 per day of delay.",
  citations: [
    {
      id: "rbi-2019-failed-transactions-tat#10",
      title: "Harmonisation of TAT",
      issuer: "Reserve Bank of India",
      section: "Annex table: Unified Payments Interface (UPI)",
      source_type: "regulation",
      url: "https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=11693",
      date: "2019-09-20",
      quote: "<img src=x onerror=alert(1)> auto reversal (R) by the Beneficiary bank latest on T + 1 day",
    },
    {
      id: "roadside-rolls#3",
      title: "Roadside Rolls refund policy",
      issuer: "Roadside Rolls (demo merchant)",
      section: "Important notice",
      source_type: "merchant_policy",
      url: "javascript:alert(1)",
      date: null,
      quote: "All sales are final.",
    },
  ],
  refusal: null,
  gate: null,
};

test("an answer shows its sources, with only safe links and quotes as plain text", async () => {
  setKey("k");
  const calls = mockFetch(({ method, url }) =>
    method === "POST" && url === "/admin/explain" ? { json: ANSWER } : undefined,
  );
  const { container } = render(<ExplainPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "UPI refund time?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByText(ANSWER.answer)).toBeInTheDocument();
  expect(calls.at(-1)?.body).toEqual({ question: "UPI refund time?", payment_request_id: null });

  const rbi = screen.getByRole("link", { name: "Harmonisation of TAT" });
  expect(rbi).toHaveAttribute("href", ANSWER.citations[0].url);
  expect(rbi).toHaveAttribute("rel", "noreferrer noopener");
  // javascript: URL → title as text, no link
  expect(screen.queryByRole("link", { name: "Roadside Rolls refund policy" })).toBeNull();
  expect(screen.getByText(/Merchant's own policy/)).toBeInTheDocument();
  // the quote is text, not markup
  expect(container.querySelector("img")).toBeNull();
  expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument();
});

test("a refusal is shown as a refusal", async () => {
  setKey("k");
  mockFetch(() => ({
    json: { answered: false, answer: null, citations: [], refusal: "I can't answer that from the sources I have.", gate: "similarity" },
  }));
  render(<ExplainPanel initialQuestion="weather?" autoAsk />);
  expect(await screen.findByRole("status")).toHaveTextContent("I can't answer that from the sources I have.");
  expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
});

test("Why? on an activity row asks about that payment", async () => {
  setKey("k");
  const calls = mockFetch(({ method, url }) => {
    if (method === "GET" && url.startsWith("/admin/payment-requests"))
      return { json: { items: [payment({ decision: "block", state: "blocked", agent_id: 1, purpose_untrusted: "x" })] } };
    if (method === "POST" && url === "/admin/explain") return { json: ANSWER };
    return undefined;
  });
  render(<Activity />);
  await userEvent.click(await screen.findByRole("button", { name: "Explain payment 7" }));
  expect(await screen.findByText(ANSWER.answer)).toBeInTheDocument();
  const asked = calls.filter((c) => c.url === "/admin/explain");
  expect(asked).toHaveLength(1);
  expect(asked[0].body).toEqual({ question: "Why was this payment blocked?", payment_request_id: 7 });
});

test("safeHref allows only http(s)", () => {
  expect(safeHref("https://www.rbi.org.in/x")).toBe("https://www.rbi.org.in/x");
  expect(safeHref("javascript:alert(1)")).toBeNull();
  expect(safeHref("data:text/html,hi")).toBeNull();
  expect(safeHref("not a url")).toBeNull();
  expect(safeHref(null)).toBeNull();
});
