"""Application settings, loaded from environment variables (and `.env` in development).

Everything that differs between dev, test, CI and production lives here, never hard-coded.
"""

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Commands run from backend/, but .env lives at the repo root next to docker-compose.yml.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_env: str = "dev"
    # 127.0.0.1, not localhost: on Windows, localhost may resolve to IPv6 (::1), and Docker
    # Desktop's IPv6 port forwarding can break after the laptop sleeps.
    database_url: str = "postgresql+asyncpg://agentpay:agentpay@127.0.0.1:5433/agentpay"
    redis_url: str = "redis://127.0.0.1:6379/0"

    # How long /health waits for each dependency before reporting it as down (seconds).
    health_check_timeout_s: float = 2.0

    # Daily anchors: "end of day" is measured in this timezone, and anchors are exported
    # to this directory (in deployment: a separate git repo that gets pushed).
    ledger_timezone: str = "Asia/Kolkata"
    anchor_export_dir: str = "anchors"

    # Owner-side endpoints (create/revoke agents, confirm policies, approve) require this key
    # in the X-Admin-Key header. Single-user demo; set a long random value outside dev.
    admin_api_key: str = "dev-admin-key-change-me"

    agent_token_ttl_days: int = 30
    rate_limit_per_minute: int = 30
    approval_ttl_s: int = 15 * 60  # the user has 15 minutes to approve or reject
    execute_window_s: int = 5 * 60  # an approval must be used within 5 minutes

    # --- Phase 3: execution on a payment rail ---
    payment_rail: str = "simulated"  # "simulated" or "razorpay" (test mode only)
    # Background worker inside the API process: executes authorized payments, reconciles
    # stuck ones, expires stale approvals. Tests turn it off and call the steps directly.
    worker_enabled: bool = True
    worker_poll_s: float = 0.5
    reconcile_after_s: int = 60  # ask the rail about payments executing longer than this
    webhook_tolerance_s: int = 300  # reject signed webhooks older/newer than this (replays)

    sim_webhook_secret: str = "dev-sim-webhook-secret-change-me"
    sim_webhook_delay_s: float = 1.0  # the simulated rail "takes" this long to answer

    # Razorpay (RazorpayX Payouts, TEST MODE ONLY: live keys are refused in code).
    razorpay_base_url: str = "https://api.razorpay.com"
    razorpay_key_id: str | None = None  # must start with rzp_test_
    razorpay_key_secret: str | None = None
    razorpay_webhook_secret: str | None = None
    razorpay_account_number: str | None = None  # the RazorpayX account money is paid from
    razorpay_fund_account_id: str | None = None  # demo: every merchant is paid to this one

    # Policy Compiler (Phase 5). The key comes from Google AI Studio and lives only in .env
    # (gitignored). Without it, POST /admin/policies/compile returns 503; nothing else needs it.
    # Model names live here, not in code (CLAUDE.md).
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_timeout_s: float = 30.0

    # Explainer (Phase 7): RAG over backend/corpus. Uses the same Gemini key.
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768  # must match the vector(768) column (migration 0005)
    # Gate 1: below this cosine similarity to every passage, refuse without asking the LLM.
    # Calibrated on the eval set for gemini-embedding-001 at 768 dims (DESIGN D7.5).
    explainer_min_similarity: float = 0.60

    # Approval Predictor (Phase 8). The model file is committed (app/predictor/model_v1.json,
    # written by `make train-predictor`); None = that default. The cap is the most the owner may
    # let the model approve in one payment: auto-approval is meant for small, routine payments.
    predictor_model_file: str | None = None
    predictor_max_cap_paise: int = 100_000  # ₹1,000

    # Dev-only demo aid: a movable clock (see app/devclock.py). Off unless asked for, even in
    # dev, so a deployment that forgets APP_ENV (default "dev") doesn't get a time machine.
    # `make dev` turns it on (backend/dev.env). Both are refused outside dev.
    dev_clock_enabled: bool = False
    dev_clock_offset_minutes: int = 0

    @model_validator(mode="after")
    def _no_default_secrets_outside_dev(self) -> "Settings":
        # The defaults are public (they're in this file). Outside dev/test, starting with one
        # would let anyone approve payments or forge webhooks, so refuse to start at all.
        if self.app_env not in ("dev", "test"):
            for name in ("admin_api_key", "sim_webhook_secret"):
                if getattr(self, name) == type(self).model_fields[name].default:
                    raise ValueError(f"{name.upper()} must be set when APP_ENV={self.app_env}")
        if self.app_env != "dev":
            if self.dev_clock_enabled:
                raise ValueError("DEV_CLOCK_ENABLED is only allowed when APP_ENV=dev")
            if self.dev_clock_offset_minutes:
                raise ValueError("DEV_CLOCK_OFFSET_MINUTES is only allowed when APP_ENV=dev")
        return self
