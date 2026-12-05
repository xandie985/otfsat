# Bench image: the native setup (Python 3.12.13, same engine versions) inside a Linux container, so the kernel's
# cgroup accounting can measure each engine's memory and CPU and enforce limits.
FROM python:3.12.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OTFSAT_ROOT=/app
WORKDIR /app
COPY docker/requirements.lock /tmp/requirements.lock
RUN pip install -r /tmp/requirements.lock
COPY pyproject.toml README.md ./
COPY otfsat ./otfsat
RUN pip install --no-deps . && mkdir -p /app/data /app/results
# data/raw is mounted read-only at run time; masters and task copies are built inside the container.
