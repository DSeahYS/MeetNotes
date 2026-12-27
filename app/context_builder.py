from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Mapping, Sequence

from app.models import ContextBundle, ContextDoc, Folder, Meeting

TRUNCATION_MARKER = "\n...[truncated]..."
_DATA_URI_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")
_CHARS_PER_TOKEN = 3.0


def is_probably_binary(text: str) -> bool:
    if not text:
        return False
    if text.startswith("PK\x03\x04") or "\x00" in text[:4096]:
        return True
    sample = text[:8192]
    bad = sum(1 for ch in sample if ch == "\ufffd" or (ord(ch) < 32 and ch not in "\n\r\t"))
    return (bad / len(sample)) > 0.02


def strip_bloat_for_context(text: str) -> str:
    if not text:
        return ""
    cleaned = _DATA_URI_RE.sub("[embedded image omitted]", text)
    cleaned = re.sub(r"\n{4,}", "\n\n\n", cleaned)
    return cleaned.strip()


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(math.ceil(len(text) / _CHARS_PER_TOKEN)))


def _truncate_to_tokens(text: str, max_tokens: int) -> tuple[str, bool]:
    if max_tokens <= 0:
        return "", bool(text)
    if estimate_tokens(text) <= max_tokens:
        return text, False
    char_budget = int(max_tokens * _CHARS_PER_TOKEN)
    reserve = len(TRUNCATION_MARKER)
    if char_budget <= reserve + 16:
        return text[:char_budget], True
    cut = text[: char_budget - reserve].rstrip()
    return f"{cut}{TRUNCATION_MARKER}", True


def _read_doc_content(doc: ContextDoc, doc_contents: Mapping[str, str] | None) -> str:
    if doc_contents is not None:
        if doc.id in doc_contents:
            return doc_contents[doc.id]
        if doc.disk_path in doc_contents:
            return doc_contents[doc.disk_path]
    if doc.disk_path:
        path = Path(doc.disk_path)
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                return ""
    return ""


def _format_meeting_digest(meeting: Meeting) -> str:
    date_part = (meeting.started_at or "")[:10]
    header = f"### {meeting.title} ({date_part})" if date_part else f"### {meeting.title}"
    parts = [header]
    if meeting.summary_md.strip():
        parts.append(meeting.summary_md.strip())
    if meeting.decisions:
        parts.append("Decisions:\n" + "\n".join(f"- {d}" for d in meeting.decisions))
    if meeting.action_items:
        parts.append("Action Items:\n" + "\n".join(f"- {a}" for a in meeting.action_items))
    return "\n\n".join(parts)


def build_folder_context(
    folder: Folder | None,
    docs: Sequence[ContextDoc],
    prior_meetings: Sequence[Meeting],
    token_budget: int,
    *,
    active_meeting_id: str | None = None,
    extra_reserve_tokens: int = 4096,
    doc_contents: Mapping[str, str] | None = None,
) -> ContextBundle:
    effective_budget = max(512, min(int(token_budget) // 2, int(token_budget) - int(extra_reserve_tokens)))
    if folder is None:
        return ContextBundle(
            text="",
            sources=[],
            estimated_tokens=0,
            budget_tokens=effective_budget,
            truncated=False,
        )

    sections: list[str] = []
    sources: list[str] = []
    used_tokens = 0
    truncated = False

    glossary = (folder.glossary_text or "").strip()
    if glossary:
        block = f"## Folder Glossary ({folder.name})\n{glossary}"
        tokens = estimate_tokens(block)
        if used_tokens + tokens <= effective_budget:
            sections.append(block)
            sources.append("glossary.txt")
            used_tokens += tokens
        else:
            remaining = effective_budget - used_tokens
            if remaining >= 32:
                clipped, _ = _truncate_to_tokens(block, remaining)
                sections.append(clipped)
                sources.append("glossary.txt")
                used_tokens += estimate_tokens(clipped)
            truncated = True

    pinned_docs = sorted(
        (d for d in docs if d.pinned),
        key=lambda d: d.updated_at or "",
        reverse=True,
    )
    for doc in pinned_docs:
        remaining = effective_budget - used_tokens
        if remaining <= 32:
            truncated = True
            break
        raw_body = _read_doc_content(doc, doc_contents)
        if not raw_body.strip():
            continue
        if is_probably_binary(raw_body):
            sources.append(f"skipped-binary:{doc.filename}")
            truncated = True
            continue
        body = strip_bloat_for_context(raw_body)
        if not body:
            continue
        block = f"## Context Doc: {doc.title} ({doc.filename})\n{body}"
        tokens = estimate_tokens(block)
        if tokens <= remaining:
            sections.append(block)
            sources.append(f"doc:{doc.filename}")
            used_tokens += tokens
        else:
            clipped, _ = _truncate_to_tokens(block, remaining)
            if clipped:
                sections.append(clipped)
                sources.append(f"doc:{doc.filename}")
                used_tokens += estimate_tokens(clipped)
            truncated = True

    eligible_meetings = [
        m
        for m in prior_meetings
        if m.id != active_meeting_id
        and (m.summary_md.strip() or m.decisions or m.action_items)
    ]
    eligible_meetings.sort(key=lambda m: m.started_at or "", reverse=True)
    for meeting in eligible_meetings:
        remaining = effective_budget - used_tokens
        if remaining <= 40:
            truncated = True
            break
        digest = _format_meeting_digest(meeting)
        block = f"## Prior Meeting\n{digest}"
        tokens = estimate_tokens(block)
        if tokens <= remaining:
            sections.append(block)
            sources.append(f"meeting:{meeting.title}")
            used_tokens += tokens
        else:
            clipped, _ = _truncate_to_tokens(block, remaining)
            if clipped:
                sections.append(clipped)
                sources.append(f"meeting:{meeting.title}")
                used_tokens += estimate_tokens(clipped)
            truncated = True

    combined = "\n\n---\n\n".join(sections)
    return ContextBundle(
        text=combined,
        sources=sources,
        estimated_tokens=estimate_tokens(combined),
        budget_tokens=effective_budget,
        truncated=truncated,
    )


def format_glossary_for_whisper(glossary_text: str, max_tokens: int = 200) -> str:
    if not glossary_text or not glossary_text.strip():
        return ""
    terms: list[str] = []
    seen: set[str] = set()
    for raw_line in glossary_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        head = re.split(r"(?:\s*:\s+|\s+[-–—=]\s+)", line, maxsplit=1)[0].strip()
        for piece in re.split(r"[,;]", head):
            term = piece.strip()
            if not term:
                continue
            key = term.lower()
            if key not in seen:
                seen.add(key)
                terms.append(term)
    if not terms:
        return ""
    max_chars = max_tokens * 4
    selected: list[str] = []
    length = 0
    for term in terms:
        addition = len(term) + (2 if selected else 0)
        if selected and length + addition > max_chars:
            break
        if not selected and len(term) > max_chars:
            selected.append(term[:max_chars])
            break
        selected.append(term)
        length += addition
    return ", ".join(selected)
