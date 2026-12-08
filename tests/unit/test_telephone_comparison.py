from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image, UnidentifiedImageError
import pytest

from services import telegram_photo
from services import telephone_comparison as comparison


def picture(size, color, *, format="PNG") -> bytes:
    with Image.new("RGB", size, color) as image, BytesIO() as data:
        image.save(data, format=format)
        return data.getvalue()


async def test_two_sources_produce_a_phone_width_preview_with_labels_and_no_crop():
    files = {
        "first": picture((1000, 500), (220, 40, 35), format="JPEG"),
        "last": picture((500, 1000), (40, 80, 220)),
    }
    photo_requests = []

    async def stream_content(*, url, **options):
        assert options == {"timeout": 8, "raise_for_status": True}
        photo_requests.append(url)
        data = files[url]
        yield data[:300]
        yield data[300:]

    async def get_file(file_id, *, request_timeout):
        assert request_timeout == 6
        return SimpleNamespace(file_path=file_id, file_size=len(files[file_id]))

    bot = SimpleNamespace(
        get_file=get_file, token="fake",
        session=SimpleNamespace(
            stream_content=stream_content, api=SimpleNamespace(file_url=lambda _, path: path),
        ),
    )
    jpeg = await comparison.build(bot, "first", "last")
    assert photo_requests == ["first", "last"]
    with Image.open(BytesIO(jpeg)) as image:
        assert image.format == "JPEG" and image.size == (1360, 816)
        preview = image.resize((320, 192), Image.Resampling.LANCZOS)
        # Both full aspect ratios survive in the small preview, with clear gutters.
        assert preview.getpixel((80, 50))[0] > 170
        assert preview.getpixel((80, 115))[0] < 60  # left photo was landscape
        assert preview.getpixel((240, 150))[2] > 170
        assert preview.getpixel((165, 150))[2] < 75  # right photo was portrait
        for x1, x2 in ((40, 120), (200, 280)):
            assert sum(
                min(preview.getpixel((x, y))) > 180
                for x in range(x1, x2) for y in range(3, 17)
            ) > 30  # both white labels survive at 320px


@pytest.mark.parametrize("file_path,file_size", [(None, 1), ("photo", 9)])
async def test_missing_and_oversize_metadata_rejected_before_stream(monkeypatch, file_path, file_size):
    monkeypatch.setattr(telegram_photo, "MAX_BYTES", 8)
    bot = SimpleNamespace(get_file=AsyncMock(return_value=SimpleNamespace(
        file_path=file_path, file_size=file_size,
    )))
    with pytest.raises(ValueError, match="missing or too large"):
        await telegram_photo.download(bot, "fake")


async def test_stream_limit_closes_download_even_if_size_metadata_is_missing(monkeypatch):
    monkeypatch.setattr(telegram_photo, "MAX_BYTES", 8)
    closed = []

    async def stream_content(**kwargs):
        try:
            yield b"1234567"
            yield b"89"
            pytest.fail("the stream should have been closed")
        finally:
            closed.append(True)

    bot = SimpleNamespace(
        get_file=AsyncMock(return_value=SimpleNamespace(file_path="photo", file_size=None)),
        token="fake", session=SimpleNamespace(
            stream_content=stream_content, api=SimpleNamespace(file_url=lambda _, path: path),
        ),
    )
    with pytest.raises(ValueError, match="too large"):
        await telegram_photo.download(bot, "fake")
    assert closed == [True]


def test_comparison_rejects_bad_formats_and_pixel_budget(monkeypatch):
    monkeypatch.setattr(telegram_photo, "MAX_PIXELS", 100)
    with pytest.raises(ValueError, match="dimensions"):
        telegram_photo.thumbnail(picture((11, 10), "blue"), (100, 100))
    with pytest.raises(UnidentifiedImageError):
        telegram_photo.thumbnail(picture((10, 10), "blue", format="GIF"), (100, 100))
    with pytest.raises(UnidentifiedImageError):
        telegram_photo.thumbnail(b"not an image", (100, 100))
