/* Text from a model, a file or the web may carry HTML. It may format, but never restyle the page, build forms or
   take the app's own ids and classes: one <style> in an answer blanked the whole app, even after a reload. */
(() => {
  'use strict';
  const purify = window.DOMPurify;
  if (!purify) return;
  const BLOCKED = {
    FORBID_TAGS: ['style', 'form', 'button', 'textarea', 'select', 'option', 'optgroup', 'label', 'fieldset', 'legend',
      'dialog', 'iframe', 'frame', 'object', 'embed', 'link', 'meta', 'base', 'datalist', 'output', 'menu'],
    FORBID_ATTR: ['style', 'id', 'name', 'for', 'form', 'formaction', 'autofocus', 'tabindex', 'accesskey',
      'contenteditable', 'popover', 'popovertarget', 'draggable'],
  };
  // The classes Markdown code blocks carry; any other class could borrow the app's layout (a full-screen overlay).
  const CLASS_OK = /^(language-[\w+#.-]+|hljs(-[\w-]+)?)$/;
  purify.addHook('uponSanitizeAttribute', (_node, data) => {
    if (data.attrName !== 'class') return;
    data.attrValue = data.attrValue.split(/\s+/).filter(name => CLASS_OK.test(name)).join(' ');
    if (!data.attrValue) data.keepAttr = false;
  });
  purify.addHook('afterSanitizeAttributes', node => {
    if (node.tagName === 'A') {
      node.setAttribute('target', '_blank');
      node.setAttribute('rel', 'noopener noreferrer');
    }
    // A task list's checkbox stays, read-only; any other input is a form field and goes.
    if (node.tagName === 'INPUT') {
      if (node.getAttribute('type') === 'checkbox') node.setAttribute('disabled', '');
      else node.remove();
    }
  });
  window.sqClean = (html, config) => purify.sanitize(html, { ...BLOCKED, ...config });
})();
