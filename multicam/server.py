"""
The tracker's web page and what it asks for.  Python's own HTTP server, so
there is nothing to install.

  GET  /                        the page
  GET  /api/state?after=N       the latest round once it is newer than N
                                (waits up to 2 s, so the page hears about a
                                dead source too)
  GET  /api/frame?round=N&w=W   that round's multiview as a JPEG, W wide
  POST /api/pick     {cam, x, y}   follow the person at (x, y) in that
                                   camera's window
  POST /api/follow   {cam}         follow whoever is nearest the target
  POST /api/release  {cam} | {}    stop following (every camera if no cam)
  POST /api/config   {...}         change and keep settings

The page sends every POST with an X-PTS header and JSON.  A web page from
anywhere else cannot add that header without the tracker's leave, which it
never gives, so another site open in the same browser cannot press the
buttons.  Host names are checked for the same reason: a site whose address
is made to point at this machine still arrives under its own name.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import socket
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger(__name__)

PAGE = Path(__file__).resolve().parent / "web" / "index.html"
STATE_WAIT_S = 2.0
MAX_BODY = 64 * 1024


def _host_ok(host_header: str) -> bool:
    """Is this a name the tracker can rightly be reached by?  An address,
    localhost, a .local name, or this machine's own name."""
    host = (host_header or "").strip().lower()
    if host.startswith("["):                           # [::1]:8770
        host = host[1:host.find("]")] if "]" in host else host[1:]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    me = socket.gethostname().lower()
    return (host in ("localhost", me, me.split(".")[0])
            or host.endswith(".localhost") or host.endswith(".local"))


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "PTS-multicam/1"

        def log_message(self, fmt, *args):            # one line per request is noise
            pass

        # ---- replies ----------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj, separators=(",", ":")).encode(),
                       "application/json")

        def _refuse(self, code: int, why: str):
            self._json({"ok": False, "message": why}, code)

        # ---- GET --------------------------------------------------------------
        def do_GET(self):
            if not _host_ok(self.headers.get("Host", "")):
                return self._refuse(403, "Unknown host name")
            url = urlsplit(self.path)
            q = parse_qs(url.query)
            try:
                if url.path in ("/", "/index.html"):
                    return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                if url.path == "/api/state":
                    after = int(q.get("after", ["0"])[0])
                    return self._json(engine.wait_state(after, STATE_WAIT_S))
                if url.path == "/api/frame":
                    rid = int(q.get("round", ["0"])[0])
                    width = int(q.get("w", ["0"])[0])
                    got = engine.frame_jpeg(rid, width)
                    if got is None:
                        return self._refuse(404, "No picture yet")
                    rid, data = got
                    return self._send(200, data, "image/jpeg", {"X-Round": str(rid)})
            except ValueError:
                return self._refuse(400, "Bad number in the request")
            except (BrokenPipeError, ConnectionResetError):
                return
            self._refuse(404, "Not found")

        # ---- POST -------------------------------------------------------------
        def do_POST(self):
            if not _host_ok(self.headers.get("Host", "")):
                return self._refuse(403, "Unknown host name")
            if self.headers.get("X-PTS") != "1" or \
                    "application/json" not in self.headers.get("Content-Type", ""):
                return self._refuse(403, "Only the tracker's own page can do that")
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                return self._refuse(413, "Request too large")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected an object")
            except ValueError:
                return self._refuse(400, "The request was not JSON")
            path = urlsplit(self.path).path
            try:
                if path == "/api/pick":
                    ok, why = engine.pick(int(body["cam"]), float(body["x"]), float(body["y"]))
                    return self._json({"ok": ok, "message": why})
                if path == "/api/follow":
                    ok, why = engine.follow_central(int(body["cam"]))
                    return self._json({"ok": ok, "message": why})
                if path == "/api/release":
                    cam = body.get("cam")
                    engine.release(None if cam is None else int(cam))
                    return self._json({"ok": True, "message": ""})
                if path == "/api/config":
                    cfg, message = engine.set_config(body)
                    return self._json({"ok": True, "config": cfg, "message": message})
            except (KeyError, TypeError, ValueError) as exc:
                return self._refuse(400, f"Not done: {exc}")
            self._refuse(404, "Not found")

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        """Bind without HTTPServer's look-up of this machine's full name
        (socket.getfqdn), which nothing here uses and which held the port
        bound but not listening for 35 s on the dev Mac (2026-12-18): every
        browser's connection hung until it gave up."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def serve(engine, host: str, port: int) -> ThreadingHTTPServer:
    """The server, bound, listening and ready; call serve_forever() on it."""
    return _Server((host, port), make_handler(engine))
