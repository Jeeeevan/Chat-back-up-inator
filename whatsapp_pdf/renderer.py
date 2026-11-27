from __future__ import annotations

import io
import math
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

from .media import audio_duration, make_preview
from .models import Attachment, Chat, Message
from .twemoji import get_svg, graphemes, is_emoji

PAGE_WIDTH = 540.0
PAGE_HEIGHT = 960.0
PAGE_MARGIN = 18.0
MAX_BUBBLE_WIDTH = 390.0
FONT_SIZE = 12.0
LINE_HEIGHT = 16.0
SMALL_SIZE = 8.0

BACKGROUND_COLOR = (22 / 255, 23 / 255, 23 / 255)  # #161717
SENDER_COLOR = (20 / 255, 77 / 255, 55 / 255)  # #144d37
RECIPIENT_COLOR = (36 / 255, 38 / 255, 38 / 255)  # #242626
TEXT_COLOR = (233 / 255, 237 / 255, 239 / 255)
META_COLOR = (134 / 255, 150 / 255, 160 / 255)
CHIP_COLOR = (32 / 255, 44 / 255, 51 / 255)
NOTICE_COLOR = (255 / 255, 211 / 255, 112 / 255)
MISSED_CALL_COLOR = (1.0, 79 / 255, 106 / 255)
LINK_COLOR = (83 / 255, 189 / 255, 235 / 255)
_URL_PATTERN = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)


@dataclass(slots=True)
class _Fonts:
    body: pymupdf.Font
    emoji: pymupdf.Font | None
    body_buffer: bytes | None
    emoji_path: str | None
    emoji_docs: dict[str, pymupdf.Document | None] = field(default_factory=dict)

    def close(self) -> None:
        for doc in self.emoji_docs.values():
            if doc is not None:
                doc.close()
        self.emoji_docs.clear()


@dataclass(slots=True)
class _PageState:
    page: pymupdf.Page
    y: float = PAGE_MARGIN


@dataclass(slots=True)
class _AttachmentLayout:
    width: float
    height: float
    preview: bytes | None


@dataclass(slots=True)
class _TextRun:
    text: str
    url: str | None = None


@dataclass(slots=True)
class _TextLine:
    runs: list[_TextRun]

    @property
    def text(self) -> str:
        return "".join(run.text for run in self.runs)


def _build_preview_cache(chat: Chat) -> dict[Path, bytes | None]:
    paths: list[Path] = []
    seen: set[Path] = set()
    for message in chat.messages:
        attachment = message.attachment
        if (
            attachment is None
            or not attachment.available
            or attachment.path is None
            or attachment.media_type not in {"image", "video"}
            or attachment.path in seen
        ):
            continue
        seen.add(attachment.path)
        paths.append(attachment.path)
    if not paths:
        return {}
    if len(paths) == 1:
        return {paths[0]: make_preview(paths[0])}
    workers = min(4, os.cpu_count() or 2, len(paths))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(zip(paths, pool.map(make_preview, paths)))


