const state = {
  sessions: [],
  activeSessionId: null,
  activeSession: null,
  config: null,
  longTermItems: [],
  repos: [],
  activeRepos: [],
  activeRepoBranches: {},
  githubRemoteRepos: [],
  githubBranchesCache: {},
  mentionView: "closed",
  mentionFilter: "",
  mentionSelection: {},
  plugins: [],
  githubStatus: null,
  devicePollTimer: null,
  attachedFiles: [],
  usageData: null,
  usageGranularity: "hour",
  usageWindow: 24,
  isStreaming: false,
  liveRun: null,
  activeTab: "tokens",
  selectedRunId: null,
};

const SPARKLE_SVG = `
  <svg viewBox="0 0 24 24" width="20" height="20">
    <path fill="url(#gemGrad1)" d="M12 2L14.5 9.5L22 12L14.5 14.5L12 22L9.5 14.5L2 12L9.5 9.5L12 2Z" />
  </svg>
`;

const $ = (sel) => document.querySelector(sel);

function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdown(raw) {
  if (!raw) return "";
  let text = escHtml(raw);
  const codeBlocks = [];
  text = text.replace(/```([\w-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre><code>${code.trimEnd()}</code></pre>`);
    return `@@CODEBLOCK_${idx}@@`;
  });
  text = text.replace(/`([^`]+)`/g, "<code>$1</code>");
  text = text.replace(/^### (.+)$/gm, "<h3>$1</h3>");
  text = text.replace(/^## (.+)$/gm, "<h2>$1</h2>");
  text = text.replace(/^# (.+)$/gm, "<h1>$1</h1>");
  text = text.replace(/^&gt; (.+)$/gm, "<blockquote>$1</blockquote>");
  text = text.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\*(.+?)\*/g, "<em>$1</em>");
  text = text.replace(/^- (.+)$/gm, "<li>$1</li>");
  text = text.replace(/(<li>[\s\S]*?<\/li>)/g, "<ul>$1</ul>");
  text = text.replace(/<\/ul>\s*<ul>/g, "");
  text = text.replace(/\n\n+/g, "</p><p>");
  text = `<p>${text}</p>`;
  text = text.replace(/<p>\s*(<(?:h[1-3]|ul|blockquote|pre)[\s\S]*?>)/g, "$1");
  text = text.replace(/(<\/(?:h[1-3]|ul|blockquote|pre)>)\s*<\/p>/g, "$1");
  text = text.replace(/<p><\/p>/g, "");
  text = text.replace(/\n/g, "<br/>");
  codeBlocks.forEach((html, idx) => {
    text = text.replace(`@@CODEBLOCK_${idx}@@`, html);
  });
  return text;
}

async function api(url, options = {}) {
  const isFormData = options.body instanceof FormData;
  const headers = isFormData
    ? options.headers || {}
    : { "Content-Type": "application/json", ...(options.headers || {}) };
  const res = await fetch(url, { ...options, headers });
  if (!res.ok) {
    const errText = await res.text();
    throw new Error(errText || `HTTP ${res.status}`);
  }
  return res.json();
}

function initTheme() {
  const saved = localStorage.getItem("mini_agent_theme") || "light";
  document.documentElement.setAttribute("data-theme", saved);
  $("#theme-label").textContent = saved === "dark" ? "Light mode" : "Dark mode";
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("mini_agent_theme", next);
  $("#theme-label").textContent = next === "dark" ? "Light mode" : "Dark mode";
}

async function loadConfig() {
  state.config = await api("/api/config");
  const isLive = state.config.provider_mode !== "mock";
  $("#composer-model-name").textContent = isLive ? (state.config.model === "codex/gpt-6-luna" ? "GPT-6 Luna" : state.config.model) : "Mini Agent";
  $("#composer-model-tag").textContent = isLive ? "" : "Mock";
  $("#btn-composer-model").title = state.config.model || "模型设置";
  $("#btn-composer-permission").textContent = state.config.file_access === "readonly" ? "只读访问" : state.config.approval_mode === "auto" ? "自动审批" : state.config.approval_mode === "deny" ? "写入受限" : "需要确认";
  $("#composer-effort").value = state.config.reasoning_effort || "low";
  $("#composer-effort").hidden = state.config.provider_mode !== "responses";
  $("#pop-item-live").dataset.mode = state.config.provider_mode === "responses" ? "responses" : "openai_compat";
  $("#pop-check-mock").classList.toggle("hidden", isLive);
  $("#pop-check-live").classList.toggle("hidden", !isLive);
  $("#pop-live-name").textContent = state.config.model || "OpenAI-Compatible";
  $("#pop-live-desc").textContent = state.config.has_api_key
    ? `已配置 (${state.config.api_key_masked})`
    : "点击先配置 Base URL 与 API Key";
  updateContextMeter();
}

function updateContextMeter() {
  const pill = $("#ctx-meter-pill");
  const session = state.activeSession;
  const profile = state.config?.resolved_profile || { context_window: 128000, cache_strategy: "implicit_prefix" };
  let ratio = 0;
  let lastIn = 0;
  if (session?.runs?.length) {
    const lastRun = session.runs[session.runs.length - 1];
    if (lastRun.steps?.length) {
      const lastStep = lastRun.steps[lastRun.steps.length - 1];
      ratio = lastStep.llm_request?.context_usage_ratio || 0;
      lastIn = lastStep.llm_response?.usage?.input_tokens || 0;
    }
  }
  const pct = Math.round(ratio * 100);
  const thrPct = Math.round((state.config?.compact_threshold_ratio ?? 0.8) * 100);
  pill.textContent = `Ctx ${pct}%`;
  pill.classList.toggle("warn", pct >= thrPct - 10);
  pill.title = `上下文 ${lastIn} / ${profile.context_window} tokens · Cache: ${profile.cache_strategy} · 自动压缩阈值: ${thrPct}%`;
}

async function loadRepos() {
  state.repos = await api("/api/repos");
  renderRepoPicker();
  renderWorkspaceStrip();
  renderSettingsRepos();
}

function renderRepoPicker() {
  const validIds = new Set(state.repos.map((r) => r.repo_id));
  state.activeRepos = state.activeRepos.filter((id) => validIds.has(id));
  $("#repo-picker-label").textContent = `代码库 (${state.activeRepos.length})`;

  const list = $("#repo-pop-list");
  if (!state.repos.length) {
    list.innerHTML = '<div class="hint" style="padding:8px 10px;">暂未添加代码库，可在输入框输入 @github 选择项目。</div>';
    return;
  }
  list.innerHTML = state.repos
    .map((r) => {
      const checked = state.activeRepos.includes(r.repo_id) ? "checked" : "";
      return `
        <label class="repo-check-item">
          <input type="checkbox" value="${escHtml(r.repo_id)}" ${checked} />
          <div style="min-width:0;flex:1;">
            <div style="font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(r.full_name)}</div>
            <div class="hint">${escHtml(r.branch)} · ${escHtml(r.sync_engine)}</div>
          </div>
        </label>
      `;
    })
    .join("");

  list.querySelectorAll("input[type='checkbox']").forEach((cb) => {
    cb.addEventListener("change", async () => {
      state.activeRepos = Array.from(list.querySelectorAll("input:checked")).map((el) => el.value);
      renderWorkspaceStrip();
      $("#repo-picker-label").textContent = `代码库 (${state.activeRepos.length})`;
      if (state.activeSessionId) {
        await api(`/api/sessions/${state.activeSessionId}/repos`, {
          method: "POST",
          body: JSON.stringify({ active_repos: state.activeRepos }),
        });
      }
    });
  });
}

async function ensureSessionId() {
  if (!state.activeSessionId) {
    await createNewSession();
  }
  return state.activeSessionId;
}

function renderWorkspaceStrip() {
  const strip = $("#workspace-strip");
  if (!strip) return;
  const repoMap = new Map(state.repos.map((r) => [r.repo_id, r]));
  const mounted = state.activeRepos.map((id) => repoMap.get(id)).filter(Boolean);
  $("#repo-picker-label").textContent = `代码库 (${mounted.length})`;

  if (!mounted.length) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }

  strip.classList.remove("hidden");
  const chipsHtml = mounted
    .map((r) => {
      const curBranch = state.activeRepoBranches[r.repo_id] || r.branch || "main";
      let branchWidget = `<span class="ws-branch-tag">@${escHtml(curBranch)}</span>`;
      if (r.source === "github") {
        const cached = state.githubBranchesCache[r.full_name] || [curBranch];
        const opts = Array.from(new Set([curBranch, ...cached]))
          .map((b) => `<option value="${escHtml(b)}" ${b === curBranch ? "selected" : ""}>${escHtml(b)}</option>`)
          .join("");
        branchWidget = `<select class="ws-branch-select" data-ws-branch="${escHtml(r.repo_id)}" data-ws-full="${escHtml(r.full_name)}" title="切换分支">${opts}</select>`;
      }
      return `
        <span class="ws-chip">
          <span>${r.source === "github" ? "🐙" : "📁"} ${escHtml(r.name)}</span>
          ${branchWidget}
          <button type="button" class="ws-rm-btn" data-ws-rm="${escHtml(r.repo_id)}" title="从当前大项目中移除">✕</button>
        </span>
      `;
    })
    .join("");

  strip.innerHTML = `
    <span class="ws-label">🧩 联合大项目 (${mounted.length}):</span>
    ${chipsHtml}
    <button type="button" class="ws-add-btn" id="btn-ws-add-github">+ @github</button>
  `;

  strip.querySelector("#btn-ws-add-github")?.addEventListener("click", (e) => {
    e.stopPropagation();
    openMentionPicker("github", "");
  });

  strip.querySelectorAll("[data-ws-rm]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rid = btn.getAttribute("data-ws-rm");
      state.activeRepos = state.activeRepos.filter((x) => x !== rid);
      delete state.activeRepoBranches[rid];
      renderWorkspaceStrip();
      renderRepoPicker();
      if (state.activeSessionId) {
        await api(`/api/sessions/${state.activeSessionId}/repos`, {
          method: "POST",
          body: JSON.stringify({ active_repos: state.activeRepos }),
        });
      }
    });
  });

  strip.querySelectorAll("[data-ws-branch]").forEach((sel) => {
    sel.addEventListener("focus", async () => {
      const fullName = sel.getAttribute("data-ws-full");
      if (!state.githubBranchesCache[fullName] && state.githubStatus?.logged_in) {
        try {
          const [owner, repo] = fullName.split("/");
          const data = await api(`/api/github/repos/${owner}/${repo}/branches`);
          if (data.branches?.length) {
            state.githubBranchesCache[fullName] = data.branches;
            renderWorkspaceStrip();
          }
        } catch (_) {}
      }
    });
    sel.addEventListener("change", async () => {
      const rid = sel.getAttribute("data-ws-branch");
      const fullName = sel.getAttribute("data-ws-full");
      const newBranch = sel.value;
      const sid = await ensureSessionId();
      sel.disabled = true;
      try {
        const res = await api(`/api/sessions/${sid}/workspace-projects`, {
          method: "POST",
          body: JSON.stringify({
            projects: [{ repo_id: rid, full_name: fullName, branch: newBranch, source: "github" }],
            replace: false,
          }),
        });
        state.repos = res.repos || state.repos;
        state.activeRepos = res.active_repos || state.activeRepos;
        state.activeRepoBranches = res.active_repo_branches || state.activeRepoBranches;
        renderWorkspaceStrip();
        renderRepoPicker();
      } finally {
        sel.disabled = false;
      }
    });
  });
}

function closeMentionPopover() {
  state.mentionView = "closed";
  $("#mention-popover").classList.add("hidden");
}

async function openMentionPicker(view = "root", filterText = "") {
  state.mentionView = view;
  state.mentionFilter = filterText;
  if (view === "github" && state.githubStatus?.logged_in && state.githubRemoteRepos.length === 0) {
    try {
      state.githubRemoteRepos = await api("/api/github/remote-repos");
    } catch (_) {
      state.githubRemoteRepos = [];
    }
  }
  renderMentionPopover();
}

function renderMentionPopover() {
  const pop = $("#mention-popover");
  if (!pop || state.mentionView === "closed") return;
  pop.classList.remove("hidden");

  if (state.mentionView === "root") {
    const localRows = state.repos
      .filter((r) => !state.mentionFilter || r.full_name.toLowerCase().includes(state.mentionFilter.toLowerCase()))
      .slice(0, 6)
      .map((r) => {
        const mounted = state.activeRepos.includes(r.repo_id);
        return `
          <div class="mention-row">
            <label class="mention-row-left">
              <input type="checkbox" data-quick-local="${escHtml(r.repo_id)}" ${mounted ? "checked" : ""} />
              <span>${r.source === "github" ? "🐙" : "📁"} ${escHtml(r.full_name)}</span>
              <span class="hint">(${escHtml(r.branch)})</span>
            </label>
          </div>
        `;
      })
      .join("");

    pop.innerHTML = `
      <div class="mention-head">
        <span>@ 选择工具或联合项目上下文</span>
        <button type="button" class="ws-rm-btn" id="btn-close-mention">✕</button>
      </div>
      <div class="mention-list">
        <button type="button" class="popover-item" id="btn-mention-github">
          <div>
            <div class="popover-title">🐙 @github <span class="popover-tag">多项目与分支</span></div>
            <div class="popover-desc">从已登录的 GitHub 账号多选项目与分支，合并为一个大项目置于输入框上方</div>
          </div>
          <span>→</span>
        </button>
        ${localRows}
      </div>
    `;

    pop.querySelector("#btn-close-mention").addEventListener("click", closeMentionPopover);
    pop.querySelector("#btn-mention-github").addEventListener("click", () => openMentionPicker("github", ""));
    pop.querySelectorAll("[data-quick-local]").forEach((cb) => {
      cb.addEventListener("change", async () => {
        const rid = cb.getAttribute("data-quick-local");
        const sid = await ensureSessionId();
        if (cb.checked) {
          if (!state.activeRepos.includes(rid)) state.activeRepos.push(rid);
        } else {
          state.activeRepos = state.activeRepos.filter((x) => x !== rid);
        }
        await api(`/api/sessions/${sid}/repos`, {
          method: "POST",
          body: JSON.stringify({ active_repos: state.activeRepos }),
        });
        renderWorkspaceStrip();
        renderRepoPicker();
      });
    });
    return;
  }

  // GitHub multi-project + branch picker view
  const loggedIn = Boolean(state.githubStatus?.logged_in);
  const q = (state.mentionFilter || "").toLowerCase();

  const ghItems = loggedIn
    ? state.githubRemoteRepos.filter((r) => !q || r.full_name.toLowerCase().includes(q))
    : [];
  const localItems = state.repos.filter(
    (r) => (!q || r.full_name.toLowerCase().includes(q)) && !ghItems.some((g) => g.full_name === r.full_name)
  );

  const ghRowsHtml = ghItems
    .map((r) => {
      const key = `gh:${r.full_name}`;
      const sel = state.mentionSelection[key];
      const defBr = sel?.branch || r.default_branch || "main";
      const branches = state.githubBranchesCache[r.full_name] || [defBr];
      const opts = Array.from(new Set([defBr, ...branches]))
        .map((b) => `<option value="${escHtml(b)}" ${b === defBr ? "selected" : ""}>${escHtml(b)}</option>`)
        .join("");
      return `
        <div class="mention-row">
          <label class="mention-row-left">
            <input type="checkbox" data-pick-key="${escHtml(key)}" data-pick-source="github" data-pick-full="${escHtml(r.full_name)}" ${sel ? "checked" : ""} />
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">🐙 ${escHtml(r.full_name)}</span>
            ${r.private ? '<span class="pill-tag">Private</span>' : ""}
          </label>
          <select class="mention-branch-sel" data-pick-branch="${escHtml(key)}" data-full-name="${escHtml(r.full_name)}">${opts}</select>
        </div>
      `;
    })
    .join("");

  const localRowsHtml = localItems
    .map((r) => {
      const key = `local:${r.repo_id}`;
      const checked = Boolean(state.mentionSelection[key]) || state.activeRepos.includes(r.repo_id);
      if (checked && !state.mentionSelection[key]) {
        state.mentionSelection[key] = { source: r.source, repo_id: r.repo_id, full_name: r.full_name, branch: r.branch };
      }
      return `
        <div class="mention-row">
          <label class="mention-row-left">
            <input type="checkbox" data-pick-key="${escHtml(key)}" data-pick-source="${escHtml(r.source)}" data-pick-id="${escHtml(r.repo_id)}" data-pick-full="${escHtml(r.full_name)}" data-pick-br="${escHtml(r.branch)}" ${state.mentionSelection[key] ? "checked" : ""} />
            <span>${r.source === "github" ? "🐙" : "📁"} ${escHtml(r.full_name)}</span>
          </label>
          <span class="hint">${escHtml(r.branch)}</span>
        </div>
      `;
    })
    .join("");

  const authNotice = loggedIn
    ? ""
    : `<div class="profile-banner" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
         <span>未登录 GitHub，登录后可直接在输入框多选你账号下的项目与分支</span>
         <button type="button" class="btn-small primary" id="btn-mention-go-login">去登录 GitHub</button>
       </div>`;

  const selectedCount = Object.keys(state.mentionSelection).length;

  pop.innerHTML = `
    <div class="mention-head">
      <span>🐙 @github 多选项目与分支（组成联合大项目）</span>
      <button type="button" class="ws-rm-btn" id="btn-close-mention">✕</button>
    </div>
    ${authNotice}
    <input type="text" class="mention-search" id="mention-search-input" value="${escHtml(state.mentionFilter)}" placeholder="搜索仓库名称..." />
    <div class="mention-list">
      ${ghRowsHtml || localRowsHtml ? ghRowsHtml + localRowsHtml : '<div class="hint" style="padding:10px;">暂无匹配的仓库</div>'}
    </div>
    <div class="mention-foot">
      <span class="hint">已选 ${selectedCount} 个项目将置于输入框上方协同编程</span>
      <div style="display:flex;gap:6px;">
        <button type="button" class="btn-small" id="btn-mention-back">返回</button>
        <button type="button" class="btn-small primary" id="btn-mention-confirm">加入联合大项目 (${selectedCount})</button>
      </div>
    </div>
  `;

  pop.querySelector("#btn-close-mention").addEventListener("click", closeMentionPopover);
  pop.querySelector("#btn-mention-back").addEventListener("click", () => openMentionPicker("root", ""));
  pop.querySelector("#btn-mention-go-login")?.addEventListener("click", () => {
    closeMentionPopover();
    openSettingsModal("repos");
  });

  const searchEl = pop.querySelector("#mention-search-input");
  searchEl.addEventListener("input", () => {
    state.mentionFilter = searchEl.value;
    renderMentionPopover();
    const nextSearch = $("#mention-search-input");
    if (nextSearch) {
      nextSearch.focus();
      nextSearch.setSelectionRange(nextSearch.value.length, nextSearch.value.length);
    }
  });

  pop.querySelectorAll("[data-pick-key]").forEach((cb) => {
    cb.addEventListener("change", () => {
      const key = cb.getAttribute("data-pick-key");
      const source = cb.getAttribute("data-pick-source");
      const fullName = cb.getAttribute("data-pick-full");
      const repoId = cb.getAttribute("data-pick-id");
      const brSel = pop.querySelector(`[data-pick-branch="${CSS.escape(key)}"]`);
      const branch = brSel ? brSel.value : cb.getAttribute("data-pick-br") || "main";
      if (cb.checked) {
        state.mentionSelection[key] = { source, repo_id: repoId, full_name: fullName, branch };
      } else {
        delete state.mentionSelection[key];
      }
      renderMentionPopover();
    });
  });

  pop.querySelectorAll("[data-pick-branch]").forEach((sel) => {
    sel.addEventListener("focus", async () => {
      const fullName = sel.getAttribute("data-full-name");
      if (!state.githubBranchesCache[fullName] && state.githubStatus?.logged_in) {
        try {
          const [owner, repo] = fullName.split("/");
          const data = await api(`/api/github/repos/${owner}/${repo}/branches`);
          if (data.branches?.length) {
            state.githubBranchesCache[fullName] = data.branches;
            renderMentionPopover();
          }
        } catch (_) {}
      }
    });
    sel.addEventListener("change", () => {
      const key = sel.getAttribute("data-pick-branch");
      if (state.mentionSelection[key]) {
        state.mentionSelection[key].branch = sel.value;
      }
    });
  });

  pop.querySelector("#btn-mention-confirm").addEventListener("click", async () => {
    const items = Object.values(state.mentionSelection);
    if (!items.length) {
      closeMentionPopover();
      return;
    }
    const confirmBtn = pop.querySelector("#btn-mention-confirm");
    confirmBtn.disabled = true;
    confirmBtn.textContent = "挂载中...";
    try {
      const sid = await ensureSessionId();
      const res = await api(`/api/sessions/${sid}/workspace-projects`, {
        method: "POST",
        body: JSON.stringify({ projects: items, replace: false }),
      });
      state.repos = res.repos || state.repos;
      state.activeRepos = res.active_repos || state.activeRepos;
      state.activeRepoBranches = res.active_repo_branches || state.activeRepoBranches;
      state.mentionSelection = {};

      // Clean trailing @mention trigger from composer input
      const ta = $("#composer-input");
      ta.value = ta.value.replace(/(?:^|\s)@[^\s]*$/, "").trimStart();
      $("#btn-send").classList.toggle("is-empty", !ta.value.trim());

      closeMentionPopover();
      renderWorkspaceStrip();
      renderRepoPicker();
    } finally {
      confirmBtn.disabled = false;
    }
  });
}

async function loadSessions() {
  state.sessions = await api("/api/sessions");
  renderSidebarSessions();
}

async function selectSession(sessionId) {
  if (state.activeSessionId !== sessionId) state.liveRun = null;
  state.activeSessionId = sessionId;
  state.activeSession = await api(`/api/sessions/${sessionId}`);
  state.activeRepos = listOrEmpty(state.activeSession.active_repos);
  state.activeRepoBranches = state.activeSession.active_repo_branches || {};
  const runs = state.activeSession.runs || [];
  state.selectedRunId = runs.length ? runs[runs.length - 1].run_id : null;
  renderSidebarSessions();
  renderRepoPicker();
  renderWorkspaceStrip();
  updateContextMeter();
  renderChat();
  renderInspector();
}

function listOrEmpty(v) {
  return Array.isArray(v) ? [...v] : [];
}

async function createNewSession() {
  const created = await api("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ title: "New Chat" }),
  });
  await loadSessions();
  await selectSession(created.session_id);
}

async function deleteSession(sessionId, ev) {
  ev.stopPropagation();
  await api(`/api/sessions/${sessionId}`, { method: "DELETE" });
  if (state.activeSessionId === sessionId) {
    state.activeSessionId = null;
    state.activeSession = null;
    state.selectedRunId = null;
  }
  await loadSessions();
  if (state.sessions.length && !state.activeSessionId) {
    await selectSession(state.sessions[0].session_id);
  } else {
    renderChat();
    renderInspector();
  }
}

function renderSidebarSessions() {
  const list = $("#session-list");
  list.innerHTML = "";
  state.sessions.forEach((s) => {
    const item = document.createElement("div");
    item.className = `session-item ${s.session_id === state.activeSessionId ? "active" : ""}`;
    const totalTokens = s.summary?.total_usage?.total_tokens || 0;
    const totalRuns = s.summary?.total_runs || 0;
    item.innerHTML = `
      <div class="session-item-main">
        <div class="session-item-title">${escHtml(s.title || "New Chat")}</div>
        <div class="session-item-meta">${totalRuns} runs · ${totalTokens} tok</div>
      </div>
      <button class="session-del-btn" title="删除会话">✕</button>
    `;
    item.addEventListener("click", () => selectSession(s.session_id));
    item.querySelector(".session-del-btn").addEventListener("click", (ev) => deleteSession(s.session_id, ev));
    list.appendChild(item);
  });
}

function countSubagents(run) {
  let count = 0;
  for (const step of run.steps || []) {
    for (const ex of step.tool_executions || []) {
      if (ex.subagent_trace) count += 1 + countSubagents(ex.subagent_trace);
    }
  }
  return count;
}

function renderToolExecution(ex) {
  let executionBackend = "";
  try { const result=JSON.parse(ex.output); executionBackend = result.backend === "virtual" ? "仿真 Shell" : result.backend === "sandbox" ? "Kubernetes 沙箱" : ""; } catch {}
  const badge = ex.is_error
    ? `<span class="badge-err">Error · ${ex.duration_ms}ms</span>`
    : `<span class="badge-ok">OK · ${ex.duration_ms}ms · ${ex.output_chars} chars</span>`;
  const argsJson = JSON.stringify(ex.parsed_arguments ?? ex.raw_arguments, null, 2);
  let subHtml = "";
  if (ex.subagent_trace) {
    const sub = ex.subagent_trace;
    const subCache = sub.total_usage?.cache_read_tokens || 0;
    subHtml = `
      <div class="subagent-card">
        <div class="subagent-head">
          <span>🤖 Sub-Agent: ${escHtml(sub.agent_name)} (depth=${sub.depth})</span>
          <span class="pill-tag">${sub.total_steps} steps · ${sub.total_usage?.total_tokens || 0} tok (cache ${subCache})</span>
        </div>
        ${(sub.steps || []).map((st) => renderStepBlock(st)).join("")}
      </div>
    `;
  }
  return `
    <div class="tool-card">
      <div class="tool-card-head">
        <span class="tool-name">${escHtml(ex.tool_name)}${executionBackend ? ` · ${executionBackend}` : ""}</span>
        ${badge}
      </div>
      <pre class="code-mini">${escHtml(argsJson)}</pre>
      <pre class="code-mini">${escHtml(ex.output || "(empty)")}</pre>
      ${subHtml}
    </div>
  `;
}

function renderStepBlock(step) {
  const resp = step.llm_response || {};
  const u = resp.usage || {};
  const req = step.llm_request || {};
  const ctxPct = Math.round((req.context_usage_ratio || 0) * 100);
  const reasonHtml = resp.reasoning_content
    ? `<div class="reasoning-note">💭 ${escHtml(resp.reasoning_content)}</div>`
    : "";
  const toolsHtml = (step.tool_executions || []).map(renderToolExecution).join("");
  return `
    <div class="step-block">
      <div class="step-meta">
        <span>Step ${step.step_index} · ${escHtml(resp.model || "")} · Ctx ${ctxPct}%</span>
        <span>in ${u.input_tokens || 0} (cache ${u.cache_read_tokens || 0}) · out ${u.output_tokens || 0} · ${step.duration_ms || 0}ms</span>
      </div>
      ${reasonHtml}
      ${toolsHtml}
    </div>
  `;
}

function renderRunPair(run, isLive = false, isLastRun = false) {
  const totalTok = run.total_usage?.total_tokens || 0;
  const inTok = run.total_usage?.input_tokens || 0;
  const cacheTok = run.total_usage?.cache_read_tokens || 0;
  const outTok = run.total_usage?.output_tokens || 0;
  const reasonTok = run.total_usage?.reasoning_tokens || 0;
  const cachePct = inTok > 0 ? Math.round((cacheTok / inTok) * 100) : 0;
  const subCount = countSubagents(run);
  const sec = ((run.duration_ms || 0) / 1000).toFixed(2);
  const expandedAttr = isLive ? "true" : "false";

  const summaryBits = [
    isLive ? `Thinking (${run.liveStatus || "running"})` : `Thought for ${sec}s`,
    `${run.total_steps || (run.steps || []).length} steps`,
  ];
  const statusLabel = {queued: "排队中", running: "运行中", waiting_approval: "等待确认", cancelling: "停止中", cancelled: "已停止", interrupted: "已中断", error: "执行失败", completed: "已完成", max_steps: "达到步骤上限"}[run.status];
  if (!isLive && statusLabel) summaryBits.unshift(statusLabel);
  if (subCount > 0) summaryBits.push(`${subCount} sub-agents`);

  const stepsHtml = (run.steps || []).map(renderStepBlock).join("");

  const filesHtml = (run.generated_files || []).length
    ? `<div class="generated-files-row">
         ${run.generated_files
           .map(
             (f) => `<a class="file-download-card" href="${escHtml(f.download_url)}" download="${escHtml(f.filename)}">📄 下载 ${escHtml(f.filename)}</a>`
           )
           .join("")}
       </div>`
    : "";

  const suggestionsHtml =
    !isLive && isLastRun && (run.suggestions || []).length
      ? `<div class="suggestions-row">
           ${run.suggestions
             .map((s) => `<button class="suggestion-chip" type="button" data-suggest="${escHtml(s)}">💡 ${escHtml(s)}</button>`)
             .join("")}
         </div>`
      : "";

  const compactedCount = state.activeSession?.compactions?.length || 0;
  const compactBadge =
    !isLive && isLastRun && compactedCount > 0
      ? `<span class="pill-tag warn">已自动压缩 ${compactedCount} 次</span>`
      : "";

  return `
    <div class="msg-user-row">
      <div class="msg-user-bubble">${escHtml(run.input)}</div>
    </div>
    <div class="msg-assistant-row" data-run-id="${escHtml(run.run_id)}">
      <div class="assistant-avatar ${isLive ? "spinning" : ""}">${SPARKLE_SVG}</div>
      <div class="assistant-body">
        <div class="thought-card ${isLive ? "running" : ""}">
          <button class="thought-header" type="button" aria-expanded="${expandedAttr}">
            <div class="thought-header-left">
              <span class="thought-title">${escHtml(summaryBits.join(" · "))}</span>
              <span class="pill-tag">${totalTok} tokens</span>
              <span class="pill-tag cache">${cachePct}% cache</span>
              ${compactBadge}
            </div>
            <span>${isLive ? "▴" : "▾"}</span>
          </button>
          <div class="thought-body ${isLive ? "" : "hidden"}">
            ${stepsHtml || '<div class="reasoning-note">正在规划执行步骤...</div>'}
          </div>
        </div>
        ${
          run.final_answer
            ? `<div class="markdown-body">${renderMarkdown(run.final_answer)}</div>`
            : isLive
            ? ""
            : `<div class="markdown-body"><em>${run.status === "cancelled" ? "任务已停止。" : run.status === "interrupted" ? "任务因服务重启中断，未自动重复执行。" : "(无文本输出)"}</em></div>`
        }
        ${filesHtml}
        ${
          !isLive
            ? `<div class="response-footer">
                 <span class="footer-chip">Self: ${run.self_steps} steps / ${run.self_usage?.total_tokens || 0} tok</span>
                 <span class="footer-chip">Total: ${run.total_steps} steps / ${totalTok} tok</span>
                 <span class="footer-chip">In ${inTok} (Cache ${cacheTok}) · Out ${outTok} (Reason ${reasonTok})</span>
                 <button class="footer-link-btn" data-inspect-run="${escHtml(run.run_id)}">查看 JSON</button>
               </div>`
            : ""
        }
        ${suggestionsHtml}
      </div>
    </div>
  `;
}

function renderChat() {
  const welcome = $("#welcome-state");
  const list = $("#messages-list");
  const runs = state.activeSession?.runs || [];
  const hasContent = runs.length > 0 || state.liveRun !== null;

  welcome.classList.toggle("hidden", hasContent);
  if (!hasContent) {
    list.innerHTML = "";
    return;
  }

  let html = runs.map((r, idx) => renderRunPair(r, false, idx === runs.length - 1 && !state.liveRun)).join("");
  if (state.liveRun) {
    html += renderRunPair(state.liveRun, true, false);
  }
  list.innerHTML = html;

  list.querySelectorAll(".thought-header").forEach((btn) => {
    btn.addEventListener("click", () => {
      const body = btn.nextElementSibling;
      const isHidden = body.classList.toggle("hidden");
      btn.setAttribute("aria-expanded", String(!isHidden));
      btn.lastElementChild.textContent = isHidden ? "▾" : "▴";
    });
  });

  list.querySelectorAll("[data-inspect-run]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedRunId = btn.getAttribute("data-inspect-run");
      $("#inspector-drawer").classList.remove("collapsed");
      setActiveTab("json");
    });
  });

  list.querySelectorAll("[data-suggest]").forEach((btn) => {
    btn.addEventListener("click", () => sendMessage(btn.getAttribute("data-suggest")));
  });

  const scroller = $("#chat-scroll");
  scroller.scrollTop = scroller.scrollHeight;
}

function setActiveTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-tab") === tabName);
  });
  ["tokens", "memory", "json"].forEach((name) => {
    $(`#tab-${name}`).classList.toggle("hidden", name !== tabName);
  });
  renderInspector();
}

