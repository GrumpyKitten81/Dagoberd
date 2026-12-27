import { el, notify } from './dom.js';
import { msg } from './i18n.js';
import { api } from './store.js';

export const stages = ['import', 'rule', 'history', 'hint', 'llm'];
export const label = (key) => msg(key.includes('.') ? key : 'wb.' + key);
export const bar = (...children) => el('div', { className: 'toolbar' }, children);
export const field = (key, control) => el('label', {}, [label(key), ' ', control]);
export const check = (checked) => el('input', { type: 'checkbox', checked });
export const request = (path, body, method = 'POST') =>
  api('/classification/' + path, { method, body: JSON.stringify(body) });
export const select = (options, value) =>
  el(
    'select',
    {},
    options.map(([id, text]) => el('option', { value: id, selected: id === value }, text)),
  );
export const button = (text, fn, options = {}) =>
  el(
    'button',
    {
      type: 'button',
      ...options,
      onclick: async (event) => {
        const target = event.currentTarget;
        target.disabled = true;
        try {
          await fn();
        } catch (error) {
          notify(error.message, 'error');
        } finally {
          target.disabled = false;
        }
      },
    },
    text,
  );
export const table = (keys, rows) =>
  el(
    'div',
    { className: 'table-wrap' },
    el('table', { className: 'ui-table wb-table' }, [
      el(
        'thead',
        {},
        el(
          'tr',
          {},
          keys.map((k) => el('th', {}, k ? label(k) : '')),
        ),
      ),
      el(
        'tbody',
        {},
        rows.map((row) =>
          el(
            'tr',
            {},
            row.map((v) => el('td', {}, v)),
          ),
        ),
      ),
    ]),
  );
export function pages(rows, draw) {
  if (rows.length <= 50) return draw(rows);
  const box = el('div');
  let page = 0;
  const refresh = () => {
    const start = page * 50;
    box.replaceChildren(
      bar(
        button(
          '‹',
          () => {
            page--;
            refresh();
          },
          { disabled: !page },
        ),
        `${rows.length ? start + 1 : 0}–${Math.min(start + 50, rows.length)} / ${rows.length}`,
        button(
          '›',
          () => {
            page++;
            refresh();
          },
          { disabled: start + 50 >= rows.length },
        ),
      ),
      draw(rows.slice(start, start + 50)),
    );
  };
  refresh();
  return box;
}
