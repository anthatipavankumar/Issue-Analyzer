from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse


class AppError(Exception):
    """A user-facing failure. Messages are fixed plain language; never provider payloads."""

    def __init__(self, code: str, message: str, status: int = 400, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable

    def payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, "retryable": self.retryable}}


async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(exc.payload(), status_code=exc.status)
