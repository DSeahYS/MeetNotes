from __future__ import annotations

import base64
import binascii
import json
import threading
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Callable

import webview

from app.audio_capture import list_audio_devices as _list_audio_devices
from app.context_builder import build_folder_context, is_probably_binary
from app.db import Database, slugify_name
from app.models import ContextDoc, MeetingImage, SegmentKind, utc_now_iso
from app.ollama_client import OllamaClient, encode_image_for_ollama
from app.session import SessionController, format_transcript_text, render_meeting_markdown
from app.templates_store import TemplatesStore
from app.transcriber import Transcriber
from app.win_native import (
    copy_text_to_clipboard,
    is_stealth_supported,
    open_in_explorer,
    set_launch_on_startup,
)


def _ok(**payload: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True}
    out.update(payload)
    return out


def _extract_docx_text(path: Path) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as archive:
        if "word/document.xml" not in archive.namelist():
            raise ValueError("Invalid Word document: missing word/document.xml")
        xml_bytes = archive.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for para in root.iter(f"{ns}p"):
        text = "".join(node.text for node in para.iter(f"{ns}t") if node.text).strip()
        if text:
            paragraphs.append(text)
    return "\n\n".join(paragraphs)


def _err(exc: Exception | str) -> dict[str, Any]:
    return {"ok": False, "error": str(exc)}


_MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _decode_image_data(data_url: str) -> bytes:
    raw = (data_url or "").strip()
    if not raw:
        raise ValueError("Image data is empty")
    if raw.lower().startswith("data:"):
        header, sep, payload = raw.partition(",")
        if not sep:
            raise ValueError("Malformed data URL")
        header_low = header.lower()
        if not header_low.startswith("data:image/") or ";base64" not in header_low:
            raise ValueError("Expected a base64 image data URL")
        b64_text = payload
    else:
        b64_text = raw
    b64_compact = "".join(b64_text.split())
    if len(b64_compact) > (_MAX_IMAGE_BYTES * 4 // 3) + 1024:
        raise ValueError("Image exceeds 20 MB limit")
    try:
        decoded = base64.b64decode(b64_compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid base64 image data: {exc}") from exc
    if not decoded:
        raise ValueError("Image data is empty")
    if len(decoded) > _MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds 20 MB limit")
    return decoded


def _make_thumb_url(path: Path, max_dim: int = 320) -> str:
    b64 = encode_image_for_ollama(path, max_dim=max_dim)
    return f"data:image/jpeg;base64,{b64}" if b64 else ""


class MeetNotesAPI:
    def __init__(
        self,
        *,
        project_root: Path,
        db: Database,
        templates: TemplatesStore,
        ollama: OllamaClient,
        transcriber: Transcriber,
        session: SessionController,
        emit: Callable[[dict[str, Any]], None],
        desktop_hooks: Any = None,
    ) -> None:
        self._project_root = Path(project_root).resolve()
        self._db = db
        self._templates = templates
        self._ollama = ollama
        self._transcriber = transcriber
        self._session = session
        self._emit = emit
        self._desktop = desktop_hooks

    def _serialize_doc(self, doc: ContextDoc, include_content: bool = True) -> dict[str, Any]:
        data = doc.model_dump(mode="json")
        if include_content:
            data["content"] = self._db.read_context_doc_content(doc)
        return data

    def _serialize_image(self, image: MeetingImage, include_thumb: bool = True) -> dict[str, Any]:
        data = image.model_dump(mode="json")
        if include_thumb:
            data["thumb_url"] = _make_thumb_url(Path(image.disk_path))
        return data

    def _compute_image_start_s(self, meeting_id: str) -> float:
        active = self._session.get_active_meeting()
        if active is not None and active.id == meeting_id:
            return round(self._session.get_elapsed_s(), 2)
        segments = self._db.list_segments(meeting_id)
        if segments:
            last = segments[-1]
            return float(last.end_s or last.start_s or 0.0)
        return 0.0

    def _add_image_bytes(
        self,
        meeting_id: str,
        raw_bytes: bytes,
        caption: str = "",
        filename: str = "screenshot.png",
    ) -> dict[str, Any]:
        if not raw_bytes:
            raise ValueError("Image data is empty")
        if len(raw_bytes) > _MAX_IMAGE_BYTES:
            raise ValueError("Image exceeds 20 MB limit")
        if self._db.get_meeting(meeting_id) is None:
            raise KeyError(f"Meeting not found: {meeting_id}")
        start_s = self._compute_image_start_s(meeting_id)
        image = self._db.add_meeting_image(
            meeting_id,
            raw_bytes,
            start_s=start_s,
            caption=caption,
            filename=filename,
        )
        seg = self._db.add_segment(
            meeting_id,
            kind=SegmentKind.BOOKMARK,
            start_s=start_s,
            end_s=start_s,
            speaker="Screenshot",
            text=(caption or "").strip() or "Screenshot attached",
            is_provisional=False,
        )
        image_dict = image.model_dump(mode="json")
        seg_dict = seg.model_dump(mode="json")
        thumb_url = _make_thumb_url(Path(image.disk_path))
        self._emit({"type": "transcript_segment", "segment": seg_dict})
        self._emit(
            {
                "type": "meeting_image_added",
                "meeting_id": meeting_id,
                "image": image_dict,
                "thumb_url": thumb_url,
            }
        )
        return {"image": image_dict, "thumb_url": thumb_url, "segment": seg_dict}

    # Bootstrap and settings

    def get_state(self) -> dict[str, Any]:
        try:
            settings = self._db.get_settings()
            ollama_res = self._ollama.list_models()
            active = self._session.get_active_meeting()
            live = self._session.get_live_summary()
            hotkey_status = (
                self._desktop.get_hotkey_status()
                if self._desktop is not None
                else {"registered": False, "hotkey": settings.bookmark_hotkey, "error": ""}
            )
            return _ok(
                session_state=self._session.get_state().value,
                active_meeting=active.model_dump(mode="json") if active else None,
                live_summary=live.model_dump(mode="json") if live else None,
                settings=settings.model_dump(mode="json"),
                audio_devices=_list_audio_devices(),
                ollama_status={
                    "running": ollama_res["running"],
                    "url": settings.ollama_url,
                    "model": settings.ollama_model,
                    **({"error": ollama_res["error"]} if ollama_res.get("error") else {}),
                },
                models=ollama_res["models"],
                overlay_stealth_supported=is_stealth_supported(),
                hotkey_status=hotkey_status,
            )
        except Exception as exc:
            return _err(exc)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        try:
            old = self._db.get_settings()
            updated = self._db.update_settings(patch or {})

            self._ollama.configure(updated.ollama_url, updated.ollama_model, updated.num_ctx)
            self._transcriber.configure(
                model_name=updated.whisper_model,
                device=updated.whisper_device,
                compute_type=updated.whisper_compute,
                vad_enabled=updated.vad_enabled,
                vad_threshold=updated.vad_threshold,
                language=updated.whisper_language,
            )
            if updated.launch_on_startup != old.launch_on_startup:
                set_launch_on_startup(updated.launch_on_startup, self._project_root)
            if self._desktop is not None:
                if updated.bookmark_hotkey != old.bookmark_hotkey:
                    self._desktop.update_hotkey(updated.bookmark_hotkey)
                if updated.overlay_position != old.overlay_position:
                    self._desktop.reposition_overlay(updated.overlay_position)
                if updated.overlay_stealth != old.overlay_stealth:
                    self._desktop.apply_overlay_stealth(updated.overlay_stealth)
                if updated.overlay_enabled != old.overlay_enabled:
                    self._desktop.toggle_overlay(updated.overlay_enabled)
            if updated.mic_gain != old.mic_gain:
                self._session.set_mic_gain(updated.mic_gain)
            if (
                updated.mic_device_index != old.mic_device_index
                or updated.loopback_device_index != old.loopback_device_index
            ):
                self._session.restart_audio_monitor_if_active()

            return _ok(settings=updated.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def list_audio_devices(self) -> dict[str, Any]:
        try:
            devs = _list_audio_devices()
            return _ok(mics=devs["mics"], loopbacks=devs["loopbacks"])
        except Exception as exc:
            return _err(exc)

    def get_audio_levels(self) -> dict[str, Any]:
        try:
            levels = self._session.get_audio_levels()
            return _ok(mic=levels["mic"], loopback=levels["loopback"])
        except Exception as exc:
            return _err(exc)

    def toggle_audio_monitor(self, enabled: bool | None = None) -> dict[str, Any]:
        try:
            active = self._session.toggle_audio_monitor(enabled)
            return _ok(active=active)
        except Exception as exc:
            return _err(exc)

    # Ollama and models

    def list_ollama_models(self) -> dict[str, Any]:
        try:
            res = self._ollama.list_models()
            payload: dict[str, Any] = {"running": res["running"], "models": res["models"]}
            if res.get("error"):
                payload["error"] = res["error"]
            return _ok(**payload)
        except Exception as exc:
            return _err(exc)

    def pull_ollama_model(self, name: str) -> dict[str, Any]:
        try:
            target = (name or "").strip()
            if not target:
                return _err("Model name is required")

            def _run() -> None:
                try:
                    self._emit(
                        {
                            "type": "model_pull_progress",
                            "name": target,
                            "status": "starting",
                            "completed": 0,
                            "total": 0,
                        }
                    )
                    self._ollama.pull_model(
                        target,
                        on_progress=lambda evt: self._emit({"type": "model_pull_progress", **evt}),
                    )
                    self._emit(
                        {
                            "type": "model_pull_progress",
                            "name": target,
                            "status": "success",
                            "completed": 1,
                            "total": 1,
                        }
                    )
                except Exception as exc:
                    self._emit(
                        {
                            "type": "model_pull_progress",
                            "name": target,
                            "status": f"error: {exc}",
                            "completed": 0,
                            "total": 0,
                        }
                    )

            threading.Thread(target=_run, name=f"meetnotes-pull-{target}", daemon=True).start()
            return _ok(name=target)
        except Exception as exc:
            return _err(exc)

    def unload_models(self) -> dict[str, Any]:
        try:
            settings = self._db.get_settings()
            self._transcriber.unload()
            self._ollama.unload_model(settings.ollama_model)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def check_whisper_status(self) -> dict[str, Any]:
        try:
            return _ok(**self._transcriber.status())
        except Exception as exc:
            return _err(exc)

    # Folders, context docs, glossary, Q&A

    def list_folders(self) -> dict[str, Any]:
        try:
            return _ok(folders=self._db.list_folders())
        except Exception as exc:
            return _err(exc)

    def create_folder(self, name: str, description: str = "") -> dict[str, Any]:
        try:
            folder = self._db.create_folder(name=name, description=description)
            return _ok(folder=folder.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def update_folder(self, folder_id: str, name: str, description: str, glossary_text: str) -> dict[str, Any]:
        try:
            folder = self._db.update_folder(
                folder_id,
                name=name,
                description=description,
                glossary_text=glossary_text,
            )
            return _ok(folder=folder.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def delete_folder(self, folder_id: str) -> dict[str, Any]:
        try:
            self._db.delete_folder(folder_id)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def get_folder_detail(self, folder_id: str) -> dict[str, Any]:
        try:
            folder = self._db.get_folder(folder_id, sync_disk=True)
            if folder is None:
                return _err(f"Folder not found: {folder_id}")
            docs = self._db.list_context_docs(folder_id, sync_disk=False)
            meetings = self._db.list_meetings(folder_id=folder_id)
            chat_messages = self._db.list_chat_messages(folder_id)
            settings = self._db.get_settings()
            preview = build_folder_context(folder, docs, meetings, settings.num_ctx)
            return _ok(
                folder=folder.model_dump(mode="json"),
                docs=[self._serialize_doc(d) for d in docs],
                meetings=[m.model_dump(mode="json") for m in meetings],
                chat_messages=[c.model_dump(mode="json") for c in chat_messages],
                context_preview=preview.model_dump(mode="json"),
            )
        except Exception as exc:
            return _err(exc)

    def import_context_doc_dialog(self, folder_id: str) -> dict[str, Any]:
        try:
            if self._desktop is None or self._desktop.main_window is None:
                return _err("Main window is not available for file picker")
            selection = self._desktop.main_window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=True,
                file_types=(
                    "Documents (*.md;*.txt;*.docx)",
                    "Markdown files (*.md)",
                    "Word documents (*.docx)",
                    "Text files (*.txt)",
                    "All files (*.*)",
                ),
            )
            if not selection:
                return _ok(docs=[])
            imported: list[dict[str, Any]] = []
            for raw_path in selection:
                p = Path(raw_path)
                if not p.is_file():
                    continue
                if p.suffix.lower() == ".docx":
                    content = _extract_docx_text(p)
                    save_name = f"{p.stem}.md"
                else:
                    raw = p.read_bytes()
                    if raw[:4] == b"PK\x03\x04":
                        content = _extract_docx_text(p)
                        save_name = f"{p.stem}.md"
                    else:
                        content = raw.decode("utf-8", errors="replace")
                        save_name = p.name
                if is_probably_binary(content):
                    raise ValueError(f"{p.name} looks like binary data rather than readable text.")
                doc = self._db.save_context_doc(folder_id, save_name, content)
                imported.append(self._serialize_doc(doc))
            return _ok(docs=imported)
        except Exception as exc:
            return _err(exc)

    def import_context_doc_content(self, folder_id: str, filename: str, content: str) -> dict[str, Any]:
        try:
            if is_probably_binary(content):
                return _err("This looks like a binary or .docx file. Use the Import button so text is extracted cleanly.")
            doc = self._db.save_context_doc(folder_id, filename, content)
            return _ok(doc=self._serialize_doc(doc))
        except Exception as exc:
            return _err(exc)

    def update_context_doc(
        self,
        doc_id: str,
        pinned: bool | None = None,
        content: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        try:
            doc = self._db.update_context_doc(doc_id, pinned=pinned, content=content, title=title)
            return _ok(doc=self._serialize_doc(doc))
        except Exception as exc:
            return _err(exc)

    def delete_context_doc(self, doc_id: str) -> dict[str, Any]:
        try:
            self._db.delete_context_doc(doc_id)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def ask_folder(self, folder_id: str, question: str) -> dict[str, Any]:
        try:
            q = (question or "").strip()
            if not q:
                return _err("Question cannot be empty")
            folder = self._db.get_folder(folder_id, sync_disk=True)
            if folder is None:
                return _err(f"Folder not found: {folder_id}")
            docs = self._db.list_context_docs(folder_id, sync_disk=False)
            meetings = self._db.list_meetings(folder_id=folder_id)
            history = self._db.list_chat_messages(folder_id)
            settings = self._db.get_settings()
            bundle = build_folder_context(folder, docs, meetings, settings.num_ctx)

            self._db.add_chat_message(folder_id, "user", q, sources=[])
            assistant_id = str(uuid.uuid4())

            def _on_chunk(delta: str) -> None:
                self._emit(
                    {
                        "type": "chat_chunk",
                        "folder_id": folder_id,
                        "message_id": assistant_id,
                        "delta": delta,
                        "done": False,
                    }
                )

            answer = self._ollama.ask_folder(
                folder.name,
                folder.glossary_text,
                bundle,
                history,
                q,
                on_chunk=_on_chunk,
                model=settings.ollama_model,
                num_ctx=settings.num_ctx,
            )
            self._emit(
                {
                    "type": "chat_chunk",
                    "folder_id": folder_id,
                    "message_id": assistant_id,
                    "delta": "",
                    "done": True,
                }
            )
            msg = self._db.add_chat_message(
                folder_id,
                "assistant",
                answer,
                sources=bundle.sources,
                message_id=assistant_id,
            )
            return _ok(message=msg.model_dump(mode="json"), context_sources=bundle.sources)
        except Exception as exc:
            return _err(exc)

    def clear_folder_chat(self, folder_id: str) -> dict[str, Any]:
        try:
            self._db.clear_folder_chat(folder_id)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def ask_live(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        folder_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            q = (question or "").strip()
            if not q:
                return _err("Question cannot be empty")

            active = self._session.get_active_meeting()
            settings = self._db.get_settings()
            transcript_text = ""
            scratchpad_md = ""
            images_b64: list[str] = []
            sources: list[str] = []
            exclude_meeting_id: str | None = None

            if active is not None:
                exclude_meeting_id = active.id
                transcript_text = format_transcript_text(self._db.list_segments(active.id))
                if transcript_text:
                    sources.append("live-transcript")
                scratchpad_md = active.scratchpad_md or ""
                if scratchpad_md.strip():
                    sources.append("scratchpad")
                for img in reversed(self._db.list_meeting_images(active.id)):
                    path = Path(img.disk_path)
                    if not path.is_file():
                        continue
                    b64 = encode_image_for_ollama(path)
                    if b64:
                        images_b64.append(b64)
                    if len(images_b64) >= 3:
                        break
                images_b64.reverse()
                if images_b64:
                    sources.append(f"screenshots:{len(images_b64)}")
                effective_folder_id = active.folder_id
            else:
                effective_folder_id = (folder_id or "").strip() or None

            glossary_text = ""
            bundle = None
            if effective_folder_id:
                folder = self._db.get_folder(effective_folder_id, sync_disk=True)
                if folder is not None:
                    glossary_text = folder.glossary_text
                    docs = self._db.list_context_docs(folder.id, sync_disk=False)
                    meetings = self._db.list_meetings(folder_id=folder.id)
                    bundle = build_folder_context(
                        folder,
                        docs,
                        meetings,
                        settings.num_ctx,
                        active_meeting_id=exclude_meeting_id,
                    )
                    sources.extend(bundle.sources)

            clean_history: list[dict[str, str]] = []
            if isinstance(history, list):
                for item in history:
                    if isinstance(item, dict):
                        role = str(item.get("role") or "").strip().lower()
                        content = str(item.get("content") or "")
                        if role in ("user", "assistant") and content.strip():
                            clean_history.append({"role": role, "content": content})
                clean_history = clean_history[-8:]

            message_id = str(uuid.uuid4())

            def _on_chunk(delta: str) -> None:
                self._emit(
                    {
                        "type": "live_chat_chunk",
                        "message_id": message_id,
                        "delta": delta,
                        "done": False,
                    }
                )

            answer = self._ollama.ask_live(
                transcript_text=transcript_text,
                scratchpad_md=scratchpad_md,
                glossary_text=glossary_text,
                context_bundle=bundle,
                history=clean_history,
                question=q,
                images_b64=images_b64 or None,
                on_chunk=_on_chunk,
                model=settings.ollama_model,
                num_ctx=settings.num_ctx,
            )
            self._emit(
                {
                    "type": "live_chat_chunk",
                    "message_id": message_id,
                    "delta": "",
                    "done": True,
                }
            )
            return _ok(answer=answer, sources=sources, message_id=message_id)
        except Exception as exc:
            return _err(exc)

    # Templates

    def list_templates(self) -> dict[str, Any]:
        try:
            return _ok(templates=[t.model_dump(mode="json") for t in self._templates.list_templates()])
        except Exception as exc:
            return _err(exc)

    def save_template(self, template_id: str, name: str, prompt_md: str) -> dict[str, Any]:
        try:
            tpl = self._templates.save_template(template_id, name, prompt_md)
            return _ok(template=tpl.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    # Recording and live session

    def start_meeting(self, title: str = "", folder_id: str | None = None, template_id: str = "general") -> dict[str, Any]:
        try:
            meeting = self._session.start_meeting(title=title, folder_id=folder_id or None, template_id=template_id)
            return _ok(meeting=meeting.model_dump(mode="json"), session_state=self._session.get_state().value)
        except Exception as exc:
            return _err(exc)

    def pause_meeting(self) -> dict[str, Any]:
        try:
            state = self._session.pause_meeting()
            return _ok(session_state=state.value)
        except Exception as exc:
            return _err(exc)

    def resume_meeting(self) -> dict[str, Any]:
        try:
            state = self._session.resume_meeting()
            return _ok(session_state=state.value)
        except Exception as exc:
            return _err(exc)

    def stop_meeting(self) -> dict[str, Any]:
        try:
            meeting = self._session.stop_meeting()
            return _ok(meeting=meeting.model_dump(mode="json"), session_state=self._session.get_state().value)
        except Exception as exc:
            return _err(exc)

    def update_scratchpad(self, meeting_id: str, text: str) -> dict[str, Any]:
        try:
            self._session.update_scratchpad(meeting_id, text)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def add_bookmark(self, label: str = "") -> dict[str, Any]:
        try:
            seg = self._session.add_bookmark(label)
            return _ok(segment=seg.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def add_note(self, text: str) -> dict[str, Any]:
        try:
            seg = self._session.add_note(text)
            return _ok(segment=seg.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def trigger_live_summary(self) -> dict[str, Any]:
        try:
            summary = self._session.trigger_live_summary(force=True)
            return _ok(live_summary=summary.model_dump(mode="json") if summary else None)
        except Exception as exc:
            return _err(exc)

    # Meetings, History, Export, Email

    def list_meetings(self, folder_id: str | None = None, query: str = "") -> dict[str, Any]:
        try:
            meetings = self._db.list_meetings(folder_id=folder_id or None, query=query)
            return _ok(meetings=[m.model_dump(mode="json") for m in meetings])
        except Exception as exc:
            return _err(exc)

    def get_meeting(self, meeting_id: str) -> dict[str, Any]:
        try:
            meeting = self._db.get_meeting(meeting_id)
            if meeting is None:
                return _err(f"Meeting not found: {meeting_id}")
            segments = self._db.list_segments(meeting_id)
            images = self._db.list_meeting_images(meeting_id)
            bundle_dump: dict[str, Any] | None = None
            if meeting.folder_id:
                folder = self._db.get_folder(meeting.folder_id, sync_disk=False)
                if folder is not None:
                    docs = self._db.list_context_docs(folder.id, sync_disk=False)
                    prior = self._db.list_meetings(folder_id=folder.id)
                    settings = self._db.get_settings()
                    bundle = build_folder_context(folder, docs, prior, settings.num_ctx, active_meeting_id=meeting.id)
                    bundle_dump = bundle.model_dump(mode="json")
            return _ok(
                meeting=meeting.model_dump(mode="json"),
                segments=[s.model_dump(mode="json") for s in segments],
                images=[self._serialize_image(img) for img in images],
                context_bundle=bundle_dump,
            )
        except Exception as exc:
            return _err(exc)

    def add_meeting_image(
        self,
        meeting_id: str,
        data_url: str,
        caption: str = "",
        filename: str = "screenshot.png",
    ) -> dict[str, Any]:
        try:
            raw_bytes = _decode_image_data(data_url)
            added = self._add_image_bytes(meeting_id, raw_bytes, caption=caption, filename=filename)
            return _ok(**added)
        except Exception as exc:
            return _err(exc)

    def add_meeting_image_dialog(self, meeting_id: str) -> dict[str, Any]:
        try:
            if self._desktop is None or self._desktop.main_window is None:
                return _err("Main window is not available for file picker")
            selection = self._desktop.main_window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=True,
                file_types=(
                    "Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp)",
                    "All files (*.*)",
                ),
            )
            if not selection:
                return _ok(images=[])
            added_list: list[dict[str, Any]] = []
            for raw_path in selection:
                p = Path(raw_path)
                if not p.is_file():
                    continue
                if p.stat().st_size > _MAX_IMAGE_BYTES:
                    raise ValueError(f"{p.name} exceeds 20 MB limit")
                added = self._add_image_bytes(meeting_id, p.read_bytes(), caption="", filename=p.name)
                added_list.append({**added["image"], "thumb_url": added["thumb_url"], "segment": added["segment"]})
            return _ok(images=added_list)
        except Exception as exc:
            return _err(exc)

    def get_meeting_image_data(self, image_id: str) -> dict[str, Any]:
        try:
            image = self._db.get_meeting_image(image_id)
            if image is None:
                return _err(f"Meeting image not found: {image_id}")
            resolved = Path(image.disk_path).resolve()
            if not resolved.is_relative_to(self._db.images_dir.resolve()):
                return _err("Invalid image path")
            if not resolved.is_file():
                return _err("Image file not found on disk")
            b64 = base64.b64encode(resolved.read_bytes()).decode("ascii")
            return _ok(image=image.model_dump(mode="json"), data_url=f"data:image/png;base64,{b64}")
        except Exception as exc:
            return _err(exc)

    def update_meeting_image_caption(self, image_id: str, caption: str) -> dict[str, Any]:
        try:
            image = self._db.update_meeting_image_caption(image_id, caption)
            return _ok(image=image.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def delete_meeting_image(self, image_id: str) -> dict[str, Any]:
        try:
            self._db.delete_meeting_image(image_id)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def update_meeting(
        self,
        meeting_id: str,
        title: str | None = None,
        folder_id: str | None = None,
        summary_md: str | None = None,
        scratchpad_md: str | None = None,
    ) -> dict[str, Any]:
        try:
            set_folder = folder_id is not None
            actual_folder = None if folder_id == "" else folder_id
            meeting = self._db.update_meeting(
                meeting_id,
                title=title,
                folder_id=actual_folder,
                set_folder=set_folder,
                summary_md=summary_md,
                scratchpad_md=scratchpad_md,
            )
            return _ok(meeting=meeting.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def update_segment(self, segment_id: str, text: str, speaker: str | None = None) -> dict[str, Any]:
        try:
            seg = self._db.update_segment(segment_id, text=text, speaker=speaker)
            return _ok(segment=seg.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def delete_meeting(self, meeting_id: str) -> dict[str, Any]:
        try:
            self._db.delete_meeting(meeting_id)
            return _ok()
        except Exception as exc:
            return _err(exc)

    def regenerate_summary(self, meeting_id: str, template_id: str | None = None) -> dict[str, Any]:
        try:
            meeting = self._session.regenerate_summary(meeting_id, template_id=template_id)
            return _ok(meeting=meeting.model_dump(mode="json"))
        except Exception as exc:
            return _err(exc)

    def draft_follow_up_email(self, meeting_id: str) -> dict[str, Any]:
        try:
            meeting = self._db.get_meeting(meeting_id)
            if meeting is None:
                return _err(f"Meeting not found: {meeting_id}")
            glossary = ""
            if meeting.folder_id:
                folder = self._db.get_folder(meeting.folder_id, sync_disk=False)
                if folder:
                    glossary = folder.glossary_text
            settings = self._db.get_settings()
            email = self._ollama.draft_follow_up_email(
                meeting,
                glossary_text=glossary,
                model=settings.ollama_model,
                num_ctx=settings.num_ctx,
            )
            self._db.update_meeting(meeting_id, follow_up_email=email)
            return _ok(email=email)
        except Exception as exc:
            return _err(exc)

    def export_meeting_md(self, meeting_id: str, target: str = "folder") -> dict[str, Any]:
        try:
            meeting = self._db.get_meeting(meeting_id)
            if meeting is None:
                return _err(f"Meeting not found: {meeting_id}")
            segments = self._db.list_segments(meeting_id)
            images = self._db.list_meeting_images(meeting_id)
            folder_name = ""
            if meeting.folder_id:
                folder = self._db.get_folder(meeting.folder_id, sync_disk=False)
                if folder:
                    folder_name = folder.name
            markdown = render_meeting_markdown(meeting, segments, folder_name=folder_name, images=images)
            mode = (target or "folder").lower()
            if mode == "string":
                return _ok(path="", markdown=markdown)
            if mode == "dialog":
                if self._desktop is None or self._desktop.main_window is None:
                    return _err("Main window is not available for save dialog")
                default_name = f"{(meeting.started_at or utc_now_iso())[:10]}-{slugify_name(meeting.title)}.md"
                selection = self._desktop.main_window.create_file_dialog(
                    webview.FileDialog.SAVE,
                    save_filename=default_name,
                    file_types=("Markdown files (*.md)", "All files (*.*)"),
                )
                if not selection:
                    return _ok(path="", markdown=markdown)
                save_path = Path(selection if isinstance(selection, str) else selection[0])
                save_path.write_text(markdown, encoding="utf-8")
                return _ok(path=str(save_path.resolve()), markdown=markdown)
            exported = self._db.write_meeting_export(meeting, markdown)
            return _ok(path=str(exported.resolve()), markdown=markdown)
        except Exception as exc:
            return _err(exc)

    def copy_to_clipboard(self, text: str) -> dict[str, Any]:
        try:
            ok, err = copy_text_to_clipboard(text or "")
            if not ok:
                return _err(err)
            return _ok()
        except Exception as exc:
            return _err(exc)

    # Overlay and window controls

    def toggle_overlay(self, visible: bool | None = None) -> dict[str, Any]:
        try:
            if self._desktop is None:
                return _err("Desktop shell is not active")
            shown = self._desktop.toggle_overlay(visible)
            return _ok(visible=shown)
        except Exception as exc:
            return _err(exc)

    def set_overlay_stealth(self, enabled: bool) -> dict[str, Any]:
        try:
            flag = bool(enabled)
            self._db.update_settings({"overlay_stealth": flag})
            if self._desktop is None:
                return _ok(active=False, error="Desktop shell is not active")
            active, err = self._desktop.apply_overlay_stealth(flag)
            payload: dict[str, Any] = {"active": active}
            if err:
                payload["error"] = err
            return _ok(**payload)
        except Exception as exc:
            return _err(exc)

    def show_main_window(self) -> dict[str, Any]:
        try:
            if self._desktop is not None:
                self._desktop.show_main_window()
            return _ok()
        except Exception as exc:
            return _err(exc)

    def move_overlay_by(self, dx: int, dy: int) -> dict[str, Any]:
        try:
            if self._desktop is not None:
                self._desktop.move_overlay_by(int(dx), int(dy))
            return _ok()
        except Exception as exc:
            return _err(exc)

    def set_overlay_expanded(self, expanded: bool) -> dict[str, Any]:
        try:
            if self._desktop is None:
                return _err("Desktop shell is not active")
            return _ok(expanded=self._desktop.set_overlay_expanded(bool(expanded)))
        except Exception as exc:
            return _err(exc)

    def open_data_folder(self, subpath: str = "") -> dict[str, Any]:
        try:
            target = self._db.resolve_safe_data_path(subpath)
            open_in_explorer(target)
            return _ok()
        except Exception as exc:
            return _err(exc)
