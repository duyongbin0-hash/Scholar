/* ScholarDual Academic Dual-Core Workstation Frontend */

const state = {
  conversations: [],
  folders: ["默认研究"],
  currentConv: null,
  messages: [],
  attachments: [],
  skills: [],
  memories: [],
  modelsCatalog: null,
  settings: {},
  contextStats: null,
  mode: "claude", // "claude" | "codex" | "both"
  pendingAttachments: [], // uploaded for next message
  streaming: false,
  currentStreamId: null,
  abortController: null,
};

const $ = (id) => document.getElementById(id);

function toast(msg, type = "info") {
  const box = $("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

function fmtTokens(n) {
  if (n >= 1000000) return (n / 1000000).toFixed(2) + "M";
  if (n >= 1000) return (n / 1000).toFixed(1) + "K";
  return String(n);
}

function fmtBytes(b) {
  if (b >= 1024 * 1024) return (b / (1024 * 1024)).toFixed(1) + " MB";
  if (b >= 1024) return (b / 1024).toFixed(1) + " KB";
  return b + " B";
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      detail = j.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function sanitizeSvg(svgRaw) {
  return String(svgRaw || "")
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    .replace(/javascript:/gi, "");
}

/* ---------- Safe Academic Markdown + KaTeX + Native SVG & Tables Renderer ---------- */
function renderMarkdownMath(el, rawText) {
  if (!rawText) {
    el.innerHTML = "";
    return;
  }
  const svgTokens = [];
  const mathTokens = [];
  const protectMath = (match) => {
    const idx = mathTokens.length;
    mathTokens.push(match);
    return `@@MATH_TOKEN_${idx}@@`;
  };

  let safe = String(rawText).replace(/\r\n/g, "\n");

  // 1. Extract ```svg ... ``` fenced blocks for native vector rendering
  safe = safe.replace(/```svg\s*\n([\s\S]*?)```/gi, (_, svgBody) => {
    if (!/<svg[\s>]/i.test(svgBody)) return "```xml\n" + svgBody + "```";
    const idx = svgTokens.length;
    svgTokens.push(sanitizeSvg(svgBody.trim()));
    return `\n\n@@SVG_TOKEN_${idx}@@\n\n`;
  });

  // 2. Protect remaining code blocks and math blocks from marked.js
  safe = safe
    .replace(/```[\s\S]*?```/g, protectMath)
    .replace(/\$\$[\s\S]*?\$\$/g, protectMath)
    .replace(/\\\[[\s\S]*?\\\]/g, protectMath)
    .replace(/\\\([\s\S]*?\\\)/g, protectMath)
    .replace(/(^|[^\\$])\$([^\n$]+?)\$/g, (m, pre, inner) => pre + protectMath("$" + inner + "$"));

  let html = typeof marked !== "undefined" ? marked.parse(safe, { breaks: true, gfm: true }) : safe;

  html = html.replace(/@@MATH_TOKEN_(\d+)@@/g, (_, i) => {
    const tok = mathTokens[Number(i)] || "";
    if (tok.startsWith("```")) {
      return typeof marked !== "undefined" ? marked.parse(tok, { gfm: true }) : tok;
    }
    return tok
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  });

  html = html.replace(/(?:<p>)?@@SVG_TOKEN_(\d+)@@(?:<\/p>)?/g, (_, i) => {
    return `<div class="svg-slot" data-svg-idx="${Number(i)}"></div>`;
  });

  el.innerHTML = html;

  // Hydrate native SVG cards (zoomable + downloadable + source toggle)
  el.querySelectorAll(".svg-slot").forEach((slot) => {
    const svgCode = svgTokens[Number(slot.dataset.svgIdx)] || "";
    if (!svgCode) return;
    const card = document.createElement("div");
    card.className = "svg-figure-card";
    card.innerHTML = `
      <div class="svg-figure-bar">
        <span>📐 矢量示意图 (SVG)</span>
        <div class="svg-figure-actions">
          <button class="btn-small btn-svg-src">源码</button>
          <button class="btn-small btn-svg-dl">下载 SVG</button>
        </div>
      </div>
      <div class="svg-figure-canvas" title="点击放大查看">${svgCode}</div>
      <pre class="svg-figure-src hidden"><code></code></pre>
    `;
    const srcPre = card.querySelector(".svg-figure-src");
    srcPre.querySelector("code").textContent = svgCode;
    card.querySelector(".btn-svg-src").onclick = () => srcPre.classList.toggle("hidden");
    card.querySelector(".btn-svg-dl").onclick = () => {
      const blob = new Blob([svgCode], { type: "image/svg+xml;charset=utf-8" });
      const u = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = u;
      a.download = "scholar_diagram.svg";
      a.click();
      setTimeout(() => URL.revokeObjectURL(u), 2000);
    };
    card.querySelector(".svg-figure-canvas").onclick = () => {
      const blob = new Blob([svgCode], { type: "image/svg+xml;charset=utf-8" });
      const u = URL.createObjectURL(blob);
      openLightbox(u);
    };
    slot.replaceWith(card);
  });

  // Wrap tables cleanly + add copy-for-Excel button
  el.querySelectorAll("table").forEach((tbl) => {
    if (tbl.parentElement && tbl.parentElement.classList.contains("table-wrap")) return;
    const wrap = document.createElement("div");
    wrap.className = "table-wrap";
    const copyBtn = document.createElement("button");
    copyBtn.className = "table-copy-btn";
    copyBtn.textContent = "复制表格";
    copyBtn.onclick = () => {
      const rows = [...tbl.querySelectorAll("tr")].map((tr) =>
        [...tr.querySelectorAll("th,td")].map((c) => c.innerText.replace(/\s+/g, " ").trim()).join("\t")
      );
      navigator.clipboard.writeText(rows.join("\n"));
      copyBtn.textContent = "已复制";
      setTimeout(() => (copyBtn.textContent = "复制表格"), 1500);
    };
    tbl.parentNode.insertBefore(wrap, tbl);
    wrap.appendChild(copyBtn);
    wrap.appendChild(tbl);
  });

  // Syntax highlight + copy button on code blocks
  el.querySelectorAll("pre code").forEach((block) => {
    if (typeof hljs !== "undefined") {
      try { hljs.highlightElement(block); } catch (_) {}
    }
    const pre = block.parentElement;
    if (pre && !pre.classList.contains("svg-figure-src") && !pre.querySelector(".code-copy-btn")) {
      const btn = document.createElement("button");
      btn.className = "code-copy-btn";
      btn.textContent = "复制";
      btn.onclick = () => {
        navigator.clipboard.writeText(block.textContent || "");
        btn.textContent = "已复制";
        setTimeout(() => (btn.textContent = "复制"), 1500);
      };
      pre.appendChild(btn);
    }
  });

  // Render KaTeX formulas
  if (typeof renderMathInElement !== "undefined") {
    try {
      renderMathInElement(el, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "\\[", right: "\\]", display: true },
          { left: "$", right: "$", display: false },
          { left: "\\(", right: "\\)", display: false },
        ],
        throwOnError: false,
      });
    } catch (_) {}
  }
}

