"""GET /v1/batches/{id}/results — OpenRouter-shaped JSONL convenience (#2471)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.auth.virtual_keys import VirtualKeyStore
from daari.gateway.batches import (
    STATUS_COMPLETED,
    STATUS_IN_PROGRESS,
    BatchGovernance,
    BatchStore,
)
from daari.gateway.files import FileStore
from daari.router.router import AppContext
from daari.server.app import create_app


def _app(settings, *, files: FileStore | None = None, batches: BatchStore | None = None):
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)
    if files is not None:
        app.state.ctx.file_store = files
        if app.state.ctx.batch_store is not None:
            app.state.ctx.batch_store.file_store = files
    if batches is not None:
        app.state.ctx.batch_store = batches
    return app


@pytest.mark.asyncio
async def test_batch_results_returns_jsonl_when_complete(settings, tmp_path):
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    job = batches.create(
        requests=[{"model": "m", "messages": [{"role": "user", "content": "hi"}]}],
    )

    async def execute_one(body: dict) -> dict:
        return {"ok": True, "echo": body["messages"][0]["content"]}

    await batches.run_job(job.id, execute_one)
    refreshed = batches.get(job.id)
    assert refreshed is not None
    assert refreshed.status == STATUS_COMPLETED
    assert refreshed.output_file_id
    expected = files.read_bytes(refreshed.output_file_id)

    settings.files.path = str(tmp_path / "files")
    app = _app(settings, files=files, batches=batches)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/v1/batches/{job.id}/results")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/jsonl") or response.headers[
        "content-type"
    ].startswith("application/x-ndjson")
    assert response.content == expected


@pytest.mark.asyncio
async def test_batch_results_incomplete_is_404(settings, tmp_path):
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    job = batches.create(
        requests=[{"model": "m", "messages": [{"role": "user", "content": "pending"}]}],
    )
    loaded = batches.get(job.id)
    assert loaded is not None
    loaded.status = STATUS_IN_PROGRESS
    loaded.output_file_id = None
    batches._persist(loaded)

    settings.files.path = str(tmp_path / "files")
    app = _app(settings, files=files, batches=batches)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/v1/batches/{job.id}/results")
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert (
        "not ready" in detail.lower()
        or "incomplete" in detail.lower()
        or "output" in detail.lower()
    )


@pytest.mark.asyncio
async def test_batch_results_missing_file_is_503(settings, tmp_path):
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    job = batches.create(
        requests=[{"model": "m", "messages": [{"role": "user", "content": "gone"}]}],
    )

    async def execute_one(body: dict) -> dict:
        return {"ok": True}

    await batches.run_job(job.id, execute_one)
    refreshed = batches.get(job.id)
    assert refreshed is not None and refreshed.output_file_id
    files.delete(refreshed.output_file_id)

    settings.files.path = str(tmp_path / "files")
    app = _app(settings, files=files, batches=batches)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/v1/batches/{job.id}/results")
    assert response.status_code == 503
    assert "gone" in response.json()["detail"].lower() or "not available" in response.json()[
        "detail"
    ].lower() or "missing" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_batch_results_tenancy_deny(settings, tmp_path):
    settings.server.api_key = "master"
    settings.server.virtual_keys.path = str(tmp_path / "vk.sqlite3")
    settings.files.path = str(tmp_path / "files")
    vk = VirtualKeyStore(settings.virtual_keys_path)
    alice = vk.create("alice", client_id="alice")
    bob = vk.create("bob", client_id="bob")
    files = FileStore(tmp_path / "files")
    batches = BatchStore(file_store=files)
    job = batches.create(
        requests=[{"model": "m", "messages": [{"role": "user", "content": "secret"}]}],
        governance=BatchGovernance(key_id=bob.key.key_id, kind="virtual"),
    )

    async def execute_one(body: dict) -> dict:
        return {"ok": True}

    await batches.run_job(job.id, execute_one)

    app = _app(settings, files=files, batches=batches)
    app.state.virtual_key_store = vk
    app.state.ctx.virtual_key_store = vk
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.get(
            f"/v1/batches/{job.id}/results",
            headers={"Authorization": f"Bearer {alice.plaintext}"},
        )
        allowed = await client.get(
            f"/v1/batches/{job.id}/results",
            headers={"Authorization": f"Bearer {bob.plaintext}"},
        )
    assert denied.status_code == 404
    assert allowed.status_code == 200
    assert allowed.content
