from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from services import moderation_cases as mod


@pytest.mark.asyncio
async def test_confirmed_episodes_only(session):
    for reporter, author, message in [(10, 20, 1), (10, 21, 2), (10, 20, 3)]:
        row = await mod.submit(session, -10012345, reporter, str(message), message_id=message,
                               author_id=author, recent_join=True)
        case = await mod.get_case(session, -10012345, row.case_id)
        row.about_me = row.affected_confirmed = True
        if message != 3:
            assert await mod.claim(session, case, 99)
            assert await mod.transition(session, case, 99, status="closed", outcome="confirmed",
                                        closed_at=mod.utcnow())
        await session.commit()
    assert await mod.signals(session, case) == (1, 2)
    assert await mod.ingress_signal(session, case.group_id)
    first = await mod.get_case(session, case.group_id, 1)
    await mod.change(session, first, duplicate=True)
    assert await mod.signals(session, case) == (0, 1)
    assert not await mod.ingress_signal(session, case.group_id)
    await mod.withdraw(session, row)
    assert await mod.signals(session, case) == (0, 0)


async def test_ingress_requires_two_distinct_recent_accounts(session, monkeypatch):
    now = datetime(2026, 12, 20, 12)
    monkeypatch.setattr(mod, "utcnow", lambda: now)
    group = -10012345

    async def confirm(message, author, *, recent=True, age=0, chat=group):
        row = await mod.submit(session, chat, 100 + message, str(message), message_id=message,
                               author_id=author, recent_join=recent, episode_at=now - timedelta(minutes=age))
        case = await mod.get_case(session, chat, row.case_id)
        assert await mod.claim(session, case, 99)
        assert await mod.transition(session, case, 99, status="closed", outcome="confirmed", closed_at=now)
        return case

    first = await confirm(1, 20)
    await confirm(2, 20)
    await confirm(3, 21, recent=False)
    await confirm(4, 22, age=16)
    await confirm(5, 23, chat=-10012346)
    assert not await mod.ingress_signal(session, group)
    second = await confirm(6, 24, age=14)
    assert await mod.ingress_signal(session, group)
    assert await mod.signals(session, first) == (1, 0)
    assert await mod.reopen(session, second)
    assert not await mod.ingress_signal(session, group)
    replacement = await confirm(7, 25, age=14)
    assert await mod.ingress_signal(session, group)
    await mod.change(session, replacement, warning_revoked=True)
    assert not await mod.ingress_signal(session, group)
    await mod.change(session, replacement, removed=True)
    assert await mod.ingress_signal(session, group)
    now += timedelta(minutes=2)
    assert not await mod.ingress_signal(session, group)
    now += timedelta(days=7)
    assert await mod.signals(session, first) == (0, 0)
