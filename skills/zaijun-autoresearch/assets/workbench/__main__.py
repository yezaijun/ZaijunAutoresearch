"""Start the read-only workbench on the local interface."""

import argparse
import json
import re
import shutil
import threading
import time
from collections import Counter
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .exploration import TREE_FILE
from .records import Workspace, read_text
from .slurm import Scheduler
from .tree_agent import TREE_INSTRUCTIONS, TreeAgent, revision
from .usage import CodexUsage, agent_usage


WEB = Path(__file__).with_name("web")
ASSETS = {"/": ("index.html", "text/html"), "/styles.css": ("styles.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


class Workbench:
    def __init__(self, project, slurm, usage_path=None, tree_agent=None, usage_logs=None):
        self.workspace = Workspace(project)
        self.scheduler = Scheduler(slurm)
        self.usage_path = usage_path
        self.usage_logs = usage_logs
        self.tree_agent = TreeAgent(tree_agent)
        self.tree_revision = None
        self.lock = threading.Lock()
        self.records = None
        self.data = None
        self.expires = 0

    def snapshot(self):
        with self.lock:
            saved_tree = revision(self.workspace.root / TREE_FILE)
            changed = time.monotonic() >= self.expires or saved_tree != self.tree_revision
            project = self.workspace.project
            if changed:
                records = self.workspace.snapshot()
                records["scheduler"] = self.scheduler.observe(records.pop("jobs"))
                if not self.usage_logs:
                    records["agent_usage"] = agent_usage(self.usage_path, project.name)
                self.records = records
                self.tree_revision = saved_tree
                self.expires = time.monotonic() + 30
            if self.usage_logs:
                usage = self.usage_logs.observe(project)
                if usage != self.records.get("agent_usage"):
                    self.records["agent_usage"] = usage
                    changed = True
            if changed:
                self.data = json.dumps(self.records, ensure_ascii=False).encode("utf-8")
            return self.data

    def source(self, key):
        with self.lock:
            if key not in self.workspace.sources:
                return None
            path = self.workspace.file(self.workspace.project / key)
            if path is None or path.relative_to(self.workspace.project).as_posix() != key:
                return None
            content = read_text(path)
            links = self.workspace.links(path, content) if path.suffix.lower() == ".md" else []
            return json.dumps({"text": content, "links": links}, ensure_ascii=False).encode("utf-8")

    def handler(self, others=()):
        roots = {item.workspace.project: item for item in (self, *others)}
        names = Counter(root.name for root in roots)
        projects = {}
        catalogue = []
        for root, item in roots.items():
            name = root.name or "/"
            # Keep links readable, and distinguish separate checkouts with the same name.
            identifier = name
            while identifier in projects or (identifier in names and (identifier != name or names[root.name] > 1)):
                identifier += "-" + sha256(str(root).encode("utf-8")).hexdigest()[:12]
            label = name if names[root.name] == 1 else f"{root.parent.name}/{identifier}"
            projects[identifier] = item
            catalogue.append({"id": identifier, "name": label})

        class Handler(BaseHTTPRequestHandler):
            def send_content(self, body, mime, status=200):
                self.send_response(status)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(body)

            def local_host(self):
                host = self.headers.get("Host", "")
                return host if re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]+)?", host, re.I) else None

            def project(self, query):
                requested = parse_qs(query, keep_blank_values=True).get("project")
                if requested is None:
                    return next(iter(projects.values()))
                item = projects.get(requested[0]) if len(requested) == 1 else None
                if item is None:
                    self.send_error(404)
                return item

            def tree_status(self, workbench, status=200):
                data = workbench.tree_agent.status()
                data["instructions"] = TREE_INSTRUCTIONS
                self.send_content(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json", status)

            def do_GET(self):
                if not self.local_host():
                    self.send_error(403)
                    return
                url = urlsplit(self.path)
                if url.path in ASSETS:
                    name, mime = ASSETS[url.path]
                    self.send_content((WEB / name).read_bytes(), mime)
                    return
                if url.path == "/api/projects":
                    self.send_content(json.dumps(catalogue, ensure_ascii=False).encode("utf-8"), "application/json")
                    return
                workbench = self.project(url.query)
                if workbench is None:
                    return
                if url.path == "/api/workbench":
                    self.send_content(workbench.snapshot(), "application/json")
                elif url.path == "/api/tree-agent":
                    self.tree_status(workbench)
                elif url.path == "/api/source":
                    key = parse_qs(url.query).get("path", [""])[0]
                    content = workbench.source(key)
                    if content is None:
                        self.send_error(404)
                    else:
                        self.send_content(content, "application/json")
                else:
                    self.send_error(404)

            def do_POST(self):
                host = self.local_host()
                if not host or self.headers.get("Origin") != f"http://{host}":
                    self.send_error(403)
                    return
                url = urlsplit(self.path)
                if url.path != "/api/tree-agent":
                    self.send_error(404)
                    return
                workbench = self.project(url.query)
                if workbench is None:
                    return
                if not workbench.tree_agent.executable:
                    self.tree_status(workbench, 409)
                    return
                started = workbench.tree_agent.start(workbench.workspace.project, json.loads(workbench.snapshot()))
                self.tree_status(workbench, 202 if started else 409)

        return Handler


def main():
    parser = argparse.ArgumentParser(description="Read-only .autoresearch workbench")
    parser.add_argument("projects", metavar="PROJECT", nargs="*", default=["."],
                        help="project directories containing .autoresearch (default: current directory)")
    parser.add_argument("--port", type=int, default=8765, help="local HTTP port (default 8765)")
    parser.add_argument("--no-slurm", action="store_true", help="show project records without querying Slurm")
    usage = parser.add_mutually_exclusive_group()
    usage.add_argument("--agent-usage", type=Path, help="use a turn-level audit CSV instead of the local Codex session logs")
    usage.add_argument("--no-agent-usage", action="store_true", help="disable reading Agent usage")
    parser.add_argument("--tree-agent", action="store_true", help="let the workbench request tree generation using the local Codex CLI")
    args = parser.parse_args()
    executable = shutil.which("codex") if args.tree_agent else None
    if args.tree_agent and not executable:
        parser.error("--tree-agent requires codex on PATH")
    try:
        roots = list(dict.fromkeys(Path(path).resolve() for path in args.projects))
        names = Counter(root.name for root in roots)
        usage_logs = None if args.no_agent_usage or args.agent_usage else CodexUsage(roots)
        workbench, *others = [
            Workbench(root, not args.no_slurm, args.agent_usage if names[root.name] == 1 else None, executable, usage_logs)
            for root in roots
        ]
        server = ThreadingHTTPServer(("127.0.0.1", args.port), workbench.handler(others))
    except (ValueError, OverflowError, OSError) as exc:
        parser.error(str(exc))
    with server:
        print(f"研究工作台 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
