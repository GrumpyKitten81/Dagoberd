import { workbench } from './workbench.js';
import { describeFilter, ruleFilter } from './rule-filter.js';
import { categories, picker } from './transaction-picker.js';
import { date, builtinLabel, msg, number, statusLabel } from './i18n.js';
import { append, clear, dialog, el, notify } from './dom.js';
import { api, state } from './store.js';

const STAGE_LABELS = {
  match: msg('classification.match'),
  no_match: msg('ui.no_match'),
  not_reached: msg('ui.not_reached'),
  disabled: msg('classification.disabled'),
  profile_inactive: msg('ui.profile_is_not_active_for_this_account'),
  unavailable: msg('ui.no_provider_configured'),
  would_suggest: msg('ui.would_create_a_suggestion'),
};

export async function renderClassification(root, tab = 'overview', filters = {}) {
  await workbench(root, tab, { editItem, llmPanel, showPreview, reload: renderClassification }, filters);
}

function availableProfileCodes(configuredCodes) {
  return configuredCodes.length ? configuredCodes : Object.keys(state.metadata.profiles);
}

function editItem(item, ctx) {
  const profile = item?.profile_code || ctx.profile.value;
  const resource = item?.legacy ? 'hint' : 'rule';
  const textKey = item?.legacy ? 'text' : 'name';
  const text = el('input', { value: item?.[textKey] || '', placeholder: msg('ui.name') });
  const pattern = ruleFilter(item?.pattern, !!item?.legacy);
  const categorySlot = el('span');
  let category;

  const priority = el('input', { type: 'number', value: String(item?.priority ?? 100), placeholder: msg('ui.rank') });
  const account = item?.account_id || ctx.ids[0];
  const complex = !!(item?.scope?.group || item?.scope?.accounts);
  const shared = el('input', { type: 'checkbox', checked: !!item?.id && !item.account_id && !complex });
  const ids = () =>
    complex
      ? Object.keys(item.effective)
      : shared.checked
        ? ctx.accounts.filter((a) => a.enabled && a.profiles.includes(profile)).map((a) => a.id)
        : [account];
  const scope = el('div', { className: 'wb-rule-scope' }, [
    el('strong', {}, [
      ctx.names([account]),
      ' · ',
      builtinLabel(profile, state.metadata.profile_names?.[profile] || profile),
    ]),
    complex ? el('p', {}, [msg('ui.scope'), ' · ', ctx.names(ids())]) : el('label', {}, [shared, msg('wb.sharedRule')]),
  ]);
  const active = el('input', { type: 'checkbox', checked: item?.active ?? true });
  const refillCategories = (selected = item?.category_code) => {
    const code = profile;
    category = picker({
      title: msg('ui.category'),
      rows: categories({ [code]: state.metadata.profiles[code] || [] }, false),
      current: selected || '',
      clearable: false,
      placeholder: msg('ui.select_category'),
    });
    categorySlot.replaceChildren(category);
  };
  refillCategories();
  const testResult = el('p', { role: 'status' });
  const editorButton = (label, operation) =>
    actionButton(label, async () => {
      try {
        await operation();
      } catch (error) {
        append(clear(testResult), el('span', { role: 'alert' }, error.message));
      }
    });
  const form = el('div', { className: 'toolbar' }, [
    el('label', {}, [msg('ui.name'), text]),
    el('label', {}, [msg('ui.category'), categorySlot]),
    el('label', {}, [msg('ui.rank'), priority]),
    el('label', {}, [active, msg('ui.active')]),
  ]);
  const node = dialog(
    msg(item?.id ? 'classification.edit_item' : 'classification.create_item', { kind: statusLabel('rule') }),
    el('div', {}, [scope, form, pattern, testResult]),
    [
      editorButton(msg('ui.test_pattern'), async () => {
        const expression = pattern.pattern();
        if (!expression) throw new Error(msg('rule.empty'));
        const tested = JSON.stringify([profile, ids(), expression]);
        if (!ids().length) throw new Error(msg('wb.choose'));
        const results = await Promise.all(
          ids().map((account_id) =>
            api('/classification/rules/test', {
              method: 'POST',
              body: JSON.stringify({
                pattern: expression,
                hint: !!item?.legacy,
                profile_code: profile,
                account_id,
              }),
            }),
          ),
        );
        const result =
          results.length === 1
            ? results[0]
            : {
                match_count: results.reduce((n, r) => n + r.match_count, 0),
                examined: results.reduce((n, r) => n + r.examined, 0),
                matches: results.flatMap((r) => r.matches),
              };
        const examples = result.matches
          .slice(0, 3)
          .map((row) => row.purpose)
          .join(' · ');
        const summary = msg('ui.matches_out_of', { count: result.match_count, total: result.examined, examples });
        append(clear(testResult), summary);
        const learned = state.metadata.profiles[profile]?.find((entry) => entry.code === result.learned_category);
        if (learned && tested === JSON.stringify([profile, ids(), pattern.pattern()])) {
          append(
            testResult,
            actionButton(
              msg('rule.learn', {
                count: result.confirmed_count,
                category: builtinLabel(learned.code, learned.name),
              }),
              () => refillCategories(learned.code),
            ),
          );
        }
      }),
      editorButton(msg('ui.save'), async () => {
        if (!category.value) throw new Error(msg('ui.select_category'));
        if (!ids().length) throw new Error(msg('wb.choose'));
        const outside = [...new Set([...Object.keys(item?.effective || {}), ...ids()])].filter(
          (id) => !ctx.ids.includes(id),
        );
        if (outside.length && !confirm(String(msg('wb.outside')) + ' ' + ctx.names(outside))) return;
        const payload = {
          ...(!item?.id ? { profile_code: profile } : {}),
          [textKey]: text.value.trim(),
          pattern: pattern.pattern(),
          category_code: category.value,
          priority: Number(priority.value),
          active: active.checked,
          ...(!complex ? { account_id: shared.checked ? null : account, scope: null } : {}),
        };
        if (item?.id) {
          payload.expected_version = item.version;
          await api(`/${resource}s/${item.id}`, { method: 'PATCH', body: JSON.stringify(payload) });
        } else {
          await api(`/${resource}s`, { method: 'POST', body: JSON.stringify(payload) });
        }
        node.close();
        await ctx.reload('catalogue');
      }),
    ],
  );
  node.classList.add('rule-dialog');
  for (const control of [scope, pattern]) {
    control.addEventListener('input', () => clear(testResult));
    control.addEventListener('change', () => clear(testResult));
    control.addEventListener('click', (event) => {
      if (event.target.closest('button')) clear(testResult);
    });
  }
}

