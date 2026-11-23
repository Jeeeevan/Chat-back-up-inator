from __future__ import annotations

import os
import tempfile
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import regex

TWEMOJI_VERSION = "17.0.3"
TWEMOJI_BASE_URL = (
    f"https://cdn.jsdelivr.net/gh/jdecked/twemoji@{TWEMOJI_VERSION}/assets/svg"
)
_GRAPHEME = regex.compile(r"\X")
_EMOJI = regex.compile(
    r"(?:\p{Extended_Pictographic}|\p{Regional_Indicator}|[#*0-9]\ufe0f?\u20e3)"
)


def graphemes(text: str) -> list[str]:
    return _GRAPHEME.findall(text)


def is_emoji(cluster: str) -> bool:
    return bool(_EMOJI.search(cluster))


def asset_name(cluster: str) -> str:
    codepoints = (ord(character) for character in cluster)
    return "-".join(f"{codepoint:x}" for codepoint in codepoints if codepoint not in {0xFE0E, 0xFE0F})


def _cache_directory() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_data) if local_data else Path.home() / ".cache"
    return root / "WhatsAppChatPDFExporter" / "twemoji" / TWEMOJI_VERSION


@lru_cache(maxsize=4096)
def get_svg(cluster: str) -> bytes | None:
    """Return a cached Twemoji SVG, downloading the version-pinned asset once."""
    name = asset_name(cluster)
    if not name:
        return None
    cache = _cache_directory()
    target = cache / f"{name}.svg"
    try:
        if target.is_file():
            data = target.read_bytes()
            return data if _valid_svg(data) else None

        request = Request(
            f"{TWEMOJI_BASE_URL}/{name}.svg",
            headers={"User-Agent": "WhatsAppChatPDFExporter/1.0"},
        )
        with urlopen(request, timeout=20) as response:
            data = response.read(512 * 1024)
        if not _valid_svg(data):
            return None

        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False, suffix=".tmp") as output:
            output.write(data)
            temporary = Path(output.name)
        temporary.replace(target)
        return data
    except (HTTPError, URLError, OSError, TimeoutError):
        return None


def _valid_svg(data: bytes) -> bool:
    sample = data[:512].lstrip().lower()
    return len(data) <= 512 * 1024 and b"<svg" in sample
