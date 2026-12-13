# AAVA Update Runner
#
# Purpose:
# - Run `agent update` and `agent update --plan` in a detached container started by Admin UI.
# - Must include: git, curl, docker CLI, docker compose plugin.
# - Must include a recent `agent` binary (built from the repo's `cli/` source) so UI plan/run
#   can rely on new flags even before a GitHub Release is published.
#
# The container does NOT run as part of normal docker-compose services.

# Generate the same immutable recovery closure embedded by normal CLI builds.
FROM python:3.11-slim-bookworm AS prepare-identity
ARG AAVA_CLI_VERSION=dev
ARG AAVA_SOURCE_SHA=unknown
WORKDIR /source
COPY scripts/build_prepare8_identity.py scripts/build_prepare8_identity.py
COPY scripts/ava-upgrade-backup.sh scripts/ava-restore-7x.sh scripts/
COPY scripts/upgrade_recovery/backup.py scripts/upgrade_recovery/restore.py scripts/upgrade_recovery/common.py scripts/upgrade_recovery/images.py scripts/upgrade_recovery/volumes.py scripts/upgrade_recovery/host_command.py scripts/upgrade_recovery/backup_receipt.py scripts/upgrade_recovery/
RUN python3 scripts/build_prepare8_identity.py --root /source \
    --release "$AAVA_CLI_VERSION" --source-commit "$AAVA_SOURCE_SHA" \
    --output /tool-identity.json --allow-unavailable

FROM golang:1.26-bookworm AS agent-builder

WORKDIR /src/cli

COPY cli/go.mod cli/go.sum ./
RUN go mod download

COPY cli/ ./
COPY --from=prepare-identity /tool-identity.json ./internal/prepare8/tool-identity.json
ARG AAVA_CLI_VERSION=dev
RUN CGO_ENABLED=0 go build \
    -ldflags="-X main.version=${AAVA_CLI_VERSION}" \
    -o /out/agent ./cmd/agent

# Export the CLI through BuildKit without running a temporary container.
FROM scratch AS cli-artifact
COPY --from=agent-builder /out/agent /agent

FROM golang:1.26-bookworm AS docker-plugins
COPY updater/build-docker-plugins.sh /build-docker-plugins.sh
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    GOMAXPROCS=2 sh /build-docker-plugins.sh

FROM debian:bookworm-slim

# These labels describe the same ARG compiled into the agent binary above.
ARG AAVA_CLI_VERSION=dev
ARG AAVA_SOURCE_SHA=unknown
LABEL org.ava.cli.version="${AAVA_CLI_VERSION}" \
      org.opencontainers.image.revision="${AAVA_SOURCE_SHA}"

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    git \
    gnupg \
    gosu \
    jq \
    passwd \
    python3 \
    util-linux \
    tzdata \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
    && chmod a+r /etc/apt/keyrings/docker.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian $(. /etc/os-release && echo \"$VERSION_CODENAME\") stable" > /etc/apt/sources.list.d/docker.list \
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

WORKDIR /runner

RUN python3 -c "import sqlite3; assert hasattr(sqlite3.Connection, 'backup')"

COPY --from=agent-builder /out/agent /usr/local/bin/agent
COPY updater/runtime_evidence.py /usr/local/lib/aava-update-runtime-evidence.py
# Read-only guidance remains available after checking out historical source.
COPY admin_ui/backend/services/rollback_guidance.py /usr/local/lib/aava-rollback-guidance.py
COPY scripts/optional_capture.py scripts/optional_rollback.py /usr/local/lib/
COPY updater/run.sh /usr/local/bin/aava-update-runner
COPY cli/internal/buildpolicy/compose-build.sh /usr/local/bin/aava-compose-build
RUN chmod +x /usr/local/bin/aava-update-runner /usr/local/bin/aava-compose-build

ENTRYPOINT ["/usr/local/bin/aava-update-runner"]
