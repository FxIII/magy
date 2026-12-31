from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

TrackStatus = Literal["kept", "ignored", "done"]
Bucket = Literal["kept", "suggested", "other"]


@dataclass(slots=True)
class Conversation:
    conversation_id: str
    title: str
    preview: str
    step_count: int
    last_modified_time: datetime
    last_user_input_time: datetime | None
    workspace_paths: list[str]
    status: str
    non_top_level: bool
    pinned: bool
    archived: bool = False
    has_waiting_steps: bool = False
    not_fully_idle: bool = False
    size_bytes: int = 0

    @property
    def primary_cwd(self) -> str | None:
        return self.workspace_paths[0] if self.workspace_paths else None

    @property
    def is_running(self) -> bool:
        return "RUNNING" in self.status.upper()

    @property
    def display_title(self) -> str:
        if self.title.strip():
            return self.title.strip()
        if self.preview.strip():
            first_line = self.preview.strip().splitlines()[0]
            return first_line[:80]
        return f"(senza titolo) {self.conversation_id[:8]}"


@dataclass(slots=True)
class TrackedEntry:
    status: TrackStatus
    workspace_id: str = "default"
    note: str = ""
    custom_title: str = ""
    custom_cwd: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class Workspace:
    id: str
    name: str


@dataclass(slots=True)
class AiAnalysis:
    title: str
    goal: str
    status: str
    next_step: str
    suggested_status: str = ""  # "keep" | "done" | ""
    model: str = ""
    analyzed_step_count: int = 0
    analyzed_at: str = ""


@dataclass(slots=True)
class ScoredConversation:
    conversation: Conversation
    bucket: Bucket
    score: float
    reasons: list[str] = field(default_factory=list)
    is_recent: bool = False
    entry: TrackedEntry | None = None
