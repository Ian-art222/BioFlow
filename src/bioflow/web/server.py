"""Loopback-only HTTP adapter. Only explicitly registered PNG previews can return file bytes."""

import json
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from socketserver import TCPServer
from urllib.parse import parse_qsl

from ..core.errors import BioFlowError, NotFoundError, SafetyError, UsageError
from ..services import versions
from ..services.workbench import ReadOnlyProject

HOST = "127.0.0.1"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/dag.js": ("dag.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}


def trace_params(path):
    query = path.partition("?")[2]
    fields = parse_qsl(query, strict_parsing=True, errors="strict", max_num_fields=4)
    params = dict(fields)
    if len(params) != len(fields) or params.keys() - {"run", "branch", "module", "offset", "q"}:
        raise ValueError
    if "run" in params and params.keys() - {"run", "offset"}:
        raise ValueError
    for key in ("run", "branch", "module"):
        if key in params and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", params[key]):
            raise ValueError
    if len(params.get("q", "")) > 160 or not re.fullmatch(r"[0-9]{1,9}", params.get("offset", "0")):
        raise ValueError
    params["offset"] = int(params.get("offset", 0))
    return params


class LocalServer(ThreadingHTTPServer):
    def server_close(self):
        super().server_close()
        if hasattr(self, "project"):
            self.project.close()

    def server_bind(self):
        # Numeric loopback only. Do not attempt reverse DNS on startup.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address
        self.origin = f"http://{HOST}:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, format, *args):
        # Request paths may contain sensitive search terms.
        pass

    def send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        try:
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # A tab can navigate away while a previous overview is still computing.
            self.close_connection = True

    def respond(self, status, data):
        self.send_body(
            status,
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode(),
            "application/json; charset=utf-8",
        )

    def parse_request(self):
        if not super().parse_request():
            return False
        origin = self.server.origin
        if (
            self.headers.get_all("Host") != [origin.removeprefix("http://")]
            or self.headers.get_all("Origin", []) not in ([], [origin])
            or self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")
        ):
            self.respond(403, {"error": "origin_rejected"})
            return False
        if self.command == "POST" and self.path == "/api/review" and self.server.review:
            if self.headers.get_all("Origin") != [origin]:
                self.respond(403, {"error": "origin_required"})
                return False
        elif self.command != "GET":
            self.respond(405, {"error": "read_only"})
            return False
        if self.requestline.split()[1] != self.path:
            self.respond(400, {"error": "invalid_path"})
            return False
        return True

    def do_POST(self):
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if (len(lengths) != 1 or not 0 < int(lengths[0]) <= 1024
                    or self.headers.get_all("Content-Type") != ["application/json"]
                    or self.headers.get("Transfer-Encoding")):
                raise ValueError
            data = json.loads(self.rfile.read(int(lengths[0])))
            if (not isinstance(data, dict) or set(data) != {"plan_id", "revision", "digest"}
                    or type(data["revision"]) is not int):
                raise ValueError
            self.respond(200, self.server.project.review(*self.server.review, page=data))
        except (ValueError, RecursionError):
            self.respond(400, {"error": "invalid_request"})
        except (BioFlowError, sqlite3.Error, OSError):
            self.respond(409, {"error": "review_unavailable"})

    def do_GET(self):
        try:
            if self.path in ASSETS:
                name, mime = ASSETS[self.path]
                content = resources.files("bioflow.web").joinpath(name).read_bytes()
                self.send_body(200, content, mime + "; charset=utf-8")
            elif match := re.fullmatch(
                r"/api/changes(?:\?cursor=([a-zA-Z0-9_-]{1,64}))?", self.path
            ):
                self.respond(200, self.server.project.changes(match[1]))
            elif match := re.fullmatch(
                r"/api/events(?:\?cursor=([a-zA-Z0-9_-]{1,64}))?", self.path
            ):
                self.respond(200, self.server.project.stream(match[1]))
            elif self.path.partition("?")[0] == "/api/claims":
                try:
                    fields = parse_qsl(self.path.partition("?")[2], strict_parsing=True,
                                       keep_blank_values=True, errors="strict", max_num_fields=3)
                    params = dict(fields)
                    if len(params) != len(fields) or params.keys() - {"path", "version_id", "offset", "limit"}:
                        raise ValueError
                    for key in ("offset", "limit"):
                        if key in params:
                            params[key] = int(params[key])
                    self.respond(200, self.server.project.claims(**params))
                except (UsageError, SafetyError, ValueError):
                    self.respond(400, {"error": "invalid_query"})
                except NotFoundError:
                    self.respond(404, {"error": "not_found"})
            elif match := re.fullmatch(r"/api/graph(?:\?since=([a-zA-Z0-9_-]{1,64}))?", self.path):
                self.respond(200, self.server.project.graph(match[1]))
            elif self.path.partition("?")[0] == "/api/trace":
                try:
                    params = trace_params(self.path)
                except ValueError:
                    self.respond(400, {"error": "invalid_query"})
                    return
                self.respond(200, self.server.project.trace(**params))
            elif match := re.fullmatch(
                r"/api/versions/(switch|restore|recycle|artifact)/([0-9a-f-]{36})", self.path
            ):
                with self.server.project.session() as session:
                    try:
                        preview = versions.inspect_action(session, match[1], match[2])
                        self.respond(200, preview)
                    except BioFlowError:
                        self.respond(409, {"error": "preview_unavailable"})
            elif self.path == "/api/versions":
                with self.server.project.session() as session:
                    self.respond(200, versions.history(session))
            elif match := re.fullmatch(r"/api/preview/([0-9a-f-]{36})", self.path):
                try:
                    with self.server.project.session() as session:
                        data = versions.png_preview(session, match[1])
                    self.send_body(200, data, "image/png")
                except (BioFlowError, OSError, ValueError):
                    self.respond(404, {"error": "preview_unavailable"})
            elif self.path == "/api/overview":
                self.respond(200, self.server.project.overview())
            elif self.path == "/api/review" and self.server.review:
                self.respond(200, self.server.project.review(*self.server.review))
            elif self.path == "/api/status":
                status = self.server.project.status()
                if self.server.review:
                    status.update(read_only=False, review_plan=self.server.review[0])
                self.respond(200, status)
            else:
                self.respond(404, {"error": "not_found"})
        except (BrokenPipeError, ConnectionResetError):
            return
        except (BioFlowError, sqlite3.Error, OSError, ValueError):
            self.respond(503, {"error": "project_unavailable"})


def open_server(project, port, *, review_plan=None, review_token=None):
    bound = ReadOnlyProject(project)
    review = None
    if review_plan is not None or review_token is not None:
        review = (review_plan, review_token)
        bound.review(*review)
    try:
        server = LocalServer((HOST, port), Handler)
    except OSError as exc:
        raise UsageError(f"无法监听本机端口 {port}，请检查占用或权限") from exc
    server.project = bound
    server.review = review
    return server
