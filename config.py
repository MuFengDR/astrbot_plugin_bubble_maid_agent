"""
泡泡代理女仆插件 - 独立女仆人设与高级配置存储层

不再依赖 AstrBot 自身的 subagent_orchestrator，完全独立持久化在插件数据目录中，
并兼容旧版 `_conf_schema.json` 配置字段。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.star import StarTools

from .constants import DEFAULT_MAID_AGENT_NAME, PLUGIN_DATA_DIR_NAME

UTC = timezone.utc

DEFAULT_SESSION_TIMEOUT_MINUTES = 20
DEFAULT_MAX_MAID_ROUNDS = 8
DEFAULT_EXTERNAL_RESULT_TIMEOUT_SECONDS = 300
DEFAULT_DELIVERED_LINGER_SECONDS = 180
DEFAULT_SUPPLEMENT_DEBOUNCE_SECONDS = 5
DEFAULT_MAX_SUPPLEMENT_MESSAGES = 3

DEFAULT_DISPATCH_PROMPT_TEMPLATE = (
    "{user_input_block}"
    "{maid_full_reply_block}"
    "{maid_request_block}"
    "你是为大小姐效力的专属代理女仆，擅长从大小姐的话语与上下文中理解真实意图并高效执行操作。"
    "请综合考虑大小姐与对方的对话，判断需要执行的具体任务："
    "如果大小姐误解了对方的需求，以对方的客观需求为准完成任务；"
    "如果大小姐明确拒绝了对方的请求，停止执行并向大小姐汇报结束；"
    "如果大小姐与对方的需求一致，结合两者要求准确完成任务。你的汇报对象是大小姐，不是对方。"
)

DEFAULT_MISTRESS_PROMPT_INJECTION = (
    "\n# Maid Delegation Rules\n"
    "- 当用户需求需要外部工具、资料获取、生图、文件处理、群管理或其他实际执行，而你无法直接完成时，通过 call_maid 委托合适的女仆。\n"
    "- 默认每次只委托一个女仆；如果已有女仆任务在运行，不要重复提交相同任务。\n"
    '- 如果女仆追问补充信息，你可以直接根据自己的理解答复女仆，也可以询问真实用户。最终通过 call_maid(action="steer") 答复女仆。\n'
    '- 如需查询女仆主动提交的工作进度，使用 call_maid(action="status")。\n'
    "- call_maid 返回最终女仆结果前，不要编造、猜测或抢先宣布任务成果。\n"
    "- 收到女仆最终或阶段性结果后，用你自己的人设自然转述给用户，不要暴露虚拟工作间、工具协议或技术细节。\n"
)

DEFAULT_MAID_PROTOCOL_PROMPT_INJECTION = (
    "\n## Virtual Maid Workspace Protocol\n"
    "你正在虚拟工作间里为大小姐工作。你需要完成大小姐的任务，并使用 finish_maid 提交结果。"
    "由于虚拟工作间机制，你不能通过普通文本直接与大小姐对话；普通文本只会作为内部工作日志记录。"
    "任务成果只有通过 finish_maid 才会交付给大小姐。\n"
    '如果任务失败，调用 finish_maid(status="failed")，并在 result_text 中说明原因。\n'
    '如果任务只是阶段性完成，调用 finish_maid(status="partial")，并提交当前阶段结果。\n'
    '如果任务全部完成，调用 finish_maid(status="completed")，并提交最终结果。\n'
    "如果需要大小姐补充信息或决策，调用 ask_mistress。\n"
    "长耗时任务可以使用 report_maid_progress 更新内部进度；该进度不会直接发送给用户，也不能代替任务交付。\n"
    "当异步工具返回“已提交”“排队中”“运行中”“pending”“后台处理中”等未完成状态时，不要调用 finish_maid，"
    "必须调用 wait_for_maid_result，把控制权交还给协调器，等待虚拟工作间收到外部工具结果。\n"
    "图片、视频、音频、文档等非文本产物，必须将本地路径或 URL 放入 finish_maid 的 attachments 参数。\n"
)

DEFAULT_EXTERNAL_RESULT_MESSAGE_TEMPLATE = (
    "【虚拟工作间收到外部工具输出】\n"
    "以下内容是你之前调用的工具或后台任务发送到虚拟会话的结果。\n"
    "请判断它是否解决了大小姐的委托：\n"
    "- 如果任务已经完成，调用 finish_maid，并把可交付的完整文本写入 result_text，附件写入 attachments。\n"
    '- 如果只是阶段性结果但任务仍可继续，请继续完成任务，不要立即调用 finish_maid(status="partial")，最终将完整结果一次性交付。\n'
    '- 只有当当前阶段结果本身具有独立交付价值，或任务暂时无法继续时，才调用 finish_maid(status="partial")，并在 result_text 中说明当前阶段产物。\n'
    "- 如果需要大小姐确认，调用 ask_mistress。\n"
    "- 如果外部结果仍显示未完成或仍在后台执行，调用 wait_for_maid_result 继续等待，不要主动查询状态。\n\n"
    "【消息文本】\n{message_text}\n\n"
    "【附件】\n{attachments_block}"
)

DEFAULT_MISTRESS_FOLLOW_UP_TEMPLATE = (
    "以下是女仆交回的任务结果。请用你自己的人设告知真实用户。"
    "不要暴露虚拟工作间、内部工具名称、session、task_id 等技术细节。"
    "如果有附件或图片，它们会随你的回复一起发送。"
)

_MAID_ID_RE = re.compile(r"^[a-zA-Z0-9_\-\u4e00-\u9fff]{1,64}$")


def _utcnow_iso(previous: str = "") -> str:
    now = datetime.now(UTC)
    # Consecutive saves can share a clock tick on Windows.
    if previous:
        try:
            last = datetime.fromisoformat(previous)
        except ValueError:
            pass
        else:
            if last.tzinfo is not None and last >= now:
                now = last + timedelta(microseconds=1)
    return now.isoformat()


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off", ""}:
            return False
    return default


def _parse_int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def _parse_text(value: Any, default: str) -> str:
    text = str(value if value is not None else default)
    return text if text.strip() else default


def _normalize_string_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        val = str(item or "").strip()
        if not val:
            continue
        key = val.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(val)
    return result


@dataclass(slots=True)
class MaidProfile:
    """独立女仆人设与工具配置"""

    id: str
    display_name: str = ""
    enabled: bool = True
    public_description: str = ""
    system_prompt: str = ""
    provider_id: str = ""
    tool_mode: str = "selected"  # "selected" | "all" | "none"
    tools: list[str] = field(default_factory=list)
    begin_dialogs: list[str] = field(default_factory=list)
    avatar_uin: str = ""
    updated_at: str = field(default_factory=_utcnow_iso)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MaidProfile:
        maid_id = str(data.get("id") or data.get("name") or "").strip()
        if not maid_id:
            raise ValueError("女仆标识 ID 不能为空")
        if not _MAID_ID_RE.fullmatch(maid_id):
            raise ValueError(
                f"女仆标识 ID '{maid_id}' 格式非法（仅允许字母、数字、中文、下划线与连字符，长度 1~64）"
            )

        display_name = str(data.get("display_name") or "").strip() or maid_id
        enabled = _parse_bool(data.get("enabled", True), True)
        public_description = str(data.get("public_description") or "").strip()
        system_prompt = str(data.get("system_prompt") or "").strip()
        provider_id = str(data.get("provider_id") or "").strip()

        raw_mode = str(data.get("tool_mode") or "").strip().casefold()
        raw_tools = data.get("tools")
        if raw_mode in {"selected", "all", "none"}:
            tool_mode = raw_mode
        elif raw_tools is None and "tools" in data:
            tool_mode = "all"
        else:
            tool_mode = "selected"

        tools = _normalize_string_list(raw_tools)
        if tool_mode == "none":
            tools = []

        raw_dialogs = data.get("begin_dialogs", [])
        begin_dialogs: list[str] = []
        if isinstance(raw_dialogs, list):
            begin_dialogs = [str(item) for item in raw_dialogs if isinstance(item, str)]
            if len(begin_dialogs) % 2 != 0:
                begin_dialogs = begin_dialogs[:-1]

        avatar_uin = str(data.get("avatar_uin") or "").strip()
        updated_at = str(data.get("updated_at") or "").strip() or _utcnow_iso()

        return cls(
            id=maid_id,
            display_name=display_name,
            enabled=enabled,
            public_description=public_description,
            system_prompt=system_prompt,
            provider_id=provider_id,
            tool_mode=tool_mode,
            tools=tools,
            begin_dialogs=begin_dialogs,
            avatar_uin=avatar_uin,
            updated_at=updated_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name or self.id,
            "enabled": self.enabled,
            "public_description": self.public_description,
            "system_prompt": self.system_prompt,
            "provider_id": self.provider_id,
            "tool_mode": self.tool_mode,
            "tools": list(self.tools),
            "begin_dialogs": list(self.begin_dialogs),
            "avatar_uin": self.avatar_uin,
            "updated_at": self.updated_at,
        }

    def effective_tools_spec(self) -> list[str] | None:
        """返回调度器使用的工具列表规范：None 表示全部工具，[] 表示无工具，list[str] 表示指定工具。"""
        if self.tool_mode == "all":
            return None
        if self.tool_mode == "none":
            return []
        return list(self.tools)

    def processed_begin_dialogs(self) -> list[dict[str, Any]] | None:
        if not self.begin_dialogs or len(self.begin_dialogs) % 2 != 0:
            return None
        messages: list[dict[str, Any]] = []
        is_user = True
        for text in self.begin_dialogs:
            messages.append(
                {
                    "role": "user" if is_user else "assistant",
                    "content": text,
                }
            )
            is_user = not is_user
        return messages or None


@dataclass(slots=True)
class MaidModeConfig:
    enabled: bool = True
    default_agent_name: str = DEFAULT_MAID_AGENT_NAME
    allowed_agent_names: list[str] | None = None
    retained_tool_names: list[str] | None = None
    hide_native_tools: bool = True
    hide_transfer_tools: bool = True
    include_raw_user_input: bool = True
    session_enabled: bool = True
    log_raw_llm_io: bool = False
    session_timeout_minutes: int = DEFAULT_SESSION_TIMEOUT_MINUTES
    dispatch_prompt_template: str = DEFAULT_DISPATCH_PROMPT_TEMPLATE
    virtual_session_enabled: bool = True
    single_maid_only: bool = True
    max_maid_rounds: int = DEFAULT_MAX_MAID_ROUNDS
    external_result_timeout_seconds: int = DEFAULT_EXTERNAL_RESULT_TIMEOUT_SECONDS
    delivered_linger_seconds: int = DEFAULT_DELIVERED_LINGER_SECONDS
    supplement_debounce_seconds: int = DEFAULT_SUPPLEMENT_DEBOUNCE_SECONDS
    max_supplement_messages: int = DEFAULT_MAX_SUPPLEMENT_MESSAGES
    mistress_prompt_injection: str = DEFAULT_MISTRESS_PROMPT_INJECTION
    maid_protocol_prompt_injection: str = DEFAULT_MAID_PROTOCOL_PROMPT_INJECTION
    external_result_message_template: str = DEFAULT_EXTERNAL_RESULT_MESSAGE_TEMPLATE
    mistress_follow_up_template: str = DEFAULT_MISTRESS_FOLLOW_UP_TEMPLATE
    maid_trace_auto_send: bool = True
    maid_trace_show_reasoning: bool = False
    maid_trace_show_tool_calls: bool = False
    maid_trace_show_tool_results: bool = False
    maid_trace_mistress_name: str = "大小姐"
    maid_trace_mistress_uin: str = ""
    maid_trace_maid_name: str = ""
    maid_trace_maid_uin: str = ""

    def to_settings_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "default_agent_name": self.default_agent_name,
            "retained_tool_names": list(self.retained_tool_names or []),
            "hide_native_tools": self.hide_native_tools,
            "hide_transfer_tools": self.hide_transfer_tools,
            "include_raw_user_input": self.include_raw_user_input,
            "session_enabled": self.session_enabled,
            "log_raw_llm_io": self.log_raw_llm_io,
            "session_timeout_minutes": self.session_timeout_minutes,
            "dispatch_prompt_template": self.dispatch_prompt_template,
            "virtual_session_enabled": self.virtual_session_enabled,
            "single_maid_only": self.single_maid_only,
            "max_maid_rounds": self.max_maid_rounds,
            "external_result_timeout_seconds": self.external_result_timeout_seconds,
            "delivered_linger_seconds": self.delivered_linger_seconds,
            "supplement_debounce_seconds": self.supplement_debounce_seconds,
            "max_supplement_messages": self.max_supplement_messages,
            "mistress_prompt_injection": self.mistress_prompt_injection,
            "maid_protocol_prompt_injection": self.maid_protocol_prompt_injection,
            "external_result_message_template": self.external_result_message_template,
            "mistress_follow_up_template": self.mistress_follow_up_template,
            "maid_trace_auto_send": self.maid_trace_auto_send,
            "maid_trace_show_reasoning": self.maid_trace_show_reasoning,
            "maid_trace_show_tool_calls": self.maid_trace_show_tool_calls,
            "maid_trace_show_tool_results": self.maid_trace_show_tool_results,
            "maid_trace_mistress_name": self.maid_trace_mistress_name,
            "maid_trace_mistress_uin": self.maid_trace_mistress_uin,
            "maid_trace_maid_name": self.maid_trace_maid_name,
            "maid_trace_maid_uin": self.maid_trace_maid_uin,
        }


def load_maid_mode_config(
    config: Mapping[str, Any] | None = None,
    overlay: Mapping[str, Any] | None = None,
    maids: list[MaidProfile] | None = None,
) -> MaidModeConfig:
    """合并插件基础配置与独立 WebUI 存储配置。"""
    cfg: dict[str, Any] = {}
    if config:
        cfg.update(dict(config))
    if overlay:
        cfg.update({k: v for k, v in overlay.items() if v is not None})

    enabled = _parse_bool(cfg.get("enabled", True), True)

    default_agent_name = str(cfg.get("default_agent_name", "") or "").strip()
    enabled_maids = [m for m in (maids or []) if m.enabled]
    if maids is not None:
        if enabled_maids:
            if not any(m.id.casefold() == default_agent_name.casefold() for m in enabled_maids):
                default_agent_name = enabled_maids[0].id
        elif maids and not default_agent_name:
            default_agent_name = maids[0].id
        allowed_agent_names = [m.id for m in enabled_maids]
    else:
        if not default_agent_name:
            default_agent_name = DEFAULT_MAID_AGENT_NAME
        allowed_raw = cfg.get("allowed_agent_names", [default_agent_name])
        allowed_agent_names = _normalize_string_list(allowed_raw)
        if not any(
            item.casefold() == default_agent_name.casefold() for item in allowed_agent_names
        ):
            allowed_agent_names.append(default_agent_name)

    if not default_agent_name:
        default_agent_name = DEFAULT_MAID_AGENT_NAME

    retained_tool_names = _normalize_string_list(cfg.get("retained_tool_names", []))

    return MaidModeConfig(
        enabled=enabled,
        default_agent_name=default_agent_name,
        allowed_agent_names=allowed_agent_names,
        retained_tool_names=retained_tool_names,
        hide_native_tools=_parse_bool(cfg.get("hide_native_tools", True), True),
        hide_transfer_tools=_parse_bool(cfg.get("hide_transfer_tools", True), True),
        include_raw_user_input=_parse_bool(cfg.get("include_raw_user_input", True), True),
        session_enabled=_parse_bool(cfg.get("session_enabled", True), True),
        log_raw_llm_io=_parse_bool(cfg.get("log_raw_llm_io", False), False),
        session_timeout_minutes=_parse_int(
            cfg.get("session_timeout_minutes", DEFAULT_SESSION_TIMEOUT_MINUTES),
            DEFAULT_SESSION_TIMEOUT_MINUTES,
            minimum=1,
        ),
        dispatch_prompt_template=_parse_text(
            cfg.get("dispatch_prompt_template"),
            DEFAULT_DISPATCH_PROMPT_TEMPLATE,
        ),
        virtual_session_enabled=_parse_bool(cfg.get("virtual_session_enabled", True), True),
        single_maid_only=_parse_bool(cfg.get("single_maid_only", True), True),
        max_maid_rounds=_parse_int(
            cfg.get("max_maid_rounds", DEFAULT_MAX_MAID_ROUNDS),
            DEFAULT_MAX_MAID_ROUNDS,
            minimum=1,
        ),
        external_result_timeout_seconds=_parse_int(
            cfg.get("external_result_timeout_seconds", DEFAULT_EXTERNAL_RESULT_TIMEOUT_SECONDS),
            DEFAULT_EXTERNAL_RESULT_TIMEOUT_SECONDS,
            minimum=5,
        ),
        delivered_linger_seconds=_parse_int(
            cfg.get("delivered_linger_seconds", DEFAULT_DELIVERED_LINGER_SECONDS),
            DEFAULT_DELIVERED_LINGER_SECONDS,
            minimum=1,
        ),
        supplement_debounce_seconds=_parse_int(
            cfg.get("supplement_debounce_seconds", DEFAULT_SUPPLEMENT_DEBOUNCE_SECONDS),
            DEFAULT_SUPPLEMENT_DEBOUNCE_SECONDS,
            minimum=0,
        ),
        max_supplement_messages=_parse_int(
            cfg.get("max_supplement_messages", DEFAULT_MAX_SUPPLEMENT_MESSAGES),
            DEFAULT_MAX_SUPPLEMENT_MESSAGES,
            minimum=1,
        ),
        mistress_prompt_injection=_parse_text(
            cfg.get("mistress_prompt_injection"),
            DEFAULT_MISTRESS_PROMPT_INJECTION,
        ),
        maid_protocol_prompt_injection=_parse_text(
            cfg.get("maid_protocol_prompt_injection"),
            DEFAULT_MAID_PROTOCOL_PROMPT_INJECTION,
        ),
        external_result_message_template=_parse_text(
            cfg.get("external_result_message_template"),
            DEFAULT_EXTERNAL_RESULT_MESSAGE_TEMPLATE,
        ),
        mistress_follow_up_template=_parse_text(
            cfg.get("mistress_follow_up_template"),
            DEFAULT_MISTRESS_FOLLOW_UP_TEMPLATE,
        ),
        maid_trace_auto_send=_parse_bool(cfg.get("maid_trace_auto_send", True), True),
        maid_trace_show_reasoning=_parse_bool(cfg.get("maid_trace_show_reasoning", False), False),
        maid_trace_show_tool_calls=_parse_bool(cfg.get("maid_trace_show_tool_calls", False), False),
        maid_trace_show_tool_results=_parse_bool(
            cfg.get("maid_trace_show_tool_results", False), False
        ),
        maid_trace_mistress_name=str(
            cfg.get("maid_trace_mistress_name", "大小姐") or "大小姐"
        ).strip(),
        maid_trace_mistress_uin=str(cfg.get("maid_trace_mistress_uin", "") or "").strip(),
        maid_trace_maid_name=str(cfg.get("maid_trace_maid_name", "") or "").strip(),
        maid_trace_maid_uin=str(cfg.get("maid_trace_maid_uin", "") or "").strip(),
    )


class MaidConfigStore:
    """持久化管理女仆列表与详细运行时设置（data/plugin_data/astrbot_plugin_maid_agent/maid_store.json）。"""

    STORE_FILENAME = "maid_store.json"
    SCHEMA_KEYS_SYNC = (
        "enabled",
        "hide_native_tools",
        "virtual_session_enabled",
        "maid_trace_auto_send",
        "log_raw_llm_io",
    )

    def __init__(self, plugin_config: Any = None, data_dir: Path | None = None) -> None:
        self.plugin_config = plugin_config
        self.data_dir = Path(data_dir or StarTools.get_data_dir(PLUGIN_DATA_DIR_NAME))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store_path = self.data_dir / self.STORE_FILENAME
        self._lock = asyncio.Lock()
        self.maids: list[MaidProfile] = []
        self.settings_overlay: dict[str, Any] = {}
        self._load_sync()

    def _load_sync(self) -> None:
        if not self.store_path.is_file():
            # Fresh initialization: do not auto-import maids from AstrBot; only keep non-maid settings if present
            self.maids = []
            self.settings_overlay = {}
            if isinstance(self.plugin_config, Mapping):
                seed = load_maid_mode_config(self.plugin_config)
                self.settings_overlay = seed.to_settings_dict()
                self.settings_overlay["default_agent_name"] = ""
            self._write_sync()
            return

        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error("[MaidAgent] 读取 maid_store.json 失败，使用空配置: %s", exc)
            self.maids = []
            self.settings_overlay = {}
            return

        if not isinstance(raw, dict):
            self.maids = []
            self.settings_overlay = {}
            return

        loaded_maids: list[MaidProfile] = []
        seen_ids: set[str] = set()
        for item in raw.get("maids", []) or []:
            if not isinstance(item, Mapping):
                continue
            try:
                profile = MaidProfile.from_dict(item)
            except ValueError as exc:
                logger.warning("[MaidAgent] 跳过无效女仆配置: %s", exc)
                continue
            key = profile.id.casefold()
            if key in seen_ids:
                continue
            seen_ids.add(key)
            loaded_maids.append(profile)

        self.maids = loaded_maids
        settings = raw.get("settings")
        self.settings_overlay = dict(settings) if isinstance(settings, dict) else {}

    def _write_sync(self) -> None:
        payload = {
            "version": 2,
            "updated_at": _utcnow_iso(),
            "maids": [maid.to_dict() for maid in self.maids],
            "settings": self.settings_overlay,
        }
        temp_path = self.store_path.with_suffix(".json.tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp_path, self.store_path)

    def get_effective_config(self) -> MaidModeConfig:
        # Sync top-level switches modified in the minimal AstrBot plugin config popup
        merged_overlay = dict(self.settings_overlay)
        if isinstance(self.plugin_config, Mapping):
            for key in self.SCHEMA_KEYS_SYNC:
                if key in self.plugin_config:
                    merged_overlay[key] = self.plugin_config[key]
        return load_maid_mode_config(
            self.plugin_config if isinstance(self.plugin_config, Mapping) else None,
            overlay=merged_overlay,
            maids=self.maids,
        )

    def _sync_to_plugin_config(self, settings: Mapping[str, Any]) -> None:
        if not isinstance(self.plugin_config, dict):
            return
        changed = False
        for key in self.SCHEMA_KEYS_SYNC:
            if (
                key in settings
                and key in self.plugin_config
                and self.plugin_config[key] != settings[key]
            ):
                self.plugin_config[key] = settings[key]
                changed = True
        save_fn = getattr(self.plugin_config, "save_config", None)
        if changed and callable(save_fn):
            try:
                save_fn()
            except Exception as exc:
                logger.warning("[MaidAgent] 同步极简开关到插件配置失败: %s", exc)

    def list_maids(self, *, enabled_only: bool = False) -> list[MaidProfile]:
        if enabled_only:
            return [m for m in self.maids if m.enabled]
        return list(self.maids)

    def find_maid(self, maid_id: str) -> MaidProfile | None:
        target = str(maid_id or "").strip().casefold()
        if not target:
            return None
        for maid in self.maids:
            if maid.id.casefold() == target:
                return maid
        return None

    def resolve_maid(
        self,
        requested_name: str,
        fallback_name: str | None = None,
    ) -> MaidProfile:
        enabled = self.list_maids(enabled_only=True)
        if not enabled:
            raise ValueError("尚未在「泡泡代理女仆管理台」中配置任何启用的女仆")

        candidate = self.find_maid(requested_name)
        if candidate is not None and candidate.enabled:
            return candidate

        if fallback_name:
            fallback = self.find_maid(fallback_name)
            if fallback is not None and fallback.enabled:
                if requested_name and requested_name.strip().casefold() != fallback.id.casefold():
                    logger.warning(
                        "[MaidAgent] 未找到启用的女仆 %s，已回退到默认女仆 %s",
                        requested_name,
                        fallback.id,
                    )
                return fallback

        first = enabled[0]
        if requested_name:
            logger.warning(
                "[MaidAgent] 未找到启用的女仆 %s，已回退到首个可用女仆 %s",
                requested_name,
                first.id,
            )
        return first

    async def upsert_maid(
        self,
        payload: Mapping[str, Any],
        *,
        original_id: str | None = None,
    ) -> MaidProfile:
        """Create a unique profile or edit the profile identified by original_id.

        Raises:
            ValueError: If the target is missing, stale or collides with another ID.
        """
        async with self._lock:
            profile = MaidProfile.from_dict(payload)
            old_key = str(original_id or "").strip().casefold()
            new_key = profile.id.casefold()
            if old_key != new_key and self.find_maid(new_key) is not None:
                raise ValueError(f"女仆 ID '{profile.id}' 已存在，请更换其他标识")

            if old_key:
                current = self.find_maid(old_key)
                if current is None or (
                    "updated_at" in payload and payload["updated_at"] != current.updated_at
                ):
                    raise ValueError("该女仆已修改或删除，请刷新管理台后重试")
                profile.updated_at = _utcnow_iso(current.updated_at)
                self.maids = [profile if m is current else m for m in self.maids]
            else:
                profile.updated_at = _utcnow_iso()
                self.maids = [*self.maids, profile]
            curr_default = str(self.settings_overlay.get("default_agent_name") or "").strip()
            if not curr_default or (old_key and curr_default.casefold() == old_key):
                self.settings_overlay["default_agent_name"] = profile.id
            await asyncio.to_thread(self._write_sync)
            return profile

    async def replace_all_maids(
        self,
        maids_payload: list[Mapping[str, Any]],
        *,
        default_agent_name: str | None = None,
    ) -> list[MaidProfile]:
        """Save a complete roster for imports and tool assignments under one lock.

        Raises:
            ValueError: If a profile is invalid, duplicated, missing or out of date.
        """
        async with self._lock:
            current = {m.id.casefold(): m for m in self.maids}
            next_maids: list[MaidProfile] = []
            seen: set[str] = set()
            for raw in maids_payload:
                profile = MaidProfile.from_dict(raw)
                key = profile.id.casefold()
                if key in seen:
                    raise ValueError(f"存在重复的女仆 ID: {profile.id}")
                seen.add(key)
                existing = current.get(key)
                if raw.get("updated_at") != (existing.updated_at if existing else None):
                    raise ValueError(f"女仆 '{profile.id}' 已变更，请刷新管理台后重试")
                if profile != existing:
                    profile.updated_at = _utcnow_iso(existing.updated_at if existing else "")
                next_maids.append(profile)

            # Deletions must go through delete_maid, never a stale roster snapshot.
            if current.keys() - seen:
                raise ValueError("女仆名册已变更，请刷新管理台后重试")
            self.maids = next_maids
            if default_agent_name is not None:
                self.settings_overlay["default_agent_name"] = str(default_agent_name).strip()
            await asyncio.to_thread(self._write_sync)
            return list(self.maids)

    async def delete_maid(self, maid_id: str) -> bool:
        target = str(maid_id or "").strip().casefold()
        if not target:
            return False
        async with self._lock:
            before = len(self.maids)
            self.maids = [m for m in self.maids if m.id.casefold() != target]
            if len(self.maids) == before:
                return False
            curr_default = str(self.settings_overlay.get("default_agent_name") or "").strip()
            if curr_default.casefold() == target:
                enabled = [m for m in self.maids if m.enabled]
                self.settings_overlay["default_agent_name"] = (
                    enabled[0].id if enabled else (self.maids[0].id if self.maids else "")
                )
            await asyncio.to_thread(self._write_sync)
            return True

    async def update_settings(self, patch: Mapping[str, Any]) -> MaidModeConfig:
        async with self._lock:
            current = self.get_effective_config().to_settings_dict()
            for key, value in patch.items():
                if key in current:
                    current[key] = value
            validated = load_maid_mode_config(current, maids=self.maids)
            self.settings_overlay = validated.to_settings_dict()
            if "default_agent_name" in patch:
                self.settings_overlay["default_agent_name"] = str(
                    patch.get("default_agent_name") or ""
                ).strip()
            self._sync_to_plugin_config(self.settings_overlay)
            await asyncio.to_thread(self._write_sync)
            return self.get_effective_config()
