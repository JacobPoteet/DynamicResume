"""Application folders: submitting, snapshots, round-trip YAML, gaps and studio notes."""
import os
import re
import subprocess
import sys

import pytest
import yaml

import build
from conftest import EXAMPLE_APP, REPO
from studio.workspace import folder_name


def fake_pdfs(ws, name=EXAMPLE_APP, content=b"%PDF-1.7 sent"):
    """Stand-in PDFs, so these tests need no typst."""
    app = ws.apps_dir / name
    tailor = build.load_yaml(app / "tailor.yaml")
    resume, letter = build.output_names(ws.master(), tailor, app)
    for f in (resume, letter):
        (app / f).write_bytes(content)
    return app, resume, letter


# ----- submit -----

def test_submit_freezes_the_pdfs_and_inputs(ws):
    app, resume, letter = fake_pdfs(ws)
    r = ws.submit_app(EXAMPLE_APP, "2026-10-22")
    sent = app / "submitted"
    assert r["date"] == "2026-10-22" and r["resume"] == resume and r["letter"] == letter
    for f in (resume, letter, "tailor.yaml", "cover-letter.md", "listing.md", "listing.yaml", "master.yaml", "submitted.yaml"):
        assert (sent / f).exists(), f
    assert build.submission(app)["date"] == "2026-10-22"


def test_submit_needs_a_resume_pdf_and_a_real_date(ws):
    for pdf in (ws.apps_dir / EXAMPLE_APP).glob("*.pdf"):
        pdf.unlink()  # the demo folder ships with its PDFs
    with pytest.raises(build.BuildError, match="no resume PDF"):
        ws.submit_app(EXAMPLE_APP)
    fake_pdfs(ws)
    with pytest.raises(build.BuildError, match="should look like"):
        ws.submit_app(EXAMPLE_APP, "10/22")


def test_a_submitted_application_is_frozen(ws):
    fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    with pytest.raises(build.BuildError, match="already marked"):
        ws.submit_app(EXAMPLE_APP)
    with pytest.raises(build.BuildError, match="Unsubmit it"):
        ws.require_editable(EXAMPLE_APP)
    with pytest.raises(build.BuildError, match="PDFs are frozen"):
        build.build_app(None, ws.apps_dir / EXAMPLE_APP, False)
    # Its bullets no longer pin the master: the frozen copy has its own.
    assert not any(EXAMPLE_APP in apps for apps in ws.bullet_usage().values())


def test_unsubmit_removes_an_unchanged_copy(ws):
    app, _, _ = fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    assert ws.unsubmit_app(EXAMPLE_APP) == {"kept": None}
    assert not (app / "submitted").exists()
    ws.require_editable(EXAMPLE_APP)


def test_unsubmit_keeps_the_sent_pdfs_when_they_changed(ws):
    app, resume, _ = fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    (app / resume).write_bytes(b"%PDF-1.7 rebuilt")
    r = ws.unsubmit_app(EXAMPLE_APP)
    kept = app / "submitted-2026-10-22"
    assert r["kept"].endswith("submitted-2026-10-22")
    assert (kept / resume).read_bytes() == b"%PDF-1.7 sent"


# ----- are the PDFs out of date? -----

def built(ws, name=EXAMPLE_APP):
    """Stand-in PDFs plus what a real build records about them."""
    app, _, _ = fake_pdfs(ws, name)
    tailor = build.load_yaml(app / "tailor.yaml")
    build.record_build(app, False, ws.master(), tailor, (app / "cover-letter.md").read_text(encoding="utf-8"), {}, None)
    return app


def stale(ws, app=None):
    app = app or ws.apps_dir / EXAMPLE_APP
    return {k: v["stale"] for k, v in ws.pdf_status(app, build.load_yaml(app / "tailor.yaml")).items()}


def edit_master(ws, change):
    m = ws.master()
    change(m)
    ws.save_master(m)


def bullet(master, bullet_id):
    return next(b for o in master["positions"] + master["projects"] for b in o["bullets"] if b["id"] == bullet_id)


def edit_tailor(ws, change):
    path = ws.apps_dir / EXAMPLE_APP / "tailor.yaml"
    t = build.load_yaml(path)
    change(t)
    ws.save_tailor(EXAMPLE_APP, t)


UNUSED = "rr-live-model"  # a demo bullet the sample application does not select
CURRENT = {"resume": False, "letter": False}
RESUME_ONLY = {"resume": True, "letter": False}
LETTER_ONLY = {"resume": False, "letter": True}
BOTH = {"resume": True, "letter": True}


