"""Policy Compiler: English mandate → a validated Policy, proposed for the owner to confirm.

    mandate ─► LLM (proposes JSON) ─► strict checks ─► CompileResult ─► stored as DRAFT
                     ▲                     │ invalid
                     └── one retry ◄───────┘ (then rejected: nothing stored)

The LLM never decides anything (CLAUDE.md rule 1). Its answer passes these checks in code:
  1. it is a JSON object with exactly policy / assumed / not_enforced;
  2. `policy` passes Policy.parse, the same strict check the engine relies on (integer paise,
     no unknown fields, threshold below max, real timezone...);
  3. every merchant id exists;
  4. there is a spending cap (a budget or a per-payment max): a mandate that sets no cap
     ("spend whatever you need") is refused, so an over-broad policy can't come out of a
     vague sentence or a model mistake. The cap must also be STATED in the mandate (code checks
     the amount against the text), because the model will otherwise make one up.
Then code (not the LLM) works out what is assumed and writes the summary.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.compiler.grounding import ungrounded_paths, unused_mentions
from app.compiler.llm import LLM
from app.compiler.prompt import (
    OUTPUT_SCHEMA,
    SYSTEM,
    MerchantInfo,
    build_retry_message,
    build_user_message,
)
from app.compiler.summary import describe, warnings
from app.policy.model import Policy

MAX_MANDATE_CHARS = 1000
MAX_ATTEMPTS = 2  # decision D: one retry with the problems listed, then reject


class InvalidMandate(Exception):
    """The mandate text itself is unusable (empty or too long). The LLM isn't called."""


class CompileRejected(Exception):
    """The LLM's output failed the checks (twice). Nothing is stored."""

    def __init__(self, problems: list[str], attempts: int, not_enforced: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems
        self.attempts = attempts
        self.not_enforced = not_enforced


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    policy: dict
    assumed: Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=30)]
    not_enforced: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=10)]


@dataclass
class CompileResult:
    policy: Policy
    assumed: set[str]
    not_enforced: list[str]
    summary: list[str]
    warnings: list[str]
    attempts: int
    first_try_valid: bool
    llm_assumed: set[str] = field(default_factory=set)
    code_assumed: set[str] = field(default_factory=set)


def _paths_in(policy: Policy) -> set[str]:
    """Every path that `assumed` may name for this policy (others are ignored)."""
    paths: set[str] = {"timezone"}
    if policy.budget is not None:
        paths |= {"budget.amount_paise", "budget.period"}
        if policy.budget.categories:
            paths.add("budget.categories")
    for name in ("approval_threshold_paise", "per_txn_max_paise"):
        if getattr(policy, name) is not None:
            paths.add(name)
    for i in range(len(policy.time_windows.deny)):
        paths |= {f"time_windows.deny[{i}].from", f"time_windows.deny[{i}].to"}
    if policy.merchants.allow_verified_only:
        paths.add("merchants.allow_verified_only")
    if policy.merchants.deny_ids:
        paths.add("merchants.deny_ids")
    return paths


