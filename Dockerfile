# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DJANGO_SETTINGS_MODULE=config.settings.production

# Install native runtime dependencies for WeasyPrint PDF rendering and Pillow
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libharfbuzz-subset0 \
        libgdk-pixbuf-2.0-0 \
        libcairo2 \
        shared-mime-info \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python production dependencies
COPY requirements/ ./requirements/
RUN pip install -r requirements/production.txt

# Copy Django project and entrypoint
COPY nsuite/ ./nsuite/
COPY docker-entrypoint.sh ./docker-entrypoint.sh
RUN sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod +x /app/docker-entrypoint.sh

# Create non-root user and prepare writable runtime directories
RUN groupadd --system app && useradd --system --gid app app \
    && mkdir -p /app/nsuite/staticfiles /app/nsuite/media/invoices \
    && chown -R app:app /app

WORKDIR /app/nsuite

USER app

# Collect static assets at build time using WhiteNoise manifest storage
RUN SECRET_KEY="build-only-placeholder-key-not-used-at-runtime" \
    ALLOWED_HOSTS="localhost" \
    python manage.py collectstatic --noinput

EXPOSE 8000

CMD ["/app/docker-entrypoint.sh"]
