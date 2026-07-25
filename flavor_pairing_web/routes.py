"""Route handlers for the read-only HTML web UI (CP10).

Every entity page follows the same query-and-render path the JSON API
uses: resolve through ``FlavorPackage.query`` / ``query_by_id`` (exact
``strip().casefold()`` canonical-name lookup, or exact entity-ID lookup —
no fuzzy, plural, alias, substring, or automatic matching) and render the
resulting ``EntityQueryResult`` with Jinja templates. Handlers add no
matching, merging, aggregation, scoring, or write behavior of any kind;
stored NULLs render as the literal text "—" in templates only — the
Python value stays ``None`` everywhere else.

Errors: unknown name/ID -> HTML 404 (``not_found.html``); ambiguous
canonical name -> HTML 409 (``ambiguous.html``) with sorted candidate IDs
linking to the ID route; blank/missing search -> HTML 400 rendering the
home page with a validation message; package unavailable -> HTML 503
(``unavailable.html``) with no filesystem detail. ``render_html_error``
is used by the app-level HTTPException handler so web-route errors that
never reach a view function (unmatched paths, disallowed methods) also
render as HTML instead of the JSON API's error schema.
"""

from __future__ import annotations

from flask import Blueprint, current_app, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from flavor_pairing.query import AmbiguousEntityError, FlavorPackage
from flavor_pairing_api.routes import EXTENSION_KEY

web = Blueprint(
    "web",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/web-static",
)


@web.app_template_filter("show")
def show_filter(value):
    """Presentation-only null rendering: a stored NULL becomes '—'."""
    return "—" if value is None else value


def _package() -> FlavorPackage:
    return current_app.extensions[EXTENSION_KEY]


@web.before_request
def require_loaded_package():
    if current_app.extensions[EXTENSION_KEY] is None:
        return render_template("unavailable.html"), 503
    return None


def _sorted_named_entities():
    package = _package()
    return sorted(
        (entity for entity in package.entities if entity.canonical_name),
        key=lambda entity: entity.canonical_name.casefold(),
    )


@web.get("/")
def index():
    return render_template("index.html", entities=_sorted_named_entities())


@web.get("/search")
def search():
    name = request.args.get("name")
    if name is None or not name.strip():
        return (
            render_template(
                "index.html",
                entities=_sorted_named_entities(),
                error="Enter a name to search.",
            ),
            400,
        )
    return redirect(url_for("web.entity_by_name", name=name))


@web.get("/entities/<path:name>")
def entity_by_name(name: str):
    package = _package()
    try:
        result = package.query(name)
    except AmbiguousEntityError as exc:
        return (
            render_template(
                "ambiguous.html", name=name, candidates=sorted(exc.candidates)
            ),
            409,
        )
    if result is None:
        return (
            render_template(
                "not_found.html",
                title="Entity not found",
                message=(
                    f"No entity has canonical name {name!r} "
                    "(exact match after trim and casefold; no fuzzy matching)."
                ),
            ),
            404,
        )
    return render_template("entity.html", result=result)


@web.get("/entities/id/<entity_id>")
def entity_by_id(entity_id: str):
    result = _package().query_by_id(entity_id)
    if result is None:
        return (
            render_template(
                "not_found.html",
                title="Entity not found",
                message=f"No entity has ID {entity_id!r}.",
            ),
            404,
        )
    return render_template("entity.html", result=result)


def render_html_error(exc: HTTPException):
    """HTML rendering for errors that never reach a web view function.

    Covers requests outside ``/api/v1`` and ``/health`` that Flask's own
    routing/dispatch machinery rejects before any view runs — unmatched
    paths (404) and disallowed methods (405) on web routes. Werkzeug's
    ``name``/``description`` are generic, static strings; never
    filesystem paths or ``QueryError`` text.
    """
    status = exc.code or 500
    if status == 503:
        return render_template("unavailable.html"), 503
    return (
        render_template("not_found.html", title=exc.name, message=exc.description),
        status,
    )
