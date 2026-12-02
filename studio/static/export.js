"use strict";
// Export dialog: plain text and DOCX downloads of the resume and letter, and the text an
// applicant tracking system reads from each PDF (pypdf, the same reader as the ATS tests).
// It only reads: a submitted application exports what was sent.

const EXPORT = { info: null, kind: "resume" };

async function openExport(name) {
  if (!S.app?.submitted) {
    if (S.conflict) return toast(CHOOSE_FIRST, true);
    await Promise.all([saveNow(), saveLetter()]);
    if (S.conflict) return toast(CHOOSE_FIRST, true);
  }
  const dlg = $("#export-dlg");
  if (dlg.open) return;
  try {
    EXPORT.info = await api("GET", `/api/apps/${enc(name)}/ats-text`);
  } catch (e) {
    return toast(esc(e.message), true, 8000);
  }
  EXPORT.kind = "resume";
  const sent = EXPORT.info.submitted;
  const hasLetter = Boolean(S.app?.letter?.trim());
  const link = (kind, fmt, label) => `<button type="button" class="small" data-export="${kind}.${fmt}">${label}</button>`;
  dlg.innerHTML = `<form method="dialog">
    <div class="dlg-hd"><h2 id="export-h">Export</h2>${sent ? `<span class="muted">As sent ${esc(fmtDay(sent.date))}</span>` : ""}</div>
    <div class="stack">
      <section class="send-step" aria-labelledby="ex-h-files">
        <h3 id="ex-h-files">Download</h3>
        <div class="send-row"><span class="send-name">Resume</span><span class="grow"></span>${link("resume", "docx", "Word (.docx)")}${link("resume", "txt", "Plain text (.txt)")}</div>
        ${hasLetter ? `<div class="send-row"><span class="send-name">Cover letter</span><span class="grow"></span>${link("letter", "docx", "Word (.docx)")}${link("letter", "txt", "Plain text (.txt)")}</div>` : ""}
        <div class="faint" style="font-size:12px">Same bullets and wording as the PDFs, in one column with real headings and bullet lists. Check the page count in Word before sending.</div>
        <div id="ex-err" class="ev-err" role="alert"></div>
      </section>
      <section class="send-step" aria-labelledby="ex-h-ats">
        <div class="row"><h3 id="ex-h-ats">What an ATS reads from the PDF</h3><span class="grow"></span>
          <span class="row" role="group" aria-label="Which PDF">
            <button type="button" class="small" data-ats="resume">Resume</button>
            <button type="button" class="small" data-ats="letter">Letter</button>
          </span></div>
        <div id="ex-ats-note" class="muted" style="font-size:12px"></div>
        <textarea id="ex-ats" class="ats-text" rows="16" readonly aria-labelledby="ex-h-ats"></textarea>
      </section>
      <div class="row dlg-ft"><span class="grow"></span><button value="close">Close</button></div>
    </div></form>`;
  dlg.querySelectorAll("[data-export]").forEach((b) => (b.onclick = () => downloadExport(name, b)));
  dlg.querySelectorAll("[data-ats]").forEach((b) => (b.onclick = () => { EXPORT.kind = b.dataset.ats; renderAts(); }));
  renderAts();
  dlg.showModal();
}

function renderAts() {
  const dlg = $("#export-dlg");
  const x = EXPORT.info[EXPORT.kind];
  dlg.querySelectorAll("[data-ats]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.ats === EXPORT.kind)));
  const note = !x.exists ? "No PDF yet. Build PDFs, then open this again."
    : `Read from ${esc(x.file)}${x.stale ? `. <span class="pill warn">Out of date</span> It does not match your latest edits; Build PDFs to see the new text.` : "."}`;
  $("#ex-ats-note", dlg).innerHTML = note;
  const area = $("#ex-ats", dlg);
  area.value = x.text ?? "";
  area.hidden = !x.exists;
}

// Fetched rather than linked, so a tailor that does not build shows its error instead of saving it as a file.
async function downloadExport(name, btn) {
  const [kind, fmt] = btn.dataset.export.split(".");
  const err = $("#ex-err");
  err.textContent = "";
  btn.disabled = true;
  try {
    const r = await fetch(`/api/apps/${enc(name)}/export/${kind}.${fmt}`, { headers: { "X-Studio": "1" } });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
    const file = /filename\*=UTF-8''([^;]+)/.exec(r.headers.get("Content-Disposition") || "");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await r.blob());
    a.download = file ? decodeURIComponent(file[1]) : `${kind}.${fmt}`;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  } catch (e) {
    err.textContent = e.message;
  } finally {
    btn.disabled = false;
  }
}
