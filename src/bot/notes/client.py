"""The interface between the notes generator and a model (SCRIB-08).

NotesGenerator only talks to a NotesClient. client_openai.OpenAINotesClient
is the real one; tests use a fake. Clients raise the errors below, so the
generator never sees vendor exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol


class StopStatus(str, Enum):
    complete = "complete"
    truncated = "truncated"  # hit the output token limit
    refused = "refused"  # refusal or content filter


@dataclass(frozen=True)
class NotesRequest:
    system: str
    user: str
    json_schema: dict[str, Any] | None
    max_output_tokens: int
    schema_name: str = "SessionNotes"


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.cached_input_tokens + other.cached_input_tokens,
            self.output_tokens + other.output_tokens,
            self.reasoning_tokens + other.reasoning_tokens,
        )


@dataclass(frozen=True)
class NotesResponse:
    text: str
    status: StopStatus
    usage: Usage = Usage()
    request_id: str | None = None
    refusal: str | None = None


class NotesClient(Protocol):
    async def complete(self, request: NotesRequest) -> NotesResponse: ...


class NotesError(Exception):
    """Base class for everything that can go wrong while writing notes."""


class NotesRetryableError(NotesError):
    """A temporary failure (rate limit, server error, timeout)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class NotesRefusedError(NotesError):
    """The model refused, or its reply was filtered."""


class NotesTruncatedError(NotesError):
    """The reply hit the output token limit (NOTES_MAX_OUTPUT_TOKENS)."""


class NotesFatalError(NotesError):
    """A failure retrying won't fix: bad request, auth, invalid replies,
    a transcript too large, or retries that ran out."""
