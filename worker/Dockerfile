FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY nimbus_rag_worker ./nimbus_rag_worker

RUN useradd --create-home --uid 10001 worker
USER worker

CMD ["python", "-m", "nimbus_rag_worker"]
