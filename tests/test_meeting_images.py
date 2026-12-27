from __future__ import annotations

import base64
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from app.api import MeetNotesAPI
from app.db import Database
from app.models import SegmentKind
from app.ollama_client import OllamaClient, encode_image_for_ollama
from app.session import SessionController, render_meeting_markdown
from app.templates_store import TemplatesStore


def _make_image_bytes(
    width: int = 200,
    height: int = 120,
    *,
    mode: str = "RGB",
    color: tuple[int, ...] = (40, 120, 200),
    fmt: str = "PNG",
) -> bytes:
    img = Image.new(mode, (width, height), color=color)
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class _DummyTranscriber:
    def transcribe(self, _samples: Any, **_kwargs: Any) -> str:
        return ""

    def unload(self) -> None:
        return None


class _RecordingOllama:
    def __init__(self) -> None:
        self.live_images: list[list[str] | None] = []
        self.final_images: list[list[str] | None] = []

    def generate_live_summary(self, meeting_id: str, transcript_text: str, scratchpad_md: str = "", **kwargs: Any) -> Any:
        from app.models import LiveSummary, utc_now_iso

        imgs = kwargs.get("images_b64")
        self.live_images.append(list(imgs) if imgs else None)
        return LiveSummary(meeting_id=meeting_id, updated_at=utc_now_iso(), bullets=["Seen slide"])

    def generate_final_minutes(self, **_kwargs: Any) -> dict[str, Any]:
        imgs = _kwargs.get("images_b64")
        self.final_images.append(list(imgs) if imgs else None)
        return {
            "summary_md": "Minutes with screenshots.",
            "decisions": [],
            "action_items": [],
            "open_questions": [],
        }

    def unload_model(self, _name: str | None = None) -> bool:
        return True


def test_db_meeting_images_crud_and_cascade_cleanup(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        meeting = db.create_meeting("Design Critique", status="completed")
        raw_1 = _make_image_bytes(320, 180, mode="RGBA", color=(255, 0, 0, 128))
        raw_2 = _make_image_bytes(640, 360, mode="RGB", color=(0, 200, 100))

        img_late = db.add_meeting_image(meeting.id, raw_2, start_s=42.5, caption="Later slide", filename="slide2.png")
        img_early = db.add_meeting_image(meeting.id, raw_1, start_s=10.0, caption="First slide", filename="../../evil.png")

        assert Path(img_early.disk_path).resolve().is_relative_to(db.images_dir.resolve())
        assert Path(img_early.disk_path).is_file()
        assert img_early.filename == "evil.png"
        assert (img_early.width, img_early.height) == (320, 180)
        assert (img_late.width, img_late.height) == (640, 360)

        listed = db.list_meeting_images(meeting.id)
        assert [i.id for i in listed] == [img_early.id, img_late.id]

        fetched = db.get_meeting_image(img_early.id)
        assert fetched is not None and fetched.caption == "First slide"

        updated = db.update_meeting_image_caption(img_early.id, "Updated caption")
        assert updated.caption == "Updated caption"
        assert db.get_meeting_image(img_early.id).caption == "Updated caption"

        with pytest.raises(ValueError):
            db.add_meeting_image("../escape", raw_1)
        with pytest.raises(ValueError):
            db.add_meeting_image(meeting.id, b"not an image")

        db.delete_meeting_image(img_early.id)
        assert db.get_meeting_image(img_early.id) is None
        assert not Path(img_early.disk_path).exists()
        assert Path(img_late.disk_path).is_file()

        meeting_img_dir = db.images_dir / meeting.id
        assert meeting_img_dir.is_dir()
        db.delete_meeting(meeting.id)
        assert not meeting_img_dir.exists()
        assert db.list_meeting_images(meeting.id) == []
    finally:
        db.close()


def test_encode_image_for_ollama_resizes_and_flattens_alpha(tmp_path: Path) -> None:
    src = tmp_path / "oversized.png"
    src.write_bytes(_make_image_bytes(2560, 1440, mode="RGBA", color=(255, 100, 0, 0)))

    encoded = encode_image_for_ollama(src, max_dim=1280)
    assert encoded
    decoded = base64.b64decode(encoded)
    with Image.open(BytesIO(decoded)) as out:
        assert out.format == "JPEG"
        assert max(out.size) <= 1280
        assert out.size == (1280, 720)
        assert out.mode == "RGB"
        assert out.getpixel((0, 0)) == (20, 20, 22)

    assert encode_image_for_ollama(tmp_path / "missing.png") == ""


def test_ollama_chat_attaches_images_and_retries_when_vision_unsupported() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if any("images" in m for m in body["messages"]):
            return httpx.Response(400, json={"error": "model does not support images"})
        return httpx.Response(200, json={"message": {"content": "Text fallback succeeded."}})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    caller_messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "First turn"},
        {"role": "assistant", "content": "Ack"},
        {"role": "user", "content": "Describe this slide"},
    ]
    result = client.chat(caller_messages, images_b64=["abc123", ""])
    assert result == "Text fallback succeeded."
    assert len(calls) == 2
    assert calls[0]["messages"][-1]["images"] == ["abc123"]
    assert "images" not in calls[0]["messages"][1]
    assert all("images" not in m for m in calls[1]["messages"])
    assert all("images" not in m for m in caller_messages)

    live_calls: list[dict[str, Any]] = []

    def live_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        live_calls.append(body)
        return httpx.Response(200, json={"message": {"content": '{"bullets":["b"],"action_items":[],"open_questions":[]}'}})

    live_client = OllamaClient(transport=httpx.MockTransport(live_handler))
    live_client.generate_live_summary("m1", "[00:01] You: check chart", images_b64=["i1", "i2", "i3", "i4"])
    assert live_calls[0]["messages"][-1]["images"] == ["i2", "i3", "i4"]
    assert "screenshot images are attached" in live_calls[0]["messages"][0]["content"].lower()

    live_client.generate_final_minutes(
        "transcript",
        "- anchor",
        "# General",
        images_b64=["f1", "f2", "f3", "f4", "f5", "f6", "f7"],
    )
    assert live_calls[1]["messages"][-1]["images"] == ["f1", "f2", "f3", "f4", "f5", "f6"]
    assert "screenshot" in live_calls[1]["messages"][0]["content"].lower()


