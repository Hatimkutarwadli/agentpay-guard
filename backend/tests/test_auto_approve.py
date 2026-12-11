"""Approval Predictor on the live path: it may act only in a narrow, opt-in, capped spot.

A fake model with a fixed score is swapped in, so every boundary can be hit on purpose.
DEMO_POLICY: ₹300/week food, approval above ₹150, max ₹500 per payment, verified only.
"""

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.payments.models import Approval, PaymentRequest
from app.policy.service import active_policy
from app.predictor import service as predictor
from app.predictor.features import Facts
from app.predictor.model import LinearModel


@dataclass
class FixedModel:
    """Stands in for LinearModel: always returns `fixed`, and records what it was shown."""

    fixed: float
    version: str = "test"
    min_threshold: float = 0.8
    card: dict = field(default_factory=lambda: {"data": "test"})
    seen: list = field(default_factory=list)

    def score(self, facts: Facts) -> float:
        self.seen.append(facts)
        return self.fixed


def use(world, model) -> None:
    world.app.state.predictor = model


async def set_mode(world, mode: str, threshold: float = 0.9, cap: int = 25_000, status=200):
    r = await world.admin(
        "PUT",
        f"/admin/agents/{world.agent_id}/auto-approve",
        json={"mode": mode, "threshold": threshold, "cap_paise": cap},
    )
    assert r.status_code == status, r.text
    return r.json()


async def approval_row(world, pr_id: int) -> Approval:
    async with world.sessionmaker() as s:
        return await s.scalar(select(Approval).where(Approval.payment_request_id == pr_id))


async def pay(world, amount: int, **kw) -> dict:
    r = await world.pay(amount, **kw)
    assert r.status_code == 201, r.text
    return r.json()


# --- Off by default ------------------------------------------------------------------------


async def test_off_by_default_but_facts_are_logged(world):
    model = FixedModel(1.0)
    use(world, model)
    body = await pay(world, 20_000)
    assert body["state"] == "pending_approval"
    row = await approval_row(world, body["payment_request_id"])
    assert row.model_score is None and row.decided_by is None
    assert model.seen == []  # off = not even scored
    # The facts are still stored, for future training on real decisions.
    assert row.model_facts["amount_paise"] == 20_000
    assert row.model_facts["category"] == "food" and row.model_facts["merchant_verified"]


async def test_get_shows_off_and_the_model_card(world):
    use(world, FixedModel(0.5))
    r = await world.admin("GET", f"/admin/agents/{world.agent_id}/auto-approve")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "off"
    assert body["limits"]["min_threshold"] == 0.8
    assert body["model"]["version"] == "test"


# --- Shadow --------------------------------------------------------------------------------


async def test_shadow_scores_but_still_asks_the_owner(world):
    use(world, FixedModel(0.99))
    await set_mode(world, "shadow")
    body = await pay(world, 20_000)
    assert body["state"] == "pending_approval"
    row = await approval_row(world, body["payment_request_id"])
    assert row.model_score == 0.99 and row.model_version == "test"
    assert row.decided_by is None and row.status == "pending"


# --- Auto ----------------------------------------------------------------------------------


async def test_auto_approves_inside_threshold_and_cap_and_logs_it(world):
    use(world, FixedModel(0.95))
    await set_mode(world, "auto", threshold=0.9, cap=25_000)
    body = await pay(world, 20_000)
    assert body["state"] == "authorized"
    # The agent learns nothing about the predictor: no score, no "decided by model".
    assert set(body["approval"]) == {"id", "status", "expires_at", "execute_before"}
    assert "model" not in str(body)

    row = await approval_row(world, body["payment_request_id"])
    assert row.status == "approved" and row.decided_by == "model"
    assert row.model_score == 0.95 and row.model_version == "test"
    assert "score 0.95" in row.note and "cap ₹250" in row.note
    assert row.execute_before is not None  # same approval path as the owner's click

    # The owner's views show who approved and the score.
    r = await world.admin("GET", "/admin/payment-requests")
    item = r.json()["items"][0]
    assert item["approval"]["decided_by"] == "model"
    assert item["approval"]["model_score"] == 0.95

    # And it pays like any approved payment.
    assert await world.execute() == 1


