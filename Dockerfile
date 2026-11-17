# syntax=docker/dockerfile:1

# ---------- Builder ----------
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /app

# Install dependencies from the lockfile without installing the project itself.
COPY pyproject.toml uv.lock ./
RUN uv venv .venv && \
    uv sync --frozen --no-dev --no-install-project

# Application source and bundled skill packs.
COPY app/ ./app/
COPY migrations/ ./migrations/
COPY scripts/ ./scripts/
COPY skills/ ./skills/

# ---------- Browser (Chromium + noVNC + CDP) ----------
FROM python:3.12-slim AS browser

RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb \
    x11vnc \
    novnc \
    websockify \
    fluxbox \
    chromium \
    chromium-driver \
    socat \
    curl \
    net-tools \
    procps \
    dos2unix \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 dylen-tool && \
    useradd --uid 10001 --gid 10001 --home-dir /workspace --shell /usr/sbin/nologin dylen-tool

WORKDIR /app

COPY scripts/entrypoint-browser.sh /usr/local/bin/entrypoint-browser.sh
RUN dos2unix /usr/local/bin/entrypoint-browser.sh && \
    chmod +x /usr/local/bin/entrypoint-browser.sh

EXPOSE 6080 9222
ENTRYPOINT ["/usr/local/bin/entrypoint-browser.sh"]

# ---------- Controlled request gateway ----------
FROM ghcr.io/mitmproxy/mitmproxy:12.3.1@sha256:2711066c855659b5af8b1dbb84494ed3eff69b42ece439c60b4fe09a2db829d4 AS gateway

WORKDIR /opt/dylen
COPY app/__init__.py /opt/dylen/app/__init__.py
COPY app/runtime /opt/dylen/app/runtime
COPY app/security/__init__.py /opt/dylen/app/security/__init__.py
COPY app/security/rate_limit.py /opt/dylen/app/security/rate_limit.py
COPY app/security/scope_rules.py /opt/dylen/app/security/scope_rules.py
COPY app/security/infrastructure.py /opt/dylen/app/security/infrastructure.py
RUN : > /opt/dylen/app/security/__init__.py
ENV PYTHONPATH=/opt/dylen PYTHONUNBUFFERED=1


# ---------- Production (console app) ----------
FROM python:3.12-slim AS production

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    chromium-driver \
    libnss3-tools \
    curl \
    bind9-dnsutils \
    net-tools \
    procps \
    bubblewrap \
    zsh \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 dylen-tool && \
    useradd --uid 10001 --gid 10001 --home-dir /workspace --shell /usr/sbin/nologin dylen-tool

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app
COPY --from=builder /app/migrations /app/migrations
COPY --from=builder /app/scripts /app/scripts
COPY --from=builder /app/skills /app/skills
COPY app/runtime/script_client.py /app/dylen_net.py
RUN chmod +x /app/scripts/*.sh

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app" \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

RUN mkdir -p /root/.dylen-pt

EXPOSE 5678
ENTRYPOINT ["/app/scripts/entrypoint-app.sh"]

# ---------- Debug ----------
FROM python:3.12-slim AS debug

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    chromium-driver \
    curl \
    bind9-dnsutils \
    net-tools \
    procps \
    bubblewrap \
    zsh \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app
COPY --from=builder /app/migrations /app/migrations
COPY --from=builder /app/scripts /app/scripts
COPY --from=builder /app/skills /app/skills

RUN uv pip install debugpy --python /app/.venv && \
    chmod +x /app/scripts/*.sh

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app" \
    TZ=UTC \
    PYDEVD_DISABLE_FILE_VALIDATION=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

EXPOSE 5678

# Default build target stays production so `docker build .` does not start debugpy.
FROM production AS final
