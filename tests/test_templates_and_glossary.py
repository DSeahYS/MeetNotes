from __future__ import annotations

from pathlib import Path

from app.context_builder import format_glossary_for_whisper
from app.db import Database
from app.templates_store import TemplatesStore


def test_templates_seed_idempotently_and_preserve_user_edits(tmp_path: Path) -> None:
    tdir = tmp_path / "templates"
    store = TemplatesStore(tdir)
    listed = store.list_templates()
    ids = [t.id for t in listed]
    assert ids == ["general", "one_on_one", "standup", "client_call"]
    assert [t.name for t in listed] == ["General", "1-on-1", "Standup", "Client Call"]

    store.save_template("standup", "Daily Standup", "Custom standup prompt body.")
    reloaded = TemplatesStore(tdir)
    standup = reloaded.get_template("standup")
    assert standup.name == "Daily Standup"
    assert standup.prompt_md.strip() == "Custom standup prompt body."

    custom = reloaded.save_template("Retrospective!", "Retro", "What went well?")
    assert custom.id == "retrospective"
    assert (tdir / "retrospective.md").is_file()


def test_glossary_roundtrip_and_whisper_prompt(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        folder = db.create_folder("Platform")
        glossary = "Kubernetes - container orchestrator\ngRPC\nOpenTelemetry"
        updated = db.update_folder(folder.id, glossary_text=glossary)
        assert updated.glossary_text == glossary

        disk_path = db.folder_disk_dir(folder.slug) / "glossary.txt"
        assert disk_path.read_text(encoding="utf-8") == glossary
        assert format_glossary_for_whisper(updated.glossary_text) == "Kubernetes, gRPC, OpenTelemetry"
    finally:
        db.close()
