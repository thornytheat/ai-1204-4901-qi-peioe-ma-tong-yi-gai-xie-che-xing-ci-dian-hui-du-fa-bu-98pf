FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    OE_REWRITER_HOST=0.0.0.0 \
    OE_REWRITER_PORT=8000 \
    OE_REWRITER_DB=/app/data/oe_rewriter.sqlite3 \
    OE_REWRITER_POLICY=/app/configs/oe_rewrite_policy.json

WORKDIR /app

COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests
COPY README.md pyproject.toml requirements.txt ./

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["python3", "-m", "auto_oe_rewriter.api"]
