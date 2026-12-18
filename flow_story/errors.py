"""Driver / pipeline error taxonomy shared across flow-story."""

from __future__ import annotations


class FlowStoryError(Exception):
    """Base class for all flow-story errors."""


class ConfigError(FlowStoryError):
    """Invalid configuration or CLI arguments."""


class SchemaError(FlowStoryError):
    """scenes.json / job file failed validation."""


class DriverError(FlowStoryError):
    """Base class for live driver failures."""

    code = "driver_error"
    retryable = False

    def __init__(self, message: str, *, retryable: bool | None = None, raw: str = ""):
        super().__init__(message)
        if retryable is not None:
            self.retryable = retryable
        self.raw = raw


class AuthRequiredError(DriverError):
    """Session missing/expired — account must run the login bootstrap again."""

    code = "auth_required"


class CreditsExhaustedError(DriverError):
    """Live balance is below the cost of one clip."""

    code = "credits_exhausted"


class RateLimitedError(DriverError):
    """Flow throttled the account; back off for a while."""

    code = "rate_limited"
    retryable = True


class PeakHoursBlockedError(DriverError):
    """Flow refuses video generation for non-subscribers 14:00-17:00 UTC."""

    code = "peak_hours"
    retryable = True


class ContentBlockedError(DriverError):
    """Prompt refused by Flow's content policy."""

    code = "content_blocked"


class SelectorDriftError(DriverError):
    """Flow UI changed; selectors need updating."""

    code = "selector_drift"


class CaptchaOrBlockError(DriverError):
    """Captcha / WAF / bot check encountered — stop this account."""

    code = "captcha_or_block"


class AccountBannedError(DriverError):
    """Account appears suspended/disabled — stop using it."""

    code = "account_banned"


class FlowAccessUnavailableError(DriverError):
    """gflow exit 39: Flow reports the account has no access/entitlement. NOT a ban."""

    code = "access_unavailable"


class HostMigratedError(DriverError):
    """gflow exit 36: Flow host migrated — usually fixed by updating gflow-cli."""

    code = "host_migrated"


class ConfigurationError(DriverError):
    """gflow exit 11: request refused pre-submit (bad flag/model combo); no credits spent."""

    code = "configuration"


class TransientDriverError(DriverError):
    """Network hiccup or timeout; safe to retry."""

    code = "transient"
    retryable = True


class TTSError(FlowStoryError):
    """Narration synthesis failed."""


class AssemblyError(FlowStoryError):
    """ffmpeg assembly failed."""