function llmPanel(account, llm, activeProfiles) {
  const profile = activeProfiles[0];
  return el('div', { className: 'wb-llm' }, [
    el(
      'p',
      {},
      msg('ui.key_from', {
        mode: llm.mode,
        provider: llm.provider,
        model: llm.model || msg('ui.no_model'),
        secret: llm.api_key_secret,
      }),
    ),
    el('div', { className: 'toolbar' }, [
      actionButton(msg('ui.test_connection'), async () => showConnection(await api('/llm/test', { method: 'POST' })), {
        disabled: !llm.enabled,
      }),

      actionButton(
        msg('ui.create_preview'),
        async () => {
          const preview = await api('/classification/llm/preview', {
            method: 'POST',
            body: JSON.stringify({ profile_code: profile, account_id: account.id, standalone: true }),
          });
          showPreview(preview);
        },
        { disabled: !llm.enabled },
      ),
    ]),
    el('p', {}, msg('wb.privacy')),
  ]);
}

function showConnection(result) {
  dialog(msg('ui.llm_connection'), el('pre', {}, JSON.stringify(result, null, 2)));
}

function showPreview(preview) {
  const configuration = el('details', {}, [
    el('summary', {}, msg('ui.request_configuration')),
    el('pre', {}, JSON.stringify(preview.request_context, null, 2)),
  ]);
  const payloads = el('details', {}, [
    el('summary', {}, msg('ui.redacted_payloads', { count: preview.payloads.length })),
    el('pre', {}, JSON.stringify(preview.payloads, null, 2)),
  ]);
  const node = dialog(
    msg('ui.llm_preview'),
    el('div', {}, [
      el('p', {}, `${preview.provider} · ${preview.model} · ${preview.mode}`),
      el('p', {}, msg('ui.endpoint', { endpoint: preview.request_context.llm.base_url })),
      el('p', {}, msg('ui.fingerprint', { fingerprint: preview.fingerprint })),
      el(
        'p',
        {},
        msg('ui.expires', { expires: date(preview.expires_at, { dateStyle: 'medium', timeStyle: 'short' }) }),
      ),
      el('details', {}, [
        el('summary', {}, msg('wb.sentContext')),
        ...preview.payloads.map((row) =>
          el('article', {}, [
            el('strong', {}, [row.booking_date, ' · ', row.profile, ' · ', row.transaction_id]),
            el('pre', {}, row.hints?.join('\n\n') || msg('wb.noContext')),
          ]),
        ),
      ]),
      configuration,
      payloads,
    ]),
    [
      actionButton(
        msg('ui.run'),
        async () => {
          await api(`/classification/llm/${preview.preview_id}/run`, {
            method: 'POST',
            body: JSON.stringify({ fingerprint: preview.fingerprint }),
          });
          node.close();
          await renderClassification(document.querySelector('#app'));
        },
        { disabled: !preview.payloads.length },
      ),
    ],
  );
}

