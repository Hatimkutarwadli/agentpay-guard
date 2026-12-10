"""Endpoints for the owner dashboard (Phase 6), plus the public anchor list.

Everything under /admin needs the admin key, like the rest of the owner API. Nothing here
moves money or changes a policy: approve/reject/confirm/revoke stay in admin_routes.py. The
one write is expiring overdue approvals before listing payments (see list_payment_requests).
Text written by agents (`purpose_untrusted`) is passed through as data for the UI to show
as plain text; the UI never renders it as HTML.
"""

import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select

from app.agents.models import Agent
from app.agents.service import is_active
from app.api.agent_routes import serialize_loaded
from app.api.deps import now, require_admin
from app.compiler.summary import describe
from app.ledger.models import Account, DailyAnchor, JournalEntry, Posting, User
from app.ledger.verify import verify_chain
from app.merchants import Merchant, display_name
from app.payments import service as payments
from app.payments.models import PaymentRequest
from app.policy.model import Policy
from app.policy.models import PolicyRecord

router = APIRouter(prefix="/admin", tags=["dashboard"], dependencies=[Depends(require_admin)])
public_router = APIRouter(prefix="/public", tags=["public"])


@router.get("/users")
async def list_users(request: Request) -> dict:
    async with request.app.state.sessionmaker() as session:
        users = (await session.scalars(select(User).order_by(User.id))).all()
    return {"items": [{"id": u.id, "name": u.name} for u in users]}


@router.get("/agents")
async def list_agents(request: Request) -> dict:
    current = now(request)
    async with request.app.state.sessionmaker() as session:
        agents = (await session.scalars(select(Agent).order_by(Agent.id.desc()))).all()
        active = dict(
            (
                await session.execute(
                    select(PolicyRecord.agent_id, PolicyRecord.id).where(
                        PolicyRecord.status == "active"
                    )
                )
            ).all()
        )
    return {
        "items": [
            {
                "agent_id": a.id,
                "user_id": a.user_id,
                "name": a.name,
                "token_prefix": a.token_prefix,  # never the token or its hash
                "scopes": a.scopes,
                "created_at": a.created_at.isoformat(),
                "expires_at": a.expires_at.isoformat(),
                "revoked_at": a.revoked_at.isoformat() if a.revoked_at else None,
                "active": is_active(a, current),
                "active_policy_id": active.get(a.id),
            }
            for a in agents
        ]
    }


@router.get("/agents/{agent_id}/limits")
async def agent_limits(agent_id: int, request: Request) -> dict:
    """The same numbers the agent sees at GET /v1/limits, for the owner."""
    async with request.app.state.sessionmaker() as session:
        if await session.get(Agent, agent_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"agent {agent_id} not found")
        summary = await payments.remaining_budget(session, agent_id, now(request))
    if summary is None:
        return {"active_policy": False, "message": "no active policy: every payment is blocked"}
    return {"active_policy": True, **summary}


async def _merchant_names(session) -> dict[int, str]:
    rows = (await session.scalars(select(Merchant))).all()
    return {m.id: display_name(m.id, m.name) for m in rows}


@router.get("/policies")
async def list_policies(request: Request, agent_id: int | None = None) -> dict:
    """Policies newest first, each with the same code-built summary the compiler shows."""
    async with request.app.state.sessionmaker() as session:
        query = select(PolicyRecord).order_by(PolicyRecord.id.desc())
        if agent_id is not None:
            query = query.where(PolicyRecord.agent_id == agent_id)
        records = (await session.scalars(query)).all()
        names = await _merchant_names(session)
    items = []
    for r in records:
        policy = Policy.parse(r.compiled_json)
        items.append(
            {
                "policy_id": r.id,
                "agent_id": r.agent_id,
                "version": r.version,
                "status": r.status,
                "source_text": r.source_text,  # the owner's own words
                "created_at": r.created_at.isoformat(),
                "confirmed_at": r.confirmed_at.isoformat() if r.confirmed_at else None,
                "policy": policy.to_json(),
                "summary": describe(policy, set(), names),
            }
        )
    return {"items": items}


