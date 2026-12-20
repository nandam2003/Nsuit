#!/bin/sh
set -eu

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
    echo "Running database migrations..."
    if [ -n "${DATABASE_URL_UNPOOLED:-}" ]; then
        DATABASE_URL="${DATABASE_URL_UNPOOLED}" python manage.py migrate --noinput
    else
        python manage.py migrate --noinput
    fi
fi

exec gunicorn config.wsgi:application \
    --bind "0.0.0.0:${PORT:-8000}" \
    --workers "${WEB_CONCURRENCY:-2}" \
    --timeout "${GUNICORN_TIMEOUT:-120}" \
    --max-requests 500 \
    --max-requests-jitter 50 \
    --access-logfile - \
    --error-logfile -
