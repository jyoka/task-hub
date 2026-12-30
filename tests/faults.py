#!/usr/bin/env python3
"""Plant faults in copies of the source and count which test runner finds them: tests/run.py (old) or tests/fast.py (new).

    python3 tests/faults.py count --seed-file F -n 300
    python3 tests/faults.py score --seed-file F -n N [--tests-file T] [--choose K] [--part i/n] --out DIR
    python3 tests/faults.py past --out DIR

A faster runner is only as good as the slow one if it finds the same faults. The faults follow from the seed and the
source text alone. Half are small mechanical changes (an inverted condition, an off-by-one, a dropped call, and/or, a
constant); half are like this project's past bugs (the order of two steps, a lock, an atomic write, a wait or a time
limit, a kill or a signal handler, a double-start check, an error of a GitHub call that is or is not swallowed).

Whoever works on the runners must not know the faults, so what this prints is only counts. The seed is read from a file,
and the places and contents, with both runners' output, go to DIR alone: keep both away from logs and from artifacts
others read. The repository itself is never changed: each fault gets a clone of HEAD plus the files under tests/ that are
not committed, in a folder of its own under /tmp.

A broken task-hub may signal, write to or call what is not its own. On macOS both runners run in a sandbox that lets them
signal only each other's processes, write only in their copy, and reach only this machine; elsewhere there is none (use a
machine that is thrown away).

count      how many faults, by file and kind
score      first both runners on the unchanged source: a test that fails there is left out. Then, for each fault, both
           on the same tests. Found = a test failed, or the runner did not end in time
past       put each bug of tests/past_bugs.json back (bugs this project had and fixed; no secret), run its tests both ways,
           and fail unless both runners find it
--tests-file  test ids (or parts of them), one a line: those to run, or with --choose those to choose from
--choose   for each fault, run only the K tests whose text is nearest to the changed function's (default: every test in
           --tests-file)
--part     part i of n (from 1) of the faults, for several machines
--minutes  begin no new fault after this long
--timeout  seconds for one runner on one fault (default: 120, and 20 more for each test a job has)
--first    stop a runner at its first failed test: quicker, and the details do not say what else would have failed
--no-again do not run both twice more where only one of them found the fault
"""
import argparse
import ast
import bisect
import collections
import contextlib
import functools
import hashlib
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNERS = {"old": "tests/run.py", "new": "tests/fast.py"}
# How many of 100 faults go to each group of files
FILES = ((78, ("bin/task_hub.py",)), (1, ("bin/task",)), (8, ("kiro/install-board",)),
         (9, ("kiro/install.sh", "kiro/doctor.sh", "kiro/uninstall.sh")), (4, "kiro/board-extension/src/*.ts"))
UNREACHED = "kiro/board-extension/"  # its tests are `npm test`: neither runner starts them
MECHANICAL = ("condition", "boundary", "call", "and-or", "constant")
PAST = ("order", "lock", "atomic", "wait", "kill", "double-start", "github-error")
SAYS = {"print", "say", "log", "warn", "debug"}  # only text for a person
SMOKE = "test_card_moved_to_ready_runs_and_ends_in_review_then_done"  # goes through most of a task's life
OUTSIDE = ("REX_", "OSC7577_TOKEN", "HERDR_", "TASK_")  # as the tests do: nothing of the terminal this is run from
SANDBOX = """(version 1)
(allow default)
(deny signal)
(allow signal (target same-sandbox))
(deny file-write*)
(allow file-write* (subpath "{folder}") (subpath "/dev") (regex #"^/private/tmp/fast")
                   (regex #"^/private/var/folders/.*/T/(xcrun_db|tmp\\.)"))
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*") (remote unix-socket (subpath "/private/tmp")))
(deny process-exec (literal "/usr/bin/osascript") (literal "/usr/bin/open") (literal "/bin/launchctl"))
(allow process-exec (literal "/bin/ps") (with no-sandbox))
"""

# file, kind, line, where (the function), edits [(start, end, text)] in bytes
Fault = collections.namedtuple("Fault", "file kind line where edits")


# --- Python ---

def called(node):
    """The name a call calls: `f` of f(...), `kill` of os.kill(...)."""
    f = node.func if isinstance(node, ast.Call) else None
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def names(node, kind):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, kind)}


