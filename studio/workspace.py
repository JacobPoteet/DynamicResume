"""Files the app reads and writes: master.yaml, application folders, and snapshots.

YAML goes through ruamel's round-trip mode, so comments, quoting and layout in the
hand-edited files survive edits made in the app.
"""
import copy
import hashlib
import io
import json
import re
import shutil
import unicodedata
import zipfile
from datetime import date, datetime

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError

import build
from build import ROOT, BuildError
from studio import ics, job, send, tracking
from studio.changes import compare, compare_master, text_diff

HISTORY_KEEP = 50
APP_NAME = re.compile(r"^[^\W_][\w.-]*$")  # \w: letters and digits in any script, plus _
HISTORY_NAME = re.compile(r"^master_(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})_(?P<time>[0-9]{6})(?:_[0-9]{1,6})?\.yaml$")
SNAP_NAME = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}[A-Za-z0-9_-]*\.zip$")
DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
FROZEN = ("tailor.yaml", "cover-letter.md", "listing.md", "listing.yaml", job.FILE)  # copied next to the sent PDFs
# job.yaml is copied too, but the app keeps showing the live one: it stays editable after sending.


# ---------- round-trip YAML ----------

def rt():
    y = YAML()
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    y.preserve_quotes = True
    return y


def rt_load(text):
    try:
        return rt().load(text)
    except YAMLError as e:
        raise BuildError(f"YAML error: {e}")


def rt_dump(node):
    out = io.StringIO()
    rt().dump(node, out)
    return out.getvalue()


def _scalar(v):
    return not isinstance(v, (dict, list))


def _key(v):
    if isinstance(v, dict):
        for k in ("id", "group", "school", "studio"):
            if v.get(k) is not None:
                return (k, v[k])
    return None


def _tail_slot(node):
    """(map, key) that holds the blank lines after `node`. ruamel stores them on the
    deepest last scalar key, e.g. the `priority` of a position's last bullet."""
    while True:
        if isinstance(node, CommentedSeq) and len(node) and not node.fa.flow_style():
            node = node[-1]
            continue
        if isinstance(node, CommentedMap) and node:
            k = list(node)[-1]
            v = node[k]
            if isinstance(v, (CommentedMap, CommentedSeq)) and len(v) and not (
                    isinstance(v, CommentedSeq) and v.fa.flow_style()):
                node = v
                continue
            return node, k
        return None, None


def _pop_tail(node):
    m, k = _tail_slot(node)
    slot = m.ca.items.get(k) if m is not None else None
    if not slot or slot[2] is None or slot[2].value.strip():
        return None  # nothing there, or a real comment that should stay put
    tok, slot[2] = slot[2], None
    return tok


def _set_tail(node, tok):
    m, k = _tail_slot(node)
    if m is not None and tok is not None:
        slot = m.ca.items.setdefault(k, [None, None, None, None])
        if slot[2] is None:
            slot[2] = copy.copy(tok)


def _fix_tails(olds, items):
    """Keep blank-line spacing right after items were added, removed or reordered: the
    list's trailing blank moves to the new last item, and lists whose items were all
    separated by blank lines stay that way."""
    if not olds or not items:
        return
    tails = [_pop_tail(o) for o in olds]
    end, between = tails[-1], [t for t in tails[:-1] if t is not None]
    separated = len(olds) > 1 and len(between) == len(olds) - 1
    for o, t in zip(olds[:-1], tails[:-1]):
        _set_tail(o, t)  # put the in-between ones back; fixed up below if they moved
    for item in items[:-1]:
        if separated:
            _set_tail(item, between[0])
    if not separated:
        _pop_tail(items[-1])
    _set_tail(items[-1], end)


def merge(old, new):
    """Return `old` (a ruamel node, or None) updated to equal `new` (plain data).

    Maps are updated in place and list items are matched by id (or group/school), so
    comments attached to anything that survives stay where they were."""
    if isinstance(new, dict):
        node = old if isinstance(old, CommentedMap) else CommentedMap()
        # When keys come, go or move, the blank line after the map moves to its new last key.
        moved = [k for k in node if k in new] != [k for k in new if k in node]
        end = _pop_tail(node) if node and (moved or set(node) != set(new)) else None
        for k in [k for k in node if k not in new]:
            del node[k]
        for k, v in new.items():
            node[k] = merge(node[k] if k in node else None, v)
        if list(node) != list(new):  # key order matters, e.g. tailor projects print in order
            for k in new:
                node.move_to_end(k)
        _set_tail(node, end)
        return node
    if isinstance(new, list):
        olds = list(old) if isinstance(old, CommentedSeq) else []
        if all(_scalar(v) for v in new):
            if isinstance(old, CommentedSeq) and olds == new:
                return old
            items = list(new)
        else:
            keyed = {_key(o): o for o in olds if _key(o) is not None}
            items = []
            for i, v in enumerate(new):
                k = _key(v)
                prev = keyed.get(k) if k is not None else (olds[i] if i < len(olds) else None)
                items.append(merge(prev, v))
        if isinstance(old, CommentedSeq) and len(olds) == len(items) and all(a is b for a, b in zip(olds, items)):
            return old
        if not all(_scalar(v) for v in new):
            _fix_tails(olds, items)
        seq = CommentedSeq(items)
        if isinstance(old, CommentedSeq):
            if old.fa.flow_style():
                seq.fa.set_flow_style()
            seq.ca.comment = old.ca.comment
        elif all(_scalar(v) for v in new):
            seq.fa.set_flow_style()
        return seq
    if old is not None and _scalar(old) and old == new and type(new) is not bool:
        return old  # keeps quoting style
    return new


def _lf(data):
    """Bytes from a snapshot as text with the newlines master_text() reads (a Windows checkout may have CRLF)."""
    return data.decode("utf-8").replace("\r\n", "\n")


def plain(node):
    return json.loads(json.dumps(node, default=str))


def folder_name(studio, role):
    """An application's folder name: lowercase letters and digits in any script, joined by
    hyphens. A studio and role with neither (all symbols) get a generated name."""
    text = unicodedata.normalize("NFC", f"{studio} {role}").lower()
    return re.sub(r"[\W_]+", "-", text).strip("-") or f"app-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}"


