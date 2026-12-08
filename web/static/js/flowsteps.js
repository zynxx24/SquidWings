/* A flow as a program you can read: the same nodes and lines, written as numbered steps.

   read(flow)  turns the lines (depends_on, branch, starts) into a tree:
                 { seq: [step | parallel] }
                 step     = { id, lanes? }            lanes only on IF and Switch: one per way out, each { key, seq }
                 parallel = { parallel: [{ seq }] }   lanes that run at the same time
               A lane may carry goto: its result goes to a step written somewhere else, or end: the flow stops there.
   write(tree) turns the tree back into lines. Reading what was written gives the same tree, and writing what was
               read gives the same lines, also for flows drawn by hand: a line the tree cannot show by its order is
               kept in tree.also ("Baca juga hasil").

   A node has one branch letter for all its gates. When a step follows two different ways out, write() puts a
   Merge called "Lanjut" (id lewat_...) on the extra ones, and read() looks straight through it.

   No page, no server: tests/test_flow_steps.py runs this file in node. */
(root => {
  'use strict';

  const TRIGGER = '__trigger';
  const EXIT = '__exit';
  const PASS = 'lewat_';
  const LETTERS = { gate: ['A', 'B'], switch: ['A', 'B', 'C', 'D'] };
  const isPass = id => String(id).startsWith(PASS);
  const uniq = list => [...new Set(list)];
  const edgeKey = e => `${e.from}|${e.letter}|${e.to}`;

  /* ── Lines of a flow, one per way out ────────────── */
  function edgesOf(flow) {
    const byId = new Map(flow.members.map(m => [m.id, m]));
    const lettersOf = id => LETTERS[(byId.get(id) || {}).kind] || null;
    const raw = [];
    flow.starts.filter(id => byId.has(id)).forEach(to => raw.push({ from: TRIGGER, letter: '', to }));
    flow.members.forEach(m => (m.depends_on || []).filter(id => byId.has(id)).forEach(from => {
      const letters = lettersOf(from);
      if (!letters) raw.push({ from, letter: '', to: m.id });
      else (m.branch ? [m.branch] : letters).forEach(letter => raw.push({ from, letter, to: m.id }));
    }));
    // A "Lanjut" merge is only a detour of one line: join its two halves.
    const into = {};
    raw.filter(e => isPass(e.to)).forEach(e => { (into[e.to] ||= []).push(e); });
    const out = new Map();
    raw.filter(e => !isPass(e.to)).forEach(e => {
      const real = isPass(e.from) ? (into[e.from] || []).map(first => ({ from: first.from, letter: first.letter, to: e.to })) : [e];
      real.forEach(x => out.set(edgeKey(x), x));
    });
    return [...out.values()];
  }

  function graphOf(members, edges) {
    const next = new Map([[TRIGGER, []]]);
    members.forEach(m => next.set(m.id, []));
    edges.forEach(e => next.get(e.from).push(e));
    const live = new Set();
    const todo = [TRIGGER];
    while (todo.length) {
      const id = todo.pop();
      if (live.has(id)) continue;
      live.add(id);
      next.get(id).forEach(e => todo.push(e.to));
    }
    return { next, live };
  }

  /* Which ways out of an IF or Switch lead somewhere. Null for any other node. */
  function usedLetters(kind, lines) {
    const letters = LETTERS[kind];
    if (!letters) return null;
    const count = letters.filter(l => lines.some(e => e.letter === l)).length;
    return { count, open: count < letters.length };
  }

  /* For every node, the nodes each path from it must pass. A way out that leads nowhere ends the flow: it is left out
     of the question when two or more others do come together again ("berhenti di sini"). */
  function mustPass(members, next, live) {
    const kinds = new Map(members.map(m => [m.id, m.kind]));
    const done = new Map([[EXIT, new Set([EXIT])]]);
    const visit = id => {
      if (done.has(id)) return done.get(id);
      const lines = next.get(id);
      const targets = uniq(lines.map(e => e.to));
      const used = usedLetters(kinds.get(id), lines);
      if (!targets.length) targets.push(EXIT);
      const sets = targets.map(visit);
      const common = new Set([...sets[0]].filter(x => sets.every(s => s.has(x))));
      if (used && used.open && !(used.count > 1 && [...common].some(x => x !== EXIT))) {
        common.clear();
        common.add(EXIT);
      }
      common.add(id);
      done.set(id, common);
      return common;
    };
    live.forEach(visit);
    return done;
  }

  /* ── Lines to steps ──────────────────────────────── */
  function read(flow) {
    const members = flow.members.filter(m => !isPass(m.id));
    const byId = new Map(members.map(m => [m.id, m]));
    const edges = edgesOf(flow);
    const { next, live } = graphOf(members, edges);
    const must = mustPass(members, next, live);
    const placed = new Set();

    // The first node every one of these must pass: where their paths are together again.
    const meeting = ids => {
      const sets = ids.map(id => must.get(id));
      const common = [...sets[0]].filter(x => x !== EXIT && sets.every(s => s.has(x)));
      return common.sort((a, b) => must.get(b).size - must.get(a).size)[0] || null;
    };

    function lane(entries, stop) {
      const seq = [];
      let current = uniq(entries);
      for (;;) {
        current = current.filter(id => id !== stop);
        if (!current.length) return { seq };
        if (current.length > 1) {
          const join = meeting(current);
          const rest = current.filter(id => id !== join);
          if (rest.length === 1) {
            current = rest;
          } else {
            seq.push({ parallel: rest.map(id => lane([id], join)) });
            current = join ? [join] : [];
            continue;
          }
        }
        const id = current[0];
        if (placed.has(id)) return { seq, goto: id };
        placed.add(id);
        const lines = next.get(id);
        const letters = LETTERS[byId.get(id).kind];
        if (!letters) {
          seq.push({ id });
          current = uniq(lines.map(e => e.to));
          continue;
        }
        const used = usedLetters(byId.get(id).kind, lines);
        const join = used.count > 1 || (used.count && !used.open) ? meeting(uniq(lines.map(e => e.to))) : null;
        seq.push({ id, lanes: letters.map(key => {
          const targets = uniq(lines.filter(e => e.letter === key).map(e => e.to));
          return { key, ...lane(targets, join), ...(join && !targets.length ? { end: true } : {}) };
        }) });
        current = join ? [join] : [];
      }
    }

    const tree = { ...lane(next.get(TRIGGER).map(e => e.to), null), also: {} };
    // What the order alone does not say is kept line by line.
    const said = new Set(linesOf(tree).map(edgeKey));
    edges.filter(e => live.has(e.to) && !said.has(edgeKey(e))).forEach(e => {
      (tree.also[e.to] ||= []).push({ from: e.from, letter: e.letter });
    });
    tree.loose = members.filter(m => !live.has(m.id)).map(m => m.id);
    return tree;
  }

  /* The lines the order of the steps stands for (without tree.also). */
  function linesOf(tree) {
    const lines = [];
    const walk = (part, incoming) => {
      let outs = incoming;
      part.seq.forEach(block => {
        if (block.parallel) {
          outs = block.parallel.flatMap(one => walk(one, outs));
          return;
        }
        outs.forEach(o => lines.push({ ...o, to: block.id }));
        outs = block.lanes ? block.lanes.flatMap(one => walk(one, [{ from: block.id, letter: one.key }])) : [{ from: block.id, letter: '' }];
      });
      if (part.end) return [];
      if (!part.goto) return outs;
      outs.forEach(o => lines.push({ ...o, to: part.goto }));
      return [];
    };
    walk(tree, [{ from: TRIGGER, letter: '' }]);
    const seen = new Map(lines.map(e => [edgeKey(e), e]));
    return [...seen.values()];
  }

  function passId(gate, letter, to) {
    const id = `${PASS}${gate}_${letter || 'x'}_${to}`;
    if (id.length <= 40) return id;
    let hash = 5381;
    for (const ch of id) hash = ((hash * 33) ^ ch.charCodeAt(0)) >>> 0;
    return `${PASS}${hash.toString(36)}`;
  }

  /* ── Steps to lines ──────────────────────────────── */
  function write(tree, members, loops = []) {
    const real = members.filter(m => !isPass(m.id));
    const byId = new Map(real.map(m => [m.id, m]));
    const lines = linesOf(tree).filter(e => byId.has(e.to) && (e.from === TRIGGER || byId.has(e.from)));
    const reaches = (from, to) => {
      const seen = new Set();
      const todo = [from];
      while (todo.length) {
        const id = todo.pop();
        if (id === to) return true;
        if (seen.has(id)) continue;
        seen.add(id);
        lines.forEach(e => { if (e.from === id) todo.push(e.to); });
      }
      return false;
    };
    const have = new Set(lines.map(edgeKey));
    const add = line => {
      const letters = LETTERS[(byId.get(line.from) || {}).kind];
      const fits = letters ? letters.includes(line.letter) : !line.letter;
      // After a step was moved, "read also" may point at something that now comes later: that line is dropped.
      if (!fits || !byId.has(line.to) || (line.from !== TRIGGER && !byId.has(line.from))) return;
      if (have.has(edgeKey(line)) || reaches(line.to, line.from)) return;
      have.add(edgeKey(line));
      lines.push(line);
    };
    Object.entries(tree.also || {}).forEach(([to, list]) => list.forEach(x => add({ from: x.from, letter: x.letter || '', to })));
    const loose = new Set(tree.loose || []);
    // Steps not in use keep the lines between themselves.
    real.filter(m => loose.has(m.id)).forEach(m => (m.depends_on || []).forEach(from => {
      const letters = LETTERS[(byId.get(from) || {}).kind];
      if (loose.has(from)) (letters ? (m.branch ? [m.branch] : letters) : ['']).forEach(letter => add({ from, letter, to: m.id }));
    }));

    const extra = [];
    const out = real.map(m => {
      const mine = lines.filter(e => e.to === m.id && e.from !== TRIGGER);
      const deps = uniq(mine.filter(e => !LETTERS[byId.get(e.from).kind]).map(e => e.from));
      const gates = uniq(mine.filter(e => LETTERS[byId.get(e.from).kind]).map(e => e.from));
      let branch = null;
      gates.forEach(gate => {
        const all = LETTERS[byId.get(gate).kind];
        const letters = all.filter(l => mine.some(e => e.from === gate && e.letter === l));
        const whole = letters.length === all.length;
        (whole ? [''] : letters).forEach(letter => {
          if (branch === null || branch === letter) {
            branch = letter;
            if (!deps.includes(gate)) deps.push(gate);
            return;
          }
          const id = passId(gate, letter, m.id);
          extra.push({ id, kind: 'merge', name: 'Lanjut', role: 'Lanjut', model_id: '', instructions: '', config: { mode: 'any' }, depends_on: [gate], branch: letter });
          deps.push(id);
        });
      });
      return { ...m, depends_on: deps, branch: branch || '' };
    });
    const starts = uniq(lines.filter(e => e.from === TRIGGER).map(e => e.to));
    const before = (from, to) => lines.some(e => e.from === from) && reaches(from, to);
    return {
      members: [...out, ...extra],
      starts,
      loops: loops.filter(l => byId.has(l.from) && byId.has(l.to) && LETTERS[byId.get(l.from).kind] && (l.from === l.to || before(l.to, l.from))),
    };
  }

  /* ── Changing the steps ──────────────────────────── */
  const lanesOf = block => block.parallel || block.lanes || [];
  function idsIn(block) {
    const own = block.id ? [block.id] : [];
    return [...own, ...lanesOf(block).flatMap(one => one.seq.flatMap(idsIn))];
  }
  /* Where a step is: the lane that holds it and its place in it. */
  function find(part, id) {
    for (let index = 0; index < part.seq.length; index += 1) {
      const block = part.seq[index];
      if (block.id === id) return { lane: part, index, block };
      for (const one of lanesOf(block)) {
        const hit = find(one, id);
        if (hit) return hit;
      }
    }
    return null;
  }
  /* Empty lanes of a parallel block go; a block with one lane left is just that lane. */
  function tidy(part) {
    part.seq = part.seq.flatMap(block => {
      lanesOf(block).forEach(tidy);
      if (!block.parallel) return [block];
      const full = block.parallel.filter(one => one.seq.length);
      if (full.length > 1) return [{ ...block, parallel: full }];
      return full.length ? full[0].seq : [];
    });
    return part;
  }
  function forget(tree, ids) {
    const gone = new Set(ids);
    Object.keys(tree.also).forEach(to => {
      tree.also[to] = tree.also[to].filter(x => !gone.has(x.from));
      if (gone.has(to) || !tree.also[to].length) delete tree.also[to];
    });
    const walk = part => {
      if (gone.has(part.goto)) delete part.goto;
      part.seq.forEach(block => lanesOf(block).forEach(walk));
    };
    walk(tree);
    tree.loose = (tree.loose || []).filter(id => !gone.has(id));
  }
  /* Takes a step out, with everything inside it. Returns the ids that are gone. */
  function remove(tree, id) {
    const at = find(tree, id);
    if (!at) { forget(tree, [id]); return [id]; }
    const ids = idsIn(at.block);
    at.lane.seq.splice(at.index, 1);
    forget(tree, ids);
    tidy(tree);
    return ids;
  }
  /* One place up or down inside its own lane. */
  function move(tree, id, by) {
    const at = find(tree, id);
    if (!at) return false;
    const to = at.index + by;
    if (to < 0 || to >= at.lane.seq.length) return false;
    at.lane.seq.splice(at.index, 1);
    at.lane.seq.splice(to, 0, at.block);
    return true;
  }
  const blockOf = (id, kind) => (LETTERS[kind] ? { id, lanes: LETTERS[kind].map(key => ({ key, seq: [] })) } : { id });

  const api = { TRIGGER, LETTERS, isPass, read, write, linesOf, edgesOf, edgeKey, find, idsIn, remove, move, tidy, blockOf };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.SQSteps = api;
})(typeof window === 'undefined' ? globalThis : window);
