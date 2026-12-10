import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setKey } from "../api";
import { mockFetch } from "../test/fetchMock";
import { Ledger } from "./Ledger";

const PAGE = {
  items: [
    {
      seq: 2, kind: "hold", created_at: "2026-12-10T15:30:00Z", payment_request_id: 7,
      entry_hash: "bbbbbbbbcccc", prev_hash: "aaaaaaaadddd",
      postings: [
        { account_code: "wallet_held", direction: "debit", amount_paise: 12000 },
        { account_code: "wallet", direction: "credit", amount_paise: 12000 },
      ],
    },
  ],
  next_before_seq: null,
};

function setup(report: unknown) {
  setKey("k");
  mockFetch(({ method, url }) => {
    if (method === "GET" && url === "/admin/ledger?limit=50") return { json: PAGE };
    if (method === "POST" && url === "/admin/ledger/verify") return { json: report };
    return undefined;
  });
  render(<Ledger />);
}

test("entries show the debit total and the hash link", async () => {
  setup(null);
  expect(await screen.findByText("₹120", { selector: "td" })).toBeInTheDocument();
  expect(screen.getByText("aaaaaaaa → bbbbbbbb")).toBeInTheDocument();
});

test("verify OK", async () => {
  setup({ ok: true, entries_checked: 19, head_seq: 19, head_hash: "e3657d22da64", first_bad_seq: null, reason: null, elapsed_ms: 4.2 });
  await userEvent.click(await screen.findByRole("button", { name: "Verify chain" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Chain OK: 19 entries, head #19 (e3657d22), verified in 4 ms");
});

test("verify broken", async () => {
  setup({ ok: false, entries_checked: 4, head_seq: 4, head_hash: "x", first_bad_seq: 5, reason: "entry_hash mismatch", elapsed_ms: 3 });
  await userEvent.click(await screen.findByRole("button", { name: "Verify chain" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Broken at #5: entry_hash mismatch");
});
