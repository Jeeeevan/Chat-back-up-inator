from __future__ import annotations

import html
import os
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path

from .media import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, audio_duration
from .models import Attachment, Chat, Message

_URL_PATTERN = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def render_chat_html_zip(
    chat: Chat,
    output_path: Path,
    wallpaper_path: Path,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Write a WhatsApp-style HTML archive containing index.html and media."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    aliases = _media_aliases(chat)
    names = {index: name for index, (name, _path) in aliases.items()}
    staging = output_path.parent.resolve()
    with tempfile.TemporaryDirectory(prefix="whatsapp-html-", dir=str(staging)) as temp:
        folder = Path(temp) / _archive_root_name(chat, output_path)
        _write_chat_folder(chat, folder, wallpaper_path, names, progress, copy_media=False)
        _zip_html_package(folder, aliases, wallpaper_path, output_path)


def render_chat_html_folder(
    chat: Chat,
    folder: Path,
    wallpaper_path: Path,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    aliases = _media_aliases(chat)
    names = {index: name for index, (name, _path) in aliases.items()}
    _write_chat_folder(chat, folder, wallpaper_path, names, progress, copy_media=True, aliases=aliases)
    return folder / "index.html"


def _archive_root_name(chat: Chat, output_path: Path) -> str:
    stem = output_path.stem.removesuffix(".html")
    name = _UNSAFE_NAME.sub("-", stem or chat.title).strip("-")
    return name or "whatsapp-chat"


def _write_chat_folder(
    chat: Chat,
    folder: Path,
    wallpaper_path: Path,
    media_index: dict[int, str],
    progress: Callable[[int, int], None] | None,
    *,
    copy_media: bool,
    aliases: dict[int, tuple[str, Path]] | None = None,
) -> None:
    assets = folder / "assets"
    media_dir = folder / "media"
    assets.mkdir(parents=True, exist_ok=True)
    media_dir.mkdir(parents=True, exist_ok=True)
    if wallpaper_path.is_file():
        shutil.copyfile(wallpaper_path, assets / "wallpaper.png")
    if copy_media:
        for name, source in (aliases or {}).values():
            shutil.copyfile(source, media_dir / name)
    html_path = folder / "index.html"
    total = max(len(chat.messages), 1)
    next_visible = _next_visible_indexes(chat)
    with html_path.open("w", encoding="utf-8", newline="\n") as output:
        output.write(_page_head(chat))
        current_date: date | None = None
        previous: Message | None = None
        for index, message in enumerate(chat.messages):
            if progress and (index % 250 == 0 or index + 1 == total):
                progress(index + 1, total)
            if not message.has_content():
                continue
            if message.timestamp.date() != current_date:
                if current_date is not None:
                    output.write("</section>\n")
                current_date = message.timestamp.date()
                output.write(_date_section_open(current_date))
                previous = None
            grouped = _same_bubble_chain(previous, message)
            next_index = next_visible[index]
            nxt = chat.messages[next_index] if next_index is not None else None
            tailed = not _same_bubble_chain(message, nxt)
            output.write(_message_html(chat, message, media_index.get(index), grouped, tailed))
            previous = message
        if current_date is not None:
            output.write("</section>\n")
        output.write(_page_foot())


def _next_visible_indexes(chat: Chat) -> list[int | None]:
    next_visible: list[int | None] = [None] * len(chat.messages)
    upcoming: int | None = None
    for index in range(len(chat.messages) - 1, -1, -1):
        next_visible[index] = upcoming
        if chat.messages[index].has_content():
            upcoming = index
    return next_visible


def _media_aliases(chat: Chat) -> dict[int, tuple[str, Path]]:
    aliases: dict[int, tuple[str, Path]] = {}
    used: set[str] = set()
    for index, message in enumerate(chat.messages):
        attachment = message.attachment
        if attachment is None or not attachment.available or attachment.path is None:
            continue
        name = _unique_media_name(attachment.path.name, used)
        aliases[index] = (name, attachment.path)
    return aliases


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


def _zip_html_package(
    folder: Path,
    aliases: dict[int, tuple[str, Path]],
    wallpaper_path: Path,
    output_path: Path,
) -> None:
    root_name = folder.name
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        archive.write(folder / "index.html", f"{root_name}/index.html")
        wallpaper = folder / "assets" / "wallpaper.png"
        if wallpaper.is_file():
            archive.write(wallpaper, f"{root_name}/assets/wallpaper.png")
        elif wallpaper_path.is_file():
            archive.write(wallpaper_path, f"{root_name}/assets/wallpaper.png")
        written: set[str] = set()
        for name, source in aliases.values():
            if name in written:
                continue
            written.add(name)
            stored = source.suffix.casefold() in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | {".opus", ".m4a", ".mp3", ".aac"}
            compression = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
            archive.write(source, f"{root_name}/media/{name}", compress_type=compression)


def _page_head(chat: Chat) -> str:
    other = chat.contact_name()
    title = html.escape(other)
    initial = next((character.upper() for character in other if character.isalnum()), "W")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="phone">
<header class="header">
  <div class="status-bar">
    <span class="clock" id="clock">9:41</span>
    <span class="status-icons" aria-hidden="true">{_ICON_SIGNAL}{_ICON_FIVE_G}{_ICON_BATTERY}</span>
  </div>
  <div class="nav">
    <div class="header-left">
      <span class="icon back" aria-hidden="true">{_ICON_BACK}</span>
      <div class="avatar" aria-hidden="true">{html.escape(initial)}</div>
      <div class="name">{html.escape(other)}</div>
    </div>
    <div class="header-actions">
      <span class="pill" aria-hidden="true">{_ICON_VIDEO}</span>
      <span class="pill" aria-hidden="true">{_ICON_CALL}</span>
    </div>
  </div>
</header>
<div class="float-date" id="float-date" aria-hidden="true"></div>
<main class="messages">
<div class="thread">
"""


def _page_foot() -> str:
    return f"""</div>
</main>
<footer class="composer">
  <div class="composer-row">
    <span class="icon plus" aria-hidden="true">{_ICON_PLUS}</span>
    <div class="composer-field">
      <span>Type a message</span>
      <span class="icon sticker" aria-hidden="true">{_ICON_STICKER}</span>
    </div>
    <span class="icon pay" aria-hidden="true">₹</span>
    <span class="icon cam" aria-hidden="true">{_ICON_CAM}</span>
    <span class="mic" aria-hidden="true">{_ICON_MIC}</span>
  </div>
  <div class="home-indicator" aria-hidden="true"></div>
</footer>
</div>
<script>
(function () {{
  var el = document.getElementById("clock");
  if (!el) return;
  function tick() {{
    var now = new Date();
    var hours = now.getHours() % 12 || 12;
    var minutes = String(now.getMinutes()).padStart(2, "0");
    el.textContent = hours + ":" + minutes;
  }}
  tick();
  setInterval(tick, 30000);
}})();
(function () {{
  var scroller = document.querySelector(".messages");
  var header = document.querySelector(".header");
  var floatDate = document.getElementById("float-date");
  var days = document.querySelectorAll(".day");
  if (!scroller || !header || !floatDate || !days.length) return;
  var hideTimer = null;
  var lastLabel = "";
  function place() {{
    floatDate.style.top = (header.offsetHeight + 8) + "px";
  }}
  function labelForView() {{
    var probe = header.getBoundingClientRect().bottom + 12;
    var current = days[0];
    for (var i = 0; i < days.length; i++) {{
      if (days[i].getBoundingClientRect().top <= probe) current = days[i];
      else break;
    }}
    var chip = current.querySelector(".date-chip");
    return chip ? chip.textContent : "";
  }}
  function onScroll() {{
    var label = labelForView();
    if (label && label !== lastLabel) {{
      floatDate.textContent = label;
      lastLabel = label;
    }} else if (label && !floatDate.textContent) {{
      floatDate.textContent = label;
      lastLabel = label;
    }}
    floatDate.classList.add("show");
    if (hideTimer) clearTimeout(hideTimer);
    hideTimer = setTimeout(function () {{
      floatDate.classList.remove("show");
    }}, 5000);
  }}
  place();
  window.addEventListener("resize", place);
  scroller.addEventListener("scroll", onScroll, {{ passive: true }});
}})();
(function () {{
  var scroller = document.querySelector(".messages");
  var phone = document.querySelector(".phone");
  var header = document.querySelector(".header");
  var composer = document.querySelector(".composer");
  if (!scroller || !phone) return;
  var bar = document.createElement("div");
  bar.className = "chat-scroll";
  bar.setAttribute("aria-hidden", "true");
  var thumb = document.createElement("div");
  thumb.className = "chat-scroll-thumb";
  bar.appendChild(thumb);
  phone.appendChild(bar);
  var dragging = false;
  var dragOffset = 0;
  function metrics() {{
    var top = header ? header.offsetHeight + 6 : 8;
    var bottom = composer ? composer.offsetHeight + 6 : 8;
    bar.style.top = top + "px";
    bar.style.bottom = bottom + "px";
    var track = bar.clientHeight;
    var view = scroller.clientHeight;
    var total = scroller.scrollHeight;
    var scrollable = Math.max(total - view, 0);
    var thumbH = total > 0 ? Math.round(track * view / total) : track;
    thumbH = Math.max(40, thumbH);
    if (thumbH > track) thumbH = track;
    return {{ track: track, thumbH: thumbH, scrollable: scrollable, maxTop: Math.max(track - thumbH, 0) }};
  }}
  function paint() {{
    var m = metrics();
    thumb.style.height = m.thumbH + "px";
    var progress = m.scrollable > 0 ? scroller.scrollTop / m.scrollable : 0;
    thumb.style.transform = "translateY(" + Math.round(progress * m.maxTop) + "px)";
    bar.hidden = m.scrollable <= 0;
  }}
  function scrollToThumb(clientY) {{
    var m = metrics();
    var y = clientY - bar.getBoundingClientRect().top - dragOffset;
    var progress = m.maxTop > 0 ? Math.min(1, Math.max(0, y / m.maxTop)) : 0;
    scroller.scrollTop = progress * m.scrollable;
  }}
  scroller.addEventListener("scroll", paint, {{ passive: true }});
  window.addEventListener("resize", paint);
  thumb.addEventListener("pointerdown", function (event) {{
    dragging = true;
    dragOffset = event.clientY - thumb.getBoundingClientRect().top;
    thumb.setPointerCapture(event.pointerId);
    event.preventDefault();
    event.stopPropagation();
  }});
  thumb.addEventListener("pointermove", function (event) {{
    if (!dragging) return;
    scrollToThumb(event.clientY);
  }});
  function endDrag() {{ dragging = false; }}
  thumb.addEventListener("pointerup", endDrag);
  thumb.addEventListener("pointercancel", endDrag);
  bar.addEventListener("pointerdown", function (event) {{
    if (event.target === thumb) return;
    dragOffset = thumb.offsetHeight / 2;
    scrollToThumb(event.clientY);
  }});
  paint();
}})();
</script>
</body>
</html>
"""


def _format_clock(value) -> str:
    pattern = "%-I:%M %p" if os.name != "nt" else "%#I:%M %p"
    return value.strftime(pattern)


def _date_section_open(value: date) -> str:
    label = value.strftime("%-d %B %Y") if os.name != "nt" else value.strftime("%#d %B %Y")
    return (
        f'<section class="day" data-date="{value.isoformat()}">'
        f'<div class="date-chip">{html.escape(label)}</div>\n'
    )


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


def _message_html(
    chat: Chat,
    message: Message,
    media_name: str | None,
    grouped: bool,
    tailed: bool,
) -> str:
    if message.kind == "encryption":
        return (
            '<div class="notice encryption">'
            '<span class="lock">🔒</span>'
            "<span>Messages and calls are end-to-end encrypted. Only people in this chat "
            "can read, listen to, or share them.</span></div>\n"
        )
    if message.kind == "call":
        return _call_html(message, grouped, tailed)
    if message.kind == "system":
        return f'<div class="notice system">{_format_text(message.text or "System message")}</div>\n'

    side = "out" if message.is_outgoing else "in"
    classes = ["row", side]
    if tailed:
        classes.append("tail")
    if grouped:
        classes.append("grouped")
    show_name = (
        not message.is_outgoing
        and not grouped
        and len(chat.participants) > 2
        and message.sender
    )
    name_html = (
        f'<div class="sender">{html.escape(message.sender)}</div>' if show_name else ""
    )
    body = []
    if message.attachment:
        body.append(_attachment_html(message, media_name))
    if message.text.strip():
        body.append(f'<div class="text">{_format_text(message.text)}</div>')
    if not body:
        body.append('<div class="text empty"></div>')
    time_label = html.escape(_format_clock(message.timestamp))
    ticks = _TICKS if message.is_outgoing else ""
    tail_svg = _TAIL_SVG if tailed else ""
    bubble_classes = f"bubble {side}" + (" tailed" if tailed else "")
    return (
        f'<div class="{" ".join(classes)}">'
        f'<div class="{bubble_classes}">'
        f"{name_html}{''.join(body)}"
        f'<div class="meta"><span class="time">{time_label}</span>{ticks}</div>'
        f"{tail_svg}"
        "</div></div>\n"
    )


def _call_html(message: Message, grouped: bool, tailed: bool) -> str:
    raw = message.text.strip()
    lowered = raw.casefold()
    missed = lowered.startswith("missed ")
    video = "video call" in lowered
    title = "Missed video call" if missed and video else (
        "Missed voice call" if missed else ("Video call" if video else "Voice call")
    )
    subtitle = "Tap to call back" if missed else (raw.split(",", 1)[1].strip() if "," in raw else "Call")
    side = "out" if message.is_outgoing else "in"
    icon = "📹" if video else "📞"
    missed_class = " missed" if missed else ""
    row_classes = f"row {side}"
    if tailed:
        row_classes += " tail"
    if grouped:
        row_classes += " grouped"
    bubble_classes = f"bubble {side} call{missed_class}"
    if tailed:
        bubble_classes += " tailed"
    tail_svg = _TAIL_SVG if tailed else ""
    return (
        f'<div class="{row_classes}"><div class="{bubble_classes}">'
        f'<div class="call-icon">{icon}</div>'
        f'<div class="call-copy"><div class="call-title">{html.escape(title)}</div>'
        f'<div class="call-sub">{html.escape(subtitle)}</div></div>'
        f'<div class="meta"><span class="time">{html.escape(_format_clock(message.timestamp))}</span></div>'
        f"{tail_svg}"
        "</div></div>\n"
    )


def _attachment_html(message: Message, media_name: str | None) -> str:
    attachment = message.attachment
    assert attachment is not None
    kind = attachment.media_type
    href = f"media/{html.escape(media_name, quote=True)}" if media_name else ""
    if not media_name:
        return (
            f'<div class="file missing"><div class="file-kind">{html.escape(kind.upper())}</div>'
            f'<div class="file-name">{html.escape(attachment.display_name)}</div>'
            "<div class=\"file-note\">Media not included in export</div></div>"
        )
    if kind == "image":
        return (
            f'<a class="media image" href="{href}" target="_blank" rel="noopener">'
            f'<img src="{href}" alt="{html.escape(attachment.display_name)}" loading="lazy"></a>'
        )
    if kind == "video":
        return (
            f'<div class="media video"><video controls playsinline preload="metadata" src="{href}">'
            f'<a href="{href}">Open video</a></video></div>'
        )
    if kind == "audio":
        duration = audio_duration(attachment.path) if attachment.path else "--:--"
        initial = next(
            (character.upper() for character in (message.sender or "?") if character.isalnum()),
            "A",
        )
        return (
            f'<div class="audio">'
            f'<div class="audio-avatar">{html.escape(initial)}</div>'
            f'<audio controls preload="metadata" src="{href}"></audio>'
            f'<div class="audio-duration">{html.escape(duration)}</div></div>'
        )
    label = {
        "document": "DOCUMENT",
        "archive": "ARCHIVE",
        "file": "FILE",
    }.get(kind, kind.upper())
    return (
        f'<a class="file" href="{href}" download="{html.escape(attachment.display_name, quote=True)}">'
        f'<div class="file-kind">{html.escape(label)}</div>'
        f'<div class="file-name">{html.escape(attachment.display_name)}</div>'
        "<div class=\"file-note\">Tap to open or download</div></a>"
    )


def _format_text(text: str) -> str:
    pieces: list[str] = []
    cursor = 0
    for match in _URL_PATTERN.finditer(text):
        if match.start() > cursor:
            pieces.append(_multiline(text[cursor : match.start()]))
        url = match.group()
        pieces.append(
            f'<a class="link" href="{html.escape(url, quote=True)}" target="_blank" rel="noopener">'
            f"{html.escape(url)}</a>"
        )
        cursor = match.end()
    if cursor < len(text):
        pieces.append(_multiline(text[cursor:]))
    return "".join(pieces) or ""


def _multiline(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


# WhatsApp tail: small right-triangle on a slightly flattened bottom corner.
_TAIL_SVG = (
    '<svg class="tail-mark" viewBox="0 0 7 9" width="7" height="9" aria-hidden="true">'
    '<path d="M0 0L7 9H0Z"/></svg>'
)
_TICKS = (
    '<span class="ticks" aria-hidden="true">'
    '<svg viewBox="0 0 16 11">'
    '<path fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" d="M1 6.1 4.2 9.2 10.4 1.8"/>'
    '<path fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" d="M5.4 6.1 8.6 9.2 14.8 1.8"/>'
    '</svg></span>'
)
_ICON_BACK = """<svg viewBox="0 0 24 24"><path fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="M14.5 5 7 12.5 14.5 20"/></svg>"""
_ICON_VIDEO = """<svg viewBox="0 0 24 24"><rect x="2.5" y="6.5" width="13.5" height="11" rx="2.4" fill="none" stroke="currentColor" stroke-width="1.8"/><path fill="currentColor" d="M17.2 10.2 22 7.6v8.8l-4.8-2.6z"/></svg>"""
_ICON_CALL = """<svg viewBox="0 0 24 24"><path fill="currentColor" d="M7.1 3.6c.4-.4 1.1-.4 1.5 0l1.7 1.7c.4.4.5 1 .2 1.5L9.4 9.2c1.5 2.4 3.3 4.1 5.6 5.5l2.3-1.1c.5-.3 1.1-.2 1.5.2l1.7 1.7c.4.4.4 1.1 0 1.5l-1.3 1.3c-.7.7-1.7 1-2.7.7C11.4 16.8 7.3 12.8 5.1 7.6c-.3-1 0-2 .7-2.7z"/></svg>"""
_ICON_PLUS = """<svg viewBox="0 0 24 24"><path fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" d="M12 5v14M5 12h14"/></svg>"""
_ICON_STICKER = """<svg viewBox="0 0 24 24"><rect x="3.5" y="3.5" width="17" height="17" rx="4" fill="none" stroke="currentColor" stroke-width="1.7"/><circle cx="9" cy="10" r="1.1" fill="currentColor"/><circle cx="15" cy="10" r="1.1" fill="currentColor"/><path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" d="M8.2 14.4c1.2 1.4 2.4 2 3.8 2s2.6-.6 3.8-2"/></svg>"""
_ICON_CAM = """<svg viewBox="0 0 24 24"><path fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" d="M4 8.2h3.1l1.4-2.4h7l1.4 2.4H20a1.6 1.6 0 0 1 1.6 1.6v8.4A1.6 1.6 0 0 1 20 20H4a1.6 1.6 0 0 1-1.6-1.6V9.8A1.6 1.6 0 0 1 4 8.2z"/><circle cx="12" cy="13.6" r="3.3" fill="none" stroke="currentColor" stroke-width="1.7"/></svg>"""
_ICON_MIC = """<svg viewBox="0 0 24 24"><rect x="9" y="3.5" width="6" height="10" rx="3" fill="currentColor"/><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M6.5 11.5a5.5 5.5 0 0 0 11 0M12 17v3.2"/></svg>"""
_ICON_SIGNAL = """<svg class="signal" viewBox="0 0 18 12"><rect x="0" y="8" width="3" height="4" rx="0.6" fill="currentColor"/><rect x="5" y="5.5" width="3" height="6.5" rx="0.6" fill="currentColor"/><rect x="10" y="3" width="3" height="9" rx="0.6" fill="currentColor"/><rect x="15" y="0" width="3" height="12" rx="0.6" fill="currentColor"/></svg>"""
_ICON_FIVE_G = """<span class="five-g">5G</span>"""
_ICON_BATTERY = """<svg class="battery" viewBox="0 0 27 13"><rect x="0.7" y="0.7" width="23" height="11.6" rx="2.4" fill="none" stroke="currentColor" stroke-width="1.3"/><rect x="2.4" y="2.4" width="18.4" height="8.2" rx="1.2" fill="currentColor"/><path fill="currentColor" d="M25.2 4.2h1.1c.6 0 1 .4 1 1v2.6c0 .6-.4 1-1 1h-1.1z"/></svg>"""

_CSS = """
:root {
  --bg: #0b141a;
  --frost: rgba(18, 18, 20, 0.78);
  --in: #2a2a2e;
  --out: #005c4b;
  --field: #2c2c2e;
  --text: #f2f2f7;
  --muted: #8e8e93;
  --link: #64d2ff;
  --accent: #25d366;
  --chip: rgba(44, 44, 46, 0.92);
  --notice: #ffd166;
  --missed: #f15c6d;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  height: 100%;
  height: 100dvh;
  overflow: hidden;
  background: #000;
  color: var(--text);
  font: 17px/1.29 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", "Segoe UI", Roboto, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.phone {
  position: relative;
  width: 100%;
  max-width: 430px;
  height: 100%;
  height: 100dvh;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  background: var(--bg);
  overflow: hidden;
}
.header, .composer {
  position: absolute;
  left: 0;
  right: 0;
  z-index: 4;
  background: var(--frost);
  -webkit-backdrop-filter: blur(28px) saturate(1.4);
  backdrop-filter: blur(28px) saturate(1.4);
}
.header {
  top: 0;
  padding: calc(4px + env(safe-area-inset-top)) 12px 10px;
}
.status-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 22px;
  padding: 0 8px 6px 14px;
  font-weight: 600;
  font-size: 16px;
  letter-spacing: -0.2px;
}
.status-icons {
  display: flex;
  align-items: center;
  gap: 5px;
  color: #f2f2f7;
}
.status-icons .signal { width: 18px; height: 12px; }
.status-icons .five-g { font-size: 12px; font-weight: 700; letter-spacing: 0.2px; }
.status-icons .battery { width: 27px; height: 13px; }
.nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.header-left, .header-actions { display: flex; align-items: center; }
.header-left { gap: 4px; min-width: 0; }
.header-actions { gap: 8px; flex: 0 0 auto; }
.avatar {
  width: 36px; height: 36px; border-radius: 50%;
  background: #3a3a3c; display: grid; place-items: center;
  font-weight: 600; font-size: 15px; color: #d1d1d6;
}
.name {
  font-weight: 600;
  font-size: 17px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding-left: 4px;
}
.icon { width: 24px; height: 24px; color: #f2f2f7; display: inline-flex; }
.icon svg { width: 24px; height: 24px; }
.back { width: 22px; color: #f2f2f7; }
.back svg { width: 22px; height: 28px; }
.pill {
  width: 44px; height: 32px; border-radius: 16px;
  background: rgba(255, 255, 255, 0.12);
  color: #f2f2f7;
  display: grid; place-items: center;
}
.pill svg { width: 20px; height: 20px; }
.messages {
  flex: 1;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: scroll;
  background: var(--bg);
  scrollbar-width: none;
}
.messages::-webkit-scrollbar { width: 0; height: 0; }
.chat-scroll {
  position: absolute;
  right: 3px;
  z-index: 5;
  width: 8px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.22);
}
.chat-scroll[hidden] { display: none; }
.chat-scroll-thumb {
  position: absolute;
  left: 0;
  width: 100%;
  border-radius: 6px;
  background: #f2f2f7;
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.35);
}
.thread {
  position: relative;
  z-index: 1;
  min-height: 100%;
  padding: 108px 8px 96px;
  background-color: var(--bg);
  background-image:
    linear-gradient(rgba(11, 20, 26, 0.55), rgba(11, 20, 26, 0.55)),
    url("assets/wallpaper.png");
  background-repeat: no-repeat, repeat;
  background-size: 100% 100%, 180px auto;
}
.day {
  position: relative;
  z-index: 1;
  content-visibility: auto;
  contain-intrinsic-size: auto 700px;
}
.date-chip, .notice, .float-date {
  width: fit-content;
  max-width: 86%;
  margin: 10px auto;
  padding: 5px 12px;
  border-radius: 12px;
  background: var(--chip);
  color: #d1d1d6;
  font-size: 12px;
  font-weight: 500;
  text-align: center;
}
.float-date {
  position: absolute;
  left: 50%;
  top: 88px;
  z-index: 3;
  margin: 0;
  transform: translateX(-50%);
  pointer-events: none;
  white-space: nowrap;
  opacity: 0;
  visibility: hidden;
  transition: opacity 0.45s ease, visibility 0s linear 0.45s;
}
.float-date.show {
  opacity: 1;
  visibility: visible;
  transition: opacity 0.45s ease, visibility 0s;
}
.notice.encryption {
  color: var(--notice);
  display: flex;
  gap: 8px;
  align-items: flex-start;
  text-align: left;
  line-height: 1.4;
}
.row {
  display: flex;
  margin: 2px 6px 3px;
  position: relative;
  z-index: 1;
}
.row.grouped { margin-top: 2px; }
.row.in { justify-content: flex-start; }
.row.out { justify-content: flex-end; }
.bubble {
  width: fit-content;
  max-width: 78%;
  padding: 7px 12px 6px;
  border-radius: 16px;
  position: relative;
  overflow: visible;
}
.bubble.in { background: var(--in); }
.bubble.out { background: var(--out); }
.bubble.in.tailed { border-bottom-left-radius: 4px; }
.bubble.out.tailed { border-bottom-right-radius: 4px; }
.tail-mark {
  position: absolute;
  bottom: 0;
  width: 7px;
  height: 9px;
  display: block;
  pointer-events: none;
  overflow: visible;
}
.bubble.in > .tail-mark {
  left: -6px;
  transform: scaleX(-1);
  fill: var(--in);
}
.bubble.out > .tail-mark {
  right: -6px;
  fill: var(--out);
}
.sender { color: #64d2ff; font-size: 13px; font-weight: 600; margin-bottom: 2px; }
.text { display: inline; white-space: pre-wrap; overflow-wrap: anywhere; }
.text.empty { display: none; }
.link { color: var(--link); text-decoration: none; }
.meta {
  float: right;
  display: flex;
  align-items: center;
  gap: 3px;
  margin: 6px 0 -1px 10px;
  color: #ffffff8c;
  font-size: 11px;
  position: relative;
  top: 4px;
}
.bubble::after {
  content: "";
  display: table;
  clear: both;
}
.ticks {
  color: #ffffffb3;
  width: 16px;
  height: 11px;
  display: inline-flex;
}
.ticks svg { width: 16px; height: 11px; }
.media { display: block; margin: 1px 0 4px; }
.media img, .media video {
  display: block;
  max-width: min(280px, 72vw);
  max-height: 360px;
  width: auto;
  height: auto;
  border-radius: 12px;
  background: #0003;
}
.audio {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 230px;
  padding: 4px 2px 2px;
}
.audio-avatar {
  width: 48px; height: 48px; border-radius: 50%;
  background: #1a4d7a; display: grid; place-items: center;
  font-size: 20px; font-weight: 700; flex: 0 0 auto;
}
.audio audio { width: 150px; height: 32px; }
.audio-duration { color: var(--muted); font-size: 12px; }
.file {
  display: block;
  min-width: 210px;
  padding: 10px 12px;
  margin-bottom: 4px;
  border-radius: 12px;
  background: #00000022;
  color: inherit;
  text-decoration: none;
}
.file-kind { color: var(--muted); font-size: 11px; letter-spacing: .04em; }
.file-name { margin: 4px 0; overflow-wrap: anywhere; }
.file-note { color: var(--muted); font-size: 12px; }
.call { display: grid; grid-template-columns: 42px 1fr; gap: 8px; min-width: 230px; align-items: center; }
.call-icon {
  width: 42px; height: 42px; border-radius: 50%;
  background: #0006; display: grid; place-items: center; font-size: 18px;
}
.call.missed .call-title { color: var(--missed); }
.call-title { font-weight: 600; }
.call-sub { color: var(--muted); font-size: 13px; }
.composer {
  bottom: 0;
  padding: 8px 10px 0;
}
.composer-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.plus, .cam { color: #f2f2f7; width: 28px; height: 28px; }
.plus svg, .cam svg { width: 28px; height: 28px; }
.pay {
  width: 28px; height: 28px; color: #f2f2f7;
  display: grid; place-items: center;
  font-size: 22px; font-weight: 500; line-height: 1;
}
.composer-field {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  background: var(--field);
  border-radius: 20px;
  padding: 8px 10px 8px 14px;
  color: #8e8e93;
  font-size: 17px;
}
.sticker { color: #8e8e93; width: 26px; height: 26px; }
.sticker svg { width: 26px; height: 26px; }
.mic {
  width: 34px; height: 34px; border-radius: 50%;
  background: var(--accent); color: #fff;
  display: grid; place-items: center; flex: 0 0 auto;
}
.mic svg { width: 18px; height: 18px; }
.home-indicator {
  width: 134px;
  height: 5px;
  border-radius: 100px;
  background: #f2f2f7;
  margin: 10px auto calc(6px + env(safe-area-inset-bottom));
}
"""
