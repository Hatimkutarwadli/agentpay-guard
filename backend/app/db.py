"""Database engine and session factory (SQLAlchemy 2.x, async, asyncpg driver)."""

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class for all ORM models. Alembic reads `Base.metadata` to see the schema."""


def make_engine(database_url: str, **kwargs) -> AsyncEngine:
    # Register every table before anything touches the database. Models reference each other
    # by name (journal_entries.payment_request_id -> payment_requests), and SQLAlchemy can only
    # resolve that foreign key if the other model was imported. Every entry point (API, CLIs,
    # scripts) creates an engine, so this is the one place that can't be forgotten.
    import app.models  # noqa: F401, PLC0415  (imported here: app.models imports this module)

    # pool_pre_ping: test a pooled connection before using it, so a Postgres restart
    # doesn't surface as a random error on the next request.
    kwargs.setdefault("pool_pre_ping", True)
    return create_async_engine(database_url, **kwargs)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit (needed in async code,
    # where lazy re-loading after commit would require another await).
    return async_sessionmaker(engine, expire_on_commit=False)
