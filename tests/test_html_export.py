from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

from PIL import Image

from whatsapp_pdf.html_export import render_chat_html_folder, render_chat_html_zip
from whatsapp_pdf.models import Attachment, Chat, Message

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WALLPAPER = PROJECT_ROOT / "Assets" / (
    "68747470733a2f2f7765622e77686174736170702e636f6d2f696d672f"
    "62672d636861742d74696c652d6461726b5f613462653531326537313935"
    "62366237333364393131306234303866303735642e706e67.png"
)


def _sample_chat(tmp_path: Path) -> Chat:
    photo = tmp_path / "portrait.jpg"
    Image.new("RGB", (180, 320), (40, 80, 120)).save(photo)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake-mp4")
    audio = tmp_path / "voice.opus"
    audio.write_bytes(b"fake-opus")
    document = tmp_path / "notes.docx"
    document.write_bytes(b"document")
    return Chat(
        title="Bavayaaa",
        participants=["Jeeeevan", "Bavayaaa"],
        messages=[
            Message(
                datetime(2026, 10, 26, 11, 0),
                None,
                "Messages and calls are end-to-end encrypted. "
                "Only people in this chat can read, listen to, or share them.",
                kind="encryption",
            ),
            Message(datetime(2026, 10, 26, 11, 1), "Bavayaaa", "Missed voice call", kind="call"),
            Message(datetime(2026, 10, 26, 11, 2), "Jeeeevan", "Video call, 13 min", kind="call", is_outgoing=True),
            Message(datetime(2026, 10, 26, 11, 3), "Bavayaaa", "Hello selectable world 😭"),
            Message(
                datetime(2026, 10, 26, 11, 4),
                "Jeeeevan",
                "https://www.instagram.com/reel/C0OIAg7LBjd/",
                is_outgoing=True,
            ),
            Message(
                datetime(2026, 10, 26, 11, 5),
                "Jeeeevan",
                "",
                attachment=Attachment(photo.name, photo, "image"),
                is_outgoing=True,
            ),
            Message(
                datetime(2026, 10, 26, 11, 6),
                "Bavayaaa",
                "",
                attachment=Attachment(video.name, video, "video"),
            ),
            Message(
                datetime(2026, 10, 26, 11, 7),
                "Haniruth UK",
                "",
                attachment=Attachment(audio.name, audio, "audio"),
            ),
            Message(
                datetime(2026, 10, 26, 11, 8),
                "Jeeeevan",
                "",
                attachment=Attachment(document.name, document, "document"),
                is_outgoing=True,
            ),
        ],
    )


def test_html_zip_contains_playable_media(tmp_path: Path) -> None:
    chat = _sample_chat(tmp_path)
    archive = tmp_path / "chat.html.zip"

    render_chat_html_zip(chat, archive, WALLPAPER)

    with ZipFile(archive) as zipped:
        names = zipped.namelist()
        html_name = next(name for name in names if name.endswith("index.html"))
        page = zipped.read(html_name).decode("utf-8")
        assert "assets/wallpaper.png" in names[0] or any(name.endswith("assets/wallpaper.png") for name in names)
        assert any(name.endswith("media/clip.mp4") for name in names)
        assert '<video controls' in page
        assert 'src="media/clip.mp4"' in page
        assert '<audio controls' in page
        assert "end-to-end encrypted" in page
        assert 'class="link"' in page
        assert "row out" in page
        assert "row in" in page
        assert "phone" in page
        assert "composer" in page
        assert 'class="tail-mark"' in page
        assert 'd="M0 0L7 9H0Z"' in page
        assert "tap here for contact info" not in page
        assert "status-bar" in page
        assert "home-indicator" in page
        assert 'class="pill"' in page
        assert "Type a message" in page
        assert "11:03 AM" in page


def test_html_skips_omitted_media_with_no_file(tmp_path: Path) -> None:
    chat = Chat(
        title="Bavayaaa",
        participants=["Jeeeevan", "Bavayaaa"],
        messages=[
            Message(datetime(2022, 10, 17, 2, 35, 47), "Bavayaaa", "Before", is_outgoing=True),
            Message(datetime(2022, 10, 17, 2, 35, 47), "Bavayaaa", "", is_outgoing=True),
            Message(datetime(2022, 10, 17, 2, 37, 21), "Jeeeevan", "We take more live pictures to show the kids"),
            Message(datetime(2022, 10, 17, 2, 39, 5), "Bavayaaa", "", is_outgoing=True),
        ],
    )
    folder = tmp_path / "site"
    page = render_chat_html_folder(chat, folder, WALLPAPER).read_text(encoding="utf-8")
    assert "text empty" not in page
    assert page.count('class="row out') == 1
    assert "Before" in page
    assert "We take more live pictures to show the kids" in page


