from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import BanChatMember
from sqlalchemy import func, select

from config_data.config import settings
from database.models import AdminAction, User
from services import admin_service, group_registry, moderation_actions as actions, moderation_cases as mod, moderation_evidence as evidence

GROUP = -10012345
ACTOR, SECOND, TARGET, BOT = 10, 11, 20, 99


@pytest.fixture
async def armed(session, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setattr(settings, "moderator_ids", [ACTOR, SECOND])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(settings, "admin_ids", [ACTOR, SECOND])
    monkeypatch.setattr(group_registry, "_effective", GROUP)
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (TARGET, mod.utcnow() + evidence.WINDOW, False))
    row = await mod.submit(session, GROUP, 33, "one", message_id=42, author_id=TARGET)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, ACTOR)
    await session.commit()
    bot = AsyncMock()
    bot.id = BOT
    def member(group, actor, **kwargs):
        return SimpleNamespace(status="creator" if actor in (ACTOR, SECOND, BOT) else "member",
                               user=SimpleNamespace(is_bot=False))
    bot.get_chat_member.side_effect = member
    bot.ban_chat_member.return_value = True
    bot.restrict_chat_member.return_value = True
    bot.delete_message.return_value = True
    return bot, case


@pytest.mark.parametrize("action,method", [
    ("delete", "delete_message"), ("mute", "restrict_chat_member"),
    ("ban", "ban_chat_member"), ("warn", None),
])
async def test_action_and_replay(session, armed, action, method):
    bot, case = armed
    original = case.version
    if action == "warn":
        for _ in range(4):
            await admin_service.add_warning(session, TARGET, GROUP, ACTOR, "old")
        await session.commit()
    result = await actions.execute(bot, session, case, ACTOR, action, original, approver=SECOND)
    assert "effettuato" in result or "registrato" in result
    assert case.pending_action is None
    assert case.removed if action == "delete" else case.discipline == action
    await actions.execute(bot, session, case, ACTOR, action, original, approver=SECOND)
    if method:
        getattr(bot, method).assert_awaited_once()
    else:
        assert await admin_service.active_warning_count(session, TARGET) == 5
        assert await actions.rectify_warn(session, case, ACTOR)
        assert not await actions.rectify_warn(session, case, ACTOR)
        await session.commit()
        assert await admin_service.active_warning_count(session, TARGET) == 4
        bot.ban_chat_member.assert_not_awaited()
        bot.restrict_chat_member.assert_not_awaited()
    if action == "ban":
        assert (await session.get(User, TARGET)).is_banned
    assert await session.scalar(select(func.count()).select_from(AdminAction).where(
        ~AdminAction.action_type.startswith("attempt_"))) == (2 if action == "warn" else 1)


@pytest.mark.parametrize("failure,uncertain", [
    ("bad", False), ("timeout", True), ("false", False),
])
async def test_api_failure(session, armed, failure, uncertain, monkeypatch):
    bot, case = armed
    if failure == "bad":
        bot.ban_chat_member.side_effect = TelegramBadRequest(
            method=BanChatMember(chat_id=GROUP, user_id=TARGET), message="sentinel"
        )
    elif failure == "timeout":
        bot.ban_chat_member.side_effect = TimeoutError()
    else:
        bot.ban_chat_member.return_value = False
    await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=SECOND)
    assert (case.pending_action is not None) == uncertain
    assert await session.get(User, TARGET) is None
    assert not case.discipline
    if uncertain:
        assert not await mod.transition(session, case, ACTOR, status="open", assignee=None)
        now = mod.utcnow() + timedelta(minutes=3)
        monkeypatch.setattr(mod.schedule_service, "utcnow", lambda: now)
        bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
            status="creator" if actor == ACTOR else "kicked"
        )
        assert await actions.reconcile(bot, session, case, ACTOR, True) == "Esito registrato."
        assert case.discipline == "ban"
        assert (await session.get(User, TARGET)).is_banned
    bot.ban_chat_member.assert_awaited_once()


@pytest.mark.parametrize("reason", ["external", "wrong_actor", "admin_target", "network", "migration", "restricted"])
async def test_denial(session, armed, reason, monkeypatch):
    bot, case = armed
    actor = ACTOR
    if reason == "external":
        monkeypatch.setattr(settings, "external_moderation", True)
    elif reason == "wrong_actor":
        actor = ACTOR + 1
    elif reason == "admin_target":
        monkeypatch.setattr(settings, "admin_ids", [ACTOR, TARGET])
    elif reason == "network":
        bot.get_chat_member.side_effect = TimeoutError
    elif reason == "migration":
        monkeypatch.setattr(group_registry, "_effective", -10056789)
    else:
        bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
            status="creator" if actor in (ACTOR, SECOND, BOT) else "restricted",
            user=SimpleNamespace(is_bot=False)
        )
    await actions.execute(bot, session, case, actor, "ban", case.version, approver=SECOND)
    bot.ban_chat_member.assert_not_awaited()
    assert case.pending_action is None
    assert await session.scalar(select(func.count()).select_from(AdminAction).where(
        ~AdminAction.action_type.startswith("attempt_"))) == 0


