"""Which compiled values are NOT backed by the owner's own words? (decision B, DESIGN D5.2)

The LLM is asked to list the values it assumed, but we don't rely on it admitting its own
guesses. This module checks every value against the mandate text with plain code: an amount
must appear in the text as a number, a time as a time, a period as a word like "week", and so
on. Anything not found is marked **assumed** in the summary, so the owner looks at it before
confirming. It catches, for example, a ×10 paise mistake (Rs 300 → 300000 paise) and "06:00"
in "never after midnight".

Errors are meant to go one way: an unusual wording can make a correct value look assumed
(the owner sees an extra "assumed" label), but a value the text doesn't contain is never
treated as stated.
"""

import re
from decimal import Decimal, InvalidOperation

from app.policy.engine import rupees
from app.policy.model import Policy

DEFAULT_TIMEZONE = "Asia/Kolkata"

_MULTIPLIERS = {
    "k": 1_000,
    "thousand": 1_000,
    "hazaar": 1_000,
    "hazar": 1_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "lac": 100_000,
    "crore": 10_000_000,
}
_NUMBER = re.compile(
    r"(?<!\d)(\d[\d,]*(?:\.\d+)?)\s*(?:(k|thousand|hazaar|hazar|lakhs?|lac|crore)\b)?",
    re.IGNORECASE,
)

_UNITS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen "
        "fourteen fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_TENS = {
    w: 10 * i
    for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split())
    if w != "_"
}
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000}


def amounts_in(text: str) -> set[int]:
    """Every amount the text mentions, in paise (digits, "1.5k", "two hundred", "a lakh")."""
    found: set[int] = set()
    for digits, unit in _NUMBER.findall(text):
        try:
            value = Decimal(digits.replace(",", ""))
        except InvalidOperation:
            continue
        value *= _MULTIPLIERS.get(unit.lower(), 1) if unit else 1
        paise = value * 100
        if paise == paise.to_integral_value():
            found.add(int(paise))
    found |= {v * 100 for v in _word_numbers(text)}
    return found


def _word_numbers(text: str) -> set[int]:
    """Numbers written in words: "two hundred", "fifty", "a lakh", "one thousand five hundred"."""
    values: set[int] = set()
    total = current = 0
    in_number = False
    for word in [*re.findall(r"[a-z]+", text.lower()), "."]:
        if word in _UNITS:
            current += _UNITS[word]
            in_number = True
        elif word in _TENS:
            current += _TENS[word]
            in_number = True
        elif word in _SCALES and (in_number or word != "hundred"):
            scale = _SCALES[word]
            if scale == 100:
                current = (current or 1) * 100
            else:
                total += (current or 1) * scale
                current = 0
            in_number = True
        elif word == "a" and not in_number:
            continue  # "a lakh", "a thousand": handled by `current or 1`
        elif word == "and" and in_number:
            continue
        else:
            if in_number:
                values.add(total + current)
            total = current = 0
            in_number = False
    return values - {0}


_AMPM = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s*([ap])\.?\s?m\b\.?", re.IGNORECASE)
# "1 to 5 am", "9-11 pm", "between 1 and 5 am": the first time shares the second's am/pm.
_AMPM_RANGE = re.compile(
    r"\b(\d{1,2})(?::([0-5]\d))?\s*(?:-|–|to|and|se)\s*\d{1,2}(?::[0-5]\d)?\s*([ap])\.?\s?m\b",
    re.IGNORECASE,
)
_H24 = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")


def times_in(text: str) -> set[str]:
    """Every clock time the text mentions, as "HH:MM"."""
    found: set[str] = set()
    for hour, minute, ap in [*_AMPM.findall(text), *_AMPM_RANGE.findall(text)]:
        h = int(hour)
        if not 1 <= h <= 12:
            continue
        h = h % 12 + (12 if ap.lower() == "p" else 0)
        found.add(f"{h:02d}:{minute or '00'}")
    for hour, minute in _H24.findall(text):
        found.add(f"{int(hour):02d}:{minute}")
    lowered = text.lower()
    if "midnight" in lowered:
        found.add("00:00")
    if re.search(r"\b(noon|midday)\b", lowered):
        found.add("12:00")
    return found


_PERIOD_WORDS = {
    "day": r"\b(day|days|daily|today|per day|a day|roz|rozana|din)\b",
    "week": r"\b(week|weeks|weekly|hafte|hafta|hafteh)\b",
    "month": r"\b(month|months|monthly|mahina|mahine|mahiney)\b",
}
_CATEGORY_WORDS = {
    "food": r"\b(food|meals?|lunch|dinner|breakfast|snacks?|eat|eating|khana|chai|coffee)\b",
    "groceries": r"\b(grocery|groceries|kirana)\b",
    "electronics": r"\b(electronics?|gadgets?)\b",
    "travel": r"\b(travel|cabs?|taxis?|trains?|flights?|bus|auto)\b",
}
_VERIFIED_WORDS = r"\b(verified|unverified|unknown|known|know|trusted|untrusted|random|shady|new)\b"


