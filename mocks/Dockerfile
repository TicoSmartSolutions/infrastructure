FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Third-party dependencies pinned with hashes (a tampered or unexpected release fails the
# build), installed first so code changes do not invalidate this layer. The project itself
# has no package to install: the source is copied below.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY app ./app
COPY data ./data

# The app never writes to disk, so a system user without a home is enough.
RUN useradd --system --no-create-home --shell /usr/sbin/nologin mocks
USER mocks

EXPOSE 8090 8091

# Both apps run in one process (see app/serve.py), so both ports must answer.
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=5 \
    CMD ["python", "-c", "import urllib.request as r; [r.urlopen(f'http://127.0.0.1:{p}/health', timeout=2) for p in (8090, 8091)]"]

CMD ["python", "-m", "app.serve"]