def test_a_fresh_build_is_current(ws):
    built(ws)
    assert stale(ws) == CURRENT


@pytest.mark.parametrize("change", [
    lambda m: bullet(m, UNUSED).update(text="Reworded, but no application shows it"),
    lambda m: m["positions"][0]["bullets"].append({"id": "brand-new", "text": "A new bullet", "tags": [], "priority": 3}),
    lambda m: bullet(m, "rr-boosts").update(tags=["new-tag"], priority=3),  # neither is printed
    lambda m: m["basics"].update(headline="A default the tailor's own headline replaces"),
    lambda m: m["games"].append({"id": "new-game", "name": "New Game", "start": "2026-01", "end": "present"}),  # no Games section
], ids=["unselected-bullet", "new-bullet", "tags-and-priority", "default-headline", "new-game"])
def test_a_master_edit_that_does_not_reach_the_page_leaves_pdfs_current(ws, change):
    built(ws)
    edit_master(ws, change)
    assert stale(ws) == CURRENT


@pytest.mark.parametrize("change, expected", [
    (lambda m: bullet(m, "rr-boosts").update(text="Reworded on the page"), RESUME_ONLY),
    (lambda m: m["basics"].update(phone="555-0100"), BOTH),  # in both headers
    (lambda m: m["skills"][0]["items"].append("A new skill"), RESUME_ONLY),
], ids=["selected-bullet", "contact-line", "skills"])
def test_a_master_edit_that_reaches_the_page_marks_pdfs_out_of_date(ws, change, expected):
    built(ws)
    edit_master(ws, change)
    assert stale(ws) == expected


def test_a_new_game_counts_for_the_template_that_lists_games(ws):
    edit_tailor(ws, lambda t: t.update(template="resume-games"))
    built(ws)
    edit_master(ws, lambda m: m["games"].append({"id": "new-game", "name": "New Game", "start": "2026-01", "end": "present"}))
    assert stale(ws) == RESUME_ONLY


@pytest.mark.parametrize("change, expected", [
    (lambda t: t.update(headline="A new headline"), BOTH),
    (lambda t: t.update(template="resume-games"), RESUME_ONLY),
    (lambda t: t["positions"]["pixel-forge-sr"]["bullets"].pop(), RESUME_ONLY),
    (lambda t: t["cover_letter"].update(greeting="Hello,"), LETTER_ONLY),
    (lambda t: t["target"].update(role="A role name is not printed"), CURRENT),
], ids=["headline", "template", "bullet", "greeting", "role"])
def test_tailor_edits(ws, change, expected):
    built(ws)
    edit_tailor(ws, change)
    assert stale(ws) == expected


def test_a_letter_edit_marks_only_the_letter(ws):
    built(ws)
    ws.save_text(EXAMPLE_APP, "cover-letter.md", "A different letter.\n")
    assert stale(ws) == LETTER_ONLY


def test_undoing_an_edit_makes_pdfs_current_again(ws):
    built(ws)
    before = bullet(ws.master(), "rr-boosts")["text"]
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Reworded"))
    assert stale(ws) == RESUME_ONLY
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text=before))
    assert stale(ws) == CURRENT


def test_a_tailor_that_no_longer_builds_counts_as_out_of_date(ws):
    built(ws)
    edit_tailor(ws, lambda t: t["positions"]["pixel-forge-sr"]["bullets"].append("edited-in-by-hand"))
    assert stale(ws) == RESUME_ONLY


def test_pdfs_with_no_recorded_hash_fall_back_to_file_times(ws):
    app, resume, letter = fake_pdfs(ws)
    inputs = [ws.master_path, app / "tailor.yaml", app / "cover-letter.md"]
    for f in inputs:
        os.utime(f, (1_000_000, 1_000_000))
    for f in (resume, letter):
        os.utime(app / f, (2_000_000, 2_000_000))
    assert stale(ws) == CURRENT
    os.utime(ws.master_path, (3_000_000, 3_000_000))  # any newer input, as before
    assert stale(ws) == BOTH


def test_a_record_from_before_hashes_also_falls_back(ws):
    app, _, _ = fake_pdfs(ws)
    p = build.fit_path(app, False)
    p.parent.mkdir(parents=True)
    p.write_text('{"built": "2026-10-22 10:00", "resume": {}, "letter": null}', encoding="utf-8")
    os.utime(ws.master_path, (4_000_000_000, 4_000_000_000))  # newer than the PDFs just written
    assert stale(ws) == BOTH


# ----- snapshots -----