class PythonFaults(ast.NodeVisitor):
    """Every place in one Python file where a fault can be."""

    def __init__(self, file, source):
        self.file, self.source, self.found = file, source, []
        self.lines = [0]
        for line in source.splitlines(keepends=True):
            self.lines.append(self.lines[-1] + len(line))
        self.function, self.quiet = "", 0
        tree = ast.parse(source)
        self.github = {"gh", "gh_json"}
        self.github |= {f.name for f in tree.body if isinstance(f, ast.FunctionDef) and self.on_github(f)}
        self.visit(tree)

    def on_github(self, node):
        return any(called(n) in self.github or called(n) == "run" and n.args and getattr(n.args[0], "id", "") == "GH"
                   for n in ast.walk(node) if isinstance(n, ast.Call))

    def span(self, node, last=None):
        last = last or node
        return self.lines[node.lineno - 1] + node.col_offset, self.lines[last.end_lineno - 1] + last.end_col_offset

    def text(self, node):
        a, b = self.span(node)
        return self.source[a:b].decode()

    def add(self, kind, node, *edits):
        if not self.quiet:
            self.found.append(Fault(self.file, kind, node.lineno, self.function, tuple(edits)))

    def wrap(self, kind, node, before, after=")"):
        a, b = self.span(node)
        self.add(kind, node, (a, a, before), (b, b, after))

    def replace(self, kind, node, text, last=None):
        self.add(kind, node, (*self.span(node, last), text))

    def between(self, kind, node, left, right, pattern, swap):
        """Change the operator between two operands."""
        a, b = self.span(left)[1], self.span(right)[0]
        gap = re.sub(rb"#[^\n]*", lambda m: b" " * len(m[0]), self.source[a:b])
        found = re.search(pattern, gap)
        return (a + found.start(), a + found.end(), swap[found[0].decode()]) if found else None

    # what cannot matter here, or is only text

    def visit_FunctionDef(self, node):
        if "windows" in node.name:
            return
        before, self.function = self.function, self.function or node.name
        if before and before[0].isupper() and "." not in before:
            self.function = f"{before}.{node.name}"
        self.generic_visit(node)
        self.block(node.body)
        self.function = before

    def visit_ClassDef(self, node):
        before, self.function = self.function, self.function or node.name
        self.generic_visit(node)
        self.function = before

    def visit_JoinedStr(self, node):
        pass

    def visit_Raise(self, node):
        pass

    def visit_AnnAssign(self, node):
        pass

    def branches(self, node):
        """Visit an if's parts, but not the one only Windows gets to."""
        test = self.text(node.test)
        windows = test.startswith("WINDOWS") and " or " not in test or "== \"nt\"" in test
        other = test == "not WINDOWS"
        if not windows and not other:
            self.visit(node.test)
        for part, skip in ((node.body, windows), (node.orelse, other)):
            if not skip:
                for n in part if isinstance(part, list) else [part]:
                    self.visit(n)
                if isinstance(part, list):
                    self.block(part)
        return "WINDOWS" in test or "win32" in test or "\"nt\"" in test

    def visit_If(self, node):
        if self.branches(node):
            return
        self.wrap("condition", node.test, "not (")
        end = node.body[-1]
        leaves = isinstance(end, (ast.Return, ast.Continue, ast.Raise)) or called(getattr(end, "value", None)) in ("exit", "die")
        if leaves and not node.orelse and re.search(r"alive|running|already|\bpid\b|\bmine\b|lock|busy|started|exists\(",
                                                    self.text(node.test)):
            self.wrap("double-start", node.test, "False and (")

    def visit_IfExp(self, node):
        if not self.branches(node):
            self.wrap("condition", node.test, "not (")

    def visit_comprehension(self, node):
        self.generic_visit(node)
        for test in node.ifs:
            self.wrap("condition", test, "not (")

    # mechanical

    def visit_Compare(self, node):
        self.generic_visit(node)
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            edit = self.between("boundary", node, node.left, node.comparators[0], rb"[<>]=?",
                                {"<": "<=", "<=": "<", ">": ">=", ">=": ">"})
            if edit:
                self.add("boundary", node, edit)
        for c in node.comparators:
            if isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value:
                a, b = self.span(c)
                if self.source[b - 1:b] in b"\"'":
                    self.add("constant", c, (b - 1, b - 1, "_"))

    def visit_BoolOp(self, node):
        self.generic_visit(node)
        edits = [self.between("and-or", node, a, b, rb"\b(and|or)\b", {"and": "or", "or": "and"})
                 for a, b in zip(node.values, node.values[1:])]
        if all(edits):
            self.add("and-or", node, *edits)

    def visit_Constant(self, node):
        if isinstance(node.value, bool):
            self.replace("constant", node, str(not node.value))
        elif isinstance(node.value, int):
            self.replace("constant", node, str(node.value + 1))

    def visit_Call(self, node):
        name = called(node)
        self.quiet += name in SAYS
        self.generic_visit(node)
        self.quiet -= name in SAYS
        for k in node.keywords:
            if k.arg == "timeout" and not (isinstance(k.value, ast.Constant) and k.value.value is None):
                self.replace("wait", k.value, "None")
        if name == "write_atomic" and len(node.args) == 2 and not node.keywords:
            self.replace("atomic", node, f"({self.text(node.args[0])}).write_text({self.text(node.args[1])})")

    def visit_Expr(self, node):
        name = called(node.value)
        if not name:
            return
        if name in SAYS:
            return
        self.visit(node.value)
        text = self.text(node.value)
        kind = ("lock" if name in ("flock", "locking") else "wait" if name in ("sleep", "wait", "join", "communicate")
                else "kill" if name in ("kill", "killpg", "terminate", "signal") or re.match(r"(stop|kill|end)_", name)
                else "atomic" if name == "replace" else "call")
        self.replace(kind, node, "pass")
        if self.on_github(node) and "\n" not in text:
            self.wrap("github-error", node, "with contextlib.suppress(Exception): ", "")

    # past bugs

    def visit_With(self, node):
        self.generic_visit(node)
        self.block(node.body)
        for item in node.items:
            if re.search(r"(^|_)lock$", called(item.context_expr)):
                self.replace("lock", item.context_expr, "contextlib.nullcontext(True)")

    def visit_For(self, node):
        self.generic_visit(node)
        self.block(node.body)
        if called(node.iter) == "range" and len(node.iter.args) == 1 and any(isinstance(n, ast.Try) for n in ast.walk(node)):
            self.replace("wait", node.iter, "range(1)")

    def visit_While(self, node):
        self.generic_visit(node)
        self.block(node.body)

    def visit_Try(self, node):
        self.generic_visit(node)
        for part in (node.body, node.finalbody, node.orelse):
            self.block(part)
        github = any(self.on_github(n) for n in node.body)
        for h in node.handlers:
            self.block(h.body)
            if github:
                raises = any(isinstance(n, ast.Raise) or called(n) == "exit" for s in h.body for n in ast.walk(s))
                self.replace("github-error", h.body[0], "pass" if raises else "raise", h.body[-1])

    def block(self, body):
        """Two steps next to each other, each doing something, in the other order."""
        def does(s):
            value = getattr(s, "value", None)
            return isinstance(s, (ast.Expr, ast.Assign)) and any(
                called(n) and called(n) not in SAYS for n in ast.walk(value)) and called(value) not in SAYS
        for a, b in zip(body, body[1:]):
            if does(a) and does(b) and (isinstance(a, ast.Expr) or isinstance(b, ast.Expr)) \
                    and not names(a, ast.Store) & (names(b, ast.Load) | names(b, ast.Store)) \
                    and not names(b, ast.Store) & names(a, ast.Load):
                self.add("order", a, (*self.span(a), self.text(b)), (*self.span(b), self.text(a)))


