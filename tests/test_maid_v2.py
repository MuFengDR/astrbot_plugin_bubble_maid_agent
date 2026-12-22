from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

PLUGIN_DIR = Path(__file__).resolve().parents[1]
PLUGINS_PARENT = PLUGIN_DIR.parent
if str(PLUGINS_PARENT) not in sys.path:
    sys.path.insert(0, str(PLUGINS_PARENT))

from astrbot_plugin_bubble_maid_agent.background_registry import (  # noqa: E402
    MaidBackgroundTaskRegistry,
)
from astrbot_plugin_bubble_maid_agent.config import MaidConfigStore  # noqa: E402
from astrbot_plugin_bubble_maid_agent.constants import (  # noqa: E402
    INTERNAL_EXCLUDED_TOOL_NAMES,
)
from astrbot_plugin_bubble_maid_agent.tool_catalog import (  # noqa: E402
    build_toolset_for_names,
    discover_builtin_tools,
    list_all_catalog_tools,
)
from astrbot_plugin_bubble_maid_agent.web_api import (  # noqa: E402
    _collect_importable_personas,
    _extract_persona_tools,
)

from astrbot.core.agent.tool import FunctionTool, ToolSet  # noqa: E402


class _DummyTool(FunctionTool):
    def __init__(self, name: str):
        super().__init__(
            name=name,
            description="dummy tool",
            parameters={"type": "object", "properties": {}},
        )

    async def call(self, *_args, **_kwargs):
        return f"called:{self.name}"


class _FakeToolManager:
    def __init__(self, tools: list[FunctionTool]):
        self.func_list = list(tools)

    def get_full_tool_set(self) -> ToolSet:
        return ToolSet(list(self.func_list))

    def get_func(self, name: str):
        return next((t for t in self.func_list if t.name == name), None)


def _make_context(tools=None, personas=None):
    cfg: dict[str, Any] = {
        "provider_settings": {
            "computer_use_runtime": "local",
            "websearch_provider": "tavily",
        },
        "websearch_tavily_key": ["tvly-test"],
        "timezone": "Asia/Shanghai",
    }
    mgr = _FakeToolManager(tools or [])

    async def _get_all_personas():
        return list(personas or [])

    return SimpleNamespace(
        get_config=lambda *_a, **_k: cfg,
        get_llm_tool_manager=lambda: mgr,
        get_all_stars=lambda: [],
        persona_manager=SimpleNamespace(get_all_personas=_get_all_personas),
    )


@pytest.mark.asyncio
async def test_config_store_fresh_init_and_crud(tmp_path: Path):
    plugin_cfg = {"enabled": True, "hide_native_tools": True}
    store = MaidConfigStore(plugin_cfg, data_dir=tmp_path)

    # Fresh init must not import anything automatically
    assert store.list_maids() == []
    with pytest.raises(ValueError):
        store.resolve_maid("anyone")

    await store.upsert_maid(
        {
            "id": "researcher",
            "display_name": "Researcher",
            "tool_mode": "selected",
            "tools": ["web_search_tavily", "call_maid", "spawn_agent"],
        }
    )
    await store.upsert_maid(
        {"id": "coder", "tool_mode": "selected", "tools": ["astrbot_execute_python"]}
    )

    reloaded = MaidConfigStore(plugin_cfg, data_dir=tmp_path)
    assert [m.id for m in reloaded.list_maids()] == ["researcher", "coder"]
    assert reloaded.resolve_maid("CODER").id == "coder"
    assert reloaded.resolve_maid("missing").id == "researcher"
    researcher = reloaded.find_maid("researcher")
    assert researcher is not None
    assert researcher.effective_tools_spec() is not None

    cfg = await reloaded.update_settings({"session_timeout_minutes": 45})
    assert cfg.session_timeout_minutes == 45

    assert await reloaded.delete_maid("researcher") is True
    assert reloaded.resolve_maid("").id == "coder"


@pytest.mark.asyncio
async def test_duplicate_create_preserves_profile(tmp_path: Path):
    store = MaidConfigStore(data_dir=tmp_path)
    original = await store.upsert_maid(
        {"id": "Alpha", "system_prompt": "Keep", "tools": ["search"]}
    )
    with pytest.raises(ValueError, match="已存在"):
        await store.upsert_maid({"id": "alpha", "tools": []})

    assert MaidConfigStore(data_dir=tmp_path).list_maids() == [original]
    edited = await store.upsert_maid({**original.to_dict(), "id": "alpha"}, original_id="Alpha")
    assert store.list_maids() == [edited]


