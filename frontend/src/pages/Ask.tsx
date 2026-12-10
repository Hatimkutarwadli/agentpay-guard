import { ExplainPanel } from "../components/Explain";
import { Card } from "../components/ui";

export function Ask() {
  return (
    <section aria-labelledby="ask-h" className="space-y-3">
      <h2 id="ask-h" className="text-lg font-semibold">Ask about payments and rules</h2>
      <p className="text-sm text-slate-600">
        Answers come only from RBI circulars, the demo merchants' refund policies and AgentPay
        Guard's own rules, with sources. If no source supports an answer, it says so.
      </p>
      <Card>
        <ExplainPanel />
      </Card>
    </section>
  );
}
