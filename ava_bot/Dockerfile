# SPDX-License-Identifier: Elastic-2.0
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AVA_AGENT_STATE=/var/lib/ava-bot/harness AVA_PRIVATE_MOUNT=/var/lib/ava-bot
WORKDIR /opt/ava
COPY requirements.txt /opt/ava/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && install -d -o 1000 -g 1000 -m 0700 /var/lib/ava-bot \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-chat-public \
    && install -d -o 1000 -g 1000 -m 0700 /var/lib/ava-bot/harness \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-agent-public /run/ava-agent-trust
COPY . /opt/ava/ava_bot/
USER 1000:1000
HEALTHCHECK --interval=30s --timeout=3s --retries=3 CMD test "$(find /tmp/ava-bot-alive -mmin -1 2>/dev/null)"
CMD ["python", "-m", "ava_bot.main"]
