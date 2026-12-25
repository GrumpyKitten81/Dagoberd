import { append, clear, el } from './dom.js';
import { builtinLabel, joinMessages, msg } from './i18n.js';
import { state } from './store.js';

export function categories(options, qualified = true) {
  const rows = [];
  for (const [profile, allowed] of Object.entries(options)) {
    const all = new Map((state.metadata.profiles[profile] || allowed).map(item => [item.code, item]));
    const codes = new Set(allowed.map(item => item.code));
    const key = code => profile + ':' + code;
    const name = builtinLabel(profile, state.metadata.profile_names?.[profile] || profile);
    const group = Object.keys(options).length > 1 && allowed.length ? Symbol(profile) : undefined;
    if (group) rows.push({ key: group, label: name, group: true });
    for (const item of allowed) {
      const path = [];
      const seen = new Set();
      let parent;
      for (let node = all.get(item.code) || item; node && !seen.has(node.code); node = all.get(node.parent_code)) {
        seen.add(node.code);
        path.unshift(builtinLabel(node.code, node.name));
        if (!parent && codes.has(node.parent_code)) parent = key(node.parent_code);
      }
      rows.push({
        key: key(item.code), parent: parent || group, profile,
        label: path.length > 1 && !parent ? joinMessages(path, ' › ') : path.at(-1),
        value: qualified ? key(item.code) : item.code,
        path: joinMessages([name, ...path], ' › '),
      });
    }
  }
  return rows;
}

export function choices(values) {
  return values.map(value => Array.isArray(value) ? { value: value[0], label: value[1] } : { value, label: value });
}

function normalize(text) {
  return String(text).toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replaceAll('ß', 'ss').trim();
}

function matches(rows, query) {
  const words = query.split(/\s+/);
  const hits = [];
  for (const row of rows) {
    if (row.group) continue;
    const label = normalize(row.label);
    const text = normalize([label, row.path, row.key, row.value].join(' '));
    if (!words.every(word => text.includes(word))) continue;
    const rank = label === query ? 0 : label.startsWith(query) ? 1 :
      label.split(/\s+/).some(word => word.startsWith(query)) ? 2 : 3;
    hits.push({ row, rank });
  }
  return hits.sort((a, b) => a.rank - b.rank).map(hit => hit.row);
}

