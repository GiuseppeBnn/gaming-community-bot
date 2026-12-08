"""Bounded input shared by local compositions of Telegram screenshots."""
from __future__ import annotations

from contextlib import aclosing
from io import BytesIO

from aiogram import Bot
from PIL import Image, ImageOps

MAX_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 4_000_000


async def download(bot: Bot, file_id: str) -> bytes:
    file = await bot.get_file(file_id, request_timeout=6)
    if not file.file_path or (file.file_size is not None and file.file_size > MAX_BYTES):
        raise ValueError("Comparison source missing or too large")
    data = bytearray()
    stream = bot.session.stream_content(
        url=bot.session.api.file_url(bot.token, file.file_path), timeout=8, raise_for_status=True,
    )
    async with aclosing(stream):
        async for chunk in stream:
            if len(data) + len(chunk) > MAX_BYTES:
                raise ValueError("Comparison source too large")
            data.extend(chunk)
    return bytes(data)


def thumbnail(data: bytes, size: tuple[int, int]) -> Image.Image:
    with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as source:
        if source.width * source.height > MAX_PIXELS or getattr(source, "is_animated", False):
            raise ValueError("Unsupported comparison dimensions or animation")
        with ImageOps.exif_transpose(source) as oriented:
            oriented.thumbnail(size, Image.Resampling.LANCZOS)
            return oriented.convert("RGB")
