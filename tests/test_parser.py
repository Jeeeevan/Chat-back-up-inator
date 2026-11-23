from pathlib import Path

from whatsapp_pdf.parser import parse_export


def test_parses_ios_multiline_and_attachment(tmp_path: Path) -> None:
    (tmp_path / "_chat.txt").write_text(
        "[10/24/26, 6:58:42 PM] You: First line\n"
        "second line\n"
        "[10/24/26, 7:00:00 PM] Friend: \u200e<attached: IMG_0001.jpg>\n",
        encoding="utf-8",
    )
    (tmp_path / "IMG_0001.jpg").write_bytes(b"not-an-image")

    chat = parse_export(tmp_path)

    assert chat.participants == ["Friend", "You"]
    assert chat.messages[0].text == "First line\nsecond line"
    assert chat.messages[0].timestamp.hour == 18
    assert chat.messages[1].attachment is not None
    assert chat.messages[1].attachment.path == tmp_path / "IMG_0001.jpg"
    assert chat.messages[1].attachment.media_type == "image"


def test_parses_android_and_marks_outgoing(tmp_path: Path) -> None:
    (tmp_path / "WhatsApp Chat with Friend.txt").write_text(
        "24/10/2026, 18:58 - You: Hello\n"
        "24/10/2026, 19:02 - Friend: report.docx (file attached)\n"
        "24/10/2026, 19:03 - Messages and calls are end-to-end encrypted.\n",
        encoding="utf-8",
    )
    (tmp_path / "report.docx").write_bytes(b"document")

    chat = parse_export(tmp_path)
    chat.mark_outgoing("You")

    assert chat.title == "Friend"
    assert chat.messages[0].is_outgoing
    assert chat.messages[1].attachment is not None
    assert chat.messages[2].kind == "system"


def test_classifies_whatsapp_notices_even_when_export_assigns_sender(tmp_path: Path) -> None:
    (tmp_path / "_chat.txt").write_text(
        "[30/07/21, 9:39:57 PM] Friend: \u200eMessages and calls are end-to-end encrypted. "
        "Only people in this chat can read, listen to, or share them.\n"
        "[13/04/22, 10:41:48 AM] Friend: \u200eMissed voice call\n"
        "[13/04/22, 6:04:00 PM] Me: \u200eVideo call, 13 min\n",
        encoding="utf-8",
    )

    chat = parse_export(tmp_path)
    chat.mark_outgoing("Me")

    assert chat.messages[0].kind == "encryption"
    assert chat.messages[0].sender is None
    assert chat.messages[1].kind == "call"
    assert chat.messages[2].kind == "call"
    assert chat.messages[2].is_outgoing


def test_omitted_media_without_a_file_has_no_bubble_content(tmp_path: Path) -> None:
    (tmp_path / "_chat.txt").write_text(
        "[17/10/22, 2:35:47 AM] Bavayaaa: \u200eimage omitted\n"
        "[17/10/22, 2:35:47 AM] Bavayaaa: \u200e<attached: 00019945-PHOTO-2022-10-17-02-35-47.jpg>\n"
        "[17/10/22, 2:39:05 AM] Bavayaaa: \u200evideo omitted\n",
        encoding="utf-8",
    )
    (tmp_path / "00019945-PHOTO-2022-10-17-02-35-47.jpg").write_bytes(b"jpg")

    chat = parse_export(tmp_path)

    assert chat.messages[0].text == ""
    assert chat.messages[0].attachment is None
    assert not chat.messages[0].has_content()
    assert chat.messages[1].has_content()
    assert not chat.messages[2].has_content()