def render_chat_pdf(
    chat: Chat,
    output_path: Path,
    wallpaper_path: Path,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    fonts = _load_fonts()
    previews = _build_preview_cache(chat)
    document = pymupdf.open()
    try:
        state = _new_page(document, wallpaper_path, fonts)
        current_date: date | None = None

        for index, message in enumerate(chat.messages):
            if not message.has_content():
                if progress:
                    progress(index + 1, len(chat.messages))
                continue
            if message.timestamp.date() != current_date:
                current_date = message.timestamp.date()
                state = _ensure_room(document, state, 36, wallpaper_path, fonts)
                _draw_date_chip(state, current_date, fonts)
            if message.kind == "encryption":
                state = _draw_encryption_notice(document, state, message, wallpaper_path, fonts)
            elif message.kind == "call":
                state = _draw_call_message(document, state, message, wallpaper_path, fonts)
            elif message.kind == "system":
                state = _draw_system_message(document, state, message, wallpaper_path, fonts)
            else:
                state = _draw_chat_message(document, state, message, wallpaper_path, fonts, previews)
            if progress:
                progress(index + 1, len(chat.messages))

        output_path.parent.mkdir(parents=True, exist_ok=True)
        document.set_metadata(
            {
                "title": chat.title,
                "subject": "WhatsApp chat export",
                "creator": "WhatsApp Chat PDF Exporter",
                "producer": f"PyMuPDF {pymupdf.VersionBind}",
                "keywords": "Emoji artwork: Twemoji by jdecked, licensed CC-BY 4.0",
            }
        )
        document.save(output_path, garbage=4, deflate=True, clean=True)
    finally:
        document.close()
        fonts.close()


def _load_fonts() -> _Fonts:
    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    body_path: Path | None = None
    try:
        body = pymupdf.Font("notos")
        body_buffer = body.buffer
    except (RuntimeError, ValueError):
        body_path = next(
            (path for path in (windows / "segoeui.ttf", windows / "arial.ttf") if path.is_file()),
            None,
        )
        body = pymupdf.Font(fontfile=str(body_path)) if body_path else pymupdf.Font("helv")
        body_buffer = body.buffer if body_path else None
    emoji_path = next(
        (path for path in (windows / "seguisym.ttf", windows / "seguiemj.ttf") if path.is_file()),
        None,
    )
    emoji = pymupdf.Font(fontfile=str(emoji_path)) if emoji_path else None
    return _Fonts(
        body=body,
        emoji=emoji,
        body_buffer=body_buffer,
        emoji_path=str(emoji_path) if emoji_path else None,
    )


def _new_page(document: pymupdf.Document, wallpaper: Path, fonts: _Fonts) -> _PageState:
    page = document.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
    _draw_wallpaper(page, wallpaper)
    if fonts.body_buffer:
        page.insert_font(fontname="ChatBody", fontbuffer=fonts.body_buffer)
    if fonts.emoji_path:
        page.insert_font(fontname="ChatEmoji", fontfile=fonts.emoji_path)
    return _PageState(page=page)


def _draw_wallpaper(page: pymupdf.Page, wallpaper: Path) -> None:
    page.draw_rect(page.rect, fill=BACKGROUND_COLOR, color=None)
    tile = _dark_wallpaper_tile(str(wallpaper.resolve()))
    tile_width = PAGE_WIDTH / 2
    tile_height = tile_width * 982 / 539
    for row in range(math.ceil(PAGE_HEIGHT / tile_height)):
        for column in range(2):
            rect = pymupdf.Rect(
                column * tile_width,
                row * tile_height,
                (column + 1) * tile_width,
                (row + 1) * tile_height,
            )
            page.insert_image(rect, stream=tile, keep_proportion=False, overlay=True)


@lru_cache(maxsize=2)
def _dark_wallpaper_tile(wallpaper: str) -> bytes:
    """Keep the supplied line art while replacing its green field with #161717."""
    with Image.open(wallpaper) as source:
        grayscale = ImageOps.grayscale(source.convert("RGBA").convert("RGB"))
        mask = grayscale.point(lambda value: max(0, min(255, round((value - 105) * 255 / 140))))
        recolored = ImageOps.colorize(mask, black=(22, 23, 23), white=(100, 106, 103))
        output = io.BytesIO()
        recolored.save(output, "PNG", optimize=True)
        return output.getvalue()


def _ensure_room(
    document: pymupdf.Document,
    state: _PageState,
    height: float,
    wallpaper: Path,
    fonts: _Fonts,
) -> _PageState:
    if state.y + height <= PAGE_HEIGHT - PAGE_MARGIN:
        return state
    return _new_page(document, wallpaper, fonts)


def _draw_date_chip(state: _PageState, value: date, fonts: _Fonts) -> None:
    label = value.strftime("%-d %B %Y") if os.name != "nt" else value.strftime("%#d %B %Y")
    width = _measure(label, fonts, 9) + 22
    rect = pymupdf.Rect((PAGE_WIDTH - width) / 2, state.y + 6, (PAGE_WIDTH + width) / 2, state.y + 28)
    state.page.draw_rect(rect, radius=0.45, fill=CHIP_COLOR, color=None, overlay=True)
    _insert_runs(state.page, pymupdf.Point(rect.x0 + 11, rect.y0 + 15), label, fonts, 9, META_COLOR)
    state.y = rect.y1 + 8


def _draw_encryption_notice(
    document: pymupdf.Document,
    state: _PageState,
    message: Message,
    wallpaper: Path,
    fonts: _Fonts,
) -> _PageState:
    text = message.text.strip()
    lines = _wrap_text(text, 330, fonts, 11)
    height = len(lines) * 16 + 24
    state = _ensure_room(document, state, height + 10, wallpaper, fonts)
    rect = pymupdf.Rect(72, state.y, PAGE_WIDTH - 72, state.y + height)
    state.page.draw_rect(rect, radius=0.12, fill=(25 / 255, 26 / 255, 26 / 255), color=None, overlay=True)

    lock_x = rect.x0 + 17
    lock_y = rect.y0 + 19
    state.page.draw_rect(
        pymupdf.Rect(lock_x, lock_y, lock_x + 10, lock_y + 10),
        radius=0.15,
        fill=NOTICE_COLOR,
        color=None,
        overlay=True,
    )
    state.page.draw_circle(
        pymupdf.Point(lock_x + 5, lock_y),
        4,
        color=NOTICE_COLOR,
        width=1.7,
        overlay=True,
    )
    for index, line in enumerate(lines):
        _insert_runs(
            state.page,
            pymupdf.Point(rect.x0 + 36, rect.y0 + 20 + index * 16),
            line,
            fonts,
            11,
            NOTICE_COLOR,
        )
    state.y = rect.y1 + 10
    return state


def _draw_call_message(
    document: pymupdf.Document,
    state: _PageState,
    message: Message,
    wallpaper: Path,
    fonts: _Fonts,
) -> _PageState:
    raw = message.text.strip()
    lowered = raw.casefold()
    missed = lowered.startswith("missed ")
    call_type = "Video call" if "video call" in lowered else "Voice call"
    if missed:
        title = f"Missed {call_type.casefold()}"
        subtitle = "Tap to call back"
    else:
        title = call_type
        subtitle = raw.split(",", 1)[1].strip() if "," in raw else "Call"

    bubble_width = 300.0
    bubble_height = 82.0
    state = _ensure_room(document, state, bubble_height + 8, wallpaper, fonts)
    x0 = PAGE_WIDTH - PAGE_MARGIN - bubble_width if message.is_outgoing else PAGE_MARGIN
    rect = pymupdf.Rect(x0, state.y, x0 + bubble_width, state.y + bubble_height)
    _draw_bubble(state.page, rect, message.is_outgoing)

    center = pymupdf.Point(rect.x0 + 43, rect.y0 + 39)
    state.page.draw_circle(center, 29, fill=(18 / 255, 19 / 255, 19 / 255), color=None, overlay=True)
    icon_color = MISSED_CALL_COLOR if missed else TEXT_COLOR
    if call_type == "Video call":
        state.page.draw_rect(
            pymupdf.Rect(center.x - 11, center.y - 8, center.x + 4, center.y + 8),
            radius=0.1,
            fill=icon_color,
            color=None,
            overlay=True,
        )
        camera = state.page.new_shape()
        camera.draw_polyline(
            [
                pymupdf.Point(center.x + 4, center.y - 5),
                pymupdf.Point(center.x + 12, center.y - 10),
                pymupdf.Point(center.x + 12, center.y + 10),
                pymupdf.Point(center.x + 4, center.y + 5),
            ]
        )
        camera.finish(fill=icon_color, color=None, closePath=True)
        camera.commit(overlay=True)
    else:
        _insert_runs(
            state.page,
            pymupdf.Point(center.x - 12, center.y + 8),
            "☎",
            fonts,
            24,
            icon_color,
        )

    text_x = rect.x0 + 79
    _insert_runs(state.page, pymupdf.Point(text_x, rect.y0 + 30), title, fonts, 15, TEXT_COLOR)
    _insert_runs(state.page, pymupdf.Point(text_x, rect.y0 + 54), subtitle, fonts, 12, META_COLOR)
    time_label = message.timestamp.strftime("%H:%M")
    time_width = _measure(time_label, fonts, 10)
    _insert_runs(
        state.page,
        pymupdf.Point(rect.x1 - time_width - 12, rect.y1 - 8),
        time_label,
        fonts,
        10,
        META_COLOR,
    )
    state.y = rect.y1 + 8
    return state


def _draw_system_message(
    document: pymupdf.Document,
    state: _PageState,
    message: Message,
    wallpaper: Path,
    fonts: _Fonts,
) -> _PageState:
    text = message.text or "Call"
    lines = _wrap_text(text, 320, fonts, 10)
    height = len(lines) * 14 + 16
    state = _ensure_room(document, state, height + 8, wallpaper, fonts)
    width = min(350, max(_measure(line, fonts, 10) for line in lines) + 22)
    rect = pymupdf.Rect((PAGE_WIDTH - width) / 2, state.y, (PAGE_WIDTH + width) / 2, state.y + height)
    state.page.draw_rect(rect, radius=0.25, fill=CHIP_COLOR, color=None, overlay=True)
    for index, line in enumerate(lines):
        _insert_runs(
            state.page,
            pymupdf.Point(rect.x0 + 11, rect.y0 + 14 + index * 14),
            line,
            fonts,
            10,
            META_COLOR,
        )
    state.y = rect.y1 + 8
    return state


def _draw_chat_message(
    document: pymupdf.Document,
    state: _PageState,
    message: Message,
    wallpaper: Path,
    fonts: _Fonts,
    previews: dict[Path, bytes | None] | None = None,
) -> _PageState:
    text_width = MAX_BUBBLE_WIDTH - 28
    lines = _wrap_message_text(message.text, text_width, fonts, FONT_SIZE) if message.text else []
    attachment_layout = (
        _layout_attachment(message.attachment, previews) if message.attachment else None
    )
    attachment_height = attachment_layout.height + 10 if attachment_layout else 0.0
    sender_height = 15.0 if message.sender and not message.is_outgoing else 0.0
    fixed_height = 16 + sender_height + attachment_height + 18
    max_lines_first = max(1, int((PAGE_HEIGHT - 2 * PAGE_MARGIN - fixed_height - 8) // LINE_HEIGHT))
    segments = [lines[i : i + max_lines_first] for i in range(0, len(lines), max_lines_first)] or [[]]

    for segment_index, segment in enumerate(segments):
        attachment = message.attachment if segment_index == 0 else None
        segment_sender_height = sender_height if segment_index == 0 else 0
        segment_attachment_height = attachment_height if attachment else 0
        content_width = max(
            88.0,
            max((_measure(line.text, fonts, FONT_SIZE) for line in segment), default=0) + 28,
            attachment_layout.width + 16 if attachment and attachment_layout else 0,
        )
        bubble_width = min(MAX_BUBBLE_WIDTH, content_width)
        bubble_height = 16 + segment_sender_height + segment_attachment_height + len(segment) * LINE_HEIGHT + 18
        state = _ensure_room(document, state, bubble_height + 8, wallpaper, fonts)
        x0 = PAGE_WIDTH - PAGE_MARGIN - bubble_width if message.is_outgoing else PAGE_MARGIN
        rect = pymupdf.Rect(x0, state.y, x0 + bubble_width, state.y + bubble_height)
        _draw_bubble(state.page, rect, message.is_outgoing)

        cursor_y = rect.y0 + 16
        if segment_sender_height:
            sender_color = (83 / 255, 189 / 255, 235 / 255)
            _insert_runs(
                state.page, pymupdf.Point(rect.x0 + 14, cursor_y),
                message.sender or "", fonts, 9, sender_color,
            )
            cursor_y += segment_sender_height

        if attachment and attachment_layout:
            card_x = rect.x0 + (rect.width - attachment_layout.width) / 2
            card = pymupdf.Rect(
                card_x,
                cursor_y - 10,
                card_x + attachment_layout.width,
                cursor_y - 10 + attachment_layout.height,
            )
            _draw_attachment(
                state.page,
                card,
                attachment,
                fonts,
                attachment_layout.preview,
                message.sender or "?",
            )
            cursor_y += segment_attachment_height

        for line in segment:
            _insert_message_line(
                state.page, pymupdf.Point(rect.x0 + 14, cursor_y),
                line, fonts, FONT_SIZE, TEXT_COLOR,
            )
            cursor_y += LINE_HEIGHT

        time_label = message.timestamp.strftime("%H:%M")
        if segment_index < len(segments) - 1:
            time_label = "continued"
        time_width = _measure(time_label, fonts, SMALL_SIZE)
        _insert_runs(
            state.page,
            pymupdf.Point(rect.x1 - time_width - 11, rect.y1 - 7),
            time_label,
            fonts,
            SMALL_SIZE,
            META_COLOR,
        )
        state.y = rect.y1 + 7
    return state


def _layout_attachment(
    attachment: Attachment,
    previews: dict[Path, bytes | None] | None = None,
) -> _AttachmentLayout:
    if attachment.media_type == "audio":
        return _AttachmentLayout(width=350.0, height=82.0, preview=None)
    if attachment.available and attachment.path:
        if previews is not None and attachment.path in previews:
            preview = previews[attachment.path]
        else:
            preview = make_preview(attachment.path)
    else:
        preview = None
    if not preview:
        return _AttachmentLayout(width=294.0, height=180.0, preview=None)
    try:
        with Image.open(io.BytesIO(preview)) as image:
            source_width, source_height = image.size
        if source_width <= 0 or source_height <= 0:
            raise ValueError("Invalid preview dimensions")
        ratio = source_width / source_height
        max_width = MAX_BUBBLE_WIDTH - 16
        max_height = 500.0
        if ratio >= 1:
            width = max_width
            height = width / ratio
        else:
            height = min(max_height, max_width / ratio)
            width = height * ratio
        return _AttachmentLayout(width=width, height=height, preview=preview)
    except (OSError, ValueError):
        return _AttachmentLayout(width=294.0, height=180.0, preview=None)


def _draw_bubble(page: pymupdf.Page, rect: pymupdf.Rect, outgoing: bool) -> None:
    color = SENDER_COLOR if outgoing else RECIPIENT_COLOR
    page.draw_rect(rect, radius=0.08, fill=color, color=None, overlay=True)
    if outgoing:
        points = [
            pymupdf.Point(rect.x1 - 9, rect.y1 - 2),
            pymupdf.Point(rect.x1 + 8, rect.y1),
            pymupdf.Point(rect.x1, rect.y1 - 14),
        ]
    else:
        points = [
            pymupdf.Point(rect.x0 + 9, rect.y1 - 2),
            pymupdf.Point(rect.x0 - 8, rect.y1),
            pymupdf.Point(rect.x0, rect.y1 - 14),
        ]
    shape = page.new_shape()
    shape.draw_polyline(points)
    shape.finish(fill=color, color=None, closePath=True)
    shape.commit(overlay=True)


def _draw_audio_card(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    attachment: Attachment,
    fonts: _Fonts,
    sender_name: str,
) -> None:
    palette = [
        (18 / 255, 74 / 255, 122 / 255),
        (111 / 255, 66 / 255, 193 / 255),
        (0 / 255, 105 / 255, 92 / 255),
        (173 / 255, 72 / 255, 46 / 255),
        (91 / 255, 81 / 255, 145 / 255),
    ]
    initial = next((character.upper() for character in sender_name.strip() if character.isalnum()), "?")
    avatar_color = palette[sum(ord(character) for character in sender_name) % len(palette)]
    center = pymupdf.Point(rect.x0 + 34, rect.y0 + 34)
    page.draw_circle(center, 27, fill=avatar_color, color=None, overlay=True)
    initial_width = _measure(initial, fonts, 20)
    _insert_runs(
        page,
        pymupdf.Point(center.x - initial_width / 2, center.y + 7),
        initial,
        fonts,
        20,
        TEXT_COLOR,
    )

    play_center = pymupdf.Point(rect.x0 + 79, rect.y0 + 32)
    play = page.new_shape()
    play.draw_polyline(
        [
            pymupdf.Point(play_center.x - 5, play_center.y - 9),
            pymupdf.Point(play_center.x + 9, play_center.y),
            pymupdf.Point(play_center.x - 5, play_center.y + 9),
        ]
    )
    play.finish(fill=TEXT_COLOR, color=None, closePath=True)
    play.commit(overlay=True)

    wave_start = rect.x0 + 112
    wave_end = rect.x1 - 14
    wave_y = rect.y0 + 31
    bars = 34
    spacing = (wave_end - wave_start) / max(bars - 1, 1)
    heights = (6, 12, 18, 10, 15, 20, 9, 14, 7, 17, 11)
    page.draw_circle(
        pymupdf.Point(wave_start - 7, wave_y),
        6,
        fill=LINK_COLOR,
        color=None,
        overlay=True,
    )
    for index in range(bars):
        x = wave_start + index * spacing
        height = heights[index % len(heights)]
        page.draw_line(
            pymupdf.Point(x, wave_y - height / 2),
            pymupdf.Point(x, wave_y + height / 2),
            color=(74 / 255, 139 / 255, 132 / 255),
            width=2.4,
            overlay=True,
        )

    duration = (
        audio_duration(attachment.path)
        if attachment.available and attachment.path
        else "--:--"
    )
    _insert_runs(
        page,
        pymupdf.Point(wave_start - 14, rect.y1 - 8),
        duration,
        fonts,
        9,
        META_COLOR,
    )


def _draw_attachment(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    attachment: Attachment,
    fonts: _Fonts,
    preview: bytes | None,
    sender_name: str,
) -> None:
    page.draw_rect(rect, radius=0.03, fill=(45 / 255, 48 / 255, 48 / 255), color=None, overlay=True)
    if attachment.media_type == "audio":
        _draw_audio_card(page, rect, attachment, fonts, sender_name)
    elif preview:
        page.insert_image(rect, stream=preview, keep_proportion=False, overlay=True)
        if attachment.media_type == "video":
            center = pymupdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)
            page.draw_circle(center, 22, fill=(0.1, 0.1, 0.1), color=None, fill_opacity=0.65, overlay=True)
            triangle = [
                pymupdf.Point(center.x - 6, center.y - 10),
                pymupdf.Point(center.x + 10, center.y),
                pymupdf.Point(center.x - 6, center.y + 10),
            ]
            shape = page.new_shape()
            shape.draw_polyline(triangle)
            shape.finish(fill=(1, 1, 1), color=None, closePath=True)
            shape.commit(overlay=True)
    else:
        kind = attachment.media_type.upper()
        _insert_runs(page, pymupdf.Point(rect.x0 + 14, rect.y0 + 38), kind, fonts, 11, META_COLOR)
        filename_lines = _wrap_text(attachment.display_name, rect.width - 28, fonts, 11)[:4]
        for index, line in enumerate(filename_lines):
            _insert_runs(
                page, pymupdf.Point(rect.x0 + 14, rect.y0 + 66 + index * 15),
                line, fonts, 11, TEXT_COLOR,
            )
        if not attachment.available:
            _insert_runs(
                page, pymupdf.Point(rect.x0 + 14, rect.y1 - 16),
                "Media not included in export", fonts, 9, META_COLOR,
            )
    if attachment.available and attachment.path:
        annotation = page.add_file_annot(
            pymupdf.Point(rect.x0 + 1, rect.y0 + 1),
            attachment.path.read_bytes(),
            attachment.display_name,
            desc=f"Open or save {attachment.display_name}",
        )
        annotation.set_rect(rect)
        annotation.set_opacity(0)
        annotation.update()
        pdf_rect = rect * ~page.transformation_matrix
        page.parent.xref_set_key(
            annotation.xref,
            "Rect",
            f"[{pdf_rect.x0:g} {pdf_rect.y0:g} {pdf_rect.x1:g} {pdf_rect.y1:g}]",
        )


def _wrap_text(text: str, width: float, fonts: _Fonts, size: float) -> list[str]:
    return [line.text for line in _wrap_rich_text(text, width, fonts, size, detect_urls=False)]


def _wrap_message_text(text: str, width: float, fonts: _Fonts, size: float) -> list[_TextLine]:
    return _wrap_rich_text(text, width, fonts, size, detect_urls=True)


def _wrap_rich_text(
    text: str,
    width: float,
    fonts: _Fonts,
    size: float,
    *,
    detect_urls: bool,
) -> list[_TextLine]:
    lines: list[_TextLine] = []
    paragraphs = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for paragraph in paragraphs:
        if not paragraph:
            lines.append(_TextLine([]))
            continue
        line = _TextLine([])
        line_width = 0.0
        source_runs = _source_text_runs(paragraph, detect_urls)
        for source in source_runs:
            for token in re.findall(r"\s+|\S+", source.text):
                if token.isspace():
                    if line.runs:
                        space_width = _measure(token, fonts, size)
                        line_width = _append_text_run(line, token, source.url, space_width, line_width)
                    continue
                token_width = _measure(token, fonts, size)
                if line.runs and line_width + token_width > width:
                    _trim_line_end(line)
                    lines.append(line)
                    line = _TextLine([])
                    line_width = 0.0
                if token_width <= width:
                    line_width = _append_text_run(line, token, source.url, token_width, line_width)
                    continue
                for cluster in graphemes(token):
                    cluster_width = _measure(cluster, fonts, size)
                    if line.runs and line_width + cluster_width > width:
                        _trim_line_end(line)
                        lines.append(line)
                        line = _TextLine([])
                        line_width = 0.0
                    line_width = _append_text_run(
                        line, cluster, source.url, cluster_width, line_width,
                    )
        _trim_line_end(line)
        lines.append(line)
    return lines


def _source_text_runs(text: str, detect_urls: bool) -> list[_TextRun]:
    if not detect_urls:
        return [_TextRun(text)]
    runs: list[_TextRun] = []
    cursor = 0
    for match in _URL_PATTERN.finditer(text):
        if match.start() > cursor:
            runs.append(_TextRun(text[cursor : match.start()]))
        runs.append(_TextRun(match.group(), match.group()))
        cursor = match.end()
    if cursor < len(text):
        runs.append(_TextRun(text[cursor:]))
    return runs


def _append_text_run(
    line: _TextLine,
    text: str,
    url: str | None,
    text_width: float,
    current_width: float,
) -> float:
    if line.runs and line.runs[-1].url == url:
        line.runs[-1].text += text
    else:
        line.runs.append(_TextRun(text, url))
    return current_width + text_width


def _trim_line_end(line: _TextLine) -> None:
    while line.runs and line.runs[-1].text:
        trimmed = line.runs[-1].text.rstrip()
        if trimmed:
            line.runs[-1].text = trimmed
            break
        line.runs.pop()


def _insert_message_line(
    page: pymupdf.Page,
    point: pymupdf.Point,
    line: _TextLine,
    fonts: _Fonts,
    size: float,
    color: tuple[float, float, float],
) -> None:
    x = point.x
    for run in line.runs:
        run_color = LINK_COLOR if run.url else color
        _insert_runs(page, pymupdf.Point(x, point.y), run.text, fonts, size, run_color)
        run_width = _measure(run.text, fonts, size)
        if run.url and run_width > 0:
            page.insert_link(
                {
                    "kind": pymupdf.LINK_URI,
                    "from": pymupdf.Rect(x, point.y - size, x + run_width, point.y + 3),
                    "uri": run.url,
                }
            )
        x += run_width


def _font_for_cluster(cluster: str, fonts: _Fonts) -> tuple[pymupdf.Font, str]:
    if is_emoji(cluster):
        return fonts.emoji or fonts.body, "Twemoji"
    if all(fonts.body.has_glyph(ord(character)) for character in cluster):
        return fonts.body, "ChatBody" if fonts.body_buffer else "helv"
    if fonts.emoji and all(fonts.emoji.has_glyph(ord(character)) for character in cluster):
        return fonts.emoji, "ChatEmoji"
    return fonts.body, "ChatBody" if fonts.body_buffer else "helv"


def _measure(text: str, fonts: _Fonts, size: float) -> float:
    return sum(_run_width(run, font, font_name, fonts, size) for run, font, font_name in _font_runs(text, fonts))


def _font_runs(
    text: str,
    fonts: _Fonts,
) -> list[tuple[str, pymupdf.Font, str]]:
    runs: list[tuple[str, pymupdf.Font, str]] = []
    run = ""
    current_font: pymupdf.Font | None = None
    current_name: str | None = None
    for cluster in graphemes(text):
        font, font_name = _font_for_cluster(cluster, fonts)
        if current_name is None or font_name == current_name:
            run += cluster
            current_font = font
            current_name = font_name
            continue
        if current_font is not None:
            runs.append((run, current_font, current_name))
        run = cluster
        current_font = font
        current_name = font_name
    if run and current_font is not None and current_name is not None:
        runs.append((run, current_font, current_name))
    return runs


def _run_width(
    text: str,
    font: pymupdf.Font,
    font_name: str,
    fonts: _Fonts,
    size: float,
) -> float:
    if font_name == "Twemoji":
        return sum(size * 1.15 for cluster in graphemes(text) if cluster)
    return font.text_length(text, fontsize=size)


@lru_cache(maxsize=4096)
def _twemoji_pdf(cluster: str) -> bytes | None:
    svg = get_svg(cluster)
    if svg is None:
        return None
    try:
        with pymupdf.open(stream=svg, filetype="svg") as source:
            return source.convert_to_pdf()
    except (RuntimeError, ValueError):
        return None


def _emoji_doc(cluster: str, fonts: _Fonts) -> pymupdf.Document | None:
    if cluster in fonts.emoji_docs:
        return fonts.emoji_docs[cluster]
    emoji_pdf = _twemoji_pdf(cluster)
    doc = pymupdf.open(stream=emoji_pdf, filetype="pdf") if emoji_pdf is not None else None
    fonts.emoji_docs[cluster] = doc
    return doc


def _insert_runs(
    page: pymupdf.Page,
    point: pymupdf.Point,
    text: str,
    fonts: _Fonts,
    size: float,
    color: tuple[float, float, float],
) -> None:
    if not text:
        return
    x = point.x
    for run, font, font_name in _font_runs(text, fonts):
        width = _run_width(run, font, font_name, fonts, size)
        if font_name == "Twemoji":
            icon_size = size * 1.15
            for cluster in graphemes(run):
                source = _emoji_doc(cluster, fonts)
                if source is not None:
                    page.show_pdf_page(
                        pymupdf.Rect(
                            x,
                            point.y - size * 0.9,
                            x + icon_size,
                            point.y - size * 0.9 + icon_size,
                        ),
                        source,
                        keep_proportion=True,
                        overlay=True,
                    )
                else:
                    fallback_name = "ChatEmoji" if fonts.emoji_path else (
                        "ChatBody" if fonts.body_buffer else "helv"
                    )
                    page.insert_text(
                        pymupdf.Point(x, point.y),
                        cluster,
                        fontsize=size,
                        fontname=fallback_name,
                        color=color,
                    )
                x += icon_size
            continue
        page.insert_text(pymupdf.Point(x, point.y), run, fontsize=size, fontname=font_name, color=color)
        x += width
