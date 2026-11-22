"""load_campaign(): reading campaign.txt and campaign.toml (SCRIB-05)."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest

from bot import campaigns
from bot.campaigns import GM, CampaignPaths, campaign_paths, load_campaign

EXAMPLES = Path(__file__).parent.parent / "data" / "campaigns" / "example"


@pytest.fixture(autouse=True)
def _fresh_info_once():
    # "Logged once per campaign" is process-wide; each test starts clean.
    campaigns._reported.clear()


@pytest.fixture
def paths(tmp_path: Path) -> CampaignPaths:
    p = campaign_paths(str(tmp_path), "grenzfeste")
    Path(p.root).mkdir(parents=True)
    return p


def write_txt(paths: CampaignPaths, text: str) -> None:
    Path(paths.campaign_file).write_text(text, encoding="utf-8")


def write_toml(paths: CampaignPaths, text: str) -> None:
    Path(paths.settings_file).write_text(text, encoding="utf-8")


def test_template(paths: CampaignPaths) -> None:
    shutil.copy(EXAMPLES / "campaign.txt", paths.campaign_file)
    shutil.copy(EXAMPLES / "campaign.toml", paths.settings_file)

    c = load_campaign(paths)

    assert c.text == (EXAMPLES / "campaign.txt").read_text(encoding="utf-8")
    assert c.names() == [
        "Elandriel",
        "Brannoc",
        "Familie Harrow",
        "Bruder Aldric",
        "Harrowmoor",
        "Orden der Stillen Glocke",
    ]
    assert c.speaker_map() == {"mara_93": "Elandriel", "Tobi": "Brannoc", "Zinc": GM}
    assert c.settings.google_doc_id == ""


def test_names_newlines_commas_and_duplicates(paths: CampaignPaths) -> None:
    write_txt(
        paths,
        "# characters\nBeraht Kerzer\nMira,  Thorn ,\n\n# PLACES\n"
        "Grenzfeste, mira, Grenzlande\n#Characters\nBeraht kerzer, Oskar\n",
    )
    assert load_campaign(paths).names() == [
        "Beraht Kerzer",
        "Mira",
        "Thorn",
        "Oskar",
        "Grenzfeste",
        "Grenzlande",
    ]


def test_no_headings_warns_but_keeps_text(
    paths: CampaignPaths, caplog: pytest.LogCaptureFixture
) -> None:
    text = "Eine Kampagne in den Grenzlanden.\nSpieler:\nBeraht=Zinc=Daniel\n"
    write_txt(paths, text)

    c = load_campaign(paths)

    assert c.text == text
    assert c.names() == []
    assert c.speaker_map() == {}
    assert "none of the headings" in caplog.text


def test_only_a_mapping(paths: CampaignPaths, caplog) -> None:
    write_txt(paths, "# Discord names\nZinc = Beraht Kerzer\n Vindicate =gm \n")
    c = load_campaign(paths)
    assert c.names() == []
    assert c.speaker_map() == {"Zinc": "Beraht Kerzer", "Vindicate": GM}
    assert "none of the headings" not in caplog.text


def test_character_for_ignores_case_and_spaces(paths: CampaignPaths) -> None:
    write_txt(paths, "# Discord names\nOlol Ol = Pascal\nZinc = Beraht Kerzer\n")
    c = load_campaign(paths)
    assert c.character_for("  olol ol ") == "Pascal"
    assert c.character_for("ZINC") == "Beraht Kerzer"
    assert c.character_for("Chahir") is None


def test_malformed_and_duplicate_mapping_lines_are_skipped(
    paths: CampaignPaths, caplog: pytest.LogCaptureFixture
) -> None:
    write_txt(
        paths,
        "# Discord names\nZinc = Beraht\njust a name\n= Nobody\nTobi =\n"
        "zinc = Someone Else\na=b = Thorn\n",
    )
    with caplog.at_level(logging.WARNING):
        c = load_campaign(paths)

    # The last "=" splits, so "a=b" is a valid Discord name.
    assert c.speaker_map() == {"Zinc": "Beraht", "a=b": "Thorn"}
    for bad in ("'just a name'", "'= Nobody'", "'Tobi ='"):
        assert bad in caplog.text
    assert "listed twice" in caplog.text
    assert "'grenzfeste'" in caplog.text


def test_long_file_warns(paths: CampaignPaths, caplog) -> None:
    write_txt(paths, "# Setting\n" + "x" * campaigns.CAMPAIGN_TXT_SOFT_LIMIT)
    load_campaign(paths)
    assert "more than the suggested" in caplog.text


def test_byte_order_mark_is_dropped(paths: CampaignPaths) -> None:
    Path(paths.campaign_file).write_bytes("﻿# Characters\nMira\n".encode())
    assert load_campaign(paths).names() == ["Mira"]


def test_missing_folder(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    paths = campaign_paths(str(tmp_path), "nowhere")
    with caplog.at_level(logging.INFO):
        c = load_campaign(paths)
        load_campaign(paths)

    assert (c.text, c.names(), c.speaker_map()) == ("", [], {})
    assert c.settings.google_doc_id == ""
    assert caplog.text.count("has no folder") == 1  # once per campaign
    assert not Path(paths.root).exists()  # the loader never creates anything


def test_missing_and_empty_files_log_info_once(
    paths: CampaignPaths, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        load_campaign(paths)
        load_campaign(paths)
    assert caplog.text.count("has no campaign.txt") == 1
    assert caplog.text.count("has no campaign.toml") == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    caplog.clear()
    write_txt(paths, "  \n\n")
    with caplog.at_level(logging.INFO):
        assert load_campaign(paths).text == ""
    assert "empty campaign.txt" in caplog.text


def test_files_are_reread_every_time(paths: CampaignPaths) -> None:
    write_txt(paths, "# Characters\nMira\n")
    assert load_campaign(paths).names() == ["Mira"]
    write_txt(paths, "# Characters\nThorn\n")
    assert load_campaign(paths).names() == ["Thorn"]


def test_valid_toml(paths: CampaignPaths) -> None:
    write_toml(paths, 'google_doc_id = "  1AbC-doc_id  "\n')
    assert load_campaign(paths).settings.google_doc_id == "1AbC-doc_id"


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('google_doc_id = "unterminated\n', "not valid TOML"),
        ("google_doc_id = 12345\n", "must be a string"),
        (
            'google_doc_id = "abc"\ngoogle_doc = "typo"\n',
            "unknown setting(s) google_doc",
        ),
    ],
)
def test_invalid_toml_is_ignored(
    paths: CampaignPaths, caplog: pytest.LogCaptureFixture, toml: str, message: str
) -> None:
    write_toml(paths, toml)
    write_txt(paths, "# Characters\nMira\n")

    c = load_campaign(paths)

    assert c.settings.google_doc_id == ""
    assert c.names() == ["Mira"]  # campaign.txt is still used
    assert message in caplog.text
    assert paths.settings_file in caplog.text
