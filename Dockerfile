# Minimal production image (CP11). Runs the existing create_app() factory
# under Gunicorn only — never Flask's development server. Non-root, single
# exposed port, and only the public data/sample package is ever copied in;
# every rights-restricted data directory is excluded from the build context
# by .dockerignore and never reaches this Dockerfile, let alone the image.

FROM python:3.12-slim

# Create the non-root user before copying files so ownership can be set on
# COPY directly, avoiding a duplicate-sized `chown -R` layer.
RUN useradd --system --no-create-home --uid 10001 appuser

WORKDIR /app

COPY requirements-prod.txt requirements-api.txt ./
RUN pip install --no-cache-dir -r requirements-prod.txt

COPY --chown=appuser:appuser flavor_pairing ./flavor_pairing
COPY --chown=appuser:appuser flavor_pairing_api ./flavor_pairing_api
COPY --chown=appuser:appuser flavor_pairing_web ./flavor_pairing_web
COPY --chown=appuser:appuser wsgi.py gunicorn.conf.py ./

# Only the public demo sample — no other data/ subdirectory is copied.
COPY --chown=appuser:appuser data/sample ./data/sample

USER appuser

ENV FLAVOR_PACKAGE_DIR=/app/data/sample \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" || exit 1

CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
