// Copy buttons on the command blocks. The page works without this file; it only adds the button's job.
document.querySelectorAll('[data-copy]').forEach((button) => {
  const source = document.getElementById(button.dataset.copy);
  const status = button.parentElement.querySelector('[role="status"]');
  if (!source || !navigator.clipboard) {
    button.hidden = true;
    return;
  }
  const label = button.textContent;
  button.addEventListener('click', async () => {
    // Only the commands: prompts and "# ..." notes stay out of what is pasted.
    const text = source.innerText
      .split('\n')
      .map((line) => line.replace(/^(\$|PS>)\s*/, '').replace(/\s+#.*$/, '').trimEnd())
      .filter(Boolean)
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = button.dataset.done;
      button.classList.add('is-done');
      if (status) status.textContent = button.dataset.done;
    } catch {
      button.textContent = button.dataset.fail;
      if (status) status.textContent = button.dataset.fail;
    }
    setTimeout(() => {
      button.textContent = label;
      button.classList.remove('is-done');
      if (status) status.textContent = '';
    }, 2200);
  });
});
