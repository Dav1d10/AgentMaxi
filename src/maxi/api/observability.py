import json
import logging
import traceback
from datetime import UTC, datetime
from os.path import basename
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from maxi.config import Settings


class InternalError(BaseModel):
    request_id: str
    error: Literal["internal_server_error"] = "internal_server_error"


class HttpObservability:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.environment = settings.environment
        # Use an independent handler to keep the JSON line intact under both servers.
        self.logger = logging.Logger("maxi.http", settings.log_level)
        self.logger.addHandler(logging.StreamHandler())
        # Apply this after server logging is configured, before access records emit.
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
        logging.getLogger("mangum.http").setLevel(logging.WARNING)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid4())
        status_code: int | None = None

        async def track_response(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, track_response)
        except Exception as exc:
            # Omit the message because it can contain financial data.
            self.log(
                logging.ERROR,
                "request_failed",
                request_id,
                status_code or 500,
                exception_type=f"{type(exc).__module__}.{type(exc).__qualname__}",
                stack=[
                    f"{basename(frame.filename)}:{frame.lineno} {frame.name}"
                    for frame in traceback.extract_tb(exc.__traceback__, limit=-20)
                ],
            )
        else:
            self.log(logging.INFO, "request_completed", request_id, status_code)
            return

        if status_code is not None:
            # Let the server terminate the response using a sanitized exception.
            raise RuntimeError(f"HTTP response interrupted ({request_id})")

        error = InternalError(request_id=request_id)
        await JSONResponse(error.model_dump(), status_code=500)(scope, receive, send)

    def log(
        self,
        level: int,
        event: str,
        request_id: str,
        status_code: int | None,
        **details: str | list[str],
    ) -> None:
        self.logger.log(
            level,
            json.dumps(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "level": logging.getLevelName(level),
                    "event": event,
                    "environment": self.environment,
                    "request_id": request_id,
                    "status_code": status_code,
                    **details,
                }
            ),
        )
