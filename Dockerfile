# FabTwin image. NOT BUILT LOCALLY: Docker is not installed on the development machine;
# the first build happens in the `docker-smoke` CI job (.github/workflows/ci.yml).
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first (cached layer): pinned from requirements.lock, no resolver surprises.
COPY requirements.lock ./
RUN pip install -r requirements.lock

# Project (editable so REPO_ROOT resolves to /app and finds configs/ and evidence/).
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY configs ./configs
COPY evidence ./evidence
COPY cases ./cases
COPY scripts ./scripts
COPY app ./app
COPY docs ./docs
RUN pip install -e . --no-deps

EXPOSE 8501

# Default: a small case smoke (one case, 2 seeds, manifest validated against the schema).
# Dashboard instead: docker run -p 8501:8501 IMAGE streamlit run app/main.py \
#   --server.address=0.0.0.0
CMD ["python", "scripts/docker_smoke.py"]
