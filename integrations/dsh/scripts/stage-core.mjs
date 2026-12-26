// The checkout always imports ../steno-core. Only the release archive owns
// a copy. Stage without following links and never replace an existing tree.
import { copyFileSync, existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, rmdirSync, unlinkSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = fileURLToPath(new URL('../../steno-core/', import.meta.url));
const bundle = fileURLToPath(new URL('../plugins/dsh-steno-plugin/package/client-core/', import.meta.url));
const checkout = existsSync(new URL('../package-lock.json', import.meta.url));

if (!checkout) {
  if (!existsSync(join(bundle, 'index.mjs'))) throw new Error('Missing @steno/client-core');
} else {
  const manifest = JSON.parse(readFileSync(join(source, 'package.json'), 'utf8'));
  if (manifest.name !== '@steno/client-core' || manifest.files?.join() !== '*.mjs') {
    throw new Error('Unexpected client core manifest');
  }
  const files = readdirSync(source).filter(name => name.endsWith('.mjs') || name === 'package.json');
  if (process.argv.includes('--clean')) {
    if (!lstatSync(bundle).isDirectory()) throw new Error('Invalid staging path');
    for (const name of files) {
      const file = join(bundle, name);
      if (!lstatSync(file).isFile() || !readFileSync(file).equals(readFileSync(join(source, name)))) {
        throw new Error('Client core changed while packing: ' + name);
      }
    }
    for (const name of files) unlinkSync(join(bundle, name));
    rmdirSync(bundle);
  } else {
    mkdirSync(bundle);
    for (const name of files) {
      const from = join(source, name);
      if (!lstatSync(from).isFile()) throw new Error('Not a client core source file: ' + name);
      copyFileSync(from, join(bundle, name));
    }
  }
}
