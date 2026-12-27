import { knowledge, copyAccount } from './knowledge.js';
import { save, stageBlock } from './classifier-stages.js';
import { mappingEditor } from './classifier-mappings.js';
import { append, clear, dialog, el, notify } from './dom.js';
import { api, apiUpload, state } from './store.js';
import { builtinLabel, joinMessages, msg } from './i18n.js';
import { describeFilter } from './rule-filter.js';
import { bar, button, check, field, label, pages, select, stages, table } from './workbench-controls.js';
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
  if (!selected.length) return append(panel, label('choose'));
  if (selected.length > 1) return matrix(panel, ctx);
  const account = selected[0];
  const profile = account.profiles.includes(filters.profile) ? filters.profile : account.profiles[0] || '';
  ctx.profile = { value: profile };
  ctx.catalogue = filters.catalogue;
  ctx.knowledgeView = filters.knowledgeView || {};
  ctx.reload = (target = tab, next = profile) =>
    tools.reload(root, target, { profile: next, catalogue: ctx.catalogue, knowledgeView: ctx.knowledgeView });
  ctx.edit = (item = null) => tools.editItem(item, ctx);
  ctx.add = () =>
    button(msg('classification.add_item', { kind: msg('ui.rule') }), () => ctx.edit(), { className: 'primary' });
  const header = el('div', { className: 'wb-head' }, [
    el('div', { className: 'wb-context' }, [
      el('h2', {}, msg('ui.classification')),
      el('strong', {}, account.name),
      button(label('settings'), () => settings(ctx, account)),
    ]),
    el('div', { className: 'wb-profiles' }, [
      el('strong', {}, msg('ui.profile')),
      ...account.profiles.map((code) =>
        button(
          profileName(code),
          () => {
            ctx.catalogue = null;
            return ctx.reload(tab, code);
          },
          { 'aria-pressed': String(profile === code) },
        ),
      ),
    ]),
    el('details', { className: 'wb-help' }, [
      el('summary', {}, label('profileHelp')),
      el('p', {}, label('profileInfo')),
      el('p', {}, label('profileExample')),
      el('p', {}, label('profileOrder')),
    ]),
  ]);
  append(panel, header);
  if (!profile) return append(panel, el('p', {}, label('emptyProfiles')));
  const body = el('div', { role: 'tabpanel', id: 'classifier-panel' });
  const nav = el('div', { className: 'wb-tabs', ariaLabel: msg('ui.classification'), role: 'tablist' });
  const tabs = { overview: automation, catalogue, knowledge, simulation, runs };
  ctx.show = (target, options = {}) => {
    tab = target;
    body.setAttribute('aria-labelledby', 'wb-' + tab);
    for (const node of nav.children) {
      node.setAttribute('aria-selected', String(node.dataset.view === tab));
      node.tabIndex = node.dataset.view === tab ? 0 : -1;
    }
    const content = el('div');
    body.replaceChildren(content);
    return tabs[tab](content, ctx, options);
  };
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

  append(header, nav);
  append(panel, body);
  await ctx.show(tab);
}

function profileName(code) {
  return builtinLabel(code, state.metadata.profile_names?.[code] || code);
}

function matrix(root, ctx) {
  const rows = ctx.selected.map((a) => {
    const count = (kind) => String(ctx.items.filter((i) => i.kind === kind && i.effective[a.id] === 'active').length);
    const open = () =>
      window.dispatchEvent(
        new CustomEvent('dagoberd:navigate', { detail: { accountIds: [a.id], tab: 'classification' } }),
      );
    return [
      button(a.name, open),
      a.profiles.length ? joinMessages(a.profiles.map(profileName), ' · ') : label('off'),
      a.stages.rule ? count('rule') : label('off'),
      label(a.profiles.length && a.stages.history ? 'on' : 'off'),
      label(!a.profiles.length || !a.stages.llm ? 'off' : ctx.llm.enabled ? 'on' : 'unavailable'),
      count('hint'),
    ];
  });
  append(
    root,
    el('h2', {}, label('overviewTitle')),
    el('p', {}, label('matrixHelp')),
    table(['ui.account', 'profileSettings', 'ruleTitle', 'historyTitle', 'llmTitle', 'knowledge'], rows),
  );
}