def test_snapshots_keep_sent_pdfs_but_not_built_ones(ws):
    app, resume, _ = fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    names = [ws._member(f) for f in ws._snapshot_files()]
    assert f"applications/{EXAMPLE_APP}/submitted/{resume}" in names
    assert f"applications/{EXAMPLE_APP}/{resume}" not in names
    assert "data/master.yaml" in names and "templates/timeline.typ" in names


def test_restore_puts_files_back(ws):
    snap = ws.create_snapshot("test")
    before = ws.master_text()
    ws.master_path.write_text("broken: true\n", encoding="utf-8")
    r = ws.restore_snapshot(snap["name"])
    assert ws.master_text() == before
    assert r["backup"].endswith("before-restore.zip")


def submitted_with_events(ws):
    fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    ws.add_event(EXAMPLE_APP, {"stage": "screen", "date": "2026-10-25"})
    return ws.apps_dir / EXAMPLE_APP / "tracking.yaml"


def test_restore_keeps_the_current_tracking_history(ws):
    tracking = submitted_with_events(ws)
    (ws.apps_dir / EXAMPLE_APP / "tailor.yaml").write_text("headline: From the snapshot\n", encoding="utf-8")
    snap = ws.create_snapshot("test")
    ws.add_event(EXAMPLE_APP, {"stage": "rejected", "date": "2026-11-01"})
    logged = tracking.read_text(encoding="utf-8")
    (ws.apps_dir / EXAMPLE_APP / "tailor.yaml").write_text("headline: Edited later\n", encoding="utf-8")
    r = ws.restore_snapshot(snap["name"])
    assert tracking.read_text(encoding="utf-8") == logged  # what really happened stays
    assert r["kept_tracking"] == len(list(ws.apps_dir.glob("*/tracking.yaml")))
    assert "From the snapshot" in (ws.apps_dir / EXAMPLE_APP / "tailor.yaml").read_text(encoding="utf-8")  # edits roll back


def test_restore_brings_back_tracking_for_a_deleted_application(ws):
    tracking = submitted_with_events(ws)
    logged = tracking.read_text(encoding="utf-8")
    snap = ws.create_snapshot("test")
    ws.delete_app(EXAMPLE_APP)
    r = ws.restore_snapshot(snap["name"])
    assert tracking.read_text(encoding="utf-8") == logged
    assert r["kept_tracking"] == len(list(ws.apps_dir.glob("*/tracking.yaml"))) - 1  # all but the one that came back
    assert ws.track(ws.apps_dir / EXAMPLE_APP)["column"] == "screen"


def test_restore_checks_every_entry_before_writing_any(ws):
    import zipfile
    ws.snap_dir.mkdir(parents=True, exist_ok=True)
    name = "2026-01-01_120000_bad.zip"
    with zipfile.ZipFile(ws.snap_dir / name, "w") as z:
        z.writestr("data/master.yaml", "broken: true\n")  # a good entry first
        z.writestr("../outside.txt", "nope")
    before = ws.master_text()
    with pytest.raises(build.BuildError, match="outside"):
        ws.restore_snapshot(name)
    assert ws.master_text() == before
    assert not (ws.home.parent / "outside.txt").exists()


def test_restore_refuses_unknown_names(ws):
    with pytest.raises(build.BuildError):
        ws.restore_snapshot("../../etc.zip")


# ----- round-trip YAML -----

def test_saving_a_tailor_keeps_its_comments(ws):
    t = build.load_yaml(ws.apps_dir / EXAMPLE_APP / "tailor.yaml")
    t["headline"] = "Gameplay Designer | Combat"
    ws.save_tailor(EXAMPLE_APP, t)
    text = (ws.apps_dir / EXAMPLE_APP / "tailor.yaml").read_text(encoding="utf-8")
    assert "headline: Gameplay Designer | Combat" in text
    assert "# Reword a bullet for this listing without touching the master:" in text


def test_saving_a_tailor_keeps_a_new_project_order(ws):
    path = ws.apps_dir / EXAMPLE_APP / "tailor.yaml"
    before = path.read_text(encoding="utf-8")
    t = build.load_yaml(path)
    t["projects"] = dict(reversed(list(t["projects"].items())))
    ws.save_tailor(EXAMPLE_APP, t)
    assert list(build.load_yaml(path)["projects"]) == list(t["projects"])
    text = path.read_text(encoding="utf-8")
    assert "# printed in this order" in text and text.count("\n\n") == before.count("\n\n")


