"""task-rs tui, driven the way a person does, in a real terminal (a PTY): `g` (Lazygit in the selected task's worktree)
and the full-screen reader (Enter, i, d, l). FramesTest drives `task-rs tui --frames` over pipes instead, next to one in
a PTY to compare them.

Each test builds task-rs (cargo, debug) once, then runs `task-rs tui` in a PTY with a temporary HOME: a config, a
local board, runs/<id>.json, logs and real git worktrees. `lazygit` on PATH is a fake that records where and how it ran
(working directory, arguments, whether its stdin and stdout are a terminal, the terminal's mode), talks to the
person through the terminal, and can change the board or exit with a code meanwhile. `gh` (TASK_GH) notes any call:
the reader may ask it for an Issue's comments and a PR's size only, and the fake of IssueCommentsTest and
DecisionViewTest answers that. `task` (TASK_RS_TASK) is missing, or the fake of ActionsTest, which notes how it ran.
What herdr and Rex set in their panes is taken out of the environment, and TASK_REX=0 is set: run inside either, the
tests never open a pane in the real one.
Skipped without cargo, and on Windows (no PTY).
"""
import calendar
import codecs
import contextlib
import hashlib
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUST = ROOT / "rust"
WINDOWS = os.name == "nt"
if not WINDOWS:
    import fcntl
    import pty
    import struct
    import termios
    sys.path.insert(0, str(ROOT / "tests"))
    import test_task  # its fakes; the module, not the class, so that its tests do not run here again

ENTER_ALT, LEAVE_ALT, SHOW_CURSOR = "\x1b[?1049h", "\x1b[?1049l", "\x1b[?25h"
ROWS, COLS = 40, 140
POPUP = (9, 31, 25, 115)  # the confirmation with its border: rows and columns, from tui.rs's size for 40x140
ESCAPE = re.compile(r"\x1b\[([0-9;?]*)([ -/]*)([@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b.", re.S)
_built = None


class Screen:
    """Just enough of a terminal to see what ratatui drew: it moves the cursor, clears, and prints."""

    def __init__(self, rows=ROWS, cols=COLS):
        self.rows, self.cols = rows, cols
        self.grid = [[" "] * cols for _ in range(rows)]
        self.row = self.col = 0
        self.pending = ""

    def feed(self, data):
        data, self.pending = self.pending + data, ""
        at = 0
        while at < len(data):
            c = data[at]
            if c == "\x1b":
                m = ESCAPE.match(data, at)
                # a sequence cut by the read matches only the catch-all "\x1b.": wait for its end too
                cut = m and m.end() == at + 2 and data[at + 1] in "[]()" and len(data) - at < 64
                if not m or cut:
                    self.pending = data[at:]  # the rest comes in the next read
                    return
                if m.group(3) == "H":
                    nums = [int(n) if n else 1 for n in (m.group(1) or "1;1").split(";")] + [1]
                    self.row, self.col = min(nums[0], self.rows) - 1, min(nums[1], self.cols) - 1
                elif m.group(3) == "J" and m.group(1) in ("2", "3"):
                    self.grid = [[" "] * self.cols for _ in range(self.rows)]
                at = m.end()
                continue
            if c == "\r":
                self.col = 0
            elif c == "\n":
                self.row = min(self.row + 1, self.rows - 1)
            elif c >= " ":
                self.put(c)
                if unicodedata.east_asian_width(c) in "WF":  # two columns: "" is the second half of c
                    self.put("")
            at += 1

    def put(self, c):
        """One column. As in a terminal, writing over either half of a wide character blanks its other half."""
        row = self.grid[self.row]
        if self.col < self.cols:
            if row[self.col] == "" and self.col > 0:
                row[self.col - 1] = " "
            if self.col + 1 < self.cols and row[self.col + 1] == "":
                row[self.col + 1] = " "
            row[self.col] = c
        self.col += 1

    def text(self, rows=None, cols=None):
        rows, cols = rows or (0, self.rows), cols or (0, self.cols)
        return "\n".join("".join(self.grid[r][cols[0]:cols[1]]) for r in range(*rows))

FAKE_LAZYGIT = r"""#!/bin/sh
# a fake lazygit: notes how it ran, talks through the terminal, then does what $LG/do says
pwd -P > "$LG/cwd"
printf '%s\n' "$#" "$@" > "$LG/args"
if [ -t 0 ] && [ -t 1 ]; then echo yes > "$LG/tty"; fi
stty -a > "$LG/stty" 2>&1
echo "FAKE-LAZYGIT ready in $(pwd -P)"
IFS= read -r line
echo "$line" > "$LG/input"
echo "FAKE-LAZYGIT got: $line" >&2
if [ -f "$LG/board" ]; then cp "$LG/board" "$LG/../home/.local/state/task-hub/board-cache.json"; rm "$LG/board"; fi
if [ -f "$LG/raw" ]; then stty raw -echo; rm "$LG/raw"; fi
code=0
if [ -f "$LG/exit" ]; then code=$(cat "$LG/exit"); rm "$LG/exit"; fi
exit "$code"
"""


def build():
    """The task-rs binary, built once per process (cargo is quick when nothing changed), or the one TASK_RS_BIN names:
    task-rs-linux.yml tests the file it attaches to a release."""
    global _built
    if _built is None and os.environ.get("TASK_RS_BIN"):
        _built = Path(os.environ["TASK_RS_BIN"]).resolve(strict=True)
    if _built is None:
        env = {**os.environ, "CARGO_TARGET_DIR": str(RUST / "target")}
        r = subprocess.run(["cargo", "build", "--locked", "--quiet"], cwd=RUST, env=env, capture_output=True,
                           text=True, timeout=900, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise AssertionError("cargo build failed:\n" + r.stdout + r.stderr)
        _built = RUST / "target" / "debug" / "task-rs"
    return _built


def read_pty_until_exit(master, p, timeout):
    """All that p wrote to a PTY, read until p exits. The caller keeps its own copy of the PTY's other end open until
    this returns: on macOS the last close of that end drops what is still unread, so had the test closed its copy
    first, a p that wrote and exited before that close (as under load, with tests side by side) would leave nothing."""
    chunks, end = [], time.monotonic() + timeout
    while True:
        done = p.poll() is not None  # checked before reading: what p wrote before it exited is in the PTY by now
        ready, _, _ = select.select([master], [], [], 0 if done else 0.1)
        if ready:
            chunks.append(os.read(master, 65536))
        elif done:
            return b"".join(chunks)
        elif time.monotonic() > end:
            p.kill()
            p.wait(timeout=5)
            raise AssertionError(f"still running after {timeout}s; it wrote: {b''.join(chunks)!r}")


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, stdin=subprocess.DEVNULL)


def item(number, title, status, repo="someone/app"):
    return {"id": f"item{number}", "updatedAt": f"2026-10-0{number % 9 + 1}T00:00:00Z",
            "content": {"number": number, "title": title, "url": f"https://github.com/someone/tasks/issues/{number}",
                        "body": "### Goal\nsomething", "state": "OPEN", "repository": {"nameWithOwner": "someone/tasks"},
                        "blockedBy": {"nodes": []}},
            "status": {"name": status}, "repo": {"text": repo}, "agent": {"text": ""}, "base": {"text": "main"}}


def snapshot(root):
    seen = {}
    for parent, dirs, files in os.walk(root):
        for f in files:
            path = Path(parent, f)
            seen[os.path.relpath(path, root)] = (path.stat().st_mtime_ns, path.read_bytes())
    return seen