# --- shell and TypeScript, by line ---

def code_only(text, shell):
    """The text with comments, strings and here-documents blanked (same length)."""
    out, i, quote, heredoc = list(text), 0, "", None
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote != "'" or c == "\\" and not shell:
                out[i:i + 2] = "  " if text[i + 1:i + 2] != "\n" else " \n"
                i += 2
                continue
            if c == quote:
                quote = ""
            elif c != "\n":
                out[i] = " "
        elif c in ("'\"" if shell else "'\"`"):
            quote = c
        elif shell and c == "\\":
            i += 1
        elif c == "#" and shell and (i == 0 or text[i - 1] in " \t\n;(") or not shell and text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                out[i] = " "
                i += 1
            continue
        elif not shell and text.startswith("/*", i):
            end = text.find("*/", i) + 2
            out[i:end] = [" " if x != "\n" else x for x in text[i:end]]
            i = end
            continue
        elif shell and (m := re.compile(r"<<-?\s*(['\"]?)(\w+)\1").match(text, i)):
            heredoc = m[2]
            i = m.end()
            continue
        elif c == "\n" and heredoc:
            end = re.compile(rf"^\s*{heredoc}$", re.M).search(text, i)
            stop = end.end() if end else len(text)
            out[i:stop] = [" " if x != "\n" else x for x in text[i:stop]]
            i, heredoc = stop, None
            continue
        i += 1
    return "".join(out)


SHELL = (("condition", r"\[ (?!!)", "[ ! "), ("condition", r"\[ ! ", "[ "), ("condition", r"\bif (?![!\[{])", "if ! "),
         ("condition", r"\bif ! ", "if "), ("and-or", r"(?<= )&&(?= )", "||"), ("and-or", r"(?<= )\|\|(?= )", "&&"),
         ("boundary", r"-(lt|gt)(?= )", {"-lt": "-le", "-gt": "-ge"}), ("boundary", r"-(le|ge)(?= )", {"-le": "-lt", "-ge": "-gt"}),
         ("constant", r"\b(exit|return) [01]\b", {f"{w} {a}": f"{w} {1 - a}" for w in ("exit", "return") for a in (0, 1)}),
         ("constant", r"(?<==)1(?=[\s;])", ""), ("wait", r"--(max-time|connect-timeout|retry) \d+", ""),
         ("double-start", r"\|\| (return|continue)( 0)?(?=[\s;])", "|| :"), ("github-error", r"\|\| die(?= )", "|| :"),
         ("github-error", r" \|\| \w+=(?=[\s;])", ""), ("atomic", r"\bmv -f(?= )", "cp -f"))
