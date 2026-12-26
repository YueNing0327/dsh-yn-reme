import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { verifyHotDirectory } from './space-plan.mjs';

// Published pools only. In a publisher tree public.json in the parent is
// editable source, not a release. Its public facts are compiled into rules.
export function lookupHot(hotDir, query = '') {
  verifyHotDirectory({ hotDir });
  const root = existsSync(join(hotDir, 'pools', 'rules.json')) ? join(hotDir, 'pools') : hotDir;
  function read(key) {
    const file = join(root, key + '.json');
    if (key === 'public' && !existsSync(file)) return [];
    const rows = JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
    if (!Array.isArray(rows) || rows.some(row => !row || typeof row.id !== 'string' || !row.id.trim())) {
      throw new Error('Invalid published ' + key);
    }
    return rows;
  }

  const persona = read('persona');
  const all = read('rules');
  const rules = all.filter(row => !row.related);
  const facts = all.filter(row => row.related).concat(read('public'));
  const links = row => row.related ?? [...(row.people ?? []), ...(row.rules ?? [])];
  const q = query.trim().toLowerCase();
  const matches = row => !q || row.id.toLowerCase() === q ||
    ['who', 'role', 'scene', 'constraint', 'focus', 'taboo', 'anchor', 'title', 'fact', 'text']
      .some(key => typeof row[key] === 'string' && row[key].toLowerCase().includes(q));
  const selected = new Set([...persona, ...rules].filter(matches).map(row => row.id));
  const related = facts.filter(row => matches(row) || links(row).some(key => selected.has(key)));
  for (const row of related) for (const key of links(row)) selected.add(key);
  const include = row => selected.has(row.id);
  return { persona: persona.filter(include), rules: rules.filter(include), public: related };
}
