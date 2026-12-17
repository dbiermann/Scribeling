from __future__ import annotations

import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor

import discord
from discord import app_commands
from discord.ext import commands, voice_recv

from bot import stt_model, voice_compat
from bot.campaigns import CampaignPaths, ensure_campaign_dirs, list_campaigns
from bot.config import settings
from bot.notes.pipeline import NotesPipeline, build_pipeline
from bot.notes.transcript_io import SessionMeta
from bot.transcription import TranscriptionSink

log = logging.getLogger(__name__)

# Generous timeout for the flush+disconnect steps in /stop: CPU whisper
STOP_TIMEOUT_S = 30.0


class TranscribeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # At most one active session per guild
        self._sessions: dict[
            int, tuple[voice_recv.VoiceRecvClient, TranscriptionSink]
        ] = {}
        # Guilds currently running /stop -- guards against a second /stop
        # racing the first one while flush/disconnect are still in flight.
        self._stopping: set[int] = set()
        self._transcriber: stt_model.Transcriber | None = None
        self._executor: ThreadPoolExecutor | None = None
        # The campaign each active session writes to, kept from start to end.
        self._session_paths: dict[int, CampaignPaths] = {}
        # Session notes (SCRIB-16); None when NOTES_ENABLED is false.
        self._notes_pipeline: NotesPipeline | None = None
        # Running notes jobs, referenced so they aren't garbage-collected.
        self._notes_tasks: set[asyncio.Task] = set()
        # One notes job per server at a time; a second one waits its turn.
        self._notes_locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:

        if not discord.opus.is_loaded():
            discord.opus._load_default()

        # Patch router to not crash from non opus packets
        voice_compat.patch_router_hardening()

        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="whisper")
        loop = asyncio.get_running_loop()
        self._transcriber = await loop.run_in_executor(
            self._executor, stt_model.load_transcriber, settings
        )
        if settings.notes_enabled:
            self._notes_pipeline = build_pipeline(settings)

    async def cog_unload(self) -> None:
        for task in list(self._notes_tasks):
            task.cancel()
        if self._notes_tasks:
            await asyncio.gather(*self._notes_tasks, return_exceptions=True)
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)

    @app_commands.command(
        name="transcribe",
        description="Join your current voice channel and start live transcription",
    )
    @app_commands.describe(
        campaign="Campaign to save the transcript under (blank = the default campaign)"
    )
    async def transcribe(
        self, interaction: discord.Interaction, campaign: str | None = None
    ):
        if interaction.guild_id in self._sessions:
            await interaction.response.send_message(
                "Already connected to a voice channel in this server. Use /stop first."
            )
            return

        if self._transcriber is None:
            await interaction.response.send_message(
                "Transcription model is still starting up, try again in a moment.",
                ephemeral=True,
            )
            return

        # Checked before joining voice, so a typo never leaves the bot in the
        # channel. The name becomes a folder name; see bot.campaigns.
        try:
            campaign_dirs = settings.campaign(campaign)
        except ValueError:
            await interaction.response.send_message(
                f"`{campaign}` is not a valid campaign name. Use 1-40 lowercase "
                "letters, digits, `-` or `_`, starting with a letter or digit.",
                ephemeral=True,
            )
            return

        voice_state = getattr(interaction.user, "voice", None)
        if voice_state is None or voice_state.channel is None:
            await interaction.response.send_message("Must join voice channel first")
            return
        channel = voice_state.channel

        await interaction.response.defer()

        try:
            voice_client = await channel.connect(cls=voice_recv.VoiceRecvClient)
        except Exception:
            log.exception("Failed to join voice channel %s", channel.name)
            await interaction.followup.send("Failed to join that voice channel.")
            return

        try:
            # Creates the campaign's folders on first use.
            new_campaign = not os.path.isdir(campaign_dirs.root)
            ensure_campaign_dirs(campaign_dirs)
            sink = TranscriptionSink(
                transcriber=self._transcriber,
                executor=self._executor,
                transcripts_dir=campaign_dirs.transcripts_dir,
                silence_debounce_s=settings.whisper_silence_debounce_s,
                meta=SessionMeta(
                    guild_id=interaction.guild_id,
                    channel_id=_int_or_none(getattr(channel, "id", None)),
                    channel_name=str(channel.name),
                    campaign=campaign_dirs.name,
                ),
                fixed_language=settings.whisper_language,
            )
            voice_client.listen(sink)
        except Exception:
            # Without this, a failure here leaves the bot connected to the
            # channel with no session tracked -- undiagnosable and un-/stop-able.
            log.exception("Failed to start listening in voice channel %s", channel.name)
            await voice_client.disconnect(force=True)
            await interaction.followup.send(
                "Joined the voice channel but failed to start transcription."
            )
            return

        self._sessions[interaction.guild_id] = (voice_client, sink)
        self._session_paths[interaction.guild_id] = campaign_dirs

        # Saying so when the folder is new makes a typo obvious straight away.
        campaign_text = (
            f"started new campaign **{campaign_dirs.name}**"
            if new_campaign
            else f"campaign **{campaign_dirs.name}**"
        )
        await interaction.followup.send(
            f"Joined **{channel.name}**, {campaign_text} — "
            f"live transcription will be saved to `{sink.output_path}`."
        )

    @transcribe.autocomplete("campaign")
    async def campaign_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Suggest existing campaigns as the user types. Any other valid
        name can still be typed and creates a new campaign."""
        typed = current.strip().lower()
        names = [n for n in list_campaigns(settings.data_dir) if typed in n]
        # Names starting with what was typed come first; Discord shows 25 max.
        names.sort(key=lambda n: (not n.startswith(typed), n))
        return [app_commands.Choice(name=n, value=n) for n in names[:25]]

    @app_commands.command(name="stop", description="Leave the current voice channel")
    async def stop(self, interaction: discord.Interaction):
        if interaction.guild_id in self._stopping:
            await interaction.response.send_message(
                "Already stopping, hang on...", ephemeral=True
            )
            return

        session = self._sessions.get(interaction.guild_id)
        if session is None:
            await interaction.response.send_message(
                "Not currently connected to a voice channel in this server."
            )
            return

        voice_client, sink = session
        # The guild's session slot stays reserved (not popped) until this
        # whole shutdown sequence finishes -- popping it up front let a
        # second /transcribe race in and join voice again while this one was
        # still (potentially indefinitely) stuck flushing/disconnecting.
        self._stopping.add(interaction.guild_id)
        await interaction.response.defer()

        ok = True
        try:
            try:
                await asyncio.wait_for(sink.flush_pending(), timeout=STOP_TIMEOUT_S)
            except Exception:
                log.exception(
                    "Failed to flush pending transcription for guild %s",
                    interaction.guild_id,
                )
                ok = False

            try:
                sink.finalize_meta()
            except Exception:
                log.exception(
                    "Failed to finalize session metadata for guild %s",
                    interaction.guild_id,
                )

            voice_client.stop_listening()

            try:
                await asyncio.wait_for(
                    voice_client.disconnect(), timeout=STOP_TIMEOUT_S
                )
            except Exception:
                log.exception(
                    "Graceful disconnect failed/timed out for guild %s, forcing",
                    interaction.guild_id,
                )
                ok = False
                await voice_client.disconnect(force=True)
        except Exception:
            log.exception(
                "Unexpected error stopping session for guild %s", interaction.guild_id
            )
            ok = False
        finally:
            # Always release the slot and respond, even on failure -- an
            # orphaned session that can never /stop again is worse than one
            # that stopped messily.
            self._sessions.pop(interaction.guild_id, None)
            paths = self._session_paths.pop(interaction.guild_id, None)
            self._stopping.discard(interaction.guild_id)

        notes_text = ""
        if paths is not None and self._notes_pipeline is not None:
            speech = sink.meta.speech_seconds if sink.meta is not None else None
            if speech is not None and speech < settings.notes_min_speech_s:
                # Said here rather than only logged: the pipeline's skip
                # message is at info level, which LOG_LEVEL=WARNING hides.
                notes_text = (
                    f" No session notes: only {speech:.0f}s of speech, the "
                    f"minimum is {settings.notes_min_speech_s:.0f}s."
                )
                log.warning(
                    "No session notes for campaign %r, session %s: %.0fs of speech, "
                    "minimum %.0fs (NOTES_MIN_SPEECH_S)",
                    paths.name,
                    os.path.basename(sink.output_path),
                    speech,
                    settings.notes_min_speech_s,
                )
            elif self._start_notes_job(interaction.guild_id, paths, sink.output_path):
                notes_text = " Session notes will be saved to the campaign notes file."
        if ok:
            await interaction.followup.send(f"Left the voice channel.{notes_text}")
        else:
            await interaction.followup.send(
                "Left the voice channel, but something went wrong while stopping "
                f"cleanly — check the logs.{notes_text}"
            )

    def _start_notes_job(
        self, guild_id: int, paths: CampaignPaths, transcript_path: str
    ) -> bool:
        """Generate the session's notes in the background. Returns whether a
        job was started (False when notes are disabled)."""
        pipeline = self._notes_pipeline
        if pipeline is None:
            return False
        lock = self._notes_locks.setdefault(guild_id, asyncio.Lock())

        async def job() -> None:
            async with lock:
                await pipeline.run(paths, transcript_path)

        task = asyncio.get_running_loop().create_task(job())
        self._notes_tasks.add(task)
        task.add_done_callback(self._notes_tasks.discard)
        return True


def _int_or_none(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


async def setup(bot: commands.Bot):
    await bot.add_cog(TranscribeCog(bot))
