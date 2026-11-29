package webextract

import (
	"strings"
	"testing"
)

// The page used to calibrate against Python (tools/web_search/web_reader.py extract_page with
// markdownify and markdown_compact); want is Python's output for it, byte for byte.
const calibration = `<html><head><title>  Judul   Halaman </title><meta property="article:published_time" content="2026-11-29T10:00:00Z"></head><body>
<nav class="menu">Beranda | Kontak</nav>
<div class="share-buttons">Bagikan</div>
<article><h1>Berita <em>Besar</em></h1>
<p>Paragraf   pertama dengan <a href="https://x.test?utm_source=a">tautan</a> dan <strong>tebal</strong> serta <i>miring</i>.<br>Baris kedua.</p>
<div>Teks di div <span>dan span</span></div>
<ul><li>Satu</li><li>Dua<ul><li>Dua A</li></ul></li></ul>
<ol start="3"><li>Tiga</li><li>Empat</li></ol>
<blockquote><p>Kutipan penting</p></blockquote>
<pre><code class="language-python">def f():
    return 1_000 * 2</code></pre>
<p>Kode <code>x_y</code> dan bintang * serta garis_bawah.</p>
<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>
<hr><img src="https://x.test/a.png" alt="gambar"><h3>Sub</h3><p>Akhir.</p>
<section><p>Seksi</p></section><figure><figcaption>Keterangan</figcaption></figure>
</article><footer>Hak cipta</footer></body></html>`

const want = "# Berita *Besar*\n" +
	"Paragraf pertama dengan tautan dan **tebal** serta *miring*. Baris kedua.\n\n" +
	"Teks di div dan span\n\n" +
	"- Satu\n- Dua\n  - Dua A\n\n" +
	"3. Tiga\n4. Empat\n\n" +
	"> Kutipan penting\n\n" +
	"```\ndef f():\n    return 1_000 * 2\n```\n\n" +
	"Kode `x_y` dan bintang * serta garis_bawah.\n\n" +
	"|A|B|\n|-|-|\n|1|2|\n\n" +
	"### Sub\nAkhir.\n\n" +
	"Seksi\n\n" +
	"Keterangan"

func TestMatchesPythonOnTheCalibrationPage(t *testing.T) {
	page := Extract(calibration)
	if page.Title != "Judul   Halaman" || page.Published != "2026-11-29T10:00:00Z" {
		t.Fatalf("meta: %q %q", page.Title, page.Published)
	}
	if page.Text != want {
		t.Fatalf("text differs from Python's.\n--- got ---\n%s\n--- want ---\n%s", page.Text, want)
	}
}

func TestChromeGoesAndTheLongestArticleWins(t *testing.T) {
	long := strings.Repeat("Isi utama artikel yang panjang. ", 30)
	page := Extract(`<html><body><div id="cookie-consent">Terima cookie</div><div class="sidebar-left">Menu</div>
		<article><p>Pendek.</p></article><article><p>` + long + `</p></article>
		<div class="related-posts">Lainnya</div><script>alert(1)</script></body></html>`)
	for _, gone := range []string{"Terima cookie", "Menu", "Lainnya", "alert", "Pendek."} {
		if strings.Contains(page.Text, gone) {
			t.Errorf("%q should be gone: %q", gone, page.Text)
		}
	}
	if !strings.HasPrefix(page.Text, "Isi utama artikel") {
		t.Errorf("the longest article should be the body: %q", page.Text[:min(80, len(page.Text))])
	}
}

func TestThinArticleFallsBackToTheBodyAndDatesComeFromTime(t *testing.T) {
	page := Extract(`<html><body><p>Teks di luar.</p><article><p>Kecil.</p></article><time datetime="2026-01-02">2 Jan</time></body></html>`)
	if !strings.Contains(page.Text, "Teks di luar.") || page.Published != "2026-01-02" {
		t.Fatalf("got %q / %q", page.Text, page.Published)
	}
}

func TestBrokenMarkupStillReads(t *testing.T) {
	page := Extract(`<p>Satu<p>Dua <b>tebal<li>tiga`)
	for _, want := range []string{"Satu", "Dua", "tebal", "tiga"} {
		if !strings.Contains(page.Text, want) {
			t.Errorf("missing %q in %q", want, page.Text)
		}
	}
}
