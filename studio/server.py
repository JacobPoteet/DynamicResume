"""Local web server for the editor. Binds to 127.0.0.1 only; standard library HTTP.

The browser UI (studio/static) talks to the JSON API below. Every write goes to the
same files the CLI uses (master.yaml, tailor.yaml, ...), so the app, a text editor and
Claude Code can all work on one application.
"""
import json
import os
import re
import shutil
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import build
from build import HOME, ROOT, BuildError
from studio.draft import Drafts, claude_path
from studio import export as export_tools
from studio import gaps as gap_tools
from studio import paragraphs as paragraph_tools
from studio import prep as prep_tools
from studio.fit import STOP, fit_app
from studio.workspace import Workspace

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css",
         ".svg": "image/svg+xml", ".pdf": "application/pdf"}
LOCK = threading.Lock()  # one typst build or file write at a time


class Download:
    """What a route returns to send a file to save instead of JSON."""
    def __init__(self, text, ctype, filename):
        self.data = text.encode("utf-8") if isinstance(text, str) else text
        self.ctype, self.filename = ctype, filename


class Studio:
    def __init__(self, example):
        self.example = example
        self.ws = Workspace(example)
        self.typst = build.find_typst()
        self.build_dir = ROOT / "build" / ("studio-example" if example else "studio")
        self.drafts = Drafts(self.ws, LOCK, self.build_dir)

    def url(self, p):
        """The /files/ URL for a preview page or PDF: build output, or a file in an application
        folder (which may sit outside this checkout, see build.find_home)."""
        p = Path(p).resolve()
        for prefix, base in (("build", ROOT / "build"), ("apps", self.ws.apps_dir)):
            try:
                return f"/files/{prefix}/{quote(p.relative_to(base.resolve()).as_posix())}?v={int(time.time() * 1000)}"
            except ValueError:
                pass
        raise BuildError(f"cannot serve {p}")

    def versions(self, name=None):
        """Newest modification time of what a preview depends on, so the page can notice
        edits made outside the app (a text editor, Claude Code) and refresh."""
        def newest(paths):
            return max((p.stat().st_mtime for p in paths if p.exists()), default=0)
        v = {"master": newest([self.ws.master_path]), "templates": newest(build.TEMPLATES.glob("*.typ"))}
        if not name:
            # The board: an application created, submitted or tracked from the CLI or by Claude.
            apps = self.ws.app_dirs()
            v["apps"] = newest([self.ws.apps_dir, *apps, *(a / f for a in apps for f in (
                "tracking.yaml", "job.yaml", "tailor.yaml", f"{build.SUBMITTED}/submitted.yaml"))])
        if name:
            app = self.ws.apps_dir / name
            v["app"] = newest([*(app / f for f in ("tailor.yaml", "listing.md", "listing.yaml", "cover-letter.md", "job.yaml")),
                               self.ws.studios_path])
        return v

    def preview(self, name, kind, tailor=None, letter=None):
        """Render the resume or cover letter to SVG pages and report how full they are."""
        app = self.ws.app_dir(name)
        with LOCK, build.collect_warnings() as warnings:
            try:
                master = self.ws.master()
                if tailor is None:
                    tailor = self.ws._read_yaml(app / "tailor.yaml") or {}
                out_dir = self.build_dir / name / kind
                out_dir.mkdir(parents=True, exist_ok=True)
                for old in out_dir.glob("page-*.svg"):
                    old.unlink()
                if kind == "resume":
                    data = build.resume_data(master, tailor)
                    template = build.pick_template(tailor) + ".typ"
                else:
                    if letter is None:
                        letter = self.ws._read_text(app / "cover-letter.md") or ""
                    data = build.letter_data(master, tailor, letter)
                    template = "cover-letter.typ"
                fill = build.fill(build.render(self.typst, template, data, out_dir / "page-{p}.svg", out_dir, kind))
                for w in build.fit_warnings(fill):
                    build.warn(w)
                pages = sorted(out_dir.glob("page-*.svg"), key=lambda p: int(re.sub(r"\D", "", p.stem)))
                urls = [self.url(p) for p in pages]
                return {"ok": True, "pages": urls, "fill": fill, "warnings": list(warnings)}
            except BuildError as e:
                return {"ok": False, "error": str(e), "warnings": list(warnings)}

    def finalize(self, name):
        app = self.ws.app_dir(name).resolve()
        with LOCK, build.collect_warnings() as warnings:
            r = build.build_app(self.typst, app, self.example)
        return {"resume": self.url(r["resume"]), "resume_fill": r["resume_fill"],
                "letter": r["letter"] and self.url(r["letter"]), "letter_fill": r["letter_fill"], "warnings": warnings,
                "pdfs": self.ws.pdf_status(app, self.ws._read_yaml(app / "tailor.yaml") or {}),
                "changes": self.ws.changes(app.name)}


