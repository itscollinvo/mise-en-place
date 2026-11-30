"""Job error types. Only `TransientJobError` is retried; every other exception is permanent."""


class JobError(Exception):
    """Base class for errors a handler raises on purpose."""


class TransientJobError(JobError):
    """Network, 429, 5xx or timeout: retry with backoff until max attempts."""


class PermanentJobError(JobError):
    """Private video, unsupported input, unknown kind: fail immediately, no retry."""
