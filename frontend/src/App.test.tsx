import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { KEY_STORAGE, setKey } from "./api";
import { mockFetch } from "./test/fetchMock";

test("logging in keeps the key in sessionStorage (never localStorage) and sends it as a header", async () => {
  const calls = mockFetch(({ url, headers }) => {
    if (url === "/admin/users") return headers["X-Admin-Key"] === "right-key" ? { json: { items: [] } } : { status: 401, json: { detail: "bad key" } };
    if (url === "/admin/approvals") return { json: [] };
    return undefined;
  });
  render(<App />);
  await userEvent.type(screen.getByLabelText("Admin key"), "right-key");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect(await screen.findByRole("tab", { name: "Approvals" })).toBeInTheDocument();
  expect(sessionStorage.getItem(KEY_STORAGE)).toBe("right-key");
  expect(localStorage.getItem(KEY_STORAGE)).toBeNull();
  expect(calls.every((c) => !c.url.includes("right-key"))).toBe(true);
});

test("a wrong key is refused and not kept", async () => {
  mockFetch(() => ({ status: 401, json: { detail: "bad key" } }));
  render(<App />);
  await userEvent.type(screen.getByLabelText("Admin key"), "wrong");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect(await screen.findByText("That key was not accepted.")).toBeInTheDocument();
  expect(sessionStorage.getItem(KEY_STORAGE)).toBeNull();
});

test("a 401 while logged in drops the key and returns to the login screen", async () => {
  setKey("old-key");
  mockFetch(() => ({ status: 401, json: { detail: "invalid admin key" } }));
  render(<App />);
  expect(await screen.findByLabelText("Admin key")).toBeInTheDocument();
  expect(screen.getByText(/was not accepted/)).toBeInTheDocument();
  expect(sessionStorage.getItem(KEY_STORAGE)).toBeNull();
});

test("the public anchors page needs no key and sends none", async () => {
  window.location.hash = "#/anchors";
  const calls = mockFetch(({ url }) =>
    url === "/public/anchors"
      ? { json: { items: [{ anchor_date: "2026-12-10", last_seq: 19, root_hash: "ab".repeat(32), created_at: "2026-12-10T18:30:00Z" }] } }
      : undefined,
  );
  render(<App />);
  expect(await screen.findByText("#19")).toBeInTheDocument();
  expect(calls[0].headers["X-Admin-Key"]).toBeUndefined();
  window.location.hash = "";
});
