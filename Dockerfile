FROM python:3.13-slim AS base

WORKDIR /app

# Install az CLI for token acquisition using mounted credentials
RUN apt-get update -qq && \
    apt-get install -y -qq curl gnupg lsb-release > /dev/null 2>&1 && \
    curl -sL https://aka.ms/InstallAzureCLIDeb | bash > /dev/null 2>&1 && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Install dependencies first for caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Create non-root user with home directory for az CLI config
RUN groupadd -r appuser && useradd -r -g appuser -d /home/appuser -m appuser

# Copy source
COPY . .

# Create data directory and set ownership
RUN mkdir -p /data && chown -R appuser:appuser /app /data

ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/data/approvals.db

# Run as non-root
USER appuser

EXPOSE 51032

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:51032/health', timeout=5).raise_for_status()" || exit 1

CMD ["python", "-m", "src.main"]

# ── Test stage ─────────────────────────────────────────────────────────
FROM base AS test

USER root
RUN pip install --no-cache-dir pytest pytest-asyncio httpx
USER appuser

CMD ["python", "-m", "pytest", "tests/", "-v", "--tb=short"]
