/**
 * 代理女仆管理台 - 前端交互逻辑
 * 同时兼容 AstrBotPluginView (v4.26+) 与 AstrBotPluginPage (v4.20+)
 */

const state = {
  bridge: null,
  activeTab: "maids",
  maids: [],
  settings: {},
  tools: [],
  providers: [],
  astrbotPersonas: [],
  defaults: {},
  // Tab 1: Maids Editor
  selectedMaidId: null,
  isCreatingNew: false,
  draftMaid: null,
  editorDirty: false,
  toolSearch: "",
  toolOriginFilter: "all", // all | builtin | plugin | mcp | selected
  hideOccupiedTools: false,
  collapsedCategories: new Set(),
  // Tab 2: Matrix
  matrixChanges: new Map(),
  matrixSearch: "",
  matrixFilter: "all", // all | overlap | unassigned | builtin | plugin | mcp
  // Tab 3: Settings
  settingsDraft: null,
  settingsDirty: false,
  // Tab 4: Monitor & Trace
  activeTasks: [],
  recentTasks: [],
  sessions: [],
  sessionSearch: "",
  selectedSessionId: null,
  selectedTrace: null,
  traceLoading: false,
  traceRequest: 0,
  autoRefreshMonitor: true,
  monitorTimer: null,
};

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function confirmAction(message) {
  // The dashboard iframe suppresses window.confirm, but supports HTML dialogs.
  const dialog = document.createElement("dialog");
  dialog.className = "modal-dialog";
  dialog.style.cssText = "max-width:420px;padding:0;color:var(--text)";
  dialog.setAttribute("aria-labelledby", "confirmMessage");
  dialog.innerHTML = `
    <form method="dialog">
      <div class="modal-body" id="confirmMessage">${esc(message)}</div>
      <div class="modal-foot">
        <button type="submit" class="btn btn--secondary" value="cancel" autofocus>取消</button>
        <button type="submit" class="btn btn--danger" value="confirm">确认</button>
      </div>
    </form>
  `;
  document.body.appendChild(dialog);
  return new Promise((resolve) => {
    dialog.onclose = () => {
      dialog.remove();
      resolve(dialog.returnValue === "confirm");
    };
    dialog.showModal();
  });
}

function sameTools(left, right) {
  return left.tool_mode === right.tool_mode &&
    JSON.stringify(left.tools || []) === JSON.stringify(right.tools || []);
}

async function saveRoster(endpoint, body) {
  const app = document.getElementById("app");
  const modal = document.getElementById("modalBackdrop");
  app.inert = modal.inert = true;
  try {
    return await state.bridge.apiPost(endpoint, body);
  } finally {
    app.inert = modal.inert = false;
  }
}

function showToast(message, type = "success") {
  const stack = document.getElementById("toastStack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast toast--${type}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s ease";
    setTimeout(() => el.remove(), 260);
  }, 3200);
}

async function resolveBridge() {
  const deadline = Date.now() + 5000;
  while (!window.AstrBotPluginView && !window.AstrBotPluginPage && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 25));
  }
  const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
  if (!bridge) {
    throw new Error("未能加载 AstrBot 插件页面 Bridge SDK，请确认插件已启用并从 AstrBot WebUI 打开");
  }
  await bridge.ready();
  return bridge;
}

/* ===========================
 * 工具占用与重合度计算
 * =========================== */
function computeToolOwnersMap(maidsList) {
  const owners = new Map(); // toolName -> [{id, display_name, viaAll}]
  const allToolNames = state.tools.map((t) => t.name);
  for (const m of maidsList) {
    if (!m.enabled) continue;
    if (m.tool_mode === "all") {
      for (const tName of allToolNames) {
        if (!owners.has(tName)) owners.set(tName, []);
        owners.get(tName).push({ id: m.id, display_name: m.display_name || m.id, viaAll: true });
      }
    } else if (m.tool_mode === "selected" && Array.isArray(m.tools)) {
      for (const tName of m.tools) {
        if (!owners.has(tName)) owners.set(tName, []);
        owners.get(tName).push({ id: m.id, display_name: m.display_name || m.id, viaAll: false });
      }
    }
  }
  return owners;
}

function countOverlappingTools(maidsList) {
  const owners = computeToolOwnersMap(maidsList);
  let overlapCount = 0;
  for (const list of owners.values()) {
    if (list.length > 1) overlapCount += 1;
  }
  return overlapCount;
}

/* ===========================
 * 顶部状态与 Tab 导航
 * =========================== */
function updateHeaderBadges() {
  const enabledSys = state.settings.enabled !== false;
  const sysBadge = document.getElementById("systemStatusBadge");
  if (sysBadge) {
    sysBadge.textContent = enabledSys ? "系统已启用" : "系统已停用";
    sysBadge.className = `status-pill ${enabledSys ? "status-pill--ok" : "status-pill--off"}`;
  }

  const maidsCountEl = document.getElementById("navMaidsCount");
  if (maidsCountEl) {
    maidsCountEl.textContent = String(state.maids.length);
  }

  const overlap = countOverlappingTools(state.maids);
  const overlapEl = document.getElementById("navOverlapBadge");
  if (overlapEl) {
    if (overlap > 0) {
      overlapEl.hidden = false;
      overlapEl.textContent = `${overlap} 重合`;
      overlapEl.className = "nav-tab__badge nav-tab__badge--warn";
    } else if (state.maids.length > 1) {
      overlapEl.hidden = false;
      overlapEl.textContent = "零重合";
      overlapEl.className = "nav-tab__badge nav-tab__badge--live";
    } else {
      overlapEl.hidden = true;
    }
  }

  const liveBadge = document.getElementById("navActiveTaskBadge");
  if (liveBadge) {
    const count = state.activeTasks.length;
    liveBadge.hidden = count === 0;
    liveBadge.textContent = `${count} 运行中`;
  }
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.tab === tabName);
  });
  ["maids", "matrix", "settings", "monitor"].forEach((name) => {
    const sec = document.getElementById(`tab-${name}`);
    if (sec) sec.hidden = name !== tabName;
  });

  if (tabName === "maids") {
    renderMaidsTab();
  } else if (tabName === "matrix") {
    renderMatrixTab();
  } else if (tabName === "settings") {
    if (!state.settingsDirty) {
      state.settingsDraft = deepClone(state.settings);
    }
    renderSettingsTab();
  } else if (tabName === "monitor") {
    void refreshMonitorData();
  }
  syncMonitorPolling();
}

/* ===========================
 * 数据加载与同步
 * =========================== */
async function loadBootstrap(preserveSelection = true) {
  const data = await state.bridge.apiGet("bootstrap");
  state.maids = Array.isArray(data.maids) ? data.maids : [];
  state.settings = data.settings || {};
  state.tools = Array.isArray(data.tools) ? data.tools : [];
  state.providers = Array.isArray(data.providers) ? data.providers : [];
  state.astrbotPersonas = Array.isArray(data.astrbot_personas) ? data.astrbot_personas : [];
  state.defaults = data.defaults || {};

  if (!preserveSelection || !state.maids.some((m) => m.id === state.selectedMaidId)) {
    state.selectedMaidId = state.maids[0]?.id || null;
    state.isCreatingNew = false;
    state.draftMaid = state.selectedMaidId
      ? deepClone(state.maids.find((m) => m.id === state.selectedMaidId))
      : null;
    state.editorDirty = false;
  } else if (state.selectedMaidId) {
    state.editorDirty = false;
    const found = state.maids.find((m) => m.id === state.selectedMaidId);
    if (found) state.draftMaid = deepClone(found);
  }

  state.matrixChanges.clear();
  state.settingsDraft = deepClone(state.settings);
  state.settingsDirty = false;

  document.getElementById("loadingScreen").hidden = true;
  updateHeaderBadges();
  switchTab(state.activeTab);
}

/* ===========================
 * TAB 1: 女仆团编排
 * =========================== */
async function selectMaidForEdit(maidId) {
  if (state.editorDirty && !(await confirmAction("当前女仆有未保存的修改，确定放弃并切换吗？"))) {
    return;
  }
  const found = state.maids.find((m) => m.id === maidId);
  if (!found) return;
  state.isCreatingNew = false;
  state.selectedMaidId = found.id;
  state.draftMaid = deepClone(found);
  state.editorDirty = false;
  renderMaidsTab();
}

async function startCreateNewMaid(prefill = null) {
  if (state.editorDirty && !(await confirmAction("当前女仆有未保存的修改，确定放弃并新建吗？"))) {
    return;
  }
  state.isCreatingNew = true;
  state.selectedMaidId = null;
  state.draftMaid = prefill || {
    id: "",
    display_name: "",
    enabled: true,
    public_description: "",
    system_prompt: "",
    provider_id: "",
    tool_mode: "selected",
    tools: [],
    begin_dialogs: [],
    avatar_uin: "",
  };
  state.editorDirty = true;
  renderMaidsTab();
}

function renderMaidsTab() {
  renderMaidRoster();
  renderMaidEditor();
}

function renderMaidRoster() {
  const container = document.getElementById("maidRosterList");
  if (!container) return;

  if (state.maids.length === 0) {
    container.innerHTML = `
      <div style="padding: 22px 12px; text-align: center; color: var(--text-muted); font-size: 12.5px;">
        名册为空<br/>点击右上角「+ 新建」或「导入人设」组建你的专属女仆团
      </div>
    `;
    return;
  }

  const defaultId = String(state.settings.default_agent_name || "").toLowerCase();
  const ownersMap = computeToolOwnersMap(state.maids);

  container.innerHTML = state.maids
    .map((m) => {
      const isSelected = !state.isCreatingNew && state.selectedMaidId === m.id;
      const isDefault = m.id.toLowerCase() === defaultId;
      let overlapTools = 0;
      if (m.enabled && m.tool_mode === "selected") {
        for (const t of m.tools || []) {
          if ((ownersMap.get(t)?.length || 0) > 1) overlapTools += 1;
        }
      }
      const toolLabel =
        m.tool_mode === "all"
          ? "全部工具"
          : m.tool_mode === "none"
            ? "无工具"
            : `${(m.tools || []).length} 个工具`;

      return `
        <button type="button" class="roster-item ${isSelected ? "is-selected" : ""} ${!m.enabled ? "is-disabled" : ""}" data-select-maid="${esc(m.id)}">
          <div class="roster-item__top">
            <span class="roster-item__name">${esc(m.display_name || m.id)}</span>
            <span class="roster-item__id">${esc(m.id)}</span>
          </div>
          ${m.public_description ? `<p class="roster-item__desc">${esc(m.public_description)}</p>` : ""}
          <div class="roster-item__meta">
            ${isDefault ? `<span class="tag tag--primary">默认</span>` : ""}
            ${!m.enabled ? `<span class="tag tag--muted">已停用</span>` : ""}
            <span class="tag tag--muted">${esc(toolLabel)}</span>
            ${overlapTools > 0 ? `<span class="tag tag--warn">${overlapTools} 重合</span>` : ""}
          </div>
        </button>
      `;
    })
    .join("");

  container.querySelectorAll("[data-select-maid]").forEach((btn) => {
    btn.addEventListener("click", () => selectMaidForEdit(btn.dataset.selectMaid));
  });
}