TYPESCRIPT = (("condition", r"[!=]==", {"===": "!==", "!==": "==="}), ("and-or", r"&&", "||"), ("and-or", r"\|\|", "&&"),
              ("boundary", r"(?<= )[<>]=?(?= )", {"<": "<=", "<=": "<", ">": ">=", ">=": ">"}),
              ("constant", r"\b(true|false)\b(?! \|)", {"true": "false", "false": "true"}), ("wait", r"\bawait ", ""),
              ("double-start", r"(?m)^ *if \([^\n]*\) return;$", ";"),
              ("kill", r"(?m)^ *(clear(Interval|Timeout)|[\w.]+\.(dispose|kill|abort|clear))\([^\n]*\);$", ";"))
NOT_A_STEP = r"(if|then|else|elif|fi|for|while|until|do|done|case|esac|say|ok|echo|printf|die|local|return|exit|set)\b"


def line_faults(file, source):
    text, shell = source.decode(), file.endswith(".sh")
    code = code_only(text, shell)
    lines = [0] + [m.end() for m in re.finditer("\n", text)]
    where, found, at = "", [], {}
    for n, start in enumerate(lines):
        m = re.compile(r"(\w+)\(\) *[{(]" if shell else r"(?:export )?(?:async )?(?:function|class) (\w+)").match(code, start)
        where = m[1] if m else where
        at[n] = where

    def add(kind, a, *edits):
        n = bisect.bisect_right(lines, a) - 1
        found.append(Fault(file, kind, n + 1, at[n], tuple(
            (len(text[:s].encode()), len(text[:e].encode()), new) for s, e, new in edits)))
    for kind, pattern, new in SHELL if shell else TYPESCRIPT:
        for m in re.finditer(pattern, code):
            add(kind, m.start(), (*m.span(), new if isinstance(new, str) else new[m[0]]))
    steps = []
    for a, b in zip(lines, lines[1:]):
        line, before = code[a:b - 1], code[:a].rstrip("\n").rsplit("\n", 1)[-1].rstrip()
        whole = re.fullmatch(r"( *)[a-z]\S* .*[^\\&|{(]", line) and not re.search(r";;|[(]$|\) ", line) \
            and not before.endswith(("\\", "&&", "||", "|")) and line.count('"') % 2 == 0 and line.count("'") % 2 == 0 \
            if shell else re.fullmatch(r" *(await )?[\w.]+\(.*\);", line)
        step = bool(whole) and not re.match(NOT_A_STEP, line.strip())
        steps.append((step, a, b - 1))
        if step:
            word = line.split()[0]
            body = a + len(line) - len(line.lstrip())
            add("kill" if word in ("trap", "kill", "launchctl") else "call", body, (body, b - 1, ":" if shell else ";"))
    for (one, a, b), (two, c, d) in zip(steps, steps[1:]):
        if one and two and text[a:b] != text[c:d]:
            add("order", a, (a, b, text[c:d]), (c, d, text[a:b]))
    return found


# --- choosing the faults ---

def changed(source, fault):
    for a, b, new in sorted(fault.edits, reverse=True):
        source = source[:a] + new.encode() + source[b:]
    return source


def is_python(file):
    return not file.endswith((".sh", ".ts"))


@functools.cache
def meaning(source):
    return ast.dump(ast.parse(source))


def valid(source, fault):
    """Whether the changed file still compiles and says something else."""
    new = changed(source, fault)
    if is_python(fault.file):
        try:
            tree = ast.parse(new)
            compile(tree, fault.file, "exec", dont_inherit=True)
            return ast.dump(tree) != meaning(source)
        except (SyntaxError, ValueError):
            return False
    shell = fault.file.endswith(".sh")
    if code_only(new.decode(), shell).split() == code_only(source.decode(), shell).split():
        return False
    # TypeScript is not checked: with a check only where Node.js is, the same seed would give other faults elsewhere
    return not shell or subprocess.run(["sh", "-n"], input=new, capture_output=True, timeout=60).returncode == 0