let sequence = 0;
export function picker({ title, rows = [], current = '', placeholder = '—', multiple = false,
  allowNew = false, clearable = false, note = false, inline, id = '' }) {
  const trigger = el('button', { type: 'button', className: 'pick-trigger', title, ariaHasPopup: 'dialog', ariaExpanded: 'false' });
  const root = el('span', { className: 'pick', id }, trigger);
  const summary = () => {
    const selected = rows.find(row => row.value === current);
    const label = multiple ? current.join(', ') : selected?.path || selected?.label || current;
    append(clear(trigger), label || placeholder);
  };
  summary();
  Object.defineProperties(root, {
    value: { get: () => current },
    disabled: { set: disabled => { trigger.disabled = disabled; } },
  });
  trigger.onclick = () => root.open();
  root.open = () => {
    if (trigger.disabled || root.querySelector('.pick-panel')) return;
    const listId = 'pick-' + ++sequence;
    const tree = rows.some(row => row.profile);
    const panel = el('div', { popover: 'manual', className: 'pick-panel', role: 'dialog', ariaLabel: title });
    const input = note ? el('textarea', { value: current, rows: 5, maxLength: 2000, ariaLabel: title }) :
      el('input', { type: 'text', autocomplete: 'off', role: 'combobox', ariaExpanded: 'true',
        ariaLabel: title, 'aria-controls': listId, 'aria-haspopup': tree ? 'tree' : 'listbox',
        placeholder: msg('picker.search', { field: title }) });
    const list = el('div', { id: listId, role: tree ? 'tree' : 'listbox', className: 'pick-list',
      ariaLabel: title, ariaMultiSelectable: String(multiple) });
    const chips = el('div', { className: 'pick-chips' });
    const draft = new Set(multiple ? current : []);
    const children = new Map();
    const byKey = new Map(rows.map(row => [row.key, row]));
    const expanded = new Set();
    for (const row of rows) {
      if (!children.has(row.parent)) children.set(row.parent, []);
      children.get(row.parent).push(row);
    }
    const selected = rows.find(row => row.value === current);
    for (let row = selected; row?.parent && !expanded.has(row.parent); row = byKey.get(row.parent)) {
      expanded.add(row.parent);
    }
    let visible = [];
    let index = -1;
    const events = new AbortController();
    const finish = (commit, value, offset = 0, restore = true) => {
      if (events.signal.aborted) return;
      events.abort();
      panel.remove();
      trigger.ariaExpanded = 'false';
      if (commit) {
        current = value;
        summary();
        root.dispatchEvent(new Event('change', { bubbles: true }));
      }
      if (inline) inline(commit, current, offset, restore);
      else if (restore) trigger.focus();
    };
    const apply = () => finish(true, note ? input.value : [...draft]);
    const button = (label, action) => el('button', { type: 'button', onclick: action }, label);
    const footer = el('div', { className: 'pick-actions' });
    if (multiple || note) append(footer, button(msg('ui.apply'), apply));
    append(panel, multiple && chips, input, !note && list, footer);
    append(root, panel);
    panel.showPopover();
    trigger.ariaExpanded = 'true';

    function position() {
      const rect = trigger.getBoundingClientRect();
      const above = rect.top;
      const below = innerHeight - rect.bottom;
      const up = below < 360 && above > below;
      panel.style.left = Math.max(8, Math.min(rect.left, innerWidth - panel.offsetWidth - 8)) + 'px';
      panel.style.maxHeight = Math.max(100, (up ? above : below) - 14) + 'px';
      panel.style.top = up ? 'auto' : rect.bottom + 5 + 'px';
      panel.style.bottom = up ? innerHeight - rect.top + 5 + 'px' : 'auto';
    }
    function highlight(next) {
      list.querySelector('.active')?.classList.remove('active');
      index = next;
      const node = list.children[index];
      if (!node) return input.removeAttribute('aria-activedescendant');
      input.setAttribute('aria-activedescendant', node.id);
      node.classList.add('active');
      node.scrollIntoView({ block: 'nearest' });
    }
    function choose(row) {
      if (!row) return;
      if (row.group) return toggle(row);
      if (!multiple) return finish(true, row.value);
      if (draft.has(row.value)) draft.delete(row.value);
      else draft.add(row.value);
      input.value = '';
      render(row);
      input.focus();
    }
    function toggle(row) {
      if (expanded.has(row.key)) expanded.delete(row.key);
      else expanded.add(row.key);
      render(row);
      input.focus();
    }
    function render(active) {
      if (note) return;
      clear(chips);
      for (const value of draft) {
        const remove = button(value + ' ×', () => choose({ value }));
        remove.className = 'ui-chip';
        append(chips, remove);
      }
      const query = normalize(input.value);
      clear(list);
      visible = [];
      function add(row, level = 1) {
        const branch = tree && !query && row.key && children.has(row.key);
        const open = expanded.has(row.key);
        const checked = multiple ? draft.has(row.value) : row === selected;
        const node = el('div', {
          id: listId + '-' + visible.length, role: tree ? 'treeitem' : 'option',
          'aria-level': tree ? level : null, 'aria-expanded': branch ? String(open) : null,
          'aria-selected': String(checked), dataset: { value: row.value ?? '' },
          onclick: () => choose(row),
        });
        if (tree && !query) {
          node.style.paddingInlineStart = (level - 1) * 16 + 'px';
          append(node, el('span', { className: 'pick-arrow', onclick: branch ? event => {
            event.stopPropagation();
            toggle(row);
          } : null }, branch ? (open ? '▾' : '▸') : ''));
        }
        append(node, el('span', {}, query && row.path ? row.path : row.label),
          checked && ' ✓');
        visible.push(row);
        append(list, node);
        if (branch && open) for (const child of children.get(row.key)) add(child, level + 1);
      }
      for (const row of query ? matches(rows, query) : children.get(undefined) || []) add(row);
      if (clearable && current && !query) add({ key: Symbol(), value: '', label: msg('ui.clear_selection') });
      if (allowNew && query && ![...rows.map(row => row.value), ...draft].some(value => normalize(value) === query)) {
        const value = input.value.trim();
        add({ value, label: msg('picker.create', { value }) });
      }
      if (!visible.length) append(list, el('small', { role: 'status' }, msg('picker.empty')));
      highlight(visible.length ? Math.max(0, visible.indexOf(active)) : -1);
    }
    // Keep focus on the combobox when a pointer selects a non-focusable row.
    list.onmousedown = event => {
      if (event.target !== list) event.preventDefault();
    };
    input.oninput = () => render();
    panel.onkeydown = event => {
      event.stopPropagation();
      if (event.isComposing) return;
      const row = visible[index];
      const key = event.key;
      if (key === 'Escape') finish(false);
      else if (key === 'Tab' && inline) finish(note || multiple, note ? input.value : [...draft], event.shiftKey ? -1 : 1);
      else if (event.target !== input) return;
      else if (key === 'Enter' && note && !event.shiftKey) apply();
      else if (note) return;
      else if (key === 'Enter' && multiple && (event.ctrlKey || event.metaKey)) apply();
      else if (key === 'Enter') choose(row);
      else if (!input.value && (key === 'Home' || key === 'End')) highlight(key === 'Home' ? 0 : visible.length - 1);
      else if (key === 'ArrowDown' || key === 'ArrowUp') {
        highlight(Math.min(visible.length - 1, Math.max(0, index + (key === 'ArrowDown' ? 1 : -1))));
      } else if (tree && row?.key && !input.value && key === 'ArrowRight' && children.has(row.key)) {
        if (expanded.has(row.key)) highlight(index + 1);
        else toggle(row);
      } else if (tree && row && !input.value && key === 'ArrowLeft') {
        if (expanded.has(row.key)) toggle(row);
        else if (row.parent) highlight(visible.indexOf(byKey.get(row.parent)));
      } else return;
      event.preventDefault();
    };
    panel.ondblclick = event => event.stopPropagation();
    panel.onclick = event => { event.stopPropagation(); event.preventDefault(); };
    panel.oninput = event => event.stopPropagation();
    const outside = event => {
      if (event.target.closest?.('#language-switcher, #language-menu')) return;
      if (!root.contains(event.target)) finish(false, undefined, 0, false);
    };
    const options = { capture: true, signal: events.signal };
    document.addEventListener('pointerdown', outside, options);
    document.addEventListener('focusin', outside, options);
    document.addEventListener('dagoberd:language', () => render(visible[index]), options);
    window.addEventListener('resize', position, options);
    window.addEventListener('scroll', event => {
      if (!panel.contains(event.target)) position();
    }, options);
    panel.addEventListener('toggle', () => { if (!panel.isConnected) events.abort(); });
    position();
    input.focus({ preventScroll: true });
    render(selected);
  };
  return root;
}
