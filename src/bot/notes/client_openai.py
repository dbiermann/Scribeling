"""NotesClient for GPT-6 Luna on the OpenAI API (SCRIB-09).

The only module that imports the openai SDK. Uses the Responses API with a
strict JSON schema, which the SCRIB-01 spike confirmed GPT-6 Luna supports.
The SDK's own retries are off: NotesGenerator retries, so it can honor
retry-after and log each attempt.
"""

from __future__ import annotations

import logging
from typing import Any

import openai
from openai import AsyncOpenAI

from bot.notes.client import (
    NotesFatalError,
    NotesRequest,
    NotesResponse,
    NotesRetryableError,
    StopStatus,
    Usage,
)

log = logging.getLogger(__name__)


class OpenAINotesClient:
    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        timeout_s: float = 900.0,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.model = model
        self._client = client or AsyncOpenAI(
            api_key=api_key, timeout=timeout_s, max_retries=0
        )

    async def complete(self, request: NotesRequest) -> NotesResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            # The system prompt goes in `instructions`, never into the input.
            "instructions": request.system,
            "input": request.user,
            "max_output_tokens": request.max_output_tokens,
        }
        if request.json_schema is not None:
            kwargs["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": request.schema_name,
                    "schema": request.json_schema,
                    "strict": True,
                }
            }
        try:
            response = await self._client.responses.create(**kwargs)
        except (openai.RateLimitError, openai.InternalServerError) as e:
            raise NotesRetryableError(_describe(e), _retry_after(e)) from e
        except openai.APIStatusError as e:
            if e.status_code in (408, 409) or e.status_code >= 500:
                raise NotesRetryableError(_describe(e), _retry_after(e)) from e
            # 400 (including a rejected schema), 401, 403, 404, 422 ...
            raise NotesFatalError(_describe(e)) from e
        except (openai.APITimeoutError, openai.APIConnectionError) as e:
            raise NotesRetryableError(f"{type(e).__name__}: {e}") from e

        return _to_notes_response(response)


def _to_notes_response(response: Any) -> NotesResponse:
    refusal = None
    for item in getattr(response, "output", None) or []:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", "") == "refusal":
                refusal = getattr(part, "refusal", None) or "refused"

    status = StopStatus.complete
    if getattr(response, "status", None) == "incomplete":
        reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
        status = (
            StopStatus.truncated
            if reason == "max_output_tokens"
            else StopStatus.refused
        )
        if status is StopStatus.refused and refusal is None:
            refusal = f"incomplete: {reason}"
    if refusal is not None:
        status = StopStatus.refused

    return NotesResponse(
        text=getattr(response, "output_text", "") or "",
        status=status,
        usage=_usage(getattr(response, "usage", None)),
        request_id=getattr(response, "_request_id", None),
        refusal=refusal,
    )


def _usage(u: Any) -> Usage:
    if u is None:
        return Usage()
    input_details = getattr(u, "input_tokens_details", None)
    output_details = getattr(u, "output_tokens_details", None)
    return Usage(
        input_tokens=getattr(u, "input_tokens", 0) or 0,
        cached_input_tokens=getattr(input_details, "cached_tokens", 0) or 0,
        output_tokens=getattr(u, "output_tokens", 0) or 0,
        reasoning_tokens=getattr(output_details, "reasoning_tokens", 0) or 0,
    )


def _retry_after(e: openai.APIStatusError) -> float | None:
    """Seconds to wait, from retry-after-ms or retry-after (seconds)."""
    headers = getattr(getattr(e, "response", None), "headers", None) or {}
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        value = headers.get(name)
        if value is None:
            continue
        try:
            return max(float(value) * scale, 0.0)
        except ValueError:
            continue  # an HTTP date; fall back to backoff
    return None


def _describe(e: openai.APIStatusError) -> str:
    request_id = getattr(e, "request_id", None)
    suffix = f" (request {request_id})" if request_id else ""
    return f"OpenAI returned {e.status_code}: {e.message}{suffix}"
