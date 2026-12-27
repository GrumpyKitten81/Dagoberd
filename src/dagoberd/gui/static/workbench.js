import { configureStage, save, stageBlock, stageFields } from './classifier-stages.js';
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
  ctx.reload = (target = tab) =>
    tools.reload(root, target, { account: account.value, profile: profile.value, catalogue: ctx.catalogue });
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
  ctx.catalogue = filters.catalogue;
  ctx.add = (kind) =>
    button(msg('classification.add_item', { kind: kind === 'hint' ? label('knowledge') : msg('ui.rule') }), () =>
      ctx.edit(kind),
    );
  const create = el('div', { className: 'wb-create' }, [ctx.add('rule'), ctx.add('hint')]);
  const tabs = { overview: matrix, catalogue, knowledge, simulation, runs };
  ctx.show = (target, options = {}) => {
    tab = target;
    create.hidden = tab !== 'overview';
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
        create,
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
          [text, ...(stage === 'rule' ? [' · ', String(count)] : [])],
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
  append(
    content,
    list,
    button(msg('ui.restore_defaults'), () => {
      codes = [...ctx.profiles];
      changes.profiles = [];
      render();
    }),
  );
  append(content, el('h4', {}, label('stageSettings')));
  stageFields(content, accounts, changes);
  const node = dialog(label('settings'), content, [
    button(msg('ui.save'), async () => {
      await save(accounts, changes);
      node.close();
      await ctx.reload();
    }),
  ]);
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
  const expanded = ctx.catalogue?.expanded || new Map();
  if (ctx.catalogue && !options.stage) {
    [stage.value, active.value, scope.value, order.value, search.value] = ctx.catalogue.values;
  }
  const test = (types, items = [], targets = ctx.ids, profile = ctx.profile.value) =>
    ctx.show('simulation', { types, items, targets, profile });
  const refresh = () => {
    ctx.catalogue = { expanded, values: [stage.value, active.value, scope.value, order.value, search.value] };
    chosen.clear();
    const accounts = ctx.selected;
    const types = stage.value ? [stage.value] : stages;
    const visible = ctx.items
      .filter((i) => {
        const kind = i.scope.group ? 'group' : i.account_id || i.scope.accounts ? 'list' : 'global';
        const reasons = ctx.ids.map((id) => i.effective[id]).filter(Boolean);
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
    const blocks = [];
    const toggleAll = button(label('toggleAll'), () => {
      const open = blocks.some((block) => !block.expanded());
      for (const block of blocks) block.expand(open);
    });
    function updateToggle() {
      toggleAll.replaceChildren();
      append(toggleAll, label(blocks.some((block) => !block.expanded()) ? 'toggleAll' : 'collapseAll'));
    }
    const showRules = types.some((type) => type === 'rule');
    filters.hidden = !showRules;
    append(
      body,
      el('div', { className: 'wb-batch' }, [
        types.length > 1 && toggleAll,
        showRules && selected,
        types.length > 1 && button(label('simulateAll'), () => test(types), { className: 'primary' }),
      ]),
    );
    for (const kind of types) {
      const entries = visible.filter((i) => i.kind === kind);
      const isList = kind === 'rule';
      const open = stage.value || (isList && search.value) || (expanded.get(kind) ?? entries.length > 0);
      const block = stageBlock(
        ctx,
        kind,
        isList ? entries.length : null,
        !!open,
        () => test([kind]),
        (value) => {
          expanded.set(kind, value);
          updateToggle();
        },
      );
      blocks.push(block);
      append(body, block.section);
      const section = block.content;
      if (kind === 'llm')
        append(
          section,
          bar(
            button(label('knowledge'), () => ctx.show('knowledge')),
            label('knowledgeHelp'),
          ),
        );
      if (isList) {
        append(
          section,
          el('div', { className: 'wb-list-head' }, [el('strong', {}, label(kind + 'List')), ctx.add(kind)]),
        );
        if (!entries.length) {
          append(section, el('p', { className: 'muted' }, label('noEntries')));
          continue;
        }
        append(
          section,
          pages(entries, (items) =>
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
                            await api(
                              '/' + (i.legacy ? 'hint' : i.kind) + 's/' + i.id + '?expected_version=' + i.version,
                              {
                                method: 'DELETE',
                              },
                            );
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
                      ? test([i.kind], [i.id], ctx.ids, i.profile_code)
                      : ctx.show('catalogue', { stage: 'llm', account: ctx.ids.length === 1 ? ctx.ids[0] : '' }),
                  ),
                  button('…', more, { ariaLabel: label('more'), title: label('more') }),
                ]);
                const pattern = describeFilter(i.pattern);
                const caption = (key) =>
                  el('span', { className: 'wb-mobile-label', 'aria-hidden': 'true' }, label(key));
                return [
                  box,
                  [caption('ui.rank'), String(i.priority)],
                  [
                    el('strong', {}, i.name || i.text),
                    el('small', { className: 'wb-pattern', title: pattern }, pattern),
                  ],
                  [caption('ui.profile'), profileName(i.profile_code)],
                  [caption('ui.category'), i.category_code || label('llm')],
                  [caption('ui.scope'), scopeName],
                  [caption('impact'), impact(ctx, i, ctx.ids)],
                  actions,
                ];
              }),
            ),
          ),
        );
        continue;
      }
      for (const a of accounts) {
        const profiles = a.profiles.filter((p) => !ctx.profile.value || p === ctx.profile.value);
        const accountContent = el('div', { className: 'wb-stage-account' });
        if (accounts.length > 1) {
          append(
            section,
            el('details', {}, [
              el('summary', {}, [a.name, ' · ', label(a.stages[kind] ? 'on' : 'off')]),
              accountContent,
            ]),
          );
          append(
            accountContent,
            bar(
              button(label('configureStage'), () => configureStage({ ...ctx, selected: [a], ids: [a.id] }, kind)),
              button(label('simulate'), () => test([kind], [], [a.id])),
            ),
          );
        } else append(section, accountContent);
        if (!profiles.length) {
          append(accountContent, label('profile'));
          continue;
        }
        if (kind === 'history')
          append(
            accountContent,
            bar(
              el('strong', {}, label('patterns')),
              ...profiles.map((p) => button(profileName(p), () => patterns(ctx, a, p, test))),
            ),
          );
        if (kind === 'import') mappings(accountContent, ctx, a);
        if (kind === 'llm')
          append(accountContent, a.stages.llm ? ctx.tools.llmPanel(a, ctx.llm, profiles) : label('disabled'));
      }
    }
    updateToggle();
  };
  const filters = el('div', { className: 'wb-filters', role: 'group', ariaLabel: label('ruleFilters') }, [
    field('ui.status', active),
    field('ui.scope', scope),
    field('sort', order),
    field('search', search),
  ]);
  for (const input of [stage, active, scope, order, search]) input.oninput = refresh;
  append(root, el('div', { className: 'wb-filter-row' }, [field('stage', stage), filters]), body);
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
  else append(section, el('strong', {}, label('mapping')));
  for (const [key, defaults] of Object.entries(ctx.imports)) {
    const config = a.settings.imports[key] || defaults;
    append(
      section,
      bar(
        el('strong', {}, key),
        config.category_column && el('span', {}, [config.category_column, ' → ', profileName(config.category_profile)]),
        ...Object.entries(config.profile_columns || {}).map(([c, p]) => el('span', {}, [c, ' → ', profileName(p)])),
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
        field(
          'fileTest',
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
      ),
    );
  }
}

