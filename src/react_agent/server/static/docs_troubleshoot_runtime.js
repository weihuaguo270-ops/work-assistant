/**
 * Pure personal-KB runtime helpers (no DOM).
 *
 * Kept free of call cycles:
 *   resolveSessionModel  → provider/model only
 *   thinkingOptionsFor   → options for a concrete provider/model
 *   isThinkingModeId     → validates an id against an options list
 *
 * Loaded into the UI page and required by offline Node tests.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  root.PersonalKbRuntime = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  function normalizeThinkingOption(opt) {
    if (!opt || opt.id == null) return null;
    const id = String(opt.id);
    if (!id) return null;
    const label =
      opt.label != null && String(opt.label).trim() ? String(opt.label) : id;
    const request =
      opt.request && typeof opt.request === "object" ? opt.request : {};
    return { id, label, request };
  }

  function normalizeAvailableModels(raw) {
    const list = Array.isArray(raw) ? raw : [];
    return list
      .map((item) => {
        if (!item) return null;
        const control =
          item.thinking_control === "toggle" || item.thinking_control === "levels"
            ? item.thinking_control
            : "none";
        const modes = Array.isArray(item.thinking_modes)
          ? item.thinking_modes.map((m) => String(m)).filter(Boolean)
          : [];
        const options = Array.isArray(item.thinking_options)
          ? item.thinking_options.map(normalizeThinkingOption).filter(Boolean)
          : [];
        const modelId = item.model != null ? String(item.model) : "";
        const display =
          item.display_name != null && String(item.display_name).trim()
            ? String(item.display_name)
            : modelId;
        const provider = item.provider != null ? String(item.provider) : "";
        if (!provider || !modelId) return null;
        return {
          provider,
          model: modelId,
          display_name: display,
          thinking_control: control,
          thinking_modes: modes.length ? modes : options.map((o) => o.id),
          thinking_options: options,
        };
      })
      .filter(Boolean);
  }

  function findModelEntry(models, provider, model) {
    const list = Array.isArray(models) ? models : [];
    return (
      list.find(
        (item) =>
          item &&
          item.provider === provider &&
          (!model || item.model === model)
      ) || null
    );
  }

  /** Resolve provider/model only — never touches thinking validation. */
  function resolveSessionModel(models, prefs, runtime) {
    const list = Array.isArray(models) ? models : [];
    const prefsObj = prefs || {};
    const runtimeObj = runtime || {};
    let provider = prefsObj.provider || runtimeObj.provider || null;
    let model = prefsObj.model || runtimeObj.model || null;
    if (list.length) {
      let match =
        findModelEntry(list, provider, model) ||
        (provider ? findModelEntry(list, provider, null) : null);
      if (!match) match = list[0];
      if (match) {
        provider = match.provider;
        model = match.model;
      }
    }
    return { provider, model };
  }

  /** Thinking options for one concrete catalog entry — no session recursion. */
  function thinkingOptionsFor(models, provider, model) {
    const match = findModelEntry(models, provider, model);
    if (match && Array.isArray(match.thinking_options)) {
      return match.thinking_options;
    }
    return [];
  }

  function thinkingControlFor(models, provider, model, fallback) {
    const match = findModelEntry(models, provider, model);
    if (match && match.thinking_control) return match.thinking_control;
    return fallback || "none";
  }

  /**
   * Validate a mode id against an explicit options list from a model catalog.
   * Empty options ⇒ model declares no tiers ⇒ id is not valid (do not invent).
   */
  function isThinkingModeId(value, options) {
    if (value == null) return false;
    const id = String(value).trim();
    if (!id) return false;
    const opts = Array.isArray(options) ? options : [];
    if (!opts.length) return false;
    return opts.some((o) => o && o.id === id);
  }

  function modelDisplayName(entry, fallbackDisplay, fallbackModel) {
    if (entry && entry.display_name) return String(entry.display_name);
    if (fallbackDisplay) return String(fallbackDisplay);
    if (entry && entry.model) return String(entry.model);
    if (fallbackModel) return String(fallbackModel);
    return "";
  }

  function thinkingOptionLabel(modeId, options) {
    const opts = Array.isArray(options) ? options : [];
    const hit = opts.find((o) => o && o.id === modeId);
    if (hit && hit.label) return hit.label;
    if (modeId == null || modeId === "") return null;
    return String(modeId);
  }

  /**
   * Upcoming session thinking preference for the summary tip.
   * Prefers prefs, then thinking_requested — never the last-turn ``thinking``
   * field (empty before any chat reply).
   */
  function summaryThinkingMode(prefs, runtime, options) {
    const opts = Array.isArray(options) ? options : [];
    const ids = opts.map((o) => o && o.id).filter(Boolean);
    const prefsObj = prefs || {};
    const runtimeObj = runtime || {};
    if (prefsObj.thinking && ids.includes(prefsObj.thinking)) {
      return prefsObj.thinking;
    }
    if (
      runtimeObj.thinking_requested &&
      ids.includes(runtimeObj.thinking_requested)
    ) {
      return runtimeObj.thinking_requested;
    }
    return null;
  }

  /**
   * Apply a /v1/info-shaped payload onto a mutable runtime + prefs state.
   * Returns { runtime, prefs, summaryLabel, menuModelLabels, thinkingLabels }.
   */
  function applyInfoPayload(state, source) {
    const runtime = Object.assign({}, (state && state.runtime) || {});
    const prefs = Object.assign({}, (state && state.prefs) || {});
    if (!source || typeof source !== "object") {
      return summarizeState({ runtime, prefs });
    }

    if ("llm_available" in source) {
      runtime.llm_available = source.llm_available !== false;
    }
    if ("provider" in source) runtime.provider = source.provider || null;
    if ("model" in source) runtime.model = source.model || null;
    if ("display_name" in source) {
      runtime.display_name =
        source.display_name != null && String(source.display_name).trim()
          ? String(source.display_name)
          : null;
    }
    if ("thinking_observed" in source) {
      if (source.thinking_observed === true) runtime.thinking_observed = true;
      else if (source.thinking_observed === false) runtime.thinking_observed = false;
      else runtime.thinking_observed = null;
    }
    if ("thinking_control" in source) {
      const ctrl = source.thinking_control;
      runtime.thinking_control =
        ctrl === "toggle" || ctrl === "levels" ? ctrl : "none";
    }
    if ("thinking_modes" in source) {
      runtime.thinking_modes = Array.isArray(source.thinking_modes)
        ? source.thinking_modes.map((m) => String(m)).filter(Boolean)
        : [];
    }
    if ("thinking_options" in source) {
      runtime.thinking_options = Array.isArray(source.thinking_options)
        ? source.thinking_options.map(normalizeThinkingOption).filter(Boolean)
        : [];
    }
    if ("available_models" in source) {
      runtime.available_models = normalizeAvailableModels(source.available_models);
    }
    if (!Array.isArray(runtime.available_models)) runtime.available_models = [];

    // Resolve model first, then validate thinking ids against THAT model's catalog.
    const resolved = resolveSessionModel(runtime.available_models, prefs, runtime);
    const options = thinkingOptionsFor(
      runtime.available_models,
      resolved.provider,
      resolved.model
    );

    if ("thinking" in source) {
      runtime.thinking = isThinkingModeId(source.thinking, options)
        ? String(source.thinking)
        : null;
    }
    if ("thinking_requested" in source) {
      runtime.thinking_requested = isThinkingModeId(
        source.thinking_requested,
        options
      )
        ? String(source.thinking_requested)
        : null;
    }

    if (!prefs.initialized) {
      if (!runtime.llm_available) {
        prefs.provider = null;
        prefs.model = null;
        prefs.thinking = null;
      } else {
        prefs.provider = resolved.provider || runtime.provider;
        prefs.model = resolved.model || runtime.model;
        prefs.thinking = isThinkingModeId(runtime.thinking_requested, options)
          ? runtime.thinking_requested
          : null;
        prefs.initialized = true;
      }
    }

    return summarizeState({ runtime, prefs });
  }

  function summarizeState(state) {
    const runtime = state.runtime || {};
    const prefs = state.prefs || {};
    const models = Array.isArray(runtime.available_models)
      ? runtime.available_models
      : [];
    const resolved = resolveSessionModel(models, prefs, runtime);
    const entry = findModelEntry(models, resolved.provider, resolved.model);
    const options = thinkingOptionsFor(
      models,
      resolved.provider,
      resolved.model
    );
    const control = thinkingControlFor(
      models,
      resolved.provider,
      resolved.model,
      runtime.thinking_control || "none"
    );
    const summaryLabel = modelDisplayName(
      entry,
      runtime.display_name,
      resolved.model
    );
    const menuModelLabels = models.map(
      (item) => modelDisplayName(item, null, item.model)
    );
    const thinkingLabels = options.map((o) => o.label || o.id);
    const sessionMode = summaryThinkingMode(prefs, runtime, options);
    const summaryThinkingLabel = sessionMode
      ? thinkingOptionLabel(sessionMode, options)
      : null;
    return {
      runtime,
      prefs,
      provider: resolved.provider,
      model: resolved.model,
      summaryLabel,
      summaryThinkingLabel,
      menuModelLabels,
      thinkingControl: control,
      thinkingLabels,
      thinkingUnsupported: control === "none" || !options.length,
    };
  }

  // ---- Document list / tags helpers (page + offline Node tests) ----

  function normalizeTag(tag) {
    return String(tag == null ? "" : tag)
      .trim()
      .replace(/\s+/g, " ")
      .slice(0, 40);
  }

  function normalizeTags(raw) {
    let items = [];
    if (raw == null) return [];
    if (typeof raw === "string") {
      const text = raw.trim();
      if (text.startsWith("[") && text.endsWith("]")) {
        try {
          const parsed = JSON.parse(text);
          items = Array.isArray(parsed) ? parsed : text.split(/[,，、;；]+/);
        } catch (_e) {
          items = text.split(/[,，、;；]+/);
        }
      } else {
        items = text.split(/[,，、;；]+/);
      }
    } else if (Array.isArray(raw)) {
      items = raw;
    } else {
      items = [raw];
    }
    const out = [];
    const seen = new Set();
    for (const item of items) {
      const tag = normalizeTag(item);
      if (!tag) continue;
      const key = tag.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(tag);
      if (out.length >= 8) break;
    }
    return out;
  }

  function documentsQueryUrl(basePath, state) {
    const path = basePath || "/v1/docs/personal/documents";
    const q = state && state.q != null ? String(state.q).trim() : "";
    const tag = state && state.tag != null ? normalizeTag(state.tag) : "";
    const params = [];
    if (q) params.push("q=" + encodeURIComponent(q));
    if (tag) params.push("tag=" + encodeURIComponent(tag));
    return params.length ? path + "?" + params.join("&") : path;
  }

  function docsListEmptyState(state) {
    const s = state || {};
    if (s.error) {
      return { kind: "error", message: "加载失败：" + String(s.error) };
    }
    if (s.loading) {
      return { kind: "loading", message: "正在加载文档…" };
    }
    const total = Number(s.libraryCount || 0);
    const shown = Number(s.resultCount || 0);
    const q = (s.q || "").trim();
    const tag = normalizeTag(s.tag || "");
    const filtering = !!(q || tag);
    if (!filtering && total === 0) {
      return {
        kind: "empty_library",
        message: "还没有文档，可以加入本地文件，或在右侧对话中生成。",
      };
    }
    if (filtering && shown === 0) {
      return { kind: "no_matches", message: "未找到匹配文档" };
    }
    return { kind: "ok", message: "" };
  }

  function shouldApplyDocsFetch(seq, latestSeq) {
    return Number(seq) === Number(latestSeq);
  }

  function normalizeStreamError(payload) {
    const envelope = payload && typeof payload === "object" ? payload : {};
    const error =
      envelope.error && typeof envelope.error === "object"
        ? envelope.error
        : envelope;
    const rawStatus = envelope.status != null ? envelope.status : error.status;
    const status = Number(rawStatus);
    return {
      status: Number.isFinite(status) ? status : null,
      code: String(error.code || envelope.code || ""),
      currentRevision:
        error.current_revision != null
          ? error.current_revision
          : envelope.current_revision != null
            ? envelope.current_revision
            : null,
      message: String(error.message || envelope.message || ""),
    };
  }

  /** Compact occupancy chip: only when both numerator and denominator are valid. */
  function formatContextOccupancy(runtime) {
    const r = runtime || {};
    const used =
      r.context_input_estimated != null
        ? Number(r.context_input_estimated)
        : r.context_tokens_estimated != null
          ? Number(r.context_tokens_estimated)
          : null;
    const budget =
      r.effective_input_budget != null
        ? Number(r.effective_input_budget)
        : r.workspace_input_budget != null
          ? Number(r.workspace_input_budget)
          : null;
    if (used == null || Number.isNaN(used) || used < 0) {
      return null;
    }
    if (budget == null || Number.isNaN(budget) || budget <= 0) {
      return null;
    }
    const pct = Math.min(100, Math.round((used / budget) * 100));
    const approximate =
      r.context_input_approximate !== false &&
      r.context_tokens_approximate !== false;
    return {
      percent: pct,
      display: approximate ? `约 ${pct}%` : `${pct}%`,
      used,
      budget,
      approximate: !!approximate,
      label: r.context_input_estimate_label || "上次发送前估算",
      budgetSource: r.effective_input_budget_source || "workspace_budget",
      budgetSourceLabel:
        r.effective_input_budget_source === "model_window"
          ? "模型输入预算"
          : "工作区输入预算",
    };
  }

  function formatContextDetails(runtime) {
    const r = runtime || {};
    const occ = formatContextOccupancy(r);
    const last = r.usage_last_main || null;
    const compression = r.context_compression || null;
    const lines = [];
    if (occ) {
      lines.push({
        key: "estimate",
        label: occ.label,
        value: `约 ${occ.used} / ${occ.budget}（${occ.budgetSourceLabel}）`,
      });
    } else {
      lines.push({
        key: "estimate",
        label: "上次发送前估算",
        value: "暂无有效数据",
      });
    }
    if (last && last.prompt_tokens != null) {
      const when = last.at ? String(last.at) : "";
      const step =
        last.step != null && last.step !== "" ? ` · 步骤 ${last.step}` : "";
      lines.push({
        key: "last_prompt",
        label: "最近一次实际输入",
        value: `${last.prompt_tokens} tokens${step}${when ? " · " + when : ""}`,
      });
    } else {
      lines.push({
        key: "last_prompt",
        label: "最近一次实际输入",
        value: "提供方未返回",
      });
    }
    if (compression && compression.occurred) {
      lines.push({
        key: "compression",
        label: "本次处理",
        value: `已${compression.strategy || "处理"}：约 ${
          compression.estimated_before ?? "—"
        } → ${compression.estimated_after ?? "—"}，移除 ${
          compression.messages_removed ?? 0
        } 条`,
      });
    } else {
      lines.push({
        key: "compression",
        label: "本次处理",
        value: "未裁剪或摘要",
      });
    }
    if (r.usage_turn && r.usage_turn.total_tokens != null) {
      lines.push({
        key: "turn",
        label: "本轮累计消耗",
        value: `${r.usage_turn.total_tokens} tokens（含输出/摘要，不计入占用）`,
      });
    }
    return { occupancy: occ, lines };
  }

  function clearContextRuntimeFields(runtime) {
    const r = runtime || {};
    r.context_input_estimated = null;
    r.context_input_last = null;
    r.context_input_last_at = null;
    r.context_input_last_step = null;
    r.context_tokens_used = null;
    r.context_tokens_estimated = null;
    r.usage = null;
    r.usage_turn = null;
    r.usage_last_main = null;
    r.context_compression = null;
    return r;
  }

  /** Max quote text length — keep in sync with personal_quote.MAX_QUOTE_TEXT_CHARS. */
  const MAX_QUOTE_TEXT_CHARS = 8000;

  function quotePreview(text, maxLen) {
    const s = String(text || "").replace(/\s+/g, " ").trim();
    const n = maxLen == null ? 80 : maxLen;
    if (s.length <= n) return s;
    return s.slice(0, Math.max(n - 1, 1)) + "…";
  }

  function normalizeQuoteDraft(raw) {
    if (!raw || typeof raw !== "object") return null;
    const sourceType = String(raw.source_type || "").trim();
    const text = String(raw.text || "");
    if (!text.trim()) return null;
    if (sourceType !== "document" && sourceType !== "chat_message") return null;
    if (text.length > MAX_QUOTE_TEXT_CHARS) return null;
    const out = {
      source_type: sourceType,
      text,
      source_title: String(raw.source_title || "").trim(),
    };
    if (sourceType === "document") {
      const docId = String(raw.document_id || "").trim();
      if (!docId) return null;
      out.document_id = docId;
      if (raw.source_updated_at) {
        out.source_updated_at = String(raw.source_updated_at);
      }
      if (raw.content_fingerprint) {
        out.content_fingerprint = String(raw.content_fingerprint);
      }
    } else {
      const sessionId = String(raw.session_id || "").trim();
      const messageId = String(raw.message_id || "").trim();
      if (!sessionId || !messageId) return null;
      out.session_id = sessionId;
      out.message_id = messageId;
      if (raw.message_role) out.message_role = String(raw.message_role);
    }
    return out;
  }

  /**
   * Resolve whether a Selection is entirely inside one quotable region
   * (document detail article or a single chat bubble body).
   */
  function resolveQuoteSelectionTarget(selection, roots) {
    if (!selection || selection.isCollapsed || selection.rangeCount < 1) {
      return null;
    }
    const text = String(selection.toString() || "");
    if (!text.trim()) return null;
    const range = selection.getRangeAt(0);
    const startEl =
      range.startContainer.nodeType === 1
        ? range.startContainer
        : range.startContainer.parentElement;
    const endEl =
      range.endContainer.nodeType === 1
        ? range.endContainer
        : range.endContainer.parentElement;
    if (!startEl || !endEl) return null;
    const detailRoot = roots && roots.detailRoot;
    const chatRoot = roots && roots.chatRoot;
    const inputEl = roots && roots.inputEl;

    function inNode(el, root) {
      return !!(root && el && (root === el || root.contains(el)));
    }
    if (inputEl && (inNode(startEl, inputEl) || inNode(endEl, inputEl))) {
      return null;
    }

    // Document body
    if (detailRoot && inNode(startEl, detailRoot) && inNode(endEl, detailRoot)) {
      const article =
        startEl.closest && startEl.closest(".article-content");
      const articleEnd =
        endEl.closest && endEl.closest(".article-content");
      if (
        article &&
        article === articleEnd &&
        detailRoot.contains(article) &&
        !article.closest(".chat-bubble")
      ) {
        return { kind: "document", article, text, range };
      }
    }

    // Single chat bubble body
    if (chatRoot && inNode(startEl, chatRoot) && inNode(endEl, chatRoot)) {
      const bubble =
        startEl.closest && startEl.closest(".chat-bubble");
      const bubbleEnd =
        endEl.closest && endEl.closest(".chat-bubble");
      if (!bubble || bubble !== bubbleEnd) return null;
      if (bubble.classList.contains("system")) return null;
      const body =
        bubble.querySelector(".chat-bubble-body") || bubble;
      if (!inNode(startEl, body) || !inNode(endEl, body)) return null;
      const role = bubble.classList.contains("user")
        ? "user"
        : bubble.classList.contains("assistant")
          ? "assistant"
          : "";
      if (!role) return null;
      return {
        kind: "chat_message",
        bubble,
        body,
        role,
        text,
        range,
        messageId: bubble.getAttribute("data-message-id") || "",
      };
    }
    return null;
  }

  return {
    normalizeAvailableModels,
    findModelEntry,
    resolveSessionModel,
    thinkingOptionsFor,
    thinkingControlFor,
    isThinkingModeId,
    modelDisplayName,
    thinkingOptionLabel,
    summaryThinkingMode,
    applyInfoPayload,
    summarizeState,
    normalizeTag,
    normalizeTags,
    documentsQueryUrl,
    docsListEmptyState,
    shouldApplyDocsFetch,
    normalizeStreamError,
    formatContextOccupancy,
    formatContextDetails,
    clearContextRuntimeFields,
    MAX_QUOTE_TEXT_CHARS,
    quotePreview,
    normalizeQuoteDraft,
    resolveQuoteSelectionTarget,
  };
});
