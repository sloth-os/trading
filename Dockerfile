# --- web client: built with pnpm from the lockfile ----------------------------------------------
FROM node:22-slim AS client
ENV CI=true
RUN npm install --global pnpm@10
WORKDIR /build
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# --- backend: dependencies and the project installed by uv from the lockfile, with the driver for
#     PostgreSQL and without the dev group ---------------------------------------------------------
FROM python:3.13-slim AS backend
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
# The project is installed in place, so this path must be the same in the runtime stage.
WORKDIR /srv/slothquant/backend
COPY backend/pyproject.toml backend/uv.lock backend/README.md ./
RUN uv sync --locked --no-dev --extra postgres --no-install-project
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
COPY backend/scripts/backup.py backend/scripts/reset_password.py backend/scripts/reencrypt_secrets.py ./scripts/
RUN uv sync --locked --no-dev --extra postgres

# --- runtime ------------------------------------------------------------------------------------
FROM python:3.13-slim
RUN useradd --system --uid 10001 --home-dir /srv/slothquant --shell /usr/sbin/nologin slothquant \
    && install --directory --owner slothquant --group slothquant --mode 0700 /data
COPY --from=backend /opt/venv /opt/venv
COPY --from=backend /srv/slothquant/backend /srv/slothquant/backend
COPY --from=client /build/dist /srv/slothquant/web
COPY THIRD_PARTY_NOTICES.md /srv/slothquant/
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SQ_ENV=production \
    SQ_DATA_DIR=/data \
    SQ_STATIC_DIR=/srv/slothquant/web
WORKDIR /srv/slothquant/backend
USER slothquant
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4)"]
# Exactly one server process: schedulers, rate limits and the event bus live in it. CPU-bound jobs run in
# worker processes the application spawns itself (SQ_WORKER_PROCESSES).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--no-server-header", "--timeout-graceful-shutdown", "20"]
