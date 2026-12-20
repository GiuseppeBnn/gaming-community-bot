from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aiogram.types import Chat, Message, User

from services import moderation_evidence as evidence


def test_index_original_and_expiry(monkeypatch):
    from config_data.config import settings
    from services import group_registry, schedule_service
    now = datetime(2026, 12, 17)
    monkeypatch.setattr(schedule_service, "utcnow", lambda: now)
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "moderator_ids", [1])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(group_registry, "_effective", -10012345)
    evidence.messages.clear()
    message = Message(message_id=7, chat=Chat(id=-10012345, type="supergroup"),
                      date=now.replace(tzinfo=timezone.utc),
                      from_user=User(id=20, is_bot=False, first_name="Synthetic"), text="private")
    evidence.observe(message)
    assert evidence.author(-10012345, 7) == (20, False, now)
    evidence.observe(message.model_copy(update={"from_user": User(
        id=21, is_bot=False, first_name="Other")}))
    assert evidence.author(-10012345, 7) == (20, False, now)
    now += timedelta(hours=1)
    assert evidence.author(-10012345, 7) == (None, False, None)


def test_recent_joins_bound_and_duplicate(monkeypatch):
    from types import SimpleNamespace
    from config_data.config import settings
    from services import group_registry, schedule_service
    now = datetime(2026, 12, 17)
    monkeypatch.setattr(schedule_service, "utcnow", lambda: now)
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setattr(settings, "moderator_ids", [1])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(group_registry, "_effective", -10012345)
    evidence.messages.clear()
    evidence.joins.clear()
    event = SimpleNamespace(chat=Chat(id=-10012345, type="supergroup"),
                            date=now.replace(tzinfo=timezone.utc),
                            old_chat_member=SimpleNamespace(status="left"),
                            new_chat_member=SimpleNamespace(status="restricted", is_member=True,
                                user=User(id=20, is_bot=False, first_name="Synthetic")))
    evidence.joined(event)
    evidence.joined(event)
    assert len(evidence.joins) == 1
    message = Message(message_id=7, chat=event.chat, date=event.date,
                      from_user=event.new_chat_member.user, text="synthetic")
    evidence.observe(message)
    assert evidence.author(event.chat.id, 7) == (20, True, now)
    now += timedelta(minutes=59)
    episode = now
    evidence.observe(message.model_copy(update={"message_id": 8, "date": now.replace(tzinfo=timezone.utc)}))
    now += timedelta(minutes=1)
    evidence.prune()
    assert not evidence.joins
    assert evidence.author(event.chat.id, 8) == (20, True, episode)
    now += timedelta(minutes=59)
    evidence.prune()
    assert not evidence.messages and not evidence.joins
    evidence.joined(event)
    assert not evidence.joins


def test_capacity_and_ambiguous_origins(monkeypatch):
    from config_data.config import settings
    from services import group_registry, schedule_service
    now = datetime(2026, 12, 17)
    monkeypatch.setattr(schedule_service, "utcnow", lambda: now)
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setattr(settings, "moderator_ids", [1])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(group_registry, "_effective", -10012345)
    evidence.messages.clear()
    message = Message(message_id=7, chat=Chat(id=-10012345, type="supergroup"),
                      date=now.replace(tzinfo=timezone.utc),
                      from_user=User(id=20, is_bot=False, first_name="Synthetic"), text="private")
    evidence.observe(message.model_copy(update={"sender_chat": message.chat}))
    evidence.observe(message.model_copy(update={"from_user": None}))
    evidence.observe(message.model_copy(update={"date": message.date - timedelta(hours=2)}))
    evidence.observe(message.model_copy(update={"chat": Chat(id=-100444, type="supergroup")}))
    assert not evidence.messages
    for i in range(1, 4098):
        evidence.observe(message.model_copy(update={"message_id": i}))
    assert len(evidence.messages) == 4096 and (-10012345, 1) not in evidence.messages
    monkeypatch.setattr(settings, "external_moderation", True)
    assert evidence.author(-10012345, 2) == (None, False, None)
    evidence.messages.clear()


def test_join_filters_and_capacity(monkeypatch):
    from types import SimpleNamespace
    from config_data.config import settings
    from services import group_registry, schedule_service
    now = datetime(2026, 12, 17)
    monkeypatch.setattr(schedule_service, "utcnow", lambda: now)
    monkeypatch.setattr(settings, "moderation_pilot", "assisted")
    monkeypatch.setattr(settings, "external_moderation", False)
    monkeypatch.setattr(settings, "moderator_ids", [1])
    monkeypatch.setattr(settings, "moderation_contact_url", "https://t.me/Staff")
    monkeypatch.setattr(group_registry, "_effective", -10012345)
    evidence.joins.clear()
    event = SimpleNamespace(chat=Chat(id=-10012345, type="supergroup"), date=now.replace(tzinfo=timezone.utc),
        old_chat_member=SimpleNamespace(status="member"), new_chat_member=SimpleNamespace(
        status="restricted", is_member=True, user=User(id=20, is_bot=False, first_name="Synthetic")))
    evidence.joined(event)
    event.old_chat_member.status = "left"
    event.new_chat_member.user = User(id=21, is_bot=True, first_name="Bot")
    evidence.joined(event)
    assert not evidence.joins
    for i in range(1, 1026):
        event.new_chat_member.user = User(id=i, is_bot=False, first_name="Test")
        evidence.joined(event)
    assert len(evidence.joins) == 1024
    monkeypatch.setattr(settings, "external_moderation", True)
    evidence.joined(event)
    evidence.joins.clear()
