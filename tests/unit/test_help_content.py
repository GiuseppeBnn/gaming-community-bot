"""Unit tests for the command help registry rendering (handlers.help_content).

Regression guard for the ``TelegramBadRequest: Unsupported start tag "importo"``
crash: ``usage`` strings contain ``<placeholder>`` tokens that are literal command
syntax, not HTML, and must be escaped before going into a ParseMode.HTML message.
"""

from __future__ import annotations

import pytest

from handlers import help_content
from handlers.help_content import (
    _COMMANDS,
    render_alduino_reference,
    render_command,
    render_command_or_hint,
    render_legend,
)


class TestRenderCommandIsHtmlSafe:
    def test_placeholder_usage_is_escaped(self):
        # /trasferisci's usage is "/trasferisci @utente <importo>" — the exact
        # case that crashed Telegram. The raw token must not survive rendering.
        page = render_command("trasferisci", is_admin=True)
        assert page is not None
        assert "<importo>" not in page
        assert "&lt;importo&gt;" in page

    def test_every_command_usage_has_no_raw_placeholder(self):
        # Any command whose usage carries a <placeholder> (n, id, testo, comando…)
        # would trigger the same unknown-tag rejection. Render them all and assert
        # the literal usage angle-bracket tokens never leak unescaped.
        for doc in _COMMANDS:
            if not doc.usage or "<" not in doc.usage or not help_content.command_enabled(doc.name):
                continue
            page = render_command(doc.name, is_admin=True)
            assert page is not None, doc.name
            assert esc_token(doc.usage) in page, doc.name
            assert doc.usage not in page, doc.name

    def test_details_html_markup_is_preserved(self):
        # details bodies carry intentional markup and must NOT be escaped.
        page = render_command("ban", is_admin=True)
        assert page is not None
        assert "<b>muto al bot</b>" in page
        assert "&lt;b&gt;" not in page

    def test_admin_command_hidden_from_non_admin(self):
        assert render_command("credita", is_admin=False) is None
        assert render_command("credita", is_admin=True) is not None


def test_image_manual_is_admin_only(monkeypatch):
    monkeypatch.setattr(help_content.settings, "telephone_enabled", True)
    assert render_command("immagine", is_admin=False) is None
    page=render_command("immagine", is_admin=True)
    assert "150" in page and "&lt;descrizione&gt;" in page


class TestRenderCommandOrHint:
    """Shared by /spiega_comando (private) and the spiega_<cmd> deep-link landing."""

    def test_known_command_returns_manual(self):
        out = render_command_or_hint("daily")
        assert "📘" in out and "/daily" in out

    def test_handles_slash_and_alias(self):
        # normalize() strips the slash; aliases resolve to their canonical doc.
        assert "/daily" in render_command_or_hint("/daily")
        assert "/comandi" in render_command_or_hint("help")  # 'help' is an alias

    def test_unknown_command_gives_not_found_with_suggestion(self):
        out = render_command_or_hint("dailyy")
        assert "non trovato" in out
        assert "/daily" in out  # close match suggested

    def test_admin_only_hidden_from_non_admin(self):
        out = render_command_or_hint("credita", is_admin=False)
        assert "non trovato" in out  # treated as unknown
        assert "🔐" in render_command_or_hint("credita", is_admin=True)


class TestTheGuessGamesAreDiscoverable:
    """Neither game has a command of its own — players arrive from the group
    announcement, admins from the Events hub. So the only place an admin can read
    what they are is the `/eventi` page, and if it does not say so the feature is
    invisible until somebody stumbles on the button."""

    def test_the_events_page_names_both_games(self):
        out = render_command("eventi", is_admin=True)
        assert "Guess The Game" in out and "Sound Quest" in out

    def test_it_says_the_answers_are_judged_loosely_but_not_by_series(self):
        """The single rule players argue about, so it belongs in writing."""
        out = render_command("eventi", is_admin=True)
        assert "GTA SA" in out and "serie" in out.lower()

    def test_it_is_still_hidden_from_non_admins(self):
        """Only admins create rounds; the help surface must not leak the set."""
        assert render_command("eventi", is_admin=False) is None


def test_d20_is_a_public_bare_roll_command():
    page = render_command("d20", is_admin=False)
    assert page is not None
    assert "/d20" in page and "1" in page and "20" in page


