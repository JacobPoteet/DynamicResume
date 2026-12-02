"""The cover letter paragraph library: data/paragraphs.yaml, its guarded saves, the lint rules
letters get, the routes the Cover letter tab uses, and what a draft's prompt says about it."""
import threading
from types import SimpleNamespace

import pytest

import build
from build import ROOT, BuildError
from conftest import EXAMPLE_APP
from studio import paragraphs, server
from studio.draft import Drafts


def ids(ws):
    return [p["id"] for p in paragraphs.load(ws)]


def test_the_demo_library_loads(ws):
    items = paragraphs.load(ws)
    assert [p["id"] for p in items] == ["why-games", "working-style", "action-combat"]
    assert items[0]["title"] == "Why games" and items[0]["tags"] == ["motivation"]
    assert paragraphs.listing(ws)["warnings"] == []


def test_no_file_is_an_empty_library(ws):
    paragraphs.path(ws).unlink()
    assert paragraphs.listing(ws) == {"paragraphs": [], "version": "", "warnings": []}
    r = paragraphs.add(ws, {"title": "First one", "text": "Some text."}, "")
    assert [p["id"] for p in r["paragraphs"]] == ["first-one"]


def test_add_edit_and_delete(ws):
    v = paragraphs.version(ws)
    r = paragraphs.add(ws, {"title": "Live  service", "tags": "Live Ops, events, live ops", "text": "I ran  weekly\nevents."}, v)
    assert r["paragraphs"][-1] == {"id": "live-service", "title": "Live service", "tags": ["live ops", "events"],
                                   "text": "I ran weekly events."}
    r = paragraphs.update(ws, "live-service", {"id": "live-ops", "title": "Live ops", "text": "I ran weekly events for a year."}, r["version"])
    assert ids(ws)[-1] == "live-ops" and paragraphs.load(ws)[-1]["tags"] == []
    r = paragraphs.delete(ws, "live-ops", r["version"])
    assert ids(ws) == ["why-games", "working-style", "action-combat"]


def test_saves_keep_comments_and_the_file_before(ws):
    before = paragraphs.path(ws).read_text(encoding="utf-8")
    paragraphs.update(ws, "why-games", {"id": "why-games", "title": "Why games", "tags": ["motivation"], "text": "Shorter."})
    text = paragraphs.path(ws).read_text(encoding="utf-8")
    assert text.startswith("# Fictional demo.") and "\n- id: why-games\n  title: Why games\n  tags: [motivation]\n  text: Shorter.\n" in text
    # The layout stays the one people write by hand, so a paragraph appended in an editor still parses.
    paragraphs.path(ws).write_text(text + "- id: by-hand\n  title: By hand\n  text: Typed.\n", encoding="utf-8")
    assert ids(ws)[-1] == "by-hand"
    kept = list(paragraphs.history_dir(ws).glob("paragraphs_*.yaml"))
    assert [k.read_text(encoding="utf-8") for k in kept] == [before]


def test_a_paragraph_of_several_is_written_as_a_block(ws):
    paragraphs.add(ws, {"title": "Two", "text": "First part.\n\n\nSecond part."})
    assert paragraphs.load(ws)[-1]["text"] == "First part.\n\nSecond part."
    assert "text: |" in paragraphs.path(ws).read_text(encoding="utf-8")


@pytest.mark.parametrize("para, message", [
    ({"title": "Empty", "text": "  "}, "needs text"),
    ({"id": "Bad Id", "title": "x", "text": "t"}, "lowercase letters"),
    ({"title": "Why games", "text": "t"}, "already used"),
    ("not a dict", "needs a title"),
])
def test_bad_paragraphs_are_refused(ws, para, message):
    before = paragraphs.path(ws).read_bytes()
    with pytest.raises(BuildError, match=message):
        paragraphs.add(ws, para)
    assert paragraphs.path(ws).read_bytes() == before