def make_faults(seed, sources, n):
    """The first n faults of this seed, and how many drawn ones were dropped. More faults only add to the end."""
    digest = hashlib.sha256(seed + b"".join(f.encode() + b"\0" + s + b"\0" for f, s in sorted(sources.items())))
    rng = random.Random(digest.hexdigest())
    groups = []
    for weight, files in FILES:
        if isinstance(files, str):
            files = [f for f in sorted(sources) if f.startswith(files.split("*")[0])]
        pool = collections.defaultdict(list)
        for f in files:
            for fault in (PythonFaults(f, sources[f]).found if is_python(f) else line_faults(f, sources[f])):
                pool[fault.kind].append(fault)
        groups.append((weight, pool))
    made, dropped, seen, places = [], 0, set(), collections.Counter()
    while len(made) < n:
        kinds = (MECHANICAL, PAST)[len(made) % 2]
        pool = rng.choices([g for _, g in groups], [w for w, _ in groups])[0]
        choice = [k for k in kinds if pool[k]]
        if not choice:
            continue
        of_kind = pool[rng.choice(choice)]
        fault = min((rng.choice(of_kind) for _ in range(4)), key=lambda f: places[f.file, f.where])  # spread them out
        if (fault.file, fault.edits) in seen:
            continue
        seen.add((fault.file, fault.edits))
        if not valid(sources[fault.file], fault):
            dropped += 1
            continue
        places[fault.file, fault.where] += 1
        made.append(fault)
    return made, dropped


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True, timeout=120).stdout


def read_sources():
    files = git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
    wanted = [f for _, group in FILES if not isinstance(group, str) for f in group]
    wanted += [f for f in files for _, group in FILES if isinstance(group, str) and Path(f).match(group)]
    return {f: git("show", f"HEAD:{f}") for f in wanted if f in files}


# --- choosing the tests ---

LIST_TESTS = """
import inspect, json, sys, unittest
sys.path.insert(0, "tests")
def walk(s):
    for t in s:
        if isinstance(t, unittest.TestSuite):
            yield from walk(t)
        else:
            yield t
found = []
for t in walk(unittest.defaultTestLoader.discover("tests")):
    f = getattr(t, t._testMethodName, None)
    if type(t).__name__ == "_FailedTest":
        continue
    skipped = getattr(f, "__unittest_skip__", False) or getattr(type(t), "__unittest_skip__", False)
    text = inspect.getsource(f)
    helpers = [inspect.getsource(h) for n in set(f.__code__.co_names)
               if inspect.isfunction(h := getattr(type(t), n, None)) and n in vars(type(t))]
    found.append([t.id(), bool(skipped), text, "\\n".join(helpers)])
print(json.dumps(found))
"""


def words(text):
    found = collections.Counter()
    for w in re.findall(r"[A-Za-z_][A-Za-z_0-9]{2,}", text):
        found[w.lower()] += 1
        if "_" in w.strip("_"):
            found.update(p for p in w.lower().split("_") if len(p) > 2)
    return found


class Chooser:
    """The tests whose text is nearest to a function's: rare words both use count most."""

    def __init__(self, tests, sources):
        self.sources = sources
        self.tests = {i: words(text) + words(helpers) for i, _, text, helpers in tests}
        self.rare = collections.Counter(w for ws in self.tests.values() for w in ws)
        self.callers = collections.defaultdict(set)
        self.functions = {}
        for f in sources:
            if is_python(f):
                tree = ast.parse(sources[f])
                for node in tree.body:
                    for n in [node, *(node.body if isinstance(node, ast.ClassDef) else [])]:
                        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                            name = n.name if n is node else f"{node.name}.{n.name}"
                            self.functions[f, name] = n.lineno, n.end_lineno
                            for name_used in names(n, ast.Load):
                                self.callers[f, name_used].add(n.name)

    def about(self, fault):
        lines = self.sources[fault.file].decode().split("\n")
        first, last = self.functions.get((fault.file, fault.where), (fault.line - 15, fault.line + 15))
        near = "\n".join(lines[max(0, fault.line - 5):fault.line + 5])
        weight = collections.Counter()
        name = fault.where.split(".")[-1]
        direct = self.callers[fault.file, name] | self.callers[fault.file, fault.where.split(".")[0]]
        further = {c for d in direct for c in self.callers[fault.file, d]}
        for text, much in (("\n".join(lines[max(0, first - 1):last]), 1), (near, 3), (f"{name} {fault.where}", 10),
                           (" ".join(direct), 3), (" ".join(further), 1)):
            for w, n in words(text).items():
                weight[w] += much * min(n, 3)
        return weight

    def choose(self, fault, k):
        weight, total = self.about(fault), len(self.tests)
        kiro = fault.file.startswith("kiro/")
        # test_install's are the only ones for kiro/, and slow, as test_task_rs's are
        tests = {i: ws for i, ws in self.tests.items() if i.startswith("test_install.") == kiro
                 and (kiro or not i.startswith("test_task_rs."))}
        k = min(k, 4) if kiro else k

        def near(i):
            ws = tests[i]
            size = math.sqrt(sum(ws.values()) + 30)
            return sum(math.log(1 + weight[w]) * math.log(total / self.rare[w]) for w in ws if w in weight) / size
        best = sorted(tests, key=lambda i: (-near(i), i))[:k]
        smoke = [i for i in tests if i.endswith("." + SMOKE)]
        if smoke and smoke[0] not in best and len(best) == k > 1:
            best[-1] = smoke[0]
        return sorted(best)


