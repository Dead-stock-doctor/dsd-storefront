# Builds from this repo alone: docker build -t dsd-storefront .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /uvx /bin/
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# dsd-contracts and dsd-common come from the public GitHub repos at the tags in uv.lock. DSD_GIT_BASE only lets a
# build read them from a mirror instead (e.g. before the repos are pushed); the default changes nothing.
ARG DSD_GIT_BASE=https://github.com/dead-stock-doctor/
COPY pyproject.toml uv.lock ./
RUN GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="url.${DSD_GIT_BASE}.insteadOf" GIT_CONFIG_VALUE_0="https://github.com/dead-stock-doctor/" \
    uv sync --frozen --no-dev --no-install-project
COPY . .

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /app /app
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
EXPOSE 8011
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8011"]
