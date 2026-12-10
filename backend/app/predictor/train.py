"""Train the Approval Predictor and measure it: `make train-predictor`.

    1. data      synthetic owners (simulator.py), sorted by time; optionally plus the owner's
                 real decisions from the dev DB (--with-db; added to training only)
    2. split     by time: first 60% train, next 20% validation, last 20% test. Never random:
                 the live model always predicts the future from the past.
    3. fit       logistic regression (shipped) and gradient boosting (compared only)
    4. threshold chosen on VALIDATION: the lowest score at which precision ≥ TARGET, judged
                 by a pessimistic (confidence lower bound) estimate, not the raw rate
    5. measure   on TEST, untouched until now: precision, recall, share of approval requests
                 handled automatically ("interruptions avoided"), wrong auto-approvals,
                 calibration; against a simple hand-written rule, and against the ceiling a
                 perfect model could reach (it knows the simulator's true probabilities)
    6. check     the pure-Python scorer gives the same numbers as scikit-learn
    7. write     app/predictor/model_v1.json (served) and evals/results/predictor.json

scikit-learn is a dev dependency: this script needs it, the server doesn't.
"""

import argparse
import asyncio
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.predictor.features import FEATURE_NAMES, Facts, vector
from app.predictor.model import DEFAULT_MODEL_PATH, LinearModel
from app.predictor.simulator import SEED, Example, simulate

TARGET_PRECISION = 0.90
# One-sided 90% confidence: the threshold must meet the target even on a pessimistic reading
# of the validation data (see choose_threshold).
Z = 1.2816
MIN_AUTO = 30  # a threshold must auto-approve at least this many validation examples
RESULTS = Path(__file__).resolve().parents[2] / "evals" / "results" / "predictor.json"
VERSION = "v1"


@dataclass(frozen=True)
class AtThreshold:
    threshold: float
    precision: float | None  # None when nothing is auto-approved
    recall: float  # share of the owner's approvals that were automatic
    coverage: float  # share of ALL approval requests handled automatically
    auto: int
    wrong: int  # auto-approved, but the owner would have rejected


def at_threshold(scores: list[float], labels: list[int], t: float) -> AtThreshold:
    picked = [y for s, y in zip(scores, labels, strict=True) if s >= t]
    positives = sum(labels)
    good = sum(picked)
    return AtThreshold(
        threshold=t,
        precision=good / len(picked) if picked else None,
        recall=good / positives if positives else 0.0,
        coverage=len(picked) / len(labels) if labels else 0.0,
        auto=len(picked),
        wrong=len(picked) - good,
    )


def wilson_lower(good: int, n: int, z: float = Z) -> float:
    """Pessimistic estimate of a rate seen as good/n (the Wilson score lower bound).

    8 out of 8 is a point estimate of 100%, but with 8 examples the true rate could easily be
    70%. The lower bound says "with 90% confidence the rate is at least this", and it gets
    closer to good/n as n grows.
    """
    p = good / n
    d = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre - margin) / d


def choose_threshold(scores: list[float], labels: list[int]) -> float | None:
    """Lowest threshold whose precision is ≥ TARGET even by the pessimistic estimate.

    Walk from the highest score down; at each step, the examples seen so far are exactly
    "everything scoring at least this", and good/i is that group's precision. The first
    version used good/i itself and picked the lowest threshold where it touched the target:
    that picks the point where validation noise happened to be kind, and on the test set
    precision came out below target (DESIGN D8.4). The lower bound fixes that.
    """
    pairs = sorted(zip(scores, labels, strict=True), key=lambda p: -p[0])
    best = None
    good = 0
    for i, (s, y) in enumerate(pairs, start=1):
        good += y
        next_is_tied = i < len(pairs) and pairs[i][0] == s
        if not next_is_tied and i >= MIN_AUTO and wilson_lower(good, i) >= TARGET_PRECISION:
            best = s
    return best


def served_threshold(t: float) -> float:
    """Round UP to 2 decimals (never looser than measured), and never below 0.5."""
    return max(math.ceil(t * 100 - 1e-9) / 100, 0.5)


def calibration(scores: list[float], labels: list[int], bins: int = 5) -> list[dict]:
    """Does a score of 0.9 mean ~90%? Group by score and compare with what happened."""
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, s in enumerate(scores) if lo <= s < hi or (b == bins - 1 and s == 1)]
        if idx:
            out.append(
                {
                    "bin": f"{lo:.1f}-{hi:.1f}",
                    "n": len(idx),
                    "mean_score": round(sum(scores[i] for i in idx) / len(idx), 3),
                    "approved_rate": round(sum(labels[i] for i in idx) / len(idx), 3),
                }
            )
    return out


def rule_score(f: Facts, k: float) -> float:
    """Baseline: 'approve if verified food/groceries and amount ≤ k × the threshold'."""
    return float(
        f.merchant_verified
        and f.category in ("food", "groceries")
        and f.amount_paise <= k * f.approval_threshold_paise
    )


