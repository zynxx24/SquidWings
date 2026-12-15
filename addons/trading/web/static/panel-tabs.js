/* The right column's three tabs: Manual (the ticket and the market tools), Learning (everything that trains a model) and
   AI trade (everything an AI plans or trades with). A pane keeps its id and its own code; a tab only decides which group is
   on show. A dot on a tab says something in it is running, so a running auto trade or a training never hides behind
   another tab. Text only reaches the page through textContent and attributes. */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $ } = T;
  const KEY = "trade:side-tab";
  const NAMES = ["manual", "learn", "ai"];
  const LABEL = { manual: "Manual", learn: "Learning", ai: "AI trade" };
  const right = $("right");
  const tabs = NAMES.map((name) => {
    const button = $(`stab-${name}`);
    return { name, button, panel: $(`spane-${name}`), dot: button.querySelector(".tabdot"), scroll: 0 };
  });
  let current = "manual";

  const remembered = () => {
    try {
      const name = localStorage.getItem(KEY);
      return NAMES.includes(name) ? name : null;
    } catch { return null; }
  };
  const remember = (name) => {
    try { localStorage.setItem(KEY, name); } catch { /* a private window: the tab is simply not remembered */ }
  };

  /* Show one tab. ``top`` starts at the top of the column (the ticket was just filled), ``focus`` moves the keyboard focus to
     the tab, and ``catchUp`` has the panes that were out of sight load at once: a folded or hidden pane polls slowly. */
  T.showTab = (name, { focus = false, top = false, catchUp = true } = {}) => {
    const next = tabs.find((t) => t.name === name);
    if (!next) return;
    const changed = next.name !== current;
    if (changed) tabs.find((t) => t.name === current).scroll = right.scrollTop;
    for (const t of tabs) {
      const on = t === next;
      t.button.classList.toggle("on", on);
      t.button.setAttribute("aria-selected", String(on));
      t.button.tabIndex = on ? 0 : -1;
      t.panel.hidden = !on;
    }
    current = next.name;
    remember(current);
    if (top) {
      right.scrollTop = 0;
      $("sidetabs").scrollIntoView({ block: "start" });      // a phone scrolls the page, not the column
    } else if (changed) {
      right.scrollTop = next.scroll;       // back where it was left; a click on the tab already shown stays where it is
    }
    if (focus) next.button.focus();
    if (changed && catchUp) {
      for (const pane of next.panel.querySelectorAll("details.pane[open]")) pane.dispatchEvent(new Event("toggle"));
    }
  };

  // ── what is running now, read from the status pills the panels already keep up to date ──
  const has = (id, cls) => $(id).classList.contains(cls);
  const SIGNS = {
    learn: [() => has("cl-pill", "demo"), () => has("train-pill", "demo"), () => has("an-brain-pill", "warn"),
      () => $("rust-pill").textContent.startsWith("melatih")],
    ai: [() => has("sim-pill", "demo"), () => has("council-pill", "demo")],
  };
  const WHY = { learn: { on: "ada model yang sedang dilatih" }, ai: { on: "simulasi atau dewan sedang jalan", live: "auto trade sedang jalan" } };
  const stateOf = (name) => {
    if (name === "ai" && has("auto-pill", "live")) return "live";
    return (SIGNS[name] || []).some((sign) => sign()) ? "on" : "";
  };

  function refreshDots() {
    for (const t of tabs) {
      if (!t.dot) continue;
      const state = stateOf(t.name);
      t.dot.hidden = !state;
      t.dot.classList.toggle("live", state === "live");
      if (state) {
        const text = `${LABEL[t.name]}: ${WHY[t.name][state]}`;
        t.button.title = text;
        t.button.setAttribute("aria-label", text.replace(": ", ", "));
      } else {
        t.button.removeAttribute("title");
        t.button.removeAttribute("aria-label");
      }
    }
  }

  const watcher = new MutationObserver(refreshDots);
  for (const id of ["cl-pill", "train-pill", "an-brain-pill", "rust-pill", "sim-pill", "auto-pill", "council-pill"]) {
    watcher.observe($(id), { attributes: true, attributeFilter: ["class"], childList: true, characterData: true, subtree: true });
  }

  // ── wiring ──
  for (const t of tabs) t.button.addEventListener("click", () => T.showTab(t.name));
  // Arrow keys, Home and End move between the tabs. The chart pans on the arrows too, so these keys stop here.
  $("sidetabs").addEventListener("keydown", (e) => {
    const at = NAMES.indexOf(e.target.dataset ? e.target.dataset.stab : "");
    const to = { ArrowRight: (at + 1) % NAMES.length, ArrowLeft: (at + NAMES.length - 1) % NAMES.length, Home: 0, End: NAMES.length - 1 }[e.key];
    if (at < 0 || to === undefined) return;
    e.preventDefault();
    e.stopPropagation();
    T.showTab(NAMES[to], { focus: true });
  });

  T.showTab(remembered() || "manual", { catchUp: false });
  refreshDots();
})();
