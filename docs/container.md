# Container image

The WebUI ships with a multi-stage `Dockerfile` that builds a small, unprivileged
runtime image and a reusable dependency-only base image.

## Table of contents

- [Quick start](#quick-start)
- [Why `python:3.12-slim-bookworm`?](#why-python312-slim-bookworm)
- [Reusable base image](#reusable-base-image)
- [Persistence](#persistence)
- [Model downloads](#model-downloads)
- [Optional model runtimes](#optional-model-runtimes)
- [Health check](#health-check)
- [Environment variables](#environment-variables)

## Quick start

```bash
# Build and run on http://localhost:7070
make container-up

# Follow the container logs
docker logs -f kronos-webui

# Stop it
make container-down
```

Or with Compose:

```bash
docker compose up --build -d
docker compose logs -f
docker compose down
```

> Open **http://localhost:7070** (or `http://127.0.0.1:7070`). The app rejects
> requests whose `Host` is not `localhost`/`127.0.0.1`, so publish the port on
> the host loopback only.

## Why `python:3.12-slim-bookworm`?

This is the smallest *official* Python 3.12 base that can run the UI:

| Base | Approx. size | Works? | Reason |
| --- | --- | --- | --- |
| `python:3.12-alpine` | ~50 MB | ❌ | Alpine uses musl; PyTorch publishes glibc (manylinux) wheels only. |
| `gcr.io/distroless/python3-debian12` | ~75 MB | ❌ | Ships Python 3.11, not the required 3.12. |
| `python:3.12-slim-bookworm` | ~130 MB | ✅ | Debian slim + glibc; CPU torch wheels install cleanly. |

The final image is kept small by:

- installing **CPU-only torch** from `https://download.pytorch.org/whl/cpu`
  instead of the CUDA build (the single biggest saving);
- building in a separate stage so compilers and pip caches never reach the
  runtime image;
- excluding `.venv`, `env/`, `webui/.research`, `finetune*/`, tests and docs via
  `.dockerignore`.

## Reusable base image

Build only the dependency layer and use it as a base for other services:

```bash
make container-base          # tags kronos-webui-base:latest
# or
docker build --target base -t kronos-webui-base:latest .
```

A child image can then start with:

```dockerfile
FROM kronos-webui-base:latest
COPY my-service /app/my-service
CMD ["python", "-m", "my_service"]
```

## Persistence

The research SQLite database and the Hugging Face model cache live under
`/data`, which is a declared volume:

| Path | Contents |
| --- | --- |
| `/data/research/research.sqlite3` | Runs, comparisons, market-data cache |
| `/data/huggingface` | Downloaded Kronos checkpoints/tokenizers |

`make container-up` mounts the named volume `kronos-webui-data`. To use a host
directory instead:

```bash
docker run --rm -d --name kronos-webui \
  -p 127.0.0.1:7070:7070 \
  -v "$PWD/.container-data:/data" \
  kronos-webui:latest
```

## Model downloads

Kronos checkpoints are downloaded from Hugging Face on the first forecast and
cached in `/data/huggingface`. The container needs outbound network access for
that first run. To pre-seed the cache on the host, run `make download-models`
and mount your host cache:

```bash
-v "$HOME/.cache/huggingface:/data/huggingface"
```

## Optional model runtimes

TimesFM and Amazon Chronos are not installed by default because they add
hundreds of megabytes and are only needed for those model families.

```bash
# TimesFM
docker build --target runtime \
  --build-arg INSTALL_TIMESFM=1 \
  -t kronos-webui:timesfm .
# then run with:
docker run ... -e FORECAST_ANYTHING_TIMESFM=1 \
  -e FORECAST_ANYTHING_TIMESFM_BACKEND=torch kronos-webui:timesfm

# Amazon Chronos (creates the env/chronos virtualenv inside the image)
docker build --target runtime \
  --build-arg INSTALL_CHRONOS=1 \
  -t kronos-webui:chronos .
```

## Health check

The image defines a `HEALTHCHECK` that polls `/api/research/config` on
`127.0.0.1:7070`. `docker ps` shows `healthy` once the UI is ready.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `KRONOS_HOST` | `0.0.0.0` | Bind address inside the container |
| `KRONOS_PORT` | `7070` | Listen port |
| `KRONOS_RESEARCH_DIR` | `/data/research` | SQLite database directory |
| `HF_HOME` | `/data/huggingface` | Hugging Face cache |
| `KRONOS_DASHBOARD_URL` | `http://127.0.0.1:7070` | Base URL used in generated links |
