"""Exercise the complete dispatcher offline, including background ticks."""

from __future__ import annotations

import asyncio
import socket
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import (
    AnswerCallbackQuery, GetChatAdministrators, GetChatMember, SendChatAction, SendMessage,
    EditMessageText, CopyMessage, DeleteMessage, GetChat, BanChatMember, RestrictChatMember,
)
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

import handlers
from config_data.config import settings
from database.models import AdminAction, AIUsageLog, AlduinoGroupMessage, ModerationCase, ModerationReport, User as DbUser, Warning
from filters import admin_filter
from handlers import admin_dashboard, errors, event_types, schedule
from handlers.callbacks import AdminCb
from handlers.event_types import base
from middlewares import ban_guard, db_middleware, group_context, group_guard, rate_limit
from services import ai_budget, ai_service, group_registry, igdb_catalog, image_service, schedule_service
from services.backup import loop as backup
from services.structured_ai import OpenRouterStructuredProvider
from utils import alerts, cooldown

GROUP = Chat(id=-100123456, type="supergroup")
START = datetime(2026, 12, 17, tzinfo=timezone.utc)
ADMIN = User(id=99, is_bot=False, first_name="Admin")
PEOPLE = [User(id=i, is_bot=False, first_name=f"Tester {i}") for i in range(100, 140)]


def ordinary(index, seconds, author=None, chat=GROUP):
    user = author or PEOPLE[index % len(PEOPLE)]
    date = START + timedelta(seconds=seconds)
    payload = {"text": f"messaggio sintetico {index}"}
    if index % 3 == 1:
        payload = {
            "caption": f"didascalia sintetica {index}",
            "photo": [PhotoSize(file_id="fake", file_unique_id="fake", width=10, height=10)],
        }
    elif index % 3 == 2:
        payload["reply_to_message"] = Message(
            message_id=index - 1, date=date, chat=chat,
            from_user=PEOPLE[(index - 1) % len(PEOPLE)], text="messaggio umano",
        )
    return Update(update_id=index, message=Message(
        message_id=index, date=date, chat=chat, from_user=user, **payload,
    ))


@pytest.fixture
async def dispatcher(engine, monkeypatch):
    # Copy the actual singleton registrations (including root filters and nested
    # routers) so no production router retains a test dispatcher as parent.
    monkeypatch.setattr(handlers, "ROUTERS", deepcopy(handlers.ROUTERS))
    monkeypatch.setattr(base, "_REGISTRY", {})
    event_types.register_builtin()
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    for module in (db_middleware, group_context, schedule, backup, igdb_catalog, ai_budget):
        monkeypatch.setattr(module, "async_session_maker", factory)
    monkeypatch.setattr(settings, "external_moderation", True)
    monkeypatch.setattr(settings, "admin_ids", [ADMIN.id])
    monkeypatch.setattr(settings, "twentyq_v2_enabled", True)
    monkeypatch.setattr(settings, "telephone_enabled", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "synthetic-test-key")
    group_registry.set_runtime_group_id(GROUP.id)
    admin_filter.invalidate_admin_cache()
    ban_guard.invalidate_all()
    group_guard.invalidate_all()
    cooldown.reset()
    alerts.reset()
    clock = SimpleNamespace(seconds=0.0)
    for module in (rate_limit, admin_filter, ban_guard, group_guard):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.seconds))
    monkeypatch.setattr(schedule_service, "utcnow", lambda: (START + timedelta(seconds=clock.seconds)).replace(tzinfo=None))

    dp = Dispatcher()
    for middleware in (
        rate_limit.RateLimitMiddleware(), db_middleware.DbSessionMiddleware(),
        ban_guard.BannedUserMiddleware(), group_guard.GroupMemberMiddleware(),
        group_context.GroupContextMiddleware(),
    ):
        dp.update.middleware(middleware)
    reached = []

    async def count_reached(handler, event, data):
        reached.append(event.update_id)
        return await handler(event, data)

    dp.update.middleware(count_reached)
    handlers.register(dp)
    dp.errors.register(errors.on_error)
    bot = Bot(token="1234567890:AAFtesttoken_ci")
    calls = []

    async def telegram(bot, method, **kwargs):
        calls.append(method)
        if isinstance(method, GetChatAdministrators):
            return []  # Only the configured test admin is authorized.
        if isinstance(method, GetChatMember):
            return SimpleNamespace(
                status="creator" if method.user_id in settings.moderator_ids or method.user_id == bot.id else "member",
                user=SimpleNamespace(is_bot=method.user_id == bot.id),
            )
        if isinstance(method, (SendChatAction, AnswerCallbackQuery)):
            return True
        if isinstance(method, GetChat):
            return SimpleNamespace(username="TestGroup")
        if isinstance(method, CopyMessage):
            return SimpleNamespace(message_id=100000 + len(calls))
        if isinstance(method, (DeleteMessage, BanChatMember, RestrictChatMember)):
            return True
        if isinstance(method, (SendMessage, EditMessageText)):
            chat = GROUP if method.chat_id == GROUP.id else Chat(id=method.chat_id, type="private")
            return Message(message_id=100000 + len(calls), date=START, chat=chat,
                           text=method.text, from_user=User(id=bot.id, is_bot=True, first_name="Bot"))
        pytest.fail(f"Unexpected Telegram method {type(method).__name__}")

    monkeypatch.setattr(bot.session, "make_request", telegram)

    def no_socket(*args, **kwargs):
        pytest.fail("Network access during moderation simulation")

    monkeypatch.setattr(socket.socket, "connect", no_socket)
    monkeypatch.setattr(socket.socket, "connect_ex", no_socket)
    try:
        yield dp, bot, clock, reached, calls
    finally:
        await dp.storage.close()
        await bot.session.close()
        group_registry.set_runtime_group_id(None)
        admin_filter.invalidate_admin_cache()
        ban_guard.invalidate_all()
        group_guard.invalidate_all()
        cooldown.reset()
        alerts.reset()


