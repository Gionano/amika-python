"""Provider failures never retain vendor bodies, URLs, credentials or dialogue."""

import email.utils
import time


MESSAGES = {
    "AUTH": "Provider credentials were rejected.",
    "RATE_LIMIT": "Provider rate limit reached.",
    "SERVER": "Provider service is unavailable.",
    "NETWORK": "Provider connection failed.",
    "TIMEOUT": "Provider deadline expired.",
    "ABORTED": "Provider operation was cancelled.",
    "BAD_REQUEST": "Provider request or configuration is invalid.",
    "BAD_RESPONSE": "Provider returned an invalid response.",
    "UNSUPPORTED": "Provider does not support this operation.",
    "UNCONFIGURED": "Configure this provider slot first.",
    "CLEANUP": "Provider cleanup could not be confirmed.",
}


class ProviderError(RuntimeError):
    def __init__(self, code="NETWORK", *, retry_after=0.0):
        self.code = code if code in MESSAGES else "NETWORK"
        self.retry_after = max(0.0, retry_after)
        super().__init__(MESSAGES[self.code])


class ProviderCleanupError(ProviderError):
    """Retain an unsuccessful cleanup owner without exposing vendor values."""

    def __init__(self, owner):
        self.owner = owner
        super().__init__('CLEANUP')


def http_error(response):
    status = response.status_code
    code = "AUTH" if status in (401, 403) else "RATE_LIMIT" if status == 429 else "SERVER" if status >= 500 else "BAD_REQUEST"
    delay = 0.0
    if status == 429:
        value = response.headers.get("retry-after", "")
        try:
            delay = float(value)
        except ValueError:
            try:
                delay = email.utils.parsedate_to_datetime(value).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                pass
    return ProviderError(code, retry_after=min(300.0, max(0.0, delay)))
