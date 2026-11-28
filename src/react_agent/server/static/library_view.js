/* Shared document organization for personal and team workspaces. */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.LibraryView = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function defaults() {
    return {groupBy: 'date', tags: [], since: '', until: '', memberId: '', groupName: ''};
  }

  function tagKey(value) {
    return String(value || '').normalize('NFKC').trim().toLocaleLowerCase();
  }

  function normalize(raw) {
    const input = raw && typeof raw === 'object' ? raw : {};
    const result = {...defaults(), ...input};
    result.groupBy = input.groupBy === 'tags' ? 'tags' : 'date';
    const tags = Array.isArray(input.tags) ? input.tags : [];
    result.tags = [...new Map(tags.filter(tag => typeof tag === 'string' && tag.trim())
      .map(tag => [tagKey(tag), tag.trim()])).values()];
    for (const field of ['since', 'until']) {
      result[field] = /^\d{4}-\d{2}-\d{2}$/.test(input[field] || '') ? input[field] : '';
    }
    result.memberId = typeof input.memberId === 'string' ? input.memberId : '';
    result.groupName = typeof input.groupName === 'string' ? input.groupName.trim().slice(0, 60) : '';
    return result;
  }

  function boundary(day, after = false) {
    if (!day) return null;
    const date = new Date(day + 'T00:00:00');
    if (after) date.setDate(date.getDate() + 1);
    return Number.isFinite(date.getTime()) ? date.getTime() : null;
  }

  function requestFilters(view) {
    const state = normalize(view);
    const params = new URLSearchParams();
    state.tags.forEach(tag => params.append('tags', tag));
    const start = boundary(state.since);
    const end = boundary(state.until, true);
    if (start !== null) params.set('since', new Date(start).toISOString());
    if (end !== null) params.set('until', new Date(end).toISOString());
    if (state.memberId) params.set('member_id', state.memberId);
    return params;
  }

  function organize(documents, view) {
    const state = normalize(view);
    const start = boundary(state.since);
    const end = boundary(state.until, true);
    const selected = new Set(state.tags.map(tagKey));
    const timestamp = doc => Date.parse(doc.updated_at || doc.ingested_at || '') || 0;
    const filtered = documents.filter(doc => {
      const time = timestamp(doc);
      return (start === null || time >= start) && (end === null || time < end)
        && (!state.memberId || doc.owner_id === state.memberId)
        && (!selected.size || (doc.tags || []).some(tag => selected.has(tagKey(tag))));
    }).slice().sort((a, b) => timestamp(b) - timestamp(a) || String(a.id).localeCompare(String(b.id)));
    const groups = new Map();
    for (const doc of filtered) {
      let labels;
      if (state.groupBy === 'tags') {
        labels = selected.size
          ? [state.groupName || state.tags.join(' · ')]
          : [...new Set((doc.tags || []).map(tag => String(tag).trim()).filter(Boolean))];
        if (!labels.length) labels = ['未添加标签'];
      } else {
        labels = timestamp(doc) ? [new Date(timestamp(doc)).toLocaleDateString('zh-CN',
          {year: 'numeric', month: 'long', day: 'numeric'})] : ['日期未知'];
      }
      for (const label of labels) {
        if (!groups.has(label)) groups.set(label, []);
        groups.get(label).push(doc);
      }
    }
    let entries = [...groups].map(([label, items]) => ({label, documents: items}));
    if (state.groupBy === 'tags') entries.sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'));
    return {documents: filtered, groups: entries};
  }

  function active(state) {
    return !!(state.tags.length || state.since || state.until || state.memberId);
  }

  function create(container, {scope = '', onChange, members = false} = {}) {
    const element = (tag, className, text) => {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text) node.textContent = text;
      return node;
    };
    let state = defaults();
    let storageKey;
    let catalog = [];
    const controls = element('div', 'library-view');
    const row = element('div', 'library-view-row');
    const mode = element('select', 'library-view-select');
    mode.setAttribute('aria-label', '文档整理方式');
    mode.add(new Option('按时间整理', 'date'));
    mode.add(new Option('按标签整理', 'tags'));
    const filters = element('details', 'library-filters');
    const summary = element('summary', 'library-filter-trigger', '筛选');
    const body = element('div', 'library-filter-body');
    const dates = element('div', 'library-date-range');
    function input(labelText, type, parent) {
      const label = element('label', 'library-field', labelText);
      const control = element('input');
      control.type = type;
      label.appendChild(control);
      parent.appendChild(label);
      return control;
    }
    const since = input('开始日期', 'date', dates);
    const until = input('结束日期', 'date', dates);
    const error = element('p', 'library-filter-error');
    error.setAttribute('role', 'status');
    error.hidden = true;
    body.append(dates, error);
    let person;
    if (members) {
      const label = element('label', 'library-field', '发布成员');
      person = element('select');
      person.add(new Option('所有成员', ''));
      label.appendChild(person);
      body.appendChild(label);
    }
    const tagsLabel = element('p', 'library-field-label', '标签，可多选');
    const tagList = element('div', 'library-tag-options');
    const name = input('标签组合名称（可选）', 'text', body);
    name.maxLength = 60;
    const clear = element('button', 'library-filter-clear', '重置整理');
    clear.type = 'button';
    body.append(tagsLabel, tagList, clear);
    filters.append(summary, body);
    row.append(mode, filters);
    const status = element('p', 'library-view-status');
    status.setAttribute('role', 'status');
    controls.append(row, status);
    container.appendChild(controls);

    function renderTags() {
      tagList.replaceChildren();
      for (const tag of catalog) {
        const label = element('label', 'library-tag-option');
        const checkbox = element('input');
        checkbox.type = 'checkbox';
        checkbox.checked = state.tags.some(value => tagKey(value) === tagKey(tag));
        checkbox.addEventListener('change', () => {
          state.tags = state.tags.filter(value => tagKey(value) !== tagKey(tag));
          if (checkbox.checked) state.tags.push(tag);
          change();
        });
        label.append(checkbox, document.createTextNode(tag));
        tagList.appendChild(label);
      }
      if (!catalog.length) tagList.appendChild(element('p', 'library-view-status', '暂无标签'));
    }

    function render() {
      mode.value = state.groupBy;
      since.value = state.since;
      until.value = state.until;
      name.value = state.groupName;
      name.parentElement.hidden = state.groupBy !== 'tags';
      if (person) person.value = state.memberId;
      summary.textContent = active(state) ? '筛选 · 已设置' : '筛选';
      status.textContent = state.tags.length ? state.tags.join('、') + '，任一标签匹配' : '';
      status.hidden = !state.tags.length;
      renderTags();
    }

    function change(renderControls = true) {
      state = normalize(state);
      if (renderControls) render();
      try { localStorage.setItem(storageKey, JSON.stringify(state)); } catch (_) {}
      if (onChange) onChange({...state, tags: [...state.tags]});
    }

    function setScope(value) {
      storageKey = 'work-assistant.library-view:' + value;
      try { state = normalize(JSON.parse(localStorage.getItem(storageKey))); }
      catch (_) { state = defaults(); }
      filters.open = false;
      error.hidden = true;
      catalog = [];
      render();
    }
    mode.addEventListener('change', () => { state.groupBy = mode.value; change(); });
    for (const [field, control] of [['since', since], ['until', until]]) {
      control.addEventListener('change', () => {
        const invalid = since.value && until.value && since.value > until.value;
        error.hidden = !invalid;
        error.textContent = invalid ? '结束日期需晚于或等于开始日期。' : '';
        if (invalid) return;
        state[field] = control.value;
        state.since = since.value;
        state.until = until.value;
        change();
      });
    }
    name.addEventListener('input', () => { state.groupName = name.value; change(false); });
    if (person) person.addEventListener('change', () => { state.memberId = person.value; change(); });
    clear.addEventListener('click', () => { state = defaults(); error.hidden = true; change(); });
    setScope(scope);

    return {
      getState: () => ({...state, tags: [...state.tags]}),
      setScope,
      setCatalog(documents, people = [], explicitTags = []) {
        catalog = [...new Map([...explicitTags, ...documents.flatMap(doc => doc.tags || []), ...state.tags]
          .filter(Boolean).map(tag => [tagKey(tag), tag])).values()]
          .sort((a, b) => a.localeCompare(b, 'zh-CN'));
        if (person) {
          person.replaceChildren(new Option('所有成员', ''));
          people.forEach(member => person.add(new Option(member.name || member.email, member.id)));
        }
        render();
      },
      toggleTag(tag) {
        const exists = state.tags.some(value => tagKey(value) === tagKey(tag));
        state.tags = state.tags.filter(value => tagKey(value) !== tagKey(tag));
        if (!exists) state.tags.push(tag);
        change();
      },
      clear() { state = defaults(); change(); },
    };
  }

  return {defaults, normalize, tagKey, organize, requestFilters, active, create};
});
