# Support Inbox Copilot - container image
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SIC_HOST=0.0.0.0 \
    SIC_PORT=8000

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

COPY data ./data
RUN useradd --create-home --uid 10001 app && mkdir -p /app/output && chown app /app/output
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"

# Process the inbox, write output/, then serve the dashboard.
CMD ["support-inbox-copilot", "run"]