def _places(master):
    """(owner id, bullet id) for every bullet in a master."""
    owners = (master.get("positions") or []) + (master.get("projects") or [])
    return {(o.get("id"), b.get("id")) for o in owners for b in o.get("bullets") or []}


def _selected(tailor):
    """(owner id, bullet id) for every bullet a tailor names. A project given as a plain list,
    or with no bullet list, shows all of its bullets, so it names none."""
    out = set()
    for group in (tailor.get("positions"), tailor.get("projects")):
        if isinstance(group, dict):
            for owner, v in group.items():
                out.update((owner, i) for i in (v or {}).get("bullets") or [])
    return out


def _things(master):
    """The ids a tailor can name besides bullets, by what they are."""
    return {
        "position": {p.get("id") for p in master.get("positions") or []},
        "project": {p.get("id") for p in master.get("projects") or []},
        "game": {g.get("id") for g in master.get("games") or []},
        "skill group": {g.get("group") for g in master.get("skills") or []},
    }


def _named(tailor):
    """What a tailor names besides bullets. Projects are a list of ids or a map keyed by id,
    and listing either one gives its ids."""
    return {
        "position": set(tailor.get("positions") or []),
        "project": set(tailor.get("projects") or []),
        "game": set(tailor.get("games") or []),
        "skill group": set(tailor.get("skill_groups") or []),
    }


def check_fields(data):
    """Refuse what a form can leave blank or repeat, which validate_master has no need to catch
    in a file written by hand: an empty name, or two entries with one id."""
    required = (("position", "positions", "id", ("company", "title", "start", "end")),
                ("project", "projects", "id", ("name",)),
                ("game", "games", "id", ("name", "start", "end")),
                ("education entry", "education", "school", ("start", "end")),
                ("skill group", "skills", "group", ()))
    for what, key, name, fields in required:
        seen = set()
        for item in data.get(key) or []:
            label = item.get(name)
            if not str(label if label is not None else "").strip():
                raise BuildError(f"a {what} has no {name}")
            if name != "school" and label in seen:
                raise BuildError(f"two {key} use the {name} '{label}'")
            seen.add(label)
            for field in fields:
                if not str(item.get(field) if item.get(field) is not None else "").strip():
                    raise BuildError(f"{what} '{label}' needs {field}")


# ---------- workspace ----------

