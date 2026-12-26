// Makes the generated files from tokens.json. Plain Node, no packages.
//   node build.mjs          checks the contrast, then writes the generated files
//   node build.mjs --check  writes nothing, fails when a file is out of date
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = new URL('./', import.meta.url);
export const readShared = name => readFileSync(new URL(name, HERE), 'utf8').replace(/\r\n/g, '\n');
export const tokens = JSON.parse(readShared('tokens.json'));
export const THEMES = ['dark', 'light'];

/* ---------- colour ---------- */

/** All colour values of one theme and one program, as written in tokens.json. */
export function palette(t, theme, app, more = false) {
  const p = Object.fromEntries(Object.entries(t.color).map(([k, v]) => [k, v[theme]]));
  Object.assign(p, t.apps[app][theme]);
  if (more) for (const [k, from] of Object.entries(t.moreContrast)) if (k !== 'about') p[k] = t.color[from][theme];
  return p;
}

/** A value (#RRGGBB, rgba(), "{name} 7%" or a name) as [r, g, b, alpha]. */
function parse(value, p) {
  let m;
  if (p[value]) return parse(p[value], p);
  if ((m = /^#([0-9a-f]{6})$/i.exec(value))) return [0, 2, 4].map(i => parseInt(m[1].slice(i, i + 2), 16)).concat(1);
  if ((m = /^rgba\(([\d.]+),([\d.]+),([\d.]+),([\d.]+)\)$/.exec(value))) return m.slice(1).map(Number);
  if ((m = /^\{([\w-]+)\} ([\d.]+)%$/.exec(value))) return [...parse(m[1], p).slice(0, 3), m[2] / 100];
  throw new Error(`Unknown colour "${value}"`);
}
const over = (top, under) => [0, 1, 2].map(i => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
const luminance = c => [.2126, .7152, .0722].reduce((sum, f, i) => {
  const v = c[i] / 255;
  return sum + f * (v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
}, 0);
export function ratio(a, b) {
  const [x, y] = [luminance(a), luminance(b)].sort((m, n) => n - m);
  return (x + .05) / (y + .05);
}
/** Contrast of `front` on the surfaces in `layers`, given from the bottom up. */
export function contrast(front, layers, p) {
  const under = layers.map(l => parse(l, p)).reduce((below, layer) => over(layer, below), [0, 0, 0, 1]);
  return ratio(over(parse(front, p), under), under);
}

/** The colour behind a number of the 256-colour terminal palette (16 to 255). */
export function ansi256(n) {
  if (n >= 232) return Array(3).fill(8 + (n - 232) * 10).concat(1);
  const step = [0, 95, 135, 175, 215, 255], i = n - 16;
  return [step[Math.floor(i / 36)], step[Math.floor(i / 6) % 6], step[i % 6], 1];
}

/** Every pair that is measured: { where, what, value, least }. */
export function measure(t) {
  const out = [];
  for (const theme of THEMES) for (const app of Object.keys(t.apps)) for (const more of [false, true]) {
    const p = palette(t, theme, app, more);
    for (const [what, front, layers, least] of t.contrast.pairs) {
      out.push({ where: `${theme}, ${app}${more ? ', more contrast' : ''}`, what, least, value: contrast(front, layers, p) });
    }
  }
  const term = (what, spec, limits) => {
    for (const [paper, bg] of [['black', [0, 0, 0, 1]], ['white', [255, 255, 255, 1]]]) {
      out.push({ where: `terminal on ${paper}`, what: `${what}, truecolor`, least: limits.min, value: ratio(parse(spec.truecolor, {}), bg) });
      out.push({ where: `terminal on ${paper}`, what: `${what}, 256 colours`, least: limits.min256, value: ratio(ansi256(spec.ansi256), bg) });
    }
  };
  if (!t.terminal) return out;
  for (const [name, r] of Object.entries(t.terminal.roles)) term(name, r, r);
  for (const app of Object.keys(t.apps)) term(`accent of ${app}`, t.terminal.accent[app], t.terminal.accent);
  return out;
}
export const failures = t => measure(t).filter(m => m.value < m.least)
  .map(m => `${m.what} (${m.where}): ${m.value.toFixed(2)}, needs ${m.least}`);

/* ---------- programs that look alike ---------- */

/** Distance between two colours as the eye sees it (OKLab). 0 is the same, black to white is 1. */
function distance(a, b) {
  const lab = value => {
    const [r, g, u] = parse(value, {}).slice(0, 3).map(c => { const v = c / 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
    const l = Math.cbrt(.4122214708 * r + .5363325363 * g + .0514459929 * u);
    const m = Math.cbrt(.2119034982 * r + .6806995451 * g + .1073969566 * u);
    const s = Math.cbrt(.0883024619 * r + .2817188376 * g + .6299787005 * u);
    return [.2104542553 * l + .793617785 * m - .0040720468 * s, 1.9779984951 * l - 2.428592205 * m + .4505937099 * s, .0259040371 * l + .7827717662 * m - .808675766 * s];
  };
  const [x, y] = [lab(a), lab(b)];
  return Math.hypot(...x.map((v, i) => v - y[i]));
}
/** Notes, not errors: two programs with the same terminal number or nearly the same accent. */
export function alike(t) {
  const out = [], names = Object.keys(t.apps), accent = t.terminal?.accent;
  names.forEach((a, i) => names.slice(i + 1).forEach(b => {
    if (accent && accent[a].ansi256 === accent[b].ansi256) out.push(`${a} and ${b} have the same 256-colour number, ${accent[a].ansi256}.`);
    for (const theme of THEMES) {
      const d = distance(t.apps[a][theme].accent, t.apps[b][theme].accent);
      if (d < t.accentApart.least) out.push(`${a} and ${b} have nearly the same ${theme} accent (${d.toFixed(3)} apart, ${t.accentApart.least} is better).`);
    }
  }));
  return out;
}

/* ---------- names and values that are the same in both themes ---------- */

const rem = px => `${+(px / 16).toFixed(4)}rem`.replace(/^0\./, '.');
/** [name, value, use] of everything that is not a colour. */
function fixed(t) {
  const plain = (group, name) => Object.entries(t[group]).map(([k, v]) => [name(k), v.value, v.use]);
  return [
    ...plain('font', k => `font-${k}`),
    ...Object.entries(t.text).flatMap(([k, v]) => [[`text-size-${k}`, rem(v.size), v.use], [`line-${k}`, rem(v.line)]]),
    ...plain('weight', k => `weight-${k}`),
    ...plain('space', k => `space-${k}`),
    ...plain('corner', k => `corner-${k}`),
    ...plain('height', k => `height-${k}`),
    ...plain('width', k => `width-${k}`),
    ...plain('motion', k => (k === 'ease' ? 'ease' : `time-${k}`)),
    ...plain('layer', k => `layer-${k}`),
    ['shadow', t.shadow.value, t.shadow.use],
  ];
}

/* ---------- frost-tokens.css ---------- */

/** The colours for terminals. A copy for a program with a window only has none (copy.mjs of the guide). */
const terminal = tokens.terminal ? await import('./terminal.mjs') : null;

const NOTE = `Version ${tokens.version}. Made by build.mjs from tokens.json. Do not edit it by hand.`;

function tokensCss(t) {
  const v = name => `--${t.prefix}-${name}`;
  const css = value => value.replace(/^\{([\w-]+)\} ([\d.]+%)$/, (_, name, part) => `color-mix(in srgb, var(${v(name)}) ${part}, transparent)`);
  const block = (selector, lines, pad) => [`${pad}${selector} {`, ...lines.map(l => `${pad}  ${l}`), `${pad}}`].join('\n');
  const colours = (theme, notes) => [`color-scheme: ${theme};`, ...Object.entries(t.color)
    .map(([k, c]) => `${v(k)}: ${css(c[theme])};${notes ? ` /* ${c.use} */` : ''}`)];
  const accents = (theme, app) => Object.entries(t.apps[app][theme]).map(([k, c]) => `${v(k)}: ${c};`);
  const more = theme => Object.entries(t.moreContrast).filter(([k]) => k !== 'about').map(([k, from]) => `${v(k)}: ${t.color[from][theme]};`);
  /* The program may be named on the element with the theme, inside it, or outside it. */
  const appIn = (theme, app) => [`[data-theme=${theme}][data-app=${app}]`, `[data-theme=${theme}] [data-app=${app}]:not([data-theme])`,
    `[data-app=${app}] [data-theme=${theme}]:not([data-app])`].join(', ');
  const themed = (theme, name, pad, notes) => [block(name === 'dark' ? ':root, [data-theme=dark]' : `[data-theme=${name}]`, colours(theme, notes), pad),
    ...Object.keys(t.apps).map(app => block((name === 'dark' ? `[data-app=${app}], ` : '') + appIn(name, app), accents(theme, app), pad))].join('\n');
  const everything = Object.keys(t.apps);

  return `/* Frost tokens. ${NOTE}

   Put two attributes on <html>:
     data-theme="dark | light | system"   dark when it is missing, system follows the computer
     data-app="${everything.join(' | ')}"      sets the one accent; ${t.defaultApp} when it is missing
   Everything is in the cascade layer "frost", so a rule of your own outside a layer wins. */

${t.fontFiles.map(f => `@font-face {
  font-family: "${f.family}";
  font-weight: ${f.weight};
  font-display: swap;
  src: url("${f.file}") format("woff2");${f.range ? `\n  unicode-range: ${f.range};` : ''}
}`).join('\n')}

@layer frost {
${block(':root', fixed(t).map(([k, value, use]) => `${v(k)}: ${value};${use ? ` /* ${use} */` : ''}`), '  ')}

  /* The accent of a page that names no program.
${Object.entries(t.accentUse).map(([k, use]) => `     ${v(k)}: ${use}`).join('\n')} */
${block(':root', accents('dark', t.defaultApp), '  ')}
${block('[data-theme=light]', accents('light', t.defaultApp), '  ')}

  /* Dark */
${themed('dark', 'dark', '  ', true)}

  /* Light */
${themed('light', 'light', '  ', false)}

  /* As the computer: the dark values, and the light ones when the computer is light */
  @media (prefers-color-scheme: dark) {
${block('[data-theme=system]', colours('dark'), '    ')}
${everything.map(app => block(appIn('system', app), accents('dark', app), '    ')).join('\n')}
  }
  @media (prefers-color-scheme: light) {
${block('[data-theme=system]', accents('light', t.defaultApp), '    ')}
${themed('light', 'system', '    ')}
  }

  /* The person asked for more contrast: outlines and quiet text step up */
  @media (prefers-contrast: more) {
${block(':root, [data-theme=dark]', more('dark'), '    ')}
${block('[data-theme=light]', more('light'), '    ')}
  }
  @media (prefers-contrast: more) and (prefers-color-scheme: dark) {
${block('[data-theme=system]', more('dark'), '    ')}
  }
  @media (prefers-contrast: more) and (prefers-color-scheme: light) {
${block('[data-theme=system]', more('light'), '    ')}
  }

  /* Paper is white: print always uses the light values */
  @media print {
${block(':root, [data-theme]', [...colours('light'), ...accents('light', t.defaultApp)], '    ')}
${everything.map(app => block(['', ...['dark', 'light', 'system'].map(n => appIn(n, app))].map((s, i) => (i ? s : `[data-app=${app}]`)).join(', '), accents('light', app), '    ')).join('\n')}
  }
}
`;
}

/* ---------- frost-tailwind.css ---------- */

function tailwindCss(t) {
  const names = [...Object.keys(t.color), ...Object.keys(t.accentUse)];
  const line = (key, name) => `  --${key}: var(--${t.prefix}-${name});`;
  return `/* Frost for Tailwind 4. ${NOTE}

   In your main style sheet, in this order:
     @import "./frost/frost-tailwind.css";
     @import "tailwindcss";
     @import "./frost/frost-tokens.css";
     @import "./frost/frost.css";
   Then write bg-frost, text-text-2, border-edge, rounded-panel, text-title, h-control, max-w-page.
   The first line below sets the order: Tailwind's reset, then Frost, then your utilities on top. */

@layer theme, base, frost, components, utilities;

@custom-variant dark {
  &:where([data-theme=dark], [data-theme=dark] *) { @slot; }
  @media (prefers-color-scheme: dark) {
    &:where([data-theme=system], [data-theme=system] *) { @slot; }
  }
}

@theme inline {
${names.map(n => line(`color-${n}`, n)).join('\n')}
${Object.keys(t.font).map(n => line(`font-${n}`, `font-${n}`)).join('\n')}
${Object.keys(t.text).map(n => `${line(`text-${n}`, `text-size-${n}`)}\n${line(`text-${n}--line-height`, `line-${n}`)}`).join('\n')}
${Object.keys(t.weight).map(n => line(`font-weight-${n}`, `weight-${n}`)).join('\n')}
${Object.keys(t.corner).map(n => line(`radius-${n}`, `corner-${n}`)).join('\n')}
${Object.keys(t.height).map(n => line(`spacing-${n}`, `height-${n}`)).join('\n')}
${Object.keys(t.width).map(n => line(`container-${n}`, `width-${n}`)).join('\n')}
${line('ease-frost', 'ease')}
  --shadow-over: var(--${t.prefix}-shadow) var(--${t.prefix}-shade);
}

/* Breakpoints cannot be variables. Write max-narrow: and max-middle: for the smaller side. */
@theme {
${Object.entries(t.breakpoint).map(([n, b]) => `  --breakpoint-${n}: ${parseFloat(b.value)}rem;`).join('\n')}
}
`;
}

/** The generated files: name to text. */
export const render = t => ({
  'frost-tokens.css': tokensCss(t),
  'frost-tailwind.css': tailwindCss(t),
  ...(terminal && t.terminal ? terminal.render(t, NOTE) : {}),
});

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const bad = failures(tokens);
  if (bad.length) {
    console.error(`Too little contrast, nothing written:\n  ${bad.join('\n  ')}`);
    process.exit(1);
  }
  const check = process.argv.includes('--check');
  let old = 0;
  for (const [name, text] of Object.entries(render(tokens))) {
    let now = '';
    try { now = readShared(name); } catch { /* not made yet */ }
    if (now === text) continue;
    old++;
    if (check) console.error(`${name} is out of date. Run: node build.mjs`);
    else { writeFileSync(new URL(name, HERE), text); console.log(`wrote ${name}`); }
  }
  for (const note of alike(tokens)) console.log(`Note: ${note}`);
  console.log(`${measure(tokens).length} contrast checks passed.${old || check ? '' : ' Every file was up to date.'}`);
  if (check && old) process.exit(1);
}