function renderVpnStatus(vpn) {
  if (!vpn) return;
  const dot = $("dot-vpn");
  const ver = $("ver-vpn");
  const row = $("vpn-status-row");
  if (!dot || !ver) return;
  if (!vpn.enabled) {
    dot.className = "dot";
    ver.textContent = "已关闭";
    row.title = "VPN 防直连安全锁未启用，建议在设置中开启";
  } else if (vpn.safe) {
    dot.className = "dot ok";
    ver.textContent = `${vpn.interface} 已锁`;
    row.title = vpn.detail + "（点击刷新）";
  } else {
    dot.className = "dot err";
    ver.textContent = "已熔断禁发";
    row.title = vpn.detail + "（点击刷新）";
  }
}

async function refreshVpnStatus(showToast = false) {
  try {
    const vpn = await api("/api/vpn");
    renderVpnStatus(vpn);
    if (showToast) {
      toast(vpn.detail, vpn.safe ? "ok" : "error");
    }
  } catch (_) {}
}

const EFFORT_LABELS = {
  low: "低 (Low)",
  medium: "中 (Medium)",
  high: "高 (High)",
  xhigh: "极高 (Extra)",
  max: "极限 (Max)",
  ultra: "超强 (Ultra)",
  persistent: "持久 (Persistent)",
};

function populateEffortSelect(provider, desiredEffort = null) {
  const info = state.modelsCatalog && state.modelsCatalog[provider];
  const modelSel = $(provider === "claude" ? "claude-model-select" : "codex-model-select");
  const effSel = $(provider === "claude" ? "claude-effort-select" : "codex-effort-select");
  if (!effSel || !info) return;

  const prev = desiredEffort !== null ? desiredEffort : (effSel.value || "default");
  const selectedModelId = modelSel ? modelSel.value : "default";
  const targetId = selectedModelId === "default" ? info.default : selectedModelId;
  const modelObj = (info.models || []).find((m) => m.id === targetId) || (info.models || [])[0];
  const levels = (modelObj && modelObj.effort_levels) || ["low", "medium", "high", "xhigh", "max"];
  const defEff = (modelObj && modelObj.default_effort) || info.default_effort || "medium";

  effSel.innerHTML = `<option value="default">强度: 默认 (${EFFORT_LABELS[defEff] || defEff})</option>`;
  levels.forEach((lv) => {
    const opt = document.createElement("option");
    opt.value = lv;
    opt.textContent = `强度: ${EFFORT_LABELS[lv] || lv}`;
    effSel.appendChild(opt);
  });
  if ([...effSel.options].some((o) => o.value === prev)) {
    effSel.value = prev;
  } else {
    effSel.value = "default";
  }
}

function populateModelSelects(modelsCatalog) {
  if (!modelsCatalog) return;
  state.modelsCatalog = modelsCatalog;
  const fill = (selectId, info) => {
    const sel = $(selectId);
    if (!sel || !info) return;
    const prev = sel.value || "default";
    const defName = info.default ? `默认 (${info.default})` : "会员默认";
    sel.innerHTML = `<option value="default">${escapeHtml(defName)}</option>`;
    (info.models || []).forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.id;
      const ctxTag = m.context_window ? ` · ${fmtTokens(m.context_window)}` : "";
      opt.textContent = `${m.label || m.id}${ctxTag}`;
      sel.appendChild(opt);
    });
    if ([...sel.options].some((o) => o.value === prev)) {
      sel.value = prev;
    }
  };
  fill("claude-model-select", modelsCatalog.claude);
  fill("codex-model-select", modelsCatalog.codex);
  populateEffortSelect("claude");
  populateEffortSelect("codex");
}

function fmtResetShort(unixSec) {
  if (!unixSec) return "";
  const diffMin = Math.max(0, Math.round((unixSec * 1000 - Date.now()) / 60000));
  if (diffMin < 60) return `${diffMin}m 后重置`;
  if (diffMin < 60 * 24) {
    const h = Math.floor(diffMin / 60);
    const m = diffMin % 60;
    return `${h}h${m ? m + "m" : ""} 后重置`;
  }
  const d = new Date(unixSec * 1000);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")} 重置`;
}

function renderQuotaWidget(quotas) {
  const box = $("quota-rows");
  if (!box) return;
  const groups = [];
  const renderOne = (key, title, q) => {
    if (!q || (!q.primary && !q.secondary)) return "";
    const barRow = (label, win) => {
      if (!win) return "";
      const rem = Math.max(0, Math.min(100, Number(win.remainingPercent || 0)));
      const cls = rem >= 40 ? "ok" : rem >= 15 ? "warn" : "low";
      const rst = fmtResetShort(win.resetsAt);
      return `
        <div>
          <div class="quota-item-top">
            <span>${label}${rst ? ` · ${rst}` : ""}</span>
            <strong>剩余 ${rem}%</strong>
          </div>
          <div class="quota-bar"><div class="quota-bar-fill ${cls}" style="width:${rem}%"></div></div>
        </div>
      `;
    };
    const plan = q.planType ? q.planType.toUpperCase() : "";
    return `
      <div class="quota-group">
        <div class="quota-group-title ${key}">
          <span>${title}</span>
          <span class="muted">${escapeHtml(plan)}</span>
        </div>
        ${barRow("5小时", q.primary)}
        ${barRow("7天", q.secondary)}
      </div>
    `;
  };

  const clHtml = renderOne("claude", "Claude", quotas && quotas.claude);
  const cxHtml = renderOne("codex", "Codex", quotas && quotas.codex);
  if (clHtml) groups.push(clHtml);
  if (cxHtml) groups.push(cxHtml);

  box.innerHTML = groups.length > 0
    ? groups.join("")
    : `<div class="muted">暂无额度数据（点击 ↻ 重试）</div>`;
}

async function loadQuotas(force = false) {
  try {
    const q = await api(`/api/quota?force=${force ? "1" : "0"}`);
    renderQuotaWidget(q);
  } catch (_) {}
}

function formatUsageFooter(msg) {
  const u = msg.usage || {};
  const inTok = Number(u.inputTokens || 0);
  const cachedTok = Number(u.cachedInputTokens || 0);
  const outTok = Number(u.outputTokens || 0);
  const reasonTok = Number(u.reasoningTokens || 0);
  const total = Number(u.totalTokens || (inTok + outTok));
  const dur = msg.duration_ms ? `耗时 ${(msg.duration_ms / 1000).toFixed(1)}s` : "";

  if (total > 0) {
    const parts = [`输入 ${inTok.toLocaleString()}`];
    if (cachedTok > 0) parts.push(`缓存 ${cachedTok.toLocaleString()}`);
    parts.push(`输出 ${outTok.toLocaleString()}`);
    if (reasonTok > 0) parts.push(`思考 ${reasonTok.toLocaleString()}`);
    return `Token 消耗：总计 ${total.toLocaleString()}（${parts.join(" · ")}）${dur ? " · " + dur : ""}`;
  }
  const est = Number(msg.token_estimate || 0);
  if (est > 0) {
    return `本条回答约 ${est.toLocaleString()} tokens${dur ? " · " + dur : ""}`;
  }
  return dur;
}

