"""Private case storage. Callers own commits; no Telegram or AI calls here."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import ModerationCase as Case, ModerationReport as Report, User
from services import schedule_service


def utcnow() -> datetime:
    return schedule_service.utcnow()


RETENTION = timedelta(days=7)
OPEN_RETENTION = timedelta(days=30)
URGENT_REMINDER = timedelta(minutes=5)


def reference() -> str:
    return secrets.token_hex(8)


async def get_case(session: AsyncSession, group: int, case_id: int) -> Case | None:
    return await session.scalar(select(Case).where(Case.group_id == group, Case.id == case_id))


def retained():
    now = utcnow()
    return or_(Case.closed_at > now - RETENTION,
               Case.closed_at.is_(None) & (Case.created_at > now - OPEN_RETENTION))


def visible_cases(group: int, actor: int):
    # Pending Telegram operations still need reconciliation after reports expire.
    return select(Case).where(
        Case.group_id == group, retained() | Case.pending_action.is_not(None),
        or_(Case.author_id.is_(None), Case.author_id != actor),
        ~exists().where(Report.case_id == Case.id, Report.reporter_id == actor),
    )


async def inbox(session: AsyncSession, group: int, actor: int, tab: str = "open", page: int = 0):
    condition = {
        "open": Case.status == "open",
        "mine": (Case.status == "claimed") & (Case.assignee == actor),
        "team": (Case.status == "claimed") & (Case.assignee != actor),
        "closed": Case.status == "closed",
    }[tab]
    order = (Case.closed_at.desc(),) if tab == "closed" else (Case.urgent.desc(), Case.created_at)
    query = visible_cases(group, actor).where(condition).order_by(*order, Case.id)
    return list(await session.scalars(query.offset(page * 5).limit(6)))


async def reports(session: AsyncSession, case: Case) -> list[Report]:
    return list(await session.scalars(select(Report).where(
        Report.case_id == case.id, Report.reporter_id.is_not(None)
    ).order_by(Report.id)))


async def own_report(session: AsyncSession, group: int, reporter: int, ref: str) -> Report | None:
    return await session.scalar(select(Report).join(Case).where(
        Case.group_id == group, Report.reporter_id == reporter, Report.ref == ref,
        retained()
    ))


async def conflicts(session: AsyncSession, case: Case, actor: int) -> bool:
    return case.author_id == actor or bool(await session.scalar(select(exists().where(
        Report.case_id == case.id, Report.reporter_id == actor
    ))))


async def change(session: AsyncSession, case: Case, **values: Any) -> bool:
    result = await session.execute(update(Case).where(
        Case.id == case.id, Case.group_id == case.group_id,
        Case.status == case.status, Case.version == case.version,
        Case.assignee == case.assignee,
    ).values(version=Case.version + 1, **values).execution_options(synchronize_session=False))
    await session.refresh(case)
    return result.rowcount == 1


async def claim(session: AsyncSession, case: Case, actor: int) -> bool:
    if case.status != "open" or await conflicts(session, case, actor):
        return False
    return await change(session, case, status="claimed", assignee=actor, claimed_at=utcnow())


async def transition(session: AsyncSession, case: Case, actor: int, **values: Any) -> bool:
    if case.status != "claimed" or case.assignee != actor or case.pending_action:
        return False
    if await conflicts(session, case, actor):
        return False
    return await change(session, case, **values)


async def _linked_case(session: AsyncSession, group: int, message_id: int) -> Case | None:
    return await session.scalar(select(Case).where(
        Case.group_id == group, Case.dedupe_key == message_id
    ).with_for_update().execution_options(populate_existing=True))


async def submit(
    session: AsyncSession, group: int, reporter: int, submission: str, *,
    kind: str = "episode", message_id: int | None = None,
    author_id: int | None = None, urgent: bool = False,
    private_message_id: int | None = None, recent_join: bool = False,
    episode_at: datetime | None = None,
) -> Report | None:
    now = utcnow()
    if kind == "appeal":
        author_id, recent_join, episode_at = None, False, None
    # Lock the existing reporter row and start a real transaction in SQLite
    # before SAVEPOINT (legacy SQLite SELECT alone does not start one).
    await session.execute(update(User).where(User.tg_id == reporter).values(tg_id=User.tg_id))
    key = hashlib.sha256(f"{group}:{reporter}:{submission}".encode()).hexdigest()
    existing = await session.scalar(select(Report).where(Report.submission == key))
    if existing is not None:
        return existing if existing.reporter_id == reporter else None
    case = None
    if kind == "episode" and message_id is not None:
        case = await _linked_case(session, group, message_id)
    if urgent and case is None:
        case = await session.scalar(select(Case).join(Report).where(
            Case.group_id == group, Case.urgent.is_(True), Case.status != "closed",
            Report.reporter_id == reporter,
        ).order_by(Case.id).limit(1).with_for_update())
    if case is None and not urgent:
        count = await session.scalar(select(func.count()).select_from(Report).join(Case).where(
            Case.group_id == group, Report.reporter_id == reporter,
            Report.created_at >= now - timedelta(minutes=10), Case.urgent.is_(False)
        ))
        if count is not None and count >= 3:
            return None
    creating = case is None
    try:
        async with session.begin_nested():
            if case is None:
                case = Case(
                    ref=reference(), group_id=group, kind=kind,
                    dedupe_key=message_id if kind == "episode" else None,
                    message_id=message_id, author_id=author_id,
                    recent_join=recent_join, episode_at=episode_at, urgent=urgent, urgent_at=now if urgent else None,
                    created_at=now, notify_at=now,
                )
                session.add(case)
                await session.flush()
            values: dict[str, Any] = {}
            if urgent and not case.urgent:
                values.update(urgent=True, urgent_at=now, notify_at=now,
                              notified_id=None, notify_attempts=0, reminded=False)
            if not creating:
                previous = await session.scalar(select(Report).where(
                    Report.case_id == case.id, Report.reporter_id == reporter
                ))
                if previous is not None:
                    if values:
                        await change(session, case, **values)
                    return previous
            row = Report(ref=reference(), case_id=case.id, reporter_id=reporter,
                         submission=key, created_at=now, private_message_id=private_message_id)
            session.add(row)
            await session.flush()
            if creating:
                return row
            if case.status == "closed":
                await reset_outcomes(session, case)
                values.update(outcome=None, closed_at=None)
            if case.status == "closed" or case.assignee == reporter:
                values.update(status="open", assignee=None)
            if values or case.notified_id == reporter:
                values.update(notified_id=None, notify_at=now, notify_attempts=0)
            if not await change(session, case, **values):
                raise RuntimeError("Concurrent report update")
            return row
    except IntegrityError:
        # Only recover a collision on one of the expected unique keys.
        existing = await session.scalar(select(Report).where(Report.submission == key))
        if existing is not None:
            return existing if existing.reporter_id == reporter else None
        if message_id is not None and kind == "episode" and creating:
            winner = await _linked_case(session, group, message_id)
            if winner is not None:
                return await submit(session, group, reporter, submission, kind=kind,
                                    message_id=message_id, author_id=author_id,
                                    urgent=urgent, private_message_id=private_message_id,
                                    recent_join=recent_join, episode_at=episode_at)
        raise


async def cleanup(session: AsyncSession, now: datetime) -> None:
    await session.execute(update(Case).where(
        Case.status == "open", Case.created_at <= now - RETENTION,
        Case.created_at > now - OPEN_RETENTION, Case.stale_reminded.is_(False),
    ).values(stale_reminded=True, notify_at=now, notified_id=None,
             notify_attempts=0, version=Case.version + 1))
    expired = select(Case.id).where(Case.status == "closed", Case.closed_at <= now - RETENTION)
    await session.execute(delete(Report).where(Report.case_id.in_(expired)))
    await session.execute(delete(Case).where(Case.id.in_(expired)))
    old = select(Case.id).where(Case.status != "closed", Case.created_at <= now - OPEN_RETENTION)
    await session.execute(delete(Report).where(Report.case_id.in_(old)))
    await session.execute(update(Case).where(
        Case.id.in_(old), Case.pending_action.is_(None),
        or_(Case.message_id.is_not(None), Case.author_id.is_not(None), Case.assignee.is_not(None),
            Case.notified_id.is_not(None), Case.notify_at.is_not(None), Case.warning_id.is_not(None)),
    ).values(
        message_id=None, dedupe_key=None, author_id=None, assignee=None,
        notified_id=None, notify_at=None, status="open", recent_join=False, warning_id=None, episode_at=None,
        version=Case.version + 1,
    ))


async def withdraw(session: AsyncSession, report: Report) -> None:
    case = await session.get(Case, report.case_id)
    if case is not None:
        await session.execute(update(Case).where(Case.id == case.id).values(version=Case.version))
        await session.refresh(case)
    report.reporter_id = None
    report.private_message_id = None
    report.about_me = False
    report.affected_confirmed = False
    report.copied_message_id = None
    report.copied_to = None
    await session.flush()
    if case is not None:
        if not await reports(session, case) and case.status != "closed" and not case.pending_action:
            await change(session, case, status="closed", closed_at=utcnow(),
                         outcome="confirmed" if case.discipline or case.removed else "insufficient", notify_at=None)
        else:
            await change(session, case)


async def add_details(
    session: AsyncSession, case: Case, report: Report, private_id: int | None,
    message_id: int | None, author_id: int | None = None,
    recent_join: bool = False, episode_at: datetime | None = None,
) -> None:
    await session.execute(update(Case).where(Case.id == case.id).values(version=Case.version))
    await session.refresh(case)
    if case.kind == "appeal" and message_id and case.message_id is None:
        await change(session, case, message_id=message_id)
    if message_id and case.kind == "episode" and case.message_id is None:
        other = await _linked_case(session, case.group_id, message_id)
        if other is None:
            try:
                async with session.begin_nested():
                    await change(session, case, message_id=message_id, dedupe_key=message_id,
                                 author_id=author_id, recent_join=recent_join, episode_at=episode_at)
            except IntegrityError:
                await session.refresh(case)
                other = await _linked_case(session, case.group_id, message_id)
                if other is None:
                    raise
        if other is not None and other.id != case.id:
            # Merge only an untouched, single-reporter case. Preserve the receipt.
            prior = await session.scalar(select(Report).where(
                Report.case_id == other.id, Report.reporter_id == report.reporter_id
            ))
            if (prior is None and case.status == "open" and not case.pending_action
                    and not case.discipline and not case.removed and len(await reports(session, case)) == 1
                    and other.status == "open" and not other.pending_action
                    and not other.discipline and not other.removed):
                report.case_id = other.id
                await session.flush()
                values: dict[str, Any] = {}
                if case.urgent and not other.urgent:
                    values.update(urgent=True, urgent_at=case.urgent_at,
                                  notify_at=case.notify_at, notify_attempts=case.notify_attempts,
                                  notified_id=case.notified_id, reminded=case.reminded)
                await change(session, other, **values)
                await session.delete(case)
                case = other
            else:
                await change(session, case, duplicate=True)
    if private_id:
        report.private_message_id = private_id
        await change(session, case)
    if case.status == "closed":
        await reopen(session, case)
    if case.assignee == case.author_id and case.assignee is not None:
        await change(session, case, status="open", assignee=None, notify_at=utcnow(),
                     notify_attempts=0, notified_id=None)
    elif case.author_id is not None and case.notified_id == case.author_id:
        await change(session, case, notified_id=None, notify_at=utcnow(), notify_attempts=0)
    await session.flush()


def confirmed_episodes(group: int, window: timedelta):
    return (
        Case.group_id == group, Case.kind == "episode",
        Case.status == "closed", Case.outcome == "confirmed", Case.duplicate.is_(False),
        func.coalesce(Case.episode_at, Case.closed_at) >= utcnow() - window,
        (Case.warning_revoked.is_(False) | Case.removed.is_(True)),
    )


async def signals(session: AsyncSession, case: Case) -> tuple[int, int]:
    confirmed = confirmed_episodes(case.group_id, RETENTION)
    same_author = 0
    if case.author_id:
        same_author = int(await session.scalar(select(func.count()).select_from(Case).where(
            *confirmed, Case.author_id == case.author_id, Case.id != case.id
        )) or 0)
    affected = select(Report.reporter_id).where(
        Report.case_id == case.id, Report.affected_confirmed.is_(True), Report.about_me.is_(True),
        Report.reporter_id.is_not(None),
    )
    same_person = int(await session.scalar(select(func.count(func.distinct(Case.id))).join(
        Report, Report.case_id == Case.id
    ).where(*confirmed, Case.id != case.id, Report.affected_confirmed.is_(True), Report.about_me.is_(True),
            Report.reporter_id.in_(affected))) or 0)
    return same_author, same_person


async def ingress_signal(session: AsyncSession, group: int) -> bool:
    recent_accounts = await session.scalar(select(func.count(func.distinct(Case.author_id))).where(
        *confirmed_episodes(group, timedelta(minutes=15)), Case.recent_join.is_(True),
    ))
    return (recent_accounts or 0) >= 2


async def filter_reviews(session: AsyncSession, group: int) -> int:
    return int(await session.scalar(select(func.count()).select_from(Case).where(
        Case.group_id == group, Case.kind == "appeal", Case.status == "closed",
        Case.outcome == "filter", Case.closed_at >= utcnow() - RETENTION
    )) or 0)


async def release_actor(session: AsyncSession, group: int, actor: int) -> None:
    await session.execute(update(Case).where(
        Case.group_id == group, Case.status == "claimed", Case.assignee == actor
    ).values(status="open", assignee=None, notify_at=utcnow(),
             notified_id=None, notify_attempts=0, version=Case.version + 1))


async def reserve_delivery(session: AsyncSession, report: Report, kind: str) -> bool:
    """Persist a recipient-specific attempt before external delivery."""
    criteria = [Report.id == report.id, Report.reporter_id == report.reporter_id]
    values: dict[str, Any]
    if kind == "outcome":
        criteria.extend((Report.outcome_sent.is_(False), Report.outcome_pending.is_(False)))
        values = {"outcome_pending": True}
    else:
        criteria.extend((Report.reply_pending.is_(False), Report.only_outcome.is_(False),
                         or_(Report.last_reply.is_(None), Report.last_reply != kind,
                             Report.reply_sent.is_(False))))
        values = {"reply_pending": True, "last_reply": kind, "reply_sent": False}
    result = await session.execute(update(Report).where(*criteria).values(**values)
                                   .execution_options(synchronize_session=False))
    await session.refresh(report)
    return result.rowcount == 1


async def reopen(session: AsyncSession, case: Case) -> bool:
    if case.status != "closed" or not case.closed_at or utcnow() - case.closed_at >= RETENTION:
        return False
    if not await change(session, case, status="open", assignee=None, closed_at=None,
                        outcome=None, notify_at=utcnow(), notified_id=None, notify_attempts=0):
        return False
    await reset_outcomes(session, case)
    return True


async def reset_outcomes(session: AsyncSession, case: Case) -> None:
    await session.execute(update(Report).where(Report.case_id == case.id)
                          .values(outcome_sent=False, outcome_pending=False))
