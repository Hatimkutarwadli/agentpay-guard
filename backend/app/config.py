"""Application settings, loaded from environment variables (and `.env` in development).

Everything that differs between dev, test, CI and production lives here, never hard-coded.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Commands run from backend/, but .env lives at the repo root next to docker-compose.yml.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_env: str = "dev"
    database_url: str = "postgresql+asyncpg://agentpay:agentpay@localhost:5433/agentpay"
    redis_url: str = "redis://localhost:6379/0"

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
