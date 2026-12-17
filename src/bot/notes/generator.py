"""NotesGenerator: build the request, call the model, validate the reply
(SCRIB-08), with retries and a size check (SCRIB-12).

The system prompt is fixed: it ships in bot/notes/prompts/system.md and no
setting, file or command can replace or extend it. The user message has
delimited blocks, in this order:

    <campaign>   campaign.txt as-is, only when the campaign has one
    <session>    session id, date, notes language, speaker -> character
    <transcript> the transcript, one "Speaker: text" line per utterance

The whole transcript goes into one request. The SCRIB-01 spike showed even
an 8-hour session fits, so there is no chunking; a request that would not
fit fails with a clear error instead.

This module never imports the openai SDK; it only uses a NotesClient.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from importlib import resources

from pydantic import ValidationError

from bot.campaigns import Campaign
from bot.notes.client import (
    NotesClient,
    NotesFatalError,
    NotesRefusedError,
    NotesRequest,
    NotesResponse,
    NotesRetryableError,
    NotesTruncatedError,
    StopStatus,
    Usage,
)
from bot.notes.schema import SCHEMA_VERSION, SessionNotes, json_schema
from bot.notes.transcript_io import Utterance, render_transcript

log = logging.getLogger(__name__)

# Bump whenever prompts/system.md changes; saved with every set of notes.
PROMPT_VERSION = "1"

# GPT-6 Luna's context window, in tokens. PLACEHOLDER until SCRIB-01 records
# the real value: the spike only shows it is at least ~118k (102k input +
# 16k output for the 8.1-hour session). Not a setting on purpose.
CONTEXT_TOKENS = 200_000

# Characters per token for the size estimate. Real German/English text runs
# at about 4 with OpenAI's tokenizers; 3 errs on the high side.
CHARS_PER_TOKEN = 3.0

MAX_ATTEMPTS = 4  # per model call, for retryable errors
MAX_RETRY_DELAY_S = 60.0

# ISO 639-1 codes Whisper commonly reports, as English names for the prompt.
LANGUAGE_NAMES = {
    "de": "German",
    "en": "English",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "nl": "Dutch",
    "pl": "Polish",
    "pt": "Portuguese",
    "sv": "Swedish",
    "da": "Danish",
    "no": "Norwegian",
    "fi": "Finnish",
    "cs": "Czech",
    "tr": "Turkish",
    "ru": "Russian",
    "uk": "Ukrainian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
}

NOT_MAPPED = "not in the campaign file"


def load_system_prompt() -> str:
    """The fixed system prompt, read from the package itself."""
    return (
        resources.files("bot.notes")
        .joinpath("prompts/system.md")
        .read_text(encoding="utf-8")
    )


def describe_language(code: str | None) -> str:
    """'de' -> 'German (de)'. Unknown codes are passed through as-is."""
    if not code or not code.strip():
        return "unknown, use the language most of the transcript is in"
    code = code.strip().lower()
    name = LANGUAGE_NAMES.get(code)
    return f"{name} ({code})" if name else code


def session_date(session_id: str) -> str | None:
    """'2026-08-24_18-21-49' -> '2026-08-24', or None for other names."""
    try:
        return datetime.strptime(session_id, "%Y-%m-%d_%H-%M-%S").date().isoformat()
    except ValueError:
        return None


@dataclass(frozen=True)
class SessionInput:
    session_id: str
    utterances: list[Utterance]
    campaign: Campaign | None = None
    language: str = ""  # ISO 639-1; "" = let the model use the transcript's


@dataclass(frozen=True)
class GenerationResult:
    notes: SessionNotes
    model: str
    prompt_version: str
    calls: int
    usage: Usage
    request_ids: tuple[str, ...] = ()


class NotesTooLargeError(NotesFatalError):
    """The request would not fit in the model's context window."""


class NotesInvalidReplyError(NotesFatalError):
    """The reply didn't validate against SessionNotes, even after a repair."""


