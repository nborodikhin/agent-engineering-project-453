FROM node:26-bookworm-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.17 /uv /usr/local/bin/uv

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git make \
    && rm -rf /var/lib/apt/lists/*
RUN npm install --global --no-audit --no-fund pnpm@12.11.2 \
    && npm cache clean --force

ENV UV_PYTHON=3.13 \
    UV_LINK_MODE=copy \
    HOST=0.0.0.0 \
    PORT=8080

WORKDIR /app
COPY Makefile pyproject.toml uv.lock ./
RUN make setup

COPY incident_agent/ incident_agent/
COPY tests/ tests/

EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=5s --start-period=5s \
    CMD ["/app/.venv/bin/python", "-c", "import os, urllib.request; host = os.environ['HOST']; port = os.environ['PORT']; urllib.request.urlopen(f'http://{\"127.0.0.1\" if host == \"0.0.0.0\" else host}:{port}/health', timeout=3).close()"]

CMD ["/app/.venv/bin/python", "-m", "incident_agent"]
