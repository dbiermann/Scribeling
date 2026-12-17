"""SessionNotes: the structured notes the model returns (SCRIB-07).

This is the contract between the model and the local notes files. It is
written for OpenAI's strict structured output, which GPT-6 Luna accepted in
the SCRIB-01 spike: every field is required, optional values are nullable
instead of missing, no defaults, string enums only, and shallow nesting.

Run `python -m bot.notes.schema` to print the JSON Schema sent to the model.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

# Bump when a field is added, removed or changes meaning. Saved with every
# set of notes; the generator sets it, whatever the model wrote.
SCHEMA_VERSION = "1"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Importance(str, Enum):
    major = "major"
    minor = "minor"


class CharacterKind(str, Enum):
    pc = "pc"
    npc = "npc"


class ItemEvent(str, Enum):
    found = "found"
    given = "given"
    used = "used"
    lost = "lost"
    destroyed = "destroyed"
    mentioned = "mentioned"


class StoryBeat(_Strict):
    title: str = Field(description="Short title, a few words.")
    description: str = Field(description="One to three sentences, in-world.")
    characters: list[str] = Field(
        description="Character names involved, spelled as in the campaign file."
    )
    importance: Importance


class Character(_Strict):
    name: str = Field(
        description="Character name, spelled as in the campaign file when it is listed there."
    )
    kind: CharacterKind
    played_by: str | None = Field(
        description="For PCs, the player's Discord display name exactly as it appears "
        "in the transcript. 'GM' for NPCs voiced by the GM. null if unknown."
    )
    description: str = Field(description="Who this is, one sentence.")
    is_new: bool = Field(
        description="True if the character first appears in this session."
    )
    changes: str | None = Field(
        description="What changed for this character this session, or null."
    )


class Item(_Strict):
    name: str
    description: str
    holder: str | None = Field(
        description="Who holds it at the end of the session, or null if unknown."
    )
    event: ItemEvent


class Location(_Strict):
    name: str
    description: str


class OpenThread(_Strict):
    description: str = Field(description="An unresolved question, quest or promise.")


class Quote(_Strict):
    speaker: str = Field(
        description="Character name if mapped, otherwise the Discord name."
    )
    text: str = Field(description="Quoted verbatim from the transcript.")


class ReviewItem(_Strict):
    text: str = Field(
        description="What is uncertain, for example a name spelling or who said something."
    )


class SessionNotes(_Strict):
    schema_version: str = Field(description=f"Always '{SCHEMA_VERSION}'.")
    language: str = Field(
        description="ISO 639-1 code of the language the notes are written in."
    )
    summary: str = Field(
        description="Three to five sentences recapping the session in-world."
    )
    story_beats: list[StoryBeat] = Field(description="In the order they happened.")
    characters: list[Character]
    items: list[Item]
    locations: list[Location]
    open_threads: list[OpenThread]
    quotes: list[Quote] = Field(description="Up to five memorable in-character lines.")
    new_names: list[str] = Field(
        description="Proper nouns used in the session that are not in the campaign file."
    )
    needs_review: list[ReviewItem]


def json_schema() -> dict:
    """The JSON Schema for strict structured output."""
    return SessionNotes.model_json_schema()


if __name__ == "__main__":
    import json

    print(json.dumps(json_schema(), indent=2, ensure_ascii=False))
