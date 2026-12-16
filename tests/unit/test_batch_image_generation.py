"""Batch image-generation schemas on create, status, and /results (#2564)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from daari.config.settings import FrontierProviderConfig
from daari.gateway.batches import STATUS_COMPLETED, BatchStore
from daari.gateway.files import FileStore
from daari.router.router import AppContext
from daari.server.app import create_app


_IMAGE_OK = {
    "created": 1_700_000_000,
    "data": [
        {"url": "https://cdn.example/generated-a.png", "revised_prompt": "lighthouse a"},
        {"b64_json": "aGVsbG8=", "revised_prompt": "lighthouse b"},
    ],
    "usage": {"prompt_tokens": 24, "completion_tokens": 2112, "total_tokens": 2136},
}


def _patch_upstream(monkeypatch, handler):
    from daari.gateway import images

    images._http = None
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    monkeypatch.setattr("daari.gateway.images.httpx.AsyncClient", Patched)


def _enable_frontier(settings):
    settings.frontier.enabled = True
    settings.frontier.providers = [
        FrontierProviderConfig(
            id="openai",
            base_url="https://api.openai.com/v1",
            model="dall-e-3",
            keys=["sk-test"],
        )
    ]


def _pin_stores(settings, tmp_path):
    settings.files.path = str(tmp_path / "files")
    settings.batches.path = str(tmp_path / "batches" / "jobs.sqlite3")
    settings.cache.l0.enabled = False
    settings.cache.l1.enabled = False


def test_create_keeps_image_generation_fields_on_wrapped_body():
    store = BatchStore()
    job = store.create(
        endpoint="/v1/images/generations",
        requests=[
            {
                "custom_id": "poster-1",
                "body": {
                    "prompt": "A watercolor poster of a lighthouse at dawn.",
                    "n": 2,
                    "size": "1024x1024",
                    "quality": "standard",
                    "response_format": "url",
                },
            }
        ],
    )
    assert job.endpoint == "/v1/images/generations"
    body = job.items[0].body
    assert body["prompt"] == "A watercolor poster of a lighthouse at dawn."
    assert body["n"] == 2
    assert body["size"] == "1024x1024"
    assert body["quality"] == "standard"
    assert body["response_format"] == "url"


def test_create_accepts_inline_image_generation_body():
    store = BatchStore()
    job = store.create(
        endpoint="/v1/images/generations",
        requests=[
            {
                "prompt": "a red cube on a table",
                "model": "dall-e-3",
                "n": 1,
                "custom_id": "cube-1",
            }
        ],
    )
    assert job.items[0].custom_id == "cube-1"
    assert job.items[0].body["prompt"] == "a red cube on a table"
    assert job.items[0].body["model"] == "dall-e-3"
    assert job.items[0].body["n"] == 1
    assert "messages" not in job.items[0].body


def test_shape_batch_image_generation_response_keeps_gateway_fields():
    from daari.gateway.batches import shape_batch_image_generation_response

    shaped = shape_batch_image_generation_response(_IMAGE_OK)
    assert shaped["created"] == 1_700_000_000
    assert isinstance(shaped["expires_at"], int)
    assert shaped["expires_at"] > shaped["created"]
    assert shaped["data"][0]["url"].endswith("generated-a.png")
    assert shaped["data"][0]["revised_prompt"] == "lighthouse a"
    assert shaped["data"][1]["b64_json"] == "aGVsbG8="
    assert shaped["usage"]["total_tokens"] == 2136


def test_public_results_forward_unknown_variants_and_keep_siblings():
    from daari.gateway.batches import public_batch_results

    rows = [
        {
            "id": "batch_req_chat",
            "custom_id": "chat-1",
            "response": {
                "status_code": 200,
                "request_id": None,
                "body": {"choices": [{"message": {"content": "ok"}}]},
            },
            "error": None,
        },
        "not-an-object",
        {
            "id": "batch_req_future",
            "custom_id": "future-1",
            "response": {
                "status_code": 200,
                "request_id": None,
                "body": {"type": "future_batch_kind", "opaque": True},
            },
            "error": None,
        },
        {
            "id": "batch_req_img",
            "custom_id": "img-1",
            "response": {
                "status_code": 200,
                "request_id": None,
                "body": {
                    "created": 1,
                    "expires_at": 2,
                    "data": [{"url": "https://cdn.example/x.png"}],
                },
            },
            "error": None,
        },
    ]
    public = public_batch_results(rows)
    assert [row["custom_id"] for row in public] == ["chat-1", "future-1", "img-1"]
    assert public[1]["response"]["body"]["type"] == "future_batch_kind"
    assert public[2]["response"]["body"]["data"][0]["url"].endswith("x.png")


@pytest.mark.asyncio
async def test_image_batch_create_complete_and_results(settings, tmp_path, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_IMAGE_OK)

    _patch_upstream(monkeypatch, handler)
    _pin_stores(settings, tmp_path)
    _enable_frontier(settings)
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    payload = {
        "endpoint": "/v1/images/generations",
        "model": "dall-e-3",
        "requests": [
            {
                "custom_id": "poster-1",
                "body": {
                    "prompt": "A watercolor poster of a lighthouse at dawn.",
                    "n": 2,
                    "size": "1024x1024",
                },
            }
        ],
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/v1/batches", json=payload)
        assert created.status_code == 200, created.text
        batch_id = created.json()["id"]
        assert created.json()["endpoint"] == "/v1/images/generations"

        final = None
        for _ in range(80):
            retrieved = await client.get(f"/v1/batches/{batch_id}")
            assert retrieved.status_code == 200, retrieved.text
            final = retrieved.json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)

        assert final is not None
        assert final["status"] == STATUS_COMPLETED, final
        assert final["request_counts"]["completed"] == 1
        results_on_job = final.get("results") or []
        assert results_on_job, final
        body = results_on_job[0]["response"]["body"]
        assert body["data"][0]["url"].endswith("generated-a.png")
        assert body["data"][0]["revised_prompt"] == "lighthouse a"
        assert body["data"][1]["b64_json"] == "aGVsbG8="
        assert "created" in body
        assert "expires_at" in body

        results = await client.get(f"/v1/batches/{batch_id}/results")
        assert results.status_code == 200, results.text
        line = json.loads(results.content.decode().splitlines()[0])
        result_body = line["response"]["body"]
        assert result_body["data"][0]["url"].endswith("generated-a.png")
        assert result_body["data"][1]["b64_json"] == "aGVsbG8="
        assert line["custom_id"] == "poster-1"

    assert seen, "image batch drain must call the images upstream"
    upstream = json.loads(seen[0].content.decode())
    assert upstream["prompt"] == "A watercolor poster of a lighthouse at dawn."
    assert upstream["n"] == 2
    assert upstream["size"] == "1024x1024"
    assert upstream["model"] == "dall-e-3"


@pytest.mark.asyncio
async def test_get_batch_and_results_survive_unknown_result_variant(settings, tmp_path):
    _pin_stores(settings, tmp_path)
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files, path=settings.batches.path)
    job = batches.create(
        requests=[{"model": "m", "messages": [{"role": "user", "content": "hi"}]}],
    )

    async def execute_one(body: dict) -> dict:
        return {"choices": [{"message": {"content": "ok"}}]}

    await batches.run_job(job.id, execute_one)
    loaded = batches.get(job.id)
    assert loaded is not None
    loaded.results.append(
        {
            "id": "batch_req_future",
            "custom_id": "future-1",
            "response": {
                "status_code": 200,
                "request_id": None,
                "body": {"type": "future_batch_kind", "opaque": True},
            },
            "error": None,
        }
    )
    loaded.results.append("corrupt-row")  # type: ignore[arg-type]
    batches._persist(loaded)
    rewritten = files.write_jsonl(
        lines=[row for row in loaded.results if isinstance(row, dict)],
        filename=f"{loaded.id}_output.jsonl",
        purpose="batch_output",
    )
    loaded.output_file_id = rewritten.id
    batches._persist(loaded)

    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    app.state.ctx.file_store = files
    app.state.ctx.batch_store = batches
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        status = await client.get(f"/v1/batches/{job.id}")
        assert status.status_code == 200, status.text
        customs = [row["custom_id"] for row in status.json()["results"]]
        assert "future-1" in customs
        assert any(
            row.get("response", {}).get("body", {}).get("choices") for row in status.json()["results"]
        )
        results = await client.get(f"/v1/batches/{job.id}/results")
    assert results.status_code == 200, results.text
    lines = [json.loads(line) for line in results.content.decode().splitlines() if line.strip()]
    assert any(row.get("custom_id") == "future-1" for row in lines)
    assert any(row.get("response", {}).get("body", {}).get("choices") for row in lines)


def test_docs_list_images_generations_batch_endpoint():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    batches = (root / "docs/developer/guides/features/batches.md").read_text(encoding="utf-8")
    compare = (root / "docs/developer/resources/compare-openrouter.md").read_text(encoding="utf-8")
    assert "/v1/images/generations" in batches
    assert "BatchImageGenerationResponse" in batches
    assert "BatchImageGenerationResponse" in compare
