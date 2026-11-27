from __future__ import annotations

import re
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from .media import classify_media
from .models import Attachment, Chat, Message

_IOS_LINE = re.compile(
    r"^\[(?P<date>\d{1,4}[./-]\d{1,2}[./-]\d{1,4}),?\s+"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?[Mm]\.?)?)\]\s*"
    r"(?:-\s*)?(?P<body>.*)$"
)
_ANDROID_LINE = re.compile(
    r"^(?P<date>\d{1,4}[./-]\d{1,2}[./-]\d{1,4}),?\s+"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?[Mm]\.?)?)\s+-\s+"
    r"(?P<body>.*)$"
)
_ATTACHED = re.compile(r"<attached:\s*(?P<name>[^>]+)>", re.IGNORECASE)
_FILE_ATTACHED = re.compile(
    r"(?P<name>[^\r\n]+?\.[A-Za-z0-9]{1,10})\s+\((?:file\s+)?attached\)",
    re.IGNORECASE,
)
_OMITTED = re.compile(
    r"(?:(?P<name>[^\r\n]+?\.[A-Za-z0-9]{1,10})\s+)?"
    r"(?P<type>image|video|audio|document|sticker|GIF)?\s*omitted",
    re.IGNORECASE,
)
_CALL_EVENT = re.compile(
    r"^(?:missed\s+)?(?:voice|video)\s+call(?:,\s*.+)?$",
    re.IGNORECASE,
)
_ENCRYPTION_NOTICE = re.compile(
    r"^messages and calls are end-to-end encrypted\.\s*"
    r"only people in this chat can read, listen to, or share them\.?(?:\s*learn more)?$",
    re.IGNORECASE,
)
_INVISIBLE = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"), None)


def find_chat_file(root: Path) -> Path:
    candidates = [path for path in root.rglob("*.txt") if path.is_file()]
    if not candidates:
        raise FileNotFoundError("No chat TXT file was found in the export")

    def score(path: Path) -> tuple[int, int]:
        name = path.name.casefold()
        preferred = int(name == "_chat.txt") * 4 + int("whatsapp chat" in name) * 3 + int("chat" in name)
        return preferred, path.stat().st_size

    return max(candidates, key=score)


def parse_export(root: Path, chat_file: Path | None = None) -> Chat:
    chat_file = chat_file or find_chat_file(root)
    text = _read_text(chat_file)
    media_index = _build_media_index(root, exclude=chat_file)
    return _parse_chat_text(
        text,
        media_index=media_index,
        member_index=None,
        source_name=chat_file.name,
        title=_title_from_filename(chat_file),
    )


def parse_zip_export(
    archive: zipfile.ZipFile,
    members: list[zipfile.ZipInfo],
) -> Chat:
    """Parse a WhatsApp export directly from an open ZipFile without extracting media."""
    txt_members = [m for m in members if not m.is_dir() and m.filename.casefold().endswith(".txt")]
    if not txt_members:
        raise FileNotFoundError("No chat TXT file was found in the export")

    def score(member: zipfile.ZipInfo) -> tuple[int, int]:
        name = PurePosixPath(member.filename.replace("\\", "/")).name.casefold()
        preferred = int(name == "_chat.txt") * 4 + int("whatsapp chat" in name) * 3 + int("chat" in name)
        return preferred, member.file_size

    chat_member = max(txt_members, key=score)
    text = _decode_bytes(archive.read(chat_member))
    member_index = _build_zip_media_index(members, exclude=chat_member.filename)
    chat_name = PurePosixPath(chat_member.filename.replace("\\", "/")).name
    return _parse_chat_text(
        text,
        media_index=None,
        member_index=member_index,
        source_name=chat_name,
        title=_title_from_filename(Path(chat_name)),
    )


def _parse_chat_text(
    text: str,
    *,
    media_index: dict[str, Path] | None,
    member_index: dict[str, str] | None,
    source_name: str,
    title: str,
) -> Chat:
    date_orders = _detect_date_orders(text)
    messages: list[Message] = []
    current: Message | None = None

    for raw_line in text.splitlines():
        line = raw_line.translate(_INVISIBLE)
        match = _IOS_LINE.match(line) or _ANDROID_LINE.match(line)
        if match:
            if current is not None:
                _finalize_message(current, media_index, member_index)
                messages.append(current)
            style = "ios" if line.startswith("[") else "android"
            timestamp = _parse_timestamp(match["date"], match["time"], date_orders[style])
            sender, body = _split_sender(match["body"])
            current = Message(timestamp=timestamp, sender=sender, text=body)
        elif current is not None:
            current.text += ("\n" if current.text else "") + line

    if current is not None:
        _finalize_message(current, media_index, member_index)
        messages.append(current)
    if not messages:
        raise ValueError("The TXT file does not contain recognizable WhatsApp messages")

    participants = sorted({message.sender for message in messages if message.sender}, key=str.casefold)
    return Chat(messages=messages, participants=participants, title=title, source_name=source_name)


