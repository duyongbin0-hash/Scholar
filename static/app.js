/* ScholarDual Academic Dual-Core Workstation Frontend */

const DUAL_PROVIDER_ORDER = { codex: 0, claude: 1 };

function sortAssistantsFixedOrder(list) {
  return [...(list || [])].sort(
    (a, b) => (DUAL_PROVIDER_ORDER[a.provider] ?? 2) - (DUAL_PROVIDER_ORDER[b.provider] ?? 2)
  );
}

function insertCardInFixedColumn(grid, card, prov) {
  if (!grid) return;
  if (prov === "codex") {
    const claudeEl = grid.querySelector(".msg-assistant.claude");
    if (claudeEl) {
      grid.insertBefore(card, claudeEl);
      return;
    }
  }
  grid.appendChild(card);
}

const state = {
  projects: [],
  conversations: [],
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
  activeTimers: [],
  activeJobConvIds: new Set(),
  activeJobsMap: new Map(), // conv_id -> job summary
  dragConvId: null,
  dragSourceProjectId: "",
};

const $ = (id) => document.getElementById(id);
// By browser, not by touch support: laptops with a touch screen have a real keyboard
// (tablets may call themselves a Linux or Mac computer, but those have no touch screen)
const IS_PHONE =
  /Android|iPhone|iPad/i.test(navigator.userAgent) || (navigator.maxTouchPoints > 1 && /Linux|Macintosh/.test(navigator.userAgent));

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
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(1) + " GB";
  if (b >= 1024 * 1024) return (b / (1024 * 1024)).toFixed(1) + " MB";
  if (b >= 1024) return (b / 1024).toFixed(1) + " KB";
  return b + " B";
}

// Images saved by the desktop version have URLs that start at the site root.
const relUrl = (url) => String(url || "").replace(/^\/+/, "");

async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (res.status === 401) location.reload(); // session ended: show the login page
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
      if (window.ScholarApp) {
        window.ScholarApp.saveText("scholar_diagram.svg", "image/svg+xml", svgCode); // Android cannot download blob links
        return;
      }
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
  renderModelChip(provider);
}

/* One chip per model in use: "Opus 5.6 高". Its menu picks the model and the effort together. */
const MENU_FIRST = 4;
const effortName = (level) => (EFFORT_LABELS[level] || level).replace(/\s*\(.*\)/, "");

// A real model for conversations that never chose one or whose model is gone: the one picked last
function knownModel(provider, wanted) {
  const info = (state.modelsCatalog && state.modelsCatalog[provider]) || {};
  const ids = (info.models || []).map((m) => m.id);
  const last = (state.settings.last_choice || {})[`${provider}_model`];
  return [wanted, last, info.default, ids[0]].find((id) => ids.includes(id)) || "";
}

function modelChoice(provider) {
  const info = (state.modelsCatalog && state.modelsCatalog[provider]) || {};
  const models = info.models || [];
  const id = $(`${provider}-model-select`).value;
  const model = models.find((m) => m.id === id);
  const basis = model || models[0] || {};
  const effort = $(`${provider}-effort-select`).value;
  return {
    models,
    id,
    label: model ? model.label || model.id : id || "选择模型",
    levels: basis.effort_levels || [],
    effort: effort === "default" ? basis.default_effort || info.default_effort || "medium" : effort,
  };
}

function renderModelChip(provider) {
  const c = modelChoice(provider);
  $(`${provider}-chip`).innerHTML = `<span>${escapeHtml(c.label)}</span><span class="chip-effort">${escapeHtml(effortName(c.effort))}</span>`;
}

function renderModelMenu() {
  const provider = state.modelMenu;
  const c = modelChoice(provider);
  const row = (id, label) =>
    `<button type="button" class="menu-model" data-model="${escapeHtml(id)}" aria-pressed="${id === c.id}">${escapeHtml(label)}</button>`;
  const shown = c.models.filter((m, i) => state.modelMenuAll || i < MENU_FIRST || m.id === c.id);
  $("model-menu").className = `model-menu ${provider}`;
  $("model-menu").innerHTML = `
    <div class="menu-models">
      ${shown.map((m) => row(m.id, m.label || m.id)).join("")}
      ${shown.length < c.models.length ? `<button type="button" class="menu-more">更多模型</button>` : ""}
    </div>
    <div class="menu-label">强度</div>
    <div class="menu-efforts">
      ${c.levels.map((lv) => `<button type="button" data-effort="${escapeHtml(lv)}" aria-pressed="${lv === c.effort}">${escapeHtml(effortName(lv))}</button>`).join("")}
    </div>`;
  // Above its chip, inside the window
  const menu = $("model-menu");
  const chip = $(`${provider}-chip`).getBoundingClientRect();
  menu.style.bottom = `${innerHeight - chip.top + 8}px`;
  menu.style.maxHeight = `${chip.top - 20}px`;
  menu.style.left = `${Math.max(10, Math.min(chip.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 10))}px`;
}

function closeModelMenu() {
  if (!state.modelMenu) return false;
  $(`${state.modelMenu}-chip`).setAttribute("aria-expanded", "false");
  state.modelMenu = null;
  $("model-menu").classList.add("hidden");
  return true;
}

function bindModelMenu() {
  for (const provider of ["codex", "claude"]) {
    $(`${provider}-chip`).onclick = (e) => {
      e.stopPropagation();
      const same = state.modelMenu === provider;
      closeModelMenu();
      if (same) return;
      state.modelMenu = provider;
      state.modelMenuAll = false;
      $(`${provider}-chip`).setAttribute("aria-expanded", "true");
      renderModelMenu();
    };
  }
  $("model-menu").onclick = (e) => {
    e.stopPropagation();
    const btn = e.target.closest("button");
    if (!btn) return;
    if (btn.classList.contains("menu-more")) state.modelMenuAll = true;
    else {
      const kind = btn.dataset.model ? "model" : "effort";
      const select = $(`${state.modelMenu}-${kind}-select`);
      select.value = btn.dataset[kind];
      select.dispatchEvent(new Event("change"));
    }
    renderModelMenu();
  };
  document.addEventListener("click", closeModelMenu);
  document.addEventListener("keydown", (e) => e.key === "Escape" && closeModelMenu());
  window.addEventListener("resize", closeModelMenu);
}

function populateModelSelects(modelsCatalog) {
  if (!modelsCatalog) return;
  state.modelsCatalog = modelsCatalog;
  const fill = (provider) => {
    const info = modelsCatalog[provider];
    const sel = $(`${provider}-model-select`);
    if (!sel || !info) return;
    const prev = sel.value;
    sel.innerHTML = "";
    (info.models || []).forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.id;
      const ctxTag = m.context_window ? ` · ${fmtTokens(m.context_window)}` : "";
      opt.textContent = `${m.label || m.id}${ctxTag}`;
      sel.appendChild(opt);
    });
    sel.value = knownModel(provider, prev);
  };
  fill("claude");
  fill("codex");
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
  const cell = (label, win) => {
    if (!win) return "<span></span>";
    const rem = Math.max(0, Math.min(100, Number(win.remainingPercent || 0)));
    const cls = rem >= 40 ? "ok" : rem >= 15 ? "warn" : "low";
    return `
      <span class="quota-cell">
        <span>${label}</span>
        <span class="quota-bar"><span class="quota-bar-fill ${cls}" style="width:${rem}%"></span></span>
        <strong>${rem}%</strong>
        <span class="quota-detail">${fmtResetShort(win.resetsAt)}</span>
      </span>`;
  };
  const row = (key, title) => {
    const q = quotas && quotas[key];
    if (!q || (!q.primary && !q.secondary && !q.unavailable)) return "";
    const plan = q.planType ? `<span class="quota-detail">${escapeHtml(q.planType.toUpperCase())}</span>` : "";
    const body =
      q.primary || q.secondary
        ? cell("5h", q.primary) + cell("7天", q.secondary)
        : `<span class="quota-none">额度暂时查不到<span class="quota-detail">${escapeHtml(q.error || "点击重试")}</span></span>`;
    return `<span class="quota-row ${key}"><span class="quota-name">${title}${plan}</span>${body}</span>`;
  };
  $("quota-box").innerHTML = row("codex", "Codex") + row("claude", "Claude") || `<span class="muted">暂无额度数据，点击重试</span>`;
}

async function loadQuotas(force = false) {
  try {
    const q = await api(`api/quota?force=${force ? "1" : "0"}`);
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
    const data = await api("api/status");
    state.settings = data.settings || {};
    applyTheme(state.settings.theme || "dark", false);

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
    state.needLogin = [!cx.logged_in && "Codex", !cl.logged_in && "Claude"].filter(Boolean);
    renderStatusAlert();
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
        ? "static/vendor/hljs-light.min.css"
        : "static/vendor/hljs-dark.min.css";
  }
  state.settings.theme = theme;
  document.querySelectorAll("#theme-buttons button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeName === theme)));
  tellApp();
  if (persist) {
    api("api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme }),
    }).catch(() => {});
  }
}

