# Build context is the repo root: docker build -f services/storefront/Dockerfile .
FROM python:3.12-slim
# Tesseract reads the text on photos of KYC documents. It runs here: no document leaves the store's server.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
WORKDIR /repo
COPY . .
RUN uv sync --frozen --no-dev --package dsd-storefront
WORKDIR /repo/services/storefront
EXPOSE 8011
CMD ["/repo/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8011"]
