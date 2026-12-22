"""
代理女仆插件 - 常量定义
"""

PLUGIN_NAME = "astrbot_plugin_maid_agent"
PLUGIN_DATA_DIR_NAME = "astrbot_plugin_maid_agent"
CALL_MAID_TOOL_NAME = "call_maid"
DEFAULT_MAID_AGENT_NAME = "butler"

# Plugin-specific keys used to store raw user input and dispatch state
RAW_INPUT_EXTRA_KEY = "_maid_agent_raw_input"
TRUE_USER_INPUT_EXTRA_KEY = "_maid_agent_true_user_input"
PENDING_MAID_FOLLOW_UP_EXTRA_KEY = "_maid_agent_pending_follow_up"
PENDING_MAID_DISPATCHES_EXTRA_KEY = "_maid_agent_pending_dispatches"
PENDING_MAID_TOOL_HISTORY_EXTRA_KEY = "_maid_agent_pending_tool_history"

# Session persistence keys
ACTIVE_SESSION_INDEX_KEY = "active_sessions_v1"
TRACE_SESSION_INDEX_KEY = "trace_sessions_v1"

# Internal protocol and subagent tools excluded from maid tool catalogs
INTERNAL_EXCLUDED_TOOL_NAMES = frozenset(
    {
        CALL_MAID_TOOL_NAME,
        "finish_maid",
        "ask_mistress",
        "wait_for_maid_result",
        "report_maid_progress",
        "spawn_agent",
        "list_agents",
        "wait_agent",
        "get_agent_result",
        "send_message",
        "cancel_agent",
    }
)
