from __future__ import annotations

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