def ungrounded_paths(policy: Policy, text: str, merchant_names: dict[int, str]) -> set[str]:
    """Paths of values in `policy` that the mandate `text` doesn't actually state."""
    lowered = text.lower()
    amounts = amounts_in(text)
    times = times_in(text)
    out: set[str] = set()

    if policy.budget is not None:
        if policy.budget.amount_paise not in amounts:
            out.add("budget.amount_paise")
        if not re.search(_PERIOD_WORDS[policy.budget.period], lowered):
            out.add("budget.period")
        for cat in policy.budget.categories:
            pattern = _CATEGORY_WORDS.get(cat, rf"\b{re.escape(cat.lower())}\b")
            if not re.search(pattern, lowered):
                out.add("budget.categories")
    for name in ("approval_threshold_paise", "per_txn_max_paise"):
        value = getattr(policy, name)
        if value is not None and value not in amounts:
            out.add(name)
    for i, w in enumerate(policy.time_windows.deny):
        if w.from_.strftime("%H:%M") not in times:
            out.add(f"time_windows.deny[{i}].from")
        if w.to.strftime("%H:%M") not in times:
            out.add(f"time_windows.deny[{i}].to")
    if policy.merchants.allow_verified_only and not re.search(_VERIFIED_WORDS, lowered):
        out.add("merchants.allow_verified_only")
    for mid in policy.merchants.deny_ids:
        name = merchant_names.get(mid)
        if name is None or name.lower() not in lowered:
            out.add("merchants.deny_ids")
    if policy.timezone != DEFAULT_TIMEZONE:
        city = policy.timezone.rsplit("/", 1)[-1].replace("_", " ").lower()
        if city not in lowered and policy.timezone.lower() not in lowered:
            out.add("timezone")
    return out


# --- The other direction: rules the text mentions but the policy doesn't have ---------------
# ungrounded_paths() checks "is every value in the policy backed by the text?". That can't see
# a rule the LLM simply DROPPED (e.g. the night block): the policy is then valid, nothing is
# assumed, and it's looser than the mandate. These checks look for mentions in the text that
# no rule uses, and warn the owner before they confirm (SPEC §11, "over-broad policy").

_CURRENCY_AMOUNT = re.compile(
    r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*(?:\.\d+)?)\s*(?:(k|thousand|lakhs?|lac|crore)\b)?"
    r"|(?<!\d)(\d[\d,]*(?:\.\d+)?)\s*(?:(k|thousand|lakhs?|lac|crore)\b\s*)?(?:rupees|rs\b|/-)"
    r"|(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?|lac|crore)\b",
    re.IGNORECASE,
)
_NIGHT = r"\b(night|midnight|raat|late|evening|morning)\b"


def money_mentions(text: str) -> set[int]:
    """Amounts written as money ("₹300", "Rs 300", "300 rupees", "1.5k"), in paise. Bare
    numbers ("3 orders", "2 hours") are left out, so they don't cause false warnings."""
    found: set[int] = set()
    for match in _CURRENCY_AMOUNT.finditer(text):
        found |= amounts_in(match.group(0))
    return found


def unused_mentions(policy: Policy, text: str, merchant_names: dict[int, str]) -> list[str]:
    """Warnings for things the owner wrote that no rule in the policy uses."""
    lowered = text.lower()
    out: list[str] = []
    used = {
        policy.budget.amount_paise if policy.budget else None,
        policy.approval_threshold_paise,
        policy.per_txn_max_paise,
    }
    for paise in sorted(money_mentions(text) - used):
        out.append(f"Your text mentions {rupees(paise)}, but no rule uses it.")
    if not policy.time_windows.deny and (times_in(text) or re.search(_NIGHT, lowered)):
        out.append("Your text mentions a time of day, but there is no time-based rule.")
    for mid, name in merchant_names.items():
        if name.lower() in lowered and mid not in policy.merchants.deny_ids:
            out.append(f"Your text mentions {name}, but there is no rule about it.")
    if policy.budget is not None and not policy.budget.categories:
        # Merchant names out first: "Chai Corner" is a merchant, not a mention of food.
        without_names = lowered
        for name in merchant_names.values():
            without_names = without_names.replace(name.lower(), " ")
        for cat, pattern in _CATEGORY_WORDS.items():
            if re.search(pattern, without_names):
                out.append(f"Your text mentions {cat}, but the cap applies to every category.")
                break
    if not policy.merchants.allow_verified_only and re.search(_VERIFIED_WORDS, lowered):
        out.append("Your text mentions known/verified merchants, but unverified ones are allowed.")
    return out