@unittest.skipIf(WINDOWS, "needs a PTY")
@unittest.skipUnless(shutil.which("cargo"), "needs cargo to build task-rs")
class TuiCase(unittest.TestCase):
    def setUp(self):
        outside = unittest.mock.patch.dict(os.environ, {"TASK_REX": "0"})
        outside.start()
        self.addCleanup(outside.stop)
        for name in [k for k in os.environ if k.startswith(test_task.OUTSIDE_DISPLAY)]:
            del os.environ[name]
        self.binary = build()
        self.tmp = Path(tempfile.mkdtemp(prefix="task-rs-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home, self.lg = self.tmp / "home", self.tmp / "lg"
        self.lg.mkdir()
        config = self.home / ".config" / "task-hub" / "config.ini"
        config.parent.mkdir(parents=True)
        config.write_text("[board]\nproject = someone/7\nissues = someone/tasks\n")
        self.state = self.home / ".local" / "state" / "task-hub"
        (self.state / "runs").mkdir(parents=True)
        (self.state / "events.jsonl").write_text("")
        # the repository and one worktree per task, as task-hub makes them
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "base")
        self.worktrees = self.tmp / "worktrees"
        # a PATH with the fake lazygit and the tools task-rs and the fake need, but never a real lazygit
        self.bin, tools = self.tmp / "bin", self.tmp / "tools"
        self.bin.mkdir()
        tools.mkdir()
        for tool in ("git", "ps", "date", "sh", "stty", "cat", "cp", "rm", "pwd", "printf", "sleep"):
            found = shutil.which(tool)
            if found:
                (tools / tool).symlink_to(found)
        self.path = f"{self.bin}{os.pathsep}{tools}"
        self.gh_calls = self.tmp / "gh-calls"
        gh = self.tmp / "gh"
        gh.write_text(f'#!/bin/sh\necho "$@" >> "{self.gh_calls}"\nexit 1\n')
        gh.chmod(0o755)
        self.out, self.pid, self.fd, self.mark, self.screen = "", None, None, 0, Screen()

    def tearDown(self):
        # the terminal is closed before the wait: a killed process can hang exiting while its output goes unread
        if self.pid:
            try:
                os.kill(self.pid, 9)
            except ProcessLookupError:
                pass
        if self.fd is not None:
            os.close(self.fd)
        end = time.time() + 10
        while self.pid and time.time() < end:
            try:
                if os.waitpid(self.pid, os.WNOHANG)[0]:
                    break
            except ChildProcessError:
                break
            time.sleep(0.1)

    # ---------- the board, the runs, the fake ----------

    def board(self, *items):
        return {"key": ["someone", "7", "someone/tasks"], "fetched_at": time.time(), "items": list(items)}

    def write_board(self, *items):
        (self.state / "board-cache.json").write_text(json.dumps(self.board(*items)))

    def worktree(self, number):
        wt = self.worktrees / str(number)
        git(self.repo, "worktree", "add", "-q", "-b", f"task/{number}", str(wt))
        return wt

    def run_file(self, number, worktree, **extra):
        run = {"repo": "someone/app", "worktree": str(worktree), "branch": f"task/{number}",
               "log": str(self.state / "logs" / f"{number}.log"), "started": "2026-10-01T00:00:00Z", "pid": 0, **extra}
        (self.state / "runs" / f"{number}.json").write_text(json.dumps(run))

    def install_fake(self):
        fake = self.bin / "lazygit"
        fake.write_text(FAKE_LAZYGIT)
        fake.chmod(0o755)

    def fake_ran(self):
        return (self.lg / "cwd").exists()

    def reset_fake(self):
        for f in self.lg.iterdir():
            f.unlink()

    # ---------- the terminal ----------

    def env(self):
        return {"HOME": str(self.home), "PATH": self.path, "TERM": "xterm-256color", "LG": str(self.lg),
                "TASK_GH": str(self.tmp / "gh"), "TASK_RS_TASK": str(self.tmp / "task"), "LANG": "en_US.UTF-8",
                "TMPDIR": str(self.tmp), "TASK_REX": "0"}

    def start(self, then_stty=False, rows=ROWS, cols=COLS):
        """task-rs tui in a PTY (40x140 unless told); with then_stty, a shell runs it, and notes its process id
        and the terminal's mode before it starts and after it ends."""
        env = self.env()
        argv = [str(self.binary), "tui"]
        if then_stty:
            argv = ["/bin/sh", "-c", f'stty -a > "{self.lg}/before"; '
                                     f'/bin/sh -c \'echo $$ > "{self.lg}/pid"; exec "$0" tui\' "$0"; '
                                     f'echo "task-rs exited $?"; stty -a > "{self.lg}/after"; '
                                     f'echo AFTER-STTY', str(self.binary)]
        pid, fd = pty.fork()
        if pid == 0:
            try:
                fcntl.ioctl(1, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd, self.screen = pid, fd, Screen(rows, cols)
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.wait_screen("needs you")

    def read(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([self.fd], [], [], max(0.0, end - time.time()))
            if not ready:
                break
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            text = self.decoder.decode(chunk)  # a character cut by the read waits for its other bytes
            self.out += text
            self.screen.feed(text)
            return True
        return False

    def expect(self, text, timeout=15):
        """Waits until text prints after the last key press (escape sequences aside); returns that raw output.
        For what is printed in one piece: the fake's lines, and the status line drawn again after a full redraw."""
        end = time.time() + timeout
        while text not in self.plain(self.out[self.mark:]):
            if time.time() > end:
                self.fail(f"{text!r} did not print in time; output since the key:\n{self.plain(self.out[self.mark:])}")
            self.read(0.2)
        return self.out[self.mark:]

    def wait_screen(self, text, where=None, timeout=15):
        """Waits until text is on the screen (in a region: the status line, the confirmation); returns that text."""
        end = time.time() + timeout
        while True:
            shown = where() if where else self.screen.text()
            if text in shown:
                while self.read(0.1):  # the rest of the frame that showed it
                    pass
                shown = where() if where else self.screen.text()
                if text in shown:
                    return shown
            if time.time() > end:
                self.fail(f"{text!r} is not on the screen:\n{self.screen.text()}")
            self.read(0.2)

    def status(self):
        """The last 3 rows, where the keys and the status line are (it wraps when long), joined again."""
        return re.sub(r"\s+", " ", self.screen.text(rows=(self.screen.rows - 3, self.screen.rows)))

    def popup(self):
        """The confirmation's text and its border's titles, its wrapped lines joined again."""
        text = re.sub(r"[│─┌┐└┘]", " ", self.screen.text(rows=POPUP[:2], cols=POPUP[2:]))
        return re.sub(r"\s+", " ", text).strip()

    def click(self, text):
        """Clicks where text starts on the screen (each cell of the grid is a column; "" is a wide one's second)."""
        for row, cells in enumerate(self.screen.grid):
            at = "".join(cells).find(text)
            if at >= 0:
                starts = [len("".join(cells[:col])) for col in range(len(cells))]
                return self.press(click(row, starts.index(at)))
        self.fail(f"{text!r} is not on the screen:\n{self.screen.text()}")

    def settle(self, seconds=1.0):
        end = time.time() + seconds
        while time.time() < end:
            self.read(0.1)

    def press(self, keys):
        self.mark = len(self.out)
        os.write(self.fd, keys.encode())

    @staticmethod
    def plain(s):
        return ESCAPE.sub("", s)

    def wait_exit(self, timeout=15):
        """The exit code, reading the terminal meanwhile: a full PTY would block the last writes."""
        end = time.time() + timeout
        while time.time() < end:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.read(0.3)
                self.pid = None
                return os.waitstatus_to_exitcode(status)
            self.read(0.1)
        self.fail(f"task-rs did not exit; the screen:\n{self.screen.text()}")

    def quit(self):
        self.press("q")
        return self.wait_exit()

    def assert_responsive(self, number):
        """The board takes single keys again (raw mode): l alone, no Enter, opens the selected card's log in the
        reader, and Esc goes back to the board."""
        self.press("l")
        self.wait_screen(f"#{number} ", self.header)
        self.wait_screen("Log", self.header)
        self.press("\x1b")
        self.wait_screen(" Details ")

    def header(self):
        return self.screen.text(rows=(0, 1))


class LazygitHandoffTest(TuiCase):

    def test_g_confirms_then_lends_the_terminal_to_lazygit_in_the_worktree_and_comes_back(self):
        wt5, wt6 = self.worktree(5), self.worktree(6)
        self.run_file(5, wt5)
        self.run_file(6, wt6)
        self.write_board(item(5, "Alpha", "In progress"), item(6, "Beta", "In review"))
        self.install_fake()
        before_runs, before_wt = snapshot(self.state / "runs"), snapshot(wt6)
        self.start()

        self.press("g")  # In review first: #6 is selected
        self.wait_screen("Open Lazygit? It can change Git")
        shown = self.wait_screen("Quit Lazygit to come back to the board.", self.popup)
        for words in ("task #6 Beta", "repo someone/app", "branch task/6", f"worktree {wt6}",
                      "The board stays read only. Lazygit is not: it can stage, commit, reset, check out, rebase and "
                      "push. This note does not stop it.", "d shows all the task changed since its base",
                      "g or ⏎ open Lazygit · any other key cancels"):
            self.assertIn(words, shown)
        self.assertNotIn("An agent is running", shown)
        self.assertFalse(self.fake_ran(), "it opened Lazygit before the confirmation")

        # meanwhile the board changes: a new card above #6, so its row moves
        (self.lg / "board").write_text(json.dumps(self.board(
            item(7, "Gamma", "In review"), item(5, "Alpha", "In progress"), item(6, "Beta", "In review"))))
        self.press("g")
        handed = self.expect("FAKE-LAZYGIT ready")
        self.assertIn(SHOW_CURSOR, handed)
        self.assertIn(LEAVE_ALT, handed)  # the board's screen is released before Lazygit starts
        self.assertIn("task-rs: Lazygit in #6", handed)
        self.press("hello there\r")  # typed into Lazygit, through the terminal
        back = self.expect("back from Lazygit in #6")
        self.assertIn("FAKE-LAZYGIT got: hello there", back)  # its stderr reaches the terminal too
        self.assertIn(ENTER_ALT, back)

        self.assertEqual((self.lg / "cwd").read_text().strip(), str(wt6.resolve()))
        self.assertEqual((self.lg / "args").read_text().split("\n")[0], "0")  # no arguments, no shell string
        self.assertEqual((self.lg / "tty").read_text().strip(), "yes")
        flags = (self.lg / "stty").read_text().split()
        self.assertIn("icanon", flags)  # task-rs's raw mode was off while Lazygit ran
        self.assertIn("echo", flags)
        self.assertEqual((self.lg / "input").read_text().strip(), "hello there")

        # the board is back in raw mode with #6 still selected: a second g goes to #6's worktree, not the new top card
        self.wait_screen("Gamma")
        self.assert_responsive("6")
        self.reset_fake()
        self.press("g")
        self.wait_screen("task #6 Beta", self.popup)
        self.press("g")
        self.expect("FAKE-LAZYGIT ready")
        self.press("\r")
        self.expect("back from Lazygit in #6")
        self.assertEqual((self.lg / "cwd").read_text().strip(), str(wt6.resolve()))

        self.assertEqual(self.quit(), 0)
        self.assertEqual(snapshot(self.state / "runs"), before_runs)  # no run file written
        self.assertEqual(snapshot(wt6), before_wt)  # task-rs ran no Git command that writes
        self.assertFalse(self.gh_calls.exists(), "task-rs called gh")

    def test_an_agent_running_in_the_worktree_is_a_warning_not_a_block(self):
        wt = self.worktree(5)
        agent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "_run"])
        self.addCleanup(lambda: (agent.kill(), agent.wait()))
        self.run_file(5, wt, pid=agent.pid, stage="agent")
        self.write_board(item(5, "Alpha", "In progress"))
        self.install_fake()
        self.start()
        self.press("g")
        shown = self.wait_screen("Quit Lazygit to come back to the board.", self.popup)
        self.assertIn("An agent is running in this worktree (agent). Inspect only: staging, committing, reset, "
                      "checkout and rebase can interfere with it.", shown)
        self.assertIn("This note does not stop it", shown)
        self.press("g")
        self.expect("FAKE-LAZYGIT ready")
        self.press("\r")
        self.expect("back from Lazygit in #5")
        self.assertEqual((self.lg / "cwd").read_text().strip(), str(wt.resolve()))
        self.assertIsNone(agent.poll(), "the agent was stopped")
        self.assertEqual(self.quit(), 0)

    def test_any_other_key_cancels(self):
        self.run_file(5, self.worktree(5))
        self.write_board(item(5, "Alpha", "In progress"))
        self.install_fake()
        self.start()
        self.press("g")
        self.wait_screen("Open Lazygit?")
        self.press("x")
        self.wait_screen("Lazygit not opened", self.status)
        self.assertNotIn("Open Lazygit?", self.screen.text())
        self.press("g")
        self.wait_screen("Open Lazygit?")
        self.press("\x1b")
        self.settle(1)
        self.assertNotIn("Open Lazygit?", self.screen.text())
        self.assertFalse(self.fake_ran())
        self.assertEqual(self.quit(), 0)

    def test_nonzero_exit_and_a_crash_in_raw_mode_leave_a_usable_board_and_terminal(self):
        self.run_file(5, self.worktree(5))
        self.write_board(item(5, "Alpha", "In progress"))
        self.install_fake()
        self.start(then_stty=True)
        (self.lg / "exit").write_text("3")
        (self.lg / "raw").write_text("")  # it leaves the terminal in raw mode without echo, as a crash would
        self.press("gg")
        self.expect("FAKE-LAZYGIT ready")
        self.press("\r")
        self.expect("FAKE-LAZYGIT got:")  # what it printed stays on the screen until Enter
        self.expect("Lazygit did not end normally (see above). Press Enter to return to the board.")
        self.settle(0.5)
        self.assertNotIn(ENTER_ALT, self.out[self.mark:])
        self.press("\r")
        back = self.expect("Lazygit exited with code 3 in #5")
        self.assertIn(ENTER_ALT, back)
        self.assert_responsive("5")
        self.press("q")
        self.expect("AFTER-STTY")
        after = self.out[self.mark:]
        self.assertIn("task-rs exited 0", after)
        self.assertIn(LEAVE_ALT, after)
        flags = (self.lg / "after").read_text().split()
        self.assertIn("icanon", flags)  # the shell gets back the terminal as it was before the TUI
        self.assertIn("echo", flags)
        self.assertEqual(self.wait_exit(), 0)

    def test_lazygit_that_cannot_start(self):
        self.run_file(5, self.worktree(5))
        self.write_board(item(5, "Alpha", "In progress"))
        broken = self.bin / "lazygit"
        broken.write_text("#!/nonexistent/interpreter\n")
        broken.chmod(0o755)
        self.start()
        self.press("gg")
        back = self.expect("cannot start Lazygit")
        self.assertIn(ENTER_ALT, back)
        self.assert_responsive("5")
        self.assertEqual(self.quit(), 0)

    def test_missing_lazygit_is_explained_and_nothing_is_handed_over(self):
        self.run_file(5, self.worktree(5))
        self.write_board(item(5, "Alpha", "In progress"))
        self.start()
        self.press("gg")
        self.wait_screen("lazygit is not on PATH: install it (brew install lazygit, see rust/README.md). Nothing opened",
                         self.status)
        self.assertNotIn(LEAVE_ALT, self.out)
        self.assert_responsive("5")
        self.assertEqual(self.quit(), 0)

    def test_no_worktree_never_opens_another_checkout(self):
        removed = self.worktree(5)
        self.run_file(5, removed)
        git(self.repo, "worktree", "remove", str(removed))  # task watch removed it when the task was Done
        inside = self.repo / "sub"  # a directory inside the main checkout, not a worktree of its own
        inside.mkdir()
        self.run_file(6, inside)
        plain_dir = self.tmp / "plain"  # not Git at all
        plain_dir.mkdir()
        self.run_file(7, plain_dir)
        # #8 has no run on this machine
        self.run_file(9, self.repo)  # the repository's main checkout
        self.write_board(item(5, "Alpha", "In review"), item(6, "Beta", "Blocked"),
                         item(7, "Gamma", "In progress"), item(8, "Delta", "Ready"), item(9, "Echo", "wait for merge"))
        self.install_fake()
        self.start()
        for expected in ("the worktree of #5 is gone", "is inside another checkout", "is not a Git worktree",
                         "no worktree recorded for #8", "is a main checkout, not a task worktree"):
            self.press("g")
            self.wait_screen(expected, self.status)
            self.assertNotIn("Open Lazygit?", self.screen.text())
            self.press("j")
        self.assertFalse(self.fake_ran(), "Lazygit opened somewhere")
        self.assertEqual(self.quit(), 0)

    def test_the_worktree_is_checked_again_after_the_confirmation(self):
        wt = self.worktree(5)
        self.run_file(5, wt)
        self.write_board(item(5, "Alpha", "In progress"))
        self.install_fake()
        self.start()
        self.press("g")
        self.wait_screen("Open Lazygit?")
        git(self.repo, "worktree", "remove", str(wt))  # removed while the confirmation is up
        self.press("g")
        self.wait_screen("the worktree of #5 is gone", self.status)
        self.assertFalse(self.fake_ran())
        self.assertEqual(self.quit(), 0)

    def test_coming_back_when_the_task_is_gone_or_the_board_is_empty(self):
        wt5, wt6 = self.worktree(5), self.worktree(6)
        self.run_file(5, wt5)
        self.run_file(6, wt6)
        self.write_board(item(5, "Alpha", "In progress"), item(6, "Beta", "In review"))
        self.install_fake()
        self.start()
        (self.lg / "board").write_text(json.dumps(self.board(item(5, "Alpha", "In progress"))))  # #6 is Done
        self.press("gg")
        self.expect("FAKE-LAZYGIT ready")
        self.press("\r")
        self.expect("back from Lazygit in #6")
        self.reset_fake()
        self.press("g")  # the remaining card is selected
        self.wait_screen("task #5 Alpha", self.popup)
        (self.lg / "board").write_text(json.dumps(self.board()))  # and then nothing is open
        self.press("g")
        self.expect("FAKE-LAZYGIT ready")
        self.press("\r")
        self.expect("back from Lazygit in #5")
        self.wait_screen("no open cards")
        self.press("g")
        self.wait_screen("no card selected: Lazygit not opened", self.status)
        self.assertEqual(self.quit(), 0)


WORDS = " ".join(f"w{n:04}" for n in range(1, 601))  # one logical line, 3600 characters: many rows when wrapped
WHEEL_UP, WHEEL_DOWN = "\x1b[<64;20;10M", "\x1b[<65;20;10M"  # SGR mouse reports, as a terminal sends them
UP, DOWN, LEFT, RIGHT = "\x1b[A", "\x1b[B", "\x1b[D", "\x1b[C"
PGUP, PGDN, HOME, END = "\x1b[5~", "\x1b[6~", "\x1b[H", "\x1b[F"


def click(row, col):
    """A left click on this cell (from 0): the button's press and release, as SGR reports count from 1."""
    return f"\x1b[<0;{col + 1};{row + 1}M\x1b[<0;{col + 1};{row + 1}m"


def with_body(it, body):
    it["content"]["body"] = body
    return it


LAZYGIT_HOLDS_ON = r"""#!/bin/sh
# a fake lazygit that has the terminal as the real one does, and never gives it back
$TRAP
echo $$ > "$LG/lazygit"
stty raw -echo
printf '\033[?1049h\033[?1002h\033[?1004h\033[?25lFAKE-LAZYGIT holds on'
while :; do sleep 0.1; done
"""


class EndingTest(TuiCase):
    """A signal from outside (`kill`, a closed session) ends task-rs as `q` does: the shell after it has the terminal
    as it was."""

    def setUp(self):
        super().setUp()
        self.run_file(5, self.worktree(5))
        self.write_board(item(5, "Alpha", "In progress"))

    def kill(self, sent):
        self.mark = len(self.out)
        os.kill(int((self.lg / "pid").read_text()), sent)

    def assert_given_back(self, sent):
        after = self.expect("AFTER-STTY")
        self.assertIn(f"task-rs exited {128 + sent}", self.plain(after))  # the shell sees which signal it was
        flags = (self.lg / "after").read_text().split()
        for flag in ("icanon", "echo", "isig", "opost"):
            self.assertIn(flag, flags)
        self.assertEqual(flags, (self.lg / "before").read_text().split())
        # the normal screen with its cursor, no reports of the mouse or the focus, and no marks around a paste
        for off, on in ((LEAVE_ALT, ENTER_ALT), (SHOW_CURSOR, "\x1b[?25l"), ("\x1b[?1000l", "\x1b[?1000h"),
                        ("\x1b[?1002l", "\x1b[?1002h"), ("\x1b[?2004l", "\x1b[?2004h")):
            self.assertIn(off, after)
            self.assertGreater(self.out.rfind(off), self.out.rfind(on), repr(off))
        self.assertEqual(self.wait_exit(), 0)

    def test_term_and_hup_give_the_terminal_back_from_the_board_and_from_the_reader(self):
        for sent in (signal.SIGTERM, signal.SIGHUP):
            for reader in (False, True):
                with self.subTest(sent=sent, reader=reader):
                    self.start(then_stty=True)
                    if reader:
                        self.press("i")
                        self.wait_screen("Issue", self.header)
                    self.kill(sent)
                    self.assert_given_back(sent)
                    os.close(self.fd)
                    self.fd = None

    def test_a_signal_while_lazygit_has_the_terminal_ends_it_and_gives_the_terminal_back(self):
        for sent, trap in ((signal.SIGTERM, ""), (signal.SIGHUP, ""), (signal.SIGTERM, "trap '' TERM")):
            with self.subTest(sent=sent, trap=trap):
                fake = self.bin / "lazygit"
                fake.write_text(LAZYGIT_HOLDS_ON.replace("$TRAP", trap))
                fake.chmod(0o755)
                self.start(then_stty=True)
                self.press("g")
                self.wait_screen("Open Lazygit?")
                self.settle(0.5)
                self.press("g")
                self.expect("FAKE-LAZYGIT holds on")
                lazygit = int((self.lg / "lazygit").read_text())
                self.addCleanup(self.end_process, lazygit)
                self.kill(sent)
                self.assert_given_back(sent)
                with self.assertRaises(ProcessLookupError):  # nobody is left to read the shell's keys
                    os.kill(lazygit, 0)
                os.close(self.fd)
                self.fd = None

    def test_a_signal_while_the_screen_waits_for_a_command_gives_the_terminal_back(self):
        fake = self.tmp / "task"  # TASK_RS_TASK: `task open` with no end
        fake.write_text(f'#!/bin/sh\necho $$ > "{self.lg}/open"\nwhile :; do sleep 0.1; done\n')
        fake.chmod(0o755)
        self.start(then_stty=True)
        self.press("o")
        end = time.time() + 15
        while not (self.lg / "open").exists() or not (self.lg / "open").read_text().strip():
            self.assertLess(time.time(), end, "task open did not start")
            self.read(0.1)
        self.addCleanup(self.end_process, int((self.lg / "open").read_text()))
        self.kill(signal.SIGTERM)
        self.assert_given_back(signal.SIGTERM)

    def test_a_terminal_that_closes_ends_it_at_once_and_does_not_keep_a_cpu_busy(self):
        for keys in ("", "i"):
            with self.subTest(keys=keys):
                self.start()
                if keys:
                    self.press(keys)
                    self.wait_screen(" Issue ")
                os.close(self.fd)
                self.fd, closed = None, time.time()
                while True:
                    pid, status, used = os.wait4(self.pid, os.WNOHANG)
                    if pid:
                        break
                    self.assertLess(time.time() - closed, 15, "task-rs outlived its terminal")
                    time.sleep(0.05)
                self.pid = None
                self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGHUP)
                # reading from it again and again until task-rs gave up took 3 seconds of CPU
                self.assertLess(used.ru_utime + used.ru_stime, 1.5)

    def end_process(self, pid):
        """Ends a fake a failed test left behind: only while the number is still this test's process."""
        command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        if str(self.tmp) in command:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def test_ctrl_c_ends_it_from_the_board_the_reader_and_the_question_before_lazygit(self):
        self.install_fake()
        for keys, shown in (("", " Board "), ("i", " Issue "), ("d", " Diff "), ("l", " Log "), ("g", "Open Lazygit?")):
            with self.subTest(keys=keys):
                self.start(then_stty=True)
                if keys:
                    self.press(keys)
                self.wait_screen(shown)
                self.press(CTRL_C)
                after = self.expect("AFTER-STTY")
                self.assertIn("task-rs exited 0", after)
                self.assertIn(LEAVE_ALT, after)
                self.assertEqual((self.lg / "after").read_text(), (self.lg / "before").read_text())
                self.assertEqual(self.wait_exit(), 0)
                os.close(self.fd)
                self.fd = None
        self.assertFalse(self.fake_ran())


