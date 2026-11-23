from datetime import datetime
from pathlib import Path

import pymupdf
from PIL import Image

from whatsapp_pdf.models import Attachment, Chat, Message
from whatsapp_pdf.renderer import PAGE_HEIGHT, PAGE_MARGIN, PAGE_WIDTH, render_chat_pdf

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WALLPAPER = PROJECT_ROOT / "Assets" / (
    "68747470733a2f2f7765622e77686174736170702e636f6d2f696d672f"
    "62672d636861742d74696c652d6461726b5f613462653531326537313935"
    "62366237333364393131306234303866303735642e706e67.png"
)


def test_pdf_has_selectable_text_and_attachment(tmp_path: Path) -> None:
    image_path = tmp_path / "holiday photo.jpg"
    Image.new("RGB", (180, 320), (220, 80, 60)).save(image_path)
    chat = Chat(
        title="Test chat",
        participants=["Me", "Friend"],
        messages=[
            Message(
                datetime(2026, 10, 24, 18, 56),
                None,
                "Messages and calls are end-to-end encrypted. "
                "Only people in this chat can read, listen to, or share them.",
                kind="encryption",
            ),
            Message(
                datetime(2026, 10, 24, 18, 57),
                "Friend",
                "Missed voice call",
                kind="call",
            ),
            Message(datetime(2026, 10, 24, 18, 58), "Friend", "Hello selectable world"),
            Message(
                datetime(2026, 10, 24, 18, 59),
                "Me",
                "Here is the photo",
                attachment=Attachment("holiday photo.jpg", image_path, "image"),
                is_outgoing=True,
            ),
        ],
    )
    output = tmp_path / "chat.pdf"

    render_chat_pdf(chat, output, WALLPAPER)

    with pymupdf.open(output) as document:
        assert document.page_count == 1
        page = document[0]
        assert round(page.rect.width) == round(PAGE_WIDTH)
        assert round(page.rect.height) == round(PAGE_HEIGHT)
        text = page.get_text()
        assert "end-to-end encrypted" in text
        assert "Missed voice call" in text
        assert "Hello selectable world" in text
        assert "Here is the photo" in text
        annotations = list(page.annots())
        assert len(annotations) == 1
        assert annotations[0].type[1] == "FileAttachment"
        assert annotations[0].file_info["filename"] == "holiday photo.jpg"
        assert annotations[0].get_file() == image_path.read_bytes()
        assert annotations[0].rect.width > 200
        assert abs(annotations[0].rect.width / annotations[0].rect.height - 180 / 320) < 0.01
        preview = next(
            image for image in page.get_image_info()
            if image["width"] == 180 and image["height"] == 320
        )
        preview_rect = pymupdf.Rect(preview["bbox"])
        assert abs(preview_rect.width / preview_rect.height - 180 / 320) < 0.01


def test_long_message_paginates(tmp_path: Path) -> None:
    message = Message(
        datetime(2026, 10, 24, 18, 58),
        "Friend",
        " ".join(["selectable"] * 1500),
    )
    output = tmp_path / "long.pdf"

    render_chat_pdf(Chat(messages=[message], participants=["Friend"]), output, WALLPAPER)

    with pymupdf.open(output) as document:
        assert document.page_count > 1
        assert "selectable" in "".join(page.get_text() for page in document)


def test_long_url_wraps_inside_bubble_and_remains_clickable(tmp_path: Path) -> None:
    url = "https://www.instagram.com/reel/C0OIAg7LBjd/?igshid=OTRhYjMwMjJhNg=="
    message = Message(datetime(2026, 10, 24, 2, 58), "Friend", url)
    output = tmp_path / "link.pdf"

    render_chat_pdf(Chat(messages=[message], participants=["Friend"]), output, WALLPAPER)

    with pymupdf.open(output) as document:
        page = document[0]
        links = [link for link in page.get_links() if link["kind"] == pymupdf.LINK_URI]
        assert len(links) >= 2
        assert all(link["uri"] == url for link in links)
        assert all(link["from"].x1 <= PAGE_WIDTH - PAGE_MARGIN for link in links)


def test_audio_card_embeds_file_with_full_click_target(tmp_path: Path) -> None:
    audio = tmp_path / "voice.opus"
    audio.write_bytes(b"test audio attachment")
    message = Message(
        datetime(2026, 10, 24, 11, 11),
        "Haniruth UK",
        "",
        attachment=Attachment(audio.name, audio, "audio"),
    )
    output = tmp_path / "audio.pdf"

    render_chat_pdf(Chat(messages=[message], participants=["Haniruth UK"]), output, WALLPAPER)

    with pymupdf.open(output) as document:
        page = document[0]
        annotation = next(page.annots())
        assert annotation.get_file() == audio.read_bytes()
        assert annotation.rect.width == 350
        assert annotation.rect.height == 82
        assert "--:--" in page.get_text()
