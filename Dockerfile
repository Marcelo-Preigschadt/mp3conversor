FROM node:22-bookworm-slim AS js
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=js /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --create-home --shell /usr/sbin/nologin lista
COPY --chown=lista:lista app.py .
COPY --chown=lista:lista static/ ./static/
USER lista
EXPOSE 10000
CMD ["sh","-c","exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
