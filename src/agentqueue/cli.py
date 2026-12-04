"""CLI: the half an agent uses. Every command speaks to the running server."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = os.environ.get("AGENTQUEUE_URL", "http://127.0.0.1:8787")
TOKEN = os.environ.get("AGENTQUEUE_TOKEN", "")


def _call(base, method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if TOKEN:
        req.add_header("X-AgentQueue-Token", TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def cmd_add(args):
    status, body = _call(args.base, "POST", "/api/tasks", {
        "title": args.title,
        "priority": args.priority,
        "details": args.details or "",
        "project": args.project,
    })
    print(body if isinstance(body, str) else f"added {body['id']}: {body['title']}")


def cmd_list(args):
    _, tasks = _call(args.base, "GET", "/api/tasks")
    if not isinstance(tasks, list):
        print(tasks)
        return
    pri = {"urgent": 0, "important": 1, "normal": 2}
    st = {"in_progress": 0, "open": 1, "paused": 2, "done": 3}
    tasks.sort(key=lambda t: (t.get("status") == "done",
                              pri.get(t.get("priority", "normal"), 2),
                              st.get(t.get("status"), 3)))
    for task in tasks:
        if args.open and task.get("status") == "done":
            continue
        print(f"{task['status']:<12} {task.get('priority','normal'):<10} {task['id']:<18} {task['title'][:60]}")


def cmd_next(args):
    _, task = _call(args.base, "GET", "/api/next")
    if not isinstance(task, dict) or not task:
        print("queue empty")
        return
    if args.claim:
        _call(args.base, "PATCH", f"/api/tasks/{task['id']}", {"status": "in_progress"})
    print(json.dumps(task, indent=2))


def cmd_done(args):
    payload = {"status": "done"}
    if args.note:
        payload["details"] = args.note
    _, body = _call(args.base, "PATCH", f"/api/tasks/{args.id}", payload)
    print(body if isinstance(body, str) else f"done {body['id']}")
    if args.note:
        _call(args.base, "POST", "/api/notes", {"body": args.note, "tag": "result"})


def cmd_set(args):
    _, body = _call(args.base, "PATCH", f"/api/tasks/{args.id}", {"status": args.status})
    print(body if isinstance(body, str) else f"{body['id']} -> {body['status']}")


def cmd_rm(args):
    _, body = _call(args.base, "DELETE", f"/api/tasks/{args.id}")
    print(body if isinstance(body, str) else f"deleted {args.id}")


def cmd_notes(args):
    _, notes = _call(args.base, "GET", "/api/notes")
    for note in (notes if isinstance(notes, list) else []):
        print(f"[{note.get('time','')}] {note.get('author','')}: {note.get('body','')[:100]}")


def cmd_note(args):
    _, body = _call(args.base, "POST", "/api/notes", {"body": args.text, "tag": args.tag})
    print(body if isinstance(body, str) else f"noted {body['id']}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agentqueue", description="shared task queue for humans and agents")
    # --base is accepted before or after the subcommand
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--base", default=None, help="server URL")
    parser.add_argument("--base", default=None, help="server URL")
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("serve", help="run the HTTP server and phone UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--state", default=None)
    p.add_argument("--token", default=os.environ.get("AGENTQUEUE_TOKEN", ""))
    p.set_defaults(func=lambda a: __import__("agentqueue.server", fromlist=["serve"]).serve(a.host, a.port, a.state, a.token))

    p = sub.add_parser("add", help="add a task")
    p.add_argument("title")
    p.add_argument("--priority", choices=["urgent", "important", "normal"], default="normal")
    p.add_argument("--project", default="default")
    p.add_argument("--details", default="")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="list tasks")
    p.add_argument("--open", action="store_true", help="hide finished tasks")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("next", help="show (and optionally claim) the top task")
    p.add_argument("--claim", action="store_true")
    p.set_defaults(func=cmd_next)

    p = sub.add_parser("done", help="mark a task finished, optionally with a note")
    p.add_argument("id")
    p.add_argument("-m", "--note", default="")
    p.set_defaults(func=cmd_done)

    p = sub.add_parser("set", help="set a task status")
    p.add_argument("id")
    p.add_argument("status", choices=["open", "in_progress", "paused", "done"])
    p.set_defaults(func=cmd_set)

    p = sub.add_parser("rm", help="delete a task")
    p.add_argument("id")
    p.set_defaults(func=cmd_rm)

    p = sub.add_parser("notes", help="list notes")
    p.set_defaults(func=cmd_notes)

    p = sub.add_parser("note", help="add a note")
    p.add_argument("text")
    p.add_argument("--tag", default="general")
    p.set_defaults(func=cmd_note)

    for action in sub.choices.values():
        action.add_argument("--base", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    args = parser.parse_args(argv)
    args.base = getattr(args, "base", None) or DEFAULT_BASE
    if not getattr(args, "cmd", None):
        # bare `agentqueue` (or with --port) starts the server
        from agentqueue.server import main as serve_main
        return serve_main(argv)
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
