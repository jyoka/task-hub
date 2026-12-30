#!/usr/bin/env python3
"""The same tests as tests/run.py, faster: python3 tests/fast.py [-j N] [--shard i/n] [--seed S] [--repeat K] [name ...]

Not one check is changed or left out: the tests are the ones in tests/test_*.py, each in its own process with its own
HOME, against the real bin/task, git, processes, locks, signals and terminals. What it saves is the cost of starting
programs, which was nearly all of the CPU time (docs/fast-tests.md has the measurements):

- a test is forked from a Python that has already read the test files, instead of starting one (64 ms -> 3 ms)
- the fake gh, herdr, Rex, osascript, ... are run by a warm Python (fast_zygote.py) behind a small C program
  (fast_stub.c), which is the process bin/task sees. So is `bin/task` where a test runs it to its end and reads what it
  printed
- what stays a real start: the runs and the watch bin/task starts, and the fake agents, because the tests kill them, look
  at their groups and sessions, and read them in ps
- git is called without macOS's xcrun in front of it, and the empty project repo each test begins with is a copy

Whatever it cannot carry over exactly it starts the old way. Without a C compiler it says so and starts the fakes the old
way too. On Windows there is no fork: use tests/run.py.

Without a name it runs all the tests, and waits while another full run (run.py's too) goes on on this machine.

-j         how many tests at once (default: 2, as run.py, for a person's machine)
--shard    part i of n (from 1), for several machines: every test is in exactly one part
--without  leave out the tests whose id contains this (may be repeated), for the machine that runs them instead
--limit    how many seconds one test may take
--check    add up the --json files of several machines instead of running: fails unless every test ran exactly once, as
           often as the others, and none was skipped for a reason --may-skip does not match
--seed     shuffle the order with this seed, to find tests that depend on it
--repeat   run the chosen tests this many times
--json     also write each test's result and time to this file
"""
import argparse
import collections
import contextlib
import ctypes
import gc
import hashlib
import itertools
import json
import os
import random
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import types
import unittest
from pathlib import Path

import run as slow  # tests/run.py: its lock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
BIN = ROOT / "bin" / "task"
TASK_HUB = ROOT / "bin" / "task_hub.py"
STUB = TESTS / "fast_stub.c"
ZYGOTE = TESTS / "fast_zygote.py"
JOBS = 2
TEST_SECONDS = 300  # a test still going after this is stopped, and has failed
# About how much a test weighs, by the start of its id (else 1): the heavy ones begin first, and --shard shares them
# out. A wrong number costs time, never a test. From macOS CI's log of 2026-12-30 (run 52675523006)
WEIGHTS = {"test_install.InstallTest.test_slack_triage_key_": 50, "test_install.InstallTest.": 12,
           "test_task_rs.": 4, "test_bench.": 6}
SHEBANGS = ("#!/usr/bin/env python3\n", f"#!{sys.executable}\n")
# The fakes the warm Pythons run, by test file. Not the agents, reviewers and the like: the tests stop them, and look at
# their process groups and at ps
SERVED = {"test_task": ("FAKE_GH", "FAKE_HERDR", "FAKE_REX", "FAKE_OSASCRIPT", "FAKE_LAUNCHCTL", "FAKE_IDE",
                        "FAKE_IDE_CLI", "FAKE_TRANSCRIPT")}


# --- the warm Pythons ---

class Zygotes:
    """The warm Pythons (fast_zygote.py), each started by itself, on the sockets <path>0, <path>1, ..."""

    def __init__(self, folder, count):
        self.path, self.count = f"{folder}/zygote", count
        env = {k: v for k, v in os.environ.items() if k != "PYTHONHASHSEED"}
        self.going = [subprocess.Popen([sys.executable, str(ZYGOTE), f"{self.path}{i}", str(TASK_HUB)], env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL) for i in range(count)]
        end = time.time() + 30
        while not all(os.path.exists(f"{self.path}{i}") for i in range(count)):
            if time.time() > end or any(p.poll() is not None for p in self.going):
                self.stop()
                sys.exit("fast_zygote.py did not start")
            time.sleep(0.005)

    def stop(self):
        while self.going:
            p = self.going.pop()
            p.terminate()
            p.wait()


