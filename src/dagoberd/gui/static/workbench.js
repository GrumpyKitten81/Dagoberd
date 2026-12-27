import { mappingEditor } from './classifier-mappings.js';
import { append, clear, dialog, el, notify } from './dom.js';
import { api, apiUpload, state } from './store.js';
import { builtinLabel, joinMessages, msg } from './i18n.js';
import { describeFilter } from './rule-filter.js';
import { bar, button, check, field, label, pages, request, select, stages, table } from './workbench-controls.js';
import { simulation, runs } from './simulation.js';

export async function workbench(root, tab, tools, filters) {
  const panel = el('section', { className: 'ui-card panel workbench' });
  clear(root).append(panel);
  const [ctx, llm] = await Promise.all([api('/classification/overview'), api('/llm')]);
  const selected = ctx.accounts.filter(
    (a) => a.enabled && (!state.accountIds.length || state.accountIds.includes(a.id)),
  );
  ctx.ids = selected.map((a) => a.id);
  ctx.names = (ids) => ids.map((id) => ctx.accounts.find((a) => a.id === id)?.name || id).join(', ') || '—';
  ctx.selected = selected;
  ctx.llm = llm;
  ctx.tools = tools;
  const account = select([['', label('selectedAccounts')], ...selected.map((a) => [a.id, a.name])], filters.account);
  ctx.reload = (target = tab) => tools.reload(root, target, { account: account.value, profile: profile.value });
  ctx.edit = (kind, item = null) => tools.editItem(item, kind, ctx.profiles, ctx);
  const body = el('div', { role: 'tabpanel', id: 'classifier-panel' });
  const nav = el('div', { className: 'wb-tabs', ariaLabel: msg('ui.classification') });
  nav.setAttribute('role', 'tablist');
  const profile = select(
    [['', msg('ui.all_profiles')], ...ctx.profiles.map((p) => [p, profileName(p)])],
    filters.profile,
  );
  const warning = el('p', { className: 'wb-warning', role: 'status' }, label('profileMissing'));
  ctx.profile = profile;
  const tabs = { overview: matrix, catalogue, simulation, runs };
  ctx.show = (target, options = {}) => {
    tab = target;
    if (options.account !== undefined) account.value = options.account;
    if (options.targets) account.value = options.targets.length === 1 ? options.targets[0] : '';
    if (options.profile !== undefined) profile.value = options.profile;
    ctx.selected = selected.filter((a) => !account.value || a.id === account.value);
    ctx.ids = ctx.selected.map((a) => a.id);
    warning.hidden = !profile.value || ctx.selected.some((a) => a.profiles.includes(profile.value));
    body.setAttribute('aria-labelledby', 'wb-' + tab);
    for (const node of nav.children) {
      node.setAttribute('aria-selected', String(node.dataset.view === tab));
      node.tabIndex = node.dataset.view === tab ? 0 : -1;
    }
    const content = el('div');
    body.replaceChildren(content);
    return tabs[tab](content, ctx, options);
  };
  account.onchange = profile.onchange = () => ctx.show(tab).catch((error) => notify(error.message, 'error'));
  nav.onkeydown = (event) => {
    const buttons = [...nav.children];
    const current = buttons.indexOf(event.target);
    const next = { ArrowLeft: current - 1, ArrowRight: current + 1, Home: 0, End: buttons.length - 1 }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = buttons[(next + buttons.length) % buttons.length];
    target.focus();
    target.click();
  };
  for (const key of Object.keys(tabs))
    append(
      nav,
      el(
        'button',
        {
          type: 'button',
          onclick: () => ctx.show(key).catch((error) => notify(error.message, 'error')),
          dataset: { view: key },
          role: 'tab',
          id: 'wb-' + key,
          'aria-controls': 'classifier-panel',
        },
        label(key),
      ),
    );
  const add = (kind) => button(msg('classification.add_item', { kind: msg(`ui.${kind}`) }), () => ctx.edit(kind));
  append(
    panel,
    el('div', { className: 'wb-head' }, [
      el('div', { className: 'wb-context' }, [
        el('h2', {}, msg('ui.classification')),
        selected.length > 1
          ? field('within', account)
          : el('span', { className: 'wb-account' }, [msg('ui.account'), ' ', el('strong', {}, selected[0]?.name)]),
        el('span', { 'aria-hidden': 'true', className: 'wb-arrow' }, '→'),
        field('profileFilter', profile),
        el('div', { className: 'wb-create' }, [add('rule'), add('hint')]),
      ]),
      el('details', { className: 'wb-help' }, [
        el('summary', {}, label('profileHelp')),
        el('p', {}, label('profileInfo')),
        el('p', {}, label('profileExample')),
        el('p', {}, label('profileOrder')),
      ]),
      warning,
      nav,
    ]),
    body,
  );
  if (!ctx.ids.length) return append(body, label('choose'));
  await ctx.show(tab);
}

