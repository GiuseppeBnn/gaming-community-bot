"""Private UI and delivery failure paths against real models and a fake Bot API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import (
    AnswerCallbackQuery, BanChatMember, CopyMessage, DeleteMessage, EditMessageText, GetChat,
    GetChatMember, SendMessage,
)
from aiogram.types import CallbackQuery, Chat, ForceReply, Message, User
from sqlalchemy import func, select

from config_data.config import settings
from database.models import ModerationCase, ModerationReport
from handlers import admin_moderation as staff, moderation_notifications as notices, reports
from handlers.callbacks import ModCaseCb, ReportCb
from services import group_registry, moderation_cases as mod, moderation_evidence as evidence, schedule_service

GROUP = -10012345
FIRST, SECOND, REPORTER, OUTSIDER = 10, 11, 12, 13
START = datetime(2026, 12, 17, tzinfo=timezone.utc)


class Telegram:
    def __init__(self):
        self.bot = Bot(token="1234567890:AAFtesttoken_ci")
        self.calls = []
        self.denied = set()
        self.blocked = set()
        self.flood = False
        self.fail_copy = False
        self.clock = START.replace(tzinfo=None)

    def message(self, actor, text="", reply=None, *, chat=None, number=1, bot_sender=False):
        return Message(
            message_id=number, date=START, chat=Chat(id=actor if chat is None else chat,
                type="private" if chat is None else "supergroup"),
            from_user=User(id=self.bot.id if bot_sender else actor, is_bot=bot_sender, first_name="Test"),
            text=text, reply_to_message=reply
        ).as_(self.bot)

    async def request(self, bot, method, **kwargs):
        self.calls.append(method)
        if isinstance(method, GetChatMember):
            return SimpleNamespace(status="creator" if method.user_id in (FIRST, SECOND, bot.id)
                and method.user_id not in self.denied else "member",
                user=SimpleNamespace(is_bot=False))
        if isinstance(method, GetChat):
            return SimpleNamespace(username="TestGroup")
        if isinstance(method, CopyMessage):
            if self.fail_copy:
                raise RuntimeError("PRIVATE_SENTINEL")
            return SimpleNamespace(message_id=3000 + len(self.calls))
        if isinstance(method, (DeleteMessage, BanChatMember, AnswerCallbackQuery)):
            return True
        if isinstance(method, (SendMessage, EditMessageText)):
            if self.flood and isinstance(method, SendMessage):
                raise TelegramRetryAfter(method=method, message="test", retry_after=40)
            if method.chat_id in self.blocked:
                raise TelegramForbiddenError(method=method, message="test")
            return self.message(method.chat_id, method.text, number=1000 + len(self.calls), bot_sender=True)
        raise AssertionError(type(method).__name__)

    def callback(self, actor, payload, chat=None):
        return CallbackQuery(id=str(len(self.calls)), from_user=User(id=actor, is_bot=False, first_name="Test"),
                             chat_instance="test", message=self.message(actor, chat=chat, bot_sender=True,
                             number=500), data=payload.pack()).as_(self.bot)

    def last(self, actor, method=SendMessage):
        return next(c for c in reversed(self.calls) if isinstance(c, method) and c.chat_id == actor)

    def prompt_reply(self, actor, text, number=900):
        prompt = self.last(actor)
        sent = self.message(actor, prompt.text, bot_sender=True, number=1000 + next(i for i, call in enumerate(self.calls) if call is prompt) + 1)
        return self.message(actor, text, reply=sent, number=number)


@pytest.fixture
async def tg(monkeypatch):
    tg = Telegram()
    monkeypatch.setattr(tg.bot.session, "make_request", tg.request)
    monkeypatch.setattr(settings, "moderation_pilot", "inbox")
    monkeypatch.setattr(settings, "external_moderation", True)
    monkeypatch.setattr(settings, "moderator_ids", [FIRST, SECOND])
    monkeypatch.setattr(settings, "admin_ids", [FIRST, SECOND, OUTSIDER])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(settings, "moderation_ai_model", "")
    monkeypatch.setattr(group_registry, "_effective", GROUP)
    monkeypatch.setattr(schedule_service, "utcnow", lambda: tg.clock)
    reports._prompts.clear()
    staff._previews.clear()
    staff._draft_times.clear()
    yield tg
    await tg.bot.session.close()


async def click_report(tg, session, action, ref="", actor=REPORTER, chat=None):
    data = ReportCb(action=action, ref=ref)
    await reports.report_callback(tg.callback(actor, data, chat), data, session)


async def click_staff(tg, session, action, case=None, actor=FIRST, arg="", version=None):
    data = ModCaseCb(action=action, ref=case.ref if case is not None else "",
                     version=case.version if version is None and case is not None else version or 0, arg=arg)
    await staff.case_callback(tg.callback(actor, data), data, session)
    if case is not None:
        await session.refresh(case)


async def test_reporter_urgent_fallback_preferences_and_expiry(tg, session, monkeypatch):
    await reports.cmd_report(tg.message(REPORTER, "/segnala", chat=GROUP), session)
    assert not tg.calls
    await reports.cmd_report(tg.message(REPORTER, "/segnala"), session)
    assert "tocco" not in tg.last(REPORTER).text or "urgente" in tg.last(REPORTER).text
    tg.blocked.add(FIRST)
    await click_report(tg, session, "urgent")
    case = await session.scalar(select(ModerationCase))
    row = await session.scalar(select(ModerationReport))
    assert case.notified_id == SECOND
    await click_report(tg, session, "urgent")
    assert await session.scalar(select(func.count()).select_from(ModerationCase)) == 1
    await click_report(tg, session, "status", row.ref, actor=OUTSIDER)
    assert "non disponibile" in tg.last(OUTSIDER).text
    await click_report(tg, session, "status", row.ref, chat=GROUP)
    await click_report(tg, session, "mine")
    await click_report(tg, session, "only", row.ref)
    await click_report(tg, session, "me", row.ref)
    assert row.only_outcome and row.about_me
    await click_report(tg, session, "details", row.ref)
    reply = tg.prompt_reply(REPORTER, "SECRET_TEXT")
    assert reports.is_prompt_reply(reply)
    await reports.report_input(reply, session)
    assert row.private_message_id == reply.message_id
    await click_report(tg, session, "details", row.ref)
    old = tg.prompt_reply(REPORTER, "old")
    tg.clock += timedelta(minutes=10)
    await reports.report_input(old, session)
    assert "scaduta" in tg.last(REPORTER).text
    await click_report(tg, session, "withdraw", row.ref)
    assert row.reporter_id is None and case.status == "closed"
    await click_report(tg, session, "status", row.ref)
    assert "non disponibile" in tg.last(REPORTER).text
    monkeypatch.setattr(settings, "moderation_pilot", "off")
    await reports.show_entry(tg.message(REPORTER), session)
    assert "non disponibili" in tg.last(REPORTER).text


async def test_appeal_input_and_copy_close(tg, session):
    await reports.show_entry(tg.message(REPORTER), session, appeal=True)
    await reports.report_input(tg.prompt_reply(REPORTER, "x" * 501), session)
    assert isinstance(tg.last(REPORTER).reply_markup, ForceReply)
    await reports.report_input(tg.prompt_reply(REPORTER, "descrizione sintetica"), session)
    case = await session.scalar(select(ModerationCase))
    row = await session.scalar(select(ModerationReport))
    assert case.kind == "appeal" and row.private_message_id
    await click_staff(tg, session, "queue", actor=OUTSIDER)
    assert not any(isinstance(c, EditMessageText) and c.chat_id == OUTSIDER for c in tg.calls)
    await click_staff(tg, session, "queue", arg="open")
    await click_staff(tg, session, "claim", case)
    await click_staff(tg, session, "view", case, actor=SECOND)
    assert "collega" in tg.last(SECOND, EditMessageText).text
    tg.fail_copy = True
    await click_staff(tg, session, "detail", case, arg=row.ref)
    assert "non disponibili" in tg.last(FIRST).text
    tg.fail_copy = False
    await click_staff(tg, session, "detail", case, arg=row.ref)
    assert row.copied_message_id
    assert next(c for c in tg.calls if isinstance(c, CopyMessage)).protect_content
    await click_report(tg, session, "me", row.ref)
    await click_staff(tg, session, "affected", case, arg=row.ref)
    assert not row.affected_confirmed  # appeals cannot establish an affected person
    await click_staff(tg, session, "verified", case)
    assert "Warn" not in str(tg.last(FIRST, EditMessageText).reply_markup)
    await click_staff(tg, session, "release", case)
    await click_staff(tg, session, "claim", case, actor=SECOND)
    await click_staff(tg, session, "close", case, actor=SECOND)
    tg.blocked.add(REPORTER)
    await click_staff(tg, session, "end", case, actor=SECOND, arg="filter")
    assert case.status == "closed" and not row.outcome_sent and not row.outcome_pending
    tg.blocked.clear()
    await click_staff(tg, session, "retry_outcome", case, actor=SECOND)
    assert row.outcome_sent
    await click_staff(tg, session, "queue", actor=SECOND, arg="closed")
    assert "filtri da rivedere" in tg.last(SECOND, EditMessageText).text
    await click_staff(tg, session, "reopen", case, actor=SECOND)
    assert case.status == "open"


async def test_retry_and_reminder(tg, session):
    row = await mod.submit(session, GROUP, REPORTER, "urgent", urgent=True)
    case = await mod.get_case(session, GROUP, row.case_id)
    await session.commit()
    assert await notices.notify(tg.bot, session, case)
    assert case.notified_id == FIRST
    tg.clock += timedelta(seconds=299)
    await notices.tick(tg.bot, session, cleanup_due=False)
    assert not any(isinstance(c, SendMessage) and c.chat_id == SECOND for c in tg.calls)
    tg.clock += timedelta(seconds=1)
    await notices.tick(tg.bot, session, cleanup_due=False)
    assert case.notified_id == SECOND and case.reminded
    row2 = await mod.submit(session, GROUP, FIRST, "second", urgent=True)
    case2 = await mod.get_case(session, GROUP, row2.case_id)
    await session.commit()
    tg.flood = True
    assert not await notices.notify(tg.bot, session, case2)
    assert case2.notify_at == tg.clock + timedelta(seconds=40)
    tg.flood = False
    tg.clock += timedelta(seconds=40)
    assert await notices.notify(tg.bot, session, case2)
    assert case2.notified_id == SECOND


async def test_reply_preview_and_declined_role(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "one", private_message_id=44)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "reply", case)
    await click_staff(tg, session, "preview", case, arg="clarify")
    assert "Contributo 1" in tg.last(FIRST, EditMessageText).text
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "send", case, arg=token)
    assert row.reply_sent
    await click_staff(tg, session, "send", case, arg=token)
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    gateway = AsyncMock(return_value="Testo generico.")
    monkeypatch.setattr(staff.moderation_drafts, "generate", gateway)
    await click_staff(tg, session, "generate", case, arg="done")
    assert "Invia e chiudi" in tg.last(FIRST, EditMessageText).text
    gateway.assert_awaited_once()
    tg.denied.add(FIRST)
    await click_staff(tg, session, "view", case, actor=SECOND)
    assert case.status == "open"


async def test_assisted_case_ui_and_forged_confirmation(tg, session, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (50, tg.clock + evidence.WINDOW, False))
    row = await mod.submit(session, GROUP, REPORTER, "action", message_id=42, author_id=50)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "choose", case, arg="warn")
    assert not staff._previews
    await click_staff(tg, session, "verified", case)
    await click_staff(tg, session, "choose", case, arg="warn")
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "cancel_action", case, arg=token)
    await click_staff(tg, session, "execute", case, arg=token)
    assert case.discipline is None
    await click_staff(tg, session, "verified", case)
    await click_staff(tg, session, "choose", case, arg="warn")
    token = staff._previews[FIRST, case.ref, case.version].token
    tg.clock += timedelta(seconds=60)
    await click_staff(tg, session, "execute", case, arg=token)
    assert case.discipline is None
    await click_staff(tg, session, "verified", case)
    await click_staff(tg, session, "choose", case, arg="warn")
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "execute", case, arg=token)
    assert case.discipline == "warn"
    await click_staff(tg, session, "rectify", case)
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "execute", case, arg=token)
    assert case.warning_revoked
    await click_staff(tg, session, "verified", case)
    await click_staff(tg, session, "choose", case, arg="delete")
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "execute", case, arg=token)
    assert case.removed
    await click_staff(tg, session, "missing", case)
    assert case.removed and not case.original_unavailable and case.author_id == 50


async def test_queue_pages_and_stale_buttons(tg, session):
    for i in range(7):
        row = await mod.submit(session, GROUP, 100+i, "page", message_id=i+1)
        assert row
    await session.commit()
    await click_staff(tg, session, "queue", arg="open")
    assert any(b.text == "➡" for row in tg.last(FIRST, EditMessageText).reply_markup.inline_keyboard for b in row)
    await click_staff(tg, session, "queue", arg="open", version=1)
    assert any(b.text == "⬅" for row in tg.last(FIRST, EditMessageText).reply_markup.inline_keyboard for b in row)
    await click_staff(tg, session, "queue", arg="mine")
    await click_staff(tg, session, "queue", arg="bad", version=-1)
    case = await session.scalar(select(ModerationCase).order_by(ModerationCase.id).limit(1))
    await click_staff(tg, session, "claim", case, version=case.version - 1)
    assert case.status == "open"
    await click_staff(tg, session, "claim", case)
    await click_staff(tg, session, "claim", case, actor=SECOND)
    assert case.assignee == FIRST
    await click_staff(tg, session, "view", case, actor=100)
    await staff.expired(tg.callback(FIRST, ModCaseCb(action="bad")))
    missing = ModCaseCb(action="view", ref="unknown")
    await staff.case_callback(tg.callback(FIRST, missing), missing, session)
    assert "non disponibile" in tg.last(FIRST, EditMessageText).text


async def test_report_prompt_public_link_invalid_and_closed_paths(tg, session, monkeypatch):
    from aiogram.filters.command import CommandObject
    await reports.report_start(tg.message(REPORTER), CommandObject(command="start", args="segnala"), session)
    await click_report(tg, session, "episode")
    await reports.report_input(tg.prompt_reply(REPORTER, "https://evil.example/42"), session)
    assert "Link non verificabile" in [c.text for c in tg.calls if isinstance(c, SendMessage)][-2]
    await reports.report_input(tg.prompt_reply(REPORTER, "https://t.me/TestGroup/42"), session)
    row = await session.scalar(select(ModerationReport))
    case = await mod.get_case(session, GROUP, row.case_id)
    assert case.message_id == 42 and not row.private_message_id
    await click_report(tg, session, "details", row.ref)
    await reports.report_input(tg.prompt_reply(REPORTER, "Annulla"), session)
    assert "annullata" in tg.last(REPORTER).text
    await click_report(tg, session, "garbage", row.ref)
    await click_staff(tg, session, "claim", case)
    await click_staff(tg, session, "end", case, arg="no_violation")
    await click_report(tg, session, "status", row.ref)
    assert "Chiusa" in tg.last(REPORTER).text
    await click_report(tg, session, "details", row.ref)
    await reports.report_input(tg.prompt_reply(REPORTER, "nuovi elementi"), session)
    assert case.status == "open"
    await click_report(tg, session, "details", row.ref)
    old = tg.prompt_reply(REPORTER, "old")
    reports._prompts.clear()
    await reports.report_input(old, session)
    assert "scaduta" in tg.last(REPORTER).text
    monkeypatch.setattr(settings, "moderation_contact_url", "")
    await reports.show_entry(tg.message(REPORTER), session)
    assert "non disponibili" in tg.last(REPORTER).text


async def test_staff_pending_copy_cleanup_and_ambiguity(tg, session, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    row = await mod.submit(session, GROUP, REPORTER, "pending", message_id=42, author_id=50,
                           private_message_id=32, urgent=True)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await mod.change(session, case, pending_action="delete", pending_at=tg.clock, duplicate=True)
    await session.commit()
    await click_staff(tg, session, "view", case)
    assert "Da verificare su Telegram" in tg.last(FIRST, EditMessageText).text
    tg.clock += timedelta(minutes=3)
    await click_staff(tg, session, "view", case)
    await click_staff(tg, session, "reconcile", case, arg="no")
    assert case.pending_action is None
    await click_staff(tg, session, "detail", case, arg=row.ref)
    await click_staff(tg, session, "detail", case, arg=row.ref)
    await click_staff(tg, session, "release", case)
    assert row.copied_message_id
    await notices.tick(tg.bot, session)
    assert row.copied_message_id is None
    await click_staff(tg, session, "joins")
    assert "Nessun segnale" in tg.last(FIRST, EditMessageText).text
    monkeypatch.setattr(settings, "moderator_ids", [FIRST])
    await click_staff(tg, session, "queue")
    assert "Copertura ridotta" in tg.last(FIRST, EditMessageText).text


async def test_receipt_unreachable_and_redis_independent(tg, session):
    tg.blocked.update((FIRST, SECOND))
    await click_report(tg, session, "urgent")
    assert "non confermato" in tg.last(REPORTER).text
    case = await session.scalar(select(ModerationCase))
    assert case.notified_id is None
    await click_report(tg, session, "mine")
    row = await session.scalar(select(ModerationReport))
    await click_report(tg, session, "details", row.ref)
    await reports.report_input(tg.prompt_reply(REPORTER, "descrizione"), session)
    tg.blocked.clear()
    tg.clock += timedelta(seconds=30)
    await notices.tick(tg.bot, session, cleanup_due=False)
    assert case.notified_id == FIRST


async def test_reply_preview_guards_and_ai_cooldown(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "one")
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "generate", case, arg="done")
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    gateway = AsyncMock(return_value="Testo generico.")
    monkeypatch.setattr(staff.moderation_drafts, "generate", gateway)
    await click_staff(tg, session, "generate", case, arg="public")
    await click_staff(tg, session, "generate", case, arg="done")
    gateway.assert_awaited_once()
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "end", case, arg="confirmed." + token)
    assert case.status == "closed" and row.outcome_sent


async def test_start_link_bypasses_game_gate(tg, session):
    await reports.router.propagate_event("message", tg.message(REPORTER, "/start ricorso"),
                                         bot=tg.bot, db_session=session)
    assert tg.last(REPORTER).text.startswith(reports.PROMPT)


async def test_ingress_notice_with_confirmed_episodes(tg, session):
    for i in range(2):
        row = await mod.submit(session, GROUP, REPORTER+i, f"join{i}",
                               message_id=i+1, author_id=50+i, recent_join=True)
        case = await mod.get_case(session, GROUP, row.case_id)
        await mod.claim(session, case, FIRST)
        await mod.transition(session, case, FIRST, status="closed", outcome="confirmed", closed_at=tg.clock)
    await session.commit()
    await click_staff(tg, session, "queue")
    assert any(b.text == "Verifica ingressi" for row in tg.last(FIRST, EditMessageText).reply_markup.inline_keyboard for b in row)
    await click_staff(tg, session, "joins")
    assert "24 ore" in tg.last(FIRST, EditMessageText).text


async def test_failed_notice_storage_still_gives_receipt(tg, session, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    monkeypatch.setattr(reports, "notify", AsyncMock(side_effect=SQLAlchemyError("SECRET")))
    await click_report(tg, session, "urgent")
    assert "registrata" in tg.last(REPORTER).text
    row = await session.scalar(select(ModerationReport))
    await click_report(tg, session, "withdraw", row.ref)
    await click_report(tg, session, "urgent")
    assert "non disponibile" in tg.last(REPORTER).text


async def test_report_denials_copy_and_quota(tg, session, monkeypatch):
    await click_report(tg, session, "episode")
    monkeypatch.setattr(settings, "moderation_pilot", "off")
    await reports.report_input(tg.prompt_reply(REPORTER, "descrizione"), session)
    await click_report(tg, session, "mine")
    assert "non disponibili" in tg.last(REPORTER).text
    monkeypatch.setattr(settings, "moderation_pilot", "inbox")
    for i in range(3):
        row = await mod.submit(session, GROUP, REPORTER, f"existing{i}", private_message_id=i+1)
    await session.commit()
    await click_report(tg, session, "episode")
    await reports.report_input(tg.prompt_reply(REPORTER, "quarta"), session)
    assert "Limite temporaneo" in tg.last(REPORTER).text
    case = await mod.get_case(session, GROUP, row.case_id)
    await click_staff(tg, session, "claim", case)
    await click_staff(tg, session, "detail", case, arg=row.ref)
    await click_report(tg, session, "details", row.ref)
    stale_reply = tg.prompt_reply(REPORTER, "ritirata")
    await click_report(tg, session, "withdraw", row.ref)
    await reports.report_input(stale_reply, session)
    assert "scaduta" in tg.last(REPORTER).text
    assert any(isinstance(c, DeleteMessage) for c in tg.calls)


async def test_ambiguous_delivery_not_repeated(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "one")
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    real = tg.request
    async def unstable(bot, method, **kw):
        if isinstance(method, SendMessage) and method.chat_id == REPORTER:
            raise TimeoutError
        return await real(bot, method, **kw)
    monkeypatch.setattr(tg.bot.session, "make_request", unstable)
    await click_staff(tg, session, "end", case, arg="confirmed")
    assert row.outcome_pending and not row.outcome_sent
    assert "Consegna di un esito da verificare" in tg.last(FIRST, EditMessageText).text
    await click_staff(tg, session, "retry_outcome", case)
    assert row.outcome_pending


async def test_ui_cache_and_dashboard_protection(tg, session):
    from collections import OrderedDict
    cache = OrderedDict((i, i) for i in range(1024))
    staff.remember(cache, 1024, 1024)
    assert len(cache) == 1024 and 0 not in cache
    reports._prompts.update({(REPORTER, i): ("episode", "", GROUP, tg.clock) for i in range(-1024, 0)})
    await reports.prompt(tg.message(REPORTER), REPORTER, "episode")
    assert len(reports._prompts) == 1024
    reports.prune_prompts()
    assert len(reports._prompts) == 1
    tg.clock += timedelta(minutes=10)
    reports.prune_prompts()
    assert not reports._prompts
    staff._previews[(FIRST, "case", 1)] = staff.Preview("old", "ack", tg.clock, "generic")
    staff._draft_times[FIRST] = tg.clock - timedelta(seconds=30)
    staff.prune_ui()
    assert not staff._previews and not staff._draft_times
    cb = tg.callback(FIRST, ModCaseCb(action="queue"))
    cb = cb.model_copy(update={"message": tg.message(FIRST, "⚙️ Dashboard Admin", bot_sender=True)}).as_(tg.bot)
    await staff.queue(cb, session)
    assert tg.last(FIRST).protect_content


async def test_notification_race_and_changed_group(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "notice", urgent=True)
    case = await mod.get_case(session, GROUP, row.case_id)
    await session.commit()
    monkeypatch.setattr(group_registry, "_effective", -100999)
    assert not await notices.notify(tg.bot, session, case)
    monkeypatch.setattr(group_registry, "_effective", GROUP)
    real_change = mod.change
    monkeypatch.setattr(mod, "change", AsyncMock(return_value=False))
    assert not await notices.notify(tg.bot, session, case)
    monkeypatch.setattr(mod, "change", real_change)
    tg.denied.add(FIRST)
    assert await notices.notify(tg.bot, session, case)
    assert case.notified_id == SECOND
    # Another case is claimed between the reservation and role check.
    another = await mod.submit(session, GROUP, REPORTER+1, "another")
    other = await mod.get_case(session, GROUP, another.case_id)
    await session.commit()
    async def claimed(bot, actor):
        if other.status == "open":
            await mod.claim(session, other, FIRST)
            await session.commit()
        return True
    monkeypatch.setattr(notices, "moderation_staff", claimed)
    assert not await notices.notify(tg.bot, session, other)
    assert other.status == "claimed"


async def test_late_copy_and_draft_revocation(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "copy", private_message_id=44)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    real = tg.request
    async def race(bot, method, **kw):
        if isinstance(method, CopyMessage):
            await mod.transition(session, case, FIRST, status="open", assignee=None)
            await session.commit()
        return await real(bot, method, **kw)
    monkeypatch.setattr(tg.bot.session, "make_request", race)
    await click_staff(tg, session, "detail", case, arg=row.ref)
    assert row.copied_message_id is None
    assert any(isinstance(c, DeleteMessage) for c in tg.calls)
    await click_staff(tg, session, "claim", case)
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    async def draft(intent):
        tg.denied.add(FIRST)
        return "Bozza generica."
    monkeypatch.setattr(staff.moderation_drafts, "generate", draft)
    await click_staff(tg, session, "generate", case, arg="done")
    assert not staff._previews


async def test_report_group_migration_during_link_validation(tg, session, monkeypatch):
    await click_report(tg, session, "episode")
    reply = tg.prompt_reply(REPORTER, "https://t.me/TestGroup/42")
    real = tg.request
    async def migrate(bot, method, **kw):
        if isinstance(method, GetChat):
            monkeypatch.setattr(group_registry, "_effective", -100999)
            raise TimeoutError
        return await real(bot, method, **kw)
    monkeypatch.setattr(tg.bot.session, "make_request", migrate)
    await reports.report_input(reply, session)
    assert "Gruppo cambiato" in tg.last(REPORTER).text
    assert await session.scalar(select(func.count()).select_from(ModerationCase)) == 0


async def test_actual_draft_gateway_and_ledger_without_case_data(tg, session, engine, monkeypatch):
    from aioresponses import aioresponses
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from database.models import AIUsageLog
    from services import ai_budget, ai_service
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")
    monkeypatch.setattr(settings, "openrouter_url", "https://openrouter.test/chat")
    monkeypatch.setattr(ai_budget, "async_session_maker",
                        async_sessionmaker(engine, expire_on_commit=False, autoflush=False))
    bodies = []
    for i, marker in enumerate(("PRIVATE_MARKER_A", "PRIVATE_MARKER_B")):
        actor = REPORTER+i
        await click_report(tg, session, "episode", actor=actor)
        await reports.report_input(tg.prompt_reply(actor, marker, number=900+i), session)
        row = await session.scalar(select(ModerationReport).where(ModerationReport.reporter_id == actor))
        case = await mod.get_case(session, GROUP, row.case_id)
        await click_staff(tg, session, "claim", case)
        tg.clock += timedelta(seconds=31)
        with aioresponses() as http:
            http.post(ai_service.settings.openrouter_url, payload={
                "model": "test/synthetic", "choices": [{"message": {"content": "Grazie per la pazienza."}}],
                "usage": {"cost": 0.00001, "prompt_tokens": 20, "completion_tokens": 10}
            })
            await click_staff(tg, session, "generate", case, arg="done")
            request = next(iter(http.requests.values()))[0]
            bodies.append(request.kwargs["json"])
    assert bodies[0] == bodies[1]
    assert "PRIVATE_MARKER" not in str(bodies)
    assert bodies[0]["provider"]["zdr"] and not bodies[0]["provider"]["allow_fallbacks"]
    assert await session.scalar(select(func.count()).select_from(AIUsageLog).where(
        AIUsageLog.feature == "moderation_draft")) == 2


async def test_ban_preview_and_forged_finish(tg, session, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (50, tg.clock + evidence.WINDOW, False))
    row = await mod.submit(session, GROUP, REPORTER, "ban", message_id=42, author_id=50)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "end", case, arg="confirmed.forged")
    assert case.status == "claimed"
    await click_staff(tg, session, "verified", case)
    await click_staff(tg, session, "choose", case, arg="ban")
    assert "rimuove anche i messaggi" in tg.last(FIRST, EditMessageText).text


async def test_notification_conflict_at_delivery_and_tick_timeouts(tg, session, monkeypatch):
    from contextlib import asynccontextmanager
    row = await mod.submit(session, GROUP, REPORTER, "notice", message_id=42)
    case = await mod.get_case(session, GROUP, row.case_id)
    await session.commit()
    real = tg.request
    async def conflict(bot, method, **kw):
        if isinstance(method, SendMessage) and method.chat_id == FIRST:
            await mod.submit(session, GROUP, FIRST, "conflict", message_id=42)
            await session.commit()
        return await real(bot, method, **kw)
    monkeypatch.setattr(tg.bot.session, "make_request", conflict)
    assert not await notices.notify(tg.bot, session, case)
    assert case.notified_id is None
    @asynccontextmanager
    async def timeout(_seconds):
        raise TimeoutError
        yield
    monkeypatch.setattr(notices, "asyncio", SimpleNamespace(timeout=timeout))
    await notices.tick(tg.bot, session)
    monkeypatch.setattr(settings, "moderation_pilot", "off")
    await notices.tick(tg.bot, session)
    async def fail(bot, method, **kw):
        raise RuntimeError("PRIVATE_SENTINEL")
    monkeypatch.setattr(tg.bot.session, "make_request", fail)
    await notices.delete_copy(tg.bot, FIRST, 10)


async def test_replace_detail_removes_old_copy_and_migrated_receipt(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "copy", private_message_id=44)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "detail", case, arg=row.ref)
    old_copy = row.copied_message_id
    await click_report(tg, session, "details", row.ref)
    await reports.report_input(tg.prompt_reply(REPORTER, "nuovo dettaglio"), session)
    assert row.copied_message_id is None
    assert any(isinstance(c, DeleteMessage) and c.message_id == old_copy for c in tg.calls)
    monkeypatch.setattr(group_registry, "_effective", -100999)
    await reports.receipt(tg.message(REPORTER), session, row)


async def test_preview_changed_case_and_forged_send_close(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "reply")
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "preview", case, arg="ack")
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "end", case, arg="confirmed." + token)
    assert not row.reply_sent
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    async def changed(intent):
        await mod.change(session, case)
        await session.commit()
        return "Bozza generica."
    monkeypatch.setattr(staff.moderation_drafts, "generate", changed)
    await click_staff(tg, session, "generate", case, arg="done")
    assert not staff._previews
    await mod.change(session, case, pending_action="delete", pending_at=tg.clock)
    await session.commit()
    await click_staff(tg, session, "preview", case, arg="ack")
    assert not staff._previews
    await click_staff(tg, session, "send", case, arg=token)
    assert not row.reply_sent


async def test_staff_context_same_affected_and_delivery_after_revocation(tg, session):
    for i in range(2):
        row = await mod.submit(session, GROUP, REPORTER, f"same{i}", message_id=i+1, author_id=50+i)
        case = await mod.get_case(session, GROUP, row.case_id)
        row.about_me = row.affected_confirmed = True
        await mod.claim(session, case, FIRST)
        if i == 0:
            await mod.transition(session, case, FIRST, status="closed", outcome="confirmed", closed_at=tg.clock)
    await session.commit()
    await click_staff(tg, session, "view", case)
    assert "stessa persona colpita" in tg.last(FIRST, EditMessageText).text
    assert staff.staff_role(999) == "Collega"
    tg.denied.add(FIRST)
    await staff.deliver(tg.callback(FIRST, ModCaseCb(action="view")), session, case, "ack", "Test")
    assert not row.reply_sent


async def test_private_guide_and_queue_button(tg, session, monkeypatch):
    async def guide(actor, chat=None):
        await reports.router.propagate_event("message", tg.message(actor, "/guidamod", chat=chat),
                                             bot=tg.bot, db_session=session)

    await guide(FIRST, GROUP)
    assert not any(isinstance(c, SendMessage) for c in tg.calls)
    for actor in (REPORTER, OUTSIDER):
        await guide(actor)
        denied = tg.last(actor)
        assert "/segnala" in denied.text and denied.reply_markup is None
    tg.denied.add(FIRST)
    await guide(FIRST)
    assert tg.last(FIRST).reply_markup is None
    tg.denied.clear()
    await guide(FIRST)
    message = tg.last(FIRST)
    assert message.protect_content and "direttamente su Telegram" in message.text
    assert "Ho verificato" not in message.text
    data = ModCaseCb.unpack(message.reply_markup.inline_keyboard[0][0].callback_data)
    await staff.case_callback(tg.callback(FIRST, data), data, session)
    assert "/guidamod" in tg.last(FIRST, EditMessageText).text
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    await guide(FIRST)
    assert "Ho verificato l’originale" in tg.last(FIRST).text
    monkeypatch.setattr(settings, "moderation_pilot", "off")
    await guide(FIRST)
    assert "non è attiva" in tg.last(FIRST).text


async def test_dashboard_only_shows_private_staff_entry(tg, session):
    from handlers import admin_dashboard
    await admin_dashboard.show_dashboard_home(tg.message(FIRST), session)
    assert "Moderazione" in str(tg.last(FIRST).reply_markup)
    await admin_dashboard.show_dashboard_home(tg.message(OUTSIDER), session)
    assert "Moderazione" not in str(tg.last(OUTSIDER).reply_markup)
    await admin_dashboard.show_dashboard_home(tg.message(FIRST, chat=GROUP), session)
    assert "Moderazione" not in str(tg.last(GROUP).reply_markup)


async def test_next_case_and_outcome_receipt(tg, session):
    first = await mod.submit(session, GROUP, REPORTER, "first")
    case = await mod.get_case(session, GROUP, first.case_id)
    await mod.claim(session, case, FIRST)
    other = await mod.submit(session, GROUP, REPORTER+1, "other")
    await session.commit()
    await click_staff(tg, session, "end", case, arg="insufficient")
    assert "Elementi insufficienti" in tg.last(REPORTER).text
    assert "Stato" in str(tg.last(REPORTER).reply_markup)
    screen = tg.last(FIRST, EditMessageText)
    btn = screen.reply_markup.inline_keyboard[0][0]
    assert btn.text == f"Prendi prossimo · #{other.case_id}"
    data = ModCaseCb.unpack(btn.callback_data)
    await staff.case_callback(tg.callback(FIRST, data), data, session)
    assert f"#{other.case_id}" in tg.last(FIRST, EditMessageText).text
    assert "In carico a te" in tg.last(FIRST, EditMessageText).text


async def test_queue_one_tap_and_no_release_on_timeout(tg, session, monkeypatch):
    row = await mod.submit(session, GROUP, REPORTER, "free", urgent=True)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.submit(session, GROUP, FIRST, "conflict")
    await session.commit()
    await click_staff(tg, session, "queue")
    screen = tg.last(FIRST, EditMessageText)
    free = [b for line in screen.reply_markup.inline_keyboard for b in line if "Prendi #" in b.text]
    assert len(free) == 1 and free[0].text.startswith("🔴")
    data = ModCaseCb.unpack(free[0].callback_data)
    await staff.case_callback(tg.callback(FIRST, data), data, session)
    assert case.assignee == FIRST
    await click_staff(tg, session, "queue", actor=SECOND)
    assert f"#{case.id} ·" not in str(tg.last(SECOND, EditMessageText).reply_markup)
    await click_staff(tg, session, "queue", actor=SECOND, arg="team")
    assert f"#{case.id} · Referente" in str(tg.last(SECOND, EditMessageText).reply_markup)

    async def unavailable(bot, method, **kw):
        if isinstance(method, GetChatMember) and method.user_id == FIRST:
            raise TimeoutError
        return await tg.request(bot, method, **kw)

    monkeypatch.setattr(tg.bot.session, "make_request", unavailable)
    await click_staff(tg, session, "view", case, actor=SECOND)
    assert case.assignee == FIRST
    assert "Dettagli riservati" not in str(tg.last(SECOND, EditMessageText).reply_markup)


async def test_multi_report_target_and_preferences(tg, session):
    items = [await mod.submit(session, GROUP, user, "episode", message_id=42,
                              private_message_id=200 + user) for user in range(20, 26)]
    case = await mod.get_case(session, GROUP, items[0].case_id)
    items[0].about_me = True
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "view", case)
    assert "Altri contributi" in str(tg.last(FIRST, EditMessageText).reply_markup)
    await click_staff(tg, session, "more", case, arg="5")
    assert "Dettagli riservati · 6" in str(tg.last(FIRST, EditMessageText).reply_markup)
    await click_staff(tg, session, "affected", case, arg=items[0].ref)
    assert items[0].affected_confirmed
    await click_staff(tg, session, "preview", case, arg="clarify")
    picker = tg.last(FIRST, EditMessageText)
    assert "A chi" in picker.text and "Contributo 6" not in str(picker.reply_markup)
    next_button = next(b for line in picker.reply_markup.inline_keyboard for b in line if "Altri" in b.text)
    data = ModCaseCb.unpack(next_button.callback_data)
    await staff.case_callback(tg.callback(FIRST, data), data, session)
    assert "Contributo 6" in str(tg.last(FIRST, EditMessageText).reply_markup)
    await click_staff(tg, session, "preview", case, arg="clarify." + items[1].ref)
    code = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "send", case, arg=code)
    assert [r.reporter_id for r in items if r.reply_sent] == [21]
    assert "1 su 1" in tg.last(FIRST, EditMessageText).text
    items[2].reply_pending = True
    assert "incerta" in staff.reply_status(items)
    items[2].reply_pending = False
    for item in items:
        item.only_outcome = True
    await session.commit()
    await click_staff(tg, session, "preview", case, arg="ack")
    assert "solo l’esito" in tg.last(FIRST, EditMessageText).text
    await click_staff(tg, session, "end", case, arg="filter")
    assert case.status == "claimed"
    await click_staff(tg, session, "preview", case, arg="done")
    screen = tg.last(FIRST, EditMessageText)
    button = next(b for line in screen.reply_markup.inline_keyboard for b in line if b.text == "Confermato")
    data = ModCaseCb.unpack(button.callback_data)
    await staff.case_callback(tg.callback(FIRST, data), data, session)
    assert case.status == "closed" and all(item.outcome_sent for item in items)


async def test_expired_case_hidden_before_cleanup(tg, session):
    report = await mod.submit(session, GROUP, REPORTER, "expired")
    case = await mod.get_case(session, GROUP, report.case_id)
    await session.commit()
    tg.clock += mod.OPEN_RETENTION
    assert not await mod.inbox(session, GROUP, FIRST)
    await click_staff(tg, session, "claim", case)
    assert case.status == "open" and "non disponibile" in tg.last(FIRST, EditMessageText).text
    await click_report(tg, session, "mine")
    assert report.ref[:8] not in str(tg.last(REPORTER).reply_markup)


async def test_missing_original_and_wrong_action_token(tg, session, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (55, tg.clock + evidence.WINDOW, False))
    row = await mod.submit(session, GROUP, REPORTER, "message", message_id=42, author_id=55)
    case = await mod.get_case(session, GROUP, row.case_id)
    await mod.claim(session, case, FIRST)
    await session.commit()
    await click_staff(tg, session, "preview", case, arg="ack")
    token = staff._previews[FIRST, case.ref, case.version].token
    await click_staff(tg, session, "execute", case, arg=token)
    assert not case.discipline and not row.reply_sent
    await click_staff(tg, session, "missing", case)
    assert case.original_unavailable
    assert "Apri originale" not in str(tg.last(FIRST, EditMessageText).reply_markup)


async def test_ban_needs_second_moderator_once(tg, session, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (50, tg.clock + evidence.WINDOW, False))
    row = await mod.submit(session, GROUP, REPORTER, "dual", message_id=42, author_id=50)
    case = await mod.get_case(session, GROUP, row.case_id)
    await click_staff(tg, session, "claim", case)

    async def request():
        await click_staff(tg, session, "verified", case)
        await click_staff(tg, session, "choose", case, arg="ban")
        preview = staff._previews[FIRST, case.ref, case.version]
        await click_staff(tg, session, "approve_ban", case, SECOND, preview.token)
        await click_staff(tg, session, "execute", case, arg=preview.token)
        assert "Avvisa un collega" in tg.last(FIRST, EditMessageText).text
        await click_staff(tg, session, "queue", actor=SECOND, arg="team")
        assert "Valuta ban" in str(tg.last(SECOND, EditMessageText).reply_markup)
        await click_staff(tg, session, "view", case, SECOND)
        screen = tg.last(SECOND, EditMessageText)
        assert "utente 50" in screen.text and "rimuove anche i messaggi" in screen.text
        assert "Apri originale" in str(screen.reply_markup)
        return ModCaseCb.unpack(screen.reply_markup.inline_keyboard[1][0].callback_data)

    first = await request()
    await click_staff(tg, session, "cancel_action", case, arg=first.arg)
    await click_staff(tg, session, first.action, case, SECOND, first.arg)
    expired = await request()
    tg.clock += timedelta(minutes=5)
    await click_staff(tg, session, expired.action, case, SECOND, expired.arg)
    valid = await request()
    for actor, token in [(FIRST, valid.arg), (OUTSIDER, valid.arg), (SECOND, expired.arg)]:
        await click_staff(tg, session, valid.action, case, actor, token)
    assert not any(isinstance(c, BanChatMember) for c in tg.calls)
    for _ in range(2):
        await click_staff(tg, session, valid.action, case, SECOND, valid.arg, valid.version)
    assert case.discipline == "ban"
    assert [c.user_id for c in tg.calls if isinstance(c, BanChatMember)] == [50]
