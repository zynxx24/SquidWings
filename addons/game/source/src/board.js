// Leaderboard mode tarung kill: papan mini di HUD (3 teratas + posisi kamu) dan papan penuh (tahan Tab / ketuk papan mini).
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

function row(r, rank, target) {
  const d = el('div', 'lb-row' + (r.you ? ' you' : '') + (r.alive ? '' : ' down'));
  d.append(el('em', '', String(rank)), el('b', r.human ? 'hum' : '', r.you ? 'KAMU' : r.name), el('span', '', String(r.kills)));
  const bar = el('i');
  const fill = el('s');
  fill.style.transform = `scaleX(${Math.min(1, r.kills / target).toFixed(3)})`;
  bar.appendChild(fill);
  d.appendChild(bar);
  return d;
}

export function createBoard(mini, full) {
  let lastKey = '';
  return {
    update(rows, target, fullOpen) {
      // susun ulang DOM hanya bila urutan atau angka berubah
      const key = rows.map((r) => r.name + ':' + r.kills + ':' + (r.alive ? 1 : 0)).join('|') + (fullOpen ? '#' : '');
      if (key === lastKey) return;
      lastKey = key;
      mini.textContent = '';
      const youIx = rows.findIndex((r) => r.you);
      rows.slice(0, 3).forEach((r, i) => mini.appendChild(row(r, i + 1, target)));
      if (youIx >= 3) mini.appendChild(row(rows[youIx], youIx + 1, target));
      if (!fullOpen) return;
      const list = full.querySelector('.lb-list');
      list.textContent = '';
      rows.forEach((r, i) => {
        const d = row(r, i + 1, target);
        d.appendChild(el('small', '', r.deaths + ' T'));
        list.appendChild(d);
      });
    },
    reset() { lastKey = ''; mini.textContent = ''; },
  };
}
