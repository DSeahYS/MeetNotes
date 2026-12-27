from __future__ import annotations

import re
from pathlib import Path

from app.models import TemplateInfo

DEFAULT_TEMPLATES: dict[str, tuple[str, str]] = {
    "general": (
        "General",
        """# General Meeting

Produce crisp, factual meeting minutes organized around what actually happened.

Priorities:
- Anchor on the user's rough scratchpad notes when provided, verifying and expanding them against the transcript.
- Capture key discussion points concisely without filler or repetition.
- List concrete decisions reached with any rationale mentioned.
- List action items with owner (You / Others / named person) and due date if stated.
- List open questions or unresolved items for follow-up.
""",
    ),
    "one_on_one": (
        "1-on-1",
        """# 1-on-1 Check-In

Summarize this 1-on-1 conversation clearly for future check-ins.

Priorities:
- Anchor on the user's rough scratchpad notes and expand them using the transcript.
- Group updates, wins, feedback, blockers, and growth/career topics cleanly.
- Highlight agreed commitments, support needed, and coaching items.
- Record concrete action items with owner and timing.
- Keep open questions and follow-ups ready to revisit at the next 1-on-1.
""",
    ),
    "standup": (
        "Standup",
        """# Standup

Write a tight, scannable standup summary.

Priorities:
- Anchor on the user's rough scratchpad notes first.
- Summarize completed work, current focus, and upcoming next steps by participant (You / Others / named).
- Call out blockers, dependencies, and risks explicitly.
- Keep action items short and immediately actionable.
- List open questions needing async follow-up or a separate sync.
""",
    ),
    "client_call": (
        "Client Call",
        """# Client Call

Write clear, professional client-call minutes suitable for follow-up.

Priorities:
- Anchor on the user's rough scratchpad notes first, verifying details against the transcript.
- Capture client goals, requirements, scope changes, pricing/timeline points, and objections.
- Record commitments and decisions clearly so nothing is misrepresented.
- List deliverables and action items with owner (You / Client / named) and deadlines.
- Highlight open questions, approvals needed, and next meeting steps.
""",
    ),
}

_SAFE_ID_RE = re.compile(r"[^a-z0-9_-]+")


def _slugify_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", raw.strip().lower().replace("-", "_")).strip("_")
    return cleaned or "template"


def _parse_template_file(template_id: str, path: Path) -> TemplateInfo:
    raw = path.read_text(encoding="utf-8")
    name = DEFAULT_TEMPLATES.get(template_id, (template_id.replace("_", " ").title(), ""))[0]
    body = raw
    if raw.startswith("<!-- name:"):
        first_nl = raw.find("\n")
        header = raw if first_nl == -1 else raw[:first_nl]
        match = re.match(r"<!--\s*name:\s*(.+?)\s*-->", header.strip())
        if match:
            name = match.group(1).strip() or name
            body = "" if first_nl == -1 else raw[first_nl + 1 :].lstrip("\r\n")
    return TemplateInfo(
        id=template_id,
        name=name,
        filename=path.name,
        disk_path=str(path.resolve()),
        prompt_md=body,
    )


def _format_template_file(name: str, prompt_md: str) -> str:
    safe_name = name.replace("-->", "").replace("\n", " ").strip() or "Template"
    body = prompt_md.lstrip("\r\n")
    return f"<!-- name: {safe_name} -->\n\n{body}"


class TemplatesStore:
    def __init__(self, templates_dir: Path) -> None:
        self.templates_dir = Path(templates_dir).resolve()
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self.seed_defaults()

    def seed_defaults(self) -> None:
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        for tid, (name, prompt) in DEFAULT_TEMPLATES.items():
            path = self.templates_dir / f"{tid}.md"
            if not path.exists():
                path.write_text(_format_template_file(name, prompt), encoding="utf-8")

    def _safe_path(self, template_id: str) -> tuple[str, Path]:
        tid = _slugify_id(template_id)
        candidate = (self.templates_dir / f"{tid}.md").resolve()
        if candidate.parent != self.templates_dir:
            raise ValueError(f"Invalid template id: {template_id}")
        return tid, candidate

    def list_templates(self) -> list[TemplateInfo]:
        self.seed_defaults()
        order = {tid: idx for idx, tid in enumerate(DEFAULT_TEMPLATES.keys())}
        items: list[TemplateInfo] = []
        for path in self.templates_dir.glob("*.md"):
            if not path.is_file():
                continue
            resolved = path.resolve()
            if resolved.parent != self.templates_dir:
                continue
            tid = resolved.stem
            items.append(_parse_template_file(tid, resolved))
        items.sort(key=lambda t: (order.get(t.id, 999), t.name.lower()))
        return items

    def get_template(self, template_id: str) -> TemplateInfo:
        tid, path = self._safe_path(template_id)
        if not path.exists():
            self.seed_defaults()
        if path.exists():
            return _parse_template_file(tid, path)
        fallback_path = self.templates_dir / "general.md"
        return _parse_template_file("general", fallback_path)

    def save_template(self, template_id: str, name: str, prompt_md: str) -> TemplateInfo:
        tid, path = self._safe_path(template_id)
        clean_name = (name or tid.replace("_", " ").title()).strip()
        path.write_text(_format_template_file(clean_name, prompt_md), encoding="utf-8")
        return _parse_template_file(tid, path)
