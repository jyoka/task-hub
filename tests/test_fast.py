"""tests/fast.py, the faster runner: a script its warm Python runs behaves as one python3 starts, and the runner itself
hides no failure, leaves out no test and lets no test change another's programs."""
import importlib
import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock
from pathlib import Path

import fast

TESTS = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"

# what the fakes of tests/test_task.py do, and every way a program can end
SCRIPTS = {
    "prints": "import sys; print('café 日本語', sys.argv); print('to stderr', file=sys.stderr)",
    "reads stdin": "import sys; print(sys.stdin.read().upper(), end='')",
    "sees its folder and environment": "import os; print(os.getcwd(), sorted(k for k in os.environ if k != '__CF_USER_TEXT_ENCODING'), os.environ['PROBE'])",
    "imports from its own folder": "import beside; print(beside.NAME)",
    "knows its file": "print(__name__, __file__)",
    "exits with a number": "import sys; print('x'); sys.exit(7)",
    "exits with a text": "import sys; sys.exit('why it failed')",
    "exits with a number over 255": "import sys; sys.exit(256 + 3)",
    "fails": "def f():\n    raise ValueError('é')\nf()",
    "does not compile": "print('x'\n",
    "has something at its end": "import atexit; atexit.register(print, 'bye'); print('hi')",
    "has a thread": "import threading, time; threading.Thread(target=lambda: (time.sleep(0.2), print('late'))).start()",
    "starts programs": "import subprocess; print(subprocess.run(['sh', '-c', 'echo out; exit 4'], capture_output=True))",
    "writes without a flush and stops": "import os; print('lost'); os._exit(5)",
    "cannot write its output": "import os, sys; os.close(1); print('x')",
    "leaves a file open": "f = open('left', 'w'); f.write('data')",
    "has something to say when it is deleted": "class A:\n    def __del__(self): print('gone')\na = A()",
    "is ended by a signal": "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
    "is killed": "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
    "is interrupted": "import atexit; atexit.register(print, 'bye'); raise KeyboardInterrupt",
    "becomes another program": "import os; os.execv('/bin/echo', ['echo', 'another'])",
    "has its own way to tell an error": "import sys; sys.excepthook = lambda *e: print('hook', e[0]); 1 / 0",
    "forks": "import os; p = os.fork()\nif not p: os._exit(3)\nprint(os.waitpid(p, 0)[1])",
    "warns when compiled": "print(1 is 1)",
    "writes what is no text": "import os, sys; print(os.fsdecode(b'\\xff').encode('utf-8', 'surrogateescape')); print('\\udcff')",
    "sees its modules": "import sys; print(sys.flags, sys.version, sorted(sys.path))",
}


