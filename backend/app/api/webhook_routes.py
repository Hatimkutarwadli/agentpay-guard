"""Webhooks from payment rails. No bearer token: the HMAC signature IS the authentication.

Response codes are chosen for how rails behave: they retry on anything but 2xx.
  401  bad signature / stale timestamp: not from the rail, do nothing
  400  signed but unreadable: a retry won't help either, but it isn't our fault
  200  everything else, including duplicates and anomalies: we have it recorded, stop retrying
"""

from fastapi import APIRouter, HTTPException, Request, status

from app.api.deps import now
from app.payments import execution
from app.rails.base import InvalidWebhook, MalformedWebhook

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/{rail}")
async def receive_webhook(rail: str, request: Request) -> dict:
    verifier = request.app.state.webhook_verifiers.get(rail)
    if verifier is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown rail")
    # The signature covers the exact bytes the rail sent, so verify the raw body BEFORE
    # parsing it (re-serialising parsed JSON can change the bytes and break the signature).
    body = await request.body()
    current = now(request)
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        event = verifier.verify(body, headers, current.timestamp())
    except InvalidWebhook:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook signature") from None
    except MalformedWebhook as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None

    async with request.app.state.sessionmaker() as session, session.begin():
        outcome, note = await execution.record_webhook(session, rail, event, current)
    return {"received": True, "outcome": outcome.value if outcome else "duplicate", "note": note}
