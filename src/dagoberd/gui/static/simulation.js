import { append, clear, dialog, el, notify } from './dom.js';
import { amount, date, msg } from './i18n.js';
import { api, state } from './store.js';
import { describeFilter } from './rule-filter.js';
import { categories, picker } from './transaction-picker.js';
import { bar, button, check, field, label, pages, request, select, stages, table } from './workbench-controls.js';

function name(ctx, id) {
  const item = ctx.items.find((i) => i.id === id);
  return item?.name || item?.text || (id.length === 64 ? id.slice(0, 8) : id);
}

export async function simulation(
  root,
  ctx,
  { types = stages, items = [], targets = ctx.ids, profile = ctx.profile.value } = {},
) {
  ctx.profile.value = profile;
  const start = el('input', { type: 'date' });
  const end = el('input', { type: 'date' });
  const existing = check(false);
  const imports = select([['', label('stored')], ...Object.keys(ctx.imports).map((k) => [k, k])]);
  const controls = stages.map((stage) => check(types.includes(stage)));
  const output = el('div');
  const form = el('div', {}, [
    el('h3', {}, ctx.names(targets)),
    items.length ? el('p', {}, items.map((id) => name(ctx, id)).join(', ')) : null,
    bar(...controls.map((box, i) => field(stages[i], box))),
    bar(field('ui.from', start), field('ui.to', end), field('existing', existing), field('fallback', imports)),
    el('p', {}, label('privacy')),
  ]);
  if (items.length)
    controls.forEach((box) => {
      box.disabled = true;
    });
  let revision = 0;
  form.oninput = () => {
    revision++;
    clear(output);
  };
  const go = async () => {
    const current = ++revision;
    const spec = {
      accounts: targets,
      profiles: profile ? [profile] : [],
      stages: stages.filter((s, i) => controls[i].checked),
      classifiers: items,
      start: start.value || null,
      end: end.value || null,
      include_existing: existing.checked,
      import_profile: imports.value || null,
    };
    clear(output);
    const result = await request('simulate', spec);
    if (current === revision) renderResults(output, ctx, spec, result);
  };
  append(
    root,
    form,
    bar(
      button(label('simulate'), go),
      button(label('llm'), () =>
        ctx.show('catalogue', { stage: 'llm', account: targets.length === 1 ? targets[0] : '' }),
      ),
    ),
    output,
  );
  if (items.length || types !== stages) await go();
}

function evidence(ctx, row, spec) {
  const a = ctx.accounts.find((account) => account.id === row.account_id);
  const detail = el('details', {}, el('summary', {}, label(row.status)));
  for (const s of stages) {
    const hits = row.matches.filter((h) => h.stage === s);
    const reason = !a.stages[s]
      ? 'disabled'
      : !spec.stages.includes(s)
        ? 'skipped'
        : s === 'llm'
          ? row.llm
            ? 'candidate'
            : 'skipped'
          : s === 'import' && !row.origin
            ? 'missing'
            : hits.length
              ? 'active'
              : 'miss';
    append(
      detail,
      el('div', {}, [label(s), ' · ', label(reason), s === 'import' && row.origin ? ' · ' + row.origin : '']),
    );
    for (const h of hits)
      append(
        detail,
        el('p', {}, [
          h === row.matches[row.winner] ? '✓ ' : '',
          h === row.matches[row.normal_index] ? [label('normal'), ' · '].join('') : '',
          h.selected ? '' : '○ ',
          h.rationale,
          ' → ',
          h.category_code,
          h.blocked ? label('blocked') : '',
          h.detail.samples ? el('small', {}, h.detail.samples.join(' · ')) : null,
          h.detail.pattern
            ? el('small', {}, [' #', String(h.detail.priority), ' ', describeFilter(h.detail.pattern)])
            : null,
        ]),
      );
  }
  return detail;
}

