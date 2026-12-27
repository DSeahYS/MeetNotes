from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from app.api import MeetNotesAPI
from app.db import Database
from app.models import ContextBundle, SegmentKind
from app.ollama_client import OllamaClient
from app.session import SessionController
from app.templates_store import TemplatesStore


def _make_png_bytes(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    img = Image.new("RGB", (64, 48), color=color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _DummyTranscriber:
    def transcribe(self, _samples: Any, **_kwargs: Any) -> str:
        return ""

    def unload(self) -> None:
        return None


class _RecordingLiveOllama:
    def __init__(self, chunks: list[str] | None = None, *, raise_error: Exception | None = None) -> None:
        self.chunks = chunks if chunks is not None else ["Live ", "answer."]
        self.raise_error = raise_error
        self.calls: list[dict[str, Any]] = []

    def ask_live(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        if self.raise_error is not None:
            raise self.raise_error
        on_chunk = kwargs.get("on_chunk")
        for delta in self.chunks:
            if on_chunk is not None:
                on_chunk(delta)
        return "".join(self.chunks).strip()

    def unload_model(self, _name: str | None = None) -> bool:
        return True


def test_ollama_ask_live_sends_context_latest_3_images_history_and_streams() -> None:
    seen_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        ndjson = "\n".join(
            [
                json.dumps({"message": {"content": "Ship "}, "done": False}),
                json.dumps({"message": {"content": "on Friday."}, "done": True}),
            ]
        )
        return httpx.Response(
            200,
            content=ndjson.encode("utf-8"),
            headers={"content-type": "application/x-ndjson"},
        )

    client = OllamaClient(
        base_url="http://127.0.0.1:11434",
        default_model="gemma4:12b",
        default_num_ctx=16384,
        transport=httpx.MockTransport(handler),
    )

    bundle = ContextBundle(
        text="## Folder Glossary (Alpha)\nProject Phoenix\nPrior launch date: May 1",
        sources=["glossary.txt", "doc:brief.md"],
        estimated_tokens=15,
        budget_tokens=4000,
    )
    history = [
        {"role": "user", "content": f"q{i}"} if i % 2 == 0 else {"role": "assistant", "content": f"a{i}"}
        for i in range(12)
    ]
    history.append({"role": "system", "content": "ignore me"})

    chunks: list[str] = []
    answer = client.ask_live(
        transcript_text="[00:05] You: Target launch is Friday.",
        scratchpad_md="- Verify QA sign-off",
        glossary_text="Project Phoenix",
        context_bundle=bundle,
        history=history,
        question="When are we launching?",
        images_b64=["img0", "", "img1", "img2", "img3"],
        on_chunk=chunks.append,
        num_ctx=8192,
    )

    assert chunks == ["Ship ", "on Friday."]
    assert answer == "Ship on Friday."
    assert len(seen_payloads) == 1
    payload = seen_payloads[0]
    assert payload["think"] is False
    assert payload["stream"] is True
    assert payload["options"]["num_ctx"] == 8192

    messages = payload["messages"]
    assert messages[0]["role"] == "system"
    assert "Project Phoenix" in messages[0]["content"]
    assert "brief.md" in messages[0]["content"] or "Prior launch date: May 1" in messages[0]["content"]
    assert "not been mentioned" in messages[0]["content"] or "plainly" in messages[0]["content"]

    # System + last 8 non-system history messages + final user message
    assert len(messages) == 1 + 8 + 1
    assert messages[1]["content"] == "q4"
    assert messages[-2]["content"] == "a11"
    assert all(m["role"] in ("user", "assistant") for m in messages[1:-1])

    user_msg = messages[-1]
    assert "[00:05] You: Target launch is Friday." in user_msg["content"]
    assert "- Verify QA sign-off" in user_msg["content"]
    assert "When are we launching?" in user_msg["content"]
    assert user_msg["images"] == ["img1", "img2", "img3"]


def test_ollama_ask_live_trims_huge_transcript_and_retries_without_images() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if any("images" in m for m in body["messages"]):
            return httpx.Response(400, json={"error": "model does not support vision"})
        ndjson = json.dumps({"message": {"content": "Fallback ok"}, "done": True})
        return httpx.Response(200, content=ndjson.encode("utf-8"), headers={"content-type": "application/x-ndjson"})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    huge_transcript = "\n".join(f"[{i:05d}] You: line {i} " + ("x" * 100) for i in range(400))
    answer = client.ask_live(
        transcript_text=huge_transcript,
        scratchpad_md="",
        question="Latest update?",
        images_b64=["badimg"],
    )

    assert answer == "Fallback ok"
    assert len(calls) == 2
    assert calls[0]["messages"][-1]["images"] == ["badimg"]
    assert "images" not in calls[1]["messages"][-1]
    final_user_text = calls[0]["messages"][-1]["content"]
    assert "earlier lines trimmed" in final_user_text
    assert "line 399" in final_user_text
    assert "line 0 " not in final_user_text


def test_api_ask_live_active_meeting_and_idle_pre_meeting(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    db = Database(tmp_path / "data")
    templates = TemplatesStore(db.templates_dir)
    ollama = _RecordingLiveOllama(chunks=["Point ", "one."])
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
        folder = db.create_folder("Acme", description="Client")
        db.update_folder(folder.id, name="Acme", description="Client", glossary_text="OrionDB")
        db.save_context_doc(folder.id, "brief.md", "# Brief\nTarget SLA is 99.9%.")
        prior = db.create_meeting("Prior Kickoff", folder_id=folder.id, status="completed")
        db.update_meeting(prior.id, summary_md="Agreed on pilot timeline.")

        # Blank question rejected cleanly without calling Ollama
        blank = api.ask_live("   ")
        assert blank["ok"] is False
        assert "empty" in blank["error"].lower()
        assert len(ollama.calls) == 0

        # Active meeting Q&A
        active = db.create_meeting("Live Architecture", folder_id=folder.id, status="recording")
        db.update_meeting(active.id, scratchpad_md="- Check OrionDB failover")
        db.add_segment(
            active.id,
            kind=SegmentKind.SPEECH,
            start_s=10.0,
            end_s=14.0,
            speaker="You",
            text="Failover test passed in staging.",
        )
        for idx in range(5):
            img_rec = db.add_meeting_image(active.id, _make_png_bytes((idx * 40, 80, 120)), start_s=float(idx))
            if idx == 2:
                Path(img_rec.disk_path).unlink()
        session._active_meeting = active

        res = api.ask_live(
            "Catch me up",
            history=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
        )
        assert res["ok"] is True
        assert res["answer"] == "Point one."
        assert res["message_id"]
        assert "live-transcript" in res["sources"]
        assert "scratchpad" in res["sources"]
        assert "screenshots:3" in res["sources"]
        assert "glossary.txt" in res["sources"]
        assert "doc:brief.md" in res["sources"]
        assert any("Prior Kickoff" in s for s in res["sources"])
        assert not any("Live Architecture" in s for s in res["sources"])

        call = ollama.calls[-1]
        assert "Failover test passed in staging." in call["transcript_text"]
        assert "- Check OrionDB failover" in call["scratchpad_md"]
        assert call["glossary_text"] == "OrionDB"
        assert len(call["images_b64"]) == 3
        assert len(call["history"]) == 2
        assert "Target SLA is 99.9%." in call["context_bundle"].text

        live_chunks = [e for e in events if e["type"] == "live_chat_chunk"]
        assert [c["delta"] for c in live_chunks] == ["Point ", "one.", ""]
        assert [c["done"] for c in live_chunks] == [False, False, True]
        assert all(c["message_id"] == res["message_id"] for c in live_chunks)
        assert db.list_chat_messages(folder.id) == []

        # IDLE pre-meeting Q&A using selected folder_id
        events.clear()
        session._active_meeting = None
        idle_res = api.ask_live("What is the target SLA?", folder_id=folder.id)
        assert idle_res["ok"] is True
        assert idle_res["answer"] == "Point one."
        assert "live-transcript" not in idle_res["sources"]
        assert "scratchpad" not in idle_res["sources"]
        assert not any(s.startswith("screenshots:") for s in idle_res["sources"])
        assert "doc:brief.md" in idle_res["sources"]
        idle_call = ollama.calls[-1]
        assert idle_call["transcript_text"] == ""
        assert idle_call["scratchpad_md"] == ""
        assert idle_call["images_b64"] is None
        assert "Target SLA is 99.9%." in idle_call["context_bundle"].text
        assert db.list_chat_messages(folder.id) == []

        idle_chunks = [e for e in events if e["type"] == "live_chat_chunk"]
        assert [c["delta"] for c in idle_chunks] == ["Point ", "one.", ""]
        assert idle_chunks[-1]["done"] is True

        # Ollama failure returns ok=False instead of raising
        ollama.raise_error = RuntimeError("connection refused")
        err_res = api.ask_live("Anything?", folder_id=folder.id)
        assert err_res["ok"] is False
        assert "connection refused" in err_res["error"]
    finally:
        session.shutdown()
        db.close()
