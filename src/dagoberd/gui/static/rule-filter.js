import { append, clear, el } from './dom.js';
import { bind, joinMessages, msg } from './i18n.js';

const prefix = '(?filter)';
const fields = {
  purpose: 'ui.purpose', counterparty: 'ui.counterparty', reference: 'ui.reference',
  merchant: 'ui.merchant', amount: 'ui.amount', currency: 'rule.currency',
  booking_date: 'ui.date', valuta_date: 'rule.valuta', booking_status: 'ui.status', note: 'ui.note',
};
const operators = field => field === 'amount' ? ['eq', 'lt', 'gt'] : ['contains', 'eq', 'wildcard'];

export function describeFilter(pattern) {
  if (!pattern?.startsWith(prefix)) return pattern || '—';
  function describe(node) {
    const content = node.children
      ? joinMessages(['(', ...node.children.flatMap((child, i) =>
        i ? [' ', msg(`rule.${node.op}`), ' ', describe(child)] : [describe(child)]), ')'])
      : joinMessages([msg(fields[node.field]), msg(`rule.${node.op}`), node.value], ' ');
    return node.not ? joinMessages([msg('rule.not'), content], ' ') : content;
  }
  return describe(JSON.parse(pattern.slice(prefix.length)));
}

function options(codes, selected) {
  return codes.map(code => el('option', { value: code, selected: code === selected }, msg(fields[code] || 'rule.' + code)));
}

function filterNode(node, depth = 0) {
  const panel = el('div', { className: 'rule-node' });
  const button = (key, onclick) => el('button', { type: 'button', onclick }, msg(key));
  const negate = el('input', { type: 'checkbox', checked: !!node.not });
  const bar = el('div', { className: 'rule-row' }, el('label', {}, [negate, msg('rule.not')]));
  append(panel, bar);
  const op = el('select', { ariaLabel: msg('rule.operator') });
  const read = () => ({ op: op.value, not: negate.checked });
  if (node.children) {
    append(op, ...options(['and', 'or'], node.op));
    const children = el('div', { className: 'rule-children' });
    const add = child => append(children, filterNode(child, depth + 1));
    append(bar, op, button('rule.condition', () => add({})));
    if (depth < 7) append(bar, button('rule.group', () => add({ op: 'and', children: [{}] })));
    node.children.forEach(add);
    append(panel, children);
    panel.read = () => ({ ...read(), children: Array.from(children.children, child => child.read()) });
  } else {
    const field = el('select', { ariaLabel: msg('rule.field') }, options(Object.keys(fields), node.field));
    const value = el('input', { ariaLabel: msg('ui.pattern'), value: node.value || '', required: true });
    const update = () => {
      bind(value, 'placeholder', field.value === 'amount' ? '-12,50' :
        field.value.endsWith('_date') ? 'YYYY-MM-DD' : op.value === 'wildcard' ? '*abc?*' : msg('ui.pattern'));
    };
    const reset = () => {
      append(clear(op), ...options(operators(field.value), node.op));
      update();
    };
    field.onchange = reset;
    op.onchange = update;
    reset();
    append(bar, field, op, value);
    panel.read = () => ({ ...read(), field: field.value, value: value.value.trim() });
  }
  if (depth) append(bar, button('ui.remove', () => panel.remove()));
  return panel;
}

export function ruleFilter(pattern, hint) {
  const structured = pattern?.startsWith(prefix);
  const tree = filterNode(structured ? JSON.parse(pattern.slice(prefix.length)) : { op: 'and', children: [{}] });
  const mode = el('select', { ariaLabel: msg('ui.pattern') },
    options(['filter', 'regex'], structured || (!pattern && !hint) ? 'filter' : 'regex'));
  const regex = el('input', { value: structured ? '' : pattern || '', ariaLabel: msg('rule.regex') });
  const builder = el('div', {}, [tree, el('small', {}, msg('rule.help'))]);
  const sync = () => {
    regex.hidden = mode.value !== 'regex';
    builder.hidden = !regex.hidden;
    builder.querySelectorAll('input,select,button').forEach(control => { control.disabled = builder.hidden; });
  };
  mode.onchange = sync;
  sync();
  const root = el('section', { className: 'rule-filter' }, [
    el('label', {}, [msg('ui.pattern'), mode]), regex, builder,
  ]);
  root.pattern = () => {
    if (!builder.hidden) {
      if ([...tree.querySelectorAll('.rule-children')].some(group => !group.childElementCount)) {
        throw new Error(msg('rule.empty'));
      }
      const invalid = [...tree.querySelectorAll('input[required]')].find(input => !input.value.trim());
      if (invalid) {
        invalid.focus();
        throw new Error(msg('rule.empty'));
      }
      return prefix + JSON.stringify(tree.read());
    }
    if (!regex.value.trim() && !hint) throw new Error(msg('rule.empty'));
    return regex.value.trim() || null;
  };
  return root;
}
