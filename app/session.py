from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.audio_capture import AudioCapture, AudioChunk, AudioLevelMonitor
from app.context_builder import build_folder_context
from app.db import Database
from app.models import (
    ContextBundle,
    LiveSummary,
    Meeting,
    MeetingImage,
    SegmentKind,
    SessionState,
    TranscriptSegment,
    utc_now_iso,
)
from app.ollama_client import OllamaClient, encode_image_for_ollama
from app.templates_store import TemplatesStore
from app.transcriber import Transcriber


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_transcript_text(segments: list[TranscriptSegment]) -> str:
    lines: list[str] = []
    for seg in segments:
        ts = format_timestamp(seg.start_s)
        if seg.kind == SegmentKind.BOOKMARK:
            spk = (seg.speaker or "").strip().lower()
            if spk == "note":
                tag = "NOTE"
                fallback = "Note"
            elif spk == "screenshot":
                tag = "SCREENSHOT"
                fallback = "Screenshot attached"
            else:
                tag = "BOOKMARK"
                fallback = "Moment bookmarked"
            label = seg.text.strip() or fallback
            lines.append(f"[{ts}] [{tag}] {label}")
        else:
            lines.append(f"[{ts}] {seg.speaker}: {seg.text.strip()}")
    return "\n".join(lines)


def _select_images_for_final(images: list[MeetingImage], limit: int = 6) -> list[MeetingImage]:
    if len(images) <= limit:
        return list(images)
    head = limit // 2
    tail = limit - head
    return list(images[:head]) + list(images[-tail:])


def _encode_images_for_ollama(images: list[MeetingImage]) -> list[str]:
    encoded: list[str] = []
    for img in images:
        path = Path(img.disk_path)
        if not path.is_file():
            continue
        b64 = encode_image_for_ollama(path)
        if b64:
            encoded.append(b64)
    return encoded


def render_meeting_markdown(
    meeting: Meeting,
    segments: list[TranscriptSegment],
    folder_name: str = "",
    images: list[MeetingImage] | None = None,
) -> str:
    lines = [f"# {meeting.title}", ""]
    lines.append(f"- **Date:** {(meeting.started_at or '')[:19].replace('T', ' ')}")
    if folder_name:
        lines.append(f"- **Folder:** {folder_name}")
    lines.append(f"- **Template:** {meeting.template_id}")
    lines.append(f"- **Status:** {meeting.status}")
    lines.append("")

    if meeting.summary_md.strip():
        lines.extend(["## Summary", "", meeting.summary_md.strip(), ""])
    if meeting.decisions:
        lines.append("## Decisions")
        lines.append("")
        lines.extend(f"- {d}" for d in meeting.decisions)
        lines.append("")
    if meeting.action_items:
        lines.append("## Action Items")
        lines.append("")
        lines.extend(f"- [ ] {a}" for a in meeting.action_items)
        lines.append("")
    if meeting.open_questions:
        lines.append("## Open Questions")
        lines.append("")
        lines.extend(f"- {q}" for q in meeting.open_questions)
        lines.append("")
    if meeting.scratchpad_md.strip():
        lines.extend(["## Scratchpad Notes", "", meeting.scratchpad_md.strip(), ""])
    if segments:
        lines.extend(["## Transcript", "", format_transcript_text(segments), ""])
    if images:
        lines.append("## Screenshots")
        lines.append("")
        for img in images:
            ts = format_timestamp(img.start_s)
            caption = " ".join(((img.caption or "").strip() or img.filename or "Screenshot").split())
            lines.append(f"### [{ts}] {caption}")
            lines.append("")
            lines.append(f"![{caption}]({img.disk_path})")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


