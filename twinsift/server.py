"""Local web UI. Binds to 127.0.0.1 only.

Because these endpoints read and move files, every request must carry the right Host
header (blocks DNS rebinding), a matching Origin if one is sent, and a random token
that only the page served by this process knows.
"""
from __future__ import annotations

import difflib
import io
import json
import mimetypes
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import docs, engine, images, quarantine, safety
from .report import as_dict, to_html

WEB_DIR = Path(__file__).parent / "web"
STATIC = {"/app.js": "app.js", "/style.css": "style.css"}
CSP = ("default-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'none'")
MAX_BODY = 1 << 20
MAX_DIFF_LINES = 4000


class App:
    """State shared between requests. `lock` guards the analysis and every file move."""

    def __init__(self, data_dir: Path | None = None):
        self.data_dir = data_dir
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.analysis: engine.Analysis | None = None
        self.status = {"running": False, "stage": "", "done": 0, "total": 0, "error": ""}

    def start_scan(self, folders: list[str], prefer: list[str]) -> None:
        roots = engine.scan.prepare_roots(folders)  # fail fast, before the thread starts
        with self.lock:
            if self.status["running"]:
                raise quarantine.Refused("A scan is already running.")
            self.status = {"running": True, "stage": "Starting", "done": 0, "total": 0, "error": ""}
            self.analysis = None

        def progress(stage: str, done: int, total: int) -> None:
            self.status.update(stage=stage, done=done, total=total)

        def work() -> None:
            try:
                self.analysis = engine.run(roots, prefer, self.data_dir, progress=progress)
            except Exception as error:  # shown in the UI; the server stays up
                self.status["error"] = f"{type(error).__name__}: {error}"
            finally:
                self.status["running"] = False

        threading.Thread(target=work, daemon=True).start()

    def require_analysis(self) -> engine.Analysis:
        if self.analysis is None:
            raise quarantine.Refused("Scan a folder first.")
        return self.analysis

    def record(self, file_id: str):
        """Files are addressed by scan id only, so no request can name an arbitrary path."""
        for group in self.require_analysis().groups:
            for member in group.members:
                if str(member.file.id) == file_id:
                    return member.file
        raise quarantine.Refused("Unknown file.")

    def results(self) -> dict:
        data = as_dict(self.require_analysis())
        data["intentional"] = engine.load_ignored(self.data_dir)
        return data

    def forget_moved(self, journal: dict) -> None:
        gone = {e["original"] for e in journal["entries"] if e["status"] == "moved"}
        analysis = self.require_analysis()
        for group in analysis.groups:
            group.members = [m for m in group.members if m.file.path not in gone]
        analysis.groups = [g for g in analysis.groups if len(g.members) > 1]
        for group in analysis.groups:
            if group.keeper not in {m.file.id for m in group.members}:
                group.keeper = group.members[0].file.id
                group.reason = "Original keeper was moved; this is the next in line."
            shas = [m.file.sha for m in group.members]
            for member in group.members:  # a suggestion needs an identical file that stays
                member.suggested = member.suggested and shas.count(member.file.sha) > 1
        analysis.result.files = [f for f in analysis.result.files if f.path not in gone]
        analysis.folder_twins = []

    # ------------------------------------------------------------ actions

    def post(self, path: str, body: dict) -> dict:
        if path == "/api/scan":
            self.start_scan([str(p) for p in body.get("folders", [])],
                            [str(p) for p in body.get("prefer", [])])
            return {"started": True}
        with self.lock:
            if self.status["running"]:
                raise quarantine.Refused("Wait for the scan to finish.")
            if path == "/api/quarantine":
                journal = quarantine.quarantine(
                    self.require_analysis(), {int(i) for i in body.get("ids", [])},
                    body.get("include_similar") is True, self.data_dir)
                self.forget_moved(journal)
                return journal
            if path == "/api/undo":
                return quarantine.undo(str(body.get("batch")), self.data_dir)
            if path == "/api/recycle":
                return quarantine.recycle(str(body.get("batch")), self.data_dir)
            if path == "/api/intentional":
                analysis = self.require_analysis()
                for group in analysis.groups:
                    if group.id == body.get("group"):
                        engine.set_ignored(group.id, [m.file.path for m in group.members], self.data_dir)
                        analysis.groups.remove(group)
                        analysis.ignored += 1
                        return {"ok": True}
                raise quarantine.Refused("Unknown group.")
            if path == "/api/forget":
                engine.set_ignored(str(body.get("group")), None, self.data_dir)
                return {"ok": True}
        raise KeyError(path)

    def diff(self, first: str, second: str) -> dict:
        a, b = self.record(first), self.record(second)
        if a.kind != "document" or b.kind != "document":
            raise quarantine.Refused("Text comparison is for documents.")
        texts = []
        for record in (a, b):
            try:
                texts.append(docs.extract_text(record.path).splitlines()[:MAX_DIFF_LINES])
            except Exception as error:
                raise quarantine.Refused(f"Could not read {record.rel}: {error}") from error
        rows = []
        matcher = difflib.SequenceMatcher(None, *texts, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            left, right = texts[0][i1:i2], texts[1][j1:j2]
            for n in range(max(len(left), len(right))):
                rows.append([tag, left[n] if n < len(left) else "", right[n] if n < len(right) else ""])
        return {"rows": rows}

    def thumbnail(self, file_id: str, side: str) -> bytes:
        record = self.record(file_id)
        size = 1400 if side == "large" else 320
        image = images.load_rgb(record.path)
        image.thumbnail((size, size))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=85)
        return out.getvalue()


