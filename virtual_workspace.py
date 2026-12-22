from __future__ import annotations

import asyncio
import mimetypes
import os
import types
import uuid
from dataclasses import dataclass, field
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api.event import MessageChain
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.platform.astr_message_event import AstrMessageEvent

VIRTUAL_SESSION_PREFIX = "maid_virtual"
REAL_UMO_EXTRA_KEY = "_maid_virtual_real_umo"


@dataclass(slots=True)
class VirtualWorkspaceMessage:
    text: str
    attachments: list[str] = field(default_factory=list)

    def render_for_maid(self, template: str) -> str:
        attachment_text = "\n".join(f"- {item}" for item in self.attachments)
        return template.format_map(
            {
                "message_text": self.text.strip() or "<no text>",
                "attachments_block": attachment_text or "<none>",
            }
        ).strip()


@dataclass(slots=True)
class MaidProtocolResult:
    status: str = ""
    result_text: str = ""
    attachments: list[str] = field(default_factory=list)
    question: str = ""
    reason: str = ""
    options: list[str] = field(default_factory=list)
    progress: str = ""
    waiting_external: bool = False
    wait_reason: str = ""

    @property
    def finished(self) -> bool:
        return self.status in {"completed", "partial", "failed"}

    @property
    def needs_mistress(self) -> bool:
        return bool(self.question.strip())

    @property
    def waits_external_result(self) -> bool:
        return self.waiting_external


class MaidProtocolState:
    def __init__(self) -> None:
        self.result = MaidProtocolResult()

    def reset_transient(self) -> None:
        self.result = MaidProtocolResult()

    @staticmethod
    def _normalize_attachments(raw: Any) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, str):
            items = [raw]
        elif isinstance(raw, (list, tuple, set)):
            items = list(raw)
        else:
            return []
        return [str(item).strip() for item in items if str(item).strip()]

    async def finish_maid(
        self,
        _event,
        status: str = "completed",
        result_text: str = "",
        attachments: Any = None,
    ) -> str:
        normalized_status = str(status or "completed").strip().casefold()
        if normalized_status not in {"completed", "partial", "failed"}:
            normalized_status = "completed"
        self.result.status = normalized_status
        self.result.result_text = str(result_text or "").strip()
        self.result.attachments = self._normalize_attachments(attachments)
        return (
            "finish_maid accepted. The task result has been recorded for the mistress. "
            "Do not send additional ordinary text unless new external results arrive."
        )

    async def ask_mistress(
        self,
        _event,
        question: str,
        reason: str = "",
        options: Any = None,
    ) -> str:
        self.result.question = str(question or "").strip()
        self.result.reason = str(reason or "").strip()
        self.result.options = self._normalize_attachments(options)
        return "ask_mistress accepted. The coordinator will ask the mistress for guidance."

    async def report_maid_progress(self, _event, progress: str) -> str:
        self.result.progress = str(progress or "").strip()
        return "report_maid_progress accepted. Progress has been recorded internally."

    async def wait_for_maid_result(self, _event, reason: str = "") -> str:
        self.result.waiting_external = True
        self.result.wait_reason = str(reason or "").strip()
        return (
            "wait_for_maid_result accepted. The coordinator will pause this maid runner "
            "and wait for external tool output in the virtual workspace. Do not call "
            "status query tools while waiting."
        )


def build_protocol_tools(state: MaidProtocolState) -> list[FunctionTool]:
    return [
        FunctionTool(
            name="finish_maid",
            description=(
                "Internal maid protocol tool. Call this exactly when the maid task has a "
                "deliverable result for the mistress. Ordinary assistant text is only an "
                "internal log and is not a deliverable. Put all deliverable text in "
                "result_text and all file/image/video URLs or local paths in attachments. "
                "Use status=partial for staged results, completed for final success, "
                "failed for failure."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["completed", "partial", "failed"],
                        "description": "Result status.",
                    },
                    "result_text": {
                        "type": "string",
                        "description": (
                            "Complete natural-language deliverable to report to the "
                            "mistress. Do not write 'see above' or rely on ordinary "
                            "assistant text."
                        ),
                    },
                    "attachments": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional local file paths or URLs for produced images, videos, "
                            "audio, documents, archives, or other non-text deliverables."
                        ),
                    },
                },
                "required": ["result_text"],
            },
            handler=state.finish_maid,
        ),
        FunctionTool(
            name="ask_mistress",
            description=(
                "Internal maid protocol tool. Call this only when the maid cannot continue "
                "without a decision or missing information from the mistress."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Question for the mistress."},
                    "reason": {"type": "string", "description": "Why this guidance is needed."},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional concise choices.",
                    },
                },
                "required": ["question"],
            },
            handler=state.ask_mistress,
        ),
        FunctionTool(
            name="wait_for_maid_result",
            description=(
                "Internal maid protocol tool. Call this after an asynchronous tool returns "
                "a submitted, queued, running, pending, or background-processing state. "
                "This pauses the maid runner so the coordinator can wait for the market "
                "plugin to push the final or staged result into the virtual session. Do "
                "not actively query asynchronous task status in call maid v1."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Short reason why the maid is waiting.",
                    }
                },
            },
            handler=state.wait_for_maid_result,
        ),
        FunctionTool(
            name="report_maid_progress",
            description=(
                "Internal maid protocol tool. Records progress for /maid status. This does "
                "not send anything to the real user."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "progress": {"type": "string", "description": "Short progress update."}
                },
                "required": ["progress"],
            },
            handler=state.report_maid_progress,
        ),
    ]


