from __future__ import annotations

import html
import io
import mimetypes
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .html_export import ExportCancelledError
from .media import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    UnsafeArchiveError,
    audio_duration,
    validate_zip_members,
)
from .models import Chat, Message
from .parser import parse_zip_export

_URL_PATTERN = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_STORED_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | {".opus", ".m4a", ".mp3", ".aac"}
_EMBEDDABLE_MEDIA_TYPES = {"image", "video", "audio"}
_STREAM_CHUNK = 1024 * 1024
_MAX_MESSAGES_PER_CHAPTER = 400
_MAX_IMAGE_EDGE = 1280

_MIME_OVERRIDES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".heic": "image/heic",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".pdf": "application/pdf",
}


def render_archive_epub(
    archive_path: Path,
    output_path: Path,
    participant: str,
    wallpaper_path: Path,
    progress: Callable[[int, int], None] | None = None,
    *,
    cancelled: Callable[[], bool] | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> None:
    """Build an EPUB 3 book directly from a WhatsApp export ZIP without extracting media to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as source_zip:
        if on_stage:
            on_stage("Validating archive…")
        selected, total_size = validate_zip_members(source_zip)
        if cancelled and cancelled():
            raise ExportCancelledError("Export cancelled.")

        free_space = shutil.disk_usage(output_path.parent.resolve()).free
        reserve = 512 * 1024 * 1024
        if total_size + reserve > free_space:
            needed_gib = (total_size + reserve) / (1024**3)
            free_gib = free_space / (1024**3)
            raise UnsafeArchiveError(
                f"Not enough disk space: {needed_gib:.2f} GiB required, {free_gib:.2f} GiB available"
            )

        if on_stage:
            on_stage("Parsing messages…")
        members = [member for member, _posix in selected]
        chat = parse_zip_export(source_zip, members)
        chat.mark_outgoing(participant)
        if cancelled and cancelled():
            raise ExportCancelledError("Export cancelled.")

        _write_epub(
            chat,
            output_path,
            wallpaper_path,
            progress,
            source_zip=source_zip,
            cancelled=cancelled,
            on_stage=on_stage,
        )


def render_chat_epub(
    chat: Chat,
    output_path: Path,
    wallpaper_path: Path,
    progress: Callable[[int, int], None] | None = None,
    *,
    cancelled: Callable[[], bool] | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> None:
    """Build an EPUB 3 book from an already-parsed Chat with on-disk media."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    _write_epub(
        chat,
        output_path,
        wallpaper_path,
        progress,
        source_zip=None,
        cancelled=cancelled,
        on_stage=on_stage,
    )


