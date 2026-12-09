FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    KB_DATA_DIR=/data
WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY kb_mcp ./kb_mcp
RUN pip install --no-cache-dir ".[google]" && useradd --create-home --uid 1000 kb && mkdir /data && chown kb /data
COPY demo-data ./demo-data
COPY docker-entrypoint.sh /usr/local/bin/

VOLUME /data
EXPOSE 8000
# Ingests every configured source at start and then every 30 minutes, and serves /mcp.
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["kb-mcp", "serve", "--host", "0.0.0.0", "--port", "8000", "--ingest-every", "30"]