def ask(path, argv, env, cwd, stdin):
    """What `subprocess.run(argv, capture_output=True)` returns, from a warm Python: (code, stdout, stderr)."""
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    conn = socket.socket(socket.AF_UNIX)
    try:
        conn.connect(path)
        words = [os.fsencode(cwd), *map(os.fsencode, argv), *(os.fsencode(k) + b"=" + os.fsencode(v) for k, v in env.items())]
        body = b"".join(w + b"\0" for w in words)
        socket.send_fds(conn, [struct.pack("=II", len(body), len(argv))], [stdin, out_w, err_w])
        conn.sendall(body)
    finally:
        os.close(out_w)
        os.close(err_w)
    # to their end, as subprocess.run reads them: a background process that keeps one open is waited for here too
    texts = {out_r: bytearray(), err_r: bytearray()}
    waiting = [out_r, err_r]
    while waiting:
        for fd in select.select(waiting, [], [])[0]:
            part = os.read(fd, 1 << 16)
            texts[fd] += part
            if not part:
                waiting.remove(fd)
                os.close(fd)
    code = conn.recv(4, socket.MSG_WAITALL)
    conn.close()
    return struct.unpack("=i", code)[0] if len(code) == 4 else -signal.SIGKILL, bytes(texts[out_r]), bytes(texts[err_r])


# --- in the process of one test ---

def served_run(real, path, count):
    """subprocess.run for the tests: `bin/task ...` run to its end with its output captured goes to the warm Python.
    Everything else (Popen, a terminal, input, a time limit, a session of its own) is the real one. The warm Pythons take
    turns, so two commands of a test have different hash seeds, as two real ones do."""
    turn = itertools.count()
    locale = {k: os.environ.get(k, "") for k in ("LANG", "LC_ALL", "LC_CTYPE")}
    known = {"env", "capture_output", "text", "stdin", "cwd", "encoding", "check"}

    def run(*args, **kw):
        cmd = args[0] if args else None
        if (len(args) != 1 or not isinstance(cmd, list) or not cmd or cmd[0] != str(BIN) or not kw.get("capture_output")
                or set(kw) - known or kw.get("stdin", subprocess.DEVNULL) != subprocess.DEVNULL
                or kw.get("encoding", "utf-8") != "utf-8"):
            return real(*args, **kw)
        env = dict(os.environ if kw.get("env") is None else kw["env"])
        # a bin/task that does not start (no x, another first line, no python3 on PATH) must fail as it does for people
        python = shutil.which("python3", path=env.get("PATH", ""))
        if not python or os.path.realpath(python) != os.path.realpath(sys.executable) or not os.access(BIN, os.X_OK):
            return real(*args, **kw)
        with BIN.open("rb") as f:
            if f.readline() != b"#!/usr/bin/env python3\n":
                return real(*args, **kw)
        if any(k.startswith("PYTHON") for k in env) or any(env.get(k, "") != v for k, v in locale.items()):
            return real(*args, **kw)
        with open(os.devnull) as null:
            code, out, err = ask(f"{path}{next(turn) % count}", [os.fspath(a) for a in cmd], env, os.fspath(kw.get("cwd") or os.getcwd()), null.fileno())
        if kw.get("text") or kw.get("encoding"):
            out, err = (t.decode().replace("\r\n", "\n").replace("\r", "\n") for t in (out, err))
        done = subprocess.CompletedProcess(cmd, code, out, err)
        if kw.get("check"):
            done.check_returncode()
        return done
    return run


