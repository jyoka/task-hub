#!/usr/bin/env python3
"""Compare bin/task (Python) and task-rs (Rust) on the same local files, without GitHub.

Builds a throwaway HOME with a config and a fresh board cache of N fake cards, checks that both print the same
lines, then measures each command's time and peak memory, and the resident memory of `list --watch`.

    python3 rust/bench.py [--cards 12,100,1000] [--runs 20]

Never touches your real board, config or state: everything lives in a temporary directory.
"""
import argparse
import hashlib
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = [sys.executable, str(ROOT / "bin" / "task")]
RS = [str(ROOT / "rust" / "target" / "release" / "task-rs")]
STATUSES = ["Backlog", "Ready", "In Progress", "In review", "Blocked"]
TEXT_FIELDS = ["Target repo", "Agent", "Base branch"]
REVIEWS = ["pass", "needs changes", "blocked"]
REASONS = ["needs a key", "設計を決めてください: " + "長い理由" * 30, "first line\nsecond\tline",
           "not enough balance on openai ([balance] openai exited 1)",
           'could not start: agent "kiro" is not ready: `kiro-cli whoami` exited 1: Not logged in']
TITLES = ["Fix login", "設計: ボードをつなぐ", 'Quote "this", and: that', "#12 first", "true", "123", " padded ",
          "[runner] parallel", "Add tab E2E note"]


def fake_items(n):
    rng = random.Random(n)
    items = []
    for i in range(1, n + 1):
        blockers = [{"number": b, "title": f"task {b}", "state": rng.choice(["OPEN", "CLOSED"]),
                     "stateReason": rng.choice([None, "COMPLETED", "NOT_PLANNED"]),
                     "repository": {"nameWithOwner": rng.choice(["me/tasks", "other/repo"])}}
                    for b in rng.sample(range(1, n + 1), k=min(n, rng.choice([0, 0, 1, 2])))]
        body = "### Goal\n\nDo it.\n\n### Ready conditions\n\n" + " ".join(
            f"- #{rng.randint(1, n)} gives the API" for _ in range(rng.choice([0, 1, 2]))) + (
            f"\n- #{i % n + 1}, then #{i % n + 1} again\n- #{i % n + 1}" if i % 10 == 0 else "") + "\n\nsee a/b#9\n" + (
            "\nReadiness: require\n" if i % 3 == 0 else "\nPre-start check: require\n" if i % 3 == 1 else "")
        items.append({
            "id": f"PVTI_{i}", "updatedAt": f"2026-10-{rng.randint(1, 11):02d}T{rng.randint(0, 23):02d}:00:00Z",
            "content": {"number": i, "title": f"{rng.choice(TITLES)} {i}" if i % 3 else rng.choice(TITLES),
                        "url": f"https://github.com/me/tasks/issues/{i}", "body": body * rng.randint(1, 20),
                        "state": "OPEN", "repository": {"nameWithOwner": "me/tasks" if i % 17 else "me/other"},
                        "blockedBy": {"nodes": blockers}},
            "status": {"name": rng.choice(STATUSES)}, "repo": {"text": rng.choice(["me/app", "me/web", ""])},
            "agent": rng.choice([None, {"text": "claude"}, {"text": "codex"}]), "base": None,
            "review": {"name": REVIEWS[i % 3]} if i % 4 else None})
    return items


def fake_readiness(items):
    """The verdicts bin/task last read of the cards: each kind, some given to an earlier Goal, some cards not read."""
    cards = {}
    for i, item in enumerate(items):
        if i % 6:
            goal = item["content"]["body"].strip() if i % 5 else "an earlier Goal"
            cards[str(i + 1)] = {"read": "", "research": i % 6 == 5, "verdict": ["", "GO", "NO-GO", "blocked"][i % 4],
                                 "hash": hashlib.sha256(goal.encode()).hexdigest()[:16]}
    return {"key": ["me", "7", "me/tasks"], "cards": cards}


