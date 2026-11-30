// Before a render (package.json "prerender"): write each scene's start (where the one before ends) and the video's
// length into index.html, so the file says exactly what the page plays.
import { readFileSync, writeFileSync } from 'node:fs';

const file = new URL('../index.html', import.meta.url);
const before = readFileSync(file, 'utf8');
const round = (v) => Math.round(v * 1000) / 1000;
let at = 0;
let html = before.replace(
  /(<div id="adegan-\d+" class="clip adegan[^"]*" data-start=")([\d.]+)(" data-duration=")([\d.]+)(")/g,
  (all, open, start, middle, length, close) => {
    const here = round(at);
    at += Math.max(1, Number(length) || 3);
    return `${open}${here}${middle}${length}${close}`;
  },
);
const total = round(at);
html = html.replace(/(data-composition-id="main" data-start="0" data-duration=")[\d.]+(")/, `$1${total}$2`);
html = html.replace(/(<div id="(?:latar|garis)" class="clip" data-start="0" data-duration=")[\d.]+(")/g, `$1${total}$2`);
if (html !== before) writeFileSync(file, html);
console.log(`Durasi video ${String(total).replace('.', ',')} detik.`);