function renderInspector() {
  renderTokensTab();
  renderMemoryTab();
  renderJsonTab();
}

function renderTokensTab() {
  const el = $("#tab-tokens");
  const session = state.activeSession;
  if (!session) {
    el.innerHTML = '<div class="panel-box">选择或发起一个对话后，可在此查看细粒度 Token、Cache 命中与上下文压缩明细。</div>';
    return;
  }
  const sum = session.summary || {};
  const su = sum.self_usage || {};
  const tu = sum.total_usage || {};
  const cachePct = tu.input_tokens > 0 ? Math.round((tu.cache_read_tokens / tu.input_tokens) * 100) : 0;

  const runs = session.runs || [];
  const selectedRun = runs.find((r) => r.run_id === state.selectedRunId) || runs[runs.length - 1];
  const lastStep = selectedRun?.steps?.[selectedRun.steps.length - 1];
  const req = lastStep?.llm_request || {};
  const ctxPct = Math.round((req.context_usage_ratio || 0) * 100);
  const compactions = session.compactions || [];

  el.innerHTML = `
    <div class="stat-grid">
      <div class="stat-card">
        <div class="stat-label">Session Total Tokens</div>
        <div class="stat-value">${tu.total_tokens || 0}</div>
        <div class="stat-sub">${sum.total_steps || 0} total steps · ${sum.total_runs || 0} runs</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Self Tokens (不含子Agent)</div>
        <div class="stat-value">${su.total_tokens || 0}</div>
        <div class="stat-sub">${sum.self_steps || 0} self steps</div>
      </div>
    </div>

    <div class="panel-box">
      <h4>Prompt Cache 命中率 (${cachePct}%) · 策略: ${escHtml(req.cache_strategy || "implicit_prefix")}</h4>
      <div class="progress-track"><div class="progress-fill" style="width:${cachePct}%"></div></div>
      <div class="kv-row"><span>Input Tokens (总输入)</span><strong>${tu.input_tokens || 0}</strong></div>
      <div class="kv-row"><span>Cache Read (命中缓存)</span><strong>${tu.cache_read_tokens || 0}</strong></div>
      <div class="kv-row"><span>Cache Write (写入缓存)</span><strong>${tu.cache_write_tokens || 0}</strong></div>
      <div class="kv-row"><span>Uncached Input</span><strong>${tu.uncached_input_tokens || 0}</strong></div>
      <div class="kv-row"><span>Output Tokens (总输出)</span><strong>${tu.output_tokens || 0}</strong></div>
      <div class="kv-row"><span>Reasoning Tokens (思考)</span><strong>${tu.reasoning_tokens || 0}</strong></div>
      <div class="kv-row"><span>Output Text Tokens</span><strong>${tu.output_text_tokens || 0}</strong></div>
    </div>

    <div class="panel-box">
      <h4>上下文窗口与 80% 压缩</h4>
      <div class="kv-row"><span>当前占用率</span><strong>${ctxPct}% / ${req.context_window || 128000}</strong></div>
      <div class="kv-row"><span>已触发压缩次数</span><strong>${compactions.length}</strong></div>
    </div>
  `;
}