# --- running the tests on a copy ---

class Copies:
    """Copies of the repository in a folder of their own, and both runners on them."""

    def __init__(self, options):
        self.o = options
        self.folder = Path(tempfile.mkdtemp(prefix="tf", dir="/tmp")).resolve()
        self.folder.chmod(0o700)
        self.head = git("rev-parse", "HEAD").decode().strip()
        # as they are now: whoever works on them may change them while this runs
        self.kept = {}
        for entry in git("status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--", "tests").decode().split("\0"):
            if entry:
                file = ROOT / entry[3:]
                self.kept[entry[3:]] = (file.read_bytes(), file.stat().st_mode) if file.exists() else None
        self.wrap = []
        if sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"):
            profile = self.folder / "sandbox"
            profile.write_text(SANDBOX.format(folder=self.folder))
            self.wrap = ["/usr/bin/sandbox-exec", "-f", str(profile)]

    def make(self, name, file=None, source=None):
        repo = self.folder / name / "r"
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(ROOT), str(repo)], check=True, timeout=300,
                       capture_output=True)
        at = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=60).stdout
        if at.strip() != self.head:
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", self.head], check=True, timeout=120, capture_output=True)
        for path, kept in self.kept.items():
            if kept:
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_bytes(kept[0])
                (repo / path).chmod(kept[1])
            else:
                (repo / path).unlink(missing_ok=True)
        if file:
            (repo / file).write_bytes(source)
        return repo

    def drop(self, name):
        self.end_all(name)
        subprocess.run(["chmod", "-R", "u+rwx", str(self.folder / name)], capture_output=True, timeout=120)
        shutil.rmtree(self.folder / name, ignore_errors=True)

    def end_all(self, name):
        """Kill what the tests left: every process whose command or environment names this copy's folder."""
        mark = f"{self.folder.name}/{name}/"
        for _ in range(20):
            r = subprocess.run(["ps", "-axww", *(["-E"] if sys.platform == "darwin" else ["e"]), "-o", "pid=,command="],
                               capture_output=True, text=True, errors="replace", timeout=60)
            left = [int(line.split(None, 1)[0]) for line in r.stdout.splitlines() if mark in line]
            left = [pid for pid in left if pid != os.getpid()]
            if not left:
                return
            for pid in left:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
            time.sleep(0.1)

    def run(self, which, repo, tests, log, bad=(), timeout=None, first=False):
        """Run one runner; {"found", "failed", "late", "code", "seconds"}. bad: tests that fail without a fault."""
        name = repo.parent.name
        temp = repo.parent / "t"
        temp.mkdir(exist_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(OUTSIDE)}
        env["TMPDIR"] = str(temp)
        timeout = timeout or self.o.timeout or 120 + 20 * math.ceil(len(tests) / self.o.j)
        began, late, stopped = time.time(), False, False
        with open(log, "wb") as out:
            p = subprocess.Popen([*self.wrap, sys.executable, str(repo / RUNNERS[which]), "-j", str(self.o.j), *tests],
                                 cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                 start_new_session=True)
            while p.poll() is None:
                try:
                    p.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
                late = p.poll() is None and time.time() - began > timeout
                stopped = first and p.poll() is None and bool(self.failed(log, bad))
                if late or stopped:
                    with contextlib.suppress(OSError):  # as Ctrl-C: it removes its own folder
                        os.kill(p.pid, signal.SIGINT)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        p.wait(timeout=5)
                    with contextlib.suppress(OSError):
                        os.killpg(p.pid, signal.SIGKILL)
                    p.wait(timeout=30)
        self.end_all(name)
        subprocess.run(["chmod", "-R", "u+rwx", str(temp)], capture_output=True, timeout=120)
        shutil.rmtree(temp, ignore_errors=True)
        failed = self.failed(log, bad)
        # a runner that did not run the tests at all has found it too: nobody would merge that
        broke = p.returncode != 0 and not self.failed(log, ())
        return {"found": late or bool(failed) or broke, "failed": failed, "late": late, "stopped": stopped,
                "code": p.returncode, "seconds": round(time.time() - began, 1)}

    @staticmethod
    def failed(log, bad):
        text = Path(log).read_text(errors="replace")
        return sorted({m[1] for m in re.finditer(r"(?m)^(?:failed:|FAIL) (test_\w+\.\w+\.\w+)$", text)} - set(bad))

    def close(self):
        for f in list(self.folder.iterdir()):
            if f.is_dir():
                self.drop(f.name)
        shutil.rmtree(self.folder, ignore_errors=True)


