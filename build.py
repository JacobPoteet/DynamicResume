#!/usr/bin/env python3
"""Build tailored resume and cover letter PDFs from data/master.yaml.

  python build.py serve                the editor app in your browser (http://127.0.0.1:8765)
  python build.py build <app-folder>   one application (name or path)
  python build.py build master         full pool, multi-page, with tags
  python build.py build-all            every folder in applications/
  python build.py snapshot [label]     zip master, applications and templates into snapshots/
  python build.py check                rebuild every application into build/check/ and report page changes
  python build.py submit <app> [--date YYYY-MM-DD]   freeze the PDFs you sent; builds then skip it
  python build.py unsubmit <app>       undo submit so the application can be edited and rebuilt
  python build.py track <app> [stage]  log a reply, screen, interview, offer or rejection, or show the history
  python build.py new "<studio>" "<role>" [--listing file|-]   start an application folder
  python build.py new --url <posting link> ["<studio>" "<role>"]   import a Greenhouse, Lever or Ashby posting
  python build.py draft <app>          draft it with headless Claude Code, as the app does
  python build.py fit <app> [--report]   fit the resume to one page, or suggest bullets when it has room
  python build.py prep <app> [--round N] [--show]   an interview prep sheet and thank-you email, by headless Claude
  python build.py export <app> [--format txt|docx] [--out DIR]   plain text and DOCX copies (default build/<app>/export/)
  add --example to use examples/ (the public demo data) instead of your own

In a linked git worktree, your data (data/, applications/, Local/, snapshots/) is read from
the main checkout. Set DYNAMICRESUME_HOME to use another folder.
"""
import argparse
import calendar
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


def find_home():
    """Where your own data lives: data/, applications/, Local/, snapshots/, CLAUDE.local.md.

    Usually this checkout. In a linked git worktree it is the main checkout, because those
    folders are gitignored and a worktree has none of its own (or a stale copy).
    DYNAMICRESUME_HOME overrides both."""
    env = os.environ.get("DYNAMICRESUME_HOME")
    if env:
        return Path(env).expanduser().resolve()
    dotgit = ROOT / ".git"
    if dotgit.is_file():  # a worktree's .git file reads "gitdir: <main>/.git/worktrees/<name>"
        m = re.match(r"gitdir:\s*(.+)", dotgit.read_text(encoding="utf-8").strip())
        if m:
            gitdir = Path(m.group(1).strip())
            gitdir = gitdir if gitdir.is_absolute() else (ROOT / gitdir).resolve()
            if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                return gitdir.parent.parent.parent.resolve()
    return ROOT


HOME = find_home()
TEMPLATES = ROOT / "templates"
DEFAULT_TEMPLATE = "resume-inline"
PAPERS = {"letter": "us-letter", "a4": "a4"}  # the `paper` value -> Typst's name for that page
DEFAULT_PAPER = "letter"
TAILOR_KEYS = {"target", "template", "paper", "headline", "games", "positions", "skills_first", "skill_groups",
               "projects", "overrides", "short", "cover_letter"}
BANNED = ["leverage", "passionate about", "drive innovation", "spearhead", "synergy", "cutting-edge", "excited to"]
SUBMITTED = "submitted"  # folder in an application that holds the PDFs as they were sent
EM_DASH = "—"
EN_DASH = "–"


class BuildError(Exception):
    pass


# ---------- helpers ----------

_local = threading.local()  # per thread: the app's board reads while a preview is rendering


def warn(msg):
    sink = getattr(_local, "sink", None)
    if sink is not None:
        sink.append(msg)
    else:
        print(f"WARN: {msg}")


@contextmanager
def collect_warnings():
    """Collect warn() messages into a list instead of printing them."""
    prev = getattr(_local, "sink", None)
    _local.sink = []
    try:
        yield _local.sink
    finally:
        _local.sink = prev


def find_typst():
    exe = shutil.which("typst")
    if exe:
        return exe
    pkgs = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    for p in pkgs.glob("Typst.Typst*/**/typst.exe"):
        return str(p)
    raise BuildError("typst not found. Install it (winget install Typst.Typst) and retry.")


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_master(path):
    """The master file, or a clear error when there is none yet (a first run)."""
    if not Path(path).exists():
        raise BuildError(f"no master file at {rel(path)}. Copy examples/data/master.yaml there and make it yours, "
                         "or run 'python build.py serve' and choose Start from the demo master.")
    return load_yaml(path)


def fmt_date(d):
    s = str(d)
    if s.lower() == "present":
        return "Present"
    m = re.match(r"^(\d{4})-(\d{1,2})", s)
    if not m:
        return s
    return f"{calendar.month_name[int(m.group(2))]} {m.group(1)}"


def date_range(start, end):
    return f"{fmt_date(start)} {EN_DASH} {fmt_date(end)}"


def short_date(d):
    s = str(d)
    if s.lower() == "present":
        return "Present"
    m = re.match(r"^(\d{4})-(\d{1,2})", s)
    if not m:
        return s
    return f"{calendar.month_abbr[int(m.group(2))]} {m.group(1)}"


def short_range(start, end):
    return f"{short_date(start)} {EN_DASH} {short_date(end)}"


def year_range(start, end):
    return f"{str(start)[:4]} {EN_DASH} {'Present' if str(end).lower() == 'present' else str(end)[:4]}"