def _write_epub(
    chat: Chat,
    output_path: Path,
    wallpaper_path: Path,
    progress: Callable[[int, int], None] | None,
    *,
    source_zip: zipfile.ZipFile | None,
    cancelled: Callable[[], bool] | None,
    on_stage: Callable[[str], None] | None,
) -> None:
    visible_items: list[tuple[int, Message]] = [
        (index, message) for index, message in enumerate(chat.messages) if message.has_content()
    ]
    aliases = _collect_media_aliases(visible_items)
    chapters = _group_chapters(visible_items)
    book_title = chat.contact_name()
    book_id = f"urn:uuid:{uuid.uuid4()}"
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    date_span = _format_date_span(visible_items)
    cover_bytes = _build_cover_png(book_title, date_span, len(visible_items), wallpaper_path)

    total_items = max(len(visible_items), 1)
    has_media = bool(aliases)
    done_items = 0

    def emit_progress(units: int) -> None:
        if progress:
            progress(min(max(units, 0), 1000), 1000)

    try:
        staging_parent = output_path.parent.resolve()
        staging_parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="wa-epub-media-", dir=str(staging_parent)) as media_temp:
            if on_stage:
                on_stage("Preparing media…")
            media_names, staged = _stage_media(
                aliases,
                Path(media_temp),
                source_zip,
                cancelled,
                on_progress=(
                    (lambda done, total: emit_progress(round(done * 450 / max(total, 1))))
                    if has_media
                    else None
                ),
            )

            with zipfile.ZipFile(
                output_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
            ) as epub:
                # EPUB spec: mimetype must be the very first entry, stored uncompressed.
                mime_info = zipfile.ZipInfo("mimetype")
                mime_info.compress_type = zipfile.ZIP_STORED
                epub.writestr(mime_info, b"application/epub+zip")

                epub.writestr("META-INF/container.xml", _CONTAINER_XML)
                epub.writestr("OEBPS/styles/chat.css", _EPUB_CSS)
                epub.writestr("OEBPS/images/cover.png", cover_bytes, compress_type=zipfile.ZIP_STORED)
                epub.writestr("OEBPS/cover.xhtml", _cover_xhtml(book_title))

                if on_stage:
                    on_stage("Writing EPUB chapters…")

                chapter_entries: list[tuple[str, str, str]] = []
                for chap_index, (chap_id, chap_title, items) in enumerate(chapters, start=1):
                    if cancelled and cancelled():
                        raise ExportCancelledError("Export cancelled.")
                    href = f"chapters/{chap_id}.xhtml"
                    chapter_entries.append((f"chap-{chap_index}", href, chap_title))
                    xhtml = _render_chapter_xhtml(
                        chat,
                        chap_title,
                        items,
                        media_names,
                        staged,
                    )
                    epub.writestr(f"OEBPS/{href}", xhtml.encode("utf-8"))
                    done_items += len(items)
                    if has_media:
                        emit_progress(450 + round(done_items * 150 / total_items))
                    else:
                        emit_progress(round(done_items * 1000 / total_items))

                if on_stage and staged:
                    on_stage("Packing media into EPUB…")
                media_manifest: list[tuple[str, str, str]] = []
                total_staged = max(len(staged), 1)
                for media_counter, (name, packed) in enumerate(staged.items(), start=1):
                    if cancelled and cancelled():
                        raise ExportCancelledError("Export cancelled.")
                    href = f"media/{name}"
                    media_manifest.append((f"media-{media_counter}", href, _guess_mime(name)))
                    suffix = packed.suffix.casefold()
                    compress = (
                        zipfile.ZIP_STORED if suffix in _STORED_EXTENSIONS else zipfile.ZIP_DEFLATED
                    )
                    # write() puts CRC and sizes in the local header. Apple Books
                    # rejects ZIP streaming data descriptors and forced ZIP64 extras.
                    epub.write(packed, f"OEBPS/{href}", compress_type=compress)
                    emit_progress(600 + round(media_counter * 400 / total_staged))

                epub.writestr("OEBPS/nav.xhtml", _nav_xhtml(book_title, chapter_entries).encode("utf-8"))
                epub.writestr("OEBPS/toc.ncx", _toc_ncx(book_id, book_title, chapter_entries).encode("utf-8"))
                epub.writestr(
                    "OEBPS/content.opf",
                    _content_opf(
                        book_id=book_id,
                        title=book_title,
                        modified=modified,
                        chapters=chapter_entries,
                        media_items=media_manifest,
                    ).encode("utf-8"),
                )
                emit_progress(1000)
    except ExportCancelledError:
        output_path.unlink(missing_ok=True)
        raise


def _collect_media_aliases(
    items: list[tuple[int, Message]],
) -> dict[int, tuple[str, Path | str]]:
    aliases: dict[int, tuple[str, Path | str]] = {}
    used: set[str] = set()
    for index, message in items:
        attachment = message.attachment
        if (
            attachment is None
            or not attachment.available
            or attachment.media_type not in _EMBEDDABLE_MEDIA_TYPES
        ):
            continue
        if attachment.path is not None:
            name = _unique_media_name(attachment.path.name, used)
            aliases[index] = (name, attachment.path)
        elif attachment.archive_member is not None:
            original = PurePosixPath(attachment.archive_member.replace("\\", "/")).name
            name = _unique_media_name(original, used)
            aliases[index] = (name, attachment.archive_member)
    return aliases


