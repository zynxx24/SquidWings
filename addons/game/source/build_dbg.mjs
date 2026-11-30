// Versi tanpa minify untuk debug: dist/debug.html
process.argv.push('--debug');
await import('./build.mjs');
