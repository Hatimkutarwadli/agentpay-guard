"""Every migration must apply cleanly and be reversible.

Runs the full history up to `head`, back down to `base`, and up again against the test
database. Catches broken `downgrade()` functions before they matter in production.

These tests are synchronous on purpose: Alembic's async env.py calls `asyncio.run()`,
which cannot be nested inside pytest-asyncio's running event loop.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.conftest import TEST_DATABASE_URL

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    cfg.attributes["configure_logger"] = False
    return cfg


def test_migrations_upgrade_downgrade_upgrade():
    cfg = _alembic_config()
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def test_migration_history_is_linear():
    # Two migrations with the same parent (e.g. from two branches) would give two heads
    # and `alembic upgrade head` would refuse to run.
    script = ScriptDirectory.from_config(_alembic_config())
    assert len(script.get_heads()) == 1