@unittest.skipIf(WINDOWS, "tests/fast.py needs fork")
class ServedScriptTest(unittest.TestCase):
    """The same script behind fast_stub.c and behind python3."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp(prefix="fast", dir="/tmp")
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.zygote = fast.Zygotes(cls.folder, 2)
        cls.addClassCleanup(cls.zygote.stop)
        cls.stub = fast.build_stub(cls.folder, cls.zygote.path, 2)

    def setUp(self):
        if not self.stub:
            self.skipTest("no C compiler")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "beside.py").write_text("NAME = 'beside'\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")} | {"PROBE": "1"}

    def script(self, interpreter, text):
        path = self.root / "probe"
        path.unlink(missing_ok=True)
        path.write_text(f"#!{interpreter}\n{text}\n")
        path.chmod(0o755)
        return str(path)

    def ends(self, interpreter, text, **kw):
        # the interpreter named here, not by the #! line: macOS scans each new program it starts (fast.Programs)
        r = subprocess.run([interpreter, self.script(interpreter, text), "a b", ""], cwd=self.root, env=self.env, input=b"in\n",
                           capture_output=True, timeout=30, **kw)
        left = self.root / "left"
        text = left.read_text() if left.exists() else None
        left.unlink(missing_ok=True)
        return r.returncode, r.stdout.decode(errors="replace"), r.stderr.decode(errors="replace"), text

    def test_a_script_ends_and_prints_as_with_python3(self):
        for name, text in SCRIPTS.items():
            with self.subTest(name):
                self.assertEqual(self.ends(self.stub, text), self.ends(sys.executable, text))

    def test_two_commands_of_a_test_have_different_hash_seeds(self):
        # with one seed, bin/task saving a hash() or the order of a set for its next command would go unseen
        with unittest.mock.patch.object(fast, "BIN", Path(self.script("/usr/bin/env python3", "print(hash('goal'))"))):
            run = fast.served_run(lambda *a, **kw: self.fail("not served"), self.zygote.path, 2)
            said = [run([str(fast.BIN)], env=self.env, capture_output=True, text=True).stdout for _ in range(4)]
        self.assertNotEqual(said[0], said[1])
        self.assertEqual(said[:2], said[2:])  # in turn

    def test_no_module_is_loaded_that_bin_task_does_not_load_itself(self):
        # a submodule loaded beforehand (urllib.request) would hide that task_hub.py forgot to import it
        text = "import sys; print(*sorted(m for m in sys.modules if '.' in m))"
        bare = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(fast.BIN.parent)!r}); import task_hub\n"
                               + text], env=self.env, capture_output=True, text=True, timeout=30).stdout.split()
        self.assertEqual(sorted(set(self.ends(self.stub, text)[1].split()) - set(bare)), [])

    def test_the_same_script_of_two_tests_fails_under_its_own_path(self):
        for folder in ("one", "two"):  # compiled once: the second must not show the first one's path
            (self.root / folder).mkdir()
            path = self.root / folder / "gh"
            path.write_text(f"#!{self.stub}\nraise ValueError('no')\n")
            path.chmod(0o755)
            err = subprocess.run([str(path)], capture_output=True, text=True, timeout=30).stderr
            self.assertIn(f'File "{path}", line 2', err)
            self.assertIn("raise ValueError('no')", err)

    def served(self, env):
        """Whether the warm Python ran it: then the script's pid is not that of the program that was started."""
        p = subprocess.Popen([self.script(self.stub, "import os; print(os.getpid())")], env=env, stdout=subprocess.PIPE)
        return int(p.communicate(timeout=30)[0]) != p.pid

    def test_another_locale_or_a_python_setting_starts_the_real_python(self):
        self.assertTrue(self.served(self.env))
        for change in ({"LC_ALL": "C" if self.env.get("LC_ALL") != "C" else "POSIX"}, {"PYTHONUTF8": "1"}):
            self.assertFalse(self.served({**self.env, **change}), change)

    def test_a_path_without_python3_breaks_a_fake_as_before(self):
        # bin/task giving gh a broken PATH is a bug the fakes find, because they start with `env python3`
        script = self.script(self.stub, "print('ran')")
        bare = self.root / "bin"
        bare.mkdir()
        r = subprocess.run([script], env={**self.env, "PATH": str(bare)}, capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (127, ""), r.stderr)
        self.assertIn("python3", r.stderr)
        (bare / "python3").write_text("#!/bin/sh\necho another python3\n")
        (bare / "python3").chmod(0o755)
        r = subprocess.run([script], env={**self.env, "PATH": f"{bare}:/bin"}, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout, "another python3\n")

    def test_bin_task_that_cannot_start_is_not_served(self):
        asked = []
        run = fast.served_run(lambda *a, **kw: asked.append(a), self.zygote.path, 2)
        self.assertEqual(run([str(fast.BIN), "--version"], env=self.env, capture_output=True, text=True).returncode, 0)
        self.assertEqual(asked, [])
        run([str(fast.BIN), "--version"], env={**self.env, "PATH": "/nowhere"}, capture_output=True)
        broken = self.root / "task"
        for text, mode in (("#!/usr/bin/env python3\n", 0o644), ("#!/usr/bin/python\n", 0o755)):
            broken.write_text(text)
            broken.chmod(mode)
            with unittest.mock.patch.object(fast, "BIN", broken):
                run([str(broken)], env=self.env, capture_output=True)
        self.assertEqual(len(asked), 3)

    def test_a_killed_program_is_gone_with_its_script(self):
        for sig in (signal.SIGKILL, signal.SIGTERM):
            out = self.root / f"beats-{sig}"
            p = subprocess.Popen([self.script(self.stub, "import sys, time\nwhile True:\n"
                                              "    open(sys.argv[1], 'a').write('.'); time.sleep(0.02)"), str(out)])
            self.addCleanup(p.kill)
            end = time.time() + 20
            while not out.exists() and time.time() < end:
                time.sleep(0.02)
            p.send_signal(sig)
            self.assertEqual(p.wait(timeout=20), -sig)
            end, size = time.time() + 20, -1  # a busy Mac may take a while to stop it; one that goes on never holds still
            while size != out.stat().st_size and time.time() < end:
                size = out.stat().st_size
                time.sleep(0.5)
            self.assertEqual(out.stat().st_size, size, "the script went on after its program was killed")

    def test_a_program_killed_while_it_asks_leaves_no_output_open(self):
        out, end = os.pipe()
        self.addCleanup(os.close, out)
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(f"{self.zygote.path}0")
            socket.send_fds(conn, [struct.pack("=II", 100, 1)], [end, end, end])
            conn.sendall(b"x")
        os.close(end)
        self.assertTrue(select.select([out], [], [], 10)[0], "a reader would wait for ever")

    def test_a_reader_waits_for_what_the_script_left_running(self):
        # as with a real process: a background child that kept the output open is noticed
        began = time.monotonic()
        self.assertEqual(self.ends(self.stub, "import subprocess; subprocess.Popen(['sh', '-c', 'sleep 1; echo late'])")[1], "late\n")
        self.assertGreater(time.monotonic() - began, 0.9)

    def test_without_the_warm_python_the_real_one_runs(self):
        alone = fast.build_stub(str(self.root), f"{self.folder}/nobody", 1)
        self.assertEqual(self.ends(alone, "print('still here')"), (0, "still here\n", "", None))


