"""Campaign folders under DATA_DIR.

Each campaign is one folder that holds everything about it:

    <DATA_DIR>/campaigns/<name>/
        campaign.txt     written by the group, optional (SCRIB-05)
        campaign.toml    per-campaign settings such as google_doc_id, optional
        campaign.notes.txt  running session notes, written by the bot
        transcripts/     created by the bot
        notes/           created by the bot

The campaign name usually comes from Discord and becomes a folder name, so it
is checked against a strict pattern before any path is built from it.

The bot never creates or writes campaign.txt and campaign.toml; it only reads
them, fresh at every session and notes run, with load_campaign().
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# Lowercase letters, digits, "-" and "_", starting with a letter or digit.
# No dots or slashes, so a name can never leave DATA_DIR/campaigns.
CAMPAIGN_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


def normalize_campaign_name(name: str) -> str:
    """Return the canonical form of a campaign name, or raise ValueError.

    Names are case-insensitive ("Grenzfeste" and "grenzfeste" are the same
    campaign) and surrounding spaces are ignored.
    """
    normalized = name.strip().lower()
    if not CAMPAIGN_NAME_RE.fullmatch(normalized):
        raise ValueError(
            f"Invalid campaign name {name!r}: use 1-40 lowercase letters, digits, "
            "'-' or '_', starting with a letter or digit"
        )
    return normalized


@dataclass(frozen=True)
class CampaignPaths:
    name: str
    root: str

    @property
    def campaign_file(self) -> str:
        return os.path.join(self.root, "campaign.txt")

    @property
    def campaign_notes_file(self) -> str:
        """The running notes, one section per session. Written by the bot."""
        return os.path.join(self.root, "campaign.notes.txt")

    @property
    def settings_file(self) -> str:
        return os.path.join(self.root, "campaign.toml")

    @property
    def transcripts_dir(self) -> str:
        return os.path.join(self.root, "transcripts")

    @property
    def notes_dir(self) -> str:
        return os.path.join(self.root, "notes")


def campaign_paths(data_dir: str, name: str) -> CampaignPaths:
    """Paths for a campaign. Validates the name; does not touch the disk."""
    name = normalize_campaign_name(name)
    return CampaignPaths(name=name, root=os.path.join(data_dir, "campaigns", name))


def list_campaigns(data_dir: str) -> list[str]:
    """Names of the existing campaign folders, sorted. Folders whose name is
    not a valid campaign name are left out, as is anything that is not a
    folder. A missing DATA_DIR/campaigns just means no campaigns yet."""
    root = os.path.join(data_dir, "campaigns")
    try:
        entries = os.scandir(root)
    except FileNotFoundError:
        return []
    with entries:
        return sorted(
            e.name for e in entries if e.is_dir() and CAMPAIGN_NAME_RE.fullmatch(e.name)
        )


def ensure_campaign_dirs(paths: CampaignPaths) -> None:
    """Create the campaign folder and its transcripts/ and notes/ subfolders.

    campaign.txt and campaign.toml are never created: they belong to the group.
    """
    os.makedirs(paths.transcripts_dir, exist_ok=True)
    os.makedirs(paths.notes_dir, exist_ok=True)


# -- campaign.txt and campaign.toml (SCRIB-05) --------------------------------

# The headings campaign.txt may use (see data/campaigns/example/campaign.txt).
# Matched case-insensitively; any other "# ..." line starts a section the code
# ignores, though it is still part of the text sent to the model.
SETTING = "setting"
CHARACTERS = "characters"
PLACES = "places"
DISCORD_NAMES = "discord names"
SECTION_HEADINGS = (SETTING, CHARACTERS, PLACES, DISCORD_NAMES)

# The character value that marks the game master in "# Discord names".
GM = "GM"

# campaign.txt is sent with every notes request, so a long file costs tokens
# on every run. Only a warning: the file is still used.
CAMPAIGN_TXT_SOFT_LIMIT = 8_000

_HEADING_RE = re.compile(r"#\s*(.*?)\s*")
_SETTINGS_KEYS = frozenset({"google_doc_id"})

# (campaign, message) pairs already logged at info level, so a campaign
# without files doesn't log the same thing at every session.
_reported: set[tuple[str, str]] = set()


def _info_once(campaign: str, message: str, *args: object) -> None:
    if (campaign, message) in _reported:
        return
    _reported.add((campaign, message))
    log.info(message, *args)


@dataclass(frozen=True)
class CampaignSettings:
    """campaign.toml. Never sent to the model."""

    # The shared Google Doc the notes go to (SCRIB-15); "" = notes stay local.
    google_doc_id: str = ""


@dataclass(frozen=True)
class Campaign:
    """What the group wrote in a campaign's folder. All fields are empty
    when the files are missing."""

    name: str
    # campaign.txt exactly as written; the notes model gets all of it.
    text: str = ""
    settings: CampaignSettings = field(default_factory=CampaignSettings)
    _names: tuple[str, ...] = ()
    # Discord name as written -> character, in file order.
    _speakers: Mapping[str, str] = field(default_factory=dict)

    def names(self) -> list[str]:
        """# Characters then # Places entries, in file order, without
        duplicates (compared case-insensitively, first spelling kept)."""
        return list(self._names)

    def speaker_map(self) -> dict[str, str]:
        """# Discord names as {Discord name: character}. The game master's
        character is GM."""
        return dict(self._speakers)

    def character_for(self, discord_name: str) -> str | None:
        """The character for a Discord name, ignoring case and surrounding
        spaces, or None when the name isn't mapped."""
        wanted = discord_name.strip().casefold()
        for name, character in self._speakers.items():
            if name.casefold() == wanted:
                return character
        return None