def test_renaming_onto_another_id_is_refused(ws):
    with pytest.raises(BuildError, match="already used"):
        paragraphs.update(ws, "why-games", {"id": "working-style", "title": "x", "text": "t"})
    with pytest.raises(BuildError, match="no paragraph named"):
        paragraphs.update(ws, "gone", {"title": "x", "text": "t"})


def test_a_save_over_an_outside_edit_is_refused(ws):
    v = paragraphs.version(ws)
    outside = "- id: from-outside\n  title: From outside\n  text: Written in a text editor.\n"
    paragraphs.path(ws).write_text(outside, encoding="utf-8")
    for r in (paragraphs.add(ws, {"title": "Mine", "text": "Mine."}, v),
              paragraphs.update(ws, "from-outside", {"title": "Mine", "text": "Mine."}, v),
              paragraphs.delete(ws, "from-outside", v)):
        assert r["conflict"] is True and [p["id"] for p in r["paragraphs"]] == ["from-outside"]
        assert r["version"] == paragraphs.version(ws)
    assert paragraphs.path(ws).read_text(encoding="utf-8") == outside
    # Saving again from the version it handed back goes through.
    r = paragraphs.add(ws, {"title": "Mine", "text": "Mine."}, r["version"])
    assert "conflict" not in r and ids(ws) == ["from-outside", "mine"]


def test_library_text_gets_the_letter_lint_rules(ws):
    r = paragraphs.add(ws, {"title": "Loud", "text": f"I am excited to leverage this {build.EM_DASH} **really**."})
    w = " | ".join(r["warnings"])
    assert "em dash in paragraph loud" in w and "'excited to'" in w and "'leverage'" in w
    assert "paragraph loud has Markdown (bold)" in w
    assert len(paragraphs.listing(ws)["warnings"]) == len(r["warnings"])


def test_a_broken_file_is_reported(ws):
    paragraphs.path(ws).write_text("id: [unclosed\n", encoding="utf-8")
    with pytest.raises(BuildError, match="not valid YAML"):
        paragraphs.load(ws)
    paragraphs.path(ws).write_text("id: one\n", encoding="utf-8")
    with pytest.raises(BuildError, match="should be a list"):
        paragraphs.load(ws)


def test_the_routes(ws):
    s = SimpleNamespace(ws=ws)
    got = server.get_paragraphs(s, {}, {})
    r = server.add_paragraph(s, {"paragraph": {"title": "Route", "text": "Via the API."}, "version": got["version"]}, {})
    assert r["paragraphs"][-1]["id"] == "route" and r["warnings"] == []
    r = server.update_paragraph(s, {"paragraph": {"id": "route", "title": "Route", "text": "Edited."}, "version": r["version"]}, {}, "route")
    assert r["paragraphs"][-1]["text"] == "Edited."
    assert server.delete_paragraph(s, {}, {"version": [got["version"]]}, "route")["conflict"] is True
    r = server.delete_paragraph(s, {}, {"version": [r["version"]]}, "route")
    assert "route" not in [p["id"] for p in r["paragraphs"]]


def test_snapshots_keep_the_library(ws):
    import zipfile
    snap = ws.create_snapshot("lib")
    with zipfile.ZipFile(ws.snap_dir / snap["name"]) as z:
        assert "data/paragraphs.yaml" in z.namelist()


# ----- drafts -----

def prompt(ws):
    return Drafts(ws, threading.Lock(), ROOT / "build" / "pytest")._prompt(ws.app_dir(EXAMPLE_APP))


def test_a_draft_gets_the_library_as_source_text(ws):
    p = prompt(ws)
    assert "data/paragraphs.yaml" in p and "never add a game" in p
    assert "[why-games] Why games (motivation)\nI started designing levels" in p
    assert "[action-combat] Action and combat games (combat, genre)" in p


def test_a_draft_without_a_library_says_nothing_about_one(ws):
    paragraphs.path(ws).unlink()
    assert "paragraphs.yaml" not in prompt(ws)
    paragraphs.path(ws).write_text("not: a list\n", encoding="utf-8")
    assert "paragraphs.yaml" not in prompt(ws)  # a broken library never stops a draft