function profileName(code) {
  return builtinLabel(code, state.metadata.profile_names?.[code] || code);
}

function matrix(root, ctx) {
  const disabled = check(false);
  const section = el('div');
  const refresh = () => {
    const accounts = ctx.selected.concat(disabled.checked ? ctx.accounts.filter((a) => !a.enabled) : []);
    const rows = accounts.map((a) => [
      a.name,
      button(joinMessages(a.profiles.map(profileName), ' → '), () => settings(ctx, [a]), { disabled: !a.enabled }),
      ...stages.map((stage) => {
        const active = a.stages[stage] && a.enabled && (!ctx.profile.value || a.profiles.includes(ctx.profile.value));
        const count = ctx.items.filter(
          (i) =>
            i.kind === stage &&
            i.effective[a.id] === 'active' &&
            (!ctx.profile.value || ctx.profile.value === i.profile_code),
        ).length;
        const text = active
          ? (stage === 'llm' && !ctx.llm.enabled) || (stage === 'import' && !Object.keys(ctx.imports).length)
            ? label('unavailable')
            : label('on')
          : label('off');
        return button(
          [text, ...(['rule', 'hint'].includes(stage) ? [' · ', String(count)] : [])],
          () => ctx.show('catalogue', { account: a.id, stage }),
          { className: active ? 'wb-on' : '', disabled: !a.enabled },
        );
      }),
      button(label('ui.edit'), () => settings(ctx, [a]), { disabled: !a.enabled }),
    ]);
    section.replaceChildren(table(['ui.account', 'profiles', ...stages, ''], rows));
  };
  disabled.onchange = refresh;
  append(
    root,
    el('h2', {}, label('overviewTitle')),
    el('p', { className: 'wb-explanation' }, label('filterInfo')),
    bar(
      button(label('settings'), () => settings(ctx, ctx.selected)),
      field('inactive', disabled),
      button(label('simulateAll'), () => ctx.show('simulation')),
    ),
    section,
    el('p', {}, label('privacy')),
  );
  refresh();
}

function settings(ctx, accounts) {
  const first = accounts[0];
  const content = el('div', {}, el('strong', {}, ctx.names(accounts.map((a) => a.id))));
  const changes = { stages: {}, settings: {} };
  const mixed = (fn) => accounts.some((a) => fn(a) !== fn(first));
  const toggle = (key, fn, set) => {
    const box = check(fn(first));
    box.indeterminate = mixed(fn);
    box.onchange = () => set(box.checked);
    return el('label', {}, [box, label(key)]);
  };
  append(
    content,
    el('h4', {}, label('profileSettings')),
    el('p', {}, label('profileOrder')),
    el('p', {}, label('profileDefault')),
  );
  let codes = [...first.profiles];
  const list = el('div');
  const render = () => {
    clear(list);
    for (const [i, p] of [...codes, ...ctx.profiles.filter((p) => !codes.includes(p))].entries()) {
      const box = check(codes.includes(p));
      box.indeterminate = !changes.profiles && mixed((a) => a.profiles.includes(p));
      box.disabled = box.checked && codes.length === 1 && !box.indeterminate;
      box.onchange = () => {
        codes = box.checked ? [...new Set([...codes, p])] : codes.filter((c) => c !== p);
        changes.profiles = codes;
        render();
      };
      const move = (j) => {
        [codes[i], codes[j]] = [codes[j], codes[i]];
        changes.profiles = codes;
        render();
      };
      append(
        list,
        bar(
          el('label', {}, [box, profileName(p), ' · ', p]),
          i > 0 && i < codes.length && button('↑', () => move(i - 1)),
          i < codes.length - 1 && button('↓', () => move(i + 1)),
        ),
      );
    }
    append(
      list,
      el(
        'p',
        {},
        changes.profiles || !mixed((a) => a.profiles.join())
          ? codes.length
            ? joinMessages(codes.map(profileName), ' → ')
            : msg('ui.all_profiles')
          : label('mixed'),
      ),
    );
  };
  render();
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
    list,
    button(msg('ui.restore_defaults'), () => {
      codes = [...ctx.profiles];
      changes.profiles = [];
      render();
    }),
    el('h4', {}, label('stageSettings')),
    bar(
      ...stages.map((s) =>
        toggle(
          s,
          (a) => a.stages[s],
          (v) => {
            if (s === 'import') changes.settings.import_enabled = v;
            else changes.stages[s] = v;
          },
        ),
      ),
    ),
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
    el('h4', {}, label('llm')),
    field('instruction', instruction),
  );
  const node = dialog(label('settings'), content, [
    button(msg('ui.save'), async () => {
      await save(accounts, changes);
      node.close();
      await ctx.reload();
    }),
  ]);
}

