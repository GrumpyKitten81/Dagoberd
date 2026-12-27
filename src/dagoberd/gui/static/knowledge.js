import { append, clear, dialog, el } from './dom.js';
import { api, state } from './store.js';
import { builtinLabel, msg } from './i18n.js';
import { save } from './classifier-stages.js';
import { bar, button, check, field, label, request, select } from './workbench-controls.js';

function scopeName(item) {
  if (item.account_id) return [msg('ui.account'), ' · ', item.accountName];
  if (item.profile_code)
    return [
      msg('ui.profile'),
      ' · ',
      builtinLabel(item.profile_code, state.metadata.profile_names?.[item.profile_code] || item.profile_code),
    ];
  return label('general');
}

function edit(ctx, target, item = {}) {
  const title = el('input', { value: item.title || '' });
  const text = el('textarea', { rows: 6, value: item.text || '', placeholder: label('example') });
  const active = check(item.active ?? true);
  const limited = check(!!(item.valid_from || item.valid_to));
  const start = el('input', { type: 'date', value: item.valid_from || '' });
  const end = el('input', { type: 'date', value: item.valid_to || '' });
  const range = bar(field('validFrom', start), field('validTo', end));
  range.hidden = !limited.checked;
  limited.onchange = () => (range.hidden = !limited.checked);
  const error = el('span', { role: 'alert' });
  const instruction = item.instruction;
  const node = dialog(
    label('knowledge'),
    el('div', { className: 'wb-knowledge-editor' }, [
      el('strong', {}, scopeName(target)),
      el('small', {}, target.help),
      item.legacyScope && el('strong', {}, [label('legacyScope'), ' · ', ctx.names(Object.keys(item.effective))]),
      !instruction && field('contextTitle', title),
      field('ui.text', text),
      el('small', {}, msg('wb.contextLimit', { limit: ctx.context_limit })),
      !instruction && bar(field('ui.active', active), field('limitDates', limited)),
      !instruction && range,
      error,
    ]),
    [
      button(
        msg('ui.save'),
        async () => {
          if (instruction) await save(ctx.selected, { settings: { instruction: text.value.trim() } });
          else {
            const valid_from = (limited.checked && start.value) || null;
            const valid_to = (limited.checked && end.value) || null;
            if (
              !text.value.trim() ||
              (limited.checked && ((!valid_from && !valid_to) || (valid_from && valid_to && valid_from > valid_to)))
            ) {
              append(clear(error), label('invalidContext'));
              return;
            }
            const data = {
              title: title.value.trim(),
              text: text.value.trim(),
              active: active.checked,
              valid_from,
              valid_to,
            };
            if (item.id) data.expected_version = item.version;
            else
              Object.assign(data, { account_id: target.account_id || null, profile_code: target.profile_code || null });
            await api(item.id ? '/hints/' + item.id : '/hints', {
              method: item.id ? 'PATCH' : 'POST',
              body: JSON.stringify(data),
            });
          }
          node.close();
          await ctx.reload();
        },
        { className: 'primary' },
      ),
    ],
  );
}

export function copyAccount(ctx, fn, profile) {
  const accounts = ctx.accounts.filter(
    (a) => a.enabled && a.id !== ctx.ids[0] && (!profile || a.profiles.includes(profile)),
  );
  const target = select(accounts.map((a) => [a.id, a.name]));
  const node = dialog(
    label('copyAccount'),
    accounts.length ? field('ui.account', target) : el('p', {}, label('noTarget')),
    accounts.length
      ? [
          button(label('copy'), () => {
            node.close();
            fn(accounts.find((a) => a.id === target.value));
          }),
        ]
      : [],
  );
}

