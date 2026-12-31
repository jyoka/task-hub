"""Every order in which two machines on one board, and the person who moves its cards, can reach GitHub.

    python3 tests/run.py test_orders

Two real copies of bin/task_hub.py, each with its own files, against a GitHub that is a few values in memory. A step is
one call to GitHub (or the start of an agent); in between, a machine is alone with its files. What a machine does next
depends only on what GitHub answered it so far, so its code runs once per such history, from the start, and every order
of the steps of both machines and of the person is then put together from that. docs/architecture/designs/multi-machine.md
says why one read after one write is enough; here the code has to show it, and the last tests take that read out of the
code to see that this test would notice.

Where the parent changes, time counts too: a clock goes on by one check's time at any moment, so a machine may sleep for
as long as the clock goes in the middle of anything. The clock is what GitHub gives with each answer; what a machine reads
off it later is what it read then."""
import contextlib
import json
import os
import re
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

HUB = Path(__file__).resolve().parent.parent / "bin/task_hub.py"
NAMES = ("mac", "linux")
READY, IN_PROGRESS, IN_REVIEW, BLOCKED, BACKLOG = "Ready", "In progress", "In review", "Blocked", "Backlog"
BOARD = {"owner": "jyoka", "number": "2", "issues": "jyoka/tasks", "id": "P", "url": "https://example.invalid/2",
         "status_field": "STATUS", "status_options": {s.lower(): s for s in (
             BACKLOG, READY, IN_PROGRESS, IN_REVIEW, "wait for merge", BLOCKED, "Done")},
         "text_fields": {}, "names": {"Status": "Status", "Target repo": "Target repo", "Agent": "Agent",
                                      "Base branch": "Base branch"},
         "readiness": None, "review": None,
         "runs_on": {"id": "RUNS_ON", "type": "SINGLE_SELECT", "name": "Runs on", "options": {n: n for n in NAMES}}}
STARTED = time.time()  # what every clock here says at first
RUNS = "4242"  # the pid of a run that is alive
NO_ANSWER = "GitHub does not answer"
LONG_AGO = "2029-01-01T00:00:00Z"
CONFIG = """[board]
project = jyoka/2
issues = jyoka/tasks
[runner]
agent = fake
reviewer = off
[agents]
fake = true
[machine]
name = {name}
"""


# what does not tell two situations apart: how often a machine answered, and when
COUNTS = re.compile(r'\\*"(beat|beat_at|counted_at)\\*": [\d.]+,?')


class Pause(BaseException):
    """The machine is at a call to GitHub that has no answer yet."""