def test_saving_the_master_keeps_comments_and_history(ws):
    m = ws.master()
    m["positions"][0]["bullets"][0]["short"] = "Led ranked mode design"
    ws.save_master(m)
    text = ws.master_text()
    assert "short: Led ranked mode design" in text
    assert "# Optional tighter wording" in text and "variant_of makes" in text  # comments survive
    assert len(list(ws.history_dir.glob("master_*.yaml"))) == 1


def test_save_master_refuses_an_invalid_master(ws):
    m = ws.master()
    m["positions"][0]["bullets"][0]["variant_of"] = "missing"
    before = ws.master_text()
    with pytest.raises(build.BuildError):
        ws.save_master(m)
    assert ws.master_text() == before


# ----- removing a bullet an application uses -----

def without(master, bullet):
    """The master minus one bullet."""
    for o in master["positions"] + master.get("projects", []):
        o["bullets"] = [b for b in o.get("bullets") or [] if b["id"] != bullet]
    return master


def save_both_ways(ws):
    """The Bullets view's save and the Raw YAML save."""
    return [ws.save_master, lambda m: ws.save_master_text(yaml.safe_dump(m, sort_keys=False))]


@pytest.mark.parametrize("path", [0, 1], ids=["bullets", "raw"])
def test_saving_refuses_to_remove_a_selected_bullet(ws, path):
    before = ws.master_text()
    with pytest.raises(build.BuildError, match=rf"rr-boosts \(used by {EXAMPLE_APP}\)"):
        save_both_ways(ws)[path](without(ws.master(), "rr-boosts"))
    assert ws.master_text() == before


@pytest.mark.parametrize("path", [0, 1], ids=["bullets", "raw"])
def test_saving_refuses_to_remove_an_overridden_bullet(ws, path):
    t = ws.apps_dir / EXAMPLE_APP / "tailor.yaml"
    tailor = build.load_yaml(t)
    unused = next(b["id"] for b in ws.master()["positions"][0]["bullets"]
                  if b["id"] not in tailor["positions"]["pixel-forge-sr"]["bullets"])
    tailor["overrides"][unused] = "Reworded"
    ws.save_tailor(EXAMPLE_APP, tailor)
    with pytest.raises(build.BuildError, match=rf"{unused} \(used by {EXAMPLE_APP}\)"):
        save_both_ways(ws)[path](without(ws.master(), unused))


def test_saving_refuses_to_rename_or_move_a_selected_bullet(ws):
    m = ws.master()
    next(b for b in m["positions"][0]["bullets"] if b["id"] == "rr-boosts")["id"] = "rr-renamed"
    with pytest.raises(build.BuildError, match="rr-boosts"):
        ws.save_master(m)
    m = ws.master()
    b = next(b for b in m["positions"][0]["bullets"] if b["id"] == "rr-boosts")
    m["positions"][0]["bullets"].remove(b)
    m["positions"][1]["bullets"].append(b)
    with pytest.raises(build.BuildError, match="rr-boosts"):
        ws.save_master(m)


def test_saving_may_remove_a_bullet_nothing_uses(ws):
    tailor = build.load_yaml(ws.apps_dir / EXAMPLE_APP / "tailor.yaml")
    unused = next(b["id"] for b in ws.master()["positions"][0]["bullets"]
                  if b["id"] not in tailor["positions"]["pixel-forge-sr"]["bullets"])
    ws.save_master(without(ws.master(), unused))
    assert unused not in ws.master_text()


def test_a_submitted_application_does_not_block_a_removal(ws):
    fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    ws.save_master(without(ws.master(), "rr-boosts"))
    assert "rr-boosts" not in ws.master_text()


def test_an_unknown_id_already_in_a_tailor_does_not_block_other_saves(ws):
    t = build.load_yaml(ws.apps_dir / EXAMPLE_APP / "tailor.yaml")
    t["positions"]["pixel-forge-sr"]["bullets"].append("edited-in-by-hand")
    ws.save_tailor(EXAMPLE_APP, t)
    m = ws.master()
    m["positions"][0]["bullets"][0]["text"] = "Reworded"
    ws.save_master(m)
    assert "edited-in-by-hand" in ws.bullet_usage()


# ----- gaps and studio notes -----

def test_gap_summary_groups_by_topic(ws):
    other = ws.apps_dir / "other-studio-designer"
    other.mkdir()
    (other / "listing.md").write_text("x", encoding="utf-8")
    (other / "listing.yaml").write_text(
        "studio: Other\ngaps:\n  - text: Nothing on VFX\n    topic: animation-vfx\n  - a plain gap\n", encoding="utf-8")
    gaps = ws.gap_summary()
    assert gaps[0]["topic"] == "animation-vfx" and len(gaps[0]["apps"]) == 2
    assert {"animation-vfx", "unreal-engine-5"} <= set(ws.gap_topics())
    assert any(g["items"][0]["text"] == "a plain gap" for g in gaps)