function originTagHtml(origin) {
  if (origin === "builtin") return `<span class="tag tag--builtin">系统工具</span>`;
  if (origin === "mcp") return `<span class="tag tag--mcp">MCP</span>`;
  return `<span class="tag tag--plugin">插件</span>`;
}

function renderMaidEditor() {
  const container = document.getElementById("maidEditorContainer");
  if (!container) return;

  if (!state.draftMaid) {
    container.innerHTML = `
      <div class="empty-state">
        <div class="empty-state__icon">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" y1="8" x2="19" y2="14"/><line x1="22" y1="11" x2="16" y2="11"/></svg>
        </div>
        <h3>欢迎使用泡泡代理女仆</h3>
        <p>女仆人设与工具现在完全独立于 AstrBot 子代理编排之外。你可以直接创建各司其职的女仆（如画师、秘书、学者、群管家），也可以一键从 AstrBot 现有人设手动导入。</p>
        <div class="empty-state__actions">
          <button type="button" class="btn btn--primary" id="emptyBtnCreate">+ 创建第一位女仆</button>
          <button type="button" class="btn btn--secondary" id="emptyBtnImport">从 AstrBot 人设手动导入</button>
        </div>
      </div>
    `;
    document.getElementById("emptyBtnCreate")?.addEventListener("click", () => startCreateNewMaid());
    document.getElementById("emptyBtnImport")?.addEventListener("click", () => openImportPersonasModal());
    return;
  }

  const m = state.draftMaid;
  const isDefault =
    !state.isCreatingNew &&
    m.id &&
    m.id.toLowerCase() === String(state.settings.default_agent_name || "").toLowerCase();

  const providerOptionsHtml = [
    `<option value="" ${!m.provider_id ? "selected" : ""}>跟随大小姐当前会话模型（默认）</option>`,
    ...state.providers.map(
      (p) =>
        `<option value="${esc(p.id)}" ${m.provider_id === p.id ? "selected" : ""}>${esc(p.id)}${p.model ? ` (${esc(p.model)})` : ""}</option>`,
    ),
  ];
  if (m.provider_id && !state.providers.some((p) => p.id === m.provider_id)) {
    providerOptionsHtml.push(
      `<option value="${esc(m.provider_id)}" selected>${esc(m.provider_id)} (当前未加载)</option>`,
    );
  }

  // 构建预设对话对
  const pairs = [];
  const rawDialogs = Array.isArray(m.begin_dialogs) ? m.begin_dialogs : [];
  for (let i = 0; i + 1 < rawDialogs.length; i += 2) {
    pairs.push({ user: rawDialogs[i], assistant: rawDialogs[i + 1] });
  }

  container.innerHTML = `
    <div class="editor-header">
      <div class="editor-header__left">
        <h2 class="section-title">${state.isCreatingNew ? "新建女仆" : `编辑女仆 · ${esc(m.display_name || m.id)}`}</h2>
        ${isDefault ? `<span class="status-pill status-pill--ok">默认调度女仆</span>` : ""}
        ${state.editorDirty ? `<span class="status-pill status-pill--warn">未保存更改</span>` : ""}
      </div>
      <div class="editor-header__actions">
        ${
          !state.isCreatingNew && !isDefault
            ? `<button type="button" class="btn btn--secondary btn--sm" id="btnSetDefaultMaid">设为默认女仆</button>`
            : ""
        }
        ${
          !state.isCreatingNew
            ? `<button type="button" class="btn btn--danger btn--sm" id="btnDeleteMaid">删除</button>`
            : `<button type="button" class="btn btn--ghost btn--sm" id="btnCancelCreate">取消</button>`
        }
        <button type="button" class="btn btn--primary btn--sm" id="btnSaveMaid">保存女仆配置</button>
      </div>
    </div>

    <div class="editor-body" id="maidEditorScroll">
      <!-- 1. 身份与调度路由 -->
      <div class="form-section">
        <div class="form-section__head">
          <div>
            <h3 class="form-section__title">身份与调度信息</h3>
            <p class="form-section__desc">大小姐会根据「女仆 ID」与「对外职责简介」决定将什么任务委托给这位女仆</p>
          </div>
          <label class="toggle" title="启用或停用该女仆">
            <input type="checkbox" id="fieldMaidEnabled" ${m.enabled ? "checked" : ""} />
            <span class="toggle__track"></span>
          </label>
        </div>

        <div class="form-grid">
          <div class="field">
            <label class="field__label">
              <span>女仆标识 ID <span style="color:var(--danger)">*</span></span>
              <span class="field__hint">如 painter / secretary / scholar</span>
            </label>
            <input type="text" class="input" id="fieldMaidId" value="${esc(m.id)}" placeholder="唯一英文或中文标识，供 call_maid 调用" />
          </div>

          <div class="field">
            <label class="field__label">
              <span>女仆称呼 / 展示名称</span>
              <span class="field__hint">工作记录与管理台显示名</span>
            </label>
            <input type="text" class="input" id="fieldMaidDisplayName" value="${esc(m.display_name)}" placeholder="如：画师莉内特 / 秘书西娅" />
          </div>

          <div class="field">
            <label class="field__label">
              <span>专属执行模型</span>
              <span class="field__hint">可指定高性价比工具调用模型</span>
            </label>
            <select class="select" id="fieldMaidProvider">${providerOptionsHtml.join("")}</select>
          </div>

          <div class="field">
            <label class="field__label">
              <span>工作记录专属 QQ 号（可选）</span>
              <span class="field__hint">留空使用全局女仆 QQ 或机器人自身头像</span>
            </label>
            <input type="text" class="input" id="fieldMaidAvatarUin" value="${esc(m.avatar_uin || "")}" placeholder="合并转发中该女仆节点的头像 QQ 号" />
          </div>

          <div class="field field--full">
            <label class="field__label">
              <span>对外职责简介（展示给大小姐的选人指南）</span>
              <span class="field__hint">简明描述她擅长处理的任务边界，避免职责重叠</span>
            </label>
            <input type="text" class="input" id="fieldMaidPublicDesc" value="${esc(m.public_description)}" placeholder="例如：专职联网检索资料、抓取网页正文并整理事实摘要；不负责绘画与群管理" />
          </div>
        </div>
      </div>

      <!-- 2. 人设提示词与开场对话 -->
      <div class="form-section">
        <div class="form-section__head">
          <div>
            <h3 class="form-section__title">女仆系统提示词（System Prompt）</h3>
            <p class="form-section__desc">定义该女仆的工作准则与参数偏好（虚拟工作间协议会自动追加，无需重复编写 finish_maid 规则）</p>
          </div>
        </div>

        <div class="field">
          <textarea class="textarea" id="fieldMaidPrompt" rows="7" placeholder="编写该女仆的独立人设与工具使用规范...">${esc(m.system_prompt)}</textarea>
        </div>

        <details class="prompt-accordion" style="margin-top: 12px;" ${pairs.length > 0 ? "open" : ""}>
          <summary>
            <span>预设情景对话（Begin Dialogs · ${pairs.length} 组）</span>
            <span class="field__hint">可选 · 用于固定汇报语气或示例</span>
          </summary>
          <div class="prompt-accordion__body">
            <div id="beginDialogsList" class="dialog-pairs">
              ${
                pairs.length === 0
                  ? `<div style="font-size:12px;color:var(--text-muted);">暂无预设对话。</div>`
                  : pairs
                      .map(
                        (pair, idx) => `
                  <div class="dialog-pair" data-pair-idx="${idx}">
                    <div class="dialog-pair__head">
                      <span>第 ${idx + 1} 轮预设对话</span>
                      <button type="button" class="btn btn--ghost btn--sm" data-remove-pair="${idx}">移除</button>
                    </div>
                    <input type="text" class="input" data-pair-user="${idx}" value="${esc(pair.user)}" placeholder="大小姐 / User 示例输入..." />
                    <input type="text" class="input" data-pair-assistant="${idx}" value="${esc(pair.assistant)}" placeholder="女仆 / Assistant 示例回应..." />
                  </div>
                `,
                      )
                      .join("")
              }
            </div>
            <div>
              <button type="button" class="btn btn--secondary btn--sm" id="btnAddDialogPair">+ 添加一轮预设对话</button>
            </div>
          </div>
        </details>
      </div>

      <!-- 3. 独立工具选择器（含系统工具与防重合提示） -->
      <div class="form-section">
        <div class="form-section__head">
          <div>
            <h3 class="form-section__title">挂载工具权限（含 AstrBot 系统内置工具）</h3>
            <p class="form-section__desc">无需修改 AstrBot 代码即可直接为女仆分配系统联网搜索、本地/沙盒代码执行、文件读写、插件与 MCP 工具</p>
          </div>
          <div class="mode-segmented" id="toolModeSwitch">
            <button type="button" class="mode-segmented__btn ${m.tool_mode === "selected" ? "is-active" : ""}" data-mode="selected">
              指定专属工具 (${(m.tools || []).length})
            </button>
            <button type="button" class="mode-segmented__btn ${m.tool_mode === "all" ? "is-active" : ""}" data-mode="all">
              全部可用工具
            </button>
            <button type="button" class="mode-segmented__btn ${m.tool_mode === "none" ? "is-active" : ""}" data-mode="none">
              无外部工具
            </button>
          </div>
        </div>

        <div id="maidToolPickerArea"></div>
      </div>
    </div>
  `;

  bindMaidEditorEvents();
  renderMaidToolPickerArea();
}

