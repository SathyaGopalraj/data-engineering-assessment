# syntax=docker/dockerfile:1

FROM python:3.11-slim AS builder

WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --upgrade pip \
    && python -m pip install --prefix=/install -r requirements.txt

FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/datasets \
    OUTPUT_DIR=/app/outputs

WORKDIR /app

COPY --from=builder /install /usr/local
COPY datasets /app/datasets
COPY solutions/submissions/sathya.gopalraj/01_foundations /app/etl

RUN mkdir -p /app/outputs

ENTRYPOINT ["python", "/app/etl/etl_pipeline.py"]
