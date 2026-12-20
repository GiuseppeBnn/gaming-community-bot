"""One explicitly confirmed action per case, with a durable uncertain state."""

from __future__ import annotations

from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from config_data.config import settings
from database.models import AdminAction, ModerationCase as Case, Warning
from filters.admin_filter import moderation_staff
from middlewares import ban_guard
from services import admin_service, group_registry, moderation_cases as mod, moderation_service, schedule_service
from services import moderation_evidence

ACTIONS = {"delete": "Elimina", "warn": "Warn", "mute": "Mute 1 ora", "ban": "Ban"}
PER_MINUTE, PER_HOUR, BANS_PER_HOUR = 3, 10, 1


def available(case: Case) -> list[str]:
    if (not settings.case_actions or not settings.moderation_configured
            or case.group_id != group_registry.get_group_id()
            or case.kind != "episode" or case.original_unavailable or not case.author_id or not case.message_id
            or case.status != "claimed" or case.pending_action or case.removed
            or case.author_id in settings.admin_ids or case.author_id in settings.moderator_ids
            or moderation_evidence.author(case.group_id, case.message_id)[0] != case.author_id):
        return []
    return ["delete"] + (["warn", "mute", "ban"] if not case.discipline else [])


def can_rectify(case: Case) -> bool:
    return bool(settings.case_actions and case.warning_id and not case.warning_revoked
                and case.author_id and case.message_id and not case.pending_action)


def has_right(member, right: str) -> bool:
    return member.status == "creator" or (
        member.status == "administrator" and bool(getattr(member, right, False))
    )


async def permitted(bot: Bot, actor: int, group: int, target: int, action: str) -> bool:
    right = "can_delete_messages" if action == "delete" else "can_restrict_members"
    if (action not in (*ACTIONS, "rectify") or not settings.case_actions or group != group_registry.get_group_id()
            or target in (actor, bot.id) or not await moderation_staff(bot, actor, right)):
        return False
    if action != "rectify" and (target in settings.admin_ids or target in settings.moderator_ids):
        return False
    try:
        robot = await bot.get_chat_member(group, bot.id, request_timeout=5)
        member = None if action == "rectify" else await bot.get_chat_member(group, target, request_timeout=5)
    except Exception:
        return False
    return (group == group_registry.get_group_id() and settings.case_actions
            and has_right(robot, right)
            and (member is None or (member.status == "member" and not member.user.is_bot)))


async def record_success(session: AsyncSession, case: Case, actor: int, action: str) -> bool:
    target, group = case.author_id, case.group_id
    if target is None or case.pending_action != action:
        return False
    values = {"removed": True} if action == "delete" else {"discipline": action}
    if not await mod.change(session, case, pending_action=None, pending_at=None, **values):
        return False
    if action == "ban":
        await admin_service.set_user_banned(session, target, True)
    await admin_service.log_action(session, actor, action, target_tg_id=target,
                                   group_id=group, amount=3600 if action == "mute" else None)
    return True


