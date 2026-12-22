"""
代理女仆插件 - WebUI 后端 API 路由层

同时兼容：
- AstrBot v4.26+ (`astrbot.api.web` FastAPI/Starlette 代理)
- AstrBot v4.20 ~ v4.25 (`quart` 请求上下文)
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from astrbot.api import logger
from astrbot.core.utils.active_event_registry import active_event_registry

from .config import (
    DEFAULT_DISPATCH_PROMPT_TEMPLATE,
    DEFAULT_EXTERNAL_RESULT_MESSAGE_TEMPLATE,
    DEFAULT_MAID_PROTOCOL_PROMPT_INJECTION,
    DEFAULT_MISTRESS_FOLLOW_UP_TEMPLATE,
    DEFAULT_MISTRESS_PROMPT_INJECTION,
)
from .constants import INTERNAL_EXCLUDED_TOOL_NAMES, PLUGIN_NAME
from .maid_trace import serialize_maid_trace_entries
from .tool_catalog import list_all_catalog_tools

try:
    from astrbot.api.web import json_response as _web_json_response
    from astrbot.api.web import request as _web_request

    _HAS_ASTRBOT_WEB_API = True
except ImportError:
    _HAS_ASTRBOT_WEB_API = False
    from quart import jsonify as _quart_jsonify
    from quart import request as _quart_request

if TYPE_CHECKING:
    from .main import MaidAgent


def _ok(data: dict[str, Any]):
    payload = {"status": "ok", "data": data}
    if _HAS_ASTRBOT_WEB_API:
        return _web_json_response(payload)
    return _quart_jsonify(payload)


def _err(message: str, status_code: int = 400):
    payload = {"status": "error", "message": message, "data": {}}
    if _HAS_ASTRBOT_WEB_API:
        return _web_json_response(payload, status_code=status_code)
    resp = _quart_jsonify(payload)
    resp.status_code = status_code
    return resp


def _query_arg(key: str, default: str = "") -> str:
    if _HAS_ASTRBOT_WEB_API:
        val = _web_request.query.get(key, default)
        return str(val if val is not None else default)
    val = _quart_request.args.get(key, default)
    return str(val if val is not None else default)


async def _json_body() -> dict[str, Any]:
    if _HAS_ASTRBOT_WEB_API:
        data = await _web_request.json(default={})
        return data if isinstance(data, dict) else {}
    try:
        data = await _quart_request.get_json(silent=True)
    except Exception:
        data = None
    return data if isinstance(data, dict) else {}


def _extract_persona_tools(raw_selection: Any, context: Any) -> tuple[str, list[str]]:
    if raw_selection is None:
        return "all", []
    if not isinstance(raw_selection, list):
        return "selected", []
    if len(raw_selection) == 0:
        return "none", []

    names: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        cleaned = str(name or "").strip()
        if (
            not cleaned
            or cleaned in INTERNAL_EXCLUDED_TOOL_NAMES
            or cleaned.startswith("transfer_to_")
        ):
            return
        k = cleaned.casefold()
        if k not in seen:
            seen.add(k)
            names.append(cleaned)

    # Compatible with both v4.26+ SourceSelectionGroup dicts and legacy string lists
    try:
        from astrbot.core.resource_settings import resolve_tools

        tool_mgr = context.get_llm_tool_manager()
        resolved = resolve_tools(raw_selection, getattr(tool_mgr, "func_list", []) or [])
        for tool in resolved:
            _add(getattr(tool, "name", ""))
    except Exception:
        pass

    for item in raw_selection:
        if isinstance(item, str):
            _add(item)
        elif isinstance(item, dict):
            sub_items = item.get("items")
            if isinstance(sub_items, list):
                for sub in sub_items:
                    if isinstance(sub, str):
                        _add(sub)

    return "selected", names


async def _collect_importable_personas(plugin: MaidAgent) -> list[dict[str, Any]]:
    context = plugin.context
    persona_mgr = getattr(context, "persona_manager", None)
    personas_raw = []
    if persona_mgr is not None:
        try:
            personas_raw = await persona_mgr.get_all_personas()
        except Exception:
            personas_raw = list(getattr(persona_mgr, "personas", []) or [])

    # Collect optional descriptions and provider mappings from subagent_orchestrator / agent_configs for manual import
    subagent_hints_by_persona: dict[str, dict[str, Any]] = {}
    legacy_subagents: list[dict[str, Any]] = []
    try:
        root_cfg = context.get_config()
        orch_cfg = root_cfg.get("subagent_orchestrator", {}) if isinstance(root_cfg, dict) else {}
        for agent_item in orch_cfg.get("agents", []) if isinstance(orch_cfg, dict) else []:
            if not isinstance(agent_item, dict):
                continue
            pid = str(agent_item.get("persona_id") or "").strip()
            aid = str(agent_item.get("name") or "").strip()
            hint = {
                "suggested_id": aid,
                "public_description": str(agent_item.get("public_description") or "").strip(),
                "provider_id": str(agent_item.get("provider_id") or "").strip(),
                "system_prompt": str(agent_item.get("system_prompt") or "").strip(),
                "tools": agent_item.get("tools"),
            }
            if pid:
                subagent_hints_by_persona[pid] = hint
            elif aid:
                legacy_subagents.append(hint)
    except Exception:
        pass

    items: list[dict[str, Any]] = []
    for persona in personas_raw:
        pid = str(getattr(persona, "persona_id", "") or "").strip()
        if not pid:
            continue
        prompt = str(getattr(persona, "system_prompt", "") or "").strip()
        dialogs = list(getattr(persona, "begin_dialogs", None) or [])
        tool_mode, tool_names = _extract_persona_tools(getattr(persona, "tools", None), context)
        hint = subagent_hints_by_persona.get(pid, {})
        items.append(
            {
                "source": "astrbot_persona",
                "persona_id": pid,
                "suggested_id": hint.get("suggested_id") or pid,
                "display_name": pid,
                "public_description": hint.get("public_description")
                or (prompt[:100] if prompt else ""),
                "system_prompt": prompt,
                "provider_id": hint.get("provider_id") or "",
                "tool_mode": tool_mode,
                "tools": tool_names,
                "begin_dialogs": [str(d) for d in dialogs if isinstance(d, str)],
                "has_subagent_binding": bool(hint),
            }
        )

    for sub in legacy_subagents:
        aid = sub["suggested_id"]
        tool_mode, tool_names = _extract_persona_tools(sub.get("tools"), context)
        items.append(
            {
                "source": "legacy_subagent",
                "persona_id": aid,
                "suggested_id": aid,
                "display_name": aid,
                "public_description": sub.get("public_description") or "",
                "system_prompt": sub.get("system_prompt") or "",
                "provider_id": sub.get("provider_id") or "",
                "tool_mode": tool_mode,
                "tools": tool_names,
                "begin_dialogs": [],
                "has_subagent_binding": True,
            }
        )

    return items


def _collect_providers(plugin: MaidAgent) -> list[dict[str, str]]:
    providers: list[dict[str, str]] = []
    try:
        for prov in plugin.context.get_all_providers():
            meta = prov.meta()
            pid = str(getattr(meta, "id", "") or "").strip()
            if not pid:
                continue
            model = ""
            try:
                model = str(prov.get_model() or "")
            except Exception:
                model = str(getattr(meta, "model", "") or "")
            providers.append(
                {
                    "id": pid,
                    "model": model,
                    "type": str(getattr(meta, "type", "") or ""),
                }
            )
    except Exception as exc:
        logger.warning("[MaidAgent] 读取可用模型提供商列表失败: %s", exc)
    return providers


def _serialize_task(task) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "unified_msg_origin": task.unified_msg_origin,
        "sender_id": task.sender_id,
        "agent_name": task.agent_name,
        "maid_request": task.maid_request,
        "kind": task.kind,
        "status": task.status,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "last_assistant_output": task.last_assistant_output,
        "last_progress": task.last_progress,
        "last_reported_progress": task.last_reported_progress,
        "last_agent_result": task.last_agent_result,
        "error": task.error,
    }


def register_maid_web_apis(plugin: MaidAgent) -> None:
    """向 AstrBot Dashboard 注册插件专属 WebUI 所需的全部 REST API。"""
    ctx = plugin.context

    async def api_bootstrap():
        try:
            plugin._refresh_runtime_config()
            store = plugin.config_store
            maids = [m.to_dict() for m in (store.list_maids() if store else [])]
            tools = [t.to_dict() for t in list_all_catalog_tools(ctx)]
            personas = await _collect_importable_personas(plugin)
            providers = _collect_providers(plugin)
            active_tasks = await plugin.background_tasks.list_active()
            return _ok(
                {
                    "maids": maids,
                    "settings": plugin.maid_mode_config.to_settings_dict(),
                    "tools": tools,
                    "providers": providers,
                    "astrbot_personas": personas,
                    "active_task_count": len(active_tasks),
                    "defaults": {
                        "dispatch_prompt_template": DEFAULT_DISPATCH_PROMPT_TEMPLATE,
                        "mistress_prompt_injection": DEFAULT_MISTRESS_PROMPT_INJECTION,
                        "maid_protocol_prompt_injection": DEFAULT_MAID_PROTOCOL_PROMPT_INJECTION,
                        "external_result_message_template": DEFAULT_EXTERNAL_RESULT_MESSAGE_TEMPLATE,
                        "mistress_follow_up_template": DEFAULT_MISTRESS_FOLLOW_UP_TEMPLATE,
                    },
                }
            )
        except Exception as exc:
            logger.error("[MaidAgent] bootstrap API 错误: %s", exc, exc_info=True)
            return _err(f"读取管理台初始数据失败: {exc}")

    async def api_save_maid():
        try:
            if plugin.config_store is None:
                return _err("配置存储尚未初始化", 500)
            body = await _json_body()
            maid_data = body.get("maid")
            if not isinstance(maid_data, dict):
                return _err("缺少有效的女仆配置对象")
            original_id = str(body.get("original_id") or "").strip() or None
            profile = await plugin.config_store.upsert_maid(maid_data, original_id=original_id)
            if body.get("set_as_default"):
                await plugin.config_store.update_settings({"default_agent_name": profile.id})
            plugin._refresh_runtime_config()
            return _ok(
                {
                    "maid": profile.to_dict(),
                    "maids": [m.to_dict() for m in plugin.config_store.list_maids()],
                    "settings": plugin.maid_mode_config.to_settings_dict(),
                }
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            logger.error("[MaidAgent] save_maid API 错误: %s", exc, exc_info=True)
            return _err(f"保存女仆失败: {exc}", 500)

    async def api_batch_save_maids():
        try:
            if plugin.config_store is None:
                return _err("配置存储尚未初始化", 500)
            body = await _json_body()
            maids_raw = body.get("maids")
            if not isinstance(maids_raw, list):
                return _err("maids 字段必须为列表")
            default_name = body.get("default_agent_name")
            saved = await plugin.config_store.replace_all_maids(
                [item for item in maids_raw if isinstance(item, dict)],
                default_agent_name=str(default_name) if default_name is not None else None,
            )
            plugin._refresh_runtime_config()
            return _ok(
                {
                    "maids": [m.to_dict() for m in saved],
                    "settings": plugin.maid_mode_config.to_settings_dict(),
                }
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            logger.error("[MaidAgent] batch_save_maids API 错误: %s", exc, exc_info=True)
            return _err(f"批量保存女仆失败: {exc}", 500)

    async def api_delete_maid():
        try:
            if plugin.config_store is None:
                return _err("配置存储尚未初始化", 500)
            body = await _json_body()
            maid_id = str(body.get("id") or "").strip()
            if not maid_id:
                return _err("缺少女仆 ID")
            deleted = await plugin.config_store.delete_maid(maid_id)
            if not deleted:
                return _err(f"未找到女仆: {maid_id}", 404)
            plugin._refresh_runtime_config()
            return _ok(
                {
                    "maids": [m.to_dict() for m in plugin.config_store.list_maids()],
                    "settings": plugin.maid_mode_config.to_settings_dict(),
                }
            )
        except Exception as exc:
            logger.error("[MaidAgent] delete_maid API 错误: %s", exc, exc_info=True)
            return _err(f"删除女仆失败: {exc}", 500)

    async def api_save_settings():
        try:
            if plugin.config_store is None:
                return _err("配置存储尚未初始化", 500)
            body = await _json_body()
            settings_patch = (
                body.get("settings") if isinstance(body.get("settings"), dict) else body
            )
            await plugin.config_store.update_settings(settings_patch)
            plugin._refresh_runtime_config()
            return _ok(
                {
                    "settings": plugin.maid_mode_config.to_settings_dict(),
                    "maids": [m.to_dict() for m in plugin.config_store.list_maids()],
                }
            )
        except Exception as exc:
            logger.error("[MaidAgent] save_settings API 错误: %s", exc, exc_info=True)
            return _err(f"保存全局配置失败: {exc}", 500)

    async def api_monitor():
        try:
            limit_raw = _query_arg("limit", "50")
            try:
                limit = max(1, min(200, int(limit_raw)))
            except ValueError:
                limit = 50

            active = await plugin.background_tasks.list_active()
            recent = await plugin.background_tasks.list_recent(limit=25)

            active_serialized: list[dict[str, Any]] = []
            for task in active:
                item = _serialize_task(task)
                if task.kind == "batch":
                    batch = await plugin.batch_registry.get_batch(task.task_id)
                    if batch is not None:
                        item["batch_items"] = [
                            {
                                "item_id": bi.item_id,
                                "agent_name": bi.agent_name,
                                "maid_request": bi.maid_request,
                                "session_id": bi.session_id,
                                "status": bi.status,
                                "last_assistant_output": bi.last_assistant_output,
                                "result": bi.result,
                                "error": bi.error,
                            }
                            for bi in batch.items
                        ]
                active_serialized.append(item)

            sessions = (
                await plugin.session_store.list_recent_sessions(limit=limit)
                if plugin.session_store is not None
                else []
            )
            return _ok(
                {
                    "active_tasks": active_serialized,
                    "recent_tasks": [_serialize_task(t) for t in recent],
                    "sessions": sessions,
                }
            )
        except Exception as exc:
            logger.error("[MaidAgent] monitor API 错误: %s", exc, exc_info=True)
            return _err(f"读取运行状态失败: {exc}", 500)

    async def api_stop_task():
        try:
            body = await _json_body()
            umo = str(body.get("unified_msg_origin") or "").strip()
            if not umo:
                return _err("缺少 unified_msg_origin")
            current = await plugin.background_tasks.get_active_by_umo(umo)
            if current is None:
                return _err("该会话当前没有运行中的女仆任务", 404)

            if current.kind == "batch":
                await plugin.batch_registry.request_stop(current.task_id)
                plugin._stop_requested_batch_ids.add(current.task_id)
                for runner in list(
                    (plugin._batch_runners_by_batch_id.get(current.task_id) or {}).values()
                ):
                    with contextlib.suppress(Exception):
                        runner.request_stop()
            else:
                runner = plugin._background_runners_by_umo.get(umo)
                if runner is not None:
                    runner_event = plugin._background_runner_events_by_runner_id.get(id(runner))
                    if runner_event is not None:
                        runner_event.set_extra("agent_stop_requested", True)
                    with contextlib.suppress(Exception):
                        runner.request_stop()
                else:
                    with contextlib.suppress(Exception):
                        active_event_registry.request_agent_stop_all(umo)

            await plugin.background_tasks.update_progress(
                current.task_id,
                "已从 WebUI 管理台请求停止任务，等待当前步骤收尾。",
            )
            return _ok({"stopped_task_id": current.task_id})
        except Exception as exc:
            logger.error("[MaidAgent] stop_task API 错误: %s", exc, exc_info=True)
            return _err(f"停止任务失败: {exc}", 500)

    async def api_trace_detail(session_id: str = ""):
        try:
            sid = (session_id or _query_arg("session_id", "")).strip()
            if not sid:
                return _err("缺少 session_id")
            if plugin.session_store is None:
                return _err("会话存储尚未初始化", 500)
            session = await plugin.session_store.load_session(sid)
            if session is None:
                return _err("未找到该工作记录或已被清理", 404)

            maid_profile = (
                plugin.config_store.find_maid(session.agent_name)
                if plugin.config_store is not None
                else None
            )
            entries = serialize_maid_trace_entries(
                session,
                plugin.maid_mode_config,
                maid_display_name=(maid_profile.display_name if maid_profile else ""),
            )
            return _ok(
                {
                    "session": {
                        "session_id": session.session_id,
                        "unified_msg_origin": session.unified_msg_origin,
                        "agent_name": session.agent_name,
                        "maid_display_name": (
                            maid_profile.display_name if maid_profile else session.agent_name
                        ),
                        "status": session.status,
                        "created_at": session.created_at,
                        "updated_at": session.updated_at,
                        "last_maid_request": session.last_maid_request,
                        "last_agent_result": session.last_agent_result,
                        "message_count": len(session.messages),
                    },
                    "entries": entries,
                }
            )
        except Exception as exc:
            logger.error("[MaidAgent] trace_detail API 错误: %s", exc, exc_info=True)
            return _err(f"读取工作记录详情失败: {exc}", 500)

    async def api_delete_session():
        try:
            if plugin.session_store is None:
                return _err("会话存储尚未初始化", 500)
            body = await _json_body()
            sid = str(body.get("session_id") or "").strip()
            if not sid:
                return _err("缺少 session_id")
            removed = await plugin.session_store.delete_session_file(sid)
            if not removed:
                return _err("未找到对应的会话记录文件", 404)
            return _ok({"deleted": sid})
        except Exception as exc:
            logger.error("[MaidAgent] delete_session API 错误: %s", exc, exc_info=True)
            return _err(f"删除记录失败: {exc}", 500)

    async def api_clear_sessions():
        try:
            if plugin.session_store is None:
                return _err("会话存储尚未初始化", 500)
            count = await plugin.session_store.clear_closed_sessions()
            return _ok({"cleared_count": count})
        except Exception as exc:
            logger.error("[MaidAgent] clear_sessions API 错误: %s", exc, exc_info=True)
            return _err(f"清理历史记录失败: {exc}", 500)

    routes = (
        ("bootstrap", api_bootstrap, ["GET"], "Get Maid Agent WebUI bootstrap state"),
        ("maids/save", api_save_maid, ["POST"], "Create or update a maid profile"),
        ("maids/batch-save", api_batch_save_maids, ["POST"], "Batch save maid profiles"),
        ("maids/delete", api_delete_maid, ["POST"], "Delete a maid profile"),
        ("settings/save", api_save_settings, ["POST"], "Update global Maid Agent settings"),
        ("monitor", api_monitor, ["GET"], "Get live tasks and recent maid sessions"),
        ("monitor/stop", api_stop_task, ["POST"], "Stop an active background maid task"),
        ("trace", api_trace_detail, ["GET"], "Get maid trace detail by query session_id"),
        ("trace/<session_id>", api_trace_detail, ["GET"], "Get maid trace detail"),
        ("sessions/delete", api_delete_session, ["POST"], "Delete a maid trace session"),
        ("sessions/clear", api_clear_sessions, ["POST"], "Clear closed maid trace sessions"),
    )
    for subpath, handler, methods, desc in routes:
        ctx.register_web_api(f"/{PLUGIN_NAME}/{subpath}", handler, methods, desc)
