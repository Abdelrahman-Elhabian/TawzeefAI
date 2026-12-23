# TawzeefAI v1.0 — Production Python 3.12 container (non-root)
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_ENV=production \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 tawzeef \
    && useradd --uid 10001 --gid tawzeef --home-dir /app --shell /usr/sbin/nologin tawzeef

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=tawzeef:tawzeef alembic.ini manage.py /app/
COPY --chown=tawzeef:tawzeef app /app/app
COPY --chown=tawzeef:tawzeef ui ./ui
COPY --chown=tawzeef:tawzeef data /app/data
COPY --chown=tawzeef:tawzeef evaluation /app/evaluation

RUN mkdir -p /app/vault_data /app/tts_cache \
    && chown -R tawzeef:tawzeef /app/vault_data /app/tts_cache \
    && chmod 700 /app/vault_data

USER tawzeef

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
