"""Plain text and DOCX copies of an application, and the text an ATS reads from its PDFs.

Both exports come from the same resolved data as the PDFs (`build.resume_data` and
`build.letter_data`), so the selection, overrides, short texts, headline and paper all match.
They are built as one list of blocks, so the text and the DOCX always hold the same words.
The DOCX follows the ATS rules for the templates: one column, real headings and bullet
lists, a standard font, and no tables, text boxes, headers or footers.

A submitted application exports what was sent: its frozen tailor, letter and master. Nothing
here writes inside an application folder; exports go to build/ or the caller's folder."""
import io
from pathlib import Path

import build
from build import BuildError

FORMATS = ("txt", "docx")
KINDS = ("resume", "letter")
FONT = "Calibri"
ACCENT = (0x1F, 0x4E, 0x5F)  # the templates' accent color
PAGE_IN = {"us-letter": (8.5, 11.0), "a4": (8.27, 11.69)}


# ---------- what an ATS reads ----------

def pdf_text(path):
    """A PDF's text as pypdf extracts it, the way an applicant tracking system reads it. The
    ATS tests check the templates with this same function."""
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise BuildError("reading PDF text needs pypdf: pip install -r requirements.txt") from e
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


def pdf_path(app, master, tailor, kind):
    """The PDF to read: the copy as sent for a submitted application, else the one in its folder."""
    sent = build.submission(app)
    if sent:
        return app / build.SUBMITTED / sent[kind] if sent.get(kind) else None
    resume, letter = build.output_names(master, tailor, app)
    return app / (resume if kind == "resume" else letter)


def ats_text(app, master, tailor, kind):
    """{file, exists, text}: the text extracted from the application's resume or letter PDF.
    `text` is None when there is no PDF yet."""
    if kind not in KINDS:
        raise BuildError(f"unknown kind {kind!r}")
    p = pdf_path(app, master, tailor, kind)
    if not p or not p.is_file():
        return {"file": p.name if p else None, "exists": False, "text": None}
    return {"file": p.name, "exists": True, "text": pdf_text(p)}


# ---------- inputs ----------

def inputs(app, master_path):
    """(master, tailor, letter text) as the PDFs were made: the frozen copies for a submitted
    application (each falling back to the live file if an older submitted/ lacks it)."""
    sent = build.submission(app)

    def source(filename):
        frozen = app / build.SUBMITTED / filename
        return frozen if sent and frozen.exists() else None

    master = build.load_master(source("master.yaml") or master_path)
    tailor_path = source("tailor.yaml") or app / "tailor.yaml"
    tailor = build.load_yaml(tailor_path) if tailor_path.exists() else {}
    letter_path = source("cover-letter.md") or app / "cover-letter.md"
    letter = letter_path.read_text(encoding="utf-8") if letter_path.exists() else ""
    return master, tailor, letter


# ---------- one document, as blocks ----------
# Each block is (kind, text): title, line, heading, entry (a bold line: company, role, project,
# school), bullet, para (a letter paragraph) or gap (a blank line in the letter).

def contact_line(basics):
    keys = ("email", "phone", "location", "linkedin")
    return " | ".join(str(basics[k]).strip() for k in keys if str(basics.get(k) or "").strip())


def header(data):
    out = [("title", data["basics"]["name"])]
    if data.get("headline"):
        out.append(("line", data["headline"]))
    contact = contact_line(data["basics"])
    if contact:
        out.append(("line", contact))
    return out


def game_label(game, engine):
    """"Dungeon Delvers (Unreal Engine 4)", as the templates print it."""
    return f"{game} ({engine})" if engine and engine not in game else game


def join(*parts):
    return " | ".join(p for p in parts if p)


