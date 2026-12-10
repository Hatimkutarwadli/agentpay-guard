# The synthetic owner simulator (Approval Predictor training data)

Code: `backend/app/predictor/simulator.py`. Run with `make train-predictor`.

## Why a simulator

The Approval Predictor learns "would the owner approve this?" from past approve/reject
decisions. A new install has none. The simulator makes a large, reproducible set of fake
owners making decisions, so the whole pipeline (features → training → threshold → serving)
can be built and measured before real decisions exist.

**The honest limit:** a model trained here learns this simulator's idea of an owner. The
metrics show the pipeline works and how it trades precision for automation. They do not show
that it fits a real person. Every metric from this data is labelled *synthetic*. Real decisions
are logged from day one (`approvals.model_facts`), and `--with-db` adds them to training.

## What one fake owner is

| Hidden trait | How it's drawn | What it does |
|---|---|---|
| Approval threshold | one of ₹100, ₹150, ₹200, ₹300 | payments above it need approval |
| Weekly budget | 5–12 × the threshold; 20% of owners have none | nearly-used budget makes them stricter |
| Comfort | 1.3–3.0 × the threshold | above it, much less likely to approve |
| Night-strict | 70% of owners | strongly dislikes 23:00–06:00 payments |
| Trusts unverified shops | 30% of owners | otherwise unverified merchants are penalised |
| 8 merchants | category (food 40%, groceries 20%, electronics 15%, travel 10%, other 15%), 75% verified, a hidden *liking* ~ N(0, 1), and a usage weight (some are favourites) | |
| 2 agents | a hidden *trust* ~ N(0, 0.7) | |

400 owners over 120 days, about 0.6 payments needing approval per owner per day →
27,434 examples (seed 8).

## How one decision is made

Each owner turns a payment into an "approve score" (a logit), then flips a weighted coin:

```
z = 2.2
    − 0.4 × (amount/threshold − 1)
    − 2.2 × max(0, amount/threshold − comfort)
    − 2.0   if the merchant is unverified and the owner doesn't trust unverified shops
    + taste(category)        food +0.6, groceries +0.6, travel −0.3, other −0.8, electronics −1.0
    − 1.8 (night-strict) or − 0.3 (others)   if 23:00–06:00
    − 10 × max(0, 0.25 − budget left after this payment)     (up to −2.5)
    + merchant liking + 0.6 × agent trust

P(approve) = 1 / (1 + e^(−z));   approved = random() < P(approve)
```

The coin flip is deliberate noise: a real owner doesn't decide the same way every time.
Overall about 64% of these requests are approved.

**Choice of 2.2 (the starting score):** chosen before looking at model results, from the
"ceiling" check below: at 1.6, even a perfect model could only take ~12% of requests at 95%
precision; at 2.2 owners approve about 2 in 3 of these payments, which seemed realistic for
payments that only crossed an approval threshold. The simulator was NOT tuned afterwards to
improve the model's numbers.

## What the model sees

Only the `Facts` the live server would have (see `features.py`): amount, threshold, budget
used, category, verified flag, local hour, and counts of the owner's *earlier* decisions for
this merchant and this agent, plus rejections in the last 30 days. Never the hidden traits,
never the true probability. History counts are built in time order from the simulated owner's
own earlier decisions, exactly as the server counts them from the approvals table.

Payments the policy would block (over budget) never reach the approval zone, so the simulator
skips them, as the real engine would.

## Checks on the simulator itself (tests/test_predictor_model.py)

- Same seed → identical data; examples are in time order.
- Each owner's first request has zero history (no peeking ahead).
- Every example is in the approval zone and within budget.
