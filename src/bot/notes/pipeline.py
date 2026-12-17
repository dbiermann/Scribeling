"""Turn one finished session into saved notes (SCRIB-16).

    read meta.json and the transcript -> load campaign.txt -> generate the
    notes with the model -> save them in the campaign folder

Runs in a background task after /stop, so /stop is never slowed down.
Failures are logged with the campaign, the session, the model and the step
that failed; they never raise into the caller.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bot.campaigns import CampaignPaths, load_campaign
from bot.notes.client import NotesError
from bot.notes.generator import NotesGenerator, SessionInput
from bot.notes.store import SavedNotes, save_notes
from bot.notes.transcript_io import meta_path, parse_transcript, read_meta, session_id

if TYPE_CHECKING:
    from bot.config import Settings

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class NotesOutcome:
    session_id: str
    saved: SavedNotes | None = None
    skipped: str | None = None  # why nothing was generated
    error: str | None = None


class NotesPipeline:
    def __init__(
        self,
        generator: NotesGenerator,
        *,
        default_language: str = "",
        min_speech_s: float = 0.0,
    ) -> None:
        self._generator = generator
        # WHISPER_LANGUAGE, for transcripts without a meta.json.
        self._default_language = default_language
        self._min_speech_s = min_speech_s

    async def run(self, paths: CampaignPaths, transcript_path: str) -> NotesOutcome:
        sid = session_id(transcript_path)
        step = "reading the transcript"
        try:
            meta = read_meta(meta_path(transcript_path))
            if meta is not None and meta.speech_seconds < self._min_speech_s:
                return self._skip(
                    paths,
                    sid,
                    f"only {meta.speech_seconds:.0f}s of speech, the minimum is "
                    f"{self._min_speech_s:.0f}s (NOTES_MIN_SPEECH_S)",
                )
            utterances = parse_transcript(transcript_path, meta)
            if not utterances:
                return self._skip(paths, sid, "the transcript has no speech")

            step = "loading campaign.txt"
            campaign = load_campaign(paths)

            step = "generating the notes"
            language = (meta.language if meta else "") or self._default_language
            result = await self._generator.generate(
                SessionInput(
                    session_id=sid,
                    utterances=utterances,
                    campaign=campaign,
                    language=language,
                )
            )

            step = "saving the notes"
            saved = save_notes(
                paths,
                sid,
                result.notes,
                model=result.model,
                prompt_version=result.prompt_version,
                campaign_file_used=bool(campaign.text.strip()),
            )
        except Exception as e:
            log.error(
                "Session notes failed for campaign %r, session %s (model %s) while "
                "%s: %s. Notes can be generated again later with /notes.",
                paths.name,
                sid,
                self._generator.model,
                step,
                e,
                # Expected failures get one line; anything else a traceback.
                exc_info=not isinstance(e, NotesError | OSError),
            )
            return NotesOutcome(sid, error=f"{step}: {e}")

        u = result.usage
        log.info(
            "Session notes %s for campaign %r, session %s: %s (model %s, prompt %s, "
            "%d call(s), %d input / %d cached / %d output tokens)",
            saved.campaign_notes_action,
            paths.name,
            sid,
            os.path.relpath(saved.json_path, paths.root),
            result.model,
            result.prompt_version,
            result.calls,
            u.input_tokens,
            u.cached_input_tokens,
            u.output_tokens,
        )
        return NotesOutcome(sid, saved=saved)

    @staticmethod
    def _skip(paths: CampaignPaths, sid: str, reason: str) -> NotesOutcome:
        log.info(
            "No session notes for campaign %r, session %s: %s", paths.name, sid, reason
        )
        return NotesOutcome(sid, skipped=reason)


def build_pipeline(settings: Settings) -> NotesPipeline:
    """The real pipeline: GPT-6 Luna through the OpenAI API. Imports the
    OpenAI client only here, so the rest of the bot never loads the SDK."""
    from bot.notes.client_openai import OpenAINotesClient

    client = OpenAINotesClient(
        model=settings.openai_model_id,
        api_key=settings.openai_api_key,
        timeout_s=settings.notes_timeout_s,
    )
    generator = NotesGenerator(
        client,
        model=settings.openai_model_id,
        max_output_tokens=settings.notes_max_output_tokens,
    )
    return NotesPipeline(
        generator,
        default_language=settings.whisper_language,
        min_speech_s=settings.notes_min_speech_s,
    )