class VirtualSessionRouter:
    def __init__(self, context) -> None:
        self.context = context
        self._queues: dict[str, asyncio.Queue[VirtualWorkspaceMessage]] = {}
        self._original_send_message = None

    @staticmethod
    def is_virtual_session(session: object) -> bool:
        return str(session).startswith(f"{VIRTUAL_SESSION_PREFIX}:")

    def install(self) -> None:
        if self._original_send_message is not None:
            return
        original = self.context.send_message
        self._original_send_message = original

        async def routed_send_message(_context_self, session, message_chain):
            if self.is_virtual_session(session):
                await self.capture(str(session), message_chain)
                return True
            return await original(session, message_chain)

        self.context.send_message = types.MethodType(routed_send_message, self.context)

    def uninstall(self) -> None:
        if self._original_send_message is None:
            return
        self.context.send_message = self._original_send_message
        self._original_send_message = None

    def create_session(self, _real_umo: str) -> str:
        virtual_umo = f"{VIRTUAL_SESSION_PREFIX}:GroupMessage:{uuid.uuid4().hex}"
        self._queues[virtual_umo] = asyncio.Queue()
        return virtual_umo

    def close_session(self, virtual_umo: str) -> None:
        self._queues.pop(virtual_umo, None)

    async def capture(self, virtual_umo: str, message_chain) -> None:
        queue = self._queues.get(virtual_umo)
        if queue is None:
            return
        await queue.put(_message_chain_to_virtual_message(message_chain))

    async def wait_for_message(
        self,
        virtual_umo: str,
        timeout_seconds: int,
    ) -> VirtualWorkspaceMessage | None:
        queue = self._queues.get(virtual_umo)
        if queue is None:
            return None
        try:
            return await asyncio.wait_for(queue.get(), timeout=max(1, timeout_seconds))
        except asyncio.TimeoutError:
            return None

    async def wait_for_messages(
        self,
        virtual_umo: str,
        first_timeout_seconds: int,
        debounce_seconds: int,
    ) -> list[VirtualWorkspaceMessage]:
        first = await self.wait_for_message(virtual_umo, first_timeout_seconds)
        if first is None:
            return []

        messages = [first]
        while debounce_seconds > 0:
            next_message = await self.wait_for_message(virtual_umo, debounce_seconds)
            if next_message is None:
                break
            messages.append(next_message)
        return messages


class VirtualMaidEvent(AstrMessageEvent):
    def __init__(self, source_event, virtual_umo: str, router: VirtualSessionRouter) -> None:
        object.__setattr__(self, "_source_event", source_event)
        object.__setattr__(self, "_virtual_umo", virtual_umo)
        object.__setattr__(self, "_router", router)
        self.set_extra(REAL_UMO_EXTRA_KEY, source_event.unified_msg_origin)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._source_event, name)

    @property
    def unified_msg_origin(self) -> str:
        return self._virtual_umo

    @unified_msg_origin.setter
    def unified_msg_origin(self, value: str) -> None:
        object.__setattr__(self, "_virtual_umo", value)

    @property
    def session(self):
        from astrbot.core.platform.message_session import MessageSession

        return MessageSession.from_str(self._virtual_umo)

    async def send(self, message: MessageChain) -> None:
        await self._router.capture(self._virtual_umo, message)

    def get_extra(self, key: str, default: Any = None) -> Any:
        if key == REAL_UMO_EXTRA_KEY:
            return self._source_event.unified_msg_origin
        return self._source_event.get_extra(key, default)

    def set_extra(self, key: str, value: Any) -> None:
        self._source_event.set_extra(key, value)


def _message_chain_to_virtual_message(message_chain) -> VirtualWorkspaceMessage:
    text = ""
    attachments: list[str] = []

    try:
        text = message_chain.get_plain_text(with_other_comps_mark=True)
    except TypeError:
        try:
            text = message_chain.get_plain_text()
        except Exception:
            text = ""
    except Exception:
        text = ""

    chain = getattr(message_chain, "chain", None) or []
    for comp in chain:
        for attr in ("file", "path", "url"):
            value = getattr(comp, attr, None)
            if isinstance(value, str) and value.strip():
                attachments.append(value.strip())
        if comp.__class__.__name__.lower() == "image" and not attachments:
            value = getattr(comp, "file", None) or getattr(comp, "url", None)
            if isinstance(value, str) and value.strip():
                attachments.append(value.strip())

    return VirtualWorkspaceMessage(text=text, attachments=list(dict.fromkeys(attachments)))


def append_attachments_to_chain(chain: MessageChain, attachments: list[str]) -> MessageChain:
    for item in attachments:
        value = str(item).strip()
        if not value:
            continue
        lower = value.lower()
        guessed_type = mimetypes.guess_type(value)[0] or ""
        if lower.startswith(("http://", "https://")) and guessed_type.startswith("image/"):
            chain.chain.append(Comp.Image.fromURL(value))
        elif lower.startswith(("http://", "https://")):
            chain.chain.append(Comp.File(name=os.path.basename(value) or "attachment", url=value))
        elif os.path.exists(value) and guessed_type.startswith("image/"):
            chain.chain.append(Comp.Image.fromFileSystem(path=value))
        elif os.path.exists(value):
            chain.chain.append(Comp.File(name=os.path.basename(value), file=value))
        else:
            chain.chain.append(Comp.Plain(f"\n[Attachment: {value}]"))
    return chain