@router.get("/payment-requests")
async def list_payment_requests(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    agent_id: int | None = None,
) -> dict:
    """Recent payment requests across agents (or one agent), newest first.

    Like the approvals list, it first expires approvals that are past due (releasing their
    holds), so the owner never sees a dead request as "pending approval". That's the only
    write, and it's the same one the background worker does every few seconds anyway.
    """
    await payments.expire_due(request.app.state.sessionmaker, now(request))
    async with request.app.state.sessionmaker() as session:
        query = select(PaymentRequest).order_by(PaymentRequest.id.desc()).limit(limit)
        if agent_id is not None:
            query = query.where(PaymentRequest.agent_id == agent_id)
        rows = (await session.scalars(query)).all()
        items = [
            {
                **await serialize_loaded(session, pr, owner=True),
                "agent_id": pr.agent_id,
                # Agent-written text: the UI shows it as plain text only.
                "purpose_untrusted": pr.purpose,
            }
            for pr in rows
        ]
    return {"items": items}


@router.get("/ledger")
async def list_ledger(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
) -> dict:
    """Ledger entries newest first, with their postings and hashes, one page at a time."""
    async with request.app.state.sessionmaker() as session:
        query = select(JournalEntry).order_by(JournalEntry.seq.desc()).limit(limit)
        if before_seq is not None:
            query = query.where(JournalEntry.seq < before_seq)
        entries = (await session.scalars(query)).all()
        postings: dict[int, list[dict]] = {e.id: [] for e in entries}
        if entries:
            rows = await session.execute(
                select(Posting, Account.code)
                .join(Account, Account.id == Posting.account_id)
                .where(Posting.journal_entry_id.in_(postings))
                .order_by(Posting.id)
            )
            for p, code in rows:
                postings[p.journal_entry_id].append(
                    {"account_code": code, "direction": p.direction, "amount_paise": p.amount_paise}
                )
    last = entries[-1].seq if entries else None
    return {
        "items": [
            {
                "seq": e.seq,
                "kind": e.kind,
                "created_at": e.created_at.isoformat(),
                "payment_request_id": e.payment_request_id,
                "entry_hash": e.entry_hash,
                "prev_hash": e.prev_hash,
                "postings": postings[e.id],
            }
            for e in entries
        ],
        "next_before_seq": last
        if last is not None and len(entries) == limit and last > 1
        else None,
    }


@router.post("/ledger/verify")
async def verify_ledger(request: Request) -> dict:
    """Recompute every hash in the chain now and report the first entry that doesn't check
    out. POST: it's an action (it reads the whole ledger), not a cacheable read."""
    started = time.perf_counter()
    async with request.app.state.sessionmaker() as session:
        report = await verify_chain(session)
    return {
        "ok": report.ok,
        "entries_checked": report.entries_checked,
        "head_seq": report.head_seq,
        "head_hash": report.head_hash,
        "first_bad_seq": report.first_bad_seq,
        "reason": report.reason,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


@public_router.get("/anchors")
async def public_anchors(request: Request) -> dict:
    """PUBLIC, no key: the daily fingerprints of the ledger chain. Publishing them is the
    point: anyone holding an old anchor can later prove the history wasn't rewritten. They
    contain only a date, a sequence number and a hash: no amounts, names or accounts."""
    async with request.app.state.sessionmaker() as session:
        rows = (
            await session.scalars(
                select(DailyAnchor).order_by(DailyAnchor.anchor_date.desc()).limit(366)
            )
        ).all()
    return {
        "items": [
            {
                "anchor_date": a.anchor_date.isoformat(),
                "last_seq": a.last_seq,
                "root_hash": a.root_hash,
                "created_at": a.created_at.isoformat(),
            }
            for a in rows
        ]
    }


@router.get("/clock")
async def app_clock(request: Request) -> dict:
    """The app's own "now", which the dev demo clock may have moved. The dashboard uses it
    for countdowns (approval expiry is measured on this clock, not the browser's)."""
    dev_clock = getattr(request.app.state, "dev_clock", None)
    return {
        "now": now(request).isoformat(),
        "dev_clock": dev_clock is not None,
        "offset_minutes": int(dev_clock.offset.total_seconds() // 60) if dev_clock else None,
    }
