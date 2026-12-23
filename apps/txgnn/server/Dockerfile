# syntax=docker/dockerfile:1
#
# TxGNN server: Flask app behind gunicorn, serving the compiled front end in
# build/ and the data in txgnn_data_v2/. Neo4j settings come from NEO4J_*
# environment variables at run time; nothing secret is baked in.
#
#   docker build -t txgnn-server apps/txgnn/server
#   docker run --read-only --tmpfs /tmp --cap-drop ALL \
#     --security-opt no-new-privileges -p 8000:8000 \
#     -e NEO4J_URI -e NEO4J_USER -e NEO4J_PASSWORD txgnn-server

# python:3.13-slim (Debian trixie), multi-arch index digest.
ARG PYTHON_IMAGE=python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

# ---- build stage: dependencies into a virtualenv, wheels only, hashes checked
# PYTHON_IMAGE carries both the tag and the digest.
# hadolint ignore=DL3006
FROM ${PYTHON_IMAGE} AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY requirements.lock /tmp/requirements.lock
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-deps --require-hashes --only-binary=:all: \
       -r /tmp/requirements.lock \
    && /opt/venv/bin/python -m pip uninstall -y pip \
    && /opt/venv/bin/python -m compileall -q /opt/venv/lib

# ---- runtime stage
# hadolint ignore=DL3006
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

# Fixed non-root user; no home directory, no login shell. pip is removed from
# the base interpreter since nothing installs packages at run time.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
       --home-dir /nonexistent --shell /usr/sbin/nologin app \
    && python -m pip uninstall -y pip \
    && rm -rf /root/.cache

COPY --from=build /opt/venv /opt/venv

# Application files: owned by root, readable (not writable) by the app user.
WORKDIR /app
COPY application.py api.py config.py database.py utils.py vis.py gunicorn.conf.py ./
COPY build/ ./build/
COPY txgnn_data_v2/ ./txgnn_data_v2/
RUN chown -R root:root /app && chmod -R u=rwX,go=rX /app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]

CMD ["gunicorn", "--config", "gunicorn.conf.py", "application:application"]
