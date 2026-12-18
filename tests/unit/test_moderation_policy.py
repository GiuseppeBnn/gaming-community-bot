from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config_data.config import Settings, settings
from services import group_registry


@pytest.mark.parametrize("mode,external,legacy,assisted", [
    ("off", False, True, False), ("off", True, False, False),
    ("inbox", False, False, False), ("inbox", True, False, False),
    ("assisted", False, False, True), ("assisted", True, False, False),
])
def test_modes(mode, external, legacy, assisted):
    s = Settings(bot_token="x", _env_file=None, moderation_pilot=mode,
                 external_moderation=external)
    assert s.legacy_moderation == legacy
    assert s.case_actions == assisted


def test_config_validation():
    s = Settings(bot_token="x", _env_file=None, moderator_ids="3,0,2,3,-1",
                 moderation_contact_url="https://t.me/Staff?direct")
    assert s.moderator_ids == [3, 2]
    assert s.moderation_contact_url == "https://t.me/Staff?direct"
    s = Settings(bot_token="x", _env_file=None,
                 moderation_contact_url="https://t.me/Staff?start=secret")
    assert not s.moderation_contact_url


@pytest.mark.asyncio
async def test_live_role(monkeypatch):
    from filters.admin_filter import moderation_staff

    monkeypatch.setattr(settings, "moderation_pilot", "inbox")
    monkeypatch.setattr(settings, "moderator_ids", [1])
    monkeypatch.setattr(settings, "admin_ids", [1, 2])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(group_registry, "_effective", -10012345)
    bot = AsyncMock()
    bot.get_chat_member.return_value = SimpleNamespace(status="creator")
    assert await moderation_staff(bot, 1)
    assert not await moderation_staff(bot, 2)
    bot.get_chat_member.return_value = SimpleNamespace(status="member")
    assert not await moderation_staff(bot, 1)
    bot.get_chat_member.side_effect = RuntimeError("private")
    assert not await moderation_staff(bot, 1)


def test_contact_rejects_reserved_and_callback_length():
    from handlers.callbacks import ModCaseCb, ReportCb
    from keyboards.admin_dashboard_kb import home_kb
    s = Settings(bot_token="x", _env_file=None, moderation_contact_url="https://t.me/joinchat")
    assert not s.moderation_contact_url
    assert len(ModCaseCb(action="end", ref="f" * 16, version=2147483647, arg="insufficient." + "a" * 16).pack().encode()) <= 64
    assert len(ReportCb(action="details", ref="f" * 16).pack()) <= 64
    assert "Moderazione" in str(home_kb(True))


@pytest.mark.parametrize("mode,external,legacy", [
    ("off", False, True), ("off", True, False), ("inbox", False, False),
    ("inbox", True, False), ("assisted", False, False), ("assisted", True, False),
])
def test_menu_matrix(mode, external, legacy, monkeypatch):
    from handlers.admin import render_panel_help
    from main import _ADMIN_COMMANDS, _PRIVATE_COMMANDS, _GROUP_ADMIN_COMMANDS, _enabled_commands
    from handlers.help_content import command_enabled
    monkeypatch.setattr(settings, "moderation_pilot", mode)
    monkeypatch.setattr(settings, "external_moderation", external)
    monkeypatch.setattr(settings, "moderator_ids", [1])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    assert command_enabled("ban") == legacy
    assert command_enabled("warn") == legacy
    assert command_enabled("warns")
    assert ("Moderazione privata" in render_panel_help()) == (mode != "off")
    assert ("segnala" in {c.command for c in _enabled_commands(_PRIVATE_COMMANDS)}) == (mode != "off")
    assert ("guidamod" in {c.command for c in _enabled_commands(_ADMIN_COMMANDS)}) == (mode != "off")
    assert "guidamod" not in {c.command for c in _PRIVATE_COMMANDS}
    assert {"segnala", "guidamod"}.isdisjoint(c.command for c in _GROUP_ADMIN_COMMANDS)


async def test_listed_but_not_bot_admin(monkeypatch):
    from filters.admin_filter import moderation_staff, invalidate_admin_cache
    monkeypatch.setattr(settings, "moderation_pilot", "inbox")
    monkeypatch.setattr(settings, "moderator_ids", [123])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(settings, "admin_ids", [])
    monkeypatch.setattr(group_registry, "_effective", -10012345)
    invalidate_admin_cache()
    bot = AsyncMock()
    bot.get_chat_administrators.return_value = []
    assert not await moderation_staff(bot, 123)
    bot.get_chat_member.assert_not_awaited()
    invalidate_admin_cache()