function save(accounts, changes) {
  return request('settings', { ...changes, versions: Object.fromEntries(accounts.map((a) => [a.id, a.token])) }, 'PUT');
}

function impact(ctx, item, ids) {
  const values = ids.map((id) => item.effective[id] || 'outsideScope');
  const active = values.filter((v) => v === 'active').length;
  const text = ids.length === 1 ? label(values[0]) : msg('wb.coverage', { active, total: ids.length });
  const show = () => {
    const rows = [...new Set([...ids, ...Object.keys(item.effective)])].map((id) => [
      ctx.names([id]),
      label(item.effective[id] || 'outsideScope'),
    ]);
    dialog([label('effective'), ' · ', item.name || item.text], table(['ui.account', 'ui.status'], rows));
  };
  return button([text, ' ›'], show, { className: 'wb-impact' + (active ? ' is-active' : ''), title: label('details') });
}

function catalogue(root, ctx, options) {
  root.className = 'wb-catalogue';
  const stage = select([['', label('all')], ...stages.map((s) => [s, label(s)])], options.stage);
  const active = select([
    ['', label('all')],
    ['active', label('on')],
    ['inactive', label('off')],
  ]);
  const scope = select([
    ['', label('all')],
    ['global', msg('scope.all_accounts')],
    ['list', label('choose')],
    ['group', label('group')],
  ]);
  const order = select([
    ['priority', msg('ui.rank')],
    ['name', msg('ui.name')],
    ['category_code', msg('ui.category')],
  ]);
  const search = el('input', { type: 'search', placeholder: msg('ui.search') });
  const body = el('div');
  const chosen = new Set();
  const ids = () => ctx.ids;
  const test = (types, items = [], targets = ids(), profile = ctx.profile.value) =>
    ctx.show('simulation', { types, items, targets, profile });
  const refresh = () => {
    chosen.clear();
    const accounts = ctx.selected.filter((a) => ids().includes(a.id));
    const types = stage.value ? [stage.value] : stages;
    const visible = ctx.items
      .filter((i) => {
        const kind = i.scope.group ? 'group' : i.account_id || i.scope.accounts ? 'list' : 'global';
        const reasons = ids()
          .map((id) => i.effective[id])
          .filter(Boolean);
        return (
          types.includes(i.kind) &&
          (!ctx.profile.value || i.profile_code === ctx.profile.value) &&
          (reasons.length ||
            (!state.accountIds.length &&
              ctx.selected.length === ctx.accounts.filter((a) => a.enabled).length &&
              !Object.keys(i.effective).length)) &&
          (!active.value || (active.value === 'active') === reasons.includes('active')) &&
          (!scope.value || kind === scope.value) &&
          [i.name, i.text, i.pattern, i.category_code, i.profile_code]
            .join(' ')
            .toLowerCase()
            .includes(search.value.toLowerCase())
        );
      })
      .sort((a, b) =>
        order.value === 'priority'
          ? a.priority - b.priority
          : String(a[order.value] || a.text || '').localeCompare(String(b[order.value] || b.text || '')),
      );
    clear(body);
    const selected = button(label('testSelected'), () => test(types, [...chosen]), { disabled: true });
    const hasRules = types.some((s) => ['rule', 'hint'].includes(s));
    append(
      body,
      el('div', { className: 'wb-batch' }, [
        hasRules && el('strong', {}, [label('entries'), ' (', String(visible.length), ')']),
        hasRules && selected,
        button(label(stage.value ? 'testStage' : 'testStages'), () => test(types), { className: 'primary' }),
      ]),
    );
    if (hasRules) {
      append(
        body,
        pages(visible, (items) =>
          table(
            ['', 'ui.rank', 'ui.name', 'ui.profile', 'ui.category', 'ui.scope', 'impact', 'actions'],
            items.map((i) => {
              const box = check(chosen.has(i.id));
              box.ariaLabel = i.name || i.text;
              box.disabled = !i.pattern || !i.category_code;
              box.onchange = () => {
                if (box.checked) chosen.add(i.id);
                else chosen.delete(i.id);
                selected.disabled = !chosen.size;
              };
              const affected = ctx.names(Object.keys(i.effective));
              const scopeName = i.scope.group
                ? ctx.groups.find((g) => g.id === i.scope.group)?.name || '—'
                : i.account_id || i.scope.accounts
                  ? Object.keys(i.effective).length > 1
                    ? msg('scope.account_count', { count: Object.keys(i.effective).length })
                    : affected
                  : msg('scope.all_accounts');
              const more = () => {
                const node = dialog(
                  [label('more'), ' · ', i.name || i.text],
                  el('div', {}, [
                    el('p', {}, describeFilter(i.pattern)),
                    field('ui.scope', affected),
                    bar(
                      button(label('copy'), () => {
                        node.close();
                        ctx.edit(i.kind, { ...i, id: null, active: false });
                      }),
                      button(
                        msg('ui.delete'),
                        async () => {
                          if (!confirm(String(msg('ui.delete_entry')) + ' ' + affected)) return;
                          await api('/' + i.kind + 's/' + i.id + '?expected_version=' + i.version, {
                            method: 'DELETE',
                          });
                          node.close();
                          await ctx.reload();
                        },
                        { className: 'wb-delete' },
                      ),
                    ),
                  ]),
                );
              };
              const actions = el('div', { className: 'wb-actions' }, [
                button(msg('ui.edit'), () => ctx.edit(i.kind, i)),
                button(label('simulate'), () =>
                  i.pattern && i.category_code
                    ? test([i.kind], [i.id], ids(), i.profile_code)
                    : ctx.show('catalogue', { stage: 'llm', account: ctx.ids.length === 1 ? ctx.ids[0] : '' }),
                ),
                button('…', more, { ariaLabel: label('more'), title: label('more') }),
              ]);
              const pattern = describeFilter(i.pattern);
              const caption = (key) => el('span', { className: 'wb-mobile-label', 'aria-hidden': 'true' }, label(key));
              return [
                box,
                [caption('ui.rank'), String(i.priority)],
                [el('strong', {}, i.name || i.text), el('small', { className: 'wb-pattern', title: pattern }, pattern)],
                [caption('ui.profile'), profileName(i.profile_code), el('small', {}, label(i.kind))],
                [caption('ui.category'), i.category_code || label('llm')],
                [caption('ui.scope'), scopeName],
                [caption('impact'), impact(ctx, i, ids())],
                actions,
              ];
            }),
          ),
        ),
      );
    }
    for (const a of accounts) {
      for (const s of ['import', 'history', 'llm'].filter((k) => types.includes(k))) {
        const section = el('section', { className: 'wb-section' }, [
          bar(
            el('strong', {}, [a.name, ' · ', label(s), ' · ', label(a.stages[s] ? 'on' : 'off')]),
            button(msg('ui.edit'), () => settings(ctx, [a])),
            button(label('simulate'), () => test([s], [], [a.id])),
          ),
        ]);
        const profiles = a.profiles.filter((p) => !ctx.profile.value || p === ctx.profile.value);
        append(body, section);
        if (!profiles.length) {
          append(section, label('profile'));
          continue;
        }
        if (s === 'history')
          for (const p of profiles)
            append(
              section,
              button([label('patterns'), ' · ', p], () => patterns(ctx, a, p, test)),
            );
        if (s === 'import') mappings(section, ctx, a);
        if (s === 'llm' && a.stages.llm) append(section, ctx.tools.llmPanel(a, ctx.llm, profiles));
      }
    }
  };
  for (const input of [stage, active, scope, order, search]) input.oninput = refresh;
  append(
    root,
    el('div', { className: 'wb-filters' }, [
      field('stage', stage),
      field('ui.status', active),
      field('ui.scope', scope),
      field('sort', order),
      field('search', search),
    ]),
    body,
  );
  refresh();
}

