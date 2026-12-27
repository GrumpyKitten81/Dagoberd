import { append, el } from './dom.js';
import { msg } from './i18n.js';
import { state } from './store.js';
import { categories, picker } from './transaction-picker.js';
import { bar, button, field, label, select } from './workbench-controls.js';

export function mappingEditor(content, config, profiles) {
  const profileSelect = (value) =>
    select([['', '—'], ...Array.from(new Set([...profiles, ...(value ? [value] : [])]), (p) => [p, p])], value);
  const primary = profileSelect(config.category_profile);
  const column = el('input', { value: config.category_column || '' });
  append(content, bar(field('category_column', column), field('category_profile', primary)));
  const aliases = new Set();
  function editor(kind, data, withProfile = false) {
    const list = el('div');
    const entries = kind === 'category_aliases' ? aliases : new Set();
    function add(key = '', value = '', code = '') {
      const source = el('input', { value: key, ariaLabel: label(kind) });
      const profile = withProfile ? profileSelect(code) : primary;
      const slot = el('span');
      let target;
      const fill = (selected) => {
        const current = profile.value;
        target =
          kind === 'profile_columns'
            ? profileSelect(selected)
            : picker({
                title: msg('ui.category'),
                current: selected,
                rows: categories({ [current]: state.metadata.profiles[current] || [] }, false),
              });
        slot.replaceChildren(target);
      };
      fill(value);
      if (withProfile) profile.onchange = () => fill('');
      const entry = { source, profile, fill, read: () => target.value };
      entries.add(entry);
      const row = bar(
        withProfile ? profile : null,
        source,
        '→',
        slot,
        button(msg('ui.remove'), () => {
          entries.delete(entry);
          row.remove();
        }),
      );
      append(list, row);
    }
    for (const [key, value] of Object.entries(data || {})) {
      if (withProfile) for (const [name, target] of Object.entries(value)) add(name, target, key);
      else add(key, value);
    }
    append(
      content,
      el('h4', {}, label(kind)),
      list,
      button(['+ ', label(kind)], () => add()),
    );
    return () => {
      const result = Object.create(null);
      for (const entry of entries) {
        const key = entry.source.value.trim();
        const value = entry.read();
        if (!key || !value || (withProfile && !entry.profile.value)) throw new Error(label('invalidMapping'));
        const destination = withProfile ? (result[entry.profile.value] ??= Object.create(null)) : result;
        if (Object.hasOwn(destination, key)) throw new Error(label('invalidMapping'));
        destination[key] = value;
      }
      return result;
    };
  }
  const main = editor('category_aliases', config.category_aliases);
  const columns = editor('profile_columns', config.profile_columns);
  const extra = editor('profile_category_aliases', config.profile_category_aliases, true);
  primary.onchange = () => {
    for (const entry of aliases) entry.fill('');
  };
  return () => {
    if (Boolean(column.value.trim()) !== Boolean(primary.value) || (aliases.size && !primary.value))
      throw new Error(label('invalidMapping'));
    return {
      category_column: column.value.trim() || null,
      category_profile: primary.value || null,
      category_aliases: main(),
      profile_columns: columns(),
      profile_category_aliases: extra(),
    };
  };
}
