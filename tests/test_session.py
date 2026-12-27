from __future__ import annotations

import queue
import time
from pathlib import Path
from typing import Any

import numpy as np

from app.audio_capture import AudioChunk
from app.db import Database
from app.models import LiveSummary, SegmentKind, SessionState, utc_now_iso
from app.session import SessionController
from app.templates_store import TemplatesStore


class FakeCapture:
    def __init__(self, wav_path: Path, chunk_queue: queue.Queue[AudioChunk], **_kwargs: Any) -> None:
        self.wav_path = wav_path
        self.chunk_queue = chunk_queue
        self.paused = False
        self.stopped = False

    def start(self) -> dict[str, Any]:
        self.wav_path.parent.mkdir(parents=True, exist_ok=True)
        self.wav_path.write_bytes(b"")
        return {"mic": "Fake Mic", "loopback": "Fake Loopback", "wav_path": str(self.wav_path)}

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def stop(self) -> None:
        self.stopped = True

    def get_levels(self) -> dict[str, float]:
        return {"mic": 0.25, "loopback": 0.15}

    def push_chunk(self, speaker: str, start_s: float, end_s: float) -> None:
        self.chunk_queue.put(
            AudioChunk(
                speaker=speaker,
                start_s=start_s,
                end_s=end_s,
                samples=np.full(16000, 0.05, dtype=np.float32),
            )
        )


class FakeTranscriber:
    def __init__(self) -> None:
        self.seen_glossaries: list[str] = []
        self.unloaded = False

    def transcribe(self, _samples: np.ndarray, *, glossary_text: str = "", language: str | None = None) -> str:
        self.seen_glossaries.append(glossary_text)
        return "Discussed PyAudioWPatch stability"

    def unload(self) -> None:
        self.unloaded = True


class FakeOllama:
    def __init__(self) -> None:
        self.final_calls: list[dict[str, Any]] = []

    def generate_live_summary(self, meeting_id: str, transcript_text: str, scratchpad_md: str = "", **_kwargs: Any) -> LiveSummary:
        return LiveSummary(
            meeting_id=meeting_id,
            updated_at=utc_now_iso(),
            bullets=["Discussed stability"],
            action_items=["Test WASAPI"],
            open_questions=[],
            context_sources=["glossary.txt"],
            estimated_tokens=42,
        )

    def generate_final_minutes(
        self,
        transcript_text: str,
        scratchpad_md: str,
        template_prompt: str,
        glossary_text: str = "",
        context_bundle: Any = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        self.final_calls.append(
            {
                "transcript_text": transcript_text,
                "scratchpad_md": scratchpad_md,
                "template_prompt": template_prompt,
                "glossary_text": glossary_text,
                "sources": list(context_bundle.sources) if context_bundle else [],
            }
        )
        return {
            "summary_md": "Merged scratchpad and transcript.",
            "decisions": ["Ship v1"],
            "action_items": ["You: run soak test"],
            "open_questions": ["Need code signing?"],
        }

    def unload_model(self, _name: str | None = None) -> bool:
        return True


def test_session_lifecycle_bookmark_scratchpad_and_finalize(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    captured: dict[str, FakeCapture] = {}

    def make_capture(wav_path: Path, q: queue.Queue[AudioChunk], **kwargs: Any) -> FakeCapture:
        cap = FakeCapture(wav_path, q, **kwargs)
        captured["instance"] = cap
        return cap

    db = Database(tmp_path / "data")
    templates = TemplatesStore(db.templates_dir)
    transcriber = FakeTranscriber()
    ollama = FakeOllama()
    controller = SessionController(
        db=db,
        templates=templates,
        ollama=ollama,
        transcriber=transcriber,
        emit=events.append,
        capture_factory=make_capture,
    )
    try:
        folder = db.create_folder("Audio Team", glossary_text="PyAudioWPatch")
        meeting = controller.start_meeting("Sync", folder_id=folder.id, template_id="standup")
        assert controller.get_state() == SessionState.RECORDING

        controller.update_scratchpad(meeting.id, "- Double-check PyAudioWPatch latency")
        bookmark = controller.add_bookmark("Important decision")
        assert bookmark.kind == SegmentKind.BOOKMARK

        captured["instance"].push_chunk("You", 0.0, 2.0)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if any(s.kind == SegmentKind.SPEECH for s in db.list_segments(meeting.id)):
                break
            time.sleep(0.05)

        assert any(s.kind == SegmentKind.SPEECH for s in db.list_segments(meeting.id))
        assert transcriber.seen_glossaries[0] == "PyAudioWPatch"

        summary = controller.trigger_live_summary(force=True)
        assert summary is not None
        assert summary.bullets == ["Discussed stability"]

        assert controller.pause_meeting() == SessionState.PAUSED
        assert captured["instance"].paused is True
        assert controller.resume_meeting() == SessionState.RECORDING
        assert captured["instance"].paused is False

        controller.stop_meeting()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.get_state() != SessionState.IDLE:
            time.sleep(0.05)

        assert controller.get_state() == SessionState.IDLE
        final = db.get_meeting(meeting.id)
        assert final is not None
        assert final.status == "completed"
        assert final.summary_md == "Merged scratchpad and transcript."
        assert final.decisions == ["Ship v1"]
        assert ollama.final_calls[0]["scratchpad_md"] == "- Double-check PyAudioWPatch latency"
        assert "[BOOKMARK] Important decision" in ollama.final_calls[0]["transcript_text"]
        assert any(e["type"] == "meeting_finalized" for e in events)
    finally:
        controller.shutdown()
        db.close()
