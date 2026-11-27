from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from PIL import Image, ImageOps

IMAGE_EXTENSIONS = {".avif", ".bmp", ".gif", ".heic", ".heif", ".jpeg", ".jpg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".3gp", ".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"}
AUDIO_EXTENSIONS = {".aac", ".amr", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"}
ARCHIVE_EXTENSIONS = {".7z", ".gz", ".rar", ".tar", ".tgz", ".zip"}
DOCUMENT_EXTENSIONS = {
    ".csv", ".doc", ".docx", ".epub", ".key", ".odp", ".ods", ".odt",
    ".pages", ".pdf", ".ppt", ".pptx", ".rtf", ".txt", ".xls", ".xlsx",
}


class UnsafeArchiveError(ValueError):
    pass


def classify_media(filename: str) -> str:
    extension = Path(filename).suffix.casefold()
    if extension in IMAGE_EXTENSIONS:
        return "image"
    if extension in VIDEO_EXTENSIONS:
        return "video"
    if extension in AUDIO_EXTENSIONS:
        return "audio"
    if extension in ARCHIVE_EXTENSIONS:
        return "archive"
    if extension in DOCUMENT_EXTENSIONS:
        return "document"
    return "file"


def validate_zip_members(
    archive: zipfile.ZipFile,
    *,
    max_files: int = 10_000,
    max_total_size: int = 16 * 1024 * 1024 * 1024,
    max_ratio: int = 250,
    include: Callable[[zipfile.ZipInfo], bool] | None = None,
) -> tuple[list[tuple[zipfile.ZipInfo, PurePosixPath]], int]:
    """Validate archive entries against path traversal and zip bombs."""
    members = archive.infolist()
    if len(members) > max_files:
        raise UnsafeArchiveError(f"Archive contains more than {max_files:,} entries")

    selected: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
    total_size = 0
    for member in members:
        name = member.filename.replace("\\", "/")
        posix = PurePosixPath(name)
        if posix.is_absolute() or ".." in posix.parts or (posix.parts and ":" in posix.parts[0]):
            raise UnsafeArchiveError(f"Unsafe archive path: {member.filename}")
        if member.is_dir() or (include is not None and not include(member)):
            continue

        total_size += member.file_size
        if total_size > max_total_size:
            limit_gib = max_total_size / (1024**3)
            total_gib = total_size / (1024**3)
            raise UnsafeArchiveError(
                f"Archive expands to {total_gib:.2f} GiB, above the {limit_gib:.0f} GiB safety limit"
            )
        if member.compress_size == 0:
            if member.file_size > 0:
                raise UnsafeArchiveError(f"Suspicious compressed entry: {member.filename}")
        elif member.file_size / member.compress_size > max_ratio:
            raise UnsafeArchiveError(f"Suspicious compression ratio: {member.filename}")
        selected.append((member, posix))
    return selected, total_size


def safe_extract_zip(
    archive_path: Path,
    destination: Path,
    *,
    max_files: int = 10_000,
    max_total_size: int = 16 * 1024 * 1024 * 1024,
    max_ratio: int = 250,
    include: Callable[[zipfile.ZipInfo], bool] | None = None,
) -> list[Path]:
    """Extract a WhatsApp archive while blocking traversal and zip bombs."""
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []

    with zipfile.ZipFile(archive_path) as archive:
        selected, total_size = validate_zip_members(
            archive,
            max_files=max_files,
            max_total_size=max_total_size,
            max_ratio=max_ratio,
            include=include,
        )

        free_space = shutil.disk_usage(destination).free
        reserve = 512 * 1024 * 1024
        if total_size + reserve > free_space:
            needed_gib = (total_size + reserve) / (1024**3)
            free_gib = free_space / (1024**3)
            raise UnsafeArchiveError(
                f"Not enough temporary disk space: {needed_gib:.2f} GiB required, {free_gib:.2f} GiB available"
            )

        for member, posix in selected:
            target = (destination / Path(*posix.parts)).resolve()
            try:
                target.relative_to(destination)
            except ValueError as exc:
                raise UnsafeArchiveError(f"Unsafe archive path: {member.filename}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("wb") as output:
                while chunk := source.read(1024 * 1024):
                    output.write(chunk)
            extracted.append(target)
    return extracted


def make_preview(path: Path, max_size: tuple[int, int] = (1200, 900)) -> bytes | None:
    media_type = classify_media(path.name)
    if media_type == "image":
        try:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail(max_size, Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                image.save(buffer, "JPEG", quality=88, optimize=True)
                return buffer.getvalue()
        except (OSError, ValueError):
            return None
    if media_type == "video":
        return _video_preview(path, max_size)
    return None


def audio_duration(path: Path) -> str:
    try:
        from mutagen import File as open_audio

        media = open_audio(path)
        return _format_audio_length(media)
    except (AttributeError, OSError, TypeError, ValueError):
        return "--:--"


def audio_duration_bytes(data: bytes, filename: str) -> str:
    try:
        from mutagen import File as open_audio

        media = open_audio(io.BytesIO(data), filename=filename)
        return _format_audio_length(media)
    except (AttributeError, OSError, TypeError, ValueError):
        return "--:--"


def _format_audio_length(media: object) -> str:
    info = getattr(media, "info", None)
    seconds = round(float(info.length)) if info and getattr(info, "length", None) else 0
    if seconds <= 0:
        return "--:--"
    minutes, remainder = divmod(seconds, 60)
    return f"{minutes}:{remainder:02d}"


def _video_preview(path: Path, max_size: tuple[int, int]) -> bytes | None:
    try:
        import imageio_ffmpeg

        executable = imageio_ffmpeg.get_ffmpeg_exe()
        with tempfile.TemporaryDirectory(prefix="wa-video-") as temp_dir:
            frame = Path(temp_dir) / "frame.jpg"
            width, height = max_size
            command = [
                executable, "-hide_banner", "-loglevel", "error", "-ss", "0.5",
                "-i", str(path), "-frames:v", "1",
                "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                "-q:v", "3", "-y", str(frame),
            ]
            subprocess.run(command, check=True, timeout=30, capture_output=True)
            return frame.read_bytes() if frame.is_file() else None
    except (ImportError, OSError, subprocess.SubprocessError):
        return None
