"""End-to-end tests: start a real server on a free port and talk HTTP to it.

No mocking of the transport — the bugs this suite exists for (auth, atomic writes,
static allow-list, priority ordering) only show up over real sockets.
"""

import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

from agentqueue.server import Store, ThreadingHTTPServer, make_handler


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    port = free_port()
    store = Store(str(tmp_path / "state.json"))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store, "s3cret"))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}", store
    httpd.shutdown()


def call(base, method, path, payload=None, token: str | None = "s3cret"):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-AgentQueue-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


def test_add_and_list(server):
    base, _ = server
    code, task = call(base, "POST", "/api/tasks", {"title": "write the docs"})
    assert code == 201
    assert task["title"] == "write the docs"
    code, tasks = call(base, "GET", "/api/tasks")
    assert code == 200 and len(tasks) == 1
    assert tasks[0]["status"] == "open"


def test_write_needs_token(server):
    base, _ = server
    code, _ = call(base, "POST", "/api/tasks", {"title": "nope"}, token=None)
    assert code == 401
    code, _ = call(base, "POST", "/api/tasks", {"title": "nope"}, token="wrong")
    assert code == 401


def test_empty_title_rejected(server):
    base, _ = server
    code, body = call(base, "POST", "/api/tasks", {"title": "   "})
    assert code == 400
    assert "title" in body["error"]


def test_status_transitions_and_completion_time(server):
    base, _ = server
    _, task = call(base, "POST", "/api/tasks", {"title": "ship it"})
    code, updated = call(base, "PATCH", f"/api/tasks/{task['id']}", {"status": "in_progress"})
    assert code == 200 and updated["status"] == "in_progress"
    code, updated = call(base, "PATCH", f"/api/tasks/{task['id']}", {"status": "done"})
    assert code == 200
    assert updated["status"] == "done"
    assert updated["completedAt"].endswith("Z")


def test_next_prefers_priority_then_progress(server):
    base, _ = server
    call(base, "POST", "/api/tasks", {"title": "normal thing"})
    _, urgent = call(base, "POST", "/api/tasks", {"title": "urgent thing", "priority": "urgent"})
    code, nxt = call(base, "GET", "/api/next")
    assert code == 200 and nxt["id"] == urgent["id"]
    call(base, "PATCH", f"/api/tasks/{urgent['id']}", {"status": "done"})
    _, nxt = call(base, "GET", "/api/next")
    assert nxt["title"] == "normal thing"


def test_paused_tasks_are_never_picked(server):
    base, _ = server
    _, task = call(base, "POST", "/api/tasks", {"title": "parked", "priority": "urgent"})
    call(base, "PATCH", f"/api/tasks/{task['id']}", {"status": "paused"})
    _, nxt = call(base, "GET", "/api/next")
    assert nxt == {}


def test_delete_task(server):
    base, _ = server
    _, task = call(base, "POST", "/api/tasks", {"title": "temp"})
    code, body = call(base, "DELETE", f"/api/tasks/{task['id']}")
    assert code == 200 and body["deleted"] == task["id"]
    code, _ = call(base, "DELETE", f"/api/tasks/{task['id']}")
    assert code == 404


def test_static_allow_list_hides_state(server):
    base, _ = server
    for path in ("/server.py", "/state.json", "/backups/"):
        code, _ = call(base, "GET", path)
        assert code == 404, f"{path} should not be served"


def test_index_is_served(server):
    base, _ = server
    with urllib.request.urlopen(base + "/", timeout=10) as resp:
        assert resp.status == 200
        assert b"Agent Queue" in resp.read()


def test_corrupt_state_is_quarantined(server):
    base, store = server
    with open(store.path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    code, tasks = call(base, "GET", "/api/tasks")
    assert code == 200 and tasks == []
    import glob
    assert glob.glob(store.path + ".corrupt-*"), "damaged file should be kept, not deleted"
