FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    FACTKEEPER_HOME=/app FACTKEEPER_DEMO=1 FACTKEEPER_REPLAY_ONLY=1 PORT=8161 FORWARDED_ALLOW_IPS=127.0.0.1
WORKDIR /app
COPY requirements.lock pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir -c requirements.lock . && useradd -u 10001 -m keeper
# the synthetic company and the result files the Quality screen shows
COPY data/demo ./data/demo
COPY evals/results ./evals/results
COPY docs/simulation.json docs/mutation-results.json docs/reading-check.json docs/questions-check.json ./docs/
USER 10001
EXPOSE 8161
HEALTHCHECK --interval=30s --timeout=3s --start-period=40s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8161/health').status==200 else 1)"
# the visitors' private copies live in /tmp: run with --read-only --tmpfs /tmp
CMD ["sh", "-c", "exec uvicorn 'factkeeper.web:create_app' --factory --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS}"]
