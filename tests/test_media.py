from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from whatsapp_pdf.media import UnsafeArchiveError, classify_media, safe_extract_zip


def test_classifies_common_media() -> None:
    assert classify_media("photo.WEBP") == "image"
    assert classify_media("clip.mp4") == "video"
    assert classify_media("voice.opus") == "audio"
    assert classify_media("backup.zip") == "archive"
    assert classify_media("report.docx") == "document"


def test_extracts_safe_archive(tmp_path: Path) -> None:
    archive = tmp_path / "chat.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as output:
        output.writestr("_chat.txt", "[1/1/26, 1:00 PM] Me: Hi")
        output.writestr("Media/photo.jpg", b"photo")

    extracted = safe_extract_zip(archive, tmp_path / "out")

    assert len(extracted) == 2
    assert (tmp_path / "out" / "Media" / "photo.jpg").read_bytes() == b"photo"


def test_can_extract_only_chat_text(tmp_path: Path) -> None:
    archive = tmp_path / "chat.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as output:
        output.writestr("_chat.txt", "[1/1/26, 1:00 PM] Me: Hi")
        output.writestr("large-video.mp4", b"video")

    extracted = safe_extract_zip(
        archive,
        tmp_path / "out",
        include=lambda member: member.filename.casefold().endswith(".txt"),
    )

    assert [path.name for path in extracted] == ["_chat.txt"]
    assert not (tmp_path / "out" / "large-video.mp4").exists()


def test_rejects_path_traversal(tmp_path: Path) -> None:
    archive = tmp_path / "bad.zip"
    with ZipFile(archive, "w") as output:
        output.writestr("../outside.txt", "bad")

    with pytest.raises(UnsafeArchiveError):
        safe_extract_zip(archive, tmp_path / "out")
