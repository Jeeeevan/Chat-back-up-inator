# WhatsApp Chat Exporter

A Windows desktop app that converts a WhatsApp **Export chat** ZIP into an
Apple Books **EPUB**, a WhatsApp-style **HTML ZIP** that plays media in any
browser, or a mobile-shaped **PDF**.

## Setup

Python 3.11 or newer is recommended.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

In WhatsApp, export a chat **with media**, keep the resulting ZIP unchanged,
then select it in the app. Choose which detected participant represents you;
those messages are rendered as green, right-aligned bubbles. Choose EPUB, HTML
ZIP, or PDF as the output format.

## EPUB (Apple Books)

The EPUB 3 file opens with one tap in Apple Books on iPhone, iPad, and Mac.
Messages are grouped into weekly chapters (split at 400 messages per part) with
a cover page and Contents index. Photos are downscaled to fit cleanly, and
videos/audio play inline; non-viewable attachments (PDFs, Office docs, archives)
are shown as file cards without bloating the book.

## HTML ZIP

The HTML archive contains `index.html`, the chat wallpaper, and a `media/`
folder with the original files. Open `index.html` after unzipping. Videos and
audio play in the browser; documents download. Native emoji are used, so iPhone
Safari shows Apple emoji. Very large chats stay in one page, with
`content-visibility` to keep scrolling usable.

Opus voice notes play where the browser supports them. Convert to M4A if a
device cannot decode Opus.

## PDF attachment behavior

Clicking a media preview or file card uses a standard PDF file-attachment
annotation. Adobe Acrobat Reader normally asks whether to open or save the
embedded file. Browser PDF viewers and other readers may only expose it in an
attachments panel or may block opening it. The operating system and PDF reader
decide which application handles each extension; a PDF cannot safely force a
specific application.

## Supported input

- Android and iOS WhatsApp text-export timestamps
- Multiline and Unicode messages
- Twemoji 17 vector emoji (Unicode Emoji 17.0)
- Images and video thumbnails
- Audio, office documents, PDFs, and archive/file cards
- Exports with missing media (shown as a labeled placeholder)

The importer never executes files from an export and rejects unsafe archive
paths, excessive expansion, and suspicious compression ratios.

Emoji artwork is provided by
[Twemoji](https://github.com/jdecked/twemoji), licensed under CC-BY 4.0.
Version-pinned SVG assets are downloaded once as needed and cached under the
user's local application-data directory. They are embedded as vector artwork,
not rasterized screenshots.

## Tests

```powershell
python -m pytest
```