async function refreshLongTermMemory(query = "") {
  state.longTermItems = await api(`/api/memory/long-term?query=${encodeURIComponent(query)}`);
  renderMemoryTab();
}

function renderMemoryTab() {
  const el = $("#tab-memory");
  const session = state.activeSession;
  const runs = session?.runs || [];
  const lastRun = runs[runs.length - 1];
  const lastStep = lastRun?.steps?.[lastRun.steps.length - 1];
  const mtrace = lastStep?.memory_trace || {};
  const stState = session?.short_term_state || {};

  const itemsHtml = state.longTermItems.length
    ? state.longTermItems
        .map(
          (item) => `
          <div class="mem-item">
            <div class="mem-item-top">
              <span class="pill-tag">${escHtml(item.category)} · imp ${item.importance}</span>
              <button class="btn-small" data-del-mem="${escHtml(item.id)}">删除</button>
            </div>
            <div>${escHtml(item.content)}</div>
          </div>
        `
        )
        .join("")
    : '<div class="stat-sub">暂无长期记忆，可在下方手动添加或对话触发 save_memory。</div>';

  el.innerHTML = `
    <div class="panel-box">
      <h4>1. Working Memory (临时记忆 · 单次 Run)</h4>
      <div class="kv-row"><span>最近 Step 临时消息数</span><strong>${mtrace.working_messages_count ?? 0}</strong></div>
      <div class="kv-row"><span>Scratchpad Keys</span><strong>${(mtrace.working_scratchpad_keys || []).join(", ") || "无"}</strong></div>
      <div class="kv-row"><span>本次 Run 召回长期记忆</span><strong>${(mtrace.long_term_recalled || []).length} 条</strong></div>
    </div>

    <div class="panel-box">
      <h4>2. Short-Term Memory (短期记忆 · 80% 压缩与水位)</h4>
      <div class="kv-row"><span>全量历史消息数</span><strong>${session?.messages?.length ?? mtrace.short_term_total_messages ?? 0}</strong></div>
      <div class="kv-row"><span>入模消息数</span><strong>${mtrace.short_term_included_messages ?? 0}</strong></div>
      <div class="kv-row"><span>已裁剪/压缩起始偏移</span><strong>${stState.context_start_index ?? mtrace.short_term_trimmed_messages ?? 0}</strong></div>
      <div class="kv-row"><span>摘要缓存存在</span><strong>${stState.context_summary ? "是" : "否"}</strong></div>
    </div>

    <div class="panel-box">
      <h4>3. Long-Term Memory (长期记忆 · 跨会话)</h4>
      <div class="mem-add-form" style="margin-bottom:10px;">
        <input type="text" id="mem-new-content" placeholder="输入要持久记住的内容..." />
        <div style="display:flex;gap:6px;">
          <input type="text" id="mem-new-cat" value="preference" placeholder="category" style="flex:1;" />
          <button class="btn-small" id="btn-add-mem" type="button">添加</button>
        </div>
      </div>
      <div style="display:flex;flex-direction:column;gap:8px;">${itemsHtml}</div>
    </div>
  `;

  el.querySelector("#btn-add-mem")?.addEventListener("click", async () => {
    const content = el.querySelector("#mem-new-content").value.trim();
    const category = el.querySelector("#mem-new-cat").value.trim() || "general";
    if (!content) return;
    await api("/api/memory/long-term", {
      method: "POST",
      body: JSON.stringify({ content, category, importance: 4 }),
    });
    await refreshLongTermMemory();
  });

  el.querySelectorAll("[data-del-mem]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/memory/long-term/${btn.getAttribute("data-del-mem")}`, { method: "DELETE" });
      await refreshLongTermMemory();
    });
  });
}