async function patterns(ctx, a, profile, test) {
  const rows = await api('/classification/history/patterns?' + new URLSearchParams({ account: a.id, profile }));
  const search = el('input', { type: 'search', placeholder: msg('ui.search') });
  const body = el('div');
  const node = dialog([a.name, ' · ', profile], el('div', {}, [search, body]));
  node.classList.add('wb-dialog');
  const draw = () =>
    body.replaceChildren(
      pages(
        rows.filter((r) => r.value?.toLowerCase().includes(search.value.toLowerCase())),
        (items) =>
          table(
            ['history', 'ui.pattern', 'ui.category', ''],
            items.map((r) => [
              [label(r.kind), ' · ', r.positive ? '+' : '−', r.currency],
              [
                r.value,
                el('details', {}, [el('summary', {}, String(r.count)), ...r.examples.map((e) => el('div', {}, e))]),
              ],
              Object.entries(r.categories).map(([code, n]) => el('div', {}, code + ' × ' + n)),
              bar(
                button(label(r.excluded ? 'restore' : 'exclude'), async () => {
                  const excluded = new Set(a.settings.excluded);
                  if (r.excluded) excluded.delete(r.id);
                  else excluded.add(r.id);
                  await save([a], { settings: { excluded: [...excluded] } });
                  node.close();
                  await ctx.reload();
                }),
                button(
                  label('simulate'),
                  () => {
                    node.close();
                    test(['history'], [r.id], [a.id], profile);
                  },
                  { disabled: !r.enabled },
                ),
                button(label('derive'), () => {
                  const field = ['merchant', 'counterparty'].includes(r.kind) ? r.kind : 'purpose';
                  const value =
                    field === 'purpose'
                      ? r.examples[0].replace(/\d+/g, '*')
                      : field === 'counterparty'
                        ? r.counterparty
                        : r.value;
                  node.close();
                  ctx.edit('rule', {
                    account_id: a.id,
                    profile_code: profile,
                    name: r.value,
                    active: false,
                    category_code: Object.keys(r.categories)[0],
                    pattern: '(?filter)' + JSON.stringify({ op: 'and', children: [{ field, op: 'wildcard', value }] }),
                  });
                }),
              ),
            ]),
          ),
      ),
    );
  search.oninput = draw;
  draw();
}