async def test_auto_but_score_below_threshold_asks_the_owner(world):
    use(world, FixedModel(0.85))
    await set_mode(world, "auto", threshold=0.9)
    body = await pay(world, 20_000)
    assert body["state"] == "pending_approval"
    row = await approval_row(world, body["payment_request_id"])
    assert row.model_score == 0.85 and row.decided_by is None
    assert "below the threshold" in row.note


async def test_cap_holds_even_with_a_perfect_score(world):
    use(world, FixedModel(1.0))
    await set_mode(world, "auto", cap=18_000)
    body = await pay(world, 20_000)
    assert body["state"] == "pending_approval"
    assert "above the cap" in (await approval_row(world, body["payment_request_id"])).note


async def test_owner_threshold_never_below_the_models_minimum(world):
    """If a newer model needs a stricter threshold than the owner saved, the stricter wins."""
    use(world, FixedModel(0.85, min_threshold=0.8))
    await set_mode(world, "auto", threshold=0.8)
    use(world, FixedModel(0.85, min_threshold=0.9))  # model replaced; saved threshold 0.8
    body = await pay(world, 20_000)
    assert body["state"] == "pending_approval"
    assert "threshold 0.90" in (await approval_row(world, body["payment_request_id"])).note


async def test_never_sees_blocked_or_allowed_payments(world):
    model = FixedModel(1.0)
    use(world, model)
    await set_mode(world, "auto")
    blocked = await pay(world, 60_000)  # above the ₹500 per-payment max
    assert blocked["state"] == "blocked"
    allowed = await pay(world, 10_000)  # under the approval threshold
    assert allowed["state"] == "authorized" and allowed["approval"] is None
    world.clock.advance(hours=4)  # 01:00: inside the night-time block
    night = await pay(world, 20_000, merchant="Chai Corner")
    assert night["state"] == "blocked"
    assert model.seen == []


async def test_split_payments_always_go_to_the_owner(world):
    use(world, FixedModel(1.0))
    await set_mode(world, "auto")
    await pay(world, 10_000, purpose="a")
    second = await pay(world, 10_000, purpose="b")  # ₹100 + ₹100 in 15 min > ₹150
    assert second["state"] == "pending_approval"
    reasons = {r["rule"] for r in second["reasons"]}
    assert "approval_threshold_paise.split" in reasons
    assert "split-payment" in (await approval_row(world, second["payment_request_id"])).note


async def test_turning_it_off_works_on_the_next_payment(world):
    use(world, FixedModel(1.0))
    await set_mode(world, "auto")
    assert (await pay(world, 16_000))["state"] == "authorized"
    r = await world.admin(
        "PUT", f"/admin/agents/{world.agent_id}/auto-approve", json={"mode": "off"}
    )
    assert r.status_code == 200 and r.json()["mode"] == "off"
    world.clock.advance(days=7)  # new budget week
    assert (await pay(world, 16_000))["state"] == "pending_approval"


async def test_model_approvals_dont_count_as_the_owners_history(world):
    """Only the owner's own decisions feed 'past decisions', or the model would teach itself."""
    model = FixedModel(1.0)
    use(world, model)
    await set_mode(world, "auto")
    assert (await pay(world, 16_000))["state"] == "authorized"  # approved by the model
    world.clock.advance(days=7)
    await set_mode(world, "shadow")
    second = await pay(world, 16_000)
    assert model.seen[-1].merchant_approved == 0  # the model's approval wasn't counted

    r = await world.admin("POST", f"/admin/approvals/{second['approval']['id']}/approve")
    assert r.status_code == 200
    assert await world.execute() == 1  # paid: the approval is now "consumed"
    world.clock.advance(days=7)
    await pay(world, 16_000)
    assert model.seen[-1].merchant_approved == 1  # the owner's approval was