class ReaderTest(TuiCase):
    """The full-screen reader in a small terminal: i, d and l open the selected task's Issue, diff and log over
    the whole screen; arrows, pages, Home, End and the wheel scroll it and never change the task; Esc goes back."""

    SMALL = (20, 80)

    def setUp(self):
        super().setUp()
        self.wt = self.worktree(5)
        self.run_file(5, self.wt)
        self.log = self.state / "logs" / "5.log"
        self.log.parent.mkdir()
        self.issue = f"### Goal\nfirst line of the Issue\n{WORDS} END-OF-LONG-LINE\n\nlast line of the Issue"
        self.write_board(with_body(item(5, "Alpha", "In review"), self.issue), item(6, "Beta", "Blocked"))
        self.before = snapshot(self.state / "runs")

    def body(self):
        """The rows between the header and the footer's 3 rows, as text."""
        return self.screen.text(rows=(1, self.screen.rows - 3))

    def page_through(self, key, until, limit=200):
        """Presses key until `until` is on the screen, collecting each screen it showed (the header says where)."""
        seen = self.screen.text()
        for _ in range(limit):
            if until in self.screen.text():
                return seen
            before = self.header()
            self.press(key)
            end = time.time() + 3
            while self.header() == before and time.time() < end:
                self.read(0.1)
            while self.read(0.1):  # the rest of that frame
                pass
            seen += "\n" + self.screen.text()
        self.fail(f"{until!r} never came on the screen; it shows:\n{self.screen.text()}")

    def resize(self, rows, cols):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.screen = Screen(rows, cols)  # ratatui clears and draws everything again at the new size
        self.settle(1)

    def assert_no_gh_and_read_only(self):
        """gh was asked for the Issue's comments at most (the reader shows them), never for the board."""
        calls = self.gh_calls.read_text() if self.gh_calls.exists() else ""
        self.assertEqual(calls.count("api graphql"), calls.count("comments(last: 100)"), calls)
        self.assertEqual(snapshot(self.state / "runs"), self.before)  # no run file written

    # ---------- the tests ----------

    def test_issue_opens_full_screen_and_every_wrapped_word_is_reachable(self):
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.wait_screen("Issue", self.header)
        self.settle(0.5)  # the whole screen drawn
        self.assertIn("#5 Alpha", self.header())
        shown = self.screen.text()
        self.assertNotIn(" Board ", shown)  # the board and the events make room for the Issue
        self.assertNotIn(" Events ", shown)
        self.assertIn("Esc back", self.status())
        self.assertIn("first line of the Issue", self.body())
        # paging down shows every word of the long line, then its end and the last line
        seen = self.page_through(PGDN, "last line of the Issue")
        missing = [w for w in WORDS.split() if w not in seen]
        self.assertEqual(missing, [], "words of the wrapped line that paging never showed")
        self.assertIn("END-OF-LONG-LINE", seen)
        # paging up goes back to the top
        self.page_through(PGUP, "first line of the Issue")
        self.press(END)
        self.wait_screen("last line of the Issue")
        self.press(HOME)
        self.wait_screen("first line of the Issue")
        self.assertNotIn("last line of the Issue", self.screen.text())
        self.assert_no_gh_and_read_only()
        self.assertEqual(self.quit(), 0)

    def test_arrows_and_jk_scroll_the_reader_and_never_change_the_task(self):
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.wait_screen("first line of the Issue")
        for key in (DOWN, "j") * 3:  # past the title, the link and the heading above it
            self.press(key)
            self.settle(0.2)
        self.assertIn("#5 Alpha", self.header())  # still #5, never #6 Beta
        self.assertNotIn("Beta", self.screen.text())
        self.assertNotIn("first line of the Issue", self.screen.text())  # it scrolled instead
        for key in (UP, "k") * 3:
            self.press(key)
            self.settle(0.2)
        self.wait_screen("first line of the Issue")
        self.assertIn("#5 Alpha", self.header())
        # the wheel scrolls too, without changing the task: the terminal reports it in the reader only
        self.assertIn("\x1b[?1000h", self.out)
        for _ in range(4):
            self.press(WHEEL_DOWN)
            self.settle(0.2)
        self.assertNotIn("first line of the Issue", self.screen.text())
        self.assertIn("#5 Alpha", self.header())
        for _ in range(4):
            self.press(WHEEL_UP)
            self.settle(0.2)
        self.wait_screen("first line of the Issue")
        # Esc: the board again, with #5 still selected
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertIn("\x1b[?1000l", self.out[self.mark:])  # the board leaves the mouse to the terminal again
        self.assertIn("▶ #5", self.screen.text())
        self.assertIn("i issue", self.status())
        self.assertEqual(self.quit(), 0)

    def test_the_diff_shows_all_lines_and_scrolls_sideways_to_the_end_of_a_wide_line(self):
        (self.wt / "wide.txt").write_text("".join(f"line {n:03}\n" for n in range(1, 200)))
        git(self.wt, "add", "wide.txt")
        git(self.wt, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "committed by the agent")
        (self.wt / "uncommitted.txt").write_text("x" * 250 + " RIGHT-END-MARKER\n")
        git(self.wt, "add", "-N", "uncommitted.txt")  # intent to add: in the diff, staged nothing
        git(self.repo, "update-ref", "refs/remotes/origin/main", "main")
        time.sleep(1.1)
        os.utime(self.wt / "wide.txt")  # newer, same content: git diff would refresh the index and write it
        git_dir = self.repo / ".git" / "worktrees" / "5"
        before = snapshot(self.wt), snapshot(git_dir)
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("d")
        self.wait_screen("Diff", self.header)
        self.assertIn("#5 Alpha", self.header())
        self.assertNotIn(" Board ", self.screen.text())
        self.wait_screen("wide.txt")
        # all lines, committed and not: the end of the committed file (git lists it after the uncommitted one)
        self.press(END)
        self.wait_screen("+line 199")
        self.press(HOME)
        self.wait_screen("uncommitted.txt")
        self.assertNotIn("RIGHT-END-MARKER", self.screen.text())  # the wide line goes past the right edge
        self.page_through(RIGHT, "RIGHT-END-MARKER", limit=80)
        self.assertIn("#5 Alpha", self.header())
        self.page_through(LEFT, "diff --git", limit=80)
        self.assertEqual(self.quit(), 0)
        self.assert_no_gh_and_read_only()
        self.assertEqual((snapshot(self.wt), snapshot(git_dir)), before)  # no git add, no index written, no lock

    def test_the_log_follows_new_output_only_at_the_bottom(self):
        self.log.write_text("".join(f"log line {n:03}\n" for n in range(1, 301)))
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("l")
        self.wait_screen("log line 300")  # it opens at the end
        self.assertIn("Log", self.header())
        with self.log.open("a") as f:
            f.write("log line 301 FOLLOWED\n")
        self.wait_screen("log line 301 FOLLOWED", timeout=5)  # at the bottom, it follows
        # scroll up: following pauses, and new output does not pull the view down
        self.press(PGUP)
        self.settle(0.3)
        self.assertNotIn("FOLLOWED", self.screen.text())
        top = self.body().split("\n")[0]
        with self.log.open("a") as f:
            f.write("log line 302 NOT-PULLED\n")
        self.settle(2)
        self.assertNotIn("NOT-PULLED", self.screen.text())
        self.assertEqual(self.body().split("\n")[0], top, "the view moved while reading older output")
        self.assertIn("paused", self.header())
        # back at the bottom, it follows again
        self.press(END)
        self.wait_screen("log line 302 NOT-PULLED")
        with self.log.open("a") as f:
            f.write("log line 303 FOLLOWED AGAIN\n")
        self.wait_screen("log line 303 FOLLOWED AGAIN", timeout=5)
        self.assertEqual(self.quit(), 0)

    def test_a_reload_then_a_resize_keeps_the_line_at_the_top(self):
        self.log.write_text("".join(f"log line {n:03} " + "x" * 90 + "\n" for n in range(1, 301)))  # 2 rows at 80

        def top_line():
            """The log line on the top row, which may be its second row."""
            rows = self.body().split("\n")
            first = next(i for i, r in enumerate(rows) if r.startswith("log line "))
            return int(rows[first].split()[2]) - (1 if first else 0)

        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("l")
        self.wait_screen("log line 300")
        for _ in range(10):
            self.press(PGUP)
        self.settle(0.5)
        top = top_line()
        self.assertLess(top, 250)
        with self.log.open("a") as f:
            f.write("log line 301 NEW\n")
        self.settle(1)
        self.assertEqual(top_line(), top)  # new output did not move it
        with self.log.open("a") as f:  # read again in the same frame as the resize
            f.write("log line 302 NEW\n")
        self.resize(20, 120)
        self.wait_screen("paused", self.header)
        self.assertEqual(top_line(), top, "the resize moved the reader to another line")
        self.assertTrue(self.body().startswith(f"log line {top:03}"))
        self.assertEqual(self.quit(), 0)

    def test_a_view_resized_away_comes_back_at_the_same_words(self):
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.wait_screen("first line of the Issue")
        self.press(PGDN)
        self.press(PGDN)
        self.wait_screen("33-48", self.header)
        first = int(self.body().split()[0][1:])  # the first word on the top row, w0352 -> 352
        self.press("l")
        self.wait_screen("Log", self.header)
        self.resize(20, 120)
        self.press("i")
        self.wait_screen("Issue", self.header)
        now = int(self.body().split()[0][1:])
        # within a long line the place is kept in proportion: up to 2 rows (40 words at 120 columns) off
        self.assertTrue(first - 40 <= now <= first + 20, f"came back at w{now:04}, not near w{first:04}")
        self.assertEqual(self.quit(), 0)

    def test_the_diff_never_writes_the_index_even_when_git_would_refresh_it(self):
        (self.wt / "a.txt").write_text("a\n")
        git(self.wt, "add", "a.txt")
        git(self.wt, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "c")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "task/5")  # nothing committed since the base
        (self.wt / "b.txt").write_text("b\n")
        git(self.wt, "add", "-N", "b.txt")
        time.sleep(1.1)
        os.utime(self.wt / "a.txt")  # same content, newer time: git diff refreshes the index and writes it back
        git_dir = self.repo / ".git" / "worktrees" / "5"
        before = snapshot(git_dir)
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("d")
        self.wait_screen("+b")  # the uncommitted change, read through a copy of the index
        self.assertNotIn("a.txt", self.screen.text())
        self.assertEqual(self.quit(), 0)
        self.assertEqual(snapshot(git_dir), before)
        self.assertEqual([f.name for f in self.tmp.glob("task-rs-*.index*")], [])  # the copy is removed

    def test_enter_d_l_switch_the_reader_and_keep_each_position(self):
        self.log.write_text("".join(f"log line {n:03}\n" for n in range(1, 301)))
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.wait_screen("first line of the Issue")
        self.press(END)
        self.wait_screen("last line of the Issue")
        self.press("l")
        self.wait_screen("log line 300")
        self.press("d")
        self.wait_screen("Diff", self.header)
        self.press("i")
        self.wait_screen("Issue", self.header)
        self.wait_screen("last line of the Issue")  # where it was
        self.assertIn("#5 Alpha", self.header())
        self.assertEqual(self.quit(), 0)

    def test_resize_and_shrinking_content_keep_a_valid_position(self):
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.press(END)
        self.wait_screen("last line of the Issue")
        self.resize(30, 120)
        self.wait_screen("last line of the Issue")
        self.resize(14, 50)
        self.wait_screen("last line of the Issue")
        self.press(PGUP)
        self.settle(0.3)
        self.press(END)
        self.wait_screen("last line of the Issue")
        # the Issue gets much shorter while the end of the old one is shown
        self.write_board(with_body(item(5, "Alpha", "In review"), "### Goal\nshort now"), item(6, "Beta", "Blocked"))
        self.wait_screen("short now", timeout=5)
        self.assertIn("#5 Alpha", self.header())
        self.press(PGUP)
        self.press(PGDN)
        self.press(DOWN)
        self.wait_screen("short now")
        self.assertEqual(self.quit(), 0)

    def test_a_task_that_leaves_the_board_is_not_replaced_by_another(self):
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.wait_screen("first line of the Issue")
        self.write_board(item(6, "Beta", "Blocked"))  # #5 is Done
        self.wait_screen("no longer on the local board", timeout=5)
        self.assertIn("#5", self.header())
        self.assertNotIn("Beta", self.screen.text())
        self.press(DOWN)
        self.press("l")
        self.settle(0.5)
        self.assertNotIn("Beta", self.screen.text())
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertIn("▶ #6", self.screen.text())  # back on the board, a card that is still there
        self.assertEqual(self.quit(), 0)

    def test_no_worktree_no_run_and_no_lazygit_are_explained_in_the_reader(self):
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("j")  # #6 has no run on this machine
        self.press("d")
        self.wait_screen("no worktree for this task on this machine")
        self.assertIn("#6 Beta", self.header())
        self.press("l")
        self.wait_screen("no run of this task on this machine")
        self.press("g")
        self.wait_screen("no worktree recorded for #6", self.status)
        self.assertIn("#6 Beta", self.header())  # still reading #6
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertIn("▶ #6", self.screen.text())
        self.press("k")  # #5 has a worktree, but there is no lazygit on PATH
        self.press("i")
        self.wait_screen("first line of the Issue")
        self.press("gg")
        self.wait_screen("lazygit is not on PATH", self.status)
        self.assertIn("Issue", self.header())
        self.assertIn("#5 Alpha", self.header())
        self.assertNotIn(LEAVE_ALT, self.out)  # the terminal was never handed over
        self.assertEqual(self.quit(), 0)
        self.assert_no_gh_and_read_only()

    def test_g_from_the_reader_comes_back_to_the_same_view_and_position(self):
        self.install_fake()
        self.start(rows=self.SMALL[0], cols=self.SMALL[1])
        self.press("i")
        self.wait_screen("first line of the Issue")
        self.press(PGDN)
        self.settle(0.3)
        before = self.body()
        self.assertNotIn("first line of the Issue", before)
        self.press("g")
        self.wait_screen("Open Lazygit?")
        self.press("g")
        self.expect("FAKE-LAZYGIT ready")
        self.press("\r")
        self.expect("back from Lazygit in #5")
        self.wait_screen("Issue", self.header)
        self.settle(0.5)
        self.assertEqual(self.body(), before, "the reader did not come back where it was")
        self.assertEqual((self.lg / "cwd").read_text().strip(), str(self.wt.resolve()))
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertIn("▶ #5", self.screen.text())
        self.assertEqual(self.quit(), 0)
        self.assert_no_gh_and_read_only()


class BrokenConfigTest(TuiCase):
    """config.ini broken while the TUI runs: an error on the status line, never an exit that leaves the terminal in
    raw mode on the other screen. The config is read again on every reload, and by `f` in its own thread."""

    def setUp(self):
        super().setUp()
        self.config = self.home / ".config" / "task-hub" / "config.ini"
        self.good = self.config.read_text()

    def test_a_reload_and_f_show_the_error_and_the_board_comes_back_once_it_is_fixed(self):
        self.write_board(item(5, "Alpha", "Ready"))
        self.start(then_stty=True)
        self.config.write_text("")
        self.write_board(item(5, "Alpha", "Ready"))  # a board change: the TUI reloads
        self.wait_screen("the board is not configured", self.status)
        self.press("f")  # fails in its thread, then the reload after it shows the same error
        self.settle(1.5)
        self.assertIn("error: the board is not configured", self.status())
        self.assert_responsive("5")
        self.config.write_text(self.good)
        self.write_board(item(5, "Alpha", "Ready"), item(6, "Beta", "Ready"))
        self.wait_screen("Beta")
        self.assertNotIn("error:", self.status())
        self.press("q")
        self.expect("AFTER-STTY")
        after = self.out[self.mark:]
        self.assertIn("task-rs exited 0", after)
        self.assertIn(LEAVE_ALT, after)
        self.assertIn("icanon", (self.lg / "after").read_text().split())
        self.assertEqual(self.wait_exit(), 0)


def local(stamp_or_epoch, year=True):
    """A time as the reader shows it, in this machine's time zone: "2026-10-09 13:09"; without year, "13:09" today
    and "10-09 13:09" before."""
    at = stamp_or_epoch if isinstance(stamp_or_epoch, float) else \
        calendar.timegm(time.strptime(stamp_or_epoch, "%Y-%m-%dT%H:%M:%SZ"))
    t = time.localtime(at)
    if year:
        return time.strftime("%Y-%m-%d %H:%M", t)
    return time.strftime("%H:%M" if t[:3] == time.localtime()[:3] else "%m-%d %H:%M", t)


FAKE_GH = r"""#!/bin/sh
# a fake gh: notes each call, answers the comments query from $GH/comments.json, or fails as $GH/fail says; answers
# `pr view` from $GH/pr.json, or fails without it
echo "$@" >> "$GH/calls"
case "$1 $2" in "pr view") if [ -f "$GH/pr.json" ]; then cat "$GH/pr.json"; exit 0; fi; echo "no such PR" >&2; exit 1 ;; esac
case "$*" in *"comments(last: 100)"*) ;; *) echo "not this one" >&2; exit 1 ;; esac
if [ -f "$GH/fail" ]; then cat "$GH/fail" >&2; exit 1; fi
cat "$GH/comments.json"
"""


class CommentsCase(TuiCase):
    """A board with one card and a fake gh that answers its Issue's comments."""

    HUMAN = {"author": {"login": "alice"}, "createdAt": "2026-10-09T04:09:00Z", "body": "HUMAN-COMMENT please check"}
    REPORT = {"author": {"login": "jyoka"}, "createdAt": "2026-10-10T05:30:00Z",
              "body": "<!-- task-hub report -->\n\n## Report\n\nREPORT-TEXT done\n\n## Please review\n\n- a file"}

    def setUp(self):
        super().setUp()
        self.gh = self.tmp / "ghdir"
        self.gh.mkdir()
        self.gh_calls = self.gh / "calls"
        fake = self.tmp / "gh"  # TASK_GH
        fake.write_text(FAKE_GH.replace("$GH", str(self.gh)))
        fake.chmod(0o755)
        self.write_board(with_body(item(5, "Alpha", "In review"), "### Goal\nGOAL-LINE"))
        self.cache = self.state / "task-rs" / "comments-someone_tasks-5.json"

    def answer(self, *comments):
        (self.gh / "comments.json").write_text(json.dumps({"data": {"repository": {"issue": {"comments": {
            "totalCount": len(comments), "nodes": list(comments)}}}}}))

    def body(self):
        return self.screen.text(rows=(1, self.screen.rows - 3))


class IssueCommentsTest(CommentsCase):
    """The reader's Issue shows the Issue's comments under its Goal. They are read from GitHub (one call) when the
    Issue opens and when f is pressed on it, and kept in task-rs's own file, never in the shared board-cache.json."""

    def test_comments_follow_the_goal_oldest_first_with_author_time_and_the_report_marked(self):
        self.answer(self.HUMAN, self.REPORT)
        board_before = (self.state / "board-cache.json").read_bytes()
        self.start()
        self.press("i")
        self.wait_screen("REPORT-TEXT done")
        shown = self.body()
        human = f"▸ Comment · alice · {local(self.HUMAN['createdAt'])}"  # closed: one line, the start of its body
        report = f"▾ Report · jyoka · {local(self.REPORT['createdAt'])}"  # the newest Report is open
        order = [shown.find(s) for s in ("GOAL-LINE", "Comments (2)", "read from GitHub at", human,
                                         "HUMAN-COMMENT please check", report, "REPORT-TEXT done", "▸ Please review")]
        self.assertNotIn(-1, order, shown)
        self.assertEqual(order, sorted(order), shown)  # the Goal, then the comments, oldest first
        self.assertNotIn("<!-- task-hub", shown)
        rows = shown.split("\n")
        for heading in (human, report):  # a rule above each comment's heading
            at = next(i for i, r in enumerate(rows) if heading in r)
            self.assertTrue(rows[at - 1].startswith("─" * 40), shown)
        calls = self.gh_calls.read_text()
        self.assertEqual(calls.count("api graphql"), 1, calls)  # one call when the Issue opens
        for words in ("owner=someone", "name=tasks", "number=5"):
            self.assertIn(words, calls)
        # f reads them again
        self.answer(self.HUMAN, self.REPORT, {"author": {"login": "bob"}, "createdAt": "2026-10-11T00:00:00Z",
                                              "body": "NEWER-COMMENT"})
        self.press("f")
        self.wait_screen("NEWER-COMMENT")
        self.wait_screen("Comments (3)")
        self.assertEqual(self.quit(), 0)
        # kept in task-rs's own file; the board-cache.json bin/task shares is not touched (the board fetch failed)
        self.assertEqual([c["body"] for c in json.loads(self.cache.read_text())["comments"]][-1], "NEWER-COMMENT")
        self.assertEqual((self.state / "board-cache.json").read_bytes(), board_before)

    def rows_with(self, text):
        return [r for r in self.body().split("\n") if text in r]

    def test_only_the_newest_report_is_open_and_enter_or_o_opens_and_closes_a_comment(self):
        old = {"author": {"login": "jyoka"}, "createdAt": "2026-10-08T00:00:00Z",
               "body": "<!-- task-hub report -->\n\n## Report\n\nOLD-START " + "x " * 80 + "\n\nOLD-END"}
        human = {"author": {"login": "alice"}, "createdAt": "2026-10-09T04:09:00Z",
                 "body": "HUMAN-FIRST " + "y " * 80 + "\n\nHUMAN-END"}
        self.answer(old, human, self.REPORT)
        self.start()
        self.press("i")
        self.wait_screen("REPORT-TEXT done")
        old_head, human_head = f"Report · jyoka · {local(old['createdAt'])}", f"Comment · alice · {local(human['createdAt'])}"
        # the older Report and the person's comment are one line each: their heading and the start of their body
        self.assertTrue(self.rows_with(old_head)[0].startswith("▸ "), self.body())
        self.assertIn("OLD-START", self.rows_with(old_head)[0])
        self.assertTrue(self.rows_with(human_head)[0].startswith("▸ "), self.body())
        self.assertNotIn("OLD-END", self.body())
        self.assertNotIn("HUMAN-END", self.body())
        self.assertIn("▾ Report · jyoka", self.body())
        self.assertIn("▸ Please review", self.body())  # its sections after the first: their headings only
        self.assertNotIn("• a file", self.body())
        self.assertIn("n p comment", self.status())
        # the cursor is on the first heading on screen: Enter opens it, o closes it
        self.press("\r")
        self.wait_screen("OLD-END")
        self.assertTrue(self.rows_with(old_head)[0].startswith("▾ "), self.body())
        self.assertIn("Issue", self.header())  # Enter on a heading stays on the Issue
        self.press("o")
        self.settle(0.5)
        self.assertNotIn("OLD-END", self.body())
        self.assertNotIn("task open", self.status())  # o on a heading is not `task open`
        # n moves the cursor to the next comment: o opens that one, and the others stay as they are
        self.press("n")
        self.settle(0.3)
        self.press("o")
        self.wait_screen("HUMAN-END")
        self.assertNotIn("OLD-END", self.body())
        self.assertIn("REPORT-TEXT done", self.body())
        # p goes back to the older Report, Enter opens it; then n twice, to the newest Report, and Enter closes it
        self.press("p")
        self.settle(0.3)
        self.press("\r")
        self.wait_screen("OLD-END")
        self.press("n")
        self.settle(0.3)
        self.press("n")
        self.settle(0.3)
        self.press("\r")
        self.settle(0.5)
        self.assertNotIn("• a file", self.body())  # only the one line
        self.assertTrue(self.rows_with("Report · jyoka · " + local(self.REPORT["createdAt"]))[0].startswith("▸ "))
        # a reload keeps what was opened and closed
        self.write_board(with_body(item(5, "Alpha", "In review"), "### Goal\nGOAL-LINE RELOADED"))
        self.wait_screen("GOAL-LINE RELOADED", timeout=5)
        self.assertIn("OLD-END", self.body())
        self.assertIn("HUMAN-END", self.body())
        self.assertNotIn("• a file", self.body())  # only the one line
        self.assertEqual(self.quit(), 0)

    def test_a_reports_sections_open_with_enter_or_o_and_all_at_once_with_a(self):
        self.answer(self.REPORT)
        self.start()
        self.press("i")
        self.wait_screen("▸ Please review")
        self.assertNotIn("• a file", self.body())
        self.assertIn("a all sections", self.status())
        self.press("n")  # the cursor, from the comment's heading to its section's
        self.settle(0.3)
        self.press("o")
        self.wait_screen("• a file")
        self.assertNotIn("task open", self.status())
        self.press("\r")
        self.settle(0.5)
        self.assertNotIn("• a file", self.body())
        self.press("a")  # all of them
        self.wait_screen("• a file")
        self.press("a")  # all were open: all closed
        self.settle(0.5)
        self.assertNotIn("• a file", self.body())
        self.assertIn("REPORT-TEXT done", self.body())  # the text before the first heading stays
        self.assertEqual(self.quit(), 0)

    def test_n_and_p_jump_between_comments_and_bring_each_to_the_top(self):
        others = [{"author": {"login": f"c{n}"}, "createdAt": f"2026-10-0{n}T00:00:00Z", "body": f"C{n}-BODY"}
                  for n in range(1, 6)]
        report = {"author": {"login": "jyoka"}, "createdAt": "2026-10-07T00:00:00Z",
                  "body": "<!-- task-hub report -->\n\n## Report\n\n" + "\n".join(f"report line {n:02}" for n in range(1, 41))}
        self.answer(*others, report)
        self.start(rows=20, cols=80)
        self.press("i")
        self.wait_screen("C1-BODY")

        def top_heading():
            rows = self.body().split("\n")
            self.assertTrue(rows[0].startswith("─" * 80), self.body())  # the comment's rule, on the top row
            return rows[1]

        self.press("n")  # the cursor was on c1, the first heading on screen
        self.settle(0.3)
        self.assertIn("Comment · c2 ·", top_heading())
        for _ in range(4):
            self.press("n")
            self.settle(0.2)
        self.assertIn("▾ Report · jyoka", top_heading())
        self.press("p")
        self.settle(0.3)
        self.assertIn("Comment · c5 ·", top_heading())
        # with no heading on screen, p goes to the comment being read, and o is `task open` as before
        self.press(END)
        self.wait_screen("report line 40")
        self.assertNotIn("Comment · ", self.body())
        self.assertNotIn("Report · ", self.body())
        self.press("o")
        self.wait_screen("task open", self.status)
        self.press("p")
        self.settle(0.3)
        self.assertIn("▾ Report · jyoka", top_heading())
        self.assertEqual(self.quit(), 0)

    def test_markdown_is_drawn_for_reading_within_about_100_columns(self):
        goal = "\n".join([
            "## Big heading", "#### Small heading", "plain with **strong words** and `some_code()` inside",
            "- first item", "  - nested item", "1. numbered one", "10. numbered ten", "- [ ] open box", "- [x] done box",
            "```sh", "make build", "```",
            "| Key | What it does |", "|---|---|", "| a | short |", "| **bb** | " + "long " * 40 + "TABLE-END |",
            WORDS[:1200] + " WRAP-END"])
        self.write_board(with_body(item(5, "Alpha", "In review"), goal))
        self.answer(self.REPORT)
        self.start(rows=70)  # 140 columns
        self.press("i")
        self.wait_screen("REPORT-TEXT done")
        shown = self.body()
        rows = [r.rstrip() for r in shown.split("\n")]
        self.assertIn("Big heading", shown)
        self.assertNotIn("# ", shown)  # headings without their marks
        self.assertIn("■ Small heading", rows)
        self.assertIn("plain with strong words and some_code() inside", shown)  # no ** or `
        self.assertIn("  • first item", rows)
        self.assertIn("    • nested item", rows)
        self.assertIn("  1. numbered one", rows)
        self.assertIn("  • ☐ open box", rows)
        self.assertIn("  • ☑ done box", rows)
        self.assertIn("┌─ sh", rows)  # the code block in a frame
        self.assertIn("│ make build", rows)
        self.assertIn("└─", rows)
        # the table's columns line up, and its too long cell wraps within its column
        table = [r for r in rows if " │ " in r]
        self.assertGreater(len(table), 3, shown)
        self.assertEqual(len({r.index(" │ ") for r in table}), 1, table)
        self.assertIn("TABLE-END", table[-1])
        self.assertFalse(any("…" in r for r in table), table)
        self.assertTrue(any("┼" in r for r in rows))
        # nothing goes past column 100, though the terminal has 140: long lines wrap there, and rules are 100 wide
        self.assertEqual(max(len(r) for r in rows), 100, shown)
        self.assertIn("─" * 100, rows)
        self.assertIn("WRAP-END", shown)
        self.assertEqual(self.quit(), 0)

    def test_unreachable_github_shows_the_saved_copy_and_when_it_was_read(self):
        read_at = time.time() - 600
        saved = {"key": ["someone/tasks", 5], "fetched_at": read_at, "total": 1, "comments": [self.HUMAN]}
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps(saved))
        (self.gh / "fail").write_text("error connecting to api.github.com\n")
        self.start()
        self.press("i")
        self.wait_screen(f"could not read the comments: error connecting to api.github.com; the copy read at "
                         f"{local(read_at, year=False)}")
        self.assertIn("HUMAN-COMMENT please check", self.body())
        self.assertIn("GOAL-LINE", self.body())
        self.assertEqual(json.loads(self.cache.read_text()), saved)  # a failed read keeps the copy
        self.assertEqual(self.quit(), 0)

    def test_unreachable_github_and_no_copy_shows_the_goal_and_why(self):
        (self.gh / "fail").write_text("error connecting to api.github.com\n")
        self.start()
        self.press("i")
        self.wait_screen("could not read the comments: error connecting to api.github.com")
        self.assertIn("GOAL-LINE", self.body())
        self.assertNotIn("──", self.body())
        self.press("\x1b")  # still answers keys
        self.wait_screen(" Board ")
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.quit(), 0)


