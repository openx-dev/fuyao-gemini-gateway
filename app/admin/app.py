"""Build the /admin Starlette sub-application (templates + static + routes)."""

from __future__ import annotations

from pathlib import Path

from starlette.applications import Starlette
from starlette.staticfiles import StaticFiles

from .routes import TEMPLATES_DIR, routes

STATIC_DIR = Path(__file__).resolve().parent / "static"


def build_admin_app() -> Starlette:
    from starlette.templating import Jinja2Templates

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    all_routes = list(routes) + [
        Route_static(),
    ]
    app = Starlette(routes=all_routes)
    app.state.templates = templates
    return app


def Route_static():
    from starlette.routing import Mount

    return Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static")