def rel(p):
    """A path for messages: relative to this checkout or the data home, else absolute."""
    p = Path(p).resolve()
    for base in (ROOT, HOME):
        try:
            return p.relative_to(base).as_posix()
        except ValueError:
            pass
    return p.as_posix()


def slug(s):
    """A piece of a file name: letters and digits in any script, joined by underscores."""
    return re.sub(r"[\W_]+", "_", unicodedata.normalize("NFC", s)).strip("_")


def lint(text, where):
    if EM_DASH in text:
        warn(f"em dash in {where}: {text[:70]!r}")
    low = text.lower()
    for phrase in BANNED:
        if phrase in low:
            warn(f"banned phrase '{phrase}' in {where}")


def walk_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from walk_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_strings(v)


# ---------- resolve ----------

def validate_master(master):
    """Structural checks that resolve() does not catch on its own."""
    for key in ("basics", "positions"):
        if key not in master:
            raise BuildError(f"master is missing '{key}'")
    page_size(master, {})
    seen = {}
    for owner in master["positions"] + master.get("projects", []):
        if "id" not in owner:
            raise BuildError(f"a position or project has no id: {owner.get('company') or owner.get('name')}")
        for b in owner.get("bullets") or []:
            if not b.get("id") or not b.get("text"):
                raise BuildError(f"a bullet in {owner['id']} is missing its id or text")
            if b["id"] in seen:
                raise BuildError(f"bullet id '{b['id']}' is used in both {seen[b['id']]} and {owner['id']}")
            seen[b["id"]] = owner["id"]
        ids = {b["id"] for b in owner.get("bullets") or []}
        for b in owner.get("bullets") or []:
            v = b.get("variant_of")
            if v is not None and (v == b["id"] or v not in ids):
                raise BuildError(f"bullet '{b['id']}' has variant_of '{v}', which is not another bullet in {owner['id']}")
    for p in master["positions"]:
        for key in ("company", "title", "start", "end"):
            if key not in p:
                raise BuildError(f"position {p['id']} is missing '{key}'")


def pos_heading(p):
    h = p["company"]
    if p.get("product"):
        h += f" - {p['product']}"
    if p.get("engine"):
        h += f" ({p['engine']})"
    return h


def bullet_out(b):
    return {"id": b["id"], "text": b["text"], "tags": b.get("tags", []), "priority": b.get("priority", 3)}


def resolve(master, tailor, master_mode):
    """Merge master + tailor into the dict the Typst resume template reads."""
    validate_master(master)
    games_by_id = {g["id"]: g for g in master.get("games", [])}
    if master_mode:
        game_ids = list(games_by_id)
        pos_sel = {p["id"]: None for p in master["positions"]}
        skill_groups = None
        skills_first = []
        overrides = {}
        short_ids = set()
        project_sel = {p["id"]: None for p in master.get("projects", [])}
    else:
        for k in tailor:
            if k not in TAILOR_KEYS:
                warn(f"tailor.yaml key '{k}' is not used by the build")
        # An absent games list means all games; an empty one means none.
        game_ids = list(games_by_id) if tailor.get("games") is None else tailor["games"]
        pos_sel = {k: (v or {}).get("bullets", []) for k, v in (tailor.get("positions") or {}).items()}
        skill_groups = tailor.get("skill_groups")
        skills_first = tailor.get("skills_first") or []
        overrides = tailor.get("overrides") or {}
        short_ids = set(tailor.get("short") or [])
        raw = tailor.get("projects") or []
        project_sel = {k: None for k in raw} if isinstance(raw, list) else {k: (v or {}).get("bullets") for k, v in raw.items()}

    used_overrides, used_short = set(), set()
    all_pos = {p["id"]: p for p in master["positions"]}
    for pid in pos_sel:
        if pid not in all_pos:
            raise BuildError(f"unknown position id '{pid}' in tailor.yaml")

    def pick(bullets, ids, owner):
        by_id = {b["id"]: b for b in bullets}
        chosen = bullets if ids is None else []
        if ids is not None:
            for i in ids:
                if i not in by_id:
                    raise BuildError(f"bullet '{i}' not found in {owner}")
                chosen.append(by_id[i])
        if not master_mode:
            on = {b["id"] for b in chosen}
            for b in chosen:
                if b.get("variant_of") in on:
                    raise BuildError(f"'{b['id']}' is another version of '{b['variant_of']}' in {owner}; "
                                     "select one of them, not both")
        out = []
        for b in chosen:
            o = bullet_out(b)
            if master_mode:
                o["meta"] = True
            short = b["id"] in short_ids and b.get("short")
            if short:
                used_short.add(b["id"])
            if b["id"] in overrides:  # an override beats the short text
                o["text"] = overrides[b["id"]]
                used_overrides.add(b["id"])
            elif short:
                o["text"] = b["short"]
            out.append(o)
        return out

    positions = []
    for p in master["positions"]:  # master order = reverse chronological
        if p["id"] not in pos_sel:
            continue
        positions.append({
            "id": p["id"], "heading": pos_heading(p), "title": p["title"], "team": p.get("team", ""),
            "company": p["company"], "engine": p.get("engine", ""),
            "game": games_by_id.get(p.get("game"), {}).get("name", p.get("product", "")),
            "location": p.get("location", ""), "dates": date_range(p["start"], p["end"]),
            "dates_short": short_range(p["start"], p["end"]),
            "start": str(p["start"]), "end": str(p["end"]),
            "bullets": pick(p.get("bullets") or [], pos_sel[p["id"]], f"position {p['id']}"),
        })

    # Consecutive positions at one company become a single group; each role keeps its own dates.
    groups = []
    for pos in positions:
        if groups and groups[-1]["company"] == pos["company"]:
            groups[-1]["roles"].append(pos)
        else:
            groups.append({"company": pos["company"], "location": pos["location"], "roles": [pos]})

    engine_by_game = {}
    for p in master["positions"]:
        if p.get("game") and p.get("engine"):
            engine_by_game.setdefault(p["game"], (p["engine"], p["company"]))

    games = []
    for gid in game_ids:
        if gid not in games_by_id:
            raise BuildError(f"unknown game id '{gid}' in tailor.yaml")
        g = games_by_id[gid]
        engine, company = engine_by_game.get(gid, ("", ""))
        games.append({
            "name": g["name"], "dates": date_range(g["start"], g["end"]),
            "dates_short": short_range(g["start"], g["end"]), "engine": engine, "company": company,
        })

    skills = []
    for g in master.get("skills", []):
        if skill_groups is not None and g["group"] not in skill_groups:
            continue
        items = list(g["items"])
        front = [i for i in skills_first if i in items]
        skills.append({"group": g["group"], "items": front + [i for i in items if i not in front]})
    if skill_groups:
        skills.sort(key=lambda s: skill_groups.index(s["group"]))
    for s in skills_first:
        if not any(s in g["items"] for g in master.get("skills", [])):
            warn(f"skills_first item '{s}' is not in master skills")

    education = [{
        "school": e["school"], "credential": e.get("credential", ""),
        "location": e.get("location", ""), "dates": date_range(e["start"], e["end"]),
        "years": year_range(e["start"], e["end"]),
    } for e in master.get("education", [])]

    projects = []
    all_projects = {pr["id"]: pr for pr in master.get("projects", [])}
    for pid in project_sel:
        if pid not in all_projects:
            raise BuildError(f"unknown project id '{pid}' in tailor.yaml")
    # Projects print in the tailor's order (the master's in master mode), so the one that
    # fits the listing best can lead. Positions always keep the master's newest-first order.
    for pid, ids in project_sel.items():
        pr = all_projects[pid]
        projects.append({
            "name": pr["name"], "url": pr.get("url"), "summary": pr.get("summary"),
            "bullets": pick(pr.get("bullets") or [], ids, f"project {pr['id']}"),
        })

    for k in overrides:
        if k not in used_overrides:
            warn(f"override '{k}' does not match any selected bullet")
    for k in sorted(short_ids - used_short):
        warn(f"short '{k}' does not match a selected bullet that has short text")

    return {
        "basics": master["basics"], "headline": headline(master, tailor), "games": games,
        "positions": positions, "groups": groups, "skills": skills, "education": education,
        "projects": projects, "meta": master_mode, "paper": page_size(master, tailor),
    }


