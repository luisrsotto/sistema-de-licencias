FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Montevideo \
    DATABASE_PATH=/data/licencias.db \
    LOGS_DIR=/data/logs

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY templates/ templates/

RUN useradd -r -u 1000 appuser && mkdir -p /data/logs && chown -R appuser /data
USER appuser

VOLUME ["/data"]
EXPOSE 2026

# 1 worker para evitar escrituras concurrentes en SQLite; hilos para concurrencia
CMD ["gunicorn", "--bind", "0.0.0.0:2026", "--workers", "1", "--threads", "4", "--access-logfile", "-", "app:app"]
