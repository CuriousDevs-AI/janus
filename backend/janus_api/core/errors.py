import json
import logging
import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
        *,
        commit: bool = False,
        detail: dict[str, str] | None = None,
    ):
        self.code, self.message, self.status, self.commit = code, message, status, commit
        # What the screen needs to act on the error (e.g. the existing record to open instead).
        self.detail = detail


def install_errors(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        if request.url.path.startswith("/scim/"):
            # SCIM clients (Okta, Entra…) read errors in SCIM's own shape (RFC 7644 3.12).
            scim: dict[str, object] = {
                "schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"],
                "status": str(error.status),
                "detail": error.message,
            }
            if scim_type := getattr(error, "scim_type", None):
                scim["scimType"] = scim_type
            return JSONResponse(scim, status_code=error.status, media_type="application/scim+json")
        body: dict[str, object] = {"code": error.code, "message": error.message}
        if error.detail:
            body["detail"] = error.detail
        return JSONResponse({"error": body}, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": _first_problem(error)}, status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": "http_error", "message": str(error.detail)}},
            status_code=error.status_code,
        )

    @app.exception_handler(IntegrityError)
    async def conflict(request: Request, error: IntegrityError) -> JSONResponse:
        return JSONResponse(
            {
                "error": {
                    "code": "conflict",
                    "message": "This change conflicts with an existing record.",
                }
            },
            status_code=409,
        )

    @app.exception_handler(Exception)
    async def unexpected(request: Request, error: Exception) -> JSONResponse:
        # Exception text and request URLs may contain secrets; never log them.
        logging.getLogger("janus").error(
            json.dumps(
                {
                    "event": "request_failed",
                    "exception_type": type(error).__name__,
                    "request_id": getattr(request.state, "request_id", None),
                }
            )
        )
        return JSONResponse(
            {"error": {"code": "internal_error", "message": "An unexpected error occurred."}},
            status_code=500,
        )


# Fields whose rule is clearer said whole than built from its parts.
_FIELD_RULES = {
    "pin": "The PIN code must be 6 digits.",
    "pincode": "The PIN code must be 6 digits.",
    # Always from a link in an email: an invitation, a password reset, an address to confirm.
    "token": "This link is not complete. Open it again from the email, or ask for a new one.",
}


def _field_problem(field: str, kind: str, ctx: dict[str, object]) -> str:
    """What is wrong with one field, in words: "Name is needed.", "Name is too long (200
    characters at most)."; a rule with no plain words of its own says which field to check."""
    name = re.sub(r"(?<!^)(?=[A-Z])", " ", field).replace("_", " ").lower()
    label = name[:1].upper() + name[1:]
    if kind == "missing" or (kind == "string_too_short" and ctx.get("min_length") == 1):
        return f"{label} is needed."
    if field in _FIELD_RULES and kind.startswith("string_"):
        return _FIELD_RULES[field]
    if kind == "string_too_short":
        return f"{label} is too short ({ctx.get('min_length')} characters at least)."
    if kind == "string_too_long":
        return f"{label} is too long ({ctx.get('max_length')} characters at most)."
    if kind == "string_pattern_mismatch":
        return f"{label} is not in the right format."
    limits = {
        "greater_than": ("more than", "gt"),
        "greater_than_equal": ("at least", "ge"),
        "less_than": ("less than", "lt"),
        "less_than_equal": ("at most", "le"),
    }
    if kind in limits:
        words, key = limits[kind]
        return f"{label} must be {words} {ctx.get(key)}."
    return f"Check {name}."


def _first_problem(error: RequestValidationError) -> dict[str, object]:
    """The first thing wrong with a request, in words the screen can show: a validator's own
    sentence (a ValueError it raised), else which field to check. The input is never echoed."""
    problems = error.errors()
    if not problems:
        return {"code": "validation_error", "message": "Check what you entered and try again."}
    first = problems[0]
    # loc[0] says where (body, query, path…); the field is the last name after it, and may
    # itself be called "body" (a note's text).
    names = [part for part in tuple(first.get("loc", ()))[1:] if isinstance(part, str)]
    field = names[-1] if names else ""
    if first.get("type") == "value_error":
        message = str(first.get("msg", "")).removeprefix("Value error, ")
    elif field:
        message = _field_problem(field, str(first.get("type", "")), first.get("ctx") or {})
    else:
        message = "Check what you entered and try again."
    body: dict[str, object] = {"code": "validation_error", "message": message}
    if field:
        body["detail"] = {"field": field}
    return body


class ProcessingError(Exception):
    """A permanent ingestion failure with a safe, payload-free error code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
