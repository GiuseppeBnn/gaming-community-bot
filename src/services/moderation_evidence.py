"""Volatile message metadata, independent of the ambient conversation memory."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from aiogram.types import Message

from config_data.config import settings
from services import group_registry, schedule_service

WINDOW = timedelta(hours=1)
messages: OrderedDict[tuple[int, int], tuple[int, datetime, bool]] = OrderedDict()
joins: OrderedDict[tuple[int, int], datetime] = OrderedDict()


def active() -> bool:
    return settings.case_actions and settings.moderation_configured and bool(group_registry.get_group_id())


def prune() -> None:
    now = schedule_service.utcnow()
    for key, value in list(messages.items()):
        if value[1] <= now:
            messages.pop(key, None)
    for key, date in list(joins.items()):
        if date + WINDOW <= now:
            joins.pop(key, None)


def _recent_join(group: int, user: int, date: datetime) -> bool:
    joined_at = joins.get((group, user))
    return joined_at is not None and joined_at <= date < joined_at + WINDOW


def observe(message: Message) -> None:
    if not active() or message.chat.id != group_registry.get_group_id():
        return
    user = message.from_user
    if (message.chat.type != "supergroup" or not user or user.is_bot
            or user.id <= 0 or message.sender_chat or message.forward_origin or message.is_automatic_forward
            or not (message.text or message.caption) or message.message_id <= 0):
        return
    key = (message.chat.id, message.message_id)
    date = message.date.astimezone(timezone.utc).replace(tzinfo=None)
    now = schedule_service.utcnow()
    if key in messages or date + WINDOW <= now or date > now + timedelta(minutes=1):
        return
    # The join can expire or be replaced by a re-entry before the report arrives.
    messages[key] = (user.id, date + WINDOW, _recent_join(message.chat.id, user.id, date))
    while len(messages) > 4096:
        messages.popitem(last=False)


def author(group: int, message: int | None) -> tuple[int | None, bool, datetime | None]:
    if not active() or group != group_registry.get_group_id() or message is None:
        return None, False, None
    value = messages.get((group, message))
    if value is not None and value[1] > schedule_service.utcnow():
        user, expiry, recent = value
        date = expiry - WINDOW
        # A membership update can also arrive after its first message.
        return user, recent or _recent_join(group, user, date), date
    messages.pop((group, message), None)
    return None, False, None


def joined(event) -> None:
    if not active() or event.chat.id != group_registry.get_group_id():
        return
    old, new = event.old_chat_member, event.new_chat_member
    if new.user.is_bot:
        return
    def member(value):
        return value.status in ("member", "administrator", "creator") or (
            value.status == "restricted" and value.is_member
        )
    if member(old) or not member(new):
        return
    date = event.date.astimezone(timezone.utc).replace(tzinfo=None)
    key = (event.chat.id, new.user.id)
    if date + WINDOW <= schedule_service.utcnow() or joins.get(key, datetime.min) >= date:
        return
    joins[key] = date
    while len(joins) > 1024:
        joins.popitem(last=False)
