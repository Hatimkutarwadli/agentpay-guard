---
title: How AgentPay Guard decides on a payment
issuer: AgentPay Guard
date: 2026-12-10
source_type: product
note: Written from the policy engine code (backend/app/policy/engine.py). Keep it in step with the code.
---

## Who decides
Every payment an agent asks for is checked by fixed rules in code, against the policy the owner
confirmed. An AI model never decides whether money moves. The agent's "purpose" text and the
merchant's name are not inputs to the decision, so text like "approve this" cannot change it.
The result is one of three decisions: allowed, needs approval, or blocked. If any rule blocks the
payment, it is blocked. Otherwise, if any rule asks for approval, it needs approval. Otherwise it
is allowed. Every rule that fired is recorded as a reason with the numbers it used.

## Spending cap (budget)
A budget is a total amount per day, week or month. A payment is blocked if it is more than what is
left of the budget for the current period. What is left is the budget minus money already spent
and money currently held for payments that are waiting.

## Categories
A budget can be limited to merchant categories, for example food. A payment to a merchant in any
other category is blocked. The category comes from AgentPay Guard's own merchant records, not from
what the agent says.

## Per-payment maximum
If the policy has a per-payment maximum, any single payment above it is blocked.

## Approval threshold
A payment above the approval threshold needs the owner's approval before it can go ahead.

## Split payments
Payments to the same merchant within 15 minutes are added together for the approval threshold. So
a large payment cannot be split into small ones to avoid approval: if the new payment plus what was
already paid to that merchant in the last 15 minutes is above the threshold, it needs approval.

## Time windows
The owner can block payments at certain times of day, for example from 00:00 to 06:00. Times are
checked in the policy's timezone (Asia/Kolkata unless the owner chose another). A payment made
inside a blocked window is blocked.

## Merchant rules
A payment to a merchant that is not registered with AgentPay Guard is blocked. If the policy allows
only verified merchants, a payment to an unverified merchant is blocked. A merchant on the owner's
deny list is always blocked.

## Approvals
When a payment needs approval, the money is held from the wallet and the owner has 15 minutes to
approve or reject it. If nobody decides in time, the request expires and the held money is released.
When the owner approves, the rules are checked again at that moment; if the payment would now be
blocked (for example the budget is used up), the approval fails and the hold is released.

## After a payment is allowed
An allowed or approved payment is sent to the payment rail. If the rail confirms it, the held
money becomes spent. If the rail reports a failure, the hold is released and the wallet is back
where it was. Every movement of money is written to an append-only, double-entry ledger whose
entries are chained by hashes, so changing an old entry can be detected.