class Machine:
    """One machine's task-hub and what it does at each check (check, called with the module, the number of the check and
    step). Where it is: (its files when the check began, the number of the check, GitHub's answers since), the last None
    between two checks. after(where) runs the check from its beginning with those answers, up to the next step."""

    def __init__(self, folder, name, check, files, source, settings=None, timed=False):
        self.settings, self.timed, self.clock, self.leads = settings, timed, 0, {}
        self.name, self.check, self.home, self.known, self.disks = name, check, folder / name, {}, {}
        with unittest.mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}):
            self.hub = types.ModuleType(f"task_hub_{name}")
            self.hub.__file__ = str(HUB)
            exec(compile(source, str(HUB), "exec"), self.hub.__dict__)
        self.write(self.hub.CONFIG, CONFIG.format(name=name))
        self.worktree = self.home / "worktree"
        self.write(self.worktree / ".git", "")
        for path, value in files(self).items():
            self.write(path, value)
        self.stub()
        self.first = self.keep_disk(), 0, None

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value))

    def keep_disk(self):
        """The files as they are now, under a name that is the same for the same situation."""
        disk = {f: f.read_text() for f in self.home.rglob("*") if f.is_file() and f.suffix != ".lock"}
        key = tuple(sorted((str(f.relative_to(self.home)), text if self.timed else COUNTS.sub("", text)) for f, text in disk.items()
                           if f.name not in ("board-cache.json", "board-stale")))
        self.disks.setdefault(key, disk)
        return key

    def lay_out(self, key):
        disk = self.disks[key]
        for f in self.home.rglob("*"):
            if f.is_file() and f not in disk:
                f.unlink()
        for f, text in disk.items():
            self.write(f, text)

    def stub(self):
        hub, nothing = self.hub, lambda *a, **k: None
        hub._signed_in.append("jyoka")
        # what a machine does must not depend on how long this test takes
        hub.time = types.SimpleNamespace(**{**vars(time), "time": lambda: STARTED + hub.WATCH_SECONDS * self.clock})
        if self.timed:
            hub.NO_ANSWER_CHECKS = 3
        hub.__dict__.update(
            gh=self.gh, gh_json=self.gh_json, graphql=self.graphql, board=lambda *a: BOARD, forget_board=nothing,
            this_machine=hub.machine_config, now=lambda: f"2030-01-01T00:{self.clock:02}:00Z", seconds_since=lambda at: 9999 if at == LONG_AGO or self.late else 0,
            start_logged=self.begin, run=self.ps, move_to_top=nothing, to_team=nothing, notify=nothing,
            # what a start does on this machine before it asks GitHub about the card
            ensure_worktree=lambda t: self.worktree, copy_env_files=nothing, check_sandbox=nothing, write_rules=nothing,
            ready_agent=lambda name: (name, ""), check_ready=nothing, build_prompt=lambda *a: "do it",
            issue=lambda t: {"body": "", "reported": "", "research": False, "link": "", "link_project": ""},
            give_way=self.stopped, measured_room=lambda: {"mem_mb": 16000, "load": 0.1},
            display_for=lambda t: None, close_display=nothing, stop_left_agent=nothing,
            remember_where_asked=nothing, readiness_gate=nothing, repo_setting_lines=lambda repos: [], tell_waiting=lambda *a: [],
            archive_overflow=lambda: [], human_comments=lambda *a: ([], {}), pr_merged=lambda t: (False, None))

    def stopped(self, t):
        """Both machines answer here, so no run that goes on is ever stopped for the other one's sake."""
        if self.hub.load_run(t["id"]).get("pid"):  # else its start failed after all, and give_way does nothing
            raise AssertionError(f"{self.name} would stop its run")
        return []

    def begin(self, *_, **__):
        self.step("begin")
        self.hub.save_run({**self.hub.load_run("1"), "id": "1", "pid": RUNS})  # as _run does first; it never ends here

    def ps(self, *args, **_):
        assert args[0] == "ps", args
        return types.SimpleNamespace(returncode=0, stdout="task _run 1\n" if args[2] == RUNS else "")

    def step(self, *call):
        if self.answers:
            self.clock, got = json.loads(self.answers.pop(0))
            if got == NO_ANSWER:
                raise self.hub.NetTimeout("no answer from GitHub")
            return got
        self.asks = call
        raise Pause

    def gh(self, *args, **_):
        args = [str(a) for a in args]
        if args[:2] == ["project", "item-edit"]:
            field = {"STATUS": "status", "RUNS_ON": "runs_on"}[args[args.index("--field-id") + 1]]
            return self.step("set", field, "" if "--clear" in args else args[args.index("--single-select-option-id") + 1])
        if args[:2] == ["issue", "comment"]:
            return ""  # nobody reads it here
        raise AssertionError(f"unexpected: gh {args}")

    def gh_json(self, *args):
        if args[:2] == ("issue", "view"):
            return {"comments": []}  # no report in these orders: what is taken in is the Status alone (import_card)
        path = args[1].partition("repos/jyoka/tasks/")[2]
        body = next((a[5:] for a in args if str(a).startswith("body=")), None)
        if path.startswith("issues?labels="):
            return [{"number": 9, "user": {"login": "jyoka"}}]
        if path == "issues/9":
            return {"body": f"parents = {self.settings or self.step('settings')}"}  # a step only where they change
        if body and body.startswith(self.hub.HANDOVER_MARK):
            self.step("handover", re.search(r"\{.*\}", body)[0])
            return {"id": 7}
        if body is not None:
            self.step("answer", re.search(r"\{.*\}", body)[0])
            return {"id": NAMES.index(self.name)}
        if path.startswith("issues/9/comments?"):
            answers, left = self.step("answers")
            # its own beat is left out: where two pasts are one situation, it may be the other past's (COUNTS)
            return [{"id": NAMES.index(n), "user": {"login": "jyoka"}, "body": f"{self.hub.MACHINE_MARK}\n"
                     + (json.dumps({**json.loads(a), "beat": 0}) if n == self.name and not self.timed else a)}
                    for n, a in answers] + [{"id": 7, "user": {"login": "jyoka"}, "body": f"{self.hub.HANDOVER_MARK}\n"
                                             f"```json\n{x}\n```"} for x in left]
        raise AssertionError(f"unexpected: gh {args}")

    def graphql(self, query, **variables):
        if "items(" in query:
            status, runs_on = self.step("card")
            return {"node": {"items": {"pageInfo": {"hasNextPage": False}, "nodes": [{
                "id": "ITEM", "updatedAt": "", "status": {"name": status}, "runs_on": {"name": runs_on} if runs_on else None,
                "repo": {"text": "jyoka/app"}, "content": {"number": 1, "title": "one", "state": "OPEN", "body": "",
                                                           "repository": {"nameWithOwner": "jyoka/tasks"}}}]}}}
        assert variables == {"id": "ITEM"}, (query, variables)
        status, runs_on = self.step("card")
        return {"node": {"status": {"name": status}, "runs_on": {"name": runs_on} if runs_on else None}}

    def after(self, where):
        """(its next step, its own record there, where it is once the check is through)."""
        if where not in self.known:
            key, n, answers = where
            self.late = n > 3  # long after the others
            self.lay_out(key)
            self.hub.config.cache_clear()
            self.answers, self.asks, end = list(answers or ()), ("check",) if answers is None else None, None
            if answers is not None:
                try:
                    self.step("check")  # what the clock said when it began
                    self.check(self.hub, n, self.step)
                    end = self.keep_disk(), n + 1, None
                except Pause:
                    pass
            self.known[where] = self.asks, self.hub.MACHINE.read_text(), end
        return self.known[where]

    def leading(self, where, clock):
        """Whether it takes itself for the parent there, when it asks at that time: just before a merge, say."""
        me = self.after(where)[1]
        if (me, clock) not in self.leads:
            self.write(self.hub.MACHINE, me)
            self.clock = clock
            self.leads[me, clock] = self.hub.leading()
        return self.leads[me, clock]


