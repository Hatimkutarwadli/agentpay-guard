"""Policy storage: draft → (user confirms) → active → archived."""

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import Agent
from app.policy.model import Policy
from app.policy.models import PolicyRecord


class PolicyError(Exception):
    pass


async def create_draft(
    session: AsyncSession, *, agent_id: int, policy: Policy, source_text: str
) -> PolicyRecord:
    """Store a validated policy as a DRAFT. A draft has no effect until confirmed."""
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise PolicyError(f"agent {agent_id} not found")
    last = await session.scalar(
        select(func.max(PolicyRecord.version)).where(PolicyRecord.agent_id == agent_id)
    )
    record = PolicyRecord(
        user_id=agent.user_id,
        agent_id=agent_id,
        version=(last or 0) + 1,
        source_text=source_text,
        compiled_json=policy.to_json(),
        status="draft",
    )
    session.add(record)
    await session.flush()
    return record


async def confirm(session: AsyncSession, policy_id: int, now: datetime) -> PolicyRecord:
    """The user confirms a draft: it becomes active and the previous active one is archived."""
    record = await session.get(PolicyRecord, policy_id, with_for_update=True)
    if record is None:
        raise PolicyError(f"policy {policy_id} not found")
    if record.status == "active":
        return record  # confirming twice is harmless
    if record.status != "draft":
        raise PolicyError(f"policy {policy_id} is {record.status}; only drafts can be confirmed")
    Policy.parse(record.compiled_json)  # re-validate: never activate something invalid
    await session.execute(
        update(PolicyRecord)
        .where(PolicyRecord.agent_id == record.agent_id, PolicyRecord.status == "active")
        .values(status="archived")
    )
    record.status = "active"
    record.confirmed_at = now
    await session.flush()
    return record


async def active_policy(session: AsyncSession, agent_id: int) -> tuple[int, Policy] | None:
    record = await session.scalar(
        select(PolicyRecord).where(
            PolicyRecord.agent_id == agent_id, PolicyRecord.status == "active"
        )
    )
    if record is None:
        return None
    return record.id, Policy.parse(record.compiled_json)