@pytest.fixture
def ai_calls(monkeypatch):
    """Count every paid entry point and the HTTP transport independently."""
    calls = {}
    for owner, name in (
        (ai_service, "generate_openrouter_completion"), (ai_service, "generate_completion"),
        (ai_service, "judge_equivalence"), (OpenRouterStructuredProvider, "generate_json"),
        (image_service, "generate"), (ai_budget, "reserve"), (ai_budget, "reserve_cost"),
        (aiohttp.ClientSession, "_request"),
    ):
        mock = AsyncMock(side_effect=AssertionError(f"Unexpected AI/HTTP call: {name}"))
        monkeypatch.setattr(owner, name, mock)
        calls[name] = mock
    return calls


async def background_tick(bot, clock, monkeypatch, tmp_path):
    clock.seconds += 3600
    # Stop each real loop at its first sleep. Fake only external work; scheduler
    # still queries the same database used by the dispatcher.
    async def stop(_seconds):
        raise asyncio.CancelledError

    for module in (schedule, backup, igdb_catalog, alerts):
        monkeypatch.setattr(module, "asyncio", SimpleNamespace(sleep=stop))
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path))
    fake_export = AsyncMock(return_value=tmp_path / "synthetic.json")
    monkeypatch.setattr(backup.state_export, "export_state", fake_export)
    monkeypatch.setattr(backup.chat_archive, "is_enabled", lambda: False)
    monkeypatch.setattr(igdb_catalog, "is_enabled", lambda: True)
    fake_catalog = AsyncMock(side_effect=igdb_catalog.IGDBCatalogError("synthetic outage"))
    monkeypatch.setattr(igdb_catalog.IGDBClient, "fetch_catalog", fake_catalog)
    for loop in (schedule.scheduler_loop(bot), backup.backup_loop(),
                 igdb_catalog.catalog_sync_loop(), alerts.alert_loop(bot)):
        with pytest.raises(asyncio.CancelledError):
            await loop
    fake_export.assert_awaited_once()
    fake_catalog.assert_awaited_once()


async def assert_no_discipline_or_ai_jobs(session):
    for model in (Warning, AdminAction, AIUsageLog, ModerationCase, ModerationReport):
        assert await session.scalar(select(func.count()).select_from(model)) == 0
    assert await session.scalar(select(func.count()).select_from(DbUser).where(DbUser.is_banned)) == 0
    assert await session.scalar(select(func.count()).select_from(schedule_service.ScheduledTask)) == 0


