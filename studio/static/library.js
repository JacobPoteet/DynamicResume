"use strict";
// Paragraph library on the Cover letter tab: paragraphs kept in data/paragraphs.yaml to insert
// into any letter, and to add, edit and delete. Every write sends the file version the page
// last read; the server refuses one made over an outside edit, and the open form keeps the text.

const LIB = {
  items: null,     // [{id, title, tags, text}]
  version: "",     // the file version those came from
  error: "",
  q: "",           // search
  editing: null,   // null, "new", or the id of the paragraph being edited
  draft: null,     // the open form's values
  cursor: null,    // where Insert goes in the letter; null is the end
};

// An open form holds typing that a reload after an outside edit would throw away.
const libBlockedBefore = ON_OUTSIDE_EDIT.blocked;
ON_OUTSIDE_EDIT.blocked = () => libBlockedBefore() || LIB.editing !== null;

async function renderLibrary() {
  const box = $("#lib");
  if (!box) return;
  LIB.cursor = null;
  const ta = $("#letter-text");
  if (ta) for (const ev of ["keyup", "click", "select", "blur"]) ta.addEventListener(ev, () => (LIB.cursor = ta.selectionEnd));
  box.innerHTML = `<div class="hd"><h2>Paragraph library</h2><span class="grow"></span>
      <input id="lib-q" type="search" placeholder="Search" aria-label="Search the paragraph library" value="${esc(LIB.q)}">
      <button class="small" id="lib-new" title="Add a paragraph. Text selected in the letter starts it off.">New paragraph</button></div>
    <div class="bd stack"><p class="muted lib-intro">Paragraphs you reuse across letters. Insert puts one after the paragraph
      your cursor is in, or at the end. Drafts with Claude may reuse or adapt them.</p><div id="lib-list"></div></div>`;
  $("#lib-q").oninput = (e) => { LIB.q = e.target.value; renderLibList(); };
  $("#lib-new").onclick = () => {
    const sel = ta && ta.selectionEnd > ta.selectionStart ? ta.value.slice(ta.selectionStart, ta.selectionEnd).trim() : "";
    libOpen("new", { id: "", title: "", tags: [], text: sel });
  };
  box.onclick = libClick;
  box.oninput = libInput;
  if (LIB.items === null || LIB.editing === null) await libLoad();
  renderLibList();
}

async function libLoad() {
  try {
    const r = await api("GET", "/api/paragraphs");
    LIB.items = r.paragraphs;
    LIB.version = r.version;
    LIB.error = "";
  } catch (e) {
    LIB.items = LIB.items || [];
    LIB.error = e.message;
  }
}

const libNorm = (s) => String(s || "").replace(/\s+/g, " ").trim();
const libInLetter = (p) => libNorm(S.app?.letter).includes(libNorm(p.text));

function libMatches(p) {
  const words = LIB.q.toLowerCase().split(/\s+/).filter(Boolean);
  const hay = `${p.title} ${p.id} ${p.tags.join(" ")} ${p.text}`.toLowerCase();
  return words.every((w) => hay.includes(w));
}

function libFormHtml(d) {
  return `<form class="lib-form stack" data-lib-form>
    <div class="target">
      <label class="field">Title<input name="title" value="${esc(d.title)}" placeholder="Why games" required></label>
      <label class="field">ID<input name="id" value="${esc(d.id)}" placeholder="From the title" spellcheck="false"></label>
    </div>
    <label class="field">Tags, separated by commas<input name="tags" value="${esc(d.tags.join(", "))}" placeholder="motivation, combat"></label>
    <label class="field">Text: plain sentences, as it should print. A blank line starts another paragraph.
      <textarea name="text" rows="6" required>${esc(d.text)}</textarea></label>
    <div class="row"><span class="lib-hint" data-lib-hint>${libHint(d.text)}</span><span class="grow"></span>
      <button type="button" data-lib="cancel">Cancel</button><button type="submit" class="primary">Save paragraph</button></div>
  </form>`;
}

function libHint(text) {
  const words = (String(text || "").match(/\S+/g) || []).length;
  return `<span class="muted">${plural(words, "word")}</span> ${lintPills(text)}`;
}

function renderLibList() {
  const list = $("#lib-list");
  if (!list) return;
  if (LIB.error) {
    list.innerHTML = `<span class="pill bad">${esc(LIB.error)}</span>`;
    return;
  }
  const rows = LIB.items.filter(libMatches).map((p) => {
    if (LIB.editing === p.id) return `<div class="lib-item open" data-lib-id="${esc(p.id)}">${libFormHtml(LIB.draft)}</div>`;
    const lint = lintPills(p.text);
    return `<div class="lib-item" data-lib-id="${esc(p.id)}">
      <div class="row"><strong>${esc(p.title)}</strong>${p.tags.map((t) => `<span class="lib-tag">${esc(t)}</span>`).join("")}
        ${libInLetter(p) ? `<span class="pill good" title="This letter already holds this paragraph">In letter</span>` : ""}${lint}
        <span class="row lib-acts"><button class="small primary" data-lib="insert" title="Insert into the letter">Insert</button>
        <button class="small" data-lib="edit">Edit</button>
        <button class="small ghost quiet-danger" data-lib="delete" aria-label="Delete ${esc(p.title)}">Delete</button></span></div>
      <p class="lib-text">${esc(p.text)}</p></div>`;
  });
  const fresh = LIB.editing === "new" ? `<div class="lib-item open">${libFormHtml(LIB.draft)}</div>` : "";
  const none = !LIB.items.length ? `<div class="faint">No paragraphs yet. Write one with New paragraph, or select a paragraph in the letter first to start from it.</div>`
    : !rows.length ? `<div class="faint">Nothing matches the search.</div>` : "";
  list.innerHTML = fresh + rows.join("") + none;
  const first = $("[data-lib-form] input[name=title]", list);
  if (first && !first.value) first.focus();
}