def baseline(copies, tests, out, note):
    """Both runners on the unchanged source: the tests that fail there, with either."""
    repo = copies.make("base")
    bad = {}
    for at in range(0, len(tests), 60):  # so that one that hangs costs little
        part = tests[at:at + 60]
        for which in RUNNERS:
            r = copies.run(which, repo, part, out / f"base-{at}-{which}.log", timeout=180 + 60 * math.ceil(len(part) / copies.o.j))
            for t in r["failed"] or (part if r["found"] else []):
                bad.setdefault(t, []).append(which)
            note(f"unchanged source, tests {at + 1}-{at + len(part)} of {len(tests)}, {which}: {r['seconds']}s")
    copies.drop("base")
    return bad


def score(o):
    began = time.time()
    out = Path(o.out)
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o700)

    def note(text):
        with (out / "progress.log").open("a") as f:
            f.write(f"{time.time() - began:6.0f}s {text}\n")
    sources = read_sources()
    made, dropped = make_faults(Path(o.seed_file).read_bytes(), sources, o.n)
    part, parts = map(int, (o.part or "1/1").split("/"))
    mine = [(n, f) for n, f in enumerate(made, 1) if n % parts == part % parts]
    reached = [(n, f) for n, f in mine if not f.file.startswith(UNREACHED)]
    copies = Copies(o)
    if not copies.wrap:
        print("no sandbox here: a fault may reach processes, files and the network outside its copy", flush=True)
    results = []
    try:
        repo = copies.make("list")
        listed = subprocess.run([sys.executable, "-c", LIST_TESTS], cwd=repo, capture_output=True, text=True, timeout=300)
        copies.drop("list")
        if listed.returncode:
            sys.exit(f"the tests cannot be read:\n{listed.stderr}")
        listed = json.loads(listed.stdout)
        if o.tests_file:
            wanted = [t for t in Path(o.tests_file).read_text().split() if t]
            listed = [t for t in listed if any(w in t[0] for w in wanted)]
        listed = [t for t in listed if not t[1]]
        every = sorted(t[0] for t in listed)
        chooser = Chooser(listed, sources) if o.choose else None
        plan = {n: chooser.choose(f, o.choose) if chooser else every for n, f in reached}
        # a name also takes the tests whose name it begins: they run too
        used = sorted({t for tests in plan.values() for t in tests})
        note(f"{len(reached)} faults, {len(used)} tests")
        bad = baseline(copies, used, out, note)
        (out / "left-out-tests.json").write_text(json.dumps(bad, indent=1))
        for n, fault in reached:
            if o.minutes and time.time() - began > o.minutes * 60:
                break
            tests = [t for t in plan[n] if t not in bad]
            if not tests:
                continue
            name = f"f{n}"
            detail = {"n": n, **fault._asdict(), "tests": tests, "runs": {w: [] for w in RUNNERS}}
            repo = copies.make(name, fault.file, changed(sources[fault.file], fault))
            diff = subprocess.run(["git", "-C", str(repo), "diff", "--", fault.file], capture_output=True, text=True, timeout=60)
            detail["diff"] = diff.stdout

            for turn in range(1 if o.no_again else 3):
                for which, runs in detail["runs"].items():
                    runs.append(copies.run(which, repo, tests, out / f"{n}-{which}-{turn}.log", bad, first=o.first))
                if len({runs[0]["found"] for runs in detail["runs"].values()}) == 1:
                    break
            copies.drop(name)
            results.append(detail)
            with (out / "details.jsonl").open("a") as f:
                f.write(json.dumps(detail, ensure_ascii=False) + "\n")
            note(f"fault {len(results)} of {len(reached)}")
    finally:
        copies.close()
    counts = summary(results, not o.no_again)
    counts.update(made=len(made), dropped=dropped, part=len(mine), unreached=len(mine) - len(reached),
                  not_scored=len(reached) - len(results), tests=len(used), left_out=len(bad), seconds=round(time.time() - began))
    (out / "counts.json").write_text(json.dumps(counts, indent=1))
    print(f"faults: {counts['made']} made ({dropped} more dropped: no other behaviour, or does not compile)"
          + (f", {len(mine)} in part {o.part}" if o.part else ""))
    print(f"scored: {len(results)}; not run: {counts['unreached']} no test here reaches ({UNREACHED}), {counts['not_scored']} "
          "no time or no test left")
    print(f"tests: {len(used)}, {len(bad)} of them left out (they fail on the unchanged source)")
    print(f"{'':32}{'faults':>7}{'old':>5}{'new':>5}{'missed by new':>15}{'new only':>10}")
    for file, c in counts["by_file"].items():
        print(f"{file:32}{c['faults']:7}{c['old']:5}{c['new']:5}{c['lost']:15}{c['new_only']:10}")
    if not o.no_again:
        print(f"run twice more where only one found it: {counts['lost_again']} missed by new again, "
              f"{counts['new_only_again']} found by new only again, {counts['flakes']} not the same again (a flake)")
    print(f"{counts['seconds'] / 60:.0f} minutes")
    return 0