// How two answers are arranged depends on the screen, so each device keeps its own choice
function applyLayout(layout) {
  document.documentElement.dataset.layout = layout;
  document.querySelectorAll("#layout-buttons button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.layoutName === layout)));
}

/* ---------- Page Design (edited in the admin panel, shared by every device) ---------- */
const DESIGN_FONTS = {
  system: "inherit",
  serif: '"Source Han Serif SC", "Noto Serif CJK SC", "Songti SC", SimSun, serif',
  kai: '"Kaiti SC", STKaiti, KaiTi, serif',
};
const DESIGN_WIDTHS = { standard: "1120px", wide: "1500px", full: "none" };
const DESIGN_COLORS = { accent: "--accent", codex_color: "--codex", claude_color: "--claude" };
const PLAIN_MODE = new URLSearchParams(location.search).has("plain");

// Black or white text, whichever is easier to read on the color
function textOn(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.35 ? "#10131a" : "#ffffff";
}

function applyDesign(d) {
  const vars = [];
  for (const [key, name] of Object.entries(DESIGN_COLORS)) {
    if (d[key]) vars.push(`${name}: ${d[key]}; ${name}-bg: color-mix(in srgb, ${d[key]} 14%, transparent);`);
  }
  if (d.accent) vars.push(`--accent-hover: color-mix(in srgb, ${d.accent} 85%, black);`);
  const css = [
    vars.length ? `:root, [data-theme="light"], [data-theme="dark"] { ${vars.join(" ")} }` : "",
    d.accent ? `.btn-primary, .round-btn.send { color: ${textOn(d.accent)}; }` : "",
    `.md-body, .msg-user, #chat-input { font-size: ${Number(d.font_size)}px; }`,
    `.md-body { font-family: ${DESIGN_FONTS[d.font]}; }`,
    `.messages-container, .conv-files { max-width: ${DESIGN_WIDTHS[d.width]}; }`,
    d.show_quota ? "" : "#quota-box { display: none; }",
    d.show_context ? "" : "#context-meter { display: none; }",
    PLAIN_MODE ? "" : d.custom_css,
  ];
  let style = $("design-style");
  if (!style) {
    style = document.createElement("style");
    style.id = "design-style";
    document.head.appendChild(style);
  }
  style.textContent = css.join("\n");
  document.title = d.name;
  document.querySelector("#empty-state h2").textContent = d.name;
  document.querySelector(".empty-icon").textContent = d.logo;
  tellApp();
}

// The phone and desktop apps color their own frame like the page
function tellApp() {
  const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg-elev").trim();
  const dark = document.documentElement.getAttribute("data-theme") !== "light";
  if (window.ScholarApp) window.ScholarApp.setColors(bg, dark);
  if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage(`colors|${bg}|${dark}`);
}

// Called by the Android back button: close what is open, and say whether anything was
window.scholarBack = () => {
  if (closeModelMenu()) return true;
  const open = [...document.querySelectorAll(".modal-backdrop:not(.hidden), #lightbox-modal:not(.hidden)")].pop();
  if (open) {
    if (open.id === "settings-modal") closeSettings();
    else open.classList.add("hidden");
    return true;
  }
  if (matchMedia("(max-width: 900px)").matches) {
    for (const id of ["right-panel", "sidebar"]) {
      if (!$(id).classList.contains("collapsed")) {
        $(id).classList.add("collapsed");
        return true;
      }
    }
  }
  return false;
};

async function loadDesign() {
  const r = await api("api/appearance");
  state.design = r.design;
  state.designDefaults = r.defaults;
  if ($("settings-modal").classList.contains("hidden")) applyDesign(r.design);
  return r.build;
}

/* ---------- Updates ----------
   Apps stay open for days. When the site has a new version, offer it, and install it alone once the page is unused. */
const PAGE_BUILD = document.documentElement.dataset.build;
const UNUSED_MS = 5 * 60000;

function reloadForUpdate() {
  // Come back to the same place, with the unsent question
  const back = {
    conv: state.currentConv && state.currentConv.id,
    text: $("chat-input").value,
    pending: state.pendingAttachments,
    scroll: $("messages-viewport").scrollTop,
  };
  sessionStorage.setItem("scholar-back", JSON.stringify(back));
  sessionStorage.setItem("scholar-updated-to", state.newBuild);
  location.reload();
}

async function checkForUpdates() {
  if (Date.now() - (state.lastUpdateCheck || 0) < 20000) return;
  state.lastUpdateCheck = Date.now();
  try {
    state.newBuild = await loadDesign();
  } catch (_) {
    return;
  }
  // The second test keeps a stale cached page from asking again after the update
  const current = state.newBuild === PAGE_BUILD || state.newBuild === sessionStorage.getItem("scholar-updated-to");
  if (current || state.newBuild === state.skippedBuild) return $("update-bar").classList.add("hidden");
  const busy =
    state.streaming || $("chat-input").value || state.pendingAttachments.length || document.querySelector(".modal-backdrop:not(.hidden)");
  if (!busy && Date.now() - state.lastUsed > UNUSED_MS) reloadForUpdate();
  else $("update-bar").classList.remove("hidden");
}

function bindUpdates() {
  state.lastUsed = Date.now();
  for (const e of ["pointerdown", "pointermove", "keydown", "wheel", "touchmove"]) {
    window.addEventListener(e, () => (state.lastUsed = Date.now()), { passive: true, capture: true });
  }
  $("btn-update").onclick = reloadForUpdate;
  $("btn-update-later").onclick = () => {
    state.skippedBuild = state.newBuild;
    $("update-bar").classList.add("hidden");
  };
  document.addEventListener("visibilitychange", checkForUpdates);
  window.addEventListener("focus", checkForUpdates);
  setInterval(checkForUpdates, 60000);
}

/* ---------- Admin Panel ---------- */
function designFromForm() {
  const f = $("panel-design");
  const d = { ...state.draft };
  for (const key of Object.keys(state.designDefaults)) {
    const el = f.elements[key];
    if (key in DESIGN_COLORS) continue; // kept in the draft, because a color input cannot be empty
    d[key] = el.type === "checkbox" ? el.checked : key === "font_size" ? Number(el.value) : el.value;
  }
  return d;
}

function fillDesignForm(d) {
  const f = $("panel-design");
  state.draft = { ...d };
  applyDesign({ ...d, accent: "", codex_color: "", claude_color: "" });
  const css = getComputedStyle(document.documentElement);
  for (const key of Object.keys(state.designDefaults)) {
    const el = f.elements[key];
    if (key in DESIGN_COLORS) el.value = d[key] || css.getPropertyValue(DESIGN_COLORS[key]).trim();
    else if (el.type === "checkbox") el.checked = d[key];
    else el.value = d[key];
  }
  $("ds-size-out").textContent = `${d.font_size} px`;
  applyDesign(d);
}

function showSettingsPanel(name) {
  state.settingsPanel = name;
  document.querySelectorAll("#settings-tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.panel === name)));
  const readOnly = ["tools", "status", "apps"].includes(name);
  for (const p of ["tools", "design", "password", "answers", "status", "apps"]) $(`panel-${p}`).classList.toggle("hidden", p !== name);
  $("btn-save-settings").classList.toggle("hidden", readOnly);
  $("btn-save-settings").textContent = name === "password" ? "修改密码" : "保存";
  $("btn-reset-design").classList.toggle("hidden", name !== "design");
  $("btn-cancel-settings").textContent = readOnly ? "关闭" : "取消";
  if (name === "status") {
    loadStorage();
    loadRetention();
    loadStatus();
  }
}

// The sidebar stays quiet unless a login or the disk needs attention
function renderStatusAlert() {
  const notes = (state.needLogin || []).map((name) => `${name} 需要重新登录`);
  if (state.diskLevel === "warn") notes.push("服务器空间快满了");
  if (state.diskLevel === "full") notes.push("服务器空间已不足");
  $("status-alert").textContent = `⚠ ${notes.join("；")}`;
  $("status-alert").classList.toggle("hidden", !notes.length);
}

async function openSettings(panel = "tools") {
  const [s] = await Promise.all([api("api/settings"), loadDesign()]);
  state.settings = s;
  $("set-system-prompt").value = s.default_system_prompt || "";
  $("set-claude-limit").value = s.claude_context_limit || 200000;
  $("set-codex-limit").value = s.codex_context_limit || 272000;
  $("panel-password").reset();
  $("pw-error").textContent = "";
  fillDesignForm(state.design);
  showSettingsPanel(panel);
  $("settings-modal").classList.remove("hidden");
}

function closeSettings() {
  $("settings-modal").classList.add("hidden");
  applyDesign(state.design); // drop an unsaved preview
}

const putJson = (body, method = "PUT") => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

async function saveDesign() {
  state.design = (await api("api/appearance", putJson(designFromForm()))).design;
  closeSettings();
  toast("页面设计已保存，所有设备生效", "ok");
}

async function savePassword() {
  const error = $("pw-error");
  error.textContent = "";
  const next = $("pw-new").value;
  if (next.length < 12) error.textContent = "新密码至少需要 12 位";
  else if (next !== $("pw-again").value) error.textContent = "两次输入的新密码不一致";
  if (error.textContent) return;
  try {
    await api("api/password", putJson({ current: $("pw-current").value, new: next }, "POST"));
  } catch (e) {
    error.textContent = e.message;
    return;
  }
  closeSettings();
  $("panel-password").reset();
  toast("访问密码已修改，其他设备需要重新登录", "ok");
}

async function saveAnswers() {
  await api(
    "api/settings",
    putJson({
      default_system_prompt: $("set-system-prompt").value,
      claude_context_limit: Number($("set-claude-limit").value) || 200000,
      codex_context_limit: Number($("set-codex-limit").value) || 272000,
    })
  );
  closeSettings();
  await loadStatus();
  if (state.currentConv) await openConversation(state.currentConv.id);
  toast("设置已保存", "ok");
}

function bindSettings() {
  $("btn-settings").onclick = () => openSettings().catch((e) => toast(e.message, "error"));
  $("btn-close-settings").onclick = closeSettings;
  $("btn-cancel-settings").onclick = closeSettings;
  document.querySelectorAll("#settings-tabs button").forEach((b) => (b.onclick = () => showSettingsPanel(b.dataset.panel)));
  const save = async (e) => {
    if (e) e.preventDefault();
    const btn = $("btn-save-settings");
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      await { design: saveDesign, password: savePassword, answers: saveAnswers }[state.settingsPanel]();
    } catch (err) {
      toast("保存失败: " + err.message, "error");
    }
    btn.disabled = false;
  };
  $("btn-save-settings").onclick = () => save();
  for (const p of ["design", "password", "answers"]) $(`panel-${p}`).onsubmit = save;
  $("panel-design").oninput = (e) => {
    if (e.target.name in DESIGN_COLORS) state.draft[e.target.name] = e.target.value;
    state.draft = designFromForm();
    $("ds-size-out").textContent = `${state.draft.font_size} px`;
    applyDesign(state.draft);
  };
  $("btn-reset-colors").onclick = () => fillDesignForm({ ...designFromForm(), accent: "", codex_color: "", claude_color: "" });
  $("btn-reset-design").onclick = () => fillDesignForm(state.designDefaults);
  $("pw-show").onchange = (e) => {
    for (const id of ["pw-current", "pw-new", "pw-again"]) $(id).type = e.target.checked ? "text" : "password";
  };
  bindUpdates();
}

/* ---------- Projects & Conversations Knowledge Base ---------- */
async function loadProjects() {
  const data = await api("api/projects");
  state.projects = data.projects || [];
}

function getProjectConversations(projectId) {
  return state.conversations
    .filter((c) => (c.project_id || "") === projectId)
    .sort((a, b) => {
      const oa = Number(a.project_order ?? 0);
      const ob = Number(b.project_order ?? 0);
      if (oa !== ob) return oa - ob;
      return String(a.created_at || "").localeCompare(String(b.created_at || ""));
    });
}

async function moveConversationToProject(convId, targetProjectId) {
  const res = await api(`api/conversations/${convId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project_id: targetProjectId || "" }),
  });
  if (state.currentConv && state.currentConv.id === convId) {
    state.currentConv = res.conversation;
  }
  await Promise.all([loadProjects(), loadConversations()]);
  if (targetProjectId) {
    const proj = state.projects.find((p) => p.id === targetProjectId);
    toast(`已加入项目「${proj ? proj.name : ""}」序列`, "ok");
  } else {
    toast("已移出项目，放回未归类对话", "ok");
  }
}

async function reorderProjectConversation(projectId, convId, delta) {
  const list = getProjectConversations(projectId);
  const idx = list.findIndex((c) => c.id === convId);
  const nextIdx = idx + delta;
  if (idx < 0 || nextIdx < 0 || nextIdx >= list.length) return;
  const ids = list.map((c) => c.id);
  [ids[idx], ids[nextIdx]] = [ids[nextIdx], ids[idx]];
  await api(`api/projects/${projectId}/reorder`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversation_ids: ids }),
  });
  await loadConversations();
}

async function dropConversationInProject(targetProjectId, draggedConvId, beforeConvId = null) {
  if (!draggedConvId) return;
  if (!targetProjectId) {
    await moveConversationToProject(draggedConvId, "");
    return;
  }
  const existing = getProjectConversations(targetProjectId).map((c) => c.id).filter((id) => id !== draggedConvId);
  if (beforeConvId && existing.includes(beforeConvId)) {
    const pos = existing.indexOf(beforeConvId);
    existing.splice(pos, 0, draggedConvId);
  } else {
    existing.push(draggedConvId);
  }
  await api(`api/projects/${targetProjectId}/reorder`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversation_ids: existing }),
  });
  if (state.currentConv && state.currentConv.id === draggedConvId) {
    state.currentConv.project_id = targetProjectId;
  }
  await Promise.all([loadProjects(), loadConversations()]);
}

async function reorderProjectItem(projectId, delta) {
  const idx = state.projects.findIndex((p) => p.id === projectId);
  const nextIdx = idx + delta;
  if (idx < 0 || nextIdx < 0 || nextIdx >= state.projects.length) return;
  const ids = state.projects.map((p) => p.id);
  [ids[idx], ids[nextIdx]] = [ids[nextIdx], ids[idx]];
  const res = await api("api/projects/reorder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project_ids: ids }),
  });
  state.projects = res.projects || state.projects;
  renderConvList();
}

function closeProjectAssignMenu() {
  const menu = $("project-assign-menu");
  if (menu) menu.classList.add("hidden");
}

function openProjectAssignMenu(anchorEl, conv) {
  const menu = $("project-assign-menu");
  if (!menu) return;
  menu.innerHTML = "";

  const header = document.createElement("div");
  header.className = "assign-menu-header";
  header.textContent = "放入固定项目序列";
  menu.appendChild(header);

  if (state.projects.length === 0) {
    const empty = document.createElement("div");
    empty.className = "assign-menu-empty";
    empty.textContent = "还没有项目，点击下方新建";
    menu.appendChild(empty);
  } else {
    state.projects.forEach((p) => {
      const btn = document.createElement("button");
      const isCur = (conv.project_id || "") === p.id;
      btn.className = "assign-menu-item" + (isCur ? " current" : "");
      btn.innerHTML = `
        <span class="proj-dot" style="background:${escapeHtml(p.color)}"></span>
        <span class="assign-menu-name">${escapeHtml(p.name)}</span>
        ${isCur ? `<span class="assign-check">✓</span>` : ""}
      `;
      btn.onclick = async (e) => {
        e.stopPropagation();
        closeProjectAssignMenu();
        if (!isCur) await moveConversationToProject(conv.id, p.id);
      };
      menu.appendChild(btn);
    });
  }

  if (conv.project_id) {
    const divider = document.createElement("div");
    divider.className = "assign-menu-divider";
    menu.appendChild(divider);

    const detachBtn = document.createElement("button");
    detachBtn.className = "assign-menu-item detach";
    detachBtn.textContent = "↩ 移出当前项目";
    detachBtn.onclick = async (e) => {
      e.stopPropagation();
      closeProjectAssignMenu();
      await moveConversationToProject(conv.id, "");
    };
    menu.appendChild(detachBtn);
  }

  const divider2 = document.createElement("div");
  divider2.className = "assign-menu-divider";
  menu.appendChild(divider2);

  const newBtn = document.createElement("button");
  newBtn.className = "assign-menu-item create-new";
  newBtn.textContent = "+ 新建项目并放入此对话";
  newBtn.onclick = (e) => {
    e.stopPropagation();
    closeProjectAssignMenu();
    openProjectModal(null, conv.id);
  };
  menu.appendChild(newBtn);

  const rect = anchorEl.getBoundingClientRect();
  menu.classList.remove("hidden");
  const mw = 210;
  const mh = menu.offsetHeight || 180;
  const left = Math.min(window.innerWidth - mw - 12, Math.max(8, rect.left));
  const top = rect.bottom + mh + 10 > window.innerHeight ? Math.max(8, rect.top - mh - 4) : rect.bottom + 4;
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

function openProjectModal(project = null, assignConvId = "") {
  $("project-modal-title").textContent = project ? "编辑研究项目" : "新建研究项目";
  $("project-edit-id").value = project ? project.id : "";
  $("project-assign-conv-id").value = assignConvId || "";
  $("project-edit-name").value = project ? project.name : "";
  $("project-edit-desc").value = project ? project.description || "" : "";
  const chosenColor = (project && project.color) || "#5b8cff";
  document.querySelectorAll("#project-color-swatches .color-swatch").forEach((sw) => {
    sw.classList.toggle("active", sw.dataset.color === chosenColor);
  });
  $("btn-delete-project").classList.toggle("hidden", !project);
  $("project-modal").classList.remove("hidden");
  setTimeout(() => $("project-edit-name").focus(), 40);
}

async function saveProjectModal() {
  const id = $("project-edit-id").value || null;
  const assignConvId = $("project-assign-conv-id").value || "";
  const name = $("project-edit-name").value.trim();
  const description = $("project-edit-desc").value.trim();
  const activeSwatch = document.querySelector("#project-color-swatches .color-swatch.active");
  const color = (activeSwatch && activeSwatch.dataset.color) || "#5b8cff";
  if (!name) {
    toast("请填写项目名称", "error");
    return;
  }
  let savedProject = null;
  if (id) {
    const res = await api(`api/projects/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, description, color }),
    });
    savedProject = res.project;
    toast(`已更新项目「${name}」`, "ok");
  } else {
    const res = await api("api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, description, color }),
    });
    savedProject = res.project;
    toast(`已创建项目「${name}」`, "ok");
  }
  $("project-modal").classList.add("hidden");
  await loadProjects();
  if (assignConvId && savedProject) {
    await moveConversationToProject(assignConvId, savedProject.id);
  } else {
    renderConvList();
  }
}

