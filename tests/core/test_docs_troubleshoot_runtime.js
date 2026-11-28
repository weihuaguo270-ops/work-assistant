/**
 * Offline Node tests for personal-KB runtime helpers.
 * Run via pytest wrapper (no network, no real models).
 */
"use strict";

const assert = require("assert");
const path = require("path");
const fs = require("fs");

const runtimePath = path.join(
  __dirname,
  "..",
  "..",
  "src",
  "react_agent",
  "server",
  "static",
  "docs_troubleshoot_runtime.js"
);
const uiPath = path.join(
  __dirname,
  "..",
  "..",
  "src",
  "react_agent",
  "server",
  "static",
  "docs_troubleshoot_ui.html"
);

const PKR = require(runtimePath);

const DEEPSEEK_THINKING = [
  {
    id: "disabled",
    label: "关",
    request: { thinking: { type: "disabled" }, reasoning_effort: "none" },
  },
  {
    id: "low",
    label: "低",
    request: { thinking: { type: "enabled" }, reasoning_effort: "low" },
  },
  {
    id: "high",
    label: "高",
    request: { thinking: { type: "enabled" }, reasoning_effort: "high" },
  },
  {
    id: "max",
    label: "最大",
    request: { thinking: { type: "enabled" }, reasoning_effort: "max" },
  },
];

function deepseekInfoPayload() {
  return {
    llm_available: true,
    provider: "deepseek",
    model: "deepseek-flash",
    display_name: "DeepSeek-V4.1-Flash",
    thinking_requested: "disabled",
    thinking_control: "levels",
    thinking_modes: ["disabled", "low", "high", "max"],
    thinking_options: DEEPSEEK_THINKING,
    available_models: [
      {
        provider: "deepseek",
        model: "deepseek-flash",
        display_name: "DeepSeek-V4.1-Flash",
        thinking_control: "levels",
        thinking_modes: ["disabled", "low", "high", "max"],
        thinking_options: DEEPSEEK_THINKING,
      },
      {
        provider: "deepseek",
        model: "deepseek-v4-pro",
        display_name: "DeepSeek-V4-Pro",
        thinking_control: "levels",
        thinking_modes: ["disabled", "low", "high", "max"],
        thinking_options: DEEPSEEK_THINKING,
      },
      {
        provider: "ollama",
        model: "qwen2.5:7b",
        display_name: "qwen2.5:7b",
        thinking_control: "none",
        thinking_modes: [],
        thinking_options: [],
      },
    ],
  };
}

function testApplyInfoDoesNotRecurse() {
  const state = {
    runtime: {
      llm_available: true,
      provider: null,
      model: null,
      available_models: [],
      // Last-turn accepted field intentionally empty — no chat yet.
      thinking: null,
    },
    prefs: { provider: null, model: null, thinking: null, initialized: false },
  };
  const result = PKR.applyInfoPayload(state, deepseekInfoPayload());
  assert.strictEqual(result.summaryLabel, "DeepSeek-V4.1-Flash");
  assert.deepStrictEqual(result.menuModelLabels, [
    "DeepSeek-V4.1-Flash",
    "DeepSeek-V4-Pro",
    "qwen2.5:7b",
  ]);
  assert.strictEqual(result.thinkingUnsupported, false);
  assert.deepStrictEqual(result.thinkingLabels, ["关", "低", "高", "最大"]);
  assert.strictEqual(result.runtime.thinking_requested, "disabled");
  // Summary tip follows session preference (关), not empty live「本轮」field.
  assert.strictEqual(result.summaryThinkingLabel, "关");
  assert.strictEqual(result.runtime.thinking, null);
  assert.ok(!result.menuModelLabels.includes("deepseek-v4-flash"));
}