/* ---------- Status & Initialization ---------- */
async function loadStatus() {
  try {
    const data = await api("/api/status");
    state.settings = data.settings || {};
    applyTheme(state.settings.theme || "dark", false);

    renderVpnStatus(data.vpn);
    populateModelSelects(data.models);

    const cl = data.cli.claude;
    const cx = data.cli.codex;

    $("dot-claude").className = "dot " + (cl.logged_in ? "ok" : cl.installed ? "warn" : "err");
    $("ver-claude").textContent = cl.logged_in ? "会员已登录" : cl.installed ? "需登录" : "未安装";
    $("ver-claude").title = `${cl.hint} | ${cl.version || ""}`;
    $("btn-login-claude").classList.toggle("hidden", Boolean(cl.logged_in));

    $("dot-codex").className = "dot " + (cx.logged_in ? "ok" : cx.installed ? "warn" : "err");
    $("ver-codex").textContent = cx.logged_in ? "会员已登录" : cx.installed ? "需登录" : "未安装";
    $("ver-codex").title = `${cx.hint} | ${cx.version || ""}`;
    $("btn-login-codex").classList.toggle("hidden", Boolean(cx.logged_in));
  } catch (e) {
    toast("状态检测失败: " + e.message, "error");
  }
}

function applyTheme(theme, persist = true) {
  document.documentElement.setAttribute("data-theme", theme);
  const hljsLink = $("hljs-theme");
  if (hljsLink) {
    hljsLink.href =
      theme === "light"
        ? "/static/vendor/hljs-light.min.css"
        : "/static/vendor/hljs-dark.min.css";
  }
  state.settings.theme = theme;
  if (persist) {
    api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme }),
    }).catch(() => {});
  }
}

/* ---------- Conversations & Knowledge Base ---------- */
async function loadFolders() {
  const data = await api("/api/folders");
  state.folders = data.folders || ["默认研究"];
  const sel = $("folder-filter");
  const prev = sel.value || "ALL";
  sel.innerHTML = `<option value="ALL">全部研究分组</option>`;
  state.folders.forEach((f) => {
    const opt = document.createElement("option");
    opt.value = f;
    opt.textContent = "📁 " + f;
    sel.appendChild(opt);
  });
  sel.value = [...sel.options].some((o) => o.value === prev) ? prev : "ALL";
}

async function loadConversations() {
  const q = $("search-input").value.trim();
  const folder = $("folder-filter").value || "ALL";
  const data = await api(`/api/conversations?q=${encodeURIComponent(q)}&folder=${encodeURIComponent(folder)}`);
  state.conversations = data.conversations || [];
  renderConvList();
}

function renderConvList() {
  const box = $("conv-list");
  box.innerHTML = "";
  if (state.conversations.length === 0) {
    box.innerHTML = `<div class="muted" style="padding:12px;text-align:center;">暂无匹配的学术对话</div>`;
    return;
  }
  state.conversations.forEach((c) => {
    const div = document.createElement("div");
    div.className = "conv-item" + (state.currentConv && state.currentConv.id === c.id ? " active" : "");
    div.innerHTML = `
      <div class="conv-item-title">${escapeHtml(c.title)}</div>
      <div class="conv-item-meta">
        <span class="conv-folder-pill">${escapeHtml(c.folder)}</span>
        <span>${(c.updated_at || "").slice(5, 16).replace("T", " ")}</span>
      </div>
      <button class="conv-del-btn" title="删除对话">✕</button>
    `;
    div.onclick = (e) => {
      if (e.target.classList.contains("conv-del-btn")) return;
      openConversation(c.id);
    };
    div.querySelector(".conv-del-btn").onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`确定删除对话「${c.title}」吗？`)) return;
      await api(`/api/conversations/${c.id}`, { method: "DELETE" });
      if (state.currentConv && state.currentConv.id === c.id) {
        state.currentConv = null;
        state.messages = [];
        state.attachments = [];
      }
      await loadFolders();
      await loadConversations();
      if (!state.currentConv) {
        if (state.conversations.length > 0) await openConversation(state.conversations[0].id);
        else await createNewConversation();
      }
    };
    box.appendChild(div);
  });
}

async function createNewConversation() {
  const folder = $("folder-filter").value !== "ALL" ? $("folder-filter").value : "默认研究";
  const conv = await api("/api/conversations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: "新学术研究对话", folder, preferred_mode: state.mode }),
  });
  await loadFolders();
  await loadConversations();
  await openConversation(conv.id);
}

async function openConversation(convId) {
  const data = await api(`/api/conversations/${convId}?mode=${encodeURIComponent(state.mode)}`);
  state.currentConv = data.conversation;
  state.messages = data.messages || [];
  state.attachments = data.attachments || [];
  state.contextStats = data.context_stats;
  state.pendingAttachments = [];

  $("conv-title-input").value = state.currentConv.title;
  $("conv-folder-input").value = state.currentConv.folder || "默认研究";
  $("conv-tags-input").value = (state.currentConv.tags || []).join(", ");

  setMode(state.currentConv.preferred_mode || "claude", false);
  $("claude-model-select").value = state.currentConv.claude_model || "default";
  $("codex-model-select").value = state.currentConv.codex_model || "default";
  populateEffortSelect("claude", state.currentConv.claude_effort || "default");
  populateEffortSelect("codex", state.currentConv.codex_effort || "default");

  renderConvList();
  renderContextMeter(state.contextStats);
  renderMessages();
  renderSkills();
  renderAttachmentsPanel();
  renderPendingAttachments();
}

