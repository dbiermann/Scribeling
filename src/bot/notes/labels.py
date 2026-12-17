"""Section headings and small words for rendered notes, per notes language
(SCRIB-13). English is the fallback for any other language."""

from __future__ import annotations

LABELS: dict[str, dict] = {
    "de": {
        "session": "Sitzung vom {date}",
        "summary": "Zusammenfassung",
        "story_beats": "Wichtige Ereignisse",
        "characters": "Charaktere",
        "items": "Gegenstände",
        "locations": "Orte",
        "open_threads": "Offene Fäden",
        "quotes": "Zitate",
        "new_names": "Neue Namen (noch nicht in der Kampagnendatei)",
        "needs_review": "Bitte prüfen",
        "pc": "SC",
        "npc": "NSC",
        "played_by": "gespielt von {who}",
        "changes": "Änderung",
        "holder": "bei {who}",
        "events": {
            "found": "gefunden",
            "given": "übergeben",
            "used": "benutzt",
            "lost": "verloren",
            "destroyed": "zerstört",
            "mentioned": "erwähnt",
        },
        "date": "%d.%m.%Y",
        "quote": "„{text}“",
    },
    "en": {
        "session": "Session of {date}",
        "summary": "Summary",
        "story_beats": "Story beats",
        "characters": "Characters",
        "items": "Items",
        "locations": "Locations",
        "open_threads": "Open threads",
        "quotes": "Quotes",
        "new_names": "New names (not in the campaign file yet)",
        "needs_review": "Please review",
        "pc": "PC",
        "npc": "NPC",
        "played_by": "played by {who}",
        "changes": "Change",
        "holder": "held by {who}",
        "events": {
            "found": "found",
            "given": "given",
            "used": "used",
            "lost": "lost",
            "destroyed": "destroyed",
            "mentioned": "mentioned",
        },
        "date": "%Y-%m-%d",
        "quote": '"{text}"',
    },
}


def labels_for(language: str) -> dict:
    return LABELS.get((language or "").strip().lower(), LABELS["en"])
