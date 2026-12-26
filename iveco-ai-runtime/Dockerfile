# One image for every component of the mock-up (Function Apps, crawler, tools); the command selects
# the component. IVECO: Azure Container Registry -> Functions / Container Apps / Container Instances.
# base image pinned by digest (Python 3.12.16); update deliberately
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp DATA_DIR=/app/data

# OCR (scanned pages, handwriting: eng + ita), libmagic (file type from magic bytes) and a basic font
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-ita libmagic1 \
    fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# exact versions, resolved once and committed (scripts/platform/lock_requirements.sh)
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY src ./src
COPY config ./config
COPY eval ./eval

# non-root; compose runs it read-only with a tmpfs /tmp and only the data folders it needs mounted
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app && mkdir -p /app/data && chown app /app/data
USER 1000:1000
EXPOSE 8000
CMD ["python", "-m", "src.platform.host", "--help"]