function renderJsonTab() {
  const el = $("#tab-json");
  if (!state.activeSession) {
    el.innerHTML = '<div class="panel-box">暂无会话 JSON 数据。</div>';
    return;
  }
  const formatted = JSON.stringify(state.activeSession, null, 2);
  el.innerHTML = `
    <div class="json-toolbar">
      <button class="btn-small" id="btn-copy-json">复制 JSON</button>
      <button class="btn-small" id="btn-download-json">下载 .json</button>
    </div>
    <pre class="raw-json-pre">${escHtml(formatted)}</pre>
  `;
  el.querySelector("#btn-copy-json").addEventListener("click", async () => {
    await navigator.clipboard.writeText(formatted);
    el.querySelector("#btn-copy-json").textContent = "已复制 ✓";
  });
  el.querySelector("#btn-download-json").addEventListener("click", () => {
    const blob = new Blob([formatted], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${state.activeSession.session_id}.json`;
    a.click();
    URL.revokeObjectURL(url);
  });
}

function renderAttachedFiles() {
  const wrap = $("#attached-files");
  if (!state.attachedFiles.length) {
    wrap.classList.add("hidden");
    wrap.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  wrap.innerHTML = state.attachedFiles
    .map(
      (f, idx) => `
      <span class="attached-chip">
        📎 ${escHtml(f.filename)}
        <button type="button" data-rm-file="${idx}" title="移除">✕</button>
      </span>
    `
    )
    .join("");
  wrap.querySelectorAll("[data-rm-file]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.attachedFiles.splice(Number(btn.getAttribute("data-rm-file")), 1);
      renderAttachedFiles();
    });
  });
}

async function sendMessage(overrideText = null) {
  if (state.isStreaming) return;
  const inputEl = $("#composer-input");
  let text = (overrideText ?? inputEl.value).trim();
  if (!text && !state.attachedFiles.length) return;
  if (!text) text = "请分析我上传的文件内容";

  if (state.attachedFiles.length && !overrideText) {
    const fileNote = state.attachedFiles.map((f) => `${f.filename} (${f.path})`).join(", ");
    text = `${text}\n\n[已上传文件: ${fileNote}]`;
    state.attachedFiles = [];
    renderAttachedFiles();
  }

  if (!state.activeSessionId) {
    await createNewSession();
  }
  const sendSessionId = state.activeSessionId;

  if (!overrideText) {
    inputEl.value = "";
    inputEl.style.height = "auto";
    $("#btn-send").classList.add("is-empty");
  }

  state.isStreaming = true;
  $("#btn-send").disabled = true;

  state.liveRun = {
    run_id: "live",
    input: text,
    final_answer: "",
    duration_ms: 0,
    self_steps: 0,
    total_steps: 0,
    self_usage: { total_tokens: 0, input_tokens: 0, cache_read_tokens: 0, output_tokens: 0, reasoning_tokens: 0 },
    total_usage: { total_tokens: 0, input_tokens: 0, cache_read_tokens: 0, output_tokens: 0, reasoning_tokens: 0 },
    steps: [],
    liveStatus: "connecting",
  };
  const liveStart = performance.now();
  renderChat();

  try {
    const res = await fetch(`/api/sessions/${state.activeSessionId}/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        request_id: crypto.randomUUID(),
        message: text,
        active_repos: state.activeRepos,
      }),
    });
    if (!res.ok) throw new Error(await res.text());

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const handleEvent = (eventName, data) => {
      if (state.activeSessionId !== sendSessionId) return;
      if (!state.liveRun) return;
      state.liveRun.duration_ms = Math.round(performance.now() - liveStart);
      const isMain = !data.ctx || data.ctx.depth === 0;

      if (eventName === "model_delta") {
        state.liveRun.final_answer += data.text || "";
      } else if (eventName === "step_start" && isMain) {
        state.liveRun.final_answer = "";
        state.liveRun.liveStatus = `Step ${data.step_index} 思考中`;
        state.liveRun.steps.push({
          step_index: data.step_index,
          llm_response: { model: state.config?.model || "mock", usage: {} },
          tool_executions: [],
          duration_ms: 0,
        });
      } else if (eventName === "compaction") {
        state.liveRun.liveStatus = "上下文达到 80%，已自动摘要压缩";
      } else if (eventName === "llm_end" && isMain) {
        const step = state.liveRun.steps.find((s) => s.step_index === data.step_index);
        if (step) {
          step.llm_response = data.llm_response;
          const u = data.llm_response.usage || {};
          state.liveRun.total_steps += 1;
          state.liveRun.total_usage.total_tokens += u.total_tokens || 0;
          state.liveRun.total_usage.input_tokens += u.input_tokens || 0;
          state.liveRun.total_usage.cache_read_tokens += u.cache_read_tokens || 0;
        }
      } else if (eventName === "tool_start" && isMain) {
        state.liveRun.liveStatus = `执行工具 ${data.tool_call.name}`;
      } else if (eventName === "approval_required") {
        state.liveRun.liveStatus = `等待确认工具 ${data.tool_name}`;
        renderApprovalCard(data);
      } else if (eventName === "subagent_start") {
        state.liveRun.liveStatus = `子 Agent ${data.child_ctx.agent_name} 运行中`;
      } else if (eventName === "tool_end" && !isMain) {
        clearApprovalCard(data.execution.tool_call_id);
      } else if (eventName === "tool_end" && isMain) {
        clearApprovalCard(data.execution.tool_call_id);
        const step = state.liveRun.steps.find((s) => s.step_index === data.step_index);
        if (step) {
          step.tool_executions.push(data.execution);
          if (data.execution.subagent_trace) {
            state.liveRun.total_steps += data.execution.subagent_trace.total_steps || 0;
            const su = data.execution.subagent_trace.total_usage || {};
            state.liveRun.total_usage.total_tokens += su.total_tokens || 0;
            state.liveRun.total_usage.input_tokens += su.input_tokens || 0;
            state.liveRun.total_usage.cache_read_tokens += su.cache_read_tokens || 0;
          }
        }
      } else if (eventName === "session_updated") {
        state.activeSession = data.session;
        const runs = state.activeSession.runs || [];
        state.selectedRunId = runs.length ? runs[runs.length - 1].run_id : null;
        state.liveRun = null;
      } else if (eventName === "error") {
        if (state.liveRun) state.liveRun.final_answer = `Error: ${data.error}`;
      }
      renderChat();
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";
      for (const blk of blocks) {
        let evName = "message";
        let dataLine = "";
        for (const line of blk.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
        }
        if (dataLine) handleEvent(evName, JSON.parse(dataLine));
      }
    }
  } catch (err) {
    if (state.liveRun) state.liveRun.final_answer = `请求失败：${err.message}`;
  } finally {
    state.isStreaming = false;
    state.liveRun = null;
    $("#btn-send").disabled = false;
    await loadSessions();
    if (state.activeSessionId) {
      state.activeSession = await api(`/api/sessions/${state.activeSessionId}`);
    }
    updateContextMeter();
    await refreshLongTermMemory();
    renderChat();
    renderInspector();
  }
}

