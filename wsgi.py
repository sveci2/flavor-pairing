"""Production WSGI entry point (CP11).

Gunicorn (or any other WSGI server) imports ``app`` from this module —
``gunicorn -c gunicorn.conf.py wsgi:app``. Delegates entirely to the
existing application factory; package directory precedence is unchanged
(explicit argument, then ``FLAVOR_PACKAGE_DIR``, then ``data/sample``)
since no directory is passed here.
"""

from __future__ import annotations

from flavor_pairing_api import create_app

app = create_app()
