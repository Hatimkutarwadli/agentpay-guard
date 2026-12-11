# Demo video: recording and voice-over

The screen recording is made by a script (`frontend/e2e-video/demo-video.spec.ts`), so it can be
re-made after any UI change. You add your own voice. Interviewers like hearing you explain it.

## 1. Record the screen (about 2 minutes of work)
Use a fresh database so the screens show only the demo, not old test data:
```bash
docker exec agentpay-guard-postgres-1 psql -U agentpay -d agentpay -c "CREATE DATABASE agentpay_demo OWNER agentpay"
cd backend
export DATABASE_URL=postgresql+asyncpg://agentpay:agentpay@127.0.0.1:5433/agentpay_demo
uv run alembic upgrade head && uv run python -m app.seed && uv run python -m app.explainer.ingest
uv run --env-file dev.env uvicorn app.main:app --port 8000      # leave running
# second terminal:  make ui        third terminal:  make demo-video
```
Output: `docs/demo/agentpay-guard-demo.webm` (about 80 s, 1280×720; gitignored). To re-record,
drop and re-create `agentpay_demo` first. The Policy Compiler is live Gemini: if a draft is ever
refused by validation, the script presses Compile again (up to 3 times).

## 2. Add the voice-over
Any editor works; on Windows, **Clipchamp** (built in, free) is enough: import the .webm, record
narration, export 1080p. Speak a little slower than feels natural. Upload to YouTube as
**Unlisted** and put the link in the README (top, "2-minute demo video").

## 3. Narration (about 190 words, matched to the on-screen captions)

| Caption on screen | Say |
|---|---|
| *AgentPay Guard: AI agents can pay for you…* | "This is AgentPay Guard. It lets an AI agent spend money for you, but only inside rules you write in plain English." |
| *1. Give the shopping agent its own token* | "First I give my shopping agent its own token. It's shown once, stored only as a hash, and I can revoke it any time." |
| *2. Write the rules in plain English* | "Now the rules: three hundred rupees a week on food, nothing after midnight, ask me above one fifty, no unknown shops. An LLM turns this into a policy draft." |
| *The summary is written by code…* | "The summary is written by code, not by the AI, and it flags anything I didn't say, like the six a.m. end time. Nothing applies until I confirm." |
| *3. 9 pm: the agent buys lunch* | "At nine p.m. the agent, Claude through MCP, buys lunch for one twenty. Inside the rules, so it's paid and recorded in the ledger." |
| *4. 1 am: another ₹120. Blocked…* | "At one a.m. it tries again and it's blocked. That decision is plain deterministic code. When I ask why, the explainer answers from the engine's own record and cites it." |
| *5. Next week: ₹220…* | "Two hundred twenty is above my approval line, so the money is held and I'm asked. When I approve, the policy is checked again before it's paid." |
| *6. Optional: let a small ML model…* | "If I opt in, a small model can approve routine payments under a cap I set. This one-seventy order was auto-approved, and the score is logged." |
| *7. Every rupee is double-entry and hash-chained* | "Every rupee is double-entry and hash-chained, so editing history is detected." |
| *8. Revoke the agent* | "And if I revoke the agent, its very next request fails." |
| *AI proposes and explains. Code decides…* | "The idea in one line: the AI proposes and explains; code decides whether money moves." |