/* --- Settings Center Logic --- */
const STAB_TITLES = {
  general: "通用设置",
  personalization: "个性化",
  models: "模型与缓存",
  usage: "用量统计",
  plugins: "插件与能力",
};

function switchSettingsTab(stab) {
  if (stab === "repos") {
    switchSettingsTab("plugins");
    openPluginConfig("github");
    return;
  }
  document.querySelectorAll(".snav-item").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-stab") === stab);
  });
  Object.keys(STAB_TITLES).forEach((k) => {
    $(`#stab-${k}`).classList.toggle("hidden", k !== stab);
  });
  $("#settings-panel-title").textContent = STAB_TITLES[stab] || "设置";
  if (stab === "usage") loadUsageAnalytics();
  if (stab === "plugins") loadPlugins();

}

async function openSettingsModal(initialTab = "general") {
  const c = state.config || {};
  $("#cfg-workspace-root").value = c.workspace_root || ".";
  $("#cfg-sessions-dir").value = c.sessions_dir || "./sessions";
  $("#cfg-memory-dir").value = c.memory_dir || "./memory";
  $("#cfg-repos-dir").value = c.repos_dir || "./repos";
  $("#cfg-exports-dir").value = c.exports_dir || "./exports";
  $("#cfg-file-access").value = c.file_access || "workspace_rw";
  $("#cfg-allow-network").value = String(c.allow_network ?? true);
  $("#cfg-allow-code-exec").value = String(c.allow_code_exec ?? false);
  $("#cfg-auto-compact").checked = Boolean(c.auto_compact ?? true);
  $("#cfg-compact-pct").value = Math.round((c.compact_threshold_ratio ?? 0.8) * 100);
  $("#cfg-compact-mode").value = c.compact_mode || "summarize";
  $("#cfg-enable-suggestions").checked = Boolean(c.enable_suggestions ?? true);
  $("#cfg-enable-subagent").checked = Boolean(c.enable_subagent ?? true);
  $("#cfg-enable-memory").checked = Boolean(c.enable_memory_tools ?? true);
  $("#cfg-persist-tools").checked = Boolean(c.persist_tool_steps ?? true);
  $("#cfg-record-input").checked = Boolean(c.record_input_messages);

  const p = c.personalization || {};
  $("#per-base-style").value = p.base_style || "default";
  $("#per-warmth").value = p.warmth || "default";
  $("#per-enthusiasm").value = p.enthusiasm || "default";
  $("#per-emoji").value = p.emoji || "default";
  $("#per-visual").value = p.visual_answers || "default";
  $("#per-headers").value = p.headers_and_lists || "default";
  $("#per-custom").value = p.custom_instructions || "";

  $("#cfg-provider-mode").value = c.provider_mode || "mock";
  $("#cfg-base-url").value = c.base_url || "https://api.openai.com/v1";
  $("#cfg-api-key").value = "";
  $("#cfg-key-hint").textContent = c.has_api_key ? `(已配置: ${c.api_key_masked})` : "(未配置)";
  $("#cfg-model").value = c.model || "gpt-4o-mini";
  $("#cfg-custom-ctx").value = c.custom_context_window || "";
  $("#cfg-custom-cache").value = c.custom_cache_strategy || "";
  $("#cfg-system-prompt").value = c.system_prompt || "";
  $("#cfg-max-steps").value = c.max_steps ?? 8;
  $("#cfg-max-depth").value = c.max_depth ?? 1;
  $("#cfg-hwm").value = c.high_watermark_messages ?? 40;
  $("#cfg-lwm").value = c.low_watermark_messages ?? 24;
  $("#cfg-hourly-limit").value = c.hourly_token_limit || "";
  $("#cfg-daily-limit").value = c.daily_token_limit || "";
  $("#cfg-approval-mode").value = c.approval_mode || "ask";
  $("#cfg-approval-min-risk").value = c.approval_min_risk || "write";
  $("#cfg-approval-timeout").value = c.approval_timeout_s ?? 120;

  const prof = c.resolved_profile || {};
  $("#model-profile-banner").innerHTML = `当前模型匹配档案：<strong>${escHtml(prof.display_name || "Mock")}</strong> · Context Window: <strong>${prof.context_window || 128000}</strong> · Cache 策略: <strong>${escHtml(prof.cache_strategy || "implicit_prefix")}</strong>`;
  $("#openai-fields").classList.toggle("hidden", $("#cfg-provider-mode").value === "mock");

  switchSettingsTab(initialTab);
  $("#settings-modal").classList.remove("hidden");
}

async function loadUsageAnalytics() {
  const data = await api(`/api/usage?granularity=${state.usageGranularity}&window=${state.usageWindow}`);
  state.usageData = data;
  const el = $("#usage-analytics-body");
  const t = data.totals || {};
  const u = t.usage || {};
  const b = data.budget || {};
  const buckets = data.buckets || [];

  const maxTok = Math.max(1, ...buckets.map((x) => x.total_tokens));
  const svgW = 600;
  const svgH = 160;
  const barStep = svgW / Math.max(1, buckets.length);
  const barW = Math.max(6, Math.min(26, barStep * 0.62));
  const barsSvg = buckets
    .map((bk, idx) => {
      const x = idx * barStep + (barStep - barW) / 2;
      const totalH = (bk.total_tokens / maxTok) * 120;
      const cacheH = (bk.cache_read_tokens / maxTok) * 120;
      const outH = (bk.output_tokens / maxTok) * 120;
      const uncachedH = Math.max(0, totalH - cacheH - outH);
      const yOut = 132 - outH;
      const yCache = yOut - cacheH;
      const yUncached = yCache - uncachedH;
      const showLbl = buckets.length <= 10 || idx % Math.ceil(buckets.length / 8) === 0;
      return `
        <g>
          <title>${escHtml(bk.label)}: ${bk.total_tokens} tokens (${bk.steps} steps, cache ${bk.cache_read_tokens})</title>
          <rect x="${x.toFixed(1)}" y="${yUncached.toFixed(1)}" width="${barW.toFixed(1)}" height="${uncachedH.toFixed(1)}" fill="#4285f4" rx="2" />
          <rect x="${x.toFixed(1)}" y="${yCache.toFixed(1)}" width="${barW.toFixed(1)}" height="${cacheH.toFixed(1)}" fill="#34a853" rx="2" />
          <rect x="${x.toFixed(1)}" y="${yOut.toFixed(1)}" width="${barW.toFixed(1)}" height="${outH.toFixed(1)}" fill="#9b72cb" rx="2" />
          ${showLbl ? `<text x="${(x + barW / 2).toFixed(1)}" y="150" text-anchor="middle" font-size="10" fill="#747775">${escHtml(bk.label)}</text>` : ""}
        </g>
      `;
    })
    .join("");

  const modelRows = (data.by_model || [])
    .map(
      (m) => `<div class="kv-row"><span>${escHtml(m.model)} (${m.steps} steps)</span><strong>${m.total_tokens} tok (cache ${m.cache_read_tokens})</strong></div>`
    )
    .join("");

  el.innerHTML = `
    <div class="stat-grid" style="margin-top:10px;">
      <div class="stat-card">
        <div class="stat-label">累计总 Tokens</div>
        <div class="stat-value">${u.total_tokens || 0}</div>
        <div class="stat-sub">${t.total_runs || 0} runs · ${t.total_steps || 0} steps</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">平均 Prompt Cache 命中率</div>
        <div class="stat-value">${t.cache_hit_rate || 0}%</div>
        <div class="stat-sub">Main ${t.main_tokens || 0} · Sub ${t.subagent_tokens || 0}</div>
      </div>
    </div>
    <div class="chart-card" style="margin-top:10px;">
      <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:6px;">
        <strong>趋势分布（蓝: Uncached · 绿: Cache Read · 紫: Output）</strong>
        <span class="hint">本小时 ${b.current_hour_tokens || 0} · 今日 ${b.current_day_tokens || 0} tok</span>
      </div>
      <svg viewBox="0 0 ${svgW} ${svgH}" width="100%" height="160">${barsSvg}</svg>
    </div>
    ${modelRows ? `<div class="panel-box" style="margin-top:10px;"><h4>按模型消耗分布</h4>${modelRows}</div>` : ""}
  `;
}