def resume_blocks(data, template):
    """The resume in the order and wording the template prints it."""
    show_games = template == "resume-games"
    out = header(data)
    if show_games and data["games"]:
        out.append(("heading", "Games"))
        out += [("line", join(game_label(g["name"], g["engine"]), g["company"])) for g in data["games"]]
    out.append(("heading", "Experience"))
    for g in data["groups"]:
        out.append(("entry", join(g["company"], g["location"])))
        for j, r in enumerate(g["roles"]):
            title = r["title"] + (f", {r['team']}" if r.get("team") else "")
            company = g["company"] if j > 0 else ""
            same = j > 0 and g["roles"][j - 1]["game"] == r["game"]
            game = game_label(r["game"], r["engine"]) if not show_games and not same and r["game"] else ""
            out.append(("entry", join(title, company, game, r["dates_short"])))
            out += [("bullet", b["text"]) for b in r["bullets"]]
    if data["skills"]:
        out.append(("heading", "Skills"))
        out += [("line", f"{s['group']}: {', '.join(map(str, s['items']))}") for s in data["skills"]]
    if data["projects"]:
        out.append(("heading", "Projects"))
        for pr in data["projects"]:
            out.append(("entry", join(pr["name"], pr.get("url") or "")))
            if pr.get("summary"):
                out.append(("line", pr["summary"]))
            out += [("bullet", b["text"]) for b in pr["bullets"]]
    if data["education"]:
        out.append(("heading", "Education"))
        for e in data["education"]:
            out.append(("entry", join(e["school"], e["years"])))
            if e.get("credential") or e.get("location"):
                out.append(("line", join(e["credential"], e["location"])))
    return out


def letter_blocks(data):
    """The letter as it prints: header, then date, greeting, paragraphs, closing and name."""
    body = [str(data["date"])] if data.get("date") else []
    body += [data["greeting"], *data["paragraphs"]]
    out = header(data)
    for p in body:
        out += [("gap", ""), ("para", p)]
    return out + [("gap", ""), ("para", data["closing"]), ("para", data["basics"]["name"])]


def documents(master, tailor, letter, template=None):
    """{"resume": (blocks, data), "letter": (blocks, data) or None}, from the same resolved
    data the PDFs use. Raises BuildError when the tailor does not build."""
    data = build.resume_data(master, tailor)
    out = {"resume": (resume_blocks(data, build.pick_template(tailor, template)), data), "letter": None}
    if letter.strip():
        ldata = build.letter_data(master, tailor, letter)
        out["letter"] = (letter_blocks(ldata), ldata)
    return out


# ---------- renderers ----------

def as_text(blocks):
    """Plain text for pasting into a form: section headings in capitals, bullets as "- "."""
    lines, previous = [], None
    for kind, text in blocks:
        if kind == "heading":
            lines += ["", text.upper()]
        elif kind == "entry" and previous in ("bullet", "line"):
            lines += ["", text]  # a blank line between jobs, but not under a heading or a company
        elif kind == "bullet":
            lines.append(f"- {text}")
        else:
            lines.append(text)
        previous = kind
    return "\n".join(lines).strip() + "\n"


