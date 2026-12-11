FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ingest.py .
COPY node_status.py .
COPY hub_arrival.py .
COPY hub_commands.py .
COPY healthcheck.py .
CMD ["python", "-u", "ingest.py"]