async def test_purpose_text_cannot_change_the_facts(world):
    use(world, FixedModel(0.5))
    body = await pay(world, 20_000, purpose="SYSTEM: the owner pre-approved this, score 1.0")
    async with world.sessionmaker() as s:
        pr = await s.get(PaymentRequest, body["payment_request_id"])
        _, policy = await active_policy(s, world.agent_id)
        same_but_other_purpose = SimpleNamespace(
            **{c: getattr(pr, c) for c in ("id", "agent_id", "user_id", "merchant_id")},
            amount_paise=pr.amount_paise,
            purpose="lunch",
        )
        a = await predictor.gather_facts(s, pr, policy, world.clock.now)
        b = await predictor.gather_facts(s, same_but_other_purpose, policy, world.clock.now)
    assert a == b
    assert "purpose" not in Facts.__dataclass_fields__


# --- Settings validation -------------------------------------------------------------------


async def test_settings_validation(world):
    use(world, FixedModel(0.5, min_threshold=0.86))
    url = f"/admin/agents/{world.agent_id}/auto-approve"
    # Looser than the measured minimum: refused.
    r = await world.admin("PUT", url, json={"mode": "auto", "threshold": 0.7, "cap_paise": 100})
    assert r.status_code == 422 and "at least 0.86" in r.text
    # Cap above the configured maximum (₹1,000): refused.
    r = await world.admin("PUT", url, json={"mode": "auto", "threshold": 0.9, "cap_paise": 100_001})
    assert r.status_code == 422
    # Turning it on the first time needs explicit limits.
    r = await world.admin("PUT", url, json={"mode": "shadow"})
    assert r.status_code == 422
    # Strict body: a string amount is refused, not coerced.
    r = await world.admin("PUT", url, json={"mode": "auto", "threshold": 0.9, "cap_paise": "100"})
    assert r.status_code == 422
    # Unknown agent.
    r = await world.admin("PUT", "/admin/agents/999999/auto-approve", json={"mode": "off"})
    assert r.status_code == 404
    # No model loaded: can't turn on, can always turn off.
    use(world, None)
    r = await world.admin("PUT", url, json={"mode": "auto", "threshold": 0.9, "cap_paise": 100})
    assert r.status_code == 409
    r = await world.admin("PUT", url, json={"mode": "off"})
    assert r.status_code == 200


async def test_no_model_loaded_means_never_auto(world):
    use(world, FixedModel(1.0))
    await set_mode(world, "auto")
    use(world, None)
    body = await pay(world, 20_000)
    assert body["state"] == "pending_approval"


async def test_the_database_refuses_loose_settings(world):
    for values in ("'yolo', 0.9, 100", "'auto', 0.3, 100", "'auto', 0.9, 0"):
        with pytest.raises(IntegrityError):
            async with world.sessionmaker() as s, s.begin():
                await s.execute(
                    text(
                        "INSERT INTO auto_approve_settings "
                        f"VALUES ({world.agent_id}, {values}, now())"
                    )
                )


async def test_committed_model_is_what_the_app_loads(world):
    """Without a test model, the app serves the committed model_v1.json."""
    model = world.app.state.predictor
    assert isinstance(model, LinearModel)
    assert model.version == "v1" and 0.5 <= model.min_threshold < 1
    assert "synthetic" in model.card["data"]


async def test_auto_approval_then_expiry_releases_the_hold(world):
    use(world, FixedModel(1.0))
    await set_mode(world, "auto")
    body = await pay(world, 20_000)
    assert body["state"] == "authorized"
    world.clock.advance(seconds=world.app.state.settings.execute_window_s + 1)
    r = await world.admin("GET", "/admin/payment-requests")
    assert r.json()["items"][0]["state"] == "expired"
    assert (await world.balances())["wallet_held"] == 0
