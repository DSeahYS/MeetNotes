from __future__ import annotations

import json

import httpx

from app.models import ChatMessage, ContextBundle, Meeting
from app.ollama_client import OllamaClient


def test_live_summary_and_final_minutes_pass_think_false_and_parse_fenced_json() -> None:
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if "live rolling summary" in body["messages"][0]["content"]:
            content = '```json\n{"bullets": ["Point A"], "action_items": ["Task 1"], "open_questions": ["Q1"]}\n```'
        else:
            content = json.dumps(
                {
                    "summary_md": "Final recap.",
                    "decisions": ["Go with Option B"],
                    "action_items": ["You: send deck"],
                    "open_questions": ["Budget cap?"],
                }
            )
        return httpx.Response(200, json={"message": {"content": content}})

    client = OllamaClient(
        base_url="http://127.0.0.1:11434",
        default_model="gemma4:12b",
        default_num_ctx=16384,
        transport=httpx.MockTransport(handler),
    )

    bundle = ContextBundle(text="glossary", sources=["glossary.txt"], estimated_tokens=2, budget_tokens=1000)
    live = client.generate_live_summary("m1", "[00:01] You: hello", scratchpad_md="- key", context_bundle=bundle)
    assert live.bullets == ["Point A"]
    assert live.action_items == ["Task 1"]
    assert seen_payloads[0]["think"] is False
    assert seen_payloads[0]["options"]["num_ctx"] == 16384

    minutes = client.generate_final_minutes(
        transcript_text="[00:01] You: let's ship",
        scratchpad_md="- confirm ship date",
        template_prompt="# Standup",
        context_bundle=bundle,
        title="Release Sync",
    )
    assert minutes["summary_md"] == "Final recap."
    assert minutes["decisions"] == ["Go with Option B"]
    assert seen_payloads[1]["think"] is False
    assert "confirm ship date" in seen_payloads[1]["messages"][1]["content"]


def test_retries_without_think_on_http_400_and_markdown_fallback() -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if "think" in body:
            return httpx.Response(400, json={"error": "unknown field: think"})
        return httpx.Response(200, json={"message": {"content": "Plain markdown minutes fallback."}})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    minutes = client.generate_final_minutes("hi", "", "# General")
    assert len(calls) == 2
    assert "think" in calls[0]
    assert "think" not in calls[1]
    assert minutes["summary_md"] == "Plain markdown minutes fallback."
    assert minutes["decisions"] == []


def test_follow_up_email_and_streaming_ask_folder() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["think"] is False
        if body.get("stream"):
            ndjson = "\n".join(
                [
                    json.dumps({"message": {"content": "Answer "}, "done": False}),
                    json.dumps({"message": {"content": "complete."}, "done": True}),
                ]
            )
            return httpx.Response(200, content=ndjson.encode("utf-8"), headers={"content-type": "application/x-ndjson"})
        return httpx.Response(200, json={"message": {"content": "Subject: Follow-up\n\nThanks everyone."}})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    meeting = Meeting(
        id="m1",
        title="Client Sync",
        started_at="2026-04-01T10:00:00Z",
        summary_md="Reviewed deliverables.",
        decisions=["Approve scope"],
    )
    email = client.draft_follow_up_email(meeting)
    assert email.startswith("Subject: Follow-up")

    chunks: list[str] = []
    answer = client.ask_folder(
        "Acme",
        "SDK",
        ContextBundle(text="doc body", sources=["doc:brief.md"], estimated_tokens=2, budget_tokens=1000),
        [ChatMessage(id="c1", folder_id="f1", role="user", content="prior", created_at="2026-04-01T09:00:00Z")],
        "What is the scope?",
        on_chunk=chunks.append,
    )
    assert chunks == ["Answer ", "complete."]
    assert answer == "Answer complete."