def _stage_media(
    aliases: dict[int, tuple[str, Path | str]],
    media_root: Path,
    source_zip: zipfile.ZipFile | None,
    cancelled: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[int, str], dict[str, Path]]:
    """Stage media without duplicate copies, downscale photos, and return final EPUB names."""
    media_root.mkdir(parents=True, exist_ok=True)
    names: dict[int, str] = {}
    staged: dict[str, Path] = {}
    used: set[str] = set()
    source_names: dict[str, str] = {}
    unique_total = len({str(source) for _orig, source in aliases.values()})
    done = 0

    for index, (original_name, source) in aliases.items():
        key = str(source)
        if key not in source_names:
            if cancelled and cancelled():
                raise ExportCancelledError("Export cancelled.")
            if isinstance(source, Path):
                packed = _optimize_epub_image(
                    source, dest_dir=media_root, stem=f"img-{len(source_names)}"
                )
            elif source_zip is not None:
                raw = media_root / f"src-{len(source_names)}-{Path(original_name).name}"
                _copy_zip_member(source_zip, source, raw, cancelled)
                packed = _optimize_epub_image(raw)
                if packed != raw:
                    raw.unlink(missing_ok=True)
            else:
                continue
            name = _unique_media_name(f"{Path(original_name).stem}{packed.suffix}", used)
            staged[name] = packed
            source_names[key] = name
            done += 1
            if on_progress:
                on_progress(done, unique_total)
        names[index] = source_names[key]
    return names, staged