class Workspace:
    def __init__(self, example=False):
        self.example = example
        self.master_path, self.apps_dir = build.workspace(example)
        self.base = self.master_path.parent.parent
        # The folder that holds your data, Local/ and snapshots: the main checkout when this
        # code runs in a git worktree (see build.find_home). The demo stays with the code.
        self.home = ROOT if example else build.HOME
        self.studios_path = self.master_path.parent / "studios.yaml"
        self.snap_dir = self.home / "snapshots" / ("example" if example else "")
        self.history_dir = self.snap_dir / "master-history"
        self.seen = {}  # path -> what the file held when the page last loaded or saved it

    # ----- master -----

    def master(self):
        return build.load_master(self.master_path)

    def master_text(self):
        if not self.master_path.exists():
            build.load_master(self.master_path)  # raises the first-run message
        return self.master_path.read_text(encoding="utf-8")

    def start_from_demo(self):
        """A first run: copy the fictional demo master to data/master.yaml to edit from."""
        if self.master_path.exists():
            raise BuildError(f"{build.rel(self.master_path)} already exists")
        self.master_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "examples" / "data" / "master.yaml", self.master_path)

    def check_master(self, data):
        build.validate_master(data)
        check_fields(data)
        with build.collect_warnings():
            build.resolve(data, {}, True)
        self.check_removals(data)

    def check_removals(self, data):
        """Refuse a save that takes away what an unsubmitted application names (a bullet deleted,
        renamed or moved to another position; a position, project, game or skill group deleted or
        renamed): that application could not build, or would quietly change. Also refuse removing
        a game a position still points at, which would change the name that position prints."""
        try:
            old = self.master()
        except yaml.YAMLError:
            return  # the file on disk does not parse; saving is how it gets fixed
        now = _places(data)
        gone, ids = _places(old) - now, {i for _, i in now}
        before, after = _things(old), _things(data)
        gone_things = {kind: before[kind] - after[kind] for kind in before}
        used = {}
        for p in data.get("positions") or []:
            if p.get("game") in gone_things["game"]:
                used.setdefault(f"game {p['game']}", []).append(f"position {p.get('id')}")
        for app in self.app_dirs():
            if build.submission(app):
                continue
            t = self._read_yaml(app / "tailor.yaml") or {}
            chosen, overrides = _selected(t), t.get("overrides") or {}
            for owner, i in sorted(gone):
                if (owner, i) in chosen or (i in overrides and i not in ids):
                    used.setdefault(i, []).append(app.name)
            named = _named(t)
            for kind, things in gone_things.items():
                for i in sorted(things & named[kind]):
                    used.setdefault(f"{kind} {i}", []).append(app.name)
        if used:
            names = "; ".join(f"{i} (used by {', '.join(apps)})" for i, apps in sorted(used.items()))
            raise BuildError(f"Not saved: this takes away things still in use: {names}. "
                             "Remove each one where it is used first, or put it back.")

    def save_master(self, data):
        """Write plain master data, merged into the existing file to keep its comments."""
        self.check_master(data)
        doc = rt_load(self.master_text())
        self._write_master(rt_dump(merge(doc, data)))

    def save_master_text(self, text):
        self._check_master_text(text)
        self._write_master(text)

    def _write_master(self, text):
        # Every master write keeps the previous version, so a bad save is one copy away.
        self.history_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        (self.history_dir / f"master_{stamp}.yaml").write_text(self.master_text(), encoding="utf-8")
        for old in sorted(self.history_dir.glob("master_*.yaml"))[:-HISTORY_KEEP]:
            old.unlink()
        self.master_path.write_text(text, encoding="utf-8", newline="\n")

    # ----- master history -----

    def _history_files(self):
        """Kept versions, oldest first. Each one is the master as it was until the save its name dates."""
        if not self.history_dir.is_dir():
            return []
        return sorted(p for p in self.history_dir.glob("master_*.yaml") if HISTORY_NAME.match(p.name))

    def _history_file(self, name):
        if not HISTORY_NAME.match(name or ""):
            raise BuildError(f"no kept master version named {name!r}")
        p = self.history_dir / name
        if not p.is_file():
            raise BuildError(f"no kept master version named {name}")
        return p

    @staticmethod
    def _history_when(name):
        m = HISTORY_NAME.match(name)
        return f"{m['date']} {m['time'][:2]}:{m['time'][2:4]}:{m['time'][4:]}"

    @staticmethod
    def _parse(text):
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
        return data if isinstance(data, dict) else None

    def master_history(self):
        """Kept versions, newest first, each with a count of what the save that replaced it changed."""
        files = self._history_files()
        texts = [p.read_text(encoding="utf-8") for p in files] + [self.master_text()]
        parsed = [self._parse(t) for t in texts]
        out = []
        for i, p in enumerate(files):
            same = texts[i] == texts[i + 1]
            rows = compare_master(parsed[i], parsed[i + 1]) if parsed[i] is not None and parsed[i + 1] is not None else None
            out.append({"name": p.name, "saved": self._history_when(p.name), "size": len(texts[i].encode("utf-8")),
                        "parses": parsed[i] is not None, "same": same,
                        "changes": None if rows is None else len(rows), "is_current": texts[i] == texts[-1]})
        return list(reversed(out))

    def master_version_diff(self, name, against="next"):
        """How a kept version differs from the one after it (what that save changed), or, with
        against="current", what restoring it would change in the master as it is now."""
        p = self._history_file(name)
        files = self._history_files()
        old = p.read_text(encoding="utf-8")
        if against == "current":
            a, b = self.master_text(), old
        else:
            later = files[files.index(p) + 1:]
            a, b = old, later[0].read_text(encoding="utf-8") if later else self.master_text()
        pa, pb = self._parse(a), self._parse(b)
        rows = compare_master(pa, pb) if pa is not None and pb is not None else None
        return {"name": name, "saved": self._history_when(name), "against": "current" if against == "current" else "next",
                "rows": rows, "text": text_diff(a, b), "same": a == b}

    def restore_master_version(self, name):
        """Put a kept version back as the master. It goes through the same checks as any save, so
        it cannot take away what an unsubmitted application uses, and the master it replaces is kept."""
        text = self._history_file(name).read_text(encoding="utf-8")
        if text == self.master_text():
            raise BuildError("that version is the same as the master now")
        self.save_master_text(text)
        return {"restored": name, "saved": self._history_when(name)}

    def bullet_usage(self):
        """Bullet id -> application names that select or override it."""
        usage = {}
        for app in self.app_dirs():
            if build.submission(app):
                continue  # its submitted/ folder keeps its own master, so the live one is free to change
            t = self._read_yaml(app / "tailor.yaml") or {}
            for i in set(t.get("overrides") or {}) | {i for _, i in _selected(t)}:
                usage.setdefault(i, []).append(app.name)
        return usage

    def thing_usage(self):
        """What each kind of non-bullet id is used by: {"position": {id: [application names]}, ...}."""
        usage = {kind: {} for kind in ("position", "project", "game", "skill group")}
        for app in self.app_dirs():
            if build.submission(app):
                continue
            named = _named(self._read_yaml(app / "tailor.yaml") or {})
            for kind, ids in named.items():
                for i in ids:
                    usage[kind].setdefault(i, []).append(app.name)
        return usage

    # ----- applications -----

    def app_dirs(self):
        if not self.apps_dir.is_dir():
            return []
        return sorted(p for p in self.apps_dir.iterdir()
                      if p.is_dir() and ((p / "tailor.yaml").exists() or (p / "listing.md").exists()))

    def app_dir(self, name):
        if not APP_NAME.match(name or ""):
            raise BuildError(f"bad application name: {name!r}")
        p = self.apps_dir / name
        if not p.is_dir():
            raise BuildError(f"no application named {name}")
        return p

    @staticmethod
    def _read_yaml(path):
        return build.load_yaml(path) if path.exists() else None

    @staticmethod
    def _read_text(path):
        return path.read_text(encoding="utf-8") if path.exists() else None

    def pdf_status(self, app, tailor, master=None):
        """Each PDF's file name, whether it exists, and whether it is out of date: whether what
        it would contain now differs from what it held when built. PDFs built before those
        hashes were recorded compare file times instead."""
        master = master or self.master()
        resume, letter = build.output_names(master, tailor, app)
        built = build.built_hashes(app, self.example)
        if built:
            now = build.pdf_hashes(master, tailor, self._read_text(app / "cover-letter.md") or "")
        else:
            inputs = [self.master_path, app / "tailor.yaml", app / "cover-letter.md"]
            newest = max((p.stat().st_mtime for p in inputs if p.exists()), default=0)
        out = {}
        for key, fname in (("resume", resume), ("letter", letter)):
            p = app / fname
            stale = p.exists() and (built.get(key) != now[key] if built else p.stat().st_mtime < newest)
            out[key] = {"file": fname, "exists": p.exists(), "stale": stale}
        return out

    def list_apps(self):
        master = self.master()
        apps = []
        for app in self.app_dirs():
            t = self._read_yaml(app / "tailor.yaml") or {}
            target = t.get("target") or {}
            mtimes = [p.stat().st_mtime for p in app.iterdir() if p.is_file() and p.suffix != ".pdf"]
            apps.append({
                "name": app.name, "studio": target.get("studio", ""), "role": target.get("role", ""),
                "template": t.get("template") or build.DEFAULT_TEMPLATE,
                "updated": max(mtimes, default=0), "pdfs": self.pdf_status(app, t, master),
                "drafted": (app / "listing.yaml").exists(), "submitted": build.submission(app),
                "track": self.track(app), "job": self.job(app),
            })
        apps.sort(key=lambda a: -a["updated"])
        return apps

    def create_app(self, studio, role, listing, start_from=None, copy_letter=False, details=None):
        """Make an application folder and return its name. A studio and role already used get
        -2, -3 and so on after the usual name."""
        return self.create_app_from(studio, role, listing, start_from, copy_letter, details)["name"]

    def create_app_from(self, studio, role, listing, start_from=None, copy_letter=False, details=None):
        """create_app, plus `dropped`: the ids a copy left out because the master no longer has
        them. `start_from` is another application whose selection is copied (see `copy_tailor`)."""
        studio, role = (studio or "").strip(), (role or "").strip()
        if not studio or not role:
            raise BuildError("studio and role are both required")
        details = job.clean_job(details)  # before the folder, so a bad link leaves nothing behind
        dropped, letter = [], None
        if start_from:
            starter, dropped, letter = self.copy_tailor(start_from, studio, role, copy_letter)
        else:
            starter = self.starter_tailor(studio, role)  # before the folder: with no master, nothing is left behind
        base = folder_name(studio, role)
        name, n = base, 1
        while True:
            try:
                (self.apps_dir / name).mkdir(parents=True)
                break
            except FileExistsError:
                n += 1
                name = f"{base}-{n}"
        app = self.apps_dir / name
        (app / "listing.md").write_text(f"# {studio}: {role}\n\n{(listing or '').strip()}\n", encoding="utf-8")
        if letter is not None:
            (app / "cover-letter.md").write_text(letter, encoding="utf-8", newline="\n")
        self.save_tailor(name, starter)
        if details:
            self.save_job(name, details)
        return {"name": name, "dropped": dropped}

    COPIED = ("template", "paper", "headline", "games", "positions", "skills_first", "skill_groups", "projects",
              "overrides", "short")

    def copy_tailor(self, source, studio, role, copy_letter=False):
        """(tailor, dropped, letter) for a new application started from `source`. Only the
        selection and wording are copied: never submitted/, tracking, listing.yaml, job details
        or PDFs. A submitted source is read from its frozen submitted/ files. Anything the
        current master no longer has is left out and named in `dropped`, so the copy builds."""
        app = self.app_dir(source)
        sent = build.submission(app)

        def frozen(filename):
            p = app / build.SUBMITTED / filename
            return p if sent and p.exists() else app / filename

        old = self._read_yaml(frozen("tailor.yaml")) or {}
        master = self.master()
        places = _places(master)
        variant = {(o["id"], b["id"]): b.get("variant_of") for o in (master.get("positions") or []) + (master.get("projects") or [])
                   for b in o.get("bullets") or []}
        owners = {"positions": {p["id"] for p in master.get("positions") or []},
                  "projects": {p["id"] for p in master.get("projects") or []}}
        dropped = []

        def keep_bullets(owner, ids):
            out = []
            for i in ids or []:
                if (owner, i) not in places or variant[(owner, i)] in (ids or []):
                    dropped.append(i)  # gone from the master, or now a version of another bullet also picked
                else:
                    out.append(i)
            return out

        def keep_owners(kind, value):
            if isinstance(value, list):  # projects as a plain list show all of their bullets
                value = {k: None for k in value}
            out = {}
            for k, v in (value or {}).items():
                if k not in owners[kind]:
                    dropped.append(k)
                elif (v or {}).get("bullets") is None:
                    out[k] = v
                else:
                    out[k] = {"bullets": keep_bullets(k, v["bullets"])}
            return out

        new = {"target": {"studio": studio, "role": role}}
        for key in self.COPIED:
            v = old.get(key)
            if v is None:
                continue
            if key in owners:
                v = keep_owners(key, v)
            elif key == "games":
                known = {g["id"] for g in master.get("games") or []}
                dropped.extend(g for g in v if g not in known)
                v = [g for g in v if g in known]
            elif key in ("overrides", "short"):
                shown = {i for _, i in _selected(new)} | {i for o, i in places if isinstance(new.get("projects"), dict)
                                                          and o in new["projects"] and new["projects"][o] is None}
                gone = [i for i in v if i not in shown]
                dropped.extend(gone)
                v = {i: t for i, t in v.items() if i in shown} if isinstance(v, dict) else [i for i in v if i in shown]
            new[key] = v
        letter = self._read_text(frozen("cover-letter.md")) if copy_letter else None
        return new, list(dict.fromkeys(dropped)), letter

    def starter_tailor(self, studio, role):
        """Every position with its priority 1 bullets: a starting point to edit from.
        A variant is left out when the bullet it is a version of is also picked, so the
        starter always builds."""
        master = self.master()
        positions = {}
        for p in master["positions"]:
            top = [b for b in p.get("bullets") or [] if b.get("priority", 3) == 1]
            picked = {b["id"] for b in top}
            ids = [b["id"] for b in top if b.get("variant_of") not in picked]
            positions[p["id"]] = {"bullets": ids}
        return {"target": {"studio": studio, "role": role}, "template": build.DEFAULT_TEMPLATE,
                "positions": positions}

    def load_app(self, name):
        """An application's files for the editor. A submitted one opens as it was sent: each
        file comes from submitted/, or the live folder if an older submitted/ lacks it. `master`
        is that frozen master, or None when the editor should use the live one."""
        app = self.app_dir(name)
        sent = build.submission(app)

        def source(filename):
            frozen = app / build.SUBMITTED / filename
            return frozen if sent and frozen.exists() else app / filename

        tailor = self._read_yaml(source("tailor.yaml")) or {}
        master = self._read_yaml(source("master.yaml"))
        return {
            "name": name, "tailor": tailor, "master": master,
            "listing": self._read_text(source("listing.md")) or "",
            "listing_spec": self._read_yaml(source("listing.yaml")),
            "letter": self._read_text(source("cover-letter.md")),
            "pdfs": self.pdf_status(app, tailor, master), "submitted": sent,
            "studio_notes": self.studio_notes((tailor.get("target") or {}).get("studio")),
            "track": self.track(app), "job": self.job(app),  # the live job.yaml, even once submitted
            "changes": None if sent else self.changes(name),
        }

    def changes(self, name):
        """What differs from the last kept version of this application, or None. A broken master
        or tailor reports nothing here: the preview is where that error shows."""
        app = self.app_dir(name)
        tailor = self._read_yaml(app / "tailor.yaml") or {}
        letter = self._read_text(app / "cover-letter.md") or ""
        version = build.compare_version(app, self.example, tailor, letter)
        if not version:
            return None
        try:
            diff = compare(self.master(), version["tailor"], tailor, version["letter"], letter)
        except (BuildError, AttributeError, TypeError, KeyError):
            return None
        return {"since": version["when"], **diff} if diff else None

    def send_text(self, name):
        """What the Send dialog shows for a draft: its plain text for forms, PDF state and fill,
        and the job details. A submitted application only reports that it was sent."""
        app = self.app_dir(name)
        sent = build.submission(app)
        if sent:
            return {"name": name, "submitted": sent}
        master = self.master()
        tailor = self._read_yaml(app / "tailor.yaml") or {}
        target = tailor.get("target") or {}
        return {**send.plain_text(master, tailor, self._read_text(app / "cover-letter.md") or ""),
                "name": name, "submitted": None, "studio": target.get("studio", ""), "role": target.get("role", ""),
                "pdfs": self.pdf_status(app, tailor, master), "job": self.job(app),
                "fit": {k: build.last_fit(app, self.example, k) for k in ("resume", "letter")}}

    def require_editable(self, name):
        sub = build.submission(self.app_dir(name))
        if sub:
            raise BuildError(f"this application was submitted on {sub.get('date')}. Unsubmit it to make changes.")

    def submit_app(self, name, date=None):
        """Freeze what was sent: copy the PDFs as they are now (no rebuild), plus the tailor,
        letter, listing and master that made them, into the application's submitted/ folder."""
        app = self.app_dir(name)
        if build.submission(app):
            raise BuildError(f"{name} is already marked as submitted")
        date = (date or datetime.now().strftime("%Y-%m-%d")).strip()
        if not DATE.match(date):
            raise BuildError(f"the date should look like 2026-10-22, not {date!r}")
        tailor = self._read_yaml(app / "tailor.yaml") or {}
        pdfs = self.pdf_status(app, tailor)
        if not pdfs["resume"]["exists"]:
            raise BuildError("there is no resume PDF yet. Build the PDFs you are sending first.")
        dest = app / build.SUBMITTED
        dest.mkdir()
        files = {}
        for key in ("resume", "letter"):
            if pdfs[key]["exists"]:
                shutil.copy2(app / pdfs[key]["file"], dest / pdfs[key]["file"])
                files[key] = pdfs[key]["file"]
        for f in FROZEN:
            if (app / f).exists():
                shutil.copy2(app / f, dest / f)
        shutil.copy2(self.master_path, dest / "master.yaml")
        stale = any(v["stale"] for v in pdfs.values())
        info = {"date": date, **files, "stale": stale}
        (dest / "submitted.yaml").write_text(yaml.safe_dump(info, sort_keys=False), encoding="utf-8", newline="\n")
        return {**info, "path": build.rel(dest)}

    def unsubmit_app(self, name):
        """Make a submitted application editable again. The frozen copy is removed only when
        the folder still holds identical PDFs; otherwise it is kept as submitted-<date>/."""
        app = self.app_dir(name)
        sub = build.submission(app)
        if not sub:
            raise BuildError(f"{name} is not marked as submitted")
        src = app / build.SUBMITTED
        pdfs = [sub.get(k) for k in ("resume", "letter") if sub.get(k)]
        same = all((app / f).exists() and (app / f).read_bytes() == (src / f).read_bytes() for f in pdfs)
        if same:
            shutil.rmtree(src)
            return {"kept": None}
        dest, n = app / f"{build.SUBMITTED}-{sub.get('date')}", 2
        while dest.exists():
            dest, n = app / f"{build.SUBMITTED}-{sub.get('date')}-{n}", n + 1
        src.rename(dest)
        return {"kept": build.rel(dest)}

    # ----- tracking (what happened after it was sent) -----

    def _events_doc(self, app):
        path = app / tracking.FILE
        doc = rt_load(path.read_text(encoding="utf-8")) if path.exists() else None
        if not isinstance(doc, CommentedMap):
            doc = CommentedMap()
        if not isinstance(doc.get("events"), CommentedSeq):
            doc["events"] = CommentedSeq()
        return path, doc

    @staticmethod
    def _yaml_event(e):
        """Store the date as a YAML date, so the file reads `date: 2026-11-03` without quotes."""
        return {**e, "date": tracking.day(e["date"])}

    def events(self, app):
        data = self._read_yaml(app / tracking.FILE) or {}
        return plain(data.get("events") or []) if isinstance(data, dict) else []

    def track(self, app, today=None):
        data = self._read_yaml(app / tracking.FILE)
        data = plain(data) if isinstance(data, dict) else {}
        details = self.job(app)
        return tracking.summarize(data.get("events") or [], build.submission(app), today, saved=details.get("saved", False),
                                  follow_up=data.get("follow_up"), deadline=details.get("deadline"))

    def set_follow_up(self, name, value):
        """Set the application's reminder in tracking.yaml, or clear it with a blank date. It is
        not an event: clearing it leaves no trace in the history."""
        app = self.app_dir(name)
        if not build.submission(app):
            raise BuildError(f"{name} has not been sent yet. A follow-up starts once it is.")
        new = tracking.clean_follow_up(value)
        path, doc = self._events_doc(app)
        doc.pop("follow_up", None)
        if new:
            doc.insert(0, "follow_up", CommentedMap({**new, "date": tracking.day(new["date"])}))
        path.write_text(rt_dump(doc), encoding="utf-8", newline="\n")
        return {"follow_up": new, "track": self.track(app)}

    # ----- calendar files (downloaded by the person; the app never sends them anywhere) -----

    def _calendar_row(self, app, e):
        t = self._read_yaml(app / "tailor.yaml") or {}
        target = t.get("target") or {}
        return {**e, "app": app.name, "studio": target.get("studio") or app.name, "role": target.get("role", ""),
                "url": self.job(app).get("url")}

    def event_calendar(self, name, index):
        """One scheduled event as calendar text, and a name for the file."""
        app = self.app_dir(name)
        e = next((x for x in self.track(app)["events"] if x["i"] == index), None)
        if not e:
            raise BuildError(f"{name} has no event {index}")
        if not e.get("scheduled"):
            raise BuildError("that event has no scheduled date")
        return ics.calendar([self._calendar_row(app, e)]), f"{name}-{e['stage']}{e.get('round') or ''}.ics"

    def upcoming_calendar(self, today=None):
        """Every scheduled event still ahead on an open application, as calendar text."""
        today = today or date.today()
        rows = []
        for app in self.app_dirs():
            t = self.track(app, today)
            if t["applied"] and t["column"] not in tracking.CLOSED:
                rows += [self._calendar_row(app, e) for e in t["events"]
                         if e.get("scheduled") and tracking.when(e["scheduled"]).date() >= today]
        return ics.calendar(rows)

    # ----- job details (link, location, salary, ...; open after submitting, like tracking) -----

    def job(self, app):
        data = self._read_yaml(app / job.FILE)
        return plain(data) if isinstance(data, dict) else {}

    def save_job(self, name, details):
        """Write job.yaml from the app's form. Empty fields are dropped, and the file is removed
        when nothing is left. A submitted application can still change it."""
        app = self.app_dir(name)
        new = job.clean_job(details)
        path = app / job.FILE
        if not new:
            path.unlink(missing_ok=True)
            return {}
        doc = rt_load(path.read_text(encoding="utf-8")) if path.exists() else None
        path.write_text(rt_dump(merge(doc, new)), encoding="utf-8", newline="\n")
        return self.job(app)

    def add_event(self, name, event):
        """Log a stage change or note. Tracking stays open after an application is submitted.
        Moving a draft to Applied marks it submitted on the event's date (freezing its PDFs);
        a note given with it is kept as a note event on that day."""
        app = self.app_dir(name)
        if (event or {}).get("stage") == "applied" and not build.submission(app):
            sub = self.submit_app(name, (event or {}).get("date"))
            note = None
            if str(event.get("note") or "").strip():
                note = self.add_event(name, {"date": sub["date"], "stage": "note", "note": event["note"]})["index"]
            return {"submitted": sub, "index": note, "track": self.track(app)}
        if not build.submission(app):
            raise BuildError(f"{name} has not been sent yet. Move it to Applied first, which marks it submitted.")
        path, doc = self._events_doc(app)
        if (event or {}).get("stage") == "applied" and self.track(app)["column"] == "applied":
            raise BuildError(f"{name} is already in Applied. An applied entry only moves it back there "
                             "from a later or closed stage.")
        e = tracking.clean_event(event, tracking.next_round(plain(doc["events"])))
        doc["events"].append(CommentedMap(self._yaml_event(e)))
        path.write_text(rt_dump(doc), encoding="utf-8", newline="\n")
        return {"index": len(doc["events"]) - 1, "track": self.track(app)}

    def update_event(self, name, index, event):
        app = self.app_dir(name)
        path, doc = self._events_doc(app)
        if not 0 <= index < len(doc["events"]):
            raise BuildError(f"{name} has no event {index}")
        old = plain(doc["events"][index])
        e = tracking.clean_event(event, old.get("round") if isinstance(old, dict) else None)
        doc["events"][index] = merge(doc["events"][index], self._yaml_event(e))
        path.write_text(rt_dump(doc), encoding="utf-8", newline="\n")
        return {"index": index, "track": self.track(app)}

    def delete_event(self, name, index):
        app = self.app_dir(name)
        path, doc = self._events_doc(app)
        if not 0 <= index < len(doc["events"]):
            raise BuildError(f"{name} has no event {index}")
        del doc["events"][index]
        path.write_text(rt_dump(doc), encoding="utf-8", newline="\n")
        return {"track": self.track(app)}

    def stats(self, today=None):
        apps = []
        for app in self.app_dirs():
            t = self._read_yaml(app / "tailor.yaml") or {}
            target = t.get("target") or {}
            apps.append({**self.track(app, today), "name": app.name,
                         "studio": target.get("studio", ""), "role": target.get("role", "")})
        return tracking.stats(apps, today)

    def delete_app(self, name):
        """Remove an application folder, PDFs included. Takes a snapshot first, which keeps
        everything but the PDFs a rebuild can make again (sent PDFs are kept)."""
        app = self.app_dir(name)
        backup = self.create_snapshot(f"before-delete-{name}")
        build.versions_path(app, self.example).unlink(missing_ok=True)
        shutil.rmtree(app)
        return {"deleted": name, "backup": backup["name"]}

    def save_tailor(self, name, tailor):
        path = self.apps_dir / name / "tailor.yaml"
        doc = rt_load(path.read_text(encoding="utf-8")) if path.exists() else None
        before, after = self._studio(doc), self._studio(tailor)
        path.write_text(rt_dump(merge(doc, tailor)), encoding="utf-8", newline="\n")
        if doc is not None and before != after:
            self._follow_studio_rename(path.parent, before, after)

    @staticmethod
    def _studio(tailor):
        target = tailor.get("target") if isinstance(tailor, dict) else None
        return str((target or {}).get("studio") or "").strip()

    def _follow_studio_rename(self, app, before, after):
        """PDF names and studio notes both hang off the studio name, so bring them along. A
        submitted application is left alone: what was sent stays as it was."""
        if build.submission(app):
            return
        try:
            master = self.master()
            old, new = ({"target": {"studio": s}} for s in (before, after))
            for src, dest in zip(build.output_names(master, old, app), build.output_names(master, new, app)):
                self._rename_pdf(app / src, app / dest)
            self._carry_studio_notes(app, before, after)
        except BuildError as e:
            build.warn(f"Renamed the studio, but could not update its PDFs or notes: {e}")

    @staticmethod
    def _rename_pdf(src, dest):
        if src.name == dest.name or not src.exists():
            return
        if dest.exists() and not src.samefile(dest):  # samefile: a change of case on Windows
            build.warn(f"Kept {src.name}: {dest.name} already exists. Build PDFs to replace it.")
            return
        try:
            src.rename(dest)
        except OSError as e:
            build.warn(f"Could not rename {src.name} to {dest.name} ({e.strerror}). Close it if it is open, then Build PDFs.")

    def _carry_studio_notes(self, app, before, after):
        """Move the notes to the new name if it has none. They stay under the old name too
        while another application still uses it."""
        notes = self.studio_notes(before)
        if not before or not after or before.lower() == after.lower() or not notes or self.studio_notes(after):
            return
        self.save_studio_notes(after, notes)
        others = (self._read_yaml(a / "tailor.yaml") for a in self.app_dirs() if a != app)
        if not any(self._studio(t).lower() == before.lower() for t in others):
            self.save_studio_notes(before, "")

    def save_listing_spec(self, name, spec):
        path = self.app_dir(name) / "listing.yaml"
        doc = rt_load(path.read_text(encoding="utf-8")) if path.exists() else None
        path.write_text(rt_dump(merge(doc, spec)), encoding="utf-8", newline="\n")

    def save_text(self, name, filename, text):
        if filename not in ("listing.md", "cover-letter.md"):
            raise BuildError(f"cannot write {filename}")
        (self.app_dir(name) / filename).write_text(text, encoding="utf-8", newline="\n")

    # ----- gaps and studio notes -----

    def gap_summary(self):
        """Gaps from every application's listing.yaml, grouped by topic and ranked by how many
        applications raised them. A gap with no topic is a group of its own."""
        groups = {}
        for app in self.app_dirs():
            spec = self._read_yaml(app / "listing.yaml") or {}
            studio = spec.get("studio") or app.name
            for g in spec.get("gaps") or []:
                text, topic = (str(g.get("text") or ""), g.get("topic")) if isinstance(g, dict) else (str(g), None)
                key = str(topic or text).strip().lower()
                if not key:
                    continue
                grp = groups.setdefault(key, {"topic": str(topic or ""), "apps": [], "items": []})
                if app.name not in grp["apps"]:
                    grp["apps"].append(app.name)
                grp["items"].append({"app": app.name, "studio": studio, "text": text, "drafted": str(spec.get("drafted") or "")})
        return sorted(groups.values(), key=lambda g: (-len(g["apps"]), g["topic"] or g["items"][0]["text"]))

    def gap_topics(self):
        return sorted({g["topic"] for g in self.gap_summary() if g["topic"]})

    def studio_notes(self, studio):
        """Your notes about a studio (games of theirs you have played, people you know there)
        from data/studios.yaml, matched on the studio name."""
        key = str(studio or "").strip().lower()
        for entry in self._read_yaml(self.studios_path) or []:
            if key and isinstance(entry, dict) and str(entry.get("studio", "")).strip().lower() == key:
                return str(entry.get("notes") or "")
        return ""

    def save_studio_notes(self, studio, notes):
        studio, notes = str(studio or "").strip(), str(notes or "").strip()
        if not studio:
            raise BuildError("give the application a studio name first")
        doc = rt_load(self.studios_path.read_text(encoding="utf-8")) if self.studios_path.exists() else None
        entries = [e for e in (plain(doc) if doc is not None else []) if isinstance(e, dict)]
        match = [e for e in entries if str(e.get("studio", "")).strip().lower() == studio.lower()]
        if match and notes:
            match[0]["notes"] = notes
        elif match:
            entries.remove(match[0])
        elif notes:
            entries.append({"studio": studio, "notes": notes})
        self.studios_path.write_text(rt_dump(merge(doc, entries)), encoding="utf-8", newline="\n")
        self.seen[self.studios_path] = self.studios_path.read_bytes()

    # ----- outside edits -----

    def _watched(self, app, filename):
        return self.studios_path if filename == "studios.yaml" else app / filename

    def mark_seen(self, name, files=(*FROZEN, "studios.yaml")):
        """Remember what these files hold now: the page just loaded them or wrote them."""
        app = self.app_dir(name)
        for f in files:
            p = self._watched(app, f)
            self.seen[p] = p.read_bytes() if p.exists() else None

    def outside_edits(self, name, files, keep=None):
        """Which of these files changed on disk since the page last loaded or saved them (a text
        editor, Claude Code, a draft). Saving over one would lose that change, so the server asks
        first. `keep` names files the person chose to replace anyway. A file not seen since the
        server started passes, since there is nothing to compare it with."""
        app = self.app_dir(name)
        out = []
        for f in files:
            p = self._watched(app, f)
            if f not in (keep or ()) and p in self.seen and self.seen[p] != (p.read_bytes() if p.exists() else None):
                out.append(f)
        return out

    # ----- snapshots -----

    def _member(self, p):
        """A file's name inside a snapshot. Templates belong to the code, so they are stored as
        templates/... and restored there; everything else is relative to the data home."""
        try:
            return "templates/" + p.relative_to(build.TEMPLATES).as_posix()
        except ValueError:
            return p.relative_to(self.home).as_posix()

    def _snapshot_files(self):
        roots = [self.master_path.parent, self.apps_dir, build.TEMPLATES]
        if not self.example:
            roots.append(self.home / "Local")
        for r in roots:
            if r.is_dir():
                for p in sorted(r.rglob("*")):
                    # Built PDFs can be made again; the ones frozen when an application was sent cannot.
                    sent = p.parent.name.startswith(build.SUBMITTED)
                    if p.is_file() and (p.suffix.lower() != ".pdf" or sent):
                        yield p
        if not self.example and (self.home / "CLAUDE.local.md").exists():
            yield self.home / "CLAUDE.local.md"

    def create_snapshot(self, label=""):
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        tag = re.sub(r"[^A-Za-z0-9-]+", "-", label.strip()).strip("-")
        name = datetime.now().strftime("%Y-%m-%d_%H%M%S") + (f"_{tag}" if tag else "") + ".zip"
        path = self.snap_dir / name
        n = 0
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in self._snapshot_files():
                z.write(f, self._member(f))
                n += 1
        return {"name": name, "path": build.rel(path), "files": n, "size": path.stat().st_size}

    def list_snapshots(self):
        if not self.snap_dir.is_dir():
            return []
        out = []
        for p in sorted(self.snap_dir.glob("*.zip"), reverse=True):
            with zipfile.ZipFile(p) as z:
                n = len(z.namelist())
            out.append({"name": p.name, "files": n, "size": p.stat().st_size, "created": p.stat().st_mtime})
        return out

    def _snapshot_dest(self, member):
        """Where a snapshot entry restores to, refusing anything outside the data home or templates."""
        base = ROOT if member.startswith("templates/") else self.home
        dest = (base / member).resolve()
        if base.resolve() not in dest.parents:
            raise BuildError(f"snapshot entry outside the repo: {member}")
        return dest

    def _snapshot_zip(self, name):
        if not SNAP_NAME.match(name or "") or not (self.snap_dir / name).exists():
            raise BuildError(f"no snapshot named {name}")
        return zipfile.ZipFile(self.snap_dir / name)

    def _snapshot_app(self, member):
        """The application folder a snapshot entry belongs to, or None."""
        prefix = self._member(self.apps_dir) + "/"
        if not member.startswith(prefix):
            return None
        rest = member[len(prefix):]
        return rest.split("/", 1)[0] if "/" in rest else None

    def _kept_tracking(self, dest):
        """An application's tracking.yaml is never rolled back: it records what really happened."""
        return dest.name == tracking.FILE and dest.parent.parent == self.apps_dir.resolve() and dest.exists()

    @staticmethod
    def _file_change(dest, data):
        if not dest.exists():
            return "added"
        return "same" if dest.read_bytes() == data else "changed"

    def snapshot_preview(self, name):
        """What restoring a snapshot would change, by part: the master (a diff, and whether the
        save checks would refuse it), each application (its files, what its resume and letter
        would change, and why it cannot be restored on its own), and everything else."""
        with self._snapshot_zip(name) as z:
            entries = {m: z.read(m) for m in z.namelist()}
        targets = {m: self._snapshot_dest(m) for m in entries}
        master_member = self._member(self.master_path)
        try:
            master_now = self.master()
        except (BuildError, yaml.YAMLError):
            master_now = None

        def files(members):
            out = []
            for m in members:
                dest = targets[m]
                change = "kept" if self._kept_tracking(dest) else self._file_change(dest, entries[m])
                out.append({"path": m, "change": change})
            return out

        master = None
        if master_member in entries:
            text = _lf(entries[master_member])
            now = self.master_text() if self.master_path.exists() else ""
            master = {"same": text == now, "text": text_diff(now, text), "rows": None, "problem": None}
            snap = self._parse(text)
            if snap is not None and master_now is not None:
                master["rows"] = compare_master(master_now, snap)
            if not master["same"]:
                try:
                    self._check_master_text(text)
                except BuildError as e:
                    problem = str(e).removeprefix("Not saved: ")
                    master["problem"] = problem[:1].upper() + problem[1:]

        apps, other = {}, []
        for m in entries:
            if m == master_member:
                continue
            app = self._snapshot_app(m)
            if app:
                apps.setdefault(app, []).append(m)
            else:
                other.append(m)
        rows = []
        for app, members in sorted(apps.items()):
            listed = files(members)
            row = {"name": app, "files": listed, "exists": (self.apps_dir / app).is_dir(),
                   "changed": any(f["change"] in ("added", "changed") for f in listed),
                   "submitted": bool((self.apps_dir / app).is_dir() and build.submission(self.apps_dir / app)),
                   "studio": "", "role": "", "changes": None, "problem": None}
            prefix = self._member(self.apps_dir / app) + "/"
            snap_tailor = self._parse(entries.get(prefix + "tailor.yaml", b"").decode("utf-8")) or {}
            target = snap_tailor.get("target") or {}
            row["studio"], row["role"] = str(target.get("studio") or ""), str(target.get("role") or "")
            if row["submitted"]:
                row["problem"] = "This application is submitted now. Unsubmit it first, or restore everything."
            elif snap_tailor and master_now is not None and row["changed"]:
                current = self.apps_dir / app
                now_tailor = (self._read_yaml(current / "tailor.yaml") or {}) if row["exists"] else {}
                now_letter = (self._read_text(current / "cover-letter.md") or "") if row["exists"] else ""
                snap_letter = entries.get(prefix + "cover-letter.md", b"").decode("utf-8")
                try:
                    row["changes"] = compare(master_now, now_tailor, snap_tailor, now_letter, snap_letter) or None
                except (BuildError, AttributeError, TypeError, KeyError):
                    row["changes"] = None
                try:
                    with build.collect_warnings():
                        build.resume_data(master_now, snap_tailor)
                except BuildError as e:
                    row["problem"] = f"It would not build with the master as it is now: {e}"
            rows.append(row)
        return {"name": name, "master": master, "apps": rows, "other": files(sorted(other))}

    def _check_master_text(self, text):
        """The checks a master save runs, without writing: parses, builds, takes nothing away."""
        rt_load(text)
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise BuildError(f"YAML error: {e}")
        self.check_master(data)

    def restore_snapshot(self, name, only=None, app=None):
        """Write the snapshot's files back over the current ones. Takes a snapshot first.
        Files created after the snapshot are left alone. So is an application's tracking.yaml:
        it records what really happened, so rolling back edits does not undo it. The snapshot's
        copy is written only when there is none (a deleted application coming back).

        only="master" restores just master.yaml, as a master save (checked, history kept).
        only="app" restores one application folder, which must not be submitted now."""
        if only not in (None, "master", "app"):
            raise BuildError(f"cannot restore only {only!r}")
        with self._snapshot_zip(name) as z:
            members = z.namelist()
            if only == "master":
                return self._restore_master_from(z, members)
            if only == "app":
                if not APP_NAME.match(app or ""):
                    raise BuildError(f"bad application name: {app!r}")
                members = [m for m in members if self._snapshot_app(m) == app]
                if not members:
                    raise BuildError(f"the snapshot has no application named {app}")
                current = self.apps_dir / app
                sub = current.is_dir() and build.submission(current)
                if sub:
                    raise BuildError(f"{app} was submitted on {sub.get('date')}. Unsubmit it before restoring it on its own.")
            # Check every entry before writing any, so a bad one cannot leave a half-restored folder.
            targets = [(member, self._snapshot_dest(member)) for member in members]
            backup = self.create_snapshot("before-restore" + (f"-{app}" if only == "app" else ""))
            n = kept = 0
            for member, dest in targets:
                if self._kept_tracking(dest):
                    kept += 1
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(z.read(member))
                n += 1
        return {"restored": n, "kept_tracking": kept, "backup": backup["name"]}

    def _restore_master_from(self, z, members):
        member = self._member(self.master_path)
        if member not in members:
            raise BuildError("the snapshot has no master.yaml")
        text = _lf(z.read(member))
        if self.master_path.exists() and text == self.master_text():
            raise BuildError("the snapshot's master.yaml is the same as the master now")
        self._check_master_text(text)
        backup = self.create_snapshot("before-restore-master")
        self._write_master(text)
        return {"restored": 1, "kept_tracking": 0, "backup": backup["name"]}