@pytest.mark.asyncio
async def test_stale_matrix_cannot_remove_imported_maid(tmp_path: Path):
    store = MaidConfigStore(data_dir=tmp_path)
    first = await store.upsert_maid({"id": "alpha"})
    matrix = [{**first.to_dict(), "tools": ["search"]}]
    await store.replace_all_maids([first.to_dict(), {"id": "beta"}])
    with pytest.raises(ValueError):
        await store.replace_all_maids(matrix)
    saved = MaidConfigStore(data_dir=tmp_path).list_maids()
    assert [m.id for m in saved] == ["alpha", "beta"]
    assert saved[0].tools == []


@pytest.mark.asyncio
async def test_stale_profile_and_matrix_cannot_undo_newer_edits(tmp_path: Path):
    store = MaidConfigStore(data_dir=tmp_path)
    first = await store.upsert_maid({"id": "alpha"})
    other = await store.upsert_maid({"id": "beta"})
    stale = first.to_dict()
    matrix = [{**stale, "tools": ["search"]}, other.to_dict()]
    saved = await store.replace_all_maids(matrix)
    assert saved[1].updated_at == other.updated_at
    with pytest.raises(ValueError):
        await store.upsert_maid({**stale, "system_prompt": "Late edit"}, original_id="alpha")

    edited = await store.upsert_maid(
        {**saved[0].to_dict(), "system_prompt": "Keep"}, original_id="alpha"
    )
    with pytest.raises(ValueError):
        await store.replace_all_maids([{**saved[0].to_dict(), "tools": []}, other.to_dict()])
    assert MaidConfigStore(data_dir=tmp_path).list_maids() == [edited, other]


def test_tool_catalog_builtin_and_disjoint_toolsets():
    ctx = _make_context(
        [_DummyTool("plugin_weather"), _DummyTool("call_maid"), _DummyTool("spawn_agent")]
    )
    builtins = discover_builtin_tools(ctx)
    assert builtins, "builtin system tools should be discovered"
    for name in INTERNAL_EXCLUDED_TOOL_NAMES:
        assert name not in builtins

    catalog_names = {e.name for e in list_all_catalog_tools(ctx)}
    assert "plugin_weather" in catalog_names
    assert "call_maid" not in catalog_names
    assert "spawn_agent" not in catalog_names

    builtin_names = sorted(builtins)
    first, second = builtin_names[0], builtin_names[-1]
    set_a = build_toolset_for_names(ctx, ["plugin_weather", first])
    set_b = build_toolset_for_names(ctx, [second])
    assert build_toolset_for_names(ctx, []) is None
    assert {t.name for t in set_a.tools} == {"plugin_weather", first}
    assert {t.name for t in set_b.tools} == {second}


@pytest.mark.asyncio
async def test_persona_import_supports_legacy_and_group_selection():
    ctx = _make_context([_DummyTool("plugin_calendar")])

    assert _extract_persona_tools(None, ctx) == ("all", [])
    assert _extract_persona_tools([], ctx) == ("none", [])
    assert _extract_persona_tools(["a_tool", "call_maid"], ctx) == (
        "selected",
        ["a_tool"],
    )
    mode, names = _extract_persona_tools(
        [{"kind": "tool", "source": "plugin", "source_id": "x", "items": ["plugin_calendar"]}],
        ctx,
    )
    assert mode == "selected"
    assert "plugin_calendar" in names

    ctx.persona_manager = SimpleNamespace(
        get_all_personas=_async_return(
            [
                SimpleNamespace(
                    persona_id="p1",
                    system_prompt="hello",
                    tools=["plugin_calendar"],
                    begin_dialogs=[],
                )
            ]
        )
    )
    items = await _collect_importable_personas(SimpleNamespace(context=ctx))
    assert items[0]["persona_id"] == "p1"
    assert items[0]["tools"] == ["plugin_calendar"]


def _async_return(value):
    async def _inner():
        return value

    return _inner


def test_metadata_page_declaration():
    metadata = yaml.safe_load((PLUGIN_DIR / "metadata.yaml").read_text(encoding="utf-8"))
    pages = metadata.get("pages")
    assert isinstance(pages, list) and pages[0]["name"] == "console"
    assert (PLUGIN_DIR / "pages" / "console" / "index.html").is_file()
    try:
        from astrbot.core.message.interactive_ui import ViewSpec
    except ImportError:
        return
    ViewSpec.model_validate(pages[0])


@pytest.mark.asyncio
async def test_background_registry_keeps_recent_history():
    registry = MaidBackgroundTaskRegistry()
    info = await registry.create_task(
        unified_msg_origin="umo",
        sender_id="u",
        agent_name="researcher",
        maid_request="search",
    )
    await registry.finish(info.task_id, status="done", result="ok")
    recent = await registry.list_recent()
    assert [t.task_id for t in recent] == [info.task_id]
    assert await registry.list_active() == []