function knowledge(root, ctx) {
  const search = el('input', { type: 'search', placeholder: msg('ui.search') });
  const list = el('div');
  const items = ctx.items.filter(
    (i) =>
      i.kind === 'hint' &&
      (!ctx.profile.value || i.profile_code === ctx.profile.value) &&
      ctx.ids.some((id) => id in i.effective),
  );
  const render = () => {
    const filtered = items.filter((i) => i.text.toLowerCase().includes(search.value.trim().toLowerCase()));
    list.replaceChildren(
      filtered.length
        ? pages(filtered, (rows) =>
            table(
              ['knowledge', 'ui.profile', 'ui.scope', 'validity', 'impact', 'actions'],
              rows.map((i) => [
                el('div', { className: 'wb-knowledge-text' }, i.text),
                profileName(i.profile_code),
                i.scope.group
                  ? ctx.groups.find((g) => g.id === i.scope.group)?.name || '—'
                  : i.account_id || i.scope.accounts
                    ? ctx.names(Object.keys(i.effective))
                    : msg('scope.all_accounts'),
                i.valid_from || i.valid_to ? [i.valid_from || '…', ' – ', i.valid_to || '…'] : label('unlimited'),
                impact(ctx, i, ctx.ids),
                bar(
                  button(msg('ui.edit'), () => ctx.edit('hint', i)),
                  button(label('copy'), () => ctx.edit('hint', { ...i, id: null, active: false })),
                  button(msg('ui.delete'), async () => {
                    if (!confirm(String(msg('ui.delete_entry')) + ' ' + ctx.names(Object.keys(i.effective)))) return;
                    await api('/hints/' + i.id + '?expected_version=' + i.version, { method: 'DELETE' });
                    await ctx.reload();
                  }),
                ),
              ]),
            ),
          )
        : el('p', {}, label('noContext')),
    );
  };
  search.oninput = render;
  const account = select(ctx.selected.map((a) => [a.id, a.name]));
  const profile = select(
    ctx.profiles.map((p) => [p, profileName(p)]),
    ctx.profile.value || ctx.selected[0].profiles[0],
  );
  const today = new Date();
  const day = el('input', {
    type: 'date',
    value: new Date(today.getTime() - today.getTimezoneOffset() * 60000).toISOString().slice(0, 10),
  });
  const output = el('div', { role: 'status' });
  const params = () => ({ account_id: account.value, profile_code: profile.value, booking_date: day.value });
  const check = button(label('checkContext'), async () => {
    if (!day.value) {
      day.reportValidity();
      return;
    }
    const values = params();
    const result = await request('context', values);
    if (JSON.stringify(values) !== JSON.stringify(params())) return;
    output.replaceChildren(
      ...(result.texts.length
        ? result.texts.map((t) => el('p', { className: 'wb-knowledge-text' }, t))
        : [el('p', {}, label(result.available ? 'noContext' : 'disabled'))]),
    );
  });
  day.required = true;
  for (const control of [account, profile, day]) control.oninput = () => clear(output);
  append(
    root,
    el('div', { className: 'wb-list-head' }, [el('h3', {}, label('knowledge')), ctx.add('hint')]),
    el('p', {}, label('knowledgeHelp')),
    el('section', { className: 'wb-context-check' }, [
      el('strong', {}, label('checkHelp')),
      bar(field('ui.account', account), field('ui.profile', profile), field('bookingDate', day), check),
      output,
    ]),
    bar(
      field('knowledge', search),
      button(label('aiSettings'), () => configureStage(ctx, 'llm')),
    ),
    list,
  );
  render();
}
