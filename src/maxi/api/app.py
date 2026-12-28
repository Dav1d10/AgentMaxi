from fastapi import FastAPI

from maxi.api.observability import HttpObservability
from maxi.config import Settings


def health() -> dict[str, str]:
    return {"status": "ok"}


def create_app() -> FastAPI:
    settings = Settings.from_environment()
    application = FastAPI(title="Agent Maxi")
    application.add_api_route("/health", health, methods=["GET"])
    application.add_middleware(HttpObservability, settings=settings)
    return application


app = create_app()
