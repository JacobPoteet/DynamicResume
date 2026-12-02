"""Restoring part of a snapshot (only the master, or one application) and the preview of what
restoring would change."""
from types import SimpleNamespace

import pytest

import build
from conftest import EXAMPLE_APP
from studio import server
from test_workspace import bullet, edit_master, edit_tailor, fake_pdfs


def app_file(ws, name="tailor.yaml", app=EXAMPLE_APP):
    return ws.apps_dir / app / name


def test_the_preview_lists_what_differs_by_part(ws):
    snap = ws.create_snapshot("test")
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Reworded since"))
    edit_tailor(ws, lambda t: t.update(headline="Edited since"))
    p = ws.snapshot_preview(snap["name"])
    assert not p["master"]["same"] and p["master"]["problem"] is None
    assert [(r["change"], r["before"]) for r in p["master"]["rows"]] == [("reworded", "Reworded since")]
    app = next(a for a in p["apps"] if a["name"] == EXAMPLE_APP)
    assert app["changed"] and app["exists"] and not app["submitted"] and app["problem"] is None
    assert {f["path"]: f["change"] for f in app["files"]}[f"applications/{EXAMPLE_APP}/tailor.yaml"] == "changed"
    assert app["changes"]["fields"][0] == {"label": "Headline", "before": "Edited since", "after": app["changes"]["fields"][0]["after"]}
    assert all(f["change"] == "same" for f in p["other"])


def test_an_unchanged_snapshot_previews_as_the_same(ws):
    snap = ws.create_snapshot("test")
    p = ws.snapshot_preview(snap["name"])
    assert p["master"]["same"] and not any(a["changed"] for a in p["apps"])


def test_restoring_only_the_master_leaves_applications_alone(ws):
    snap = ws.create_snapshot("test")
    before = ws.master_text()
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Reworded since"))
    edit_tailor(ws, lambda t: t.update(headline="Edited since"))
    history = len(ws.master_history())
    r = ws.restore_snapshot(snap["name"], "master")
    assert ws.master_text() == before
    assert "Edited since" in app_file(ws).read_text(encoding="utf-8")
    assert r["backup"].endswith("before-restore-master.zip") and r["restored"] == 1
    assert len(ws.master_history()) == history + 1  # a master save: the replaced one is kept
    with pytest.raises(build.BuildError, match="same as the master now"):
        ws.restore_snapshot(snap["name"], "master")


def test_restoring_only_the_master_refuses_what_an_application_now_needs(ws):
    snap = ws.create_snapshot("test")
    edit_master(ws, lambda m: m["positions"][0]["bullets"].append({"id": "added-later", "text": "Added later", "tags": [], "priority": 3}))
    edit_tailor(ws, lambda t: t["positions"]["pixel-forge-sr"]["bullets"].append("added-later"))
    p = ws.snapshot_preview(snap["name"])
    assert "added-later" in p["master"]["problem"]
    before = ws.master_text()
    snaps = len(ws.list_snapshots())
    with pytest.raises(build.BuildError, match="still in use"):
        ws.restore_snapshot(snap["name"], "master")
    assert ws.master_text() == before and len(ws.list_snapshots()) == snaps  # no backup for a refused restore


def test_restoring_one_application_leaves_the_master_and_tracking(ws):
    app_file(ws, "tracking.yaml").write_text("events: []\n", encoding="utf-8")  # stands in for a saved job
    snap = ws.create_snapshot("test")
    original = app_file(ws).read_text(encoding="utf-8")
    edit_tailor(ws, lambda t: t.update(headline="Edited since"))
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Reworded since"))
    app_file(ws, "tracking.yaml").write_text("events: []\nfollow_up: 2026-11-01\n", encoding="utf-8")
    logged = app_file(ws, "tracking.yaml").read_text(encoding="utf-8")
    r = ws.restore_snapshot(snap["name"], "app", EXAMPLE_APP)
    assert app_file(ws).read_text(encoding="utf-8") == original
    assert app_file(ws, "tracking.yaml").read_text(encoding="utf-8") == logged
    assert "Reworded since" in ws.master_text()
    assert r["kept_tracking"] == 1 and r["backup"].endswith(f"before-restore-{EXAMPLE_APP}.zip")


def test_a_deleted_application_comes_back_on_its_own(ws):
    snap = ws.create_snapshot("test")
    ws.delete_app(EXAMPLE_APP)
    p = ws.snapshot_preview(snap["name"])
    app = next(a for a in p["apps"] if a["name"] == EXAMPLE_APP)
    assert not app["exists"] and all(f["change"] == "added" for f in app["files"])
    ws.restore_snapshot(snap["name"], "app", EXAMPLE_APP)
    assert app_file(ws).exists()


def test_a_submitted_application_is_not_restored_on_its_own(ws):
    snap = ws.create_snapshot("test")
    fake_pdfs(ws)
    ws.submit_app(EXAMPLE_APP, "2026-10-22")
    p = ws.snapshot_preview(snap["name"])
    app = next(a for a in p["apps"] if a["name"] == EXAMPLE_APP)
    assert app["submitted"] and "Unsubmit" in app["problem"]
    with pytest.raises(build.BuildError, match="Unsubmit"):
        ws.restore_snapshot(snap["name"], "app", EXAMPLE_APP)


def test_the_preview_warns_when_a_restored_application_would_not_build(ws):
    edit_master(ws, lambda m: m["positions"][0]["bullets"].append({"id": "gone-later", "text": "Gone later", "tags": [], "priority": 3}))
    edit_tailor(ws, lambda t: t["positions"]["pixel-forge-sr"]["bullets"].append("gone-later"))
    snap = ws.create_snapshot("test")
    edit_tailor(ws, lambda t: t["positions"]["pixel-forge-sr"]["bullets"].remove("gone-later"))
    edit_master(ws, lambda m: m["positions"][0]["bullets"].pop())
    app = next(a for a in ws.snapshot_preview(snap["name"])["apps"] if a["name"] == EXAMPLE_APP)
    assert "would not build" in app["problem"] and "gone-later" in app["problem"]


@pytest.mark.parametrize("only, app, match", [
    ("templates", None, "cannot restore only"),
    ("app", "../data", "bad application name"),
    ("app", "no-such-app", "no application named"),
])
def test_partial_restores_check_what_they_are_given(ws, only, app, match):
    snap = ws.create_snapshot("test")
    with pytest.raises(build.BuildError, match=match):
        ws.restore_snapshot(snap["name"], only, app)


def test_the_snapshot_routes(ws):
    studio = SimpleNamespace(ws=ws, versions=lambda name=None: {"master": 1})
    snap = ws.create_snapshot("test")
    edit_tailor(ws, lambda t: t.update(headline="Edited since"))
    assert server.snapshot_preview(studio, {}, {}, snap["name"])["name"] == snap["name"]
    r = server.restore_snapshot(studio, {"only": "app", "app": EXAMPLE_APP}, {}, snap["name"])
    assert r["restored"] >= 1 and r["versions"] == {"master": 1}
    assert "Edited since" not in app_file(ws).read_text(encoding="utf-8")
