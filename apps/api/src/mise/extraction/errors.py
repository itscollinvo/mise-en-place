"""Extraction errors. A `SourceError` is permanent; its text is "<CODE>: <user-safe message>",
which the worker stores as `<ClassName>: <CODE>: <message>` and the API splits back into an
error code and message (`mise.schemas.imports.split_error`)."""

from mise.jobs.errors import PermanentJobError

ERROR_CODES = (
    "UNSUPPORTED_URL",
    "PRIVATE_VIDEO",
    "TOO_LONG",
    "NO_TEXT",
    "FETCH_FAILED",
    "NOT_A_RECIPE",
    "STRUCTURING_FAILED",
    "LLM_BUDGET_EXCEEDED",
    "MORE_TEXT_NEEDED",
    "INVALID_JOB",
)


class SourceError(PermanentJobError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