def _read_text(path: Path) -> str:
    return _decode_bytes(path.read_bytes())


def _decode_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _detect_date_orders(text: str) -> dict[str, str]:
    values: dict[str, list[tuple[int, int]]] = {"ios": [], "android": []}
    for raw_line in text.splitlines():
        line = raw_line.translate(_INVISIBLE)
        for style, pattern in (("ios", _IOS_LINE), ("android", _ANDROID_LINE)):
            match = pattern.match(line)
            if match:
                parts = re.split(r"[./-]", match["date"])
                if len(parts[0]) != 4:
                    values[style].append((int(parts[0]), int(parts[1])))
                break
    orders: dict[str, str] = {}
    for style, pairs in values.items():
        if any(first > 12 for first, _ in pairs):
            orders[style] = "dmy"
        elif any(second > 12 for _, second in pairs):
            orders[style] = "mdy"
        else:
            orders[style] = "mdy" if style == "ios" else "dmy"
    return orders


def _parse_timestamp(date_text: str, time_text: str, date_order: str) -> datetime:
    clean_time = time_text.replace(".", "").upper().strip()
    date_parts = re.split(r"[./-]", date_text)
    year_first = len(date_parts[0]) == 4
    if year_first:
        date_formats = ("%Y/%m/%d", "%Y/%d/%m")
    elif date_order == "mdy":
        date_formats = ("%m/%d/%Y", "%d/%m/%Y")
    else:
        date_formats = ("%d/%m/%Y", "%m/%d/%Y")
    time_formats = ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p")
    normalized_date = "/".join(date_parts)
    for date_format in date_formats:
        if len(date_parts[-1]) == 2:
            date_format = date_format.replace("%Y", "%y")
        for time_format in time_formats:
            try:
                return datetime.strptime(f"{normalized_date} {clean_time}", f"{date_format} {time_format}")
            except ValueError:
                pass
    raise ValueError(f"Unsupported timestamp: {date_text} {time_text}")


def _split_sender(body: str) -> tuple[str | None, str]:
    if ": " not in body:
        return None, body.strip()
    sender, text = body.split(": ", 1)
    if not sender.strip() or len(sender) > 100:
        return None, body.strip()
    return sender.strip(), text.strip()


def _build_media_index(root: Path, exclude: Path) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for path in root.rglob("*"):
        if path.is_file() and path.resolve() != exclude.resolve():
            keys = {path.name.casefold(), unquote(path.name).casefold(), _normalized_name(path.name)}
            for key in keys:
                index.setdefault(key, path)
    return index


def _build_zip_media_index(members: list[zipfile.ZipInfo], exclude: str) -> dict[str, str]:
    index: dict[str, str] = {}
    for member in members:
        if member.is_dir() or member.filename == exclude:
            continue
        name = PurePosixPath(member.filename.replace("\\", "/")).name
        keys = {name.casefold(), unquote(name).casefold(), _normalized_name(name)}
        for key in keys:
            index.setdefault(key, member.filename)
    return index


def _normalized_name(name: str) -> str:
    return unicodedata.normalize("NFKC", unquote(name)).strip().casefold()


def _finalize_message(
    message: Message,
    media_index: dict[str, Path] | None,
    member_index: dict[str, str] | None = None,
) -> None:
    filename: str | None = None
    marker = _ATTACHED.search(message.text) or _FILE_ATTACHED.search(message.text)
    if marker:
        filename = marker.group("name").strip()
        message.text = (message.text[: marker.start()] + message.text[marker.end() :]).strip()
    else:
        omitted = _OMITTED.fullmatch(message.text.strip())
        if omitted:
            filename = omitted.group("name")
            if filename:
                filename = filename.strip()
            message.text = ""
    if filename:
        folded = filename.casefold()
        normalized = _normalized_name(filename)
        path = (media_index.get(folded) or media_index.get(normalized)) if media_index is not None else None
        member = (member_index.get(folded) or member_index.get(normalized)) if member_index is not None else None
        message.attachment = Attachment(
            display_name=filename,
            path=path,
            media_type=classify_media(filename),
            archive_member=member,
        )
    lowered = message.text.strip().casefold()
    if _ENCRYPTION_NOTICE.fullmatch(message.text.strip()):
        message.kind = "encryption"
        message.sender = None
    elif _CALL_EVENT.fullmatch(message.text.strip()) or lowered in {"[call]", "call"}:
        message.kind = "call"
    elif message.sender is None:
        message.kind = "system"


def _title_from_filename(path: Path) -> str:
    stem = path.stem
    for prefix in ("WhatsApp Chat with ", "WhatsApp Chat - "):
        if stem.startswith(prefix):
            return stem[len(prefix) :]
    return "WhatsApp Chat"
