"""Synthetic owners making approve/reject decisions: training data before real usage exists.

Documented in `backend/ml/SIMULATOR.md`. The short version: each fake owner has hidden
habits (how far above their approval threshold they're comfortable, whether they distrust
unverified shops or late-night payments, which merchants and agents they like). For each
payment that needs approval, the owner's habits give a probability of approving, and a
weighted coin flip decides. The coin flip is the noise: real people aren't consistent either.

The model never sees the hidden habits, only the same `Facts` the live server would have.
Past-decision counts are built from the simulated owner's own earlier decisions, in time
order, the same way the server counts them from the approvals table.

Honest limit (said in the README): a model trained here learns *this simulator's* idea of an
owner. Metrics on this data show the pipeline works; they don't prove it fits a real person.
"""

import math
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.predictor.features import Facts

SEED = 8
START = datetime(2026, 1, 5, tzinfo=UTC)  # a Monday; only relative time matters

# --- Simulator parameters (SIMULATOR.md lists the same numbers) ---------------------------
OWNERS = 400
DAYS = 120
EVENTS_PER_DAY = 0.6  # payments needing approval, per owner per day (Poisson)
MERCHANTS_PER_OWNER = 8
AGENTS_PER_OWNER = 2
THRESHOLDS_PAISE = (10_000, 15_000, 20_000, 30_000)  # owners' approval thresholds
CATEGORY_WEIGHTS = {  # how often each kind of merchant comes up
    "food": 0.4,
    "groceries": 0.2,
    "electronics": 0.15,
    "travel": 0.1,
    "other": 0.15,
}
CATEGORY_TASTE = {  # added to the owner's approve score
    "food": 0.6,
    "groceries": 0.6,
    "electronics": -1.0,
    "travel": -0.3,
    "other": -0.8,
}
VERIFIED_SHARE = 0.75
NIGHT_SHARE = 0.15  # share of requests made between 23:00 and 06:00
BASE = 2.2  # starting point of the owner's "approve" score (logit)


@dataclass(frozen=True)
class Owner:
    comfort: float  # fine with amounts up to comfort × threshold
    night_strict: bool
    trusts_unverified: bool
    threshold_paise: int
    budget_paise: int | None


@dataclass(frozen=True)
class Example:
    at: datetime
    owner: int
    facts: Facts
    label: int  # 1 = the owner approved
    p_true: float  # the owner's real approval probability (hidden from the model)


def _sigmoid(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def _owner(rng: random.Random) -> Owner:
    threshold = rng.choice(THRESHOLDS_PAISE)
    budget = None if rng.random() < 0.2 else int(threshold * rng.uniform(5, 12)) // 100 * 100
    return Owner(
        comfort=rng.uniform(1.3, 3.0),
        night_strict=rng.random() < 0.7,
        trusts_unverified=rng.random() < 0.3,
        threshold_paise=threshold,
        budget_paise=budget,
    )


def _hour(rng: random.Random) -> float:
    if rng.random() < NIGHT_SHARE:
        h = rng.uniform(23, 30)  # 23:00 → 06:00 next day
        return h % 24
    return min(max(rng.gauss(14, 4), 6), 22.99)


def is_night(hour: float) -> bool:
    return hour >= 23 or hour < 6


def approval_logit(o: Owner, f: Facts, merchant_liking: float, agent_trust: float) -> float:
    """The hidden rule: the owner's 'approve' score for one payment. Higher = more likely."""
    ratio = f.amount_paise / f.approval_threshold_paise
    z = BASE
    z -= 0.4 * (ratio - 1)  # a bit less keen as the amount grows...
    z -= 2.2 * max(0.0, ratio - o.comfort)  # ...and much less above their comfort level
    if not f.merchant_verified and not o.trusts_unverified:
        z -= 2.0
    z += CATEGORY_TASTE.get(f.category, CATEGORY_TASTE["other"])
    if is_night(f.local_hour):
        z -= 1.8 if o.night_strict else 0.3
    if f.budget_paise:
        left = (f.budget_paise - f.budget_used_paise - f.amount_paise) / f.budget_paise
        z -= 10 * max(0.0, 0.25 - left)  # down to −2.5 when the budget is nearly gone
    z += merchant_liking + 0.6 * agent_trust
    return z


def simulate(seed: int = SEED, owners: int = OWNERS, days: int = DAYS) -> list[Example]:
    rng = random.Random(seed)
    out: list[Example] = []
    for owner_id in range(owners):
        o = _owner(rng)
        merchants = [
            (
                rng.choices(list(CATEGORY_WEIGHTS), weights=list(CATEGORY_WEIGHTS.values()))[0],
                rng.random() < VERIFIED_SHARE,
                rng.gauss(0, 1.0),  # hidden liking
                rng.random() ** 2,  # how often this merchant is used (some are favourites)
            )
            for _ in range(MERCHANTS_PER_OWNER)
        ]
        agent_trust = [rng.gauss(0, 0.7) for _ in range(AGENTS_PER_OWNER)]

        merchant_counts: dict[int, list[int]] = defaultdict(lambda: [0, 0])  # [approved, rejected]
        agent_counts: dict[int, list[int]] = defaultdict(lambda: [0, 0])
        rejections: list[datetime] = []
        week_used: dict[int, int] = defaultdict(int)  # budget week number → paise used

        t = START
        end = START + timedelta(days=days)
        while True:
            t += timedelta(days=rng.expovariate(EVENTS_PER_DAY))
            if t >= end:
                break
            day = t.replace(hour=0, minute=0, second=0, microsecond=0)
            hour = _hour(rng)
            at = day + timedelta(hours=hour)
            m = rng.choices(range(MERCHANTS_PER_OWNER), weights=[x[3] for x in merchants])[0]
            category, verified, liking, _ = merchants[m]
            a = rng.randrange(AGENTS_PER_OWNER)
            amount = int(o.threshold_paise * (1 + rng.expovariate(1 / 0.8))) // 100 * 100
            amount = max(amount, o.threshold_paise + 100)
            week = (at - START).days // 7
            used = week_used[week]
            if o.budget_paise is not None and used + amount > o.budget_paise:
                continue  # the engine would block it: never reaches the approval zone
            facts = Facts(
                amount_paise=amount,
                approval_threshold_paise=o.threshold_paise,
                budget_paise=o.budget_paise,
                budget_used_paise=used,
                category=category,
                merchant_verified=verified,
                local_hour=hour,
                merchant_approved=merchant_counts[m][0],
                merchant_rejected=merchant_counts[m][1],
                agent_approved=agent_counts[a][0],
                agent_rejected=agent_counts[a][1],
                owner_rejections_30d=sum(1 for r in rejections if at - r < timedelta(days=30)),
            )
            p = _sigmoid(approval_logit(o, facts, liking, agent_trust[a]))
            label = int(rng.random() < p)
            out.append(Example(at, owner_id, facts, label, p))

            if label:
                merchant_counts[m][0] += 1
                agent_counts[a][0] += 1
                week_used[week] += amount  # approved money counts against the budget
            else:
                merchant_counts[m][1] += 1
                agent_counts[a][1] += 1
                rejections.append(at)
    out.sort(key=lambda e: e.at)
    return out