def _copy_zip_member(
    archive: zipfile.ZipFile,
    member: str,
    dest: Path,
    cancelled: Callable[[], bool] | None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(member) as src, dest.open("wb") as out:
        while chunk := src.read(_STREAM_CHUNK):
            if cancelled and cancelled():
                raise ExportCancelledError("Export cancelled.")
            out.write(chunk)


def _optimize_epub_image(
    path: Path,
    *,
    dest_dir: Path | None = None,
    stem: str | None = None,
) -> Path:
    """Downscale photos and convert exotic formats so Apple Books can reopen the book."""
    if path.suffix.casefold() not in IMAGE_EXTENSIONS:
        return path
    try:
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image)
            if max(image.size) > _MAX_IMAGE_EDGE:
                image.thumbnail((_MAX_IMAGE_EDGE, _MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
            if image.mode != "RGB":
                image = image.convert("RGB")
            target_dir = dest_dir or path.parent
            target_stem = stem or path.stem
            dest = target_dir / f"{target_stem}.jpg"
            image.save(dest, "JPEG", quality=82, optimize=True)
            return dest
    except (OSError, ValueError):
        return path


def _unique_media_name(original: str, used: set[str]) -> str:
    stem = _UNSAFE_NAME.sub("_", Path(original).stem).strip("._") or "file"
    suffix = Path(original).suffix.lower()
    candidate = f"{stem}{suffix}"
    counter = 1
    while candidate in used:
        counter += 1
        candidate = f"{stem}-{counter}{suffix}"
    used.add(candidate)
    return candidate


def _guess_mime(filename: str) -> str:
    suffix = Path(filename).suffix.casefold()
    if suffix in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[suffix]
    guessed, _encoding = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _group_chapters(
    items: list[tuple[int, Message]],
) -> list[tuple[str, str, list[tuple[int, Message]]]]:
    if not items:
        return [("ch-0001", "Chat", [])]
    buckets: list[tuple[str, str, list[tuple[int, Message]]]] = []
    current_key: str | None = None
    current_label = ""
    current_items: list[tuple[int, Message]] = []
    part = 1

    def flush() -> None:
        nonlocal part
        if not current_items or current_key is None:
            return
        suffix = f"-p{part}" if part > 1 else ""
        label = f"{current_label} (Part {part})" if part > 1 else current_label
        buckets.append((f"{current_key}{suffix}", label, current_items))

    for index, message in items:
        week_key, week_label = _week_chapter(message.timestamp)
        if week_key != current_key:
            flush()
            current_key = week_key
            current_label = week_label
            current_items = []
            part = 1
        elif len(current_items) >= _MAX_MESSAGES_PER_CHAPTER:
            flush()
            current_items = []
            part += 1
        current_items.append((index, message))
    flush()
    return buckets


def _week_chapter(value: datetime) -> tuple[str, str]:
    iso_year, iso_week, _weekday = value.isocalendar()
    monday = (value - timedelta(days=value.weekday())).date()
    sunday = monday + timedelta(days=6)
    key = f"{iso_year}-W{iso_week:02d}"
    return key, _format_week_label(monday, sunday)


def _format_week_label(monday: date, sunday: date) -> str:
    day = "%#d" if os.name == "nt" else "%-d"
    if monday.year == sunday.year and monday.month == sunday.month:
        return f"{monday.strftime(day)}–{sunday.strftime(day + ' %B %Y')}"
    if monday.year == sunday.year:
        return f"{monday.strftime(day + ' %b')} – {sunday.strftime(day + ' %b %Y')}"
    return f"{monday.strftime(day + ' %b %Y')} – {sunday.strftime(day + ' %b %Y')}"


def _format_date_span(items: list[tuple[int, Message]]) -> str:
    if not items:
        return ""
    first = items[0][1].timestamp
    last = items[-1][1].timestamp
    start = first.strftime("%b %Y")
    end = last.strftime("%b %Y")
    return start if start == end else f"{start} – {end}"


def _format_clock(value: datetime) -> str:
    pattern = "%-I:%M %p" if os.name != "nt" else "%#I:%M %p"
    return value.strftime(pattern)


def _format_day(value: datetime) -> str:
    pattern = "%-d %B %Y" if os.name != "nt" else "%#d %B %Y"
    return value.strftime(pattern)


def _same_bubble_chain(current: Message | None, nxt: Message | None) -> bool:
    if current is None or nxt is None:
        return False
    if current.kind not in {"message", "call"} or current.kind != nxt.kind:
        return False
    return (
        current.sender == nxt.sender
        and current.is_outgoing == nxt.is_outgoing
        and current.timestamp.date() == nxt.timestamp.date()
    )


def _render_chapter_xhtml(
    chat: Chat,
    chapter_title: str,
    items: list[tuple[int, Message]],
    media_names: dict[int, str],
    staged_paths: dict[str, Path],
) -> str:
    parts: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" lang="en" xml:lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        f"<title>{html.escape(chapter_title)}</title>\n"
        '<link rel="stylesheet" type="text/css" href="../styles/chat.css"/>\n'
        "</head>\n"
        "<body>\n"
        '<div class="thread">\n'
        f'<h1 class="chapter-title">{html.escape(chapter_title)}</h1>\n'
    ]
    current_date = None
    previous: Message | None = None
    for index, message in items:
        msg_date = message.timestamp.date()
        if msg_date != current_date:
            current_date = msg_date
            parts.append(f'<p class="date-chip">{html.escape(_format_day(message.timestamp))}</p>\n')
            previous = None
        grouped = _same_bubble_chain(previous, message)
        media_name = media_names.get(index)
        staged_path = staged_paths.get(media_name) if media_name else None
        parts.append(_message_xhtml(chat, message, media_name, grouped, staged_path))
        previous = message
    parts.append("</div>\n</body>\n</html>\n")
    return "".join(parts)


def _message_xhtml(
    chat: Chat,
    message: Message,
    media_name: str | None,
    grouped: bool,
    staged_path: Path | None,
) -> str:
    if message.kind == "encryption":
        return (
            '<p class="notice encryption">'
            "Messages and calls are end-to-end encrypted. Only people in this chat "
            "can read, listen to, or share them.</p>\n"
        )
    if message.kind == "system":
        return f'<p class="notice system">{_format_text(message.text or "System message")}</p>\n'
    if message.kind == "call":
        return _call_xhtml(message)

    side = "out" if message.is_outgoing else "in"
    bubble_cls = f"bubble {side}"
    show_name = (
        not message.is_outgoing
        and not grouped
        and len(chat.participants) > 2
        and message.sender
    )
    name_html = f'<div class="sender">{html.escape(message.sender)}</div>' if show_name else ""
    body: list[str] = []
    if message.attachment:
        body.append(_attachment_xhtml(message, media_name, staged_path))
    if message.text.strip():
        body.append(f'<div class="text">{_format_text(message.text)}</div>')
    time_label = html.escape(_format_clock(message.timestamp))
    inner = (
        f"{name_html}{''.join(body)}"
        f'<div class="meta"><span class="time">{time_label}</span></div>'
    )
    return _bubble_block(side, bubble_cls, inner)


def _call_xhtml(message: Message) -> str:
    raw = message.text.strip()
    lowered = raw.casefold()
    missed = lowered.startswith("missed ")
    video = "video call" in lowered
    title = (
        "Missed video call"
        if missed and video
        else ("Missed voice call" if missed else ("Video call" if video else "Voice call"))
    )
    subtitle = "Tap to call back" if missed else (raw.split(",", 1)[1].strip() if "," in raw else "Call")
    side = "out" if message.is_outgoing else "in"
    missed_cls = " missed" if missed else ""
    time_label = html.escape(_format_clock(message.timestamp))
    inner = (
        f'<div class="call-title">{html.escape(title)}</div>'
        f'<div class="call-sub">{html.escape(subtitle)}</div>'
        f'<div class="meta"><span class="time">{time_label}</span></div>'
    )
    return _bubble_block(side, f"bubble {side} call{missed_cls}", inner)


def _bubble_block(side: str, bubble_cls: str, inner: str) -> str:
    return f'<div class="row {side}"><div class="{bubble_cls}">{inner}</div></div>\n'


def _attachment_xhtml(
    message: Message,
    media_name: str | None,
    staged_path: Path | None,
) -> str:
    attachment = message.attachment
    assert attachment is not None
    kind = attachment.media_type
    if kind not in _EMBEDDABLE_MEDIA_TYPES:
        label = {"document": "DOCUMENT", "archive": "ARCHIVE", "file": "FILE"}.get(kind, kind.upper())
        note = "" if attachment.available else '<div class="file-note">Media not included in export</div>'
        return (
            f'<div class="file"><div class="file-kind">{html.escape(label)}</div>'
            f'<div class="file-name">{html.escape(attachment.display_name)}</div>{note}</div>'
        )
    href = f"../media/{html.escape(media_name, quote=True)}" if media_name else ""
    if not media_name:
        return (
            f'<div class="file"><div class="file-kind">{html.escape(kind.upper())}</div>'
            f'<div class="file-name">{html.escape(attachment.display_name)}</div>'
            '<div class="file-note">Media not included in export</div></div>'
        )
    if kind == "image":
        return (
            f'<div class="media"><img src="{href}" width="300" '
            f'alt="{html.escape(attachment.display_name, quote=True)}"/></div>'
        )
    if kind == "video":
        return (
            f'<div class="media"><video controls="controls" playsinline="playsinline" '
            f'preload="metadata" src="{href}">'
            f'<a href="{href}">{html.escape(attachment.display_name)}</a>'
            "</video></div>"
        )
    audio_path = staged_path or attachment.path
    duration = audio_duration(audio_path) if audio_path is not None else "--:--"
    return (
        '<div class="audio">'
        f'<audio controls="controls" preload="metadata" src="{href}">'
        f'<a href="{href}">{html.escape(attachment.display_name)}</a>'
        "</audio>"
        f'<div class="audio-duration">Voice note · {html.escape(duration)}</div>'
        "</div>"
    )


def _format_text(text: str) -> str:
    pieces: list[str] = []
    cursor = 0
    for match in _URL_PATTERN.finditer(text):
        if match.start() > cursor:
            pieces.append(_multiline(text[cursor : match.start()]))
        url = match.group()
        pieces.append(f'<a class="link" href="{html.escape(url, quote=True)}">{html.escape(url)}</a>')
        cursor = match.end()
    if cursor < len(text):
        pieces.append(_multiline(text[cursor:]))
    return "".join(pieces)


def _multiline(text: str) -> str:
    return html.escape(text).replace("\n", "<br/>")


def _build_cover_png(
    title: str,
    date_span: str,
    message_count: int,
    wallpaper_path: Path,
) -> bytes:
    width, height = 1000, 1500
    canvas = Image.new("RGB", (width, height), (11, 20, 26))
    if wallpaper_path.is_file():
        try:
            with Image.open(wallpaper_path) as tile:
                tile_rgba = tile.convert("RGBA")
                base = Image.new("RGBA", (width, height), (11, 20, 26, 255))
                for y in range(0, height, tile_rgba.height):
                    for x in range(0, width, tile_rgba.width):
                        base.alpha_composite(tile_rgba, (x, y))
            overlay = Image.new("RGBA", (width, height), (11, 20, 26, 175))
            canvas = Image.alpha_composite(base, overlay).convert("RGB")
        except OSError:
            pass

    draw = ImageDraw.Draw(canvas)
    # Accent bar & centered avatar circle
    draw.rounded_rectangle([(120, 340), (880, 1140)], radius=48, fill=(17, 27, 33), outline=(37, 211, 102), width=3)
    cx, cy, r = width // 2, 540, 100
    draw.ellipse([(cx - r, cy - r), (cx + r, cy + r)], fill=(0, 92, 75))

    title_font = _load_cover_font(64, bold=True)
    initial_font = _load_cover_font(92, bold=True)
    sub_font = _load_cover_font(34, bold=False)

    initial = next((ch.upper() for ch in title if ch.isalnum()), "W")
    _draw_centered(draw, cx, cy, initial, initial_font, (242, 242, 247))
    _draw_centered(draw, cx, 760, title[:28], title_font, (242, 242, 247))
    if date_span:
        _draw_centered(draw, cx, 860, date_span, sub_font, (142, 142, 147))
    _draw_centered(draw, cx, 930, f"{message_count:,} messages", sub_font, (37, 211, 102))

    buf = io.BytesIO()
    canvas.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _load_cover_font(size: int, *, bold: bool) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    names = ("segoeuib.ttf", "arialbd.ttf") if bold else ("segoeui.ttf", "arial.ttf")
    for name in names:
        candidate = windows / name
        if candidate.is_file():
            try:
                return ImageFont.truetype(str(candidate), size)
            except OSError:
                continue
    return ImageFont.load_default()


def _draw_centered(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int],
) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    draw.text((x - w / 2, y - h / 2), text, font=font, fill=fill)


