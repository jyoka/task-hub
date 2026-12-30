#!/usr/bin/env python3
"""What starting programs costs on this machine, as JSON: python3 tests/ci/probe.py

The tests are made of thousands of short programs, so these few numbers say how long they take (docs/fast-tests.md).
.github/workflows/macos-fast.yml runs it on GitHub's Mac. It reads and starts nothing but its own files, git and ps.
"""
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def scan_seconds():
    """CPU time of macOS's malware scan so far: a process of its own, so no test's time shows it."""
    r = subprocess.run(["ps", "-ax", "-o", "time=,comm="], capture_output=True, text=True)
    total = 0.0
    for line in r.stdout.splitlines():
        used, _, name = line.strip().partition(" ")
        if os.path.basename(name).lower() in ("xprotectservice", "syspolicyd"):
            total += sum(float(part) * 60 ** i for i, part in enumerate(reversed(used.split(":"))))
    return total


def median_ms(commands):
    times = []
    for command in commands:
        began = time.perf_counter()
        subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
        times.append((time.perf_counter() - began) * 1000)
    return round(statistics.median(times), 1)


def main():
    found = {"machine": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version(),
             "git": shutil.which("git")}
    with tempfile.TemporaryDirectory() as tmp:
        def program(name, text):
            path = Path(tmp) / name
            path.write_text(text)
            path.chmod(0o755)
            return [str(path)]

        subprocess.run(program("first", "#!/bin/sh\n"))
        links = []
        for i in range(20):
            os.link(f"{tmp}/first", f"{tmp}/link{i}")
            links.append([f"{tmp}/link{i}"])
        new = [program(f"new{i}", f"#!/bin/sh\n# {i} {time.time()}\n") for i in range(20)]
        before = scan_seconds()
        found["ms"] = {
            "a new program, its first start": median_ms(new),
            "the same program again": median_ms(new),
            "a hard link to one that ran": median_ms(links),
            "python3": median_ms([[sys.executable, "-c", "pass"]] * 20),
            "bin/task help": median_ms([[str(ROOT / "bin/task"), "help"]] * 10),
            "git rev-parse": median_ms([["git", "-C", str(ROOT), "rev-parse", "HEAD"]] * 20),
            "ps -ax": median_ms([["ps", "-ax", "-o", "pid=,command="]] * 10),
        }
        time.sleep(1)
        found["the scan's CPU for each new program, ms"] = round((scan_seconds() - before) / 20 * 1000)
    print(json.dumps(found, indent=1))


if __name__ == "__main__":
    main()
