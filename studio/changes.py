"""What changed between two versions of an application: its selection, wording and letter.

The app shows this however the change was made, including an edit from outside it, as long as
an earlier version was kept (see build.remember_version).
"""
import difflib
import re


def _selection(tailor, kind, owners):
    """Owner id -> ordered bullet ids. A project with no list shows all its bullets."""
    raw = tailor.get(kind) or {}
    out = {}
    for oid in raw:
        ids = None if isinstance(raw, list) else (raw[oid] or {}).get("bullets")
        if ids is None:
            ids = [b["id"] for b in (owners.get(oid) or {}).get("bullets") or []] if kind == "projects" else []
        out[oid] = list(ids)
    return out


def _where(kind, owner, oid):
    if not owner:
        return oid
    return owner.get("name", oid) if kind == "projects" else f"{owner.get('company', '')}, {owner.get('title', '')}"


def _text(bullet, tailor):
    """The bullet's words as this version prints them."""
    if not bullet:
        return ""
    overrides = tailor.get("overrides") or {}
    if bullet["id"] in overrides:
        return str(overrides[bullet["id"]])
    if bullet["id"] in (tailor.get("short") or []) and bullet.get("short"):
        return bullet["short"]
    return bullet.get("text", "")


def _moved(old, new):
    """Ids in both lists whose order relative to the others changed."""
    common = set(old) & set(new)
    a, b = [i for i in old if i in common], [i for i in new if i in common]
    stayed = set()
    for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        stayed.update(a[m.a:m.a + m.size])
    return [i for i in b if i not in stayed]


def paragraphs(text):
    return [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]


def _letter(old, new):
    a, b = paragraphs(old), paragraphs(new)
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            out += [{"change": "removed", "text": p} for p in a[i1:i2]]
            out += [{"change": "added", "text": p} for p in b[j1:j2]]
    return out


def compare(master, old, new, old_letter, new_letter):
    """The differences from `old` to `new`, with only the parts that changed."""
    added, removed, moved, reworded = [], [], [], []
    for kind, owners in (("positions", master.get("positions") or []), ("projects", master.get("projects") or [])):
        by_id = {o["id"]: o for o in owners}
        was, now = _selection(old, kind, by_id), _selection(new, kind, by_id)
        for oid in [*now, *(o for o in was if o not in now)]:
            owner = by_id.get(oid)
            bullets = {b["id"]: b for b in (owner or {}).get("bullets") or []}
            a, b = was.get(oid, []), now.get(oid, [])

            def row(i, tailor):
                return {"id": i, "where": _where(kind, owner, oid), "text": _text(bullets.get(i), tailor)}
            removed += [row(i, old) for i in a if i not in b]
            added += [row(i, new) for i in b if i not in a]
            moved += [row(i, new) for i in _moved(a, b)]
            for i in b:
                if i in a and _text(bullets.get(i), old) != _text(bullets.get(i), new):
                    reworded.append({**row(i, new), "before": _text(bullets.get(i), old)})
    out = {k: v for k, v in (("added", added), ("removed", removed), ("moved", moved), ("reworded", reworded)) if v}
    fields = []
    for key, label in (("headline", "Headline"), ("skills_first", "Skills moved to the front"),
                       ("skill_groups", "Skill groups"), ("template", "Template"), ("paper", "Paper")):
        a, b = old.get(key), new.get(key)
        if (a or None) != (b or None):
            show = lambda v: ", ".join(map(str, v)) if isinstance(v, list) else str(v or "(none)")
            fields.append({"label": label, "before": show(a), "after": show(b)})
    if fields:
        out["fields"] = fields
    letter = _letter(old_letter, new_letter)
    if letter:
        out["letter"] = letter
    return out


# ---------- the master ----------

BULLET_FIELDS = (("short", "Short text"), ("tags", "Tags"), ("priority", "Priority"), ("variant_of", "Variant of"))
SECTIONS = (("positions", "Position", "id"), ("projects", "Project", "id"), ("games", "Game", "id"),
            ("education", "Education", "school"), ("skills", "Skill group", "group"))


def _show(v):
    if v is None or v == "" or v == []:
        return "(none)"
    return ", ".join(map(str, v)) if isinstance(v, list) else str(v)