function renderResults(root, ctx, spec, result) {
  if (ctx.llm.enabled) {
    for (const a of ctx.selected)
      for (const profile of a.profiles) {
        const ids = result.rows
          .filter((r) => r.llm && !r.previous_status && r.account_id === a.id && r.profile === profile)
          .map((r) => r.id);
        for (let i = 0; i < ids.length; i += 100) {
          const batch = ids.slice(i, i + 100);
          append(
            root,
            button(
              [
                msg('ui.llm_preview'),
                ' · ',
                a.name,
                ' · ',
                profile,
                ' · ',
                String(i + 1),
                '–',
                String(i + batch.length),
              ],
              async () => {
                ctx.tools.showPreview(
                  await request('llm/preview', {
                    account_id: a.id,
                    profile_code: profile,
                    standalone: true,
                    transaction_ids: batch,
                  }),
                );
              },
            ),
          );
        }
      }
  }
  const chosen = new Set(result.rows.filter((r) => r.default).slice(0, 500));
  const status = select([
    ['', label('all')],
    ...Object.entries(result.summary).map(([k, n]) => [k, label(k) + ' (' + n + ')']),
  ]);
  const search = el('input', { type: 'search', placeholder: msg('ui.search') });
  const body = el('div');
  const total = el('strong');
  const prepare = button(msg('ui.preview'), async () => {
    const choices = [...chosen].map((r) => ({
      transaction: r.id,
      profile: r.profile,
      category: r.edit || r.category,
      explicit: !!r.explicit,
    }));
    const preview = await request('preview', { spec, fingerprint: result.fingerprint, choices });
    const descriptions = new Map(
      [...chosen].map((r) => [r.id, [date(r.booking_date), ' ', r.purpose, ' ', amount(r.amount_minor, r.currency)]]),
    );
    const node = dialog(msg('ui.preview'), summary(ctx, preview.decisions, descriptions), [
      button(label('confirm'), async () => {
        const applied = await request('preview/' + preview.id + '/run', { fingerprint: preview.fingerprint });
        node.close();
        notify(msg('wb.applied', { count: applied.applied }));
        await ctx.reload('runs');
      }),
    ]);
    node.classList.add('wb-dialog');
  });
  const update = () => {
    total.textContent = chosen.size + ' / 500';
    prepare.disabled = !chosen.size || chosen.size > 500;
  };
  const refresh = () => {
    const rows = result.rows.filter(
      (r) =>
        (!status.value || status.value === r.status) &&
        [ctx.names([r.account_id]), r.profile, r.purpose, r.counterparty, r.current, r.category]
          .join(' ')
          .toLowerCase()
          .includes(search.value.toLowerCase()),
    );
    body.replaceChildren(
      pages(rows, (items) =>
        table(
          ['', 'ui.account', 'ui.date', 'ui.purpose', 'ui.amount', 'before', 'after', 'normal', 'ui.status'],
          items.map((r) => {
            const box = check(chosen.has(r));
            const allowed = ctx.selected.find((a) => a.id === r.account_id).allowed[r.profile];
            const options = state.metadata.profiles[r.profile].filter((c) => allowed.includes(c.code));
            const category = picker({
              title: msg('ui.category'),
              rows: categories({ [r.profile]: options }, false),
              current: r.edit || r.category || '',
            });
            box.disabled = !category.value || category.value === r.current;
            box.onchange = () => {
              if (box.checked) {
                chosen.add(r);
                r.explicit = true;
              } else chosen.delete(r);
              update();
            };
            category.onchange = () => {
              r.edit = category.value;
              box.disabled = r.edit === r.current;
              box.checked = !box.disabled;
              box.onchange();
            };
            return [
              box,
              [ctx.names([r.account_id]), el('div', {}, r.profile)],
              date(r.booking_date),
              [r.purpose, el('div', {}, r.counterparty)],
              amount(r.amount_minor, r.currency),
              [r.current || '—', el('div', {}, r.previous_source)],
              category,
              r.normal || '—',
              evidence(ctx, r, spec),
            ];
          }),
        ),
      ),
    );
    update();
  };
  search.oninput = refresh;
  status.oninput = refresh;
  append(
    root,
    bar(...Object.entries(result.summary).map(([k, n]) => el('strong', {}, [label(k), ' ', String(n)]))),
    el('details', {}, [
      el('summary', {}, label('matches')),
      ...Object.entries(result.counts).map(([id, n]) => el('div', {}, name(ctx, id) + ' × ' + n)),
    ]),
    el('p', {}, label('selection')),
    bar(
      status,
      search,
      total,
      button(label('clear'), () => {
        chosen.clear();
        refresh();
      }),
      prepare,
    ),
    body,
  );
  refresh();
}

function summary(ctx, decisions, descriptions = new Map()) {
  const counts = new Map();
  for (const d of decisions) {
    const key = ctx.names([d.account]) + ' · ' + d.profile;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return el('div', {}, [
    ...Array.from(counts, ([key, count]) => el('strong', {}, key + ' × ' + count + ' ')),
    pages(decisions, (items) =>
      table(
        ['ui.account', 'ui.profile', 'ui.transaction_id', 'before', 'after', 'stage'],
        items.map((d) => [
          ctx.names([d.account]),
          d.profile,
          descriptions.get(d.transaction) || d.transaction,
          d.before || '—',
          d.after,
          [label(d.stage), ' · ', name(ctx, d.classifier)],
        ]),
      ),
    ),
  ]);
}

export async function runs(root, ctx) {
  const history = await api('/classification/runs');
  for (const run of history) {
    const rows = run.decisions.filter(
      (d) => ctx.ids.includes(d.account) && (!ctx.profile.value || ctx.profile.value === d.profile),
    );
    if (!rows.length) continue;
    const details = el(
      'details',
      {},
      el('summary', {}, [
        date(run.executed_at.replace(' ', 'T') + 'Z', { dateStyle: 'medium', timeStyle: 'short' }),
        ' · ',
        String(rows.length),
        ' · ',
        ctx.names([...new Set(rows.map((r) => r.account))]),
      ]),
    );
    details.addEventListener('toggle', () => {
      if (details.open && details.children.length === 1) append(details, summary(ctx, rows));
    });
    append(root, details);
  }
  if (!root.children.length) append(root, label('empty'));
}
