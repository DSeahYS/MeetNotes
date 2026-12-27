from __future__ import annotations

from pathlib import Path

import pytest

from app.db import Database, slugify_name
from app.models import SegmentKind


def test_slugify_and_duplicate_folder_slugs(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        assert slugify_name("Q4 Product Sync!") == "q4-product-sync"
        f1 = db.create_folder("Acme Corp", "Main client")
        f2 = db.create_folder("Acme Corp", "Duplicate name")
        assert f1.slug == "acme-corp"
        assert f2.slug == "acme-corp-2"
        assert (tmp_path / "data" / "folders" / "acme-corp" / "docs").is_dir()
        assert (tmp_path / "data" / "folders" / "acme-corp" / "notes").is_dir()
        assert (tmp_path / "data" / "folders" / "acme-corp" / "glossary.txt").is_file()
    finally:
        db.close()


def test_folder_disk_sync_and_path_traversal_guard(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        folder = db.create_folder("Alpha")
        fdir = db.folder_disk_dir(folder.slug)

        glossary_file = fdir / "glossary.txt"
        glossary_file.write_text("KVKK\nWebRTC", encoding="utf-8")
        doc_file = fdir / "docs" / "roadmap.md"
        doc_file.write_text("# Roadmap\nShip v1 in Q2.", encoding="utf-8")

        synced = db.get_folder(folder.id, sync_disk=True)
        assert synced is not None
        assert "KVKK" in synced.glossary_text

        docs = db.list_context_docs(folder.id, sync_disk=True)
        assert len(docs) == 1
        assert docs[0].filename == "roadmap.md"
        assert docs[0].pinned is True
        old_hash = docs[0].content_hash

        db.update_context_doc(docs[0].id, pinned=False)
        doc_file.write_text("# Roadmap\nShip v1 in Q2 and v2 in Q3 with mobile support.", encoding="utf-8")
        docs_after = db.list_context_docs(folder.id, sync_disk=True)
        assert docs_after[0].pinned is False
        assert docs_after[0].content_hash != old_hash
        assert docs_after[0].token_estimate > docs[0].token_estimate

        saved = db.save_context_doc(folder.id, "../../escape.md", "safe body")
        assert Path(saved.disk_path).resolve().parent == (fdir / "docs").resolve()

        with pytest.raises(ValueError):
            db.resolve_safe_data_path("../../Windows/System32")
        with pytest.raises(ValueError):
            db.folder_disk_dir("../outside")
    finally:
        db.close()


def test_delete_folder_unlinks_meetings_and_search_matches_all_fields(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        folder = db.create_folder("Engineering")
        m1 = db.create_meeting("Sprint Planning", folder_id=folder.id)
        db.update_meeting(m1.id, summary_md="Agreed on PostgreSQL migration timeline.")
        m2 = db.create_meeting("Design Review", folder_id=folder.id)
        db.update_meeting(m2.id, scratchpad_md="Check contrast ratio for badges.")
        m3 = db.create_meeting("Vendor Call", folder_id=folder.id)
        db.add_segment(m3.id, kind=SegmentKind.SPEECH, start_s=1.0, end_s=4.0, speaker="Others", text="Quote includes telemetry add-on")

        assert [m.id for m in db.list_meetings(query="Sprint")] == [m1.id]
        assert [m.id for m in db.list_meetings(query="PostgreSQL")] == [m1.id]
        assert [m.id for m in db.list_meetings(query="contrast ratio")] == [m2.id]
        assert [m.id for m in db.list_meetings(query="telemetry")] == [m3.id]
        assert len(db.list_meetings(folder_id=folder.id)) == 3

        db.delete_folder(folder.id)
        assert db.get_folder(folder.id) is None
        unlinked = db.get_meeting(m1.id)
        assert unlinked is not None
        assert unlinked.folder_id is None
        assert len(db.list_meetings()) == 3
    finally:
        db.close()


def test_settings_and_orphaned_recovery(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        defaults = db.get_settings()
        assert defaults.ollama_model == "qwen3.5:9b"
        assert defaults.num_ctx == 16384
        assert defaults.vad_enabled is True
        assert defaults.bookmark_hotkey == "Ctrl+Shift+M"

        updated = db.update_settings({"vad_threshold": 0.65, "overlay_stealth": True, "unknown_key": 123})
        assert updated.vad_threshold == 0.65
        assert updated.overlay_stealth is True

        m_rec = db.create_meeting("Live crash", status="recording")
        m_done = db.create_meeting("Finished", status="completed")
        count = db.mark_orphaned_meetings_interrupted()
        assert count == 1
        assert db.get_meeting(m_rec.id).status == "interrupted"
        assert db.get_meeting(m_done.id).status == "completed"
    finally:
        db.close()