# ---------- routes ----------

ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile(f"^{pattern}$"), fn))
        return fn
    return deco


@route("GET", "/api/init")
def init(s, body, q):
    return {"example": s.example, "templates": build.templates(), "default_template": build.DEFAULT_TEMPLATE,
            "papers": list(build.PAPERS), "default_paper": build.DEFAULT_PAPER,
            "claude": bool(claude_path()), "data_home": None if s.example or HOME == ROOT else str(HOME),
            "needs_master": not s.ws.master_path.exists(), "master_file": build.rel(s.ws.master_path),
            "em_dash": build.EM_DASH, "banned": build.BANNED, "stop_words": sorted(STOP)}


@route("GET", "/api/versions")
def versions(s, body, q):
    return s.versions(q.get("app", [None])[0])


@route("GET", "/api/apps")
def list_apps(s, body, q):
    return {"apps": s.ws.list_apps()}


@route("POST", "/api/apps")
def create_app(s, body, q):
    with LOCK:
        return s.ws.create_app_from(body.get("studio"), body.get("role"), body.get("listing"),
                                    body.get("start_from") or None, bool(body.get("copy_letter")), body.get("job"))


@route("POST", "/api/import-listing")
def import_listing(s, body, q):
    # Network, so outside LOCK. The only request the app makes to another site, and only on Import.
    from studio.importer import import_listing as fetch
    return fetch(body.get("url"))


@route("GET", "/api/apps/([^/]+)")
def get_app(s, body, q, name):
    with LOCK:
        s.ws.mark_seen(name)  # before reading, so an edit landing in between still counts as outside
    return s.ws.load_app(name)


@route("DELETE", "/api/apps/([^/]+)")
def delete_app(s, body, q, name):
    if s.drafts.status(name).get("state") == "running":
        raise BuildError("a Claude draft is running for this application; cancel it first")
    with LOCK:
        r = s.ws.delete_app(name)
        shutil.rmtree(s.build_dir / name, ignore_errors=True)
    return r


@route("PUT", "/api/apps/([^/]+)/tailor")
def put_tailor(s, body, q, name):
    s.ws.require_editable(name)
    with LOCK, build.collect_warnings() as warnings:
        clash = s.ws.outside_edits(name, ["tailor.yaml"], body.get("keep"))
        if clash:
            return {"conflict": clash}
        s.ws.save_tailor(name, body["tailor"])
        s.ws.mark_seen(name, ["tailor.yaml"])
    # A studio rename moves the PDFs and can change which notes apply, so the page gets both back.
    try:
        after = {"pdfs": s.ws.pdf_status(s.ws.app_dir(name), body["tailor"]),
                 "studio_notes": s.ws.studio_notes(s.ws._studio(body["tailor"]))}
    except BuildError:
        after = {}  # a broken master or studios.yaml: the preview below reports it
    return {"preview": s.preview(name, "resume", body["tailor"]), "versions": s.versions(name),
            "warnings": warnings, "changes": s.ws.changes(name), **after}