async function saveConvMeta() {
  if (!state.currentConv) return;
  const title = $("conv-title-input").value.trim() || "未命名学术研究";
  const folder = $("conv-folder-input").value.trim() || "默认研究";
  const tags = $("conv-tags-input").value
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean);
  const res = await api(`/api/conversations/${state.currentConv.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, folder, tags }),
  });
  state.currentConv = res.conversation;
  await loadFolders();
  await loadConversations();
  toast("已保存会话信息", "ok");
}

/* ---------- Context Limit Progress Bar ---------- */
function renderContextMeter(stats) {
  if (!stats) return;
  state.contextStats = stats;

  $("ctx-label").textContent = stats.limit_label || "上下文占用";
  $("ctx-nums").textContent = `${fmtTokens(stats.total_tokens)} / ${fmtTokens(stats.limit_tokens)} (${stats.percent}%)`;

  const bar = $("ctx-bar");
  bar.style.width = `${Math.min(100, stats.percent)}%`;
  bar.className = `progress-fill ${stats.status}`;

  $("ctx-advice").textContent = stats.advice;
  $("btn-handoff").classList.toggle("highlight-warn", stats.status === "danger");

  // Popover details
  const bd = stats.breakdown || {};
  $("bd-system").textContent = `${fmtTokens(bd.system || 0)} tokens`;
  if ($("bd-memories")) $("bd-memories").textContent = `${fmtTokens(bd.memories || 0)} tokens`;
  $("bd-skills").textContent = `${fmtTokens(bd.skills || 0)} tokens`;
  $("bd-attachments").textContent = `${fmtTokens(bd.attachments || 0)} tokens (${stats.attachment_count || 0} 文件)`;
  $("bd-history").textContent = `${fmtTokens(bd.history || 0)} tokens (${stats.message_count || 0} 条)`;
  $("bd-total").textContent = `${fmtTokens(stats.total_tokens)} / ${fmtTokens(stats.limit_tokens)} (${stats.percent}%)`;
  $("bd-advice").textContent = stats.advice;
}

/* ---------- Messages Rendering ---------- */
function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function groupMessagesByTurn(messages) {
  const turns = [];
  let current = null;

  for (const m of messages) {
    if (m.role === "user") {
      current = {
        turn_group_id: m.turn_group_id || m.id,
        user: m,
        assistants: [],
      };
      turns.push(current);
    } else {
      if (current && (!m.turn_group_id || m.turn_group_id === current.turn_group_id)) {
        current.assistants.push(m);
      } else {
        // Standalone assistant message (e.g. context handoff summary)
        turns.push({
          turn_group_id: m.turn_group_id || m.id,
          user: null,
          assistants: [m],
        });
        current = null;
      }
    }
  }
  return turns;
}

function renderMessages() {
  const container = $("messages-container");
  const empty = $("empty-state");
  container.innerHTML = "";

  if (state.messages.length === 0) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  const turns = groupMessagesByTurn(state.messages);
  turns.forEach((turn) => {
    const block = document.createElement("div");
    block.className = "turn-block";
    block.dataset.turnId = turn.turn_group_id;

    if (turn.user) {
      block.appendChild(buildUserEl(turn.user));
    }

    if (turn.assistants.length > 0) {
      const grid = document.createElement("div");
      grid.className = "assistant-grid" + (turn.assistants.length >= 2 ? " dual" : "");
      turn.assistants.forEach((a) => {
        grid.appendChild(buildAssistantEl(a, turn.user, turn.assistants));
      });
      block.appendChild(grid);
    }

    container.appendChild(block);
  });

  scrollToBottom();
}

function buildUserEl(msg) {
  const div = document.createElement("div");
  div.className = "msg-user";
  div.textContent = msg.content;

  if (msg.attachments && msg.attachments.length > 0) {
    const attWrap = document.createElement("div");
    attWrap.className = "msg-user-atts";
    msg.attachments.forEach((a) => {
      if (a.file_kind === "image") {
        const img = document.createElement("img");
        img.className = "user-att-thumb";
        img.src = `/api/attachments/${a.id}/raw`;
        img.title = a.filename;
        img.onclick = () => openLightbox(img.src);
        attWrap.appendChild(img);
      } else {
        const chip = document.createElement("span");
        chip.className = "user-att-chip";
        chip.textContent = `📄 ${a.filename}`;
        attWrap.appendChild(chip);
      }
    });
    div.appendChild(attWrap);
  }
  return div;
}

function buildAssistantEl(msg, userMsg, siblingAssistants) {
  const prov = msg.provider === "codex" ? "codex" : "claude";
  const otherProv = prov === "claude" ? "codex" : "claude";
  const hasOther = siblingAssistants.some((s) => s.provider === otherProv);

  const card = document.createElement("div");
  card.className = `msg-assistant ${prov}` + (msg.adopted === false ? " unadopted" : "");
  card.dataset.msgId = msg.id || "";

  const dur = msg.duration_ms ? `${(msg.duration_ms / 1000).toFixed(1)}s` : "";
  const badgeLabel = prov === "claude" ? "Claude" : "Codex";

  const header = document.createElement("div");
  header.className = "msg-header";
  header.innerHTML = `
    <span class="provider-badge ${prov}">
      ${badgeLabel}
      <span class="msg-model-tag">${escapeHtml(msg.model_name || "")} ${dur}</span>
    </span>
    <div class="msg-actions">
      ${
        userMsg && !hasOther
          ? `<button class="msg-action-btn btn-ask-other" title="用另一个模型对同一问题作答，形成对比">⚡ 让 ${otherProv === "claude" ? "Claude" : "Codex"} 也答此题</button>`
          : ""
      }
      <button class="msg-action-btn btn-adopt ${msg.adopted !== false ? "adopted-on" : ""}" title="是否将此回答纳入后续跨模型上下文">
        ${msg.adopted !== false ? "✓ 主线上下文" : "○ 未纳入主线"}
      </button>
      <button class="msg-action-btn btn-copy-md" title="复制原始 Markdown / LaTeX">复制</button>
    </div>
  `;
  card.appendChild(header);

  if (msg.thinking) {
    const details = document.createElement("details");
    details.className = "thinking-box";
    details.innerHTML = `<summary>💭 推理过程（点击展开）</summary><pre></pre>`;
    details.querySelector("pre").textContent = msg.thinking;
    card.appendChild(details);
  }

  const body = document.createElement("div");
  body.className = "md-body";
  renderMarkdownMath(body, msg.content);
  card.appendChild(body);

  // Render generated native images (from Codex / Claude绘图)
  if (msg.generated_images && msg.generated_images.length > 0) {
    const gallery = document.createElement("div");
    gallery.className = "gen-images-grid";
    msg.generated_images.forEach((gi) => {
      const wrap = document.createElement("div");
      wrap.className = "gen-image-card";
      wrap.innerHTML = `
        <img src="${escapeHtml(gi.url)}" alt="${escapeHtml(gi.filename || "生成图像")}" />
        <div class="gen-image-bar">
          <span>🖼️ ${escapeHtml(gi.filename || "生成图像")}</span>
          <a class="btn-small" href="${escapeHtml(gi.url)}" download="${escapeHtml(gi.filename || "image.png")}" style="text-decoration:none;">⬇ 保存原图</a>
        </div>
      `;
      wrap.querySelector("img").onclick = () => openLightbox(gi.url);
      gallery.appendChild(wrap);
    });
    card.appendChild(gallery);
  }

  // Token usage footer at the bottom of every assistant reply
  const footerText = formatUsageFooter(msg);
  if (footerText) {
    const footer = document.createElement("div");
    footer.className = "msg-token-footer";
    footer.textContent = footerText;
    card.appendChild(footer);
  }

  // Wire actions
  const btnOther = header.querySelector(".btn-ask-other");
  if (btnOther && userMsg) {
    btnOther.onclick = () => sendChat({ replyToUserMsgId: userMsg.id, overrideMode: otherProv });
  }
  header.querySelector(".btn-adopt").onclick = async () => {
    if (!msg.id) return;
    const next = msg.adopted === false;
    const res = await api(`/api/messages/${msg.id}/adopt`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ adopted: next }),
    });
    msg.adopted = res.message.adopted;
    renderContextMeter(res.context_stats);
    renderMessages();
  };
  header.querySelector(".btn-copy-md").onclick = () => {
    navigator.clipboard.writeText(msg.content || "");
    toast("已复制 Markdown / LaTeX 源码", "ok");
  };

  return card;
}

function scrollToBottom() {
  const vp = $("messages-viewport");
  vp.scrollTop = vp.scrollHeight;
}

/* ---------- Streaming Chat Execution ---------- */
async function sendChat(opts = {}) {
  if (state.streaming || !state.currentConv) return;

  const isSecondOpinion = Boolean(opts.replyToUserMsgId);
  const modeToUse = opts.overrideMode || state.mode;
  const text = isSecondOpinion ? "" : $("chat-input").value.trim();
  const attIds = isSecondOpinion ? [] : state.pendingAttachments.map((a) => a.id);

  if (!isSecondOpinion && !text && attIds.length === 0) return;

  if (!isSecondOpinion) {
    $("chat-input").value = "";
    autoResizeTextarea();
    state.pendingAttachments = [];
    renderPendingAttachments();
  }

  state.streaming = true;
  state.abortController = new AbortController();
  $("btn-send").classList.add("hidden");
  $("btn-stop").classList.remove("hidden");
  $("empty-state").classList.add("hidden");

  // Live streaming placeholders
  const liveCards = {};
  let liveGrid = null;
  let hadError = false;

  try {
    const res = await fetch(`/api/conversations/${state.currentConv.id}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: state.abortController.signal,
      body: JSON.stringify({
        message: text,
        mode: modeToUse,
        claude_model: $("claude-model-select").value,
        codex_model: $("codex-model-select").value,
        claude_effort: $("claude-effort-select").value,
        codex_effort: $("codex-effort-select").value,
        web_search: $("web-search-toggle") ? $("web-search-toggle").checked : true,
        attachment_ids: attIds,
        reply_to_user_msg_id: opts.replyToUserMsgId || null,
      }),
    });

    if (!res.ok) {
      let detail = `请求失败 (HTTP ${res.status})`;
      try {
        const j = await res.json();
        if (j.detail) detail = j.detail;
      } catch (_) {}
      refreshVpnStatus(false);
      throw new Error(detail);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        let evt;
        try {
          evt = JSON.parse(line.slice(5).trim());
        } catch (_) {
          continue;
        }

        if (evt.type === "meta") {
          state.currentStreamId = evt.stream_id;
          if (evt.title && evt.title !== state.currentConv.title) {
            state.currentConv.title = evt.title;
            $("conv-title-input").value = evt.title;
            loadConversations();
          }

          if (isSecondOpinion) {
            const turnBlock = document.querySelector(`.turn-block[data-turn-id="${evt.turn_group_id}"]`);
            if (turnBlock) {
              liveGrid = turnBlock.querySelector(".assistant-grid");
              if (!liveGrid) {
                liveGrid = document.createElement("div");
                liveGrid.className = "assistant-grid";
                turnBlock.appendChild(liveGrid);
              }
              liveGrid.classList.add("dual");
            }
          } else {
            state.messages.push(evt.user_message);
            const turnBlock = document.createElement("div");
            turnBlock.className = "turn-block";
            turnBlock.dataset.turnId = evt.turn_group_id;
            turnBlock.appendChild(buildUserEl(evt.user_message));

            liveGrid = document.createElement("div");
            liveGrid.className = "assistant-grid" + (evt.providers.length >= 2 ? " dual" : "");
            turnBlock.appendChild(liveGrid);
            $("messages-container").appendChild(turnBlock);
          }

          evt.providers.forEach((prov) => {
            const card = document.createElement("div");
            card.className = `msg-assistant ${prov}`;
            card.innerHTML = `
              <div class="msg-header">
                <span class="provider-badge ${prov}">${prov === "claude" ? "Claude" : "Codex"}</span>
                <span class="live-timer-pill">
                  <span class="live-spinner"></span>
                  <span class="live-stage">正在思考</span>
                  <strong class="live-sec">0.0s</strong>
                </span>
              </div>
              <details class="thinking-box hidden"><summary>💭 推理过程</summary><pre></pre></details>
              <div class="md-body streaming-cursor"></div>
            `;
            if (liveGrid) liveGrid.appendChild(card);
            const startTs = performance.now();
            const stageEl = card.querySelector(".live-stage");
            const secEl = card.querySelector(".live-sec");
            const pillEl = card.querySelector(".live-timer-pill");
            const spinnerEl = card.querySelector(".live-spinner");
            const timerId = setInterval(() => {
              const sec = ((performance.now() - startTs) / 1000).toFixed(1);
              secEl.textContent = `${sec}s`;
            }, 100);
            liveCards[prov] = {
              card,
              body: card.querySelector(".md-body"),
              thinkingBox: card.querySelector(".thinking-box"),
              thinkingPre: card.querySelector(".thinking-box pre"),
              stageEl,
              secEl,
              pillEl,
              spinnerEl,
              startTs,
              timerId,
              firstDelta: false,
              raw: "",
              thinking: "",
            };
          });
          scrollToBottom();
        } else if (evt.type === "status") {
          const slot = liveCards[evt.provider];
          if (slot && evt.text) {
            slot.stageEl.textContent = evt.text;
          }
        } else if (evt.type === "delta") {
          const slot = liveCards[evt.provider];
          if (slot) {
            if (!slot.firstDelta) {
              slot.firstDelta = true;
              slot.stageEl.textContent = "正在输出";
            }
            slot.raw += evt.text || "";
            renderMarkdownMath(slot.body, slot.raw);
            scrollToBottom();
          }
        } else if (evt.type === "thinking") {
          const slot = liveCards[evt.provider];
          if (slot) {
            slot.stageEl.textContent = "正在深度思考";
            slot.thinking += evt.text || "";
            slot.thinkingBox.classList.remove("hidden");
            slot.thinkingPre.textContent = slot.thinking;
          }
        } else if (evt.type === "error") {
          hadError = true;
          const slot = liveCards[evt.provider];
          if (slot) {
            clearInterval(slot.timerId);
            if (slot.spinnerEl) slot.spinnerEl.remove();
            slot.stageEl.textContent = "已中断";
            slot.secEl.textContent = `${((performance.now() - slot.startTs) / 1000).toFixed(1)}s`;
            slot.body.classList.remove("streaming-cursor");
            const extraHint = /login|auth|not logged in/i.test(evt.error || "")
              ? `\n\n💡 提示：请点击左下角 ${evt.provider === "claude" ? "Claude" : "Codex"} 旁的「登录」按钮完成官方订阅授权后再重试。`
              : "";
            slot.body.innerHTML = `<div style="color:var(--danger);white-space:pre-wrap;">⚠️ ${escapeHtml(evt.error + extraHint)}</div>`;
          }
          toast(`${evt.provider.toUpperCase()} 错误: ${evt.error}`, "error");
        } else if (evt.type === "done") {
          const slot = liveCards[evt.provider];
          if (slot) {
            clearInterval(slot.timerId);
            if (slot.spinnerEl) slot.spinnerEl.remove();
            slot.pillEl.classList.add("done");
            slot.stageEl.textContent = "✓ 完成";
            const finalSec = evt.duration_ms
              ? (evt.duration_ms / 1000).toFixed(1)
              : ((performance.now() - slot.startTs) / 1000).toFixed(1);
            slot.secEl.textContent = `${finalSec}s`;
            slot.body.classList.remove("streaming-cursor");
          }
          if (evt.message) {
            state.messages.push(evt.message);
          }
        } else if (evt.type === "complete") {
          if (evt.context_stats) {
            renderContextMeter(evt.context_stats);
          }
        }
      }
    }

    // Re-render cleanly with full action buttons (keep inline error visible if an error occurred)
    if (!hadError) {
      await openConversation(state.currentConv.id);
    }
    loadQuotas(false);
  } catch (err) {
    if (err.name !== "AbortError") {
      toast("发送出错: " + err.message, "error");
    }
  } finally {
    Object.values(liveCards).forEach((s) => {
      if (s && s.timerId) clearInterval(s.timerId);
    });
    state.streaming = false;
    state.currentStreamId = null;
    state.abortController = null;
    $("btn-send").classList.remove("hidden");
    $("btn-stop").classList.add("hidden");
  }
}

