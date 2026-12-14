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

FROM golang:1.26-bookworm AS docker-plugins
COPY updater/build-docker-plugins.sh /build-docker-plugins.sh
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    GOMAXPROCS=2 sh /build-docker-plugins.sh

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
    && apt-get install -y --no-install-recommends docker-ce-cli \
    && apt-get install -y --no-install-recommends --only-upgrade \
        libc6 libc-bin bsdutils libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux util-linux-extra \
        zlib1g libzstd1 libpam0g libpam-modules libpam-modules-bin libpam-runtime \
    && for package in libc6 libc-bin; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$package")" ge '2.36-9+deb12u15' || exit 1; \
    done \
    && for package in bsdutils libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux util-linux-extra; do \
        minimum='2.38.1-5+deb12u4'; \
        if [ "$package" = bsdutils ]; then minimum="1:$minimum"; fi; \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$package")" ge "$minimum" || exit 1; \
    done \
    && for requirement in \
        'zlib1g=1:1.2.13.dfsg-1+deb12u1' \
        'libzstd1=1.5.4+dfsg2-5+deb12u1' \
        'libpam0g=1.5.2-6+deb12u3' \
        'libpam-modules=1.5.2-6+deb12u3' \
        'libpam-modules-bin=1.5.2-6+deb12u3' \
        'libpam-runtime=1.5.2-6+deb12u3'; do \
        package="${requirement%%=*}"; minimum="${requirement#*=}"; \
        status="$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)"; \
        if [ "$status" = 'install ok installed' ]; then \
            dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$package")" ge "$minimum" \
                || { echo "$package is below its required security version" >&2; exit 1; }; \
        fi; \
    done \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=docker-plugins /out/ /usr/libexec/docker/cli-plugins/
RUN docker buildx version && docker compose version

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
RUN pip install --no-cache-dir -r requirements.txt setuptools==80.10.2 && pip check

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

# The CLI embeds these same bytes; preparation has one set of report rules.
COPY cli/internal/prepare8/report.py ./upgrade_prep_report.py
COPY cli/internal/prepare8/readiness.py ./upgrade_prep_readiness.py
COPY cli/internal/prepare8/record.py ./upgrade_prep_record.py
COPY cli/internal/prepare8/receipt.py ./upgrade_prep_receipt_canonical.py
COPY cli/internal/prepare8/receipt_binding.py ./receipt_binding.py
ARG AAVA_BUILD_COMMIT=""
ARG AAVA_BUILD_VERSION=""
COPY scripts/build_prepare8_identity.py /tmp/build_prepare8_identity.py
COPY scripts/ava-upgrade-backup.sh scripts/ava-restore-7x.sh /tmp/prepare8-source/scripts/
COPY scripts/upgrade_recovery/backup.py scripts/upgrade_recovery/restore.py scripts/upgrade_recovery/common.py scripts/upgrade_recovery/images.py scripts/upgrade_recovery/volumes.py scripts/upgrade_recovery/host_command.py scripts/upgrade_recovery/backup_receipt.py /tmp/prepare8-source/scripts/upgrade_recovery/
RUN python /tmp/build_prepare8_identity.py --root /tmp/prepare8-source \
    --release "$AAVA_BUILD_VERSION" --source-commit "$AAVA_BUILD_COMMIT" \
    --output /app/upgrade_prep_tool_identity.json --allow-unavailable \
    && rm -rf /tmp/prepare8-source /tmp/build_prepare8_identity.py

COPY cli/internal/updatepreflight/probe.py /usr/local/lib/aava-update-preflight.py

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
