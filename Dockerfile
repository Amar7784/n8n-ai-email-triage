FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
RUN useradd --create-home inboxflow && mkdir -p data/state && chown -R inboxflow data/state
USER inboxflow
# Anyone who can reach a container's port can use the API, so the app refuses to start without a token of 32+
# characters (SERVICE_TOKEN). docker-compose.yml turns this off because it only listens on localhost.
ENV REQUIRE_AUTH=true
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=2)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