export function knowledge(root, ctx) {
  const a = ctx.selected[0];
  const profile = ctx.profile.value;
  const targets = [
    { key: 'general', help: label('generalHelp') },
    { key: 'account', account_id: a.id, accountName: a.name, help: label('accountHelp') },
    { key: 'profile', profile_code: profile, help: label('profileScopeHelp') },
  ];
  const date = new Date();
  const day = el('input', {
    type: 'date',
    required: true,
    value:
      ctx.knowledgeView.day || new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10),
  });
  const output = el('div', { role: 'status' });
  const search = el('input', { type: 'search', placeholder: msg('ui.search'), ariaLabel: msg('ui.search') });
  const sections = el('div', { className: 'wb-knowledge-list' });
  const items = ctx.items
    .filter((i) => i.kind === 'hint' && a.id in i.effective && (!i.profile_code || i.profile_code === profile))
    .map((i) => ({ ...i, legacyScope: !!(i.profile_code && (i.account_id || i.scope.group || i.scope.accounts)) }));
  if (a.settings.instruction)
    items.unshift({
      instruction: true,
      account_id: a.id,
      title: label('instruction'),
      text: a.settings.instruction,
      active: true,
    });
  const expanded = (ctx.knowledgeView.expanded ??= new Set(['profile']));
  function row(item, target) {
    const valid = (!item.valid_from || day.value >= item.valid_from) && (!item.valid_to || day.value <= item.valid_to);
    const reason = item.instruction ? (a.stages.llm ? 'active' : 'disabled') : item.effective[a.id];
    const duplicate = { ...item, id: null, active: false, legacyScope: false };
    return el('article', { className: 'wb-fact' }, [
      el('div', {}, [
        item.title && el('strong', {}, item.title),
        el(
          'small',
          {},
          [
            label(reason === 'active' && !valid ? 'outsideDate' : reason),
            ' · ',
            item.valid_from || item.valid_to
              ? [item.valid_from || '…', ' – ', item.valid_to || '…']
              : label('unlimited'),
          ].flat(),
        ),
        item.legacyScope && el('small', {}, [label('legacyScope'), ' · ', ctx.names(Object.keys(item.effective))]),
        el('div', { className: 'wb-knowledge-text' }, item.text),
      ]),
      bar(
        button(msg('ui.edit'), () => edit(ctx, target, item)),
        target.account_id &&
          !item.instruction &&
          button(label('copyAccount'), () =>
            copyAccount(ctx, (dest) =>
              edit(ctx, { ...target, account_id: dest.id, accountName: dest.name }, duplicate),
            ),
          ),
        !item.instruction &&
          button(msg('ui.delete'), async () => {
            if (
              !confirm(
                [
                  msg('ui.delete_entry'),
                  item.title || item.text,
                  target.help,
                  ctx.names(Object.keys(item.effective)),
                ].join('\n'),
              )
            )
              return;
            await api('/hints/' + item.id + '?expected_version=' + item.version, { method: 'DELETE' });
            await ctx.reload();
          }),
      ),
    ]);
  }
  function render() {
    clear(sections);
    for (const target of targets) {
      const rows = items.filter(
        (i) =>
          (i.profile_code ? 'profile' : i.account_id ? 'account' : 'general') === target.key &&
          [i.title, i.text].join(' ').toLowerCase().includes(search.value.trim().toLowerCase()),
      );
      const details = el('details', { open: search.value ? !!rows.length : expanded.has(target.key) }, [
        el('summary', {}, [el('strong', {}, scopeName(target)), ' · ' + rows.length, el('small', {}, target.help)]),
        ...rows.map((i) => row(i, target)),
        button(label('addKnowledge'), () => edit(ctx, target)),
      ]);
      details.ontoggle = () => {
        if (!search.value && details.isConnected) details.open ? expanded.add(target.key) : expanded.delete(target.key);
      };
      append(sections, details);
    }
  }
  search.oninput = render;
  day.oninput = () => {
    ctx.knowledgeView.day = day.value;
    clear(output);
    render();
  };
  const preview = button(label('checkContext'), async () => {
    if (!day.reportValidity()) return;
    const booking_date = day.value;
    const result = await request('context', { account_id: a.id, profile_code: profile, booking_date });
    if (booking_date !== day.value) return;
    output.replaceChildren(
      ...(result.texts.length
        ? result.texts.map((t) => el('p', { className: 'wb-knowledge-text' }, t))
        : [el('p', {}, label(result.available ? 'noContext' : 'disabled'))]),
    );
  });
  append(
    root,
    el('div', { className: 'wb-list-head' }, [el('p', {}, label('knowledgeHelp')), search]),
    !a.stages.llm && el('p', {}, label('disabled')),
    !a.stages.hint && el('p', {}, label('knowledgeOff')),
    el('section', { className: 'wb-context-check' }, [
      el('strong', {}, label('checkHelp')),
      bar(
        field('bookingDate', day),
        preview,
        button(label('testStage'), () => ctx.show('simulation', { types: ['llm'] })),
      ),
      output,
    ]),
    sections,
  );
  render();
}