@pytest.mark.parametrize("capture,assisted", [(False, False), (True, False), (False, True)])
async def test_2400_ordinary_updates_and_background_jobs(
    capture, assisted, dispatcher, ai_calls, session, engine, monkeypatch, tmp_path,
):
    dp, bot, clock, reached, telegram_calls = dispatcher
    monkeypatch.setattr(settings, "alduino_capture_group_context", capture)
    from services import moderation_evidence
    moderation_evidence.messages.clear()
    if assisted:
        monkeypatch.setattr(settings, "moderation_pilot", "assisted")
        monkeypatch.setattr(settings, "external_moderation", False)
        monkeypatch.setattr(settings, "moderator_ids", [ADMIN.id])
        monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
        monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    queries = []
    def observe_query(conn, cursor, statement, params, context, many):
        if "moderation_cases" in statement or "moderation_reports" in statement:
            queries.append(statement)
    event.listen(engine.sync_engine, "before_cursor_execute", observe_query)
    try:
        for index in range(1, 2401):
            clock.seconds = (index - 1) * 3600 / 2399
            await dp.feed_update(bot, ordinary(index, clock.seconds))
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", observe_query)
    assert not queries
    assert reached == list(range(1, 2401))
    if assisted:
        assert len(moderation_evidence.messages) == 2400
        assert all(isinstance(value[0], int) and isinstance(value[1], datetime)
                   for value in moderation_evidence.messages.values())
    else:
        assert not moderation_evidence.messages
    assert await session.scalar(select(func.count()).select_from(DbUser)) == 40
    assert await session.scalar(select(func.count()).select_from(AlduinoGroupMessage)) == (2400 if capture else 0)
    assert all(isinstance(method, GetChatAdministrators) for method in telegram_calls)
    await background_tick(bot, clock, monkeypatch, tmp_path)
    await assert_no_discipline_or_ai_jobs(session)
    assert all(mock.call_count == 0 for mock in ai_calls.values())

    gateway = ai_calls["generate_openrouter_completion"]
    gateway.side_effect = None
    gateway.return_value = "risposta sintetica"
    command = ordinary(2401, clock.seconds).message.model_copy(update={
        "text": "/alduino prova", "caption": None, "photo": None, "reply_to_message": None,
    })
    await dp.feed_update(bot, Update(update_id=2401, message=command))
    gateway.assert_awaited_once()
    assert gateway.await_args.kwargs["feature"] == "alduino_chat"
    assert "risposta sintetica" in [m.text for m in telegram_calls if isinstance(m, SendMessage)]
    assert all(mock.call_count == 0 for name, mock in ai_calls.items() if name != "generate_openrouter_completion")
    await assert_no_discipline_or_ai_jobs(session)


async def test_flood_duplicates_and_unavailable_provider(dispatcher, ai_calls, session, monkeypatch):
    dp, bot, clock, reached, telegram_calls = dispatcher
    monkeypatch.setattr(settings, "alduino_capture_group_context", True)
    ai_calls["generate_openrouter_completion"].side_effect = ai_service.AIServiceError("synthetic outage")
    for index in range(1, 101):
        clock.seconds = (index - 1) * 5 / 99
        await dp.feed_update(bot, ordinary(index, clock.seconds, author=PEOPLE[0]))
    assert reached == list(range(1, rate_limit.MAX_CALLS + 1))
    # Replay an ordinary update outside the rate-limit window; the transcript is
    # idempotent on Telegram message ID and no disciplinary work is queued.
    clock.seconds += 20
    duplicate = ordinary(1, 0, author=PEOPLE[0])
    await dp.feed_update(bot, duplicate)
    await dp.feed_update(bot, duplicate)
    assert reached[-2:] == [1, 1]
    assert await session.scalar(select(func.count()).select_from(AlduinoGroupMessage)) == rate_limit.MAX_CALLS
    assert all(isinstance(method, GetChatAdministrators) for method in telegram_calls)
    await assert_no_discipline_or_ai_jobs(session)
    assert all(mock.call_count == 0 for mock in ai_calls.values())


async def test_admin_and_non_admin_old_command_and_callback(dispatcher, ai_calls, session, monkeypatch):
    dp, bot, clock, reached, telegram_calls = dispatcher
    monkeypatch.setattr(settings, "alduino_capture_group_context", False)
    for index, user in enumerate((ADMIN, PEOPLE[0]), 1):
        private = Chat(id=user.id, type="private")
        command = ordinary(index, clock.seconds, author=user, chat=private).message.model_copy(update={
            "text": f"/ban {PEOPLE[1].id}", "caption": None, "photo": None, "reply_to_message": None,
        })
        await dp.feed_update(bot, Update(update_id=index, message=command))
        data = AdminCb(action="do", key="warn", item_id=PEOPLE[1].id).pack()
        await dp.feed_update(bot, Update(update_id=index + 10, callback_query=CallbackQuery(
            id=f"old-{index}", from_user=user, chat_instance="synthetic", data=data, message=command,
        )))
        state = dp.fsm.get_context(bot=bot, chat_id=user.id, user_id=user.id)
        await state.set_state(admin_dashboard.AdminPanelStates.waiting_reason)
        await state.update_data(target_tg_id=PEOPLE[1].id, action="warn")
        await dp.feed_update(bot, ordinary(index + 20, clock.seconds, author=user, chat=private))
        if user == ADMIN:
            assert await state.get_state() is None
    assert len(reached) == 6
    assert len([m for m in telegram_calls if isinstance(m, AnswerCallbackQuery)]) == 2
    assert all(isinstance(m, (GetChatMember, GetChatAdministrators, SendMessage, AnswerCallbackQuery)) for m in telegram_calls)
    await assert_no_discipline_or_ai_jobs(session)
    assert all(mock.call_count == 0 for mock in ai_calls.values())