def _cover_xhtml(title: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" lang="en" xml:lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        f"<title>{html.escape(title)}</title>\n"
        '<link rel="stylesheet" type="text/css" href="styles/chat.css"/>\n'
        "</head>\n"
        '<body class="cover-body">\n'
        '<div class="cover-wrap">\n'
        f'<img class="cover-img" src="images/cover.png" alt="{html.escape(title, quote=True)}"/>\n'
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )


def _nav_xhtml(title: str, chapters: list[tuple[str, str, str]]) -> str:
    grouped = _group_toc(chapters)
    month_blocks: list[str] = []
    for month, entries in grouped:
        links = "\n".join(
            f'        <li><a href="{html.escape(href, quote=True)}">{html.escape(label)}</a></li>'
            for _cid, href, label in entries
        )
        month_blocks.append(
            f"      <li>\n"
            f"        <span>{html.escape(month)}</span>\n"
            f"        <ol>\n{links}\n        </ol>\n"
            f"      </li>"
        )
    items = "\n".join(month_blocks)
    first_href = chapters[0][1] if chapters else "cover.xhtml"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" lang="en" xml:lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        f"<title>{html.escape(title)} — Contents</title>\n"
        '<link rel="stylesheet" type="text/css" href="styles/chat.css"/>\n'
        "</head>\n"
        "<body>\n"
        '<nav epub:type="toc" id="toc">\n'
        "  <h1>Contents</h1>\n"
        "  <ol>\n"
        f"{items}\n"
        "  </ol>\n"
        "</nav>\n"
        '<nav epub:type="landmarks" hidden="hidden">\n'
        "  <ol>\n"
        '    <li><a epub:type="cover" href="cover.xhtml">Cover</a></li>\n'
        '    <li><a epub:type="toc" href="nav.xhtml">Contents</a></li>\n'
        f'    <li><a epub:type="bodymatter" href="{html.escape(first_href, quote=True)}">Chat</a></li>\n'
        "  </ol>\n"
        "</nav>\n"
        "</body>\n"
        "</html>\n"
    )


