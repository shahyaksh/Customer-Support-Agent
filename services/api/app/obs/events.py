"""Builders for AI SDK v7 UI-message-stream parts (schema verified against ai@7 uiMessageChunkSchema).

The same JSON parts travel over SSE (chat) and the /v1/voice/ws WebSocket (voice).
"""

from __future__ import annotations

from typing import Any


def start(message_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    return {"type": "start", "messageId": message_id, "messageMetadata": metadata}


def finish(metadata: dict[str, Any], reason: str = "stop") -> dict[str, Any]:
    return {"type": "finish", "finishReason": reason, "messageMetadata": metadata}


def text_start(part_id: str) -> dict[str, Any]:
    return {"type": "text-start", "id": part_id}


def text_delta(part_id: str, delta: str) -> dict[str, Any]:
    return {"type": "text-delta", "id": part_id, "delta": delta}


def text_end(part_id: str) -> dict[str, Any]:
    return {"type": "text-end", "id": part_id}


def tool_input(call_id: str, name: str, args: dict[str, Any], title: str) -> dict[str, Any]:
    return {"type": "tool-input-available", "toolCallId": call_id, "toolName": name, "input": args,
            "dynamic": True, "title": title}


def tool_progress(call_id: str, output: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool-output-available", "toolCallId": call_id, "output": output, "dynamic": True,
            "preliminary": True}


def tool_output(call_id: str, output: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool-output-available", "toolCallId": call_id, "output": output, "dynamic": True}


def tool_error(call_id: str, error_text: str) -> dict[str, Any]:
    return {"type": "tool-output-error", "toolCallId": call_id, "errorText": error_text, "dynamic": True}


def data(name: str, payload: Any, *, part_id: str | None = None, transient: bool = False) -> dict[str, Any]:
    part: dict[str, Any] = {"type": f"data-{name}", "data": payload}
    if part_id is not None:
        part["id"] = part_id
    if transient:
        part["transient"] = True
    return part


def error(text: str) -> dict[str, Any]:
    return {"type": "error", "errorText": text}