class DecisionViewCase(CommentsCase):
    """A board with a card in each of four statuses, a report, and its PR's size."""

    PR = "https://github.com/someone/app/pull/41"
    BODY = ("<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- SUMMARY-TEXT\n\n### How to check it yourself\n\n"
            "1. CHECK-TEXT\n\n### Details\n\nDETAILS-TEXT\n\n## Please review\n\n- first item\n- second item\n\n"
            "- Learning route:\n  - Question: ROUTE-TEXT\n\n## Automated review\n\n"
            '<!-- task-hub review: {"verdict": "pass", "blocking": 0, "minor": 1} -->\nVerdict: pass\n\nPR: ' + PR + "\n")

    def setUp(self):
        super().setUp()
        self.write_board(with_body(item(5, "Alpha", "In review"), "GOAL-LINE"), item(6, "Beta", "Blocked"),
                         with_body(item(7, "Gamma", "Ready"), "READY-GOAL"),
                         with_body(item(8, "Delta", "Backlog"), "BACKLOG-GOAL"))
        self.checks = self.state / "task-rs" / "checks.json"
        self.answer(self.HUMAN, self.report())
        self.pr_json(120, 40)

    def report(self, at="2026-10-10T05:30:00Z", body=BODY):
        return {"author": {"login": "jyoka"}, "createdAt": at, "body": body}

    def pr_json(self, added, deleted):
        (self.gh / "pr.json").write_text(json.dumps({"additions": added, "deletions": deleted, "changedFiles": 3, "files": [
            {"path": "src/a.py", "additions": added, "deletions": 0}, {"path": "b.py", "additions": 0, "deletions": deleted},
            {"path": "c.py", "additions": 0, "deletions": 0}]}))

    def calls(self):
        return self.gh_calls.read_text().splitlines() if self.gh_calls.exists() else []

    def close(self):
        self.assertEqual(self.quit(), 0)
        os.close(self.fd)
        self.fd = None


class DecisionViewTest(DecisionViewCase):
    """Enter on a card to decide opens the decision view: the report's parts in the order to decide from, the PR's
    size, and the Please review checklist, whose ticks are kept in state/task-rs/checks.json."""

    def test_enter_shows_the_report_and_the_prs_size_and_the_ticks_are_kept_until_a_newer_report(self):
        runs = snapshot(self.state / "runs")
        self.start()
        self.press("\r")
        self.wait_screen("3 files, +120 −40")
        self.wait_screen("☐ second item")
        self.assertIn("Decide", self.header())
        self.assertIn("#5 Alpha", self.header())
        shown = self.body()
        order = [shown.find(s) for s in ("In review", "1 more to decide", "review: pass", "0 blocking · 1 minor", self.PR,
                                         "3 files, +120 −40", "▸ Files changed (3)", "SUMMARY", "SUMMARY-TEXT",
                                         "How to check it yourself", "CHECK-TEXT", "PLEASE REVIEW · 0/2 checked",
                                         "☐ first item", "☐ second item", "▸ Details", "▸ Learning route",
                                         "▸ Comments (2), oldest first")]
        self.assertNotIn(-1, order, shown)
        self.assertEqual(order, sorted(order), shown)
        for hidden in ("DETAILS-TEXT", "ROUTE-TEXT", "GOAL-LINE", "HUMAN-COMMENT"):
            self.assertNotIn(hidden, shown)
        self.assertEqual([r[:3] for r in shown.split("\n") if "first item" in r], ["▌ ☐"])  # the cursor
        # n to the second item, x ticks it
        self.press("nx")
        self.wait_screen("☑ second item")
        self.assertIn("PLEASE REVIEW · 1/2 checked", self.body())
        self.assertIn("☐ first item", self.body())
        self.assertEqual(json.loads(self.checks.read_text()), {"key": "someone/tasks", "cards": {
            "5": {"report": "2026-10-10T05:30:00Z", "checked": ["second item"]}}})
        # the only calls: the comments' query and the PR's size, once each; nothing is written
        calls = "\n".join(self.calls())
        self.assertEqual((calls.count("api graphql"), calls.count("comments(last: 100)")), (1, 1), calls)
        self.assertEqual([c for c in self.calls() if c.startswith("pr ")],
                         [f"pr view {self.PR} --json files,additions,deletions,changedFiles"])
        self.assertEqual(sum(c.startswith(("api ", "pr ")) for c in self.calls()), 2, calls)
        self.assertNotIn("mutation", calls)
        self.close()
        # started again: the tick is still there
        self.start()
        self.press("\r")
        self.wait_screen("☑ second item")
        self.assertIn("☐ first item", self.body())
        self.close()
        # a newer report starts with none
        self.answer(self.HUMAN, self.report(), self.report("2026-10-12T00:00:00Z"))
        self.start()
        self.press("\r")
        self.wait_screen("▸ Comments (3)")
        self.assertIn("PLEASE REVIEW · 0/2 checked", self.body())
        self.assertIn("☐ second item", self.body())
        self.assertEqual(snapshot(self.state / "runs"), runs)
        self.assertEqual(self.quit(), 0)

    def test_sections_open_and_esc_goes_back_through_the_decision_view(self):
        self.start()
        self.press("\r")
        self.wait_screen("▸ Files changed (3)")
        self.wait_screen("▌ ☐ first item")
        self.press("p")
        self.wait_screen("▌ ▸ Files changed (3)")
        self.press("\r")
        self.wait_screen("src/a.py")
        self.press("o")
        self.wait_screen("▌ ▸ Files changed (3)")
        self.assertNotIn("src/a.py", self.body())
        for _ in range(3):
            self.press("n")
        self.wait_screen("▌ ▸ Details")
        self.press("\r")
        self.wait_screen("DETAILS-TEXT")
        # i, d and l show the other views; Esc comes back here from each, then goes to the board
        for key, name in (("i", "Issue"), ("d", "Diff"), ("l", "Log")):
            self.press(key)
            self.wait_screen(f" {name} ", self.header)
            self.press("\x1b")
            self.wait_screen(" Decide ", self.header)
            self.wait_screen("▾ Details")
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertIn("▶ #5", self.screen.text())
        # opened with i on the board, Esc goes straight back to the board
        self.press("i")
        self.wait_screen("GOAL-LINE")
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertEqual(self.quit(), 0)

    def test_f_reads_the_size_again_and_a_failed_read_leaves_the_rest(self):
        (self.gh / "pr.json").unlink()
        self.start()
        self.press("\r")
        self.wait_screen("could not read the PR's changes: no such PR")
        self.wait_screen("☐ first item")
        self.pr_json(7, 8)
        self.press("f")
        self.wait_screen("3 files, +7 −8")
        self.assertNotIn("could not read the PR's changes", self.body())
        self.assertEqual(self.quit(), 0)

    def test_a_backlog_card_shows_its_goal_and_a_ready_card_its_issue(self):
        self.answer()
        self.start()
        self.press("jj\r")  # In review, Blocked, Ready, Backlog
        self.wait_screen("READY-GOAL")
        self.assertIn(" Issue ", self.header())
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.press("j\r")
        self.wait_screen("▸ Comments (0)")
        self.assertIn(" Decide ", self.header())
        self.assertIn("BACKLOG-GOAL", self.body())
        self.assertIn("no PR", self.body())
        self.assertFalse([c for c in self.calls() if c.startswith("pr ")])  # no PR, nothing to ask
        self.assertEqual(self.quit(), 0)


FAKE_TASK = r"""#!/bin/sh
# a fake task: notes its arguments, its stdin and its process group, waits while $T/wait is there, prints $T/out, exits with $T/code
echo "$*" >> "$T/calls"
echo "$$ $(ps -o pgid= -p $$)" > "$T/group"
if [ -t 0 ]; then echo "stdin is the terminal" >> "$T/calls"; else cat > "$T/stdin"; fi
while [ -f "$T/wait" ]; do sleep 0.1; done
if [ -f "$T/board" ]; then cp "$T/board" "$T/../home/.local/state/task-hub/board-cache.json"; fi
if [ -f "$T/out" ]; then cat "$T/out"; else echo "ok: $*"; fi || echo "could not print" >> "$T/calls"
echo "$*" >> "$T/ended"
if [ -f "$T/code" ]; then exit "$(cat "$T/code")"; fi
"""
PASTE = "\x1b[200~{}\x1b[201~"  # a bracketed paste, as a terminal sends it
CTRL_C, CTRL_N, CTRL_S = "\x03", "\x0e", "\x13"  # the bytes a terminal sends for them


