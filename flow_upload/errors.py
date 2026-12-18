"""Error taxonomy shared by adapters, auth and the queue."""

from __future__ import annotations


class UploadError(Exception):
    """Base class for every flow-upload failure."""

    code = "upload_error"
    retryable = False
    remediation = ""

    def __init__(self, message: str, *, retryable: bool | None = None, remediation: str | None = None, raw: str = ""):
        super().__init__(message)
        if retryable is not None:
            self.retryable = retryable
        if remediation is not None:
            self.remediation = remediation
        self.raw = raw


class ConfigurationError(UploadError):
    code = "configuration"


class ValidationError(UploadError):
    """Local pre-flight failure: the file or metadata cannot be published as requested."""

    code = "validation"


class MediaError(UploadError):
    """ffmpeg / ffprobe failure while preparing the media."""

    code = "media"


class AuthError(UploadError):
    """No token, expired token that cannot be refreshed, or 401 from the platform."""

    code = "needs_auth"
    remediation = "Run `flow-upload auth <platform>` to (re)authorise this profile."


class RateLimitedError(UploadError):
    code = "rate_limited"
    retryable = True

    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs):
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class QuotaExceededError(UploadError):
    code = "quota_exceeded"
    retryable = False


class PolicyBlockedError(UploadError):
    code = "policy_blocked"
    retryable = False


class InvalidRequestError(UploadError):
    code = "invalid"
    retryable = False


class TransientError(UploadError):
    code = "transient"
    retryable = True


class NotFoundError(UploadError):
    code = "not_found"
    retryable = False


# HTTP status -> error class (body text refines quota/policy below)
def error_for_status(status: int, body: str = "", *, platform: str = "", retry_after: float | None = None) -> UploadError:
    text = (body or "").lower()
    if status == 401:
        return AuthError(f"{platform}: HTTP 401 — token rejected or expired", raw=body[-1000:])
    if status == 403:
        if any(k in text for k in ("quotaexceeded", "quota_exceeded", "quota exceeded", "daily limit", "rate limit exceeded", "ratelimitexceeded")):
            if "quota" in text:
                return QuotaExceededError(f"{platform}: quota exceeded (HTTP 403)", raw=body[-1000:])
        if any(k in text for k in ("unaudited_client_can_only_post_to_private_accounts", "unaudited", "audit")):
            return PolicyBlockedError(
                f"{platform}: app is not audited — only private/self-only posts are allowed until TikTok approves the Content Posting API audit "
                "(https://developers.tiktok.com/; request the Content Posting API / Direct Post audit).",
                remediation="Use privacy self_only while unaudited, or complete the TikTok Content Posting API audit for public posts.",
                raw=body[-1000:],
            )
        if any(k in text for k in ("policy", "violat", "restricted", "not eligible", "permission")):
            return PolicyBlockedError(f"{platform}: request blocked by platform policy/permissions (HTTP 403)", raw=body[-1000:])
        return QuotaExceededError(f"{platform}: HTTP 403 (quota/permission refused)", raw=body[-1000:])
    if status == 429:
        return RateLimitedError(f"{platform}: HTTP 429 rate limited", retry_after=retry_after, raw=body[-1000:])
    if status in (400, 404, 422):
        return InvalidRequestError(f"{platform}: HTTP {status} invalid request", raw=body[-1000:])
    if status >= 500:
        return TransientError(f"{platform}: HTTP {status} server error", raw=body[-1000:])
    return TransientError(f"{platform}: unexpected HTTP {status}", raw=body[-1000:])