def test_studio_notes_round_trip(ws):
    assert "Lantern Hollow" in ws.studio_notes("sample studio")
    ws.save_studio_notes("New Place", "Met their team at a jam.")
    assert ws.studio_notes("New Place") == "Met their team at a jam."
    ws.save_studio_notes("New Place", "")
    assert ws.studio_notes("New Place") == ""
    assert "Lantern Hollow" in ws.studio_notes("Sample Studio")
    assert ws.load_app(EXAMPLE_APP)["studio_notes"].startswith("Played")


def test_create_app_starts_from_priority_one_bullets(ws):
    name = ws.create_app("Test Forge", "Combat Designer", "Design bosses.")
    assert name == "test-forge-combat-designer"
    t = build.load_yaml(ws.apps_dir / name / "tailor.yaml")
    assert "rr-lead" in t["positions"]["pixel-forge-sr"]["bullets"]
    assert "rr-mentor" not in t["positions"]["pixel-forge-sr"]["bullets"]


def test_a_repeat_studio_and_role_gets_a_numbered_folder(ws):
    first = ws.create_app("Test Forge", "Combat Designer", "one")
    second = ws.create_app("Test Forge", "Combat Designer", "two")
    third = ws.create_app("Test Forge", "Combat Designer", "three")
    assert (first, second, third) == ("test-forge-combat-designer", "test-forge-combat-designer-2",
                                      "test-forge-combat-designer-3")
    assert "two" in ws.load_app(second)["listing"] and "one" in ws.load_app(first)["listing"]
    assert ws.load_app(second)["tailor"]["target"] == {"studio": "Test Forge", "role": "Combat Designer"}
    assert folder_name("Test Forge", "Combat Designer") == first  # the base name does not change


def test_create_app_never_picks_a_variant_with_its_partner(ws):
    m = ws.master()
    variant = next(b for b in m["positions"][0]["bullets"] if b["id"] == "rr-live-model")
    variant["priority"] = 1  # rr-live, the plain version, is priority 1 too
    ws.save_master(m)
    name = ws.create_app("Test Forge", "Live Designer", "")
    t = build.load_yaml(ws.apps_dir / name / "tailor.yaml")
    ids = t["positions"]["pixel-forge-sr"]["bullets"]
    assert "rr-live" in ids and "rr-live-model" not in ids
    build.resolve(ws.master(), t, False)  # the starter builds


@pytest.mark.parametrize("name", ["../data", "a/b", "", ".hidden", "..", "a\\b", "東京/../x", "_x", "a:b"])
def test_app_names_cannot_escape_the_folder(ws, name):
    with pytest.raises(build.BuildError):
        ws.app_dir(name)


# ----- renaming the studio -----

def rename_studio(ws, new, name=EXAMPLE_APP):
    t = build.load_yaml(ws.apps_dir / name / "tailor.yaml")
    t["target"]["studio"] = new
    ws.save_tailor(name, t)
    return t


def test_renaming_the_studio_keeps_the_pdfs_and_notes(ws):
    app, resume, letter = fake_pdfs(ws)
    notes = ws.studio_notes("Sample Studio")
    rename_studio(ws, "Lantern Works")
    loaded = ws.load_app(EXAMPLE_APP)
    assert loaded["pdfs"]["resume"]["exists"] and loaded["pdfs"]["letter"]["exists"]
    assert loaded["pdfs"]["resume"]["file"].endswith("_Resume_Lantern_Works.pdf")
    assert not (app / resume).exists() and not (app / letter).exists()
    assert loaded["studio_notes"] == notes
    assert ws.studio_notes("Sample Studio") == ""  # moved, not copied


def test_a_rename_leaves_notes_another_application_still_uses(ws):
    notes = ws.studio_notes("Sample Studio")
    other = rename_studio(ws, "Sample Studio", "harbor-light-games-senior-combat-designer")
    assert other["target"]["studio"] == "Sample Studio"
    rename_studio(ws, "Lantern Works")
    assert ws.studio_notes("Lantern Works") == notes
    assert ws.studio_notes("Sample Studio") == notes