def answer(name, parents, leading=False, runs=()):
    return json.dumps({"name": name, "id": f"id-{name}", "leading": leading, "parents": parents, "protocol": 3,
                       "beat": 1, "runs": list(runs)})


PARENTS = list(NAMES)  # mac is the parent
LEFT = json.dumps({"name": "mac", "id": "id-mac", "n": 1, "chosen": {}, "taken": [], "paused": {}, "watch": [], "triggers": [],
                   "decided": {}, "left": [], "digest": ""})


def answered(runs=None):
    """The files of two machines that both answered lately: mac leads. runs: {machine: its record of the card}."""
    def files(m):
        me, other = m.name, NAMES[1 - NAMES.index(m.name)]
        run = (runs or {}).get(me)
        kept = {m.hub.MACHINE: {"id": f"id-{me}", "name": me, "beat": 1, "beat_at": STARTED, "leading": me == "mac",
                                "parent": me == "mac", "handed": me == "mac", "comment": NAMES.index(me),
                                "published": {"parents": PARENTS, "runs": []}},
                m.hub.MACHINES: {"repo": "jyoka/tasks", "issue": 9, "parents": PARENTS, "told": [], "seen": {
                    f"id-{other}": {"answer": json.loads(answer(other, PARENTS, other == "mac")), "same": 0}}}}
        if run:
            kept[m.hub.RUNS / "1.json"] = {"id": "1", "item": "ITEM", "repo": "jyoka/app", "worktree": str(m.worktree),
                                           "branch": "task/1", "log": str(m.home / "1.log"), **run}
        return kept
    return files


