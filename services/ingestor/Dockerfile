FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config/ ./config/
COPY src/ ./src/

RUN useradd --system --uid 10001 --create-home appuser \
    && mkdir -p /var/lib/ingestor \
    && chown -R appuser:appuser /app /var/lib/ingestor

USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, time, sys; p='/tmp/ingestor.healthy'; sys.exit(0 if os.path.exists(p) and (time.time() - os.path.getmtime(p)) < 90 else 1)"

CMD ["python", "-m", "src.main"]
