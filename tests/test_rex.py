"""rex/: task-hub's board as a Rex block (an experiment, rex/README.md), and the runs shown in Rex (RexDisplay), on a
Rex server of the test's own.

The real Rex runs the real rex/init.lua, which runs the real task-rs (built here, tests/test_task_rs.py) on a made-up board
with a fake `task` and `gh` (BlockTest), or on the fakes of tests/test_task.py with the real bin/task (BlockEndToEndTest):
no GitHub, no agent, and neither the person's Rex server nor their config. Skipped where there is no Rex Server 1.1 or
later (CI has none): TASK_TEST_REX, else the preview where rex/README.md puts it, else `rex` on PATH. The block's tests
also need cargo.
"""
import contextlib
import html.parser
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import test_task  # noqa: E402  its fakes; the module, not the class, so that its tests do not run here again
import test_task_rs  # noqa: E402  the same


def find_rex():
    """The Rex to test with, or None: one whose version is 1.1 or later (block plugins)."""
    kept = sorted(Path.home().glob(".local/share/rex-preview/*/rex"), key=lambda p: p.stat().st_mtime, reverse=True)
    for rex in filter(None, [os.environ.get("TASK_TEST_REX"), *map(str, kept), shutil.which("rex")]):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            said = subprocess.run([rex, "version"], capture_output=True, text=True, timeout=10).stdout
            v = re.match(r"rex (\d+)\.(\d+)", said)
            if v and (int(v[1]), int(v[2])) >= (1, 1):
                return rex
    return None


REX = None if os.name == "nt" else find_rex()

NO_REX = "no Rex Server 1.1 or later on this machine (rex/README.md)"


class Styled(html.parser.HTMLParser):
    """`rex block capture --format html` as rows of (character, look); a look has the fields of a `--frames` span."""

    LOOKS = {"font-weight: bold": "bold", "opacity: 0.5": "dim", "font-style: italic": "italic",
             "text-decoration-line: underline": "underline", "text-decoration-line: line-through": "strikethrough",
             "filter: invert(100%)": "reverse"}

    def __init__(self, text):
        super().__init__()
        self.looks, self.rows, self.unknown = [], [[]], set()
        self.feed(text.rstrip("\n"))

    def color(self, value):
        n = re.fullmatch(r"var\(--vt-palette-(\d+)\)", value)
        if n:
            return test_task_rs.StyledScreen.color(test_task_rs.StyledScreen, int(n[1]))
        rgb = re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", value)
        return "#%02x%02x%02x" % tuple(map(int, rgb.groups())) if rgb else value

    def handle_starttag(self, tag, attrs):
        look = {}
        for rule in filter(None, (r.strip() for r in dict(attrs).get("style", "").split(";"))):
            name, _, value = rule.partition(": ")
            if name in ("color", "background-color"):
                look["fg" if name == "color" else "bg"] = self.color(value)
            elif rule in self.LOOKS:
                look[self.LOOKS[rule]] = True
            elif name not in ("display", "font-family", "white-space", "text-decoration-style"):
                self.unknown.add(rule)
        self.looks.append(look)

    def handle_endtag(self, tag):
        self.looks.pop()

    def handle_data(self, data):
        for c in data:
            if c == "\n":
                self.rows.append([])
            else:
                self.rows[-1].append((c, self.looks[-1]))