def load_campaign(paths: CampaignPaths) -> Campaign:
    """Read a campaign's campaign.txt and campaign.toml.

    Takes the paths from Settings.campaign(name), never a path built from
    user input. Both files are optional: anything missing gives empty values
    and an info message (once per campaign), not an error. Problems inside
    the files are logged as warnings and the faulty part is ignored, so a
    session never fails because of them.
    """
    if not os.path.isdir(paths.root):
        _info_once(paths.name, "Campaign %r has no folder yet", paths.name)
        return Campaign(name=paths.name)

    text = _read_campaign_txt(paths)
    sections = _split_sections(text)
    if text.strip() and not any(h in sections for h in SECTION_HEADINGS):
        log.warning(
            "%s has none of the headings %s, so no names or Discord names are "
            "read from it (the notes model still gets the whole file). See "
            "data/campaigns/example/campaign.txt.",
            paths.campaign_file,
            ", ".join(f"'# {h.title()}'" for h in SECTION_HEADINGS),
        )

    names = _parse_names(sections.get(CHARACTERS, "") + "\n" + sections.get(PLACES, ""))
    speakers = _parse_speakers(sections.get(DISCORD_NAMES, ""), paths)
    return Campaign(
        name=paths.name,
        text=text,
        settings=_read_campaign_toml(paths),
        _names=tuple(names),
        _speakers=speakers,
    )


def _read_text(path: str, campaign: str) -> str | None:
    """File contents, or None when missing or unreadable."""
    try:
        # utf-8-sig drops the byte-order mark some Windows editors add.
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except FileNotFoundError:
        _info_once(campaign, "Campaign %r has no %s", campaign, os.path.basename(path))
    except (OSError, UnicodeDecodeError) as e:
        log.warning("Could not read %s, ignoring it: %s", path, e)
    return None


def _read_campaign_txt(paths: CampaignPaths) -> str:
    text = _read_text(paths.campaign_file, paths.name)
    if text is None:
        return ""
    if not text.strip():
        _info_once(paths.name, "Campaign %r has an empty campaign.txt", paths.name)
        return ""
    if len(text) > CAMPAIGN_TXT_SOFT_LIMIT:
        log.warning(
            "%s is %d characters, more than the suggested %d. It is sent with "
            "every notes request, so consider shortening it.",
            paths.campaign_file,
            len(text),
            CAMPAIGN_TXT_SOFT_LIMIT,
        )
    return text


def _split_sections(text: str) -> dict[str, str]:
    """{heading in lowercase: body}. Text before the first heading belongs to
    no section. A repeated heading adds to the same section."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        heading = _HEADING_RE.fullmatch(line.strip())
        if heading:
            current = sections.setdefault(heading.group(1).casefold(), [])
        elif current is not None:
            current.append(line)
    return {h: "\n".join(lines) for h, lines in sections.items()}


def _parse_names(body: str) -> list[str]:
    seen: set[str] = set()
    names = []
    for entry in re.split(r"[,\n]", body):
        entry = entry.strip()
        if entry and entry.casefold() not in seen:
            seen.add(entry.casefold())
            names.append(entry)
    return names


def _parse_speakers(body: str, paths: CampaignPaths) -> dict[str, str]:
    speakers: dict[str, str] = {}
    seen: set[str] = set()
    for line in body.splitlines():
        if not line.strip():
            continue
        # The last "=" splits, so a Discord name may contain one.
        discord_name, sep, character = (s.strip() for s in line.rpartition("="))
        if not sep or not discord_name or not character:
            log.warning(
                "Campaign %r: skipping %r under '# Discord names', expected "
                "'discord name = character'",
                paths.name,
                line.strip(),
            )
            continue
        if discord_name.casefold() in seen:
            log.warning(
                "Campaign %r: %r is listed twice under '# Discord names', "
                "keeping the first",
                paths.name,
                discord_name,
            )
            continue
        seen.add(discord_name.casefold())
        speakers[discord_name] = (
            GM if character.casefold() == GM.casefold() else character
        )
    return speakers


def _read_campaign_toml(paths: CampaignPaths) -> CampaignSettings:
    path = paths.settings_file
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        _info_once(paths.name, "Campaign %r has no campaign.toml", paths.name)
        return CampaignSettings()
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        log.warning("Ignoring %s, it is not valid TOML: %s", path, e)
        return CampaignSettings()

    unknown = sorted(set(data) - _SETTINGS_KEYS)
    if unknown:
        log.warning(
            "Ignoring %s: unknown setting(s) %s (allowed: %s)",
            path,
            ", ".join(unknown),
            ", ".join(sorted(_SETTINGS_KEYS)),
        )
        return CampaignSettings()

    doc_id = data.get("google_doc_id", "")
    if not isinstance(doc_id, str):
        log.warning(
            "Ignoring %s: google_doc_id must be a string in quotes, got %r",
            path,
            doc_id,
        )
        return CampaignSettings()
    return CampaignSettings(google_doc_id=doc_id.strip())
