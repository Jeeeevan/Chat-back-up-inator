from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

from PIL import Image

from whatsapp_pdf.epub_export import render_archive_epub, render_chat_epub
from whatsapp_pdf.html_export import ExportCancelledError
from whatsapp_pdf.models import Attachment, Chat, Message

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WALLPAPER = PROJECT_ROOT / "Assets" / "background.png"


def _assert_valid_epub(epub_path: Path) -> ZipFile:
    zf = ZipFile(epub_path)
    infos = zf.infolist()
    # EPUB spec: mimetype must be first entry and uncompressed.
    assert infos[0].filename == "mimetype"
    assert infos[0].compress_type == ZIP_STORED
    assert zf.read("mimetype") == b"application/epub+zip"
    # Every XML/XHTML/OPF/NCX file must be strictly well-formed XML.
    for info in infos:
        if info.filename.endswith((".xml", ".xhtml", ".opf", ".ncx")):
            ET.fromstring(zf.read(info.filename))
        # Apple Books fails to reopen books that use ZIP data descriptors.
        assert info.flag_bits & 0x8 == 0, info.filename
    return zf


def test_archive_epub_creates_valid_weekly_chapters_and_media(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    Image.new("RGB", (200, 150), (30, 120, 90)).save(photo)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake-mp4-data")
    audio = tmp_path / "voice.m4a"
    audio.write_bytes(b"fake-m4a-data")

    source_zip = tmp_path / "WhatsApp Chat - Friend.zip"
    with ZipFile(source_zip, "w") as zf:
        zf.writestr(
            "_chat.txt",
            "[30/07/21, 9:39:00 PM] Friend: Hey & welcome <3\n"
            "[30/07/21, 9:40:00 PM] Me: \u200e<attached: photo.jpg>\n"
            "[30/07/21, 9:41:00 PM] Me: \u200eimage omitted\n"
            "[02/08/21, 10:15:00 AM] Friend: \u200e<attached: clip.mp4>\n"
            "[02/08/21, 10:16:00 AM] Me: \u200e<attached: voice.m4a>\n"
            "[02/08/21, 10:17:00 AM] Me: https://example.com/a?x=1&y=2\n",
        )
        zf.write(photo, "photo.jpg")
        zf.write(video, "clip.mp4")
        zf.write(audio, "voice.m4a")

    output_epub = tmp_path / "WhatsApp Chat - Friend.epub"
    render_archive_epub(source_zip, output_epub, "Me", WALLPAPER)

    with _assert_valid_epub(output_epub) as epub:
        names = set(epub.namelist())
        assert "META-INF/container.xml" in names
        assert "OEBPS/content.opf" in names
        assert "OEBPS/nav.xhtml" in names
        assert "OEBPS/toc.ncx" in names
        assert "OEBPS/cover.xhtml" in names
        assert "OEBPS/images/cover.png" in names
        assert "OEBPS/chapters/2021-W30.xhtml" in names
        assert "OEBPS/chapters/2021-W31.xhtml" in names
        assert "OEBPS/media/photo.jpg" in names
        assert "OEBPS/media/clip.mp4" in names
        assert "OEBPS/media/voice.m4a" in names

        nav = epub.read("OEBPS/nav.xhtml").decode("utf-8")
        assert "Contents" in nav
        assert "July 2021" in nav
        assert "August 2021" in nav
        css = epub.read("OEBPS/styles/chat.css").decode("utf-8")
        assert "prefers-color-scheme" not in css
        assert "linear-gradient(" in css
        assert "border-radius:" in css
        assert "color: #111111" not in css
        assert "color: #f2f2f7" not in css
        opf = epub.read("OEBPS/content.opf").decode("utf-8")
        assert 'idref="nav"' in opf

        week30 = epub.read("OEBPS/chapters/2021-W30.xhtml").decode("utf-8")
        assert "<table" not in week30
        assert 'class="row in"' in week30 or 'class="row out"' in week30
        assert "Hey &amp; welcome &lt;3" in week30
        assert '../media/photo.jpg' in week30
        assert "image omitted" not in week30

        week31 = epub.read("OEBPS/chapters/2021-W31.xhtml").decode("utf-8")
        assert "<video " in week31
        assert "<audio " in week31
        assert "https://example.com/a?x=1&amp;y=2" in week31


def test_chat_epub_with_on_disk_media(tmp_path: Path) -> None:
    photo = tmp_path / "pic.png"
    Image.new("RGB", (100, 100), (10, 20, 30)).save(photo)
    chat = Chat(
        title="Bavayaaa",
        participants=["Jeeeevan", "Bavayaaa"],
        messages=[
            Message(datetime(2026, 10, 26, 11, 0), "Bavayaaa", "Hello!"),
            Message(
                datetime(2026, 10, 26, 11, 1),
                "Jeeeevan",
                "Look at this",
                attachment=Attachment(photo.name, photo, "image"),
                is_outgoing=True,
            ),
        ],
    )
    out = tmp_path / "chat.epub"
    render_chat_epub(chat, out, WALLPAPER)
    with _assert_valid_epub(out) as epub:
        assert any(name.endswith(".jpg") and "/media/" in name for name in epub.namelist())


def test_archive_epub_cleans_up_when_cancelled(tmp_path: Path) -> None:
    source_zip = tmp_path / "chat.zip"
    with ZipFile(source_zip, "w") as zf:
        zf.writestr("_chat.txt", "[26/10/26, 11:00:00 AM] Friend: Hey\n")
    out = tmp_path / "chat.epub"

    try:
        render_archive_epub(source_zip, out, "Friend", WALLPAPER, cancelled=lambda: True)
    except ExportCancelledError:
        pass
    else:
        raise AssertionError("Expected ExportCancelledError")

    assert not out.exists()


def test_epub_skips_non_media_attachments_and_deduplicates_media(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    Image.new("RGB", (120, 90), (20, 60, 140)).save(photo)
    doc = tmp_path / "notes.pdf"
    doc.write_bytes(b"%PDF-1.4 fake pdf")

    source_zip = tmp_path / "WhatsApp Chat - Friend.zip"
    with ZipFile(source_zip, "w") as zf:
        zf.writestr(
            "_chat.txt",
            "[30/07/21, 9:40:00 PM] Me: \u200e<attached: photo.jpg>\n"
            "[30/07/21, 9:41:00 PM] Friend: \u200e<attached: photo.jpg>\n"
            "[30/07/21, 9:42:00 PM] Friend: \u200e<attached: notes.pdf>\n",
        )
        zf.write(photo, "photo.jpg")
        zf.write(doc, "notes.pdf")

    out = tmp_path / "chat.epub"
    progress_updates: list[tuple[int, int]] = []
    render_archive_epub(
        source_zip,
        out,
        "Me",
        WALLPAPER,
        lambda done, total: progress_updates.append((done, total)),
    )

    with _assert_valid_epub(out) as epub:
        media_entries = [n for n in epub.namelist() if n.startswith("OEBPS/media/")]
        assert media_entries == ["OEBPS/media/photo.jpg"]
        opf = epub.read("OEBPS/content.opf").decode("utf-8")
        assert "notes.pdf" not in opf
        chapter = epub.read("OEBPS/chapters/2021-W30.xhtml").decode("utf-8")
        assert "notes.pdf" in chapter
        assert "DOCUMENT" in chapter
        assert "Media not included in export" not in chapter

    percents = [round(done * 100 / total) for done, total in progress_updates]
    assert percents[0] < 100
    assert percents[-1] == 100


def test_epub_splits_large_week_into_parts(tmp_path: Path) -> None:
    messages = [
        Message(datetime(2026, 10, 26, 10, 0), "Friend", f"msg {i}")
        for i in range(405)
    ]
    chat = Chat(title="Friend", participants=["Me", "Friend"], messages=messages)
    out = tmp_path / "split.epub"
    render_chat_epub(chat, out, WALLPAPER)

    with _assert_valid_epub(out) as epub:
        names = set(epub.namelist())
        assert "OEBPS/chapters/2026-W44.xhtml" in names
        assert "OEBPS/chapters/2026-W44-p2.xhtml" in names
        nav = epub.read("OEBPS/nav.xhtml").decode("utf-8")
        assert "(Part 2)" in nav
