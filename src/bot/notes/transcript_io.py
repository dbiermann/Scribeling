"""Transcripts and their session metadata (SCRIB-04).

A transcript is one `Name: text` line per utterance, in the order spoken.
Next to it, `<session>.meta.json` records what the transcript can't: the
server and channel, the campaign, start and end time, which Discord user is
behind each display name, the session language and how much speech there was.

The transcript format itself is unchanged, so transcripts recorded before
this module existed (without a meta.json) still parse.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields

from bot.fileio import atomic_write_text

log = logging.getLogger(__name__)

META_SUFFIX = ".meta.json"
META_VERSION = 1

# Lines Whisper invents during silence or noise, because it was trained on
# subtitled video (found in the SCRIB-01 spike: 12-14% of all lines). Only
# whole lines that consist of nothing else are dropped, so a real "Danke."
# or "Vielen Dank, Bruder!" stays.
ARTEFACT_PATTERNS = (
    r"untertitel(ung)? (des|im auftrag des) zdf.*",
    r"untertitel der amara\.org.?community",
    r"vielen dank( für(s|'s| das)? (zuschauen|zusehen))?[.!]?",
    r"thanks? (you )?for watching[.!]?",
    r"\.+",
)
_ARTEFACT_RE = re.compile(r"(?:" + "|".join(ARTEFACT_PATTERNS) + r")", re.IGNORECASE)


@dataclass(frozen=True)
class Utterance:
    speaker: str
    text: str


@dataclass
class SessionUser:
    username: str = ""
    # Every display name this user had in the session, in the order first
    # seen; the transcript uses whichever was current at the time.
    display_names: list[str] = field(default_factory=list)

    @property
    def display_name(self) -> str:
        """The latest display name."""
        return self.display_names[-1] if self.display_names else self.username


@dataclass
class SessionMeta:
    guild_id: int | None = None
    channel_id: int | None = None
    channel_name: str = ""
    campaign: str = ""
    started_at: str = ""  # ISO 8601 with UTC offset
    ended_at: str | None = None  # set on /stop; None while running or after a crash
    users: dict[str, SessionUser] = field(default_factory=dict)  # Discord user ID
    # WHISPER_LANGUAGE if set, otherwise the language detected most often.
    # Empty when unknown (for example no speech yet).
    language: str = ""
    # Seconds of audio that produced transcript lines.
    speech_seconds: float = 0.0
    version: int = META_VERSION

    def display_names(self) -> list[str]:
        """All display names used in the session."""
        return [n for u in self.users.values() for n in u.display_names]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, data: dict) -> SessionMeta:
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        values["users"] = {
            str(uid): SessionUser(
                username=str(u.get("username", "")),
                display_names=[str(n) for n in u.get("display_names", [])],
            )
            for uid, u in (data.get("users") or {}).items()
        }
        return cls(**values)


def meta_path(transcript_path: str) -> str:
    """`.../2026-08-24_18-21-49.txt` -> `.../2026-08-24_18-21-49.meta.json`."""
    return os.path.splitext(transcript_path)[0] + META_SUFFIX


def session_id(transcript_path: str) -> str:
    """The transcript's base name without extension, e.g. 2026-08-24_18-21-49."""
    return os.path.splitext(os.path.basename(transcript_path))[0]


def write_meta(path: str, meta: SessionMeta) -> None:
    atomic_write_text(path, meta.to_json())


def read_meta(path: str) -> SessionMeta | None:
    """The session's metadata, or None if there is none (older transcripts)
    or it can't be read."""
    try:
        with open(path, encoding="utf-8") as f:
            return SessionMeta.from_dict(json.load(f))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError) as e:
        log.warning("Ignoring unreadable session metadata %s: %s", path, e)
        return None


def most_common_language(languages: Iterable[str]) -> str:
    """The language detected most often; a tie goes to the one seen first.
    Empty when there is none."""
    counts = Counter(lang for lang in languages if lang)
    if not counts:
        return ""
    best = max(counts.values())
    return next(lang for lang, n in counts.items() if n == best)


def is_artefact(text: str) -> bool:
    """True for a line that is only a known Whisper silence phrase."""
    return bool(_ARTEFACT_RE.fullmatch(text.strip()))


def parse_transcript(
    path: str, meta: SessionMeta | None = None, *, drop_artefacts: bool = True
) -> list[Utterance]:
    """Read a transcript into utterances, in file order.

    Each line is split on the first ": ". When meta is given, its display
    names are tried first (longest first), so a name that itself contains
    ": " is kept whole. A line without a separator continues the previous
    utterance. Empty utterances and, unless drop_artefacts is False, known
    Whisper silence phrases are left out. The file itself is never changed.
    """
    names = sorted(set(meta.display_names()) if meta else (), key=len, reverse=True)
    utterances: list[Utterance] = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if not line.strip():
                continue
            speaker, text = _split_line(line, names)
            if speaker is None:
                if utterances:
                    prev = utterances[-1]
                    utterances[-1] = Utterance(
                        prev.speaker, f"{prev.text} {text}".strip()
                    )
                continue
            if not text or (drop_artefacts and is_artefact(text)):
                continue
            utterances.append(Utterance(speaker, text))
    return utterances


def _split_line(line: str, names: list[str]) -> tuple[str | None, str]:
    for name in names:
        if line.startswith(name + ": "):
            return name, line[len(name) + 2 :].strip()
    speaker, sep, text = line.partition(": ")
    if sep and speaker.strip():
        return speaker.strip(), text.strip()
    if line.endswith(":") and ": " not in line:  # "Zinc:" with no text
        return line[:-1].strip(), ""
    return None, line.strip()


def render_transcript(utterances: Iterable[Utterance]) -> str:
    return "\n".join(f"{u.speaker}: {u.text}" for u in utterances)
