from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import Agent
from app.agents.tokens import ALL_SCOPES, display_prefix, generate_token, hash_token


class AgentError(Exception):
    pass


@dataclass(frozen=True)
class AuthenticatedAgent:
    id: int
    user_id: int
    name: str
    scopes: frozenset[str]


async def create_agent(
    session: AsyncSession,
    *,
    user_id: int,
    name: str,
    scopes: list[str],
    ttl: timedelta,
    now: datetime,
) -> tuple[Agent, str]:
    """Create an agent and return (agent, plaintext_token).

    The plaintext token is returned exactly once. After this call only its hash exists.
    """
    unknown = set(scopes) - set(ALL_SCOPES)
    if unknown:
        raise AgentError(f"unknown scope(s): {sorted(unknown)}")
    if not scopes:
        raise AgentError("an agent needs at least one scope")
    token = generate_token()
    agent = Agent(
        user_id=user_id,
        name=name,
        token_prefix=display_prefix(token),
        token_hash=hash_token(token),
        scopes=sorted(set(scopes)),
        expires_at=now + ttl,
    )
    session.add(agent)
    await session.flush()
    return agent, token


async def revoke_agent(session: AsyncSession, agent_id: int, now: datetime) -> Agent:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise AgentError(f"agent {agent_id} not found")
    if agent.revoked_at is None:  # revoking twice keeps the first timestamp
        agent.revoked_at = now
        await session.flush()
    return agent


def is_active(agent: Agent, now: datetime) -> bool:
    return agent.revoked_at is None and now < agent.expires_at


async def authenticate(session: AsyncSession, token: str, now: datetime) -> Agent | None:
    """Return the agent for a valid, unexpired, unrevoked token; otherwise None.

    Checked against the database on *every* request, with no cache. That's what makes revocation
    take effect on the very next request instead of after a cache expires.
    """
    agent = await session.scalar(select(Agent).where(Agent.token_hash == hash_token(token)))
    if agent is None or not is_active(agent, now):
        return None
    return agent
