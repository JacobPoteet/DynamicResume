// Undo and redo for an application's tailor edits. Every change in the editor saves at once,
// so this keeps the states the page has saved (as JSON text) and steps back and forth through
// them. Typing into one field counts as one step until it pauses. Pure logic, no DOM, so the
// tests can run it in Node.

const UNDO_LIMIT = 100;
const UNDO_TYPING_MS = 1500;

class EditHistory {
  constructor(limit = UNDO_LIMIT) {
    this.limit = limit;
    this.reset(null);
  }

  reset(state, owner = null) {
    this.owner = owner;  // the application these states belong to
    this.past = [];
    this.future = [];
    this.current = state;
    this.lastKey = null;
    this.lastAt = 0;
  }

  // Note a state the page is about to save. `key` names a text field being typed into, so a
  // run of keystrokes there joins the step before it. Returns whether anything changed.
  record(state, key = null, now = Date.now()) {
    if (state === this.current) return false;
    const typing = key && key === this.lastKey && now - this.lastAt < UNDO_TYPING_MS && this.past.length;
    if (!typing && this.current != null) {
      this.past.push(this.current);
      if (this.past.length > this.limit) this.past.shift();
    }
    this.future = [];
    this.current = state;
    this.lastKey = key;
    this.lastAt = now;
    return true;
  }

  get canUndo() { return this.past.length > 0; }
  get canRedo() { return this.future.length > 0; }

  // The state to go back to, or null when there is none. It becomes the current state.
  undo() {
    if (!this.past.length) return null;
    this.future.push(this.current);
    this.current = this.past.pop();
    this.lastKey = null;
    return this.current;
  }

  redo() {
    if (!this.future.length) return null;
    this.past.push(this.current);
    this.current = this.future.pop();
    this.lastKey = null;
    return this.current;
  }
}

// A few words for what changed from one tailor to another, for the toast and button titles:
// "2 bullets added, headline". Both are plain tailor objects.
function describeTailorChange(a, b) {
  a = a || {};
  b = b || {};
  const same = (x, y) => JSON.stringify(x ?? null) === JSON.stringify(y ?? null);
  const picks = (t) => {
    const out = {};
    for (const kind of ["positions", "projects"]) {
      for (const [owner, v] of Object.entries(t[kind] || {})) out[`${kind}:${owner}`] = (v && v.bullets) || [];
    }
    return out;
  };
  const pa = picks(a);
  const pb = picks(b);
  let added = 0;
  let removed = 0;
  let reordered = false;
  for (const key of new Set([...Object.keys(pa), ...Object.keys(pb)])) {
    const x = pa[key] || [];
    const y = pb[key] || [];
    added += y.filter((id) => !x.includes(id)).length;
    removed += x.filter((id) => !y.includes(id)).length;
    const kept = x.filter((id) => y.includes(id));
    if (!same(kept, y.filter((id) => x.includes(id)))) reordered = true;
  }
  const parts = [];
  const count = (n, what) => `${n} ${n === 1 ? "bullet" : "bullets"} ${what}`;
  if (added) parts.push(count(added, "added"));
  if (removed) parts.push(count(removed, "removed"));
  if (reordered) parts.push("bullet order");
  const owners = (t, kind) => Object.keys(t[kind] || {});
  for (const [kind, word] of [["positions", "position"], ["projects", "project"]]) {
    const on = owners(b, kind).filter((o) => !owners(a, kind).includes(o)).length;
    const off = owners(a, kind).filter((o) => !owners(b, kind).includes(o)).length;
    if (on) parts.push(`${on} ${word}${on === 1 ? "" : "s"} shown`);
    if (off) parts.push(`${off} ${word}${off === 1 ? "" : "s"} hidden`);
  }
  if (!same(owners(a, "projects").filter((o) => b.projects?.[o]), owners(b, "projects").filter((o) => a.projects?.[o]))) {
    parts.push("project order");
  }
  const labels = [["overrides", "bullet wording"], ["short", "short text"], ["headline", "headline"], ["games", "games"],
    ["skills_first", "skills order"], ["skill_groups", "skill groups"], ["template", "template"], ["paper", "paper"],
    ["cover_letter", "letter greeting or closing"]];
  for (const [key, label] of labels) if (!same(a[key], b[key])) parts.push(label);
  if (!same(a.target?.studio, b.target?.studio)) parts.push("studio");
  if (!same(a.target?.role, b.target?.role)) parts.push("role");
  return parts.join(", ") || "an edit";
}

if (typeof module !== "undefined") module.exports = { EditHistory, describeTailorChange };
