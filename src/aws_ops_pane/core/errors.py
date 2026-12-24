"""Application error types. Upper layers handle these instead of library exceptions."""


class AppError(Exception):
    """Base class for all errors raised deliberately by this application."""


class ConfigError(AppError):
    """The configuration file is invalid."""


class AwsError(AppError):
    """An AWS call failed."""


class AuthExpiredError(AwsError):
    """The cached SSO / login token is missing or expired. Logging in again fixes it."""


class CredentialsError(AwsError):
    """No usable credentials (unknown profile, nothing configured)."""


class AccessDeniedError(AwsError):
    """The caller is not allowed to perform ``action`` (for example ``ec2:DescribeVpcs``)."""

    def __init__(self, message: str, *, action: str = "") -> None:
        super().__init__(message)
        self.action = action


class AwsApiError(AwsError):
    """Any other AWS API or connection failure."""

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class AuditError(AppError):
    """The change record could not be read or written."""


class LoadCancelledError(AppError):
    """A resource load was cancelled (for example because the context changed)."""