class SessionController:
    def __init__(
        self,
        db: Database,
        templates: TemplatesStore,
        ollama: OllamaClient,
        transcriber: Transcriber,
        emit: Callable[[dict[str, Any]], None],
        *,
        capture_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.db = db
        self.templates = templates
        self.ollama = ollama
        self.transcriber = transcriber
        self._emit = emit
        self._capture_factory = capture_factory or AudioCapture

        self._lock = threading.RLock()
        self._state = SessionState.IDLE
        self._active_meeting: Meeting | None = None
        self._live_summary: LiveSummary | None = None
        self._capture: Any = None
        self._monitor: AudioLevelMonitor | None = None
        self._chunk_queue: queue.Queue[AudioChunk] = queue.Queue(maxsize=64)

        self._stop_workers = threading.Event()
        self._worker_threads: list[threading.Thread] = []
        self._finalize_thread: threading.Thread | None = None

        self._elapsed_base_s = 0.0
        self._run_started_mono = 0.0
        self._last_activity_mono = time.monotonic()
        self._idle_unloaded = True
        self._last_summary_sig: tuple[int, str, tuple[tuple[str, str], ...]] = (0, "", ())

        self.db.mark_orphaned_meetings_interrupted()

        self._watchdog_stop = threading.Event()
        self._watchdog = threading.Thread(target=self._idle_watchdog_loop, name="meetnotes-idle-watchdog", daemon=True)
        self._watchdog.start()

    def shutdown(self) -> None:
        self._watchdog_stop.set()
        self.stop_audio_monitor()
        with self._lock:
            state = self._state
            capture = self._capture
        if state in (SessionState.RECORDING, SessionState.PAUSED) and capture is not None:
            self._stop_workers.set()
            try:
                capture.stop()
            except Exception:
                pass
            with self._lock:
                self._capture = None
                meeting = self._active_meeting
                if meeting is not None:
                    self.db.update_meeting(meeting.id, status="interrupted", ended_at=utc_now_iso())
                self._state = SessionState.IDLE

    def get_state(self) -> SessionState:
        with self._lock:
            return self._state

    def get_active_meeting(self) -> Meeting | None:
        with self._lock:
            if self._active_meeting is None:
                return None
            return self.db.get_meeting(self._active_meeting.id) or self._active_meeting

    def get_live_summary(self) -> LiveSummary | None:
        with self._lock:
            return self._live_summary

    def get_elapsed_s(self) -> float:
        with self._lock:
            if self._state == SessionState.RECORDING and self._run_started_mono > 0:
                return self._elapsed_base_s + max(0.0, time.monotonic() - self._run_started_mono)
            return self._elapsed_base_s

    def is_monitoring(self) -> bool:
        with self._lock:
            return self._monitor is not None and self._monitor.is_running()

    def stop_audio_monitor(self) -> None:
        with self._lock:
            mon = self._monitor
            self._monitor = None
        if mon is not None:
            mon.stop()

    def toggle_audio_monitor(self, enabled: bool | None = None) -> bool:
        with self._lock:
            state = self._state
            currently = self._monitor is not None and self._monitor.is_running()
        target = (not currently) if enabled is None else bool(enabled)
        if not target:
            self.stop_audio_monitor()
            return False
        if state != SessionState.IDLE:
            return False
        self.stop_audio_monitor()
        settings = self.db.get_settings()
        mon = AudioLevelMonitor(
            mic_device_index=settings.mic_device_index,
            loopback_device_index=settings.loopback_device_index,
            mic_gain=settings.mic_gain,
            on_levels=lambda lv: self._emit({"type": "audio_levels", "mic": lv["mic"], "loopback": lv["loopback"]}),
        )
        mon.start()
        with self._lock:
            self._monitor = mon
        return True

    def set_mic_gain(self, gain: float) -> None:
        with self._lock:
            if self._capture is not None and hasattr(self._capture, "set_mic_gain"):
                self._capture.set_mic_gain(gain)
            if self._monitor is not None:
                self._monitor.set_mic_gain(gain)

    def restart_audio_monitor_if_active(self) -> None:
        if self.is_monitoring():
            self.toggle_audio_monitor(True)

    def get_audio_levels(self) -> dict[str, float]:
        with self._lock:
            capture = self._capture
            mon = self._monitor
            state = self._state
        if capture is not None and state == SessionState.RECORDING:
            return capture.get_levels()
        if mon is not None and mon.is_running():
            return mon.get_levels()
        return {"mic": 0.0, "loopback": 0.0}

    def _emit_state(self) -> None:
        with self._lock:
            state = self._state
            meeting_id = self._active_meeting.id if self._active_meeting else None
        self._emit(
            {
                "type": "session_state",
                "state": state.value,
                "meeting_id": meeting_id,
                "elapsed_s": round(self.get_elapsed_s(), 1),
            }
        )

    def _touch_activity(self) -> None:
        with self._lock:
            self._last_activity_mono = time.monotonic()
            self._idle_unloaded = False

    def _build_context_for_meeting(self, meeting: Meeting) -> tuple[str, ContextBundle | None]:
        settings = self.db.get_settings()
        if not meeting.folder_id:
            return "", None
        folder = self.db.get_folder(meeting.folder_id)
        if folder is None:
            return "", None
        docs = self.db.list_context_docs(folder.id, sync_disk=False)
        prior_meetings = self.db.list_meetings(folder_id=folder.id)
        bundle = build_folder_context(
            folder,
            docs,
            prior_meetings,
            settings.num_ctx,
            active_meeting_id=meeting.id,
        )
        return folder.glossary_text, bundle

    def start_meeting(
        self,
        title: str = "",
        folder_id: str | None = None,
        template_id: str = "general",
    ) -> Meeting:
        self.stop_audio_monitor()
        with self._lock:
            if self._state != SessionState.IDLE:
                raise RuntimeError(f"Cannot start meeting while session is {self._state.value}")
            settings = self.db.get_settings()
            meeting = self.db.create_meeting(
                title=title,
                folder_id=folder_id or None,
                template_id=template_id or "general",
                status="recording",
            )
            wav_path = self.db.recordings_dir / f"{meeting.id}.wav"
            meeting = self.db.update_meeting(meeting.id, audio_path=str(wav_path))

            self._chunk_queue = queue.Queue(maxsize=64)
            capture = self._capture_factory(
                wav_path,
                self._chunk_queue,
                mic_device_index=settings.mic_device_index,
                loopback_device_index=settings.loopback_device_index,
                chunk_seconds=settings.chunk_seconds,
                mic_gain=settings.mic_gain,
            )
            try:
                capture.start()
            except Exception as exc:
                self.db.update_meeting(meeting.id, status="error", ended_at=utc_now_iso())
                raise RuntimeError(f"Audio capture failed to start: {exc}") from exc

            self._capture = capture
            self._active_meeting = meeting
            self._live_summary = None
            self._state = SessionState.RECORDING
            self._elapsed_base_s = 0.0
            self._run_started_mono = time.monotonic()
            self._last_summary_sig = (0, "", ())
            self._stop_workers.clear()
            self._touch_activity()

            self._worker_threads = [
                threading.Thread(target=self._transcribe_loop, args=(meeting.id,), name="meetnotes-transcribe", daemon=True),
                threading.Thread(target=self._summary_loop, args=(meeting.id,), name="meetnotes-summary", daemon=True),
                threading.Thread(target=self._telemetry_loop, name="meetnotes-telemetry", daemon=True),
            ]
            for t in self._worker_threads:
                t.start()

        self._emit_state()
        return meeting

    def pause_meeting(self) -> SessionState:
        with self._lock:
            if self._state != SessionState.RECORDING:
                raise RuntimeError(f"Cannot pause while session is {self._state.value}")
            if self._run_started_mono > 0:
                self._elapsed_base_s += max(0.0, time.monotonic() - self._run_started_mono)
                self._run_started_mono = 0.0
            if self._capture is not None:
                self._capture.pause()
            self._state = SessionState.PAUSED
            if self._active_meeting is not None:
                self.db.update_meeting(self._active_meeting.id, status="paused")
        self._emit_state()
        return SessionState.PAUSED

    def resume_meeting(self) -> SessionState:
        with self._lock:
            if self._state != SessionState.PAUSED:
                raise RuntimeError(f"Cannot resume while session is {self._state.value}")
            if self._capture is not None:
                self._capture.resume()
            self._run_started_mono = time.monotonic()
            self._state = SessionState.RECORDING
            self._touch_activity()
            if self._active_meeting is not None:
                self.db.update_meeting(self._active_meeting.id, status="recording")
        self._emit_state()
        return SessionState.RECORDING

    def update_scratchpad(self, meeting_id: str, text: str) -> None:
        self.db.update_meeting(meeting_id, scratchpad_md=text)
        with self._lock:
            if self._active_meeting and self._active_meeting.id == meeting_id:
                self._active_meeting = self.db.get_meeting(meeting_id)

    def add_bookmark(self, label: str = "") -> TranscriptSegment:
        with self._lock:
            if self._state not in (SessionState.RECORDING, SessionState.PAUSED) or self._active_meeting is None:
                raise RuntimeError("No active recording session for bookmark")
            meeting_id = self._active_meeting.id
            elapsed = self.get_elapsed_s()
        seg = self.db.add_segment(
            meeting_id,
            kind=SegmentKind.BOOKMARK,
            start_s=elapsed,
            end_s=elapsed,
            speaker="Bookmark",
            text=(label or "").strip() or "Moment bookmarked",
            is_provisional=False,
        )
        self._emit({"type": "transcript_segment", "segment": seg.model_dump(mode="json")})
        return seg

    def add_note(self, text: str) -> TranscriptSegment:
        body = (text or "").strip()
        if not body:
            raise ValueError("Note text cannot be empty")
        with self._lock:
            if self._state not in (SessionState.RECORDING, SessionState.PAUSED) or self._active_meeting is None:
                raise RuntimeError("Start a meeting to post timestamped notes to the timeline")
            meeting_id = self._active_meeting.id
            elapsed = self.get_elapsed_s()
        seg = self.db.add_segment(
            meeting_id,
            kind=SegmentKind.BOOKMARK,
            start_s=elapsed,
            end_s=elapsed,
            speaker="Note",
            text=body,
            is_provisional=False,
        )
        self._emit({"type": "transcript_segment", "segment": seg.model_dump(mode="json")})
        return seg

    def stop_meeting(self) -> Meeting:
        with self._lock:
            if self._state not in (SessionState.RECORDING, SessionState.PAUSED) or self._active_meeting is None:
                raise RuntimeError(f"Cannot stop while session is {self._state.value}")
            if self._state == SessionState.RECORDING and self._run_started_mono > 0:
                self._elapsed_base_s += max(0.0, time.monotonic() - self._run_started_mono)
                self._run_started_mono = 0.0
            self._state = SessionState.FINALIZING
            capture = self._capture
            self._capture = None
            meeting = self.db.update_meeting(
                self._active_meeting.id,
                status="finalizing",
                ended_at=utc_now_iso(),
            )
            self._active_meeting = meeting
            threads = list(self._worker_threads)
            self._worker_threads.clear()

        if capture is not None:
            try:
                capture.stop()
            except Exception as exc:
                self._emit({"type": "meeting_error", "message": f"Audio stop warning: {exc}"})

        self._stop_workers.set()
        self._emit_state()

        t_finalize = threading.Thread(
            target=self._finalize_worker,
            args=(meeting.id, threads),
            name="meetnotes-finalize",
            daemon=True,
        )
        with self._lock:
            self._finalize_thread = t_finalize
        t_finalize.start()
        return meeting

    def _drain_pending_chunks(self, meeting_id: str) -> None:
        glossary = ""
        meeting = self.db.get_meeting(meeting_id)
        if meeting and meeting.folder_id:
            folder = self.db.get_folder(meeting.folder_id, sync_disk=False)
            if folder:
                glossary = folder.glossary_text
        while True:
            try:
                chunk = self._chunk_queue.get_nowait()
            except queue.Empty:
                break
            self._process_chunk(meeting_id, chunk, glossary)

    def _process_chunk(self, meeting_id: str, chunk: AudioChunk, glossary: str) -> None:
        try:
            text = self.transcriber.transcribe(chunk.samples, glossary_text=glossary)
        except Exception as exc:
            self._emit({"type": "meeting_error", "message": f"Transcription error: {exc}"})
            return
        if not text:
            return
        seg = self.db.add_segment(
            meeting_id,
            kind=SegmentKind.SPEECH,
            start_s=chunk.start_s,
            end_s=chunk.end_s,
            speaker=chunk.speaker,
            text=text,
            is_provisional=False,
        )
        self._emit({"type": "transcript_segment", "segment": seg.model_dump(mode="json")})

    def _transcribe_loop(self, meeting_id: str) -> None:
        while not self._stop_workers.is_set():
            try:
                chunk = self._chunk_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            glossary = ""
            meeting = self.db.get_meeting(meeting_id)
            if meeting and meeting.folder_id:
                folder = self.db.get_folder(meeting.folder_id, sync_disk=False)
                if folder:
                    glossary = folder.glossary_text
            self._process_chunk(meeting_id, chunk, glossary)

    def trigger_live_summary(self, *, force: bool = True) -> LiveSummary | None:
        meeting = self.get_active_meeting()
        if meeting is None:
            raise RuntimeError("No active meeting to summarize")
        segments = self.db.list_segments(meeting.id)
        images = self.db.list_meeting_images(meeting.id)
        sig = (len(segments), meeting.scratchpad_md or "", tuple((img.id, img.caption) for img in images))
        if not force and sig == self._last_summary_sig:
            return self.get_live_summary()
        if not segments and not (meeting.scratchpad_md or "").strip() and not images:
            return self.get_live_summary()

        settings = self.db.get_settings()
        glossary, bundle = self._build_context_for_meeting(meeting)
        transcript_text = format_transcript_text(segments)
        images_b64 = _encode_images_for_ollama(images[-3:])
        summary = self.ollama.generate_live_summary(
            meeting.id,
            transcript_text,
            scratchpad_md=meeting.scratchpad_md,
            glossary_text=glossary,
            context_bundle=bundle,
            model=settings.ollama_model,
            num_ctx=settings.num_ctx,
            images_b64=images_b64 or None,
        )
        with self._lock:
            self._live_summary = summary
            self._last_summary_sig = sig
        self.db.update_meeting(meeting.id, live_summary_json=summary.model_dump_json())
        self._touch_activity()
        self._emit({"type": "live_summary", "summary": summary.model_dump(mode="json")})
        return summary

    def _summary_loop(self, meeting_id: str) -> None:
        last_run = time.monotonic()
        while not self._stop_workers.is_set():
            interval = max(5, int(self.db.get_settings().summary_interval_s))
            if self._stop_workers.wait(timeout=1.0):
                break
            if self.get_state() != SessionState.RECORDING:
                continue
            if time.monotonic() - last_run >= interval:
                last_run = time.monotonic()
                try:
                    self.trigger_live_summary(force=False)
                except Exception as exc:
                    self._emit({"type": "meeting_error", "message": f"Live summary error: {exc}"})

    def _telemetry_loop(self) -> None:
        last_state_emit = 0.0
        while not self._stop_workers.is_set():
            levels = self.get_audio_levels()
            self._emit({"type": "audio_levels", "mic": levels["mic"], "loopback": levels["loopback"]})
            now = time.monotonic()
            if now - last_state_emit >= 1.0:
                last_state_emit = now
                self._emit_state()
            self._stop_workers.wait(timeout=0.15)

    def _finalize_worker(self, meeting_id: str, workers: list[threading.Thread]) -> None:
        for t in workers:
            if t.is_alive():
                t.join(timeout=5.0)
        self._drain_pending_chunks(meeting_id)
        try:
            finalized = self.regenerate_summary(meeting_id)
            finalized = self.db.update_meeting(finalized.id, status="completed")
            self._emit({"type": "meeting_finalized", "meeting": finalized.model_dump(mode="json")})
        except Exception as exc:
            err_meeting = self.db.update_meeting(meeting_id, status="error")
            self._emit({"type": "meeting_error", "message": f"Final minutes failed: {exc}"})
            self._emit({"type": "meeting_finalized", "meeting": err_meeting.model_dump(mode="json")})
        finally:
            with self._lock:
                self._active_meeting = None
                self._state = SessionState.IDLE
                self._elapsed_base_s = 0.0
                self._run_started_mono = 0.0
                self._touch_activity()
            self._emit_state()

    def regenerate_summary(self, meeting_id: str, template_id: str | None = None) -> Meeting:
        meeting = self.db.get_meeting(meeting_id)
        if meeting is None:
            raise KeyError(f"Meeting not found: {meeting_id}")
        tid = template_id or meeting.template_id or "general"
        template = self.templates.get_template(tid)
        settings = self.db.get_settings()
        segments = self.db.list_segments(meeting_id)
        images = self.db.list_meeting_images(meeting_id)
        transcript_text = format_transcript_text(segments)
        glossary, bundle = self._build_context_for_meeting(meeting)
        images_b64 = _encode_images_for_ollama(_select_images_for_final(images, limit=6))
        minutes = self.ollama.generate_final_minutes(
            transcript_text=transcript_text,
            scratchpad_md=meeting.scratchpad_md,
            template_prompt=template.prompt_md,
            glossary_text=glossary,
            context_bundle=bundle,
            title=meeting.title,
            model=settings.ollama_model,
            num_ctx=settings.num_ctx,
            images_b64=images_b64 or None,
        )
        updated = self.db.update_meeting(
            meeting_id,
            template_id=tid,
            status="completed",
            summary_md=minutes["summary_md"],
            decisions=minutes["decisions"],
            action_items=minutes["action_items"],
            open_questions=minutes["open_questions"],
        )
        self._touch_activity()
        return updated

    def _idle_watchdog_loop(self) -> None:
        while not self._watchdog_stop.wait(timeout=30.0):
            settings = self.db.get_settings()
            if settings.unload_after_minutes <= 0:
                continue
            with self._lock:
                state = self._state
                idle_s = time.monotonic() - self._last_activity_mono
                already = self._idle_unloaded
            if state == SessionState.IDLE and not already and idle_s >= settings.unload_after_minutes * 60:
                try:
                    self.transcriber.unload()
                    self.ollama.unload_model(settings.ollama_model)
                finally:
                    with self._lock:
                        self._idle_unloaded = True
