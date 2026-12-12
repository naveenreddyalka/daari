"""Batch ChatAnnotation citation variants survive create → results (#2542)."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from daari.gateway.batches import STATUS_COMPLETED, BatchStore
from daari.gateway.files import FileStore
from daari.gateway.internal import DaariMeta, InternalResponse
from daari.gateway.openai import (
    ChatCompletionRequest,
    ChatMessage,
    build_chat_completion_payload,
    normalize_chat_annotations,
)
from daari.router.router import AppContext
from daari.server.app import create_app


FILE_ANNOTATION = {
    "type": "file",
    "file": {
        "hash": "abc123",
        "name": "report.pdf",
        "content": [{"type": "text", "text": "Quarterly revenue grew 12%."}],
    },
}
URL_CITATION = {
    "type": "url_citation",
    "url_citation": {
        "url": "https://openrouter.ai/docs",
        "title": "OpenRouter docs",
        "start_index": 0,
        "end_index": 42,
    },
}
WEB_SEARCH_CITATION = {
    "type": "web_search_citation",
    "web_search_citation": {
        "url": "https://openrouter.ai/docs",
        "title": "OpenRouter docs",
        "cited_text": "OpenRouter provides a unified API.",
    },
}
UNKNOWN_ANNOTATION = {
    "type": "future_citation_kind",
    "future_citation_kind": {"id": "opaque-1", "note": "forward-compat"},
}


def test_normalize_preserves_named_and_unknown_variants():
    got = normalize_chat_annotations(
        [FILE_ANNOTATION, URL_CITATION, WEB_SEARCH_CITATION, UNKNOWN_ANNOTATION]
    )
    assert got == [
        FILE_ANNOTATION,
        URL_CITATION,
        WEB_SEARCH_CITATION,
        UNKNOWN_ANNOTATION,
    ]
    assert normalize_chat_annotations(None) == []
    assert normalize_chat_annotations([]) == []


def test_chat_message_keeps_annotations_on_request_validate():
    body = ChatCompletionRequest.model_validate(
        {
            "model": "m",
            "messages": [
                {"role": "user", "content": "cite this"},
                {
                    "role": "assistant",
                    "content": "see docs",
                    "annotations": [URL_CITATION, UNKNOWN_ANNOTATION],
                },
            ],
        }
    )
    assert body.messages[1].annotations == [URL_CITATION, UNKNOWN_ANNOTATION]


def test_build_chat_completion_payload_emits_empty_list_not_null():
    payload = build_chat_completion_payload(
        InternalResponse(
            content="local answer",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        ),
        prompt_chars=10,
        include_daari_meta=False,
    )
    message = payload["choices"][0]["message"]
    assert "annotations" in message
    assert message["annotations"] == []
    assert message["annotations"] is not None


def test_build_chat_completion_payload_round_trips_variants():
    annotations = [FILE_ANNOTATION, URL_CITATION, WEB_SEARCH_CITATION, UNKNOWN_ANNOTATION]
    payload = build_chat_completion_payload(
        InternalResponse(
            content="cited answer",
            model="openai/gpt-4o",
            daari_meta=DaariMeta(tier="L6", executor="frontier", provider_id="openrouter"),
            annotations=annotations,
        ),
        prompt_chars=10,
        include_daari_meta=False,
    )
    assert payload["choices"][0]["message"]["annotations"] == annotations


@pytest.mark.asyncio
async def test_batch_results_jsonl_preserves_annotation_variants(settings, tmp_path):
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    annotated_history = {
        "model": "m",
        "messages": [
            {"role": "user", "content": "summarize with citations"},
            {
                "role": "assistant",
                "content": "prior turn",
                "annotations": [FILE_ANNOTATION],
            },
        ],
    }
    job = batches.create(
        requests=[
            {
                "custom_id": "ann-1",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": annotated_history,
            }
        ],
    )
    # Request-side annotations must survive create persistence.
    loaded = batches.get(job.id)
    assert loaded is not None
    assert loaded.items[0].body["messages"][1]["annotations"] == [FILE_ANNOTATION]

    async def execute_one(body: dict) -> dict:
        assert body["messages"][1]["annotations"] == [FILE_ANNOTATION]
        return {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "with cites",
                        "annotations": [
                            URL_CITATION,
                            WEB_SEARCH_CITATION,
                            UNKNOWN_ANNOTATION,
                        ],
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    await batches.run_job(job.id, execute_one)
    refreshed = batches.get(job.id)
    assert refreshed is not None
    assert refreshed.status == STATUS_COMPLETED
    assert refreshed.output_file_id
    expected = files.read_bytes(refreshed.output_file_id)
    line = json.loads(expected.decode().splitlines()[0])
    out_ann = line["response"]["body"]["choices"][0]["message"]["annotations"]
    assert out_ann == [URL_CITATION, WEB_SEARCH_CITATION, UNKNOWN_ANNOTATION]

    settings.files.path = str(tmp_path / "files")
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.ctx.file_store = files
    app.state.ctx.batch_store = batches
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        status = await client.get(f"/v1/batches/{job.id}")
        assert status.status_code == 200
        assert status.json()["status"] == STATUS_COMPLETED
        results = await client.get(f"/v1/batches/{job.id}/results")
    assert results.status_code == 200, results.text
    result_line = json.loads(results.content.decode().splitlines()[0])
    assert result_line["response"]["body"]["choices"][0]["message"]["annotations"] == [
        URL_CITATION,
        WEB_SEARCH_CITATION,
        UNKNOWN_ANNOTATION,
    ]


@pytest.mark.asyncio
async def test_batch_local_leg_emits_empty_annotations_list(settings, tmp_path, monkeypatch):
    from daari.gateway.openai import _execute_batch_chat_body

    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    async def local_execute(request):
        return InternalResponse(
            content="plain local",
            model="llama3.2:3b",
            daari_meta=DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        )

    monkeypatch.setattr(app.state.ctx.router, "route", local_execute)
    body = await _execute_batch_chat_body(
        app.state.ctx,
        {"model": "llama3.2:3b", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert body["choices"][0]["message"]["annotations"] == []


def test_chat_message_model_accepts_annotations_field():
    msg = ChatMessage.model_validate(
        {"role": "assistant", "content": "x", "annotations": [URL_CITATION]}
    )
    assert msg.annotations == [URL_CITATION]


def test_docs_note_supported_annotation_types():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    batches = (root / "docs/developer/guides/features/batches.md").read_text(encoding="utf-8")
    compare = (root / "docs/developer/resources/compare-openrouter.md").read_text(
        encoding="utf-8"
    )
    assert "url_citation" in batches and "web_search_citation" in batches
    assert "ChatAnnotation" in compare
    assert "annotations: []" in batches or "`annotations: []`" in batches