class Handler(BaseHTTPRequestHandler):
    server_version = "Twinsift"
    app: App

    def log_message(self, *args) -> None:  # paths and tokens stay out of the console
        pass

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        headers = {"Content-Type": content_type, "Content-Length": str(len(body)),
                   "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                   "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", **(extra or {})}
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: dict, status: int = 200) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _trusted_origin(self) -> bool:
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (
            origin is None or origin in {f"http://{h}" for h in hosts})

    def _has_token(self, supplied: str | None) -> bool:
        return secrets.compare_digest((supplied or "").encode(), self.app.token.encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self._trusted_origin():
            return self._json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
        if url.path == "/":
            page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            return self._send(200, page.replace("__TOKEN__", self.app.token).encode(),
                              "text/html; charset=utf-8")
        if url.path in STATIC:
            name = STATIC[url.path]
            kind = mimetypes.guess_type(name)[0] or "text/javascript"
            if name.endswith(".js"):
                kind = "text/javascript"  # the Windows registry sometimes says text/plain
            return self._send(200, (WEB_DIR / name).read_bytes(), f"{kind}; charset=utf-8")
        # <img> and download links cannot set headers, so these two also accept ?token=
        supplied = self.headers.get("X-Twinsift-Token")
        if url.path in ("/thumb", "/report"):
            supplied = supplied or query.get("token")
        if not self._has_token(supplied):
            return self._json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
        try:
            if url.path == "/api/status":
                return self._json({**self.app.status, "ready": self.app.analysis is not None})
            if url.path == "/api/results":
                return self._json(self.app.results())
            if url.path == "/api/batches":
                return self._json({"batches": quarantine.list_batches(self.app.data_dir)})
            if url.path == "/api/diff":
                return self._json(self.app.diff(query.get("a", ""), query.get("b", "")))
            if url.path == "/thumb":
                return self._send(200, self.app.thumbnail(query.get("id", ""), query.get("size", "")),
                                  "image/jpeg")
            if url.path == "/report":
                data = as_dict(self.app.require_analysis())
                if query.get("format") == "json":
                    name, body, kind = "json", json.dumps(data, indent=1), "application/json"
                else:
                    name, body, kind = "html", to_html(data), "text/html; charset=utf-8"
                return self._send(200, body.encode(), kind, {
                    "Content-Disposition": f"attachment; filename=twinsift-report.{name}"})
        except quarantine.Refused as error:
            return self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except OSError as error:
            return self._json({"error": str(error)}, HTTPStatus.NOT_FOUND)
        return self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not (self._trusted_origin() and self._has_token(self.headers.get("X-Twinsift-Token"))
                and self.headers.get_content_type() == "application/json"):
            return self._json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= MAX_BODY:
                raise ValueError("request too large")
            body = json.loads(self.rfile.read(length) or b"{}")
            return self._json(self.app.post(urlsplit(self.path).path, body))
        except KeyError:
            return self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except (quarantine.Refused, safety.UnsafePath) as error:
            return self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except (ValueError, TypeError, AttributeError, OSError) as error:
            return self._json({"error": f"Bad request: {error}"}, HTTPStatus.BAD_REQUEST)


def make_server(port: int, app: App | None = None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app or App()})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.app = handler.app
    return server


def serve(port: int = 8180, open_browser: bool = True) -> None:
    server = make_server(port)
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Twinsift is running at {address}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