async function loadConversations() {
  const q = $("search-input").value.trim();
  const data = await api(`api/conversations?q=${encodeURIComponent(q)}`);
  state.conversations = data.conversations || [];
  $("trash-count").textContent = data.trash_count;
  $("btn-trash").classList.toggle("hidden", !data.trash_count);
  renderConvList();
}

// Today: the time; earlier: the date, on this device's clock
function fmtRowTime(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const two = (n) => String(n).padStart(2, "0");
  if (d.toDateString() === new Date().toDateString()) return `${two(d.getHours())}:${two(d.getMinutes())}`;
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

function buildConvRowElement(c, opts = {}) {
  const { projectId = "", seqIndex = -1, seqTotal = 0 } = opts;
  const div = document.createElement("div");
  div.className =
    "conv-item" +
    (projectId ? " in-project" : "") +
    (state.currentConv && state.currentConv.id === c.id ? " active" : "");
  div.draggable = true;
  div.dataset.convId = c.id;
  div.dataset.projectId = projectId;

  const seqBadgeHtml =
    projectId && seqIndex >= 0
      ? `<span class="conv-seq-num" title="项目内固定序号">${String(seqIndex + 1).padStart(2, "0")}</span>`
      : "";

  const moveOrderBtns = projectId
    ? `
      <button class="conv-mini-btn btn-seq-up" ${seqIndex <= 0 ? "disabled" : ""} title="在项目序列中上移">${ICON.up}</button>
      <button class="conv-mini-btn btn-seq-down" ${seqIndex >= seqTotal - 1 ? "disabled" : ""} title="在项目序列中下移">${ICON.down}</button>
    `
    : "";

  const runningBadge = state.activeJobConvIds.has(c.id)
    ? `<span class="conv-running-pill"><span class="live-spinner"></span>生成中</span>`
    : "";

  div.innerHTML = `
    <div class="conv-item-top">
      ${seqBadgeHtml}
      <div class="conv-item-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
      ${!projectId && c.folder !== "默认研究" ? `<span class="conv-folder-pill">${escapeHtml(c.folder)}</span>` : ""}
      ${runningBadge || `<span class="conv-time">${fmtRowTime(c.updated_at)}</span>`}
    </div>
    ${moreButton}
    <div class="conv-item-actions">
      ${moveOrderBtns}
      <button class="conv-mini-btn btn-assign-proj" title="${projectId ? "切换项目 / 移出项目" : "加入固定项目序列"}">${ICON.folder}</button>
      <button class="conv-mini-btn danger btn-del-conv" title="删除对话">${ICON.close}</button>
    </div>
  `;

  div.onclick = (e) => {
    if (e.target.closest(".conv-item-actions")) return;
    leaveSidebar();
    openConversation(c.id);
  };

  if (projectId) {
    const upBtn = div.querySelector(".btn-seq-up");
    const downBtn = div.querySelector(".btn-seq-down");
    if (upBtn) {
      upBtn.onclick = (e) => {
        e.stopPropagation();
        reorderProjectConversation(projectId, c.id, -1);
      };
    }
    if (downBtn) {
      downBtn.onclick = (e) => {
        e.stopPropagation();
        reorderProjectConversation(projectId, c.id, 1);
      };
    }
  }

  div.querySelector(".btn-assign-proj").onclick = (e) => {
    e.stopPropagation();
    openProjectAssignMenu(e.currentTarget, c);
  };

  div.querySelector(".btn-del-conv").onclick = async (e) => {
    e.stopPropagation();
    if (!confirm(`删除对话「${c.title}」？\n\n它会先放进回收站，3 天内可以恢复，之后连同文件彻底删除。`)) return;
    await api(`api/conversations/${c.id}`, { method: "DELETE" });
    toast("已移到回收站，3 天内可以恢复", "ok");
    if (state.currentConv && state.currentConv.id === c.id) {
      state.currentConv = null;
      state.messages = [];
      state.attachments = [];
    }
    await Promise.all([loadProjects(), loadConversations()]);
    if (!state.currentConv) {
      if (state.conversations.length > 0) await openConversation(state.conversations[0].id);
      else await createNewConversation();
    }
  };

  // Drag & drop for moving into projects or reordering fixed project sequence
  div.addEventListener("dragstart", (e) => {
    state.dragConvId = c.id;
    state.dragSourceProjectId = projectId;
    div.classList.add("dragging");
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/x-scholar-conv", c.id);
    }
  });
  div.addEventListener("dragend", () => {
    state.dragConvId = null;
    state.dragSourceProjectId = "";
    div.classList.remove("dragging");
    document.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
  });
  if (projectId) {
    div.addEventListener("dragover", (e) => {
      if (!state.dragConvId || state.dragConvId === c.id) return;
      e.preventDefault();
      e.stopPropagation();
      div.classList.add("drag-over");
    });
    div.addEventListener("dragleave", () => div.classList.remove("drag-over"));
    div.addEventListener("drop", async (e) => {
      if (!state.dragConvId || state.dragConvId === c.id) return;
      e.preventDefault();
      e.stopPropagation();
      div.classList.remove("drag-over");
      const draggedId = state.dragConvId;
      state.dragConvId = null;
      await dropConversationInProject(projectId, draggedId, c.id);
    });
  }

  return div;
}

const ICON = {
  download: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4.5v10M8 10.8l4 4 4-4M5 19.5h14" /></svg>',
  trash: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4.5 7h15M9.5 7V5.5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1V7M6.5 7l.7 11a1.6 1.6 0 0 0 1.6 1.5h6.4a1.6 1.6 0 0 0 1.6-1.5L17.5 7M10.3 10.8v5M13.7 10.8v5" /></svg>',
  chevron: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m9.5 7 5 5-5 5" /></svg>',
  folder: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7.5a2 2 0 0 1 2-2h3.6l2 2.2h7.4a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" /></svg>',
  plus: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5.5v13M5.5 12h13" /></svg>',
  close: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m7 7 10 10M17 7 7 17" /></svg>',
  up: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 18V6M7 11l5-5 5 5" /></svg>',
  down: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 6v12M7 13l5 5 5-5" /></svg>',
  more: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h.01M12 12h.01M18 12h.01" stroke-width="2.6" /></svg>',
  edit: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m5 19 .8-3.6L16.2 5a1.8 1.8 0 0 1 2.6 2.6L8.5 18.1z" /></svg>',
};

/* On tablets and phones the sidebar lies over the conversation */
const SIDEBAR_OVER = matchMedia("(max-width: 900px)");

function showSidebar(open) {
  $("sidebar").classList.toggle("collapsed", !open);
}

function leaveSidebar() {
  if (SIDEBAR_OVER.matches) showSidebar(false);
}

// Without a mouse the row buttons open from a "⋯" button
const moreButton = `<button class="conv-mini-btn more-btn" title="更多操作" aria-label="更多操作">${ICON.more}</button>`;

function bindSidebar() {
  document.body.classList.toggle("touch", IS_PHONE || matchMedia("(hover: none)").matches);
  $("conv-list").addEventListener(
    "click",
    (e) => {
      const more = e.target.closest(".more-btn");
      document.querySelectorAll("#conv-list .show-actions").forEach((el) => el.classList.remove("show-actions"));
      if (!more) return;
      e.stopPropagation();
      more.closest(".conv-item, .project-header").classList.add("show-actions");
    },
    true
  );
  $("btn-toggle-sidebar").onclick = () => showSidebar(true);
  $("btn-close-sidebar").onclick = () => showSidebar(false);
  $("sidebar-backdrop").onclick = () => showSidebar(false);
  // Swipe left to close
  let from = null;
  $("sidebar").addEventListener("touchstart", (e) => (from = e.touches[0]), { passive: true });
  $("sidebar").addEventListener("touchend", (e) => {
    const to = e.changedTouches[0];
    if (from && from.clientX - to.clientX > 60 && Math.abs(from.clientY - to.clientY) < 50) leaveSidebar();
    from = null;
  });
  // Turning a tablet changes which kind of sidebar fits
  SIDEBAR_OVER.addEventListener("change", () => showSidebar(!SIDEBAR_OVER.matches));
  showSidebar(!SIDEBAR_OVER.matches);
  requestAnimationFrame(() => document.body.classList.add("ready"));
}

