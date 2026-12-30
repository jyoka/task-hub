#!/usr/bin/env python3
"""The tests of .github/workflows/macos.yml on this machine: what the merge queue runs when GitHub has no Mac for them
([merge] <repo>.local_ci, docs/operations.md).

python3 tests/ci/local.py [<base>]

Runs the steps of macos.yml that test, with its own commands and in its order, on the commit checked out here:
tests/ci/scope.py decides from <base> (or $TASK_LOCAL_CI_BASE, which the merge queue sets) whether it needs all of them,
only the docs tests, or only task-rs's. It stops at the first step that fails, as the workflow does. A tool that is
missing fails it before anything runs: nothing is installed, and nothing is left out in silence. The exit code is 0 only
when every step passed, and the last line counts the tests: "local-ci: 902 passed, 0 failed, 14 skipped".

It holds tests/run.py's lock like any full run, and writes in this checkout (rust/target, durable/node_modules): use a
worktree of its own, on a path without spaces.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402

# (the step's name in macos.yml, the changes it runs on (scope.py), its folder, its commands). tests/test_ci.py compares
# them with the workflow: a step added, changed or moved there fails it until it is here too
STEPS = (
    ("Rust tests and TUI binary", ("rust", "all"), ".",
     "cargo test --manifest-path rust/Cargo.toml --locked\ncargo build --manifest-path rust/Cargo.toml --locked"),
    ("Durable runner (experiment)", ("all",), "durable", "npm ci --ignore-scripts\nnpm test"),
    ("Full Python suite, including CLI and PTY integration tests", ("all",), ".", "python3 tests/run.py -j 4"),
    ("Docs tests only (the READMEs' command tables, brand, site, media, the docs read by the tests)", ("docs",), ".",
     "names=$(python3 tests/ci/scope.py --tests)\npython3 tests/run.py -j 4 $names"),
    ("Task-rs and docs tests only (tests/test_task_rs.py, and the docs tests above)", ("rust",), ".",
     "names=$(python3 tests/ci/scope.py --tests rust)\npython3 tests/run.py -j 4 $names"),
    ("Kiro board extension", ("all",), "kiro/board-extension", "npm test"),
    ("Python lint", ("rust", "all"), ".", "ruff check --select E9,F63,F7,F82 bin/task bin/task_hub.py tests"),
    ("Whitespace in the diff", ("docs", "rust", "all"), ".", 'git diff --check "$base" HEAD'),
)
# what the steps run, for each kind of change; the workflow sets them up in steps of its own
TOOLS = {"docs": ("git", "python3"), "rust": ("git", "python3", "cargo", "ruff"),
         "all": ("git", "python3", "cargo", "node", "npm", "ruff")}

RUN_PY = re.compile(r"^(\d+) tests, (\d+) failed, (\d+) skipped, ")  # tests/run.py: once, at its end
CARGO = re.compile(r"^test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored")  # once for each test binary
NODE = re.compile(r"^(?:#|ℹ) (pass|fail|skipped) (\d+)$")  # node --test, as TAP or as text


def count(lines):
    """[passed, failed, skipped] of one step, from its output."""
    whole, cargo, node = None, [0, 0, 0], {}
    for line in lines:
        if m := RUN_PY.match(line):
            total, failed, skipped = map(int, m.groups())
            whole = [total - failed - skipped, failed, skipped]
        elif m := CARGO.match(line):
            cargo = [a + int(b) for a, b in zip(cargo, m.groups())]
        elif m := NODE.match(line):
            node[m[1]] = int(m[2])
    return whole or [a + node.get(k, 0) for a, k in zip(cargo, ("pass", "fail", "skipped"))]


def run(command, folder, base):
    """(exit code, output lines) of one step, in the shell of the workflow's `shell: bash`; printed as it comes."""
    p = subprocess.Popen(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", command], cwd=ROOT / folder,
                         env={**os.environ, "base": base}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    lines = []
    for line in p.stdout:
        print(line, end="", flush=True)
        lines.append(line.rstrip("\n"))
    return p.wait(), lines


def git_identity():
    """The workflow gives its machine a git identity for the tests' repositories: here too, but only for this run, and
    only when you have none."""
    if subprocess.run(["git", "config", "user.email"], cwd=ROOT, capture_output=True).returncode:
        os.environ.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "ci",
                           "GIT_CONFIG_KEY_1": "user.email", "GIT_CONFIG_VALUE_1": "ci@example.com"})


def main(argv):
    base = argv[0] if argv else os.environ.get("TASK_LOCAL_CI_BASE") or "origin/main"
    if len(argv) > 1 or base.startswith("-"):
        print("python3 tests/ci/local.py [<base>]", file=sys.stderr)
        return 2
    os.chdir(ROOT)  # scope.py reads the repository it is started in
    os.environ.pop("GITHUB_OUTPUT", None)
    what, why = scope.decide(base)
    print(f"local-ci: {why}", flush=True)
    if missing := [t for t in TOOLS[what] if not shutil.which(t)]:
        print(f"local-ci: not on PATH: {', '.join(missing)}; nothing was tested")
        print("\n".join(f"failed: missing-tool/{t}" for t in missing))  # as tests/run.py names a failed test
        return 1
    git_identity()
    steps, totals = [s for s in STEPS if what in s[1]], [0, 0, 0]
    for n, (name, _when, folder, command) in enumerate(steps, 1):
        print(f"local-ci: step {n} of {len(steps)}: {name}", flush=True)
        code, lines = run(command, folder, base)
        found = count(lines)
        totals = [a + b for a, b in zip(totals, found)]
        if code:
            print(f"local-ci: step failed (exit {code}): {name}; {len(steps) - n} step(s) after it did not run")
            if not found[1]:  # no failed test to name: the step itself
                print("failed: step/" + re.sub(r"\W+", "-", name.split(" (")[0]))
            break
    print("local-ci: {} passed, {} failed, {} skipped".format(*totals))
    return 1 if code else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
