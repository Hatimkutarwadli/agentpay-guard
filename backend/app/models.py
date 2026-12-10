"""Import every ORM model so they're all registered on `Base.metadata`.

Alembic and foreign-key resolution need to see every table, whichever module is imported first.
"""

from app.agents.models import Agent
from app.ledger.models import Account, DailyAnchor, JournalEntry, Posting, User
from app.merchants import Merchant
from app.payments.models import Approval, PaymentAttempt, PaymentRequest, WebhookEvent
from app.policy.models import PolicyRecord
from app.predictor.models import AutoApproveSetting

__all__ = [
    "Account",
    "Agent",
    "Approval",
    "AutoApproveSetting",
    "DailyAnchor",
    "JournalEntry",
    "Merchant",
    "PaymentAttempt",
    "PaymentRequest",
    "PolicyRecord",
    "Posting",
    "User",
    "WebhookEvent",
]
