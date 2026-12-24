"""Map botocore exceptions to application errors (docs/design.md §6)."""

import botocore.exceptions as bce
from botocore.exceptions import BotoCoreError, ClientError

from aws_ops_pane.core.errors import (
    AccessDeniedError,
    AppError,
    AuthExpiredError,
    AwsApiError,
    CredentialsError,
)

_EXPIRED_CODES = frozenset({"ExpiredToken", "ExpiredTokenException", "RequestExpired"})
_DENIED_CODES = frozenset(
    {
        "AccessDenied",
        "AccessDeniedException",
        "UnauthorizedOperation",
        "AuthFailure",
        "UnauthorizedAccess",
    }
)

_IAM_PREFIXES = {"elbv2": "elasticloadbalancing"}
"""boto3 service names that differ from the prefix used in IAM policies."""


def iam_action(service: str, operation: str) -> str:
    """The IAM action of an API call. True for the calls we make, not for every API."""
    return f"{_IAM_PREFIXES.get(service, service)}:{operation}"


def _exception_types(*names: str) -> tuple[type[BaseException], ...]:
    """Look names up defensively: some exist only in newer botocore releases."""
    found = [getattr(bce, name, None) for name in names]
    return tuple(cls for cls in found if isinstance(cls, type) and issubclass(cls, BaseException))


_EXPIRED_TYPES = _exception_types(
    "UnauthorizedSSOTokenError",
    "SSOTokenLoadError",
    "TokenRetrievalError",
    "LoginRefreshRequired",
    "LoginTokenLoadError",
)
_CREDENTIAL_TYPES = _exception_types(
    "NoCredentialsError",
    "PartialCredentialsError",
    "ProfileNotFound",
    "CredentialRetrievalError",
    "NoRegionError",
)


def map_exception(exc: BaseException, *, service: str = "") -> AppError:
    """Translate a botocore exception. Unknown exceptions become ``AwsApiError``."""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code = str(error.get("Code", ""))
        message = str(error.get("Message", "")) or str(exc)
        if code in _EXPIRED_CODES:
            return AuthExpiredError(message)
        if code in _DENIED_CODES or code.endswith(".UnauthorizedOperation"):
            operation = getattr(exc, "operation_name", "") or ""
            action = iam_action(service, operation) if service and operation else operation
            return AccessDeniedError(message, action=action)
        return AwsApiError(f"{code}: {message}" if code else message, code=code)
    if isinstance(exc, _EXPIRED_TYPES):
        return AuthExpiredError(str(exc))
    if isinstance(exc, _CREDENTIAL_TYPES):
        return CredentialsError(str(exc))
    if isinstance(exc, BotoCoreError):
        return AwsApiError(str(exc))
    return AwsApiError(f"{type(exc).__name__}: {exc}")