def summary(results, again):
    by_file = {f: collections.Counter(faults=0, old=0, new=0, lost=0, new_only=0)
               for f in [*sorted({r["file"] for r in results}), "all"]}
    lost_again = new_only_again = flakes = 0
    for r in results:
        old, new = (r["runs"][w][0]["found"] for w in RUNNERS)
        for c in (by_file[r["file"]], by_file["all"]):
            c.update(faults=1, old=old, new=new, lost=old and not new, new_only=new and not old)
        if old != new and again:
            later = [[x["found"] for x in r["runs"][w][1:]] for w in (("old", "new") if old else ("new", "old"))]
            if any(later[0]) and not any(later[1]):
                lost_again += old
                new_only_again += new
            else:
                flakes += 1
    return {"by_file": by_file, "lost_again": lost_again, "new_only_again": new_only_again, "flakes": flakes}


def past(o):
    """The bugs this project had, back in today's source: whether each runner still finds them."""
    out = Path(o.out)
    out.mkdir(parents=True, exist_ok=True)
    bugs = json.loads((ROOT / "tests" / "past_bugs.json").read_text())
    copies, missed, tried = Copies(o), 0, 0
    try:
        for bug in bugs:
            if not bug["patch"]:
                print(f"#{bug['pr']}: not run: {bug['why']}", flush=True)
                continue
            tried += 1
            repo = copies.make(f"p{bug['pr']}")
            r = subprocess.run(["git", "-C", str(repo), "apply", "-"], input=bug["patch"], text=True, capture_output=True, timeout=60)
            if r.returncode:
                missed += 1
                print(f"#{bug['pr']}: its patch no longer applies: {r.stderr.strip()}", flush=True)
                continue
            runs = {w: copies.run(w, repo, bug["tests"], out / f"{bug['pr']}-{w}.log") for w in RUNNERS}
            copies.drop(f"p{bug['pr']}")
            found = all(r["found"] for r in runs.values())
            missed += not found
            print(f"#{bug['pr']}: " + ", ".join(f"{w} {'found' if r['found'] else 'MISSED'} it ({len(r['failed'])} of "
                                                f"{len(bug['tests'])} tests failed)" for w, r in runs.items()), flush=True)
    finally:
        copies.close()
    print(f"{tried - missed} of {tried} found by both, {len(bugs) - tried} not run")
    return 1 if missed else 0


def count(o):
    made, dropped = make_faults(Path(o.seed_file).read_bytes(), read_sources(), o.n)
    for title, key in (("file", lambda f: f.file), ("kind", lambda f: f.kind)):
        print(f"by {title}:")
        for name, n in sorted(collections.Counter(map(key, made)).items(), key=lambda x: (-x[1], x[0])):
            print(f"  {n:4} {name}")
    past = sum(f.kind in PAST for f in made)
    print(f"{len(made)} faults: {len(made) - past} mechanical, {past} like past bugs, in {len({(f.file, f.where) for f in made})} "
          f"functions; {dropped} more dropped (no other behaviour, or does not compile)")
    return 0


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = p.add_subparsers(dest="command", required=True)
    for name in ("count", "score"):
        c = commands.add_parser(name)
        c.add_argument("--seed-file", required=True)
        c.add_argument("-n", type=int, default=300)
    c.add_argument("--tests-file")
    c.add_argument("--choose", type=int, default=0)
    c.add_argument("--part")
    c.add_argument("--out", required=True)
    c.add_argument("-j", type=int, default=2)
    c.add_argument("--minutes", type=float)
    c.add_argument("--timeout", type=float)
    c.add_argument("--first", action="store_true")
    c.add_argument("--no-again", action="store_true")
    c = commands.add_parser("past")
    c.add_argument("--out", required=True)
    c.add_argument("-j", type=int, default=2)
    c.add_argument("--timeout", type=float)
    o = p.parse_args(argv)
    if o.command == "count":
        return count(o)
    if o.command == "past":
        if os.name == "nt":
            p.error("tests/fast.py has no Windows version: nothing to compare")
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        return past(o)
    if not o.tests_file and not o.choose:
        p.error("score needs --tests-file, --choose, or both")
    if o.part and not re.fullmatch(r"[1-9]\d*/[1-9]\d*", o.part) or o.part and int(o.part.split("/")[0]) > int(o.part.split("/")[1]):
        p.error("--part is i/n, from 1/n to n/n")
    if os.name == "nt":
        p.error("tests/fast.py has no Windows version: nothing to compare")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that the copies are removed
    return score(o)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
