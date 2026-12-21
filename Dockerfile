# syntax=docker/dockerfile:1.7
#
# Smallest practical base image for the Forecast Anything WebUI.
#
# `python:3.12-slim-bookworm` is the smallest *official* Python 3.12 image
# that can run this UI:
#   * The UI requires Python 3.12 (see Makefile setup-env).
#   * PyTorch publishes manylinux (glibc) wheels only, so Alpine/musl
#     (`python:3.12-alpine`, ~50 MB) cannot install torch.
#   * Distroless Python ships 3.11, not 3.12.
# The image is kept small by using CPU-only torch wheels and a multi-stage
# build that drops build tooling from the final image.
#
# Build just the reusable dependency layer:
#   docker build --target base -t kronos-webui-base:latest .
#
# Build the runnable UI:
#   docker build --target runtime -t kronos-webui:latest .

ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------------------
# base: Python + all runtime dependencies. Reuse this image as a base for
# other services that need the same scientific/ML stack.
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS base

ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
ARG INSTALL_TIMESFM=1
ARG INSTALL_CHRONOS=1

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# libgomp1 is required by the CPU torch build. Keep the layer small by
# removing apt lists in the same step.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && python -m venv "$VIRTUAL_ENV" \
 && pip install --upgrade pip

WORKDIR /app

COPY requirements.txt /tmp/requirements-root.txt
COPY webui/requirements.txt /tmp/requirements-webui.txt
COPY webui/requirements-timesfm.txt /tmp/requirements-timesfm.txt
COPY webui/requirements-chronos.txt /tmp/requirements-chronos.txt

# Install CPU-only torch first so the later requirements pass does not pull
# the much larger CUDA build from PyPI.
# matplotlib and pytest are not imported by the WebUI runtime (they are only
# used by offline finetune/benchmark scripts), so skip them to keep the image
# small. safetensors is kept: huggingface_hub uses it to load checkpoints.
RUN pip install --index-url "${TORCH_INDEX_URL}" "torch>=2.1" \
 && grep -vE '^(matplotlib|pytest)([<>=!~]|$)' /tmp/requirements-root.txt > /tmp/requirements-runtime.txt \
 && grep -vE '^(matplotlib|pytest)([<>=!~]|$)' /tmp/requirements-webui.txt >> /tmp/requirements-runtime.txt \
 && pip install -r /tmp/requirements-runtime.txt

# Optional extra model runtimes. Off by default because each adds hundreds of
# megabytes and is only needed for those specific model families.
RUN if [ "${INSTALL_TIMESFM}" = "1" ]; then \
        pip install -r /tmp/requirements-timesfm.txt; \
    fi \
 && if [ "${INSTALL_CHRONOS}" = "1" ]; then \
        python -m venv /app/env/chronos \
        && /app/env/chronos/bin/pip install --upgrade pip \
        && /app/env/chronos/bin/pip install -r /tmp/requirements-chronos.txt; \
    fi

# ---------------------------------------------------------------------------
# runtime: the UI itself. Runs as an unprivileged user, persists the research
# SQLite database and Hugging Face model cache under /data.
# ---------------------------------------------------------------------------
FROM base AS runtime

LABEL org.opencontainers.image.title="Kronos Forecast Anything WebUI" \
      org.opencontainers.image.description="Local stock and time-series forecasting UI" \
      org.opencontainers.image.source="https://github.com/shiyu-coder/Kronos"

ENV KRONOS_HOST=0.0.0.0 \
    KRONOS_PORT=7070 \
    KRONOS_RESEARCH_DIR=/data/research \
    HF_HOME=/data/huggingface \
    KRONOS_DASHBOARD_URL=http://127.0.0.1:7070 \
    FORECAST_ANYTHING_TIMESFM=1 \
    FORECAST_ANYTHING_TIMESFM_BACKEND=torch

RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid app --no-create-home --home-dir /app \
            --shell /usr/sbin/nologin app \
 && mkdir -p /data/research /data/huggingface \
 && chown -R app:app /data

COPY --chown=app:app . /app

USER app
WORKDIR /app

EXPOSE 7070
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request,sys; port=os.environ.get('KRONOS_PORT','7070'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/api/research/config', timeout=4).status == 200 else 1)"]

CMD ["python", "-m", "webui.container"]
