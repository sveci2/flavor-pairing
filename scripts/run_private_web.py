#!/usr/bin/env python3
"""Local-only web launcher for a private package under
``data/imports_private/`` (CP12A Phase 1 private ingestion).

The public application factory, ``flavor_pairing_api.app.create_app``,
always resolves its package directory through ``resolve_package_dir``,
which *refuses* any path into the private-data marker — the public API
must never serve rights-restricted data. This script is the one
sanctioned exception (see ``flavor_pairing_api/app.py``'s ``_build_app``
docstring): it loads a private package directly with
:meth:`flavor_pairing.query.FlavorPackage.load` and builds the app with
``_build_app`` instead — deliberately never calling, and therefore never
weakening, ``create_app``/``resolve_package_dir``'s guard. Its own guard
(:func:`_require_private_path`) is the mirror image: it refuses any
package directory that does NOT lie inside ``data/imports_private/``, so
this launcher can never be pointed at a non-private (and therefore
already-public-servable) package by mistake.

Local-only by construction: the server always binds ``127.0.0.1`` (never
``0.0.0.0`` or any other interface) with ``debug=False`` and
``use_reloader=False`` — no debugger pin, no code reloading, no
auto-restart on file changes, and no accidental exposure beyond the local
machine.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # allow `python3 scripts/run_private_web.py`

from flask import Flask

from flavor_pairing.query import FlavorPackage, QueryError
from flavor_pairing.validation import PRIVATE_PATH_MARKER
from flavor_pairing_api.app import _build_app

DEFAULT_PACKAGE_DIR = REPO_ROOT / "data" / "imports_private" / "package"
HOST = "127.0.0.1"
DEFAULT_PORT = 5001


class PrivateWebError(Exception):
    """The private web launcher cannot start safely."""


def _require_private_path(label: str, path: Path) -> Path:
    resolved = Path(path).resolve()
    if PRIVATE_PATH_MARKER not in resolved.parts:
        raise PrivateWebError(
            f"{label} path {resolved} does not lie inside {PRIVATE_PATH_MARKER}; "
            f"this launcher only ever serves a private local package"
        )
    return resolved


def build_app(package_dir: Path) -> Flask:
    """Load a private package snapshot directly and assemble the Flask app.

    Deliberately bypasses ``flavor_pairing_api.app.create_app`` and its
    ``resolve_package_dir`` guard, which refuse any private-marker path by
    design for the public API — this is the one sanctioned exception,
    gated instead by :func:`_require_private_path` (the opposite check).

    Unlike ``create_app`` (which degrades to a package-less 503 app on a
    load failure, since it must never crash a shared server over one bad
    snapshot), a load failure here raises immediately: this is a local
    CLI tool for one developer debugging their own data, so failing loudly
    is more useful than silently serving a degraded app.
    """
    directory = _require_private_path("package", package_dir)
    try:
        package = FlavorPackage.load(directory)
    except QueryError as exc:
        raise PrivateWebError(f"failed to load private package: {exc}") from exc
    return _build_app(package)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--package-dir", default=str(DEFAULT_PACKAGE_DIR),
                        help="private package directory (must lie under data/imports_private/)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)

    try:
        app = build_app(Path(args.package_dir))
    except PrivateWebError as exc:
        print(f"REFUSING TO START: {exc}", file=sys.stderr)
        return 1

    app.run(host=HOST, port=args.port, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
