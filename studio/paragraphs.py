"""The cover letter paragraph library: paragraphs you reuse across letters (why games, how you
work, what you did in a genre), kept in data/paragraphs.yaml (gitignored, kept in snapshots):

    - id: why-games                 # lowercase letters, digits and hyphens; unique
      title: Why games              # what the list shows
      tags: [motivation]            # optional, for searching
      text: The paragraph, as plain text. A blank line inside it starts another paragraph.

The Cover letter tab lists them to insert into a letter, and adds, edits and deletes them.
Drafts get them as source text to reuse or adapt, never as facts to add to.

Saves are guarded like master saves: each write keeps the file it replaces in
snapshots/paragraphs-history/, and a save made from a copy of the file older than the one on
disk (a text editor or Claude changed it meanwhile) is refused, so nothing is lost silently.
"""
import hashlib
import io
import os
import re
from datetime import datetime

import yaml
from ruamel.yaml.scalarstring import LiteralScalarString

import build
from build import BuildError
from studio.workspace import HISTORY_KEEP, merge, rt, rt_load

FILE = "paragraphs.yaml"
ID = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


def path(ws):
    return ws.master_path.parent / FILE


def history_dir(ws):
    return ws.snap_dir / "paragraphs-history"


def version(ws):
    """A fingerprint of the file as it is on disk ("" when there is none). The page sends back
    the one it loaded, and a save is refused when the file has changed since."""
    p = path(ws)
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else ""


def _text(ws):
    p = path(ws)
    return p.read_text(encoding="utf-8") if p.exists() else ""


def load(ws):
    """Every paragraph as {id, title, tags, text}, in file order."""
    try:
        data = yaml.safe_load(_text(ws)) or []
    except yaml.YAMLError as e:
        raise BuildError(f"{build.rel(path(ws))} is not valid YAML: {e}")
    if not isinstance(data, list):
        raise BuildError(f"{build.rel(path(ws))} should be a list of paragraphs")
    out = []
    for p in data:
        if isinstance(p, dict) and p.get("id") is not None:
            out.append({"id": str(p["id"]), "title": str(p.get("title") or p["id"]),
                        "tags": [str(t) for t in p.get("tags") or []], "text": str(p.get("text") or "").strip()})
    return out


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:40].strip("-")


def clean(p):
    """One paragraph from the page, checked: text is required, the id comes from the title when
    it is left blank, and tags may be a list or a comma separated string."""
    if not isinstance(p, dict):
        raise BuildError("a paragraph needs a title and text")
    text = "\n\n".join(" ".join(part.split()) for part in re.split(r"\n\s*\n", str(p.get("text") or "")) if part.strip())
    title = " ".join(str(p.get("title") or "").split())
    pid = str(p.get("id") or "").strip() or slug(title) or slug(text[:40])
    if not text:
        raise BuildError("a paragraph needs text")
    if not ID.match(pid):
        raise BuildError(f"the id {pid!r} should use lowercase letters, numbers and hyphens")
    tags = p.get("tags") or []
    if isinstance(tags, str):
        tags = tags.split(",")
    seen = []
    for t in tags:
        t = " ".join(str(t).split()).lower()
        if t and t not in seen:
            seen.append(t)
    return {"id": pid, "title": title or pid, "tags": seen, "text": text}


def lint(items):
    """The cover letter's build warnings (em dashes, banned phrases, Markdown that prints as
    typed), for library text, since it goes into letters as is."""
    with build.collect_warnings() as warnings:
        for p in items:
            build.lint(p["text"], f"paragraph {p['id']}")
            with build.collect_warnings() as md:
                build.lint_letter_markdown(p["text"])
            for w in md:
                build.warn(w.replace("cover letter has", f"paragraph {p['id']} has", 1))
    return list(warnings)


def _write(ws, items):
    p = path(ws)
    old = _text(ws)
    if old:
        hist = history_dir(ws)
        hist.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        (hist / f"paragraphs_{stamp}.yaml").write_text(old, encoding="utf-8", newline="\n")
        for f in sorted(hist.glob("paragraphs_*.yaml"))[:-HISTORY_KEEP]:
            f.unlink()
    doc = rt_load(old) if old.strip() else None
    out = merge(doc, [{k: v for k, v in i.items() if k != "tags" or v} for i in items])
    for node in out:  # a paragraph that holds several reads best as a block
        if "\n" in str(node.get("text", "")):
            node["text"] = LiteralScalarString(str(node["text"]) + "\n")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    buf = io.StringIO()
    y = rt()
    y.indent(mapping=2, sequence=2, offset=0)  # a top-level list at the left margin, as written by hand
    y.dump(out, buf)
    tmp.write_text(buf.getvalue(), encoding="utf-8", newline="\n")
    os.replace(tmp, p)  # never a half-written library


def _result(ws, warnings=None):
    items = load(ws)
    return {"paragraphs": items, "version": version(ws), "warnings": lint(items) if warnings is None else warnings}


def listing(ws):
    return _result(ws)


def _change(ws, base, fn):
    """Apply fn to the current list and write it, unless the file changed since the page read
    it (base), in which case nothing is written and the page gets the file as it is now."""
    if base is not None and base != version(ws):
        return {**_result(ws), "conflict": True}
    items = load(ws)
    items, changed = fn(items)
    _write(ws, items)
    out = _result(ws)
    out["warnings"] = lint([changed]) if changed else []
    return out


def add(ws, para, base=None):
    para = clean(para)

    def fn(items):
        if any(i["id"] == para["id"] for i in items):
            raise BuildError(f"the id {para['id']} is already used. Pick another.")
        return items + [para], para
    return _change(ws, base, fn)


def update(ws, pid, para, base=None):
    para = clean(para)

    def fn(items):
        at = [n for n, i in enumerate(items) if i["id"] == pid]
        if not at:
            raise BuildError(f"no paragraph named {pid}; it may have been deleted outside the app")
        if para["id"] != pid and any(i["id"] == para["id"] for i in items):
            raise BuildError(f"the id {para['id']} is already used. Pick another.")
        items[at[0]] = para
        return items, para
    return _change(ws, base, fn)


def delete(ws, pid, base=None):
    def fn(items):
        if not any(i["id"] == pid for i in items):
            raise BuildError(f"no paragraph named {pid}")
        return [i for i in items if i["id"] != pid], None
    return _change(ws, base, fn)


def prompt_text(ws):
    """The library as source text for a draft's prompt, or "" when there is none."""
    try:
        items = load(ws)
    except BuildError:
        return ""
    return "\n\n".join(f"[{p['id']}] {p['title']}{' (' + ', '.join(p['tags']) + ')' if p['tags'] else ''}\n{p['text']}"
                       for p in items if p["text"])