def page_size(master, tailor):
    """Typst's name for the page: the tailor's paper, else the master's default, else letter."""
    tailored, default = tailor.get("paper"), master["basics"].get("paper")
    for where, name in (("tailor.yaml", tailored), ("master basics", default)):
        if name and str(name) not in PAPERS:
            raise BuildError(f"unknown paper '{name}' in {where}. Use one of: {', '.join(PAPERS)}")
    return PAPERS[str(tailored or default or DEFAULT_PAPER)]


def headline(master, tailor):
    """The line under the name: the application's own, else the master's default, else none."""
    return (tailor.get("headline") or master["basics"].get("headline") or "").strip()


def resume_data(master, tailor):
    data = resolve(master, tailor, False)
    for s in walk_strings(data):
        lint(s, "resume")
    return data


MARKDOWN = [  # the template prints a letter as typed, so these would show up in the PDF
    ("bold", re.compile(r"\*\*[^*\n]+\*\*|__[^_\n]+__")),
    ("italics", re.compile(r"(?<![\w*])\*[^\s*][^*\n]*\*(?![\w*])|(?<![\w_])_[^\s_][^_\n]*_(?![\w_])")),
    ("a link", re.compile(r"\[[^\]\n]+\]\([^)\n]+\)")),
    ("inline code", re.compile(r"`[^`\n]+`")),
    ("a heading", re.compile(r"^ *#{1,6} +\S.*", re.M)),
    ("a list", re.compile(r"^ *(?:[-*+]|\d{1,3}[.)]) +\S.*", re.M)),
    ("a quote", re.compile(r"^ *> *\S.*", re.M)),
]


def lint_letter_markdown(text):
    """Letters are plain paragraphs: warn about Markdown syntax that would print literally."""
    for what, rx in MARKDOWN:
        m = rx.search(text)
        if m:
            warn(f"cover letter has Markdown ({what}) that will print as typed: {m.group(0).strip()[:60]!r}. "
                 "Letters are plain paragraphs.")


def letter_data(master, tailor, text):
    lint_letter_markdown(text)
    cl = tailor.get("cover_letter") or {}
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    data = {
        "basics": master["basics"], "headline": headline(master, tailor), "date": cl.get("date"),
        "greeting": cl.get("greeting") or "Dear Hiring Team,",
        "closing": cl.get("closing") or "Sincerely,", "paragraphs": paragraphs,
        "paper": page_size(master, tailor),
    }
    for s in walk_strings(data):
        lint(s, "cover letter")
    return data


