"""A shared task queue between a human and an agent, served over plain HTTP.

Design notes worth keeping:

* The queue is one JSON file. No database, no daemon dependencies, no migrations —
  `cat state.json` is the whole debugging story.
* Writes are atomic (temp file + os.replace) and serialised by a lock, because the
  HTTP server is threaded and two simultaneous writes would otherwise drop one.
* Static serving is an allow-list of two paths. Serving the directory was the bug
  in the first version of this server: it exposed the state file and the token.
* Reads are open by default (bind to loopback or a private network), writes need a
  token when one is configured. Binding to 0.0.0.0 without a token is refused.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC_OK = {"/", "/index.html"}

# ThreadingHTTPServer serves requests concurrently, so read-modify-write on the
# state file needs a lock or two simultaneous writes drop one of them.
STATE_LOCK = threading.Lock()

STATUSES = ("open", "in_progress", "paused", "done")
PRIORITIES = ("urgent", "important", "normal")


def default_state_path() -> str:
    env = os.environ.get("AGENTQUEUE_STATE")
    if env:
        return env
    root = os.environ.get("AGENTQUEUE_HOME") or os.path.join(
        os.path.expanduser("~"), ".agentqueue"
    )
    return os.path.join(root, "state.json")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def fresh_state() -> dict:
    return {"updatedAt": _now(), "tasks": [], "notes": []}


class Store:
    """Read/modify/write the queue file. Every mutation goes through this class."""

    def __init__(self, path: str | None = None):
        self.path = path or default_state_path()
        self.backup_dir = os.path.join(os.path.dirname(self.path), "backups")

    def read(self) -> dict:
        """Never let a damaged file take the service down: quarantine it and start clean."""
        if not os.path.exists(self.path):
            return fresh_state()
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("state is not an object")
            return data
        except (ValueError, OSError) as exc:
            bad = f"{self.path}.corrupt-{int(time.time())}"
            try:
                os.replace(self.path, bad)
                print(f"quarantined damaged state -> {bad} ({exc})", flush=True)
            except OSError:
                pass
            return fresh_state()

    def write(self, data: dict) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        # One dated copy per day, so an accidental wipe is recoverable for a week.
        daily = os.path.join(self.backup_dir, f"state-{time.strftime('%Y%m%d')}.json")
        try:
            os.makedirs(self.backup_dir, exist_ok=True)
            if not os.path.exists(daily) and os.path.exists(self.path):
                with open(self.path, "rb") as src, open(daily, "wb") as dst:
                    dst.write(src.read())
        except OSError:
            pass
        data["updatedAt"] = _now()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, self.path)

    def mutate(self, fn):
        """Apply fn(state) under the lock and persist if it returns True."""
        with STATE_LOCK:
            state = self.read()
            changed = fn(state)
            if changed:
                self.write(state)
            return state


def _authorised(handler, token: str) -> bool:
    """When a token is configured every write must present it."""
    if not token:
        return True
    got = handler.headers.get("X-AgentQueue-Token", "")
    return secrets.compare_digest(got, token)


def make_handler(store: Store, token: str):
    class Handler(SimpleHTTPRequestHandler):
        server_version = "agentqueue/0.1"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=STATIC_DIR, **kwargs)

        # -- helpers -------------------------------------------------------
        def _send_json(self, code, payload):
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            if not raw.strip():
                return {}
            try:
                return json.loads(raw)
            except ValueError:
                return {}

        def _parts(self):
            return urlparse(self.path).path.strip("/").split("/")

        def log_message(self, format, *args):  # noqa: A002 - matches the base signature
            return

        # -- verbs ---------------------------------------------------------
        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-AgentQueue-Token")
            self.end_headers()

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/api/state":
                self._send_json(200, store.read())
                return
            if path == "/api/tasks":
                self._send_json(200, store.read().get("tasks", []))
                return
            if path == "/api/notes":
                self._send_json(200, store.read().get("notes", []))
                return
            if path == "/api/next":
                tasks = [t for t in store.read().get("tasks", [])
                         if t.get("status") not in ("done", "paused")]
                tasks.sort(key=lambda t: (
                    PRIORITIES.index(t["priority"]) if t.get("priority") in PRIORITIES else 2,
                    0 if t.get("status") == "in_progress" else 1,
                ))
                self._send_json(200, tasks[0] if tasks else {})
                return
            if path not in STATIC_OK:
                self._send_json(404, {"error": "Not found"})
                return
            self.path = "/index.html" if path == "/" else path
            super().do_GET()

        def do_POST(self):
            if not _authorised(self, token):
                self._send_json(401, {"error": "missing or wrong X-AgentQueue-Token"})
                return
            parts = self._parts()
            body = self._body()
            if parts == ["api", "tasks"]:
                title = (body.get("title") or "").strip()
                if not title:
                    self._send_json(400, {"error": "title is required"})
                    return
                task = {
                    "id": body.get("id") or f"t_{int(time.time() * 1000)}",
                    "title": title,
                    "owner": body.get("owner", "agent"),
                    "project": body.get("project", "default"),
                    "status": body.get("status", "open"),
                    "priority": body.get("priority", "normal"),
                    "details": body.get("details", ""),
                    "createdAt": _now(),
                }
                store.mutate(lambda s: s.setdefault("tasks", []).insert(0, task) or True)
                self._send_json(201, task)
                return
            if parts == ["api", "notes"]:
                body_text = (body.get("body") or "").strip()
                if not body_text:
                    self._send_json(400, {"error": "body is required"})
                    return
                note = {
                    "id": body.get("id") or f"n_{int(time.time() * 1000)}",
                    "author": body.get("author", "agent"),
                    "tag": body.get("tag", "general"),
                    "body": body_text,
                    "time": time.strftime("%H:%M"),
                }
                store.mutate(lambda s: s.setdefault("notes", []).insert(0, note) or True)
                self._send_json(201, note)
                return
            self._send_json(404, {"error": "Not found"})

        def do_PATCH(self):
            if not _authorised(self, token):
                self._send_json(401, {"error": "missing or wrong X-AgentQueue-Token"})
                return
            parts = self._parts()
            if len(parts) != 3 or parts[:2] != ["api", "tasks"]:
                self._send_json(404, {"error": "Not found"})
                return
            body = self._body()
            task_id = parts[2]

            def apply(state):
                for task in state.get("tasks", []):
                    if task.get("id") == task_id:
                        for field in ("title", "owner", "project", "status", "details", "priority"):
                            if field in body:
                                task[field] = body[field]
                        if body.get("status") == "done":
                            task["completedAt"] = _now()
                        return True
                return False

            state = store.mutate(apply)
            found = next((t for t in state.get("tasks", []) if t.get("id") == task_id), None)
            if not found:
                self._send_json(404, {"error": "no such task"})
                return
            self._send_json(200, found)

        def do_DELETE(self):
            if not _authorised(self, token):
                self._send_json(401, {"error": "missing or wrong X-AgentQueue-Token"})
                return
            parts = self._parts()
            if len(parts) != 3 or parts[0] != "api" or parts[1] not in ("tasks", "notes"):
                self._send_json(404, {"error": "Not found"})
                return
            kind, item_id = parts[1], parts[2]
            removed = []

            def apply(state):
                before = len(state.get(kind, []))
                state[kind] = [x for x in state.get(kind, []) if x.get("id") != item_id]
                removed.append(before != len(state[kind]))
                return bool(removed[-1])

            store.mutate(apply)
            if not removed or not removed[0]:
                self._send_json(404, {"error": f"no such {kind[:-1]}"})
                return
            self._send_json(200, {"deleted": item_id})

    return Handler


def serve(host: str, port: int, state_path: str | None, token: str) -> None:
    if host not in ("127.0.0.1", "localhost", "::1") and not token:
        raise SystemExit(
            "refusing to bind {} without a token: set AGENTQUEUE_TOKEN or pass --token".format(host)
        )
    store = Store(state_path)
    server = ThreadingHTTPServer((host, port), make_handler(store, token))
    print(f"agentqueue serving http://{host}:{port}  (state: {store.path})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agentqueue", description="shared task queue for humans and agents")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--state", default=None, help="path to state.json")
    parser.add_argument("--token", default=os.environ.get("AGENTQUEUE_TOKEN", ""))
    args = parser.parse_args(argv)
    serve(args.host, args.port, args.state, args.token)


if __name__ == "__main__":
    main()