function mappings(section, ctx, a) {
  if (!Object.keys(ctx.imports).length) append(section, label('unavailable'));
  for (const [key, defaults] of Object.entries(ctx.imports)) {
    const config = a.settings.imports[key] || defaults;
    append(
      section,
      bar(
        key,
        config.category_column || '—',
        ' → ',
        config.category_profile || '—',
        ...Object.entries(config.profile_columns || {}).map(([c, p]) => c + ' → ' + p),
        button(msg('ui.edit'), () => {
          const content = el('div', {}, [el('p', {}, label('mappingHelp'))]);
          const read = mappingEditor(content, config, ctx.profiles);
          const update = async (reset) => {
            const imports = { ...a.settings.imports };
            if (reset) delete imports[key];
            else imports[key] = read();
            await save([a], { settings: { imports } });
            node.close();
            await ctx.reload();
          };
          const node = dialog(a.name + ' · ' + key, content, [
            button(msg('ui.save'), () => update(false)),
            button(msg('ui.restore_defaults'), () => update(true)),
          ]);
        }),
        el('input', {
          type: 'file',
          onchange: async (e) => {
            if (!e.target.files.length) return;
            try {
              const result = await apiUpload(
                '/classification/import-test?' + new URLSearchParams({ account: a.id, profile: key }),
                e.target.files[0],
              );
              dialog(
                [a.name, ' · ', key, ' · ', label('errors'), ' ', String(result.errors)],
                pages(result.rows, (items) =>
                  table(
                    ['ui.purpose', 'ui.category', ''],
                    items.map((r) => [r.purpose, JSON.stringify(r.categories), r.warnings.join(' ')]),
                  ),
                ),
              );
            } catch (error) {
              dialog(key, error.message);
            }
          },
        }),
      ),
    );
  }
}