def card(status, runs_on):
    return {"status": status, "runs_on": runs_on, "settings": ", ".join(PARENTS),
            "answers": {n: answer(n, PARENTS, n == "mac") for n in NAMES}, "left": LEFT}


def sync(hub, n, step):
    """One check. The later ones come long after the others: what changed is said at once, and a card without a run has
    been so for a while."""
    hub.BEAT_CHANGE_SECONDS, hub.SETTLE_SECONDS = (60, 120) if n < 2 else (0, 0 if n > 3 else 120)
    with contextlib.suppress(RuntimeError):  # as watch_loop does
        hub.sync()


class Orders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = HUB.read_text()

    def without(self, code, instead=""):
        """The same code with one piece taken out."""
        self.assertEqual(self.source.count(code), 1, code)
        return self.source.replace(code, instead)

    def every_order(self, github, does, person=(), files=None, source=None, checks=2, rounds=5, until=0, alive=(0, 1)):
        """Walk through every order of the steps of each machine's first checks and of the person's changes, which are
        made in this order. github: {status, runs_on, answers, settings, lost: how many calls may fail, each at any
        moment}. Yields (github, the machines that take
        themselves for the parent, False) once for each situation that can come up. Then, for each one it can end in,
        the machines go on checking in turn, and it yields (github, the parents, True) after that. github["agents"]:
        the machines that started one. until: how far the clock goes on, at any moment, in checks; each machine begins
        one check at most at each time, as its watch does. alive: those that are still there after that."""
        fixed = None if any("settings" in x for x in person) else github["settings"]
        machines = [Machine(Path(tempfile.mkdtemp(dir=self.tmp.name)).resolve(), n, does, files, source or self.source, fixed,
                            until > 0) for n in NAMES]
        forget = (lambda text: text) if until else (lambda text: COUNTS.sub("", text))

        def step(at, i, lost=""):
            now, where, call = json.loads(at[0]), list(at[1]), machines[i].after(at[1][i])[0]
            key, n, answers = where[i]
            said = self.do(now, NAMES[i], *call) if lost != "call" else ""
            got = (*(answers or ()), json.dumps([now["clock"], NO_ANSWER if lost else said]))
            if call == ("check",):
                now["began"][i] = now["clock"]
            if lost:
                now["lost"] -= 1
            where[i] = machines[i].after((key, n, got))[2] or (key, n, got)
            return json.dumps(now, sort_keys=True), tuple(where), at[2]

        def seen_as(at):
            now = json.loads(at[0])
            return now, [m.name for m, where in zip(machines, at[1]) if m.leading(where, now["clock"])]

        def may(at, i):
            now, (_, n, answers) = json.loads(at[0]), at[1][i]
            return n < checks and not (until and answers is None and now["began"][i] == now["clock"])

        def later(at):
            now = json.loads(at[0])
            return json.dumps({**now, "clock": now["clock"] + 1}, sort_keys=True), *at[1:]

        first = json.dumps({"agents": [], "clock": 0, "began": [-1, -1], **github}, sort_keys=True), tuple(m.first for m in machines), 0
        todo, met, ended = [first], {first}, []
        while todo:
            at = todo.pop()
            yield *seen_as(at), False
            nexts = [step(at, i) for i in (0, 1) if may(at, i)]
            if json.loads(at[0])["clock"] < until:
                nexts.append(later(at))
            for i in (0, 1):  # a call that never reached GitHub, or whose answer did not come back
                call = machines[i].after(at[1][i])[0]
                if json.loads(at[0]).get("lost") and at[1][i][1] < checks and call[0] not in ("check", "begin"):
                    nexts += [step(at, i, lost) for lost in (("call", "answer") if call[0] in ("set", "answer") else ("call",))]
            if at[2] < len(person):
                nexts.append((json.dumps({**json.loads(at[0]), **person[at[2]]}, sort_keys=True), at[1], at[2] + 1))
            if not nexts:
                ended.append(at)
            for x in nexts:
                if (now := (forget(x[0]), *x[1:])) not in met:
                    met.add(now)
                    todo.append(x)
        for at in ended:
            for i in alive * rounds:
                if until and i == alive[0]:
                    at = later(at)
                at = step(at, i)
                while at[1][i][2] is not None:
                    at = step(at, i)
                    yield *seen_as(at), False
            yield *seen_as(at), True
        self.situations = len(met)

    def do(self, github, name, what, *args):
        """One step on GitHub; returns what it says."""
        if what == "card":
            return [github["status"], github["runs_on"]]
        if what == "set":
            github[args[0]] = args[1]
        elif what == "answer":
            github["answers"][name] = args[0]
        elif what == "answers":
            return [sorted(github["answers"].items()), [github["left"]] if github.get("left") else []]
        elif what == "handover":
            github["left"] = args[0]
        elif what == "settings":
            return github["settings"]
        elif what == "begin":
            github["agents"] = sorted([*github["agents"], name])
        return ""

    def one_agent(self, github, person, does=sync, files=None, source=None):
        """No situation has an agent on both machines, or two parents. Returns how it can end: {(the Status, the
        machine on the card, the machines with an agent)}."""
        ends = set()
        for now, leaders, over in self.every_order(github, does, person, files or answered(), source):
            self.assertLess(len(now["agents"]), 2, now)
            self.assertLess(len(leaders), 2, now)
            if over:
                ends.add((now["status"], now["runs_on"], *now["agents"]))
        return ends

    MAC, LINUX, NONE = ({"runs_on": x} for x in ("mac", "linux", ""))
    TO_READY, TO_BACKLOG = {"status": READY}, {"status": BACKLOG}
    RUNS_ON_ONE = {(IN_PROGRESS, "mac", "mac"), (IN_PROGRESS, "linux", "linux")}

    def test_a_card_whose_machine_or_status_changes_during_its_start_runs_on_one_machine(self):
        """Whatever a person changes while a card starts, and whenever: one agent, on the machine the card names."""
        for start, person in (
                ("mac", []), ("", []),
                ("mac", [self.LINUX]), ("mac", [self.LINUX, self.TO_READY]), ("mac", [self.TO_READY, self.LINUX]),
                ("", [self.LINUX, self.TO_READY]), ("mac", [self.TO_BACKLOG, self.LINUX, self.TO_READY]),
                ("mac", [self.NONE, self.TO_READY])):
            with self.subTest(runs_on=start, person=person):
                ends = self.one_agent(card(READY, start), person)
                self.assertTrue(ends and ends <= self.RUNS_ON_ONE, ends)

    def test_a_card_given_away_and_back_during_its_start_runs_on_one_machine_or_is_blocked(self):
        """Both machines may give way to each other then. Nobody runs it, and its machine says so after a while."""
        for first, other in ((self.MAC, self.LINUX), (self.LINUX, self.MAC)):
            name = first["runs_on"]
            with self.subTest(name):
                ends = self.one_agent(card(READY, name), [other, first])
                self.assertEqual(ends - self.RUNS_ON_ONE, {(BLOCKED, name)})
                self.assertIn((IN_PROGRESS, name, name), ends)

    STOPPED = {"stage": "setup", "started": LONG_AGO, "resumed_at": LONG_AGO}

    def test_a_stopped_run_given_to_another_machine_goes_on_there_or_here_but_not_twice(self):
        ends = self.one_agent(card(IN_PROGRESS, "mac"), [self.LINUX, self.TO_READY], files=answered({"mac": self.STOPPED}))
        self.assertEqual(ends, self.RUNS_ON_ONE)

    def test_a_card_never_starts_while_another_machine_resolves_its_conflicts_or_replans_it(self):
        def does(hub, n, step):
            if hub.machine_config()["name"] == "mac" or n:
                return sync(hub, n, step)
            t = {"id": "1", **hub.load_run("1")}  # as _fix and run_task do it
            if hub.claim_beside(t):
                hub.set_stage(t, "")
            else:
                hub.start_logged()
        for stage, status in (("conflict-fix", IN_REVIEW), ("replanning", BLOCKED)):
            for person in ([self.TO_READY], [self.MAC, self.TO_READY], [self.TO_READY, self.MAC]):
                with self.subTest(stage, person=person):
                    ends = self.one_agent(card(status, "mac" if len(person) == 1 else "linux"), person, does, answered(
                        {"linux": {"stage": stage, "started": "2030-01-01T00:00:00Z"}}))
                    self.assertEqual({e[2:] for e in ends}, {("mac",), ("linux",)})

    def test_a_lost_call_to_github_never_makes_two_agents_and_leaves_no_card_behind(self):
        """One call, any one of them, does not reach GitHub or its answer does not come back."""
        for github, person, run in ((card(READY, "mac"), [], {}), (card(READY, "mac"), [self.LINUX], {}),
                                    (card(IN_PROGRESS, "mac"), [self.LINUX, self.TO_READY], {"mac": self.STOPPED})):
            with self.subTest(github["status"], person=person):
                ends = self.one_agent({**github, "lost": 1}, person, files=answered(run))
                # the last: mac could not take the card back once more; its run ends without moving the card then
                self.assertLessEqual(ends, self.RUNS_ON_ONE | {(BLOCKED, "linux"), (IN_PROGRESS, "linux", "mac")})
                self.assertIn((IN_PROGRESS, "mac", "mac"), ends)

    def both_run(self, person, source):
        return any(len(now["agents"]) > 1 for now, _, _ in self.every_order(
            card(READY, "mac"), sync, person, answered(), source))

    def test_this_notices_a_start_that_does_not_look_at_the_other_machines_runs(self):
        self.assertTrue(self.both_run([self.LINUX, self.TO_READY], self.without('    on = still_on(t["id"], machines)\n    why = not_here',
                                                   '    on = ""\n    why = not_here')))

    def test_this_notices_a_start_that_reads_before_it_writes(self):
        write = "        if write:\n            write_answer(me, known, still_claims(me))\n"
        read = "        note_answers(known, read_answers(known), me)\n        write_cache(MACHINES"
        self.assertTrue(self.both_run([self.LINUX, self.MAC], self.without(write + read, read.replace("write_cache", write.strip().replace(
            "\n            ", " ") + "\n        write_cache"))))

    def leaders(self, github, person=(), restarts=(0,), files=None, source=None):
        """Every number of parents at once that can come up while both watches start, and the numbers at the end."""
        def does(hub, n, step):
            hub.machine_check(watching=True, restarted=n in restarts)

        def new(m):
            return {m.hub.MACHINE: {"id": f"id-{m.name}", "beat": 0}}  # its first check makes one up
        at_once, ends = set(), set()
        for _, leaders, over in self.every_order(github, does, person, files or new, source, checks=3):
            (ends if over else at_once).add(len(leaders))
        return at_once, ends

    NEW = {"status": BACKLOG, "runs_on": "", "settings": "mac, linux", "answers": {}}
    SWAPPED = {"settings": "linux, mac"}

    def test_one_machine_at_most_is_the_parent_whatever_shared_settings_each_read(self):
        for swapped in (self.NEW, {**self.NEW, **self.SWAPPED}):
            self.assertEqual(self.leaders(swapped), ({0, 1}, {1}))
        # the settings change while the two start, so each may read other ones
        self.assertEqual(self.leaders(self.NEW, [self.SWAPPED]), ({0, 1}, {1}))
        # ... and change while mac leads, and either watch starts again: mac goes on, linux has not answered for long enough
        self.assertEqual(self.leaders(card(BACKLOG, ""), [self.SWAPPED], (0, 2), answered()), ({1}, {1}))
        self.assertEqual(self.leaders({**card(BACKLOG, ""), **self.SWAPPED}, (), (0,), answered()), ({1}, {1}))
        # ... and one call to GitHub is lost on top
        self.assertEqual(self.leaders({**self.NEW, "lost": 1}, [self.SWAPPED]), ({0, 1}, {1}))

    AGAIN = """            note_answers(known, read_answers(known), me)
            rivals = claimers(known)
"""

    def test_this_notices_a_parent_that_does_not_read_again_after_it_claimed(self):
        self.assertIn(2, self.leaders(self.NEW, [self.SWAPPED], source=self.without(self.AGAIN, "            pass\n"))[0])


    # --- the parent changes: it stops, comes back, or comes later in the settings than before ---

    def over_time(self, github, person=(), files=None, source=None, checks=4, until=5, alive=(0, 1)):
        """Every order in which the two watches check while the clock goes on to until, no_answer being 3 checks. Returns
        (how many parents there were at once, who was one of them, who is the parent at the end)."""
        def does(hub, n, step):
            with contextlib.suppress(RuntimeError):
                hub.machine_check(watching=True)
        at_once, who, ends = set(), set(), set()
        for _, leaders, over in self.every_order(github, does, person, files or answered(), source, checks, 8, until, alive):
            if over:
                ends.add(tuple(leaders))
            at_once.add(len(leaders))
            who |= set(leaders)
        return at_once, who, ends

    def ago(self, first="mac", second=0, **seen):
        """answered(), where first is the parent and wrote its answer one check ago, and second wrote its own that many
        checks ago. seen: what each noted of the other one since."""
        def files(m):
            kept, leads = answered()(m), m.name == first
            kept[m.hub.MACHINE].update(beat_at=STARTED - 60 * (1 if leads else second), leading=leads, parent=leads, handed=leads)
            for x in kept[m.hub.MACHINES]["seen"].values():
                x.update(seen)
                x["answer"]["leading"] = not leads
            return kept
        return files

    def changes(self, become, first="mac", second=0, seen=None, alive=(0, 1), until=2, **github):
        """Both are the parent at some moment, never at once, and become is it once the machines alive went on checking."""
        there = {**card(BACKLOG, ""), "answers": {n: answer(n, PARENTS, n == first) for n in NAMES}, **github}
        at_once, who, ends = self.over_time(there, there.pop("person", ()), self.ago(first, second, **seen or {}), checks=2,
                                            until=until, alive=alive)
        self.assertEqual((at_once, who, ends), ({0, 1}, set(NAMES), {(become,)}))

    def test_the_next_machine_takes_over_from_a_parent_that_sleeps_and_never_beside_it(self):
        """mac may stop anywhere, also while its answer is on its way, and wake up at any moment."""
        self.changes("mac", seen={"same": 1})  # it woke up in the end, and is the first one
        self.changes("linux", seen={"same": 1}, alive=(1,), until=1)  # it never did, and its comment says that it leads

    def test_a_lost_call_to_github_while_the_parent_changes_never_makes_two(self):
        self.changes("mac", seen={"same": 1}, until=1, lost=1)

    def test_a_parent_that_comes_back_waits_for_the_one_that_took_over(self):
        self.changes("mac", "linux", second=9, seen={"same": 1})

    def test_a_parent_steps_down_for_a_machine_that_comes_first_now_and_never_beside_it(self):
        self.changes("linux", seen={"steady": 2}, settings="linux, mac")
        self.changes("linux", seen={"steady": 2}, until=1, person=[self.SWAPPED])  # edited at any moment

    def two_parents(self, source, **seen):
        def does(hub, n, step):
            hub.machine_check(watching=True)
        return any(len(leaders) > 1 for _, leaders, _ in self.every_order(
            card(BACKLOG, ""), does, (), self.ago(**seen), source, 2, 0, 2))

    def test_this_notices_a_machine_that_takes_over_without_reading_again(self):
        self.assertTrue(self.two_parents(self.without(self.AGAIN, "            pass\n"), same=1))

    def test_this_notices_a_parent_that_does_not_stop_before_the_others_count_it_as_gone(self):
        stops = 'me.get("name") == m["name"] and answering(me)'
        self.assertTrue(self.two_parents(self.without(stops, stops.partition(" and answering")[0]), same=1))

    def test_this_notices_a_parent_that_leads_on_with_an_answer_that_came_too_late(self):
        self.assertTrue(self.two_parents(self.without("if late := not answering(before):", "if late := False:"), same=1))


if __name__ == "__main__":
    unittest.main()