function testSummaryThinkingPrefersSessionOverLiveTurn() {
  const models = PKR.normalizeAvailableModels(
    deepseekInfoPayload().available_models
  );
  const options = PKR.thinkingOptionsFor(models, "deepseek", "deepseek-flash");
  const mode = PKR.summaryThinkingMode(
    { thinking: "low" },
    { thinking: null, thinking_requested: "disabled" },
    options
  );
  assert.strictEqual(mode, "low");
  assert.strictEqual(PKR.thinkingOptionLabel(mode, options), "低");
  // No prefs → fall back to thinking_requested, still not live thinking.
  const fallback = PKR.summaryThinkingMode(
    { thinking: null },
    { thinking: null, thinking_requested: "disabled" },
    options
  );
  assert.strictEqual(fallback, "disabled");
}

function testNoCycleBetweenHelpers() {
  const models = PKR.normalizeAvailableModels(
    deepseekInfoPayload().available_models
  );
  const selected = PKR.resolveSessionModel(
    models,
    { provider: "deepseek", model: "deepseek-flash" },
    {}
  );
  const options = PKR.thinkingOptionsFor(
    models,
    selected.provider,
    selected.model
  );
  assert.strictEqual(PKR.isThinkingModeId("disabled", options), true);
  assert.strictEqual(PKR.isThinkingModeId("medium", options), false);
  // qwen declares no tiers
  const qwenOpts = PKR.thinkingOptionsFor(models, "ollama", "qwen2.5:7b");
  assert.strictEqual(qwenOpts.length, 0);
  assert.strictEqual(PKR.isThinkingModeId("disabled", qwenOpts), false);
}

function extractFunctionBody(source, name) {
  const match = source.match(
    new RegExp(`function\\s+${name}\\s*\\([^)]*\\)\\s*\\{`)
  );
  assert.ok(match, `${name} missing`);
  let depth = 1;
  let i = match.index + match[0].length;
  while (i < source.length && depth) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") depth -= 1;
    i += 1;
  }
  return source.slice(match.index + match[0].length, i - 1);
}

function testSummaryToggleWiresRefresh() {
  const ui = fs.readFileSync(uiPath, "utf8");
  assert.ok(ui.includes('id="chat-runtime-btn"'));
  assert.ok(ui.includes("toggleRuntimeMenu()"));
  const body = extractFunctionBody(ui, "toggleRuntimeMenu");
  assert.ok(
    body.includes("refreshRuntimeCatalog") || body.includes("checkLlmAvailability"),
    "toggleRuntimeMenu must refresh catalog when opening"
  );
  assert.ok(ui.includes("点击重试"));
  assert.ok(ui.includes("runtimeFetchFailed"));
  assert.ok(!ui.includes("runtimeInfo.llm_available = false"));
  assert.ok(!ui.includes("runtimeInfo.available_models = []"));
}

