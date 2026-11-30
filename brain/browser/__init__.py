"""The digital assistant's browser: it works in Chrome for the user, with the user's accounts.

* ``profiles``: the Chrome profiles on this machine and the assistant's own twin of each one.
* ``history``: find a site from the user's history and bookmarks, the way the address bar does.
* ``files``: find the file a task names, in any of the user's folders.
* ``logins``: email and password per site, encrypted; typed into the page, never shown to the model.
* ``cdp``: a small Chrome DevTools Protocol client.
* ``session``: one Chrome per chat and account, with numbered page elements, actions, uploads, and the
  hand-over to the user when a site asks for a human (CAPTCHA, device check, 2-step verification).

The plan and its reasons are in ``docs/KAJIAN_ASISTEN_DIGITAL.md``.
"""
