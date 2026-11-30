# SPDX-License-Identifier: Elastic-2.0
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/ava
COPY requirements.txt /opt/ava/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && install -d -o 1000 -g 1000 -m 0700 /var/lib/ava-agent \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-agent-public \
    && install -d -o 1000 -g 1000 -m 0755 /run/ava-agent-trust
COPY . /opt/ava/ava_agent/
USER 1000:1000
EXPOSE 3010
CMD ["python", "-m", "ava_agent.main"]
