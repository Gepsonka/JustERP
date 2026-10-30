# Baseline image for apps/api (also used by the dev worker service, issue #85).
# Build context: the repository root (`docker build -f apps/api/Dockerfile .`).
ARG PYTHON_VERSION=3.12
ARG UV_VERSION=0.11.29
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock .python-version ./
COPY packages ./packages
COPY apps/api ./apps/api
COPY apps/mcp ./apps/mcp
COPY apps/worker ./apps/worker
COPY tools/erp-cli ./tools/erp-cli
COPY modules ./modules
RUN --mount=type=cache,target=/root/.cache/uv \
  uv sync --locked --no-dev --no-editable --package erp-api --package erp-worker --package erp-cli

FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
RUN useradd --uid 10000 --create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=builder /app/.venv ./.venv
COPY --from=builder /src/packages ./packages
COPY --from=builder /src/apps ./apps
COPY --from=builder /src/modules ./modules
COPY --from=builder /src/tools ./tools
COPY --from=builder /src/pyproject.toml /src/uv.lock ./
USER app
EXPOSE 8000
CMD ["/app/.venv/bin/uvicorn", "erp_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
