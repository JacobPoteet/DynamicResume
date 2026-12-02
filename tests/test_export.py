"""Plain text and DOCX exports, and the editor's ATS text view. Exports come from the same
resolved data as the PDFs, follow the ATS rules (one column, real headings and bullet lists,
no tables or text boxes) and never write inside a submitted application."""
import io
import zipfile

import docx
import pytest
import yaml

import build
from build import BuildError
from conftest import EXAMPLE_APP, texts
from studio import export, server
from test_workspace import fake_pdfs


def resume_doc(master, tailor, template=None):
    return export.documents(master, tailor, "", template)["resume"]


def bullet_lines(text):
    return [line[2:] for line in text.splitlines() if line.startswith("- ")]


def selected(master, tailor):
    """Resolved bullet texts in page order, as the PDF prints them."""
    data = build.resume_data(master, tailor)
    return [b["text"] for p in data["positions"] for b in p["bullets"]] + \
           [b["text"] for p in data["projects"] for b in p["bullets"]]


def test_the_text_export_holds_the_selected_bullets_in_order(master, tailor):
    with build.collect_warnings():
        text = export.as_text(resume_doc(master, tailor)[0])
    assert bullet_lines(text) == selected(master, tailor)
    shown = texts(build.resume_data(master, tailor))
    assert shown["rr-bots"] == tailor["overrides"]["rr-bots"] and shown["rr-bots"] in text  # override applied
    lead = next(b for p in master["positions"] for b in p["bullets"] if b["id"] == "rr-lead")
    assert lead["short"] in text and lead["text"] not in text  # short text applied
    unpicked = next(b for p in master["positions"] for b in p["bullets"] if b["id"] == "rr-live-model")
    assert unpicked["text"] not in text
    for heading in ("EXPERIENCE", "SKILLS", "PROJECTS", "EDUCATION"):
        assert f"\n{heading}\n" in text
    assert text.index("SKILLS") < text.index("PROJECTS")
    assert build.EM_DASH not in text


def test_the_text_export_follows_the_template(master, tailor):
    inline = export.as_text(resume_doc(master, tailor, "resume-inline")[0])
    games = export.as_text(resume_doc(master, tailor, "resume-games")[0])
    assert "GAMES" not in inline and "| Robo Racers (Unity) |" in inline
    assert "\nGAMES\n" in games and "Robo Racers (Unity) | Pixel Forge Studios" in games
    assert "| Robo Racers (Unity) |" not in games  # the games template keeps games off the role lines


def test_a_tailor_that_does_not_build_does_not_export(master, tailor):
    bad = {**tailor, "positions": {"no-such-position": {"bullets": []}}}
    with pytest.raises(BuildError, match="unknown position"):
        export.documents(master, bad, "")


def paragraphs(data):
    return [p for p in docx.Document(io.BytesIO(data)).paragraphs]


def test_the_docx_uses_real_headings_and_bullet_lists(master, tailor):
    blocks, data = resume_doc(master, tailor)
    raw = export.as_docx(blocks, data, "Resume")
    paras = paragraphs(raw)
    heads = [p.text for p in paras if p.style.name == "Heading 1"]
    assert heads == ["Experience", "Skills", "Projects", "Education"]
    bullets = [p.text for p in paras if p.style.name == "List Bullet"]
    assert bullets == selected(master, tailor)
    assert paras[0].style.name == "Title" and paras[0].text == master["basics"]["name"]
    # The same words as the text export, line for line.
    text_lines = [line.removeprefix("- ").upper() for line in export.as_text(blocks).splitlines() if line.strip()]
    assert [p.text.upper() for p in paras if p.text.strip()] == text_lines


