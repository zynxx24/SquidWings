import { build } from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';

const root = path.dirname(new URL(import.meta.url).pathname);
const DEBUG = process.argv.includes('--debug');
// --addon: halaman untuk SquidWings (addons/game/web/static). CSP server hanya menerima skrip dari file,
// jadi JS ditulis ke game.js, bukan disisipkan ke HTML. --out=<folder>: tulis ke folder lain (uji mabar).
const ADDON = process.argv.includes('--addon');
const res = await build({
  entryPoints: [path.join(root, 'src/main.js')],
  bundle: true, minify: !DEBUG, format: 'iife', target: ['chrome100', 'safari15'],
  write: false, legalComments: 'none', logLevel: 'warning',
});
let js = res.outputFiles[0].text.replace(/<\/script/gi, '<\\/script');

const b64 = (p) => fs.readFileSync(path.join(root, 'node_modules/@fontsource', p)).toString('base64');
const face = (fam, file, w) => `@font-face{font-family:"${fam}";font-weight:${w};font-display:block;src:url(data:font/woff2;base64,${b64(file)}) format("woff2")}`;
const fonts = [
  face('Fraunces', 'fraunces/files/fraunces-latin-600-normal.woff2', 600),
  face('Fraunces', 'fraunces/files/fraunces-latin-700-normal.woff2', 700),
  face('Plus Jakarta Sans', 'plus-jakarta-sans/files/plus-jakarta-sans-latin-500-normal.woff2', 500),
  face('Plus Jakarta Sans', 'plus-jakarta-sans/files/plus-jakarta-sans-latin-700-normal.woff2', 700),
].join('\n');
const css = fs.readFileSync(path.join(root, 'src/style.css'), 'utf8');
let html = fs.readFileSync(path.join(root, 'src/index.template.html'), 'utf8');
html = html.replace('/*__FONTS__*/', () => fonts).replace('/*__CSS__*/', () => css);
if (ADDON) {
  const to = process.argv.find((a) => a.startsWith('--out=')), out = to ? path.resolve(to.slice(6)) : path.join(root, '..', 'web', 'static');
  fs.mkdirSync(out, { recursive: true });
  fs.writeFileSync(path.join(out, 'game.js'), res.outputFiles[0].text);
  fs.writeFileSync(path.join(out, 'index.html'), html.replace(/<script>\s*\/\*__JS__\*\/\s*<\/script>/, '<script src="/static/game/game.js"></script>'));
  process.stdout.write(`OK addon web/static: ${(html.length / 1024).toFixed(0)} KB html, ${(js.length / 1024).toFixed(0)} KB js\n`);
  process.exit(0);
}
html = html.replace('/*__JS__*/', () => js);
fs.mkdirSync(path.join(root, 'dist'), { recursive: true });
const out = DEBUG ? 'dist/debug.html' : 'dist/index.html';
fs.writeFileSync(path.join(root, out), html);
if (!DEBUG) fs.copyFileSync(path.join(root, out), path.join(root, 'riso-range.html'));
process.stdout.write(`OK ${out} ${(html.length / 1024).toFixed(0)} KB total, ${(js.length / 1024).toFixed(0)} KB js\n`);