@route("POST", "/api/apps/([^/]+)/fit")
def fit_page(s, body, q, name):
    """Fit to page: the same logic as a draft and `build.py fit`, on the saved tailor.yaml."""
    s.ws.require_editable(name)
    if s.drafts.status(name).get("state") == "running":
        raise BuildError("a Claude draft is running for this application; wait for it to finish")
    with LOCK:
        clash = s.ws.outside_edits(name, ["tailor.yaml"], body.get("keep"))
        if clash:
            return {"conflict": clash}
        tailor, report = fit_app(s.ws, s.typst, name, s.build_dir / name / "fit")
        s.ws.mark_seen(name, ["tailor.yaml"])
    return {"tailor": tailor, "report": report, "preview": s.preview(name, "resume"), "versions": s.versions(name),
            "pdfs": s.ws.pdf_status(s.ws.app_dir(name), tailor), "changes": s.ws.changes(name)}


@route("POST", "/api/apps/([^/]+)/preview/(resume|letter)")
def get_preview(s, body, q, name, kind):
    return s.preview(name, kind)


@route("PUT", "/api/apps/([^/]+)/letter")
def put_letter(s, body, q, name):
    s.ws.require_editable(name)
    with LOCK:
        clash = s.ws.outside_edits(name, ["cover-letter.md"], body.get("keep"))
        if clash:
            return {"conflict": clash}
        s.ws.save_text(name, "cover-letter.md", body["text"])
        s.ws.mark_seen(name, ["cover-letter.md"])
    app = s.ws.app_dir(name)
    return {"preview": s.preview(name, "letter", letter=body["text"]), "versions": s.versions(name),
            "pdfs": s.ws.pdf_status(app, s.ws._read_yaml(app / "tailor.yaml") or {}), "changes": s.ws.changes(name)}


@route("POST", "/api/apps/([^/]+)/finalize")
def finalize(s, body, q, name):
    return s.finalize(name)


@route("GET", "/api/apps/([^/]+)/send-text")
def send_text(s, body, q, name):
    with LOCK:  # after a save already on its way, so the text is what the page last showed
        return s.ws.send_text(name)


