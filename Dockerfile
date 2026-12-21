FROM node:26-bookworm-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.17 /uv /usr/local/bin/uv

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git make \
    && rm -rf /var/lib/apt/lists/*
RUN npm install --global --no-audit --no-fund pnpm@12.11.2 \
    && npm cache clean --force

ARG INCIDENT_LAB_REPOSITORY=https://github.com/hexlet-components/incident-lab.git
ARG INCIDENT_LAB_REF=main
ARG INCIDENT_LAB_FIXTURE_REPOSITORY=https://github.com/hexlet-components/incident-lab.git
ARG INCIDENT_LAB_FIXTURE_REF=9f4aee76b44621dcd719de06d8401055bbedfddf
ENV APP_PNPM_STORE=/opt/incident-pnpm-store \
    APP_PNPM_CACHE=/opt/incident-pnpm-cache
RUN mkdir -p /build/incident-lab \
    && git -C /build/incident-lab init -q \
    && git -C /build/incident-lab remote add origin "$INCIDENT_LAB_REPOSITORY" \
    && git -C /build/incident-lab remote add fixture "$INCIDENT_LAB_FIXTURE_REPOSITORY" \
    && cd /build/incident-lab \
    && mkdir -p "$APP_PNPM_CACHE" \
    && for remote in origin fixture; do \
        if [ "$remote" = origin ]; then ref="$INCIDENT_LAB_REF"; else ref="$INCIDENT_LAB_FIXTURE_REF"; fi \
        && if [ -z "$ref" ]; then continue; fi \
        && git fetch --quiet --depth 1 "$remote" "$ref" \
        && git checkout --quiet --detach FETCH_HEAD \
        && rm -rf node_modules \
        && XDG_CACHE_HOME="$APP_PNPM_CACHE" pnpm install --frozen-lockfile --ignore-scripts \
            --store-dir "$APP_PNPM_STORE" || exit 1; \
    done \
    && rm -rf /build/incident-lab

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
