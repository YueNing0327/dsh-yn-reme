import { existsSync } from 'node:fs';

// npm prepack places the exact runtime beside this adapter. A broken bundle
// must not load another plugin as its core. Only source checkouts may use
// the repository's sibling package.
const bundle = new URL('../client-core/', import.meta.url);
const checkout = new URL('../../../../../steno-core/', import.meta.url);
if (!existsSync(bundle) && !existsSync(new URL('../../../../package-lock.json', import.meta.url))) {
  throw new Error('Missing bundled @steno/client-core; install the complete Steno package');
}
const root = existsSync(bundle) ? bundle : checkout;
export default await import(new URL('index.mjs', root));
