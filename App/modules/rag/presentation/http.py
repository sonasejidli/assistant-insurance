"""HTTP details shared by the routes."""

import re

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers


def client_request_id(request) -> str | None:
    scope = getattr(request, "scope", None)
    if isinstance(scope, dict):
        value = Headers(raw=scope.get("headers", [])).get("X-Request-ID", "")
        if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            return value
    return None


def check_serializable(response: dict) -> None:
    JSONResponse(jsonable_encoder(response))
