<div align="center">
  <h1>泡泡代理女仆</h1>
  <i>—— AstrBot 插件 v2.0 ——</i>
</div>

<p align="center">
  <strong>独立女仆团编排 · 零侵入系统工具分工 · 专属可视化管理台</strong>
</p>

---

本项目受 `Muika-After-Story` 启发，提供面向角色扮演与复杂任务协同的 **“大小姐（主对话模型） + 女仆团（后台执行子代理）”** 双层架构：

1. **主模型（大小姐）**：自动剥离繁杂的函数调用 schema，保持纯净角色扮演沉浸感；仅在需要后台干活时通过单一 `call_maid` 工具向指定女仆下达自然语言指令。
2. **独立女仆团（子代理）**：在插件自带的 **「泡泡代理女仆管理台」WebUI** 中独立维护每位女仆的人设、模型与专属工具（支持**互不重合地精确分配 AstrBot 系统内置工具、插件工具与 MCP 工具**），无需开启或依赖 AstrBot 自带的“子代理编排”，也**无需修改任何 AstrBot 核心代码**即可自由升级本体。

## ✨ v2.0 核心亮点

- **完全独立的插件专属 WebUI 管理台**：左侧导航栏直接进入 **「泡泡代理女仆管理台」**，告别冗长杂乱的配置弹窗，极简弹窗仅保留 5 个常用开关。
- **人设与编排彻底解耦**：不再依赖 AstrBot「子代理编排」，无需开启系统子代理功能，也无需在两边来回复制填写名称；同时支持在 WebUI 中一键**手动从 AstrBot 现有人设按需导入**。
- **零侵入解锁系统内置工具分配**：原生支持为不同女仆精确勾选联网搜索、Shell/Python 执行、文件读写编辑、沙盒浏览器/CUA、定时任务（`future_task`）、知识库检索等系统内置工具，以及任意插件工具和 MCP 工具。
- **工具互不重合分工矩阵**：内置“工具分工矩阵”与冲突检测，支持一键查看未分配工具、`Alt / Shift + 点击` 独占式划拨工具，轻松打造“调查女仆 / 编码女仆 / 画师女仆”零重叠职责体系。
- **实时任务监控与工作记录时间线**：在 WebUI 中直接查看运行中的后台女仆任务、一键紧急终止，或浏览历史虚拟工作间 Session 的完整推理与工具调用轨迹。

## 🚀 快速开始

1. 安装并启用 `astrbot_plugin_bubble_maid_agent`（安装目录为 `data/plugins/astrbot_plugin_bubble_maid_agent/`，支持 AstrBot `>= 4.20.0`，完整兼容 `v4.26+` 新版插件视图架构）。
2. 在 AstrBot 管理后台左侧菜单（或插件卡片入口）打开 **「泡泡代理女仆管理台」**。
3. 在 **「女仆团编排」** 页面点击 **「新建女仆」**（或点击 **「从 AstrBot 人设导入」** 手动导入现有人设）：
   - 填写女仆 ID（英文标识，如 `researcher`、`coder`）、显示昵称、职责简介（会展示给大小姐以便按专长派活）与系统提示词；
   - 在右侧工具选择器中为该女仆勾选专属工具（或切到 **「工具分工矩阵」** 进行可视化无重叠分工）。
4. 保存后即可开始对话！大小姐会根据女仆职责名册自动调用 `call_maid` 派遣最合适的女仆在后台执行任务。

## 🧩 核心机制与命令

大小姐通过原生 **`call_maid` Function Call** 调度女仆团：

- **发起任务**：`call_maid(action="dispatch", agent_name="...", request_text="...")`（同一轮多次 `dispatch` 自动组成并发 batch）
- **补充要求**：`call_maid(action="steer", request_text="补充说明")`
- **停止任务**：`call_maid(action="stop")`
- **结束会话**：`call_maid(action="done")`

内置聊天命令：

- `/maid list`：查看当前独立女仆团名册、启用状态、默认标记与工具数量
- `/maid status`：查看当前会话后台女仆任务运行状态
- `/maid stop`：请求停止当前会话正在运行的后台女仆任务
- `/maid trace [agent_name]`：以合并转发消息形式查看最近一次女仆工作过程记录

## 📦 数据存储

所有女仆人设、工具分工、全局策略与虚拟工作间 Session 均独立保存在插件数据目录下，不污染 AstrBot 主配置与主对话库：

- 女仆团与策略配置：`data/plugin_data/astrbot_plugin_bubble_maid_agent/maid_store.json`
- 虚拟工作间会话记录：`data/plugin_data/astrbot_plugin_bubble_maid_agent/sessions/`

---

## 📄 许可证 & 作者

- **许可证**: [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)
- **作者**: MuFengDR