def _group_toc(
    chapters: list[tuple[str, str, str]],
) -> list[tuple[str, list[tuple[str, str, str]]]]:
    grouped: list[tuple[str, list[tuple[str, str, str]]]] = []
    current_month = ""
    current_items: list[tuple[str, str, str]] = []
    for entry in chapters:
        month = _month_heading(entry[0], entry[1])
        if month != current_month:
            if current_items:
                grouped.append((current_month, current_items))
            current_month = month
            current_items = []
        current_items.append(entry)
    if current_items:
        grouped.append((current_month, current_items))
    return grouped


def _month_heading(chap_id: str, href: str = "") -> str:
    match = re.search(r"(\d{4})-W(\d{2})", f"{chap_id} {href}")
    if not match:
        return "Chat"
    year, week = int(match.group(1)), int(match.group(2))
    jan4 = date(year, 1, 4)
    monday = jan4 - timedelta(days=jan4.weekday()) + timedelta(weeks=week - 1)
    return monday.strftime("%B %Y")


def _content_opf(
    *,
    book_id: str,
    title: str,
    modified: str,
    chapters: list[tuple[str, str, str]],
    media_items: list[tuple[str, str, str]],
) -> str:
    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="css" href="styles/chat.css" media-type="text/css"/>',
        '    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>',
        '    <item id="cover-image" href="images/cover.png" media-type="image/png" properties="cover-image"/>',
    ]
    for cid, href, _label in chapters:
        manifest_lines.append(
            f'    <item id="{html.escape(cid, quote=True)}" '
            f'href="{html.escape(href, quote=True)}" media-type="application/xhtml+xml"/>'
        )
    for mid, href, mtype in media_items:
        manifest_lines.append(
            f'    <item id="{html.escape(mid, quote=True)}" '
            f'href="{html.escape(href, quote=True)}" media-type="{html.escape(mtype, quote=True)}"/>'
        )
    spine_lines = [
        '    <itemref idref="cover"/>',
        '    <itemref idref="nav"/>',
    ]
    for cid, _href, _label in chapters:
        spine_lines.append(f'    <itemref idref="{html.escape(cid, quote=True)}"/>')
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">{html.escape(book_id)}</dc:identifier>\n'
        f"    <dc:title>{html.escape(title)}</dc:title>\n"
        "    <dc:language>en</dc:language>\n"
        f'    <meta property="dcterms:modified">{html.escape(modified)}</meta>\n'
        '    <meta name="cover" content="cover-image"/>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_lines)
        + "\n  </manifest>\n"
        '  <spine toc="ncx">\n'
        + "\n".join(spine_lines)
        + "\n  </spine>\n"
        "</package>\n"
    )


