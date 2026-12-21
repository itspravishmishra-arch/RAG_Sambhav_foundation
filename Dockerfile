# Build:  docker build -t text2sql-chatbot .
# Run:    docker run --env-file .env -p 8000:8000 -v $(pwd)/okf_bundle:/app/okf_bundle:ro -v $(pwd)/config:/app/config:ro text2sql-chatbot
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ENVIRONMENT=production AUTH_MODE=jwt
WORKDIR /app
COPY requirements.txt requirements-server.txt ./
RUN pip install --no-cache-dir -r requirements-server.txt
COPY . .
RUN useradd --system --uid 10001 app && mkdir -p /app/logs && chown app /app/logs
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uvicorn", "server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
