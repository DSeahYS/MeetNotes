from __future__ import annotations

import base64
import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Sequence

import httpx
from PIL import Image, ImageOps

from app.models import ChatMessage, ContextBundle, LiveSummary, Meeting, utc_now_iso

_FENCE_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_BRACE_RE = re.compile(r"(\{.*\})", re.DOTALL)
_VISION_UNSUPPORTED_TERMS = ("image", "vision", "multimodal", "does not support", "not supported")


def encode_image_for_ollama(path: Path, max_dim: int = 1280) -> str:
    try:
        limit = max(1, int(max_dim))
        with Image.open(path) as opened:
            img = ImageOps.exif_transpose(opened)
            img.load()
            has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
            if has_alpha:
                rgba = img.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, (20, 20, 22))
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb = img.convert("RGB")
            if max(rgb.size) > limit:
                rgb.thumbnail((limit, limit), Image.Resampling.LANCZOS)
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    for candidate in (text,):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    fence = _FENCE_JSON_RE.search(text)
    if fence:
        try:
            parsed = json.loads(fence.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    brace = _BRACE_RE.search(text)
    if brace:
        try:
            parsed = json.loads(brace.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [line.lstrip("-* ").strip() for line in value.splitlines() if line.strip()]
    return []


def _format_system_context(glossary_text: str, context_bundle: ContextBundle | None, extra: str = "") -> str:
    parts: list[str] = []
    if extra.strip():
        parts.append(extra.strip())
    if context_bundle and context_bundle.text.strip():
        parts.append("Shared folder context (use for terminology, names, and continuity):\n" + context_bundle.text.strip())
    elif glossary_text.strip():
        parts.append("Custom glossary (prefer exact spellings):\n" + glossary_text.strip())
    return "\n\n".join(parts)


def _trim_oldest_lines(text: str, max_chars: int) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    marker = "...[earlier lines trimmed]...\n"
    budget = max(64, max_chars - len(marker))
    kept: list[str] = []
    used = 0
    for line in reversed(cleaned.splitlines()):
        cost = len(line) + (1 if kept else 0)
        if kept and used + cost > budget:
            break
        if not kept and len(line) > budget:
            return marker + line[-budget:]
        kept.append(line)
        used += cost
    kept.reverse()
    return marker + "\n".join(kept)


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        default_model: str = "gemma4:12b",
        default_num_ctx: int = 16384,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self.default_model = default_model or "gemma4:12b"
        self.default_num_ctx = int(default_num_ctx or 16384)
        self._transport = transport

    def configure(self, base_url: str, default_model: str, default_num_ctx: int) -> None:
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self.default_model = default_model or "gemma4:12b"
        self.default_num_ctx = int(default_num_ctx or 16384)

    def _client(self, timeout: float) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, timeout=timeout, transport=self._transport)

    def list_models(self) -> dict[str, Any]:
        try:
            with self._client(timeout=5.0) as client:
                resp = client.get("/api/tags")
                resp.raise_for_status()
                data = resp.json()
            models: list[dict[str, Any]] = []
            for item in data.get("models", []) or []:
                size_bytes = int(item.get("size") or 0)
                models.append(
                    {
                        "name": str(item.get("name") or item.get("model") or ""),
                        "size_gb": round(size_bytes / (1024**3), 2),
                    }
                )
            return {"running": True, "models": models}
        except Exception as exc:
            return {"running": False, "models": [], "error": str(exc)}

    def pull_model(
        self,
        name: str,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        target = (name or "").strip()
        if not target:
            raise ValueError("Model name is required")
        with self._client(timeout=None) as client:
            with client.stream("POST", "/api/pull", json={"name": target, "stream": True}) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("error"):
                        raise RuntimeError(str(event["error"]))
                    if on_progress is not None:
                        on_progress(
                            {
                                "name": target,
                                "status": str(event.get("status") or ""),
                                "completed": int(event.get("completed") or 0),
                                "total": int(event.get("total") or 0),
                            }
                        )

    def unload_model(self, name: str | None = None) -> bool:
        target = (name or self.default_model).strip()
        if not target:
            return False
        try:
            with self._client(timeout=10.0) as client:
                resp = client.post(
                    "/api/generate",
                    json={"model": target, "prompt": "", "keep_alive": 0, "stream": False},
                )
                resp.raise_for_status()
            return True
        except Exception:
            return False

    def _extract_error_message(self, response: httpx.Response) -> str:
        raw = (response.text or "").strip()
        try:
            data = response.json()
            if isinstance(data, dict) and data.get("error"):
                return str(data["error"]).strip()
        except Exception:
            pass
        if raw:
            return raw[:400]
        return f"HTTP {response.status_code}"

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            raise RuntimeError(f"Ollama error ({response.status_code}): {self._extract_error_message(response)}")

    def _is_context_overflow(self, response: httpx.Response) -> bool:
        if response.status_code != 400:
            return False
        body = (response.text or "").lower()
        return "context length" in body or "too long" in body or "prompt is longer" in body

    def _shrink_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        shrunk: list[dict[str, Any]] = []
        for msg in messages:
            content = str(msg.get("content") or "")
            if msg.get("role") == "system" and len(content) > 1200:
                head = content[: len(content) // 2].rstrip()
                shrunk.append({**msg, "content": f"{head}\n...[context trimmed to fit num_ctx]..."})
            elif msg.get("role") == "user" and len(content) > 6000:
                tail = content[-(len(content) // 2) :].lstrip()
                shrunk.append({**msg, "content": f"...[earlier text trimmed]...\n{tail}"})
            else:
                shrunk.append(msg)
        return shrunk

    def _is_vision_unsupported(self, response: httpx.Response) -> bool:
        if response.status_code != 400:
            return False
        body = (response.text or "").lower()
        return any(term in body for term in _VISION_UNSUPPORTED_TERMS)

    def _attach_images(
        self,
        messages: Sequence[dict[str, Any]],
        images_b64: Sequence[str] | None,
    ) -> list[dict[str, Any]]:
        copied = [dict(m) for m in messages]
        clean = [b for b in (images_b64 or []) if b]
        if not clean:
            return copied
        for idx in range(len(copied) - 1, -1, -1):
            if copied[idx].get("role") == "user":
                copied[idx]["images"] = list(clean)
                break
        return copied

    def _has_images(self, messages: Sequence[dict[str, Any]]) -> bool:
        return any(bool(m.get("images")) for m in messages)

    def _strip_images(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        stripped: list[dict[str, Any]] = []
        for msg in messages:
            if "images" in msg:
                copy = dict(msg)
                copy.pop("images", None)
                stripped.append(copy)
            else:
                stripped.append(msg)
        return stripped

    def _should_retry_without_think(self, response: httpx.Response, payload: dict[str, Any]) -> bool:
        if "think" not in payload or response.status_code != 400:
            return False
        body = (response.text or "").lower()
        return "think" in body or "unknown" in body or "invalid" in body

    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        model: str | None = None,
        num_ctx: int | None = None,
        think: bool = False,
        format_json: bool = False,
        stream: bool = False,
        on_chunk: Callable[[str], None] | None = None,
        timeout: float = 180.0,
        images_b64: Sequence[str] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model or self.default_model,
            "messages": self._attach_images(messages, images_b64),
            "stream": stream,
            "options": {"num_ctx": int(num_ctx or self.default_num_ctx)},
            "think": think,
        }
        if format_json:
            payload["format"] = "json"

        with self._client(timeout=timeout) as client:
            if not stream:
                resp = client.post("/api/chat", json=payload)
                for _ in range(3):
                    if self._has_images(payload["messages"]) and self._is_vision_unsupported(resp):
                        payload = dict(payload)
                        payload["messages"] = self._strip_images(payload["messages"])
                        resp = client.post("/api/chat", json=payload)
                        continue
                    if self._should_retry_without_think(resp, payload):
                        payload = dict(payload)
                        payload.pop("think", None)
                        resp = client.post("/api/chat", json=payload)
                        continue
                    if self._is_context_overflow(resp):
                        payload = dict(payload)
                        payload["messages"] = self._shrink_messages(payload["messages"])
                        resp = client.post("/api/chat", json=payload)
                        continue
                    break
                self._raise_for_status(resp)
                data = resp.json()
                return str((data.get("message") or {}).get("content") or "").strip()

            full_parts: list[str] = []
            for attempt in range(4):
                with client.stream("POST", "/api/chat", json=payload) as resp:
                    if attempt < 3 and self._has_images(payload["messages"]) and self._is_vision_unsupported(resp):
                        resp.read()
                        payload = dict(payload)
                        payload["messages"] = self._strip_images(payload["messages"])
                        continue
                    if attempt < 3 and self._should_retry_without_think(resp, payload):
                        resp.read()
                        payload = dict(payload)
                        payload.pop("think", None)
                        continue
                    if attempt < 3 and self._is_context_overflow(resp):
                        resp.read()
                        payload = dict(payload)
                        payload["messages"] = self._shrink_messages(payload["messages"])
                        continue
                    if resp.status_code >= 400:
                        resp.read()
                        self._raise_for_status(resp)
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if event.get("error"):
                            raise RuntimeError(str(event["error"]))
                        delta = str((event.get("message") or {}).get("content") or "")
                        if delta:
                            full_parts.append(delta)
                            if on_chunk is not None:
                                on_chunk(delta)
                        if event.get("done"):
                            break
                    break
            return "".join(full_parts).strip()

    def generate_live_summary(
        self,
        meeting_id: str,
        transcript_text: str,
        scratchpad_md: str = "",
        glossary_text: str = "",
        context_bundle: ContextBundle | None = None,
        *,
        model: str | None = None,
        num_ctx: int | None = None,
        images_b64: Sequence[str] | None = None,
    ) -> LiveSummary:
        imgs = [b for b in (images_b64 or []) if b][-3:]
        extra = (
            "You maintain a terse, live rolling summary during an ongoing meeting. "
            "Respond ONLY with valid JSON having keys: "
            '{"bullets": [string], "action_items": [string], "open_questions": [string]}. '
            "Keep at most 5 bullets, 5 action items, and 4 open questions. Be factual and concise. "
            "Never include meta-instructions about JSON format or summarization rules in the output."
        )
        if imgs:
            extra += (
                " If screenshot images are attached, incorporate relevant visible text, "
                "numbers, charts, or UI details alongside the transcript."
            )
        system_prompt = _format_system_context(glossary_text, context_bundle, extra)
        user_parts = []
        if scratchpad_md.strip():
            user_parts.append(f"User scratchpad notes (prioritize these):\n{scratchpad_md.strip()}")
        user_parts.append(f"Transcript so far:\n{transcript_text.strip()}")
        raw = self.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            model=model,
            num_ctx=num_ctx,
            think=False,
            format_json=True,
            stream=False,
            timeout=60.0,
            images_b64=imgs or None,
        )
        parsed = _extract_json_object(raw)
        if parsed is not None:
            bullets = _as_str_list(parsed.get("bullets"))
            action_items = _as_str_list(parsed.get("action_items"))
            open_questions = _as_str_list(parsed.get("open_questions"))
        else:
            bullets = [line.lstrip("-* ").strip() for line in raw.splitlines() if line.strip()][:5]
            action_items = []
            open_questions = []
        return LiveSummary(
            meeting_id=meeting_id,
            updated_at=utc_now_iso(),
            bullets=bullets,
            action_items=action_items,
            open_questions=open_questions,
            context_sources=list(context_bundle.sources) if context_bundle else [],
            estimated_tokens=int(context_bundle.estimated_tokens) if context_bundle else 0,
        )

    def generate_final_minutes(
        self,
        transcript_text: str,
        scratchpad_md: str,
        template_prompt: str,
        glossary_text: str = "",
        context_bundle: ContextBundle | None = None,
        *,
        title: str = "",
        model: str | None = None,
        num_ctx: int | None = None,
        images_b64: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        imgs = [b for b in (images_b64 or []) if b][:6]
        merge_rule = (
            "You are generating structured final meeting minutes.\n"
            "CRITICAL SCRATCHPAD MERGE RULE: Treat the user's rough scratchpad bullets as high-priority anchors. "
            "Expand every scratchpad point using exact details from the transcript, verify names/numbers against the "
            "transcript and glossary, and integrate them directly into summary_md, decisions, action_items, and "
            "open_questions. Never discard a scratchpad item; if the transcript lacks detail on one, note that cleanly."
        )
        if imgs:
            merge_rule += (
                "\nIf screenshot images are attached, integrate visible details (text, numbers, charts, "
                "diagrams, or UI details) from the screenshots with the scratchpad and transcript."
            )
        merge_rule += (
            "\n\nRespond ONLY with valid JSON having these exact keys:\n"
            '{"summary_md": string, "decisions": [string], "action_items": [string], "open_questions": [string]}'
        )
        template_section = f"Meeting template instructions:\n{template_prompt.strip()}" if template_prompt.strip() else ""
        system_prompt = _format_system_context(
            glossary_text,
            context_bundle,
            "\n\n".join(p for p in (merge_rule, template_section) if p),
        )
        user_parts = []
        if title.strip():
            user_parts.append(f"Meeting title: {title.strip()}")
        if scratchpad_md.strip():
            user_parts.append(f"User scratchpad notes (high-priority anchors):\n{scratchpad_md.strip()}")
        else:
            user_parts.append("User scratchpad notes: (none)")
        user_parts.append(f"Transcript:\n{transcript_text.strip() or '(no speech captured)'}")

        raw = self.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            model=model,
            num_ctx=num_ctx,
            think=False,
            format_json=True,
            stream=False,
            timeout=240.0,
            images_b64=imgs or None,
        )
        parsed = _extract_json_object(raw)
        if parsed is not None:
            summary_md = str(parsed.get("summary_md") or "").strip()
            decisions = _as_str_list(parsed.get("decisions"))
            action_items = _as_str_list(parsed.get("action_items"))
            open_questions = _as_str_list(parsed.get("open_questions"))
            if not summary_md and raw.strip():
                summary_md = raw.strip()
            return {
                "summary_md": summary_md,
                "decisions": decisions,
                "action_items": action_items,
                "open_questions": open_questions,
            }
        return {
            "summary_md": raw.strip(),
            "decisions": [],
            "action_items": [],
            "open_questions": [],
        }

    def draft_follow_up_email(
        self,
        meeting: Meeting,
        glossary_text: str = "",
        *,
        model: str | None = None,
        num_ctx: int | None = None,
    ) -> str:
        system_prompt = _format_system_context(
            glossary_text,
            None,
            "Draft a crisp, professional plain-text follow-up email summarizing the meeting. "
            "Start with 'Subject: ...' followed by a blank line and the email body. "
            "Include key recap points, decisions, action items with owners, and open questions/next steps. "
            "Do not use markdown code fences.",
        )
        parts = [f"Title: {meeting.title}", f"Date: {meeting.started_at[:10]}"]
        if meeting.summary_md.strip():
            parts.append(f"Summary:\n{meeting.summary_md.strip()}")
        if meeting.decisions:
            parts.append("Decisions:\n" + "\n".join(f"- {d}" for d in meeting.decisions))
        if meeting.action_items:
            parts.append("Action Items:\n" + "\n".join(f"- {a}" for a in meeting.action_items))
        if meeting.open_questions:
            parts.append("Open Questions:\n" + "\n".join(f"- {q}" for q in meeting.open_questions))

        return self.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(parts)},
            ],
            model=model,
            num_ctx=num_ctx,
            think=False,
            stream=False,
            timeout=120.0,
        )

    def ask_folder(
        self,
        folder_name: str,
        glossary_text: str,
        context_bundle: ContextBundle | None,
        history: Sequence[ChatMessage],
        question: str,
        on_chunk: Callable[[str], None] | None = None,
        *,
        model: str | None = None,
        num_ctx: int | None = None,
    ) -> str:
        system_prompt = _format_system_context(
            glossary_text,
            context_bundle,
            f"You are answering questions about the '{folder_name}' meeting folder. "
            "Ground answers strictly in the provided glossary, context docs, and prior meeting summaries. "
            "If something is not covered in the folder context, say so clearly and concisely.",
        )
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for msg in history[-10:]:
            if msg.role in ("user", "assistant") and msg.content.strip():
                messages.append({"role": msg.role, "content": msg.content})
        messages.append({"role": "user", "content": question.strip()})

        return self.chat(
            messages,
            model=model,
            num_ctx=num_ctx,
            think=False,
            stream=on_chunk is not None,
            on_chunk=on_chunk,
            timeout=180.0,
        )

    def ask_live(
        self,
        *,
        transcript_text: str,
        scratchpad_md: str,
        glossary_text: str = "",
        context_bundle: ContextBundle | None = None,
        history: Sequence[dict[str, str]] = (),
        question: str,
        images_b64: Sequence[str] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        model: str | None = None,
        num_ctx: int | None = None,
    ) -> str:
        imgs = [b for b in (images_b64 or []) if b][-3:]
        extra = (
            "You are a concise, grounded AI assistant answering questions during an ongoing meeting. "
            "Use the live transcript, scratchpad notes, attached screenshots (if any), and folder context "
            "(glossary, context docs, and prior meeting summaries) provided to you. "
            "Keep answers brief and directly useful in real time. "
            "If something has not been mentioned or is not covered in the available context, say so plainly."
        )
        if imgs:
            extra += (
                " Screenshot images from the meeting are attached; reference relevant visible text, "
                "numbers, charts, or UI details when helpful."
            )
        system_prompt = _format_system_context(glossary_text, context_bundle, extra)

        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        valid_history: list[dict[str, str]] = []
        for msg in history:
            role = str(msg.get("role") or "").strip().lower()
            content = str(msg.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                valid_history.append({"role": role, "content": content})
        messages.extend(valid_history[-8:])

        user_parts: list[str] = []
        trimmed_scratchpad = _trim_oldest_lines(scratchpad_md, 8000)
        trimmed_transcript = _trim_oldest_lines(transcript_text, 24000)
        if trimmed_scratchpad:
            user_parts.append(f"Scratchpad notes:\n{trimmed_scratchpad}")
        if trimmed_transcript:
            user_parts.append(f"Live transcript so far:\n{trimmed_transcript}")
        if user_parts:
            user_parts.append(f"Question:\n{question.strip()}")
            user_content = "\n\n".join(user_parts)
        else:
            user_content = question.strip()
        messages.append({"role": "user", "content": user_content})

        return self.chat(
            messages,
            model=model,
            num_ctx=num_ctx,
            think=False,
            stream=True,
            on_chunk=on_chunk,
            timeout=180.0,
            images_b64=imgs or None,
        )