def test_html_folder_keeps_image_aspect_and_download_link(tmp_path: Path) -> None:
    chat = _sample_chat(tmp_path)
    folder = tmp_path / "site"
    index = render_chat_html_folder(chat, folder, WALLPAPER)
    page = index.read_text(encoding="utf-8")
    assert 'alt="portrait.jpg"' in page
    assert 'download="notes.docx"' in page
    assert (folder / "media" / "portrait.jpg").is_file()


def test_header_uses_other_person_not_generic_title(tmp_path: Path) -> None:
    chat = Chat(
        title="WhatsApp Chat",
        participants=["Jeeeevan", "Bavayaaa"],
        messages=[
            Message(datetime(2026, 10, 26, 11, 0), "Bavayaaa", "Hey"),
            Message(datetime(2026, 10, 26, 11, 1), "Jeeeevan", "Hi", is_outgoing=True),
        ],
    )
    index = render_chat_html_folder(chat, tmp_path / "site", WALLPAPER)
    page = index.read_text(encoding="utf-8")
    assert ">Bavayaaa<" in page
    assert "WhatsApp Chat" not in page
    assert "tap here for contact info" not in page
    assert 'class="status-bar"' in page
    assert 'class="pill"' in page
    assert "11:00 AM" in page
    assert "11:01 AM" in page
    assert 'id="float-date"' in page


def test_tail_only_on_last_in_chain(tmp_path: Path) -> None:
    chat = Chat(
        title="Bavayaaa",
        participants=["Jeeeevan", "Bavayaaa"],
        messages=[
            Message(datetime(2026, 10, 26, 22, 56), "Bavayaaa", "Nop"),
            Message(
                datetime(2026, 10, 26, 22, 57),
                "Bavayaaa",
                "Im not 18 yet and the hospitals ive booked and went to said, im too young and could have side effects",
            ),
            Message(datetime(2026, 10, 26, 22, 58), "Jeeeevan", "You got your vaccine?!", is_outgoing=True),
            Message(datetime(2026, 10, 26, 22, 59), "Jeeeevan", "Hello?", is_outgoing=True),
            Message(datetime(2026, 10, 26, 23, 0), "Jeeeevan", "You there", is_outgoing=True),
        ],
    )
    page = render_chat_html_folder(chat, tmp_path / "site", WALLPAPER).read_text(encoding="utf-8")
    assert page.count('class="tail-mark"') == 2
    assert '<div class="row in"><div class="bubble in">' in page
    assert '<div class="row in tail grouped"><div class="bubble in tailed">' in page
    assert '<div class="row out"><div class="bubble out">' in page
    assert '<div class="row out grouped"><div class="bubble out">' in page
    assert '<div class="row out tail grouped"><div class="bubble out tailed">' in page
    assert page.count("bubble in tailed") == 1
    assert page.count("bubble out tailed") == 1
    assert "border-bottom-right-radius: 4px" in page
    assert "border-bottom-left-radius: 4px" in page
    assert 'd="M0 0L7 9H0Z"' in page


def test_in_chat_and_floating_date_chip(tmp_path: Path) -> None:
    chat = Chat(
        title="Bavayaaa",
        participants=["Jeeeevan", "Bavayaaa"],
        messages=[
            Message(datetime(2026, 10, 26, 11, 0), "Bavayaaa", "Hey"),
            Message(datetime(2026, 10, 27, 12, 0), "Jeeeevan", "Next day", is_outgoing=True),
        ],
    )
    page = render_chat_html_folder(chat, tmp_path / "site", WALLPAPER).read_text(encoding="utf-8")
    assert page.count('class="date-chip"') == 2
    assert 'id="float-date"' in page
    assert "26 October 2026" in page
    assert "27 October 2026" in page
    assert "floatDate.classList.add" in page
    assert ", 5000)" in page

