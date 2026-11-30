// Di dalam SquidWings (add-on game): halaman ini tampil di frame shell. Shell menunggu pesan "sq-ready" sebelum
// menyembunyikan layar muatnya, dan mengirim "sq-visible" saat pengguna pindah ke chat atau kembali ke game.
// Selama frame tersembunyi game tidak menggambar apa pun, supaya laptop atau HP tidak panas tanpa alasan.
// Dibuka langsung (bukan di frame), modul ini tidak melakukan apa-apa.

export function connectShell(onVisible) {
  if (window.parent === window) return false;
  window.addEventListener('message', (e) => {
    if (e.origin !== location.origin || e.source !== window.parent || !e.data) return;
    if (e.data.type === 'sq-visible') onVisible(e.data.visible !== false);
  });
  window.parent.postMessage({ type: 'sq-ready' }, location.origin);
  return true;
}
