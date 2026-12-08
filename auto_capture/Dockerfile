FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY actremotelink_sender.py server.py ./
COPY actremotelink_agent.elf actremotelink_pin_notify.elf ./

ENV PS5_HOST=192.168.1.21 \
    LOADER_PORT=9021 \
    AGENT_PORT=31337 \
    CAPTURE_PORT=18082

EXPOSE 18082
HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18082/health', timeout=3)"

CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "18082"]
