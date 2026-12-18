from __future__ import annotations

from datetime import timedelta
import gzip

import pytest

from services import schedule_service


@pytest.mark.asyncio
async def test_dedup_claim_and_retention(session, tmp_path):
    from services import moderation_cases as mod
    from services.backup.state_export import export_state, import_state, StateExportError

    one = await mod.submit(session, -100123, 10, "a", message_id=42)
    await session.commit()
    replay = await mod.submit(session, -100123, 10, "a", message_id=42)
    two = await mod.submit(session, -100123, 20, "b", message_id=42)
    await session.commit()
    assert one.ref == replay.ref
    assert one.case_id == two.case_id
    case = await mod.get_case(session, -100123, one.case_id)
    assert not await mod.claim(session, case, 10)
    assert await mod.claim(session, case, 30)
    await session.commit()
    assert case.assignee == 30
    assert not await mod.claim(session, case, 40)
    path = await export_state(session, tmp_path)
    assert "moderation_" not in gzip.open(path, "rt").read()
    with pytest.raises(StateExportError, match="moderazione"):
        await import_state(session, path, mode="replace")
    assert await mod.transition(session, case, 30, status="closed",
                                closed_at=schedule_service.utcnow(), outcome="confirmed")
    await session.commit()
    await mod.cleanup(session, schedule_service.utcnow() + timedelta(days=8))
    await session.commit()
    assert await mod.get_case(session, -100123, one.case_id) is None


async def test_urgent_merge_and_withdraw(session):
    from services import moderation_cases as mod
    one = await mod.submit(session, -100123, 10, "one", message_id=42)
    urgent = await mod.submit(session, -100123, 20, "two", urgent=True)
    case = await mod.get_case(session, -100123, urgent.case_id)
    await session.commit()
    old_ref = urgent.ref
    await mod.add_details(session, case, urgent, None, 42)
    await session.commit()
    assert urgent.case_id == one.case_id and urgent.ref == old_ref
    case = await mod.get_case(session, -100123, one.case_id)
    assert case.urgent
    await mod.withdraw(session, one)
    assert case.status == "open"
    assert not await mod.conflicts(session, case, 10)
    assert await mod.conflicts(session, case, 20)
    await mod.withdraw(session, urgent)
    assert case.status == "closed"
    await session.commit()


async def test_rate_limit_and_appeal(session):
    from services import moderation_cases as mod
    for i in range(3):
        assert await mod.submit(session, -100123, 10, str(i), message_id=i + 1)
    assert await mod.submit(session, -100123, 10, "too_many") is None
    urgent = await mod.submit(session, -100123, 10, "urgent", urgent=True)
    assert urgent
    repeated = await mod.submit(session, -100123, 10, "urgent2", urgent=True)
    assert repeated.ref == urgent.ref
    appeal = await mod.submit(session, -100123, 11, "appeal", kind="appeal", message_id=1)
    assert appeal.case_id != urgent.case_id
    case = await mod.get_case(session, -100123, appeal.case_id)
    assert await mod.claim(session, case, 30)
    await mod.transition(session, case, 30, status="closed", outcome="filter", closed_at=mod.utcnow())
    await mod.add_details(session, case, appeal, 42, None)
    await session.commit()
    assert case.status == "open" and appeal.private_message_id == 42


async def test_old_open_anonymized_and_duplicate_ambiguous(session):
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "one", message_id=42, author_id=22)
    urgent = await mod.submit(session, -100123, 10, "two", urgent=True)
    case = await mod.get_case(session, -100123, urgent.case_id)
    await mod.claim(session, case, 30)
    await mod.add_details(session, case, urgent, None, 42)
    assert case.duplicate and urgent.case_id != row.case_id
    await session.commit()
    await mod.cleanup(session, mod.utcnow() + timedelta(days=8))
    await session.commit()
    await mod.cleanup(session, mod.utcnow() + timedelta(days=31))
    await session.commit()
    original = await mod.get_case(session, -100123, row.case_id)
    await session.refresh(original)
    assert original.author_id is None and original.message_id is None
    assert not await mod.reports(session, original)


async def test_conflict_after_new_report_and_closed_new_information(session):
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "one", message_id=42)
    case = await mod.get_case(session, -100123, row.case_id)
    assert await mod.claim(session, case, 30)
    second = await mod.submit(session, -100123, 30, "two", message_id=42)
    assert second.case_id == case.id and case.assignee is None
    assert not await mod.claim(session, case, 30)
    assert await mod.claim(session, case, 31)
    await mod.transition(session, case, 31, status="closed", outcome="confirmed", closed_at=mod.utcnow())
    third = await mod.submit(session, -100123, 32, "three", message_id=42)
    assert third.case_id == case.id and case.status == "open"
    await session.commit()


async def test_submit_does_not_commit(session):
    from sqlalchemy import func, select
    from database.models import ModerationCase, ModerationReport
    from services import moderation_cases as mod
    assert await mod.submit(session, -100123, 10, "one", message_id=42)
    await session.rollback()
    assert await session.scalar(select(func.count()).select_from(ModerationCase)) == 0
    assert await session.scalar(select(func.count()).select_from(ModerationReport)) == 0


