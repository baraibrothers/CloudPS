FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY actremotelink_sender.py server.py ./
COPY actremotelink_agent.elf actremotelink_pin_notify.elf ./

ENV PS5_HOST=192.168.1.21
ENV LOADER_PORT=9021
ENV AGENT_PORT=31337
ENV CAPTURE_PORT=18082

EXPOSE 18082
CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "18082"]
