"""The plain-English summary the owner reads before confirming (decision A, DESIGN D5.1).

Built by code from the VALIDATED policy, never written by the LLM. So the summary can't say
"Rs 300 a week" while the JSON says Rs 3,000: what the owner confirms is exactly what the
engine will enforce. Values the owner didn't state are marked "(assumed)".
"""

from app.policy.engine import rupees
from app.policy.model import Policy

_PERIOD = {"day": "per day", "week": "per week", "month": "per month"}


def _mark(text: str, path: str, assumed: set[str]) -> str:
    return f"{text} (assumed)" if path in assumed else text


def describe(policy: Policy, assumed: set[str], merchant_names: dict[int, str]) -> list[str]:
    lines: list[str] = []
    if policy.budget is not None:
        b = policy.budget
        amount = _mark(rupees(b.amount_paise), "budget.amount_paise", assumed)
        period = _mark(_PERIOD[b.period], "budget.period", assumed)
        line = f"Spending cap: {amount} {period}"
        if b.categories:
            cats = _mark(", ".join(b.categories), "budget.categories", assumed)
            line += f", only at merchants in: {cats}"
        lines.append(line + ".")
    if policy.per_txn_max_paise is not None:
        v = _mark(rupees(policy.per_txn_max_paise), "per_txn_max_paise", assumed)
        lines.append(f"No single payment above {v}.")
    if policy.approval_threshold_paise is not None:
        v = _mark(rupees(policy.approval_threshold_paise), "approval_threshold_paise", assumed)
        lines.append(f"Payments above {v} need your approval.")
    for i, w in enumerate(policy.time_windows.deny):
        start = _mark(w.from_.strftime("%H:%M"), f"time_windows.deny[{i}].from", assumed)
        end = _mark(w.to.strftime("%H:%M"), f"time_windows.deny[{i}].to", assumed)
        tz = w.tz or policy.timezone
        lines.append(f"No payments from {start} to {end} ({tz} time).")
    if policy.merchants.allow_verified_only:
        lines.append(_mark("Only verified merchants.", "merchants.allow_verified_only", assumed))
    if policy.merchants.deny_ids:
        names = ", ".join(merchant_names.get(i, f"merchant {i}") for i in policy.merchants.deny_ids)
        lines.append(_mark(f"Never pay: {names}.", "merchants.deny_ids", assumed))
    if "timezone" in assumed:
        lines.append(f"Times are in {policy.timezone} (assumed).")
    return lines


def warnings(policy: Policy) -> list[str]:
    """Things a careful owner would want pointed out, even though the policy is valid."""
    out: list[str] = []
    if policy.approval_threshold_paise is None:
        out.append("No approval step: every payment inside the limits goes through on its own.")
    if not policy.merchants.allow_verified_only:
        out.append("Unverified merchants are allowed.")
    if policy.budget is None:
        out.append("No total cap per day/week/month: only the per-payment limit applies.")
    return out