class Programs:
    """The programs the tests write (their fakes, "#!..."), each text written once for the whole run and hard-linked
    where a test wants it. macOS scans a new program for malware when it first starts (XProtect, about 150 ms of CPU in
    a process of its own, one at a time), and a test writes about ten; a link to a scanned file starts at once.

    A link shares its contents, so a test that writes over one, or takes its x away, gets a file of its own first.
    changed() finds one that was written over in some other way: that fails the run."""
    MODE = 0o755

    def __init__(self, folder):
        self.folder = Path(folder) / "programs"
        self.folder.mkdir()
        self.write_text, self.write_bytes, self.chmod = Path.write_text, Path.write_bytes, os.chmod

    def link(self, path, text):
        kept = self.folder / hashlib.sha256(text.encode()).hexdigest()
        if not kept.exists():
            mine = kept.with_name(f"{kept.name}.{os.getpid()}")
            self.write_text(mine, text, encoding="utf-8")
            self.chmod(mine, self.MODE)
            with contextlib.suppress(FileExistsError):  # another test was first: its file stays, others link to it
                os.link(mine, kept)
            os.unlink(mine)
        path.unlink(missing_ok=True)
        os.link(kept, path)

    def shared(self, path):
        try:
            found = os.lstat(path)
        except (OSError, TypeError, ValueError):
            return False
        if not stat.S_ISREG(found.st_mode) or found.st_nlink < 2:
            return False
        with os.scandir(self.folder) as kept:
            return any(k.inode() == found.st_ino for k in kept)

    def own(self, path):
        """A copy in the link's place."""
        text = Path(path).read_bytes()
        os.unlink(path)
        self.write_bytes(Path(path), text)
        self.chmod(path, self.MODE)

    def install(self):
        def write_text(path, data, *args, **kw):
            made = not path.exists()
            if not made and self.shared(path):
                self.own(path)
            # only a file that is not there yet: one that is keeps its mode, its links and what it is a link to. A
            # program is made with chmod 755 right after: until then it has its x already, which no test looks at
            if made and isinstance(data, str) and data.startswith("#!") and not args and not kw and "\r" not in data:
                try:
                    self.link(path, data)
                    return len(data)
                except OSError:
                    pass  # another disk, no such folder: the real one says what is wrong
            return self.write_text(path, data, *args, **kw)

        def write_bytes(path, data):
            if self.shared(path):
                self.own(path)
            return self.write_bytes(path, data)

        def chmod(path, mode, **kw):
            if mode != self.MODE and self.shared(path):
                self.own(path)
            return self.chmod(path, mode, **kw)

        Path.write_text, Path.write_bytes, os.chmod = write_text, write_bytes, chmod
        Path.chmod = lambda path, mode, **kw: os.chmod(path, mode, **kw)

    def changed(self):
        return [f.name for f in self.folder.iterdir()
                if "." not in f.name and (hashlib.sha256(f.read_bytes()).hexdigest() != f.name
                                          or stat.S_IMODE(f.stat().st_mode) != self.MODE)]


class Processes:
    """`ps -ax -o pid=,command=` without starting ps, which reads every process on the machine (40 ms of CPU on a Mac in
    use, at least three times after each test)."""

    def __init__(self):
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.room = ctypes.create_string_buffer(1 << 20)  # as long as macOS lets a command line be

    def pids(self):
        if sys.platform != "darwin":
            return [int(name) for name in os.listdir("/proc") if name.isdigit()]
        n = self.libc.proc_listallpids(None, 0) + 64
        found = (ctypes.c_int * n)()
        return found[:max(self.libc.proc_listallpids(found, ctypes.sizeof(found)), 0)]

    def command(self, pid):
        """argv joined, or "" for a process that is gone, a zombie or someone else's"""
        if sys.platform != "darwin":
            try:
                return Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                return ""
        size = ctypes.c_size_t(len(self.room))
        if self.libc.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, self.room, ctypes.byref(size), None, 0):  # KERN_PROCARGS2
            return ""
        raw = self.room[:size.value]
        count = struct.unpack("=i", raw[:4])[0]
        rest = raw[4:].split(b"\0", 1)[-1].lstrip(b"\0")
        return b" ".join(rest.split(b"\0")[:count]).decode(errors="replace")

    def naming(self, text):
        return [(pid, c) for pid in self.pids() if pid > 0 and text in (c := self.command(pid))]


def stop_notifiers(processes, sleep=time.sleep):
    """TaskTest.stop_notifiers, with the process list read directly. The same rule: three looks with nothing left."""
    def stop(self):
        quiet, left = 0, []
        for _ in range(100):
            left = [pid for pid, _ in processes.naming(str(self.root)) if pid != os.getpid()]
            quiet = 0 if left else quiet + 1
            if quiet >= 3:
                return
            for pid in left:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            sleep(0.05)
        self.fail(f"processes still using {self.root}: {left}")
    return stop


def copied_origin(real, template):
    """TaskTest.origin: a copy of the repo that the real one made once."""
    def origin(self, repo):
        bare = self.root / "origins" / f"{repo}.git"
        if bare.exists():
            return real(self, repo)
        bare.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform != "darwin" or ctypes.CDLL(None).clonefile(os.fsencode(template), os.fsencode(bare), 0):
            shutil.copytree(template, bare, symlinks=True)
    return origin


