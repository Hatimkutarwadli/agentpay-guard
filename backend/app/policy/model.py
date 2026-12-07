"""The policy format: strict, so nothing vague or surprising can be stored.

`strict=True` means no silent type coercion: `150.0` or `"150"` for an amount is an error,
not 150. `extra="forbid"` means a typo like `per_txn_max` (missing `_paise`) is an error
instead of a silently ignored rule. In Phase 5 an LLM writes these, and anything it
gets wrong must be *rejected*, never half-applied.
"""

import json
from datetime import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Paise = Annotated[int, Field(strict=True, gt=0)]
# Times come from JSON as "HH:MM" strings, so these two fields allow string parsing.
ClockTime = Annotated[time, Field(strict=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Budget(_Strict):
    amount_paise: Paise
    period: Literal["day", "week", "month"]
    # Allowed merchant categories. Empty = any category.
    categories: tuple[str, ...] = ()


class TimeWindow(_Strict):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, populate_by_name=True)

    from_: ClockTime = Field(alias="from")  # inclusive
    to: ClockTime  # exclusive; may be "earlier" than from: the window crosses midnight
    tz: str | None = None  # defaults to the policy's timezone

    @model_validator(mode="after")
    def _not_empty(self) -> "TimeWindow":
        if self.from_ == self.to:
            raise ValueError("time window 'from' and 'to' must differ")
        return self


class TimeWindows(_Strict):
    deny: tuple[TimeWindow, ...] = ()


class MerchantRules(_Strict):
    allow_verified_only: bool = False
    deny_ids: tuple[Annotated[int, Field(strict=True, gt=0)], ...] = ()


class Policy(_Strict):
    budget: Budget | None = None
    approval_threshold_paise: Paise | None = None
    per_txn_max_paise: Paise | None = None
    time_windows: TimeWindows = TimeWindows()
    merchants: MerchantRules = MerchantRules()
    timezone: str = "Asia/Kolkata"

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        _check_tz(v)
        return v

    @model_validator(mode="after")
    def _consistent(self) -> "Policy":
        for w in self.time_windows.deny:
            if w.tz is not None:
                _check_tz(w.tz)
        if (
            self.approval_threshold_paise is not None
            and self.per_txn_max_paise is not None
            and self.approval_threshold_paise >= self.per_txn_max_paise
        ):
            raise ValueError("approval_threshold_paise must be below per_txn_max_paise")
        return self

    def to_json(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)

    @classmethod
    def parse(cls, data: object) -> "Policy":
        """The one way to build a Policy from outside data (API body, DB JSONB, LLM output).

        Validates in JSON mode: JSON has no tuples or time objects, so lists and "HH:MM"
        strings are accepted where expected, while strict typing still rejects 150.0, "150"
        and true for amounts.
        """
        return cls.model_validate_json(json.dumps(data))


def _check_tz(name: str) -> None:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown timezone {name!r}") from exc
