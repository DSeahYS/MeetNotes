from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SessionState(str, Enum):
    IDLE = "IDLE"
    RECORDING = "RECORDING"
    PAUSED = "PAUSED"
    FINALIZING = "FINALIZING"


class SegmentKind(str, Enum):
    SPEECH = "speech"
    BOOKMARK = "bookmark"


class Folder(BaseModel):
    id: str
    slug: str
    name: str
    description: str = ""
    glossary_text: str = ""
    created_at: str
    updated_at: str


class ContextDoc(BaseModel):
    id: str
    folder_id: str
    title: str
    filename: str
    disk_path: str
    pinned: bool = True
    content_hash: str = ""
    token_estimate: int = 0
    updated_at: str


class Meeting(BaseModel):
    id: str
    folder_id: str | None = None
    title: str
    template_id: str = "general"
    started_at: str
    ended_at: str | None = None
    audio_path: str | None = None
    status: str = "recording"
    scratchpad_md: str = ""
    summary_md: str = ""
    decisions: list[str] = Field(default_factory=list)
    action_items: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    follow_up_email: str = ""
    live_summary_json: str = ""


class TranscriptSegment(BaseModel):
    id: str
    meeting_id: str
    kind: SegmentKind = SegmentKind.SPEECH
    start_s: float = 0.0
    end_s: float = 0.0
    speaker: str = "You"
    text: str = ""
    is_provisional: bool = False


class MeetingImage(BaseModel):
    id: str
    meeting_id: str
    start_s: float = 0.0
    filename: str
    disk_path: str
    caption: str = ""
    width: int = 0
    height: int = 0
    created_at: str


class LiveSummary(BaseModel):
    meeting_id: str
    updated_at: str
    bullets: list[str] = Field(default_factory=list)
    action_items: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    context_sources: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0


class ContextBundle(BaseModel):
    text: str = ""
    sources: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    budget_tokens: int = 0
    truncated: bool = False


class TemplateInfo(BaseModel):
    id: str
    name: str
    filename: str
    disk_path: str
    prompt_md: str


class ChatMessage(BaseModel):
    id: str
    folder_id: str
    role: str
    content: str
    sources: list[str] = Field(default_factory=list)
    created_at: str


class AppSettings(BaseModel):
    mic_device_index: int | None = None
    loopback_device_index: int | None = None
    mic_gain: float = 1.0
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:9b"
    num_ctx: int = 16384
    whisper_model: str = "turbo"
    whisper_device: str = "cuda"
    whisper_compute: str = "float16"
    whisper_language: str = "en"
    vad_enabled: bool = True
    vad_threshold: float = 0.5
    summary_interval_s: int = 20
    chunk_seconds: float = 4.0
    overlay_enabled: bool = True
    overlay_position: str = "bottom-center"
    overlay_stealth: bool = False
    start_hidden: bool = False
    close_to_tray: bool = False
    launch_on_startup: bool = False
    unload_after_minutes: int = 10
    bookmark_hotkey: str = "Ctrl+Shift+M"


def serialize_model(obj: BaseModel | dict[str, Any] | None) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    return obj
