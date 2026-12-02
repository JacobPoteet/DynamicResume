"""Undo and redo in the editor (studio/static/undo.js), run in Node. Skipped without Node."""
import json
import shutil
import subprocess

import pytest

from conftest import REPO

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="needs Node")


def run(script):
    """Run JavaScript with undo.js loaded and return what it prints as JSON."""
    code = f"const {{ EditHistory, describeTailorChange }} = require({json.dumps(str(REPO / 'studio' / 'static' / 'undo.js'))});\n{script}"
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_undo_and_redo_step_through_saved_states():
    r = run("""
        const h = new EditHistory();
        h.reset("a", "app");
        h.record("b", null, 0); h.record("c", null, 10000);
        const steps = [h.undo(), h.undo(), h.undo(), h.redo(), h.redo(), h.redo()];
        console.log(JSON.stringify({ steps, current: h.current }));
    """)
    assert r == {"steps": ["b", "a", None, "b", "c", None], "current": "c"}


def test_a_new_edit_after_undo_drops_the_redo_steps():
    r = run("""
        const h = new EditHistory();
        h.reset("a");
        h.record("b"); h.undo(); h.record("x");
        console.log(JSON.stringify({ canRedo: h.canRedo, past: h.past, current: h.current }));
    """)
    assert r == {"canRedo": False, "past": ["a"], "current": "x"}


def test_saving_the_same_state_is_not_a_step():
    r = run("""
        const h = new EditHistory();
        h.reset("a");
        console.log(JSON.stringify([h.record("a"), h.canUndo]));
    """)
    assert r == [False, False]


def test_typing_in_one_field_is_one_step_until_it_pauses():
    r = run("""
        const h = new EditHistory();
        h.reset("");
        h.record("H", "field:headline", 0); h.record("He", "field:headline", 500); h.record("Hey", "field:headline", 900);
        const joined = h.past.slice();
        h.record("Hey!", "field:headline", 5000);   // after a pause
        h.record("Hey! x", "field:role", 5100);     // another field
        console.log(JSON.stringify({ joined, past: h.past }));
    """)
    assert r == {"joined": [""], "past": ["", "Hey", "Hey!"]}


def test_the_history_is_capped():
    r = run("""
        const h = new EditHistory(3);
        h.reset("0");
        for (let i = 1; i <= 6; i++) h.record(String(i));
        console.log(JSON.stringify(h.past));
    """)
    assert r == ["3", "4", "5"]


def test_describes_what_a_step_changes():
    a = {"target": {"studio": "S", "role": "R"}, "positions": {"p": {"bullets": ["a", "b"]}}, "headline": "One"}
    b = {"target": {"studio": "S", "role": "R"}, "positions": {"p": {"bullets": ["b", "a", "c"]}, "q": {"bullets": []}},
         "headline": "Two", "short": ["a"]}
    r = run(f"console.log(JSON.stringify([describeTailorChange({json.dumps(a)}, {json.dumps(b)}), describeTailorChange({json.dumps(a)}, {json.dumps(a)})]))")
    assert r == ["1 bullet added, bullet order, 1 position shown, short text, headline", "an edit"]
