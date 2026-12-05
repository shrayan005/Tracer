# Tracer backend: ONE image for the API, both arq workers and the migrations.
# docker-compose.yml (repo root) picks what each container runs with its `command:`.
FROM python:3.14-slim-trixie

# ocrmypdf brings Tesseract + English: scanned PDFs are OCR'd (app/integrations/extraction/ocr.py finds it on PATH)
RUN apt-get update \
 && apt-get install -y --no-install-recommends ocrmypdf \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=60 \
    PIP_RETRIES=10

WORKDIR /app

# dependencies first: this layer is rebuilt only when the lock file changes, not on every code edit
COPY requirements.lock.txt .
RUN pip install -r requirements.lock.txt

COPY . .

# not root; uid 1000 = the usual WSL user, so files written to the bind-mounted data/ stay yours
RUN useradd --uid 1000 --create-home tracer && mkdir -p data/files data/models && chown -R tracer /app/data
USER tracer

EXPOSE 8010
# --forwarded-allow-ips=*: take the client IP from nginx's X-Forwarded-For (the per-IP login limits).
# Safe only because compose publishes this port on 127.0.0.1, so nothing outside this machine reaches it directly.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--proxy-headers", "--forwarded-allow-ips=*"]
