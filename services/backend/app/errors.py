"""Error envelope: { "error": { code, message, request_id } } with HTTP status."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .logging_config import trace_id_var


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, *, headers: dict[str, str] | None = None
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}
        super().__init__(message)


def _body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message, "request_id": trace_id_var.get()}}


# Convenience constructors
def unauthorized(message: str = "Missing or invalid token") -> ApiError:
    return ApiError(401, "unauthorized", message)


def forbidden(message: str = "Not owner") -> ApiError:
    return ApiError(403, "forbidden", message)


def not_found(message: str = "Not found") -> ApiError:
    return ApiError(404, "not_found", message)


def conflict(message: str = "Conflict") -> ApiError:
    return ApiError(409, "conflict", message)


def validation(message: str = "Validation error") -> ApiError:
    return ApiError(422, "validation_error", message)


def payload_too_large(message: str = "Payload too large") -> ApiError:
    return ApiError(413, "payload_too_large", message)


def unsupported_media_type(message: str = "Unsupported media type") -> ApiError:
    return ApiError(415, "unsupported_media_type", message)


def rate_limited(message: str = "Too many requests", *, retry_after: int = 1) -> ApiError:
    return ApiError(
        429, "rate_limited", message, headers={"Retry-After": str(max(1, int(retry_after)))}
    )


_DEFAULT_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
}


def install_error_handlers(app: FastAPI) -> None:
    # Local import: app.tasks.service imports this module (avoid a cycle).
    from .tasks.state_machine import IllegalTransition

    @app.exception_handler(ApiError)
    async def _api_error(_req: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status, content=_body(exc.code, exc.message), headers=exc.headers
        )

    @app.exception_handler(IllegalTransition)
    async def _illegal_transition(_req: Request, exc: IllegalTransition) -> JSONResponse:
        # BUILD_SPEC §10: an illegal transition is a 409, never a 500.
        return JSONResponse(status_code=409, content=_body("conflict", str(exc)))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _DEFAULT_CODES.get(exc.status_code, "error")
        detail = exc.detail if isinstance(exc.detail, str) else code
        return JSONResponse(status_code=exc.status_code, content=_body(code, detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_req: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=_body("validation_error", "Request body failed validation"),
        )
