"""Render SessionNotes as plain text (campaign.notes.txt) and as Markdown
(<session>.notes.md) (SCRIB-13).

Both renderings come from the same notes, in the same fixed section order,
with empty sections left out. `is_new` is not shown: without the previous
session (SCRIB-18) the model marks every NPC as new.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from bot.notes.labels import labels_for
from bot.notes.schema import Importance, SessionNotes

GM = "GM"


def session_title(notes: SessionNotes, session_id: str) -> str:
    """'Sitzung vom 24.08.2026' (German) or 'Session of 2026-08-24'."""
    labels = labels_for(notes.language)
    try:
        date = datetime.strptime(session_id, "%Y-%m-%d_%H-%M-%S").strftime(
            labels["date"]
        )
    except ValueError:
        date = session_id
    return labels["session"].format(date=date)


def _sections(
    notes: SessionNotes, bold: Callable[[str], str]
) -> list[tuple[str, list[str]]]:
    """(heading, lines) in the fixed order. Lines are bullet text without the
    bullet, so each renderer can choose its own markers."""
    labels = labels_for(notes.language)

    beats = [
        f"{bold(b.title)}: {b.description}"
        if b.importance is Importance.major
        else f"{b.title}: {b.description}"
        for b in notes.story_beats
    ]

    characters = []
    for c in notes.characters:
        meta = labels[c.kind.value]
        if c.played_by and c.played_by != GM:
            meta += ", " + labels["played_by"].format(who=c.played_by)
        line = f"{bold(c.name)} ({meta}): {c.description}"
        if c.changes:
            line += f" {labels['changes']}: {c.changes}"
        characters.append(line)

    items = []
    for i in notes.items:
        meta = labels["events"].get(i.event.value, i.event.value)
        if i.holder:
            meta += ", " + labels["holder"].format(who=i.holder)
        items.append(f"{bold(i.name)} ({meta}): {i.description}")

    return [
        (labels["story_beats"], beats),
        (labels["characters"], characters),
        (labels["items"], items),
        (
            labels["locations"],
            [f"{bold(loc.name)}: {loc.description}" for loc in notes.locations],
        ),
        (labels["open_threads"], [t.description for t in notes.open_threads]),
        (
            labels["quotes"],
            [
                f"{q.speaker}: {labels['quote'].format(text=q.text)}"
                for q in notes.quotes
            ],
        ),
        (labels["new_names"], [", ".join(notes.new_names)] if notes.new_names else []),
        (labels["needs_review"], [r.text for r in notes.needs_review]),
    ]


def render_text(notes: SessionNotes, session_id: str) -> str:
    """One session as plain text, for campaign.notes.txt (without markers)."""
    labels = labels_for(notes.language)
    title = session_title(notes, session_id)
    out = [title, "=" * len(title), "", notes.summary]
    for heading, lines in _sections(notes, bold=lambda s: s):
        if not lines:
            continue
        out += ["", heading, "-" * len(heading)]
        if heading == labels["new_names"]:
            out += lines
        else:
            out += [f"- {line}" for line in lines]
    return "\n".join(out) + "\n"


def render_markdown(notes: SessionNotes, session_id: str) -> str:
    """One session as Markdown that pastes cleanly into Obsidian and similar."""
    labels = labels_for(notes.language)
    out = [
        f"# {session_title(notes, session_id)}",
        "",
        f"## {labels['summary']}",
        "",
        notes.summary,
    ]
    for heading, lines in _sections(notes, bold=lambda s: f"**{s}**"):
        if not lines:
            continue
        out += ["", f"## {heading}", ""]
        if heading == labels["new_names"]:
            out += lines
        else:
            out += [f"- {line}" for line in lines]
    return "\n".join(out) + "\n"