const HEALTH_LABELS = { ok: "正常", degraded: "部分可用", error: "异常", stopped: "未启动" };

function riskPillClass(risk) {
  if (risk === "destructive") return "pill-tag risk-destructive";
  if (risk === "write") return "pill-tag warn";
  return "pill-tag";
}

async function loadPlugins() {
  state.plugins = await api("/api/plugins");
  const grid = $("#plugins-grid");
  grid.innerHTML = state.plugins
    .map((p) => {
      const health = p.health || {};
      const risks = p.tool_risks || {};
      const profiles = (p.agent_profiles || []).map((n) => `<span class="pill-tag cache">🤖 ${escHtml(n)}</span>`).join("");
      return `
      <div class="plugin-card">
        <div class="plugin-head">
          <span class="plugin-name">${escHtml(p.name)}</span>
          <input type="checkbox" data-plugin-toggle="${escHtml(p.id)}" ${p.enabled ? "checked" : ""} />
        </div>
        <div class="plugin-desc">${escHtml(p.description)}</div>
        <div class="plugin-health health-${escHtml(health.status || "stopped")}" title="${escHtml(health.message || "")}">
          ● ${escHtml(HEALTH_LABELS[health.status] || health.status || "")}${health.message ? ` · ${escHtml(health.message)}` : ""}
        </div>
        <div class="plugin-tools">
          ${p.tools.map((t) => `<span class="${riskPillClass(risks[t])}" title="risk: ${escHtml(risks[t] || "read")}">${escHtml(t)}</span>`).join("")}
          ${profiles}
        </div>
        <div class="plugin-actions">
          ${p.has_config ? `<button type="button" class="btn-small" data-plugin-config="${escHtml(p.id)}">配置</button>` : ""}
          ${p.enabled ? `<button type="button" class="btn-small" data-plugin-restart="${escHtml(p.id)}">重连 / 刷新</button>` : ""}
        </div>
      </div>
    `;
    })
    .join("");

  grid.querySelectorAll("[data-plugin-toggle]").forEach((cb) => {
    cb.addEventListener("change", async () => {
      const pid = cb.getAttribute("data-plugin-toggle");
      await api(`/api/plugins/${pid}/toggle`, {
        method: "POST",
        body: JSON.stringify({ enabled: cb.checked }),
      });
      await loadConfig();
      await loadPlugins();
    });
  });
  grid.querySelectorAll("[data-plugin-config]").forEach((btn) => {
    btn.addEventListener("click", () => openPluginConfig(btn.getAttribute("data-plugin-config")));
  });
  grid.querySelectorAll("[data-plugin-restart]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "连接中...";
      try {
        await api(`/api/plugins/${btn.getAttribute("data-plugin-restart")}/restart`, { method: "POST" });
      } catch (err) {
        alert(`重连失败：${err.message}`);
      }
      await loadPlugins();
    });
  });
  await loadMcpServers();
}

function schemaFieldKind(prop) {
  const variants = prop.anyOf ? prop.anyOf.filter((v) => v.type !== "null") : [prop];
  const main = variants.length === 1 ? variants[0] : null;
  if (!main) return "json";
  if (main.enum) return "enum";
  if (main.type === "boolean") return "boolean";
  if (main.type === "integer" || main.type === "number") return "number";
  if (main.type === "string") return "string";
  return "json";
}

function renderSchemaField(key, prop, value) {
  const kind = schemaFieldKind(prop);
  const label = `${escHtml(prop.title || key)}${prop.description ? ` <span class="hint">${escHtml(prop.description)}</span>` : ""}`;
  const attrs = `data-cfg-key="${escHtml(key)}" data-cfg-kind="${kind}"`;
  if (kind === "boolean") {
    return `<div class="form-row form-row-inline"><label><input type="checkbox" ${attrs} ${value ? "checked" : ""}/> ${label}</label></div>`;
  }
  if (kind === "enum") {
    const opts = (prop.enum || (prop.anyOf || []).find((v) => v.enum)?.enum || [])
      .map((o) => `<option value="${escHtml(o)}" ${o === value ? "selected" : ""}>${escHtml(o)}</option>`)
      .join("");
    return `<div class="form-row"><label>${label}</label><select ${attrs}>${opts}</select></div>`;
  }
  if (kind === "number" || kind === "string") {
    const type = kind === "number" ? "number" : prop.format === "password" ? "password" : "text";
    return `<div class="form-row"><label>${label}</label><input type="${type}" ${attrs} value="${escHtml(value ?? "")}" /></div>`;
  }
  return `<div class="form-row"><label>${label}</label><textarea rows="6" spellcheck="false" ${attrs}>${escHtml(JSON.stringify(value ?? null, null, 2))}</textarea></div>`;
}

async function openPluginConfig(pluginId) {
  const panel = $("#plugin-config-panel");
  $("#github-workspace-panel").classList.add("hidden");
  const data = await api(`/api/plugins/${pluginId}/config`);
  const props = (data.schema && data.schema.properties) || {};
  const value = data.value || {};
  panel.innerHTML = `
    <div class="s-group">
      <h3>${pluginId === "github" ? "GitHub 与代码仓库" : `插件配置：${escHtml(pluginId)}`}</h3>
      ${pluginId === "github" ? `<p class="hint">MCP 用于远程读取代码、Issue 和 PR；仓库下载与本地目录在下方管理。保存后可在插件卡片查看连接状态，或点击「重连 / 刷新」。</p>` : ""}
      <p class="hint">显示为 ******** 的值为已保存的密钥，保持不变即可；推荐使用 \${ENV_VAR} 引用环境变量。</p>
      ${Object.entries(props).map(([k, p]) => renderSchemaField(k, p, value[k])).join("")}
      <div style="display:flex;gap:8px;">
        <button type="button" class="btn-small primary" id="btn-plugin-config-save">保存并重启插件</button>
        <button type="button" class="btn-small" id="btn-plugin-config-close">关闭</button>
      </div>
    </div>`;
  panel.classList.remove("hidden");
  if (pluginId === "github") {
    $("#github-workspace-panel").classList.remove("hidden");
    await Promise.all([loadGithubStatus(), loadRepos()]);
  }
  panel.scrollIntoView({ behavior: "smooth", block: "start" });

  $("#btn-plugin-config-close").addEventListener("click", () => {
    panel.classList.add("hidden");
    $("#github-workspace-panel").classList.add("hidden");
  });
  $("#btn-plugin-config-save").addEventListener("click", async () => {
    const payload = {};
    try {
      panel.querySelectorAll("[data-cfg-key]").forEach((el) => {
        const key = el.getAttribute("data-cfg-key");
        const kind = el.getAttribute("data-cfg-kind");
        if (kind === "boolean") payload[key] = el.checked;
        else if (kind === "number") payload[key] = el.value === "" ? null : Number(el.value);
        else if (kind === "json") payload[key] = JSON.parse(el.value || "null");
        else payload[key] = el.value === "" && value[key] == null ? null : el.value;
      });
    } catch (err) {
      alert(`JSON 格式错误：${err.message}`);
      return;
    }
    try {
      await api(`/api/plugins/${pluginId}/config`, { method: "PUT", body: JSON.stringify(payload) });
      panel.classList.add("hidden");
      $("#github-workspace-panel").classList.add("hidden");
      await loadPlugins();
    } catch (err) {
      alert(`保存失败：${err.message}`);
    }
  });
}

async function loadMcpServers() {
  const el = $("#mcp-servers-list");
  if (!el) return;
  let data;
  try {
    data = await api("/api/mcp/servers");
  } catch (err) {
    el.innerHTML = `<div class="hint">加载失败：${escHtml(err.message)}</div>`;
    return;
  }
  const status = data.status || {};
  const row = (name, cfg, source) => {
    const st = status[name] || {};
    const target = cfg.url || [cfg.command, ...(cfg.args || [])].filter(Boolean).join(" ");
    return `
      <div class="mcp-server-row">
        <div>
          <strong>${escHtml(name)}</strong>
          <span class="plugin-health health-${st.status === "connected" ? "ok" : st.status === "error" ? "error" : "stopped"}">● ${escHtml(st.status || "idle")}${st.tool_count != null ? ` · ${st.tool_count} tools` : ""}</span>
          <div class="hint mono">${escHtml(target)}${source === "file" ? " · 来自配置文件" : ""}</div>
          ${st.error ? `<div class="hint" style="color:var(--warn)">${escHtml(st.error)}</div>` : ""}
        </div>
        <div style="display:flex;gap:6px;">
          <button type="button" class="btn-small" data-mcp-test="${escHtml(name)}">测试</button>
          ${source === "config" ? `<button type="button" class="btn-small" data-mcp-edit="${escHtml(name)}">编辑</button><button type="button" class="btn-small" data-mcp-delete="${escHtml(name)}">删除</button>` : ""}
        </div>
      </div>`;
  };
  const rows = [
    ...Object.entries(data.servers || {}).map(([n, c]) => row(n, c, "config")),
    ...Object.entries(data.file_servers || {}).filter(([n]) => !(n in (data.servers || {}))).map(([n, c]) => row(n, c, "file")),
  ];
  el.innerHTML = rows.length
    ? rows.join("")
    : `<div class="hint">尚未配置 MCP 服务器（也可编辑 ${escHtml(data.file)}）。</div>`;

  el.querySelectorAll("[data-mcp-test]").forEach((btn) =>
    btn.addEventListener("click", () => testMcpServer(btn.getAttribute("data-mcp-test")))
  );
  el.querySelectorAll("[data-mcp-edit]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const name = btn.getAttribute("data-mcp-edit");
      $("#mcp-new-name").value = name;
      $("#mcp-new-config").value = JSON.stringify(data.servers[name], null, 2);
    })
  );
  el.querySelectorAll("[data-mcp-delete]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const name = btn.getAttribute("data-mcp-delete");
      if (!confirm(`删除 MCP 服务器 ${name}？`)) return;
      await api(`/api/mcp/servers/${encodeURIComponent(name)}`, { method: "DELETE" });
      await loadPlugins();
    })
  );
}

function showMcpOutput(text) {
  const out = $("#mcp-test-output");
  out.textContent = text;
  out.classList.remove("hidden");
}

async function testMcpServer(name, config) {
  showMcpOutput(`正在连接 ${name} ...`);
  try {
    const res = await api(`/api/mcp/servers/${encodeURIComponent(name)}/test`, {
      method: "POST",
      body: config ? JSON.stringify(config) : "null",
    });
    const tools = (res.tool_details || []).map((t) => `  - ${t.name}: ${t.description}`).join("\n");
    showMcpOutput(
      res.status === "connected" || res.status === "closed"
        ? `✅ ${name} 连接成功（${res.server_name || "server"}），${res.tool_count} 个工具：\n${tools}`
        : `❌ ${name} 连接失败：${res.error || res.status}`
    );
  } catch (err) {
    showMcpOutput(`❌ ${err.message}`);
  }
}