function automation(root, ctx, options) {
  const a = ctx.selected[0];
  const profile = ctx.profile.value;
  const test = (types, items = []) => ctx.show('simulation', { types, items });
  const total = (kind) =>
    ctx.items.filter(
      (i) => i.kind === kind && (!i.profile_code || i.profile_code === profile) && i.effective[a.id] === 'active',
    ).length;
  append(
    root,
    el('div', { className: 'wb-list-head' }, [
      el('p', {}, label('accountWide')),
      button(label('simulateAll'), () => test(stages), { className: 'primary' }),
    ]),
  );
  for (const kind of stages) {
    const block = stageBlock(
      ctx,
      kind,
      kind === 'rule' ? total('rule') : null,
      options.stage === kind,
      () => test([kind]),
      () => {},
    );
    append(root, block.section);
    const actions = block.section.querySelector('.wb-stage-tools');
    if (kind === 'rule') actions.prepend(button(label('catalogue'), () => ctx.show('catalogue')));
    if (kind === 'history') actions.prepend(button(label('patterns'), () => patterns(ctx, a, profile, test)));
    if (kind === 'llm')
      actions.prepend(button([label('knowledge'), ' (' + total('hint') + ')'], () => ctx.show('knowledge')));
    if (kind === 'import') mappings(block.content, ctx, a);
    if (kind === 'llm')
      append(block.content, a.stages.llm ? ctx.tools.llmPanel(a, ctx.llm, [profile]) : label('disabled'));
    if (kind === 'history') append(block.content, el('p', {}, msg('rule.history')));
    if (kind === 'rule') append(block.content, el('p', {}, label('ruleHelp')));
  }
}

function settings(ctx, first) {
  const content = el('div', {}, [
    el('strong', {}, first.name),
    el('p', {}, label('profileOrder')),
    el('p', {}, label('profileDefault')),
  ]);
  let codes = [...first.profiles];
  const list = el('div');
  const render = () => {
    clear(list);
    for (const [i, p] of [...codes, ...ctx.profiles.filter((p) => !codes.includes(p))].entries()) {
      const box = check(codes.includes(p));
      box.onchange = () => {
        codes = box.checked ? [...new Set([...codes, p])] : codes.filter((c) => c !== p);

        render();
      };
      const move = (j) => {
        [codes[i], codes[j]] = [codes[j], codes[i]];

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
    if (!codes.length) append(list, el('p', {}, label('emptyProfiles')));
  };
  render();
  append(content, list);
  const node = dialog(label('settings'), content, [
    button(msg('ui.save'), async () => {
      await save([first], { profiles: codes });
      node.close();
      ctx.catalogue = null;
      await ctx.reload('overview');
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

function catalogue(root, ctx) {
  root.className = 'wb-catalogue';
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
  if (ctx.catalogue) [active.value, scope.value, order.value, search.value] = ctx.catalogue;
  const test = (types, items = []) => ctx.show('simulation', { types, items });
  const refresh = () => {
    ctx.catalogue = [active.value, scope.value, order.value, search.value];
    chosen.clear();
    const section = body;
    const entries = ctx.items
      .filter((i) => {
        const kind = i.scope.group ? 'group' : i.account_id || i.scope.accounts ? 'list' : 'global';
        const reasons = ctx.ids.map((id) => i.effective[id]).filter(Boolean);
        return (
          i.kind === 'rule' &&
          i.profile_code === ctx.profile.value &&
          reasons.length &&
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
    const selected = button(label('testSelected'), () => test(['rule'], [...chosen]), { disabled: true });
    append(
      body,
      el('div', { className: 'wb-list-head' }, [
        el('strong', {}, [label('ruleList'), ' (' + entries.length + ')']),
        bar(
          selected,
          button(label('testStage'), () => test(['rule'])),
          ctx.add(),
        ),
      ]),
    );
    if (!entries.length) return append(section, el('p', {}, label('noEntries')));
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
                      ctx.edit({
                        ...i,
                        id: null,
                        active: false,
                        scope: {},
                        account_id: ctx.ids[0],
                        effective: {},
                      });
                    }),
                    button(label('copyAccount'), () => {
                      node.close();
                      copyAccount(
                        ctx,
                        (a) =>
                          ctx.edit({
                            ...i,
                            id: null,
                            active: false,
                            scope: {},
                            account_id: a.id,
                            effective: {},
                          }),
                        i.profile_code,
                      );
                    }),
                    button(
                      msg('ui.delete'),
                      async () => {
                        if (!confirm(String(msg('ui.delete_entry')) + ' ' + affected)) return;
                        await api('/' + (i.legacy ? 'hint' : i.kind) + 's/' + i.id + '?expected_version=' + i.version, {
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
              button(msg('ui.edit'), () => ctx.edit(i)),
              button(label('simulate'), () => test(['rule'], [i.id])),
              button('…', more, { ariaLabel: label('more'), title: label('more') }),
            ]);
            const pattern = describeFilter(i.pattern);
            const caption = (key) => el('span', { className: 'wb-mobile-label', 'aria-hidden': 'true' }, label(key));
            return [
              box,
              [caption('ui.rank'), String(i.priority)],
              [el('strong', {}, i.name || i.text), el('small', { className: 'wb-pattern', title: pattern }, pattern)],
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
  };
  const filters = el('div', { className: 'wb-filters', role: 'group', ariaLabel: label('ruleFilters') }, [
    field('ui.status', active),
    field('ui.scope', scope),
    field('sort', order),
    field('search', search),
  ]);
  for (const input of [active, scope, order, search]) input.oninput = refresh;
  append(root, filters, body);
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
                  ctx.edit({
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
