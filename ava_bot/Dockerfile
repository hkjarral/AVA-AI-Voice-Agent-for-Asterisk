# SPDX-License-Identifier: Elastic-2.0
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/ava
COPY requirements.txt /opt/ava/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && install -d -o 1000 -g 1000 -m 0700 /var/lib/ava-bot \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-chat-public
COPY . /opt/ava/ava_bot/
USER 1000:1000
CMD ["python", "-m", "ava_bot.main"]