async def test_private_reports_claim_actions_and_outcome(dispatcher, ai_calls, session, monkeypatch):
    from handlers.callbacks import ModCaseCb, ReportCb
    from services import moderation_evidence

    dp, bot, clock, reached, calls = dispatcher
    staff, backup_staff, member = ADMIN, User(id=98, is_bot=False, first_name="Backup"), PEOPLE[0]
    monkeypatch.setattr(settings, "admin_ids", [staff.id, backup_staff.id, 555])
    monkeypatch.setattr(settings, "moderator_ids", [staff.id, backup_staff.id])
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(settings, "alduino_capture_group_context", False)
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    moderation_evidence.messages.clear()
    await dp.feed_update(bot, ordinary(42, 0, author=PEOPLE[1]))

    async def dm(user, text, reply=None):
        clock.seconds += 11
        msg = Message(message_id=len(calls) + 1000, date=START, chat=Chat(id=user.id, type="private"),
                      from_user=user, text=text, reply_to_message=reply)
        await dp.feed_update(bot, Update(update_id=len(calls) + 2000, message=msg))

    def last(user, cls=SendMessage):
        return next(method for method in reversed(calls) if isinstance(method, cls)
                    and method.chat_id == user.id)

    async def click(user, payload, msg_id=888):
        clock.seconds += 11
        message = Message(message_id=msg_id, date=START, chat=Chat(id=user.id, type="private"),
                          from_user=User(id=bot.id, is_bot=True, first_name="Bot"), text="menu")
        query = CallbackQuery(id=str(len(calls)), from_user=user, chat_instance="private",
                              data=payload, message=message)
        await dp.feed_update(bot, Update(update_id=len(calls) + 3000, callback_query=query))

    def payload(user, label, cls=EditMessageText):
        return next(b.callback_data for row in last(user, cls).reply_markup.inline_keyboard
                    for b in row if b.text == label)

    await dm(member, "/start segnala")
    assert "Segnalazioni riservate" in last(member).text
    await click(member, payload(member, "Segnala un messaggio", SendMessage))
    prompt_call = last(member)
    prompt_id = 100000 + calls.index(prompt_call) + 1
    reply = Message(message_id=prompt_id, date=START, chat=Chat(id=member.id, type="private"),
                    from_user=User(id=bot.id, is_bot=True, first_name="Bot"), text=prompt_call.text)
    await dm(member, "https://t.me/c/123456/42", reply)
    case = await session.scalar(select(ModerationCase))
    assert case.author_id == PEOPLE[1].id
    assert case.notified_id == staff.id
    assert all("https://t.me/c" not in method.text for method in calls
               if isinstance(method, SendMessage) and method.chat_id == staff.id)
    claim_payload = payload(staff, "Prendi in carico", SendMessage)
    await click(staff, claim_payload)
    assert "In carico a te" in last(staff, EditMessageText).text
    await click(backup_staff, claim_payload)
    assert "collega" in last(backup_staff, EditMessageText).text
    await click(staff, payload(staff, "Ho verificato l’originale"))
    await click(staff, payload(staff, "Warn"))
    confirmation = payload(staff, "Conferma Warn")
    await click(staff, confirmation)
    await click(staff, confirmation)
    assert await session.scalar(select(func.count()).select_from(Warning)) == 1
    assert await session.scalar(select(func.count()).select_from(AdminAction).where(AdminAction.action_type == "warn")) == 1
    assert not any(isinstance(c, (BanChatMember, RestrictChatMember)) for c in calls)
    await click(staff, payload(staff, "Rispondi"))
    await click(staff, payload(staff, "Presa in carico"))
    await click(staff, payload(staff, "Invia"))
    await click(staff, payload(staff, "Rispondi"))
    await click(staff, payload(staff, "Esito"))
    gateway = ai_calls["generate_openrouter_completion"]
    gateway.side_effect = None
    gateway.return_value = "Grazie per la pazienza."
    await click(staff, payload(staff, "Riformula con IA"))
    gateway.assert_awaited_once()
    assert gateway.await_args.kwargs["allow_fallbacks"] is False
    await click(staff, payload(staff, "Indietro"))
    await click(staff, payload(staff, "Chiudi"))
    await click(staff, payload(staff, "Confermato"))
    await session.refresh(case)
    assert case.status == "closed"
    await click(member, ReportCb(action="mine").pack())
    assert "Le tue segnalazioni" in last(member).text
    await click(User(id=555, is_bot=False, first_name="Excluded"),
                ModCaseCb(action="view", ref=case.ref, version=case.version).pack())
    assert not any(isinstance(c, (SendMessage, EditMessageText)) and c.chat_id == 555 for c in calls)
