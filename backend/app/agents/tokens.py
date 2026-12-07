"""Agent access tokens.

Format: `apg_<43 url-safe chars>` (32 random bytes). The `apg_` prefix makes a leaked token
easy to spot in logs, and lets secret scanners (like GitHub's) recognise it.

We store only `sha256(token)`. Why plain SHA-256 and not bcrypt/argon2? Those are *slow on
purpose* to protect weak, human-chosen passwords from guessing. A 256-bit random token can't
be guessed at any speed, so a fast hash is enough, and it lets us look the token up by its
hash in one indexed query on every request.
"""

import hashlib
import secrets
from enum import StrEnum

TOKEN_PREFIX = "apg_"


class Scope(StrEnum):
    PAYMENTS_REQUEST = "payments:request"  # create payment requests
    PAYMENTS_READ = "payments:read"  # read own payment requests
    LIMITS_READ = "limits:read"  # read own policy summary and remaining budget


ALL_SCOPES = tuple(s.value for s in Scope)


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def display_prefix(token: str) -> str:
    """Enough for a human to tell tokens apart in the dashboard; useless to an attacker."""
    return token[:10]
