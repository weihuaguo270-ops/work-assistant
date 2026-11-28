/**
 * Team Knowledge Workspace Panel
 * Standalone UI for team knowledge management
 * API: window.TeamWorkspace.create(root, options)
 */

(function () {
  "use strict";

  // Helper: Fetch with error handling
  async function apiCall(method, path, body = null) {
    try {
      const opts = {
        method,
        headers: { "Content-Type": "application/json" },
      };
      if (body) opts.body = JSON.stringify(body);
      const res = await fetch(path, opts);
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw data.error
          ? { code: res.status, ...data.error }
          : new Error(`${res.status} ${res.statusText}`);
      }
      return res.ok && res.status !== 204 ? res.json() : null;
    } catch (e) {
      throw { code: e.code || "network_error", message: e.message };
    }
  }

  // Helper: Format timestamp
  function formatDate(isoString) {
    if (!isoString) return "";
    const d = new Date(isoString);
    return d.toLocaleString();
  }

  // Create styles and inject into dialog
  function injectStyles(doc) {
    const style = doc.createElement("style");
    style.textContent = `
      .tw-workspace { height:100%; min-height:0; color:var(--text); background:var(--panel); }
      .tw-workspace[hidden] { display:none; }
      .tw-workspace [hidden] { display:none !important; }
      .tw-panel { position:relative; display:grid; grid-template-columns:184px minmax(0,1fr); grid-template-rows:auto minmax(0,1fr); height:100%; min-height:0; background:var(--panel); font:inherit; }
      .tw-header { grid-column:1 / -1; }
      .tw-header-info { display:flex; align-items:center; flex-wrap:wrap; gap:12px; }
      .tw-header-actions { display:flex; align-items:center; gap:8px; }
      #tw-team-select { width:auto; max-width:260px; min-height:34px; }
      #tw-role { color:var(--muted); font-size:11px; }
      .tw-panel .tw-tabs { flex-direction:column; border-right:1px solid var(--border-light); border-bottom:0; padding:18px 12px; gap:7px; }
      .tw-panel .tw-tab { text-align:left; padding:10px 14px; }
      .tw-panel .tw-content { padding:28px 36px; }
      .tw-panel .library-view { padding:12px 0; margin-bottom:12px; border-bottom:1px solid var(--border-light); }
      .tw-panel .library-view-row { max-width:480px; }
      .tw-panel .library-group-title { padding:18px 0 10px; }
      .tw-permission-note { margin:8px 0 20px; }
      .tw-header { min-height: 72px; padding: 18px 28px; display: flex; align-items: center; justify-content: space-between; gap: 12px; border-bottom: 1px solid var(--border-light); }
      .tw-header h2 { font-size: 17px; letter-spacing: -.3px; font-weight: 600; line-height: 1.4; }
      .tw-tabs { display: flex; gap: 4px; padding: 10px 24px; border-bottom: 1px solid var(--border-light); background: var(--sidebar); overflow-x: auto; flex-shrink: 0; }
      .tw-tab { padding: 7px 14px; border: 1px solid transparent; border-radius: 7px; background: transparent; font: inherit; font-size: 12px; color: var(--muted); cursor: pointer; white-space: nowrap; }
      .tw-tab:hover { background: var(--hover); color: var(--text); }
      .tw-tab.active { background: var(--panel); color: var(--accent); border-color: var(--border); box-shadow: var(--shadow-sm); font-weight: 550; }
      .tw-content { flex: 1; min-height: 0; overflow-y: auto; padding: 28px; }
      .tw-section { display: none; max-width: 900px; margin-inline: auto; }
      .tw-section.active { display: block; }
      .tw-section h3 { font-size: 17px; font-weight: 600; margin-bottom: 16px; letter-spacing: -.3px; }
      .tw-section h4 { font-size: 14px; margin-bottom: 8px; font-weight: 600; }
      .tw-section h5 { font-size: 12px; color: var(--muted); margin-bottom: 8px; font-weight: 550; }
      .tw-section p { color: var(--muted); font-size: 13px; line-height: 1.8; }
      .tw-form-group { margin-bottom: 24px; }
      .tw-label { display: block; margin-bottom: 8px; font-size: 12px; color: var(--muted); line-height: 1.7; }
      .tw-input, .tw-select, .tw-textarea {
        width: 100%; min-width: 0; min-height: 38px; padding: 9px 11px;
        border: 1px solid var(--border); border-radius: 8px; background: var(--panel); color: var(--text);
        font: inherit; font-size: 13px; box-shadow: var(--shadow-sm);
      }
      .tw-input:focus, .tw-select:focus, .tw-textarea:focus { border-color: var(--ring); }
      .tw-input::placeholder, .tw-textarea::placeholder { color: var(--muted); }
      .tw-textarea { min-height: 120px; resize: vertical; line-height: 1.8; }
      .tw-button {
        display: inline-flex; align-items: center; justify-content: center; min-height: 34px;
        padding: 7px 13px; border: 1px solid var(--accent); border-radius: 7px;
        background: var(--accent); color: white; cursor: pointer; font: inherit; font-size: 12px; font-weight: 500;
        white-space: nowrap; box-shadow: var(--shadow-sm);
      }
      .tw-button:hover { background: #234b3b; }
      .tw-button.secondary { color: var(--text); background: var(--panel); border-color: var(--border); }
      .tw-button.secondary:hover { background: var(--hover); }
      .tw-button.danger { color: var(--error-text); background: var(--panel); border-color: var(--error-border); }
      .tw-button.danger:hover { background: var(--error-bg); }
      .tw-button-small { min-height: 30px; padding: 5px 10px; font-size: 11px; }
      .tw-button:disabled { opacity: .5; cursor: not-allowed; }
      .tw-button-group, .tw-list-item-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
      .tw-button-group { margin-top: 16px; }
      .tw-list { list-style: none; padding: 0; margin: 0; }
      .tw-list-item {
        display: flex; align-items: center; justify-content: space-between; gap: 14px;
        padding: 16px 18px; margin-bottom: 10px; border: 1px solid var(--border-light); border-radius: 10px;
        background: var(--panel); font-size: 13px;
      }
      .tw-list-item-content { flex: 1; min-width: 0; overflow-wrap: anywhere; }
      .tw-list-item strong { font-weight: 550; }
      .tw-badge { padding: 3px 8px; border-radius: 5px; color: var(--accent); background: var(--active); font-size: 11px; }
      .tw-error-msg, .tw-success-msg { padding: 11px 14px; margin-block: 10px; border: 1px solid; border-radius: 8px; font-size: 12px; line-height: 1.7; }
      .tw-error-msg { background: var(--error-bg); border-color: var(--error-border); color: var(--error-text); }
      .tw-success-msg { background: var(--success-bg); border-color: var(--success-border); color: var(--success-text); }
      .tw-loading { padding: 36px 16px; text-align: center; color: var(--muted); font-size: 13px; }
      .tw-search-box { display: flex; gap: 10px; margin-bottom: 16px; }
      .tw-search-box .tw-input { margin: 0; }
      #tw-doc-search { flex: 2; }
      #tw-doc-tag-filter { flex: 1; }
      .tw-document-card {
        padding: 20px; margin-bottom: 12px; border: 1px solid var(--border); border-radius: 12px;
        background: var(--panel); box-shadow: var(--shadow-sm); font-size: 13px; line-height: 1.8;
        transition: border-color var(--motion-fast), box-shadow var(--motion-fast);
      }
      .tw-document-card:hover { border-color: var(--accent-border); box-shadow: var(--shadow-md); }
      .tw-document-card > div:nth-child(2) { color: var(--muted); }
      .tw-document-title { font-size: 15px; font-weight: 550; margin-bottom: 7px; }
      .tw-document-meta { font-size: 11px; color: var(--muted); margin-top: 7px; overflow-wrap: anywhere; }
      .tw-modal-overlay { position: absolute; inset: 0; z-index: 10000; display: flex; align-items: center; justify-content: center; background: rgba(27, 36, 30, .28); padding: 20px; }
      .tw-modal { display: flex; flex-direction: column; width: min(580px, 100%); max-height: 100%; overflow: hidden; background: var(--panel); color: var(--text); border: 1px solid var(--border); border-radius: 14px; box-shadow: var(--shadow-lg); animation: tw-enter var(--motion-enter) var(--ease-out); }
      .tw-modal-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 18px 22px; border-bottom: 1px solid var(--border-light); }
      .tw-modal-header h3 { font-size: 15px; font-weight: 600; }
      .tw-modal-close { flex-shrink: 0; width: 28px; height: 28px; border: none; border-radius: 6px; background: transparent; color: var(--muted); font-size: 22px; cursor: pointer; }
      .tw-modal-close:hover { background: var(--hover); }
      .tw-modal-body { flex: 1; min-height: 0; overflow-y: auto; padding: 22px; font-size: 13px; line-height: 1.8; }
      .tw-modal-body .tw-form-group { margin-bottom: 18px; }
      .tw-modal-body h4 { font-size: 17px; margin-bottom: 8px; }
      .tw-modal-body p { color: var(--muted); }
      .tw-modal-footer { display: flex; justify-content: flex-end; gap: 8px; padding: 14px 22px; border-top: 1px solid var(--border-light); background: var(--sidebar); }
      .tw-checkbox { margin-right: 7px; accent-color: var(--accent); }
      .tw-activity-entry { padding: 14px 16px; margin-bottom: 8px; border: 1px solid var(--border-light); border-radius: 8px; background: var(--sidebar); font-size: 12px; line-height: 1.8; }
      .tw-activity-entry-time { font-size: 11px; color: var(--muted); }
      .tw-activity-entry-action { margin: 4px 0; }
      .tw-tag-cloud { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 18px; }
      .tw-tag-btn { padding: 4px 9px; border: 1px solid var(--border-light); border-radius: 6px; background: var(--sidebar); color: var(--muted); font: inherit; font-size: 11px; cursor: pointer; }
      .tw-tag-btn:hover, .tw-tag-btn.selected { background: var(--active); border-color: var(--accent-border); color: var(--accent); }
      #tw-activity-list > .tw-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 10px; margin-bottom: 22px; }
      #tw-activity-list > .tw-list .tw-list-item { margin: 0; background: var(--sidebar); line-height: 1.8; font-size: 12px; }
      #tw-ask-docs-select { display: grid; gap: 5px; }
      #tw-ask-docs-select label { padding: 5px 0; font-size: 13px; }
      #tw-ask-docs-select input { margin-right: 6px; }
      #tw-ask-result { line-height: 1.9; overflow-wrap: anywhere; }
      @keyframes tw-enter { from { opacity: 0; transform: translateY(8px) scale(.99); } to { opacity: 1; transform: translateY(0) scale(1); } }
      @media (max-width: 640px) {
        .tw-panel { display:flex; flex-direction:column; }
        .tw-panel .tw-tabs { flex-direction:row; padding:8px 12px; border-right:0; border-bottom:1px solid var(--border-light); }
        .tw-panel .tw-tab { padding:7px 10px; }
        .tw-panel .tw-content { padding:20px 16px; }
        .tw-header { flex-wrap:wrap; }
        #tw-team-select { max-width:180px; }
        .tw-header { padding: 15px 18px; min-height: 64px; }
        .tw-header h2 { font-size: 15px; }
        .tw-tabs { padding: 8px 12px; }
        .tw-tab { padding-inline: 10px; }
        .tw-content { padding: 20px 16px; }
        .tw-search-box { flex-wrap: wrap; }
        .tw-search-box > * { flex: 1 1 130px; }
        .tw-list-item { flex-wrap: wrap; padding: 14px; }
        .tw-list-item-actions { margin-left: auto; }
        .tw-modal .tw-list-item-content { flex-basis:100%; }
        .tw-modal .tw-list-item-actions { width:100%; margin-left:0; }
        .tw-modal .tw-list-item-actions .tw-select { width:auto; flex:1; }
        .tw-modal-overlay { padding: 12px; }
      }
      @media (prefers-reduced-motion: reduce) {
        .tw-dialog[open], .tw-modal { animation: none; }
        .tw-document-card { transition: none; }
      }
    `;
    doc.head.appendChild(style);
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function button(text, action, cls = "secondary") {
    const node = el("button", "tw-button " + cls, text);
    node.type = "button";
    node.onclick = action;
    return node;
  }
  function modal(title, build) {
    const dialog = el("dialog", "tw-edit-dialog");
    dialog.setAttribute("aria-label", title);
    const heading = el("h3", "", title);
    const content = el("div", "tw-edit-body");
    dialog.append(
      heading,
      content,
      button("关闭", () => dialog.close()),
    );
    document.body.appendChild(dialog);
    dialog.addEventListener("close", () => dialog.remove());
    build(content, dialog);
    dialog.showModal();
    return dialog;
  }
  function field(parent, labelText, type = "text", value = "") {
    const label = el("label", "tw-label", labelText);
    const input = el("input", "tw-input");
    input.type = type;
    input.value = value || "";
    label.append(input);
    parent.append(label);
    return input;
  }
  function select(parent, labelText, choices, value) {
    const label = el("label", "tw-label", labelText),
      input = el("select", "tw-select");
    choices.forEach(([id, name]) => input.add(new Option(name, id)));
    input.value = value;
    label.append(input);
    parent.append(label);
    return input;
  }
  function errorAt(parent, error) {
    const message = el("p", "tw-error-msg", error.message || String(error));
    message.setAttribute("role", "alert");
    parent.append(message);
  }
  function checkList(parent, labelText, people, selected = []) {
    const group = el("fieldset", "tw-person-options"),
      legend = el("legend", "tw-label", labelText);
    group.append(legend);
    people.forEach((person) => {
      const label = el("label", "tw-person-option");
      const input = el("input");
      input.type = "checkbox";
      input.value = person.id;
      input.checked = selected.includes(person.id);
      label.append(input, document.createTextNode(person.name));
      group.append(label);
    });
    parent.append(group);
    return () =>
      [...group.querySelectorAll(":checked")].map((input) => input.value);
  }
  function addStyles() {
    const style = el("style");
    style.textContent = `
      .tw-edit-dialog { width:min(620px,calc(100vw - 24px)); max-height:calc(100dvh - 40px); padding:24px; border:1px solid var(--border); border-radius:14px; color:var(--text); background:var(--panel); box-shadow:var(--shadow-lg); overflow:auto; }
      .tw-edit-dialog::backdrop { background:#1b241e66; }
      .tw-edit-dialog h3 { margin:0 0 20px; font-size:17px; }
      .tw-edit-body { margin-bottom:20px; font-size:13px; line-height:1.8; }
      .tw-edit-body .tw-label { display:grid; gap:6px; margin-bottom:14px; }
      .tw-edit-body p { color:var(--muted); margin-bottom:12px; }
      .tw-person-options { padding:12px; border:1px solid var(--border); border-radius:8px; margin-bottom:16px; max-height:190px; overflow:auto; }
      .tw-person-option { display:flex; gap:8px; align-items:center; padding:5px; font-size:12px; }
      .tw-collection-layout { display:grid; grid-template-columns:minmax(250px,1fr) minmax(300px,1fr); gap:24px; }
      .tw-analysis { min-width:0; padding:20px; border:1px solid var(--border); border-radius:12px; background:var(--sidebar); align-self:start; position:sticky; top:0; }
      .tw-analysis h3 { margin-bottom:6px; }
      .tw-analysis-history { max-height:42dvh; overflow:auto; margin:16px 0; }
      .tw-analysis-message { white-space:pre-wrap; overflow-wrap:anywhere; padding:12px 0; font-size:13px; line-height:1.85; border-bottom:1px solid var(--border-light); }
      .tw-analysis-message.user { color:var(--accent); font-weight:550; }
      .tw-analysis-message.hidden-turn { color:var(--muted); font-size:12px; }
      .tw-analysis-sources { display:flex; flex-wrap:wrap; gap:6px; padding-block:8px; }
      .tw-doc-text { white-space:pre-wrap; overflow-wrap:anywhere; font-size:13px; line-height:1.9; }
      .tw-collection-head { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:20px; }
      .tw-collection-head h3 { margin:0; flex:1; }
      .tw-collection-note { margin-bottom:16px; font-size:12px; color:var(--muted); line-height:1.8; }
      .tw-panel .tw-section { max-width:1200px; }
      .tw-member-row { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:12px; padding:14px 0; border-bottom:1px solid var(--border-light); }
      .tw-member-row small { display:block; overflow-wrap:anywhere; color:var(--muted); }
      .tw-member-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
      .tw-member-actions select { width:auto; }
      .tw-status { font-size:12px; color:var(--muted); line-height:1.8; }
      @media(max-width:1050px) { .tw-collection-layout { grid-template-columns:1fr; } .tw-analysis { position:static; order:-1; } }
      @media(max-width:640px) { .tw-member-row { grid-template-columns:1fr; } }
    `;
    document.head.append(style);
  }

  window.PersonalSharing = {
    async open(doc, onChanged) {
      const target = doc.id;
      const dialog = modal("文档可见范围", (body) =>
        body.append(el("p", "", "正在读取当前权限…")),
      );
      const body = dialog.querySelector(".tw-edit-body");
      try {
        const [access, teams] = await Promise.all([
          apiCall(
            "GET",
            "/v1/docs/personal/documents/" +
              encodeURIComponent(target) +
              "/visibility",
          ),
          apiCall("GET", "/v1/teams"),
        ]);
        if (!dialog.isConnected) return;
        body.replaceChildren(
          el(
            "p",
            "",
            "默认仅自己可见。授权团队后，管理员可以将这份文档的最新保存版本纳入知识汇总；未保存草稿不会共享。",
          ),
        );
        const getTeams = checkList(
          body,
          "指定团队（不选则仅自己）",
          teams.teams.filter(
            (team) =>
              team.role === "admin" ||
              team.can_publish ||
              access.team_ids.includes(team.id),
          ),
          access.team_ids,
        );
        if (!teams.teams.length)
          body.append(el("p", "", "你尚未加入团队，可先保存为私密文档。"));
        const save = button(
          "保存可见范围",
          async () => {
            save.disabled = true;
            try {
              await apiCall(
                "PUT",
                "/v1/docs/personal/documents/" +
                  encodeURIComponent(target) +
                  "/visibility",
                {
                  base_revision: doc.revision,
                  base_visibility_version: access.visibility_version,
                  team_ids: getTeams(),
                },
              );
              dialog.close();
              if (onChanged) onChanged();
            } catch (error) {
              errorAt(body, error);
              save.disabled = false;
            }
          },
          "",
        );
        body.append(save);
      } catch (error) {
        body.replaceChildren();
        errorAt(body, error);
      }
    },
    async label(doc, button) {
      try {
        const data = await apiCall(
          "GET",
          "/v1/docs/personal/documents/" +
            encodeURIComponent(doc.id) +
            "/visibility",
        );
        if (button.isConnected)
          button.textContent = data.team_ids.length
            ? "团队可见 · " + data.team_ids.length
            : "仅自己可见";
      } catch (_) {
        if (button.isConnected) button.textContent = "可见范围暂不可用";
      }
    },
  };

  window.TeamWorkspace = {
    create(root, options = {}) {
      injectStyles(document);
      addStyles();
      const panel = el("section", "tw-workspace");
      panel.hidden = true;
      const shell = el("div", "tw-panel");
      panel.append(shell);
      root.append(panel);
      const header = el("header", "tw-header");
      header.innerHTML =
        '<div class="tw-header-info"><h2 id="tw-heading">团队知识汇总</h2><span id="tw-role"></span></div><div class="tw-header-actions"></div>';
      const teamSelect = el("select", "tw-select");
      teamSelect.id = "tw-team-select";
      teamSelect.setAttribute("aria-label", "当前团队");
      const manage = button("成员与权限", () => manageMembers());
      manage.id = "tw-manage-current";
      manage.hidden = true;
      const back = button("返回个人空间", () => close());
      back.id = "tw-close-btn";
      header.lastElementChild.append(teamSelect, manage, back);
      const nav = el("nav", "tw-tabs");
      nav.setAttribute("aria-label", "团队功能");
      const content = el("main", "tw-content");
      shell.append(header, nav, content);
      let teams = [],
        team = null,
        collections = [],
        selected = null,
        section = "teams",
        navigation = 0,
        requests = {},
        stream = null,
        changes = null,
        session = null,
        pending = null;
      let sessionSelect = null,
        thread = null,
        input = null,
        status = null,
        send = null,
        liveDraft = null,
        documentOffset = 0,
        searchQuery = "";
      const sourceDialogs = new Set();
      function closeSources() {
        sourceDialogs.forEach((dialog) => dialog.close());
        sourceDialogs.clear();
      }
      const drafts = new Map();
      const current = (name) => {
        const key = Symbol();
        requests[name] = key;
        const version = navigation;
        return () =>
          version === navigation && requests[name] === key && !panel.hidden;
      };
      const path = () => "/v1/teams/" + team.id;
      const cp = () => path() + "/collections/" + selected.id;
      const admin = () => team?.role === "admin";
      function stop() {
        stream?.abort();
        stream = null;
        if (liveDraft) liveDraft.textContent = "";
        liveDraft = null;
        if (send?.isConnected) send.disabled = false;
        if (input?.isConnected) input.disabled = false;
        const stopButton = content.querySelector("#tw-analysis-stop");
        if (stopButton) stopButton.hidden = true;
      }
      function close() {
        stop();
        closeSources();
        changes?.close();
        changes = null;
        navigation++;
        panel.hidden = true;
        options.onClose?.();
      }
      function navUpdate() {
        nav.replaceChildren();
        for (const [id, name] of [
          ["teams", "我的团队"],
          ["collections", admin() ? "知识汇总管理" : "我的汇总"],
          ...(admin() ? [["sources", "资料范围"]] : []),
        ]) {
          const item = button(name, () => showSection(id));
          item.className = "tw-tab" + (section === id ? " active" : "");
          item.dataset.tab = id;
          nav.append(item);
        }
        manage.hidden = !admin();
        header.querySelector("#tw-role").textContent = team
          ? admin()
            ? "管理员 · 配置汇总与成员权限"
            : "成员 · 阅读获准汇总"
          : "";
        header.querySelector("#tw-heading").textContent = team
          ? team.name
          : "团队知识汇总";
      }
      function rememberDraft() {
        if (input && selected)
          drafts.set(team.id + ":" + selected.id, input.value);
      }
      async function showSection(id) {
        rememberDraft();
        navigation++;
        stop();
        closeSources();
        section = id;
        selected = null;
        session = null;
        navUpdate();
        content.replaceChildren();
        if (id === "teams") await loadTeams();
        else if (id === "sources") await loadSources();
        else await loadCollections();
      }
      async function loadTeams() {
        const valid = current("teams");
        try {
          const data = await apiCall("GET", "/v1/teams");
          if (!valid()) return;
          teams = data.teams;
          teamSelect.replaceChildren(new Option("选择团队", ""));
          teams.forEach((t) => teamSelect.add(new Option(t.name, t.id)));
          teamSelect.value = team?.id || "";
          if (team && !teams.some((t) => t.id === team.id)) {
            team = null;
            selected = null;
            changes?.close();
            stop();
          } else if (team) team = teams.find((t) => t.id === team.id);
          navUpdate();
          content.replaceChildren();
          const head = el("div", "tw-collection-head");
          head.append(
            el("h3", "", "我的团队"),
            button("创建团队", () => createTeam(), ""),
            button("使用邀请码加入", () => joinTeam()),
          );
          head.append(button("历史资料迁移", () => legacyMigration()));
          content.append(head);
          content.append(
            el(
              "p",
              "tw-collection-note",
              "管理员编排成员主动授权的资料，按时间、标签和来源成员建立知识汇总。每个人可用独立 Agent 理解获准资料。",
            ),
          );
          teams.forEach((t) => {
            const row = el("article", "tw-document-card");
            row.append(
              el("h4", "tw-document-title", t.name),
              el("p", "tw-status", t.role === "admin" ? "管理员" : "普通成员"),
              button("进入", () => selectTeam(t), ""),
            );
            content.append(row);
          });
          if (!teams.length)
            content.append(
              el(
                "p",
                "tw-status",
                "尚未加入团队。可向管理员索取一次性邀请码，或创建自己的团队。",
              ),
            );
        } catch (error) {
          if (valid()) errorAt(content, error);
        }
      }
      teamSelect.onchange = () => {
        const next = teams.find((t) => t.id === teamSelect.value);
        if (next) selectTeam(next);
      };
      async function selectTeam(t) {
        rememberDraft();
        navigation++;
        stop();
        closeSources();
        changes?.close();
        team = t;
        teamSelect.value = t.id;
        selected = null;
        session = null;
        section = "collections";
        navUpdate();
        await loadCollections();
        watch();
      }
      function watch() {
        changes?.close();
        const watched = team.id;
        changes = new EventSource(path() + "/changes");
        let first = true;
        changes.addEventListener("changed", async () => {
          if (team?.id !== watched || panel.hidden) return;
          if (first) {
            first = false;
            return;
          }
          closeSources();
          const refreshed = await apiCall("GET", "/v1/teams").catch(() => null);
          if (team?.id !== watched || panel.hidden) return;
          const latest = refreshed?.teams.find((item) => item.id === watched);
          if (latest && latest.role !== team.role) {
            team = latest;
            document
              .querySelectorAll(".tw-edit-dialog")
              .forEach((dialog) => dialog.close());
            showSection("collections");
            return;
          }
          if (liveDraft)
            liveDraft.textContent = "资料发生变化，正在核对本轮来源…";
          if (section === "collections") {
            if (selected) {
              const captured = selected.id;
              const updated = await apiCall(
                "GET",
                path() + "/collections",
              ).catch(() => null);
              if (
                team?.id !== watched ||
                selected?.id !== captured ||
                panel.hidden
              )
                return;
              const item = updated?.collections.find(
                (value) => value.id === captured,
              );
              if (!item) {
                stop();
                navigation++;
                selected = null;
                content.replaceChildren(
                  el(
                    "p",
                    "tw-error-msg",
                    "此汇总的访问权限已变化，请返回我的汇总。",
                  ),
                );
                return;
              }
              if (item.revision !== selected.revision) {
                await openCollection(item);
                return;
              }
              await loadDocuments();
              await loadHistory();
            } else await loadCollections();
          } else if (section === "sources") await loadSources();
        });
        changes.addEventListener("scope_revoked", () => {
          stop();
          closeSources();
          navigation++;
          content.replaceChildren(
            el("p", "tw-error-msg", "团队访问权限已撤销。"),
          );
          changes.close();
        });
        changes.onopen = () => {
          if (!first && section === "collections") {
            if (selected) {
              loadDocuments();
              loadHistory();
            } else loadCollections();
          }
        };
      }
      function joinTeam() {
        const openedAt = navigation;
        modal("使用邀请码加入团队", (body, dialog) => {
          body.append(el("p", "", "粘贴管理员发给你的一次性邀请码。成功加入后，邀请码立即失效。"));
          const code = field(body, "团队邀请码");
          code.maxLength = 128;
          code.autocomplete = "off";
          code.spellcheck = false;
          const submit = button("确认加入", async () => {
            if (!code.value.trim()) {
              errorAt(body, new Error("请输入团队邀请码。"));
              return;
            }
            submit.disabled = true;
            body.querySelectorAll('[role="alert"]').forEach((node) => node.remove());
            try {
              const joined = await apiCall("POST", "/v1/teams/join", {code: code.value.trim()});
              code.value = "";
              if (!dialog.isConnected) return;
              dialog.close();
              if (openedAt !== navigation) return;
              await showSection("teams");
              if (navigation === openedAt + 1 && section === "teams" && !panel.hidden)
                await selectTeam(joined);
            } catch (error) {
              if (dialog.isConnected) errorAt(body, error);
            } finally {
              submit.disabled = false;
            }
          }, "");
          body.append(submit);
          code.onkeydown = (event) => {
            if (event.key === "Enter" && !submit.disabled) submit.click();
          };
        });
      }
      function createTeam() {
        modal("创建团队", (body, dialog) => {
          const name = field(body, "团队名称");
          body.append(
            button(
              "创建",
              async () => {
                try {
                  await apiCall("POST", "/v1/teams", { name: name.value });
                  dialog.close();
                  showSection("teams");
                } catch (error) {
                  errorAt(body, error);
                }
              },
              "",
            ),
          );
        });
      }
      async function manageMembers() {
        const captured = team;
        modal("成员与权限 · " + captured.name, async (body, dialog) => {
          body.append(
            el(
              "p",
              "",
              "管理员管理成员及汇总受众；可共享资料允许成员将自己的文档授权给团队，不代表可以读取其他人的私密资料。",
            ),
          );
          body.append(el("h4", "", "邀请成员"));
          body.append(el("p", "", "邀请码有效期为 7 天，仅能加入一位普通成员。完整邀请码只显示一次，请复制后自行发送给成员。"));
          const shareLabel = el("label", "tw-person-option");
          const canShare = el("input");
          canShare.type = "checkbox";
          canShare.checked = true;
          shareLabel.append(canShare, document.createTextNode("允许新成员共享自己的资料"));
          body.append(shareLabel);
          const generated = el("div");
          const invitationList = el("div");
          const list = el("div");
          const generate = button(
              "生成一次性邀请码",
              async () => {
                generate.disabled = true;
                try {
                  const created = await apiCall(
                    "POST",
                    "/v1/teams/" + captured.id + "/invitations",
                    { can_publish: canShare.checked },
                  );
                  if (!dialog.isConnected) return;
                  generated.replaceChildren();
                  const value = field(generated, "本次邀请码", "text", created.code);
                  value.readOnly = true;
                  value.spellcheck = false;
                  generated.append(el("p", "", "到期时间：" + formatDate(created.expires_at)));
                  const copy = button("复制邀请码", async () => {
                    try {
                      await navigator.clipboard.writeText(value.value);
                      copy.textContent = "已复制";
                    } catch (_) {
                      value.focus();
                      value.select();
                      errorAt(generated, new Error("无法自动复制，请复制已选中的邀请码。"));
                    }
                  });
                  generated.append(copy);
                  await renderInvitations();
                } catch (error) {
                  if (dialog.isConnected) errorAt(body, error);
                } finally {
                  generate.disabled = false;
                }
              },
              "",
            );
          body.append(
            generate,
            generated,
            el("h4", "", "邀请记录"),
            invitationList,
            el("h4", "", "团队成员"),
            list,
          );
          async function renderInvitations() {
            try {
              const data = await apiCall("GET", "/v1/teams/" + captured.id + "/invitations");
              if (!dialog.isConnected) return;
              invitationList.replaceChildren();
              const names = {active: "待使用", used: "已使用", revoked: "已撤销", expired: "已失效"};
              if (!data.invitations.length) invitationList.append(el("p", "", "尚未生成邀请码。"));
              data.invitations.forEach((invite) => {
                const row = el("div", "tw-member-row");
                row.append(el("p", "", names[invite.status] + " · " + formatDate(invite.created_at)));
                if (invite.status === "active") row.append(button("撤销邀请", async () => {
                  try {
                    await apiCall("DELETE", "/v1/teams/" + captured.id + "/invitations/" + invite.id);
                    if (!dialog.isConnected) return;
                    generated.replaceChildren();
                    await renderInvitations();
                  } catch (error) {
                    if (dialog.isConnected) errorAt(body, error);
                  }
                }));
                invitationList.append(row);
              });
            } catch (error) {
              if (dialog.isConnected) errorAt(body, error);
            }
          }
          async function renderMembers() {
            try {
              const data = await apiCall(
                "GET",
                "/v1/teams/" + captured.id + "/members",
              );
              if (!dialog.isConnected) return;
              list.replaceChildren();
              data.members.forEach((person) => {
                const row = el("div", "tw-member-row");
                const identity = el("div", "", person.name);
                identity.append(el("small", "", person.email));
                const actions = el("div", "tw-member-actions");
                const role = el("select", "tw-select");
                role.setAttribute("aria-label", person.name + "的角色");
                role.add(new Option("普通成员", "member"));
                role.add(new Option("管理员", "admin"));
                role.value = person.role;
                const label = el("label", "tw-person-option");
                const grant = el("input");
                grant.type = "checkbox";
                grant.checked = person.can_publish;
                grant.disabled = person.role === "admin";
                label.append(grant, document.createTextNode("可共享资料"));
                async function update(value) {
                  try {
                    await apiCall(
                      "PATCH",
                      "/v1/teams/" + captured.id + "/members/" + person.id,
                      value,
                    );
                    await renderMembers();
                    if (person.id === options.user.id) {
                      dialog.close();
                      await showSection("teams");
                    }
                  } catch (error) {
                    errorAt(body, error);
                    await renderMembers();
                  }
                }
                role.onchange = () => {
                  if (confirm("确认调整「" + person.name + "」的角色？"))
                    update({ role: role.value });
                  else role.value = person.role;
                };
                grant.onchange = () => update({ can_publish: grant.checked });
                actions.append(
                  role,
                  label,
                  button(
                    "移除",
                    async () => {
                      if (!confirm("移除「" + person.name + "」的团队权限？"))
                        return;
                      try {
                        await apiCall(
                          "DELETE",
                          "/v1/teams/" + captured.id + "/members/" + person.id,
                        );
                        await renderMembers();
                      } catch (error) {
                        errorAt(body, error);
                      }
                    },
                    "danger",
                  ),
                );
                row.append(identity, actions);
                list.append(row);
              });
            } catch (error) {
              errorAt(body, error);
            }
          }
          await renderMembers();
          await renderInvitations();
        });
      }
      function legacyMigration() {
        modal("历史快照迁移", async (body, dialog) => {
          body.append(
            el(
              "p",
              "",
              "旧快照不会自动扩大共享范围。确认后转为个人源文档的实时关联，再由管理员配置汇总；可在个人文档中撤销共享。",
            ),
          );
          try {
            const data = await apiCall(
              "GET",
              "/v1/docs/personal/legacy-shares",
            );
            if (!dialog.isConnected) return;
            if (!data.documents.length)
              body.append(el("p", "", "没有待迁移的旧快照。"));
            data.documents.forEach((item) => {
              const row = el("article", "tw-document-card");
              row.append(
                el("h4", "", item.title),
                el(
                  "p",
                  "tw-status",
                  item.team_name + " · 旧快照第" + item.revision + "版",
                ),
              );
              row.append(
                button(
                  "确认转为实时资料",
                  async () => {
                    try {
                      let sourceRevision = null,
                        useSnapshot = false;
                      if (item.source_document_id) {
                        const source = await apiCall(
                          "GET",
                          "/v1/docs/personal/documents/" +
                            item.source_document_id,
                        ).catch(() => null);
                        if (!source) {
                          if (
                            !confirm(
                              "源文档不可用，是否将旧快照导入你的个人库并授权给「" +
                                item.team_name +
                                "」？",
                            )
                          )
                            return;
                          useSnapshot = true;
                        } else sourceRevision = source.document.revision;
                        if (
                          !useSnapshot &&
                          !confirm(
                            "将源文档第" +
                              sourceRevision +
                              "版及今后保存的版本授权给「" +
                              item.team_name +
                              "」？",
                          )
                        )
                          return;
                      } else if (
                        !confirm(
                          "将此旧快照转入你的个人库，并将最新版本授权给「" +
                            item.team_name +
                            "」？",
                        )
                      )
                        return;
                      await apiCall(
                        "POST",
                        "/v1/teams/" +
                          item.team_id +
                          "/legacy/" +
                          item.id +
                          "/convert",
                        {
                          base_revision: item.revision,
                          source_revision: sourceRevision,
                          use_snapshot: useSnapshot,
                        },
                      );
                      row.replaceChildren(
                        el(
                          "p",
                          "tw-status",
                          "已迁移。可在个人库调整可见范围。",
                        ),
                      );
                    } catch (error) {
                      errorAt(row, error);
                    }
                  },
                  "",
                ),
              );
              body.append(row);
            });
          } catch (error) {
            errorAt(body, error);
          }
        });
      }
      async function loadCollections() {
        if (!team) {
          content.replaceChildren(el("p", "tw-status", "请先选择团队。"));
          return;
        }
        const valid = current("collections");
        try {
          const data = await apiCall("GET", path() + "/collections");
          if (!valid()) return;
          collections = data.collections;
          content.replaceChildren();
          const head = el("div", "tw-collection-head");
          head.append(el("h3", "", admin() ? "知识汇总管理" : "我的知识汇总"));
          if (admin())
            head.append(button("新建汇总", () => collectionForm(), ""));
          content.append(head);
          collections.forEach((item) => {
            const card = el("article", "tw-document-card");
            card.append(
              el("h4", "tw-document-title", item.name),
              el("p", "tw-status", description(item)),
              button("阅读与分析", () => openCollection(item), ""),
            );
            if (admin())
              card.append(button("编辑范围与受众", () => collectionForm(item)));
            content.append(card);
          });
          if (!collections.length)
            content.append(
              el(
                "p",
                "tw-status",
                admin()
                  ? "创建汇总并指定日期、标签、来源成员和可见成员。"
                  : "管理员尚未向你开放知识汇总。",
              ),
            );
        } catch (error) {
          if (valid()) errorAt(content, error);
        }
      }
      function description(item) {
        return (
          (item.date_basis === "created" ? "首次保存" : "最近更新") +
          " · " +
          (item.since || "不限开始") +
          " 至 " +
          (item.until || "不限结束") +
          " · " +
          (item.tags.length
            ? item.tags.join("、") + "（任一匹配）"
            : "全部标签") +
          " · 北京时间"
        );
      }
      function collectionForm(existing) {
        const captured = team;
        modal(existing ? "编辑汇总" : "新建汇总", async (body, dialog) => {
          try {
            const data = await apiCall(
              "GET",
              "/v1/teams/" + captured.id + "/members",
            );
            if (!dialog.isConnected) return;
            const initial = existing || {
              name: "",
              date_basis: "created",
              since: "",
              until: "",
              tags: [],
              member_ids: [],
              audience: "all",
              audience_ids: [],
            };
            const name = field(body, "汇总名称", "text", initial.name);
            const basis = select(
              body,
              "日期口径",
              [
                ["created", "首次保存日期"],
                ["updated", "最近更新日期"],
              ],
              initial.date_basis,
            );
            const since = field(
                body,
                "开始日期（北京时间）",
                "date",
                initial.since,
              ),
              until = field(body, "结束日期（含当天）", "date", initial.until);
            const tags = field(
              body,
              "主题标签（逗号分隔，任一匹配）",
              "text",
              initial.tags.join("，"),
            );
            const members = checkList(
              body,
              "来源成员（不选则全部）",
              data.members,
              initial.member_ids,
            );
            const audience = select(
              body,
              "汇总可见范围",
              [
                ["all", "全体团队成员"],
                ["selected", "指定成员"],
              ],
              initial.audience,
            );
            const people = checkList(
              body,
              "可见成员（仅指定成员模式生效）",
              data.members,
              initial.audience_ids,
            );
            body.append(
              el(
                "p",
                "",
                "范围仅包含作者已授权给团队的最新文档。修改规则后，旧分析将隐藏，需要重新分析。",
              ),
            );
            const save = button(
              "保存汇总",
              async () => {
                save.disabled = true;
                try {
                  await apiCall(
                    existing ? "PUT" : "POST",
                    "/v1/teams/" +
                      captured.id +
                      "/collections" +
                      (existing ? "/" + existing.id : ""),
                    {
                      name: name.value,
                      date_basis: basis.value,
                      since: since.value || null,
                      until: until.value || null,
                      tags: tags.value
                        .split(/[,，]/)
                        .map((t) => t.trim())
                        .filter(Boolean),
                      member_ids: members(),
                      audience: audience.value,
                      audience_ids: people(),
                      base_revision: existing?.revision,
                    },
                  );
                  dialog.close();
                  if (team?.id === captured.id) showSection("collections");
                } catch (error) {
                  errorAt(body, error);
                  save.disabled = false;
                }
              },
              "",
            );
            body.append(save);
          } catch (error) {
            errorAt(body, error);
          }
        });
      }
      async function loadSources(offset = 0) {
        const valid = current("sources");
        try {
          const data = await apiCall(
            "GET",
            path() + "/sources?limit=100&offset=" + offset,
          );
          if (!valid()) return;
          content.replaceChildren(
            el("h3", "", "资料范围"),
            el(
              "p",
              "tw-collection-note",
              "只包含当前成员主动授权的个人文档。管理员通过汇总规则决定哪些资料向哪些成员开放。",
            ),
          );
          content.append(
            el(
              "p",
              "tw-status",
              "共 " +
                data.total +
                " 份授权资料" +
                (data.total > 100
                  ? "，显示第 " +
                    (offset + 1) +
                    "–" +
                    (offset + data.documents.length) +
                    " 份"
                  : ""),
            ),
          );
          data.documents.forEach((doc) => {
            const card = el("article", "tw-document-card");
            card.append(
              el("h4", "tw-document-title", doc.title),
              el(
                "p",
                "tw-status",
                doc.author +
                  " · 第" +
                  doc.revision +
                  "版 · " +
                  (doc.tags || []).join("、"),
              ),
            );
            content.append(card);
          });
          const pages = el("div", "tw-button-group");
          if (offset)
            pages.append(
              button("上一页", () => loadSources(Math.max(0, offset - 100))),
            );
          if (offset + data.documents.length < data.total)
            pages.append(button("下一页", () => loadSources(offset + 100)));
          content.append(pages);
        } catch (error) {
          if (valid()) errorAt(content, error);
        }
      }
      async function openCollection(item) {
        rememberDraft();
        navigation++;
        stop();
        selected = item;
        session = null;
        pending = null;
        documentOffset = 0;
        searchQuery = "";
        section = "collections";
        navUpdate();
        content.replaceChildren();
        const head = el("div", "tw-collection-head");
        head.append(
          el("h3", "", item.name),
          button("返回汇总", () => showSection("collections")),
        );
        if (admin())
          head.append(button("编辑范围与受众", () => collectionForm(item)));
        content.append(head, el("p", "tw-collection-note", description(item)));
        const layout = el("div", "tw-collection-layout"),
          docs = el("section");
        docs.innerHTML =
          '<input class="tw-input" id="tw-doc-search" aria-label="搜索当前汇总" placeholder="搜索当前汇总"><p class="tw-status" id="tw-doc-count"></p><div id="tw-docs-list"></div><div id="tw-doc-pages"></div>';
        const analysis = el("section", "tw-analysis");
        analysis.innerHTML =
          '<h3>汇总分析 Agent</h3><p class="tw-status">帮助你理解当前汇总。对话仅自己可见。</p><div class="tw-button-group"><select class="tw-select" id="tw-session-select" aria-label="分析会话"></select><button class="tw-button secondary" id="tw-new-session">新分析</button></div><div class="tw-analysis-history" id="tw-analysis-history" aria-live="polite"></div><p class="tw-status" id="tw-analysis-status" role="status"></p><textarea class="tw-textarea" id="tw-analysis-input" aria-label="分析问题" placeholder="概括这些资料的主要主题，并比较不同观点"></textarea><div class="tw-button-group"><button class="tw-button" id="tw-analysis-send">开始分析</button><button class="tw-button secondary" id="tw-analysis-stop" hidden>停止</button></div>';
        layout.append(docs, analysis);
        content.append(layout);
        input = analysis.querySelector("textarea");
        input.value = drafts.get(team.id + ":" + selected.id) || "";
        thread = analysis.querySelector("#tw-analysis-history");
        status = analysis.querySelector("#tw-analysis-status");
        send = analysis.querySelector("#tw-analysis-send");
        sessionSelect = analysis.querySelector("select");
        send.onclick = analyze;
        analysis.querySelector("#tw-analysis-stop").onclick = () => {
          stop();
          status.textContent = "分析已停止，问题已保留。";
        };
        sessionSelect.onchange = () => {
          navigation++;
          stop();
          pending = null;
          session = sessionSelect.value || null;
          thread.replaceChildren();
          loadHistory();
        };
        analysis.querySelector("#tw-new-session").onclick = () => {
          navigation++;
          stop();
          session = null;
          pending = null;
          thread.replaceChildren();
          status.textContent = "";
          sessionSelect.value = "";
        };
        const search = docs.querySelector("input");
        let timer;
        search.oninput = () => {
          clearTimeout(timer);
          timer = setTimeout(() => {
            searchQuery = search.value;
            documentOffset = 0;
            loadDocuments();
          }, 220);
        };
        await loadDocuments();
        await loadSessions();
      }
      async function loadDocuments() {
        if (!selected) return;
        const valid = current("documents");
        const captured = cp();
        try {
          const [data, stats, favorites] = await Promise.all([
            apiCall(
              "GET",
              captured +
                "/documents?offset=" +
                documentOffset +
                "&q=" +
                encodeURIComponent(searchQuery),
            ),
            apiCall("GET", captured + "/statistics"),
            apiCall("GET", captured + "/favorites"),
          ]);
          if (!valid()) return;
          const list = content.querySelector("#tw-docs-list");
          if (!list) return;
          list.replaceChildren();
          content.querySelector("#tw-doc-count").textContent =
            "匹配 " +
            data.total +
            " 份 · 汇总共 " +
            stats.documents +
            " 份 / " +
            stats.authors +
            " 位作者";
          data.documents.forEach((doc) => {
            const card = el("article", "tw-document-card");
            card.append(
              el("h4", "tw-document-title", doc.title),
              el(
                "p",
                "tw-status",
                doc.author +
                  " · 第" +
                  doc.revision +
                  "版 · " +
                  formatDate(doc.updated_at),
              ),
              el("p", "", doc.summary),
              button("阅读", () => readDocument(doc.id, captured), ""),
            );
            let saved = favorites.document_ids.includes(doc.id);
            const favorite = button(saved ? "已收藏" : "收藏", async () => {
              favorite.disabled = true;
              try {
                await apiCall(
                  saved ? "DELETE" : "PUT",
                  captured + "/documents/" + doc.id + "/favorite",
                );
                saved = !saved;
                favorite.textContent = saved ? "已收藏" : "收藏";
              } catch (error) {
                errorAt(card, error);
              } finally {
                favorite.disabled = false;
              }
            });
            card.append(favorite);
            list.append(card);
          });
          if (!data.documents.length)
            list.append(el("p", "tw-status", "当前汇总没有符合条件的资料。"));
          const pages = content.querySelector("#tw-doc-pages");
          pages.replaceChildren();
          if (documentOffset)
            pages.append(
              button("上一页", () => {
                documentOffset = Math.max(0, documentOffset - 50);
                loadDocuments();
              }),
            );
          if (data.next_offset !== null)
            pages.append(
              button("下一页", () => {
                documentOffset = data.next_offset;
                loadDocuments();
              }),
            );
        } catch (error) {
          if (valid()) {
            stop();
            content.replaceChildren();
            errorAt(content, error);
          }
        }
      }
      function readDocument(id, captured = cp()) {
        const sourceDialog = modal("阅读来源", async (body, dialog) => {
          try {
            const doc = await apiCall("GET", captured + "/documents/" + id);
            if (!dialog.isConnected) return;
            body.append(
              el("h4", "", doc.title),
              el("p", "tw-status", doc.author + " · 第" + doc.revision + "版"),
              el("div", "tw-doc-text", doc.body),
            );
          } catch (error) {
            errorAt(body, error);
          }
        });
        sourceDialogs.add(sourceDialog);
        sourceDialog.addEventListener("close", () =>
          sourceDialogs.delete(sourceDialog),
        );
      }
      async function loadSessions() {
        const valid = current("sessions");
        try {
          const data = await apiCall("GET", cp() + "/sessions");
          if (!valid() || !sessionSelect?.isConnected) return;
          sessionSelect.replaceChildren(new Option("新分析", ""));
          data.sessions.forEach((item) =>
            sessionSelect.add(new Option(item.title, item.id)),
          );
          if (!session && data.sessions.length) session = data.sessions[0].id;
          sessionSelect.value = session || "";
          await loadHistory();
        } catch (error) {
          if (valid()) errorAt(thread, error);
        }
      }
      function sourcesFor(parent, sources) {
        const row = el("div", "tw-analysis-sources");
        sources.forEach((source) =>
          row.append(
            button(
              source.title +
                " · " +
                source.author +
                " · 第" +
                source.revision +
                "版",
              () => readDocument(source.id),
              "secondary tw-button-small",
            ),
          ),
        );
        parent.append(row);
      }
      async function loadHistory() {
        if (!session || !selected) return;
        const valid = current("history");
        try {
          const data = await apiCall("GET", cp() + "/sessions/" + session);
          if (!valid() || !thread?.isConnected) return;
          if (stream) {
            if (!data.turns.some((turn) => turn.hidden || turn.stale)) return;
            stop();
            status.textContent = "资料已更新，已停止本轮分析，可重新提问。";
          }
          thread.replaceChildren();
          data.turns.forEach((turn) => {
            if (turn.hidden)
              thread.append(
                el("div", "tw-analysis-message hidden-turn", turn.message),
              );
            else {
              thread.append(
                el("div", "tw-analysis-message user", turn.question),
                el("div", "tw-analysis-message", turn.answer),
              );
              if (turn.stale)
                thread.append(
                  el(
                    "p",
                    "tw-status",
                    "来源有新版本，此回答基于历史版本，可重新分析。",
                  ),
                );
              sourcesFor(thread, turn.sources);
            }
          });
        } catch (error) {
          if (valid()) {
            thread?.replaceChildren();
            errorAt(thread, error);
          }
        }
      }
      async function analyze() {
        if (!input.value.trim() || stream) return;
        const valid = current("analysis"),
          text = input.value.trim();
        const controller = new AbortController();
        stream = controller;
        if (
          !pending ||
          pending.message !== text ||
          pending.session_id !== session
        )
          pending = {
            message: text,
            session_id: session,
            turn_id: crypto.randomUUID().replaceAll("-", ""),
          };
        const requestBody = { ...pending };
        send.disabled = true;
        input.disabled = true;
        const stopButton = content.querySelector("#tw-analysis-stop");
        stopButton.hidden = false;
        thread.append(el("div", "tw-analysis-message user", text));
        const answer = el("div", "tw-analysis-message", "");
        thread.append(answer);
        liveDraft = answer;
        status.textContent = "正在准备当前汇总…";
        let complete = false;
        try {
          const response = await fetch(cp() + "/chat/stream", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(requestBody),
            signal: controller.signal,
          });
          if (!response.ok) {
            const data = await response.json();
            throw new Error(data.error?.message || "分析失败");
          }
          const reader = response.body.getReader(),
            decoder = new TextDecoder();
          let buffer = "";
          while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            if (!valid()) return;
            buffer += decoder.decode(value, { stream: true });
            let end;
            while ((end = buffer.indexOf("\n\n")) >= 0) {
              const frame = buffer.slice(0, end);
              buffer = buffer.slice(end + 2);
              let event = "message",
                payload = "";
              for (const line of frame.split("\n")) {
                if (line.startsWith("event:")) event = line.slice(6).trim();
                if (line.startsWith("data:")) payload += line.slice(5).trim();
              }
              if (!payload) continue;
              const data = JSON.parse(payload);
              if (event === "session") {
                session = data.session_id;
                pending.session_id = session;
              }
              if (event === "tool_call")
                status.textContent =
                  data.tool === "collection_read"
                    ? "正在阅读来源文档…"
                    : "正在检索当前汇总…";
              if (event === "answer_delta")
                answer.textContent += data.delta || "";
              if (event === "answer" && !answer.textContent)
                answer.textContent = data.content || data.answer || "";
              if (event === "result") {
                const result = data.result;
                answer.textContent = result.answer;
                status.textContent = result.coverage
                  ? "匹配 " +
                    result.coverage.matched +
                    " 份，检索到 " +
                    result.coverage.listed +
                    " 份，读取 " +
                    result.coverage.read +
                    " 份正文，完整覆盖 " +
                    (result.coverage.fully_read ?? 0) +
                    " 份。"
                  : result.stale
                    ? "已恢复历史结果，来源有新版本，请重新分析。"
                    : "已恢复上一轮结果。";
                sourcesFor(thread, result.sources || []);
                complete = true;
                liveDraft = null;
                pending = null;
                input.value = "";
                drafts.delete(team.id + ":" + selected.id);
              }
              if (event === "scope_changed") {
                answer.textContent = "";
                thread.replaceChildren(
                  el("p", "tw-status", "资料或权限已变化，本轮分析已隐藏。"),
                );
                throw new Error(data.message);
              }
              if (event === "error")
                throw new Error(data.error?.message || "分析未完成");
            }
          }
          if (!complete) throw new Error("分析未完成，可重试。");
        } catch (error) {
          if (valid()) {
            if (!complete) answer.textContent = "";
            status.textContent =
              error.name === "AbortError"
                ? "分析已停止，问题已保留。"
                : error.message;
          }
        } finally {
          if (valid()) {
            stream = null;
            liveDraft = null;
            send.disabled = false;
            input.disabled = false;
            stopButton.hidden = true;
            thread.scrollTop = thread.scrollHeight;
            if (complete) {
              const data = await apiCall("GET", cp() + "/sessions").catch(
                () => null,
              );
              if (valid() && data) {
                sessionSelect.replaceChildren(new Option("新分析", ""));
                data.sessions.forEach((item) =>
                  sessionSelect.add(new Option(item.title, item.id)),
                );
                sessionSelect.value = session;
              }
            }
          }
        }
      }
      return {
        async open() {
          if (!panel.hidden) return;
          panel.hidden = false;
          options.onOpen?.();
          section = "teams";
          navUpdate();
          await loadTeams();
        },
        close,
        dialog: panel,
      };
    },
  };
})();