function renderConvList() {
  const box = $("conv-list");
  box.innerHTML = "";
  const isSearching = Boolean($("search-input").value.trim());

  const validProjectIds = new Set(state.projects.map((p) => p.id));

  // 1. Projects section (fixed sequence of projects, each with fixed ordered conversations)
  const projSection = document.createElement("div");
  projSection.className = "sidebar-section";
  projSection.innerHTML = `
    <div class="sidebar-section-header">
      <span>研究项目 <span class="section-count">${state.projects.length}</span></span>
      <button class="conv-mini-btn" id="btn-inline-new-proj" title="新建研究项目" aria-label="新建研究项目">${ICON.plus}</button>
    </div>
  `;
  projSection.querySelector("#btn-inline-new-proj").onclick = () => openProjectModal(null);

  if (state.projects.length === 0) {
    const emptyProj = document.createElement("div");
    emptyProj.className = "project-empty-hint";
    emptyProj.textContent = "暂无项目 · 点击上方「新建项目」将对话归入固定序列";
    projSection.appendChild(emptyProj);
  } else {
    state.projects.forEach((p, pIdx) => {
      const pConvs = getProjectConversations(p.id);
      if (isSearching && pConvs.length === 0) return;

      const group = document.createElement("div");
      group.style.setProperty("--proj-color", p.color || "#5b8cff");

      const collapsed = Boolean(p.collapsed) && !isSearching;
      group.className = "project-group" + (collapsed ? "" : " open");
      const header = document.createElement("div");
      header.className = "project-header";
      header.title = p.description ? `${p.name}：${p.description}` : p.name;
      header.innerHTML = `
        <span class="project-icon">${ICON.folder}</span>
        <span class="project-name">${escapeHtml(p.name)}</span>
        <span class="project-count">${pConvs.length}</span>
        ${moreButton}
        <span class="project-chevron">${ICON.chevron}</span>
        <div class="project-actions">
          <button class="conv-mini-btn btn-proj-add-conv" title="在此项目序列末尾新建对话">${ICON.plus}</button>
          <button class="conv-mini-btn btn-proj-up" ${pIdx <= 0 ? "disabled" : ""} title="项目上移">${ICON.up}</button>
          <button class="conv-mini-btn btn-proj-down" ${pIdx >= state.projects.length - 1 ? "disabled" : ""} title="项目下移">${ICON.down}</button>
          <button class="conv-mini-btn btn-proj-edit" title="编辑或删除项目">${ICON.edit}</button>
        </div>
      `;

      header.onclick = async (e) => {
        if (e.target.closest(".project-actions")) return;
        p.collapsed = !p.collapsed;
        renderConvList();
        api(`api/projects/${p.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ collapsed: p.collapsed }),
        }).catch(() => {});
      };

      header.querySelector(".btn-proj-add-conv").onclick = async (e) => {
        e.stopPropagation();
        if (p.collapsed) {
          p.collapsed = false;
          api(`api/projects/${p.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ collapsed: false }),
          }).catch(() => {});
        }
        leaveSidebar();
        await createNewConversation(p.id);
      };
      header.querySelector(".btn-proj-up").onclick = (e) => {
        e.stopPropagation();
        reorderProjectItem(p.id, -1);
      };
      header.querySelector(".btn-proj-down").onclick = (e) => {
        e.stopPropagation();
        reorderProjectItem(p.id, 1);
      };
      header.querySelector(".btn-proj-edit").onclick = (e) => {
        e.stopPropagation();
        openProjectModal(p);
      };

      // Allow dropping any conversation onto the project header or list to append to its sequence
      const wireDropTarget = (el) => {
        el.addEventListener("dragover", (e) => {
          if (!state.dragConvId) return;
          e.preventDefault();
          e.stopPropagation();
          group.classList.add("drag-over");
        });
        el.addEventListener("dragleave", () => group.classList.remove("drag-over"));
        el.addEventListener("drop", async (e) => {
          if (!state.dragConvId) return;
          e.preventDefault();
          e.stopPropagation();
          group.classList.remove("drag-over");
          const draggedId = state.dragConvId;
          state.dragConvId = null;
          await dropConversationInProject(p.id, draggedId, null);
        });
      };
      wireDropTarget(header);

      group.appendChild(header);

      if (!collapsed) {
        const listEl = document.createElement("div");
        listEl.className = "project-conv-list";
        wireDropTarget(listEl);

        if (pConvs.length === 0) {
          const emp = document.createElement("div");
          emp.className = "project-conv-empty";
          emp.textContent = "拖拽对话到此处，或点 + 新建";
          listEl.appendChild(emp);
        } else {
          pConvs.forEach((c, idx) => {
            listEl.appendChild(
              buildConvRowElement(c, { projectId: p.id, seqIndex: idx, seqTotal: pConvs.length })
            );
          });
        }
        group.appendChild(listEl);
      }

      projSection.appendChild(group);
    });
  }
  box.appendChild(projSection);

  // 2. Ungrouped conversations section
  const ungrouped = state.conversations.filter(
    (c) => !c.project_id || !validProjectIds.has(c.project_id)
  );
  const freeSection = document.createElement("div");
  freeSection.className = "sidebar-section";
  const freeHeader = document.createElement("div");
  freeHeader.className = "sidebar-section-header";
  freeHeader.innerHTML = `<span>未归类对话 <span class="section-count">${ungrouped.length}</span></span>`;

  // Drop here to detach conversation from project
  freeHeader.addEventListener("dragover", (e) => {
    if (!state.dragConvId || !state.dragSourceProjectId) return;
    e.preventDefault();
    freeHeader.classList.add("drag-over");
  });
  freeHeader.addEventListener("dragleave", () => freeHeader.classList.remove("drag-over"));
  freeHeader.addEventListener("drop", async (e) => {
    if (!state.dragConvId || !state.dragSourceProjectId) return;
    e.preventDefault();
    freeHeader.classList.remove("drag-over");
    const draggedId = state.dragConvId;
    state.dragConvId = null;
    await moveConversationToProject(draggedId, "");
  });
  freeSection.appendChild(freeHeader);

  if (ungrouped.length === 0) {
    const emp = document.createElement("div");
    emp.className = "muted";
    emp.style.cssText = "padding:8px 10px;text-align:center;";
    emp.textContent = isSearching ? "无匹配的未归类对话" : "所有对话均已归入项目";
    freeSection.appendChild(emp);
  } else {
    ungrouped.forEach((c) => {
      freeSection.appendChild(buildConvRowElement(c, { projectId: "" }));
    });
  }
  box.appendChild(freeSection);
}

async function createNewConversation(projectId = "") {
  const conv = await api("api/conversations/fresh", putJson({ project_id: projectId || "" }, "POST"));
  await Promise.all([loadProjects(), loadConversations()]);
  await openConversation(conv.id);
}

// Every device opens on the blank conversation, so another one may have used it since
/* ---------- Trash ---------- */
async function openTrash() {
  const { conversations } = await api("api/trash");
  const list = $("trash-list");
  list.innerHTML = conversations.length ? "" : `<div class="muted" style="padding:10px;text-align:center;">回收站是空的</div>`;
  $("btn-empty-trash").disabled = !conversations.length;
  conversations.forEach((c) => {
    const left = c.hours_left >= 24 ? `${Math.floor(c.hours_left / 24)} 天 ${c.hours_left % 24} 小时` : c.hours_left ? `${c.hours_left} 小时` : "不到 1 小时";
    const row = document.createElement("div");
    row.className = "att-card file-row";
    row.innerHTML = `
      <div class="att-info">
        <div class="att-name" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
        <div class="att-sub">还剩 ${left} · ${c.messages} 条消息${c.bytes ? ` · 文件 ${fmtBytes(c.bytes)}` : ""}</div>
      </div>
      <button class="file-btn get">恢复</button>
      <button class="file-btn del" title="彻底删除" aria-label="彻底删除 ${escapeHtml(c.title)}">${ICON.trash}</button>`;
    row.querySelector(".get").onclick = () =>
      changeTrash(() => api(`api/trash/${c.id}/restore`, { method: "POST" }), `已恢复「${c.title}」`);
    row.querySelector(".del").onclick = () => {
      if (!confirm(`彻底删除「${c.title}」和它的全部文件？删除后无法恢复。`)) return;
      changeTrash(() => api(`api/trash?conv_id=${c.id}`, { method: "DELETE" }), "已彻底删除");
    };
    list.appendChild(row);
  });
  $("trash-modal").classList.remove("hidden");
}

async function changeTrash(action, done) {
  try {
    await action();
    toast(done, "ok");
  } catch (e) {
    toast(e.message, "error");
  }
  await Promise.all([openTrash(), loadProjects(), loadConversations()]);
  renderConvList();
  loadStorage();
}

function emptyTrash() {
  if (!confirm("彻底删除回收站里的全部对话和它们的文件？删除后无法恢复。")) return;
  changeTrash(() => api("api/trash", { method: "DELETE" }), "回收站已清空");
}

async function leaveIfTaken() {
  if (state.messages.length || state.pendingAttachments.length) return;
  const now = await api(`api/conversations/${state.currentConv.id}`).catch(() => null); // null: removed meanwhile
  if (!now || now.messages.length || now.attachments.length > state.attachments.length) {
    await createNewConversation(state.currentConv.project_id);
  }
}

async function openConversation(convId) {
  detachCurrentStream();
  const data = await api(`api/conversations/${convId}?mode=${encodeURIComponent(state.mode)}`);
  state.currentConv = data.conversation;
  state.messages = data.messages || [];
  state.attachments = data.attachments || [];
  state.contextStats = data.context_stats;
  state.pendingAttachments = [];

  if (data.active_job && data.active_job.status === "running") {
    state.activeJobConvIds.add(convId);
  }

  $("conv-title-input").value = state.currentConv.title;
  $("conv-folder-input").value = state.currentConv.folder || "默认研究";
  $("conv-tags-input").value = (state.currentConv.tags || []).join(", ");

  setMode(state.currentConv.preferred_mode || "claude", false);
  $("claude-model-select").value = knownModel("claude", state.currentConv.claude_model);
  $("codex-model-select").value = knownModel("codex", state.currentConv.codex_model);
  populateEffortSelect("claude", state.currentConv.claude_effort || "default");
  populateEffortSelect("codex", state.currentConv.codex_effort || "default");

  renderConvList();
  renderContextMeter(state.contextStats);
  renderMessages();
  renderSkills();
  renderAttachmentsPanel();
  renderPendingAttachments();

  if (data.active_job && data.active_job.status === "running") {
    attachToBackgroundJob(data.active_job);
  }
}

