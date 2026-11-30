"""Typed LLM errors."""


class LLMError(Exception):
    """Base class for all LLM client errors."""


class LLMBudgetExceeded(LLMError):
    """The user's daily token cap is used up. The model was not called."""


class LLMSchemaError(LLMError):
    """The model output was not valid JSON or did not match the requested schema."""


class LLMTimeout(LLMError):
    """The model server did not answer within the per-call timeout."""


class LLMUnavailable(LLMError):
    """The model server could not be reached or returned an error status."""


class LLMFixtureMissing(LLMError):
    """Fixture mode has no recorded response for this request."""