def serve_modules(path, count, stub, template):
    """Point the test file at the warm Pythons. In its nursery, before it forks the tests."""
    for name, fakes in SERVED.items():
        module = sys.modules.get(name)
        for fake in fakes if module and stub else ():
            text = getattr(module, fake)
            for line in SHEBANGS:
                if text.startswith(line):
                    setattr(module, fake, f"#!{stub}\n" + text[len(line):])
    subprocess.run = served_run(subprocess.run, path, count)
    board = getattr(sys.modules.get("test_task"), "TaskTest", None)
    if board:
        board.origin = copied_origin(board.origin, template)
        if sys.platform in ("darwin", "linux"):
            board.stop_notifiers = stop_notifiers(Processes())


def one(test):
    """Run one test in this process, and how it went."""
    result = unittest.TestResult()
    began = time.time()
    try:
        unittest.TestSuite([test]).run(result)
    except BaseException:
        result.errors.append((test, traceback.format_exc()))
    texts = [t for _, t in result.errors + result.failures]
    if result.unexpectedSuccesses:
        texts.append("unexpected success")
    if not result.testsRun and not result.skipped and not texts:
        texts.append("the test did not run")
    return {"failed": texts, "skipped": [why for _, why in result.skipped], "seconds": time.time() - began}


class Nursery:
    """The process of one test file. It reads that file alone, as `python -m unittest` of one test does (a module another
    file imports would hide a missing import), and forks one process for each test it is asked for."""

    def __init__(self, file, folder, ready, others):
        """ready(): called in it once the file is read. others: the nurseries started before it"""
        self.folder = folder
        self.asks, asks = os.pipe()
        told, self.tells = os.pipe()
        self.pid = os.fork()
        if not self.pid:
            code = 1
            try:
                os.close(asks)
                os.close(told)
                for other in others:  # held here too, their pipes would never end
                    os.close(other.asks)
                    other.told.close()
                self.serve(file, ready)
                code = 0
            except BaseException:
                traceback.print_exc()
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(code)
        os.close(self.asks)
        os.close(self.tells)
        self.asks, self.told = asks, os.fdopen(told, "rb", buffering=0)
        self.rest = b""

    def tell(self, *what):
        os.write(self.tells, json.dumps(what).encode() + b"\n")

    def serve(self, file, ready):
        tests = {t.id(): t for t in tests_of(unittest.defaultTestLoader.discover(str(TESTS), pattern=file))}
        with open(f"{self.folder}/{file}.ids", "w") as f:  # more than one write to a pipe may hold
            json.dump(list(tests), f)
        ready()
        gc.collect()
        gc.freeze()  # the forks share these pages
        self.tell("ready")
        going, asked = {}, b""
        signal.signal(signal.SIGCHLD, lambda *_: None)
        ended, wake = os.pipe()
        os.set_blocking(ended, False)
        os.set_blocking(wake, False)
        signal.set_wakeup_fd(wake, warn_on_full_buffer=False)
        while True:
            now = select.select([self.asks, ended], [], [])[0]
            if ended in now:
                os.read(ended, 4096)
            for pid in list(going):  # its own children only: a test's strays are its own to end
                if os.waitpid(pid, os.WNOHANG)[0]:
                    self.tell("ended", going.pop(pid))
            if self.asks not in now:
                continue
            part = os.read(self.asks, 1 << 16)
            if not part:
                return
            asked += part
            *lines, asked = asked.split(b"\n")
            for line in lines:
                n, test_id = json.loads(line)
                pid = os.fork()
                if not pid:
                    signal.set_wakeup_fd(-1)
                    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                    for fd in (self.asks, self.tells, ended, wake):
                        os.close(fd)
                    self.test(n, tests[test_id])
                going[pid] = n
                self.tell("began", n, pid)

    def test(self, n, test):
        """In the fork: run it, leave how it went in <folder>/<n>.json, and never return."""
        try:
            for name, mode, to in ((os.devnull, "rb", (0,)), (f"{self.folder}/{n}.out", "wb", (1, 2))):
                with open(name, mode) as f:
                    for fd in to:
                        os.dup2(f.fileno(), fd)
            went = one(test)
            sys.stdout.flush()
            sys.stderr.flush()
            Path(f"{self.folder}/{n}.part").write_text(json.dumps(went))
            os.rename(f"{self.folder}/{n}.part", f"{self.folder}/{n}.json")
        finally:
            os._exit(0)

    def ask(self, n, test_id):
        os.write(self.asks, json.dumps([n, test_id]).encode() + b"\n")

    def heard(self):
        """What it told since the last time, [] when nothing, None when it is gone"""
        part = os.read(self.told.fileno(), 1 << 16)
        if not part:
            return None
        *lines, self.rest = (self.rest + part).split(b"\n")
        return [json.loads(line) for line in lines]

    def stop(self):
        os.close(self.asks)
        self.told.close()
        os.waitpid(self.pid, 0)