function libOpen(which, draft) {
  LIB.editing = which;
  LIB.draft = { ...draft, tags: [...draft.tags] };
  if (which === "new") LIB.q = "";
  if ($("#lib-q")) $("#lib-q").value = LIB.q;
  renderLibList();
}

function libClose() {
  LIB.editing = LIB.draft = null;
  renderLibList();
}

function libInput(e) {
  const form = e.target.closest("[data-lib-form]");
  if (!form || !LIB.draft) return;
  const f = form.elements;
  const val = (n) => f.namedItem(n).value;
  LIB.draft = { id: val("id"), title: val("title"), tags: val("tags").split(",").map((t) => t.trim()).filter(Boolean), text: val("text") };
  if (e.target.name === "text") $("[data-lib-hint]", form).innerHTML = libHint(val("text"));
}

async function libClick(e) {
  const b = e.target.closest("[data-lib]");
  if (!b) return;
  const p = LIB.items.find((x) => x.id === b.closest("[data-lib-id]")?.dataset.libId);
  const act = b.dataset.lib;
  if (act === "cancel") return libClose();
  if (act === "insert" && p) return libInsert(p);
  if (act === "edit" && p) return libOpen(p.id, p);
  if (act === "delete" && p) {
    if (!await confirmDlg({ title: `Delete "${p.title}"?`, body: "It leaves the library. Letters that already hold its text keep it. The file before this change is kept in snapshots/paragraphs-history.", ok: "Delete", danger: true })) return;
    return libWrite("DELETE", `/api/paragraphs/${enc(p.id)}?version=${enc(LIB.version)}`, undefined, `Deleted ${esc(p.title)}`);
  }
}

// Typing in the letter can add or remove a library paragraph, so the In letter marks follow it.
let libMarkTimer = null;
document.addEventListener("input", (e) => {
  if (e.target.id !== "letter-text" || LIB.editing !== null) return;
  clearTimeout(libMarkTimer);
  libMarkTimer = setTimeout(renderLibList, 400);
});

document.addEventListener("submit", (e) => {
  if (!e.target.matches?.("[data-lib-form]")) return;
  e.preventDefault();
  const which = LIB.editing;
  const body = { paragraph: LIB.draft, version: LIB.version };
  if (which === "new") libWrite("POST", "/api/paragraphs", body, "Added to the library");
  else if (which) libWrite("PUT", `/api/paragraphs/${enc(which)}`, body, "Saved");
});

async function libWrite(method, url, body, done) {
  let r;
  try {
    r = await api(method, url, body);
  } catch (e) {
    return toast(esc(e.message), true, 8000);
  }
  LIB.items = r.paragraphs;
  LIB.version = r.version;
  if (r.conflict) {
    renderLibList();
    return toast("paragraphs.yaml changed on disk, so nothing was saved. The library now shows the file as it is; your open form is unchanged. Save again to apply it.", true, 10000);
  }
  if (method !== "DELETE") LIB.editing = LIB.draft = null;
  renderLibList();
  toast(r.warnings?.length ? `${done}. Check: ${r.warnings.map(esc).join("; ")}` : done, Boolean(r.warnings?.length), r.warnings?.length ? 9000 : 3000);
}

// Insert a paragraph after the one the cursor is in (or at the end), as its own paragraph, and
// save the letter the way typing does.
function libInsert(p) {
  const ta = $("#letter-text");
  if (!ta) return;
  const text = ta.value;
  let pos = LIB.cursor === null ? text.length : Math.min(LIB.cursor, text.length);
  if (pos > 0 && !/\n\s*\n\s*$/.test(text.slice(0, pos))) {
    const m = /\n\s*\n/.exec(text.slice(pos));
    pos = m ? pos + m.index : text.length;
  }
  const before = text.slice(0, pos).trimEnd();
  const after = text.slice(pos).trimStart();
  ta.value = [before, p.text, after].filter(Boolean).join("\n\n") + "\n";
  LIB.cursor = (before ? before.length + 2 : 0) + p.text.length;
  ta.dispatchEvent(new Event("input", { bubbles: true }));
  renderLibList();
  toast(`Inserted ${esc(p.title)}. Adapt it to this studio before you send it.`);
}