class ActionsTest(DecisionViewCase):
    """`a` on the decision view approves its card through the `task` CLI, `s` sends it back with the text of the comment
    box, and `m` leaves that text as a note: once, and only after a `y` that a person typed. Pasted text is never a
    key: in the box it is text, elsewhere nothing."""

    def setUp(self):
        super().setUp()
        self.t = self.tmp / "taskdir"
        self.t.mkdir()
        fake = self.tmp / "task"  # TASK_RS_TASK
        fake.write_text(FAKE_TASK.replace("$T", str(self.t)))
        fake.chmod(0o755)

    def ran(self, file="calls"):
        path = self.t / file
        return path.read_text().splitlines() if path.exists() else []

    def wait_ran(self, count, file="calls", timeout=15):
        end = time.time() + timeout
        while len(self.ran(file)) < count:
            if time.time() > end:
                self.fail(f"task ran {self.ran(file)}, not {count} time(s); the screen:\n{self.screen.text()}")
            if self.fd is None:
                time.sleep(0.1)
            else:
                self.read(0.1)
        return self.ran(file)

    def open_first(self):
        self.start()
        self.press("\r")
        self.wait_screen("3 files, +120 −40")

    def ask(self, command, key="a"):
        """The key, the question for this command, and the quiet time after it."""
        self.press(key)
        self.wait_screen("y yes · n or Esc no")
        self.assertIn(command, self.screen.text())
        self.settle(0.5)

    def test_nothing_runs_before_y_and_then_task_merge_runs_once_and_the_next_card_opens(self):
        self.open_first()
        self.wait_screen("a runs task merge 5")
        self.ask("task merge 5")
        self.assertIn("#5 Alpha", self.body())
        for key in ("\r", "Y", "a", "q", " "):  # none of them is a yes
            self.press(key)
            self.settle(0.5)
            self.assertIn("y yes · n or Esc no", self.screen.text())
        self.press("n")
        self.wait_screen("not done: task merge 5", self.status)
        self.assertNotIn("y yes", self.screen.text())
        self.ask("task merge 5")
        self.press("\x1b")
        self.wait_screen("not done: task merge 5", self.status)
        self.assertEqual(self.ran(), [])

        (self.t / "out").write_text("merge:\n  id: 5\n  status: wait for merge\n  position: 1\n")
        reads = sum("projectV2" in c for c in self.calls())
        self.ask("task merge 5")
        self.press("y")
        self.wait_screen("#6 Beta", self.header)  # the next card that needs a decision, though the copy is old
        self.wait_screen("task merge 5: done · status: wait for merge · position: 1")
        self.assertIn("Decide", self.header())
        self.assertIn("no other card to decide", self.body())  # #5 is decided
        self.wait_screen("fetch failed", self.status)  # the fake gh has no board; it was asked for it, to read only
        self.assertGreater(sum("projectV2" in c for c in self.calls()), reads)
        self.assertEqual(self.ran(), ["merge 5"])
        pid, group = self.ran("group")[0].split()
        self.assertEqual(pid, group)

        # the last one: back to the board, which says what happened
        self.wait_screen("a runs task merge 6")
        self.ask("task merge 6")
        self.press("y")
        self.wait_screen(" Board ")
        self.wait_screen("task merge 6: done")
        self.settle(1)
        self.assertEqual(self.ran(), ["merge 5", "merge 6"])
        self.assertNotIn("mutation", "\n".join(self.calls()))
        self.assertEqual(self.quit(), 0)

    def test_a_backlog_card_is_started_and_one_that_waits_for_its_merge_is_left_alone(self):
        self.write_board(item(8, "Delta", "Backlog"), item(9, "Echo", "wait for merge"))
        self.start()  # wait for merge is above Backlog
        self.press("\r")
        self.wait_screen("#9 is wait for merge: approved already")
        self.press("a")
        self.wait_screen("#9 is wait for merge: approved already", self.status)
        self.settle(0.5)
        self.press("y")
        self.settle(0.5)
        self.assertNotIn("y yes", self.screen.text())
        self.assertEqual(self.ran(), [])
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.press("j\r")
        self.wait_screen("a runs task start 8")
        self.ask("task start 8")
        self.assertIn("#8 Delta", self.body())
        # as task start does, the fake writes the board: the card has moved
        (self.t / "board").write_text(json.dumps(self.board(item(8, "Delta", "Ready"), item(9, "Echo", "wait for merge"))))
        self.press("y")
        self.wait_screen("task start 8: done")
        self.wait_screen("#9 Echo", self.header)
        self.assertEqual(self.ran(), ["start 8"])
        self.assertEqual(self.quit(), 0)

    def test_a_click_ticks_opens_and_closes_and_never_runs_an_action(self):
        for name in ("open", "xdg-open"):  # the browser
            fake = self.bin / name
            fake.write_text(f'#!/bin/sh\necho "$@" >> "{self.tmp}/opened"\n')
            fake.chmod(0o755)
        self.start()
        self.assertNotIn("\x1b[?1000h", self.out)  # the board leaves the mouse to the terminal
        self.press(click(3, 5))  # and a report that comes all the same does nothing
        self.settle(0.5)
        self.assertIn(" Board ", self.screen.text())
        self.press("\r")
        self.wait_screen("3 files, +120 −40")
        self.wait_screen("☐ second item")
        self.assertIn("\x1b[?1000h", self.out)
        # an item: ticked and kept, then not
        self.click("☐ second item")
        self.wait_screen("▌ ☑ second item")
        self.assertIn("☐ first item", self.body())
        self.assertEqual(json.loads(self.checks.read_text())["cards"]["5"]["checked"], ["second item"])
        self.click("☑ second item")
        self.wait_screen("▌ ☐ second item")
        # a folded section, and the PR's size for its files
        self.click("▸ Details")
        self.wait_screen("DETAILS-TEXT")
        self.click("▾ Details")
        self.wait_screen("▌ ▸ Details")
        self.assertNotIn("DETAILS-TEXT", self.body())
        self.click("3 files, +120")
        self.wait_screen("src/a.py")
        self.click("3 files, +120")
        self.wait_screen("▌ ▸ Files changed (3)")
        self.assertNotIn("src/a.py", self.body())
        self.click(self.PR)
        self.wait_screen(f"opened {self.PR}", self.status)
        end = time.time() + 10
        while not (self.tmp / "opened").exists() and time.time() < end:
            self.read(0.1)
        self.assertEqual((self.tmp / "opened").read_text().split(), [self.PR])
        # the actions and the comment box: no question, nothing runs, no text
        for label in ("a Approve", "s Send back", "m Note", "a runs task merge 5", "Comment on #5"):
            self.click(label)
            self.settle(0.4)
            self.assertNotIn("y yes · n or Esc no", self.screen.text(), label)
            self.assertNotIn("Esc, then", self.status(), label)
        # nor is a click the answer to the question
        self.ask("task merge 5")
        self.click("y yes")
        self.settle(0.5)
        self.assertIn("y yes · n or Esc no", self.screen.text())
        self.press("n")
        self.wait_screen("not done: task merge 5", self.status)
        self.assertEqual(self.ran(), [])
        # on the Issue, the comments and their sections
        self.press("i")
        self.wait_screen("▸ Please review")
        url = "https://github.com/someone/tasks/issues/5"
        self.click(url)
        self.wait_screen(f"opened {url}", self.status)
        end = time.time() + 10
        while url not in (self.tmp / "opened").read_text().split() and time.time() < end:
            self.read(0.1)
        self.assertEqual((self.tmp / "opened").read_text().split(), [self.PR, url])
        self.click("▸ Please review")
        self.wait_screen("• first item")
        self.click("▸ Comment · alice")
        self.wait_screen("▾ Comment · alice")
        self.click("▾ Comment · alice")
        self.wait_screen("▸ Comment · alice")
        self.assertEqual(self.ran(), [])
        self.press("\x1b")
        self.wait_screen(" Decide ", self.header)
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.assertIn("\x1b[?1000l", self.out[self.mark:])
        self.assertEqual(self.quit(), 0)

    def test_b_opens_the_browser_with_the_systems_opener_and_says_when_there_is_none(self):
        # Linux without xdg-utils, say. The PATH of the tests has no opener until one is made
        url = "https://github.com/someone/tasks/issues/5"
        self.start()
        self.press("b")
        self.wait_screen(f"cannot open {url}: ", self.status)
        name, other = ("open", "xdg-open") if sys.platform == "darwin" else ("xdg-open", "open")
        for opener in (name, other):
            fake = self.bin / opener
            fake.write_text(f'#!/bin/sh\necho "{opener} $@" >> "{self.tmp}/opened"\n')
            fake.chmod(0o755)
        self.press("b")
        self.wait_screen(f"opened {url}", self.status)
        opened, end = self.tmp / "opened", time.time() + 10
        while not (opened.exists() and opened.read_text().endswith("\n")) and time.time() < end:
            self.read(0.1)
        self.assertEqual(opened.read_text(), f"{name} {url}\n")
        self.assertEqual(self.quit(), 0)

    def test_a_paste_never_approves_and_never_opens_lazygit(self):
        self.run_file(5, self.worktree(5))
        self.install_fake()
        self.start()
        self.assertIn("\x1b[?2004h", self.out)
        # on the board: marked by the terminal, then not marked
        for text in ("g\r", "gg", "\rag\ry\r"):
            self.press(PASTE.format(text))
            self.wait_screen("paste ignored", self.status)
            self.assertNotIn("Open Lazygit?", self.screen.text())
            self.press("k")
        self.press("g\r")
        self.wait_screen("Lazygit not opened: Enter came right after g", self.status)
        self.assertIn(" Board ", self.screen.text())
        # on the decision view, where a asks
        self.press("\r")
        self.wait_screen("a runs task merge 5")
        self.press(PASTE.format("a\ry\rg\r"))
        self.wait_screen("paste ignored", self.status)
        self.assertNotIn("y yes", self.screen.text())
        self.press("a\ry\r")  # not marked: the question is up, and the rest is no answer
        self.wait_screen("y yes · n or Esc no")
        self.press("y")  # within the quiet time of what came before it
        self.press("y\r")
        self.settle(1)
        self.assertIn("y yes · n or Esc no", self.screen.text())
        for text in ("y", "y\r", "yes\ry"):  # while it asks, long after it came up
            self.press(PASTE.format(text))
            self.settle(0.5)
            self.press(text + "\r")
            self.settle(0.5)
            self.assertIn("y yes · n or Esc no", self.screen.text())
        self.assertEqual(self.ran(), [])
        self.assertFalse(self.fake_ran())
        self.press("n")
        self.wait_screen("not done", self.status)
        # Lazygit still opens for a person, without task-rs's paste marks, and they are back after it
        self.press("g")
        self.wait_screen("Open Lazygit?")
        self.settle(0.5)
        self.press("\r")
        self.assertIn("\x1b[?2004l", self.expect("FAKE-LAZYGIT ready"))
        self.press("\r")
        self.assertIn("\x1b[?2004h", self.expect("back from Lazygit in #5"))
        self.press("q")
        self.assertEqual(self.wait_exit(), 0)
        self.assertIn("\x1b[?2004l", self.out[self.mark:])
        self.assertEqual(self.ran(), [])

    def test_a_failure_shows_tasks_error_and_help_and_stays_on_the_card(self):
        (self.t / "out").write_text("error: the merge queue is off\nhelp: set  [merge]  queue = on\n")
        (self.t / "code").write_text("1")
        self.open_first()
        comments = sum("comments(last: 100)" in c for c in self.calls())
        self.ask("task merge 5")
        self.press("y")
        self.wait_screen("task merge 5 failed")
        self.wait_screen("error: the merge queue is off")
        self.wait_screen("help: set  [merge]  queue = on")
        self.assertIn("#5 Alpha", self.header())
        self.settle(1)
        self.assertEqual(sum("comments(last: 100)" in c for c in self.calls()), comments + 1)  # it may have written one
        self.assertFalse([c for c in self.calls() if "projectV2" in c])
        self.assertEqual(self.ran(), ["merge 5"])
        # and it can be tried again
        (self.t / "code").unlink()
        (self.t / "out").unlink()
        self.ask("task merge 5")
        self.assertNotIn("the merge queue is off", self.screen.text())
        self.press("y")
        self.wait_screen("#6 Beta", self.header)
        self.assertEqual(self.ran(), ["merge 5", "merge 5"])
        self.assertEqual(self.quit(), 0)

    def test_two_japanese_lines_and_a_paste_are_sent_back_as_they_were_written(self):
        self.open_first()
        self.press("s")
        self.wait_screen("a send-back needs a text: press e", self.status)
        self.press("e")
        self.wait_screen("write here; nothing is sent before you confirm it")
        # the letters of the actions are text here, and so is a paste with a y in it
        self.press("挨拶を大文字に。\rasqy: 二行目")
        self.wait_screen("│ asqy: 二行目")
        self.assertIn("Ctrl-S sends the card back, Ctrl-N leaves a note (or Esc, then s or m)", self.status())
        at = self.screen.text().split("\n").index(next(r for r in self.screen.text().split("\n") if "asqy" in r))
        self.assertEqual((self.screen.row, self.screen.col), (at, 2 + 6 + 6))  # the terminal's cursor, for an IME
        self.assertTrue(self.out.rindex(SHOW_CURSOR) > self.out.rindex("\x1b[?25l"))
        self.press(PASTE.format("\ry\r貼った「文」 'q' $HOME\r\ny\r"))
        self.wait_screen("│ 貼った「文」 'q' $HOME")
        self.settle(0.6)
        self.press("y")
        self.settle(0.6)
        self.assertNotIn("y yes", self.screen.text())
        self.assertEqual(self.ran(), [])
        self.press("\x1b")
        self.wait_screen("not sent yet", self.status)
        self.assertGreater(self.out.rindex("\x1b[?25l"), self.out.rindex(SHOW_CURSOR))
        # outside the box, letters that come at once are no answer, though there is a text to send
        self.press("s\ry\r")
        self.wait_screen("y yes · n or Esc no")
        self.press(PASTE.format("y"))
        self.press("y")
        self.settle(1)
        self.assertEqual(self.ran(), [])
        self.press("n")
        self.wait_screen("not done: task send-back 5", self.status)

        self.ask("task send-back 5", key="s")
        self.assertIn("#5 Alpha", self.body())
        self.assertIn("▎ 挨拶を大文字に。", self.body())
        self.press("y")
        self.wait_screen("#6 Beta", self.header)
        self.wait_screen("task send-back 5: done")
        self.assertEqual(self.ran(), ["send-back 5 -"])
        self.assertEqual((self.t / "stdin").read_text(encoding="utf-8"),
                         "挨拶を大文字に。\nasqy: 二行目\ny\n貼った「文」 'q' $HOME\ny\ny")
        self.assertIn("e to write", self.body())  # the other card's box is empty
        self.assertNotIn("mutation", "\n".join(self.calls()))
        self.assertEqual(self.quit(), 0)  # the text was sent: nothing to lose

    def test_a_note_asks_too_and_stays_on_the_card_and_on_a_ready_cards_issue(self):
        self.open_first()
        self.press("m")  # nothing written yet: the box
        self.wait_screen("write the note, then Esc and m", self.status)
        self.press("メモ")
        self.wait_screen("│ メモ")
        self.press("\x1b")
        self.wait_screen("not sent yet", self.status)
        comments = sum("comments(last: 100)" in c for c in self.calls())
        self.ask("task comment 5", key="m")
        self.assertEqual(self.ran(), [])
        self.press("y")
        self.wait_screen("task comment 5: done")
        self.settle(1)
        self.assertIn("#5 Alpha", self.header())
        self.assertIn("1 more to decide", self.body())
        self.assertIn("e to write", self.body())
        self.assertEqual(sum("comments(last: 100)" in c for c in self.calls()), comments + 1)
        self.assertEqual((self.ran(), (self.t / "stdin").read_text(encoding="utf-8")), (["comment 5 -"], "メモ"))
        # on the Issue of a card with nothing to decide: no box until it is written in, and nothing to send back
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.press("jj\r")
        self.wait_screen("READY-GOAL")
        self.assertNotIn("Comment on #7", self.screen.text())
        self.press("s")
        self.press("m")
        self.wait_screen("Comment on #7")
        self.press("note")
        self.wait_screen("│ note")
        self.assertIn("Ctrl-N leaves the text as a note (or Esc, then m)", self.status())
        self.press("\x1b")
        self.wait_screen("not sent yet", self.status)
        self.ask("task comment 7", key="m")
        self.press("y")
        self.wait_screen("task comment 7: done")
        self.assertIn(" Issue ", self.header())
        self.assertIn("#7 Gamma", self.header())
        self.assertNotIn("Comment on #7", self.screen.text())
        self.assertEqual(self.ran(), ["comment 5 -", "comment 7 -"])
        self.assertEqual(self.quit(), 0)

    def test_ctrl_s_and_ctrl_n_in_the_box_send_its_text_once_after_y(self):
        self.open_first()
        self.press("e")
        self.wait_screen("write here")
        # the terminal's flow control would keep Ctrl-S for itself: it is off, as in every raw mode
        self.assertFalse(termios.tcgetattr(self.fd)[0] & termios.IXON)
        self.press("挨拶を大文字に。\r二行目です")
        self.wait_screen("│ 二行目です")
        self.press("\x1b[D" * 2)  # ← twice: before the last two characters
        self.settle(0.3)
        # n and Esc leave it: nothing ran, and the next character goes where the cursor was
        for key, no, command, typed in ((CTRL_S, "n", "task send-back 5", "A"), (CTRL_S, "\x1b", "task send-back 5", "B"),
                                        (CTRL_N, "n", "task comment 5", "C"), (CTRL_N, "\x1b", "task comment 5", "D")):
            self.ask(command, key=key)
            self.assertIn("#5 Alpha", self.body())
            self.assertIn("▎ 挨拶を大文字に。", self.body())
            self.press(no)
            self.wait_screen(f"not done: {command}", self.status)
            self.assertNotIn("y yes", self.screen.text())
            self.press(typed)
            self.wait_screen(f"{typed}です")
        self.assertIn("│ 二行目ABCDです", self.body())
        self.assertEqual(self.ran(), [])

        text = "挨拶を大文字に。\n二行目ABCDです"
        self.ask("task comment 5", key=CTRL_N)
        self.press("y")
        self.wait_screen("task comment 5: done")
        self.assertIn("#5 Alpha", self.header())
        self.assertEqual((self.ran(), (self.t / "stdin").read_text(encoding="utf-8")), (["comment 5 -"], text))
        self.assertIn("e to write", self.body())  # it was sent: the box is empty, and the keys are out of it

        self.press("e")
        self.wait_screen("write here")
        self.press("挨拶を大文字に。\r二行目です")
        self.wait_screen("│ 二行目です")
        self.assertIn("Ctrl-S sends the card back, Ctrl-N leaves a note", self.status())
        self.press(CTRL_S + "y")  # a y that comes with it is no answer
        self.wait_screen("y yes · n or Esc no")
        self.settle(1)
        self.assertEqual(self.ran(), ["comment 5 -"])
        self.press("y")
        self.wait_screen("#6 Beta", self.header)
        self.wait_screen("task send-back 5: done")
        self.settle(1)
        self.assertEqual(self.ran(), ["comment 5 -", "send-back 5 -"])
        self.assertEqual((self.t / "stdin").read_text(encoding="utf-8"), "挨拶を大文字に。\n二行目です")
        self.assertNotIn("mutation", "\n".join(self.calls()))
        self.assertEqual(self.quit(), 0)

    def test_ctrl_s_that_cannot_send_says_why_and_the_text_stays_in_the_box(self):
        (self.t / "wait").write_text("")
        self.open_first()
        # nothing written yet
        self.press("e")
        self.wait_screen("write here")
        self.press(CTRL_S)
        self.wait_screen("a send-back needs a text: write what to change", self.status)
        self.press(CTRL_N)
        self.wait_screen("write the note, then Esc and m", self.status)
        self.press("\x1b")
        self.wait_screen("nothing written", self.status)
        # another action runs
        self.ask("task merge 5")
        self.press("y")
        self.wait_ran(1)
        self.press("e")
        self.wait_screen("write here")
        self.press("直して")
        self.wait_screen("│ 直して")
        for key in (CTRL_S, CTRL_N):
            self.press(key)
            self.wait_screen("wait: task merge 5 is still running", self.status)
            self.assertNotIn("y yes", self.screen.text())
            self.press("。")  # still in the box
        self.wait_screen("│ 直して。。")
        (self.t / "wait").unlink()
        self.wait_screen("task merge 5: done")
        self.assertIn("│ 直して。。", self.body())
        self.wait_screen("fetch failed", self.status)  # the fake gh has no board; its line would replace the next one
        # a Backlog card cannot be sent back
        self.press("\x1b")
        self.wait_screen("not sent yet", self.status)
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.press("jjj\r")
        self.wait_screen("BACKLOG-GOAL")
        self.press("e")
        self.wait_screen("write here")
        self.press("後で")
        self.wait_screen("│ 後で")
        self.assertIn("Ctrl-N leaves the text as a note", self.status())
        self.assertNotIn("Ctrl-S", self.status())
        self.press(CTRL_S)
        self.wait_screen("#8 is Backlog: nothing to send back", self.status)
        self.press("。")
        self.wait_screen("│ 後で。")
        self.assertEqual(self.ran(), ["merge 5"])

    def test_ctrl_s_and_ctrl_n_do_nothing_outside_the_box(self):
        self.start()
        for where in ("the board", "the decision view", "the decision view with a text", "the question"):
            before = self.screen.text()
            for key in (CTRL_S, CTRL_N):
                self.press(key)
                self.settle(0.5)
                self.assertEqual(self.screen.text(), before, where)
            if where == "the board":
                self.press("\r")
                self.wait_screen("3 files, +120 −40")
                self.wait_screen("a runs task merge 5")
            elif where == "the decision view":
                self.press("e")
                self.wait_screen("write here")
                self.press("text")
                self.wait_screen("│ text")
                self.press("\x1b")
                self.wait_screen("not sent yet", self.status)
            elif where == "the decision view with a text":
                self.ask("task merge 5")
        self.assertEqual(self.ran(), [])

    def test_a_failed_send_back_keeps_the_text_and_q_asks_before_it_is_lost(self):
        (self.t / "out").write_text("error: task 5 is still running (agent)\nhelp: send it back once it has finished\n")
        (self.t / "code").write_text("1")
        self.open_first()
        self.press("e")
        self.wait_screen("write here")
        self.press("直して")
        self.wait_screen("│ 直して")
        self.press("\x1b")
        self.wait_screen("not sent yet", self.status)
        self.ask("task send-back 5", key="s")
        self.press("y")
        self.wait_screen("task send-back 5 failed")
        self.wait_screen("help: send it back once it has finished")
        self.assertIn("#5 Alpha", self.header())
        self.assertIn("│ 直して", self.body())
        self.press("\x1b")
        self.wait_screen(" Board ")
        self.press("q")
        self.wait_screen("the text on #5 is not sent and would be lost: press q again to quit", self.status)
        self.press("\r")
        self.wait_screen("│ 直して")  # it is still there
        self.press("q")
        self.wait_screen("press q again to quit", self.status)
        self.assertEqual(self.quit(), 0)
        self.assertFalse([f for f in self.tmp.rglob("*") if f.is_file() and f.parent != self.t
                          and "直して".encode() in f.read_bytes()], "the text is on the disk")

    def test_ctrl_c_in_the_box_leaves_it_with_its_text_and_then_asks_before_the_text_is_lost(self):
        self.open_first()
        self.press("e")
        self.wait_screen("write here")
        self.press("直して")
        self.wait_screen("│ 直して")
        self.press(CTRL_C)  # as Esc
        self.wait_screen("not sent yet: the text stays here while task-rs runs", self.status)
        self.assertIn("│ 直して", self.body())
        self.press(CTRL_C)  # as q
        self.wait_screen("the text on #5 is not sent and would be lost: press q again to quit", self.status)
        self.press("e")  # it is still there, and goes on
        self.press("ね")
        self.wait_screen("│ 直してね")
        self.press(CTRL_C)
        self.wait_screen("not sent yet", self.status)
        self.press(CTRL_C)
        self.wait_screen("press q again to quit", self.status)
        self.press(CTRL_C)
        self.assertEqual(self.wait_exit(), 0)
        self.assertEqual(self.ran(), [])

    def test_ctrl_c_at_the_question_runs_nothing_and_ends_it(self):
        self.open_first()
        self.ask("task merge 5")
        self.press(CTRL_C)
        self.assertEqual(self.wait_exit(), 0)
        self.assertEqual(self.ran(), [])

    def test_without_task_it_says_how_to_find_it(self):
        (self.tmp / "task").unlink()
        self.open_first()
        self.ask("task merge 5")
        self.press("y")
        self.wait_screen("error: cannot run")
        self.wait_screen("help: put `task` on PATH, or set TASK_RS_TASK to its path")
        self.assertEqual(self.quit(), 0)

    def test_q_waits_for_a_running_action_and_a_closed_terminal_does_not_stop_it(self):
        (self.t / "wait").write_text("")
        self.open_first()
        self.ask("task merge 5")
        self.press("y")
        self.wait_ran(1)
        self.wait_screen("running: task merge 5")
        for key in ("q", "a", "s", "m"):
            self.press(key)
            self.wait_screen("wait: task merge 5 is still running", self.status)
            self.assertNotIn("y yes", self.screen.text())
        self.press("d")  # the other keys go on
        self.wait_screen(" Diff ", self.header)
        # the terminal closes: task-rs ends, and task goes on to its end
        os.close(self.fd)
        self.fd = None
        end = time.time() + 15
        while os.waitpid(self.pid, os.WNOHANG)[0] == 0:
            self.assertLess(time.time(), end, "task-rs outlived its terminal")
            time.sleep(0.1)
        self.pid = None
        self.assertEqual(self.ran("ended"), [])
        (self.t / "wait").unlink()
        self.assertEqual(self.wait_ran(1, "ended"), ["merge 5"])
        self.assertEqual(self.ran(), ["merge 5"])  # once, and it could still print


