FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY static ./static
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000
# One worker only: a single process must own the controller connection.
CMD ["sh", "-c", "exec uvicorn app:app --host ${LISTEN:-0.0.0.0} --port ${PORT:-8090} --workers 1 --timeout-graceful-shutdown 2 --no-access-log"]