@unittest.skipIf(WINDOWS, "tests/fast.py needs fork")
class ProgramsTest(unittest.TestCase):
    """The programs the tests write are links to one file: a test must not be able to change another test's."""
    TEXT = "#!/bin/sh\necho mine\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for owner, name in ((Path, "write_text"), (Path, "write_bytes"), (Path, "chmod"), (os, "chmod")):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
        self.programs = fast.Programs(self.root)
        self.programs.install()
        self.a, self.b = self.root / "a", self.root / "b"
        for path in (self.a, self.b):
            path.write_text(self.TEXT)
            path.chmod(0o755)

    def test_equal_programs_are_one_file_and_run(self):
        self.assertTrue(self.a.samefile(self.b))
        self.assertEqual(subprocess.run([str(self.b)], capture_output=True, text=True).stdout, "mine\n")

    def test_writing_over_one_or_taking_its_x_away_leaves_the_others(self):
        self.a.write_text("#!/bin/sh\necho other\n")
        self.assertEqual((self.a.read_text(), self.b.read_text()), ("#!/bin/sh\necho other\n", self.TEXT))
        self.assertTrue(os.access(self.a, os.X_OK))  # as writing over a file leaves its mode
        self.a.unlink()
        self.a.write_text(self.TEXT)
        self.a.write_bytes(b"\0")
        self.assertEqual((self.a.read_bytes(), self.b.read_text()), (b"\0", self.TEXT))
        self.b.chmod(0o644)
        self.assertFalse(os.access(self.b, os.X_OK))
        self.assertEqual(self.programs.changed(), [])

    def test_two_tests_writing_the_same_new_program_at_once_share_the_one_that_is_kept(self):
        one, two = self.root / "one", self.root / "two"
        rename_too = os.link

        def link(src, dst, **kw):  # the other test gets there first
            if not two.exists() and Path(dst).parent == self.programs.folder:
                with unittest.mock.patch.object(os, "link", rename_too):
                    self.programs.link(two, "#!/bin/sh\n# new\n")
            return rename_too(src, dst, **kw)
        with unittest.mock.patch.object(os, "link", link), unittest.mock.patch.object(os, "getpid", side_effect=range(1, 99)):
            self.programs.link(one, "#!/bin/sh\n# new\n")
        self.assertTrue(one.samefile(two))
        self.assertTrue(self.programs.shared(one))

    def test_a_change_made_some_other_way_is_told(self):
        with open(self.a, "a") as f:
            f.write("# more\n")
        self.assertEqual(len(self.programs.changed()), 1)

    def test_another_file_is_written_as_ever(self):
        self.a.unlink()
        self.a.write_text("plain")
        self.assertEqual((self.a.read_text(), self.a.stat().st_nlink, os.access(self.a, os.X_OK)), ("plain", 1, False))


PROBE = '''
import os, sys, time, unittest

class Probe(unittest.TestCase):
    def test_passes(self): pass
    def test_fails(self): print("what it printed"); self.fail("café 日本語")
    def test_errors(self): raise RuntimeError("boom")
    def test_subtest_fails(self):
        with self.subTest(1): self.fail("inside")
    @unittest.skip("not here")
    def test_skipped(self): pass
    @unittest.expectedFailure
    def test_passes_unexpectedly(self): pass
    def test_process_dies(self): os._exit(0)
    def test_never_ends(self): time.sleep(600)
'''