def test_a_rename_never_replaces_the_new_names_notes(ws):
    old = ws.studio_notes("Sample Studio")
    ws.save_studio_notes("Lantern Works", "Met their team at a jam.")
    rename_studio(ws, "Lantern Works")
    assert ws.studio_notes("Lantern Works") == "Met their team at a jam."
    assert ws.studio_notes("Sample Studio") == old


def test_a_rename_that_only_changes_case_still_finds_the_pdfs(ws):
    app, _, _ = fake_pdfs(ws)
    notes = ws.studio_notes("Sample Studio")
    rename_studio(ws, "SAMPLE STUDIO")
    assert ws.load_app(EXAMPLE_APP)["studio_notes"] == notes
    resume = ws.load_app(EXAMPLE_APP)["pdfs"]["resume"]["file"]
    assert resume in [p.name for p in app.glob("*.pdf")]


def test_a_rename_does_not_overwrite_a_pdf_already_there(ws):
    app, resume, _ = fake_pdfs(ws)
    t = build.load_yaml(app / "tailor.yaml")
    t["target"]["studio"] = "Lantern Works"
    target = build.output_names(ws.master(), t, app)[0]
    (app / target).write_bytes(b"%PDF-1.7 older")
    with build.collect_warnings() as warnings:
        ws.save_tailor(EXAMPLE_APP, t)
    assert (app / target).read_bytes() == b"%PDF-1.7 older" and (app / resume).exists()
    assert any("already exists" in w for w in warnings)


def test_a_rename_leaves_a_submitted_application_alone(ws):
    app, resume, letter = fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    frozen = {p.name: p.read_bytes() for p in (app / "submitted").iterdir()}
    notes = ws.studio_notes("Sample Studio")
    rename_studio(ws, "Lantern Works")
    assert {p.name: p.read_bytes() for p in (app / "submitted").iterdir()} == frozen
    assert (app / resume).exists() and (app / letter).exists()
    assert ws.studio_notes("Sample Studio") == notes and ws.studio_notes("Lantern Works") == ""


def test_saving_without_a_rename_touches_neither_pdfs_nor_notes(ws):
    app, resume, _ = fake_pdfs(ws)
    before = ws.studios_path.read_bytes()
    t = build.load_yaml(app / "tailor.yaml")
    t["headline"] = "Gameplay Designer | Combat"
    ws.save_tailor(EXAMPLE_APP, t)
    assert (app / resume).exists() and ws.studios_path.read_bytes() == before


# ----- a submitted application opens as it was sent -----

def edit_after_sending(ws, app):
    m = ws.master()
    first = m["positions"][0]["bullets"][0]
    sent = first["text"]
    first["text"] = "Edited after sending."
    ws.save_master(m)
    t = build.load_yaml(app / "tailor.yaml")
    t["headline"] = "Edited after sending"
    ws.save_tailor(EXAMPLE_APP, t)
    ws.save_text(EXAMPLE_APP, "cover-letter.md", "Edited after sending.")
    ws.save_text(EXAMPLE_APP, "listing.md", "Edited after sending.")
    (app / "listing.yaml").write_text("studio: Edited after sending\n", encoding="utf-8")
    return sent


def test_a_submitted_application_loads_what_was_sent(ws):
    app, _, _ = fake_pdfs(ws)
    before = ws.load_app(EXAMPLE_APP)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    sent = edit_after_sending(ws, app)
    loaded = ws.load_app(EXAMPLE_APP)
    assert loaded["master"]["positions"][0]["bullets"][0]["text"] == sent
    assert ws.master()["positions"][0]["bullets"][0]["text"] == "Edited after sending."
    for key in ("tailor", "letter", "listing", "listing_spec"):
        assert loaded[key] == before[key], key
        assert "Edited after sending" not in str(loaded[key]), key


def test_a_submitted_application_falls_back_to_live_files_it_lacks(ws):
    app, _, _ = fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    edit_after_sending(ws, app)
    for f in ("master.yaml", "tailor.yaml", "cover-letter.md", "listing.md", "listing.yaml"):
        (app / "submitted" / f).unlink()
    loaded = ws.load_app(EXAMPLE_APP)
    assert loaded["master"] is None  # the editor then uses the live master
    assert loaded["tailor"]["headline"] == "Edited after sending"
    assert loaded["letter"] == "Edited after sending."
    assert loaded["listing"] == "Edited after sending."
    assert loaded["listing_spec"]["studio"] == "Edited after sending"


def test_an_unsubmitted_application_loads_the_live_files(ws):
    app, _, _ = fake_pdfs(ws)
    ws.save_text(EXAMPLE_APP, "cover-letter.md", "Live letter.")
    loaded = ws.load_app(EXAMPLE_APP)
    assert loaded["master"] is None and loaded["letter"] == "Live letter."