def _owner_label(kind, o):
    return _where(kind, o, o.get("id", "")) if kind in ("positions", "projects") else str(o.get("name") or o.get("school") or o.get("group") or "")


def _bullets(master):
    """Bullet id -> (where it sits, the bullet), across positions and projects."""
    out = {}
    for kind in ("positions", "projects"):
        for o in master.get(kind) or []:
            for b in o.get("bullets") or []:
                if isinstance(b, dict) and b.get("id"):
                    out[b["id"]] = (_owner_label(kind, o), b)
    return out


def _items(master, kind, key):
    return {str(o.get(key)): o for o in master.get(kind) or [] if isinstance(o, dict) and o.get(key) is not None}


def compare_master(old, new):
    """What changed from one master to another, as rows the app lists: bullets added, removed,
    reworded, moved or edited, and sections, contact details and order changes."""
    old, new = old or {}, new or {}
    rows = []
    was, now = _bullets(old), _bullets(new)
    for i, (where, b) in now.items():
        if i not in was:
            rows.append({"kind": "bullet", "change": "added", "id": i, "where": where, "text": b.get("text", "")})
            continue
        before_where, a = was[i]
        if before_where != where:
            rows.append({"kind": "bullet", "change": "moved", "id": i, "where": where, "text": b.get("text", ""),
                         "before": before_where})
        if a.get("text") != b.get("text"):
            rows.append({"kind": "bullet", "change": "reworded", "id": i, "where": where, "text": b.get("text", ""),
                         "before": a.get("text", "")})
        fields = [{"label": label, "before": _show(a.get(f)), "after": _show(b.get(f))}
                  for f, label in BULLET_FIELDS if a.get(f) != b.get(f)]
        if fields:
            rows.append({"kind": "bullet", "change": "edited", "id": i, "where": where, "text": b.get("text", ""),
                         "fields": fields})
    rows += [{"kind": "bullet", "change": "removed", "id": i, "where": where, "text": b.get("text", "")}
             for i, (where, b) in was.items() if i not in now]
    for kind, label, key in SECTIONS:
        a, b = _items(old, kind, key), _items(new, kind, key)
        for k, o in b.items():
            if k not in a:
                rows.append({"kind": kind, "change": "added", "where": label, "text": _owner_label(kind, o)})
                continue
            fields = [{"label": f, "before": _show(a[k].get(f)), "after": _show(o.get(f))}
                      for f in dict.fromkeys([*a[k], *o]) if f != "bullets" and a[k].get(f) != o.get(f)]
            if fields:
                rows.append({"kind": kind, "change": "edited", "where": label, "text": _owner_label(kind, o), "fields": fields})
        rows += [{"kind": kind, "change": "removed", "where": label, "text": _owner_label(kind, o)}
                 for k, o in a.items() if k not in b]
        if [k for k in a if k in b] != [k for k in b if k in a]:
            rows.append({"kind": kind, "change": "order", "where": label, "text": f"{label} order changed"})
    for kind in ("positions", "projects"):
        a, b = _items(old, kind, "id"), _items(new, kind, "id")
        for k in a.keys() & b.keys():
            x = [x.get("id") for x in a[k].get("bullets") or [] if isinstance(x, dict)]
            y = [y.get("id") for y in b[k].get("bullets") or [] if isinstance(y, dict)]
            if _moved(x, y):
                rows.append({"kind": "bullet", "change": "order", "where": _owner_label(kind, b[k]), "text": "Bullet order changed"})
    a, b = old.get("basics") or {}, new.get("basics") or {}
    fields = [{"label": f, "before": _show(a.get(f)), "after": _show(b.get(f))}
              for f in dict.fromkeys([*a, *b]) if a.get(f) != b.get(f)]
    if fields:
        rows.append({"kind": "basics", "change": "edited", "where": "Contact details", "text": "", "fields": fields})
    return rows


def text_diff(old, new, limit=600):
    """A line diff of two YAML texts, for changes the rows above do not name (comments, layout)."""
    lines = list(difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), lineterm="", n=2))[2:]
    return {"lines": lines[:limit], "more": max(0, len(lines) - limit)}