def test_render_meeting_markdown_includes_screenshots_section(tmp_path: Path) -> None:
    db = Database(tmp_path / "data")
    try:
        meeting = db.create_meeting("Roadmap Review", status="completed")
        img = db.add_meeting_image(meeting.id, _make_image_bytes(100, 60), start_s=65.0, caption="Q3 metrics")
        md_without = render_meeting_markdown(meeting, [])
        assert "## Screenshots" not in md_without

        md_with = render_meeting_markdown(meeting, [], folder_name="Product", images=[img])
        assert "## Screenshots" in md_with
        assert "01:05" in md_with
        assert f"![Q3 metrics]({img.disk_path})" in md_with
    finally:
        db.close()


def test_api_add_get_update_delete_and_session_image_selection(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    db = Database(tmp_path / "data")
    templates = TemplatesStore(db.templates_dir)
    ollama = _RecordingOllama()
    transcriber = _DummyTranscriber()
    session = SessionController(db=db, templates=templates, ollama=ollama, transcriber=transcriber, emit=events.append)
    api = MeetNotesAPI(
        project_root=tmp_path,
        db=db,
        templates=templates,
        ollama=ollama,
        transcriber=transcriber,
        session=session,
        emit=events.append,
    )
    try:
        meeting = db.create_meeting("History Meeting", status="completed")
        db.add_segment(meeting.id, kind=SegmentKind.SPEECH, start_s=12.0, end_s=18.5, speaker="You", text="Review chart")

        raw = _make_image_bytes(800, 450, color=(12, 34, 56))
        data_url = f"data:image/png;base64,{base64.b64encode(raw).decode('ascii')}"

        res = api.add_meeting_image(meeting.id, data_url, caption="Revenue chart", filename="rev.png")
        assert res["ok"] is True
        assert res["thumb_url"].startswith("data:image/jpeg;base64,")
        assert res["image"]["caption"] == "Revenue chart"
        assert res["image"]["start_s"] == 18.5
        assert res["segment"]["kind"] == SegmentKind.BOOKMARK.value
        assert res["segment"]["speaker"] == "Screenshot"
        assert res["segment"]["text"] == "Revenue chart"

        added_events = [e for e in events if e["type"] == "meeting_image_added"]
        seg_events = [e for e in events if e["type"] == "transcript_segment"]
        assert len(added_events) == 1
        assert added_events[0]["meeting_id"] == meeting.id
        assert added_events[0]["thumb_url"].startswith("data:image/jpeg;base64,")
        assert len(seg_events) == 1

        detail = api.get_meeting(meeting.id)
        assert detail["ok"] is True
        assert len(detail["images"]) == 1
        assert detail["images"][0]["thumb_url"].startswith("data:image/jpeg;base64,")

        full = api.get_meeting_image_data(res["image"]["id"])
        assert full["ok"] is True
        assert full["data_url"].startswith("data:image/png;base64,")

        cap = api.update_meeting_image_caption(res["image"]["id"], "Updated revenue chart")
        assert cap["ok"] is True
        assert cap["image"]["caption"] == "Updated revenue chart"

        exported = api.export_meeting_md(meeting.id, target="string")
        assert exported["ok"] is True
        assert "## Screenshots" in exported["markdown"]
        assert "Updated revenue chart" in exported["markdown"]

        bad = api.add_meeting_image(meeting.id, "data:text/plain;base64,aGVsbG8=")
        assert bad["ok"] is False

        oversized_b64 = "A" * ((20 * 1024 * 1024 * 4 // 3) + 2048)
        too_big = api.add_meeting_image(meeting.id, f"data:image/png;base64,{oversized_b64}")
        assert too_big["ok"] is False
        assert "20 MB" in too_big["error"]

        for idx in range(7):
            db.add_meeting_image(meeting.id, _make_image_bytes(64, 64, color=(idx * 30, 50, 100)), start_s=20.0 + idx)
        regen = api.regenerate_summary(meeting.id)
        assert regen["ok"] is True
        assert ollama.final_images[-1] is not None
        assert len(ollama.final_images[-1]) == 6

        deleted = api.delete_meeting_image(res["image"]["id"])
        assert deleted["ok"] is True
        assert db.get_meeting_image(res["image"]["id"]) is None

        # Active session: trigger_live_summary encodes latest 3 images and skips missing files
        live_meeting = db.create_meeting("Live Meeting", status="recording")
        session._active_meeting = live_meeting
        session._elapsed_base_s = 12.5
        for idx in range(4):
            img_rec = db.add_meeting_image(
                live_meeting.id,
                _make_image_bytes(64, 64, color=(idx * 40, 80, 120)),
                start_s=float(idx),
            )
            if idx == 1:
                Path(img_rec.disk_path).unlink()
        live_res = api.add_meeting_image(live_meeting.id, data_url, caption="Live slide")
        assert live_res["ok"] is True
        assert live_res["image"]["start_s"] == 12.5
        summary = session.trigger_live_summary(force=True)
        assert summary is not None
        assert ollama.live_images[-1] is not None
        assert len(ollama.live_images[-1]) == 3
    finally:
        session.shutdown()
        db.close()
