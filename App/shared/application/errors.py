"""Expected failures of a use case. The presentation layer translates them for its protocol."""


class ApplicationError(Exception):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class InvalidRequest(ApplicationError):
    """The request is well formed but cannot be processed."""


class NotFound(ApplicationError):
    """The requested item does not exist."""


class Conflict(ApplicationError):
    """The request matches several items or an existing one."""


class Unauthenticated(ApplicationError):
    """Valid credentials or a session are required."""


class Forbidden(ApplicationError):
    """The account may not do this."""


class ServiceUnavailable(ApplicationError):
    """A service needed for the request failed."""


class StorageFailure(ApplicationError):
    """Stored data could not be read or written."""
