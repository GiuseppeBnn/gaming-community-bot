"""Real, independent PostgreSQL transactions; no network to Telegram."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from config_data.config import settings
from database.models import AdminAction, ModerationCase, ModerationReport, Warning
from services import group_registry, moderation_actions, moderation_cases as mod, moderation_evidence as evidence

pytestmark = pytest.mark.pg
GROUP = -10012345


async def test_concurrent_submission_claim_and_close(pg_sessions):
    ready = asyncio.Barrier(2)

    async def report(actor):
        async with pg_sessions() as session:
            await ready.wait()
            row = await mod.submit(session, GROUP, actor, "same", message_id=42)
            await session.commit()
            return row.case_id

    first, second = await asyncio.gather(report(10), report(11))
    assert first == second
    async with pg_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ModerationCase)) == 1
        assert await session.scalar(select(func.count()).select_from(ModerationReport)) == 2

    ready = asyncio.Barrier(2)

    async def claim(actor):
        async with pg_sessions() as session:
            case = await mod.get_case(session, GROUP, first)
            await ready.wait()
            result = await mod.claim(session, case, actor)
            await session.commit()
            return result

    assert sorted(await asyncio.gather(claim(30), claim(31))) == [False, True]

    ready = asyncio.Barrier(2)

    async def close():
        async with pg_sessions() as session:
            case = await mod.get_case(session, GROUP, first)
            await ready.wait()
            result = await mod.transition(session, case, case.assignee, status="closed",
                                          outcome="confirmed", closed_at=mod.utcnow())
            await session.commit()
            return result

    assert sorted(await asyncio.gather(close(), close())) == [False, True]


async def test_duplicate_unlinked_submission(pg_sessions):
    ready = asyncio.Barrier(2)

    async def submit():
        async with pg_sessions() as session:
            await ready.wait()
            result = await mod.submit(session, GROUP, 10, "same", urgent=True)
            await session.commit()
            return result.ref

    one, two = await asyncio.gather(submit(), submit())
    assert one == two
    async with pg_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ModerationCase)) == 1


async def test_concurrent_confirmation_and_release(pg_sessions, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "moderator_ids", [30, 31])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(settings, "admin_ids", [30, 31])
    monkeypatch.setattr(group_registry, "_effective", GROUP)
    monkeypatch.setitem(evidence.messages, (GROUP, 42), (20, mod.utcnow() + evidence.WINDOW, False))
    async with pg_sessions() as session:
        row = await mod.submit(session, GROUP, 10, "one", message_id=42, author_id=20)
        case = await mod.get_case(session, GROUP, row.case_id)
        await mod.claim(session, case, 30)
        case_id, version = case.id, case.version
        await session.commit()
    bot = AsyncMock()
    bot.id = 99
    bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
        status="creator" if actor in (30, 31, 99) else "member",
        user=SimpleNamespace(is_bot=False)
    )
    entered, finish = asyncio.Event(), asyncio.Event()

    async def ban(**kw):
        entered.set()
        await finish.wait()
        return True

    bot.ban_chat_member.side_effect = ban

    async def execute():
        async with pg_sessions() as session:
            case = await mod.get_case(session, GROUP, case_id)
            return await moderation_actions.execute(bot, session, case, 30, "ban", version, approver=31)

    task = asyncio.create_task(execute())
    await asyncio.wait_for(entered.wait(), 10)
    async with pg_sessions() as session:
        case = await mod.get_case(session, GROUP, case_id)
        assert not await mod.transition(session, case, 30, status="open", assignee=None)
        assert not await mod.transition(session, case, 30, status="closed")
        await session.commit()
    await execute()
    finish.set()
    await task
    bot.ban_chat_member.assert_awaited_once()
    async with pg_sessions() as session:
        assert await session.scalar(select(func.count()).select_from(AdminAction).where(AdminAction.action_type == "ban")) == 1
        assert await session.scalar(select(func.count()).select_from(Warning)) == 0


async def test_two_cases_compete_for_one_ban_slot(pg_sessions, monkeypatch):
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "moderator_ids", [30, 31])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(settings, "admin_ids", [30, 31])
    monkeypatch.setattr(group_registry, "_effective", GROUP)
    bot = AsyncMock()
    bot.id = 99
    bot.get_chat_member.side_effect = lambda group, actor, **kw: SimpleNamespace(
        status="creator" if actor in (30, 31, 99) else "member", user=SimpleNamespace(is_bot=False)
    )
    bot.ban_chat_member.return_value = True
    ready = asyncio.Barrier(2)

    async def confirm(owner, other, target):
        monkeypatch.setitem(evidence.messages, (GROUP, target), (target, mod.utcnow() + evidence.WINDOW, False))
        async with pg_sessions() as session:
            row = await mod.submit(session, GROUP, 10, str(target), message_id=target, author_id=target)
            case = await mod.get_case(session, GROUP, row.case_id)
            assert await mod.claim(session, case, owner)
            await session.commit()
            await ready.wait()
            return await moderation_actions.execute(bot, session, case, owner, "ban", case.version, approver=other)

    results = await asyncio.gather(confirm(30, 31, 50), confirm(31, 30, 51))
    assert sum("ban all’ora" in result for result in results) == 1
    assert "Intervento effettuato." in results
    bot.ban_chat_member.assert_awaited_once()
