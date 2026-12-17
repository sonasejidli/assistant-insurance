"""Translate application errors into HTTP responses."""

from functools import wraps

from fastapi import HTTPException

from App.shared.application import errors


STATUS = {errors.InvalidRequest: 422, errors.NotFound: 404, errors.Conflict: 409, errors.Unauthenticated: 401,
          errors.Forbidden: 403, errors.ServiceUnavailable: 503, errors.StorageFailure: 500}


def http_error(exc: errors.ApplicationError) -> HTTPException:
    return HTTPException(STATUS.get(type(exc), 500), exc.detail)


def describe_error(exc: Exception) -> tuple[str, int]:
    """Name an error in request traces the way clients see it."""
    if isinstance(exc, errors.ApplicationError):
        exc = http_error(exc)
    return type(exc).__name__, getattr(exc, "status_code", 500)


def translates_errors(function):
    @wraps(function)
    def translated(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except errors.ApplicationError as exc:
            raise http_error(exc) from None
    return translated