def test_the_docx_has_no_tables_text_boxes_or_header_content(master, tailor):
    blocks, data = resume_doc(master, tailor)
    raw = export.as_docx(blocks, data, "Resume")
    d = docx.Document(io.BytesIO(raw))
    assert d.tables == []
    assert len(d.sections) == 1
    assert all(not p.text for s in d.sections for p in s.header.paragraphs + s.footer.paragraphs)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        body = z.read("word/document.xml").decode("utf-8")
    for tag in ("w:tbl>", "w:txbxContent", "w:drawing", "v:textbox", "w:cols w:num"):
        assert tag not in body, f"{tag} in the DOCX body"
    assert d.styles["Normal"].font.name == "Calibri"
    assert d.core_properties.author == master["basics"]["name"]


@pytest.mark.parametrize("paper,inches", [("letter", (8.5, 11.0)), ("a4", (8.27, 11.69))])
def test_the_docx_uses_the_chosen_paper(master, tailor, paper, inches):
    blocks, data = resume_doc(master, {**tailor, "paper": paper})
    s = docx.Document(io.BytesIO(export.as_docx(blocks, data, "Resume"))).sections[0]
    assert (round(s.page_width.inches, 2), round(s.page_height.inches, 2)) == inches


def test_the_letter_exports_with_greeting_paragraphs_and_closing(master, tailor):
    letter = "First paragraph.\n\nSecond   paragraph\nwraps here."
    blocks, data = export.documents(master, tailor, letter)["letter"]
    text = export.as_text(blocks)
    assert text.splitlines()[0] == master["basics"]["name"]
    assert f"\n\n{tailor['cover_letter']['greeting']}\n\nFirst paragraph.\n\nSecond paragraph wraps here.\n\nSincerely,\n" \
           f"{master['basics']['name']}\n" in text
    paras = [p.text for p in paragraphs(export.as_docx(blocks, data, "Cover Letter")) if p.text]
    assert paras[-4:] == ["First paragraph.", "Second paragraph wraps here.", "Sincerely,", master["basics"]["name"]]


def test_no_letter_text_means_no_letter_export(ws, tmp_path):
    app = ws.app_dir(EXAMPLE_APP)
    (app / "cover-letter.md").write_text("  \n", encoding="utf-8")
    written = export.export_app(app, ws.master_path, tmp_path)
    assert sorted(p.suffix for p in written) == [".docx", ".txt"]
    assert all("_Resume_" in p.name for p in written)
    with pytest.raises(BuildError, match="no cover letter"):
        export.one(app, ws.master_path, "letter", "txt")


def test_export_writes_both_formats_named_like_the_pdfs(ws, tmp_path):
    app = ws.app_dir(EXAMPLE_APP)
    before = sorted(p.name for p in app.iterdir())
    written = export.export_app(app, ws.master_path, tmp_path / "out")
    assert sorted(p.name for p in written) == [
        "Alex_Example_Cover_Letter_Sample_Studio.docx", "Alex_Example_Cover_Letter_Sample_Studio.txt",
        "Alex_Example_Resume_Sample_Studio.docx", "Alex_Example_Resume_Sample_Studio.txt"]
    assert sorted(p.name for p in app.iterdir()) == before  # nothing lands in the application folder
    with pytest.raises(BuildError, match="unknown export format"):
        export.export_app(app, ws.master_path, tmp_path, ["pdf"])