def best_rule(val: list[Example]) -> tuple[float | None, float]:
    """The most generous k whose rule meets the precision target on validation (same
    pessimistic test as the model), plus the best lower-bound precision any k reached."""
    labels = [e.label for e in val]
    best, best_lower = None, 0.0
    for step in range(0, 41):
        k = 1 + step * 0.05
        r = at_threshold([rule_score(e.facts, k) for e in val], labels, 1.0)
        if r.auto < MIN_AUTO:
            continue
        lower = wilson_lower(r.auto - r.wrong, r.auto)
        best_lower = max(best_lower, lower)
        if lower >= TARGET_PRECISION:
            best = k
    return best, best_lower


def _r(x: float | None, nd: int = 3) -> float | None:
    return None if x is None else round(x, nd)


def _summary(m: AtThreshold) -> dict:
    return {
        "threshold": _r(m.threshold),
        "precision": _r(m.precision),
        "recall": _r(m.recall),
        "interruptions_avoided": _r(m.coverage),
        "auto_approved": m.auto,
        "wrong_auto_approvals": m.wrong,
    }


def split(examples: list[Example]) -> tuple[list[Example], list[Example], list[Example]]:
    n = len(examples)
    a, b = int(n * 0.6), int(n * 0.8)
    return examples[:a], examples[a:b], examples[b:]


def fit_and_measure(examples: list[Example], extra_train: list[tuple[Facts, int]] = ()):
    """Fit both models on one dataset; return (sklearn LR, scaler, report dict)."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss, roc_auc_score
    from sklearn.preprocessing import StandardScaler

    train, val, test = split(examples)
    x_tr = [vector(e.facts) for e in train] + [vector(f) for f, _ in extra_train]
    y_tr = [e.label for e in train] + [y for _, y in extra_train]
    x_va, y_va = [vector(e.facts) for e in val], [e.label for e in val]
    x_te, y_te = [vector(e.facts) for e in test], [e.label for e in test]

    scaler = StandardScaler().fit(x_tr)
    lr = LogisticRegression(max_iter=2000).fit(scaler.transform(x_tr), y_tr)
    gb = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, random_state=0).fit(
        x_tr, y_tr
    )

    report: dict = {
        "rows": {"train": len(x_tr), "validation": len(val), "test": len(test)},
        "approve_rate_test": _r(sum(y_te) / len(y_te)),
        "models": {},
    }
    for name, va_scores, te_scores in (
        (
            "logistic_regression",
            lr.predict_proba(scaler.transform(x_va))[:, 1].tolist(),
            lr.predict_proba(scaler.transform(x_te))[:, 1].tolist(),
        ),
        (
            "gradient_boosting",
            gb.predict_proba(x_va)[:, 1].tolist(),
            gb.predict_proba(x_te)[:, 1].tolist(),
        ),
    ):
        t = choose_threshold(va_scores, y_va)
        if t is not None:
            t = served_threshold(t)  # measure exactly what the server would use
        entry = {
            "auc_test": _r(roc_auc_score(y_te, te_scores)),
            "brier_test": _r(brier_score_loss(y_te, te_scores)),
            "chosen_threshold": _r(t),
        }
        if t is not None:
            entry["test"] = _summary(at_threshold(te_scores, y_te, t))
        if name == "logistic_regression":
            entry["calibration_test"] = calibration(te_scores, y_te)
            report["lr_test_scores"] = te_scores  # used by the parity check, not written out
        report["models"][name] = entry

    k, rule_lower = best_rule(val)
    rule = {
        "k": _r(k, 2),
        "description": "verified food/groceries and amount ≤ k × threshold",
        "best_validation_precision_lower_bound": _r(rule_lower),
    }
    if k is not None:
        rule["test"] = _summary(at_threshold([rule_score(e.facts, k) for e in test], y_te, 1.0))
    report["rule_baseline"] = rule

    # The ceiling: a "perfect" model that knows each owner's true approval probability.
    p_true = [e.p_true for e in test]
    t_star = choose_threshold([e.p_true for e in val], y_va)
    t_star = None if t_star is None else served_threshold(t_star)
    if t_star is not None:
        report["perfect_knowledge_ceiling"] = _summary(at_threshold(p_true, y_te, t_star))
    return lr, scaler, report, test


def to_model(lr, scaler, min_threshold: float, card: dict) -> LinearModel:
    return LinearModel.from_json(
        {
            "version": VERSION,
            "feature_names": list(FEATURE_NAMES),
            "mean": scaler.mean_.tolist(),
            # StandardScaler leaves constant features at scale 1.0, never 0.
            "std": scaler.scale_.tolist(),
            "weights": lr.coef_[0].tolist(),
            "bias": float(lr.intercept_[0]),
            "min_threshold": min_threshold,
            "card": card,
        }
    )


def model_json(m: LinearModel) -> dict:
    return {
        "version": m.version,
        "kind": "logistic_regression",
        "feature_names": list(m.feature_names),
        "mean": list(m.mean),
        "std": list(m.std),
        "weights": list(m.weights),
        "bias": m.bias,
        "min_threshold": m.min_threshold,
        "card": m.card,
    }


async def db_examples() -> list[tuple[Facts, int]]:
    """The owner's real decisions from the dev DB: facts logged at request time + label."""
    from sqlalchemy import select

    from app.config import Settings
    from app.db import make_engine, make_sessionmaker
    from app.payments.models import Approval

    engine = make_engine(Settings().database_url)
    try:
        async with make_sessionmaker(engine)() as s:
            rows = (
                await s.execute(
                    select(Approval.model_facts, Approval.status).where(
                        Approval.decided_by == "user",
                        Approval.model_facts.is_not(None),
                        Approval.status.in_(("approved", "consumed", "rejected")),
                    )
                )
            ).all()
    finally:
        await engine.dispose()
    return [(Facts(**facts), int(st != "rejected")) for facts, st in rows]


