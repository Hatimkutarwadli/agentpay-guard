"""Scoring the compiler against the eval set (backend/evals/). Pure functions, no I/O.

Metrics (README "Policy Compiler accuracy"):
- exact match: the compiled policy equals the expected one after both are canonicalised
  (Policy.parse fills defaults; lists are sorted). For a must-reject mandate, "exact" means
  it was rejected.
- field-level precision / recall / F1, over the fields that differ from an empty policy
  (so trivially-right defaults don't inflate the score). A rejected answer predicts no fields.
- first-try valid rate: of the mandates that should compile, how often the LLM's first answer
  passed every check (no retry needed).
- correct-reject rate: of the must-reject mandates, how many were rejected.
- assumed recall: of the values the eval marks as assumed, how many the result marked.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.policy.model import Policy


def canonical(policy_json: dict) -> dict:
    data = Policy.parse(policy_json).to_json()
    if data.get("budget"):
        data["budget"]["categories"] = sorted(data["budget"]["categories"])
    data["merchants"]["deny_ids"] = sorted(data["merchants"]["deny_ids"])
    data["time_windows"]["deny"] = sorted(
        data["time_windows"]["deny"], key=lambda w: (w["from"], w["to"])
    )
    return data


def leaves(data: Any, prefix: str = "") -> set[tuple[str, str]]:
    """Flatten to (path, value) pairs. A list is one value (order already canonical)."""
    if isinstance(data, dict):
        out: set[tuple[str, str]] = set()
        for k, v in data.items():
            out |= leaves(v, f"{prefix}.{k}" if prefix else k)
        return out
    return {(prefix, json.dumps(data, sort_keys=True))}


_EMPTY = leaves(canonical({}))


def set_fields(policy_json: dict | None) -> set[tuple[str, str]]:
    return set() if policy_json is None else leaves(canonical(policy_json)) - _EMPTY


@dataclass
class ItemResult:
    id: str
    expected: dict | None
    got: dict | None  # None = rejected (or LLM error)
    error: str | None = None  # "rejected: ..." or "llm: ..."
    first_try_valid: bool = False
    assumed_expected: set[str] = field(default_factory=set)
    assumed_got: set[str] = field(default_factory=set)
    not_enforced_min: int = 0
    not_enforced_got: int = 0

    @property
    def llm_error(self) -> bool:
        return bool(self.error and self.error.startswith("llm"))

    @property
    def rejected(self) -> bool:
        """Rejected by the compiler's checks (an LLM outage is not a rejection)."""
        return self.got is None and not self.llm_error

    @property
    def exact(self) -> bool:
        if self.llm_error:
            return False
        if self.expected is None:
            return self.got is None
        return self.got is not None and canonical(self.got) == canonical(self.expected)


@dataclass
class Report:
    n: int
    exact: float | None
    precision: float
    recall: float
    f1: float
    first_try_valid: float | None
    correct_reject: float | None
    false_reject: int
    assumed_recall: float | None
    not_enforced_ok: float | None
    llm_errors: int

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _rate(num: int, den: int) -> float | None:
    """None ("n/a") when there is nothing to measure, never a misleading 100%."""
    return round(num / den, 3) if den else None


def score(items: list[ItemResult]) -> Report:
    tp = fp = fn = 0
    for it in items:
        want, got = set_fields(it.expected), set_fields(it.got)
        tp += len(want & got)
        fp += len(got - want)
        fn += len(want - got)
    precision, recall = _rate(tp, tp + fp) or 0.0, _rate(tp, tp + fn) or 0.0
    f1 = round(2 * precision * recall / (precision + recall), 3) if precision + recall else 0.0
    must_reject = [it for it in items if it.expected is None]
    must_pass = [it for it in items if it.expected is not None]
    with_assumed = [it for it in must_pass if it.assumed_expected and it.got is not None]
    with_unsupported = [it for it in items if it.not_enforced_min]
    return Report(
        n=len(items),
        exact=_rate(sum(it.exact for it in items), len(items)),
        precision=precision,
        recall=recall,
        f1=f1,
        first_try_valid=_rate(sum(it.first_try_valid for it in must_pass), len(must_pass)),
        correct_reject=_rate(sum(it.rejected for it in must_reject), len(must_reject)),
        false_reject=sum(it.rejected for it in must_pass),
        assumed_recall=_rate(
            sum(len(it.assumed_expected & it.assumed_got) for it in with_assumed),
            sum(len(it.assumed_expected) for it in with_assumed),
        ),
        not_enforced_ok=_rate(
            sum(it.not_enforced_got >= it.not_enforced_min for it in with_unsupported),
            len(with_unsupported),
        ),
        llm_errors=sum(it.llm_error for it in items),
    )
