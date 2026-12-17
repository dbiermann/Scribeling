"""Save notes in the session's campaign folder (SCRIB-13):

    data/campaigns/<name>/
      transcripts/<session>.txt          the transcript (existing)
      notes/<session>.notes.json         notes plus how they were made
      notes/<session>.notes.md           Markdown rendering
      campaign.notes.txt                 running notes, one section per session

All paths come from the session's CampaignPaths. Every file is written
atomically. In campaign.notes.txt each session is wrapped in marker lines:
writing a session again replaces its section in place, and text the group
adds outside the markers is never touched.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime

from bot.campaigns import CampaignPaths
from bot.fileio import atomic_write_text
from bot.notes.render import render_markdown, render_text
from bot.notes.schema import SessionNotes

BEGIN = "<<< scribeling session {sid} >>>"
END = "<<< end of session {sid} >>>"


@dataclass(frozen=True)
class SavedNotes:
    json_path: str
    markdown_path: str
    campaign_notes_file: str
    # "appended" or "replaced": what happened in campaign.notes.txt.
    campaign_notes_action: str


def notes_json_path(paths: CampaignPaths, session_id: str) -> str:
    return os.path.join(paths.notes_dir, f"{session_id}.notes.json")


def save_notes(
    paths: CampaignPaths,
    session_id: str,
    notes: SessionNotes,
    *,
    model: str,
    prompt_version: str,
    campaign_file_used: bool,
) -> SavedNotes:
    """Write the session's .notes.json and .notes.md, and add or replace its
    section in campaign.notes.txt."""
    os.makedirs(paths.notes_dir, exist_ok=True)

    json_path = notes_json_path(paths, session_id)
    record = {
        "session": session_id,
        "campaign": paths.name,
        "model": model,
        "prompt_version": prompt_version,
        "schema_version": notes.schema_version,
        "campaign_file_used": campaign_file_used,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "notes": notes.model_dump(mode="json"),
    }
    atomic_write_text(
        json_path, json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    )

    markdown_path = os.path.join(paths.notes_dir, f"{session_id}.notes.md")
    atomic_write_text(markdown_path, render_markdown(notes, session_id))

    action = upsert_session(
        paths.campaign_notes_file, session_id, render_text(notes, session_id)
    )
    return SavedNotes(json_path, markdown_path, paths.campaign_notes_file, action)


def load_notes(paths: CampaignPaths, session_id: str) -> SessionNotes | None:
    """The saved notes of a session, or None if there are none."""
    try:
        with open(notes_json_path(paths, session_id), encoding="utf-8") as f:
            return SessionNotes.model_validate(json.load(f)["notes"])
    except FileNotFoundError:
        return None


def upsert_session(notes_file: str, session_id: str, body: str) -> str:
    """Append the session's section, or replace it if it is already there.
    Returns "appended" or "replaced"."""
    begin, end = BEGIN.format(sid=session_id), END.format(sid=session_id)
    block = f"{begin}\n{body.rstrip()}\n{end}\n"
    try:
        with open(notes_file, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        existing = ""

    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", re.DOTALL)
    if pattern.search(existing):
        new, action = pattern.sub(lambda _: block, existing, count=1), "replaced"
    else:
        if existing and not existing.endswith("\n"):
            existing += "\n"
        new, action = existing + ("\n" if existing else "") + block, "appended"
    atomic_write_text(notes_file, new)
    return action