async def test_unique_collision_recovery_and_unexpected_integrity_error(session, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from services import moderation_cases as mod
    one = await mod.submit(session, -100123, 10, "one", message_id=42)
    await session.commit()
    real_lookup = mod._linked_case
    missed = False
    async def missed_once(db, group, message):
        nonlocal missed
        if not missed:
            missed = True
            return None
        return await real_lookup(db, group, message)
    monkeypatch.setattr(mod, "_linked_case", missed_once)
    two = await mod.submit(session, -100123, 20, "two", message_id=42)
    assert two.case_id == one.case_id
    await session.commit()
    case = await mod.get_case(session, -100123, one.case_id)
    monkeypatch.setattr(mod, "reference", lambda: case.ref)
    with pytest.raises(IntegrityError):
        await mod.submit(session, -100123, 30, "unexpected")
    await session.rollback()


async def test_link_collision_on_urgent_details(session, monkeypatch):
    from services import moderation_cases as mod
    one = await mod.submit(session, -100123, 10, "one", message_id=42)
    two = await mod.submit(session, -100123, 20, "two", urgent=True)
    case = await mod.get_case(session, -100123, two.case_id)
    await session.commit()
    real_lookup = mod._linked_case
    missed = False
    async def missed_once(db, group, message):
        nonlocal missed
        if not missed:
            missed = True
            return None
        return await real_lookup(db, group, message)
    monkeypatch.setattr(mod, "_linked_case", missed_once)
    await mod.add_details(session, case, two, None, 42)
    await session.commit()
    assert two.case_id == one.case_id


async def test_late_author_conflict_and_requeue(session):
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "one")
    case = await mod.get_case(session, -100123, row.case_id)
    await mod.claim(session, case, 30)
    await mod.add_details(session, case, row, None, 42, author_id=30)
    assert case.status == "open" and not case.assignee
    assert not await mod.claim(session, case, 30)
    await mod.claim(session, case, 31)
    await mod.release_actor(session, case.group_id, 31)
    await session.refresh(case)
    assert case.status == "open" and case.assignee is None


async def test_promote_to_urgent_and_stale_assignment(session):
    from sqlalchemy import update
    from database.models import ModerationCase
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "one", message_id=42)
    case = await mod.get_case(session, -100123, row.case_id)
    same = await mod.submit(session, -100123, 10, "another", message_id=42, urgent=True)
    assert same.ref == row.ref and case.urgent
    other = await mod.submit(session, -100123, 20, "two", message_id=43)
    second = await mod.get_case(session, -100123, other.case_id)
    await mod.submit(session, -100123, 21, "three", message_id=43, urgent=True)
    assert second.urgent
    await session.execute(update(ModerationCase).where(ModerationCase.id == case.id)
                          .values(version=ModerationCase.version + 1)
                          .execution_options(synchronize_session=False))
    assert not await mod.claim(session, case, 30)
    assert await mod.claim(session, case, 30)
    assert not await mod.reopen(session, case)
    # A formerly assigned actor has since become a conflict.
    await mod.change(session, case, author_id=30)
    assert not await mod.transition(session, case, 30, status="closed")
    await session.commit()


async def test_appeal_and_late_notification_conflict(session):
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "appeal", kind="appeal")
    case = await mod.get_case(session, -100123, row.case_id)
    await mod.add_details(session, case, row, None, 42, author_id=22)
    assert case.kind == "appeal" and case.message_id == 42 and case.author_id is None
    other = await mod.submit(session, -100123, 11, "other")
    case = await mod.get_case(session, -100123, other.case_id)
    await mod.change(session, case, notified_id=30, notify_at=None)
    await mod.add_details(session, case, other, None, 43, author_id=30)
    assert case.notified_id is None and case.notify_at is not None


async def test_notified_staff_later_reports_same_original(session):
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "one", message_id=42)
    case = await mod.get_case(session, -100123, row.case_id)
    await mod.change(session, case, notified_id=30, notify_at=None)
    await mod.submit(session, -100123, 30, "two", message_id=42)
    assert case.notified_id is None and case.notify_at is not None


async def test_rollback_on_conditional_update_loss(session, monkeypatch):
    from unittest.mock import AsyncMock
    from services import moderation_cases as mod
    row = await mod.submit(session, -100123, 10, "one", message_id=42)
    case = await mod.get_case(session, -100123, row.case_id)
    await mod.claim(session, case, 30)
    await mod.transition(session, case, 30, status="closed", outcome="confirmed", closed_at=mod.utcnow())
    await session.commit()
    monkeypatch.setattr(mod, "change", AsyncMock(return_value=False))
    assert not await mod.reopen(session, case)
    with pytest.raises(RuntimeError, match="Concurrent report update"):
        await mod.submit(session, -100123, 20, "two", message_id=42)
    await session.rollback()


async def test_replay_collision_recovered(session, monkeypatch):
    from services import moderation_cases as mod
    original = await mod.submit(session, -100123, 10, "same")
    await session.commit()
    real_scalar = session.scalar
    missed = False
    async def scalar(stmt, *args, **kwargs):
        nonlocal missed
        if not missed and "moderation_reports.submission" in str(stmt):
            missed = True
            return None
        return await real_scalar(stmt, *args, **kwargs)
    monkeypatch.setattr(session, "scalar", scalar)
    replayed = await mod.submit(session, -100123, 10, "same")
    assert replayed.ref == original.ref
    await session.commit()