class OnRex:
    """A Rex server of the test's own with the block's plugin in it, and what a person does in the block."""

    def configure(self, root, env, **plugin_env):
        self.rex_root, self.rex_env = root, {k: v for k, v in env.items() if not k.startswith("REX")}
        self.config = root / "rexcfg"
        self.config.mkdir()
        (self.config / "task-hub").symlink_to(ROOT / "rex")  # installed as rex/README.md says
        self.declare(**plugin_env)
        self.server = f"unix://{root}/r.sock"

    def declare(self, **plugin_env):
        env = ", ".join(f'{k} = "{v}"' for k, v in plugin_env.items())
        (self.config / "init.lua").write_text(
            f'rex.plugin{{ name = "task-hub", module = "task-hub", env = {{ {env} }} }}\n')

    def own_copy(self):
        """Its own copy of rex/, to edit: `rex config reload` restarts the plugin only when a file changed."""
        code = self.config / "task-hub"
        code.unlink()
        shutil.copytree(ROOT / "rex", code)
        return code / "init.lua"

    def start_rex(self, columns=80, rows=24):
        log = open(self.rex_root / "rex.log", "w")
        self.addCleanup(log.close)
        server = subprocess.Popen(
            [REX, "--autostart=false", "server", "run", "--listen", self.server, "--state-dir", str(self.rex_root / "rexstate"),
             "--config", str(self.config / "init.lua"), "--restore=false"],
            env=self.rex_env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.addCleanup(self.stop, server)
        self.until(lambda: "jyoka.task-hub.board" in subprocess.run(  # the server answers before the plugin is up
            [REX, "--autostart=false", "-S", self.server, "block", "types"], env=self.rex_env, capture_output=True,
            text=True, timeout=20).stdout, "the block's plugin")
        self.rex("session", "new", "t", "-c", str(self.rex_root), "--keep-open")
        self.block = self.new_block(columns, rows)

    def new_block(self, columns, rows):
        block = self.rex("block", "new", "-s", "t", "jyoka.task-hub.board").strip()
        self.rex("block", "call", "-b", block, "resize", json.dumps({"columns": columns, "rows": rows}))
        return block

    def stop(self, server):
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)

    def until(self, ready, what, timeout=20):
        end = time.time() + timeout
        while not ready():
            if time.time() > end:
                self.fail(f"never: {what}\n{(self.rex_root / 'rex.log').read_text()[-1500:]}")
            time.sleep(0.1)

    def rex(self, *args, code=0):
        r = subprocess.run([REX, "--autostart=false", "-S", self.server, *args], env=self.rex_env, capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=20)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def call(self, method, code=0, **args):
        out = self.rex("block", "call", "-b", self.block, method, json.dumps(args), code=code)
        return json.loads(out) if not code and out.strip() else out

    def key(self, *keys):
        self.rex("block", "send-key", "-b", self.block, *keys)

    def type(self, text):
        """The characters as keys, one after the other."""
        self.rex("block", "send", "-b", self.block, "--", text)

    def event(self, kind, **payload):
        """A paste or a click, as the app sends it: columns and rows from 0."""
        self.rex("api", "call", "-s", "t", "block.event",
                 json.dumps({"block_id": self.block, "event": {"type": kind, "payload": payload}}))

    def click_on(self, text):
        for y, line in enumerate(self.shown().split("\n")):
            if text in line:
                x = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line[:line.index(text)])
                return self.event("mouse", action="press", button="left", x=x, y=y)
        self.fail(f"{text!r} is not on the screen")

    def yes(self):
        """y, after the moment in which keys are still taken for the rest of what was typed before the question."""
        time.sleep(0.5)
        self.key("y")

    def shown(self):
        return self.rex("block", "capture", "-b", self.block)

    def see(self, *wanted, gone=(), timeout=10):
        """Wait until the block shows every wanted text and none of the gone ones."""
        end = time.time() + timeout
        while time.time() < end:
            shown = self.shown()
            if all(w in shown for w in wanted) and not any(g in shown for g in gone):
                return shown
            if "draw failed" in shown:
                break
            time.sleep(0.1)
        self.fail(f"never saw {wanted} without {gone}:\n{shown}\n{(self.rex_root / 'rex.log').read_text()[-1500:]}")

    def closed(self):
        return self.block not in json.dumps(json.loads(self.rex("api", "call", "-s", "t", "session.list_blocks")))

    def programs(self):
        """The task-rs processes of this test's blocks. Its command line has the test's own path."""
        said = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=20).stdout
        return [int(line.split()[0]) for line in said.splitlines()
                if f"{self.task_rs} tui --frames" in line and "/bin/sh" not in line]

    def own_task_rs(self, binary):
        """task-rs under a path of this test, so that `programs` finds no other test's."""
        self.task_rs = self.rex_root / "task-rs-of-the-block"
        self.task_rs.symlink_to(binary)
        return self.task_rs