async function stopGeneration() {
  if (state.currentStreamId) {
    await api(`/api/stream/${state.currentStreamId}/cancel`, { method: "POST" }).catch(() => {});
  }
  if (state.abortController) {
    state.abortController.abort();
  }
  toast("已停止生成");
}

/* ---------- File Upload (Button, Drag-Drop, Ctrl+V Paste) ---------- */
async function uploadFiles(fileList) {
  if (!state.currentConv || !fileList || fileList.length === 0) return;
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);

  toast(`正在上传并解析 ${fileList.length} 个文件...`);
  try {
    const res = await api(`/api/conversations/${state.currentConv.id}/upload`, {
      method: "POST",
      body: fd,
    });
    const uploaded = res.uploaded || [];
    state.pendingAttachments.push(...uploaded);
    state.attachments.unshift(...uploaded);
    renderPendingAttachments();
    renderAttachmentsPanel();
    if (res.context_stats) renderContextMeter(res.context_stats);
    toast(`已解析 ${uploaded.length} 个文件，准备就绪`, "ok");
  } catch (e) {
    toast("上传失败: " + e.message, "error");
  }
}

function renderPendingAttachments() {
  const wrap = $("pending-attachments");
  wrap.innerHTML = "";
  if (state.pendingAttachments.length === 0) {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  state.pendingAttachments.forEach((a, idx) => {
    const chip = document.createElement("div");
    chip.className = "pending-chip";
    chip.innerHTML = `
      ${a.file_kind === "image" ? `<img src="/api/attachments/${a.id}/raw" />` : "📄"}
      <span>${escapeHtml(a.filename)} <span class="muted">(${fmtTokens(a.token_estimate)} tok)</span></span>
      <button title="从本次提问移除">✕</button>
    `;
    chip.querySelector("button").onclick = () => {
      state.pendingAttachments.splice(idx, 1);
      renderPendingAttachments();
    };
    wrap.appendChild(chip);
  });
}

function renderAttachmentsPanel() {
  $("att-count").textContent = String(state.attachments.length);
  const list = $("attachment-list");
  list.innerHTML = "";
  if (state.attachments.length === 0) {
    list.innerHTML = `<div class="muted" style="padding:10px;text-align:center;">暂未上传论文、代码或图片</div>`;
    return;
  }
  state.attachments.forEach((a) => {
    const card = document.createElement("div");
    card.className = "att-card";
    card.innerHTML = `
      <div>${a.file_kind === "image" ? "🖼️" : a.file_kind === "pdf" ? "📕" : "📄"}</div>
      <div class="att-info">
        <div class="att-name" title="${escapeHtml(a.filename)}">${escapeHtml(a.filename)}</div>
        <div class="att-sub">${a.file_kind} · ${fmtBytes(a.size_bytes)} · ~${fmtTokens(a.token_estimate)} tok</div>
      </div>
      <button class="btn-small btn-del-att" title="删除附件以释放上下文">删</button>
    `;
    if (a.file_kind === "image") {
      card.querySelector(".att-info").style.cursor = "pointer";
      card.querySelector(".att-info").onclick = () => openLightbox(`/api/attachments/${a.id}/raw`);
    }
    card.querySelector(".btn-del-att").onclick = async () => {
      if (!confirm(`删除附件「${a.filename}」并释放其占用的上下文？`)) return;
      const res = await api(`/api/attachments/${a.id}`, { method: "DELETE" });
      state.attachments = state.attachments.filter((x) => x.id !== a.id);
      state.pendingAttachments = state.pendingAttachments.filter((x) => x.id !== a.id);
      renderAttachmentsPanel();
      renderPendingAttachments();
      if (res.context_stats) renderContextMeter(res.context_stats);
    };
    list.appendChild(card);
  });
}

/* ---------- Skills Management ---------- */
async function loadSkills() {
  const data = await api("/api/skills");
  state.skills = data.skills || [];
  renderSkills();
}

function renderSkills() {
  const list = $("skill-list");
  list.innerHTML = "";
  const activeSet = new Set((state.currentConv && state.currentConv.active_skills) || []);

  state.skills.forEach((sk) => {
    const isActive = activeSet.has(sk.id);
    const card = document.createElement("div");
    card.className = "skill-card" + (isActive ? " active" : "");
    card.innerHTML = `
      <div class="skill-top">
        <input type="checkbox" ${isActive ? "checked" : ""} />
        <span class="skill-name">${escapeHtml(sk.name)}</span>
        ${sk.editable ? `<button class="btn-small btn-edit-sk">编辑</button>` : `<span class="muted">${sk.source}</span>`}
      </div>
      <div class="skill-desc">${escapeHtml(sk.description)}</div>
      <div class="skill-meta">
        <span>来源: ${sk.source === "local" ? "工作站内置/自定义" : sk.source + " 本机"}</span>
        <span>~${fmtTokens(sk.token_estimate)} tok</span>
      </div>
    `;
    card.querySelector("input[type=checkbox]").onchange = async (e) => {
      if (!state.currentConv) return;
      const next = new Set(state.currentConv.active_skills || []);
      if (e.target.checked) next.add(sk.id);
      else next.delete(sk.id);
      const res = await api(`/api/conversations/${state.currentConv.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ active_skills: [...next] }),
      });
      state.currentConv = res.conversation;
      renderContextMeter(res.context_stats);
      renderSkills();
    };
    const editBtn = card.querySelector(".btn-edit-sk");
    if (editBtn) {
      editBtn.onclick = () => openSkillModal(sk);
    }
    list.appendChild(card);
  });
}

function openSkillModal(skill = null) {
  $("skill-modal-title").textContent = skill ? "编辑学术 Skill" : "新建学术 Skill";
  $("skill-edit-id").value = skill ? skill.id : "";
  $("skill-edit-name").value = skill ? skill.name : "";
  $("skill-edit-desc").value = skill ? skill.description : "";
  $("skill-edit-content").value = skill ? skill.content : "";
  $("btn-delete-skill").classList.toggle("hidden", !skill);
  $("skill-modal").classList.remove("hidden");
}

async function saveSkillModal() {
  const id = $("skill-edit-id").value || null;
  const name = $("skill-edit-name").value.trim();
  const description = $("skill-edit-desc").value.trim();
  const content = $("skill-edit-content").value.trim();
  if (!name || !content) {
    toast("请填写 Skill 名称和正文", "error");
    return;
  }
  await api("/api/skills", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, name, description, content }),
  });
  $("skill-modal").classList.add("hidden");
  await loadSkills();
  toast("Skill 已保存", "ok");
}

/* ---------- Long-term Academic Memories ---------- */
async function loadMemories() {
  const data = await api("/api/memories");
  state.memories = data.memories || [];
  renderMemories();
}

function renderMemories() {
  $("mem-count").textContent = String(state.memories.filter((m) => m.enabled).length);
  const list = $("memory-list");
  list.innerHTML = "";
  if (state.memories.length === 0) {
    list.innerHTML = `<div class="muted" style="padding:10px;text-align:center;line-height:1.6;">暂无长期记忆。<br/>可点击上方「+ 粘贴/新建记忆」迁入 ChatGPT/Claude 的记忆，或从历史对话一键提炼。</div>`;
    return;
  }
  state.memories.forEach((m) => {
    const card = document.createElement("div");
    card.className = "skill-card" + (m.enabled ? " active" : "");
    card.innerHTML = `
      <div class="skill-top">
        <input type="checkbox" ${m.enabled ? "checked" : ""} />
        <span class="skill-name">${escapeHtml(m.title)}</span>
        <button class="btn-small btn-edit-mem">编辑</button>
      </div>
      <div class="skill-desc">${escapeHtml((m.content || "").slice(0, 110))}${m.content.length > 110 ? "..." : ""}</div>
      <div class="skill-meta">
        <span>分类: ${escapeHtml(m.category)}</span>
        <span>~${fmtTokens(m.token_estimate)} tok</span>
      </div>
    `;
    card.querySelector("input[type=checkbox]").onchange = async (e) => {
      await api(`/api/memories/${m.id}/toggle`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: e.target.checked }),
      });
      await loadMemories();
      if (state.currentConv) {
        const d = await api(`/api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
        renderContextMeter(d.context_stats);
      }
    };
    card.querySelector(".btn-edit-mem").onclick = () => openMemoryModal(m);
    list.appendChild(card);
  });
}

function openMemoryModal(mem = null) {
  $("memory-modal-title").textContent = mem ? "编辑长期学术记忆" : "新增长期学术记忆";
  $("memory-edit-id").value = mem ? mem.id : "";
  $("memory-edit-title").value = mem ? mem.title : "";
  $("memory-edit-category").value = mem ? mem.category : "研究背景";
  $("memory-edit-content").value = mem ? mem.content : "";
  $("btn-delete-memory").classList.toggle("hidden", !mem);
  $("memory-modal").classList.remove("hidden");
}

async function saveMemoryModal() {
  const id = $("memory-edit-id").value || null;
  const title = $("memory-edit-title").value.trim();
  const category = $("memory-edit-category").value.trim() || "研究背景";
  const content = $("memory-edit-content").value.trim();
  if (!title || !content) {
    toast("请填写记忆标题与内容", "error");
    return;
  }
  await api("/api/memories", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, title, category, content, enabled: true }),
  });
  $("memory-modal").classList.add("hidden");
  await loadMemories();
  if (state.currentConv) {
    const d = await api(`/api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
    renderContextMeter(d.context_stats);
  }
  toast("长期学术记忆已保存，Claude 与 Codex 将共享生效", "ok");
}

async function extractMemoryFromCurrentConv() {
  if (!state.currentConv || state.messages.length === 0) {
    toast("当前对话还没有内容可提炼");
    return;
  }
  const prov = state.mode === "codex" ? "codex" : "claude";
  toast(`正在使用 ${prov.toUpperCase()} 从当前对话提炼长期学术记忆...`);
  try {
    await api(`/api/memories/extract/${state.currentConv.id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: prov,
        model: prov === "claude" ? $("claude-model-select").value : $("codex-model-select").value,
      }),
    });
    await loadMemories();
    const d = await api(`/api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
    renderContextMeter(d.context_stats);
    toast("已提炼并加入长期学术记忆库！", "ok");
  } catch (e) {
    toast("提炼失败: " + e.message, "error");
  }
}

/* ---------- History Import (ChatGPT / Claude / Notes) ---------- */
async function runHistoryImport() {
  const fileInput = $("import-file-input");
  if (!fileInput.files || fileInput.files.length === 0) {
    toast("请先选择导出的 .zip / conversations.json / .md 文件", "error");
    return;
  }
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  fd.append("target_folder", $("import-folder-input").value.trim());
  fd.append("keywords", $("import-keywords-input").value.trim());

  $("btn-run-import").disabled = true;
  $("btn-run-import").textContent = "正在解析导入...";
  try {
    const res = await api("/api/import", { method: "POST", body: fd });
    $("import-modal").classList.add("hidden");
    fileInput.value = "";
    await loadFolders();
    await loadConversations();
    if (res.first_conversation_id) {
      await openConversation(res.first_conversation_id);
    }
    toast(
      `导入完成！共导入 ${res.imported_conversations} 个对话（${res.imported_messages} 条消息）至「${res.folder}」` +
        (res.skipped_by_keywords ? `，关键词过滤跳过 ${res.skipped_by_keywords} 个` : "") +
        (res.extra_files_saved ? `，归档 ${res.extra_files_saved} 个附件` : ""),
      "ok"
    );
  } catch (e) {
    toast("导入失败: " + e.message, "error");
  } finally {
    $("btn-run-import").disabled = false;
    $("btn-run-import").textContent = "开始导入";
  }
}

/* ---------- Handoff (Compact & New Chat) ---------- */
async function doHandoff() {
  if (!state.currentConv || state.messages.length === 0) {
    toast("当前对话还没有内容可提炼");
    return;
  }
  const prov = state.mode === "codex" ? "codex" : "claude";
  if (!confirm(`将使用 ${prov.toUpperCase()} 把当前对话的核心推导、公式与结论浓缩为《研究交接摘要》，并自动开启一个全新对话继续研究。确定执行吗？`)) {
    return;
  }
  toast("正在提炼研究交接摘要，请稍候...");
  try {
    const res = await api(`/api/conversations/${state.currentConv.id}/handoff`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: prov,
        model: prov === "claude" ? $("claude-model-select").value : $("codex-model-select").value,
      }),
    });
    await loadConversations();
    await openConversation(res.new_conversation.id);
    toast("已生成研究交接摘要并切换到新对话！", "ok");
  } catch (e) {
    toast("提炼失败: " + e.message, "error");
  }
}

/* ---------- Mode Switcher & UI Helpers ---------- */
function setMode(mode, refreshStats = true) {
  state.mode = mode;
  document.querySelectorAll(".mode-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  $("claude-model-wrap").classList.toggle("hidden", mode === "codex");
  $("codex-model-wrap").classList.toggle("hidden", mode === "claude");
  if (refreshStats && state.currentConv) {
    api(`/api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(mode)}`)
      .then((d) => renderContextMeter(d.context_stats))
      .catch(() => {});
  }
}

function openLightbox(src) {
  $("lightbox-img").src = src;
  $("lightbox-modal").classList.remove("hidden");
}

function autoResizeTextarea() {
  const ta = $("chat-input");
  ta.style.height = "auto";
  ta.style.height = Math.min(180, ta.scrollHeight) + "px";
}

/* ---------- Event Wiring ---------- */
function bindEvents() {
  $("btn-new-chat").onclick = createNewConversation;
  $("search-input").oninput = () => loadConversations();
  $("folder-filter").onchange = () => loadConversations();

  $("conv-title-input").onchange = saveConvMeta;
  $("conv-folder-input").onchange = saveConvMeta;
  $("conv-tags-input").onchange = saveConvMeta;

  $("btn-toggle-sidebar").onclick = () => $("sidebar").classList.toggle("collapsed");
  $("btn-toggle-right").onclick = () => $("right-panel").classList.toggle("collapsed");

  $("context-meter").onclick = (e) => {
    e.stopPropagation();
    $("context-popover").classList.toggle("hidden");
  };
  document.addEventListener("click", () => {
    $("context-popover").classList.add("hidden");
    $("export-menu").classList.add("hidden");
  });

  $("btn-handoff").onclick = doHandoff;

  $("btn-export-menu").onclick = (e) => {
    e.stopPropagation();
    $("export-menu").classList.toggle("hidden");
  };
  document.querySelectorAll("#export-menu button").forEach((btn) => {
    btn.onclick = () => {
      if (!state.currentConv) return;
      window.open(`/api/conversations/${state.currentConv.id}/export?fmt=${btn.dataset.fmt}`, "_blank");
    };
  });

  $("btn-theme").onclick = () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next, true);
  };

  // Mode buttons & dynamic model change -> immediately update context limit meter
  document.querySelectorAll(".mode-btn").forEach((b) => {
    b.onclick = () => setMode(b.dataset.mode, true);
  });
  const onModelOrEffortChange = async (changedProvider = null) => {
    if (changedProvider) {
      populateEffortSelect(changedProvider);
    }
    if (!state.currentConv) return;
    const res = await api(`/api/conversations/${state.currentConv.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        claude_model: $("claude-model-select").value,
        codex_model: $("codex-model-select").value,
        claude_effort: $("claude-effort-select").value,
        codex_effort: $("codex-effort-select").value,
      }),
    });
    state.currentConv = res.conversation;
    renderContextMeter(res.context_stats);
  };
  $("claude-model-select").onchange = () => onModelOrEffortChange("claude");
  $("codex-model-select").onchange = () => onModelOrEffortChange("codex");
  $("claude-effort-select").onchange = () => onModelOrEffortChange(null);
  $("codex-effort-select").onchange = () => onModelOrEffortChange(null);

  // Send & Stop
  $("btn-send").onclick = () => sendChat();
  $("btn-stop").onclick = stopGeneration;
  $("chat-input").addEventListener("input", autoResizeTextarea);
  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChat();
    }
  });

  // Paste screenshot directly into chat
  $("chat-input").addEventListener("paste", (e) => {
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    const files = [];
    for (const it of items) {
      if (it.kind === "file") {
        const f = it.getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length > 0) {
      e.preventDefault();
      uploadFiles(files);
    }
  });

  // Upload button & Drag-drop
  $("btn-upload").onclick = () => $("file-input").click();
  $("file-input").onchange = (e) => {
    uploadFiles(e.target.files);
    e.target.value = "";
  };

  let dragDepth = 0;
  document.addEventListener("dragenter", (e) => {
    e.preventDefault();
    dragDepth++;
    $("drop-overlay").classList.remove("hidden");
  });
  document.addEventListener("dragleave", (e) => {
    e.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("drop-overlay").classList.add("hidden");
  });
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    $("drop-overlay").classList.add("hidden");
    if (e.dataTransfer && e.dataTransfer.files.length > 0) {
      uploadFiles(e.dataTransfer.files);
    }
  });

  // Right panel tabs
  document.querySelectorAll(".panel-tab").forEach((tab) => {
    tab.onclick = () => {
      document.querySelectorAll(".panel-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      $("tab-skills").classList.toggle("hidden", tab.dataset.tab !== "skills");
      $("tab-memories").classList.toggle("hidden", tab.dataset.tab !== "memories");
      $("tab-attachments").classList.toggle("hidden", tab.dataset.tab !== "attachments");
    };
  });

  // Import Modal
  $("btn-open-import").onclick = () => $("import-modal").classList.remove("hidden");
  $("btn-close-import").onclick = () => $("import-modal").classList.add("hidden");
  $("btn-cancel-import").onclick = () => $("import-modal").classList.add("hidden");
  $("btn-run-import").onclick = runHistoryImport;

  // Memory Modal
  $("btn-new-memory").onclick = () => openMemoryModal(null);
  $("btn-extract-memory").onclick = extractMemoryFromCurrentConv;
  $("btn-close-memory").onclick = () => $("memory-modal").classList.add("hidden");
  $("btn-cancel-memory").onclick = () => $("memory-modal").classList.add("hidden");
  $("btn-save-memory").onclick = saveMemoryModal;
  $("btn-delete-memory").onclick = async () => {
    const id = $("memory-edit-id").value;
    if (!id || !confirm("确定删除该条长期学术记忆吗？")) return;
    await api(`/api/memories/${id}`, { method: "DELETE" });
    $("memory-modal").classList.add("hidden");
    await loadMemories();
    if (state.currentConv) {
      const d = await api(`/api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
      renderContextMeter(d.context_stats);
    }
    toast("记忆已删除");
  };

  // Skill Modal
  $("btn-new-skill").onclick = () => openSkillModal(null);
  $("btn-close-skill-modal").onclick = () => $("skill-modal").classList.add("hidden");
  $("btn-cancel-skill").onclick = () => $("skill-modal").classList.add("hidden");
  $("btn-save-skill").onclick = saveSkillModal;
  $("btn-delete-skill").onclick = async () => {
    const id = $("skill-edit-id").value;
    if (!id || !confirm("确定删除该自定义 Skill 吗？")) return;
    await api(`/api/skills/${encodeURIComponent(id)}`, { method: "DELETE" });
    $("skill-modal").classList.add("hidden");
    await loadSkills();
    toast("Skill 已删除");
  };

  // Settings Modal
  $("btn-settings").onclick = async () => {
    const s = await api("/api/settings");
    state.settings = s;
    $("set-system-prompt").value = s.default_system_prompt || "";
    $("set-claude-limit").value = s.claude_context_limit || 200000;
    $("set-codex-limit").value = s.codex_context_limit || 272000;
    $("set-claude-path").value = s.claude_cli_path || "";
    $("set-codex-path").value = s.codex_cli_path || "";
    $("set-vpn-lock").checked = s.vpn_kill_switch !== false;
    $("set-vpn-ifaces").value = s.vpn_allowed_interfaces || "";
    $("set-proxy-url").value = s.proxy_url || "";
    $("settings-modal").classList.remove("hidden");
  };
  $("btn-close-settings").onclick = () => $("settings-modal").classList.add("hidden");
  $("btn-cancel-settings").onclick = () => $("settings-modal").classList.add("hidden");
  $("btn-save-settings").onclick = async () => {
    await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        default_system_prompt: $("set-system-prompt").value,
        claude_context_limit: Number($("set-claude-limit").value) || 200000,
        codex_context_limit: Number($("set-codex-limit").value) || 272000,
        claude_cli_path: $("set-claude-path").value.trim(),
        codex_cli_path: $("set-codex-path").value.trim(),
        vpn_kill_switch: $("set-vpn-lock").checked,
        vpn_allowed_interfaces: $("set-vpn-ifaces").value.trim(),
        proxy_url: $("set-proxy-url").value.trim(),
      }),
    });
    $("settings-modal").classList.add("hidden");
    await loadStatus();
    if (state.currentConv) await openConversation(state.currentConv.id);
    toast("设置已保存", "ok");
  };

  // CLI quick login buttons (poll status automatically after popping login terminal)
  const triggerLogin = async (prov) => {
    try {
      const r = await api(`/api/cli/${prov}/login`, { method: "POST" });
      toast(r.message, "ok");
      let checks = 0;
      const timer = setInterval(async () => {
        checks++;
        await loadStatus();
        const isDone = prov === "claude"
          ? $("btn-login-claude").classList.contains("hidden")
          : $("btn-login-codex").classList.contains("hidden");
        if (isDone) {
          clearInterval(timer);
          toast(`${prov.toUpperCase()} 会员登录成功，已自动解锁！`, "ok");
        } else if (checks >= 25) {
          clearInterval(timer);
        }
      }, 3000);
    } catch (e) {
      toast(e.message, "error");
    }
  };
  $("btn-login-claude").onclick = () => triggerLogin("claude");
  $("btn-login-codex").onclick = () => triggerLogin("codex");

  // VPN status manual refresh + keep-alive ping every 10s
  $("vpn-status-row").onclick = () => refreshVpnStatus(true);
  window.addEventListener("focus", () => loadStatus());
  setInterval(() => {
    fetch("/api/ping").catch(() => {});
    refreshVpnStatus(false);
  }, 10000);

  // Quota manual refresh
  if ($("btn-refresh-quota")) {
    $("btn-refresh-quota").onclick = () => {
      toast("正在刷新 Claude / Codex 实时额度...");
      loadQuotas(true);
    };
  }

  // Lightbox
  $("lightbox-modal").onclick = () => $("lightbox-modal").classList.add("hidden");
}

async function init() {
  bindEvents();
  await Promise.all([loadStatus(), loadFolders(), loadSkills(), loadMemories()]);
  loadQuotas(false);
  await loadConversations();
  if (state.conversations.length > 0) {
    await openConversation(state.conversations[0].id);
  } else {
    await createNewConversation();
  }
}

init();
