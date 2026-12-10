import { render, screen } from "@testing-library/react";
import { act } from "react";
import { useLoad } from "./hooks";

function Show({ id, load }: { id: string; load: (id: string) => Promise<string> }) {
  const r = useLoad(() => load(id), id);
  return <p>{r.data ?? "…"}</p>;
}

test("a slow answer for the previous key never replaces the newer one", async () => {
  const pending: Record<string, (v: string) => void> = {};
  const load = (id: string) => new Promise<string>((resolve) => (pending[id] = resolve));
  const { rerender } = render(<Show id="A" load={load} />);
  rerender(<Show id="B" load={load} />); // the owner switches from agent A to agent B
  await act(async () => pending.B("policies of B"));
  await act(async () => pending.A("policies of A")); // A's slow answer arrives last
  expect(screen.getByText("policies of B")).toBeInTheDocument();
  expect(screen.queryByText("policies of A")).toBeNull();
});
