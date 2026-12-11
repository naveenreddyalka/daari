"""Anthropic /v1/messages non-string tool_use_id returns HTTP 400 (#2532)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from daari.router.router import AppContext
from daari.server.app import create_app


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_id", [123, {"nested": "id"}, ["list-id"], True])
async def test_anthropic_messages_non_string_tool_use_id_returns_400(settings, bad_id):
    settings.server.api_key = ""
    app = create_app(settings)
    app.state.ctx = AppContext.from_settings(settings)

    body = {
        "model": "daari",
        "max_tokens": 32,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": bad_id,
                        "content": "result text",
                    }
                ],
            }
        ],
    }

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/v1/messages", json=body)
    assert resp.status_code == 400, resp.text
    assert "tool_use_id" in resp.text