EXPORT_TYPES = {"txt": "text/plain; charset=utf-8",
                "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


# Exports and the ATS view only read: a submitted application gives what was sent.
@route("GET", "/api/apps/([^/]+)/export/(resume|letter)\\.(txt|docx)")
def export_file(s, body, q, name, kind, fmt):
    with LOCK:  # after a save already on its way
        data, filename = export_tools.one(s.ws.app_dir(name), s.ws.master_path, kind, fmt)
    return Download(data, EXPORT_TYPES[fmt], filename)


@route("GET", "/api/apps/([^/]+)/ats-text")
def ats_text(s, body, q, name):
    """The text pypdf reads from each PDF, as the ATS test reads it, and whether that PDF is current."""
    app = s.ws.app_dir(name)
    with LOCK:
        master, tailor, _ = export_tools.inputs(app, s.ws.master_path)
        sent = build.submission(app)
        status = None if sent else s.ws.pdf_status(app, tailor)
        out = {"submitted": sent}
        for kind in export_tools.KINDS:
            out[kind] = export_tools.ats_text(app, master, tailor, kind)
            out[kind]["stale"] = bool(status and status[kind]["stale"])
    return out


@route("POST", "/api/apps/([^/]+)/submit")
def submit(s, body, q, name):
    with LOCK:
        return s.ws.submit_app(name, body.get("date"))


@route("POST", "/api/apps/([^/]+)/unsubmit")
def unsubmit(s, body, q, name):
    with LOCK:
        return s.ws.unsubmit_app(name)


# Tracking stays open on submitted applications: it records what happened after sending.
@route("POST", "/api/apps/([^/]+)/events")
def add_event(s, body, q, name):
    with LOCK:
        return s.ws.add_event(name, body.get("event"))


@route("PUT", "/api/apps/([^/]+)/events/([0-9]+)")
def update_event(s, body, q, name, index):
    with LOCK:
        return s.ws.update_event(name, int(index), body.get("event"))


@route("DELETE", "/api/apps/([^/]+)/events/([0-9]+)")
def delete_event(s, body, q, name, index):
    with LOCK:
        return s.ws.delete_event(name, int(index))


# Job details stay open on submitted applications too, like tracking.
@route("PUT", "/api/apps/([^/]+)/job")
def put_job(s, body, q, name):
    with LOCK:
        clash = s.ws.outside_edits(name, ["job.yaml"], body.get("keep"))
        if clash:
            return {"conflict": clash}
        job = s.ws.save_job(name, body.get("job"))
        s.ws.mark_seen(name, ["job.yaml"])
        return {"job": job, "track": s.ws.track(s.ws.app_dir(name)), "versions": s.versions(name)}


# A reminder is tracking too, so it stays open after sending.
@route("PUT", "/api/apps/([^/]+)/follow-up")
def put_follow_up(s, body, q, name):
    with LOCK:
        return s.ws.set_follow_up(name, body.get("follow_up"))


# Calendar files are only ever downloaded. Nothing here reaches anyone but the person saving them.
@route("GET", "/api/apps/([^/]+)/events/([0-9]+)/calendar")
def event_calendar(s, body, q, name, index):
    text, filename = s.ws.event_calendar(name, int(index))
    return Download(text, "text/calendar; charset=utf-8", filename)


@route("GET", "/api/apps/([^/]+)/prep")
def get_prep(s, body, q, name):
    return {"prep": prep_tools.load(s.ws, name)}


# Runs headless Claude (a few minutes), so outside LOCK. It writes only the application's prep.yaml.
@route("POST", "/api/apps/([^/]+)/prep")
def post_prep(s, body, q, name):
    return prep_tools.write(s.ws, name, body.get("index"))


@route("GET", "/api/calendar")
def upcoming_calendar(s, body, q):
    return Download(s.ws.upcoming_calendar(), "text/calendar; charset=utf-8", "upcoming-interviews.ics")


@route("GET", "/api/stats")
def stats(s, body, q):
    return s.ws.stats()


@route("PUT", "/api/apps/([^/]+)/studio-notes")
def put_studio_notes(s, body, q, name):
    tailor = s.ws._read_yaml(s.ws.app_dir(name) / "tailor.yaml") or {}
    with LOCK:
        clash = s.ws.outside_edits(name, ["studios.yaml"], body.get("keep"))
        if clash:
            return {"conflict": clash}
        s.ws.save_studio_notes((tailor.get("target") or {}).get("studio"), body.get("notes"))
    return {"versions": s.versions(name)}


@route("PUT", "/api/apps/([^/]+)/listing")
def put_listing(s, body, q, name):
    s.ws.require_editable(name)
    files = [f for key, f in (("text", "listing.md"), ("spec", "listing.yaml")) if key in body]
    with LOCK:
        clash = s.ws.outside_edits(name, files, body.get("keep"))
        if clash:
            return {"conflict": clash}
        if "text" in body:
            s.ws.save_text(name, "listing.md", body["text"])
        if "spec" in body:
            s.ws.save_listing_spec(name, body["spec"])
        s.ws.mark_seen(name, files)
    return {"versions": s.versions(name)}


# The cover letter paragraph library. Each write sends the version it last read, and a file
# changed since (a text editor, Claude Code) comes back as a conflict instead of being overwritten.
@route("GET", "/api/paragraphs")
def get_paragraphs(s, body, q):
    return paragraph_tools.listing(s.ws)


@route("POST", "/api/paragraphs")
def add_paragraph(s, body, q):
    with LOCK:
        return paragraph_tools.add(s.ws, body.get("paragraph"), body.get("version"))


@route("PUT", "/api/paragraphs/([^/]+)")
def update_paragraph(s, body, q, pid):
    with LOCK:
        return paragraph_tools.update(s.ws, pid, body.get("paragraph"), body.get("version"))


@route("DELETE", "/api/paragraphs/([^/]+)")
def delete_paragraph(s, body, q, pid):
    with LOCK:
        return paragraph_tools.delete(s.ws, pid, q.get("version", [None])[0])


@route("GET", "/api/apps/([^/]+)/draft")
def draft_status(s, body, q, name):
    return s.drafts.status(name)


@route("POST", "/api/apps/([^/]+)/draft")
def draft_start(s, body, q, name):
    s.ws.require_editable(name)
    return s.drafts.start(name)


@route("POST", "/api/apps/([^/]+)/draft/cancel")
def draft_cancel(s, body, q, name):
    return s.drafts.cancel(name)


@route("GET", "/api/master")
def get_master(s, body, q):
    return {"master": s.ws.master(), "text": s.ws.master_text(), "usage": s.ws.bullet_usage(), "used": s.ws.thing_usage()}


@route("PUT", "/api/master")
def put_master(s, body, q):
    with LOCK:
        if "text" in body:
            s.ws.save_master_text(body["text"])
        else:
            s.ws.save_master(body["master"])
        master = s.ws.master()
        with build.collect_warnings() as warnings:
            for text in build.walk_strings(master):
                build.lint(text, "master")
    return {"master": master, "text": s.ws.master_text(), "usage": s.ws.bullet_usage(), "used": s.ws.thing_usage(),
            "versions": s.versions(), "warnings": warnings}


@route("GET", "/api/master/history")
def master_history(s, body, q):
    return {"versions": s.ws.master_history()}


@route("GET", "/api/master/history/([^/]+)")
def master_version(s, body, q, name):
    return s.ws.master_version_diff(name, q.get("against", ["next"])[0])


@route("POST", "/api/master/history/([^/]+)/restore")
def restore_master_version(s, body, q, name):
    with LOCK:
        r = s.ws.restore_master_version(name)
    return {**r, "versions": s.versions()}


@route("POST", "/api/master/start-from-demo")
def start_from_demo(s, body, q):
    with LOCK:
        s.ws.start_from_demo()
    return {"master_file": build.rel(s.ws.master_path), "versions": s.versions()}


@route("POST", "/api/check")
def check(s, body, q):
    """What the master's current state does to every unsubmitted application's resume."""
    with LOCK:
        return {"rows": build.check_apps(s.typst, s.example)}


@route("GET", "/api/gaps")
def gaps(s, body, q):
    return {"gaps": gap_tools.annotate(s.ws, s.ws.gap_summary())}


@route("PUT", "/api/gaps/state")
def gap_state(s, body, q):
    """Mark a gap group done or not-me, or reopen it (state null)."""
    with LOCK:
        return {"state": gap_tools.set_state(s.ws, body.get("key"), body.get("state") or None, note=body.get("note"))}


# Write a bullet: each call runs headless Claude (up to a few minutes), so outside LOCK.
@route("POST", "/api/gaps/questions")
def gap_questions(s, body, q):
    return gap_tools.questions(s.ws, body.get("key"))


@route("POST", "/api/gaps/propose")
def gap_propose(s, body, q):
    return gap_tools.propose(s.ws, body.get("key"), body.get("answers"))


@route("POST", "/api/gaps/bullet")
def gap_bullet(s, body, q):
    with LOCK:
        out = gap_tools.add_bullet(s.ws, body.get("key"), body.get("bullet") or {})
    return {**out, "versions": s.versions()}


@route("GET", "/api/snapshots")
def list_snapshots(s, body, q):
    return {"snapshots": s.ws.list_snapshots()}


@route("POST", "/api/snapshots")
def create_snapshot(s, body, q):
    with LOCK:
        return s.ws.create_snapshot(body.get("label", ""))


@route("GET", "/api/snapshots/([^/]+)")
def snapshot_preview(s, body, q, name):
    with LOCK:  # after any save already on its way, so the preview compares with what is on disk
        return s.ws.snapshot_preview(name)


# Everything, or with "only": "master" just master.yaml, or "only": "app" with "app" one application.
@route("POST", "/api/snapshots/([^/]+)/restore")
def restore_snapshot(s, body, q, name):
    with LOCK:
        r = s.ws.restore_snapshot(name, body.get("only") or None, body.get("app"))
    return {**r, "versions": s.versions()}


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    studio = None

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def do_PUT(self):
        self.handle_request("PUT")

    def do_DELETE(self):
        self.handle_request("DELETE")

    def send(self, code, data, ctype, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if filename:
            ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
            self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200):
        self.send(code, json.dumps(obj, default=str).encode("utf-8"), "application/json")

    def send_file(self, path):
        if not path.is_file():
            return self.send_json({"error": "not found"}, 404)
        self.send(200, path.read_bytes(), TYPES.get(path.suffix.lower(), "application/octet-stream"))

    def handle_request(self, method):
        url = urlparse(self.path)
        path = unquote(url.path)
        # Only answer pages served from this machine (guards against DNS rebinding), and
        # require a custom header on writes so other sites cannot post to the API.
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return self.send_json({"error": "bad host"}, 403)
        if method != "GET" and self.headers.get("X-Studio") != "1":
            return self.send_json({"error": "missing X-Studio header"}, 403)
        try:
            if method == "GET" and path in ("/", "/index.html"):
                return self.send_file(STATIC / "index.html")
            if method == "GET" and path.startswith("/static/"):
                return self.send_file(self.safe(STATIC, path[len("/static/"):]))
            if method == "GET" and path.startswith("/files/"):
                return self.send_file(self.output_file(path[len("/files/"):]))
            body = {}
            if method in ("POST", "PUT"):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            for m, rx, fn in ROUTES:
                match = rx.match(path)
                if m == method and match:
                    out = fn(self.studio, body, parse_qs(url.query), *match.groups())
                    if isinstance(out, Download):
                        return self.send(200, out.data, out.ctype, out.filename)
                    return self.send_json(out)
            self.send_json({"error": f"no route {method} {path}"}, 404)
        except BuildError as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:  # keep the server up; show the error in the page
            traceback.print_exc()
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)

    @staticmethod
    def safe(base, rel):
        p = (base / rel).resolve()
        if base.resolve() not in p.parents:
            raise BuildError("path outside the allowed folder")
        return p

    def output_file(self, rel):
        """Previews and PDFs only: SVG/PDF files under build/ (files/build/...) or the
        applications folder (files/apps/...)."""
        prefix, _, rest = rel.partition("/")
        base = {"build": ROOT / "build", "apps": self.studio.ws.apps_dir}.get(prefix)
        if base is None:
            raise BuildError("not a preview or PDF")
        p = self.safe(base, rest)
        if p.suffix.lower() not in (".svg", ".pdf"):
            raise BuildError("not a preview or PDF")
        return p


class StudioServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR lets a second server bind a port already in use, and the two
    # then share it. Elsewhere it only allows a quick restart, and a busy port still fails.
    allow_reuse_address = os.name != "nt"


def open_server(port):
    try:
        return StudioServer(("127.0.0.1", port), Handler)
    except OSError as e:
        raise BuildError(f"cannot use port {port}: it is already in use or blocked ({e.strerror}). "
                         "If the editor is already running, use that one, or pick another port with --port.")


def serve(example, port, open_browser=True):
    srv = open_server(port)
    Handler.studio = Studio(example)
    url = f"http://127.0.0.1:{port}/"
    print(f"DynamicResume editor{' (example data)' if example else ''}: {url}   Ctrl+C to stop")
    if not example and HOME != ROOT:
        print(f"Data and applications: {HOME}")
    if open_browser:
        threading.Timer(0.6, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
