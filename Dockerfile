FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml ./
COPY digest ./digest
RUN pip install --no-cache-dir .
COPY config.toml ./
COPY fixtures ./fixtures
EXPOSE 8000
# Demo mode: saved source answers, no API keys, page on :8000.
CMD ["python", "-m", "digest", "demo", "--port", "8000", "--dir", "/tmp/demo"]