def _toc_ncx(book_id: str, title: str, chapters: list[tuple[str, str, str]]) -> str:
    points: list[str] = [
        '    <navPoint id="navpoint-toc" playOrder="1">\n'
        "      <navLabel><text>Contents</text></navLabel>\n"
        '      <content src="nav.xhtml"/>\n'
        "    </navPoint>"
    ]
    order = 1
    for month, entries in _group_toc(chapters):
        order += 1
        month_start = order
        children: list[str] = []
        first_href = entries[0][1]
        for _cid, href, label in entries:
            order += 1
            children.append(
                f'      <navPoint id="navpoint-{order}" playOrder="{order}">\n'
                f"        <navLabel><text>{html.escape(label)}</text></navLabel>\n"
                f'        <content src="{html.escape(href, quote=True)}"/>\n'
                "      </navPoint>"
            )
        points.append(
            f'    <navPoint id="navpoint-{month_start}" playOrder="{month_start}">\n'
            f"      <navLabel><text>{html.escape(month)}</text></navLabel>\n"
            f'      <content src="{html.escape(first_href, quote=True)}"/>\n'
            + "\n".join(children)
            + "\n    </navPoint>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{html.escape(book_id, quote=True)}"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        "  </head>\n"
        f"  <docTitle><text>{html.escape(title)}</text></docTitle>\n"
        "  <navMap>\n"
        + "\n".join(points)
        + "\n  </navMap>\n"
        "</ncx>\n"
    )