class Styled(str):
    """What a cell of the terminal shows, with how it looks: the fields a span of `--frames` has."""
    look = {}


class StyledScreen(Screen):
    """A Screen that also reads colors and attributes (SGR), as crossterm writes them."""

    SGR = re.compile(r"\x1b\[([0-9;]*)m")
    NAMES = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
    ON = {1: "bold", 2: "dim", 3: "italic", 4: "underline", 7: "reverse", 9: "strikethrough"}
    OFF = {22: ("bold", "dim"), 23: ("italic",), 24: ("underline",), 27: ("reverse",), 29: ("strikethrough",),
           39: ("fg",), 49: ("bg",)}

    def __init__(self, *size):
        super().__init__(*size)
        self.look, self.cut = {}, ""

    def feed(self, data):
        data = self.cut + data
        self.cut = re.search(r"(?:\x1b(?:\[[0-9;?]*)?)?\Z", data).group()  # a sequence cut by the read
        at = 0
        data = data[:len(data) - len(self.cut)]
        for m in self.SGR.finditer(data):
            super().feed(data[at:m.start()])
            self.sgr([int(n or 0) for n in m.group(1).split(";")])
            at = m.end()
        super().feed(data[at:])

    def color(self, n):
        """The name of one of the first 16, the usual value of another."""
        if n < 16:
            return ("bright_" if n > 7 else "") + self.NAMES[n % 8]
        if n > 231:
            return "#" + f"{8 + 10 * (n - 232):02x}" * 3
        steps = (0, 95, 135, 175, 215, 255)
        return "#%02x%02x%02x" % (steps[(n - 16) // 36], steps[(n - 16) // 6 % 6], steps[(n - 16) % 6])

    def sgr(self, codes):
        look = dict(self.look)
        while codes:
            code = codes.pop(0)
            if code == 0:
                look = {}
            elif code in (38, 48) and codes.pop(0) == 5:
                look["fg" if code == 38 else "bg"] = self.color(codes.pop(0))
            elif code in (38, 48):
                look["fg" if code == 38 else "bg"] = "#%02x%02x%02x" % tuple(codes.pop(0) for _ in range(3))
            elif code in self.ON:
                look[self.ON[code]] = True
            else:
                for name in self.OFF.get(code, ()):
                    look.pop(name, None)
        self.look = look

    def put(self, c):
        cell = Styled(c)
        cell.look = self.look
        super().put(cell)

    def cells(self):
        """Each row's characters with their looks; the second half of a wide one is left out."""
        return [[(str(c), getattr(c, "look", {})) for c in row if c != ""] for row in self.grid]


HANGING_GH = r"""#!/bin/sh
# a gh that never answers, and has a child of its own
sleep 300 &
echo "$$ $!" >> "$PIDS"
wait
"""


class FramesTest(DecisionViewCase):
    """`task-rs tui --frames`: the same screen for a program that draws it (a Rex block), over pipes and without a
    terminal. The protocol is in rust/README.md."""

    ran, wait_ran = ActionsTest.ran, ActionsTest.wait_ran

    def setUp(self):
        super().setUp()
        self.t = self.tmp / "taskdir"
        self.t.mkdir()
        fake = self.tmp / "task"  # TASK_RS_TASK
        fake.write_text(FAKE_TASK.replace("$T", str(self.t)))
        fake.chmod(0o755)
        self.p, self.said, self.new = None, [], threading.Condition()
        self.reading = threading.Event()
        self.reading.set()

    # ---------- the other program ----------

    def frames(self, size=(COLS, ROWS), read=True, **env):
        self.p = subprocess.Popen([str(self.binary), "tui", "--frames"], cwd=self.tmp, env={**self.env(), **env},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop_frames, self.p)
        if read:
            self.reader = threading.Thread(target=self.listen, args=(self.p,), daemon=True)
            self.reader.start()
        if size:
            self.size(*size)

    def stop_frames(self, p):
        self.reading.set()
        if p.poll() is None:
            p.kill()
        p.wait(timeout=10)
        for pipe in (p.stdin, p.stdout, p.stderr):
            try:
                pipe.close()
            except OSError:  # what was not written yet, to a process that is gone
                pass

    def listen(self, p):
        for line in p.stdout:
            self.reading.wait()
            with self.new:
                self.said.append(line)
                self.new.notify_all()

    def lines(self):
        """All that came on stdout: nothing but JSON objects."""
        with self.new:
            return [json.loads(line) for line in self.said]

    def shown(self):
        return [line for line in self.lines() if line["type"] == "frame"]

    def tell(self, *lines):
        """The lines in one write, so that they are there together."""
        self.p.stdin.write(b"".join((line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n" for line in lines))
        self.p.stdin.flush()

    def size(self, cols, rows):
        self.tell({"type": "size", "cols": cols, "rows": rows})

    def resize_to(self, cols, rows):
        """The size, once the newest screen has it."""
        self.size(cols, rows)
        end = time.time() + 10
        while (self.shown()[-1]["cols"], self.shown()[-1]["rows"]) != (cols, rows):
            self.assertLess(time.time(), end, (cols, rows))
            time.sleep(0.05)

    @staticmethod
    def key(key, **modifiers):
        named = "name" if len(key) > 1 and key.isascii() and key.islower() else "text"
        return {"type": "key", named: key, **modifiers}

    def keys(self, *keys):
        for key in keys:
            self.tell(self.key(key))

    def paste(self, text):
        self.tell({"type": "paste", "text": text})

    @staticmethod
    def text(frame):
        return "\n".join("".join(span["text"] for span in line) for line in frame["lines"])

    def wait_text(self, text, gone=False, timeout=15):
        """The newest screen, once it has (or no longer has) the text."""
        end = time.time() + timeout
        with self.new:
            while True:
                last = json.loads(self.said[-1]) if self.said else {"type": None}
                if last["type"] == "frame" and (text in self.text(last)) != gone:
                    return last
                if time.time() > end:
                    self.fail(f"{text!r} is {'still' if gone else 'not'} on the screen:\n"
                              + (self.text(last) if last["type"] == "frame" else str(last)))
                self.new.wait(0.2)

    def place(self, text):
        """Where the text starts on the newest screen: columns and rows from 0."""
        for y, line in enumerate(self.text(self.shown()[-1]).split("\n")):
            if text in line:
                before = line[:line.index(text)]
                return {"x": sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in before), "y": y}
        self.fail(f"{text!r} is not on the screen")

    def click_on(self, text):
        self.tell({"type": "mouse", "action": "press", **self.place(text)})

    def ended(self, timeout=10):
        """Its exit code and last line."""
        code = self.p.wait(timeout=timeout)
        self.reader.join(timeout=10)
        self.assertEqual(self.p.stderr.read(), b"")
        return code, self.lines()[-1]

    def decide(self):
        self.frames()
        self.wait_text(" Board ")
        self.keys("enter")
        self.wait_text("3 files, +120 −40")

    # ---------- the same screen ----------

    def cells(self, frame):
        rows = []
        for line in frame["lines"]:
            row = [(c, {k: v for k, v in span.items() if k != "text"}) for span in line for c in span["text"]]
            wide = sum(unicodedata.east_asian_width(c) in "WF" for c, _ in row)
            rows.append(row + [(" ", {})] * (frame["cols"] - len(row) - wide))
        return rows

    def assert_same(self, *texts):
        """Both show these texts, then the same screen, character by character, with the same looks and cursor."""
        def clock(rows):  # when the comments were read is each one's own
            texts = [re.sub(r"\b\d\d:\d\d\b", "00:00", "".join(c for c, _ in row)) for row in rows]
            return [list(zip(text, (look for _, look in row))) for text, row in zip(texts, rows)]
        for text in texts:
            self.wait_screen(text)
            self.wait_text(text)
        end = time.time() + 10
        while True:
            self.settle(0.3)
            frame = self.shown()[-1]
            ours, terminals = clock(self.cells(frame)), clock(self.screen.cells())
            visible = self.out.rindex(SHOW_CURSOR) > self.out.rindex("\x1b[?25l") if SHOW_CURSOR in self.out else False
            cursor = {"x": self.screen.col, "y": self.screen.row} if visible else None
            if ours == terminals and frame.get("cursor") == cursor:
                return frame
            if time.time() > end:
                self.assertEqual(frame.get("cursor"), cursor)
                self.assertEqual(len(ours), len(terminals))
                for y, (a, b) in enumerate(zip(ours, terminals)):
                    self.assertEqual(a, b, f"row {y}: {''.join(c for c, _ in a)!r}")

    def test_the_screen_is_the_terminals_at_the_same_size(self):
        board = json.loads((self.state / "board-cache.json").read_text())
        board["fetched_at"] -= 2.5 * 3600  # "2h ago" for both, however long this takes
        (self.state / "board-cache.json").write_text(json.dumps(board))
        (self.state / "events.jsonl").write_text(json.dumps(
            {"id": "5", "event": "In review", "title": "Alpha 日本語", "time": "2026-10-10T05:30:00Z",
             "digest": {"verdict": "GO", "reason": "理由の文", "review": ["見る所"]}}) + "\n")
        self.answer(self.HUMAN, self.report(body=self.BODY.replace(
            "- SUMMARY-TEXT", "- SUMMARY-TEXT **太字** `code` ~~消す~~ *斜体* [link](https://example.com)")))
        for rows, cols in ((40, 140), (24, 80)):
            with self.subTest(rows=rows, cols=cols):
                self.said, self.out, self.mark = [], "", 0
                with unittest.mock.patch(f"{__name__}.Screen", StyledScreen):
                    self.start(rows=rows, cols=cols)
                self.frames((cols, rows))
                board = self.assert_same(" Board ", "Alpha")
                self.assertNotIn("cursor", board)
                self.press("\r")
                self.keys("enter")
                self.assert_same(" Decide ", "SUMMARY-TEXT", "3 files, +120 −40")
                self.press("e")
                self.keys("e")
                self.assert_same("write here")
                self.press("一行目を直す\r二行目 asy")
                self.keys("一行目を直す", "enter", "二行目 asy")
                self.assertIn("cursor", self.assert_same("二行目 asy"))
                self.press(CTRL_S)
                self.tell(self.key("s", ctrl=True))
                asked = self.assert_same("y yes · n or Esc no", "▎ 一行目を直す")
                looks = [look for row in self.cells(asked) for _, look in row]
                for look in ({"fg": "yellow"}, {"bold": True}, {"dim": True}):
                    self.assertIn(look, looks)
                # back to the text, out of the box, to the Issue and the board, and out
                self.press("n")
                self.keys("n")
                self.assert_same("not done: task send-back 5")
                self.settle(0.4)
                for key, name, text in (("\x1b", "esc", "not sent yet"), ("i", "i", " Issue "), ("\x1b", "esc", " Decide ")):
                    self.press(key)
                    self.keys(name)
                    self.assert_same(text)
                self.press("q")
                self.keys("q")
                self.assert_same("press q again to quit")
                self.press("q")
                self.keys("q")
                self.assertEqual(self.wait_exit(), 0)
                self.assertEqual(self.ended(), (0, {"type": "end"}))
                os.close(self.fd)
                self.fd = None
        self.assertEqual(self.ran(), [])

    # ---------- keys, pastes, clicks ----------

    def test_keys_alone_write_two_japanese_lines_and_send_the_card_back_once(self):
        self.decide()
        self.assertEqual(self.lines()[0]["type"], "hello")
        self.assertEqual(self.lines()[0]["version"], 1)
        self.keys("e", "挨拶を大文字に。", "enter", "asqy: 二行目")
        self.wait_text("│ asqy: 二行目")
        self.tell(self.key("s", ctrl=True))
        self.assertNotIn("cursor", self.wait_text("y yes · n or Esc no"))
        self.assertIn("task send-back 5", self.text(self.shown()[-1]))
        time.sleep(0.5)
        self.keys("n")
        self.assertIn("cursor", self.wait_text("not done: task send-back 5"))  # in the box again
        self.keys("、続き")
        self.wait_text("│ asqy: 二行目、続き")
        self.assertEqual(self.ran(), [])
        self.tell(self.key("s", ctrl=True))
        self.wait_text("y yes · n or Esc no")
        time.sleep(0.5)
        self.tell(self.key("y", shift=True))  # Y is no y
        time.sleep(0.5)
        self.wait_text("y yes · n or Esc no")
        self.keys("y")
        self.wait_text("y yes · n or Esc no", gone=True)
        self.keys("y")
        self.wait_text("task send-back 5: done")
        self.wait_text("#6 Beta")
        time.sleep(0.5)
        self.assertEqual(self.ran(), ["send-back 5 -"])
        self.assertEqual((self.t / "stdin").read_text(encoding="utf-8"), "挨拶を大文字に。\nasqy: 二行目、続き")
        self.keys("q")
        self.assertEqual(self.ended(), (0, {"type": "end"}))

    def test_a_paste_and_keys_from_before_the_question_start_nothing(self):
        self.frames()
        self.wait_text(" Board ")
        self.paste("\ra\ry\r")
        self.wait_text("paste ignored")
        self.keys("enter")
        self.wait_text("a runs task merge 5")
        self.paste("a\ny\ng\n")
        self.wait_text("paste ignored: press e to write")
        self.assertNotIn("y yes", self.text(self.shown()[-1]))
        # the y is there before the question is on the screen: as lines of their own, and as one text
        for together in ([self.key("a"), self.key("y")], [{"type": "key", "text": "ay"}]):
            self.tell(*together)
            self.wait_text("y yes · n or Esc no")
            time.sleep(0.6)
            for text in ("y", "\ny\n"):
                self.paste(text)
                time.sleep(0.4)
            self.tell({"type": "key", "text": "yy"})
            time.sleep(0.4)
            self.wait_text("y yes · n or Esc no")
            self.keys("n")
            self.wait_text("not done: task merge 5")
        self.keys("e")
        self.wait_text("write here")
        self.paste("一\r\ny\n")
        self.keys("y")
        time.sleep(0.5)
        self.assertNotIn("y yes", self.text(self.shown()[-1]))
        self.assertEqual(self.ran(), [])
        self.keys("esc")
        self.wait_text("not sent yet")
        self.keys("m")
        self.wait_text("y yes · n or Esc no")
        time.sleep(0.5)
        self.keys("y")
        self.wait_text("task comment 5: done")
        self.assertEqual((self.ran(), (self.t / "stdin").read_text(encoding="utf-8")), (["comment 5 -"], "一\ny\ny"))

    def stop_reading(self, cols, rows):
        """The other program is stuck: from here on the pipe is full, and nothing more is printed."""
        self.reading.clear()
        for n in range(100):  # far more than a pipe holds
            self.size(cols - n % 2, rows)
            time.sleep(0.01)
        time.sleep(0.3)

    def test_a_y_is_no_answer_before_the_question_was_printed(self):
        self.decide()
        self.stop_reading(COLS, ROWS)
        self.keys("a")
        time.sleep(1)  # far longer than the quiet time
        for _ in range(2):
            self.keys("y")
            time.sleep(0.5)
        self.paste("y")
        self.size(COLS - 20, ROWS)  # a new size counts meanwhile
        time.sleep(0.5)
        self.keys("y")
        time.sleep(0.5)
        self.assertEqual(self.ran(), [])
        self.assertFalse(any("y yes" in self.text(frame) for frame in self.shown()))
        self.reading.set()
        self.assertEqual(self.wait_text("y yes · n or Esc no")["cols"], COLS - 20)
        time.sleep(0.6)
        self.assertEqual(self.ran(), [])
        self.keys("y")
        self.wait_text("task merge 5: done")
        self.assertEqual(self.ran(), ["merge 5"])

    def test_a_y_is_no_answer_before_the_whole_question_was_printed(self):
        self.decide()
        self.resize_to(1000, 5)
        self.keys("a")
        time.sleep(0.6)
        self.keys("y")
        self.wait_text("make the terminal larger")
        self.stop_reading(1000, 5)
        self.size(COLS, ROWS)
        time.sleep(1)
        self.keys("y")
        time.sleep(0.5)
        self.assertEqual(self.ran(), [])
        self.reading.set()
        self.wait_text("y yes · n or Esc no")
        time.sleep(0.6)
        self.assertEqual(self.ran(), [])
        self.keys("y")
        self.wait_text("task merge 5: done")
        self.assertEqual(self.ran(), ["merge 5"])

    def test_the_end_of_stdin_ends_it_while_the_question_is_not_printed(self):
        self.decide()
        self.stop_reading(COLS, ROWS)
        self.keys("a")
        time.sleep(0.5)
        self.keys("y")
        self.p.stdin.close()
        self.assertEqual(self.p.wait(timeout=10), 0)
        self.assertEqual(self.ran(), [])

    def asked_while_stuck(self, *kinds):
        """The questions and then a new size, all handled while the pipe is full. The lines once it is read again, up to
        the screen of that size."""
        self.decide()
        self.keys("o")
        self.wait_text("ok: open 5")
        self.stop_reading(COLS, ROWS)
        # `o` again changes nothing on the screen; once it ran, the answers and the new screen wait to be written
        self.tell(*({"type": kind} for kind in kinds), {"type": "size", "cols": COLS - 20, "rows": ROWS}, self.key("o"))
        self.wait_ran(2)
        self.assertFalse({"cards", "detail"} & {line["type"] for line in self.lines()})
        self.reading.set()
        end = time.time() + 10
        while (self.lines()[-1]["type"], self.lines()[-1].get("cols")) != ("frame", COLS - 20):
            self.assertLess(time.time(), end, "the screen of the new size did not come; the last lines: "
                            + str([(line["type"], line.get("cols")) for line in self.lines()[-5:]]))
            time.sleep(0.05)
        return self.lines()

    def test_answers_that_wait_for_a_slow_reader_all_come_in_order(self):
        kinds = ["cards", "detail"] * 10
        answers = [line for line in self.asked_while_stuck(*kinds) if line["type"] in ("cards", "detail")]
        self.assertEqual([line["type"] for line in answers], kinds)
        for line in answers:
            if line["type"] == "cards":
                self.assertEqual([c["id"] for c in line["cards"]], ["5", "6", "7", "8"])
            else:
                self.assertEqual((line["id"], line["goal"]), ("5", "GOAL-LINE"))

    def test_a_screen_that_waits_behind_an_answer_comes_too(self):
        lines = self.asked_while_stuck("cards")
        answer = [line["type"] for line in lines].index("cards")
        self.assertEqual((lines[answer + 1]["type"], lines[answer + 1]["cols"]), ("frame", COLS - 20))

    def test_clicks_tick_and_fold_and_the_wheel_scrolls(self):
        self.decide()
        self.click_on("☐ second item")
        self.wait_text("▌ ☑ second item")
        self.assertEqual(json.loads(self.checks.read_text())["cards"]["5"]["checked"], ["second item"])
        self.click_on("▸ Details")
        self.wait_text("DETAILS-TEXT")
        self.click_on("▾ Details")
        self.wait_text("DETAILS-TEXT", gone=True)
        self.click_on("a Approve")
        self.resize_to(COLS, 16)
        before = self.text(self.shown()[-1])
        self.tell({"type": "mouse", "action": "wheel", "x": 5, "y": 5, "dy": 1})
        self.wait_text(before.split("\n")[1], gone=True)
        self.tell({"type": "mouse", "action": "wheel", "x": 5, "y": 5, "dy": -1})
        self.wait_text(before)
        self.assertNotIn("y yes", before)
        self.assertEqual(self.ran(), [])

    def test_g_says_that_lazygit_needs_a_terminal(self):
        self.run_file(5, self.worktree(5))
        self.install_fake()
        self.frames()
        self.wait_text(" Board ")
        self.keys("g", "g", "enter")
        self.wait_text("#5 Alpha")
        self.wait_text(" Decide ")
        self.keys("g")
        shown = self.text(self.wait_text("Lazygit needs a terminal"))
        self.assertNotIn("Open Lazygit?", shown)
        self.keys("g")
        time.sleep(0.5)
        self.assertFalse(self.fake_ran())

    # ---------- what the screen is of ----------

    def answered(self, kind, timeout=10):
        """The next line of this kind that comes after the question for it."""
        count = len([line for line in self.lines() if line["type"] == kind])
        self.tell({"type": kind})
        end = time.time() + timeout
        while True:
            found = [line for line in self.lines() if line["type"] == kind]
            if len(found) > count:
                return found[-1]
            self.assertLess(time.time(), end, f"no answer to {kind}")
            time.sleep(0.02)

    def test_it_says_which_card_it_shows_and_goes_to_another_one(self):
        self.frames()
        frame = self.wait_text("▶ #5 ")
        self.assertEqual(frame["card"], "5")
        self.assertFalse({"open", "busy", "running"} & set(frame))
        cards = self.answered("cards")
        self.assertEqual([(c["id"], c["title"], c["status"], c["repo"]) for c in cards["cards"]][:2],
                         [("5", "Alpha", "In review", "someone/app"), ("6", "Beta", "Blocked", "someone/app")])
        self.assertNotIn("error", cards)
        self.assertEqual(self.answered("detail"), {"type": "detail"})  # no card is open
        self.tell({"type": "select", "id": "8"})
        self.assertEqual(self.wait_text("▶ #8 ")["card"], "8")
        self.tell({"type": "open", "id": "5"})
        frame = self.wait_text("3 files, +120 −40")
        self.assertEqual((frame["card"], frame["open"]), ("5", True))
        detail = self.answered("detail")
        self.assertEqual((detail["id"], detail["loading"], detail["goal"]), ("5", False, "GOAL-LINE"))
        self.assertIn("SUMMARY-TEXT", detail["report"])
        self.tell({"type": "open", "id": "999"}, {"type": "select"}, {"type": "open", "id": "7"})
        self.wait_text("READY-GOAL")  # a Ready card's Issue, as with Enter; the other two are nothing
        self.tell({"type": "select", "id": "5"})
        self.assertNotIn("open", self.wait_text("▶ #5 "))

    def test_it_does_not_leave_a_person_who_writes_or_is_asked_and_says_what_runs(self):
        self.decide()
        self.keys("e", "途中")
        self.assertEqual(self.wait_text("│ 途中")["busy"], "writing")
        self.tell({"type": "select", "id": "8"}, {"type": "open", "id": "6"})
        self.keys("の文")
        self.wait_text("│ 途中の文")
        self.tell(self.key("n", ctrl=True))
        self.assertEqual(self.wait_text("y yes · n or Esc no")["busy"], "question")
        time.sleep(0.5)
        self.tell({"type": "open", "id": "6"})
        self.assertEqual(len(self.answered("cards")["cards"]), 4)  # it goes on answering
        (self.t / "wait").touch()
        self.keys("y")
        frame = self.wait_text("running: task comment 5")
        self.assertEqual((frame["card"], frame["running"]), ("5", "task comment 5"))
        self.assertNotIn("busy", frame)
        (self.t / "wait").unlink()
        self.assertNotIn("running", self.wait_text("task comment 5: done"))
        self.assertEqual(self.ran(), ["comment 5 -"])

    # ---------- sizes, broken lines, the end ----------

    def test_nothing_is_drawn_before_a_size_and_only_what_changed_after_it(self):
        self.frames(size=None)
        self.keys("enter")
        end = time.time() + 15
        while not self.lines():
            self.assertLess(time.time(), end, "no hello")
            time.sleep(0.05)
        time.sleep(1)
        self.assertEqual([line["type"] for line in self.lines()], ["hello"])
        self.size(COLS, ROWS)
        self.wait_text(" Board ")  # the Enter was for no screen
        time.sleep(0.5)
        count = len(self.lines())
        self.size(COLS, ROWS)
        time.sleep(1.5)
        self.assertEqual(len(self.lines()), count)
        self.keys("j")
        self.wait_text("▶ #6")
        self.assertEqual(len(self.lines()), count + 1)

    def test_a_new_size_a_tiny_one_and_broken_lines(self):
        self.decide()
        self.keys("e", "書きかけ")
        self.wait_text("│ 書きかけ")
        for cols, rows in ((60, 20), (1, 1), (0, 0), (2, 40), (200, 1), (0, 9), (90.0, 30.0)):
            self.resize_to(cols, rows)
            self.assertEqual(len(self.shown()[-1]["lines"]), rows)
        self.wait_text("│ 書きかけ")
        count = len(self.lines())
        self.tell(b"", b"{", b"\xff\xfe", b"[]", b"null", b"7", b'"key"', b'{"type":"key"}', b'{"type":7}', b'{"type":"later"}',
                  b'{"type":"key","text":"\\ud800"}', b'{"type":"key","name":"f13"}', b'{"type":"key","text":7}',
                  b'{"type":"size","cols":-1,"rows":5}', b'{"type":"size","cols":65535,"rows":65535}',
                  b'{"type":"size","cols":"80","rows":24}', b'{"type":"size","cols":80.5,"rows":24}', b'{"type":"paste"}',
                  b'{"type":"mouse","action":"press","x":-1,"y":2}', b'{"type":"mouse","action":"drag","x":1,"y":2}',
                  b'{"type":"mouse","action":"press","button":"right","x":1,"y":2}',
                  b'{"type":"mouse","action":"press","x":60000,"y":60000}', b"[" * 100000)
        time.sleep(1)
        self.assertEqual(len(self.lines()), count, self.lines()[-1])
        self.keys("です")
        self.wait_text("│ 書きかけです")
        self.p.stdin.close()
        self.assertEqual(self.ended(), (0, {"type": "end"}))

    def assert_gone(self, pids):
        end = time.time() + 5
        for pid in pids:
            while True:
                state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout
                if not state.strip() or state.strip().startswith("Z"):
                    break
                self.assertLess(time.time(), end, f"{pid} is still there")
                time.sleep(0.1)

    def hang(self, name):
        """The fake `gh` or `task` never answers from here on; the file its numbers and its child's go to."""
        pids = self.tmp / f"{name}-pids"
        (self.tmp / name).write_text(HANGING_GH.replace("$PIDS", str(pids)))
        return pids

    def wait_pids(self, path, count):
        end = time.time() + 15
        while not path.exists() or len(path.read_text().split()) < 2 * count:
            self.assertLess(time.time(), end, f"{path.name} did not run {count} time(s)")
            time.sleep(0.05)
        return [int(pid) for pid in path.read_text().split()]

    def test_a_closed_stdin_ends_it_at_once_with_the_gh_and_the_task_open_it_waits_for(self):
        gh, opened = self.hang("gh"), self.hang("task")
        self.frames()
        self.wait_text(" Board ")
        self.keys("f", "enter")
        pids = self.wait_pids(gh, 2)  # the board, and the comments
        self.keys("o")  # the screen waits for this one
        pids += self.wait_pids(opened, 1)
        started = time.time()
        self.p.stdin.close()
        self.assertEqual(self.ended(timeout=5), (0, {"type": "end"}))
        self.assertLess(time.time() - started, 4)
        self.assert_gone(pids)

    def test_ctrl_c_is_the_terminals(self):
        ctrl_c = self.key("c", ctrl=True)
        self.decide()
        self.keys("e", "書きかけ")
        self.wait_text("│ 書きかけ")
        self.tell(ctrl_c)
        self.wait_text("not sent yet: the text stays here while task-rs runs")
        self.tell(ctrl_c)
        self.wait_text("press q again to quit")
        self.tell(ctrl_c)
        self.assertEqual(self.ended(), (0, {"type": "end"}))
        self.said = []
        self.frames()
        self.wait_text(" Board ")
        self.tell(ctrl_c)
        self.assertEqual(self.ended(), (0, {"type": "end"}))

    def test_an_end_line_and_a_stdout_nobody_reads(self):
        self.decide()
        self.keys("e", "書きかけ")
        self.wait_text("│ 書きかけ")
        self.tell({"type": "end"})  # not asked about the text: there may be nobody to ask
        self.assertEqual(self.ended(), (0, {"type": "end"}))
        self.said = []
        self.frames(read=False)
        for n in range(100):  # far more than a pipe holds
            self.size(COLS + n % 2, ROWS)
            time.sleep(0.01)
        self.p.stdin.close()
        self.assertEqual(self.p.wait(timeout=10), 0)

    def test_a_closed_stdin_waits_for_the_action_under_way_as_q_does(self):
        (self.t / "wait").write_text("")
        self.decide()
        self.keys("a")
        self.wait_text("y yes · n or Esc no")
        time.sleep(0.5)
        self.keys("y")
        self.wait_ran(1)
        self.keys("q")
        self.wait_text("wait: task merge 5 is still running")
        self.p.stdin.close()
        time.sleep(1)
        self.assertIsNone(self.p.poll())
        self.assertEqual(self.ran("ended"), [])
        reads = len(self.calls())
        (self.t / "wait").unlink()
        self.assertEqual(self.ended(), (0, {"type": "end"}))
        self.assertEqual((self.ran(), self.ran("ended")), (["merge 5"], ["merge 5"]))
        self.assertEqual(len(self.calls()), reads)

    def test_without_a_config_it_says_so_in_its_last_line(self):
        (self.home / ".config" / "task-hub" / "config.ini").unlink()
        self.frames(size=None)
        code, last = self.ended()
        self.assertEqual((code, last["type"]), (1, "end"))
        self.assertIn("the board is not configured", last["error"])
        self.assertIn("[board]", last["help"])


COMMENTS_GH = """#!{python}
# gh for the end-to-end test: task-rs's read of an Issue's comments, else the fake of tests/test_task.py
import json, os, sys
if "comments(last: 100)" in " ".join(sys.argv):
    number = next(a for a in sys.argv if a.startswith("number=")).split("=")[1]
    with open(os.environ["TASK_TEST_GH_DB"]) as f:
        bodies = json.load(f)["issues"][number]["comments"]
    nodes = [{{"author": {{"login": "jyoka"}}, "createdAt": f"2026-10-10T05:{{n:02}}:00Z",
              "body": b if isinstance(b, str) else b["body"]}} for n, b in enumerate(bodies)]
    print(json.dumps({{"data": {{"repository": {{"issue": {{"comments": {{"totalCount": len(nodes), "nodes": nodes}}}}}}}}}}))
else:
    os.execv("{gh}", ["{gh}", *sys.argv[1:]])
"""


class SendBackEndToEndTest(TuiCase):
    """The real bin/task behind the TUI, with the fake GitHub and agent of tests/test_task.py."""

    def setUp(self):
        super().setUp()
        self.hub = test_task.TaskTest("task")  # its HOME, fake GitHub and helpers, not its tests
        self.hub.setUp()
        self.addCleanup(self.hub.tearDown)
        self.gh = self.hub.root / "gh-with-comments"
        self.gh.write_text(COMMENTS_GH.format(python=sys.executable, gh=self.hub.root / "gh"))
        self.gh.chmod(0o755)

    def env(self):
        return {**self.hub.env, "TERM": "xterm-256color", "TASK_GH": str(self.gh), "TASK_RS_TASK": str(test_task.BIN)}

    def test_a_send_back_from_the_tui_is_on_the_issue_as_written_and_the_agent_runs_again_with_it(self):
        tid = self.hub.new("ok", "日本語の題名")
        self.hub.task("start", tid)
        self.assertEqual(self.hub.wait(tid), "In review")
        self.hub.wait_ended(tid)
        self.hub.task("list")  # the local board, as task-rs reads it
        before = self.hub.comments(tid)
        self.start()
        self.press("\r")
        self.wait_screen(f"a runs task merge {tid}")
        self.press("e")
        self.wait_screen("write here")
        self.press("挨拶を大文字に。\r\r- 二行目は \"引用\" と `code`")
        self.wait_screen("│ - 二行目は")
        self.press("\x1b")
        self.wait_screen("not sent yet", self.status)
        self.press("s")
        self.wait_screen("y yes · n or Esc no")
        self.assertIn(f"task send-back {tid}", self.screen.text())
        self.assertEqual(self.hub.comments(tid), before)
        self.settle(0.5)
        self.press("y")
        self.wait_screen(f"task send-back {tid}: done", timeout=60)
        text = "挨拶を大文字に。\n\n- 二行目は \"引用\" と `code`"
        sent = self.hub.comments(tid)[len(before)]
        self.assertEqual(sent.strip(), text)  # no mark of task-hub's: it is the person's
        self.assertIn("Ready", [e["event"] for e in self.hub.events_of(tid)][-3:])
        self.hub.wait_for(lambda: len(self.hub.agent_calls()) == 2)
        self.assertIn("> 挨拶を大文字に。\n>", self.hub.agent_calls()[1]["prompt"])
        self.assertEqual(self.hub.wait(tid), "In review")
        self.hub.wait_ended(tid)
        self.assertEqual(self.quit(), 0)


class ListIsTaskListTest(TuiCase):
    """`task-rs list` prints what `task list` prints, on the board and files the real bin/task leaves."""

    def test_the_pre_start_check_column_and_its_words_are_bin_tasks(self):
        hub = test_task.TaskTest("task")
        hub.setUp()
        self.addCleanup(hub.tearDown)
        tids = never, go, edited, nogo, unread = [hub.new(f"ok READY={mode}", title) for mode, title in (
            ("go", "never"), ("go", "go"), ("go", "edited"), ("nogo", "nogo"), ("go", "unread"))]
        for tid in (go, edited, nogo):
            hub.task("check", tid)
        hub.add_goal_line(edited, "One more line.")
        hub.add_goal_line(nogo, "Readiness: require")  # an edit too: checked again below
        hub.task("check", nogo)
        for tid in tids[:-1]:
            hub.move(tid, "Ready")
        for names in ({"readiness": "require"}, {"readiness": "off", "pre_start_check": "require"}):
            hub.write_config(**names)
            hub.task()  # reads each Ready card's verdict; require starts only the one with a GO
            self.assertEqual(hub.wait(go), "In review")
            hub.wait_ended(go)
            if hub.status(unread) == "Backlog":
                hub.move(unread, "Ready")
            for config in (names, {"readiness": "", "pre_start_check": "warn"}, {}):  # {}: off, but for nogo's own line
                hub.write_config(**config)
                listed = hub.task("list")
                r = subprocess.run([str(self.binary), "list"], capture_output=True, text=True, timeout=30, env=hub.env)
                self.assertEqual(r.stdout.splitlines(), listed.splitlines(), r.stderr)
                self.assertIn("waits_for,pre_start_check}", listed)
                self.assertIn(",NO-GO", listed)
                if config:
                    self.assertIn(",not checked", listed)
                    self.assertIn(",goal changed", listed)

    def test_fetch_keeps_each_cards_machine_in_the_board_file_bin_task_reads(self):
        hub = test_task.TaskTest("task")
        hub.setUp()
        self.addCleanup(hub.tearDown)
        tid, state = hub.new("ok"), hub.root / ".local/state/task-hub"

        def fetched():
            r = subprocess.run([str(self.binary), "fetch"], capture_output=True, text=True, timeout=30, env=hub.env)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads((state / "board-cache.json").read_text())["items"][0]
        self.assertNotIn("runs_on", fetched())  # one machine: GitHub is asked nothing of the field
        (state / "board-meta.json").unlink(missing_ok=True)
        hub.add_runs_on_field()
        hub.write_config("\n[machine]\nname = mac\n")
        hub.runs_on(tid, "linux")
        self.assertEqual([*fetched()["runs_on"].values()], ["linux"])  # the field's name from GitHub
        hub.task("list", "--max-age", "0")
        self.assertIn("runs_on", json.loads((state / "board-meta.json").read_text())["board"])
        self.assertEqual([*fetched()["runs_on"].values()], ["linux"])  # ... and from the file bin/task keeps


class LocalFilesTest(TuiCase):
    """task-rs finds and reads config.ini and events.jsonl as bin/task does: both read the same files here."""

    def setUp(self):
        super().setUp()
        self.hub = test_task.TaskTest("task")
        self.hub.setUp()
        self.addCleanup(self.hub.tearDown)

    def rs(self, *args, env=None):
        r = subprocess.run([str(self.binary), *args], capture_output=True, text=True, timeout=30, cwd=self.tmp,
                           env=env or self.hub.env)
        return r.stdout

    def test_events_with_a_byte_that_is_not_utf_8_are_all_shown(self):
        events = self.hub.root / ".local/state/task-hub/events.jsonl"
        events.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps({"id": str(n), "event": "Done", "title": f"題名 {n}", "repo": "jyoka/app"},
                            ensure_ascii=False).encode() for n in range(1, 5)]
        lines[1] = lines[1].replace("題".encode(), b"\xff")  # one byte that is never UTF-8
        lines[2] = lines[2].replace("題".encode(), "題".encode()[:2])  # a character cut short
        events.write_bytes(b"\n".join(lines) + b"\n")
        said = self.hub.task("events")
        self.assertEqual([line.split(" | ")[1] for line in said.splitlines()], ["題名 1", "\ufffd名 2", "\ufffd名 3", "題名 4"])
        self.assertEqual(self.rs("events"), said)

        # the TUI too: its events, and the card's last one
        shutil.copy(events, self.state / "events.jsonl")
        self.write_board(item(4, "Alpha", "In review"))
        self.start()
        self.wait_screen("題名 1")
        self.assertIn("\ufffd名 2", self.screen.text())
        self.assertEqual(self.quit(), 0)

    def test_default_in_config_ini_stands_in_where_bin_tasks_config_lets_it(self):
        hub = self.hub
        hub.move(hub.new("ok"), "Ready")
        hub.new("ok", "Waits")  # in Backlog: `list` says its check only when the repo is autopilot's
        config = hub.root / ".config/task-hub/config.ini"
        rest = config.read_text().replace("project = jyoka/2\nissues = jyoka/tasks\n", "").replace("readiness = off\n", "")
        self.assertNotIn("jyoka/tasks", rest)
        board, no_board = "project = jyoka/2\nissues = jyoka/tasks\n", rest.replace("[board]\n", "")
        for name, text, configured in (
                ("both in [DEFAULT]", f"[DEFAULT]\n{board}{rest}", True),
                ("one in [DEFAULT]", "[DEFAULT]\nissues = jyoka/tasks\n" + rest.replace("[board]\n", "[board]\nproject = jyoka/2\n"), True),
                ("no [board] at all", f"[DEFAULT]\n{board}{no_board}", True),
                ("[DEFAULT] at the end", f"{rest}\n[DEFAULT]\n{board}", True),
                ("the section's own value first", "[DEFAULT]\nissues = jyoka/other\n" + rest.replace("[board]\n", f"[board]\n{board}"), True),
                ("an empty value is a value", f"[DEFAULT]\n{board}" + rest.replace("[board]\n", "[board]\nissues =\n"), False),
                ("another case is another section", f"[default]\n{board}{rest}", False),
                # bin/task gives these names a value itself, so [DEFAULT] never stands in for them
                ("[runner]'s check", f"[DEFAULT]\n{board}readiness = require\npre_start_check = off\n{rest}", True),
                ("[autopilot]'s repos", f"[DEFAULT]\n{board}repos = jyoka/app\n{rest}", True)):
            with self.subTest(name):
                hub.task("list")  # the local board as the last config left it
                config.write_text(text)
                said = hub.task("list", code=0 if configured else 1)
                self.assertEqual("the board is not configured" in said, not configured, said)
                self.assertEqual(self.rs("list"), said)
                hub.write_config()

    def test_without_home_the_home_is_the_logins_as_in_bin_task(self):
        env = {k: v for k, v in self.env().items() if k != "HOME"}
        # the home Python finds without HOME. It is the real one: both only read the events there
        login = subprocess.run([sys.executable, "-c", "from pathlib import Path; print(Path.home())"], env=env,
                               capture_output=True, text=True, check=True).stdout.strip()
        with_home = {**env, "HOME": login}
        before, without, after = self.rs("events", env=with_home), self.rs("events", env=env), self.rs("events", env=with_home)
        self.assertTrue(without in (before, after), "not what it says with HOME set")  # never prints the events
        task = subprocess.run([sys.executable, str(ROOT / "bin/task"), "events"], env=env, capture_output=True, text=True,
                              timeout=30, stdin=subprocess.DEVNULL).stdout
        for said in (without, task):
            if "none yet" in said:
                self.assertEqual(said, "events: none yet in ~/.local/state/task-hub/events.jsonl\n")
        self.assertEqual("none yet" in without, "none yet" in task)

    def test_the_shown_path_is_whole_whatever_home_is(self):
        home = str(self.home)
        for at, shown in (("/", "~/.config/task-hub/config.ini"), ("", "~/.config/task-hub/config.ini"),
                          (home + "/none", "~/.config/task-hub/config.ini"), (home + "/none/", "~/.config/task-hub/config.ini")):
            with self.subTest(at):
                said = self.rs("list", env={**self.env(), "HOME": at})
                self.assertEqual(said.splitlines()[0], f"error: the board is not configured in {shown}")


class NoTerminalCase(TuiCase):
    """`task-rs tui` started with no terminal, as an agent does. Rex is off (TASK_REX=0) unless a test turns it on."""

    def setUp(self):
        super().setUp()
        self.write_board(item(1, "one", "Ready"))

    def env(self):
        return {"HOME": str(self.home), "PATH": self.path, "TASK_GH": str(self.tmp / "gh"), "TASK_REX": "0"}

    def tui(self, **env):
        return subprocess.run([str(self.binary), "tui"], cwd=self.repo, capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL, env={**self.env(), **env})

    def tui_on_pty_without_tty(self, **env):
        """stdout on a PTY but no terminal to read keys from: stdin not one and, in a new session, no /dev/tty, as when
        an agent runs `task-rs tui` with its output on a pane. Returns (exit code, stdout, stderr)."""
        master, slave = os.openpty()
        p = subprocess.Popen([str(self.binary), "tui"], cwd=self.repo, stdin=subprocess.DEVNULL, stdout=slave,
                             stderr=subprocess.PIPE, start_new_session=True, env={**self.env(), **env})
        try:
            out = read_pty_until_exit(master, p, 30)
        finally:
            os.close(slave)
            os.close(master)
        code = p.wait(timeout=30)
        err = p.stderr.read().decode()
        p.stderr.close()
        return code, out.decode().replace("\r\n", "\n"), err


class HerdrPaneTest(NoTerminalCase):
    """Inside herdr: it opens a herdr pane to the right and runs there. `herdr` (HERDR_BIN_PATH) is a fake that notes
    each call and answers `pane split` with a new pane's id."""

    def setUp(self):
        super().setUp()
        self.herdr_calls = self.tmp / "herdr-calls"
        herdr = self.tmp / "herdr"
        herdr.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{self.herdr_calls}"\n'
                         'case "$1 $2" in\n'
                         '  "pane split") [ -n "$HERDR_FAIL" ] && { echo "no such pane" >&2; exit 3; }\n'
                         '    echo \'{"result":{"pane":{"pane_id":"p9"}}}\' ;;\n'
                         'esac\n')
        herdr.chmod(0o755)
        self.herdr = herdr

    def env(self):
        return {**super().env(), "HERDR_BIN_PATH": str(self.herdr)}

    def calls(self):
        return self.herdr_calls.read_text().splitlines() if self.herdr_calls.exists() else []

    def test_with_output_on_a_pty_but_no_terminal_to_read_it_opens_a_pane_too(self):
        code, out, err = self.tui_on_pty_without_tty(HERDR_PANE_ID="p1")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out.strip(), "tui: opened in herdr pane p9, to the right of p1")
        self.assertEqual(self.calls(), [
            f"pane split --pane p1 --direction right --cwd {os.path.realpath(self.repo)} --focus",
            f"pane run p9 '{self.binary}' tui"])

    def test_with_output_on_a_pty_but_no_terminal_to_read_and_no_herdr_it_is_an_error_not_a_panic(self):
        for env in ({"HERDR_PANE_ID": "p1", "TASK_HERDR": "0"}, {}):
            with self.subTest(env):
                code, out, err = self.tui_on_pty_without_tty(**env)
                self.assertEqual(code, 1, out + err)  # not -6 (SIGABRT) with a core
                self.assertIn("error: the TUI needs a terminal", out)
                self.assertNotIn("panicked", err)
                self.assertEqual(self.calls(), [])

    def test_with_no_terminal_it_opens_a_pane_to_the_right_and_runs_the_same_binary_there(self):
        r = self.tui(HERDR_PANE_ID="p1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip(), "tui: opened in herdr pane p9, to the right of p1")
        self.assertEqual(self.calls(), [
            f"pane split --pane p1 --direction right --cwd {os.path.realpath(self.repo)} --focus",
            f"pane run p9 '{self.binary}' tui"])
        self.assertFalse(self.gh_calls.exists())

    def test_task_herdr_0_and_no_herdr_pane_leave_herdr_alone(self):
        for env in ({"HERDR_PANE_ID": "p1", "TASK_HERDR": "0"}, {}):
            with self.subTest(env):
                r = self.tui(**env)
                self.assertEqual(r.returncode, 1)  # no terminal to draw on: an error, not a panic
                self.assertIn("error: the TUI needs a terminal, and stdout is not one", r.stdout)
                self.assertNotIn("panicked", r.stderr)
                self.assertEqual(self.calls(), [])

    def test_a_failing_herdr_is_an_error_not_a_hang(self):
        r = self.tui(HERDR_PANE_ID="p1", HERDR_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: herdr pane split failed: no such pane", r.stdout)  # task-rs says errors on stdout
        self.assertEqual(len(self.calls()), 1)


class RexPaneTest(NoTerminalCase):
    """Inside Rex: it opens a Rex block to the right and runs there. `rex` (in REX_BIN_DIR) is a fake that notes each
    argument of a call and answers `split` with the new block's id, as Rex Server 1.1 does."""

    def setUp(self):
        super().setUp()
        self.rex_calls = self.tmp / "rex-calls"
        bin_dir = self.tmp / "rex bin"
        bin_dir.mkdir()
        rex = bin_dir / "rex"
        rex.write_text(f'#!/bin/sh\n{{ printf "[%s]" "$@"; echo; }} >> "{self.rex_calls}"\n'
                       '[ -n "$REX_FAIL" ] && { echo "Error: block target \\"b1\\" not found" >&2; exit 3; }\n'
                       'echo block:b9\n')
        rex.chmod(0o755)
        self.pane = {"REX_BLOCK": "b1", "REX_BIN_DIR": str(bin_dir), "TASK_REX": "1"}
        self.split = f"[--autostart=false][split][-b][b1][--ratio][40][--][{self.binary}][tui]"

    def calls(self):
        return self.rex_calls.read_text().splitlines() if self.rex_calls.exists() else []

    def test_with_no_terminal_it_opens_a_block_to_the_right_and_runs_the_same_binary_there(self):
        r = self.tui(**self.pane)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "tui: opened in Rex block:b9, to the right of b1\n")
        self.assertEqual(self.calls(), [self.split])
        self.assertFalse(self.gh_calls.exists())

    def test_with_output_on_a_pty_but_no_terminal_to_read_it_opens_a_block_too(self):
        code, out, err = self.tui_on_pty_without_tty(**self.pane)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out, "tui: opened in Rex block:b9, to the right of b1\n")
        self.assertEqual(self.calls(), [self.split])

    def test_task_rex_0_and_no_rex_block_leave_rex_alone(self):
        for env in ({"TASK_REX": "0"}, {"REX_BLOCK": ""}):
            with self.subTest(env):
                r = self.tui(**{**self.pane, **env})
                self.assertEqual(r.returncode, 1)
                self.assertIn("error: the TUI needs a terminal, and stdout is not one", r.stdout)
                self.assertNotIn("panicked", r.stderr)
                self.assertEqual(self.calls(), [])

    def test_a_failing_rex_is_an_error_not_a_hang(self):
        r = self.tui(**self.pane, REX_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn('error: rex split failed: block target "b1" not found', r.stdout)
        self.assertEqual(self.calls(), [self.split])  # once: no second try

    def test_a_rex_that_is_not_there_is_an_error(self):
        r = self.tui(**{**self.pane, "REX_BIN_DIR": str(self.tmp / "gone")})
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"error: could not run {self.tmp}/gone/rex: ", r.stdout)

    def test_on_a_terminal_it_runs_there(self):
        with unittest.mock.patch.object(self, "env", lambda: {**TuiCase.env(self), **self.pane}):
            self.start()
        self.assertEqual(self.quit(), 0)
        self.assertEqual(self.calls(), [])

    def test_in_herdr_inside_rex_it_opens_a_herdr_pane_unless_that_is_off(self):
        herdr = self.tmp / "herdr"
        herdr.write_text('#!/bin/sh\necho \'{"result":{"pane":{"pane_id":"p9"}}}\'\n')
        herdr.chmod(0o755)
        both = {**self.pane, "HERDR_PANE_ID": "p1", "HERDR_BIN_PATH": str(herdr)}
        self.assertEqual(self.tui(**both).stdout, "tui: opened in herdr pane p9, to the right of p1\n")
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.tui(**both, TASK_HERDR="0").stdout, "tui: opened in Rex block:b9, to the right of b1\n")


