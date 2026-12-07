FROM python:3.11-slim
RUN pip install --no-cache-dir 'aiohttp>=3.10,<4' 'numpy>=1.24,<3' 'websockets>=15,<16' 'pydantic>=2,<3' PyYAML structlog tenacity python-dotenv prometheus-client
USER 65534:65534
WORKDIR /fixture