def content_hash(data):
    """A hash of what a PDF prints from this data, so an edit that does not reach the page
    (a bullet's tags or priority, the master's default headline) does not change it."""
    def printed(o):
        if isinstance(o, dict):
            return {k: printed(v) for k, v in o.items() if k not in ("tags", "priority")}
        return [printed(v) for v in o] if isinstance(o, list) else o
    basics = {k: v for k, v in data["basics"].items() if k != "headline"}  # data["headline"] is the one printed
    text = json.dumps(printed({**data, "basics": basics}), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def pdf_hashes(master, tailor, letter_text):
    """What each PDF would contain right now, as a hash. None when it would not build, or
    for the letter when there is no text."""
    def resume():
        tpl = pick_template(tailor)
        data = {**resolve(master, tailor, False), "template": tpl}
        if tpl == "resume-inline":  # names games on its role lines, with no Games section
            del data["games"]
        return data

    def attempt(make):
        try:
            return content_hash(make())
        except (BuildError, AttributeError, KeyError, TypeError, ValueError):
            return None  # a tailor or master the build refuses: the PDF cannot match it

    with collect_warnings():
        return {"resume": attempt(resume),
                "letter": attempt(lambda: letter_data(master, tailor, letter_text)) if letter_text.strip() else None}


# ---------- typst ----------

def templates():
    return sorted(p.stem for p in TEMPLATES.glob("resume*.typ"))


def pick_template(tailor, override=None):
    name = override or tailor.get("template") or DEFAULT_TEMPLATE
    if not (TEMPLATES / f"{name}.typ").exists():
        raise BuildError(f"no template '{name}'. Available: {', '.join(templates())}")
    return name


def typst_args(typst, template, data_path, extra):
    rel = "/" + data_path.relative_to(ROOT).as_posix()
    return [typst, *extra, "--root", str(ROOT), "--input", f"data={rel}", str(TEMPLATES / template)]


def render(typst, template, data, out, work_dir, name):
    """Compile `template` with `data` to `out` (PDF, or SVG with a {p} page pattern).

    Returns the template's <layout> metadata (page count and where the content ends) plus
    what it measured: "bullets" (id -> lines and last-line fill) and "wraps" (lines that
    should fit on one line but do not)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    data_path = work_dir / f"{name}.json"
    data_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    ccmd = typst_args(typst, template, data_path, ["compile"]) + [str(out)]
    qcmd = typst_args(typst, template, data_path, ["query"]) + ["metadata"]
    run = lambda cmd: subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    with ThreadPoolExecutor(2) as ex:
        c, q = ex.submit(run, ccmd), ex.submit(run, qcmd)
        c, q = c.result(), q.result()
    if c.returncode != 0:
        raise BuildError(f"typst failed for {template}:\n{c.stderr}")
    try:
        items = json.loads(q.stdout)
    except ValueError:
        warn(f"could not read layout for {template}: {q.stderr.strip()[:120]}")
        return {}
    layout, bullets, wraps = {}, {}, []
    for it in items:
        label, v = it.get("label"), it.get("value")
        if label == "<layout>":
            layout = dict(v)
        elif label == "<bullet-fit>":
            bullets[v["id"]] = {"lines": int(v["lines"]), "last": round(v["last"], 2)}
        elif label == "<wrap>":
            wraps.append(v)
    return {**layout, "bullets": bullets, "wraps": wraps}


LINE_PT = 10.5  # measured: a new one-line bullet adds ~10.8pt, a wrapped line ~10.3pt
SHORT_LAST = 0.3  # a wrapped bullet whose last line fills less than this share of the width


def fill(layout):
    """Page count, how full the last page is, roughly how many lines are free (or sit on the
    extra page), and the template's per-bullet measurements."""
    if "pages" not in (layout or {}):
        return {"pages": None, "fill": None, "free_pt": None, "lines_free": None, "spill_lines": None,
                "bullets": {}, "wraps": []}
    used, room = layout["end"] - layout["top"], layout["limit"] - layout["top"]
    free = max(0.0, layout["limit"] - layout["end"])
    return {"pages": layout["pages"], "fill": round(min(1.0, used / room), 3),
            "free_pt": round(free, 1), "lines_free": int(free // LINE_PT),
            "spill_lines": math.ceil(used / LINE_PT) if layout["pages"] > 1 else 0,
            "bullets": layout.get("bullets", {}), "wraps": layout.get("wraps", [])}


def describe(f):
    if f["pages"] is None:
        return "page count unknown"
    if f["pages"] > 1:
        return f"{f['pages']} pages, about {f['spill_lines']} lines on page {f['pages']}"
    return f"1 page, last page {round(f['fill'] * 100)}% full"


def fit_warnings(f):
    """Lines the template found wrapping that should fit on one line."""
    return [f"{w['what']} wraps to a second line: {w['text']}" for w in f.get("wraps") or []]


def short_last_lines(f, limit=6):
    """Wrapped bullets whose last line is nearly empty, emptiest first: trimming a few
    words from one of these saves a whole line."""
    tight = [(i, b) for i, b in (f.get("bullets") or {}).items() if b["lines"] > 1 and b["last"] < SHORT_LAST]
    return sorted(tight, key=lambda x: x[1]["last"])[:limit]


# ---------- commands ----------

def workspace(example):
    base = ROOT / "examples" if example else HOME
    return base / "data" / "master.yaml", base / "applications"


def build_master(typst, example):
    master_path, _ = workspace(example)
    master = load_master(master_path)
    data = resolve(master, {}, True)
    for s in walk_strings(data):
        lint(s, "master")
    out_dir = ROOT / "build" / "master"
    out = out_dir / f"{slug(master['basics']['name']) or 'Applicant'}_Master.pdf"
    f = fill(render(typst, f"{DEFAULT_TEMPLATE}.typ", data, out, out_dir, "resume"))
    print(f"OK: {rel(out)} ({f['pages']} page{'s' if f['pages'] != 1 else ''})")


def find_app(app_arg, example):
    _, apps_dir = workspace(example)
    app = Path(app_arg)
    if not app.is_dir():
        app = apps_dir / app_arg
    if not app.is_dir():
        raise BuildError(f"application folder not found: {app_arg}")
    return app.resolve()


def app_folders(example):
    _, apps_dir = workspace(example)
    return sorted(p.resolve() for p in apps_dir.glob("*") if (p / "tailor.yaml").exists())


def submission(app):
    """The application's submitted/submitted.yaml (date, files), or None if it was not submitted."""
    p = app / SUBMITTED / "submitted.yaml"
    return load_yaml(p) if p.exists() else None


def output_names(master, tailor, app):
    studio = slug((tailor.get("target") or {}).get("studio") or "") or slug(app.name) or "Application"
    name = slug(master["basics"]["name"]) or "Applicant"
    return f"{name}_Resume_{studio}.pdf", f"{name}_Cover_Letter_{studio}.pdf"


def fit_path(app, example):
    """Where the last real build of an application recorded its page fill. It sits with the
    data, not the checkout, so the impact check compares against the PDFs you actually have."""
    base = ROOT / "build" / "fit-example" if example else HOME / "build" / "fit"
    return base / f"{app.name}.json"


def brief(f):
    return None if not f else {"pages": f["pages"], "fill": f["fill"], "spill_lines": f.get("spill_lines")}


def last_fit(app, example, kind="resume"):
    p = fit_path(app, example)
    try:
        return brief(json.loads(p.read_text(encoding="utf-8")).get(kind))
    except (OSError, ValueError):
        return None


def record_build(app, example, master, tailor, letter_text, resume_fill, letter_fill):
    """Note what a real build made: its page fill for the impact check, and hashes of its
    content so the app can tell when the PDFs no longer match."""
    p = fit_path(app, example)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"built": time.strftime("%Y-%m-%d %H:%M"), "resume": resume_fill, "letter": letter_fill,
                             "hashes": pdf_hashes(master, tailor, letter_text)}, indent=2), encoding="utf-8")