async def test_delete_unavailable_and_forbidden(session, armed):
    from aiogram.exceptions import TelegramForbiddenError
    from aiogram.methods import DeleteMessage, RestrictChatMember
    bot, case = armed
    bot.restrict_chat_member.side_effect = TelegramForbiddenError(
        method=RestrictChatMember(chat_id=GROUP, user_id=TARGET, permissions={}), message="test"
    )
    await actions.execute(bot, session, case, ACTOR, "mute", case.version)
    assert case.pending_action is None
    bot.delete_message.side_effect = TelegramBadRequest(
        method=DeleteMessage(chat_id=GROUP, message_id=42),
        message="message to delete not found",
    )
    assert await actions.execute(bot, session, case, ACTOR, "delete", case.version) == "Originale non disponibile."
    assert case.original_unavailable
    assert await session.scalar(select(func.count()).select_from(AdminAction).where(
        ~AdminAction.action_type.startswith("attempt_"))) == 0


async def test_warn_delivery_failure_and_atomic_rollback(session, armed, monkeypatch):
    bot, case = armed
    real = actions.record_success
    monkeypatch.setattr(actions, "record_success", AsyncMock(return_value=False))
    result = await actions.execute(bot, session, case, ACTOR, "warn", case.version)
    assert result == "Warn non registrato."
    assert await admin_service.active_warning_count(session, TARGET) == 0
    assert case.pending_action is None
    monkeypatch.setattr(actions, "record_success", real)
    bot.send_message.side_effect = RuntimeError("PRIVATE_SENTINEL")
    assert "non recapitato" in await actions.execute(bot, session, case, ACTOR, "warn", case.version)
    assert await admin_service.active_warning_count(session, TARGET) == 1


async def test_state_changes_during_permission_check(session, armed, monkeypatch):
    bot, case = armed
    real = actions.permitted
    async def change_case(*args):
        await mod.transition(session, case, ACTOR, status="open", assignee=None)
        await session.commit()
        return True
    monkeypatch.setattr(actions, "permitted", change_case)
    assert await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=SECOND) == "Azione scaduta."
    bot.ban_chat_member.assert_not_awaited()
    await mod.claim(session, case, ACTOR)
    await session.commit()
    monkeypatch.setattr(actions, "permitted", real)
    monkeypatch.setattr(mod, "transition", AsyncMock(return_value=False))
    assert await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=SECOND) == "Azione già in gestione."
    bot.ban_chat_member.assert_not_awaited()


async def test_manual_reconciliation_requires_current_state(session, armed, monkeypatch):
    bot, case = armed
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Esito da verificare."
    await mod.change(session, case, pending_action="mute", pending_at=mod.utcnow()-timedelta(minutes=3))
    await session.commit()
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Esito incompatibile con lo stato Telegram."
    async def member(group, actor, **kw):
        if actor == ACTOR:
            return SimpleNamespace(status="creator")
        raise TimeoutError
    bot.get_chat_member.side_effect = member
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Stato non verificabile."
    bot.get_chat_member.side_effect = None
    bot.get_chat_member.return_value = SimpleNamespace(status="member")
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Accesso negato."
    assert case.pending_action == "mute"
    bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
        status="creator" if actor == ACTOR else "restricted"
    )
    monkeypatch.setattr(settings, "moderation_pilot", "inbox")
    monkeypatch.setattr(settings, "external_moderation", True)
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Esito registrato."
    bot.restrict_chat_member.assert_not_awaited()


async def test_missing_rights_and_unavailable_member(session, armed):
    bot, case = armed
    bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
        status="administrator" if actor in (ACTOR, SECOND, BOT) else "member",
        can_restrict_members=actor == ACTOR, user=SimpleNamespace(is_bot=False)
    )
    assert not await actions.permitted(bot, ACTOR, GROUP, TARGET, "mute")
    assert not await actions.permitted(bot, ACTOR, GROUP, ACTOR, "warn")
    async def member(group, actor, **kw):
        if actor == ACTOR:
            return SimpleNamespace(status="creator")
        raise TimeoutError
    bot.get_chat_member.side_effect = member
    assert not await actions.permitted(bot, ACTOR, GROUP, TARGET, "delete")
    assert not await actions.permitted(bot, ACTOR, GROUP, BOT, "warn")
    await mod.change(session, case, author_id=None)
    assert not await actions.record_success(session, case, ACTOR, "ban")
    await mod.change(session, case, pending_action="ban", pending_at=mod.utcnow()-timedelta(minutes=3))
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Destinatario non disponibile."