def test_secret_game_play_manual_is_identical_for_players_and_admins():
    page = render_command("aldusgame", is_admin=True)
    assert page == render_command("aldusgame", is_admin=False)
    assert page is not None
    assert "Regole e stato del gioco segreto di Alduino" in page
    assert "Il gioco segreto di Alduino" in page
    assert "10 XP" in page
    assert "RISPOSTA:" in page
    assert "uguale per tutti, admin inclusi" in page
    assert "non apre mai la gestione" in page


def test_secret_game_is_discoverable_by_everyone():
    assert "/aldusgame" in render_legend(is_admin=False)
    assert "/aldusgame" in render_legend(is_admin=True)
    assert "/aldusgame" in render_command_or_hint("aldusgame")
    assert "/aldusgame" in render_command_or_hint("aldusgame", is_admin=True)
    assert "/aldusgame" in render_alduino_reference()


@pytest.mark.parametrize("name", ["gioco", "gioco_alduino", "gestisci_gioco_alduino"])
def test_removed_secret_game_alias_has_no_manual_entry(name):
    assert render_command(name, is_admin=True) is None


def test_secret_game_management_manual_is_hidden_from_players():
    name = "gestisci_aldusgame"
    assert render_command(name, is_admin=False) is None
    assert "/" + name not in render_legend(is_admin=False)
    assert "/" + name not in render_alduino_reference()
    page = render_command(name, is_admin=True)
    assert page is not None and "Vedi partita" in page
    assert "/" + name in render_legend(is_admin=True)


class TestAlduinoReference:
    def test_is_generated_from_the_public_catalog(self):
        reference = render_alduino_reference()
        for command in _COMMANDS:
            if not command.admin_only and help_content.command_enabled(command.name):
                assert f"/{command.name}" in reference

    def test_never_leaks_admin_commands_or_html(self):
        reference = render_alduino_reference()
        assert "/credita" not in reference
        assert "<b>" not in reference
        assert "&lt;" not in reference

    def test_forbids_claiming_side_effects(self):
        assert "non fingere di aver eseguito" in render_alduino_reference()

    def test_compact_reference_preserves_every_public_knowledge_field(self):
        import html
        import re

        reference = render_alduino_reference()
        for command in _COMMANDS:
            if command.admin_only or not help_content.command_enabled(command.name):
                continue
            usage = command.usage or f"/{command.name}"
            details = html.unescape(re.sub(r"<[^>]+>", "", command.details)).replace("\n", " ")
            assert command.summary in reference and details in reference
            assert usage in reference
            assert all("/" + alias in reference for alias in command.aliases)
            if usage == f"/{command.name}":
                assert f"Uso: {usage}." not in reference

    def test_compaction_reduces_only_repeated_usage_tokens(self):
        public = [command for command in _COMMANDS if not command.admin_only]
        duplicated_usage = [f" Uso: /{command.name}." for command in public
                            if not command.usage or command.usage == f"/{command.name}"]
        compact = render_alduino_reference()
        assert len(duplicated_usage) >= 10
        assert sum(len(text.encode("utf-8")) for text in duplicated_usage) > 150
        assert all(text not in compact for text in duplicated_usage)


def esc_token(usage: str) -> str:
    return help_content.esc(usage)


@pytest.mark.parametrize("external", [False, True])
def test_external_moderation_availability(external, monkeypatch):
    from handlers.admin import render_panel_help
    from main import _ADMIN_COMMANDS, _enabled_commands

    monkeypatch.setattr(help_content.settings, "external_moderation", external)
    menu = {c.command for c in _enabled_commands(_ADMIN_COMMANDS)}
    legend = render_legend(is_admin=True)
    panel = render_panel_help()
    for name in ("ban", "sban", "kick", "mute", "unmute", "warn", "unwarn"):
        assert help_content.command_enabled(name) is not external
        assert (render_command(name, is_admin=True) is not None) is not external
        assert (f"/{name} —" in legend) is not external
        if name in ("ban", "mute", "warn"):
            assert (name in menu) is not external
        assert (f"/{name} " in panel or f"/{name}\n" in panel) is not external
    assert "/warns" in panel and "/credita" in panel and "/dai_xp" in panel
    assert help_content.command_enabled("warns")
