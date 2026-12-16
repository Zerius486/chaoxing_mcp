"""Structured error definitions for chaoxing_mcp."""

COOKIE_MISSING = "COOKIE_MISSING"
COOKIE_INVALID = "COOKIE_INVALID"
AUTH_EXPIRED = "AUTH_EXPIRED"
RATE_LIMITED = "RATE_LIMITED"
DOMAIN_NOT_ALLOWED = "DOMAIN_NOT_ALLOWED"
UNSAFE_OPERATION = "UNSAFE_OPERATION"
RESOURCE_EXPIRED = "RESOURCE_EXPIRED"
FILE_EXISTS = "FILE_EXISTS"
COURSE_NOT_FOUND = "COURSE_NOT_FOUND"
AMBIGUOUS_COURSE = "AMBIGUOUS_COURSE"
INVALID_INPUT = "INVALID_INPUT"
PARSE_FAILED = "PARSE_FAILED"
NETWORK_ERROR = "NETWORK_ERROR"
HTTP_ERROR = "HTTP_ERROR"
IO_ERROR = "IO_ERROR"


class ChaoxingError(ValueError):
    """Domain error carrying a machine-readable error_code, retryable flag, and hint."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "CHAOXING_ERROR",
        retryable: bool = False,
        hint: str = "",
        details: dict | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.hint = hint
        self.details = details or {}

    def to_error_dict(self) -> dict:
        payload: dict = {
            "ok": False,
            "error": str(self),
            "error_code": self.code,
            "retryable": self.retryable,
        }
        if self.hint:
            payload["hint"] = self.hint
        if self.details:
            payload["details"] = self.details
        return payload


class ChaoxingAuthError(ChaoxingError):
    """Raised on login expiry, 401/403/202, or anti-spider/captcha checks."""

    def __init__(
        self,
        message: str,
        *,
        code: str = AUTH_EXPIRED,
        retryable: bool = True,
        hint: str = "请稍后重试，或运行 chaoxing_mcp login / 在浏览器完成后更新本地 Cookie。",
        details: dict | None = None,
    ):
        super().__init__(
            message,
            code=code,
            retryable=retryable,
            hint=hint,
            details=details,
        )
