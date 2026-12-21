"""Thin ASGI entrypoint for local uvicorn execution (uvicorn app:app --reload)."""

from voice_router.api import app, create_app

__all__ = ["app", "create_app"]
