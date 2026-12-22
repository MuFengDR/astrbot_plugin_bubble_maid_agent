"""
泡泡代理女仆插件 - 独立女仆子代理调度器

完全基于插件自带的 MaidConfigStore 和 tool_catalog 构建女仆运行环境：
1. 不再依赖 AstrBot 原生 subagent_orchestrator
2. 支持直接挂载系统内置工具、插件工具与 MCP 工具（零侵入 AstrBot 本体）
3. 兼容 AstrBot v4.20.x ~ v4.26+（自动适配新旧 FunctionToolExecutor 与 ToolLoopAgentRunner）
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from astrbot.api import logger
from astrbot.api.provider import ProviderRequest
from astrbot.core.agent.context.token_counter import EstimateTokenCounter
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.message import Message
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.tool import ToolSet
from astrbot.core.astr_agent_context import AgentContextWrapper, AstrAgentContext
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.astrbot_path import get_astrbot_system_tmp_path, get_astrbot_temp_path
from astrbot.core.utils.llm_metadata import LLM_METADATAS

try:
    from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
except ImportError:
    from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor  # type: ignore[no-redef]

from .config import MaidConfigStore, MaidProfile
from .session_store import MaidAgentSession, MaidSessionStore
from .tool_catalog import build_toolset_for_names
from .virtual_workspace import REAL_UMO_EXTRA_KEY

_provider_config_locks: dict[int, asyncio.Lock] = {}
_RESET_SUPPORTS_MAX_CONTEXT_TOKENS = (
    "max_context_tokens" in inspect.signature(ToolLoopAgentRunner.reset).parameters
)
_RESET_SUPPORTS_KEEP_RECENT_RATIO = (
    "llm_compress_keep_recent_ratio" in inspect.signature(ToolLoopAgentRunner.reset).parameters
)

if TYPE_CHECKING:
    from astrbot.api.event import AstrMessageEvent
    from astrbot.api.star import Context
    from astrbot.core.provider.provider import Provider


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _build_dispatch_prompt(
    true_user_input: str | None,
    maid_full_reply: str,
    dispatch_prompt_template: str,
    maid_request: str | None = None,
) -> str:
    normalized_true_input = (true_user_input or "").strip()
    user_input_block = f"【对方原话】\n{normalized_true_input}\n\n" if normalized_true_input else ""
    maid_full_reply_block = (
        f"【大小姐完整回复】\n{maid_full_reply.strip()}\n\n" if maid_full_reply.strip() else ""
    )
    maid_request_block = (
        f"【大小姐显式请求】\n{maid_request.strip()}\n\n"
        if maid_request and maid_request.strip()
        else ""
    )
    try:
        return dispatch_prompt_template.format_map(
            {
                "user_input_block": user_input_block,
                "maid_full_reply_block": maid_full_reply_block,
                "maid_request_block": maid_request_block,
            }
        ).strip()
    except Exception:
        return f"{user_input_block}{maid_full_reply_block}{maid_request_block}".strip()


def _normalize_begin_dialogs(dialogs: Any) -> list[Message] | None:
    if not dialogs:
        return None
    contexts: list[Message] = []
    for dialog in dialogs:
        try:
            contexts.append(
                dialog if isinstance(dialog, Message) else Message.model_validate(dialog)
            )
        except Exception as exc:
            logger.warning(
                "[MaidAgent] 解析 begin_dialogs 条目失败，已跳过: %s | dialog=%r",
                exc,
                dialog,
            )
            continue
    return contexts or None


def _effective_umo(event: AstrMessageEvent) -> str:
    try:
        real_umo = event.get_extra(REAL_UMO_EXTRA_KEY)
    except Exception:
        real_umo = None
    return str(real_umo or event.unified_msg_origin)


def _load_provider_settings(context: Context, event: AstrMessageEvent) -> dict[str, Any]:
    root_cfg = context.get_config(umo=_effective_umo(event))
    if not isinstance(root_cfg, dict):
        return {}
    provider_settings = root_cfg.get("provider_settings", {})
    return provider_settings if isinstance(provider_settings, dict) else {}


def _get_compress_provider(
    context: Context,
    provider_settings: dict[str, Any],
):
    provider_id = str(provider_settings.get("llm_compress_provider_id", "")).strip()
    strategy = str(provider_settings.get("context_limit_reached_strategy", "truncate_by_turns"))
    if not provider_id or strategy != "llm_compress":
        return None
    provider = context.get_provider_by_id(provider_id)
    if provider is None:
        logger.warning("[MaidAgent] 未找到指定的上下文压缩模型 %s，将跳过压缩。", provider_id)
        return None
    return provider


def _ensure_provider_max_context_tokens(provider: Provider) -> int:
    max_context_tokens = _safe_int(provider.provider_config.get("max_context_tokens", 0), 0)
    if max_context_tokens > 0:
        return max_context_tokens

    model = provider.get_model()
    model_info = LLM_METADATAS.get(model)
    if not model_info:
        return 0

    inferred = _safe_int(model_info.get("limit", {}).get("context", 0), 0)
    if inferred > 0:
        logger.debug(
            "[MaidAgent] 已为女仆 provider 推断 max_context_tokens: model=%s limit=%s",
            model,
            inferred,
        )
    return inferred


def _build_session_contexts(
    session: MaidAgentSession | None,
    begin_dialogs: list[Message] | None,
) -> list[dict[str, Any]] | list[Message] | None:
    if session and session.messages:
        messages = list(session.messages)
        if messages and messages[0].get("role") == "system":
            messages = messages[1:]
        return messages or None
    return begin_dialogs


def _merge_extra_tools(tools: ToolSet | None, extra_tools: list | None) -> ToolSet | None:
    if not extra_tools:
        return tools
    toolset = tools or ToolSet()
    for tool in extra_tools:
        toolset.add_tool(tool)
    return toolset


def _should_stop_background_subagent(event: AstrMessageEvent) -> bool:
    if event.is_stopped() or bool(event.get_extra("agent_stop_requested")):
        return True
    get_signal = getattr(active_event_registry, "get_background_stop_signal", None)
    if callable(get_signal):
        try:
            if get_signal(event).is_set():
                return True
        except Exception:
            pass
    return False


def _format_assistant_message(message: Message) -> str:
    parts: list[str] = []
    content = message.content
    if isinstance(content, str):
        if content.strip():
            parts.append(content.strip())
    elif isinstance(content, list):
        text_bits: list[str] = []
        for item in content:
            if getattr(item, "type", "") == "text":
                text = getattr(item, "text", "")
                if text:
                    text_bits.append(str(text).strip())
        if text_bits:
            parts.append("\n".join(bit for bit in text_bits if bit))

    tool_calls = message.tool_calls or []
    if tool_calls:
        tool_lines: list[str] = []
        for tool_call in tool_calls:
            function = getattr(tool_call, "function", None)
            name = getattr(function, "name", "") or ""
            arguments = getattr(function, "arguments", None)
            if arguments:
                tool_lines.append(f"调用工具 {name}: [参数已隐藏]")
            else:
                tool_lines.append(f"调用工具 {name}")
        if tool_lines:
            parts.append("\n".join(tool_lines))

    return "\n".join(part for part in parts if part).strip()


def _get_latest_assistant_output(messages: list[Message]) -> str:
    for message in reversed(messages):
        if message.role != "assistant":
            continue
        rendered = _format_assistant_message(message)
        if rendered:
            return rendered
    return ""


async def _publish_latest_assistant_output(
    runner: ToolLoopAgentRunner,
    on_assistant_output_updated,
    last_published_output: str,
) -> str:
    if on_assistant_output_updated is None:
        return last_published_output
    latest_output = _get_latest_assistant_output(runner.run_context.messages)
    if latest_output and latest_output != last_published_output:
        await on_assistant_output_updated(latest_output)
        return latest_output
    return last_published_output


async def _collect_image_urls(
    run_context: AgentContextWrapper,
    image_urls_raw: Any,
) -> list[str]:
    collector = getattr(FunctionToolExecutor, "_collect_handoff_image_urls", None)
    if callable(collector):
        try:
            return await collector(run_context, image_urls_raw)
        except Exception as exc:
            logger.debug("[MaidAgent] _collect_handoff_image_urls 回退手动解析: %s", exc)

    urls: list[str] = []
    if isinstance(image_urls_raw, str) and image_urls_raw.strip():
        urls.append(image_urls_raw.strip())
    elif isinstance(image_urls_raw, (list, tuple, set)):
        urls.extend(
            str(item).strip() for item in image_urls_raw if isinstance(item, str) and item.strip()
        )

    event = getattr(run_context.context, "event", None)
    msg_obj = getattr(event, "message_obj", None)
    for comp in getattr(msg_obj, "message", None) or []:
        if comp.__class__.__name__ == "Image" and hasattr(comp, "convert_to_file_path"):
            try:
                p = await comp.convert_to_file_path()
                if p:
                    urls.append(str(p))
            except Exception:
                continue

    try:
        from astrbot.core.utils.image_ref_utils import is_supported_image_ref

        temp_roots = (get_astrbot_temp_path(),)
        return [
            item
            for item in dict.fromkeys(urls)
            if is_supported_image_ref(
                item,
                allow_extensionless_existing_local_file=True,
                extensionless_local_roots=temp_roots,
            )
        ]
    except Exception:
        return list(dict.fromkeys(urls))


def _resolve_maid_profile_or_legacy(
    context: Context,
    config_store: MaidConfigStore | None,
    agent_name: str,
    fallback_agent_name: str,
) -> tuple[MaidProfile, str]:
    """优先从独立 MaidConfigStore 解析女仆；若未传入 store（兼容旧单元测试）则回退读取 handoffs。"""
    if config_store is not None and config_store.list_maids(enabled_only=True):
        profile = config_store.resolve_maid(agent_name, fallback_name=fallback_agent_name)
        return profile, profile.id

    orchestrator = getattr(context, "subagent_orchestrator", None)
    handoffs = getattr(orchestrator, "handoffs", None) or []
    for candidate_name in (agent_name, fallback_agent_name):
        if not candidate_name:
            continue
        target = candidate_name.strip().casefold()
        for handoff in handoffs:
            h_agent = getattr(handoff, "agent", None)
            h_name = getattr(h_agent, "name", None)
            if isinstance(h_name, str) and h_name.strip().casefold() == target:
                raw_tools = getattr(h_agent, "tools", None)
                tool_mode = "all" if raw_tools is None else ("selected" if raw_tools else "none")
                legacy_profile = MaidProfile(
                    id=h_name,
                    display_name=h_name,
                    enabled=True,
                    public_description=str(getattr(handoff, "description", "") or ""),
                    system_prompt=str(getattr(h_agent, "instructions", "") or ""),
                    provider_id=str(getattr(handoff, "provider_id", "") or ""),
                    tool_mode=tool_mode,
                    tools=list(raw_tools or []) if isinstance(raw_tools, list) else [],
                )
                return legacy_profile, h_name

    if config_store is not None:
        raise ValueError(
            "尚未配置任何启用的女仆，请进入插件详情页 ->「泡泡代理女仆管理台」创建或从 AstrBot 人设导入女仆。"
        )
    raise ValueError(f"未找到可用的女仆配置: {agent_name}")


async def _build_runner(
    *,
    context: Context,
    event: AstrMessageEvent,
    provider: Provider,
    prompt: str,
    image_urls: list[str],
    system_prompt: str,
    tools: ToolSet | None,
    contexts: list[dict[str, Any]] | list[Message] | None,
    stream: bool,
    tool_call_timeout: int,
    llm_compress_instruction: str,
    llm_compress_keep_recent_ratio: float,
    llm_compress_provider,
    truncate_turns: int,
    enforce_max_turns: int,
    tool_schema_mode: str,
    max_context_tokens: int,
    session_id: str,
) -> ToolLoopAgentRunner:
    # Prevent builtin tools from streaming directly to the real user outside virtual session routing
    try:
        agent_context = AstrAgentContext(context=context, event=event, send_to_user=False)
    except TypeError:
        agent_context = AstrAgentContext(context=context, event=event)

    runner = ToolLoopAgentRunner()
    request = ProviderRequest(
        prompt=prompt,
        image_urls=image_urls,
        func_tool=tools,
        contexts=[
            msg.model_dump() if isinstance(msg, Message) else msg for msg in (contexts or [])
        ],
        system_prompt=system_prompt,
        session_id=session_id,
    )

    read_tool = tools.get_tool("astrbot_file_read_tool") if tools else None
    reset_kwargs: dict[str, Any] = {
        "provider": provider,
        "request": request,
        "run_context": AgentContextWrapper(
            context=agent_context,
            tool_call_timeout=tool_call_timeout,
        ),
        "tool_executor": FunctionToolExecutor(),
        "agent_hooks": BaseAgentRunHooks[AstrAgentContext](),
        "streaming": stream,
        "llm_compress_instruction": llm_compress_instruction,
        "llm_compress_provider": llm_compress_provider,
        "truncate_turns": truncate_turns,
        "enforce_max_turns": enforce_max_turns,
        "tool_schema_mode": tool_schema_mode,
    }
    if read_tool is not None:
        reset_kwargs["tool_result_overflow_dir"] = get_astrbot_system_tmp_path()
        reset_kwargs["read_tool"] = read_tool
    if _RESET_SUPPORTS_KEEP_RECENT_RATIO:
        reset_kwargs["llm_compress_keep_recent_ratio"] = llm_compress_keep_recent_ratio

    if _RESET_SUPPORTS_MAX_CONTEXT_TOKENS:
        if max_context_tokens > 0:
            reset_kwargs["max_context_tokens"] = max_context_tokens
        await runner.reset(**reset_kwargs)
        return runner

    original_max_context_tokens = provider.provider_config.get("max_context_tokens")
    provider_lock = _provider_config_locks.setdefault(id(provider), asyncio.Lock())
    async with provider_lock:
        if max_context_tokens > 0:
            provider.provider_config["max_context_tokens"] = max_context_tokens
        try:
            await runner.reset(**reset_kwargs)
        finally:
            if max_context_tokens > 0:
                if original_max_context_tokens is None:
                    provider.provider_config.pop("max_context_tokens", None)
                else:
                    provider.provider_config["max_context_tokens"] = original_max_context_tokens
    return runner


async def dispatch_to_maid_agent(
    context: Context,
    event: AstrMessageEvent,
    session_store: MaidSessionStore,
    agent_name: str,
    maid_full_reply: str,
    maid_request: str,
    true_user_input: str | None,
    image_urls_raw: Any = None,
    explicit_session_id: str | None = None,
    active_event: AstrMessageEvent | None = None,
    on_runner_registered=None,
    on_runner_unregistered=None,
    on_assistant_output_updated=None,
    extra_tools: list | None = None,
    system_prompt_suffix: str = "",
    should_pause: Callable[[], bool] | None = None,
    config_store: MaidConfigStore | None = None,
) -> tuple[str, str]:
    """根据女仆 ID 调用对应独立女仆代理，并返回其输出文本与实际命中的女仆 ID。"""
    profile, resolved_agent_name = _resolve_maid_profile_or_legacy(
        context,
        config_store,
        agent_name,
        fallback_agent_name=session_store.config.default_agent_name,
    )
    logger.debug(
        "[MaidAgent] 本次调度实际使用女仆: %s (%s)", resolved_agent_name, profile.display_name
    )

    runner_event = active_event or event
    effective_umo = _effective_umo(event)
    try:
        probe_ctx = AstrAgentContext(context=context, event=runner_event, send_to_user=False)
    except TypeError:
        probe_ctx = AstrAgentContext(context=context, event=runner_event)
    run_context = AgentContextWrapper(context=probe_ctx, tool_call_timeout=60)

    toolset = build_toolset_for_names(
        context,
        profile.effective_tools_spec(),
        umo=effective_umo,
    )
    image_urls = await _collect_image_urls(run_context, image_urls_raw)

    provider_id = profile.provider_id.strip() if profile.provider_id else ""
    if not provider_id:
        provider_id = await context.get_current_chat_provider_id(effective_umo)

    dispatch_prompt = _build_dispatch_prompt(
        true_user_input=true_user_input,
        maid_full_reply=maid_full_reply,
        dispatch_prompt_template=session_store.config.dispatch_prompt_template,
        maid_request=maid_request,
    )
    begin_dialogs = _normalize_begin_dialogs(profile.processed_begin_dialogs())

    provider_settings = _load_provider_settings(context, event)
    agent_max_step = max(1, _safe_int(provider_settings.get("max_agent_step", 30), 30))
    stream = bool(provider_settings.get("streaming_response", False))
    tool_call_timeout = _safe_int(provider_settings.get("tool_call_timeout", 60), 60)
    llm_compress_instruction = str(provider_settings.get("llm_compress_instruction", "") or "")
    llm_compress_keep_recent_ratio = _safe_float(
        provider_settings.get("llm_compress_keep_recent_ratio", 0.15),
        0.15,
    )
    truncate_turns = _safe_int(provider_settings.get("dequeue_context_length", 1), 1)
    enforce_max_turns = _safe_int(provider_settings.get("max_context_length", -1), -1)
    tool_schema_mode = str(provider_settings.get("tool_schema_mode", "full") or "full")
    llm_compress_provider = _get_compress_provider(context, provider_settings)

    provider = context.get_provider_by_id(provider_id)
    if provider is None:
        raise RuntimeError(f"未找到女仆 {resolved_agent_name} 绑定的模型提供商: {provider_id}")
    max_context_tokens = _ensure_provider_max_context_tokens(provider)

    session: MaidAgentSession | None = None
    if session_store.config.session_enabled:
        if explicit_session_id:
            session, reused = await session_store.get_or_create_detached_session(
                event.unified_msg_origin,
                resolved_agent_name,
                session_id=explicit_session_id,
            )
        else:
            session, reused = await session_store.get_or_create_active_session(
                event.unified_msg_origin,
                resolved_agent_name,
            )
        if reused:
            logger.info(
                "[MaidAgent] 已续接现有女仆 session: umo=%s session_id=%s",
                event.unified_msg_origin,
                session.session_id,
            )

    request_session_id = (
        explicit_session_id
        or (session.session_id if session is not None else "")
        or event.unified_msg_origin
    )

    merged_tools = _merge_extra_tools(toolset, extra_tools)
    runner = await _build_runner(
        context=context,
        event=runner_event,
        provider=provider,
        prompt=dispatch_prompt,
        image_urls=image_urls,
        system_prompt=(profile.system_prompt or "") + (system_prompt_suffix or ""),
        tools=merged_tools,
        contexts=_build_session_contexts(session, begin_dialogs),
        stream=stream,
        tool_call_timeout=tool_call_timeout,
        llm_compress_instruction=llm_compress_instruction,
        llm_compress_keep_recent_ratio=llm_compress_keep_recent_ratio,
        llm_compress_provider=llm_compress_provider,
        truncate_turns=truncate_turns,
        enforce_max_turns=enforce_max_turns,
        tool_schema_mode=tool_schema_mode,
        max_context_tokens=max_context_tokens,
        session_id=request_session_id,
    )
    estimated_context_tokens = EstimateTokenCounter().count_tokens(runner.run_context.messages)

    logger.info(
        "[MaidAgent] 女仆上下文预算: maid=%s provider=%s model=%s tools=%d estimated_tokens=%s max_tokens=%s",
        resolved_agent_name,
        provider_id,
        provider.get_model(),
        len(merged_tools.tools) if merged_tools else 0,
        estimated_context_tokens,
        max_context_tokens,
    )

    event_registered = False
    step_count = 0
    last_published_output = ""
    runner_registry_umo = effective_umo
    paused = False

    try:
        if on_runner_registered is not None:
            on_runner_registered(runner_registry_umo, runner)
        active_event_registry.register(runner_event)
        event_registered = True

        while not runner.done() and step_count < agent_max_step:
            step_count += 1
            if _should_stop_background_subagent(runner_event):
                runner.request_stop()
            async for _ in runner.step():
                last_published_output = await _publish_latest_assistant_output(
                    runner,
                    on_assistant_output_updated,
                    last_published_output,
                )
                if _should_stop_background_subagent(runner_event):
                    runner.request_stop()
            if callable(should_pause) and should_pause():
                paused = True
                logger.info(
                    "[MaidAgent] 女仆已交还控制权等待后续信号: maid=%s",
                    resolved_agent_name,
                )
                break

        if not runner.done() and not paused:
            logger.warning(
                "[MaidAgent] 女仆达到最大步数 (%s)，强制收尾: maid=%s",
                agent_max_step,
                resolved_agent_name,
            )
            if runner.req:
                runner.req.func_tool = None
            runner.run_context.messages.append(
                Message(
                    role="user",
                    content="工具调用次数已达到上限，请停止使用工具，并根据已经收集到的信息对任务结果进行总结汇报。",
                )
            )
            async for _ in runner.step():
                last_published_output = await _publish_latest_assistant_output(
                    runner,
                    on_assistant_output_updated,
                    last_published_output,
                )
                if _should_stop_background_subagent(runner_event):
                    runner.request_stop()
    finally:
        if on_runner_unregistered is not None:
            on_runner_unregistered(runner_registry_umo, runner)
        if event_registered:
            active_event_registry.unregister(runner_event)

    llm_resp = runner.get_final_llm_resp()
    if llm_resp is None and not paused:
        raise RuntimeError("女仆代理未返回最终响应")
    if llm_resp is not None and llm_resp.usage is not None:
        usage_in = getattr(llm_resp.usage, "input", getattr(llm_resp.usage, "input_tokens", None))
        usage_out = getattr(
            llm_resp.usage, "output", getattr(llm_resp.usage, "output_tokens", None)
        )
        usage_total = getattr(
            llm_resp.usage, "total", getattr(llm_resp.usage, "total_tokens", None)
        )
        logger.info(
            "[MaidAgent] 女仆 token 用量: maid=%s input=%s output=%s total=%s",
            resolved_agent_name,
            usage_in,
            usage_out,
            usage_total,
        )

    if session is not None:
        session.agent_name = resolved_agent_name
        session.messages = [msg.model_dump() for msg in runner.run_context.messages]
        session.last_maid_request = maid_request
        session.last_agent_result = (
            (llm_resp.completion_text or "") if llm_resp is not None else last_published_output
        )
        await session_store.save_session_if_active(
            session,
            require_active_session_id=not explicit_session_id,
        )
    return ((llm_resp.completion_text or "") if llm_resp is not None else ""), resolved_agent_name
