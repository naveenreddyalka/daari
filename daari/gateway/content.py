from __future__ import annotations

from collections.abc import Callable
from typing import Any

from daari.gateway.internal import ContentAudio, ContentImage, Message

_TEXT_BLOCK_TYPES = frozenset({"text", "input_text", "output_text"})
_MEDIA_BLOCK_TYPES = frozenset({"image", "image_url", "document"})
_THINKING_BLOCK_TYPES = frozenset({"thinking", "redacted_thinking"})
_AUDIO_FORMATS = frozenset({"wav", "mp3"})


def content_to_text(content: str | list[dict[str, Any]] | dict[str, Any] | None) -> str | None:
    """Normalize OpenAI/Anthropic/Cursor message content to plain text."""
    if content is None:
        return None
    if isinstance(content, str):
        stripped = content.strip()
        return stripped or None
    if isinstance(content, dict):
        return content_to_text([content])
    text_parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        # Thinking stays off local prompts; L6 replay uses extract_thinking_blocks.
        if block_type in _THINKING_BLOCK_TYPES:
            continue
        if block_type in _TEXT_BLOCK_TYPES and isinstance(block.get("text"), str):
            text_parts.append(block["text"])
            continue
        # Cursor sometimes nests text under content/value keys.
        for key in ("text", "content", "value"):
            value = block.get(key)
            if isinstance(value, str) and value.strip():
                text_parts.append(value.strip())
                break
    joined = "\n".join(part for part in text_parts if part)
    return joined or None


