"""Gunicorn production configuration (CP11).

Bind is container-internal only — the production Compose configuration
publishes no host port for the app service; Caddy is the sole
public-facing process (see docs/DEPLOYMENT.md). ``preload_app`` loads and
validates the FlavorPackage snapshot once in the master process before
forking workers: a broken/missing package fails fast at startup instead
of per-worker, and workers never re-read the CSVs. ``worker_tmp_dir`` on
tmpfs avoids slow/full-disk issues with Gunicorn's worker heartbeat file
inside a container. Logs go to stdout/stderr (``capture_output``
redirects worker stdout/stderr there too) for container log capture,
never to files inside the image. The access log records
``X-Forwarded-For`` since Caddy, not Gunicorn, terminates the client
connection in production.
"""

from __future__ import annotations

import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
preload_app = True
worker_tmp_dir = "/dev/shm"
capture_output = True

timeout = 30
graceful_timeout = 30
keepalive = 5

accesslog = "-"
errorlog = "-"
access_log_format = '%({x-forwarded-for}i)s %(h)s "%(r)s" %(s)s %(b)s %(L)ss'