def built_hashes(app, example):
    """The hashes recorded by the last real build, or None if PDFs were built before hashes were recorded."""
    try:
        return json.loads(fit_path(app, example).read_text(encoding="utf-8")).get("hashes")
    except (OSError, ValueError):
        return None


def versions_path(app, example):
    return fit_path(app, example).with_name(f"{app.name}.versions.json")


def load_versions(app, example):
    try:
        return json.loads(versions_path(app, example).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def remember_version(app, example, tailor, letter_text):
    """Keep this version of the tailor and letter, plus the different one before it, so the app
    can show what changed, even when the new version was written outside it and then built."""
    versions = load_versions(app, example)
    tailor = json.loads(json.dumps(tailor, default=str))
    if versions and versions[-1]["tailor"] == tailor and versions[-1]["letter"] == letter_text:
        return
    versions = [*versions[-1:], {"when": time.strftime("%Y-%m-%d %H:%M"), "tailor": tailor, "letter": letter_text}]
    p = versions_path(app, example)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(versions, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def compare_version(app, example, tailor, letter_text):
    """The kept version to compare these files with: the latest if they differ from it, else the
    one before it. None when no earlier version exists."""
    versions = load_versions(app, example)
    if not versions:
        return None
    latest = versions[-1]
    if latest["tailor"] != json.loads(json.dumps(tailor, default=str)) or latest["letter"] != letter_text:
        return latest
    return versions[-2] if len(versions) > 1 else None


def build_app(typst, app, example, template=None, out_dir=None):
    """Build one application's PDFs into its folder. A --template trial build goes to
    build/<app>/, and `out_dir` (the impact check) takes both PDFs instead, so the
    application folder only ever holds the real pair. Returns what was written."""
    sub = submission(app)
    if sub and not (template or out_dir):
        raise BuildError(f"{app.name} was submitted on {sub.get('date')}, so its PDFs are frozen. "
                         f"Run 'python build.py unsubmit {app.name}' to edit and rebuild it.")
    master_path, _ = workspace(example)
    master = load_master(master_path)
    tailor = load_yaml(app / "tailor.yaml")
    work = out_dir or ROOT / "build" / app.name
    dest = out_dir or app
    resume_name, letter_name = output_names(master, tailor, app)

    data = resume_data(master, tailor)
    tpl = pick_template(tailor, template)
    out = (work / resume_name.replace(".pdf", f"_{tpl}.pdf")) if template else dest / resume_name
    rf = fill(render(typst, f"{tpl}.typ", data, out, work, f"resume-{tpl}" if template else "resume"))
    if rf["pages"] and rf["pages"] > 1:
        warn(f"RESUME IS {rf['pages']} PAGES. Cut about {rf['spill_lines']} lines in tailor.yaml.")
    for w in fit_warnings(rf):
        warn(w)
    result = {"resume": out, "resume_fill": rf, "letter": None, "letter_fill": None}
    if template:
        return result

    letter = app / "cover-letter.md"
    letter_text = letter.read_text(encoding="utf-8") if letter.exists() else ""
    if not letter_text.strip():
        warn("no cover-letter.md, skipping cover letter")
    else:
        ldata = letter_data(master, tailor, letter_text)
        out = dest / letter_name
        lf = fill(render(typst, "cover-letter.typ", ldata, out, work, "cover-letter"))
        if lf["pages"] and lf["pages"] > 1:
            warn(f"cover letter is {lf['pages']} pages")
        for w in fit_warnings(lf):
            warn(w)
        result.update(letter=out, letter_fill=lf)
    if not out_dir:
        record_build(app, example, master, tailor, letter_text, rf, result["letter_fill"])
        remember_version(app, example, tailor, letter_text)
    return result


def print_build(app, example, template=None):
    print(f"Building {app.name}")
    result = build_app(find_typst(), app, example, template)
    rf = result["resume_fill"]
    print(f"  resume: {rel(result['resume'])} ({describe(rf)})")
    tight = short_last_lines(rf)
    if tight and (rf["pages"] or 0) >= 1 and ((rf["pages"] or 0) > 1 or (rf["fill"] or 0) >= 0.9):
        print("  short last lines (trim a few words to save a line): "
              + ", ".join(f"{i} {round(b['last'] * 100)}%" for i, b in tight))
    if result["letter"]:
        print(f"  letter: {rel(result['letter'])} ({describe(result['letter_fill'])})")


def check_apps(typst, example):
    """Rebuild every unsubmitted application into build/check/ (never its own folder) and
    compare each resume with its last real build. One row per application."""
    load_master(workspace(example)[0])  # no master at all is one error, not one row per application
    rows = []
    for app in app_folders(example):
        if submission(app):
            continue
        row = {"name": app.name, "before": last_fit(app, example), "after": None, "error": None}
        with collect_warnings() as w:
            try:
                r = build_app(typst, app, example, out_dir=ROOT / "build" / "check" / app.name)
                row["after"] = brief(r["resume_fill"])
            except BuildError as e:
                row["error"] = str(e)
        row["warnings"] = [x for x in w if not x.startswith("RESUME IS")]
        a, b = row["after"], row["before"]
        row["over"] = bool(a and (a["pages"] or 0) > 1)
        row["changed"] = bool(row["error"] or not b or not a or a["pages"] != b["pages"]
                              or abs((a["fill"] or 0) - (b["fill"] or 0)) >= 0.005)
        rows.append(row)
    return rows


def fit_label(f):
    if not f:
        return "no earlier build"
    if f["pages"] is None:
        return "unknown"
    if f["pages"] > 1:
        return f"{f['pages']} pages (~{f['spill_lines']} lines over)"
    return f"1 page, {round(f['fill'] * 100)}%"


def print_check(rows):
    print(f"Checking {len(rows)} application{'s' if len(rows) != 1 else ''} against their last build "
          "(output in build/check/; submitted ones are skipped)")
    for r in rows:
        after = f"ERROR: {r['error']}" if r["error"] else fit_label(r["after"])
        flag = "  OVER ONE PAGE" if r["over"] else "" if r["changed"] else "  (unchanged)"
        print(f"  {r['name']}: {fit_label(r['before'])} -> {after}{flag}")
        for w in r["warnings"]:
            print(f"      {w}")
    return not any(r["over"] or r["error"] for r in rows)


def print_fit(report):
    """The same report the app shows after Fit to page, for a chat or a terminal."""
    if not report["measured"]:
        print("Fit: could not measure the page, so nothing was changed.")
        return
    verb = "" if report.get("applied") or not (report["cut"] or report["shortened"]) else "would be "
    print(f"Fit: {fit_label(report['before'])} -> {fit_label(report['after'])}")
    for b in report["shortened"]:
        print(f"  {verb}shortened: {b['id']} ({b['where']})")
    for b in report["cut"]:
        print(f"  {verb}cut: {b['id']} ({b['where']}). {b['reason']}")
        print(f"      {b['text']}")
    for r in report["uncovered"]:
        print(f"  no longer covered: {r['text']}{' (required)' if r['must'] else ''}")
    if report["cut"]:
        print("  check the cover letter does not lean on a cut bullet")
    if report["over"]:
        print("  still over one page: every position is down to its last bullet")
    for b in report["suggest"]:
        print(f"  could add: {b['id']} ({b['where']}), page would be {round(b['fill'] * 100)}% full. {b['reason']}")
        print(f"      {b['text']}")
    if not (report["cut"] or report["shortened"] or report["suggest"]):
        print("  nothing to change")


def run_draft(example, name):
    """Run the app's headless Claude draft from the command line, printing its progress."""
    from studio.draft import Drafts
    from studio.workspace import Workspace
    drafts = Drafts(Workspace(example), threading.Lock(), ROOT / "build" / ("studio-example" if example else "studio"))
    drafts.start(name)
    seen = 0
    while True:
        st = drafts.status(name)
        for line in st["log"][seen:]:
            print(f"  {line}")
        seen = len(st["log"])
        if st["state"] != "running":
            break
        time.sleep(1)
    if st["state"] != "done":
        raise BuildError(st.get("error") or "the draft did not finish")
    res = st["result"]
    print(f"Notes: {res['notes']}")
    for g in res["gaps"]:
        print(f"  gap: {g['text'] if isinstance(g, dict) else g}")
    for w in res["warnings"]:
        print(f"WARN: {w}")
    if res.get("fit"):
        print_fit(res["fit"])


def print_export(app, example, fmt=None, out=None):
    """Plain text and DOCX copies of an application, from the data its PDFs use."""
    from studio.export import FORMATS, export_app
    sent = submission(app)
    out = Path(out) if out else ROOT / "build" / app.name / "export"
    written = export_app(app, workspace(example)[0], out, [fmt] if fmt else FORMATS)
    print(f"Exported {app.name}" + (f" as sent on {sent.get('date')}" if sent else ""))
    for p in written:
        print(f"  {rel(p)}")
    f = last_fit(app, example)
    if f and (f["pages"] or 0) > 1:
        warn("the last build of this resume ran over one page; the exports hold the same bullets")
    return written


def print_track(example, args):
    from studio.workspace import Workspace
    ws, app = Workspace(example), find_app(args.target, example)
    if args.stage:
        people = [dict(zip(("name", "role"), (x.strip() for x in w.split(",", 1)))) for w in args.interviewers]
        event = {"stage": args.stage, "date": args.date or time.strftime("%Y-%m-%d"), "note": args.note,
                 "scheduled": args.scheduled, "format": args.format, "length": args.length, "interviewers": people}
        ws.add_event(app.name, event)
        print(f"OK: logged {args.stage} for {app.name} on {event['date']}")
    track = ws.track(app)
    if not track["applied"]:
        print(f"{app.name}: still drafting (mark it submitted, or track it as applied)")
        return
    print(f"{app.name}: {track['column']}" + (f" (from {track['closed_from']})" if track["closed_from"] else ""))
    print(f"  {track['applied']}  applied")
    for e in track["events"]:
        bits = [e["stage"] + (f" round {e['round']}" if e.get("round") else "")]
        if e.get("scheduled"):
            bits.append(f"scheduled {e['scheduled']}")
        if e.get("format"):
            bits.append(e["format"] + (f", {e['length']} min" if e.get("length") else ""))
        if e.get("interviewers"):
            bits.append("with " + ", ".join(p.get("name", "") + (f" ({p['role']})" if p.get("role") else "")
                                            for p in e["interviewers"]))
        print(f"  {e['date']}  {'; '.join(bits)}")
        for k in ("note", "prep", "debrief"):
            if e.get(k):
                print(f"              {k}: {e[k]}")
    if track["next"]:
        print(f"Next: {track['next']}")
    if track["follow_up"]:
        note = track["follow_up"].get("note")
        print(f"Follow up: {track['follow_up']['date']}" + (f" ({note})" if note else ""))
    if track["quiet"]:
        print(f"Quiet for {track['days_quiet']} days. Ghosted? python build.py track {app.name} ghosted")


def main():
    if hasattr(sys.stdout, "reconfigure"):  # a console that cannot show a non-Latin name still runs the command
        sys.stdout.reconfigure(errors="backslashreplace")
    # --example works before or after the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--example", action="store_true", default=argparse.SUPPRESS,
                        help="use examples/ instead of data/ and applications/")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", parents=[common], help="build one application folder, or 'master'")
    b.add_argument("target")
    b.add_argument("--template", help="try another resume template; output goes to build/<app>/")
    sub.add_parser("build-all", parents=[common], help="build every application")
    sub.add_parser("check", parents=[common], help="report how the master's current state changes each application")
    s = sub.add_parser("serve", parents=[common], help="open the editor app in your browser")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    n = sub.add_parser("snapshot", parents=[common], help="zip your data, applications and templates")
    n.add_argument("label", nargs="?", default="")
    u = sub.add_parser("submit", parents=[common], help="freeze an application's PDFs as sent")
    u.add_argument("target")
    u.add_argument("--date", help="the day you sent it, YYYY-MM-DD (default today)")
    x = sub.add_parser("unsubmit", parents=[common], help="make a submitted application editable again")
    x.add_argument("target")
    w = sub.add_parser("new", parents=[common], help="start an application folder")
    w.add_argument("studio", nargs="?", help="required unless --url gives it")
    w.add_argument("role", nargs="?", help="required unless --url gives it")
    w.add_argument("--listing", help="a file with the job listing, or - to read it from stdin")
    w.add_argument("--url", help="a Greenhouse, Lever or Ashby posting: imports the listing, studio, role, "
                                 "location and pay, and saves the link in job.yaml")
    t = sub.add_parser("track", parents=[common], help="log what happened after sending, or show an application's history")
    t.add_argument("target")
    t.add_argument("stage", nargs="?", help="applied, screen, interview, offer, rejected, ghosted, withdrew or note")
    t.add_argument("--date", help="the day it happened, YYYY-MM-DD (default today)")
    t.add_argument("--note")
    t.add_argument("--scheduled", help="when the call or interview takes place: YYYY-MM-DD or 'YYYY-MM-DD HH:MM'")
    t.add_argument("--format", help="interview format: phone, video, onsite or take-home")
    t.add_argument("--length", help="interview length in minutes")
    t.add_argument("--with", dest="interviewers", action="append", default=[], metavar="NAME[, ROLE]",
                   help="an interviewer; repeat for each")
    d = sub.add_parser("draft", parents=[common], help="draft an application with headless Claude Code")
    d.add_argument("target")
    d.add_argument("--no-build", action="store_true", help="do not build the PDFs after drafting")
    r = sub.add_parser("prep", parents=[common], help="write an interview prep sheet and thank-you email with headless Claude")
    r.add_argument("target")
    r.add_argument("--round", type=int, help="the interview round to prepare for (default the latest screen or interview)")
    r.add_argument("--show", action="store_true", help="print the saved sheet instead of writing a new one")
    f = sub.add_parser("fit", parents=[common], help="fit a resume to one page, or suggest bullets when it has room")
    f.add_argument("target")
    f.add_argument("--report", action="store_true", help="only say what it would change; write nothing")
    e = sub.add_parser("export", parents=[common], help="write plain text and DOCX copies of the resume and letter")
    e.add_argument("target")
    e.add_argument("--format", choices=["txt", "docx"], help="one format only (default both)")
    e.add_argument("--out", help="the folder to write to (default build/<app>/export/)")
    args = ap.parse_args()
    example = getattr(args, "example", False)
    if HOME != ROOT and not example:
        print(f"Using data in {HOME}")

    try:
        if args.cmd == "serve":
            from studio.server import serve
            serve(example, args.port, open_browser=not args.no_browser)
            return
        if args.cmd == "snapshot":
            from studio.workspace import Workspace
            snap = Workspace(example).create_snapshot(args.label)
            print(f"OK: {snap['path']} ({snap['files']} files)")
            return
        if args.cmd in ("submit", "unsubmit"):
            from studio.workspace import Workspace
            ws, name = Workspace(example), find_app(args.target, example).name
            if args.cmd == "submit":
                r = ws.submit_app(name, args.date)
                print(f"OK: {name} submitted on {r['date']}. Frozen copies are in {r['path']}")
                if r["stale"]:
                    print("WARN: the PDFs did not match your latest edits; they were frozen as they are.")
            else:
                r = ws.unsubmit_app(name)
                print(f"OK: {name} can be edited again." + (f" The sent PDFs are kept in {r['kept']}" if r["kept"] else ""))
            return
        if args.cmd == "track":
            print_track(example, args)
            return
        if args.cmd == "prep":
            from studio import prep
            from studio.workspace import Workspace
            ws, name = Workspace(example), find_app(args.target, example).name
            if args.show:
                data = prep.load(ws, name)
                print(prep.as_text(data) if data else f"{name} has no prep sheet yet. Run without --show to write one.")
                return
            print("Asking Claude for a prep sheet (this takes a few minutes)...")
            index = None
            if args.round is not None:
                index = next((i for i, e in enumerate(ws.events(ws.app_dir(name)))
                              if e.get("stage") == "interview" and e.get("round") == args.round), None)
                if index is None:
                    raise BuildError(f"{name} has no interview round {args.round}")
            res = prep.write(ws, name, index)
            print(prep.as_text(res["prep"]))
            for w in res["warnings"]:
                print(f"WARNING: {w}")
            print(f"Saved to {rel(ws.app_dir(name) / prep.FILE)}. Nothing was sent.")
            return
        if args.cmd == "new":
            from studio.workspace import Workspace
            listing, studio, role, details = "", args.studio, args.role, None
            if args.url and args.listing:
                raise BuildError("use --url or --listing, not both")
            if args.url:
                from studio.importer import import_listing
                got = import_listing(args.url)
                print(f"Imported {got['role']} at {got['studio']} from {got['board'].title()}")
                listing, studio, role = got["listing"], studio or got["studio"], role or got["role"]
                details = {k: got[k] for k in ("url", "location", "salary") if got[k]}
            elif args.listing == "-":
                listing = sys.stdin.read()
            elif args.listing:
                listing = Path(args.listing).read_text(encoding="utf-8")
            if not studio or not role:
                raise BuildError("give a studio and a role, or --url to import them")
            name = Workspace(example).create_app(studio, role, listing, details=details)
            _, apps_dir = workspace(example)
            print(f"OK: {rel(apps_dir / name)}" + ("" if listing.strip() else " (paste the listing into listing.md)"))
            print(f"Next: python build.py{' --example' if example else ''} draft {name}")
            return
        if args.cmd == "export":
            print_export(find_app(args.target, example), example, args.format, args.out)
            return
        if args.cmd == "draft":
            app = find_app(args.target, example)
            print(f"Drafting {app.name} with Claude Code (usually one to three minutes)")
            run_draft(example, app.name)
            if not args.no_build:
                print_build(app, example)
            return
        typst = find_typst()
        if args.cmd == "build":
            if args.target == "master":
                build_master(typst, example)
            else:
                print_build(find_app(args.target, example), example, args.template)
        elif args.cmd == "fit":
            from studio.fit import fit_app
            from studio.workspace import Workspace
            app = find_app(args.target, example)
            print_fit(fit_app(Workspace(example), typst, app.name, ROOT / "build" / app.name / "fit", apply=not args.report)[1])
        elif args.cmd == "check":
            if not print_check(check_apps(typst, example)):
                sys.exit(1)
        else:
            folders = app_folders(example)
            if not folders:
                raise BuildError(f"No applications with tailor.yaml in {rel(workspace(example)[1])}")
            for f in folders:
                sub = submission(f)
                if sub:
                    print(f"Skipping {f.name} (submitted {sub.get('date')})")
                    continue
                print_build(f, example)
    except BuildError as e:
        sys.exit(f"ERROR: {e}")


if __name__ == "__main__":
    sys.modules.setdefault("build", sys.modules[__name__])  # studio/ imports build: share one BuildError
    main()