class NotesGenerator:
    def __init__(
        self,
        client: NotesClient,
        *,
        model: str,
        max_output_tokens: int,
        context_tokens: int = CONTEXT_TOKENS,
        max_attempts: int = MAX_ATTEMPTS,
        base_retry_delay_s: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self.model = model
        self._max_output_tokens = max_output_tokens
        self._context_tokens = context_tokens
        self._max_attempts = max_attempts
        self._base_retry_delay_s = base_retry_delay_s
        self._sleep = sleep
        self.system_prompt = load_system_prompt()

    # -- request ---------------------------------------------------------------
    def build_user_message(self, session: SessionInput) -> str:
        parts = []
        campaign = session.campaign
        if campaign is not None and campaign.text.strip():
            parts.append(f"<campaign>\n{campaign.text.strip()}\n</campaign>")

        facts = [f"session: {session.session_id}"]
        if date := session_date(session.session_id):
            facts.append(f"date: {date}")
        facts.append(f"notes_language: {describe_language(session.language)}")
        speakers = list(dict.fromkeys(u.speaker for u in session.utterances))
        if speakers:
            facts.append("speakers:")
            for name in speakers:
                character = campaign.character_for(name) if campaign else None
                facts.append(f"- {name} = {character or NOT_MAPPED}")
        parts.append("<session>\n" + "\n".join(facts) + "\n</session>")

        parts.append(
            f"<transcript>\n{render_transcript(session.utterances)}\n</transcript>"
        )
        return "\n\n".join(parts)

    def estimate_tokens(self, user: str) -> int:
        """Input tokens (rounded up generously) plus the output allowance."""
        chars = len(self.system_prompt) + len(user)
        return math.ceil(chars / CHARS_PER_TOKEN) + self._max_output_tokens

    # -- run -------------------------------------------------------------------
    async def generate(self, session: SessionInput) -> GenerationResult:
        """Write notes for one session. Raises a NotesError subclass on
        failure; the message names the session."""
        user = self.build_user_message(session)
        estimate = self.estimate_tokens(user)
        if estimate > self._context_tokens:
            raise NotesTooLargeError(
                f"Session {session.session_id} is too large for one request: "
                f"about {estimate:,} tokens (with {self._max_output_tokens:,} for "
                f"the reply), the limit is {self._context_tokens:,}."
            )

        usage = Usage()
        request_ids: list[str] = []
        calls = 0

        async def call(user_message: str) -> NotesResponse:
            nonlocal usage, calls
            response = await self._complete_with_retries(
                NotesRequest(
                    system=self.system_prompt,
                    user=user_message,
                    json_schema=json_schema(),
                    max_output_tokens=self._max_output_tokens,
                ),
                session.session_id,
            )
            calls += 1
            usage = usage + response.usage
            if response.request_id:
                request_ids.append(response.request_id)
            self._check_status(response, session.session_id)
            return response

        response = await call(user)
        try:
            notes = parse_notes(response.text)
        except ValueError as first_error:
            log.warning(
                "Notes for session %s did not validate, asking for a repair: %s",
                session.session_id,
                _short(first_error),
            )
            response = await call(_repair_message(user, response.text, first_error))
            try:
                notes = parse_notes(response.text)
            except ValueError as second_error:
                raise NotesInvalidReplyError(
                    f"Notes for session {session.session_id} did not validate, "
                    f"even after a repair: {_short(second_error)}"
                ) from second_error

        notes = notes.model_copy(update={"schema_version": SCHEMA_VERSION})
        return GenerationResult(
            notes=notes,
            model=self.model,
            prompt_version=PROMPT_VERSION,
            calls=calls,
            usage=usage,
            request_ids=tuple(request_ids),
        )

    async def _complete_with_retries(
        self, request: NotesRequest, session_id: str
    ) -> NotesResponse:
        for attempt in range(1, self._max_attempts + 1):
            try:
                return await self._client.complete(request)
            except NotesRetryableError as e:
                if attempt == self._max_attempts:
                    raise NotesFatalError(
                        f"Gave up on session {session_id} after {attempt} attempts: {e}"
                    ) from e
                delay = e.retry_after
                if delay is None:
                    delay = self._base_retry_delay_s * 2 ** (attempt - 1)
                delay = min(max(delay, 0.0), MAX_RETRY_DELAY_S)
                log.warning(
                    "Model call for session %s failed (attempt %d of %d), retrying "
                    "in %.1fs: %s",
                    session_id,
                    attempt,
                    self._max_attempts,
                    delay,
                    e,
                )
                await self._sleep(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _check_status(response: NotesResponse, session_id: str) -> None:
        if response.status is StopStatus.truncated:
            raise NotesTruncatedError(
                f"The reply for session {session_id} hit the output limit "
                "(NOTES_MAX_OUTPUT_TOKENS)."
            )
        if response.status is StopStatus.refused:
            detail = f": {response.refusal}" if response.refusal else ""
            raise NotesRefusedError(f"The model refused session {session_id}{detail}")


def parse_notes(text: str) -> SessionNotes:
    """Validate a reply, leniently: code fences around the JSON are removed.
    Raises ValueError (ValidationError is one) when it isn't valid."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    payload = (fenced.group(1) if fenced else text).strip()
    if not payload:
        raise ValueError("the reply was empty")
    return SessionNotes.model_validate_json(payload)


def _short(error: Exception) -> str:
    if isinstance(error, ValidationError):
        problems = [
            f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
            for err in error.errors(include_url=False)[:10]
        ]
        return "; ".join(problems)
    return str(error)[:500]


def _repair_message(user: str, reply: str, error: Exception) -> str:
    return (
        f"{user}\n\n<previous_reply>\n{reply[:20_000]}\n</previous_reply>\n\n"
        f"<validation_errors>\n{_short(error)}\n</validation_errors>\n\n"
        "Your previous reply did not match the schema. Return the corrected "
        "notes as JSON only, following all the rules above."
    )
