"""The master history page: kept versions, what each save changed, and restoring one."""
import copy
from types import SimpleNamespace

import pytest
import yaml

import build
from conftest import EXAMPLE_APP
from studio import server
from studio.changes import compare_master
from test_workspace import bullet, edit_master


def rows_by(rows, change):
    return [r for r in rows if r["change"] == change]


def test_compare_master_names_bullet_changes(master):
    after = copy.deepcopy(master)
    bullet(after, "rr-boosts")["text"] = "Reworded"
    bullet(after, "rr-boosts")["tags"] = ["new-tag"]
    after["positions"][0]["bullets"].append({"id": "brand-new", "text": "A new bullet", "tags": [], "priority": 3})
    gone = after["positions"][0]["bullets"].pop(0)["id"]
    after["basics"]["phone"] = "555-0100"
    rows = compare_master(master, after)
    assert [r["id"] for r in rows_by(rows, "added")] == ["brand-new"]
    assert [r["id"] for r in rows_by(rows, "removed")] == [gone]
    reworded = rows_by(rows, "reworded")
    assert reworded[0]["id"] == "rr-boosts" and reworded[0]["text"] == "Reworded" and reworded[0]["before"]
    edited = [r for r in rows_by(rows, "edited") if r["kind"] == "bullet"]
    assert edited[0]["fields"][0]["label"] == "Tags" and edited[0]["fields"][0]["after"] == "new-tag"
    contact = [r for r in rows if r["kind"] == "basics"]
    assert contact[0]["fields"] == [{"label": "phone", "before": master["basics"].get("phone") or "(none)", "after": "555-0100"}]


def test_compare_master_names_moves_and_order(master):
    after = copy.deepcopy(master)
    moved = after["positions"][0]["bullets"].pop()
    after["positions"][1]["bullets"].append(moved)
    after["skills"].reverse()
    rows = compare_master(master, after)
    assert rows_by(rows, "moved")[0]["id"] == moved["id"]
    assert any(r["kind"] == "skills" and r["change"] == "order" for r in rows)
    assert compare_master(master, copy.deepcopy(master)) == []


def test_each_save_lists_a_version_with_what_the_next_save_changed(ws):
    assert ws.master_history() == []
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="First rewording"))
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Second rewording"))
    versions = ws.master_history()
    assert len(versions) == 2 and versions[0]["name"] > versions[1]["name"]  # newest first
    assert all(v["changes"] == 1 and v["parses"] and not v["is_current"] for v in versions)
    newest = ws.master_version_diff(versions[0]["name"])
    assert [(r["change"], r["text"], r["before"]) for r in newest["rows"]] == [("reworded", "Second rewording", "First rewording")]
    assert any(line.startswith("+") and "Second rewording" in line for line in newest["text"]["lines"])
    # Against the master now: what restoring the oldest version would change.
    oldest = ws.master_version_diff(versions[1]["name"], "current")
    assert oldest["rows"][0]["text"] != "Second rewording" and oldest["rows"][0]["before"] == "Second rewording"


def test_restoring_a_version_is_a_save_that_keeps_the_one_it_replaces(ws):
    original = ws.master_text()
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Reworded"))
    oldest = ws.master_history()[-1]["name"]
    ws.restore_master_version(oldest)
    assert ws.master_text() == original
    versions = ws.master_history()
    assert len(versions) == 2 and "Reworded" in (ws.history_dir / versions[0]["name"]).read_text(encoding="utf-8")
    assert versions[-1]["is_current"]
    with pytest.raises(build.BuildError, match="same as the master now"):
        ws.restore_master_version(oldest)


def test_restoring_refuses_to_take_away_what_an_application_uses(ws):
    tailor = build.load_yaml(ws.apps_dir / EXAMPLE_APP / "tailor.yaml")
    used = tailor["positions"]["pixel-forge-sr"]["bullets"][0]
    text = ws.master_text()
    m = ws.master()
    owner = next(p for p in m["positions"] if p["id"] == "pixel-forge-sr")
    owner["bullets"] = [b for b in owner["bullets"] if b["id"] != used]
    ws.history_dir.mkdir(parents=True, exist_ok=True)
    name = "master_2026-01-01_120000_000000.yaml"
    (ws.history_dir / name).write_text(yaml.safe_dump(m, sort_keys=False), encoding="utf-8")
    with pytest.raises(build.BuildError, match="still in use"):
        ws.restore_master_version(name)
    assert ws.master_text() == text


@pytest.mark.parametrize("name", ["../master.yaml", "master_x.yaml", "master_2026-01-01_120000.yml", ""])
def test_history_names_are_checked(ws, name):
    with pytest.raises(build.BuildError):
        ws.master_version_diff(name)


def test_the_history_routes(ws):
    studio = SimpleNamespace(ws=ws, versions=lambda name=None: {"master": 1})
    edit_master(ws, lambda m: bullet(m, "rr-boosts").update(text="Reworded"))
    name = server.master_history(studio, {}, {})["versions"][0]["name"]
    assert server.master_version(studio, {}, {"against": ["current"]}, name)["against"] == "current"
    r = server.restore_master_version(studio, {}, {}, name)
    assert r["restored"] == name and r["versions"] == {"master": 1}
