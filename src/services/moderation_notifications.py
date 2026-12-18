"""Bounded delivery through the existing scheduler. No message contents."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from config_data.config import settings
from database.models import ModerationCase as Case, ModerationReport as Report
from filters.admin_filter import moderation_staff
from services import group_registry, moderation_cases as mod, moderation_evidence, schedule_service

log = logging.getLogger(__name__)


async def delete_copy(bot: Bot, chat: int, message: int) -> None:
    try:
        await bot.delete_message(chat, message, request_timeout=5)
    except Exception:
        pass


async def notify(bot: Bot, session: AsyncSession, case: Case) -> bool:
    from keyboards.moderation_kb import case_button, keyboard

    now = schedule_service.utcnow()
    if case.notify_at is None or case.notify_at > now or case.status != "open":
        await session.commit()
        return case.notified_id is not None
    group, ref, number, urgent = case.group_id, case.ref, case.id, case.urgent
    if group != group_registry.get_group_id() or not settings.moderation_configured:
        await session.commit()
        return False
    reminder = case.notified_id is not None
    prior = case.notified_id
    candidates = []
    for actor in settings.moderator_ids:
        if actor != prior and not await mod.conflicts(session, case, actor):
            candidates.append(actor)
    # Reserve one attempt. A crash may repeat delivery, never a case action.
    attempts = case.notify_attempts + 1
    if not await mod.change(session, case, notify_attempts=attempts,
                            notify_at=now + timedelta(seconds=30)):
        await session.commit()
        return case.notified_id is not None
    await session.commit()
    delivered = None
    retry = 30
    for actor in candidates[:2]:
        if not await moderation_staff(bot, actor):
            continue
        # The case may have changed during the role lookup.
        await session.refresh(case)
        eligible = (case.status == "open" and not await mod.conflicts(session, case, actor))
        version = case.version
        await session.commit()
        if not eligible or group != group_registry.get_group_id():
            continue
        try:
            await bot.send_message(
                actor, f"{'🔴 Urgente' if urgent else 'Segnalazione'} · #{number}",
                reply_markup=keyboard([case_button("Prendi in carico", "claim", ref, version + 1)],
                                      [case_button("Apri coda", "queue")]),
                protect_content=True, request_timeout=5,
            )
            delivered = actor
            break
        except TelegramRetryAfter as exc:
            retry = max(retry, exc.retry_after)
            break
        except Exception as exc:
            log.info("Moderation notice unavailable: %s", type(exc).__name__)
    await session.refresh(case)
    if case.status == "open":
        if delivered is not None and await mod.conflicts(session, case, delivered):
            delivered = None
        due = None
        if (delivered is not None and delivered == settings.moderator_ids[0]
                and urgent and not reminder and not case.reminded):
            due = max(now, (case.urgent_at or now) + mod.URGENT_REMINDER)
        elif delivered is None and attempts < 3 and not reminder:
            due = now + timedelta(seconds=retry)
        await mod.change(session, case, notify_at=due,
                         notified_id=delivered or prior, reminded=reminder or case.reminded)
    await session.commit()
    return delivered is not None or prior is not None


async def tick(bot: Bot, session: AsyncSession, *, cleanup_due: bool = True) -> None:
    now = schedule_service.utcnow()
    moderation_evidence.prune()
    if cleanup_due:
        copies = list(await session.scalars(select(Report).join(Case).where(
            Report.copied_message_id.is_not(None),
            or_(Case.status == "closed", Case.assignee.is_(None),
                Case.assignee != Report.copied_to, Case.created_at <= now - mod.OPEN_RETENTION)
        ).limit(5)))
        targets = [(r.copied_to, r.copied_message_id) for r in copies
                   if r.copied_to is not None and r.copied_message_id is not None]
        for report in copies:
            report.copied_to = report.copied_message_id = None
        await session.commit()
        try:
            async with asyncio.timeout(8):
                for chat, msg in targets:
                    await delete_copy(bot, chat, msg)
        except TimeoutError:
            log.info("Moderation copy cleanup timed out")
        await mod.cleanup(session, now)
        await session.commit()
    if not settings.moderation_configured:
        return
    cases = list(await session.scalars(select(Case).where(
        Case.group_id == group_registry.get_group_id(), Case.status == "open",
        Case.notify_at <= now,
    ).order_by(Case.urgent.desc(), Case.notify_at).limit(2)))
    await session.commit()
    try:
        async with asyncio.timeout(8):
            for case in cases:
                await notify(bot, session, case)
    except TimeoutError:
        log.info("Moderation delivery tick timed out")