function readMcpForm() {
  const name = $("#mcp-new-name").value.trim();
  const parsed = JSON.parse($("#mcp-new-config").value || "{}");
  return { name, parsed };
}

async function saveMcpServers() {
  let form;
  try {
    form = readMcpForm();
  } catch (err) {
    alert(`JSON 格式错误：${err.message}`);
    return;
  }
  const entries = form.parsed.mcpServers ? Object.entries(form.parsed.mcpServers) : [[form.name, form.parsed]];
  try {
    for (const [name, config] of entries) {
      if (!name) throw new Error("请填写服务器名称");
      await api("/api/mcp/servers", { method: "POST", body: JSON.stringify({ name, config }) });
    }
    $("#mcp-new-name").value = "";
    $("#mcp-new-config").value = "";
    showMcpOutput(`已保存 ${entries.length} 个 MCP 服务器，插件将在后台重新连接。`);
    await loadPlugins();
  } catch (err) {
    alert(`保存失败：${err.message}`);
  }
}

function renderApprovalCard(req) {
  const stack = $("#approval-stack");
  if (!stack || stack.querySelector(`[data-approval-id="${req.approval_id}"]`)) return;
  const card = document.createElement("div");
  card.className = `approval-card risk-${req.risk}`;
  card.setAttribute("data-approval-id", req.approval_id);
  card.setAttribute("data-tool-call-id", req.tool_call_id);
  const args = req.arguments ? JSON.stringify(req.arguments, null, 2) : req.raw_arguments || "{}";
  card.innerHTML = `
    <div class="approval-title">⚠️ 工具调用待确认 <span class="${riskPillClass(req.risk)}">${escHtml(req.risk)}</span></div>
    <div class="approval-meta"><strong>${escHtml(req.tool_name)}</strong> · ${escHtml(req.agent_name)}${req.depth ? ` (子 Agent d=${req.depth})` : ""}</div>
    <pre class="approval-args">${escHtml(args.length > 1500 ? `${args.slice(0, 1500)}…` : args)}</pre>
    <div class="approval-actions">
      <button type="button" class="btn-small" data-decision="reject">拒绝</button>
      <button type="button" class="btn-small primary" data-decision="approve">允许执行</button>
    </div>`;
  card.querySelectorAll("[data-decision]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const approved = btn.getAttribute("data-decision") === "approve";
      card.querySelectorAll("button").forEach((b) => (b.disabled = true));
      try {
        await api(`/api/approvals/${req.approval_id}`, { method: "POST", body: JSON.stringify({ approved }) });
      } catch (err) {
        console.warn("approval decision failed", err);
      }
      card.remove();
    })
  );
  stack.appendChild(card);
}

function clearApprovalCard(toolCallId) {
  const card = document.querySelector(`#approval-stack [data-tool-call-id="${toolCallId}"]`);
  if (card) card.remove();
}

async function loadGithubStatus() {
  state.githubStatus = await api("/api/github/status");
  renderGithubPanel();
}

function renderGithubPanel() {
  const el = $("#github-auth-panel");
  const st = state.githubStatus || {};
  if (st.logged_in) {
    el.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
        <div>
          <strong>已登录 GitHub：@${escHtml(st.username || "user")}</strong>
          <div class="hint">授权方式: ${escHtml(st.auth_method || "oauth")} · Scope: ${escHtml(st.scope || "repo")}</div>
        </div>
        <div style="display:flex;gap:8px;">
          <button type="button" class="btn-small" id="btn-load-remote-repos">加载我的仓库</button>
          <button type="button" class="btn-small" id="btn-gh-logout">退出登录</button>
        </div>
      </div>
      <div id="gh-remote-repos-list" class="repos-list"></div>
    `;
    el.querySelector("#btn-gh-logout").addEventListener("click", async () => {
      await api("/api/github/logout", { method: "POST" });
      await loadGithubStatus();
    });
    el.querySelector("#btn-load-remote-repos").addEventListener("click", async () => {
      const remote = await api("/api/github/remote-repos");
      const box = el.querySelector("#gh-remote-repos-list");
      box.innerHTML = remote.length
        ? remote
            .slice(0, 12)
            .map(
              (r) => `
              <div class="repo-row">
                <div>
                  <strong>${escHtml(r.full_name)}</strong> ${r.private ? '<span class="pill-tag">Private</span>' : ""}
                  <div class="hint">${escHtml(r.description || r.language || "")}</div>
                </div>
                <button type="button" class="btn-small primary" data-pull-remote="${escHtml(r.full_name)}">拉取</button>
              </div>
            `
            )
            .join("")
        : '<div class="hint">未查询到仓库。</div>';
      box.querySelectorAll("[data-pull-remote]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          btn.textContent = "拉取中...";
          await api("/api/repos/pull", {
            method: "POST",
            body: JSON.stringify({ repo_ref: btn.getAttribute("data-pull-remote") }),
          });
          await loadRepos();
          btn.textContent = "已拉取 ✓";
        });
      });
    });
    return;
  }

  el.innerHTML = `
    <div class="form-grid-2">
      <div class="form-row">
        <label>GitHub OAuth Client ID (勾选 Enable Device Flow)</label>
        <input type="text" id="gh-client-id" value="${escHtml(st.client_id || "")}" placeholder="Ov23li..." />
      </div>
      <div class="form-row">
        <label>授权范围 (Scope)</label>
        <select id="gh-scope">
          <option value="repo read:user">公开与私有仓库 (repo)</option>
          <option value="public_repo read:user">仅公开仓库 (public_repo)</option>
        </select>
      </div>
    </div>
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:4px;">
      <button type="button" class="btn-small primary" id="btn-gh-device-start">使用 GitHub 登录</button>
      <span class="hint">Client ID 可复用；授权凭证保存在当前服务的数据目录，同一实例共享。</span>
    </div>
    <div id="gh-device-box" class="hidden"></div>
    <details style="margin-top:6px;">
      <summary class="hint" style="cursor:pointer;">或者直接粘贴 GitHub Personal Access Token</summary>
      <div class="inline-input-row" style="margin-top:8px;">
        <input type="password" id="gh-pat-input" placeholder="ghp_..." />
        <button type="button" class="btn-small" id="btn-gh-pat-save">保存 Token</button>
      </div>
    </details>
  `;

  el.querySelector("#btn-gh-pat-save").addEventListener("click", async () => {
    const token = el.querySelector("#gh-pat-input").value.trim();
    if (!token) return;
    await api("/api/github/token", { method: "POST", body: JSON.stringify({ token }) });
    await loadGithubStatus();
  });

  el.querySelector("#btn-gh-device-start").addEventListener("click", async () => {
    const cid = el.querySelector("#gh-client-id").value.trim();
    const scope = el.querySelector("#gh-scope").value;
    const box = el.querySelector("#gh-device-box");
    try {
      const flow = await api("/api/github/device/start", {
        method: "POST",
        body: JSON.stringify({ client_id: cid, scope }),
      });
      box.classList.remove("hidden");
      box.className = "device-code-box";
      box.innerHTML = `
        <div>请复制下方 8 位设备码并在 GitHub 页面确认授权：</div>
        <div class="device-code-big">${escHtml(flow.user_code)}</div>
        <div style="display:flex;gap:10px;align-items:center;">
          <a class="btn-small primary" href="${escHtml(flow.verification_uri)}" target="_blank" rel="noopener">打开 GitHub 授权页 ↗</a>
          <span id="gh-poll-status" class="hint">正在等待授权确认...</span>
        </div>
      `;
      if (state.devicePollTimer) clearInterval(state.devicePollTimer);
      const intervalMs = Math.max(5000, (flow.interval || 5) * 1000);
      state.devicePollTimer = setInterval(async () => {
        const res = await api("/api/github/device/poll", {
          method: "POST",
          body: JSON.stringify({ client_id: cid, device_code: flow.device_code }),
        });
        if (res.status === "authorized") {
          clearInterval(state.devicePollTimer);
          state.devicePollTimer = null;
          await loadGithubStatus();
        } else if (res.status !== "authorization_pending" && res.status !== "slow_down") {
          clearInterval(state.devicePollTimer);
          state.devicePollTimer = null;
          box.querySelector("#gh-poll-status").textContent = `授权失败: ${res.status}`;
        }
      }, intervalMs);
    } catch (err) {
      box.classList.remove("hidden");
      box.className = "device-code-box";
      box.innerHTML = `<div>${escHtml(err.message)}</div>`;
    }
  });
}

function renderSettingsRepos() {
  const list = $("#settings-repos-list");
  if (!list) return;
  if (!state.repos.length) {
    list.innerHTML = '<div class="hint">暂无本地仓库，请在上方输入 owner/repo 拉取或导入本地目录。</div>';
    return;
  }
  list.innerHTML = state.repos
    .map(
      (r) => `
      <div class="repo-row">
        <div>
          <strong>${escHtml(r.full_name)}</strong>
          <div class="hint">${escHtml(r.local_path)} · ${escHtml(r.branch)} (${escHtml(r.sync_engine)})</div>
        </div>
        <div style="display:flex;gap:6px;">
          ${r.source === "github" ? `<button type="button" class="btn-small" data-sync-repo="${escHtml(r.full_name)}">同步</button>` : ""}
          <button type="button" class="btn-small" data-del-repo="${escHtml(r.repo_id)}">移除</button>
        </div>
      </div>
    `
    )
    .join("");

  list.querySelectorAll("[data-sync-repo]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.textContent = "同步中...";
      await api("/api/repos/pull", {
        method: "POST",
        body: JSON.stringify({ repo_ref: btn.getAttribute("data-sync-repo") }),
      });
      await loadRepos();
    });
  });

  list.querySelectorAll("[data-del-repo]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/repos/${btn.getAttribute("data-del-repo")}`, { method: "DELETE" });
      await loadRepos();
    });
  });
}

function closeModelPopover() {
  $("#model-popover").classList.add("hidden");
  $("#btn-composer-model").setAttribute("aria-expanded", "false");
}