@unittest.skipIf(WINDOWS, "needs a PTY")
@unittest.skipUnless(shutil.which("cargo"), "needs cargo to build task-rs")
class OutsideDisplayTest(unittest.TestCase):
    def test_no_environment_here_has_what_rex_or_herdr_set_in_their_panes(self):
        pane = {"REX_BLOCK": "b1", "REX_SERVER": "unix:///tmp/rex.sock", "REX_BIN_DIR": "/opt/rex",
                "OSC7577_TOKEN": "token", "HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"}
        for case in (TuiCase, NoTerminalCase, SendBackEndToEndTest):
            with self.subTest(case.__name__), unittest.mock.patch.dict(os.environ, pane):
                os.environ.pop("TASK_REX", None)
                test = case()
                self.addCleanup(test.doCleanups)
                test.setUp()
                for env in (test.env(), dict(os.environ)):
                    self.assertEqual([k for k in env if k.startswith(test_task.OUTSIDE_DISPLAY)], [])
                    self.assertEqual(env.get("TASK_REX"), "0")
                test.doCleanups()
                self.assertEqual(os.environ["REX_BLOCK"], "b1")  # back for the others


class DetailsGateTest(TuiCase):
    """The details say whether a card moves by itself: autopilot and the pre-start check, from config.ini, the Goal and
    readiness.json, and they change when those files do. Nothing is asked of GitHub."""

    def card(self, number, title, status, body, repo="someone/app"):
        card = item(number, title, status, repo)
        card["content"]["body"] = body
        return card

    def readiness(self, key=("someone", "7", "someone/tasks"), **cards):
        """readiness.json as bin/task writes it, each card's verdict given to the Goal `(verdict, goal)`."""
        def hashed(goal):  # bin/task's goal_hash
            return hashlib.sha256(goal.replace("\r\n", "\n").strip().encode()).hexdigest()[:16]
        entries = {n[1:]: {"read": "", "research": v == "research", "verdict": "" if v == "research" else v,
                           "hash": hashed(goal)} for n, (v, goal) in cards.items()}
        (self.state / "readiness.json").write_text(json.dumps({"key": list(key), "cards": entries}))

    def details(self):
        """The screen with its runs of spaces made one: the details' label and value, and each pane, stay on a row."""
        return re.sub(r" +", " ", self.screen.text())

    def config(self, *lines):
        path = self.home / ".config" / "task-hub" / "config.ini"
        path.write_text("[board]\nproject = someone/7 ; a comment\nissues = someone/tasks\n\n" + "\n".join(lines) + "\n")

    def test_the_details_show_autopilot_and_the_gate_and_follow_the_files(self):
        gated, off = "### Goal\nsomething\nReadiness: require", "### Goal\nother\n- **Autopilot: off**"
        self.config("[autopilot]", "repos = someone/else,", "  SomeOne/App ; a comment", "", "[runner]", "readiness = warn")
        self.readiness(_5=("NO-GO", gated))
        self.write_board(self.card(5, "Gated", "In review", gated), self.card(6, "Kept", "Blocked", off),
                         self.card(7, "Elsewhere", "Backlog", "### Goal\nthird", repo="someone/third"))
        self.start()

        self.wait_screen("#5 Gated")
        self.wait_screen("autopilot on（[autopilot] repos にある）", self.details)
        self.wait_screen("pre-start check require・NO-GO（task check で GO が要る）", self.details)
        self.press("j")
        self.wait_screen("#6 Kept")
        self.wait_screen("autopilot off（Goal に Autopilot: off）", self.details)
        self.wait_screen("pre-start check warn・unknown（GO がなくても始まる）", self.details)
        self.press("j")
        self.wait_screen("#7 Elsewhere")
        self.wait_screen("autopilot off（repo が [autopilot] repos に無い）", self.details)

        # with no key: the verdict arrives, then is one for an earlier Goal, then is another board's
        self.press("k")
        self.wait_screen("#6 Kept")
        self.readiness(_6=("GO", off))
        self.wait_screen("pre-start check warn・GO（GO があるので始められる）", self.details)
        self.readiness(_6=("GO", "### Goal\nbefore an edit"))
        self.wait_screen("pre-start check warn・goal changed（GO がなくても始まる）", self.details)
        self.readiness(key=("someone", "8", "someone/tasks"), _6=("GO", off))
        self.wait_screen("pre-start check warn・unknown（GO がなくても始まる）", self.details)
        self.readiness(_6=("research", off))
        self.wait_screen("pre-start check 対象外（--research のカード）", self.details)

        # with no key: the config changes
        self.press("k")
        self.wait_screen("#5 Gated")
        self.config("[runner]", "readiness = off")
        self.wait_screen("autopilot off（repo が [autopilot] repos に無い）", self.details)
        self.wait_screen("pre-start check require・unknown（task check で GO が要る）", self.details)
        self.assertEqual(self.quit(), 0)
        self.assertFalse(self.gh_calls.exists(), "the details asked GitHub")

    def test_repos_on_two_lines_a_research_card_and_an_off_line_in_a_list_item(self):
        required, off = "### Goal\nReadiness: require\n", "### Goal\n- **Autopilot: off**\n"
        config = self.home / ".config" / "task-hub" / "config.ini"
        config.write_text(config.read_text() + "\n[autopilot]\nrepos = other/thing,\n    Someone/App ; the app\n"
                                                "\n[runner]\nreadiness = warn\n")
        self.readiness(_5=("NO-GO", required), _7=("research", ""))
        self.write_board(self.card(5, "Alpha", "In review", required), self.card(6, "Beta", "Backlog", off),
                         self.card(7, "Gamma", "Backlog", "", repo="someone/lib"))
        self.start()
        self.wait_screen("autopilot on（[autopilot] repos にある）", self.details)
        self.wait_screen("pre-start check require・NO-GO（task check で GO が要る）", self.details)
        self.press("j")  # the order of the board: In review, then Backlog as updated last first
        self.wait_screen("#7 Gamma")
        self.wait_screen("autopilot off（repo が [autopilot] repos に無い）", self.details)
        self.wait_screen("pre-start check 対象外（--research のカード）", self.details)
        self.press("j")
        self.wait_screen("#6 Beta")
        self.wait_screen("autopilot off（Goal に Autopilot: off）", self.details)
        self.wait_screen("pre-start check warn・unknown（GO がなくても始まる）", self.details)
        self.assertEqual(self.quit(), 0)

    def test_the_board_stays_as_it_was(self):
        self.config("[autopilot]", "repos = someone/app")
        self.write_board(self.card(5, "Gated", "In review", "### Goal\nsomething"))
        self.start()
        row = next(line for line in self.wait_screen("#5 Gated").splitlines() if "▶" in line)
        self.assertRegex(row.split("│")[1], r"^▶ #5 +review +Gated +$")


