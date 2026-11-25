"""Unified exception mapping for the FastAPI app.

Maps all error sources to the business-code envelope defined in
``core.responses``:
    * BizException               → chosen BizCode + message
    * RequestValidationError     → VALIDATION_ERROR (1002) with field details
    * HTTPException              → its status_code mapped to a BizCode
    * any other Exception        → INTERNAL_ERROR (5000), details logged
"""

from __future__ import annotations

import structlog
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .responses import BizCode

log = structlog.get_logger(__name__)


class BizException(Exception):
    """Business-logic exception carrying a BizCode."""

    def __init__(self, code: BizCode, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def register_exception_handlers(app: FastAPI) -> None:
    """Register all exception handlers on the app."""

    @app.exception_handler(BizException)
    async def _biz(_: Request, exc: BizException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": int(exc.code), "message": exc.message, "data": None},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", []))
            details.append({"field": loc, "message": err.get("msg", "")})
        return JSONResponse(
            status_code=422,
            content={
                "code": int(BizCode.VALIDATION_ERROR),
                "message": "request validation failed",
                "data": {"errors": details},
            },
        )

    @app.exception_handler(HTTPException)
    async def _http(_: Request, exc: HTTPException) -> JSONResponse:
        code_map = {
            404: BizCode.NOT_FOUND,
            409: BizCode.CONFLICT,
        }
        biz = code_map.get(exc.status_code, BizCode.PARAM_ERROR)
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": int(biz), "message": str(exc.detail), "data": None},
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception(
            "unhandled_exception",
            path=request.url.path,
            method=request.method,
            error=str(exc),
        )
        return JSONResponse(
            status_code=500,
            content={
                "code": int(BizCode.INTERNAL_ERROR),
                "message": "internal server error",
                "data": None,
            },
        )