function bindMaidEditorEvents() {
  const markDirty = () => {
    state.editorDirty = true;
  };

  document.getElementById("fieldMaidEnabled")?.addEventListener("change", (e) => {
    state.draftMaid.enabled = e.target.checked;
    markDirty();
  });
  document.getElementById("fieldMaidId")?.addEventListener("input", (e) => {
    state.draftMaid.id = e.target.value;
    markDirty();
  });
  document.getElementById("fieldMaidDisplayName")?.addEventListener("input", (e) => {
    state.draftMaid.display_name = e.target.value;
    markDirty();
  });
  document.getElementById("fieldMaidProvider")?.addEventListener("change", (e) => {
    state.draftMaid.provider_id = e.target.value;
    markDirty();
  });
  document.getElementById("fieldMaidAvatarUin")?.addEventListener("input", (e) => {
    state.draftMaid.avatar_uin = e.target.value;
    markDirty();
  });
  document.getElementById("fieldMaidPublicDesc")?.addEventListener("input", (e) => {
    state.draftMaid.public_description = e.target.value;
    markDirty();
  });
  document.getElementById("fieldMaidPrompt")?.addEventListener("input", (e) => {
    state.draftMaid.system_prompt = e.target.value;
    markDirty();
  });

  document.querySelectorAll("#toolModeSwitch [data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.draftMaid.tool_mode = btn.dataset.mode;
      markDirty();
      renderMaidEditor();
    });
  });

  // 预设对话事件
  document.getElementById("btnAddDialogPair")?.addEventListener("click", () => {
    if (!Array.isArray(state.draftMaid.begin_dialogs)) state.draftMaid.begin_dialogs = [];
    state.draftMaid.begin_dialogs.push("", "");
    markDirty();
    renderMaidEditor();
  });
  document.querySelectorAll("[data-remove-pair]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.removePair);
      state.draftMaid.begin_dialogs.splice(idx * 2, 2);
      markDirty();
      renderMaidEditor();
    });
  });
  document.querySelectorAll("[data-pair-user]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const idx = Number(inp.dataset.pairUser);
      state.draftMaid.begin_dialogs[idx * 2] = inp.value;
      markDirty();
    });
  });
  document.querySelectorAll("[data-pair-assistant]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const idx = Number(inp.dataset.pairAssistant);
      state.draftMaid.begin_dialogs[idx * 2 + 1] = inp.value;
      markDirty();
    });
  });

  // 操作按钮
  document.getElementById("btnCancelCreate")?.addEventListener("click", () => {
    state.isCreatingNew = false;
    state.selectedMaidId = state.maids[0]?.id || null;
    state.draftMaid = state.selectedMaidId
      ? deepClone(state.maids.find((m) => m.id === state.selectedMaidId))
      : null;
    state.editorDirty = false;
    renderMaidsTab();
  });

  document.getElementById("btnSaveMaid")?.addEventListener("click", () => void saveCurrentMaid(false));
  document.getElementById("btnSetDefaultMaid")?.addEventListener("click", () => void saveCurrentMaid(true));
  document.getElementById("btnDeleteMaid")?.addEventListener("click", () => void deleteCurrentMaid());
}

function renderMaidToolPickerArea() {
  const area = document.getElementById("maidToolPickerArea");
  if (!area || !state.draftMaid) return;

  const m = state.draftMaid;
  if (m.tool_mode === "all") {
    area.innerHTML = `
      <div class="switch-row" style="margin-top: 6px;">
        <div class="switch-row__text">
          <div class="switch-row__title">当前为「全能工具模式」</div>
          <div class="switch-row__desc">该女仆在执行任务时会自动挂载全部已启用的插件工具、MCP 工具及已就绪的系统内置工具（适合作为兜底“女仆长”，若追求各女仆严格无重叠，建议改为「指定专属工具」）。</div>
        </div>
      </div>
    `;
    return;
  }

  if (m.tool_mode === "none") {
    area.innerHTML = `
      <div class="switch-row" style="margin-top: 6px;">
        <div class="switch-row__text">
          <div class="switch-row__title">当前为「纯推理无外部工具模式」</div>
          <div class="switch-row__desc">该女仆仅保留虚拟工作间汇报协议工具（finish_maid / ask_mistress），不挂载任何业务或系统工具。</div>
        </div>
      </div>
    `;
    return;
  }

  // 计算其他启用女仆已占用的工具
  const currentOriginalId = state.isCreatingNew ? "" : String(state.selectedMaidId || "").toLowerCase();
  const otherOwners = new Map(); // toolName -> [displayName]
  for (const other of state.maids) {
    if (!other.enabled) continue;
    if (other.id.toLowerCase() === currentOriginalId) continue;
    if (other.tool_mode === "all") {
      for (const t of state.tools) {
        if (!otherOwners.has(t.name)) otherOwners.set(t.name, []);
        otherOwners.get(t.name).push(`${other.display_name || other.id}(全能)`);
      }
    } else if (other.tool_mode === "selected") {
      for (const tName of other.tools || []) {
        if (!otherOwners.has(tName)) otherOwners.set(tName, []);
        otherOwners.get(tName).push(other.display_name || other.id);
      }
    }
  }

  const selectedSet = new Set(m.tools || []);

  area.innerHTML = `
    <div class="tool-toolbar">
      <input type="search" class="input tool-toolbar__search" id="maidToolSearchInput" value="${esc(state.toolSearch)}" placeholder="搜索工具名称、描述或分类（如 search / shell / comfyui）..." />
      <div class="filter-pills">
        ${[
          ["all", "全部来源"],
          ["builtin", "系统工具"],
          ["plugin", "插件工具"],
          ["mcp", "MCP"],
          ["selected", `已选 (${selectedSet.size})`],
        ]
          .map(
            ([key, label]) =>
              `<button type="button" class="filter-pill ${state.toolOriginFilter === key ? "is-active" : ""}" data-origin-filter="${key}">${esc(label)}</button>`,
          )
          .join("")}
        <button type="button" class="filter-pill ${state.hideOccupiedTools ? "is-active" : ""}" id="btnToggleHideOccupied" title="隐藏已被其他女仆携带的工具，方便无重叠分配">
          仅看未占用工具
        </button>
      </div>
    </div>
    <div id="maidToolGroupsList" class="tool-groups"></div>
  `;

  document.getElementById("maidToolSearchInput")?.addEventListener("input", (e) => {
    state.toolSearch = e.target.value;
    renderMaidToolGroupsOnly(selectedSet, otherOwners);
  });

  area.querySelectorAll("[data-origin-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.toolOriginFilter = btn.dataset.originFilter;
      renderMaidToolPickerArea();
    });
  });

  document.getElementById("btnToggleHideOccupied")?.addEventListener("click", () => {
    state.hideOccupiedTools = !state.hideOccupiedTools;
    renderMaidToolPickerArea();
  });

  renderMaidToolGroupsOnly(selectedSet, otherOwners);
}

function renderMaidToolGroupsOnly(selectedSet, otherOwners) {
  const listEl = document.getElementById("maidToolGroupsList");
  if (!listEl) return;

  const q = state.toolSearch.trim().toLowerCase();
  const filtered = state.tools.filter((t) => {
    const isChecked = selectedSet.has(t.name);
    if (state.toolOriginFilter === "selected" && !isChecked) return false;
    if (state.toolOriginFilter !== "all" && state.toolOriginFilter !== "selected" && t.origin !== state.toolOriginFilter) {
      return false;
    }
    if (state.hideOccupiedTools && !isChecked && (otherOwners.get(t.name)?.length || 0) > 0) {
      return false;
    }
    if (q) {
      const hay = `${t.name} ${t.description} ${t.category} ${t.origin_display_name}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  // 也把已选但当前未加载的工具展示出来，方便移除失效项
  const knownNames = new Set(state.tools.map((t) => t.name));
  const missingSelected = [...selectedSet].filter((name) => !knownNames.has(name));

  if (filtered.length === 0 && missingSelected.length === 0) {
    listEl.innerHTML = `<div style="padding:20px;text-align:center;color:var(--text-muted);font-size:13px;">没有匹配当前筛选条件的工具</div>`;
    return;
  }

  // 按 category 分组
  const groups = new Map();
  for (const t of filtered) {
    const cat = t.category || "其他工具";
    if (!groups.has(cat)) groups.set(cat, []);
    groups.get(cat).push(t);
  }
  if (missingSelected.length > 0) {
    groups.set(
      "未加载 / 历史残留工具",
      missingSelected.map((name) => ({
        name,
        description: "当前环境中未检测到该工具（可能对应插件或 MCP 未启动）",
        origin: "plugin",
        config_ready: false,
        config_hint: "未加载",
      })),
    );
  }

  listEl.innerHTML = [...groups.entries()]
    .map(([cat, items]) => {
      const collapsed = state.collapsedCategories.has(cat) && !q;
      const checkedInGroup = items.filter((i) => selectedSet.has(i.name)).length;
      return `
        <div class="tool-group">
          <div class="tool-group__header" data-toggle-cat="${esc(cat)}">
            <div class="tool-group__title-wrap">
              <span>${collapsed ? "▸" : "▾"}</span>
              <span>${esc(cat)}</span>
              <span class="tag ${checkedInGroup > 0 ? "tag--primary" : "tag--muted"}">${checkedInGroup} / ${items.length}</span>
            </div>
            <div class="tool-group__actions">
              <button type="button" class="btn btn--ghost btn--sm" data-select-group-unoccupied="${esc(cat)}">选未占用</button>
              <button type="button" class="btn btn--ghost btn--sm" data-clear-group="${esc(cat)}">清空本组</button>
            </div>
          </div>
          ${
            collapsed
              ? ""
              : `<div class="tool-group__grid">
                  ${items
                    .map((t) => {
                      const checked = selectedSet.has(t.name);
                      const occupiedBy = otherOwners.get(t.name) || [];
                      return `
                        <label class="tool-card ${checked ? "is-checked" : ""}">
                          <input type="checkbox" data-tool-check="${esc(t.name)}" ${checked ? "checked" : ""} />
                          <div class="tool-card__body">
                            <div class="tool-card__top">
                              <span class="tool-card__name">${esc(t.name)}</span>
                              ${originTagHtml(t.origin)}
                            </div>
                            <p class="tool-card__desc" title="${esc(t.description)}">${esc(t.description || "无描述")}</p>
                            <div class="tool-card__badges">
                              ${
                                !t.config_ready
                                  ? `<span class="tag tag--warn" title="${esc(t.config_hint)}">${esc(t.config_hint)}</span>`
                                  : ""
                              }
                              ${
                                occupiedBy.length > 0
                                  ? `<span class="tag ${checked ? "tag--warn" : "tag--muted"}">${checked ? "重合: " : "已分配: "}${esc(occupiedBy.join("、"))}</span>`
                                  : ""
                              }
                            </div>
                          </div>
                        </label>
                      `;
                    })
                    .join("")}
                </div>`
          }
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll("[data-toggle-cat]").forEach((hdr) => {
    hdr.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      const cat = hdr.dataset.toggleCat;
      if (state.collapsedCategories.has(cat)) state.collapsedCategories.delete(cat);
      else state.collapsedCategories.add(cat);
      renderMaidToolGroupsOnly(selectedSet, otherOwners);
    });
  });

  listEl.querySelectorAll("[data-select-group-unoccupied]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cat = btn.dataset.selectGroupUnoccupied;
      const items = groups.get(cat) || [];
      for (const item of items) {
        if ((otherOwners.get(item.name)?.length || 0) === 0) {
          selectedSet.add(item.name);
        }
      }
      state.draftMaid.tools = [...selectedSet];
      state.editorDirty = true;
      syncToolModeCounterAndRefresh(selectedSet, otherOwners);
    });
  });

  listEl.querySelectorAll("[data-clear-group]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cat = btn.dataset.clearGroup;
      const items = groups.get(cat) || [];
      for (const item of items) {
        selectedSet.delete(item.name);
      }
      state.draftMaid.tools = [...selectedSet];
      state.editorDirty = true;
      syncToolModeCounterAndRefresh(selectedSet, otherOwners);
    });
  });

  listEl.querySelectorAll("[data-tool-check]").forEach((chk) => {
    chk.addEventListener("change", () => {
      const name = chk.dataset.toolCheck;
      if (chk.checked) selectedSet.add(name);
      else selectedSet.delete(name);
      state.draftMaid.tools = [...selectedSet];
      state.editorDirty = true;
      syncToolModeCounterAndRefresh(selectedSet, otherOwners);
    });
  });
}

