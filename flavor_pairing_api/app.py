"""Application factory for the read-only flavor-pairing HTTP API (CP9/CP10).

``create_app(package_dir=...)`` loads one ``FlavorPackage`` snapshot at
startup (never per request) and stores it under ``app.extensions``; all
request handlers only read that snapshot, so the API is read-only by
construction. Package directory precedence: explicit argument, then the
``FLAVOR_PACKAGE_DIR`` environment variable, then ``data/sample``.

The resolved directory (symlinks followed) is refused when any exact
path component equals the private-data marker — the API must never serve
rights-restricted data. If the package cannot be loaded, the app still
starts in a degraded state: ``/health`` and every ``/api/v1`` route
return 503, response bodies carry no filesystem path or exception text,
and the detailed error goes to the server log only. The HTML web UI
(``flavor_pairing_web``'s "web" blueprint, CP10) reads the same
``app.extensions`` snapshot and degrades the same way, rendering a
generic HTML 503 with no filesystem or ``QueryError`` detail.

JSON output is deterministic: sorted keys, raw UTF-8, and the shared
``flavor_pairing.serialization`` payloads (NULL stays ``null``). Errors
on ``/health`` and every ``/api/v1`` path stay JSON (``_wants_json``);
errors on every other path — the web UI — render as HTML via
``flavor_pairing_web.routes.render_html_error``. All HTML responses
(normal pages and HTML error pages alike) carry a strict
Content-Security-Policy header; JSON responses are left untouched.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional, Union

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

from flavor_pairing.query import FlavorPackage, QueryError
from flavor_pairing.validation import PRIVATE_PATH_MARKER
from flavor_pairing_api.routes import EXTENSION_KEY, api_v1
from flavor_pairing_web.routes import render_html_error, web

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACKAGE_DIR = REPO_ROOT / "data" / "sample"
PACKAGE_DIR_ENV_VAR = "FLAVOR_PACKAGE_DIR"

_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'none'; style-src 'self'; "
    "img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)


def _wants_json(path: str) -> bool:
    return path == "/health" or path == "/api/v1" or path.startswith("/api/v1/")


class PrivatePackageDirError(ValueError):
    """The configured package directory resolves into the private data path."""


def resolve_package_dir(package_dir: Optional[Union[str, Path]] = None) -> Path:
    """Resolve the package directory to serve and enforce the private boundary.

    Precedence: explicit ``package_dir`` argument, then the
    ``FLAVOR_PACKAGE_DIR`` environment variable, then ``data/sample``.
    The path is fully resolved (symlinks followed) before checking, and
    is rejected only when an exact resolved component equals the marker —
    a longer directory name merely containing it is not the private path.
    """
    if package_dir is None:
        env_value = os.environ.get(PACKAGE_DIR_ENV_VAR)
        package_dir = Path(env_value) if env_value else DEFAULT_PACKAGE_DIR
    resolved = Path(package_dir).resolve()
    if PRIVATE_PATH_MARKER in resolved.parts:
        raise PrivatePackageDirError(
            "refusing to serve a package from the private data directory"
        )
    return resolved


def create_app(package_dir: Optional[Union[str, Path]] = None) -> Flask:
    """Resolve, load, and serve one package snapshot (see module docstring).

    Always goes through :func:`resolve_package_dir` — never bypassed or
    weakened here — so a path into the private-data marker is refused
    before anything is read. A load failure degrades to a package-less app
    rather than raising: the detailed ``QueryError`` (which may contain
    filesystem paths) is logged server-side only and never reaches a
    response body.
    """
    directory = resolve_package_dir(package_dir)
    try:
        package: Optional[FlavorPackage] = FlavorPackage.load(directory)
    except QueryError as exc:
        # Server log only; QueryError text may contain filesystem paths,
        # which must never reach a response body.
        logging.getLogger(__name__).error("flavor package failed to load: %s", exc)
        package = None
    return _build_app(package)


def _build_app(package: Optional[FlavorPackage]) -> Flask:
    """Assemble a Flask app around an already-resolved package snapshot.

    Private/internal — every normal caller goes through :func:`create_app`,
    which resolves and loads the package via :func:`resolve_package_dir`
    (refusing any path into the private-data marker) before calling this. The one
    exception is ``scripts/run_private_web.py``, a local-only launcher that
    loads a private package directly with :meth:`FlavorPackage.load` and
    calls this function instead of ``create_app`` — deliberately never
    calling, and therefore never weakening, ``resolve_package_dir``'s
    guard. This function itself has no path-safety opinion of any kind;
    that policy lives entirely in its two callers.
    """
    app = Flask(__name__)
    app.json.sort_keys = True
    app.json.ensure_ascii = False

    app.extensions[EXTENSION_KEY] = package

    app.register_blueprint(api_v1, url_prefix="/api/v1")
    app.register_blueprint(web)

    @app.get("/health")
    def health():
        if app.extensions[EXTENSION_KEY] is None:
            return jsonify({"status": "unavailable"}), 503
        return jsonify({"status": "ok"})

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        if _wants_json(request.path):
            code = (exc.name or "error").lower().replace(" ", "_")
            return jsonify({"error": code, "message": exc.description}), exc.code or 500
        return render_html_error(exc)

    @app.after_request
    def add_content_security_policy(response):
        if response.mimetype == "text/html":
            response.headers["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY
        return response

    return app
