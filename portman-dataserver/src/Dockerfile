FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORTMAN_DATA_DIR=/app/data

WORKDIR /app/src
RUN groupadd --system --gid 10001 portman && useradd --system --uid 10001 --gid 10001 --home-dir /app portman
COPY --chown=portman:portman . /app/src
RUN mkdir -p /app/data /app/logs && chown portman:portman /app/data /app/logs

USER portman
VOLUME ["/app/data"]
EXPOSE 8765

CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8765", "--auto-fetch"]