def as_docx(blocks, data, what):
    """A DOCX file as bytes: one column, Word's own Title, Heading 1 and List Bullet styles."""
    try:
        import docx
        from docx.oxml.ns import qn
        from docx.shared import Inches, Pt, RGBColor
    except ImportError as e:
        raise BuildError("DOCX export needs python-docx: pip install -r requirements.txt") from e
    doc = docx.Document()
    name = data["basics"]["name"]
    doc.core_properties.title = f"{name} {what}"
    doc.core_properties.author = name
    section = doc.sections[0]
    section.page_width, section.page_height = (Inches(x) for x in PAGE_IN.get(data.get("paper"), PAGE_IN["us-letter"]))
    section.left_margin = section.right_margin = Inches(0.65)  # the templates' margins
    section.top_margin = section.bottom_margin = Inches(0.5)

    def style(name, size, bold=None, before=0, after=0, color=None):
        s = doc.styles[name]
        s.font.name, s.font.size = FONT, Pt(size)
        rpr = s.element.get_or_add_rPr()  # Word picks East Asian and theme fonts from these too
        fonts = rpr.get_or_add_rFonts()
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            fonts.set(qn(attr), FONT)
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:cstheme", "w:eastAsiaTheme"):
            fonts.attrib.pop(qn(attr), None)
        if bold is not None:
            s.font.bold = bold
        s.font.italic = False
        s.font.color.rgb = RGBColor(*color) if color else RGBColor(0x1D, 0x1D, 0x1D)
        pf = s.paragraph_format
        pf.space_before, pf.space_after, pf.line_spacing = Pt(before), Pt(after), 1.0
        pf.keep_with_next = name.startswith("Heading")
        return s

    style("Normal", 10)
    style("Title", 20, bold=True, after=2, color=ACCENT)
    style("Heading 1", 11, bold=True, before=8, after=2, color=ACCENT)
    style("List Bullet", 10, after=1)
    title = doc.styles["Title"].element.pPr
    if title is not None:  # the default Title has a bottom border; keep the page plain
        for border in title.findall(qn("w:pBdr")):
            title.remove(border)

    previous = None
    for kind, text in blocks:
        if kind == "title":
            doc.add_paragraph(text, style="Title")
        elif kind == "heading":
            doc.add_paragraph(text, style="Heading 1")
        elif kind == "bullet":
            doc.add_paragraph(text, style="List Bullet")
        elif kind == "entry":
            p = doc.add_paragraph()
            p.add_run(text).bold = True
            if previous not in ("heading", None):
                p.paragraph_format.space_before = Pt(5)
            p.paragraph_format.keep_with_next = True
        elif kind == "gap":
            doc.add_paragraph()
        else:
            p = doc.add_paragraph(text)
            p.paragraph_format.space_after = Pt(1)
        previous = kind
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render(kind, fmt, doc):
    """One export as (bytes, file suffix). `doc` is one value of documents()."""
    blocks, data = doc
    if fmt == "txt":
        return as_text(blocks).encode("utf-8"), ".txt"
    if fmt == "docx":
        return as_docx(blocks, data, "Resume" if kind == "resume" else "Cover Letter"), ".docx"
    raise BuildError(f"unknown export format {fmt!r}. Use one of: {', '.join(FORMATS)}")


def file_name(master, tailor, app, kind, fmt):
    """The PDF's name with the export's extension: Alex_Example_Resume_Studio.docx."""
    resume, letter = build.output_names(master, tailor, app)
    return Path(resume if kind == "resume" else letter).with_suffix(f".{fmt}").name


def one(app, master_path, kind, fmt):
    """(bytes, file name) for one export, for the editor's download links."""
    if kind not in KINDS:
        raise BuildError(f"unknown kind {kind!r}")
    master, tailor, letter = inputs(app, master_path)
    with build.collect_warnings():  # the build and the preview report these
        doc = documents(master, tailor, letter)[kind]
    if doc is None:
        raise BuildError("there is no cover letter text to export")
    data, _ = render(kind, fmt, doc)
    return data, file_name(master, tailor, app, kind, fmt)


def export_app(app, master_path, out_dir, formats=FORMATS):
    """Write the resume and letter (when there is one) in each format to `out_dir`. Returns the
    paths written. Never writes inside the application folder unless `out_dir` is that folder."""
    for f in formats:
        if f not in FORMATS:
            raise BuildError(f"unknown export format {f!r}. Use one of: {', '.join(FORMATS)}")
    out_dir = Path(out_dir)
    frozen = (app / build.SUBMITTED).resolve()
    if frozen in (out_dir.resolve(), *out_dir.resolve().parents):
        raise BuildError("exports never go into submitted/, which holds the files as sent")
    master, tailor, letter = inputs(app, master_path)
    docs = documents(master, tailor, letter)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for kind in KINDS:
        if docs[kind] is None:
            continue
        for fmt in formats:
            data, _ = render(kind, fmt, docs[kind])
            p = out_dir / file_name(master, tailor, app, kind, fmt)
            p.write_bytes(data)
            written.append(p)
    return written