async function saveConvMeta() {
  if (!state.currentConv) return;
  const title = $("conv-title-input").value.trim() || "未命名学术研究";
  const folder = $("conv-folder-input").value.trim() || "默认研究";
  const tags = $("conv-tags-input").value
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean);
  const res = await api(`api/conversations/${state.currentConv.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, folder, tags }),
  });
  state.currentConv = res.conversation;
  await loadConversations();
  toast("已保存会话信息", "ok");
}

/* ---------- Context Limit Progress Bar ---------- */
function renderContextMeter(stats) {
  if (!stats) return;
  state.contextStats = stats;

  $("ctx-label").textContent = stats.limit_label || "上下文占用";
  $("ctx-nums").textContent = `${stats.percent}%`;
  $("context-meter").title = `上下文 ${fmtTokens(stats.total_tokens)} / ${fmtTokens(stats.limit_tokens)}，点击看明细`;

  const bar = $("ctx-bar");
  bar.style.width = `${Math.min(100, stats.percent)}%`;
  bar.className = `progress-fill ${stats.status}`;

  $("ctx-handoff").classList.toggle("hidden", stats.status === "healthy");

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
  loadConvFiles();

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
      const orderedAssistants = sortAssistantsFixedOrder(turn.assistants);
      orderedAssistants.forEach((a) => {
        grid.appendChild(buildAssistantEl(a, turn.user, orderedAssistants));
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
        img.src = `api/attachments/${a.id}/raw`;
        img.title = a.filename;
        img.onclick = () => openLightbox(img.src);
        attWrap.appendChild(img);
      } else {
        const chip = document.createElement("span");
        chip.className = "user-att-chip";
        chip.innerHTML = `${FILE_ICONS.text}<span>${escapeHtml(a.filename)}</span>`;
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
        <img src="${escapeHtml(relUrl(gi.url))}" alt="${escapeHtml(gi.filename || "生成图像")}" />
        <div class="gen-image-bar">
          <span class="gen-image-name">${escapeHtml(gi.filename || "生成图像")}</span>
          <a class="file-btn get" href="${escapeHtml(relUrl(gi.url))}" download="${escapeHtml(gi.filename || "image.png")}">${ICON.download}保存原图</a>
        </div>
      `;
      wrap.querySelector("img").onclick = () => openLightbox(relUrl(gi.url));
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
    const res = await api(`api/messages/${msg.id}/adopt`, {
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

/* ---------- Streaming Chat Execution & Background Live Reattach ---------- */
function detachCurrentStream() {
  if (state.abortController) {
    try {
      state.abortController.abort();
    } catch (_) {}
  }
  (state.activeTimers || []).forEach((tid) => clearInterval(tid));
  state.activeTimers = [];
  state.streaming = false;
  state.currentStreamId = null;
  state.abortController = null;
  if ($("btn-send")) $("btn-send").classList.remove("hidden");
  if ($("btn-stop")) $("btn-stop").classList.add("hidden");
}

function createLiveCardSlot(liveGrid, prov, startedAtEpochSec, initialState = null) {
  const init = initialState || {};
  const card = document.createElement("div");
  card.className = `msg-assistant ${prov}`;
  card.innerHTML = `
    <div class="msg-header">
      <span class="provider-badge ${prov}">${prov === "claude" ? "Claude" : "Codex"}</span>
      <span class="live-timer-pill">
        <span class="live-spinner"></span>
        <span class="live-stage">${escapeHtml(init.stage || "正在思考")}</span>
        <strong class="live-sec">0.0s</strong>
      </span>
    </div>
    <details class="thinking-box hidden"><summary>💭 推理过程</summary><pre></pre></details>
    <div class="md-body streaming-cursor"></div>
  `;
  insertCardInFixedColumn(liveGrid, card, prov);

  const stageEl = card.querySelector(".live-stage");
  const secEl = card.querySelector(".live-sec");
  const pillEl = card.querySelector(".live-timer-pill");
  const spinnerEl = card.querySelector(".live-spinner");
  const body = card.querySelector(".md-body");
  const thinkingBox = card.querySelector(".thinking-box");
  const thinkingPre = card.querySelector(".thinking-box pre");

  const startEpochMs = startedAtEpochSec ? startedAtEpochSec * 1000 : Date.now();
  const updateSec = () => {
    const sec = Math.max(0, (Date.now() - startEpochMs) / 1000).toFixed(1);
    secEl.textContent = `${sec}s`;
  };
  updateSec();

  let timerId = null;
  if (!init.status || init.status === "running") {
    timerId = setInterval(updateSec, 100);
    state.activeTimers.push(timerId);
  }

  const slot = {
    card,
    body,
    thinkingBox,
    thinkingPre,
    stageEl,
    secEl,
    pillEl,
    spinnerEl,
    startEpochMs,
    timerId,
    firstDelta: Boolean(init.raw),
    raw: init.raw || "",
    thinking: init.thinking || "",
  };

  if (slot.thinking) {
    thinkingBox.classList.remove("hidden");
    thinkingPre.textContent = slot.thinking;
  }
  if (slot.raw) {
    renderMarkdownMath(body, slot.raw);
  }
  if (init.status === "done") {
    if (spinnerEl) spinnerEl.remove();
    pillEl.classList.add("done");
    stageEl.textContent = "✓ 完成";
    if (init.duration_ms) secEl.textContent = `${(init.duration_ms / 1000).toFixed(1)}s`;
    body.classList.remove("streaming-cursor");
  } else if (init.status === "error") {
    if (spinnerEl) spinnerEl.remove();
    stageEl.textContent = "已中断";
    body.classList.remove("streaming-cursor");
    body.innerHTML = `<div style="color:var(--danger);white-space:pre-wrap;">⚠️ ${escapeHtml(init.error || "执行出错")}</div>`;
  }
  return slot;
}

function applyStreamEventToCards(evt, liveCards, flags) {
  if (evt.type === "status") {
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
    flags.hadError = true;
    const slot = liveCards[evt.provider];
    if (slot) {
      if (slot.timerId) clearInterval(slot.timerId);
      if (slot.spinnerEl) slot.spinnerEl.remove();
      slot.stageEl.textContent = "已中断";
      slot.secEl.textContent = `${Math.max(0, (Date.now() - slot.startEpochMs) / 1000).toFixed(1)}s`;
      slot.body.classList.remove("streaming-cursor");
      const extraHint = /login|auth|not logged in/i.test(evt.error || "")
        ? `\n\n💡 提示：请点击左下角 ${evt.provider === "claude" ? "Claude" : "Codex"} 旁的「登录」按钮完成官方订阅授权后再重试。`
        : "";
      slot.body.innerHTML = `<div style="color:var(--danger);white-space:pre-wrap;">⚠️ ${escapeHtml(evt.error + extraHint)}</div>`;
    }
    toast(`${(evt.provider || "").toUpperCase()} 错误: ${evt.error}`, "error");
  } else if (evt.type === "done") {
    const slot = liveCards[evt.provider];
    if (slot) {
      if (slot.timerId) clearInterval(slot.timerId);
      if (slot.spinnerEl) slot.spinnerEl.remove();
      slot.pillEl.classList.add("done");
      slot.stageEl.textContent = "✓ 完成";
      const finalSec = evt.duration_ms
        ? (evt.duration_ms / 1000).toFixed(1)
        : Math.max(0, (Date.now() - slot.startEpochMs) / 1000).toFixed(1);
      slot.secEl.textContent = `${finalSec}s`;
      slot.body.classList.remove("streaming-cursor");
    }
    if (evt.message) {
      state.messages.push(evt.message);
    }
  } else if (evt.type === "cancelled") {
    flags.wasCancelled = true;
    Object.values(liveCards).forEach((slot) => {
      if (!slot) return;
      if (slot.timerId) clearInterval(slot.timerId);
      if (slot.spinnerEl) slot.spinnerEl.remove();
      slot.stageEl.textContent = "已停止";
      slot.body.classList.remove("streaming-cursor");
    });
  } else if (evt.type === "complete") {
    if (evt.context_stats) {
      renderContextMeter(evt.context_stats);
    }
    loadConvFiles();
    loadStorage();
  }
}

async function attachToBackgroundJob(jobSnap) {
  if (!jobSnap || !jobSnap.stream_id || !state.currentConv) return;
  const targetConvId = jobSnap.conv_id;
  if (state.currentConv.id !== targetConvId) return;

  $("empty-state").classList.add("hidden");
  let turnBlock = document.querySelector(`.turn-block[data-turn-id="${jobSnap.turn_group_id}"]`);
  if (!turnBlock) {
    turnBlock = document.createElement("div");
    turnBlock.className = "turn-block";
    turnBlock.dataset.turnId = jobSnap.turn_group_id;
    $("messages-container").appendChild(turnBlock);
  }
  let liveGrid = turnBlock.querySelector(".assistant-grid");
  if (!liveGrid) {
    liveGrid = document.createElement("div");
    liveGrid.className = "assistant-grid";
    turnBlock.appendChild(liveGrid);
  }
  const existingCount = liveGrid.querySelectorAll(".msg-assistant").length;
  if ((jobSnap.providers || []).length >= 2 || existingCount >= 1) {
    liveGrid.classList.add("dual");
  }

  const liveCards = {};
  const orderedProviders = [...(jobSnap.providers || [])].sort(
    (a, b) => (DUAL_PROVIDER_ORDER[a] ?? 2) - (DUAL_PROVIDER_ORDER[b] ?? 2)
  );
  orderedProviders.forEach((prov) => {
    const pState = (jobSnap.provider_states || {})[prov] || {};
    if (pState.status === "done" && pState.message && pState.message.id) {
      if (liveGrid.querySelector(`.msg-assistant[data-msg-id="${pState.message.id}"]`)) {
        return; // Already rendered from DB
      }
    }
    liveCards[prov] = createLiveCardSlot(liveGrid, prov, jobSnap.started_at, pState);
  });
  scrollToBottom();

  const controller = new AbortController();
  state.streaming = true;
  state.currentStreamId = jobSnap.stream_id;
  state.abortController = controller;
  state.activeJobConvIds.add(targetConvId);
  $("btn-send").classList.add("hidden");
  $("btn-stop").classList.remove("hidden");

  const flags = { hadError: false, wasCancelled: false };
  try {
    const res = await fetch(`api/stream/${encodeURIComponent(jobSnap.stream_id)}/events`, {
      signal: controller.signal,
    });
    if (!res.ok) return;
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
        if (evt.type === "snapshot" && evt.job && evt.job.provider_states) {
          Object.entries(evt.job.provider_states).forEach(([prov, st]) => {
            const slot = liveCards[prov];
            if (!slot) return;
            if (st.thinking && st.thinking.length > slot.thinking.length) {
              slot.thinking = st.thinking;
              slot.thinkingBox.classList.remove("hidden");
              slot.thinkingPre.textContent = slot.thinking;
            }
            if (st.raw && st.raw.length > slot.raw.length) {
              slot.raw = st.raw;
              slot.firstDelta = true;
              renderMarkdownMath(slot.body, slot.raw);
            }
            if (st.stage) slot.stageEl.textContent = st.stage;
          });
          scrollToBottom();
        } else {
          applyStreamEventToCards(evt, liveCards, flags);
        }
      }
    }

    state.activeJobConvIds.delete(targetConvId);
    if (!flags.hadError && !flags.wasCancelled && state.currentConv && state.currentConv.id === targetConvId) {
      await openConversation(targetConvId);
    } else {
      renderConvList();
    }
    loadQuotas(false);
  } catch (err) {
    if (err.name !== "AbortError") {
      toast("重连流式输出失败: " + err.message, "error");
    }
  } finally {
    if (state.abortController === controller) {
      detachCurrentStream();
    }
  }
}

async function sendChat(opts = {}) {
  if (state.streaming || !state.currentConv) return;

  const isSecondOpinion = Boolean(opts.replyToUserMsgId);
  const modeToUse = opts.overrideMode || state.mode;
  const text = isSecondOpinion ? "" : $("chat-input").value.trim();
  const attIds = isSecondOpinion ? [] : state.pendingAttachments.map((a) => a.id);

  if (!isSecondOpinion && !text && attIds.length === 0) return;

  if (!isSecondOpinion) {
    if (state.claiming) return;
    state.claiming = true;
    try {
      await leaveIfTaken();
    } catch (e) {
      return toast(e.message, "error"); // the question stays in the box
    } finally {
      state.claiming = false;
    }
    $("chat-input").value = "";
    autoResizeTextarea();
    state.pendingAttachments = [];
    renderPendingAttachments();
  }

  const targetConvId = state.currentConv.id;
  const controller = new AbortController();
  state.streaming = true;
  state.abortController = controller;
  state.activeJobConvIds.add(targetConvId);
  $("btn-send").classList.add("hidden");
  $("btn-stop").classList.remove("hidden");
  $("empty-state").classList.add("hidden");
  renderConvList();

  const liveCards = {};
  let liveGrid = null;
  const flags = { hadError: false, wasCancelled: false };

  try {
    const res = await fetch(`api/conversations/${targetConvId}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: controller.signal,
      body: JSON.stringify({
        message: text,
        mode: modeToUse,
        claude_model: $("claude-model-select").value,
        codex_model: $("codex-model-select").value,
        claude_effort: $("claude-effort-select").value,
        codex_effort: $("codex-effort-select").value,
        web_search: true,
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
          if (evt.title && state.currentConv && state.currentConv.id === targetConvId && evt.title !== state.currentConv.title) {
            state.currentConv.title = evt.title;
            $("conv-title-input").value = evt.title;
            loadConversations();
          } else if (!state.conversations.some((c) => c.id === targetConvId)) {
            loadConversations(); // it was blank until now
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

          const nowEpochSec = Date.now() / 1000;
          const orderedProviders = [...(evt.providers || [])].sort(
            (a, b) => (DUAL_PROVIDER_ORDER[a] ?? 2) - (DUAL_PROVIDER_ORDER[b] ?? 2)
          );
          orderedProviders.forEach((prov) => {
            liveCards[prov] = createLiveCardSlot(liveGrid, prov, nowEpochSec, null);
          });
          scrollToBottom();
        } else {
          applyStreamEventToCards(evt, liveCards, flags);
        }
      }
    }

    state.activeJobConvIds.delete(targetConvId);
    if (!flags.hadError && !flags.wasCancelled && state.currentConv && state.currentConv.id === targetConvId) {
      await openConversation(targetConvId);
    } else {
      renderConvList();
    }
    loadQuotas(false);
  } catch (err) {
    if (err.name !== "AbortError") {
      state.activeJobConvIds.delete(targetConvId);
      renderConvList();
      toast("发送出错: " + err.message, "error");
    }
  } finally {
    if (state.abortController === controller) {
      detachCurrentStream();
    }
  }
}

async function stopGeneration() {
  const sid = state.currentStreamId;
  const cid = state.currentConv && state.currentConv.id;
  if (sid) {
    await api(`api/stream/${sid}/cancel`, { method: "POST" }).catch(() => {});
  }
  if (cid) state.activeJobConvIds.delete(cid);
  detachCurrentStream();
  renderConvList();
  toast("已手动停止生成");
}

async function syncBackgroundJobs() {
  try {
    const res = await api("api/ping");
    const jobs = res.active_jobs || [];
    const nextIds = new Set(jobs.map((j) => j.conv_id));
    const prevIds = state.activeJobConvIds;
    const prevMap = state.activeJobsMap;

    let changed = nextIds.size !== prevIds.size;
    if (!changed) {
      for (const id of nextIds) {
        if (!prevIds.has(id)) {
          changed = true;
          break;
        }
      }
    }

    // Detect background jobs that finished while viewing another conversation
    const finishedIds = [];
    for (const oldId of prevIds) {
      if (!nextIds.has(oldId)) {
        finishedIds.push(oldId);
      }
    }

    state.activeJobConvIds = nextIds;
    state.activeJobsMap = new Map(jobs.map((j) => [j.conv_id, j]));

    if (finishedIds.length > 0) {
      await loadConversations();
      for (const fid of finishedIds) {
        const meta = prevMap.get(fid);
        if (state.currentConv && state.currentConv.id === fid && !state.streaming) {
          await openConversation(fid);
        } else if (!state.currentConv || state.currentConv.id !== fid) {
          toast(`✓ 后台对话「${(meta && meta.title) || "研究对话"}」已算完并自动保存`, "ok");
        }
      }
      loadQuotas(false);
    } else if (changed) {
      renderConvList();
    }
  } catch (_) {}
}

/* ---------- File Upload (Button, Drag-Drop, Ctrl+V Paste) ---------- */
async function uploadFiles(fileList) {
  if (!state.currentConv || !fileList || fileList.length === 0) return;
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);

  toast(`正在上传并解析 ${fileList.length} 个文件...`);
  try {
    await leaveIfTaken();
    const res = await api(`api/conversations/${state.currentConv.id}/upload`, {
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
    loadConversations();
  } catch (e) {
    toast("上传失败: " + e.message, "error");
  }
  loadStorage();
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
      ${a.file_kind === "image" ? `<img src="api/attachments/${a.id}/raw" />` : fileIcon(a.filename)}
      <span class="pending-text"><span class="pending-name" title="${escapeHtml(a.filename)}">${escapeHtml(a.filename)}</span><span class="muted">${fmtTokens(a.token_estimate)} tok</span></span>
      <button title="从本次提问移除" aria-label="移除 ${escapeHtml(a.filename)}">${ICON.close}</button>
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
    card.className = "att-card file-row";
    card.innerHTML = `
      ${fileIcon(a.filename)}
      <div class="att-info">
        <div class="att-name" title="${escapeHtml(a.filename)}">${escapeHtml(a.filename)}</div>
        <div class="att-sub">${a.file_kind} · ${fmtBytes(a.size_bytes)} · ~${fmtTokens(a.token_estimate)} tok</div>
      </div>
      <button class="file-btn del btn-del-att" title="删除附件以释放上下文" aria-label="删除附件">${ICON.trash}</button>
    `;
    if (a.file_kind === "image") {
      card.querySelector(".att-info").style.cursor = "pointer";
      card.querySelector(".att-info").onclick = () => openLightbox(`api/attachments/${a.id}/raw`);
    }
    card.querySelector(".btn-del-att").onclick = async () => {
      if (!confirm(`删除附件「${a.filename}」并释放其占用的上下文？`)) return;
      const res = await api(`api/attachments/${a.id}`, { method: "DELETE" });
      state.attachments = state.attachments.filter((x) => x.id !== a.id);
      state.pendingAttachments = state.pendingAttachments.filter((x) => x.id !== a.id);
      renderAttachmentsPanel();
      renderPendingAttachments();
      if (res.context_stats) renderContextMeter(res.context_stats);
      loadStorage();
    };
    list.appendChild(card);
  });
}

/* ---------- Storage Usage ---------- */
const DISK_LEVEL_TEXT = {
  ok: "空间充足",
  warn: "剩余空间偏少，建议清理不用的文件",
  full: "剩余空间不足，已暂停上传新文件",
};

const FILE_ICONS = {
  image: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="4.5" width="17" height="15" rx="3" /><circle cx="9" cy="9.8" r="1.5" /><path d="m4 17 4.6-4.2 3.2 2.8 3.4-3.4 5 4.6" /></svg>',
  text: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M13.5 3.5H7.5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-10z" /><path d="M13.5 3.5v5h5" /><path d="M9 13h6M9 16.5h4" /></svg>',
  pdf: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M13.5 3.5H7.5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-10z" /><path d="M13.5 3.5v5h5" /><path d="M9 16.5v-4h1.4a1.2 1.2 0 0 1 0 2.5H9" /></svg>',
  code: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m8.5 8-4 4 4 4M15.5 8l4 4-4 4M13.3 6l-2.6 12" /></svg>',
  table: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="4.5" width="17" height="15" rx="3" /><path d="M3.5 9.5h17M3.5 14.5h17M9.5 9.5v10" /></svg>',
  archive: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="4.5" width="17" height="5" rx="1.5" /><path d="M5 9.5v8a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-8M10 13.2h4" /></svg>',
};
const FILE_TYPES = {
  image: "png jpg jpeg gif webp bmp svg tif tiff heic",
  pdf: "pdf",
  code: "py js ts css html htm json c cpp h java m r jl sh ipynb tex bib xml yaml yml toml sql f90 nb",
  table: "csv tsv xls xlsx xlsm ods parquet dat",
  archive: "zip gz tgz tar 7z rar bz2 xz",
};

function fileIcon(name) {
  const ext = String(name).split(".").pop().toLowerCase();
  const type = Object.keys(FILE_TYPES).find((t) => FILE_TYPES[t].split(" ").includes(ext)) || "text";
  return `<span class="file-icon ${type}">${FILE_ICONS[type]}</span>`;
}

function renderStorageWidget(r) {
  const uploads = r.scholar.parts.find((p) => p.key === "uploads").bytes;
  const usedPct = (r.disk.used / r.disk.total) * 100;
  $("storage-uploads").textContent = fmtBytes(uploads);
  $("storage-free").textContent = `服务器剩余 ${fmtBytes(r.disk.free)}`;
  state.diskLevel = r.disk.level;
  renderStatusAlert();
  const bar = $("storage-bar");
  bar.style.width = `${usedPct.toFixed(1)}%`;
  bar.className = `quota-bar-fill ${{ ok: "ok", warn: "warn", full: "low" }[r.disk.level]}`;
}

async function loadStorage() {
  try {
    const r = await api("api/storage");
    renderStorageWidget(r);
    return r;
  } catch (e) {
    $("storage-free").textContent = "读取失败，点击重试";
    return null;
  }
}

/* Old files: deleted once a day when their conversation was not used for the chosen number of days */
function renderRetention(r) {
  state.retention = r;
  $("retention-days").value = r.days;
  const rule = r.days ? `清理 ${r.days} 天没用过的对话里的文件，文字保留。` : "已关闭。填入天数即可开启。";
  const now = r.count ? `现在有 ${r.count} 个（${fmtBytes(r.bytes)}）到期。` : r.days ? "现在没有到期的文件。" : "";
  const last = r.last ? `上次于 ${r.last.at.slice(0, 10)} 清理了 ${r.last.count} 个（${fmtBytes(r.last.bytes)}）。` : "";
  $("retention-note").textContent = rule + now + last;
  $("btn-clean-old").disabled = !r.count;
}

async function loadRetention() {
  renderRetention(await api("api/retention"));
}

async function saveRetention() {
  const text = $("retention-days").value.trim();
  const days = Number(text);
  try {
    if (!text || !Number.isInteger(days)) throw new Error("请填写整数天数，0 表示不自动清理");
    if (days === state.retention.days) return;
    const next = await api(`api/retention?days=${days}`);
    const warning = `改成 ${days} 天后，有 ${next.count} 个文件（${fmtBytes(next.bytes)}）会在一天内从云端永久删除。要保留的请先下载。\n\n确定修改？`;
    if (next.count && !confirm(warning)) return renderRetention(state.retention);
    renderRetention(await api("api/retention", putJson({ days })));
    toast(days ? `已改为清理 ${days} 天没用过的文件` : "已关闭自动清理", "ok");
  } catch (e) {
    toast(e.message, "error");
    renderRetention(state.retention);
  }
}

async function cleanOldFiles() {
  const { days, count, bytes } = state.retention;
  if (!confirm(`从云服务器永久删除 ${count} 个超过 ${days} 天没用过的文件（${fmtBytes(bytes)}）？删除后无法恢复，要保留的请先下载。`)) return;
  try {
    const done = await api("api/retention/clean", putJson({ days }, "POST"));
    toast(`已删除 ${done.count} 个文件，释放 ${fmtBytes(done.bytes)}`, "ok");
  } catch (e) {
    toast("清理失败: " + e.message, "error");
  }
  loadRetention();
  loadStorage();
  loadConvFiles();
}

function diskCard(disk, note) {
  const pct = (disk.used / disk.total) * 100;
  const lvl = disk.level || "ok";
  return `
    <div class="storage-disk ${lvl}">
      <div class="storage-disk-top">
        <strong>云服务器剩余 ${fmtBytes(disk.free)}</strong>
        <span class="muted">共 ${fmtBytes(disk.total)}，已用 ${pct.toFixed(0)}%</span>
      </div>
      <div class="quota-bar"><div class="quota-bar-fill ${{ ok: "ok", warn: "warn", full: "low" }[lvl]}" style="width:${pct.toFixed(1)}%"></div></div>
      <div class="muted">${note}</div>
    </div>`;
}

const outputUrl = (f) =>
  `api/files/${encodeURIComponent(f.conversation_id)}/${f.area}/${f.path.split("/").map(encodeURIComponent).join("/")}`;

// One file row with a direct download link and a delete button
function fileRow({ name, sub, bytes, href, onDelete }) {
  const row = document.createElement("div");
  row.className = "att-card file-row";
  row.innerHTML = `
    ${fileIcon(name)}
    <div class="att-info">
      <div class="att-name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>
      <div class="att-sub">${escapeHtml(sub)}</div>
    </div>
    <span class="storage-size">${fmtBytes(bytes)}</span>
    <a class="file-btn get" href="${escapeHtml(href)}" download aria-label="下载 ${escapeHtml(name)}">${ICON.download}下载</a>
    <button class="file-btn del" title="从云端删除" aria-label="删除 ${escapeHtml(name)}">${ICON.trash}</button>`;
  const del = row.querySelector("button");
  del.onclick = onDelete;
  row.querySelector("a").onclick = () => {
    del.textContent = "已存好，删云端";
    del.classList.add("saved");
  };
  return row;
}

function fillFileList(list, rows, emptyText) {
  list.innerHTML = rows.length ? "" : `<div class="muted" style="padding:10px;text-align:center;">${emptyText}</div>`;
  rows.forEach((r) => list.appendChild(r));
}

const shortDate = (epoch) => new Date(epoch * 1000).toLocaleDateString("sv-SE");

function renderStorageModal(r) {
  const shown = r.files.filter((f) => !f.missing);
  const parts = r.scholar.parts
    .map((p) => `<div class="breakdown-row"><span>${p.label}</span><span>${fmtBytes(p.bytes)}</span></div>`)
    .join("");
  const limits = `${DISK_LEVEL_TEXT[r.disk.level]}。低于 ${fmtBytes(r.limits.min_free_bytes)} 时会拒绝上传，单个文件上限 ${fmtBytes(r.limits.max_upload_bytes)}。`;
  $("storage-body").innerHTML = `
    ${diskCard(r.disk, limits)}
    <div>
      <div class="breakdown-row strong"><span>Scholar 共占用</span><span>${fmtBytes(r.scholar.total)}</span></div>
      ${parts}
    </div>
    <div class="storage-files-head"><strong>上传的文件（${shown.length} 个）</strong><span class="muted">从大到小</span></div>
    <div class="storage-files" id="storage-files"></div>
    <div class="storage-files-head"><strong>模型生成的文件（${r.outputs.length} 个）</strong><span class="muted">从大到小</span></div>
    <div class="storage-files" id="storage-outputs"></div>`;
  fillFileList(
    $("storage-files"),
    shown.map((f) =>
      fileRow({
        name: f.filename,
        sub: `${f.created_at.slice(0, 10)} · ${f.conversation_title}`,
        bytes: f.size_bytes,
        href: `api/attachments/${f.id}/raw`,
        onDelete: () => deleteStoredFile(f),
      })
    ),
    "还没有上传文件"
  );
  fillFileList(
    $("storage-outputs"),
    r.outputs.map((f) => outputRow(f, `${shortDate(f.modified_at)} · ${f.conversation_title}`)),
    "还没有生成文件"
  );
}

/* ---------- Files Produced by the Models ---------- */
function outputRow(f, sub) {
  return fileRow({
    name: f.filename,
    sub,
    bytes: f.size_bytes,
    href: outputUrl(f),
    onDelete: () => deleteOutput(f),
  });
}

async function deleteOutput(f) {
  const effect = f.area === "generated" ? "对话里的这张图片将无法显示。" : "模型以后在这个对话里将无法再使用它。";
  if (!confirm(`从云服务器永久删除「${f.filename}」（${fmtBytes(f.size_bytes)}）？\n\n已下载到你设备上的副本不受影响。${effect}`)) return;
  try {
    await api(outputUrl(f), { method: "DELETE" });
    toast(`已删除，释放 ${fmtBytes(f.size_bytes)}`, "ok");
  } catch (e) {
    toast("删除失败: " + e.message, "error");
  }
  loadConvFiles();
  const r = await loadStorage();
  if (r && !$("storage-modal").classList.contains("hidden")) renderStorageModal(r);
}

async function loadConvFiles() {
  const box = $("conv-files");
  const id = state.currentConv && state.currentConv.id;
  let files = [];
  if (id) {
    try {
      files = (await api(`api/conversations/${id}/files`)).files;
    } catch (_) {}
  }
  if (id !== (state.currentConv && state.currentConv.id)) return; // switched conversation meanwhile
  const vp = $("messages-viewport");
  const atBottom = vp.scrollHeight - vp.scrollTop - vp.clientHeight < 60;
  box.classList.toggle("hidden", files.length === 0);
  if (files.length === 0) {
    box.innerHTML = "";
    return;
  }
  // Folded until clicked; a refresh within the same conversation leaves it as it is
  const open = box.dataset.conv === id && Boolean(box.querySelector("details[open]"));
  box.dataset.conv = id;
  box.innerHTML = `
    <details ${open ? "open" : ""}>
      <summary>${ICON.folder}<span class="files-title">生成的文件 <span class="section-count">${files.length}</span></span><span class="muted">点「下载」直接保存到你的设备</span>${ICON.chevron}</summary>
      <div class="storage-files"></div>
    </details>`;
  fillFileList(box.querySelector(".storage-files"), files.map((f) => outputRow(f, shortDate(f.modified_at))), "");
  if (atBottom) scrollToBottom();
}

/* ---------- Whole-Server Storage ---------- */
const SERVER_LABELS = {
  "/home": "用户目录", "/home/admin": "admin 的文件", "/var/www": "网站", "/var/www/bian/games": "网页游戏",
  "/var/backups": "网站备份", "/var/cache": "系统缓存", "/var/log": "日志", "/var/lib": "系统和数据库数据",
  "/usr": "系统和软件", "/opt": "自装程序", "/opt/scholar": "Scholar 程序", "/var/lib/scholar": "Scholar 数据",
  "/tmp": "临时文件", "/swapfile-cloud-desktop": "虚拟内存文件", "/home/admin/.codex": "admin 的 Codex",
  "/home/admin/.cache": "缓存", "/home/admin/.config": "软件配置", "/home/admin/.local": "软件数据",
};

function renderServerStorage(r, path = "/") {
  const level = state.diskLevel || "ok";
  const time = new Date(r.scanned_at * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
  const total = r.cleanable.reduce((n, i) => n + i.bytes, 0);
  $("storage-body").innerHTML = `
    ${diskCard({ ...r.disk, level }, `${time} 扫描的结果`)}
    <div class="storage-files-head"><strong>可以清理（共 ${fmtBytes(total)}）</strong><span class="muted">目前没有程序在用，删除前请确认你不再需要</span></div>
    <div class="storage-files" id="clean-list"></div>
    <form id="clean-form" class="clean-form ${r.cleanable.length ? "" : "hidden"}">
      <input type="text" autocomplete="username" value="scholar" hidden />
      <input type="password" id="clean-password" autocomplete="current-password" placeholder="输入 Scholar 访问密码以确认" aria-label="Scholar 访问密码" />
      <button class="btn-danger" id="btn-clean" disabled>删除选中</button>
    </form>
    <div class="storage-files-head"><strong>空间分布</strong><span class="muted">点目录看里面，只显示 5 MB 以上的</span></div>
    <div id="disk-browser"></div>`;

  const list = $("clean-list");
  if (!r.cleanable.length) list.innerHTML = `<div class="muted" style="padding:10px;text-align:center;">没有可以清理的文件</div>`;
  r.cleanable.forEach((i) => {
    const row = document.createElement("label");
    row.className = "att-card clean-row";
    row.innerHTML = `
      <input type="checkbox" value="${i.id}" />
      <div class="att-info">
        <div class="att-name" title="${escapeHtml(i.path)}">${escapeHtml(i.path.split("/").pop())}</div>
        <div class="att-sub">${escapeHtml(i.kind)} · ${shortDate(i.mtime)} · ${escapeHtml(i.path)}</div>
      </div>
      <strong class="storage-size">${fmtBytes(i.bytes)}</strong>`;
    list.appendChild(row);
  });
  const chosen = () => {
    const ids = new Set([...list.querySelectorAll("input:checked")].map((x) => x.value));
    return r.cleanable.filter((i) => ids.has(i.id));
  };
  const update = () => {
    const picked = chosen();
    $("btn-clean").disabled = picked.length === 0 || !$("clean-password").value;
    $("btn-clean").textContent = picked.length
      ? `删除选中的 ${picked.length} 项（${fmtBytes(picked.reduce((n, i) => n + i.bytes, 0))}）`
      : "删除选中";
  };
  list.onchange = update;
  $("clean-password").oninput = update;
  $("clean-form").onsubmit = (e) => {
    e.preventDefault();
    deleteServerItems(chosen());
  };
  renderDiskBrowser(r, path);
}

function renderDiskBrowser(r, path) {
  const box = $("disk-browser");
  const prefix = path === "/" ? "/" : path + "/";
  const kids = r.entries.filter((e) => e.path !== path && e.path.startsWith(prefix) && !e.path.slice(prefix.length).includes("/"));
  const size = (r.entries.find((e) => e.path === path) || { bytes: 0 }).bytes;
  const hasKids = (p) => r.entries.some((e) => e.path.startsWith(p + "/"));
  box.innerHTML = `<div class="disk-path"><span>${escapeHtml(path === "/" ? "整个硬盘" : path)} · ${fmtBytes(size)}</span></div>`;
  if (path !== "/") {
    const up = document.createElement("button");
    up.className = "btn-small";
    up.textContent = "← 返回上一级";
    up.onclick = () => renderDiskBrowser(r, path.slice(0, path.lastIndexOf("/")) || "/");
    box.firstElementChild.prepend(up);
  }
  kids.forEach((e) => {
    const open = e.dir && hasKids(e.path);
    const row = document.createElement(open ? "button" : "div");
    row.className = "disk-row";
    const label = SERVER_LABELS[e.path];
    row.innerHTML = `
      <span class="disk-fill" style="width:${((e.bytes / (size || 1)) * 100).toFixed(1)}%"></span>
      <span class="disk-name">${e.dir ? ICON.folder : FILE_ICONS.text}${escapeHtml(e.path.slice(prefix.length))}${label ? ` <span class="muted">${label}</span>` : ""}</span>
      <span class="storage-size">${fmtBytes(e.bytes)}${open ? " ›" : ""}</span>`;
    if (open) row.onclick = () => renderDiskBrowser(r, e.path);
    box.appendChild(row);
  });
}

async function deleteServerItems(items) {
  if (!items.length) return;
  const total = fmtBytes(items.reduce((n, i) => n + i.bytes, 0));
  const names = items.slice(0, 12).map((i) => `· ${i.path}（${fmtBytes(i.bytes)}）`).join("\n");
  const more = items.length > 12 ? `\n… 另外 ${items.length - 12} 项` : "";
  if (!confirm(`从云服务器永久删除以下 ${items.length} 项，共 ${total}？删除后无法恢复。\n\n${names}${more}`)) return;
  const btn = $("btn-clean");
  btn.disabled = true;
  btn.textContent = "正在删除...";
  try {
    const res = await api("api/server-storage/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: items.map((i) => i.id), password: $("clean-password").value }),
    });
    toast(`已删除 ${res.deleted.length} 项，释放 ${fmtBytes(res.freed)}`, "ok");
    if (res.failed.length) toast(`${res.failed.length} 项没有删除：${res.failed[0].error}`, "error");
    loadStorage();
    openServerStorage();
  } catch (e) {
    toast(e.message, "error");
    btn.textContent = "删除选中";
    $("clean-password").value = "";
    $("clean-password").focus();
  }
}

async function openServerStorage(refresh = false) {
  $("storage-body").innerHTML = `<div class="muted">正在扫描整台服务器，通常几秒就好...</div>`;
  let r = null;
  try {
    r = await api(`api/server-storage?refresh=${refresh}`);
  } catch (e) {
    if (state.storageView === "server") $("storage-body").innerHTML = `<div class="muted">${escapeHtml(e.message)}</div>`;
    return;
  }
  if (state.storageView === "server") renderServerStorage(r);
}

function showStorageView(view, refresh = false) {
  state.storageView = view;
  document.querySelectorAll("#storage-tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.view === view)));
  if (view === "server") return openServerStorage(refresh);
  return openScholarStorage();
}

async function openScholarStorage() {
  $("storage-body").innerHTML = `<div class="muted">正在统计...</div>`;
  const r = await loadStorage();
  if (state.storageView !== "scholar") return;
  if (r) renderStorageModal(r);
  else $("storage-body").innerHTML = `<div class="muted">读取失败，请稍后重试。</div>`;
}

function openStorageModal() {
  $("storage-modal").classList.remove("hidden");
  showStorageView("scholar");
}

async function deleteStoredFile(f) {
  if (!confirm(`从云服务器永久删除「${f.filename}」（${fmtBytes(f.size_bytes)}）？\n\n对话「${f.conversation_title}」以后将无法再引用它，已有的回答不受影响。`)) return;
  try {
    const res = await api(`api/attachments/${f.id}`, { method: "DELETE" });
    if (state.currentConv && state.currentConv.id === f.conversation_id) {
      state.attachments = state.attachments.filter((x) => x.id !== f.id);
      state.pendingAttachments = state.pendingAttachments.filter((x) => x.id !== f.id);
      renderAttachmentsPanel();
      renderPendingAttachments();
      if (res.context_stats) renderContextMeter(res.context_stats);
    }
    toast(`已删除，释放 ${fmtBytes(f.size_bytes)}`, "ok");
  } catch (e) {
    toast("删除失败: " + e.message, "error");
  }
  const r = await loadStorage();
  if (r) renderStorageModal(r);
}

/* ---------- Skills Management ---------- */
async function loadSkills() {
  const data = await api("api/skills");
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
        <span>来源: ${sk.source === "local" ? "工作站内置/自定义" : sk.source + " 云端"}</span>
        <span>~${fmtTokens(sk.token_estimate)} tok</span>
      </div>
    `;
    card.querySelector("input[type=checkbox]").onchange = async (e) => {
      if (!state.currentConv) return;
      const next = new Set(state.currentConv.active_skills || []);
      if (e.target.checked) next.add(sk.id);
      else next.delete(sk.id);
      const res = await api(`api/conversations/${state.currentConv.id}`, {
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
  await api("api/skills", {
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
  const data = await api("api/memories");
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
      await api(`api/memories/${m.id}/toggle`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: e.target.checked }),
      });
      await loadMemories();
      if (state.currentConv) {
        const d = await api(`api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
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
  await api("api/memories", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, title, category, content, enabled: true }),
  });
  $("memory-modal").classList.add("hidden");
  await loadMemories();
  if (state.currentConv) {
    const d = await api(`api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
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
    await api(`api/memories/extract/${state.currentConv.id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: prov,
        model: prov === "claude" ? $("claude-model-select").value : $("codex-model-select").value,
      }),
    });
    await loadMemories();
    const d = await api(`api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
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
    const res = await api("api/import", { method: "POST", body: fd });
    $("import-modal").classList.add("hidden");
    fileInput.value = "";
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
    const res = await api(`api/conversations/${state.currentConv.id}/handoff`, {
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
  closeModelMenu();
  $("claude-chip").classList.toggle("hidden", mode === "codex");
  $("codex-chip").classList.toggle("hidden", mode === "claude");
  if (refreshStats && state.currentConv) {
    api(`api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(mode)}`)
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
  $("btn-new-chat").onclick = () => {
    leaveSidebar();
    createNewConversation("");
  };
  if ($("btn-new-project")) $("btn-new-project").onclick = () => openProjectModal(null);
  $("search-input").oninput = () => loadConversations();

  $("conv-title-input").onchange = saveConvMeta;
  $("conv-folder-input").onchange = saveConvMeta;
  $("conv-tags-input").onchange = saveConvMeta;

  // Project modal wiring
  if ($("btn-close-project-modal")) $("btn-close-project-modal").onclick = () => $("project-modal").classList.add("hidden");
  if ($("btn-cancel-project")) $("btn-cancel-project").onclick = () => $("project-modal").classList.add("hidden");
  if ($("btn-save-project")) $("btn-save-project").onclick = saveProjectModal;
  if ($("project-edit-name")) {
    $("project-edit-name").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        saveProjectModal();
      }
    });
  }
  document.querySelectorAll("#project-color-swatches .color-swatch").forEach((sw) => {
    sw.onclick = () => {
      document.querySelectorAll("#project-color-swatches .color-swatch").forEach((x) => x.classList.remove("active"));
      sw.classList.add("active");
    };
  });
  if ($("btn-delete-project")) {
    $("btn-delete-project").onclick = async () => {
      const id = $("project-edit-id").value;
      if (!id) return;
      if (!confirm("确定删除该项目吗？\n项目内的对话不会被删除，将自动移回「未归类对话」。")) return;
      await api(`api/projects/${id}`, { method: "DELETE" });
      $("project-modal").classList.add("hidden");
      if (state.currentConv && state.currentConv.project_id === id) {
        state.currentConv.project_id = "";
      }
      await Promise.all([loadProjects(), loadConversations()]);
      toast("项目已删除，原有对话已移回未归类列表");
    };
  }

  bindSidebar();
  $("btn-open-right").onclick = () => {
    closeSettings();
    $("right-panel").classList.remove("collapsed");
  };
  $("btn-close-right").onclick = () => $("right-panel").classList.add("collapsed");

  $("context-meter").onclick = (e) => {
    e.stopPropagation();
    $("context-popover").classList.toggle("hidden");
  };
  document.addEventListener("click", () => {
    $("context-popover").classList.add("hidden");
    closeProjectAssignMenu();
  });

  $("ctx-handoff").onclick = doHandoff;
  $("btn-handoff").onclick = () => {
    closeSettings();
    doHandoff();
  };

  document.querySelectorAll("#export-buttons button").forEach((btn) => {
    btn.onclick = () => {
      if (!state.messages.length) return toast("当前对话还没有内容可导出");
      window.open(`api/conversations/${state.currentConv.id}/export?fmt=${btn.dataset.fmt}`, "_blank");
      closeSettings();
    };
  });

  applyLayout(localStorage.getItem("scholar-layout") || "auto");
  $("layout-buttons").onclick = (e) => {
    const layout = e.target.dataset.layoutName;
    if (!layout) return;
    localStorage.setItem("scholar-layout", layout);
    applyLayout(layout);
  };
  document.querySelectorAll("#theme-buttons button").forEach((btn) => {
    btn.onclick = () => {
      applyTheme(btn.dataset.themeName, true);
      fillDesignForm(designFromForm()); // default colors differ between themes
    };
  });

  // Mode buttons & dynamic model change -> immediately update context limit meter
  document.querySelectorAll(".mode-btn").forEach((b) => {
    b.onclick = () => setMode(b.dataset.mode, true);
  });
  const onModelOrEffortChange = async (changedProvider = null) => {
    if (changedProvider) {
      populateEffortSelect(changedProvider);
    }
    if (!state.currentConv) return;
    const res = await api(`api/conversations/${state.currentConv.id}`, {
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
    const { claude_model, codex_model } = res.conversation;
    state.settings.last_choice = { claude_model, codex_model };
    renderContextMeter(res.context_stats);
  };
  $("claude-model-select").onchange = () => onModelOrEffortChange("claude");
  $("codex-model-select").onchange = () => onModelOrEffortChange("codex");
  for (const provider of ["claude", "codex"]) {
    $(`${provider}-effort-select`).onchange = () => {
      renderModelChip(provider);
      onModelOrEffortChange(null);
    };
  }
  bindModelMenu();
  $("retention-days").onchange = saveRetention;
  $("btn-clean-old").onclick = cleanOldFiles;

  // Send & Stop
  $("btn-send").onclick = () => sendChat();
  $("btn-stop").onclick = stopGeneration;
  $("chat-input").addEventListener("input", autoResizeTextarea);
  $("chat-input").addEventListener("keydown", (e) => {
    // Phone keyboards have no Shift+Enter, so there Enter starts a new line
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !IS_PHONE) {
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

  const isFileDrag = (e) =>
    !state.dragConvId &&
    e.dataTransfer &&
    Array.from(e.dataTransfer.types || []).includes("Files");

  let dragDepth = 0;
  document.addEventListener("dragenter", (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    dragDepth++;
    $("drop-overlay").classList.remove("hidden");
  });
  document.addEventListener("dragleave", (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("drop-overlay").classList.add("hidden");
  });
  document.addEventListener("dragover", (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
  });
  document.addEventListener("drop", (e) => {
    if (!isFileDrag(e)) return;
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
    await api(`api/memories/${id}`, { method: "DELETE" });
    $("memory-modal").classList.add("hidden");
    await loadMemories();
    if (state.currentConv) {
      const d = await api(`api/conversations/${state.currentConv.id}?mode=${encodeURIComponent(state.mode)}`);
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
    await api(`api/skills/${encodeURIComponent(id)}`, { method: "DELETE" });
    $("skill-modal").classList.add("hidden");
    await loadSkills();
    toast("Skill 已删除");
  };

  bindSettings();

  // The CLIs sign in from a terminal, so show the command to run
  const triggerLogin = async (prov) => {
    try {
      const r = await api(`api/cli/${prov}/login`, { method: "POST" });
      prompt(`${r.message}\n\n可复制下面的命令，完成后刷新本页：`, r.message.replace(/^[^：]*：/, ""));
    } catch (e) {
      toast(e.message, "error");
    }
  };
  $("btn-login-claude").onclick = () => triggerLogin("claude");
  $("btn-login-codex").onclick = () => triggerLogin("codex");

  // Background job sync every 5s
  window.addEventListener("focus", () => {
    loadStatus();
    syncBackgroundJobs();
  });
  setInterval(() => {
    syncBackgroundJobs();
  }, 5000);

  // Click for reset times, with fresh numbers
  $("quota-box").onclick = () => {
    const open = $("quota-box").classList.toggle("open");
    $("quota-box").setAttribute("aria-expanded", String(open));
    if (open) loadQuotas(true);
  };

  // Storage usage
  $("storage-box").onclick = () => {
    closeSettings();
    openStorageModal();
  };
  $("status-alert").onclick = () => openSettings("status").catch((e) => toast(e.message, "error"));
  $("btn-trash").onclick = openTrash;
  $("btn-empty-trash").onclick = emptyTrash;
  $("btn-close-trash").onclick = () => $("trash-modal").classList.add("hidden");
  $("btn-close-storage").onclick = () => $("storage-modal").classList.add("hidden");
  $("btn-refresh-storage").onclick = () => showStorageView(state.storageView, true);
  document.querySelectorAll("#storage-tabs button").forEach((b) => (b.onclick = () => showStorageView(b.dataset.view)));
  setInterval(loadStorage, 120000);

  $("btn-logout").onclick = async () => {
    await api("api/logout", { method: "POST" });
    location.reload();
  };

  // Lightbox
  $("lightbox-modal").onclick = () => $("lightbox-modal").classList.add("hidden");
}

async function init() {
  bindEvents();
  if (IS_PHONE) $("chat-input").placeholder = "输入问题";
  await Promise.all([loadDesign(), loadStatus(), loadProjects(), loadSkills(), loadMemories()]);
  await syncBackgroundJobs();
  loadQuotas(false);
  loadStorage();
  await loadConversations();

  const back = JSON.parse(sessionStorage.getItem("scholar-back") || "null");
  sessionStorage.removeItem("scholar-back");
  if (!back) return createNewConversation();
  try {
    await openConversation(back.conv);
  } catch (_) {
    await createNewConversation(); // deleted meanwhile; what was typed is kept below
  }
  state.pendingAttachments = back.pending;
  renderPendingAttachments();
  $("chat-input").value = back.text;
  autoResizeTextarea();
  requestAnimationFrame(() => ($("messages-viewport").scrollTop = back.scroll));
}

init();