async def reserve_attempt(session: AsyncSession, case: Case, actor: int, action: str,
                          approver: int | None) -> str:
    """Called after the case UPDATE. Serialize reservations, never Telegram calls."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(:group_id)"), {"group_id": case.group_id})
    now = schedule_service.utcnow()
    recent = (await session.execute(select(AdminAction.action_type, AdminAction.created_at).where(
        AdminAction.group_id == case.group_id,
        AdminAction.action_type.in_([f"attempt_{key}" for key in ACTIONS]),
        AdminAction.created_at >= now - timedelta(hours=1),
    ))).all()
    if action == "ban" and sum(kind == "attempt_ban" for kind, _ in recent) >= BANS_PER_HOUR:
        return "Limite del gruppo raggiunto. Un solo tentativo di ban all’ora."
    if len(recent) >= PER_HOUR:
        return f"Limite del gruppo raggiunto. Massimo {PER_HOUR} interventi all’ora."
    if sum(date >= now - timedelta(minutes=1) for _, date in recent) >= PER_MINUTE:
        return f"Limite del gruppo raggiunto. Massimo {PER_MINUTE} interventi al minuto."
    session.add(AdminAction(admin_tg_id=actor, group_id=case.group_id,
                            action_type=f"attempt_{action}", created_at=now,
                            detail=f"case={case.id}" + (f" approver={approver}" if action == "ban" else "")))
    return ""


async def execute(bot: Bot, session: AsyncSession, case: Case, actor: int, action: str,
                  version: int, *, approver: int | None = None) -> str:
    def eligible() -> bool:
        return (version == case.version and case.assignee == actor and
                (can_rectify(case) if action == "rectify" else action in available(case)))

    if (not eligible() or await mod.conflicts(session, case, actor)
            or (action == "ban" and approver is not None
                and (approver == actor or await mod.conflicts(session, case, approver)))):
        await session.commit()
        return "Azione scaduta o non disponibile."
    group, target, original = case.group_id, case.author_id, case.message_id
    await session.commit()
    assert target is not None and original is not None
    if action == "ban" and (not approver or not await moderation_staff(bot, approver, "can_restrict_members")):
        return "Il secondo moderatore non ha i permessi per il ban."
    if not await permitted(bot, actor, group, target, action):
        return "Permessi o stato del destinatario non compatibili."
    await session.refresh(case)
    if not eligible() or (group, target, original) != (case.group_id, case.author_id, case.message_id):
        await session.commit()
        return "Azione scaduta."
    if action == "rectify":
        changed = await rectify_warn(session, case, actor)
        await session.commit()
        return "Warn rettificato." if changed else "Rettifica non disponibile."
    if not await mod.transition(session, case, actor, pending_action=action,
                                pending_at=schedule_service.utcnow()):
        await session.commit()
        return "Azione già in gestione."
    denied = await reserve_attempt(session, case, actor, action, approver)
    if denied:
        await session.rollback()
        await session.refresh(case)
        return denied
    if action == "warn":
        warning = await admin_service.create_warning(session, target, group, actor, "Richiamo dello staff")
        case.warning_id = warning.id
        await session.flush()
        if not await record_success(session, case, actor, action):
            await session.rollback()
            await session.refresh(case)
            return "Warn non registrato."
        await session.commit()
        try:
            await bot.send_message(target, "Hai ricevuto un richiamo dallo staff.",
                                   protect_content=True, request_timeout=5)
        except Exception:
            return "Warn registrato. Richiamo privato non recapitato."
        return "Warn registrato."
    attempt_at = case.pending_at
    await session.commit()
    missing = False
    try:
        if action == "delete":
            ok = await bot.delete_message(group, original, request_timeout=10)
        elif action == "mute":
            ok, _ = await moderation_service.mute(bot, group, target, 3600, strict=True)
        elif action == "ban":
            ok, _ = await moderation_service.ban(bot, group, target, strict=True)
        else:
            return "Azione non disponibile."
    except TelegramBadRequest as exc:
        ok = False
        missing = action == "delete" and "message to delete not found" in str(exc).lower()
    except (TelegramForbiddenError, TelegramRetryAfter):
        ok = False
    except Exception:
        return "Esito incerto. Da verificare su Telegram."
    await session.refresh(case)
    if case.pending_action != action or case.pending_at != attempt_at:
        await session.commit()
        return "Esito già in gestione. Riapri la scheda."
    if missing:
        await mod.change(session, case, pending_action=None, pending_at=None,
                         original_unavailable=True)
        await session.commit()
        return "Originale non disponibile."
    if ok:
        ok = await record_success(session, case, actor, action)
    else:
        await mod.change(session, case, pending_action=None, pending_at=None)
    await session.commit()
    if ok and action == "ban":
        ban_guard.invalidate(target)
    return "Intervento effettuato." if ok else "Intervento non confermato da Telegram."


async def rectify_warn(session: AsyncSession, case: Case, actor: int) -> bool:
    if not case.warning_id or case.warning_revoked or not settings.case_actions:
        return False
    if not await mod.transition(session, case, actor, warning_revoked=True):
        return False
    result = await session.execute(update(Warning).where(
        Warning.id == case.warning_id, Warning.user_tg_id == case.author_id,
        Warning.group_id == case.group_id, Warning.active.is_(True)
    ).values(active=False))
    if result.rowcount:
        await admin_service.log_action(session, actor, "unwarn", target_tg_id=case.author_id,
                                       group_id=case.group_id)
    return True


async def reconcile(bot: Bot, session: AsyncSession, case: Case, actor: int, success: bool) -> str:
    action = case.pending_action
    if (not action or not case.pending_at or case.pending_at + timedelta(minutes=2) > schedule_service.utcnow()
            or case.assignee != actor or not settings.moderation_configured):
        await session.commit()
        return "Esito da verificare."
    group, target, version = case.group_id, case.author_id, case.version
    await session.commit()
    if target is None:
        return "Destinatario non disponibile."
    if not await moderation_staff(bot, actor):
        return "Accesso negato."
    if action in ("ban", "mute"):
        try:
            member = await bot.get_chat_member(group, target, request_timeout=5)
        except Exception:
            return "Stato non verificabile."
        observed = member.status == ("kicked" if action == "ban" else "restricted")
        if observed != success:
            return "Esito incompatibile con lo stato Telegram."
    await session.refresh(case)
    if case.version != version or group != group_registry.get_group_id():
        await session.commit()
        return "Conferma scaduta."
    if success:
        if not await record_success(session, case, actor, action):
            await session.commit()
            return "Esito da verificare."
    else:
        await mod.change(session, case, pending_action=None, pending_at=None)
    await session.commit()
    if success and action == "ban":
        ban_guard.invalidate(target)
    return "Esito registrato."
