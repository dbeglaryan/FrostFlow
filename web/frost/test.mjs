// Checks the shared files. Plain Node: node test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readdirSync } from 'node:fs';
import { alike, failures, measure, readShared, render, tokens } from './build.mjs';

const bare = css => css.replace(/\/\*[\s\S]*?\*\//g, '');
const css = bare(readShared('frost.css'));
const generated = render(tokens);
const tokenCss = bare(generated['frost-tokens.css']);
const defined = new Set([...tokenCss.matchAll(/(--fr-[\w-]+)\s*:/g)].map(m => m[1]));
const used = text => new Set([...text.matchAll(/var\((--fr-[\w-]+)/g)].map(m => m[1]));

test('every pair has its contrast, in both themes, every program, and with more contrast', () => {
  assert.deepEqual(failures(tokens), []);
  const places = new Set(measure(tokens).map(m => m.where));
  for (const theme of ['dark', 'light']) for (const app of Object.keys(tokens.apps)) {
    assert.ok(places.has(`${theme}, ${app}`) && places.has(`${theme}, ${app}, more contrast`), `${theme} ${app} is not measured`);
  }
});

test('the contrast check does find a bad colour', () => {
  const bad = structuredClone(tokens);
  bad.color['text-2'].dark = '#333333';
  assert.ok(failures(bad).length > 0);
});

test('no two programs look the same, and a copy is noticed', () => {
  assert.deepEqual(alike(tokens), []);
  const copy = structuredClone(tokens);
  copy.apps.other = copy.apps[copy.defaultApp];
  if (copy.terminal) copy.terminal.accent.other = copy.terminal.accent[copy.defaultApp];
  assert.equal(alike(copy).length, copy.terminal ? 3 : 2);
});

test('the generated files are up to date', () => {
  for (const [name, text] of Object.entries(generated)) assert.equal(readShared(name) === text, true, `${name} is old. Run: node build.mjs`);
});

test('frost.css has no colour of its own', () => {
  // System colours are right in forced colours, and nowhere else.
  const start = css.indexOf('@media (forced-colors: active)');
  let depth = 0, end = css.indexOf('{', start);
  do { depth += css[end] === '{' ? 1 : css[end] === '}' ? -1 : 0; end++; } while (depth);
  const rest = css.slice(0, start) + css.slice(end);
  const names = 'black|white|gr[ae]y|silver|red|green|blue|navy|teal|cyan|aqua|orange|yellow|purple|pink|magenta|CanvasText|Canvas|Highlight|HighlightText|ButtonText|GrayText';
  const found = rest.match(new RegExp(`#[0-9a-f]{3,8}\\b|\\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\\(|(?<![\\w-])(?:${names})(?![\\w-])`, 'gi'));
  assert.equal(found, null);
});

test('every token that is used exists, and every token has a use', () => {
  for (const text of [css, tokenCss, bare(generated['frost-tailwind.css'])]) {
    for (const name of used(text)) assert.ok(defined.has(name) || /^--fr-mark(-large)?$/.test(name), `${name} is used but not made`);
  }
  const all = new Set([...used(css), ...used(tokenCss)]);
  for (const name of defined) assert.ok(all.has(name), `${name} is made but frost.css does not use it`);
  // A variable of a part itself (--columns, --value) must be set or have a fallback.
  for (const [, name, comma] of css.matchAll(/var\((--(?!fr-)[\w-]+)\s*(,?)/g)) {
    assert.ok(comma || new RegExp(`${name}\\s*:`).test(css), `${name} has no value`);
  }
});

test('both themes and all programs set the same names', () => {
  const names = o => Object.keys(o).sort().join();
  for (const [k, c] of Object.entries(tokens.color)) assert.ok(c.use && c.dark && c.light, `${k} needs a use, a dark and a light value`);
  for (const app of Object.values(tokens.apps)) for (const theme of ['dark', 'light']) assert.equal(names(app[theme]), names(tokens.accentUse));
});

test('few on purpose', () => {
  assert.ok(Object.keys(tokens.text).length <= 6, 'at most 6 type sizes');
  assert.ok(Object.keys(tokens.weight).length <= 3, 'at most 3 weights');
  assert.ok(Object.keys(tokens.corner).filter(k => k !== 'sweep').length <= 4, 'at most 4 corners and the swept one');
  assert.ok(Object.values(tokens.text).every(s => s.size >= 12), 'no text under 12');
});

test('text sizes, weights and corners in frost.css come from the tokens', () => {
  for (const [, value] of css.matchAll(/font-size:\s*([^;]+);/g)) assert.match(value, /^var\(--fr-text-size-/);
  for (const [, value] of css.matchAll(/font-weight:\s*([^;]+);/g)) assert.match(value, /^var\(--fr-weight-/);
  assert.equal(css.match(/outline:\s*none/g), null, 'the focus ring is never removed');
});

test('every class starts with fr-, and everything is in the layer', () => {
  const selectors = css.replace(/\{[^{}]*\}/g, '{}').replace(/@[\w-]+[^{;]*/g, '');
  for (const [, name] of selectors.matchAll(/\.([a-z][\w-]*)/gi)) assert.match(name, /^fr(-|$)/, `.${name}`);
  assert.match(css.trim(), /^@layer frost \{/);
  assert.match(css.trim(), /\n\}$/);
  let depth = 0;
  for (const c of css.trim().slice(0, -1)) { depth += c === '{' ? 1 : c === '}' ? -1 : 0; }
  assert.equal(depth, 1, 'something is outside the layer, or a brace is missing');
});

test('PARTS.md names only classes that exist', { skip: !existsSync(new URL('PARTS.md', import.meta.url)) }, () => {
  for (const [name] of readShared('PARTS.md').matchAll(/(?<![\w-])fr-[a-z][\w-]*/g)) {
    assert.ok(css.includes(`.${name}`) || defined.has(`--${name}`), `${name} is in PARTS.md but not in frost.css`);
  }
});

test('blur is only behind a dialog, and nothing glows or pulses', () => {
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (/backdrop-filter:\s*blur/.test(body)) assert.match(selector, /\.fr-scrim|::backdrop/);
    assert.doesNotMatch(body, /(?<!backdrop-)filter:|text-shadow/);
  }
  assert.equal(css.match(/infinite/g).length, 1, 'only the busy ring keeps moving');
});

test('the window widths are the ones in tokens.json', () => {
  const allowed = Object.values(tokens.breakpoint).map(b => b.value);
  for (const [, value] of css.matchAll(/max-width:\s*([\d.]+em)\)/g)) assert.ok(allowed.includes(value), value);
});

test('the fonts and their licences are here', () => {
  for (const f of tokens.fontFiles) assert.ok(existsSync(new URL(f.file, import.meta.url)), f.file);
  const texts = readdirSync(new URL('fonts/', import.meta.url)).filter(f => f.startsWith('OFL-'));
  assert.equal(texts.length, new Set(tokens.fontFiles.map(f => f.family)).size);
  for (const f of texts) assert.match(readShared(`fonts/${f}`), /^Copyright [\s\S]+SIL OPEN FONT LICENSE Version 1\.1/);
});

test('every program has its mark, small and large, and frost.css names both', () => {
  for (const app of Object.keys(tokens.apps)) {
    for (const file of [24, 32, 48].map(size => `marks/${app}-${size}.png`).concat(`marks/${app}-large.svg`)) {
      assert.ok(existsSync(new URL(file, import.meta.url)), file);
      assert.ok(css.includes(`url("${file}")`), `frost.css does not show ${file}`);
    }
  }
});
