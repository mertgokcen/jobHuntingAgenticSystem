# One image for the API, the Celery worker and the CLI; docker-compose.yml picks the command.
# Base image pinned by digest (Dependabot keeps it current) so builds are reproducible and can't be swapped.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    JOBHUNT_DATA_DIR=/app/data \
    JOBHUNT_OUTPUT_DIR=/app/output \
    JOBHUNT_LOG_DIR=/app/logs

WORKDIR /app

# Security updates for the OS packages the base image ships with (Trivy fails the build on fixable HIGH/CRITICAL).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

# Dependencies first, read from pyproject.toml, so code changes don't reinstall everything.
COPY pyproject.toml .
RUN pip install --upgrade pip setuptools \
 && python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; \
print('\n'.join(p['dependencies'] + p['optional-dependencies']['api']))" > /tmp/requirements.txt \
 && pip install -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt

# Non-root user. Match UID to your host user on Linux so files in the mounted data folder stay yours.
ARG UID=1000
RUN useradd --create-home --uid "${UID}" app \
 && mkdir -p /app/data /app/output /app/logs \
 && chown -R app:app /app

COPY --chown=app:app jobhunt ./jobhunt

USER app
EXPOSE 5000
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "60", "jobhunt.api:create_app()"]
