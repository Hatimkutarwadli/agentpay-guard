"""Approval Predictor pieces that need no database: features, scorer, threshold, simulator."""

import json
import math
from dataclasses import replace

import pytest

from app.predictor import train
from app.predictor.features import FEATURE_NAMES, Facts, featurize, vector
from app.predictor.model import DEFAULT_MODEL_PATH, LinearModel, ModelFileError
from app.predictor.simulator import simulate

BASE = Facts(
    amount_paise=20_000,
    approval_threshold_paise=15_000,
    budget_paise=30_000,
    budget_used_paise=5_000,
    category="food",
    merchant_verified=True,
    local_hour=13.5,
    merchant_approved=3,
    merchant_rejected=1,
    agent_approved=5,
    agent_rejected=0,
    owner_rejections_30d=2,
)


# --- Features ------------------------------------------------------------------------------


def test_features_are_in_a_fixed_order():
    assert tuple(featurize(BASE)) == FEATURE_NAMES
    assert len(vector(BASE)) == len(FEATURE_NAMES)


def test_hour_is_a_circle():
    late, early, noon = (featurize(replace(BASE, local_hour=h)) for h in (23.5, 0.5, 12.0))

    def dist(a, b):
        return math.hypot(a["hour_sin"] - b["hour_sin"], a["hour_cos"] - b["hour_cos"])

    assert dist(late, early) < dist(late, noon) / 5


def test_unknown_category_is_other_and_no_budget_means_full():
    f = featurize(replace(BASE, category="crypto", budget_paise=None))
    assert f["category_other"] == 1.0 and f["category_food"] == 0.0
    assert f["budget_left_after"] == 1.0


def test_budget_left_is_clipped_and_counts_this_payment():
    assert featurize(BASE)["budget_left_after"] == pytest.approx(5_000 / 30_000)
    assert featurize(replace(BASE, budget_used_paise=29_000))["budget_left_after"] == 0.0


def test_no_history_is_a_neutral_half():
    f = featurize(replace(BASE, merchant_approved=0, merchant_rejected=0))
    assert f["merchant_approval_rate"] == 0.5
    assert f["merchant_decisions_log"] == 0.0


def test_facts_have_no_untrusted_text():
    assert not {"purpose", "merchant_name", "description"} & set(Facts.__dataclass_fields__)


# --- The served model ----------------------------------------------------------------------


def _model_json(**over) -> dict:
    n = len(FEATURE_NAMES)
    data = {
        "version": "t",
        "feature_names": list(FEATURE_NAMES),
        "mean": [0.0] * n,
        "std": [1.0] * n,
        "weights": [0.0] * n,
        "bias": 0.0,
        "min_threshold": 0.9,
    }
    return data | over


def test_zero_weights_score_one_half():
    assert LinearModel.from_json(_model_json()).score(BASE) == 0.5


@pytest.mark.parametrize(
    "bad",
    [
        {"feature_names": list(reversed(FEATURE_NAMES))},  # weights would hit wrong features
        {"std": [0.0] * len(FEATURE_NAMES)},
        {"weights": [0.0]},
        {"min_threshold": 0.3},
        {"min_threshold": 1.0},
    ],
)
def test_malformed_model_files_are_refused(bad):
    with pytest.raises(ModelFileError):
        LinearModel.from_json(_model_json(**bad))


def test_extreme_scores_dont_overflow():
    n = len(FEATURE_NAMES)
    for bias in (1e4, -1e4):
        s = LinearModel.from_json(_model_json(bias=bias, weights=[0.0] * n)).score(BASE)
        assert 0.0 <= s <= 1.0


def test_contributions_explain_the_score_exactly():
    m = LinearModel.load()
    z = m.bias + sum(m.contributions(BASE).values())
    assert 1 / (1 + math.exp(-z)) == pytest.approx(m.score(BASE), abs=1e-12)


def test_pure_python_scorer_matches_scikit_learn():
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    examples = simulate(seed=3, owners=20, days=60)
    x = [vector(e.facts) for e in examples]
    y = [e.label for e in examples]
    scaler = StandardScaler().fit(x)
    lr = LogisticRegression(max_iter=2000).fit(scaler.transform(x), y)
    model = train.to_model(lr, scaler, 0.9, {})
    theirs = lr.predict_proba(scaler.transform(x))[:, 1]
    assert max(abs(model.score(e.facts) - t) for e, t in zip(examples, theirs, strict=True)) < 1e-9


def test_committed_model_file_is_valid_and_labelled_synthetic():
    data = json.loads(DEFAULT_MODEL_PATH.read_text(encoding="utf-8"))
    m = LinearModel.from_json(data)
    assert m.card["target_precision"] == train.TARGET_PRECISION
    assert "synthetic" in m.card["data"]
    assert m.min_threshold >= 0.5


# --- Threshold choice ----------------------------------------------------------------------


def test_lower_bound_is_pessimistic_and_tightens_with_more_data():
    assert train.wilson_lower(8, 8) < 0.9  # 8/8 isn't proof of ≥ 90%
    assert train.wilson_lower(950, 1000) > train.wilson_lower(95, 100) > 0.85


def test_threshold_needs_enough_evidence():
    # 20 perfect examples are fewer than MIN_AUTO: no threshold.
    assert train.choose_threshold([0.99] * 20, [1] * 20) is None


def test_threshold_is_the_lowest_that_stays_on_target():
    # 200 approvals scoring high, then a mix scoring lower.
    scores = [0.95] * 200 + [0.6] * 100
    labels = [1] * 200 + [1, 0] * 50
    assert train.choose_threshold(scores, labels) == 0.95


def test_served_threshold_rounds_up():
    assert train.served_threshold(0.853) == 0.86
    assert train.served_threshold(0.86) == 0.86
    assert train.served_threshold(0.2) == 0.5


def test_metrics_at_threshold():
    m = train.at_threshold([0.9, 0.8, 0.3, 0.95], [1, 0, 1, 1], 0.8)
    assert (m.auto, m.wrong) == (3, 1)
    assert m.precision == pytest.approx(2 / 3)
    assert m.recall == pytest.approx(2 / 3)
    assert m.coverage == 0.75


# --- Simulator -----------------------------------------------------------------------------


def test_simulator_is_reproducible_and_in_time_order():
    a, b = simulate(seed=5, owners=10, days=30), simulate(seed=5, owners=10, days=30)
    assert a == b
    assert [e.at for e in a] == sorted(e.at for e in a)


def test_simulated_history_only_counts_earlier_decisions():
    examples = simulate(seed=5, owners=10, days=60)
    first = {}
    for e in examples:
        first.setdefault(e.owner, e)
    for e in first.values():  # an owner's first request has no history at all
        f = e.facts
        assert f.merchant_approved == f.merchant_rejected == f.agent_approved == 0
        assert f.owner_rejections_30d == 0


def test_simulated_requests_are_all_in_the_approval_zone():
    for e in simulate(seed=5, owners=10, days=60):
        f = e.facts
        assert f.amount_paise > f.approval_threshold_paise
        if f.budget_paise is not None:
            assert f.budget_used_paise + f.amount_paise <= f.budget_paise