def extract_anthropic_replay_blocks(
    content: str | list[dict[str, Any]] | dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Keep thinking and text in written order when thinking follows text (#2749).

    Simple prefix turns (`thinking` then `text` / `tool_use`) stay empty so L6
    replay keeps the historical thinking-ahead-of-joined-text shape.
    """
    if content is None or isinstance(content, str):
        return []
    blocks = [content] if isinstance(content, dict) else content
    ordered: list[dict[str, Any]] = []
    seen_text = False
    interleaved = False
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "thinking":
            thinking = block.get("thinking")
            signature = block.get("signature")
            has_text = isinstance(thinking, str) and bool(thinking.strip())
            has_sig = isinstance(signature, str) and bool(signature.strip())
            if not (has_text or has_sig):
                continue
            if seen_text:
                interleaved = True
            ordered.append(dict(block))
            continue
        if block_type == "redacted_thinking":
            data = block.get("data")
            if not (isinstance(data, str) and data.strip()):
                continue
            if seen_text:
                interleaved = True
            ordered.append(dict(block))
            continue
        if block_type in _TEXT_BLOCK_TYPES and isinstance(block.get("text"), str):
            text = block["text"]
            if text:
                seen_text = True
                ordered.append({"type": "text", "text": text})
    return ordered if interleaved else []


def signed_anthropic_content_blocks(content: Any) -> list[dict[str, Any]] | None:
    """Provider Messages blocks to echo on L6 egress when thinking is present."""
    if not isinstance(content, list):
        return None
    kept: list[dict[str, Any]] = []
    saw_thinking = False
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type in _THINKING_BLOCK_TYPES:
            saw_thinking = True
            kept.append(dict(block))
        elif block_type == "text":
            kept.append({"type": "text", "text": block.get("text") or ""})
        elif block_type == "tool_use":
            kept.append(dict(block))
        elif block_type == "compaction":
            saw_thinking = True
            kept.append(dict(block))
    return kept if saw_thinking else None


def has_compaction_block(content: Any) -> bool:
    return isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "compaction" for block in content
    )


def extract_thinking_blocks(
    content: str | list[dict[str, Any]] | dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Keep non-empty Anthropic thinking / redacted_thinking blocks (Kong parity).

    A thinking block is kept when it has non-empty `thinking` text or a
    `signature` (omitted-display blocks ship empty thinking + signature).
    redacted_thinking is kept when `data` is non-empty. Fully empty blocks
    are dropped.
    """
    if content is None or isinstance(content, str):
        return []
    blocks = [content] if isinstance(content, dict) else content
    kept: list[dict[str, Any]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "thinking":
            thinking = block.get("thinking")
            signature = block.get("signature")
            has_text = isinstance(thinking, str) and bool(thinking.strip())
            has_sig = isinstance(signature, str) and bool(signature.strip())
            if has_text or has_sig:
                kept.append(dict(block))
        elif block_type == "redacted_thinking":
            data = block.get("data")
            if isinstance(data, str) and data.strip():
                kept.append(dict(block))
    return kept


def count_media_blocks(content: str | list[dict[str, Any]] | dict[str, Any] | None) -> int:
    """Count image and document blocks that text extraction skips (#1769)."""
    if content is None or isinstance(content, str):
        return 0
    blocks = [content] if isinstance(content, dict) else content
    count = 0
    for block in blocks:
        if isinstance(block, dict) and block.get("type") in _MEDIA_BLOCK_TYPES:
            count += 1
    return count


def extract_images(content: str | list[dict[str, Any]] | dict[str, Any] | None) -> list[ContentImage]:
    """Pull image blocks out of an OpenAI/Anthropic/Ollama content value.

    `content_to_text` is deliberately text-only — callers that need the pictures
    have to ask for them, or they vanish the way they did before #164.
    """
    if content is None or isinstance(content, str):
        return []
    blocks = [content] if isinstance(content, dict) else content
    images: list[ContentImage] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type in {"image_url", "input_image"}:
            image_url = block.get("image_url") or block.get("url")
            url = image_url.get("url") if isinstance(image_url, dict) else image_url
            if isinstance(url, str) and url:
                images.append(_image_from_url(url))
        elif block_type == "image":
            source = block.get("source") or {}
            if not isinstance(source, dict):
                continue
            if source.get("type") == "base64" and isinstance(source.get("data"), str):
                images.append(
                    ContentImage(
                        media_type=str(source.get("media_type") or "image/png"),
                        data=source["data"],
                    )
                )
            elif isinstance(source.get("url"), str):
                images.append(_image_from_url(source["url"]))
    return images


def extract_audio(content: str | list[dict[str, Any]] | dict[str, Any] | None) -> list[ContentAudio]:
    """Pull OpenAI ``input_audio`` blocks out of a message content value (#981).

    Shape: ``{"type": "input_audio", "input_audio": {"data": "<b64>", "format": "wav"}}``.
    """
    if content is None or isinstance(content, str):
        return []
    blocks = [content] if isinstance(content, dict) else content
    audio: list[ContentAudio] = []
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "input_audio":
            continue
        payload = block.get("input_audio")
        if not isinstance(payload, dict):
            continue
        data = payload.get("data")
        if not isinstance(data, str) or not data.strip():
            continue
        fmt = str(payload.get("format") or "wav").strip().lower() or "wav"
        if fmt not in _AUDIO_FORMATS:
            fmt = "wav"
        audio.append(ContentAudio(data=data, format=fmt))
    return audio


def _image_from_url(url: str) -> ContentImage:
    if url.startswith("data:") and "," in url:
        header, data = url.split(",", 1)
        media = "image/png"
        rest = header[5:] if header.startswith("data:") else header
        if ";" in rest:
            media = rest.split(";", 1)[0] or media
        return ContentImage(media_type=media, data=data, url=url)
    return ContentImage(url=url)


def _tool_call_names(tool_calls: list[Any]) -> list[str]:
    names: list[str] = []
    for tool_call in tool_calls:
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function")
        if isinstance(function, dict) and function.get("name"):
            names.append(str(function["name"]))
    return names


def sanitize_messages_for_ollama(messages: list[Message]) -> list[Message]:
    """Drop tool protocol fields so local Ollama chat gets plain text history."""
    sanitized: list[Message] = []
    for message in messages:
        if message.role == "tool":
            if message.content:
                sanitized.append(Message(role="user", content=f"[Tool result]\n{message.content}"))
            continue
        if message.tool_calls:
            text = (message.content or "").strip()
            if not text:
                names = _tool_call_names(message.tool_calls)
                text = f"(called tools: {', '.join(names)})" if names else "(called tools)"
            sanitized.append(
                Message(
                    role=message.role,
                    content=text,
                    images=list(message.images),
                    audio=list(message.audio),
                )
            )
            continue
        # Drop GPT-6.2 Responses prefix markers; local models cannot honor them (#2455).
        if message.responses_passthrough_item and not (
            (message.content or "").strip() or message.tool_calls or message.images or message.audio
        ):
            continue
        # Strip thinking_blocks: local models must not see signed Anthropic chain.
        # Keep audio for L6 replay; local executors ignore the field (#981).
        # Streamed turns may escalate to L6 with this copy; keep in-message
        # system extras, which local executors never emit (#2789).
        sanitized.append(
            Message(
                role=message.role,
                content=message.content,
                images=list(message.images),
                audio=list(message.audio),
                anthropic_system_extras=message.anthropic_system_extras,
            )
        )
    return sanitized


def _rewrite_text_blocks(blocks: list[Any], rewrite: Callable[[str], str]) -> list[Any]:
    out: list[Any] = []
    for block in blocks:
        if (
            isinstance(block, dict)
            and block.get("type") in _TEXT_BLOCK_TYPES
            and isinstance(block.get("text"), str)
            and block["text"]
        ):
            text = rewrite(block["text"])
            if text != block["text"]:
                block = {**block, "text": text}
        out.append(block)
    return out


def rewrite_message_text(
    message: Message,
    rewrite: Callable[[str], str],
    *,
    rewrite_replay: Callable[[str], str] | None = None,
) -> Message:
    """Apply ``rewrite`` to ``content`` and the Anthropic replay copies of it (#2807).

    Returns ``message`` itself when nothing changed; never mutates the input.
    """
    replay = rewrite_replay or rewrite
    update: dict[str, Any] = {}
    if message.content:
        content = rewrite(message.content)
        if content != message.content:
            update["content"] = content
    if message.anthropic_replay_blocks:
        blocks = _rewrite_text_blocks(message.anthropic_replay_blocks, replay)
        if blocks != message.anthropic_replay_blocks:
            update["anthropic_replay_blocks"] = blocks
    result = message.anthropic_tool_result
    if isinstance(result, dict):
        raw = result.get("content")
        new: Any = raw
        if isinstance(raw, str) and raw:
            new = replay(raw)
        elif isinstance(raw, list):
            new = _rewrite_text_blocks(raw, replay)
        if new != raw:
            update["anthropic_tool_result"] = {**result, "content": new}
    return message.model_copy(update=update) if update else message