# ----- names in any script -----

def test_a_non_latin_application_gets_a_usable_folder_and_pdf_names(ws):
    name = ws.create_app("東京ゲームズ", "デザイナー", "ゲームをデザインする")
    assert name == "東京ゲームズ-デザイナー"
    app = ws.app_dir(name)
    loaded = ws.load_app(name)
    assert loaded["tailor"]["target"] == {"studio": "東京ゲームズ", "role": "デザイナー"}
    assert "ゲームをデザインする" in loaded["listing"]
    resume, letter = build.output_names(ws.master(), loaded["tailor"], app)
    assert resume.endswith("_Resume_東京ゲームズ.pdf") and letter.endswith("_Cover_Letter_東京ゲームズ.pdf")
    assert [a["name"] for a in ws.list_apps() if a["name"] == name] == [name]


def test_non_latin_names_stay_apart(ws):
    assert ws.create_app("東京", "Designer", "") != ws.create_app("大阪", "Designer", "")


def test_a_non_latin_application_survives_a_snapshot(ws):
    name = ws.create_app("東京ゲームズ", "デザイナー", "")
    snap = ws.create_snapshot("test")
    (ws.app_dir(name) / "listing.md").write_text("changed", encoding="utf-8")
    ws.restore_snapshot(snap["name"])
    assert "東京ゲームズ" in ws.load_app(name)["listing"]


def test_a_name_of_only_symbols_gets_a_generated_folder(ws):
    name = ws.create_app("!!!", "???", "")
    assert re.fullmatch(r"app-[0-9a-f]{8}", name)
    ws.app_dir(name)
    assert ws.create_app("!!!", "???", "") == f"{name}-2"
    resume, _ = build.output_names(ws.master(), {"target": {"studio": "!!!"}}, ws.apps_dir / name)
    assert resume.endswith(f"_Resume_{name.replace('-', '_')}.pdf")


def test_slug_keeps_every_script_and_never_leaves_a_pdf_name_empty(tmp_path):
    assert build.slug("Alex Example!") == "Alex_Example"
    assert build.slug("José Núñez") == "José_Núñez"
    assert build.slug("東京 ゲームズ") == "東京_ゲームズ"
    assert build.slug("!!!") == ""
    master = {"basics": {"name": "???"}}
    assert build.output_names(master, {"target": {"studio": "!!!"}}, tmp_path / "---") == \
        ("Applicant_Resume_Application.pdf", "Applicant_Cover_Letter_Application.pdf")


def test_new_prints_a_non_latin_name_on_a_console_that_cannot(home, monkeypatch):
    monkeypatch.setenv("DYNAMICRESUME_HOME", str(home))
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    r = subprocess.run([sys.executable, str(REPO / "build.py"), "new", "東京ゲームズ", "デザイナー"],
                       capture_output=True, encoding="cp1252", errors="replace")
    assert r.returncode == 0, r.stderr
    assert (home / "applications" / "東京ゲームズ-デザイナー" / "tailor.yaml").exists()


# ----- removing what else an application names -----

def pick_for_app(ws, **fields):
    """Make the demo application name more than the bullets it selects."""
    t = build.load_yaml(ws.apps_dir / EXAMPLE_APP / "tailor.yaml")
    t.update(fields)
    ws.save_tailor(EXAMPLE_APP, t)


def without_unselected_position(m, position):
    m["positions"] = [p for p in m["positions"] if p["id"] != position]
    return m


@pytest.mark.parametrize("path", [0, 1], ids=["forms", "raw"])
@pytest.mark.parametrize("fields, change, named", [
    ({"games": ["pocket-golf"]}, lambda m: m["games"].pop(2), "game pocket-golf"),
    ({"skill_groups": ["Platforms"]}, lambda m: m["skills"].pop(3), "skill group Platforms"),
    ({"projects": ["jam-tools"]}, lambda m: m["projects"].pop(1), "project jam-tools"),
    ({"projects": {"jam-tools": {"bullets": []}}}, lambda m: m["projects"].pop(1), "project jam-tools"),
], ids=["game", "skill-group", "project-in-a-list", "project-in-a-map"])
def test_saving_refuses_to_take_away_what_an_application_names(ws, path, fields, change, named):
    pick_for_app(ws, **fields)
    m = ws.master()
    for p in m["positions"]:  # only the application's use should stop this save
        if p.get("game") == "pocket-golf":
            del p["game"]
    change(m)
    before = ws.master_text()
    with pytest.raises(build.BuildError, match=rf"{named} \(used by {EXAMPLE_APP}\)"):
        save_both_ways(ws)[path](m)
    assert ws.master_text() == before