def check_answer(raw: str, merchant_ids: set[int]) -> tuple[Policy, _Answer]:
    """Steps 1–4 above. Raises ValueError with a list of problems (for the retry prompt)."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError(["the answer is not valid JSON"]) from None
    try:
        answer = _Answer.model_validate(data)
    except ValidationError as exc:
        raise ValueError([_fmt(e) for e in exc.errors()]) from None
    try:
        policy = Policy.parse(answer.policy)
    except ValidationError as exc:
        raise ValueError([_fmt(e, prefix="policy") for e in exc.errors()]) from None
    problems = []
    if any(w.tz is not None for w in policy.time_windows.deny):
        # The compiler never offers a per-window timezone; one would silently move the window.
        problems.append("time_windows.deny: a per-window 'tz' is not allowed; use 'timezone'")
    unknown = [i for i in policy.merchants.deny_ids if i not in merchant_ids]
    if unknown:
        problems.append(f"merchants.deny_ids: unknown merchant ids {unknown}")
    if policy.budget is None and policy.per_txn_max_paise is None:
        problems.append("no spending cap: the mandate must set a budget or a per-payment maximum")
    if problems:
        raise ValueError(problems)
    return policy, answer


def _fmt(error: dict, prefix: str = "") -> str:
    """Where and what, never the value. Our own validators can quote it (e.g. "unknown
    timezone 'X'"), so quoted parts are blanked; a location can be a key the LLM made up, so
    each part is cut short. Pydantic's built-in messages don't include the input."""
    loc = ".".join(str(p)[:40] for p in (prefix, *error["loc"]) if p != "")
    msg = re.sub(r"'[^']*'", "'...'", error["msg"])
    return f"{loc or 'answer'}: {msg[:120]}"


async def compile_mandate(
    llm: LLM, mandate: str, merchants: Sequence[MerchantInfo]
) -> CompileResult:
    """Ask the LLM, check strictly, retry once, then accept or reject. Stores nothing."""
    mandate = mandate.strip()
    if not mandate or len(mandate) > MAX_MANDATE_CHARS:
        raise InvalidMandate(f"the mandate must be 1-{MAX_MANDATE_CHARS} characters")
    names = {m.id: m.name for m in merchants}
    user = build_user_message(mandate, merchants)
    problems: list[str] = []
    not_enforced: list[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = await llm.generate_json(SYSTEM, user, OUTPUT_SCHEMA)
        try:
            policy, answer = check_answer(raw, set(names))
        except ValueError as exc:
            problems = list(exc.args[0])
            not_enforced = _not_enforced_from(raw)
            user = (
                build_user_message(mandate, merchants) + "\n\n" + build_retry_message(raw, problems)
            )
            continue
        allowed = _paths_in(policy)
        llm_assumed = set(answer.assumed) & allowed
        code_assumed = ungrounded_paths(policy, mandate, names) & allowed
        if not _has_stated_cap(policy, code_assumed):
            problems = [_NO_STATED_CAP]
            not_enforced = answer.not_enforced
            user = (
                build_user_message(mandate, merchants) + "\n\n" + build_retry_message(raw, problems)
            )
            continue
        assumed = llm_assumed | code_assumed
        return CompileResult(
            policy=policy,
            assumed=assumed,
            not_enforced=answer.not_enforced,
            summary=describe(policy, assumed, names),
            warnings=unused_mentions(policy, mandate, names) + warnings(policy),
            attempts=attempt,
            first_try_valid=attempt == 1,
            llm_assumed=llm_assumed,
            code_assumed=code_assumed,
        )
    raise CompileRejected(problems, MAX_ATTEMPTS, not_enforced)


_NO_STATED_CAP = (
    "no spending cap is stated in the mandate: the budget or per-payment maximum must use an "
    "amount the owner actually wrote; never invent one"
)


def _has_stated_cap(policy: Policy, code_assumed: set[str]) -> bool:
    """Rule 4, checked against the owner's words (DESIGN D5.10). check_answer() only sees that
    SOME cap exists; the live eval showed the LLM invents one ("hello" → ₹1,000 a month). A cap
    counts only if code finds its AMOUNT in the text (budget or per-payment maximum). The period
    isn't required: "₹400 a weak" (typo) is a real cap; a guessed period is still shown to the
    owner as assumed."""
    budget_stated = policy.budget is not None and "budget.amount_paise" not in code_assumed
    max_stated = policy.per_txn_max_paise is not None and "per_txn_max_paise" not in code_assumed
    return budget_stated or max_stated


def _not_enforced_from(raw: str) -> list[str]:
    """Best effort: keep the "can't enforce" list from a rejected answer, for the owner."""
    try:
        items = json.loads(raw).get("not_enforced", [])
    except (ValueError, AttributeError):
        return []
    if not isinstance(items, list):
        return []
    return [i[:200] for i in items if isinstance(i, str)][:10]