@unittest.skipUnless(REX, NO_REX)
class BlockTest(OnRex, test_task_rs.DecisionViewCase):
    """The block on a made-up board, next to `task-rs tui` in a terminal."""

    ran, wait_ran = test_task_rs.ActionsTest.ran, test_task_rs.ActionsTest.wait_ran

    def setUp(self):
        # /tmp: Rex keeps the plugin's socket under HOME, and a socket's path has at most 103 bytes on macOS
        with unittest.mock.patch.object(tempfile, "tempdir", "/tmp"):
            super().setUp()
        self.t = self.tmp / "taskdir"
        self.t.mkdir()
        fake = self.tmp / "task"
        fake.write_text(test_task_rs.FAKE_TASK.replace("$T", str(self.t)))
        fake.chmod(0o755)
        env = {k: v for k, v in self.env().items() if k != "TASK_RS_TASK"}  # the block says which `task`
        self.configure(self.tmp, env)
        self.declare(TASK_BLOCK_TASK_RS=self.own_task_rs(self.binary), TASK_BLOCK_TASK=fake)

    def decide(self):
        self.start_rex(columns=100, rows=36)
        self.see(" Board ", "#5")
        self.key("enter")
        self.see("3 files, +120 −40")

    # ---------- the same screen ----------

    def assert_same(self, *texts):
        """Both show these texts, then the same characters with the same looks. The block's cursor is a reversed cell."""
        def clock(rows):  # when the comments were read is each one's own
            texts = [re.sub(r"\b\d\d:\d\d\b", "00:00", "".join(c for c, _ in row)) for row in rows]
            return [list(zip(text, (look for _, look in row))) for text, row in zip(texts, rows)]
        for text in texts:
            self.wait_screen(text)
        self.see(*texts)
        end = time.time() + 10
        while True:
            self.settle(0.3)
            page = Styled(self.rex("block", "capture", "-b", self.block, "--format", "html"))
            self.assertEqual(page.unknown, set())
            terminal = self.screen.cells()
            if test_task_rs.SHOW_CURSOR in self.out and self.out.rindex(test_task_rs.SHOW_CURSOR) > self.out.rindex("\x1b[?25l"):
                before = sum(1 for c in self.screen.grid[self.screen.row][:self.screen.col] if c != "")
                c, look = terminal[self.screen.row][before]
                terminal[self.screen.row][before] = (c, {**look, "reverse": True})
            page.rows += [[] for _ in range(self.screen.rows - len(page.rows))]  # Rex leaves out empty ones at the end
            wide = [sum(unicodedata.east_asian_width(c) in "WF" for c, _ in row) for row in page.rows]
            block = clock([row + [(" ", {})] * (self.screen.cols - len(row) - w) for row, w in zip(page.rows, wide)])
            terminal = clock(terminal)
            if block == terminal or time.time() > end:
                break
        self.assertEqual(len(block), len(terminal))
        for y, (a, b) in enumerate(zip(block, terminal)):
            self.assertEqual("".join(c for c, _ in a), "".join(c for c, _ in b), f"row {y}")
            self.assertEqual(a, b, f"row {y}: {''.join(c for c, _ in a)!r}")

    def test_the_screen_is_task_rss_at_the_same_size(self):
        board = json.loads((self.state / "board-cache.json").read_text())
        board["fetched_at"] -= 2.5 * 3600  # "2h ago" for both, however long this takes
        (self.state / "board-cache.json").write_text(json.dumps(board))
        self.answer(self.HUMAN, self.report(body=self.BODY.replace(
            "- SUMMARY-TEXT", "- SUMMARY-TEXT 日本語 **太字** `code` ~~消す~~ *斜体* [link](https://example.com)")))
        self.start(rows=36, cols=100)
        self.screen = test_task_rs.StyledScreen(36, 100)
        self.screen.feed(self.out)
        self.start_rex(columns=100, rows=36)
        self.assert_same(" Board ", "#8", "needs you")
        self.press("\r")
        self.key("enter")
        self.assert_same("3 files, +120 −40", "SUMMARY-TEXT", "a runs task merge 5")
        self.press("e")
        self.key("e")
        self.press("日本語の行\r二行目\x1b[D")
        self.type("日本語の行")
        self.key("enter")
        self.type("二行目")
        self.key("left")
        self.assert_same("│ 二行目", "Ctrl-S sends the card back")
        self.press(test_task_rs.CTRL_S)
        self.key("ctrl+s")
        self.assert_same("y yes · n or Esc no", "task send-back 5")
        self.assertEqual(self.ran(), [])

    def test_every_small_size_draws(self):
        self.decide()
        for columns, rows in ((1, 1), (5, 5), (8, 3), (20, 6), (34, 8), (140, 40)):
            self.call("resize", columns=columns, rows=rows)
            for keys in (("e",), ("ctrl+n",), ("escape",), ("escape", "enter")):
                self.key(*keys)
                self.assertNotIn("failed", self.shown(), f"{columns}x{rows} after {keys}")
        self.see(" Decide ")
        self.assertNotIn("level=ERROR", (self.tmp / "rex.log").read_text())

    # ---------- keys, pastes, clicks ----------

    def test_twenty_keys_in_a_row_arrive_in_order_and_the_last_screen_is_shown(self):
        self.write_board(*[test_task_rs.item(n, f"Card {n}", "Backlog") for n in range(1, 31)])
        self.start_rex(columns=80, rows=40)
        self.see("▶ #")
        cards = [card["id"] for card in self.call("cards")["cards"]]
        self.key(*["j"] * 20)
        self.see(f"▶ #{cards[20]} ")
        self.key("k", "enter", "e")
        self.see(f" Decide  #{cards[19]} Card {cards[19]} ", "write here")
        self.type("abcdefghijklmnopqrst")
        self.see("│ abcdefghijklmnopqrst ")
        self.key(*["left"] * 20)
        self.type("あ")
        self.see("│ あabcdefghijklmnopqrst ")
        self.assertEqual(self.ran(), [])

    def test_a_paste_with_a_newline_and_a_y_starts_nothing(self):
        self.decide()
        self.event("paste", text="a\ny\ny\n")  # outside the box: nothing
        self.see("paste ignored")
        self.key("e")
        self.event("paste", text="貼った文\ny\nsamq")
        self.see("│ 貼った文", "│ y ", "│ samq")
        self.key("ctrl+s")
        self.see("y yes · n or Esc no")
        time.sleep(0.5)
        self.event("paste", text="y\ny\n")  # no answer either
        time.sleep(1)
        self.see("y yes · n or Esc no")
        self.assertEqual(self.ran(), [])

    def test_clicks_tick_and_fold_and_the_wheel_scrolls(self):
        self.decide()
        self.assertNotIn("DETAILS-TEXT", self.see("☐ first item", "▸ Details"))
        self.click_on("☐ first item")
        self.see("☑ first item", "☐ second item")
        self.click_on("▸ Details")
        self.see("▾ Details", "DETAILS-TEXT")
        self.click_on("▾ Details")
        self.see("▸ Details", gone=["DETAILS-TEXT"])
        self.call("resize", columns=100, rows=16)
        self.see("  In review ", " 1-")
        self.event("mouse", action="press", button="right", x=1, y=1)  # nothing
        self.type("\x1b[<65;6;6M")  # the wheel, down, as a terminal reports it
        self.see(" 4-", gone=["  In review "])
        self.type("\x1b[<64;6;6M")
        self.see("  In review ", " 1-")
        self.assertEqual(self.ran(), [])

    # ---------- the program behind it ----------

    def test_closing_the_block_and_q_leave_no_task_rs_and_the_other_block_goes_on(self):
        self.decide()
        first, one = self.block, self.programs()
        self.assertEqual(len(one), 1)
        self.block = self.new_block(70, 20)
        self.see(" Board ", "#5")  # a second one starts while the first one runs
        both = self.programs()
        self.assertEqual(len(both), 2)
        self.key("q")
        self.until(lambda: self.programs() == one, "q ended the second one's")
        self.until(self.closed, "and closed the block")
        self.block = first
        self.key("escape")
        self.see(" Board ")
        self.rex("block", "close", self.block)
        self.until(lambda: self.programs() == [], "closing the block ended task-rs")
        self.block = self.new_block(70, 20)  # and the next one starts
        self.see(" Board ", "#5")

    def test_a_reload_starts_task_rs_again_on_the_same_card(self):
        code = self.own_copy()
        self.decide()
        before = self.programs()
        with open(code, "a") as f:
            f.write("-- edited\n")
        self.rex("config", "reload")
        self.until(lambda: len(self.programs()) == 1 and self.programs() != before, "one new task-rs")
        self.see(" Decide  #5 Alpha", "3 files, +120 −40", gone=["was running"])

    def test_an_action_cut_short_by_a_reload_is_told(self):
        code = self.own_copy()
        self.decide()
        (self.t / "wait").touch()
        self.key("a")
        self.see("y yes · n or Esc no")
        self.yes()
        self.see("running: task merge 5")
        self.wait_ran(1)
        self.key("q")  # its result would never be seen
        self.see("wait: task merge 5 is still running")
        with open(code, "a") as f:
            f.write("-- edited\n")
        self.rex("config", "reload")
        self.see("task merge 5 was running when the plugin restarted", "check the card")
        self.key("a")  # closes the message, and is no key for the screen
        self.see(" Decide  #5 Alpha", gone=["was running", "y yes"])
        (self.t / "wait").unlink()
        self.until(lambda: len(self.programs()) == 1, "only the new task-rs")
        self.assertEqual(self.wait_ran(1, "ended"), ["merge 5"])  # nobody stopped `task` itself
        self.assertEqual(self.ran(), ["merge 5"])

    def test_it_goes_on_after_the_30_seconds_rex_gives_a_program(self):
        self.start_rex()
        self.see("▶ #5 ")
        before = self.programs()
        time.sleep(35)
        self.key("j")
        self.see("▶ #6 ")
        self.assertEqual(self.programs(), before)

    def test_without_a_task_rs_that_can_do_it_the_block_says_why_and_r_starts_it_again(self):
        self.task_rs.unlink()
        self.start_rex(columns=100)
        self.see("error: could not start", "help: ", "TASK_BLOCK_TASK_RS", "r start it again")
        self.task_rs.write_text("#!/bin/sh\necho 'error: unknown flag --frames for `tui`' >&2\nexit 2\n")  # as 0.4.2
        self.task_rs.chmod(0o755)
        self.key("j", "enter")  # no other key does something here
        self.key("r")
        self.see("this task-rs is too old", "help: install a newer one", gone=["could not start"])
        self.task_rs.write_text('#!/bin/sh\necho \'{"type":"hello","version":2,"task_rs":"9.9.9"}\'\nexec cat\n')
        self.key("r")
        self.see("task-rs 9.9.9", "version 2", "help: update the older")
        self.task_rs.unlink()
        self.task_rs.symlink_to(self.binary)
        config = self.home / ".config/task-hub/config.ini"
        config.rename(config.with_suffix(".away"))
        self.key("r")
        self.see("error: the board is not configured", "help: ")
        config.with_suffix(".away").rename(config)
        self.key("r")
        self.see(" Board ", "#5")
        os.kill(self.programs()[0], 9)
        self.see("ended unexpectedly", "SIGKILL", "help: press r")
        time.sleep(2)
        self.assertEqual(self.programs(), [])  # nothing starts by itself
        self.key("r")
        self.see(" Board ", "#5")
        os.kill(self.programs()[0], 9)
        self.see("ended unexpectedly")
        self.key("q")
        self.until(self.closed, "q closed the block")

    # ---------- methods ----------

    def test_the_methods_read_and_never_change_a_card(self):
        lua = (ROOT / "rex/init.lua").read_text()
        methods = lua[lua.index("Board.methods = {"):lua.index("-- ---------- drawing")]
        self.assertEqual(set(re.findall(r"^  (\w+) = \{", methods, re.M)),
                         {"cards", "selected", "select", "open", "detail", "scroll", "back", "refresh", "help", "quit"})
        self.start_rex(columns=100, rows=36)
        self.see("▶ #5 ")
        said = self.call("cards")
        self.assertEqual([(c["id"], c["title"], c["status"]) for c in said["cards"]][:2],
                         [("5", "Alpha", "In review"), ("6", "Beta", "Blocked")])
        self.assertEqual(said["counts"], "In review=1, Blocked=1, Ready=1, Backlog=1")
        self.assertEqual(self.call("select", id="8")["card"]["title"], "Delta")
        self.see("▶ #8 ")
        self.assertEqual((self.call("selected")["card"]["id"], self.call("selected")["open"]), ("8", False))
        self.assertIn("no card is open", self.call("detail", code=1))
        self.call("open", id="#5")
        self.see(" Decide  #5 Alpha", "3 files")
        self.until(lambda: not self.call("detail")["loading"], "the comments were read")
        detail = self.call("detail")
        self.assertIn("GOAL-LINE", detail["goal"])
        self.assertIn("SUMMARY-TEXT", detail["report"])
        self.assertIn("no card 999", self.call("open", code=1, id="999"))
        self.assertIn("rust/README.md", self.call("help")["help"])
        self.call("scroll", lines=3)
        self.key("e")
        self.type("書きかけ")
        self.see("│ 書きかけ")
        for method in ("refresh", "back", "quit", "open"):  # would be keys in the person's comment
            self.assertIn("in the comment box", self.call(method, code=1))
        self.key("escape")
        self.see("not sent yet")
        self.call("back")
        self.see(" Board ", "▶ #5 ")
        self.call("scroll", lines=1)
        self.see("▶ #6 ")
        self.key("up", "enter", "e", "ctrl+n")  # the text is still there: the question
        self.see("書きかけ", "y yes · n or Esc no")
        self.assertIn("asked to confirm", self.call("select", code=1, id="6"))
        time.sleep(0.5)
        self.key("n")
        self.assertEqual(self.ran(), [])


