# agentqueue

A shared task queue between **you and your coding agent** — one JSON file, one tiny
HTTP server, and a phone-sized web UI.

You type a task. Your agent asks "what's next?", claims it, does the work, and posts
the result. Nothing else in the loop.

<p align="center"><img src="docs/screenshot.png" width="320" alt="agentqueue on a phone"></p>

```text
you  →  http://box:8787        add "fix the login redirect", mark it urgent
agent →  agentqueue next --claim
agent →  …works…
agent →  agentqueue done t_1796368338447 -m "fixed in 4b21c; test added"
```

## Why this exists

Agent CLIs are good at doing one thing when told. They are bad at being *told later* —
you think of a task while away from the keyboard, and there is nowhere to put it.
Chat history is not a queue: no state, no ordering, no "what am I in the middle of".

`agentqueue` is the smallest thing that fixes that: a queue the human writes to from a
phone browser, and the agent reads from a shell. It deliberately has no database, no
scheduler, no model calls, and no opinions about how the agent does the work.

## Install

```bash
pip install agentqueue
```

Or straight from the repo:

```bash
git clone https://github.com/demongroker/agentqueue
cd agentqueue && pip install -e .
```

## Run

```bash
agentqueue --port 8787                       # http://127.0.0.1:8787
AGENTQUEUE_TOKEN=$(openssl rand -hex 16) agentqueue --host 0.0.0.0 --port 8787
```

Put it behind Tailscale or an SSH tunnel and open it on your phone. The page is
built for a thumb: one `＋ New task` button, four actions per row.

State lives in `~/.agentqueue/state.json` (override with `--state` or
`AGENTQUEUE_STATE`) and is backed up once a day to `~/.agentqueue/backups/`.

## CLI

| command | what it does |
|---|---|
| `agentqueue add "title" --priority urgent` | add a task |
| `agentqueue list --open` | list open tasks |
| `agentqueue next --claim` | show the top task and set it `in_progress` |
| `agentqueue done <id> -m "note"` | mark done and post the result as a note |
| `agentqueue set <id> paused` | open / in_progress / paused / done |
| `agentqueue rm <id>` | delete a task |
| `agentqueue note "text"` | post a note |
| `agentqueue notes` | list notes |

`next` picks by **priority first** (urgent → important → normal), then
`in_progress` before `open`, so a half-finished task is resumed rather than bypassed.
**Paused tasks are never picked** — they stay visible and out of the way.

## HTTP API

Reads are open. Writes need `X-AgentQueue-Token` when a token is configured.

| method | path | purpose |
|---|---|---|
| GET | `/api/state` | `{updatedAt, tasks, notes}` |
| GET | `/api/tasks` · `/api/notes` | the two lists |
| GET | `/api/next` | top task by the same ordering rule |
| POST | `/api/tasks` | `{title, priority?, project?, details?}` → 201 |
| POST | `/api/notes` | `{body, author?, tag?}` → 201 |
| PATCH | `/api/tasks/<id>` | any of `title owner project status details priority` |
| DELETE | `/api/tasks/<id>` · `/api/notes/<id>` | remove one item |
| PUT | `/api/state` | replace the whole state (import / restore) |

## Design notes

- **Writes are atomic.** Temp file plus `os.replace`, serialised by a lock; the HTTP
  server is threaded, and two concurrent read-modify-write cycles otherwise lose one.
- **A damaged state file is quarantined, not fatal.** It is renamed `.corrupt-<epoch>`
  and the server starts clean instead of refusing to boot.
- **Static serving is an allow-list of two paths.** Serving the directory was the bug
  in this project's first version: it exposed the state file and the auth token.
- **Binding to a non-loopback address without a token is refused** at startup, so a
  mistake in a systemd unit can't quietly publish your queue to the LAN.

## Tests

```bash
pip install -e . pytest
pytest -q          # 10 tests: auth, ordering, atomicity, allow-list, corruption
```

The suite starts a real server on a free port and speaks HTTP to it — the failures it
exists for (401s, static leaks, priority order) don't happen in unit-level mocks.

## Licence

MIT.
