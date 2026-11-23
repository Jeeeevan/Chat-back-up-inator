from whatsapp_pdf.twemoji import asset_name, graphemes, is_emoji


def test_keeps_joined_emoji_as_one_grapheme() -> None:
    family = "👨🏽\u200d👩🏾\u200d👧"

    assert graphemes(f"A{family}B") == ["A", family, "B"]
    assert is_emoji(family)


def test_builds_twemoji_asset_names() -> None:
    assert asset_name("😭") == "1f62d"
    assert asset_name("❤️") == "2764"
    assert asset_name("🇮🇳") == "1f1ee-1f1f3"