def test_saving_refuses_to_remove_a_position_an_application_lists_without_bullets(ws):
    t = build.load_yaml(ws.apps_dir / EXAMPLE_APP / "tailor.yaml")
    t["positions"]["fd-associate"] = {"bullets": []}
    ws.save_tailor(EXAMPLE_APP, t)
    with pytest.raises(build.BuildError, match=rf"position fd-associate \(used by {EXAMPLE_APP}\)"):
        ws.save_master(without_unselected_position(ws.master(), "fd-associate"))


def test_saving_refuses_to_remove_a_game_a_position_points_at(ws):
    m = ws.master()
    m["games"] = [g for g in m["games"] if g["id"] != "pocket-golf"]
    with pytest.raises(build.BuildError, match=r"game pocket-golf \(used by position fd-associate\)"):
        ws.save_master(m)


def test_a_game_can_go_once_nothing_points_at_it(ws):
    m = ws.master()
    m["games"] = [g for g in m["games"] if g["id"] != "pocket-golf"]
    del next(p for p in m["positions"] if p["id"] == "fd-associate")["game"]
    ws.save_master(m)
    assert "pocket-golf" not in {g["id"] for g in ws.master()["games"]}


def test_a_submitted_application_does_not_hold_anything_in_place(ws):
    pick_for_app(ws, games=["pocket-golf"])
    assert ws.thing_usage()["game"]["pocket-golf"] == [EXAMPLE_APP]
    fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    assert ws.thing_usage()["game"] == {}


def test_thing_usage_lists_what_each_application_names(ws):
    pick_for_app(ws, games=["robo-racers"], skill_groups=["Design"], projects=["jam-tools"])
    used = ws.thing_usage()
    assert used["game"] == {"robo-racers": [EXAMPLE_APP]}
    assert used["skill group"] == {"Design": [EXAMPLE_APP]}
    assert used["project"] == {"jam-tools": [EXAMPLE_APP]}
    assert EXAMPLE_APP in used["position"]["pixel-forge-sr"]


# ----- what a form can leave blank or repeat -----

@pytest.mark.parametrize("change, message", [
    (lambda m: m["positions"][0].update(company=""), "needs company"),
    (lambda m: m["positions"][0].update(start="  "), "needs start"),
    (lambda m: m["games"][0].update(name=""), "needs name"),
    (lambda m: m["games"].append(dict(m["games"][0])), "two games use the id"),
    (lambda m: m["positions"].append({**m["positions"][0], "bullets": []}), "two positions use the id"),
    (lambda m: m["projects"][0].update(name=""), "needs name"),
    (lambda m: m["education"][0].update(school=""), "has no school"),
    (lambda m: m["education"][0].update(end=""), "needs end"),
    (lambda m: m["skills"][0].update(group=""), "has no group"),
    (lambda m: m["skills"].append(dict(m["skills"][0])), "two skills use the group"),
], ids=["company", "start", "game-name", "game-id", "position-id", "project-name", "school", "end", "group", "group-name"])
def test_saving_refuses_blank_and_repeated_fields(ws, change, message):
    m = ws.master()
    change(m)
    before = ws.master_text()
    with pytest.raises(build.BuildError, match=message):
        ws.save_master(m)
    assert ws.master_text() == before


def test_forms_round_trip_new_entries_and_keep_comments(ws):
    m = ws.master()
    m["basics"]["paper"] = "a4"
    m["games"].append({"id": "star-foundry", "name": "Star Foundry", "start": "2024-01", "end": "present"})
    m["education"].append({"school": "Night School", "start": "2020-01", "end": "2021-01"})
    m["positions"].insert(0, {"id": "acme", "company": "Acme", "title": "Lead", "start": "2026-11", "end": "present", "bullets": []})
    m["projects"].append({"id": "new-tool", "name": "New Tool", "bullets": []})
    m["positions"][1], m["positions"][2] = m["positions"][2], m["positions"][1]
    ws.save_master(m)
    saved = ws.master()
    assert [p["id"] for p in saved["positions"]] == ["acme", "dd-designer", "pixel-forge-sr", "fd-associate"]
    assert saved["games"][-1]["id"] == "star-foundry" and saved["basics"]["paper"] == "a4"
    text = ws.master_text()
    assert "# Optional tighter wording" in text and "variant_of makes" in text
