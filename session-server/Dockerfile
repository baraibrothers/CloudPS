FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Prefer offline wheels when present (Chromebox Docker DNS can fail).
COPY requirements.txt .
COPY wheels/ ./wheels/

RUN useradd --create-home --uid 10001 appuser || true \
    && if ls wheels/*.whl >/dev/null 2>&1; then \
         pip install --no-index --find-links=./wheels -r requirements.txt; \
       else \
         pip install -r requirements.txt; \
       fi \
    && rm -rf ./wheels

COPY app ./app

RUN mkdir -p /data && chown -R appuser:appuser /data /app || true
USER appuser

EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
