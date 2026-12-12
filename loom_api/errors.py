"""Typed error taxonomy shared by the engine and the HTTP layer."""
from __future__ import annotations


class LoomError(Exception):
    status_code = 500
    code = "internal_error"
    error_type = "server_error"

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict:
        err = {"message": self.message, "type": self.error_type, "code": self.code}
        if self.details:
            err["details"] = self.details
        return {"error": err}


class BadRequest(LoomError):
    status_code = 400
    code = "invalid_request"
    error_type = "invalid_request_error"


class AuthenticationError(LoomError):
    status_code = 401
    code = "authentication_error"
    error_type = "authentication_error"


class PermissionDenied(LoomError):
    status_code = 403
    code = "permission_denied"
    error_type = "permission_error"


class NotFound(LoomError):
    status_code = 404
    code = "not_found"
    error_type = "invalid_request_error"


class RateLimited(LoomError):
    status_code = 429
    code = "rate_limit_exceeded"
    error_type = "rate_limit_error"

    def __init__(self, message: str, *, retry_after: float | None = None, details: dict | None = None):
        super().__init__(message, details=details)
        self.retry_after = retry_after


class ProviderUnavailable(LoomError):
    status_code = 503
    code = "provider_unavailable"
    error_type = "service_unavailable"


class ProviderError(LoomError):
    status_code = 502
    code = "provider_error"
    error_type = "upstream_error"


class TimeoutError_(LoomError):
    status_code = 504
    code = "upstream_timeout"
    error_type = "timeout_error"


class Unsupported(LoomError):
    status_code = 501
    code = "not_implemented"
    error_type = "invalid_request_error"


class AuthNeedsHuman(LoomError):
    status_code = 503
    code = "auth_requires_interaction"
    error_type = "authentication_error"
