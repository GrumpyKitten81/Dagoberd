import { append, dialog, el } from './dom.js';
import { msg } from './i18n.js';
import { bar, button, check, field, label, request, stages, table } from './workbench-controls.js';

export function stageFields(content, accounts, changes, stage) {
  const first = accounts[0];
  const mixed = (fn) => accounts.some((a) => fn(a) !== fn(first));
  const toggle = (key, fn, set) => {
    const box = check(fn(first));
    box.indeterminate = mixed(fn);
    box.onchange = () => set(box.checked);
    return el('label', {}, [box, label(key)]);
  };
  const minimum = el('input', {
    type: 'number',
    min: 2,
    max: 1000,
    value: mixed((a) => a.settings.minimum) ? '' : first.settings.minimum,
  });
  minimum.oninput = () => {
    changes.settings.minimum = Number(minimum.value);
  };
  const instruction = el('textarea', {
    value: mixed((a) => a.settings.instruction) ? '' : first.settings.instruction,
    maxLength: 2000,
    rows: 3,
  });
  instruction.oninput = () => {
    changes.settings.instruction = instruction.value;
  };
  append(
    content,
    bar(
      ...(stage ? [stage] : stages).map((s) =>
        toggle(
          stage ? 'stageEnabled' : s,
          (a) => a.stages[s],
          (v) => {
            if (s === 'import') changes.settings.import_enabled = v;
            else changes.stages[s] = v;
          },
        ),
      ),
    ),
  );
  if (!stage || stage === 'history')
    append(
      content,
      el('h4', {}, label('history')),
      el('p', {}, msg('rule.history')),
      bar(
        ...['exact', 'template', 'merchant', 'counterparty'].map((k) =>
          toggle(
            k,
            (a) => a.settings[k],
            (v) => {
              changes.settings[k] = v;
            },
          ),
        ),
      ),
      field('minimum', minimum),
    );
  if (!stage || stage === 'llm')
    append(
      content,
      el('h4', {}, label('llm')),
      toggle(
        'useKnowledge',
        (a) => a.stages.hint,
        (v) => (changes.stages.hint = v),
      ),
      field('instruction', instruction),
    );
}

export function configureStage(ctx, stage) {
  const accounts = ctx.selected;
  const changes = { stages: {}, settings: {} };
  const content = el('div', { className: 'wb-stage-settings' }, [
    el('strong', {}, ctx.names(ctx.ids)),
    el('p', {}, label(stage + 'Purpose')),
  ]);
  if (accounts.length > 1)
    append(
      content,
      el('details', {}, [
        el('summary', {}, label('stageAccounts')),
        table(
          ['ui.account', 'ui.status'],
          accounts.map((a) => [a.name, label(a.stages[stage] ? 'on' : 'off')]),
        ),
      ]),
    );
  stageFields(content, accounts, changes, stage);
  const node = dialog([label('configureStage'), ' · ', label(stage)], content, [
    button(
      msg('ui.save'),
      async () => {
        if (Object.keys(changes.stages).length || Object.keys(changes.settings).length) {
          await save(accounts, changes);
          node.close();
          await ctx.reload();
        } else node.close();
      },
      { className: 'primary' },
    ),
  ]);
}

export function save(accounts, changes) {
  return request('settings', { ...changes, versions: Object.fromEntries(accounts.map((a) => [a.id, a.token])) }, 'PUT');
}

export function stageBlock(ctx, kind, count, open, simulate, onChange) {
  const active = ctx.selected.filter((a) => a.stages[kind]).length;
  const unavailable = (kind === 'llm' && !ctx.llm.enabled) || (kind === 'import' && !Object.keys(ctx.imports).length);
  const status =
    active && unavailable
      ? label('unavailable')
      : ctx.ids.length === 1
        ? label(active ? 'on' : 'off')
        : msg('wb.coverage', { active, total: ctx.ids.length });
  const content = el('div', { id: 'stage-' + kind, className: 'wb-stage-body', hidden: !open });
  const toggle = el(
    'button',
    {
      type: 'button',
      className: 'wb-stage-toggle',
      'aria-controls': content.id,
      'aria-expanded': String(open),
      onclick: () => expand(content.hidden),
    },
    [
      el('span', { className: 'wb-step' }, String(stages.indexOf(kind))),
      el('span', {}, [label(kind + 'Title'), count !== null ? ' (' + count + ')' : '']),
      el('span', { className: 'wb-chevron', 'aria-hidden': 'true' }, '›'),
    ],
  );
  function expand(value) {
    toggle.setAttribute('aria-expanded', String(value));
    content.hidden = !value;
    onChange(value);
  }
  const section = el('section', { className: 'wb-section', dataset: { stage: kind }, ariaLabel: label(kind) }, [
    el('div', { className: 'wb-stage-head' }, [
      el('div', { className: 'wb-stage-heading' }, [
        el('h3', {}, toggle),
        el('span', { className: 'wb-state' + (active && !unavailable ? ' enabled' : '') }, status),
      ]),
      el('p', {}, label(kind + 'Purpose')),
      el('div', { className: 'wb-stage-tools' }, [
        button(label('configureStage'), () => configureStage(ctx, kind)),
        button(label('testStage'), simulate),
      ]),
    ]),
    content,
  ]);
  return { section, content, expanded: () => !content.hidden, expand };
}