function testSummarySessionTipAndLoadingOrder() {
  const ui = fs.readFileSync(uiPath, "utf8");
  // Summary tip uses session preference helper, not only live turn field.
  assert.ok(ui.includes("sessionThinkingShort"));
  assert.ok(ui.includes("summaryThinkingMode"));
  // Capsule must not keep the old 100px clamp that truncates DeepSeek-V4.1-Flash.
  assert.ok(!/chat-runtime-summary-btn\s*\{[^}]*max-width:\s*100px/s.test(ui));
  assert.ok(/max-width:\s*min\(\s*320px/.test(ui));
  // In-flight marker is assigned before the first redraw inside checkLlmAvailability.
  const checkBody = extractFunctionBody(ui, "checkLlmAvailability");
  const inflightAssign = checkBody.indexOf("runtimeInfoInflight = work");
  const firstRedraw = checkBody.indexOf("renderRuntimeSummary()");
  assert.ok(inflightAssign >= 0, "missing inflight assign");
  assert.ok(firstRedraw >= 0, "missing first redraw");
  assert.ok(
    inflightAssign < firstRedraw,
    "inflight must be set before first renderRuntimeSummary"
  );
}

function extractInlineScriptBodies(html) {
  const bodies = [];
  const re = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
  let match;
  while ((match = re.exec(html)) !== null) {
    const attrs = match[1] || "";
    if (/\bsrc\s*=/i.test(attrs)) continue;
    const body = String(match[2] || "").trim();
    if (body) bodies.push(body);
  }
  return bodies;
}

function servedUiHtml() {
  // Mirror static_files.docs_troubleshoot_ui_html injection — what the browser gets.
  const marker = "<!-- RUNTIME_HELPERS -->";
  let html = fs.readFileSync(uiPath, "utf8");
  const runtime = fs.readFileSync(runtimePath, "utf8");
  assert.ok(html.includes(marker), "RUNTIME_HELPERS marker missing");
  const snippet = `<script>\n${runtime}\n</script>\n${marker}`;
  return html.replace(marker, snippet);
}

function testServedUiPageScriptsParse() {
  const vm = require("vm");
  const html = servedUiHtml();
  assert.ok(
    !/let\s+sessionList\s*=\s*\[\];\s*let\s+sessionList\s*=\s*\[\];/.test(html),
    "duplicate let sessionList must not ship"
  );
  const bodies = extractInlineScriptBodies(html);
  assert.ok(bodies.length >= 2, "expected injected runtime + page script");
  for (let i = 0; i < bodies.length; i += 1) {
    try {
      // Syntax-only parse (does not execute). Catches redeclarations etc.
      new vm.Script(bodies[i], {
        filename: `docs_troubleshoot_ui.inline_${i}.js`,
      });
    } catch (err) {
      assert.fail(`served page script[${i}] syntax error: ${err.message}`);
    }
  }
}

function testMarkdownDoesNotNestSectionsInsideBulletLists() {
  const vm = require("vm");
  const ui = servedUiHtml();
  const sandbox = {};
  vm.runInNewContext(
    "function esc(s) {" + extractFunctionBody(ui, "esc") + "}\n" +
    "function renderMarkdown(text) {" + extractFunctionBody(ui, "renderMarkdown") + "}",
    sandbox
  );
  const html = sandbox.renderMarkdown([
    "## First section",
    "",
    "- First item",
    "- Second item",
    "",
    "## Second section",
    "",
    "| A | B |",
    "| --- | --- |",
    "| 1 | 2 |",
    "",
    "## Third section",
    "",
    "- Third item",
    "",
    "\x60\x60\x60",
    "- Literal code",
    "\x60\x60\x60",
  ].join("\n"));
  assert.match(html, /<ul><li>First item<\/li>\s*<li>Second item<\/li><\/ul>\s*<h2>Second section<\/h2>/);
  assert.match(html, /<\/table>\s*<h2>Third section<\/h2>\s*<ul><li>Third item<\/li><\/ul>/);
  assert.match(html, /<pre><code>- Literal code\n<\/code><\/pre>/);
}

function makeListenerEl(id) {
  const listeners = [];
  return {
    id,
    listeners,
    style: {},
    classList: {
      contains() {
        return false;
      },
      add() {},
      remove() {},
      toggle() {},
    },
    closest() {
      return null;
    },
    contains() {
      return false;
    },
    focus() {},
    addEventListener(type, handler, options) {
      listeners.push({ type, handler, options });
    },
  };
}

function testIdentityAndChatInputListenersBind() {
  const vm = require("vm");
  const html = servedUiHtml();
  const bodies = extractInlineScriptBodies(html);
  // Page script is the largest inline body (runtime helpers are smaller).
  const pageBody = bodies.reduce((a, b) => (a.length >= b.length ? a : b), "");
  assert.ok(
    pageBody.includes("// ===== Event Handlers ====="),
    "event handlers section missing"
  );
  // Full page must still parse (guards against truncated keypress fragments).
  new vm.Script(pageBody, { filename: "docs_troubleshoot_ui.page.js" });

  const marker = "// ===== Event Handlers =====";
  const start = pageBody.indexOf(marker);
  assert.ok(start >= 0);
  const handlerSection = pageBody.slice(start);
  // Enter-to-send must be a complete chat-input binding, not an orphan fragment.
  const chatKeypressMatches = handlerSection.match(
    /getElementById\('chat-input'\)\.addEventListener\('keypress'/g
  );
  assert.strictEqual(
    chatKeypressMatches && chatKeypressMatches.length,
    1,
    "chat-input keypress must bind exactly once"
  );

  const els = {
    "identity-confirm": makeListenerEl("identity-confirm"),
    "actor-input": makeListenerEl("actor-input"),
    "btn-change-actor": makeListenerEl("btn-change-actor"),
    "btn-export-doc": makeListenerEl("btn-export-doc"),
    "btn-cloud-logout": makeListenerEl("btn-cloud-logout"),
    "btn-reload-docs": makeListenerEl("btn-reload-docs"),
    "docs-search": makeListenerEl("docs-search"),
    "btn-add-doc": makeListenerEl("btn-add-doc"),
    "file-input-hidden": makeListenerEl("file-input-hidden"),
    "btn-close-detail": makeListenerEl("btn-close-detail"),
    "btn-edit-doc": makeListenerEl("btn-edit-doc"),
    "btn-send-chat": makeListenerEl("btn-send-chat"),
    "btn-retry-chat": makeListenerEl("btn-retry-chat"),
    "btn-dismiss-chat-retry": makeListenerEl("btn-dismiss-chat-retry"),
    "btn-new-chat": makeListenerEl("btn-new-chat"),
    "btn-chat-history": makeListenerEl("btn-chat-history"),
    "chat-runtime-btn": makeListenerEl("chat-runtime-btn"),
    "chat-runtime-menu": makeListenerEl("chat-runtime-menu"),
    "chat-history-menu": makeListenerEl("chat-history-menu"),
    "ctx-meter-btn": makeListenerEl("ctx-meter-btn"),
    "ctx-meter-menu": makeListenerEl("ctx-meter-menu"),
    "chat-input": makeListenerEl("chat-input"),
    "chat-runtime-text": makeListenerEl("chat-runtime-text"),
  };
  const documentListeners = [];
  const windowListeners = [];
  const noop = () => {};
  const sandbox = {
    console,
    setTimeout,
    confirmIdentity: noop,
    changeActor: noop,
    loadDocuments: noop,
    scheduleDocsSearch: noop,
    openFileDialog: noop,
    handleFileSelect: noop,
    closeDetail: noop,
    editDocument: noop,
    exportCurrentDocument: noop,
    sendChat: noop,
    createNewChatSession: noop,
    toggleChatHistoryMenu: noop,
    closeChatHistoryMenu: noop,
    toggleRuntimeMenu: noop,
    closeRuntimeMenu: noop,
    closeCtxMeterMenu: noop,
    toggleCtxMeterMenu: noop,
    ensureCtxMeterTooltip: () => makeListenerEl("ctx-meter-tooltip"),
    positionCtxMeterTooltip: noop,
    renderRuntimeSummary: noop,
    loadColumnWidths: noop,
    initResizers: noop,
    document: {
      getElementById(id) {
        return els[id] || null;
      },
      querySelector() {
        return makeListenerEl("qs");
      },
      querySelectorAll() {
        return [];
      },
      addEventListener(type, handler, options) {
        documentListeners.push({ type, handler, options });
      },
      activeElement: null,
      body: { appendChild() {} },
    },
    window: {
      addEventListener(type, handler, options) {
        windowListeners.push({ type, handler, options });
      },
      innerWidth: 1280,
    },
  };
  vm.runInNewContext(handlerSection, sandbox, {
    filename: "docs_troubleshoot_ui.event_handlers.js",
  });

  const identityClicks = els["identity-confirm"].listeners.filter(
    (l) => l.type === "click"
  );
  const actorKeys = els["actor-input"].listeners.filter(
    (l) => l.type === "keypress"
  );
  const chatKeys = els["chat-input"].listeners.filter(
    (l) => l.type === "keypress"
  );
  assert.strictEqual(identityClicks.length, 1, "identity-confirm click missing");
  assert.strictEqual(actorKeys.length, 1, "actor-input keypress missing");
  assert.strictEqual(chatKeys.length, 1, "chat-input keypress missing");
  assert.strictEqual(
    typeof identityClicks[0].handler,
    "function"
  );
  assert.strictEqual(typeof actorKeys[0].handler, "function");
  assert.strictEqual(typeof chatKeys[0].handler, "function");
}

function testContextOccupancyHelpersExecute() {
  assert.strictEqual(
    PKR.formatContextOccupancy({
      context_input_estimated: null,
      effective_input_budget: 46000,
    }),
    null,
    "missing numerator must not show 0%"
  );
  assert.strictEqual(
    PKR.formatContextOccupancy({
      context_input_estimated: 100,
      effective_input_budget: null,
      workspace_input_budget: null,
    }),
    null,
    "missing denominator must not show 0%"
  );
  const occ = PKR.formatContextOccupancy({
    context_input_estimated: 14720,
    effective_input_budget: 46000,
    effective_input_budget_source: "workspace_budget",
    context_input_approximate: true,
  });
  assert.ok(occ);
  assert.strictEqual(occ.percent, 32);
  assert.strictEqual(occ.display, "约 32%");
  assert.strictEqual(occ.budgetSourceLabel, "工作区输入预算");
  assert.strictEqual(occ.label, "上次发送前估算");

  const details = PKR.formatContextDetails({
    context_input_estimated: 14720,
    effective_input_budget: 46000,
    effective_input_budget_source: "workspace_budget",
    usage_last_main: {
      prompt_tokens: 900,
      at: "2026-01-01T00:00:00Z",
      step: 2,
    },
    usage_turn: { total_tokens: 1500 },
    context_compression: {
      occurred: true,
      strategy: "truncate",
      estimated_before: 20000,
      estimated_after: 14720,
      messages_removed: 3,
    },
  });
  assert.ok(details.occupancy);
  assert.ok(details.lines.some((l) => l.key === "last_prompt"));
  assert.ok(details.lines.some((l) => /已truncate/.test(l.value)));
  assert.ok(details.lines.some((l) => l.key === "turn"));

  const cleared = PKR.clearContextRuntimeFields({
    context_input_estimated: 1,
    usage_turn: { total_tokens: 9 },
  });
  assert.strictEqual(cleared.context_input_estimated, null);
  assert.strictEqual(cleared.usage_turn, null);

  const ui = fs.readFileSync(uiPath, "utf8");
  assert.ok(ui.includes('id="ctx-meter-btn"'));
  assert.ok(ui.includes("renderCtxMeter"));
  assert.ok(ui.includes("toggleCtxMeterMenu"));
  assert.ok(ui.includes("上次发送前估算"));
  // Capsule still one border layer — no extra toolbar / plus button.
  assert.ok(!ui.includes('id="composer-plus"'));
  const meterBody = extractFunctionBody(ui, "renderCtxMeter");
  assert.ok(meterBody.includes("formatContextOccupancy"));
  const clearBody = extractFunctionBody(ui, "clearContextOccupancyState");
  assert.ok(clearBody.includes("clearContextRuntimeFields"));
}

function testQuoteHelpersExecute() {
  assert.strictEqual(PKR.MAX_QUOTE_TEXT_CHARS, 8000);
  assert.strictEqual(
    PKR.normalizeQuoteDraft({
      source_type: "document",
      document_id: "doc_1",
      text: "hello",
      source_title: "T",
    }).document_id,
    "doc_1"
  );
  assert.strictEqual(
    PKR.normalizeQuoteDraft({
      source_type: "chat_message",
      session_id: "sess_1",
      text: "x",
    }),
    null,
    "chat quote requires message_id"
  );
  assert.ok(PKR.quotePreview("abcdefghij", 5).endsWith("…"));

  // Minimal DOM-ish Selection target: detail article only.
  function el(tag, className, parent) {
    const node = {
      nodeType: 1,
      classList: {
        _set: new Set(String(className || "").split(/\s+/).filter(Boolean)),
        contains(name) {
          return this._set.has(name);
        },
      },
      parentElement: parent || null,
      closest(sel) {
        if (sel === ".article-content" && this.classList.contains("article-content")) {
          return this;
        }
        if (sel === ".chat-bubble" && this.classList.contains("chat-bubble")) {
          return this;
        }
        return this.parentElement ? this.parentElement.closest(sel) : null;
      },
      contains(other) {
        let cur = other;
        while (cur) {
          if (cur === this) return true;
          cur = cur.parentElement;
        }
        return false;
      },
      querySelector() {
        return null;
      },
      getAttribute() {
        return "";
      },
    };
    return node;
  }
  const detail = el("div", "");
  const article = el("div", "article-content", detail);
  detail.contains = function (other) {
    return other === article || other === detail;
  };
  article.contains = function (other) {
    return other === article;
  };
  const range = {
    startContainer: article,
    endContainer: article,
    getBoundingClientRect() {
      return { left: 10, top: 10, bottom: 20, width: 40, height: 10 };
    },
  };
  const selection = {
    isCollapsed: false,
    rangeCount: 1,
    toString() {
      return "选中片段";
    },
    getRangeAt() {
      return range;
    },
  };
  const hit = PKR.resolveQuoteSelectionTarget(selection, {
    detailRoot: detail,
    chatRoot: el("div", ""),
    inputEl: el("textarea", ""),
  });
  assert.ok(hit);
  assert.strictEqual(hit.kind, "document");
  assert.strictEqual(hit.text, "选中片段");

  const ui = fs.readFileSync(uiPath, "utf8");
  assert.ok(ui.includes('id="chat-quote-card"'));
  assert.ok(ui.includes("引用到对话"));
  assert.ok(ui.includes("applyQuoteFromSnapshot"));
  assert.ok(ui.includes("clearQuoteDraft"));
  // Full page still parses after quote UI wiring.
  const vm = require("vm");
  const html = servedUiHtml();
  for (const body of extractInlineScriptBodies(html)) {
    new vm.Script(body, { filename: "quote_ui_parse.js" });
  }
}

function testDocsSearchAndTagHelpersExecute() {
  assert.deepStrictEqual(PKR.normalizeTags(" 部署 , 迁移,部署 "), [
    "部署",
    "迁移",
  ]);
  assert.deepStrictEqual(PKR.normalizeTags(["", "  ", "A", "a"]), ["A"]);
  assert.strictEqual(
    PKR.documentsQueryUrl("/v1/docs/personal/documents", {
      q: "安装",
      tag: "运维",
    }),
    "/v1/docs/personal/documents?q=%E5%AE%89%E8%A3%85&tag=%E8%BF%90%E7%BB%B4"
  );
  assert.strictEqual(
    PKR.documentsQueryUrl("/v1/docs/personal/documents", { q: "", tag: "" }),
    "/v1/docs/personal/documents"
  );
  assert.deepStrictEqual(
    PKR.docsListEmptyState({ libraryCount: 0, resultCount: 0, q: "", tag: "" }),
    {
      kind: "empty_library",
      message: "还没有文档，可以加入本地文件，或在右侧对话中生成。",
    }
  );
  assert.deepStrictEqual(
    PKR.docsListEmptyState({
      libraryCount: 3,
      resultCount: 0,
      q: "无匹配",
      tag: "",
    }),
    { kind: "no_matches", message: "未找到匹配文档" }
  );
  assert.deepStrictEqual(
    PKR.docsListEmptyState({ error: "timeout" }),
    { kind: "error", message: "加载失败：timeout" }
  );
  assert.strictEqual(PKR.shouldApplyDocsFetch(3, 3), true);
  assert.strictEqual(PKR.shouldApplyDocsFetch(2, 3), false);

  const ui = fs.readFileSync(uiPath, "utf8");
  assert.ok(ui.includes('id="docs-search"'));
  assert.ok(ui.includes("scheduleDocsSearch"));
  assert.ok(ui.includes("setDocsTagFilter"));
  assert.ok(ui.includes("clearDocsFilters"));
  assert.ok(ui.includes("edit-tags-list"));
}

function testStreamErrorNormalization() {
  assert.deepStrictEqual(
    PKR.normalizeStreamError({
      status: 409,
      error: {
        code: "version_conflict",
        message: "文档已更新",
        current_revision: 3,
      },
    }),
    {
      status: 409,
      code: "version_conflict",
      currentRevision: 3,
      message: "文档已更新",
    }
  );
  assert.deepStrictEqual(
    PKR.normalizeStreamError({
      error: { status: 409, code: "version_conflict", current_revision: 4 },
    }),
    {
      status: 409,
      code: "version_conflict",
      currentRevision: 4,
      message: "",
    }
  );

  const ui = fs.readFileSync(uiPath, "utf8");
  const restoreBody = extractFunctionBody(ui, "restoreHistoryRevision");
  assert.ok(
    restoreBody.indexOf("const baseRevisionLocked") < restoreBody.indexOf("if (!confirm("),
    "restore base must be captured before the confirmation prompt"
  );
  assert.ok(
    restoreBody.includes("showVersionHistory({ selectedRevision: revision, previewMode: true })"),
    "restore conflict should reopen the selected revision preview"
  );
}

function testStreamShowsToolProgressBetweenAnswerDeltas() {
  const vm = require("vm");
  const html = servedUiHtml();
  const start = html.indexOf("function beginAssistantStreamBubble(");
  const end = html.indexOf("function parseSseBlock(", start);
  function makeElement() {
    return {
      children: [],
      dataset: {},
      classList: { remove() {} },
      querySelector() { return null; },
      append(...nodes) { nodes.forEach(node => this.appendChild(node)); },
      appendChild(node) { this.children.push(node); node.parentNode = this; },
      setAttribute() {},
      remove() { this.parentNode.children = this.parentNode.children.filter(node => node !== this); },
    };
  }
  const thread = makeElement();
  const { begin, applyEvent, finish } = vm.runInNewContext(
    html.slice(start, end) + "\n({ begin: beginAssistantStreamBubble, applyEvent: applyAssistantStreamEvent, finish: finishAssistantStreamBubble });",
    {
      renderMarkdown: (text) => text,
      document: { createElement: makeElement, getElementById: () => thread },
      currentDocument: null,
      documents: [{ id: "doc-42", title: "部署手册" }],
      chatHistory: [],
      attachAssistantCopyActions() {},
    }
  );
  const stream = begin();
  assert.equal(stream.activity.hidden, true);

  applyEvent(stream, "tool_call", {
    tool: "personal_search_documents",
    step: 1,
    arguments: JSON.stringify({ query: "部署回滚", internal: "hidden argument" }),
  });
  assert.equal(stream.activity.hidden, false);
  assert.equal(stream.activityList.children[0].textContent, "检索个人知识库 · 部署回滚 · 进行中…");
  applyEvent(stream, "tool_result", {
    tool: "personal_search_documents", step: 1, ok: true, observation: "internal payload",
  });
  applyEvent(stream, "step", { step: 2, status: "started" });
  applyEvent(stream, "runtime", {});
  assert.equal(stream.activityList.children[0].textContent, "检索个人知识库 · 部署回滚 · 已返回");
  assert.equal(stream.raw, "");

  applyEvent(stream, "answer_delta", { delta: "依据手册" });
  applyEvent(stream, "tool_call", {
    tool: "personal_get_document", step: 2, arguments: { document_id: "doc-42" },
  });
  assert.equal(stream.activityList.children[1].textContent, "读取文档 · 部署手册 · 进行中…");
  assert.equal(stream.body.innerHTML, "依据手册");
  applyEvent(stream, "tool_result", { tool: "personal_get_document", step: 2, ok: false });
  assert.equal(stream.activityList.children[1].textContent, "读取文档 · 部署手册 · 返回错误");
  applyEvent(stream, "answer_delta", { delta: "制定回滚计划。" });
  assert.equal(stream.body.innerHTML, "依据手册制定回滚计划。");
  finish(stream, "回滚计划。");
  assert.equal(stream.body.innerHTML, "回滚计划。");
  assert.ok(stream.bubble.children.includes(stream.activity));
  assert.equal(stream.activityList.children.length, 2);

  const other = begin();
  applyEvent(other, "tool_call", {
    tool: "personal_search_documents", arguments: { query: "客户交接" },
  });
  assert.equal(other.activityList.children[0].textContent, "检索个人知识库 · 客户交接 · 进行中…");
  applyEvent(other, "step", { status: "started" });
  assert.equal(other.activityList.children[0].textContent, "检索个人知识库 · 客户交接 · 未收到结果");
  applyEvent(other, "tool_call", {
    tool: "personal_search_documents",
    arguments: '{"query":',
  });
  assert.equal(other.activityList.children[1].textContent, "检索个人知识库 · 进行中…");
}

testApplyInfoDoesNotRecurse();
testSummaryThinkingPrefersSessionOverLiveTurn();
testNoCycleBetweenHelpers();
testSummaryToggleWiresRefresh();
testSummarySessionTipAndLoadingOrder();
testServedUiPageScriptsParse();
testMarkdownDoesNotNestSectionsInsideBulletLists();
testIdentityAndChatInputListenersBind();
testContextOccupancyHelpersExecute();
testQuoteHelpersExecute();
testDocsSearchAndTagHelpersExecute();
testStreamErrorNormalization();
testStreamShowsToolProgressBetweenAnswerDeltas();


// Organization changes presentation only: OR tags, descending updates, inclusive local dates.
{
  const library = require('../../src/react_agent/server/static/library_view.js');
  const documents = [
    {id:'a', updated_at:'2026-11-01T12:00:00', tags:['Data'], owner_id:'alice'},
    {id:'b', updated_at:'2026-11-03T12:00:00', tags:['Design'], owner_id:'bob'},
    {id:'c', updated_at:'2026-11-02T12:00:00', tags:['Data','Design'], owner_id:'alice'},
  ];
  assert.deepStrictEqual(library.organize(documents, {}).documents.map(d=>d.id), ['b','c','a']);
  const grouped = library.organize(documents, {groupBy:'tags', tags:['data','design'], groupName:'本周关注'});
  assert.strictEqual(grouped.groups.length, 1);
  assert.strictEqual(grouped.groups[0].label, '本周关注');
  assert.strictEqual(grouped.documents.length, 3);
  assert.deepStrictEqual(library.organize(documents, {since:'2026-11-02',until:'2026-11-02',memberId:'alice'}).documents.map(d=>d.id), ['c']);
  assert.strictEqual(library.organize(documents,{tags:['missing']}).documents.length,0);
  assert.strictEqual(documents.length,3);
  const params = library.requestFilters({tags:['Data','Design'],since:'2026-11-02',until:'2026-11-02'});
  assert.deepStrictEqual(params.getAll('tags'), ['Data','Design']);
  assert.ok(Date.parse(params.get('until')) > Date.parse(params.get('since')));
}

console.log('ok');
