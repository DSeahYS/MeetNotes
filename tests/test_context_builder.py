from __future__ import annotations

from app.context_builder import (
    TRUNCATION_MARKER,
    build_folder_context,
    estimate_tokens,
    format_glossary_for_whisper,
)
from app.models import ContextDoc, Folder, Meeting


def _make_folder(glossary: str = "") -> Folder:
    return Folder(
        id="f1",
        slug="proj",
        name="Project Atlas",
        description="",
        glossary_text=glossary,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-02T00:00:00Z",
    )


def test_priority_packing_and_excludes_active_meeting() -> None:
    folder = _make_folder("PyAudioWPatch - WASAPI loopback library\nCTranslate2")
    docs = [
        ContextDoc(
            id="d_old",
            folder_id="f1",
            title="Old Spec",
            filename="old.md",
            disk_path="",
            pinned=True,
            updated_at="2026-01-01T10:00:00Z",
        ),
        ContextDoc(
            id="d_new",
            folder_id="f1",
            title="New Spec",
            filename="new.md",
            disk_path="",
            pinned=True,
            updated_at="2026-01-05T10:00:00Z",
        ),
        ContextDoc(
            id="d_unpinned",
            folder_id="f1",
            title="Unpinned",
            filename="skip.md",
            disk_path="",
            pinned=False,
            updated_at="2026-01-06T10:00:00Z",
        ),
    ]
    doc_contents = {
        "d_old": "Older context document body.",
        "d_new": "Most recent context document body.",
        "d_unpinned": "Should never be included.",
    }
    meetings = [
        Meeting(
            id="m_active",
            folder_id="f1",
            title="Active Now",
            started_at="2026-01-10T10:00:00Z",
            summary_md="Must be excluded.",
        ),
        Meeting(
            id="m_prev",
            folder_id="f1",
            title="Kickoff",
            started_at="2026-01-03T10:00:00Z",
            summary_md="Aligned on milestones.",
            decisions=["Use SQLite WAL"],
            action_items=["You: finalize schema"],
        ),
    ]

    bundle = build_folder_context(
        folder,
        docs,
        meetings,
        token_budget=8192,
        active_meeting_id="m_active",
        doc_contents=doc_contents,
    )

    assert bundle.sources == ["glossary.txt", "doc:new.md", "doc:old.md", "meeting:Kickoff"]
    assert "skip.md" not in bundle.text
    assert "Active Now" not in bundle.text
    assert "Use SQLite WAL" in bundle.text
    assert "You: finalize schema" in bundle.text
    assert bundle.truncated is False
    assert bundle.estimated_tokens == estimate_tokens(bundle.text)


def test_budget_truncation_marks_truncated() -> None:
    folder = _make_folder("ACME\nSDK")
    docs = [
        ContextDoc(
            id="d1",
            folder_id="f1",
            title="Huge Doc",
            filename="huge.md",
            disk_path="",
            pinned=True,
            updated_at="2026-01-05T10:00:00Z",
        )
    ]
    huge_text = "word " * 1200
    bundle = build_folder_context(
        folder,
        docs,
        [],
        token_budget=600,
        extra_reserve_tokens=0,
        doc_contents={"d1": huge_text},
    )
    assert bundle.truncated is True
    assert TRUNCATION_MARKER.strip() in bundle.text
    assert bundle.estimated_tokens <= bundle.budget_tokens + 20


def test_format_glossary_for_whisper() -> None:
    raw = """
    # Internal acronyms
    MeetNotes - local meeting app
    WASAPI: Windows Audio Session API
    gemma4, PyAudioWPatch; CTranslate2
    wasapi
    """
    prompt = format_glossary_for_whisper(raw)
    assert prompt == "MeetNotes, WASAPI, gemma4, PyAudioWPatch, CTranslate2"

    long_glossary = "\n".join(f"CustomTerm{i:03d}" for i in range(400))
    capped = format_glossary_for_whisper(long_glossary, max_tokens=200)
    assert len(capped) <= 800
    assert capped.startswith("CustomTerm000")