class ClosedPipeTest(TuiCase):
    """Output into a pipe whose reader is gone (`task-rs list --watch | head -1`, a monitor that stopped): task-rs
    stops quietly, never with a panic and a core dump."""

    def run_into_closed_pipe(self, *args, stream="stdout"):
        r, w = os.pipe()
        os.close(r)
        pipes = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, stream: w}
        try:
            return subprocess.run([str(self.binary), *args], cwd=self.tmp, timeout=30, stdin=subprocess.DEVNULL,
                                  env={"HOME": str(self.home), "PATH": self.path, "TASK_GH": str(self.tmp / "gh"),
                                       "TASK_REX": "0", "TASK_WATCH_ONCE": "1"}, **pipes)
        finally:
            os.close(w)

    def test_every_command_stops_quietly(self):
        self.write_board(item(5, "Alpha", "Ready"))
        (self.state / "events.jsonl").write_text('{"id": 5, "event": "Done", "title": "Alpha"}\n')
        for args, stream, code in [(["list"], "stdout", 0), (["list", "--watch"], "stdout", 0),
                                   (["events"], "stdout", 0), (["--help"], "stdout", 0), (["--version"], "stdout", 0),
                                   (["list"], "stderr", 0), (["nope"], "stdout", 2)]:
            with self.subTest(args=args, stream=stream):
                r = self.run_into_closed_pipe(*args, stream=stream)
                self.assertEqual(r.returncode, code)  # a signal (the panic's abort) would be negative
                if stream == "stderr":  # the note on stderr is lost, never the board on stdout
                    self.assertIn(b"counts: Backlog=0, Ready=1", r.stdout)


class ReadmeTest(unittest.TestCase):
    """rust/README.md, "Install the binary". Here, not next to the workflow's tests in test_ci: a rust-only PR runs this
    file. Needs no cargo."""

    def test_it_downloads_both_binaries_by_their_names(self):
        readme = (RUST / "README.md").read_text(encoding="utf-8")
        for name in ("task-rs-x86_64-unknown-linux-musl", "task-rs-aarch64-apple-darwin"):
            with self.subTest(name):
                self.assertIn(f"-R jyoka/task-hub -p '{name}' \\\n  -O ~/.local/bin/task-rs.new --clobber", readme)


if __name__ == "__main__":
    unittest.main()
