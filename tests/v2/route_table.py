"""The app's route table as it is served, whatever the FastAPI version.

FastAPI 0.141 stopped copying an included router's routes into ``app.routes``:
the table now holds one lazy ``_IncludedRouter`` per ``include_router`` call,
whose routes carry the prefix and the router's dependencies only once resolved.
A test that walks ``app.routes`` then sees no ``/v2`` route at all, so the
checks that every route runs ``verify_token`` or accepts no SPARQL string
would pass over nothing. ``fastapi.routing.iter_route_contexts`` resolves them;
before 0.141 the table was already flat.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi.routing import APIRoute

try:
    from fastapi.routing import iter_route_contexts
except ImportError:  # FastAPI < 0.141: included routes are already in app.routes
    iter_route_contexts = None

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.dependencies.models import Dependant
    from starlette.routing import BaseRoute


@dataclass(frozen=True)
class ServedRoute:
    """One route with the path, methods and dependencies it is served with."""

    route: BaseRoute
    path: str | None
    methods: frozenset[str] = field(default_factory=frozenset)
    # None for a route FastAPI cannot describe (a raw Starlette route, a mount).
    dependant: Dependant | None = None

    @property
    def is_api_route(self) -> bool:
        return isinstance(self.route, APIRoute)


def served_routes(app: FastAPI) -> list[ServedRoute]:
    """Every route of ``app``, with included routers resolved."""
    if iter_route_contexts is None:
        views: list[tuple[BaseRoute, Any]] = [(route, route) for route in app.routes]
    else:
        views = [
            (context.route, context) for context in iter_route_contexts(app.routes)
        ]
    return [
        ServedRoute(
            route=route,
            path=getattr(view, "path", None),
            methods=frozenset(getattr(view, "methods", None) or ()),
            dependant=getattr(view, "dependant", None)
            if isinstance(route, APIRoute)
            else None,
        )
        for route, view in views
    ]
