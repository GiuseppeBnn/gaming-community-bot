"""Canonical message references, without fetching message contents."""

from __future__ import annotations

import re

# Telegram links use [topic/]message and may carry the same topic as ?thread=.
_ID = r"([1-9][0-9]{0,9})"
_PATH = re.compile(rf"(?:{_ID}/)?{_ID}(?:\?thread={_ID})?")


def parse_link(url: str, group: int, username: str | None = None) -> tuple[int, int | None] | None:
    if not url.isascii() or not re.fullmatch(r"-100[1-9][0-9]*", str(group)):
        return None
    private = f"https://t.me/c/{str(group)[4:]}/"
    if url.startswith(private):
        path = url[len(private):]
    elif username and url.startswith("https://t.me/"):
        name, _, path = url.removeprefix("https://t.me/").partition("/")
        if name.lower() != username.lower():
            return None
    else:
        return None
    match = _PATH.fullmatch(path)
    if not match or any(int(part) >= 2**31 for part in match.groups() if part):
        return None
    topic, message, thread = match.groups()
    if topic and thread and topic != thread:
        return None
    topic = topic or thread
    return int(message), int(topic) if topic else None


def canonical_link(group: int, message: int) -> str:
    return f"https://t.me/c/{str(group)[4:]}/{message}"
