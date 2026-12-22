from __future__ import annotations

import json
import mimetypes
import os
import re
from typing import TYPE_CHECKING, Any

import astrbot.api.message_components as Comp

if TYPE_CHECKING:
    from .config import MaidModeConfig
    from .session_store import MaidAgentSession

MAX_TRACE_NODES = 80
MAX_NODE_TEXT = 3000
EXTERNAL_RESULT_MARKER = "虚拟工作间收到外部工具输出"
MISTRESS_STEER_MARKER = "【大小姐补充回复】"
_INTERNAL_MISTRESS_LABEL_RE = re.compile(r"【(?:对方原话|大小姐完整回复|大小姐显式请求)】\s*")

_SENSITIVE_KEY_RE = re.compile(
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|password|passwd|secret|cookie)",
    re.IGNORECASE,
)
_SENSITIVE_TEXT_RE = re.compile(
    r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|password|passwd|secret|cookie)\b\s*[:=]\s*)([^\s,;]+)"
)
_BEARER_RE = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]+")


def _redact_value(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE_KEY_RE.search(key):
        return "***"
    if isinstance(value, dict):
        return {str(k): _redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_text(text: str) -> str:
    redacted = _BEARER_RE.sub(r"\1***", str(text or ""))
    return _SENSITIVE_TEXT_RE.sub(r"\1***", redacted)


def _truncate(text: str) -> str:
    text = redact_text(text).strip()
    if len(text) <= MAX_NODE_TEXT:
        return text
    return f"{text[:MAX_NODE_TEXT]}\n…（内容过长，已截断）"


def _json_arguments(raw: Any) -> tuple[Any, str]:
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None, _truncate(raw)
    else:
        parsed = raw
    redacted = _redact_value(parsed)
    return parsed, _truncate(json.dumps(redacted, ensure_ascii=False, indent=2))


def _content_parts(content: Any) -> tuple[list[str], list[str]]:
    text_parts: list[str] = []
    think_parts: list[str] = []
    if isinstance(content, str):
        text_parts.append(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                text_parts.append(part)
                continue
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").casefold()
            if part_type in {"text", "input_text", "output_text"}:
                value = part.get("text") or part.get("content")
                if value:
                    text_parts.append(str(value))
            elif part_type in {"think", "reasoning"}:
                value = part.get("think") or part.get("text") or part.get("content")
                if value:
                    think_parts.append(str(value))
    return text_parts, think_parts


def _external_result_text(text: str) -> str:
    message_marker = "【消息文本】"
    attachments_marker = "【附件】"
    if message_marker not in text:
        return text.replace(f"【{EXTERNAL_RESULT_MARKER}】", "", 1).strip()
    result = text.split(message_marker, 1)[1]
    if attachments_marker in result:
        result = result.split(attachments_marker, 1)[0]
    return result.strip()


def _mistress_display_text(text: str) -> str:
    if MISTRESS_STEER_MARKER in text:
        _, separator, content = text.partition("\n\n")
        return content.strip() if separator else text.replace(MISTRESS_STEER_MARKER, "", 1).strip()
    return _INTERNAL_MISTRESS_LABEL_RE.sub("", text).strip()


def _attachment_components(attachments: list[str]) -> list[Comp.BaseMessageComponent]:
    components: list[Comp.BaseMessageComponent] = []
    for item in dict.fromkeys(str(value).strip() for value in attachments if str(value).strip()):
        guessed_type = mimetypes.guess_type(item)[0] or ""
        lower = item.casefold()
        if lower.startswith(("http://", "https://")) and guessed_type.startswith("image/"):
            components.append(Comp.Image.fromURL(item))
        elif lower.startswith(("http://", "https://")):
            components.append(Comp.File(name=os.path.basename(item) or "attachment", url=item))
        elif os.path.exists(item) and guessed_type.startswith("image/"):
            components.append(Comp.Image.fromFileSystem(item))
        elif os.path.exists(item) and guessed_type.startswith("audio/"):
            components.append(Comp.Record.fromFileSystem(item))
        elif os.path.exists(item):
            components.append(Comp.File(name=os.path.basename(item), file=item))
        else:
            components.append(Comp.Plain(f"[Attachment: {redact_text(item)}]"))
    return components


def _node(
    name: str, uin: str, text: str = "", attachments: list[str] | None = None
) -> Comp.Node | None:
    content: list[Comp.BaseMessageComponent] = []
    visible_text = _truncate(text)
    if visible_text:
        content.append(Comp.Plain(visible_text))
    if attachments:
        content.extend(_attachment_components(attachments))
    if not content:
        return None
    return Comp.Node(name=name, uin=uin, content=content)


def _limit_nodes(nodes: list[Comp.Node], bot_uin: str) -> list[Comp.Node]:
    if len(nodes) <= MAX_TRACE_NODES:
        return nodes
    first_count = (MAX_TRACE_NODES - 1) // 2
    last_count = MAX_TRACE_NODES - first_count - 1
    omitted = len(nodes) - first_count - last_count
    marker = Comp.Node(
        name="工作记录",
        uin=bot_uin,
        content=[Comp.Plain(f"…中间 {omitted} 条记录因长度限制已省略…")],
    )
    return [*nodes[:first_count], marker, *nodes[-last_count:]]


def serialize_maid_trace_entries(
    session: MaidAgentSession,
    config: MaidModeConfig,
    *,
    maid_display_name: str = "",
) -> list[dict[str, Any]]:
    """把女仆会话转换为 WebUI 可视化工作记录条目（自动对敏感字段脱敏）。"""
    mistress_name = config.maid_trace_mistress_name or "大小姐"
    maid_name = maid_display_name or config.maid_trace_maid_name or session.agent_name or "女仆"
    tool_names: dict[str, str] = {}
    entries: list[dict[str, Any]] = []

    for index, message in enumerate(session.messages):
        role = str(message.get("role") or "").casefold()
        if role == "system":
            continue
        text_parts, think_parts = _content_parts(message.get("content"))
        text = "\n".join(part for part in text_parts if part.strip())

        if role == "user":
            is_external = EXTERNAL_RESULT_MARKER in text
            entries.append(
                {
                    "index": index,
                    "kind": "external_result" if is_external else "mistress",
                    "speaker": "虚拟工作间捕获" if is_external else mistress_name,
                    "text": _truncate(
                        _external_result_text(text) if is_external else _mistress_display_text(text)
                    ),
                }
            )
            continue

        if role == "assistant":
            for reasoning in think_parts:
                if reasoning.strip():
                    entries.append(
                        {
                            "index": index,
                            "kind": "reasoning",
                            "speaker": f"{maid_name} · 思考",
                            "text": _truncate(reasoning),
                        }
                    )
            if text.strip():
                entries.append(
                    {
                        "index": index,
                        "kind": "maid_text",
                        "speaker": maid_name,
                        "text": _truncate(text),
                    }
                )
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") if isinstance(call.get("function"), dict) else call
                tool_name = str(function.get("name") or "tool")
                call_id = str(call.get("id") or "")
                if call_id:
                    tool_names[call_id] = tool_name
                parsed_args, arguments_text = _json_arguments(function.get("arguments", {}))
                attachments: list[str] = []
                delivery_status = ""
                delivery_text = ""
                if tool_name == "finish_maid" and isinstance(parsed_args, dict):
                    delivery_status = str(parsed_args.get("status") or "completed")
                    delivery_text = _truncate(str(parsed_args.get("result_text") or ""))
                    raw_att = parsed_args.get("attachments") or []
                    if isinstance(raw_att, list):
                        attachments = [
                            redact_text(str(item)) for item in raw_att if str(item).strip()
                        ]
                entries.append(
                    {
                        "index": index,
                        "kind": "protocol_finish" if tool_name == "finish_maid" else "tool_call",
                        "speaker": maid_name,
                        "tool_name": tool_name,
                        "call_id": call_id,
                        "arguments": arguments_text,
                        "delivery_status": delivery_status,
                        "delivery_text": delivery_text,
                        "attachments": attachments,
                    }
                )
            continue

        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            tool_name = tool_names.get(call_id, str(message.get("name") or "tool"))
            entries.append(
                {
                    "index": index,
                    "kind": "tool_result",
                    "speaker": tool_name,
                    "tool_name": tool_name,
                    "call_id": call_id,
                    "text": _truncate(text),
                }
            )

    return entries


def build_maid_trace_nodes(
    session: MaidAgentSession,
    config: MaidModeConfig,
    bot_uin: str,
    *,
    maid_display_name: str = "",
    maid_avatar_uin: str = "",
) -> Comp.Nodes | None:
    mistress_name = config.maid_trace_mistress_name or "大小姐"
    mistress_uin = config.maid_trace_mistress_uin or bot_uin or "0"
    maid_name = maid_display_name or config.maid_trace_maid_name or session.agent_name or "女仆"
    maid_uin = maid_avatar_uin or config.maid_trace_maid_uin or bot_uin or "0"
    tool_names: dict[str, str] = {}
    nodes: list[Comp.Node] = []

    for message in session.messages:
        role = str(message.get("role") or "").casefold()
        if role == "system":
            continue

        text_parts, think_parts = _content_parts(message.get("content"))
        text = "\n".join(part for part in text_parts if part.strip())

        if role == "user":
            is_external = EXTERNAL_RESULT_MARKER in text
            node = _node(
                "外部工具结果" if is_external else mistress_name,
                maid_uin if is_external else mistress_uin,
                _external_result_text(text) if is_external else _mistress_display_text(text),
            )
            if node:
                nodes.append(node)
            continue

        if role == "assistant":
            node = _node(maid_name, maid_uin, text)
            if node:
                nodes.append(node)
            if config.maid_trace_show_reasoning:
                for reasoning in think_parts:
                    node = _node(f"{maid_name}（思考）", maid_uin, reasoning)
                    if node:
                        nodes.append(node)

            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") if isinstance(call.get("function"), dict) else call
                tool_name = str(function.get("name") or "tool")
                call_id = str(call.get("id") or "")
                if call_id:
                    tool_names[call_id] = tool_name
                parsed_args, arguments_text = _json_arguments(function.get("arguments", {}))
                attachments: list[str] = []
                delivery_text = ""
                if tool_name == "finish_maid" and isinstance(parsed_args, dict):
                    raw_attachments = parsed_args.get("attachments") or []
                    if isinstance(raw_attachments, list):
                        attachments = [str(item) for item in raw_attachments]
                    delivery_text = str(parsed_args.get("result_text") or "")
                if config.maid_trace_show_tool_calls:
                    node = _node(tool_name, maid_uin, arguments_text, attachments)
                elif delivery_text or attachments:
                    node = _node(
                        maid_name,
                        maid_uin,
                        text=delivery_text,
                        attachments=attachments,
                    )
                else:
                    node = None
                if node:
                    nodes.append(node)
            continue

        if role == "tool" and config.maid_trace_show_tool_results:
            call_id = str(message.get("tool_call_id") or "")
            tool_name = tool_names.get(call_id, str(message.get("name") or "tool"))
            node = _node(tool_name, maid_uin, text)
            if node:
                nodes.append(node)

    limited = _limit_nodes(nodes, bot_uin or "0")
    return Comp.Nodes(limited) if limited else None