function syncToolModeCounterAndRefresh(selectedSet, otherOwners) {
  const modeBtn = document.querySelector('#toolModeSwitch [data-mode="selected"]');
  if (modeBtn) modeBtn.textContent = `指定专属工具 (${selectedSet.size})`;
  const selFilterBtn = document.querySelector('[data-origin-filter="selected"]');
  if (selFilterBtn) selFilterBtn.textContent = `已选 (${selectedSet.size})`;
  renderMaidToolGroupsOnly(selectedSet, otherOwners);
}

async function saveCurrentMaid(setAsDefault = false) {
  if (!state.draftMaid) return;
  const id = String(state.draftMaid.id || "").trim();
  if (!id) {
    showToast("请填写女仆唯一标识 ID", "error");
    document.getElementById("fieldMaidId")?.focus();
    return;
  }
  const originalId = state.isCreatingNew ? null : state.selectedMaidId;
  const original = state.maids.find((m) => m.id === originalId);
  if (state.maids.some((m) => m.id !== originalId && m.id.toLowerCase() === id.toLowerCase())) {
    showToast("女仆 ID 已存在，请更换其他标识", "error");
    document.getElementById("fieldMaidId")?.focus();
    return;
  }
  const pending = state.matrixChanges.get(originalId);
  const keepPending = pending && original && sameTools(original, state.draftMaid);
  if (pending && !keepPending && !sameTools(pending, state.draftMaid) &&
      !(await confirmAction("矩阵中也修改了这位女仆的工具。确定以人设页为准，放弃她在矩阵中的修改吗？"))) {
    return;
  }
  try {
    const res = await saveRoster("maids/save", {
      maid: state.draftMaid,
      original_id: originalId,
      set_as_default: setAsDefault,
    });
    state.maids = res.maids || [];
    state.settings = res.settings || state.settings;
    state.isCreatingNew = false;
    state.selectedMaidId = res.maid?.id || id;
    state.draftMaid = deepClone(state.maids.find((m) => m.id === state.selectedMaidId));
    state.editorDirty = false;
    state.matrixChanges.delete(originalId);
    if (keepPending) state.matrixChanges.set(state.selectedMaidId, pending);
    updateHeaderBadges();
    renderMaidsTab();
    showToast(setAsDefault ? `已保存并将「${state.draftMaid.display_name}」设为默认女仆` : "女仆配置已保存");
  } catch (err) {
    showToast(err.message || "保存失败", "error");
  }
}

async function deleteCurrentMaid() {
  if (!state.selectedMaidId) return;
  const target = state.maids.find((m) => m.id === state.selectedMaidId);
  const id = state.selectedMaidId;
  if (!(await confirmAction(`确定删除女仆「${target?.display_name || id}」及她未保存的修改吗？此操作不可撤销。`))) {
    return;
  }
  try {
    const res = await saveRoster("maids/delete", { id });
    state.maids = res.maids || [];
    state.settings = res.settings || state.settings;
    state.selectedMaidId = state.maids[0]?.id || null;
    state.draftMaid = state.selectedMaidId
      ? deepClone(state.maids.find((m) => m.id === state.selectedMaidId))
      : null;
    state.editorDirty = false;
    state.matrixChanges.delete(id);
    updateHeaderBadges();
    renderMaidsTab();
    showToast("女仆已删除");
  } catch (err) {
    showToast(err.message || "删除失败", "error");
  }
}

/* ===========================
 * 手动从 AstrBot 人设导入弹窗
 * =========================== */
function openImportPersonasModal() {
  const backdrop = document.getElementById("modalBackdrop");
  const dialog = document.getElementById("modalDialog");
  if (!backdrop || !dialog) return;

  const sanitizedId = (raw) =>
    String(raw || "maid")
      .trim()
      .replace(/[^a-zA-Z0-9_\-\u4e00-\u9fff]/g, "_")
      .slice(0, 64) || "maid";
  const existingIds = new Set(state.maids.map((m) => m.id.toLowerCase()));
  const personas = state.astrbotPersonas;

  dialog.innerHTML = `
    <div class="modal-head">
      <h3>从 AstrBot 人设手动导入女仆</h3>
      <button type="button" class="btn btn--ghost btn--sm" id="btnCloseModal">关闭</button>
    </div>
    <div class="modal-body">
      <p style="margin:0 0 6px;font-size:12.5px;color:var(--text-secondary);">
        勾选需要导入的人设，系统会将其提示词、预设对话与已选工具复制为插件内独立维护的女仆副本。导入后可关闭 AstrBot 原生子代理编排，互不影响。
      </p>
      ${
        personas.length === 0
          ? `<div style="padding:24px;text-align:center;color:var(--text-muted);">未在 AstrBot 中检测到可导入的人设</div>`
          : personas
              .map((p, idx) => {
                const importId = sanitizedId(p.suggested_id || p.persona_id);
                const conflict = existingIds.has(importId.toLowerCase());
                const toolText =
                  p.tool_mode === "all"
                    ? "全部工具"
                    : p.tool_mode === "none"
                      ? "无工具"
                      : `${(p.tools || []).length} 个工具`;
                return `
                  <label class="import-persona-item">
                    <input type="checkbox" data-import-idx="${idx}" ${p.has_subagent_binding && !conflict ? "checked" : ""} />
                    <div style="flex:1;min-width:0;">
                      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                        <strong style="font-size:13.5px;">${esc(p.display_name)} <span style="font-family:var(--font-mono);font-weight:400;font-size:12px;color:var(--text-muted);">→ ID: ${esc(importId)}</span></strong>
                        <div style="display:flex;gap:5px;">
                          ${p.has_subagent_binding ? `<span class="tag tag--primary">含原编排绑定</span>` : ""}
                          <span class="tag tag--muted">${esc(toolText)}</span>
                          ${conflict ? `<span class="tag tag--warn">同名覆盖</span>` : ""}
                        </div>
                      </div>
                      <div style="font-size:12px;color:var(--text-secondary);margin-top:4px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">
                        ${esc(p.public_description || p.system_prompt || "无提示词内容")}
                      </div>
                    </div>
                  </label>
                `;
              })
              .join("")
      }
    </div>
    <div class="modal-foot">
      <button type="button" class="btn btn--secondary btn--sm" id="btnCancelImport">取消</button>
      <button type="button" class="btn btn--primary btn--sm" id="btnConfirmImport" ${personas.length === 0 ? "disabled" : ""}>导入所选女仆</button>
    </div>
  `;

  backdrop.hidden = false;
  const close = () => {
    backdrop.hidden = true;
  };
  document.getElementById("btnCloseModal")?.addEventListener("click", close);
  document.getElementById("btnCancelImport")?.addEventListener("click", close);

  document.getElementById("btnConfirmImport")?.addEventListener("click", async () => {
    const checkedIndices = [...dialog.querySelectorAll("[data-import-idx]:checked")].map((el) =>
      Number(el.dataset.importIdx),
    );
    if (checkedIndices.length === 0) {
      showToast("请至少勾选一个人设", "error");
      return;
    }

    const merged = deepClone(state.maids);
    const imported = new Set();
    const overwritten = [];
    for (const idx of checkedIndices) {
      const p = personas[idx];
      if (!p) continue;
      const maidObj = {
        id: sanitizedId(p.suggested_id || p.persona_id),
        display_name: p.display_name || p.persona_id,
        enabled: true,
        public_description: p.public_description || "",
        system_prompt: p.system_prompt || "",
        provider_id: p.provider_id || "",
        tool_mode: p.tool_mode || "selected",
        tools: Array.isArray(p.tools) ? p.tools : [],
        begin_dialogs: Array.isArray(p.begin_dialogs) ? p.begin_dialogs : [],
        avatar_uin: "",
      };
      const key = maidObj.id.toLowerCase();
      if (imported.has(key)) {
        showToast(`多个导入人设使用相同的 ID「${maidObj.id}」，请分开导入`, "error");
        return;
      }
      imported.add(key);
      const existIdx = merged.findIndex((m) => m.id.toLowerCase() === key);
      if (existIdx >= 0) {
        const current = merged[existIdx];
        if (state.matrixChanges.has(current.id) || (state.editorDirty && state.selectedMaidId === current.id)) {
          showToast(`「${current.id}」还有未保存的修改，请先保存或撤销`, "error");
          return;
        }
        overwritten.push(current.id);
        merged[existIdx] = { ...maidObj, updated_at: current.updated_at };
      } else {
        merged.push(maidObj);
      }
    }

    if (overwritten.length && !(await confirmAction(`导入会覆盖以下女仆的人设和工具，确定继续吗？\n${overwritten.join("、")}`))) {
      return;
    }
    try {
      const res = await saveRoster("maids/batch-save", { maids: merged });
      state.maids = res.maids || [];
      state.settings = res.settings || state.settings;
      if (!state.editorDirty) {
        const current = state.maids.find((m) => m.id === state.selectedMaidId) || state.maids[0];
        state.selectedMaidId = current?.id || null;
        state.isCreatingNew = false;
        state.draftMaid = current ? deepClone(current) : null;
      }
      close();
      updateHeaderBadges();
      renderMaidsTab();
      showToast(`已成功导入 ${imported.size} 位独立女仆`);
    } catch (err) {
      showToast(err.message || "导入失败", "error");
    }
  });
}

