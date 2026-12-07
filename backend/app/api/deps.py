"""Shared FastAPI dependencies: clock, agent authentication, admin authentication."""

import secrets
from collections.abc import Callable
from datetime import datetime

from fastapi import Header, HTTPException, Request, status

from app.agents.service import AuthenticatedAgent, authenticate
from app.agents.tokens import Scope


def now(request: Request) -> datetime:
    """The current time, from `app.state.clock` so tests can control it."""
    return request.app.state.clock()


def require_agent(scope: Scope) -> Callable:
    """Dependency: a valid bearer token that has `scope`.

    401 = we don't know who you are (missing / wrong / expired / revoked token).
    403 = we know who you are, but this token isn't allowed to do this.
    The 401 message is the same for every failure, so an attacker learns nothing about
    *why* a token didn't work.
    """

    async def dependency(
        request: Request, authorization: str | None = Header(default=None)
    ) -> AuthenticatedAgent:
        unauthorized = HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "invalid, expired or revoked token",
            headers={"WWW-Authenticate": "Bearer"},
        )
        if not authorization or not authorization.startswith("Bearer "):
            raise unauthorized
        token = authorization.removeprefix("Bearer ").strip()
        async with request.app.state.sessionmaker() as session:
            agent = await authenticate(session, token, now(request))
        if agent is None:
            raise unauthorized
        if scope.value not in agent.scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"token lacks scope '{scope.value}'")
        return AuthenticatedAgent(agent.id, agent.user_id, agent.name, frozenset(agent.scopes))

    return dependency


async def require_admin(request: Request, x_admin_key: str | None = Header(default=None)) -> None:
    expected = request.app.state.settings.admin_api_key
    # compare_digest takes the same time whether the first or last character differs, so
    # response timing can't be used to guess the key one character at a time.
    if not x_admin_key or not secrets.compare_digest(x_admin_key, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "admin key required")