@unittest.skipIf(WINDOWS, "tests/fast.py needs fork")
class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tests = Path(tmp.name) / "tests"
        self.tests.mkdir()
        for name in ("fast.py", "fast_stub.c", "fast_zygote.py", "run.py"):
            shutil.copy(TESTS / name, self.tests)
        (self.tests / "test_probe.py").write_text(PROBE)
        (Path(tmp.name) / "bin").mkdir()
        shutil.copy(fast.TASK_HUB, Path(tmp.name) / "bin")  # the warm Pythons load what it imports
        self.env = {**os.environ, "TMPDIR": tmp.name}  # its lock is not that of the full run this may be a part of
        self.lock = Path(tmp.name) / "task-hub-tests.lock"

    def fast(self, *args):
        r = subprocess.run([sys.executable, str(self.tests / "fast.py"), *args], capture_output=True, text=True,
                           cwd=self.tests, env=self.env, stdin=subprocess.DEVNULL, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_a_full_run_waits_for_another_one_and_a_named_run_does_not(self):
        self.lock.write_text(str(os.getpid()))  # this test, alive, holds it
        self.assertNotIn("waiting", self.fast("test_passes")[1])
        p = subprocess.Popen([sys.executable, str(self.tests / "fast.py"), "--without", "_"], cwd=self.tests, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.kill)
        self.assertIn("waiting for the full test run", p.stdout.readline())
        self.lock.unlink()
        self.assertIn("no tests match", p.communicate(timeout=30)[0])
        self.assertFalse(self.lock.exists())

    def test_every_way_to_fail_is_a_failure(self):
        code, out = self.fast("-j", "8", "--limit", "3", "--json", "out.json")
        self.assertEqual(code, 1, out)
        went = {t["id"].rsplit(".", 1)[1]: t for t in json.loads((self.tests / "out.json").read_text())["tests"]}
        self.assertEqual({name for name, t in went.items() if t["failed"]},
                         {"test_fails", "test_errors", "test_subtest_fails", "test_passes_unexpectedly",
                          "test_process_dies", "test_never_ends"}, out)
        self.assertEqual(went["test_skipped"]["skipped"], ["not here"])
        for text in ("café 日本語", "what it printed", "boom", "inside", "still running after 3", "8 tests, 6 failed, 1 skipped"):
            self.assertIn(text, out)

    def test_a_test_file_does_not_see_what_another_one_loaded(self):
        (self.tests / "test_loads.py").write_text("import urllib.request, unittest\nclass A(unittest.TestCase):\n    def test_a(self): pass\n")
        (self.tests / "test_probe.py").write_text("import unittest, urllib\nclass B(unittest.TestCase):\n"
                                                  "    def test_forgot(self): urllib.request.Request('http://x')\n")
        code, out = self.fast()
        self.assertEqual(code, 1, out)
        self.assertIn("has no attribute 'request'", out)

    def test_a_test_file_that_cannot_be_read_fails(self):
        (self.tests / "test_broken.py").write_text("import no_such_module\n")
        code, out = self.fast("test_passes", "test_broken", "--without", "unexpectedly")
        self.assertEqual(code, 1, out)
        self.assertIn("no_such_module", out)
        self.assertIn("2 tests, 1 failed", out)

    def test_a_run_that_passes_or_matches_nothing(self):
        self.assertEqual(self.fast("test_passes", "--without", "unexpectedly")[0], 0)
        self.assertEqual(self.fast("no_such_test")[0], 1)

    def test_the_fakes_it_serves_are_in_their_test_files(self):
        """Renamed there, they would stop every run of fast.py, and only `macos-fast` runs it."""
        for name, fakes in fast.SERVED.items():
            module = importlib.import_module(name)
            for fake in fakes:
                self.assertTrue(getattr(module, fake, "").startswith(tuple(fast.SHEBANGS)), f"{name}.{fake}")

    def test_the_parts_of_several_machines_are_the_whole_suite(self):
        (self.tests / "test_probe.py").write_text(textwrap.dedent('''
            import unittest
            class Probe(unittest.TestCase):
                pass
            for i in range(7):
                setattr(Probe, f"test_{i}", lambda self: None)
            setattr(Probe, "test_skip", unittest.skip("no")(lambda self: None))
            '''))
        for i in (1, 2, 3):
            self.assertEqual(self.fast("--shard", f"{i}/3", "--seed", str(i), "--json", f"{i}.json")[0], 0)
        parts = ["1.json", "2.json", "3.json"]
        code, out = self.fast("--check", "--may-skip", "^no$", *parts)
        self.assertEqual(code, 0, out)
        self.assertIn("8 of 8 tests in 3 parts, 1 times each, 0 failures, 1 skipped", out)
        for args, why in ((["--may-skip", "Windows", *parts], "skipped: test_probe.Probe.test_skip: no"), (parts[:2], "never ran"),
                          ([*parts, "1.json"], "others 2")):
            code, out = self.fast("--check", *args)
            self.assertEqual(code, 1, out)
            self.assertIn(why, out)


if __name__ == "__main__":
    unittest.main()