/* ===========================
 * TAB 2: 工具分工矩阵（直观消除重合）
 * =========================== */
function renderMatrixTab() {
  const container = document.getElementById("matrixContainer");
  if (!container) return;

  // Rebuild from the current roster so imports and profile edits survive matrix saves.
  const draftMaids = state.maids.map((m) => {
    const assignment = state.matrixChanges.get(m.id) || m;
    return { ...m, tool_mode: assignment.tool_mode, tools: [...(assignment.tools || [])] };
  });
  if (draftMaids.length === 0) {
    container.innerHTML = `
      <div class="surface-card empty-state" style="min-height: 360px;">
        <h3>尚未创建女仆</h3>
        <p>请先在「女仆团编排」标签页创建或导入至少 1 位女仆，随后即可在此处以全局矩阵视图直观分配各女仆的专属工具、一键消除职责重合。</p>
      </div>
    `;
    return;
  }

  const ownersMap = computeToolOwnersMap(draftMaids);
  const totalTools = state.tools.length;
  let assignedCount = 0;
  let overlapCount = 0;
  for (const t of state.tools) {
    const list = ownersMap.get(t.name) || [];
    if (list.length > 0) assignedCount += 1;
    if (list.length > 1) overlapCount += 1;
  }
  const unassignedCount = totalTools - assignedCount;

  const q = state.matrixSearch.trim().toLowerCase();
  const filteredTools = state.tools.filter((t) => {
    const list = ownersMap.get(t.name) || [];
    if (state.matrixFilter === "overlap" && list.length <= 1) return false;
    if (state.matrixFilter === "unassigned" && list.length > 0) return false;
    if (["builtin", "plugin", "mcp"].includes(state.matrixFilter) && t.origin !== state.matrixFilter) return false;
    if (q) {
      const hay = `${t.name} ${t.description} ${t.category}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const grouped = new Map();
  for (const t of filteredTools) {
    const cat = t.category || "其他";
    if (!grouped.has(cat)) grouped.set(cat, []);
    grouped.get(cat).push(t);
  }

  container.innerHTML = `
    <div class="stats-row">
      <div class="surface-card stat-card">
        <span class="stat-card__label">系统/插件/MCP 可用工具总数</span>
        <span class="stat-card__value">${totalTools}</span>
      </div>
      <div class="surface-card stat-card">
        <span class="stat-card__label">已分配工具</span>
        <span class="stat-card__value" style="color:var(--primary)">${assignedCount}</span>
      </div>
      <div class="surface-card stat-card">
        <span class="stat-card__label">未分配工具</span>
        <span class="stat-card__value">${unassignedCount}</span>
      </div>
      <div class="surface-card stat-card">
        <span class="stat-card__label">多女仆重合工具</span>
        <span class="stat-card__value" style="color:${overlapCount > 0 ? "var(--warning)" : "var(--success)"}">${overlapCount}</span>
      </div>
    </div>

    <div class="surface-card matrix-table-card">
      <div class="matrix-toolbar">
        <input type="search" class="input" id="matrixSearchInput" style="max-width:300px;" value="${esc(state.matrixSearch)}" placeholder="筛选工具名称或描述..." />
        <div class="filter-pills">
          ${[
            ["all", "全部工具"],
            ["overlap", `仅看重合 (${overlapCount})`],
            ["unassigned", `未分配 (${unassignedCount})`],
            ["builtin", "系统工具"],
            ["plugin", "插件工具"],
            ["mcp", "MCP"],
          ]
            .map(
              ([k, label]) =>
                `<button type="button" class="filter-pill ${state.matrixFilter === k ? "is-active" : ""}" data-matrix-filter="${k}">${esc(label)}</button>`,
            )
            .join("")}
        </div>
      </div>

      <div class="matrix-list">
        ${
          filteredTools.length === 0
            ? `<div style="padding:28px;text-align:center;color:var(--text-muted);">当前筛选条件下没有工具</div>`
            : [...grouped.entries()]
                .map(
                  ([cat, tools]) => `
              <div class="matrix-cat-header">
                <span>${esc(cat)}</span>
                <span>${tools.length} 项</span>
              </div>
              ${tools
                .map((t) => {
                  const owners = ownersMap.get(t.name) || [];
                  const hasOverlap = owners.length > 1;
                  return `
                    <div class="matrix-row ${hasOverlap ? "has-overlap" : ""}">
                      <div>
                        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                          <strong style="font-family:var(--font-mono);font-size:12.5px;">${esc(t.name)}</strong>
                          ${originTagHtml(t.origin)}
                          ${!t.config_ready ? `<span class="tag tag--warn">${esc(t.config_hint)}</span>` : ""}
                          ${hasOverlap ? `<span class="tag tag--warn">${owners.length} 人重合</span>` : ""}
                        </div>
                        <div style="font-size:12px;color:var(--text-secondary);margin-top:3px;">${esc(t.description || "无描述")}</div>
                      </div>
                      <div class="matrix-maids-pills">
                        ${draftMaids
                          .map((m) => {
                            if (m.tool_mode === "all") {
                              return `<span class="maid-assign-chip is-all-mode" title="该女仆处于全部工具模式">${esc(m.display_name || m.id)} (全能)</span>`;
                            }
                            const assigned =
                              m.tool_mode === "selected" && Array.isArray(m.tools) && m.tools.includes(t.name);
                            return `<button type="button" class="maid-assign-chip ${assigned ? "is-assigned" : ""}" data-matrix-maid="${esc(m.id)}" data-matrix-tool="${esc(t.name)}" title="点击切换挂载；按住 Alt/Shift 点击可设为该女仆独占">${esc(m.display_name || m.id)}</button>`;
                          })
                          .join("")}
                      </div>
                    </div>
                  `;
                })
                .join("")}
            `,
                )
                .join("")
        }
      </div>
    </div>

    ${
      state.matrixChanges.size
        ? `
      <div class="sticky-save-bar">
        <span style="font-size:13px;font-weight:600;">工具分工矩阵有未保存的调整</span>
        <button type="button" class="btn btn--ghost btn--sm" id="btnResetMatrix">撤销修改</button>
        <button type="button" class="btn btn--primary btn--sm" id="btnSaveMatrix">保存全部分工</button>
      </div>
    `
        : ""
    }
  `;

  document.getElementById("matrixSearchInput")?.addEventListener("input", (e) => {
    state.matrixSearch = e.target.value;
    renderMatrixTab();
    const inp = document.getElementById("matrixSearchInput");
    if (inp) {
      inp.focus();
      inp.setSelectionRange(inp.value.length, inp.value.length);
    }
  });

  container.querySelectorAll("[data-matrix-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.matrixFilter = btn.dataset.matrixFilter;
      renderMatrixTab();
    });
  });

  container.querySelectorAll("[data-matrix-maid]").forEach((chip) => {
    chip.addEventListener("click", (e) => {
      const maidId = chip.dataset.matrixMaid;
      const toolName = chip.dataset.matrixTool;
      const exclusive = e.altKey || e.shiftKey;

      for (const [index, m] of draftMaids.entries()) {
        if (m.tool_mode === "all") continue;
        if (!Array.isArray(m.tools)) m.tools = [];
        if (m.id === maidId) {
          m.tool_mode = "selected";
          if (exclusive) {
            if (!m.tools.includes(toolName)) m.tools.push(toolName);
          } else {
            const idx = m.tools.indexOf(toolName);
            if (idx >= 0) m.tools.splice(idx, 1);
            else m.tools.push(toolName);
          }
        } else if (exclusive && m.tool_mode === "selected") {
          m.tools = m.tools.filter((t) => t !== toolName);
        }
        if (sameTools(m, state.maids[index])) {
          state.matrixChanges.delete(m.id);
        } else {
          state.matrixChanges.set(m.id, { tool_mode: m.tool_mode, tools: m.tools });
        }
      }
      renderMatrixTab();
    });
  });

  document.getElementById("btnResetMatrix")?.addEventListener("click", () => {
    state.matrixChanges.clear();
    renderMatrixTab();
  });

  document.getElementById("btnSaveMatrix")?.addEventListener("click", async () => {
    const selected = state.maids.find((m) => m.id === state.selectedMaidId);
    const pending = state.matrixChanges.get(state.selectedMaidId);
    if (pending && selected && state.editorDirty && !sameTools(state.draftMaid, selected) &&
        !sameTools(state.draftMaid, pending) &&
        !(await confirmAction("人设页也修改了这位女仆的工具。确定使用矩阵分工，保留人设页的其他修改吗？"))) {
      return;
    }
    try {
      const res = await saveRoster("maids/batch-save", { maids: draftMaids });
      state.maids = res.maids || [];
      state.settings = res.settings || state.settings;
      state.matrixChanges.clear();
      const saved = state.maids.find((m) => m.id === state.selectedMaidId);
      if (saved && pending) {
        state.draftMaid.tool_mode = saved.tool_mode;
        state.draftMaid.tools = [...saved.tools];
        state.draftMaid.updated_at = saved.updated_at;
      }
      updateHeaderBadges();
      renderMatrixTab();
      showToast("工具分工矩阵已保存生效");
    } catch (err) {
      showToast(err.message || "保存分工失败", "error");
    }
  });
}

/* ===========================
 * TAB 3: 大小姐与全局策略
 * =========================== */
function renderSettingsTab() {
  const container = document.getElementById("settingsContainer");
  if (!container) return;

  const s = state.settingsDraft || {};
  const retained = Array.isArray(s.retained_tool_names) ? s.retained_tool_names : [];
  const enabledMaids = state.maids.filter((m) => m.enabled);

  container.innerHTML = `
    <div class="settings-container-inner">
      <!-- 卡片 1: 大小姐（主模型）职责隔离 -->
      <div class="surface-card settings-card">
        <div>
          <h3 class="section-title">大小姐（主模型）工具隔离与默认路由</h3>
          <p class="section-hint">保持主对话上下文纯净自然，仅通过 call_maid 委托幕后女仆执行操作</p>
        </div>

        <div class="switch-row">
          <div class="switch-row__text">
            <div class="switch-row__title">启用泡泡代理女仆系统</div>
            <div class="switch-row__desc">关闭后插件暂停接管主模型工具集，恢复普通对话模式</div>
          </div>
          <label class="toggle"><input type="checkbox" data-setting-bool="enabled" ${s.enabled !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
        </div>

        <div class="form-grid">
          <div class="field">
            <label class="field__label"><span>默认调度女仆</span><span class="field__hint">call_maid 未指定 agent_name 时回退使用</span></label>
            <select class="select" id="settingDefaultMaid">
              ${
                enabledMaids.length === 0
                  ? `<option value="">（尚未配置启用的女仆）</option>`
                  : enabledMaids
                      .map(
                        (m) =>
                          `<option value="${esc(m.id)}" ${s.default_agent_name === m.id ? "selected" : ""}>${esc(m.display_name || m.id)} (${esc(m.id)})</option>`,
                      )
                      .join("")
              }
            </select>
          </div>

          <div class="field">
            <label class="field__label"><span>派单附带用户原话</span><span class="field__hint">防止大小姐转述遗漏细节</span></label>
            <select class="select" id="settingIncludeRawInput">
              <option value="true" ${s.include_raw_user_input ? "selected" : ""}>开启（附带对方原话 + 大小姐指令）</option>
              <option value="false" ${!s.include_raw_user_input ? "selected" : ""}>关闭（仅发送大小姐显式请求）</option>
            </select>
          </div>
        </div>

        <div class="switch-row">
          <div class="switch-row__text">
            <div class="switch-row__title">隐藏大小姐原生工具（推荐开启）</div>
            <div class="switch-row__desc">开启后，大小姐仅可见 call_maid 及下方明确指定的少量保留工具</div>
          </div>
          <label class="toggle"><input type="checkbox" data-setting-bool="hide_native_tools" ${s.hide_native_tools !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
        </div>

        <div class="switch-row">
          <div class="switch-row__text">
            <div class="switch-row__title">屏蔽 AstrBot 原生子代理工具（transfer_to_* / spawn_agent）</div>
            <div class="switch-row__desc">即便未关闭 AstrBot 子代理功能，也自动对大小姐屏蔽原生转移工具，避免两套编排冲突</div>
          </div>
          <label class="toggle"><input type="checkbox" data-setting-bool="hide_transfer_tools" ${s.hide_transfer_tools !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
        </div>

        <div class="field">
          <div class="field__label">
            <span>大小姐额外直持工具（retained_tool_names · 已选 ${retained.length} 项）</span>
            <button type="button" class="btn btn--secondary btn--sm" id="btnPickRetainedTools">选择保留工具</button>
          </div>
          <div class="retained-chips">
            ${
              retained.length === 0
                ? `<span style="font-size:12px;color:var(--text-muted);">未额外保留工具（大小姐仅持有 call_maid，上下文最纯净）</span>`
                : retained
                    .map(
                      (name) =>
                        `<span class="chip-removable">${esc(name)}<button type="button" data-remove-retained="${esc(name)}" title="移除">&times;</button></span>`,
                    )
                    .join("")
            }
          </div>
        </div>
      </div>

      <!-- 卡片 2: 虚拟工作间与会话参数 -->
      <div class="surface-card settings-card">
        <div>
          <h3 class="section-title">虚拟工作间与后台执行控制</h3>
          <p class="section-hint">隔离异步插件主动发消息的行为，由女仆验收后再交回大小姐转述</p>
        </div>

        <div class="form-grid">
          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">启用虚拟工作间</div>
              <div class="switch-row__desc">捕获异步生图/耗时插件推送并支持 finish_maid 协议</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="virtual_session_enabled" ${s.virtual_session_enabled !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>

          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">同会话单女仆串行保护</div>
              <div class="switch-row__desc">防止同一群聊/私聊同时并发多个女仆导致回复交错</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="single_maid_only" ${s.single_maid_only !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>

          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">启用女仆工作记忆持久化</div>
              <div class="switch-row__desc">支持补充追问（steer）与查看历史工作记录</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="session_enabled" ${s.session_enabled !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>

          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">调试：打印完整 LLM 原始日志</div>
              <div class="switch-row__desc">仅排障时开启，避免日志包含过多上下文</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="log_raw_llm_io" ${s.log_raw_llm_io ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>
        </div>

        <div class="form-grid form-grid--3">
          <div class="field">
            <label class="field__label"><span>Session 超时（分钟）</span></label>
            <input type="number" min="1" class="input" data-setting-int="session_timeout_minutes" value="${esc(s.session_timeout_minutes ?? 20)}" />
          </div>
          <div class="field">
            <label class="field__label"><span>虚拟工作间最大轮数</span></label>
            <input type="number" min="1" class="input" data-setting-int="max_maid_rounds" value="${esc(s.max_maid_rounds ?? 8)}" />
          </div>
          <div class="field">
            <label class="field__label"><span>等待异步结果超时（秒）</span></label>
            <input type="number" min="5" class="input" data-setting-int="external_result_timeout_seconds" value="${esc(s.external_result_timeout_seconds ?? 300)}" />
          </div>
          <div class="field">
            <label class="field__label"><span>部分交付后驻留监听（秒）</span></label>
            <input type="number" min="1" class="input" data-setting-int="delivered_linger_seconds" value="${esc(s.delivered_linger_seconds ?? 180)}" />
          </div>
          <div class="field">
            <label class="field__label"><span>外部推送合并防抖（秒）</span></label>
            <input type="number" min="0" class="input" data-setting-int="supplement_debounce_seconds" value="${esc(s.supplement_debounce_seconds ?? 5)}" />
          </div>
          <div class="field">
            <label class="field__label"><span>最大补充交付次数</span></label>
            <input type="number" min="1" class="input" data-setting-int="max_supplement_messages" value="${esc(s.max_supplement_messages ?? 3)}" />
          </div>
        </div>
      </div>

      <!-- 卡片 3: QQ 合并转发工作记录展示 -->
      <div class="surface-card settings-card">
        <div>
          <h3 class="section-title">女仆工作记录（QQ 合并转发 Trace）</h3>
          <p class="section-hint">配置发送给聊天窗口的工作记录展示粒度与默认角色节点外观</p>
        </div>

        <div class="form-grid">
          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">任务交付后自动发送工作记录</div>
              <div class="switch-row__desc">仅在支持合并转发的平台（如 OneBot/aiocqhttp）生效</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="maid_trace_auto_send" ${s.maid_trace_auto_send !== false ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>

          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">显示模型可见思考过程</div>
              <div class="switch-row__desc">系统提示词与加密签名始终隐藏</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="maid_trace_show_reasoning" ${s.maid_trace_show_reasoning ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>

          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">显示工具调用与脱敏参数</div>
              <div class="switch-row__desc">自动对 token / key / password 等字段脱敏</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="maid_trace_show_tool_calls" ${s.maid_trace_show_tool_calls ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>

          <div class="switch-row">
            <div class="switch-row__text">
              <div class="switch-row__title">显示工具返回原始结果</div>
              <div class="switch-row__desc">内容较长时会自动截断</div>
            </div>
            <label class="toggle"><input type="checkbox" data-setting-bool="maid_trace_show_tool_results" ${s.maid_trace_show_tool_results ? "checked" : ""} /><span class="toggle__track"></span></label>
          </div>
        </div>

        <div class="form-grid">
          <div class="field">
            <label class="field__label"><span>大小姐节点昵称</span></label>
            <input type="text" class="input" data-setting-str="maid_trace_mistress_name" value="${esc(s.maid_trace_mistress_name ?? "大小姐")}" />
          </div>
          <div class="field">
            <label class="field__label"><span>大小姐节点 QQ 号（留空用机器人 QQ）</span></label>
            <input type="text" class="input" data-setting-str="maid_trace_mistress_uin" value="${esc(s.maid_trace_mistress_uin ?? "")}" />
          </div>
          <div class="field">
            <label class="field__label"><span>全局女仆统称昵称（留空用各女仆展示名）</span></label>
            <input type="text" class="input" data-setting-str="maid_trace_maid_name" value="${esc(s.maid_trace_maid_name ?? "")}" placeholder="留空则自动显示对应女仆的展示名称" />
          </div>
          <div class="field">
            <label class="field__label"><span>默认女仆节点 QQ 号（可被女仆专属 QQ 覆盖）</span></label>
            <input type="text" class="input" data-setting-str="maid_trace_maid_uin" value="${esc(s.maid_trace_maid_uin ?? "")}" />
          </div>
        </div>
      </div>

      <!-- 卡片 4: 协议与提示词高级模板 -->
      <div class="surface-card settings-card">
        <div>
          <h3 class="section-title">提示词与协调协议模板（高级）</h3>
          <p class="section-hint">按需微调大小姐与虚拟工作间的衔接措辞，支持一键恢复默认</p>
        </div>

        ${[
          ["mistress_prompt_injection", "大小姐调度规则注入（追加至主模型 System Prompt）", ""],
          ["dispatch_prompt_template", "女仆派单包装模板", "占位符: {user_input_block} {maid_full_reply_block} {maid_request_block}"],
          ["maid_protocol_prompt_injection", "虚拟工作间女仆协议注入", "约束 finish_maid / ask_mistress / wait_for_maid_result"],
          ["external_result_message_template", "外部异步工具输出包装模板", "占位符: {message_text} {attachments_block}"],
          ["mistress_follow_up_template", "女仆交付结果后大小姐追答说明", ""],
        ]
          .map(
            ([key, title, hint]) => `
          <details class="prompt-accordion">
            <summary>
              <span>${esc(title)}</span>
              <span class="field__hint">${esc(hint)}</span>
            </summary>
            <div class="prompt-accordion__body">
              <textarea class="textarea textarea--mono" rows="6" data-setting-str="${key}">${esc(s[key] ?? "")}</textarea>
              <div style="display:flex;justify-content:flex-end;">
                <button type="button" class="btn btn--ghost btn--sm" data-reset-default="${key}">恢复默认模板</button>
              </div>
            </div>
          </details>
        `,
          )
          .join("")}
      </div>
    </div>

    <div id="settingsSaveBar" class="sticky-save-bar" ${state.settingsDirty ? "" : "hidden"}>
      <span style="font-size:13px;font-weight:600;">全局策略有未保存的更改</span>
      <button type="button" class="btn btn--ghost btn--sm" id="btnResetSettings">放弃更改</button>
      <button type="button" class="btn btn--primary btn--sm" id="btnSaveSettings">保存全局策略</button>
    </div>
  `;

  const markSettingsDirty = () => {
    state.settingsDirty = true;
    document.getElementById("settingsSaveBar").hidden = false;
  };

  container.querySelectorAll("[data-setting-bool]").forEach((chk) => {
    chk.addEventListener("change", () => {
      state.settingsDraft[chk.dataset.settingBool] = chk.checked;
      markSettingsDirty();
    });
  });

  document.getElementById("settingDefaultMaid")?.addEventListener("change", (e) => {
    state.settingsDraft.default_agent_name = e.target.value;
    markSettingsDirty();
  });

  document.getElementById("settingIncludeRawInput")?.addEventListener("change", (e) => {
    state.settingsDraft.include_raw_user_input = e.target.value === "true";
    markSettingsDirty();
  });

  container.querySelectorAll("[data-setting-int]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const parsed = parseInt(inp.value, 10);
      if (!Number.isNaN(parsed)) {
        state.settingsDraft[inp.dataset.settingInt] = parsed;
        markSettingsDirty();
      }
    });
  });

  container.querySelectorAll("[data-setting-str]").forEach((inp) => {
    inp.addEventListener("input", () => {
      state.settingsDraft[inp.dataset.settingStr] = inp.value;
      markSettingsDirty();
    });
  });

  container.querySelectorAll("[data-reset-default]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.resetDefault;
      if (key in state.defaults) {
        state.settingsDraft[key] = state.defaults[key];
        state.settingsDirty = true;
        renderSettingsTab();
      }
    });
  });

  container.querySelectorAll("[data-remove-retained]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.removeRetained;
      state.settingsDraft.retained_tool_names = (state.settingsDraft.retained_tool_names || []).filter(
        (n) => n !== target,
      );
      state.settingsDirty = true;
      renderSettingsTab();
    });
  });

  document.getElementById("btnPickRetainedTools")?.addEventListener("click", () => openRetainedToolsModal());

  document.getElementById("btnResetSettings")?.addEventListener("click", () => {
    state.settingsDraft = deepClone(state.settings);
    state.settingsDirty = false;
    renderSettingsTab();
  });

  document.getElementById("btnSaveSettings")?.addEventListener("click", async () => {
    try {
      const res = await state.bridge.apiPost("settings/save", { settings: state.settingsDraft });
      state.settings = res.settings || state.settingsDraft;
      state.settingsDraft = deepClone(state.settings);
      state.settingsDirty = false;
      updateHeaderBadges();
      renderSettingsTab();
      showToast("全局策略已保存生效");
    } catch (err) {
      showToast(err.message || "保存设置失败", "error");
    }
  });
}

function openRetainedToolsModal() {
  const backdrop = document.getElementById("modalBackdrop");
  const dialog = document.getElementById("modalDialog");
  if (!backdrop || !dialog) return;

  const selected = new Set(state.settingsDraft.retained_tool_names || []);
  let search = "";

  const renderList = () => {
    const q = search.trim().toLowerCase();
    const list = state.tools.filter((t) => {
      if (!q) return true;
      return `${t.name} ${t.description} ${t.category}`.toLowerCase().includes(q);
    });
    const listBox = dialog.querySelector("#retainedModalList");
    if (!listBox) return;
    listBox.innerHTML = list
      .map((t) => {
        const isChecked = selected.has(t.name);
        return `
          <label class="tool-card ${isChecked ? "is-checked" : ""}">
            <input type="checkbox" data-ret-tool="${esc(t.name)}" ${isChecked ? "checked" : ""} />
            <div class="tool-card__body">
              <div class="tool-card__top">
                <span class="tool-card__name">${esc(t.name)}</span>
                ${originTagHtml(t.origin)}
              </div>
              <p class="tool-card__desc">${esc(t.description || "无描述")}</p>
            </div>
          </label>
        `;
      })
      .join("");

    listBox.querySelectorAll("[data-ret-tool]").forEach((chk) => {
      chk.addEventListener("change", () => {
        if (chk.checked) selected.add(chk.dataset.retTool);
        else selected.delete(chk.dataset.retTool);
        chk.closest(".tool-card")?.classList.toggle("is-checked", chk.checked);
      });
    });
  };

  dialog.innerHTML = `
    <div class="modal-head">
      <h3>选择大小姐（主模型）额外保留的工具</h3>
      <button type="button" class="btn btn--ghost btn--sm" id="btnCloseRetModal">关闭</button>
    </div>
    <div class="modal-body">
      <input type="search" class="input" id="retModalSearch" placeholder="搜索工具名称或描述（建议仅保留极轻量无污染查询工具）..." />
      <div id="retainedModalList" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px;margin-top:6px;"></div>
    </div>
    <div class="modal-foot">
      <button type="button" class="btn btn--ghost btn--sm" id="btnClearRetTools">全部清空</button>
      <button type="button" class="btn btn--primary btn--sm" id="btnConfirmRetTools">确定选择</button>
    </div>
  `;

  backdrop.hidden = false;
  renderList();

  const close = () => {
    backdrop.hidden = true;
  };
  document.getElementById("btnCloseRetModal")?.addEventListener("click", close);
  document.getElementById("retModalSearch")?.addEventListener("input", (e) => {
    search = e.target.value;
    renderList();
  });
  document.getElementById("btnClearRetTools")?.addEventListener("click", () => {
    selected.clear();
    renderList();
  });
  document.getElementById("btnConfirmRetTools")?.addEventListener("click", () => {
    state.settingsDraft.retained_tool_names = [...selected];
    state.settingsDirty = true;
    close();
    renderSettingsTab();
  });
}

/* ===========================
 * TAB 4: 实时监控与工作记录查看器
 * =========================== */
function syncMonitorPolling() {
  if (state.monitorTimer) {
    clearInterval(state.monitorTimer);
    state.monitorTimer = null;
  }
  if (state.activeTab === "monitor" && state.autoRefreshMonitor) {
    state.monitorTimer = setInterval(() => {
      void refreshMonitorData(true);
    }, 3500);
  }
}

async function refreshMonitorData(silent = false) {
  try {
    const data = await state.bridge.apiGet("monitor", { limit: 60 });
    state.activeTasks = Array.isArray(data.active_tasks) ? data.active_tasks : [];
    state.recentTasks = Array.isArray(data.recent_tasks) ? data.recent_tasks : [];
    state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
    updateHeaderBadges();

    const selected = state.sessions.find((s) => s.session_id === state.selectedSessionId);
    if (!state.selectedSessionId && state.sessions.length > 0) {
      state.selectedSessionId = state.sessions[0].session_id;
      void loadTraceDetail(state.selectedSessionId);
    } else if (state.selectedSessionId && !state.traceLoading) {
      const running = state.activeTasks.some((t) =>
        t.task_id === state.selectedSessionId ||
        t.batch_items?.some((item) => item.session_id === state.selectedSessionId)
      );
      const previous = state.selectedTrace?.session;
      if (!silent || running || (selected && (
        selected.updated_at !== previous?.updated_at || selected.status !== previous?.status
      ))) {
        void loadTraceDetail(state.selectedSessionId, true);
      }
    }

    if (state.activeTab === "monitor") {
      renderMonitorTab();
    }
  } catch (err) {
    if (!silent) showToast(err.message || "刷新监控数据失败", "error");
  }
}

async function loadTraceDetail(sessionId, silent = false) {
  if (!sessionId) return;
  const request = ++state.traceRequest;
  if (!silent) {
    state.traceLoading = true;
    renderMonitorTab();
  }
  try {
    const detail = await state.bridge.apiGet("trace", { session_id: sessionId });
    if (request === state.traceRequest && state.selectedSessionId === sessionId) {
      state.selectedTrace = detail;
    }
  } catch (err) {
    if (request === state.traceRequest && !silent && state.selectedSessionId === sessionId) {
      showToast(err.message || "读取工作记录失败", "error");
      state.selectedTrace = null;
    }
  } finally {
    if (request === state.traceRequest) {
      state.traceLoading = false;
      if (state.activeTab === "monitor") renderMonitorTab();
    }
  }
}

function statusPillForSession(status) {
  const s = String(status || "").toLowerCase();
  if (s === "active" || s === "running") return `<span class="status-pill status-pill--ok">${esc(status)}</span>`;
  if (s === "done" || s === "completed") return `<span class="status-pill status-pill--off">已完成</span>`;
  if (s === "error" || s === "failed") return `<span class="status-pill status-pill--danger">异常</span>`;
  if (s === "stopped") return `<span class="status-pill status-pill--warn">已停止</span>`;
  if (s === "expired") return `<span class="status-pill status-pill--off">已超时</span>`;
  return `<span class="status-pill status-pill--off">${esc(status)}</span>`;
}

function renderMonitorTab() {
  const container = document.getElementById("monitorContainer");
  if (!container) return;

  const q = state.sessionSearch.trim().toLowerCase();
  const filteredSessions = state.sessions.filter((s) => {
    if (!q) return true;
    return `${s.agent_name} ${s.unified_msg_origin} ${s.last_maid_request} ${s.session_id}`
      .toLowerCase()
      .includes(q);
  });

  container.innerHTML = `
    <!-- 顶部：活跃后台任务条 -->
    <div class="surface-card active-tasks-strip">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
        <div style="display:flex;align-items:center;gap:10px;">
          <h3 class="section-title">实时后台执行队列</h3>
          <span class="status-pill ${state.activeTasks.length > 0 ? "status-pill--ok" : "status-pill--off"}">
            ${state.activeTasks.length} 个运行中任务
          </span>
        </div>
        <div style="display:flex;align-items:center;gap:10px;">
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--text-secondary);cursor:pointer;">
            <input type="checkbox" id="chkAutoRefreshMonitor" ${state.autoRefreshMonitor ? "checked" : ""} />
            <span>自动刷新 (3.5s)</span>
          </label>
          <button type="button" class="btn btn--secondary btn--sm" id="btnManualRefreshMonitor">立即刷新</button>
        </div>
      </div>

      ${
        state.activeTasks.length === 0
          ? `<div style="margin-top:6px;font-size:12.5px;color:var(--text-muted);">当前所有女仆均处于空闲待命状态。</div>`
          : `<div class="active-tasks-grid">
              ${state.activeTasks
                .map(
                  (t) => `
                <div class="live-task-card">
                  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                    <strong>女仆: ${esc(t.agent_name)}</strong>
                    <button type="button" class="btn btn--danger btn--sm" data-stop-umo="${esc(t.unified_msg_origin)}">停止任务</button>
                  </div>
                  <div style="font-size:12px;color:var(--text-secondary);">会话: ${esc(t.unified_msg_origin)}</div>
                  <div style="font-size:12.5px;">委托: ${esc(t.maid_request)}</div>
                  <div style="font-size:12px;color:var(--primary);font-weight:550;">
                    ${esc(t.last_reported_progress || t.last_progress || t.last_assistant_output || "正在执行...")}
                  </div>
                </div>
              `,
                )
                .join("")}
            </div>`
      }
    </div>

    <!-- 下方分栏：左侧历史工作记录列表，右侧时间线详情 -->
    <div class="trace-split">
      <aside class="surface-card trace-list-pane">
        <div class="sidebar-header" style="flex-direction:column;align-items:stretch;gap:8px;">
          <div style="display:flex;align-items:center;justify-content:space-between;">
            <h3 class="section-title">工作记录归档 (${state.sessions.length})</h3>
            <button type="button" class="btn btn--ghost btn--sm" id="btnClearClosedSessions" title="清理所有非 active 的历史记录">清理已结束</button>
          </div>
          <input type="search" class="input" id="traceSessionSearch" value="${esc(state.sessionSearch)}" placeholder="按女仆、会话或任务关键词检索..." />
        </div>

        <div class="trace-sessions-scroll">
          ${
            filteredSessions.length === 0
              ? `<div style="padding:24px 12px;text-align:center;color:var(--text-muted);font-size:12.5px;">暂无女仆工作记录</div>`
              : filteredSessions
                  .map((s) => {
                    const selected = s.session_id === state.selectedSessionId;
                    return `
                      <button type="button" class="session-item ${selected ? "is-selected" : ""}" data-select-session="${esc(s.session_id)}">
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
                          <strong style="font-size:13px;">${esc(s.agent_name || "未知女仆")}</strong>
                          ${statusPillForSession(s.status)}
                        </div>
                        <div style="font-size:12px;color:var(--text-secondary);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">
                          ${esc(s.last_maid_request || "（无任务摘要）")}
                        </div>
                        <div style="display:flex;align-items:center;justify-content:space-between;font-size:11px;color:var(--text-muted);">
                          <span>${esc(formatTime(s.updated_at))}</span>
                          <span>${s.tool_call_count || 0} 次工具 · ${s.message_count || 0} 条消息</span>
                        </div>
                      </button>
                    `;
                  })
                  .join("")
          }
        </div>
      </aside>

      <div class="surface-card trace-detail-pane">
        ${renderTraceDetailPaneHtml()}
      </div>
    </div>
  `;

  document.getElementById("chkAutoRefreshMonitor")?.addEventListener("change", (e) => {
    state.autoRefreshMonitor = e.target.checked;
    syncMonitorPolling();
  });

  document.getElementById("btnManualRefreshMonitor")?.addEventListener("click", () => {
    void refreshMonitorData();
  });

  document.getElementById("traceSessionSearch")?.addEventListener("input", (e) => {
    state.sessionSearch = e.target.value;
    renderMonitorTab();
    const inp = document.getElementById("traceSessionSearch");
    if (inp) {
      inp.focus();
      inp.setSelectionRange(inp.value.length, inp.value.length);
    }
  });

  container.querySelectorAll("[data-stop-umo]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await state.bridge.apiPost("monitor/stop", { unified_msg_origin: btn.dataset.stopUmo });
        showToast("已发送停止信号");
        void refreshMonitorData();
      } catch (err) {
        showToast(err.message || "停止任务失败", "error");
      }
    });
  });

  container.querySelectorAll("[data-select-session]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedSessionId = btn.dataset.selectSession;
      void loadTraceDetail(state.selectedSessionId);
    });
  });

  document.getElementById("btnClearClosedSessions")?.addEventListener("click", async () => {
    if (!(await confirmAction("确定清理所有已结束/已超时的历史工作记录文件吗？"))) return;
    try {
      const res = await state.bridge.apiPost("sessions/clear", {});
      state.selectedSessionId = null;
      state.selectedTrace = null;
      showToast(`已清理 ${res.cleared_count ?? 0} 条历史记录`);
      void refreshMonitorData();
    } catch (err) {
      showToast(err.message || "清理失败", "error");
    }
  });

  document.getElementById("btnDeleteCurrentTrace")?.addEventListener("click", async () => {
    const sessionId = state.selectedSessionId;
    if (!sessionId || !(await confirmAction("确定删除这条工作记录吗？"))) return;
    try {
      await state.bridge.apiPost("sessions/delete", { session_id: sessionId });
      state.selectedSessionId = null;
      state.selectedTrace = null;
      showToast("记录已删除");
      void refreshMonitorData();
    } catch (err) {
      showToast(err.message || "删除失败", "error");
    }
  });
}

function renderTraceDetailPaneHtml() {
  if (state.traceLoading) {
    return `<div class="loading-screen"><div class="spinner"></div><p>正在加载工作记录时间线...</p></div>`;
  }
  if (!state.selectedTrace || !state.selectedTrace.session) {
    return `
      <div class="empty-state">
        <h3>选择一条工作记录查看完整执行轨迹</h3>
        <p>可在此检视大小姐下达的指令、女仆的思考推理、每次工具调用的参数与返回值，以及虚拟工作间最终提交给大小姐的交付成果。</p>
      </div>
    `;
  }

  const sess = state.selectedTrace.session;
  const entries = Array.isArray(state.selectedTrace.entries) ? state.selectedTrace.entries : [];

  return `
    <div class="editor-header">
      <div>
        <div style="display:flex;align-items:center;gap:8px;">
          <h3 class="section-title">${esc(sess.maid_display_name || sess.agent_name)}</h3>
          ${statusPillForSession(sess.status)}
          <span class="tag tag--muted" style="font-family:var(--font-mono);">${esc(sess.session_id.slice(0, 12))}</span>
        </div>
        <div class="section-hint">来源会话: ${esc(sess.unified_msg_origin)} · 更新于 ${esc(formatTime(sess.updated_at))}</div>
      </div>
      <div>
        <button type="button" class="btn btn--danger btn--sm" id="btnDeleteCurrentTrace">删除此记录</button>
      </div>
    </div>

    <div class="trace-timeline">
      ${
        entries.length === 0
          ? `<div style="color:var(--text-muted);text-align:center;padding:24px;">该会话尚无消息轨迹</div>`
          : entries.map((entry) => renderTraceEntryHtml(entry)).join("")
      }
    </div>
  `;
}

function renderTraceEntryHtml(entry) {
  const kind = entry.kind || "maid_text";
  if (kind === "protocol_finish") {
    return `
      <div class="trace-node trace-node--protocol_finish">
        <div class="trace-node__head">
          <span>交付成果 · finish_maid (${esc(entry.delivery_status || "completed")})</span>
          <span class="tag tag--primary">${esc(entry.speaker)}</span>
        </div>
        <p class="trace-node__content">${esc(entry.delivery_text || "（无文本结果）")}</p>
        ${
          Array.isArray(entry.attachments) && entry.attachments.length > 0
            ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;">
                ${entry.attachments.map((a) => `<span class="tag tag--muted">附件: ${esc(a)}</span>`).join("")}
              </div>`
            : ""
        }
      </div>
    `;
  }

  if (kind === "tool_call") {
    return `
      <div class="trace-node trace-node--tool_call">
        <div class="trace-node__head">
          <span>调用工具 · <code style="font-family:var(--font-mono);">${esc(entry.tool_name)}</code></span>
          <span class="field__hint">${esc(entry.speaker)}</span>
        </div>
        <pre class="trace-code">${esc(entry.arguments || "{}")}</pre>
      </div>
    `;
  }

  if (kind === "tool_result") {
    return `
      <div class="trace-node trace-node--tool_result">
        <div class="trace-node__head">
          <span>工具返回 · <code style="font-family:var(--font-mono);">${esc(entry.tool_name)}</code></span>
        </div>
        <pre class="trace-code">${esc(entry.text || "（空返回）")}</pre>
      </div>
    `;
  }

  const badgeLabel =
    kind === "mistress"
      ? "大小姐派单 / 补充"
      : kind === "external_result"
        ? "异步消息捕获"
        : kind === "reasoning"
          ? "思考过程"
          : "内部工作日志";

  return `
    <div class="trace-node trace-node--${esc(kind)}">
      <div class="trace-node__head">
        <span>${esc(entry.speaker)}</span>
        <span class="tag tag--muted">${esc(badgeLabel)}</span>
      </div>
      <p class="trace-node__content">${esc(entry.text || "")}</p>
    </div>
  `;
}

/* ===========================
 * 启动初始化
 * =========================== */
async function boot() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  document.getElementById("btnCreateMaid")?.addEventListener("click", () => startCreateNewMaid());
  document.getElementById("btnOpenImportModal")?.addEventListener("click", () => openImportPersonasModal());
  document.getElementById("btnRefreshAll")?.addEventListener("click", async () => {
    if ((state.editorDirty || state.matrixChanges.size || state.settingsDirty) &&
        !(await confirmAction("刷新会放弃所有标签页未保存的修改，确定继续吗？"))) return;
    try {
      await loadBootstrap(true);
      showToast("已重新同步工具目录与配置");
    } catch (err) {
      showToast(err.message || "刷新失败", "error");
    }
  });

  try {
    state.bridge = await resolveBridge();
    await loadBootstrap(false);
  } catch (err) {
    const screen = document.getElementById("loadingScreen");
    if (screen) {
      screen.innerHTML = `
        <div style="max-width:460px;text-align:center;padding:24px;">
          <h3 style="color:var(--danger);margin:0 0 8px;">无法初始化泡泡代理女仆管理台</h3>
          <p style="color:var(--text-secondary);margin:0;">${esc(err.message || String(err))}</p>
        </div>
      `;
    }
  }
}

void boot();
