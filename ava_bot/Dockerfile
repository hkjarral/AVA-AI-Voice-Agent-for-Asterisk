# SPDX-License-Identifier: Elastic-2.0
FROM python:3.11-slim-trixie
# Require fixed Debian runtime libraries, including when the floating base is stale.
RUN apt-get -o Acquire::Retries=5 update \
    && apt-get install -y --no-install-recommends --only-upgrade \
        libc6 libc-bin libssl3t64 openssl openssl-provider-legacy libzstd1 \
    && for package in libc6 libc-bin; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$package")" ge '2.41-12+deb13u6' || exit 1; \
    done \
    && for AAVA_SSL_PACKAGE in libssl3t64 openssl openssl-provider-legacy; do \
        AAVA_SSL_VERSION="$(dpkg-query -W -f='${Version}' "$AAVA_SSL_PACKAGE")" || exit 1; \
        echo "$AAVA_SSL_PACKAGE=$AAVA_SSL_VERSION"; \
        dpkg --compare-versions "$AAVA_SSL_VERSION" ge '3.5.10-1~deb13u1' || exit 1; \
    done \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libzstd1)" ge '1.5.7+dfsg-1+deb13u1' \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AVA_AGENT_STATE=/var/lib/ava-bot/harness AVA_PRIVATE_MOUNT=/var/lib/ava-bot
WORKDIR /opt/ava
COPY requirements.txt /opt/ava/requirements.txt
# No runtime dependency uses setuptools; remove its vulnerable vendored build tools.
RUN pip install --no-cache-dir -r requirements.txt \
    && pip uninstall --yes setuptools \
    && pip check \
    && install -d -o 1000 -g 1000 -m 0700 /var/lib/ava-bot \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-chat-public \
    && install -d -o 1000 -g 1000 -m 0700 /var/lib/ava-bot/harness \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-agent-public /run/ava-agent-trust
COPY . /opt/ava/ava_bot/
USER 1000:1000
HEALTHCHECK --interval=30s --timeout=3s --retries=3 CMD test "$(find /tmp/ava-bot-alive -mmin -1 2>/dev/null)"
CMD ["python", "-m", "ava_bot.main"]