_CONTAINER_XML = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

_EPUB_CSS = """
body {
  font-family: sans-serif;
  font-size: 0.84em;
  line-height: 1.25;
}
.cover-body {
  text-align: center;
}
.cover-img {
  max-width: 100%;
  height: auto;
}
.chapter-title {
  text-align: center;
  font-size: 1.1em;
  margin: 0 0 10px 0;
}
.date-chip, .notice {
  text-align: center;
  font-size: 0.82em;
  margin: 8px 10%;
  padding: 3px 8px;
  background-image: -webkit-linear-gradient(rgba(142, 142, 147, 0.18), rgba(142, 142, 147, 0.18));
  background-image: linear-gradient(rgba(142, 142, 147, 0.18), rgba(142, 142, 147, 0.18));
  border: 1px solid rgba(142, 142, 147, 0.35);
  border-radius: 10px;
}
.notice.encryption {
  text-align: left;
}
.row {
  margin: 4px 0;
}
.bubble {
  display: block;
  width: -webkit-fit-content;
  width: fit-content;
  max-width: 82%;
  box-sizing: border-box;
  overflow-wrap: break-word;
  word-wrap: break-word;
  padding: 5px 10px;
  border: 1px solid rgba(160, 160, 165, 0.38);
  border-radius: 14px;
}
.row.in .bubble {
  margin-right: auto;
  background-image: -webkit-linear-gradient(rgba(160, 160, 165, 0.24), rgba(160, 160, 165, 0.24));
  background-image: linear-gradient(rgba(160, 160, 165, 0.24), rgba(160, 160, 165, 0.24));
}
.row.out .bubble {
  margin-left: auto;
  background-image: -webkit-linear-gradient(rgba(37, 211, 102, 0.26), rgba(37, 211, 102, 0.26));
  background-image: linear-gradient(rgba(37, 211, 102, 0.26), rgba(37, 211, 102, 0.26));
  border-color: rgba(37, 211, 102, 0.45);
}
.sender {
  font-size: 0.88em;
  font-weight: bold;
  margin-bottom: 1px;
}
.meta {
  text-align: right;
  font-size: 0.72em;
  margin-top: 1px;
}
.media img, .media video {
  max-width: 100%;
  height: auto;
  border-radius: 8px;
}
.audio-duration, .file-kind, .file-note, .call-sub {
  font-size: 0.82em;
}
"""
