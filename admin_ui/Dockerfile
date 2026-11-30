# Stage 1: Build Frontend
FROM node:22-bookworm-slim AS frontend-builder
WORKDIR /app/admin_ui/frontend
COPY admin_ui/frontend/package.json admin_ui/frontend/package-lock.json* ./
# Install all deps including devDependencies for build (vite, typescript, etc.)
RUN npm ci || npm install
ARG CACHEBUST=1
COPY docs/ava-bot.md /app/docs/ava-bot.md
COPY admin_ui/frontend/ .
RUN npm run build
# Note: devDependencies are only in builder stage, not in final image

# Stage 2: Backend + Runtime
FROM python:3.11-slim-bookworm
ENV ENABLE_API_DOCS=false
WORKDIR /app

# Optimization env vars
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install Docker CLI and Compose plugin for container management
# This allows admin-ui to start/stop/restart ai-engine and local-ai-server
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    gnupg \
    build-essential \
    python3-dev \
    tzdata \
    gosu \
    sox \
    libsox-fmt-all \
    libseccomp2 \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
    && chmod a+r /etc/apt/keyrings/docker.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends docker-ce-cli docker-compose-plugin docker-buildx-plugin \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user (UID 1000) matching ai_engine's appuser
# This fixes SQLite permission issues when both containers write to shared ./data volume
# Docker socket access provided via group_add in docker-compose.yml
# Docker copies this directory's owner and mode into a fresh Admin volume
# during installation or upgrade. Existing volumes keep their state.
ENV AAVA_ADMIN_STATE_DIR=/var/lib/ava-admin
RUN useradd --create-home -u 1000 appuser \
    && install -d -m 0700 -o appuser -g appuser /var/lib/ava-admin \
    && install -d -m 0755 -o appuser -g appuser /run/ava-chat-public \
    && install -d -m 0755 -o appuser -g appuser /run/ava-agent-public \
    && install -d -m 0755 -o appuser -g appuser /run/ava-agent-trust \
    && install -d -m 0755 -o appuser -g appuser /var/lib/ava-phone-trust \
    && install -d -m 0755 -o appuser -g appuser /var/lib/ava-engine-trust

# Install Python dependencies (bcrypt has manylinux wheels, no gcc needed)
COPY admin_ui/backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Package the shared build runner independently of the mounted/rollback source.
COPY cli/internal/buildpolicy/compose-build.sh /usr/local/bin/aava-compose-build
# Keep resource preflight available after source checkout/rollback, stdlib only.
COPY cli/internal/updatepreflight/probe.py /usr/local/lib/aava-update-preflight.py

# Pure host-command formatter is also shipped in the standalone recovery bundle.
COPY scripts/upgrade_recovery/host_command.py /app/host_command.py

# Copy backend code
COPY admin_ui/backend/ .
# The isolated helper interpreter excludes the application working directory.
COPY admin_ui/backend/pbx_helper/ /usr/local/lib/python3.11/site-packages/pbx_helper/
COPY tests/fixtures/call_stage_cases/ ./assistant/call_stage_cases/

# Keep config apply/restart classification identical to the AI Engine. The
# Admin image has a separate runtime tree, so copy the dependency-free shared
# policy into its import root from the same repository source file.
COPY src/config_apply.py ./config_apply.py
COPY src/pbx_contexts.py ./pbx_contexts.py
# The AVA Bot licence evaluator (Elastic License 2.0, header kept) is the one bot
# module Core uses: it computes the optional agent's licence state (AG1 §10).
COPY ava_bot/license.py ./ava_license.py

# Copy built frontend assets to backend's static directory
COPY --from=frontend-builder /app/admin_ui/frontend/dist ./static

# Entrypoint: ensure appuser can access the Docker socket regardless of host docker group GID.
COPY admin_ui/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# Expose default port (can be overridden by UVICORN_PORT)
EXPOSE 3003

ENTRYPOINT ["/app/entrypoint.sh"]

# Run the application
# NOTE: Binds to 0.0.0.0 by default for remote accessibility (common for Asterisk servers).
# SECURITY: Change admin password on first login and restrict port 3003 via firewall/VPN/reverse proxy.
# Port configurable via UVICORN_PORT env var.
CMD ["sh", "-c", "exec uvicorn main:app --ws-max-size 98304 --http services.proxy_peer:PeerAwareHTTPProtocol --forwarded-allow-ips \"${AAVA_TRUSTED_PROXIES:-${FORWARDED_ALLOW_IPS:-127.0.0.1}}\" --host \"${UVICORN_HOST:-0.0.0.0}\" --port \"${UVICORN_PORT:-3003}\" --log-config /app/uvicorn_log_config.yaml"]
