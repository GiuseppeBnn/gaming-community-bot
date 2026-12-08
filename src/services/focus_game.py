"""Fuori campo: three connected glimpses of an existing Guess screenshot."""
from __future__ import annotations

import base64
from collections import Counter
from io import BytesIO

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config_data.config import settings
from database.models import GuessRound, GuessSession, User
from services import telegram_photo


async def member_round(db: AsyncSession, uid: int, rid: int, group: int, *, lock: bool) -> GuessRound | None:
    stmt = select(GuessRound).join(User, User.tg_id == uid).where(
        GuessRound.id == rid, GuessRound.kind == "guess", GuessRound.media_kind == "photo",
        GuessRound.group_id == group, User.onboarding_completed.is_(True), User.is_banned.is_(False),
    )
    return (await db.scalars(stmt.with_for_update(of=GuessRound) if lock else stmt)).one_or_none()


async def select_start(db: AsyncSession, r: GuessRound, cell: int | None) -> bool:
    result = await db.execute(update(GuessRound).where(
        GuessRound.id == r.id, GuessRound.status == "ready",
        GuessRound.focus_cell.is_not_distinct_from(r.focus_cell),
    ).values(focus_cell=cell).execution_options(synchronize_session=False))
    if result.rowcount:
        await db.refresh(r, ["focus_cell"])
    return bool(result.rowcount)


async def discover(db: AsyncSession, p: GuessSession, cell: int) -> bool:
    result = await db.execute(update(GuessSession).where(
        GuessSession.id == p.id, GuessSession.focus_path == p.focus_path,
        GuessSession.solved_at.is_(None),
    ).values(focus_path=p.focus_path + str(cell)).execution_options(synchronize_session=False))
    if result.rowcount:
        await db.refresh(p, ["focus_path"])
    return bool(result.rowcount)


def link(username: str, round_id: int, *, setup: bool = False) -> str:
    mode = "setup" if setup else "play"
    return f"https://t.me/{username}/{settings.fuori_campo_app}?startapp={mode}_{round_id}"


def options(visible: list[int]) -> list[int]:
    if len(visible) >= 3:
        return []
    return [cell for cell in range(9) if cell not in visible and any(
        abs(cell // 3 - old // 3) + abs(cell % 3 - old % 3) == 1 for old in visible
    )]


def tiles(data: bytes) -> list[str]:
    """Re-encode independent JPEGs; no metadata, filenames or hidden pixels."""
    with telegram_photo.thumbnail(data, (1080, 1080)) as img:
        w, h = img.size
        if min(w, h) < 9:
            raise ValueError("Screenshot too small")
        result = []
        for i in range(9):
            x, y = i % 3, i // 3
            with img.crop((x*w//3, y*h//3, (x+1)*w//3, (y+1)*h//3)) as tile, BytesIO() as buf:
                # Pillow crops may inherit EXIF/ICC; never forward source metadata.
                tile.info.clear()
                tile.save(buf, format="JPEG", quality=85)
                result.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        return result


async def recap(session: AsyncSession, round_id: int) -> str:
    rows = (await session.execute(select(GuessSession.focus_path, func.count(), func.count(GuessSession.solved_at))
                                  .where(GuessSession.round_id == round_id)
                                  .group_by(GuessSession.focus_path))).all()
    solved = sum(n for _, _, n in rows)
    total = sum(n for _, n, _ in rows)
    unaided = sum(n for path, _, n in rows if not path)
    lines = [f"🔎 Hanno riconosciuto il gioco: <b>{solved} su {total}</b>.",
             f"Al primo dettaglio, senza aiuti: <b>{unaided}</b>."]
    first: Counter[str] = Counter()
    for path, n, _ in rows:
        if path:
            first[path[0]] += n
    if sum(first.values()) >= 3:
        names = ("alto a sinistra", "alto al centro", "alto a destra", "centro a sinistra",
                 "centro", "centro a destra", "basso a sinistra", "basso al centro", "basso a destra")
        lines.append("Prima pista scelta: " + " · ".join(
            f"{names[int(key)]} ({first[key]})" for key in sorted(first, key=lambda k: (-first[k], k))
        ) + ".")
    return "\n".join(lines)
