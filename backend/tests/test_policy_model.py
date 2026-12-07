"""The policy format rejects anything vague, mistyped or contradictory."""

import pytest
from pydantic import ValidationError

from app.policy.model import Policy

GOOD = {
    "budget": {"amount_paise": 30_000, "period": "week", "categories": ["food"]},
    "approval_threshold_paise": 15_000,
    "per_txn_max_paise": 50_000,
    "time_windows": {"deny": [{"from": "00:00", "to": "06:00", "tz": "Asia/Kolkata"}]},
    "merchants": {"allow_verified_only": True, "deny_ids": []},
}


def with_change(path: str, value):
    import copy

    data = copy.deepcopy(GOOD)
    *parents, last = path.split(".")
    node = data
    for p in parents:
        node = node[p]
    node[last] = value
    return data


def test_spec_example_parses_and_round_trips():
    policy = Policy.parse(GOOD)
    assert Policy.parse(policy.to_json()) == policy
    assert policy.to_json()["time_windows"]["deny"][0]["from"] == "00:00:00"


@pytest.mark.parametrize(
    "path, value",
    [
        ("approval_threshold_paise", 150.0),  # float
        ("approval_threshold_paise", "15000"),  # string
        ("approval_threshold_paise", True),  # bool
        ("approval_threshold_paise", 0),
        ("approval_threshold_paise", -1),
        ("budget.amount_paise", 300.5),
        ("budget.period", "fortnight"),
        ("budget.categories", "food"),  # must be a list
        ("timezone", "Mars/Olympus"),
        ("merchants.deny_ids", [1.5]),
        ("per_txn_max_paise", 10_000),  # below the approval threshold: contradictory
    ],
)
def test_bad_values_are_rejected(path, value):
    with pytest.raises(ValidationError):
        Policy.parse(with_change(path, value))


def test_unknown_field_is_rejected():
    # A typo must not silently become "no rule".
    with pytest.raises(ValidationError, match="per_txn_max"):
        Policy.parse({**GOOD, "per_txn_max": 1})


def test_empty_time_window_is_rejected():
    with pytest.raises(ValidationError, match="must differ"):
        Policy.parse({"time_windows": {"deny": [{"from": "10:00", "to": "10:00"}]}})


def test_bad_window_timezone_is_rejected():
    with pytest.raises(ValidationError, match="unknown timezone"):
        Policy.parse({"time_windows": {"deny": [{"from": "01:00", "to": "02:00", "tz": "Nope/X"}]}})


def test_empty_policy_is_valid():
    assert Policy.parse({}).budget is None
