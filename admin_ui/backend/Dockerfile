FROM python:3.11-slim-bookworm
ENV ENABLE_API_DOCS=false

WORKDIR /app

# Install system dependencies if needed (e.g. curl for healthchecks)
RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Expose port 8000
EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn main:app --ws-max-size 98304 --http services.proxy_peer:PeerAwareHTTPProtocol --forwarded-allow-ips \"${AAVA_TRUSTED_PROXIES:-${FORWARDED_ALLOW_IPS:-127.0.0.1}}\" --host 0.0.0.0 --port 8000"]
