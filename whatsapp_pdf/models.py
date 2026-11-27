from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass(slots=True)
class Attachment:
    """A media file referenced by an exported message."""

    display_name: str
    path: Path | None = None
    media_type: str = "file"
    archive_member: str | None = None

    @property
    def available(self) -> bool:
        return (self.path is not None and self.path.is_file()) or self.archive_member is not None


@dataclass(slots=True)
class Message:
    timestamp: datetime
    sender: str | None
    text: str
    attachment: Attachment | None = None
    kind: str = "message"
    is_outgoing: bool = False

    def has_content(self) -> bool:
        """False for omitted media that left no file and no caption."""
        if self.kind != "message":
            return True
        if self.attachment is not None:
            return True
        return bool(self.text.strip())


@dataclass(slots=True)
class Chat:
    messages: list[Message] = field(default_factory=list)
    participants: list[str] = field(default_factory=list)
    title: str = "WhatsApp Chat"
    source_name: str = ""

    def mark_outgoing(self, participant: str) -> None:
        for message in self.messages:
            message.is_outgoing = message.sender == participant

    def contact_name(self) -> str:
        """Name shown in the chat header: the other person, or a group label."""
        self_names = {message.sender for message in self.messages if message.is_outgoing and message.sender}
        others = [name for name in self.participants if name not in self_names]
        if len(others) == 1:
            return others[0]
        if self.title and self.title.casefold() not in {"whatsapp chat", "chat"}:
            return self.title
        if others:
            extra = "…" if len(others) > 3 else ""
            return ", ".join(others[:3]) + extra
        return next(iter(self.participants), self.title or "WhatsApp Chat")
