from __future__ import annotations

import pytest

from services import moderation_links


@pytest.mark.parametrize("url,expected", [
    ("https://t.me/c/12345/42", (42, None)),
    ("https://t.me/c/12345/7/42", (42, 7)),
    ("https://t.me/Example/42", (42, None)),
    ("https://t.me/example/7/42", (42, 7)),
    ("https://t.me/c/999/42", None),
    ("https://t.me@example.org/c/12345/42", None),
    ("https://t.me:443/c/12345/42", None),
    ("https://t.me/c/12345/42?comment=7", None),
    ("https://t.me/c/12345/0", None),
    ("https://t.me/c/12345/9999999999999", None),
])
def test_links(url, expected):
    assert moderation_links.parse_link(url, -10012345, "Example") == expected


@pytest.mark.parametrize("url,group,expected", [
    ("https://t.me/c/12345/42?thread=7", -10012345, (42, 7)),
    ("https://t.me/c/12345/7/42?thread=8", -10012345, None),
    ("https://t.me/c/12345", -10012345, None),
    ("https://t.me/c/12345/42", -12345, None),
    ("https://t.me/c/12345/42\n", -10012345, None),
    ("https://[bad/42", -10012345, None),
    ("https://t.me/Other/42", -10012345, None),
])
def test_link_boundaries(url, group, expected):
    assert moderation_links.parse_link(url, group, "Example") == expected


@pytest.mark.parametrize("suffix", [
    "42?thread=0", "42?thread=2147483648", "0007/42", "42?", "42#fragment",
    "42?thread=12&thread=12", "7/42/", "42?thread=7\n", "42/7/8", "42%00", "４２",
])
def test_reject_noncanonical_paths(suffix):
    assert moderation_links.parse_link("https://t.me/c/12345/" + suffix, -10012345) is None
