"""Mise en Place API."""

from typing import Annotated

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from mise.auth import current_user
from mise.errors import register_error_handlers
from mise.log import configure_logging
from mise.routers import grocery, imports, pantry, planner, plans, prices, profile, recipes


class Health(BaseModel):
    status: str


class Me(BaseModel):
    id: str


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="Mise en Place API", version="0.1.0")
    register_error_handlers(app)

    @app.get("/v1/health", operation_id="getHealth")
    def health() -> Health:
        return Health(status="ok")

    @app.get("/v1/me", operation_id="getMe")
    def me(user_id: Annotated[str, Depends(current_user)]) -> Me:
        return Me(id=user_id)

    app.include_router(profile.router)
    app.include_router(recipes.router)
    app.include_router(prices.router)
    app.include_router(planner.router)
    app.include_router(imports.router)
    app.include_router(pantry.router)
    app.include_router(plans.router)
    app.include_router(grocery.router)

    return app


app = create_app()