@unittest.skipUnless(REX, NO_REX)
@unittest.skipUnless(shutil.which("cargo"), "needs cargo to build task-rs")
class BlockEndToEndTest(OnRex, unittest.TestCase):
    """The real bin/task behind the block, with the fake GitHub and agent of tests/test_task.py."""

    def test_a_japanese_comment_is_sent_back_after_a_no_and_a_yes(self):
        self.hub = test_task.TaskTest("task")  # its HOME, fake GitHub and helpers, not its tests
        with unittest.mock.patch.object(tempfile, "tempdir", "/tmp"):
            self.hub.setUp()
        self.addCleanup(self.hub.tearDown)
        gh = self.hub.root / "gh-with-comments"
        gh.write_text(test_task_rs.COMMENTS_GH.format(python=sys.executable, gh=self.hub.root / "gh"))
        gh.chmod(0o755)
        self.configure(self.hub.root, {**self.hub.env, "TASK_GH": str(gh)})
        self.declare(TASK_BLOCK_TASK_RS=self.own_task_rs(test_task_rs.build()), TASK_BLOCK_TASK=test_task.BIN)
        tid = self.hub.new("ok", "日本語の題名")
        self.hub.task("start", tid)
        self.assertEqual(self.hub.wait(tid), "In review")
        self.hub.wait_ended(tid)
        self.hub.task("list")  # the local board, as task-rs reads it
        before = self.hub.comments(tid)
        self.start_rex(columns=90, rows=30)
        self.see("日本語の題名")
        self.key("enter")
        self.see(f"a runs task merge {tid}")
        self.key("e")
        self.type("挨拶を大文字に。")
        self.key("enter", "enter")
        self.type("- 二行目は \"引用\" と `code`")
        self.see("│ - 二行目は")
        self.key("ctrl+s")
        self.see("y yes · n or Esc no", f"task send-back {tid}", "挨拶を大文字に。")
        time.sleep(0.5)
        self.key("n")
        self.see(f"not done: task send-back {tid}", "│ 挨拶を大文字に。", "│ - 二行目は")  # in the box, with the text
        self.assertEqual(self.hub.comments(tid), before)
        self.key("ctrl+s")
        self.see("y yes · n or Esc no")
        self.yes()
        self.see(f"task send-back {tid}: done", timeout=60)
        self.assertEqual(self.hub.comments(tid)[len(before)].strip(), "挨拶を大文字に。\n\n- 二行目は \"引用\" と `code`")
        self.hub.wait_for(lambda: len(self.hub.agent_calls()) == 2)
        self.assertIn("> 挨拶を大文字に。\n>", self.hub.agent_calls()[1]["prompt"])
        self.assertEqual(self.hub.wait(tid), "In review")
        self.hub.wait_ended(tid)