def make_home(tmp, n, items):
    home = Path(tmp) / f"home-{n}"
    (home / ".config" / "task-hub").mkdir(parents=True)
    (home / ".config" / "task-hub" / "config.ini").write_text(
        "[board]\nproject = me/7  ; the test board\nissues = me/tasks\n[autopilot]\nrepos = me/app\n")
    st = home / ".local" / "state" / "task-hub"
    (st / "runs").mkdir(parents=True)
    # a run that is still going on this machine: our own pid stands in for `task _run`, so ps finds no `_run`
    (st / "runs" / "2.json").write_text(json.dumps({"stage": "review", "pid": os.getpid()}))
    (st / "runs" / "3.json").write_text(json.dumps({"stage": "agent", "started": time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
    events = [{"time": "2026-10-11T00:00:00Z", "id": str(i), "title": f"task {i}", "repo": "me/app",
               "event": random.Random(i).choice(["In review", "Blocked", "Done", "replan"]),
               **({"reason": REASONS[i // 4 % len(REASONS)]} if i % 4 == 0 else {}),
               **({"pr": f"https://x/{i}"} if i % 5 == 0 else {}),
               **({"digest": {"verdict": REVIEWS[i % 3], "findings": "2 blocking, 1 minor (a.py)",
                              "reason": "from the digest"}} if i % 2 else {})}
              for i in range(200)]
    for i, e in enumerate(events):  # card 4 on: the newest event is mostly the column the card is in
        if 3 < i <= n and i % 4:
            e["event"] = items[i - 1]["status"]["name"]
    (st / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
    (st / "readiness.json").write_text(json.dumps(fake_readiness(items)))
    return home, st


# what bin/task's board() saves of the Project: every key it writes
BOARD = {"owner": "me", "number": "7", "issues": "me/tasks", "id": "PVT_7",
         "url": "https://github.com/users/me/projects/7", "status_field": "F_status",
         "status_options": {s.lower(): f"O_{i}" for i, s in enumerate(STATUSES)},
         "text_fields": {n: f"F_{n}" for n in TEXT_FIELDS}, "names": {n: n for n in ["Status", *TEXT_FIELDS]},
         "readiness": None,
         "review": {"id": "F_review", "type": "SINGLE_SELECT", "name": "Review",
                    "options": {v: f"R_{i}" for i, v in enumerate(REVIEWS)}}}


def refresh(st, items):
    """The Project and its cards read 'just now' (board-meta.json, board-cache.json), so both read them, not GitHub."""
    (st / "board-meta.json").write_text(json.dumps({"key": ["me", "7", "me/tasks"], "at": time.time(),
                                                    "board": BOARD}))
    (st / "board-cache.json").write_text(json.dumps({"key": ["me", "7", "me/tasks"], "fetched_at": time.time(),
                                                     "items": items}, ensure_ascii=False))


def env_for(home):
    return {**os.environ, "HOME": str(home), "TASK_NO_UPDATE_NOTIFIER": "1", "TASK_GH": "/bin/false"}


def printed(cmd, env):
    """What cmd prints. A command that fails is said so, with its error: never taken for a different output."""
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"{' '.join(cmd)} failed (exit {r.returncode}):\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    return r.stdout


def measure(cmd, env, runs):
    """Median seconds and median peak memory (MB) of runs of cmd."""
    times, rss = [], []
    for _ in range(runs):
        began = time.perf_counter()
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _, status, usage = os.wait4(p.pid, 0)
        times.append(time.perf_counter() - began)
        if os.waitstatus_to_exitcode(status) != 0:
            raise SystemExit(f"{cmd} failed")
        rss.append(usage.ru_maxrss / (1 if sys.platform == "darwin" else 1 / 1024) / 1048576)  # bytes on macOS
    return statistics.median(times), statistics.median(rss)


def resident_mb(cmd, env):
    """Resident memory of a `list --watch` after its first draw (the process that would stay running)."""
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    rss = int(subprocess.run(["ps", "-o", "rss=", "-p", str(p.pid)], capture_output=True, text=True).stdout or 0)
    p.kill()
    p.wait()
    return rss / 1024


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cards", default="12,100,1000")
    ap.add_argument("--runs", type=int, default=20)
    a = ap.parse_args()
    if not Path(RS[0]).exists():
        raise SystemExit("build first: (cd rust && cargo build --release)")
    print(f"python: {sys.version.split()[0]} | runs per cell: {a.runs} (median) | no GitHub calls\n")
    print("| cards | command | Python time | Rust time | Python memory | Rust memory |")
    print("|---|---|---|---|---|---|")
    with tempfile.TemporaryDirectory() as tmp:
        for n in (int(c) for c in a.cards.split(",")):
            items = fake_items(n)
            home, st = make_home(tmp, n, items)
            env = env_for(home)
            for args in (["list"], ["events"], ["events", "--only", "Blocked,replan"]):
                refresh(st, items)
                py = printed(PY + args, env)
                rs = printed(RS + args, env)
                if py != rs:
                    (Path(tmp) / "py.txt").write_text(py)
                    (Path(tmp) / "rs.txt").write_text(rs)
                    subprocess.run(["diff", str(Path(tmp) / "py.txt"), str(Path(tmp) / "rs.txt")])
                    raise SystemExit(f"outputs differ for {args} with {n} cards")
                refresh(st, items)
                pt, pm = measure(PY + args, env, a.runs)
                rt, rm = measure(RS + args, env, a.runs)
                print(f"| {n} | {' '.join(args)} | {pt * 1000:.1f} ms | {rt * 1000:.1f} ms | {pm:.1f} MB | {rm:.1f} MB |")
            refresh(st, items)
            watch = ["list", "--watch"]
            print(f"| {n} | list --watch (resident) | | | {resident_mb(PY + watch[:2], env):.1f} MB | "
                  f"{resident_mb(RS + watch, env):.1f} MB |")
    print(f"\nbinary: task-rs {Path(RS[0]).stat().st_size / 1024:.0f} KB; outputs identical in every case")


if __name__ == "__main__":
    main()