function bindEvents() {
  $("#btn-toggle-sidebar").addEventListener("click", () => $("#sidebar").classList.toggle("collapsed"));
  $("#btn-new-chat").addEventListener("click", createNewSession);
  $("#btn-theme-toggle").addEventListener("click", toggleTheme);
  $("#btn-toggle-inspector").addEventListener("click", () => $("#inspector-drawer").classList.toggle("collapsed"));

  $("#btn-composer-permission").addEventListener("click", () => openSettingsModal("plugins"));
  $("#composer-effort").addEventListener("change", async e => {
    const select=e.target;select.disabled=true;
    try { await api("/api/config", {method:"POST",body:JSON.stringify({reasoning_effort:select.value})}); await loadConfig(); }
    catch(error) { select.value=state.config.reasoning_effort || "low"; alert(error.message); }
    finally {select.disabled=false;}
  });
  $("#btn-open-settings").addEventListener("click", () => openSettingsModal("general"));
  $("#btn-open-repos-settings").addEventListener("click", () => {
    $("#repo-popover").classList.add("hidden");
    openSettingsModal("repos");
  });
  $("#btn-close-settings").addEventListener("click", () => $("#settings-modal").classList.add("hidden"));
  $("#btn-cancel-settings").addEventListener("click", () => $("#settings-modal").classList.add("hidden"));

  document.querySelectorAll(".snav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchSettingsTab(btn.getAttribute("data-stab")));
  });

  $("#btn-repo-picker").addEventListener("click", (e) => {
    e.stopPropagation();
    $("#repo-popover").classList.toggle("hidden");
  });

  $("#btn-composer-model").addEventListener("click", (e) => {
    e.stopPropagation();
    const isHidden = $("#model-popover").classList.toggle("hidden");
    $("#btn-composer-model").setAttribute("aria-expanded", String(!isHidden));
  });

  $("#mention-popover").addEventListener("click", (e) => e.stopPropagation());

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".model-picker-wrap")) closeModelPopover();
    if (!e.target.closest(".repo-picker-wrap")) $("#repo-popover").classList.add("hidden");
    if (!e.target.closest("#mention-popover") && !e.target.closest("#composer-input") && !e.target.closest("#btn-ws-add-github")) {
      closeMentionPopover();
    }
  });

  document.querySelectorAll("#model-popover [data-mode]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const mode = btn.getAttribute("data-mode");
      closeModelPopover();
      if (mode === "openai_compat" && !state.config?.has_api_key) {
        await openSettingsModal("models");
        $("#cfg-provider-mode").value = "openai_compat";
        $("#openai-fields").classList.remove("hidden");
        return;
      }
      await api("/api/config", { method: "POST", body: JSON.stringify({ provider_mode: mode }) });
      await loadConfig();
    });
  });

  $("#btn-popover-settings").addEventListener("click", () => {
    closeModelPopover();
    openSettingsModal("models");
  });

  $("#cfg-provider-mode").addEventListener("change", (e) => {
    $("#openai-fields").classList.toggle("hidden", e.target.value === "mock");
  });

  document.querySelectorAll("#usage-granularity .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#usage-granularity .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.usageGranularity = btn.getAttribute("data-gran");
      state.usageWindow = Number(btn.getAttribute("data-win"));
      loadUsageAnalytics();
    });
  });
  $("#btn-refresh-usage").addEventListener("click", loadUsageAnalytics);

  $("#btn-pull-repo").addEventListener("click", async () => {
    const val = $("#repo-pull-input").value.trim();
    if (!val) return;
    const btn = $("#btn-pull-repo");
    btn.disabled = true;
    btn.textContent = "拉取中...";
    try {
      await api("/api/repos/pull", { method: "POST", body: JSON.stringify({ repo_ref: val }) });
      $("#repo-pull-input").value = "";
      await loadRepos();
    } finally {
      btn.disabled = false;
      btn.textContent = "拉取到本地";
    }
  });

  $("#btn-register-local").addEventListener("click", async () => {
    const val = $("#repo-local-input").value.trim();
    if (!val) return;
    await api("/api/repos/register-local", { method: "POST", body: JSON.stringify({ path: val }) });
    $("#repo-local-input").value = "";
    await loadRepos();
  });

  $("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const customCtx = $("#cfg-custom-ctx").value.trim();
    const customCache = $("#cfg-custom-cache").value;
    const hLimit = $("#cfg-hourly-limit").value.trim();
    const dLimit = $("#cfg-daily-limit").value.trim();

    const payload = {
      workspace_root: $("#cfg-workspace-root").value.trim() || ".",
      sessions_dir: $("#cfg-sessions-dir").value.trim() || "./sessions",
      memory_dir: $("#cfg-memory-dir").value.trim() || "./memory",
      repos_dir: $("#cfg-repos-dir").value.trim() || "./repos",
      exports_dir: $("#cfg-exports-dir").value.trim() || "./exports",
      file_access: $("#cfg-file-access").value,
      allow_network: $("#cfg-allow-network").value === "true",
      allow_code_exec: $("#cfg-allow-code-exec").value === "true",
      auto_compact: $("#cfg-auto-compact").checked,
      compact_threshold_ratio: Number($("#cfg-compact-pct").value || 80) / 100,
      compact_mode: $("#cfg-compact-mode").value,
      enable_suggestions: $("#cfg-enable-suggestions").checked,
      enable_subagent: $("#cfg-enable-subagent").checked,
      enable_memory_tools: $("#cfg-enable-memory").checked,
      persist_tool_steps: $("#cfg-persist-tools").checked,
      record_input_messages: $("#cfg-record-input").checked,
      personalization: {
        base_style: $("#per-base-style").value,
        warmth: $("#per-warmth").value,
        enthusiasm: $("#per-enthusiasm").value,
        emoji: $("#per-emoji").value,
        visual_answers: $("#per-visual").value,
        headers_and_lists: $("#per-headers").value,
        custom_instructions: $("#per-custom").value,
      },
      provider_mode: $("#cfg-provider-mode").value,
      base_url: $("#cfg-base-url").value.trim(),
      model: $("#cfg-model").value.trim(),
      custom_context_window: customCtx ? Number(customCtx) : null,
      custom_cache_strategy: customCache || null,
      system_prompt: $("#cfg-system-prompt").value,
      max_steps: Number($("#cfg-max-steps").value),
      max_depth: Number($("#cfg-max-depth").value),
      high_watermark_messages: Number($("#cfg-hwm").value),
      low_watermark_messages: Number($("#cfg-lwm").value),
      hourly_token_limit: hLimit ? Number(hLimit) : null,
      daily_token_limit: dLimit ? Number(dLimit) : null,
      approval_mode: $("#cfg-approval-mode").value,
      approval_min_risk: $("#cfg-approval-min-risk").value,
      approval_timeout_s: Number($("#cfg-approval-timeout").value || 120),
    };
    const keyVal = $("#cfg-api-key").value.trim();
    if (keyVal) payload.api_key = keyVal;

    await api("/api/config", { method: "POST", body: JSON.stringify(payload) });
    await loadConfig();
    await loadRepos();
    $("#settings-modal").classList.add("hidden");
  });

  $("#btn-mcp-save").addEventListener("click", saveMcpServers);
  $("#btn-mcp-test").addEventListener("click", () => {
    let form;
    try {
      form = readMcpForm();
    } catch (err) {
      alert(`JSON 格式错误：${err.message}`);
      return;
    }
    if (form.parsed.mcpServers) {
      const [name, config] = Object.entries(form.parsed.mcpServers)[0] || [];
      if (name) testMcpServer(name, config);
      return;
    }
    testMcpServer(form.name || "draft", form.parsed);
  });

  $("#btn-upload-file").addEventListener("click", () => $("#file-upload-input").click());
  $("#file-upload-input").addEventListener("change", async (e) => {
    if (!state.activeSessionId) await createNewSession();
    for (const file of e.target.files) {
      const fd = new FormData();
      fd.append("file", file);
      const uploaded = await api(`/api/sessions/${state.activeSessionId}/files`, { method: "POST", body: fd });
      state.attachedFiles.push(uploaded);
    }
    e.target.value = "";
    renderAttachedFiles();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setActiveTab(btn.getAttribute("data-tab")));
  });

  document.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => sendMessage(card.getAttribute("data-prompt")));
  });

  const textarea = $("#composer-input");
  textarea.addEventListener("input", () => {
    textarea.style.height = "auto";
    textarea.style.height = Math.min(textarea.scrollHeight, 180) + "px";
    $("#btn-send").classList.toggle("is-empty", !textarea.value.trim());

    const m = textarea.value.match(/(?:^|\s)@([^\s]*)$/);
    if (m) {
      const q = m[1].toLowerCase();
      if (q === "github" || q === "gh" || q.startsWith("git")) {
        openMentionPicker("github", "");
      } else {
        openMentionPicker("root", q);
      }
    } else if (state.mentionView === "root") {
      closeMentionPopover();
    }
  });
  textarea.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.mentionView !== "closed") {
      closeMentionPopover();
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      closeMentionPopover();
      sendMessage();
    }
  });
  $("#btn-send").addEventListener("click", () => {
    closeMentionPopover();
    sendMessage();
  });
}

let runtimePollBusy = false;
let previousActiveTask = null;
async function refreshRuntime() {
  if (runtimePollBusy || !state.activeSessionId) return;
  runtimePollBusy = true;
  const sid = state.activeSessionId;
  try {
    const tasks = await api(`/api/sessions/${sid}/runs`);
    if (sid !== state.activeSessionId) return;
    const active = tasks.filter(t => !t.ended_at);
    $("#composer-activity").classList.toggle("busy", active.length > 0);
    $("#composer-activity").setAttribute("aria-label", active.length ? "任务进行中" : "就绪");
    $("#composer-activity").title = active.length ? "任务进行中" : "就绪";
    const labels = {queued: "排队中", running: "运行中", waiting_approval: "等待确认", cancelling: "停止中"};
    const box = $("#runtime-status");
    const markup = active.map(t => `<span>${escHtml(labels[t.status] || t.status)} <button type="button" class="btn-small" data-cancel-run="${escHtml(t.id)}" ${t.status === "cancelling" ? "disabled" : ""}>停止任务</button></span>`).join(" ");
    if (box.dataset.markup !== markup) {
      box.dataset.markup = markup;
      box.innerHTML = markup;
    box.querySelectorAll("[data-cancel-run]").forEach(button => button.addEventListener("click", async () => {
      button.disabled = true;
      try { await api(`/api/runs/${button.dataset.cancelRun}/cancel`, {method: "POST"}); }
      catch (err) { box.textContent = err.message; }
    }));
    }
    if (!state.isStreaming && (active.length || previousActiveTask === sid)) {
      state.activeSession = await api(`/api/sessions/${sid}`);
      if (sid !== state.activeSessionId) return;
      renderChat();
      const approvals = await api("/api/approvals");
      for (const request of approvals.filter(r => r.session_id === sid)) renderApprovalCard(request);
      if (!active.length) {
        document.querySelectorAll("[data-approval-id]").forEach(el => el.remove());
        await loadSessions();
      }
    }
    previousActiveTask = active.length ? sid : null;
  } catch (_) { /* Offline: retain the last known state and retry on the next tick. */ }
  finally { runtimePollBusy = false; }
}

async function bootstrap() {
  initTheme();
  bindEvents();
  await loadConfig();
  await loadGithubStatus();
  await loadRepos();
  await loadSessions();
  await refreshLongTermMemory();
  if (state.sessions.length > 0) {
    await selectSession(state.sessions[0].session_id);
  } else {
    renderChat();
    renderInspector();
  }
}

bootstrap().then(() => { refreshRuntime(); setInterval(refreshRuntime, 1000); });