export async function explainDialog(transactionId, accountId) {
  const profiles = await api(`/accounts/${accountId}/profiles`);
  if (!profiles.length) return dialog(msg('ui.explain_classification'), el('p', {}, msg('wb.emptyProfiles')));
  const profile = profileSelect(profiles.map((item) => item.code));
  const output = el('div');
  const node = dialog(msg('ui.explain_classification'), el('div', {}, [profile, output]), [
    actionButton(msg('ui.explain'), async () => renderExplanation(output, await explain(transactionId, profile.value))),
  ]);
  await renderExplanation(output, await explain(transactionId, profile.value));
  return node;
}

function profileSelect(activeProfiles) {
  return el(
    'select',
    {},
    availableProfileCodes(activeProfiles).map((code) =>
      el('option', { value: code }, builtinLabel(code, state.metadata.profile_names?.[code] || code)),
    ),
  );
}

async function explain(transactionId, profileCode) {
  return api('/classification/explain', {
    method: 'POST',
    body: JSON.stringify({ transaction_id: transactionId, profile_code: profileCode }),
  });
}

function renderExplanation(root, stages) {
  root.replaceChildren(
    ...stages.map((stage) =>
      el('article', { className: `classification-stage ${stage.status}` }, [
        el(
          'strong',
          {},
          msg('classification.stage_result', {
            stage: statusLabel(stage.stage),
            status: STAGE_LABELS[stage.status] || stage.status,
          }),
        ),
        stage.category_code ? el('p', {}, msg('classification.category', { category: stage.category_code })) : null,
        stage.rationale ? el('p', {}, stage.rationale) : null,
        stage.detail?.pattern
          ? el('p', {}, msg('classification.pattern', { pattern: describeFilter(stage.detail.pattern) }))
          : null,
        stage.model ? el('p', {}, msg('ui.model', { model: stage.model })) : null,
        stage.active_profiles
          ? el(
              'p',
              {},
              msg('ui.active_profiles', { profiles: stage.active_profiles.join(', ') || msg('ui.all_default') }),
            )
          : null,
        stage.status === 'no_match' ? el('p', {}, msg('ui.checked_no_match')) : null,
      ]),
    ),
  );
}

function actionButton(label, operation, options = {}) {
  return el(
    'button',
    {
      type: 'button',
      ...options,
      onclick: async () => {
        try {
          await operation();
        } catch (error) {
          notify(error.message, 'error');
        }
      },
    },
    label,
  );
}