async def test_reconciliation_version_changed(session, armed, monkeypatch):
    bot, case = armed
    await mod.change(session, case, pending_action="ban", pending_at=mod.utcnow()-timedelta(minutes=3))
    await session.commit()
    async def member(group, actor, **kw):
        if actor == ACTOR:
            return SimpleNamespace(status="creator")
        await mod.change(session, case)
        await session.commit()
        return SimpleNamespace(status="kicked")
    bot.get_chat_member.side_effect = member
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Conferma scaduta."
    bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
        status="creator" if actor == ACTOR else "kicked"
    )
    monkeypatch.setattr(mod, "change", AsyncMock(return_value=False))
    assert await actions.reconcile(bot, session, case, ACTOR, True) == "Esito da verificare."


async def test_warn_does_not_trigger_three_strike_mute(session, armed):
    bot, case = armed
    for _ in range(2):
        await admin_service.add_warning(session, TARGET, GROUP, ACTOR, "old")
    await session.commit()
    assert await actions.execute(bot, session, case, ACTOR, "warn", case.version) == "Warn registrato."
    assert await admin_service.active_warning_count(session, TARGET) == 3
    assert not await actions.rectify_warn(session, case, ACTOR + 1)
    bot.restrict_chat_member.assert_not_awaited()
    bot.ban_chat_member.assert_not_awaited()


async def test_late_telegram_result_cannot_overwrite_reconciled_attempt(session, armed):
    bot, case = armed
    async def delayed(**kwargs):
        await mod.change(session, case, pending_action=None, pending_at=None, discipline="ban")
        await admin_service.log_action(session, ACTOR, "ban", target_tg_id=TARGET, group_id=GROUP)
        await session.commit()
        return True
    bot.ban_chat_member.side_effect = delayed
    await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=SECOND)
    assert await session.scalar(select(func.count()).select_from(AdminAction).where(
        ~AdminAction.action_type.startswith("attempt_"))) == 1
    assert case.discipline == "ban"


@pytest.mark.parametrize("approver", [None, ACTOR, 33, TARGET, 44, SECOND])
async def test_ban_requires_independent_authorized_staff(session, armed, approver):
    bot, case = armed
    bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
        status="administrator" if actor == SECOND else "creator" if actor in (ACTOR, BOT) else "member",
        can_restrict_members=False, user=SimpleNamespace(is_bot=False)
    )
    await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=approver)
    bot.ban_chat_member.assert_not_awaited()
    assert case.pending_action is None
    assert await session.scalar(select(func.count()).select_from(AdminAction)) == 0


@pytest.mark.parametrize("author,seconds", [(TARGET, 0), (999, 300)])
async def test_unverified_original_blocks_all_interventions(session, armed, monkeypatch, author, seconds):
    bot, case = armed
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (author, mod.utcnow()+timedelta(seconds=seconds), False))
    assert not actions.available(case)
    for action in (*actions.ACTIONS, "unknown"):
        await actions.execute(bot, session, case, ACTOR, action, case.version, approver=SECOND)
    bot.get_chat_member.assert_not_awaited()
    assert not case.pending_action


@pytest.mark.parametrize("action,count,age,reason", [
    ("delete", 3, 0, "al minuto"), ("mute", 10, 120, "all’ora"), ("ban", 1, 120, "ban all’ora")
])
async def test_limits_across_staff_and_cases(session, armed, action, count, age, reason):
    bot, case = armed
    for i in range(count):
        session.add(AdminAction(admin_tg_id=SECOND, group_id=GROUP, action_type=f"attempt_{action}",
                                target_tg_id=100+i, created_at=mod.utcnow()-timedelta(seconds=age)))
    await session.commit()
    version = case.version
    result = await actions.execute(bot, session, case, ACTOR, action, version, approver=SECOND)
    assert reason in result and not case.pending_action and version == case.version
    bot.ban_chat_member.assert_not_awaited()
    bot.delete_message.assert_not_awaited()
    bot.restrict_chat_member.assert_not_awaited()
    assert await session.scalar(select(func.count()).select_from(AdminAction)) == count


async def test_failed_ban_uses_slot_and_logs_approver(session, armed):
    bot, case = armed
    bot.ban_chat_member.return_value = False
    for group, age in [(GROUP - 1, 0), (GROUP, 3601)]:
        session.add(AdminAction(admin_tg_id=ACTOR, group_id=group, action_type="attempt_ban",
                                created_at=mod.utcnow()-timedelta(seconds=age)))
    await session.commit()
    await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=SECOND)
    attempt = await session.scalar(select(AdminAction).where(AdminAction.detail.is_not(None)))
    assert attempt.detail == f"case={case.id} approver={SECOND}"
    assert attempt.target_tg_id is None and not await admin_service.recent_actions(session)
    result = await actions.execute(bot, session, case, ACTOR, "ban", case.version, approver=SECOND)
    assert "ban all’ora" in result
    bot.ban_chat_member.assert_awaited_once()
