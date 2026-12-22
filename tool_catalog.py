"""
代理女仆插件 - 全版本系统工具/插件工具/MCP 工具发现与独立挂载目录

无需修改 AstrBot 本体代码，即可枚举并实例化 AstrBot v4.20 ~ v4.26+ 的：
1. 系统内置工具（联网搜索、代码执行/文件读写/沙盒/CUA、定时任务、知识库检索、主动消息与群历史）
2. 已安装插件注册的 LLM 工具
3. 已连接 MCP 服务提供的工具
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any

from astrbot.api import logger
from astrbot.core.agent.handoff import HandoffTool
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.star import star_map

from .constants import INTERNAL_EXCLUDED_TOOL_NAMES

if TYPE_CHECKING:
    from astrbot.api.star import Context


@dataclass(slots=True)
class CatalogToolEntry:
    name: str
    description: str
    parameters: dict[str, Any]
    active: bool
    origin: str  # "builtin" | "plugin" | "mcp" | "other"
    origin_name: str
    origin_display_name: str
    category: str
    config_ready: bool
    config_hint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            "active": self.active,
            "origin": self.origin,
            "origin_name": self.origin_name,
            "origin_display_name": self.origin_display_name,
            "category": self.category,
            "config_ready": self.config_ready,
            "config_hint": self.config_hint,
        }


# Cross-version builtin tool class specs (prefer astr_agent_runtime.tools, fall back to core.tools)
_BUILTIN_CLASS_SPECS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    # Web Search & Extraction
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "TavilyWebSearchTool",
        "联网搜索",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "TavilyExtractWebPageTool",
        "联网搜索",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "BochaWebSearchTool",
        "联网搜索",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "BraveWebSearchTool",
        "联网搜索",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "FirecrawlWebSearchTool",
        "联网搜索",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "FirecrawlExtractWebPageTool",
        "联网搜索",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.web_search_tools",
            "astrbot.core.tools.web_search_tools",
        ),
        "BaiduWebSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "ExaWebSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "ExaGetContentsTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "AnySearchWebSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "DeepSeekWebSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "DeepSeekFetchWebPageTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "SerpApiWebSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "SerpApiNewsSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "SerpApiImageSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "SerpApiFinanceSearchTool",
        "联网搜索",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.web_search_tools",),
        "SerpApiScholarSearchTool",
        "联网搜索",
    ),
    # Cron / Knowledge Base / Messaging
    (
        (
            "astrbot.core.astr_agent_runtime.tools.cron_tools",
            "astrbot.core.tools.cron_tools",
        ),
        "FutureTaskTool",
        "系统能力",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.knowledge_base_tools",
            "astrbot.core.tools.knowledge_base_tools",
        ),
        "KnowledgeBaseQueryTool",
        "知识库",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.message_tools",
            "astrbot.core.tools.message_tools",
        ),
        "SendMessageToUserTool",
        "消息与会话",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.message_tools",),
        "GetGroupMessageHistoryTool",
        "消息与会话",
    ),
    # Computer Use / File / Shell / Python / Browser / CUA
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "ExecuteShellTool",
        "代码与终端",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.computer_tools",),
        "ShellSessionTool",
        "代码与终端",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "PythonTool",
        "代码与终端",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "FileReadTool",
        "文件操作",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "FileWriteTool",
        "文件操作",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "FileEditTool",
        "文件操作",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "GrepTool",
        "文件操作",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "FileUploadTool",
        "沙盒与浏览器",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "FileDownloadTool",
        "沙盒与浏览器",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.computer_tools",),
        "BrowserExecTool",
        "沙盒与浏览器",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.computer_tools",),
        "BrowserBatchExecTool",
        "沙盒与浏览器",
    ),
    (
        ("astrbot.core.astr_agent_runtime.tools.computer_tools",),
        "RunBrowserSkillTool",
        "沙盒与浏览器",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "CuaScreenshotTool",
        "桌面控制 (CUA)",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "CuaMouseClickTool",
        "桌面控制 (CUA)",
    ),
    (
        (
            "astrbot.core.astr_agent_runtime.tools.computer_tools",
            "astrbot.core.tools.computer_tools",
        ),
        "CuaKeyboardTypeTool",
        "桌面控制 (CUA)",
    ),
)


def _try_import_class(module_paths: tuple[str, ...], class_name: str) -> type[FunctionTool] | None:
    for mod_path in module_paths:
        try:
            mod = import_module(mod_path)
            cls = getattr(mod, class_name, None)
            if isinstance(cls, type) and issubclass(cls, FunctionTool):
                return cls
        except Exception:
            continue
    return None


def _is_excluded_tool(tool: FunctionTool) -> bool:
    name = str(getattr(tool, "name", "") or "").strip()
    if not name:
        return True
    if name in INTERNAL_EXCLUDED_TOOL_NAMES:
        return True
    if isinstance(tool, HandoffTool) or name.startswith("transfer_to_"):
        return True
    mod_path = str(getattr(tool, "handler_module_path", "") or "")
    return mod_path in {
        "core.subagent_orchestrator",
        "astrbot.core.astr_agent_runtime.main_agent.subagent",
    }


def _resolve_runtime_settings(context: Context, umo: str | None = None) -> tuple[dict, dict]:
    try:
        cfg = context.get_config(umo=umo)
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    provider_settings = cfg.get("provider_settings", {})
    if not isinstance(provider_settings, dict):
        provider_settings = {}
    return cfg, provider_settings


def _instantiate_runtime_aware_builtin_tool(
    tool_name: str,
    fallback_tool: FunctionTool,
    runtime: str,
    tool_mgr: Any = None,
) -> FunctionTool:
    """针对执行环境（local / sandbox）自动选择对应的 Shell 和 Python 工具实现。"""
    if tool_name == "astrbot_execute_shell" and runtime == "local":
        local_shell_cls = _try_import_class(
            ("astrbot.core.astr_agent_runtime.tools.computer_tools",),
            "LocalExecuteShellTool",
        )
        if local_shell_cls is not None:
            return local_shell_cls()
    if tool_name == "astrbot_execute_python":
        target_cls_name = "PythonTool" if runtime == "sandbox" else "LocalPythonTool"
        cls = _try_import_class(
            (
                "astrbot.core.astr_agent_runtime.tools.computer_tools",
                "astrbot.core.tools.computer_tools",
            ),
            target_cls_name,
        )
        if cls is not None:
            if tool_mgr is not None and hasattr(tool_mgr, "get_builtin_tool"):
                try:
                    return tool_mgr.get_builtin_tool(cls)
                except Exception:
                    pass
            return cls()
    return fallback_tool


def discover_builtin_tools(
    context: Context,
    umo: str | None = None,
) -> dict[str, tuple[FunctionTool, str]]:
    """返回所有可用系统内置工具：{tool_name: (tool_instance, category)}。"""
    _, provider_settings = _resolve_runtime_settings(context, umo)
    runtime = str(provider_settings.get("computer_use_runtime", "local") or "local").lower()
    tool_mgr = context.get_llm_tool_manager()

    discovered: dict[str, tuple[FunctionTool, str]] = {}

    # 1. Backward compatibility with iter_builtin_tools() when available
    iter_builtin = getattr(tool_mgr, "iter_builtin_tools", None)
    if callable(iter_builtin):
        try:
            for tool in iter_builtin():
                if not isinstance(tool, FunctionTool) or _is_excluded_tool(tool):
                    continue
                discovered[tool.name] = (tool, _guess_builtin_category(tool.name))
        except Exception as exc:
            logger.debug("[MaidAgent] iter_builtin_tools 调用跳过: %s", exc)

    # 2. Cross-version class discovery (covers all builtin system tools in v4.26+ after registry removal)
    for mod_paths, cls_name, category in _BUILTIN_CLASS_SPECS:
        cls = _try_import_class(mod_paths, cls_name)
        if cls is None:
            continue
        try:
            instance = cls()
        except Exception as exc:
            logger.debug("[MaidAgent] 实例化内置工具 %s 失败: %s", cls_name, exc)
            continue
        if _is_excluded_tool(instance):
            continue
        adapted = _instantiate_runtime_aware_builtin_tool(
            instance.name,
            instance,
            runtime,
            tool_mgr=tool_mgr,
        )
        discovered[adapted.name] = (adapted, category)

    return discovered


def _guess_builtin_category(tool_name: str) -> str:
    if (
        "search" in tool_name
        or "extract_web" in tool_name
        or "fetch_web" in tool_name
        or "exa_" in tool_name
    ):
        return "联网搜索"
    if "file_" in tool_name or "grep" in tool_name:
        return "文件操作"
    if "shell" in tool_name or "python" in tool_name:
        return "代码与终端"
    if "cua_" in tool_name:
        return "桌面控制 (CUA)"
    if "browser" in tool_name:
        return "沙盒与浏览器"
    if "kb_" in tool_name:
        return "知识库"
    if "message" in tool_name:
        return "消息与会话"
    return "系统能力"


def _evaluate_builtin_readiness(
    tool_name: str,
    cfg: dict[str, Any],
    provider_settings: dict[str, Any],
) -> tuple[bool, str]:
    """检查系统工具在当前 AstrBot 配置下是否满足运行前置条件（如 API Key 或环境开关）。

    注意：即便 AstrBot 全局未勾选 `web_search` 开关，只要填了对应 API Key，女仆挂载后即可直接调用！
    """
    runtime = str(provider_settings.get("computer_use_runtime", "none") or "none").lower()

    key_checks: dict[str, tuple[str, str]] = {
        "web_search_tavily": ("websearch_tavily_key", "需在 AstrBot 配置 Tavily API Key"),
        "tavily_extract_web_page": ("websearch_tavily_key", "需在 AstrBot 配置 Tavily API Key"),
        "web_search_bocha": ("websearch_bocha_key", "需在 AstrBot 配置 Bocha API Key"),
        "web_search_brave": ("websearch_brave_key", "需在 AstrBot 配置 Brave API Key"),
        "web_search_firecrawl": ("websearch_firecrawl_key", "需在 AstrBot 配置 Firecrawl API Key"),
        "firecrawl_extract_web_page": (
            "websearch_firecrawl_key",
            "需在 AstrBot 配置 Firecrawl API Key",
        ),
        "web_search_baidu": (
            "websearch_baidu_app_builder_key",
            "需在 AstrBot 配置百度智能搜索 Key",
        ),
        "web_search_exa": ("websearch_exa_key", "需在 AstrBot 配置 Exa API Key"),
        "exa_get_contents": ("websearch_exa_key", "需在 AstrBot 配置 Exa API Key"),
        "web_search_deepseek": ("websearch_deepseek_key", "需在 AstrBot 配置 DeepSeek Key"),
        "deepseek_fetch_web_page": ("websearch_deepseek_key", "需在 AstrBot 配置 DeepSeek Key"),
        "web_search_serpapi": ("websearch_serpapi_key", "需在 AstrBot 配置 SerpApi Key"),
        "news_search_serpapi": ("websearch_serpapi_key", "需在 AstrBot 配置 SerpApi Key"),
        "image_search_serpapi": ("websearch_serpapi_key", "需在 AstrBot 配置 SerpApi Key"),
        "finance_search_serpapi": ("websearch_serpapi_key", "需在 AstrBot 配置 SerpApi Key"),
        "scholar_search_serpapi": ("websearch_serpapi_key", "需在 AstrBot 配置 SerpApi Key"),
    }
    if tool_name in key_checks:
        field_name, hint = key_checks[tool_name]
        val = provider_settings.get(field_name)
        has_key = bool(
            val
            and (any(str(x).strip() for x in val) if isinstance(val, list) else str(val).strip())
        )
        return (True, "API Key 已就绪") if has_key else (False, hint)

    if tool_name in {
        "astrbot_execute_shell",
        "astrbot_shell_session",
        "astrbot_execute_python",
        "astrbot_file_read_tool",
        "astrbot_file_write_tool",
        "astrbot_file_edit_tool",
        "astrbot_grep_tool",
    }:
        if runtime in {"local", "sandbox"}:
            return True, f"执行环境: {runtime}"
        return False, "当前 AstrBot Computer Use 运行环境为 none，调用时可能受限"

    if tool_name in {
        "astrbot_upload_file",
        "astrbot_download_file",
        "astrbot_browser_exec",
        "astrbot_browser_batch_exec",
        "astrbot_run_browser_skill",
        "astrbot_cua_screenshot",
        "astrbot_cua_mouse_click",
        "astrbot_cua_keyboard_type",
    }:
        if runtime == "sandbox":
            return True, "沙盒环境已启用"
        return False, "仅在 Computer Use 设为 sandbox 沙盒模式时可用"

    if tool_name == "astr_kb_search":
        kb_names = cfg.get("kb_names", [])
        if kb_names:
            return True, f"已关联 {len(kb_names)} 个知识库"
        return True, "按会话关联的知识库检索"

    if tool_name == "get_group_message_history":
        ltm = cfg.get("provider_ltm_settings", {})
        if isinstance(ltm, dict) and ltm.get("group_message_history_enable", False):
            return True, "群聊历史记录已开启"
        return False, "需在 AstrBot 开启群聊消息历史持久化"

    return True, "系统内置直连"


def list_all_catalog_tools(context: Context, umo: str | None = None) -> list[CatalogToolEntry]:
    """枚举全部可分配给女仆或主模型的工具（系统内置 + 插件工具 + MCP 工具）。"""
    cfg, provider_settings = _resolve_runtime_settings(context, umo)
    tool_mgr = context.get_llm_tool_manager()

    entries: list[CatalogToolEntry] = []
    seen_names: set[str] = set()

    # 1. Plugin and MCP tools (prefer registered active tools when names overlap)
    for tool in getattr(tool_mgr, "func_list", []) or []:
        if not isinstance(tool, FunctionTool) or _is_excluded_tool(tool):
            continue
        if tool.name in seen_names:
            continue

        is_builtin_fn = getattr(tool_mgr, "is_builtin_tool", None)
        if callable(is_builtin_fn):
            try:
                if is_builtin_fn(tool.name):
                    continue
            except Exception:
                pass

        if isinstance(tool, MCPTool):
            origin = "mcp"
            origin_name = str(getattr(tool, "mcp_server_name", "") or "MCP")
            origin_display = f"MCP: {origin_name}"
            category = f"MCP · {origin_name}"
        elif getattr(tool, "handler_module_path", None) and star_map.get(tool.handler_module_path):
            star = star_map[tool.handler_module_path]
            origin = "plugin"
            origin_name = str(star.name or "plugin")
            origin_display = str(star.display_name or star.name or "插件")
            category = f"插件 · {origin_display}"
        else:
            origin = "plugin"
            origin_name = "custom"
            origin_display = "扩展工具"
            category = "插件 · 其他扩展"

        active = bool(getattr(tool, "active", True))
        seen_names.add(tool.name)
        entries.append(
            CatalogToolEntry(
                name=tool.name,
                description=str(tool.description or "").strip(),
                parameters=tool.parameters if isinstance(tool.parameters, dict) else {},
                active=active,
                origin=origin,
                origin_name=origin_name,
                origin_display_name=origin_display,
                category=category,
                config_ready=active,
                config_hint="已启用" if active else "该工具在 AstrBot 全局工具管理中处于停用状态",
            )
        )

    # 2. Builtin system tools
    builtins = discover_builtin_tools(context, umo=umo)
    for name, (tool, sub_category) in sorted(
        builtins.items(), key=lambda item: (item[1][1], item[0])
    ):
        if name in seen_names:
            continue
        seen_names.add(name)
        ready, hint = _evaluate_builtin_readiness(name, cfg, provider_settings)
        entries.append(
            CatalogToolEntry(
                name=name,
                description=str(tool.description or "").strip(),
                parameters=tool.parameters if isinstance(tool.parameters, dict) else {},
                active=True,
                origin="builtin",
                origin_name="astrbot_builtin",
                origin_display_name="AstrBot 系统工具",
                category=f"系统 · {sub_category}",
                config_ready=ready,
                config_hint=hint,
            )
        )

    return entries


def build_toolset_for_names(
    context: Context,
    tools_spec: list[str] | None,
    *,
    umo: str | None = None,
) -> ToolSet | None:
    """根据女仆或主模型的工具列表构建可执行 ToolSet（直接支持系统内置工具、插件工具与 MCP 工具）。

    - tools_spec is None: 挂载全部已激活的插件/MCP工具 + 当前环境就绪的系统内置工具
    - tools_spec == []: 不挂载任何工具（仅保留虚拟工作间协议工具）
    - tools_spec == [...]: 精确挂载指定名称的工具（含系统内置工具，无需改 AstrBot 本体）
    """
    if tools_spec is not None and len(tools_spec) == 0:
        return None

    cfg, provider_settings = _resolve_runtime_settings(context, umo)
    tool_mgr = context.get_llm_tool_manager()

    # Retrieve permission-wrapped registered tools (compatible with v4.26+ get_full_tool_set wrapper)
    registered_map: dict[str, FunctionTool] = {}
    try:
        full_set = tool_mgr.get_full_tool_set()
        for tool in getattr(full_set, "tools", []) or []:
            if not _is_excluded_tool(tool) and getattr(tool, "active", True):
                registered_map[tool.name] = tool
    except Exception:
        for tool in getattr(tool_mgr, "func_list", []) or []:
            if not _is_excluded_tool(tool) and getattr(tool, "active", True):
                registered_map[tool.name] = tool

    builtin_map = discover_builtin_tools(context, umo=umo)

    toolset = ToolSet()
    if tools_spec is None:
        for tool in registered_map.values():
            toolset.add_tool(tool)
        for name, (b_tool, _) in builtin_map.items():
            if name in registered_map:
                continue
            ready, _ = _evaluate_builtin_readiness(name, cfg, provider_settings)
            if ready:
                toolset.add_tool(b_tool)
        return None if toolset.empty() else toolset

    for raw_name in tools_spec:
        name = str(raw_name or "").strip()
        if not name or name in INTERNAL_EXCLUDED_TOOL_NAMES:
            continue
        if name in registered_map:
            toolset.add_tool(registered_map[name])
            continue
        if name in builtin_map:
            toolset.add_tool(builtin_map[name][0])
            continue
        # Fall back to looking up the tool by name from tool_mgr
        fallback = tool_mgr.get_func(name)
        if (
            fallback is not None
            and not _is_excluded_tool(fallback)
            and getattr(fallback, "active", True)
        ):
            toolset.add_tool(fallback)

    return None if toolset.empty() else toolset
