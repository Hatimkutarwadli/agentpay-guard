# Production image for the API (Phase 9). Two stages: dependencies are installed with uv from
# the lockfile, then only the virtualenv and the app's own files are copied into a clean,
# smaller image that runs as a non-root user. Dev tools (pytest, ruff, scikit-learn) are not
# installed: the server scores the Approval Predictor from model_v1.json in pure Python.

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock ./
# --locked: fail if uv.lock doesn't match pyproject.toml, so the image has exactly the
# versions CI tested.
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim-bookworm
RUN useradd --system --uid 10001 --home-dir /app app && mkdir -p /data/anchors && chown app /data/anchors
COPY --from=build /venv /venv
WORKDIR /app
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY corpus ./corpus
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    APP_ENV=prod ANCHOR_EXPORT_DIR=/data/anchors
USER app
EXPOSE 8000
# Migrations first (Alembic takes a lock, so a restart can't run them twice at once), then
# one uvicorn process. One process on purpose: the payment worker runs inside it (DESIGN D3.x).
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