@unittest.skipUnless(REX, NO_REX)
class RexDisplayTest(unittest.TestCase):
    """bin/task_hub.py's RexDisplay on the real Rex; what goes wrong in Rex is in tests/test_task.py, on a fake one."""

    SESSION = "taskhub-card-test"

    def setUp(self):
        self.hub = test_task.TaskTest("task")
        with unittest.mock.patch.object(tempfile, "tempdir", "/tmp"):  # a socket's path has at most 103 bytes
            self.hub.setUp()
        self.addCleanup(self.hub.tearDown)
        self.root, self.server = self.hub.root, f"unix://{self.hub.root}/r.sock"
        self.hub.env.pop("TASK_REX")
        (self.root / "init.lua").write_text("")
        log = open(self.root / "rex.log", "w")
        self.addCleanup(log.close)
        # REX_SERVER: a server that a `rex` command or the app started has it, and its panes get it
        self.process = subprocess.Popen(
            [REX, "--autostart=false", "server", "run", "--listen", self.server, "--state-dir",
             str(self.root / "rexstate"), "--config", str(self.root / "init.lua"), "--restore=false"],
            env={**self.hub.env, "REX_SERVER": self.server}, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.addCleanup(self.stop)
        self.hub.wait_for(lambda: self.rex("ls", "--json", check=False).returncode == 0,
                          what=lambda: "the server; log:\n" + (self.root / "rex.log").read_text())
        self.rex("session", "new", self.SESSION, "-c", str(self.root), "--keep-open")

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)

    def rex(self, *args, check=True):
        r = subprocess.run([REX, "--autostart=false", "-S", self.server, *args], env=self.hub.env, capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=20)
        if check:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def session(self):
        return json.loads(self.rex("session", "inspect", self.SESSION, "--json").stdout)

    def tabs(self, tid):
        return [w["label"] for w in self.session()["windows"] if w["label"].startswith(f"#{tid} ")]

    def status(self, tab):
        """The state the tab's program reported last (OSC 7501), as Rex keeps it."""
        (record,) = json.loads(self.rex("block", "call", "-b", tab, "program_status").stdout)["records"]
        return record

    def new_in_a_pane(self, mode):
        """`task new` in a pane of the session, as an agent there runs it."""
        out = self.root / f"new-{mode}.txt"
        self.rex("window", "new", "-s", self.SESSION, "asks", "--focus=false", "--shell=none", "--", "sh", "-c",
                 f'"{test_task.BIN}" new --title "Add hello" --repo jyoka/app --goal "Say hello. MODE:{mode}" '
                 f'> "{out}.tmp" 2>&1; mv "{out}.tmp" "{out}"')
        self.hub.wait_for(out.exists, what=lambda: "task new in the pane")
        found = re.search(r"id: (\d+)", out.read_text())
        self.assertTrue(found, out.read_text())
        return found[1]

    def test_a_task_asked_for_in_a_pane_shows_its_log_in_that_session(self):
        focused = self.session()["active_window_id"]
        tid = self.new_in_a_pane("stuck")
        asked = json.loads((self.root / f".local/state/task-hub/asked/{tid}.json").read_text())
        self.assertEqual((asked["display"], asked["label"], asked["server"]), ("rex", self.SESSION, self.server))
        self.hub.task("start", tid)  # with nothing of Rex in the environment, as launchd's watch
        self.assertEqual(self.hub.wait(tid), "Blocked")
        self.hub.wait_ended(tid)
        self.assertEqual(self.tabs(tid), [f"#{tid} Add hello"])  # Blocked: it stays
        tab = self.hub.run_state(tid)["tab"]
        self.hub.wait_for(lambda: f"task {tid} is now Blocked" in self.rex("block", "capture", "-b", tab).stdout,
                          what=lambda: "the log in the tab:\n" + self.rex("block", "capture", "-b", tab).stdout)
        self.assertEqual(self.session()["active_window_id"], focused)
        status = self.status(tab)  # what the app shows on the tab, and in its notification
        self.assertEqual((status["state"], status["kind"], status["app"]), ("blocked", "question", "task-hub"))
        self.assertTrue(status["msg"].startswith(f"#{tid} "), status)
        self.hub.task("done", tid)
        self.assertEqual(self.tabs(tid), [])
        self.assertEqual(len(self.rex("ls", "--json").stdout.split("session_id")), 2)  # no session of its own
        self.assertNotIn("warning", "".join(self.hub.stderr))

    def test_a_task_asked_for_nowhere_shows_its_log_in_a_session_of_rex(self):
        self.hub.env.update(REX_BIN_DIR=str(Path(REX).parent), REX_SERVER=self.server)  # this server, not the machine's
        tid = self.hub.new("stuck")
        self.hub.task("start", tid)
        self.assertEqual(self.hub.wait(tid), "Blocked")
        self.hub.wait_ended(tid)
        self.assertEqual(self.tabs(tid), [f"#{tid} Add hello"])
        self.hub.task("done", tid)
        self.assertEqual(self.tabs(tid), [])
        self.assertNotIn("warning", "".join(self.hub.stderr))

    def test_the_tab_says_done_at_in_review_and_closes_with_the_card(self):
        tid = self.new_in_a_pane("ok")
        self.hub.task("start", tid)
        tab = self.hub.run_state(tid)["tab"]
        self.assertEqual(self.hub.wait(tid), "In review")
        self.hub.wait_ended(tid)
        view = lambda: json.loads(self.rex("block", "call", "-b", tab, "process").stdout)
        self.hub.wait_for(lambda: self.status(tab)["state"] == "done", what=lambda: f"done: {self.status(tab)}")
        pid = self.status(tab)["owner"]["pid"]
        self.hub.wait_for(lambda: test_task.process_gone(pid), what=lambda: f"the view to end: {view()}")
        self.assertEqual(self.tabs(tid), [f"#{tid} Add hello"])  # --keep-open
        self.assertEqual(self.status(tab)["state"], "done")
        self.hub.task("done", tid)
        self.assertEqual(self.tabs(tid), [])

    def test_a_status_in_the_log_is_not_the_tabs(self):
        tid = self.new_in_a_pane("slow")
        self.hub.task("start", tid)
        state = self.hub.run_state(tid)
        with open(state["log"], "a") as log:
            log.write("an agent's \x1b]7501;state=error:app=task-hub\x1b\\output\n")
        self.hub.wait_for(lambda: "an agent's output" in self.rex("block", "capture", "-b", state["tab"]).stdout)
        self.assertEqual(self.status(state["tab"])["state"], "working")

    def test_closing_the_tab_or_stopping_the_server_leaves_the_run_going(self):
        tid = self.new_in_a_pane("slow")
        self.hub.task("start", tid)
        self.hub.wait_for(lambda: "waiting" in self.hub.task("log", tid))
        state = self.hub.run_state(tid)
        self.rex("block", "close", state["tab"])
        self.hub.wait_for(lambda: self.tabs(tid) == [])
        time.sleep(1)  # a run in the tab would be gone by now (SIGHUP)
        self.assertFalse(test_task.process_gone(int(state["pid"])))
        self.rex("server", "stop")
        self.process.wait(timeout=10)
        time.sleep(1)
        for key in ("pid", "agent_pid"):
            self.assertFalse(test_task.process_gone(int(state[key])), key)
        self.assertEqual(self.hub.status(tid), "In progress")
        # the next start of the same run finds no Rex: in the background, never Blocked
        self.hub.kill_run_and_agent(tid)
        self.hub.stderr.clear()
        self.hub.task()
        self.assertEqual("".join(self.hub.stderr).count("no tab in Rex"), 1)
        self.assertIn("no Rex server is running", "".join(self.hub.stderr))
        self.assertEqual(self.hub.wait(tid), "In review")


if __name__ == "__main__":
    unittest.main()
