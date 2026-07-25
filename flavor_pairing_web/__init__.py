"""flavor_pairing_web: read-only HTML web UI over flavor_pairing.query (CP10).

Registers one Flask blueprint ("web") onto the existing
``flavor_pairing_api.create_app`` factory — no second application
factory, no write routes, no fuzzy/alias resolution beyond what the
query layer already provides.
"""

from flavor_pairing_web.routes import web

__all__ = ["web"]