# --- the runner ---

def tests_of(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from tests_of(t)
        else:
            yield t


def build_stub(folder, sock, count):
    """fast_stub.c compiled for this run, or None without a compiler."""
    python = shutil.which("python3")
    if not python or os.path.realpath(python) != os.path.realpath(sys.executable):
        print("python3 on PATH is not the Python running this", flush=True)
        return None
    cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    out = f"{folder}/py"
    if not cc or " " in folder:  # a space ends the interpreter's path in a #! line
        return None
    words = {"SOCKET": sock, "PYTHON": python, "WAS_LANG": os.environ.get("LANG", ""),
             "WAS_LC_ALL": os.environ.get("LC_ALL", ""), "WAS_LC_CTYPE": os.environ.get("LC_CTYPE", "")}
    r = subprocess.run([cc, "-O1", "-o", out, f"-DWARM={count}", *(f"-D{k}={json.dumps(v)}" for k, v in words.items()), str(STUB)],
                       capture_output=True, text=True)
    if r.returncode:
        print(f"fast_stub.c does not compile, the fakes start the old way:\n{r.stderr}", flush=True)
        return None
    return out


def git_first(folder):
    """macOS's /usr/bin/git asks xcrun where git is at every call (14 ms instead of 5): put the git it finds first on
    PATH, alone. Its own folder has a python3, a cc and more that must not hide the others; git looks for its parts
    beside the path it was called by, so they are there too. Only for the board's tests: test_install.py makes a link of
    its own to the git on PATH, beside which git would find no parts."""
    if sys.platform != "darwin" or shutil.which("git") != "/usr/bin/git" or "test_task" not in sys.modules:
        return
    found = subprocess.run(["xcrun", "-f", "git"], capture_output=True, text=True).stdout.strip()
    if not found or not os.access(found, os.X_OK):
        return
    usr, real = Path(folder) / f"git{os.getpid()}", Path(found).parent.parent
    (usr / "bin").mkdir(parents=True)
    for name in ("bin/git", "share", "libexec"):
        (usr / name).symlink_to(real / name)
    os.environ["PATH"] = f"{usr}/bin:{os.environ['PATH']}"


def make_template(folder):
    """The project repo TaskTest.origin makes, made by that very function."""
    module = sys.modules.get("test_task")
    if not module:
        return None
    root = Path(folder) / f"template{os.getpid()}"
    root.mkdir()
    who = {f"GIT_{a}_{b}": v for a in ("AUTHOR", "COMMITTER") for b, v in (("NAME", "t"), ("EMAIL", "t@e"))}
    module.TaskTest.origin(types.SimpleNamespace(root=root, env={**os.environ, **who, "HOME": str(root)}), "jyoka/app")
    return str(root / "origins/jyoka/app.git")


def weight(test_id):
    return next((w for start, w in WEIGHTS.items() if test_id.startswith(start)), 1)


def choose(ids, names=(), without=(), shard=None):
    wanted = [t for t in ids if (not names or any(n in t for n in names)) and not any(n in t for n in without)]
    wanted.sort(key=lambda t: (-weight(t), t))
    if shard:  # the heaviest first, each to the part with the least so far: every machine works out the same parts
        i, n = shard
        loads, parts = [0] * n, [[] for _ in range(n)]
        for t in wanted:
            k = loads.index(min(loads))
            loads[k] += weight(t)
            parts[k].append(t)
        wanted = parts[i - 1]
    return wanted


def check(files, may_skip):
    """Whether the parts that several machines ran are the whole suite: nothing left out, and nothing
    skipped but for a reason that may_skip matches: a count would be out of date with every new Windows test."""
    ran, failed, skipped = collections.Counter(), [], {}
    for f in files:
        for t in json.loads(Path(f).read_text())["tests"]:
            ran[t["id"]] += 1
            failed += [t["id"]] * t["failed"]
            if t["skipped"]:
                skipped[t["id"]] = "; ".join(t["skipped"])
    os.chdir(TESTS)
    sys.path.insert(0, str(TESTS))
    every = {t.id() for t in tests_of(unittest.defaultTestLoader.discover(str(TESTS)))}
    often = max(ran.values(), default=0)
    wrong = ([f"never ran: {i}" for i in sorted(every - set(ran))] + [f"not in tests/: {i}" for i in sorted(set(ran) - every)]
             + [f"ran {ran[i]} times, others {often}: {i}" for i in sorted(ran) if ran[i] != often]
             + [f"failed: {i}" for i in failed])
    if may_skip is not None:
        wrong += [f"skipped: {i}: {why}" for i, why in sorted(skipped.items()) if not re.search(may_skip, why)]
    print(*wrong, f"{len(ran)} of {len(every)} tests in {len(files)} parts, {often} times each, {len(failed)} failures, "
          f"{len(skipped)} skipped", sep="\n")
    return 1 if wrong else 0


def run_all(tests, homes, folder, jobs, limit):
    """Run the tests, at most `jobs` at once. homes: the nursery of each test id. Yields (test id, how it went)."""
    waiting, going, late = list(enumerate(tests))[::-1], {}, set()  # going: n -> [test id, when, pid]
    nurseries = {h.told.fileno(): h for h in homes.values()}
    while waiting or going:
        while waiting and len(going) < jobs:
            n, test_id = waiting.pop()
            going[n] = [test_id, time.time(), None]
            homes[test_id].ask(n, test_id)
        over = []
        for fd in select.select(list(nurseries), [], [], 1)[0]:
            told = nurseries[fd].heard()
            if told is None:  # the file's own process died: so did every test it had
                home = nurseries.pop(fd)
                over += [n for n, (test_id, *_) in going.items() if homes[test_id] is home]
                continue
            for what, n, *pid in told:
                if what == "began":
                    going[n][2] = pid[0]
                else:
                    over.append(n)
        for n, (_, began, pid) in going.items():
            if pid and n not in late and n not in over and time.time() - began > limit:
                late.add(n)
                os.kill(pid, signal.SIGKILL)  # its nursery tells when it is gone
        for n in over:
            test_id, began, _ = going.pop(n)
            out, went = Path(f"{folder}/{n}.out"), Path(f"{folder}/{n}.json")
            printed = out.read_text(errors="backslashreplace") if out.exists() else ""
            result = json.loads(went.read_text()) if went.exists() and n not in late else {
                "failed": [f"still running after {limit} seconds" if n in late else "its process ended without a result"],
                "skipped": [], "seconds": time.time() - began}
            for f in (out, went):
                f.unlink(missing_ok=True)
            yield test_id, {**result, "printed": printed}
        for n, (test_id, began, _) in list(going.items()):
            if homes[test_id].told.fileno() not in nurseries:  # asked of a file whose process is gone
                going.pop(n)
                yield test_id, {"failed": ["the process of its file ended"], "skipped": [], "seconds": 0, "printed": ""}


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0], add_help=True)
    p.add_argument("-j", type=int, default=JOBS)
    p.add_argument("--shard")
    p.add_argument("--seed", type=int)
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--json")
    p.add_argument("--without", action="append", default=[])
    p.add_argument("--limit", type=float, default=TEST_SECONDS)
    p.add_argument("--check", action="store_true")
    p.add_argument("--may-skip", metavar="REGEX")
    p.add_argument("names", nargs="*")
    o = p.parse_args(argv)
    if o.check:
        return check(o.names, o.may_skip)
    o.json = o.json and os.path.abspath(o.json)
    if os.name == "nt":
        sys.exit("tests/fast.py needs fork, which Windows has not: use tests/run.py")
    shard = tuple(map(int, o.shard.split("/"))) if o.shard else None
    if shard and not 1 <= shard[0] <= shard[1]:
        sys.exit("--shard is i/n, from 1/n to n/n")
    if o.j < 1 or o.repeat < 1:
        sys.exit("-j and --repeat are 1 or more")
    sys.stdout.reconfigure(errors="backslashreplace")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that its folder is removed
    began = time.time()
    if not o.names:  # all of them, or a part of them: one such run on a machine at a time, run.py's or this one's
        slow.take_lock()
    folder = tempfile.mkdtemp(prefix="fast", dir="/tmp")  # short: a socket's path has 104 bytes
    zygotes, nurseries, runner = None, {}, os.getpid()
    try:
        os.nice(0 if os.environ.get("CI") else 10)  # a person's machine stays usable
        zygotes = Zygotes(folder, max(2, os.cpu_count() // 2))
        stub = build_stub(folder, zygotes.path, zygotes.count)
        if not stub:
            print("no C compiler, or another python3: the fakes start the old way", flush=True)
        os.chdir(TESTS)
        sys.path.insert(0, str(TESTS))
        programs = Programs(folder)

        def ready():
            git_first(folder)
            serve_modules(zygotes.path, zygotes.count, stub, make_template(folder))
            programs.install()
        sys.stdout.flush()
        for file in sorted(f.name for f in TESTS.glob("test_*.py")):
            nurseries[file] = Nursery(file, folder, ready, list(nurseries.values()))
        homes = {}
        for file, home in nurseries.items():
            if home.heard() is None:
                sys.exit(f"{file} cannot be read")
            homes.update(dict.fromkeys(json.loads(Path(folder, f"{file}.ids").read_text()), home))
        wanted = choose(homes, o.names, o.without, shard) * o.repeat
        if not wanted:
            print(f"no tests match {' '.join(o.names)}")
            return 1
        if o.seed is not None:
            random.Random(o.seed).shuffle(wanted)
        warm = time.time() - began

        def stop():
            for home in nurseries.values():
                home.stop()
            nurseries.clear()
            zygotes.stop()
        failed = report(wanted, run_all(wanted, homes, folder, o.j, o.limit), o, began, warm, stop)
        if programs.changed():
            print("a test wrote over a program it shares with the others, so no result here counts: "
                  + ", ".join(programs.changed()))
            return 1
        return failed
    finally:
        if os.getpid() == runner:
            for home in nurseries.values():
                with contextlib.suppress(OSError):
                    os.kill(home.pid, signal.SIGKILL)
            if zygotes:
                zygotes.stop()
            shutil.rmtree(folder, ignore_errors=True)
            if not o.names:
                slow.drop_lock()


def report(wanted, results, o, began, ready, stop):
    failed, skipped, all_of = [], 0, []
    for n, (test_id, went) in enumerate(results, 1):
        all_of.append({"id": test_id, "seconds": round(went["seconds"], 3), "failed": bool(went["failed"]),
                       "skipped": went["skipped"]})
        skipped += len(went["skipped"])
        if went["failed"]:
            failed.append(test_id)
            print(f"FAIL {test_id}\n" + "\n".join(went["failed"]) + "\n" + went["printed"], flush=True)
        elif n % 100 == 0:
            print(f"{n}/{len(wanted)} done, {time.time() - began:.0f}s", flush=True)
    print("slowest:", *(f"  {r['seconds']:5.1f}s {r['id']}" for r in sorted(all_of, key=lambda r: -r["seconds"])[:5]), sep="\n")
    if o.json:
        Path(o.json).write_text(json.dumps({"seconds": time.time() - began, "ready": ready, "jobs": o.j, "seed": o.seed,
                                            "shard": o.shard, "tests": all_of}, ensure_ascii=False, indent=0))
    seed = f", seed {o.seed}" if o.seed is not None else ""
    took = time.time() - began
    stop()  # now, so that what it used is counted
    import resource  # not at the top: Windows has none, and must get as far as `use tests/run.py`
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    print(f"CPU: {used.ru_utime + used.ru_stime:.0f}s, before the first test: {ready:.1f}s")
    print(f"{len(wanted)} tests, {len(failed)} failed, {skipped} skipped, {took:.0f}s with {o.j} jobs{seed}")
    for i in failed:
        print(f"failed: {i}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