def test_the_cli_writes_to_build_by_default(ws, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    app = ws.app_dir(EXAMPLE_APP)
    written = build.print_export(app, False, "txt")
    assert [p.parent for p in written] == [tmp_path / "build" / EXAMPLE_APP / "export"] * 2
    assert "Exported" in capsys.readouterr().out


def submit(ws):
    fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-11-01")
    return ws.app_dir(EXAMPLE_APP)


def test_a_submitted_application_exports_what_was_sent(ws, tmp_path):
    app = submit(ws)
    sent_bullet = texts(build.resume_data(ws.master(), build.load_yaml(app / "tailor.yaml")))["rr-boosts"]
    # Edits after sending: the live tailor drops a bullet and the master rewords another.
    live = build.load_yaml(app / "tailor.yaml")
    live["positions"]["pixel-forge-sr"]["bullets"].remove("rr-tools")
    (app / "tailor.yaml").write_text(yaml.safe_dump(live), encoding="utf-8")
    m = ws.master()
    next(b for p in m["positions"] for b in p["bullets"] if b["id"] == "rr-boosts")["text"] = "Reworded after sending."
    ws.save_master(m)

    frozen = {p.name: p.stat().st_mtime_ns for p in (app / build.SUBMITTED).iterdir()}
    data, name = export.one(app, ws.master_path, "resume", "txt")
    text = data.decode("utf-8")
    assert sent_bullet in text and "Reworded after sending." not in text
    assert "track tuning tool" in text  # rr-tools, still in the tailor as sent
    assert name == "Alex_Example_Resume_Sample_Studio.txt"
    export.export_app(app, ws.master_path, tmp_path)
    assert {p.name: p.stat().st_mtime_ns for p in (app / build.SUBMITTED).iterdir()} == frozen
    for out in (app / build.SUBMITTED, app / build.SUBMITTED / "exports"):
        with pytest.raises(BuildError, match="submitted/"):
            export.export_app(app, ws.master_path, out)
    assert not (app / build.SUBMITTED / "exports").exists()


# ----- editor routes -----

@pytest.fixture
def studio(ws):
    from types import SimpleNamespace
    return SimpleNamespace(ws=ws, example=False)


def test_the_export_route_downloads_a_docx(studio):
    out = server.export_file(studio, {}, {}, EXAMPLE_APP, "resume", "docx")
    assert isinstance(out, server.Download)
    assert out.filename == "Alex_Example_Resume_Sample_Studio.docx"
    assert out.ctype == server.EXPORT_TYPES["docx"]
    assert docx.Document(io.BytesIO(out.data)).paragraphs[0].text == "Alex Example"
    txt = server.export_file(studio, {}, {}, EXAMPLE_APP, "letter", "txt")
    assert txt.ctype.startswith("text/plain") and b"Dear Sample Studio team," in txt.data


def test_the_export_route_is_registered_for_both_formats():
    paths = [rx for m, rx, fn in server.ROUTES if fn is server.export_file]
    assert len(paths) == 1
    assert paths[0].match(f"/api/apps/{EXAMPLE_APP}/export/letter.docx")
    assert not paths[0].match(f"/api/apps/{EXAMPLE_APP}/export/letter.pdf")


def test_the_ats_view_reads_the_pdf_with_the_ats_reader(studio, ws):
    out = server.ats_text(studio, {}, {}, EXAMPLE_APP)
    assert out["submitted"] is None
    resume = out["resume"]
    assert resume["exists"] and resume["file"] == "Alex_Example_Resume_Sample_Studio.pdf"
    assert resume["text"] == export.pdf_text(ws.app_dir(EXAMPLE_APP) / resume["file"])
    assert "EXPERIENCE" in resume["text"] and "Alex Example" in resume["text"]
    assert out["letter"]["exists"] and "Dear Sample Studio team," in out["letter"]["text"]


def test_the_ats_view_says_when_there_is_no_pdf(studio, ws):
    name = ws.create_app("Nowhere Games", "Designer", "")
    out = server.ats_text(studio, {}, {}, name)
    assert out["resume"] == {"file": "Alex_Example_Resume_Nowhere_Games.pdf", "exists": False, "text": None, "stale": False}


def test_the_ats_view_of_a_submitted_application_reads_the_pdf_as_sent(studio, ws, monkeypatch):
    app = submit(ws)
    (app / "Alex_Example_Resume_Sample_Studio.pdf").unlink()  # only the frozen copy is left
    read = []
    monkeypatch.setattr(export, "pdf_text", lambda p: read.append(p) or "as sent")
    out = server.ats_text(studio, {}, {}, EXAMPLE_APP)
    assert out["submitted"]["date"] == "2026-11-01"
    assert out["resume"]["text"] == "as sent" and read[0] == app / build.SUBMITTED / "Alex_Example_Resume_Sample_Studio.pdf"