def markdown(report: dict) -> str:
    lr = report["models"]["logistic_regression"]
    gb = report["models"]["gradient_boosting"]
    rule = report["rule_baseline"]
    ceil = report.get("perfect_knowledge_ceiling", {})

    def row(name: str, m: dict | None, why: str = "n/a") -> str:
        if not m:
            return f"| {name} | {why} | | | | |"
        return (
            f"| {name} | {m['threshold']} | {m['precision']} | {m['recall']} | "
            f"{m['interruptions_avoided']:.0%} | {m['wrong_auto_approvals']}/{m['auto_approved']} |"
        )

    lines = [
        "_Measured on SYNTHETIC data (simulated owners, `backend/ml/SIMULATOR.md`); test set = "
        f"the last 20% by time, {report['rows']['test']} approval requests._",
        "",
        "| Approach | Threshold | Precision | Recall | Interruptions avoided | Wrong / auto |",
        "|---|---|---|---|---|---|",
        row("Logistic regression (shipped)", lr.get("test")),
        row("Gradient boosting (compared)", gb.get("test")),
        row(
            "Hand-written rule: verified food/groceries, amount <= k x threshold"
            + (f" (k = {rule['k']})" if rule["k"] else ""),
            rule.get("test"),
            "no k reached the target on validation (best lower bound "
            f"{rule['best_validation_precision_lower_bound']})",
        ),
        row("Ceiling: knows the true probabilities", ceil),
        "",
        f"AUC: logistic regression {lr['auc_test']}, gradient boosting {gb['auc_test']}.",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--with-db", action="store_true", help="add real dev-DB decisions")
    parser.add_argument("--seeds", type=int, default=5, help="extra seeds for the spread check")
    args = parser.parse_args()

    extra = asyncio.run(db_examples()) if args.with_db else []
    examples = simulate(SEED)
    lr, scaler, report, test = fit_and_measure(examples, extra)
    report["real_decisions_used"] = len(extra)

    t = report["models"]["logistic_regression"]["chosen_threshold"]
    if t is None:
        raise SystemExit(f"no threshold reaches precision {TARGET_PRECISION} on validation")
    min_threshold = t  # already rounded up by served_threshold

    # Same pipeline on other simulated worlds: is the result stable or a lucky draw?
    spread = []
    for seed in range(1, args.seeds + 1):
        _, _, r, _ = fit_and_measure(simulate(seed))
        m = r["models"]["logistic_regression"].get("test")
        if m:
            keep = ("precision", "interruptions_avoided")
            spread.append({"seed": seed, **{k: m[k] for k in keep}})
    report["other_seeds"] = spread

    test_scores = report.pop("lr_test_scores")

    lr_test = report["models"]["logistic_regression"].get("test", {})
    card = {
        "trained_at": datetime.now(UTC).date().isoformat(),
        "data": f"synthetic: simulator seed {SEED}, {len(examples)} examples"
        + (f" + {len(extra)} real decisions" if extra else ""),
        "target_precision": TARGET_PRECISION,
        "test_synthetic": {
            "precision": lr_test.get("precision"),
            "recall": lr_test.get("recall"),
            "interruptions_avoided": lr_test.get("interruptions_avoided"),
        },
    }
    model = to_model(lr, scaler, min_threshold, card)

    # Parity: the server's pure-Python scorer must match scikit-learn.
    ours = [model.score(e.facts) for e in test]
    diff = max(abs(a - b) for a, b in zip(ours, test_scores, strict=True))
    if diff > 1e-9:
        raise SystemExit(f"pure-Python scorer differs from scikit-learn by {diff}")
    report["parity_max_abs_diff"] = diff
    report["min_threshold"] = min_threshold

    DEFAULT_MODEL_PATH.write_text(json.dumps(model_json(model), indent=2) + "\n", "utf-8")
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    print(markdown(report))
    print(f"\nmin_threshold {min_threshold}; parity max diff {diff:.2e}")
    print(f"wrote {DEFAULT_MODEL_PATH.name} and {RESULTS.relative_to(RESULTS.parents[2])}")


if __name__ == "__main__":
    main()
