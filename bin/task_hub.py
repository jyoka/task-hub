"""task - run coding agents on the tasks of a GitHub Project board. bin/task starts this module (see its docstring).

The board is a GitHub Project. Each task is an Issue in a (private) issues repo; the Project's
Status column says where it is, and its Target repo / Agent / Base branch fields say where, by whom, and
from which branch it is worked on.
Move a card to Ready (or run `task start`) and task-hub runs it on this machine: a git worktree on
branch `task/<number>`, a herdr workspace (or a background process, its log in a Rex tab), and the agent
CLI of your choice (claude, codex, pi, kiro, ...). The agent only edits files and writes
`.task-report.md`; task-hub commits, pushes, opens the PR, comments the report on the Issue, and
moves the card. At most [runner] parallel tasks (5 by default) are In progress at once.

Board: Backlog -> Ready -> In progress -> In review -> Done   (or Blocked)
An optional "wait for merge" column between In review and Done holds reviewed cards
whose PR is approved but not merged yet; the merged PR moves them to Done as usual.
With [merge] queue = on, an approved PR (`task merge`, or that column) is kept up to date with its base, its
conflicts fixed by an agent, and merged once its checks pass: one PR at a time per repo.
"""
import collections
import configparser
import contextlib
import datetime
import errno
from functools import cache
import json
import os
import re
import shlex
import signal
import sys
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urlencode


class Lazy:
    """A standard module imported where it is first used, not at every start: `task list` and the other quick commands
    often need neither subprocess nor shutil (about 20 ms on an efficiency core, docs/benchmark.md). Modules used in
    a function or two are imported in it instead."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, attr):
        module = globals()[self.name] = __import__(self.name)
        return getattr(module, attr)


subprocess, shutil = Lazy("subprocess"), Lazy("shutil")

BIN = Path(__file__).resolve().parent / "task"  # the launcher: `task` runs it, and so do the runs task-hub starts


def launcher_version(launcher):
    """The VERSION line of a bin/task, or "unknown". The release's version is written there (docs/release.md), so the
    `task update` of a release from before task_hub.py reads the new one too. Read without a regex: it runs at every
    start."""
    try:
        text = launcher.read_text(errors="replace")
    except OSError:
        return "unknown"
    for line in text.splitlines():
        if line.startswith('VERSION = "'):
            version, closed, _ = line[len('VERSION = "'):].partition('"')
            if version and closed:
                return version
    return "unknown"


VERSION = launcher_version(BIN)
PARALLEL = 5  # [runner] parallel by default: tasks In progress at once
REVIEW_RETRIES = 2  # [runner] review_retries by default: how many times the reviewer may send the work back
#                    (3 reviews in all: the stop conditions are docs/task-format.md's, the one place they are defined)
REVIEW_STOP_BLOCKING = 3  # [runner] review_stop_blocking by default: after a retry, this many blocking findings or
#                           fewer go to a person instead of back to the agent (review_stop; 0: never)
MAX_CARDS = 100  # over this many cards on the Project, the Done ones moved longest ago are archived (their Issues stay)
# the column names of GitHub's Kanban template, plus Blocked and wait for merge; matched without regard to case
BACKLOG, READY, IN_PROGRESS, IN_REVIEW, WAIT_FOR_MERGE, BLOCKED, DONE = \
    ["Backlog", "Ready", "In progress", "In review", "wait for merge", "Blocked", "Done"]
TEXT_FIELDS = ["Target repo", "Agent", "Base branch"]  # "Repo" is a reserved field name on GitHub
REPORT_FILE = ".task-report.md"
REVIEW_FILE = ".task-review.md"
# never committed: our own files, and Python bytecode that test runs leave in repos without a .gitignore
# (it reached a PR in jyoka/tasks#43)
REPLAN_FILE = ".task-replan.md"
READINESS_FILE = ".task-readiness.md"  # what each Goldfish of `task check` writes, in a worktree of its own
NOTES_FILE = ".task-notes.md"  # the agent's working notes for a resume: never committed, never shown to a reviewer
NOTES_LIMIT = 6000  # characters of them that go into a prompt
NEVER_COMMIT = [REPORT_FILE, NOTES_FILE, REVIEW_FILE, REPLAN_FILE, READINESS_FILE, "__pycache__/", "*.pyc"]
REPORT_MARK = "<!-- task-hub report -->"
REPLAN_MARK = "<!-- task-hub replan -->"
READINESS_MARK = "<!-- task-hub readiness -->"  # `task check`'s verdict on the Goal; the last one counts
MERGE_MARK = "<!-- task-hub merge -->"  # the merge queue's notes on the Issue: never the task's report
AGENT_MARK = "<!-- task-hub agent -->"  # a comment on the Issue: the run went to a [runner] fallback agent
LINK_MARK = "<!-- task-hub link -->"  # a comment on the personal Issue: where `task share` put the task's copy
RUNS_ON_MARK = "<!-- task-hub runs-on -->"  # a comment on the Issue: the card's machine changed while it ran
SHARED_MARK = "<!-- task-hub shared -->"  # the first line of the copy's body
SHARE_NOTICE = "> task-hub overwrites this body from a personal task board. Please write in the comments instead."
# the team's column for a personal Status, when [share] names none and the team has no column of the same name
SHARE_STATUS = {BACKLOG: "Todo", READY: IN_PROGRESS, IN_PROGRESS: IN_PROGRESS, IN_REVIEW: IN_PROGRESS,
                WAIT_FOR_MERGE: IN_PROGRESS, BLOCKED: IN_PROGRESS, DONE: DONE}
# The people who use it know it as the pre-start check; "readiness" is its earlier name. The code, readiness.json, the
# comment's mark and the `readiness` event keep that one, for what reads them (task-rs, past comments, `task events`)
READINESS_FIELD = "Pre-start check"  # the Project's single-select field `task check` fills (made when missing)
READINESS_FIELD_OLD = "Readiness"  # a Project that has this one keeps it: task-hub renames no field and makes no second
READINESS_VERDICTS = ["GO", "NO-GO"]  # its options; a blocked check clears it
READINESS_MODES = ("off", "warn", "require")  # [runner] pre_start_check: what starting a Ready card asks of its Goal
READINESS_KEYS = ("pre_start_check", "readiness")  # its names in [runner]; the first one that is set counts
READINESS_LINES = ("pre-start check", "readiness")  # its names on a line of the Goal; the stricter line counts
READINESS_DEFAULT = "warn"  # [runner] pre_start_check left out (docs/task-format.md, the one place it is defined)
REVIEW_FIELD = "Review"  # the Project's single-select field a run's last automated review fills (made when missing)
REVIEW_VERDICTS = ["pass", "needs changes", "blocked"]  # its options; a run without a review clears it
MACHINE_FIELD = "Runs on"  # the Project's single-select field that says which machine runs a card ([machine] name)
MACHINE_NAME = r"(?!any$)[a-z0-9][a-z0-9-]*"  # [machine] name; `--machine any` leaves the choice to the parent
MACHINE_MARK = "<!-- task-hub machine -->"  # a machine's answer: its one comment on the machines' Issue (write_beat)
HANDOVER_MARK = "<!-- task-hub handover -->"  # what the parent leaves for the next one, a comment there too (write_handover)
MACHINE_LABEL = "task-hub-machines"  # the label of that Issue, whose body has the shared settings (shared_settings)
LISTED_WITHIN = 600  # seconds GitHub may take to list that Issue once made (machine_issue, settling)
# how machines read each other's cards and answers; raised only when that changes, not with a release. 2: an answer says
# how long its machine may be silent (no_answer); one that does not read that would take its cards over too early. 3: the
# parent changes by itself; an earlier version would become it without what the last one left (take_handover)
PROTOCOL = 3
# the second line of a comment that moves a card, with [machine] only: what the other machines take in of it (run_line)
RUN_LINE = "<!-- task-hub run: "
RUN_REASON = 1000  # characters of the reason in it
DEFAULT_REVIEWER = "agent"  # [runner] reviewer left out: the task's own agent, in a fresh context (off: none)
REVIEW_MODES = ("agent", "goldfish")  # [runner] review_mode: what the reviewer is given (build_review_prompt)
RE_REVIEWS = ("delta", "full")  # [runner] re_review: what a review after a retry reads (review_scope)
# a change since the review that sent the work back past either: the review after the retry reads the whole PR again.
# The re-reviews jyoka/tasks#404 measured changed 6 to 176 lines in 3 to 5 files (docs/lessons.md)
RE_REVIEW_LINES, RE_REVIEW_FILES = 300, 10
KEEP_AWAKE = ("off", "runs", "always")  # [runner] keep_awake: when this machine is kept from sleeping by itself (Awake)
LIGHT_REVIEWS = ("docs", "off")  # [runner] light_review: whether a change of documents alone gets the light review
# a document (is_doc): a file of these kinds, unless agents or programs read it as their instructions: by its name, or
# in a folder of those (any dot folder, such as .claude/, .github/ and .kiro/, too). jyoka/tasks#404 measured the
# light review on Markdown docs alone (docs/lessons.md)
DOC_SUFFIXES = (".md", ".markdown", ".rst", ".adoc")
NOT_DOC_NAMES = ("agents.md", "claude.md", "gemini.md", "skill.md")
NOT_DOC_DIRS = ("worker", "skills", "prompts", "agents", "commands", "steering")
REVIEW_LINE = "<!-- task-hub review: "  # the machine-readable line of the report's Automated review (review_line)
RESEARCH_LABEL = "research"  # on the Issue: the deliverable is the agent's report, so no file change is fine
MAX_REPLAN_ANSWERS = 2  # per task; after that a Blocked task always waits for the human
WATCH_SECONDS = 60
# [notify] events: which events show a notification; empty = none. "update": a new task-hub release (`task watch`);
# "conflict": an In review PR that conflicts with its base now ([merge] queue = on);
# "autopilot": a card [autopilot] moved to Ready or queued for merge in the human's place;
# "over budget": a run used more than its budget (over_budget)
NOTIFY_EVENTS = "In review, Blocked, replan, Done, slow, reminder, checks failed, update, conflict, autopilot, " \
                "over budget, agent fallback, runs on"
# told whatever [notify] events says: the merge queue undid a merge that turned the base red, or could not learn
# whether a merge did, since GitHub had no runner for the base's CI; the new parent cannot read what the last one left,
# so nothing is merged; [runner] keep_awake does not keep this machine awake (once per reason: awake_told)
ALWAYS_NOTIFY = {"reverted", "base-unchecked", "handover", "keep awake"}
# a line of the Goal that keeps [autopilot] off this one card, both its start and its merge (a note, a PRD, a step
# only a human can do). Also as a list item, in emphasis or code, with a period: a miss would start the card.
# Patterns like this one are kept as strings for re.search and the like, which compile one the first time it is used
# and keep it: compiling them all at every start took about 10 ms on an efficiency core (docs/benchmark.md)
AUTOPILOT_OFF = r"(?im)^[ \t]*(?:[-*+][ \t]+)?[*_`]*autopilot[*_`]*:[*_`]*[ \t]*[*_`]*off[*_`]*\.?[*_`]*[ \t]*$"
# a line of the Goal that sets one [runner] key for this one card, written as AUTOPILOT_OFF is: `Review: goldfish`,
# `Pre-start check: require` (docs/task-format.md), with a full-width colon too. {key} and {values} are filled in by
# goal_setting, which leaves out fenced code blocks (a pasted example is no setting)
GOAL_SETTING = r"(?im)^[ \t]*(?:[-*+][ \t]+)?[*_`]*{key}[*_`]*[:：][*_`]*[ \t\u3000]*[*_`]*({values})[*_`]*\.?[*_`]*[ \t]*$"
# a live run is "slow" once it runs SLOW_TIMES the median of its agent's finished runs, at least SLOW_FLOOR;
# with fewer than SLOW_MIN_RUNS finished runs, after SLOW_DEFAULT. Constants on purpose: nothing to configure
SLOW_TIMES, SLOW_FLOOR, SLOW_DEFAULT, SLOW_MIN_RUNS = 3, 15 * 60, 30 * 60, 3
SLOW_AGAIN = 3600  # `slow` again once the run is twice as long as at the last one, never sooner than this after it
# a card that waits for a person (StatusLifecycle.to_decide) gets a `reminder` after REMIND_FIRST in its column, then
# every REMIND_AGAIN. Constants too: 7 of 10 cards are decided within an hour, so few ever get one
REMIND_FIRST, REMIND_AGAIN = 2 * 3600, 24 * 3600
CHECKS_EVERY = 5 * 60  # how often the checks of a PR that waits for a person are read, while they are not green
CHECKS_PENDING = 30 * 60  # in review this long: a failed check is told though others have not ended (one may never)
# a run is "over budget" once what its launches used passes the Goal's Budget; without one, BUDGET_TIMES the median
# of its agent's finished runs, at least BUDGET_FLOOR; with fewer than BUDGET_MIN_RUNS of them, BUDGET_DEFAULT.
# Per measure: seconds, tokens (Claude Code, pi), cost in USD (pi) and credits (Kiro). Only an event, for now
BUDGET_TIMES = {"seconds": 10, "tokens": 5, "cost": 5, "credits": 5}
BUDGET_FLOOR = {"seconds": 3600, "tokens": 2_000_000, "cost": 1.0, "credits": 5.0}
BUDGET_DEFAULT = {"seconds": 3 * 3600, "tokens": 20_000_000, "cost": 10.0, "credits": 20.0}
BUDGET_MIN_RUNS = 10
AGENT_NEVER_RAN = ("start", "setup", "balance")  # a run's blocked_by when its agent never started: no usual time
# how long one [balance] check may take before the run is Blocked without starting the agent
BALANCE_SECONDS = int(os.environ.get("TASK_BALANCE_SECONDS") or 60)  # tests: a hanging check fails in a second
# how long a herdr pane gets to begin the run, twice (the second time after one more Enter)
# the longest one call of gh, or of git to GitHub, may take before it is stopped and reported as an error: a
# connection lost while the machine slept leaves them waiting for good (tests: a few seconds)
NET_SECONDS = float(os.environ.get("TASK_NET_SECONDS") or 120)
# the same for the PR's size in `task show --json --files`: only an extra to the card, which must not wait for it until
# the Kiro extension gives up on the whole command (60 seconds)
PR_SECONDS = float(os.environ.get("TASK_PR_SECONDS") or 10)
CONFIG_LOCK_SECONDS = float(os.environ.get("TASK_CONFIG_LOCK_SECONDS") or 10)  # how long git_config waits for the lock
# how long one command on another machine may take ([machines], call_there), connecting included: a connection that hangs
# once it is made must end too, whatever the command itself does about it
MACHINE_SECONDS = float(os.environ.get("TASK_MACHINE_SECONDS") or 30)
REX_SECONDS = float(os.environ.get("TASK_REX_SECONDS") or 10)  # one call of Rex's CLI, which gives up after 5 itself
REX_TOLD_SECONDS = float(os.environ.get("TASK_REX_TOLD_SECONDS") or 3)  # how long notify waits for Rex to have a state
HERDR_START_SECONDS = float(os.environ.get("TASK_HERDR_START_SECONDS") or 8)  # tests: a dead pane fails in seconds
CLAUDE_P = ("env CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1 BASH_DEFAULT_TIMEOUT_MS=1800000 BASH_MAX_TIMEOUT_MS=1800000"
            " claude -p --dangerously-skip-permissions --output-format stream-json --verbose")
# pi's bash tool through worker/group-shell (command_groups_env): -e loads it, with --no-extensions too
PI_GROUPS = Path(__file__).resolve().parent.parent / "pi" / "task-groups.ts"
# {session}: a new UUID for each launch (claude wants a UUID); a resume passes the one of the launch it goes on with
DEFAULT_AGENTS = {
    "claude": f"{CLAUDE_P} --session-id {{session}} {{prompt}}",
    "codex": "codex exec -s workspace-write --json {prompt}",
    "pi": f"pi -p --mode json -e {shlex.quote(str(PI_GROUPS))} --session-id {{session}} {{prompt}}",
    "kiro": "kiro-cli chat --no-interactive --trust-all-tools --output-format stream-json {prompt}",
}
# [resume] <name> by default, while [agents] <name> is the built-in one (resume_command): it goes on with the
# conversation saved under {session}. pi's --session-id makes the session when it is missing and goes on with it when
# it is there (checked on pi 1.4.0); claude's --session-id refuses a session that is there, and --resume one that is not
DEFAULT_RESUME = {
    "claude": f"{CLAUDE_P} --resume {{session}} {{prompt}}",
    "pi": DEFAULT_AGENTS["pi"],
}
LOG_LINE_MAX = 200  # a step of an agent's JSON output, as one log line (docs/operations.md)
# [sandbox] mode = user (docs/sandbox.md): the agent, and every git command and file task-hub touches in the shared
# clones and worktrees, run as this Linux user, which cannot read your HOME (decision 28)
SANDBOX_USER = "task-agent"
SANDBOX_GROUP = "task-agents"  # what workenv_setting's setup_agent_user.sh gives the shared folders' ACLs to
RULES_FILE = ".claude/settings.local.json"  # the Goal's Rules, as Claude Code permissions (docs/task-format.md)
RULE_LEVELS = {"can": "allow", "ask": "ask", "never": "deny"}
CI_MINUTES = 60  # [merge] ci_minutes by default: how long the merge queue waits for a PR's checks before it blocks the card
NO_RUNNER_RERUNS = 3  # how often a GitHub Actions run no runner took is run again before the human is told
LOCAL_CI_MINUTES = 60  # [merge] local_ci_minutes by default: how long this machine's own test of a PR may take
MERGE_RERUNS = 1  # [merge] rerun by default: how often the merge queue runs a commit's failed checks again (0 or 1)

WORKER_PROMPT = BIN.parent.parent / "worker" / "PROMPT.md"
WORKER_REVIEW = BIN.parent.parent / "worker" / "REVIEW.md"
WORKER_REPLAN = BIN.parent.parent / "worker" / "REPLAN.md"
WORKER_CONFLICT = BIN.parent.parent / "worker" / "CONFLICT.md"
WORKER_READINESS = BIN.parent.parent / "worker" / "READINESS.md"
WORKER_DRIFT = BIN.parent.parent / "worker" / "DRIFT.md"
GROUP_SHELL = BIN.parent.parent / "worker" / "group-shell"  # what the agents' tool commands run in (command_groups_env)
CONFIG = Path.home() / ".config" / "task-hub" / "config.ini"
DATA = Path.home() / ".local" / "share" / "task-hub"
# mode = user has run here: until repos/ and worktrees/ are gone, mode = off must not trust what the agent left there
SANDBOX_USED = DATA / "sandbox-used"
STATE = Path.home() / ".local" / "state" / "task-hub"
LOGS = STATE / "logs"
TELL_LOCK = STATE / "tell.lock"  # held while a reminder is written, so two task-hubs never tell one twice
REPORTS = DATA / "reports"  # reports kept whole here: GitHub did not take all of it, or it never got there (keep_report)
RUNS = STATE / "runs"  # what this machine knows about each run: never on GitHub
METRICS = STATE / "metrics.jsonl"  # one line per finished run on this machine, for `task stats`
REVIEW_TRIALS = STATE / "review-trials.jsonl"  # one line per `task review --no-write`, never in METRICS either
CHECKS = STATE / "checks.jsonl"  # one line per `task check`, for `task stats`: never in METRICS, whose readers count runs
READINESS = STATE / "readiness.json"  # the last readiness verdict read of each card, so a check of the board reads
#                                       an Issue's comments only when its Goal or card changed (readiness_gate)
# one line per status change task-hub makes, and per Done GitHub makes on a card this machine ran,
# for whatever watches (see docs/operations.md)
EVENTS = STATE / "events.jsonl"
ASKED = STATE / "asked"  # the herdr workspace or Rex session each task was asked for in, so its tab opens there
# where Rex.app puts its CLI on a Mac: launchd's watch has no REX_BIN_DIR, which only Rex's panes have
REX_BIN = (Path.home() / "Library/Application Support/com.superlogical.rex/RexServer/Versions/Current"
           / "Rex Server.app/Contents/MacOS")
LIB = BIN.parent.parent  # the clone `task` runs from (~/.local/lib/task-hub, docs/setup.md)
# the newest v* tag seen on origin, when origin was asked, and which one was notified; also when the default reviewer
# was noted (review_default_notice)
UPDATE = STATE / "update.json"
DIGEST_SENT = STATE / "digest.json"  # the local day `task watch` last sent the daily digest: once a day, restarts too
# origin is asked at most once a day (again after an hour when it could not be reached), for at most UPDATE_TIMEOUT
UPDATE_EVERY, UPDATE_RETRY, UPDATE_TIMEOUT = 24 * 3600, 3600, 5
EASY_SETUP_FIRST = (0, 12, 0)  # the first release the easy setup's installers put their clone on (docs/release.md)
WATCH_LABEL = "com.task-hub.watch"  # the launchd job of docs/setup.md
# when `task watch` last finished a check and last got on with one (watch_mark), so `task list` can say it stopped
WATCH_MARK = STATE / "watch.json"
WATCH_LATE = 300  # seconds without a finished check or a next step in one: it may have stopped
WATCH_MARK_EVERY = 30  # during a check the mark is written at most this often
WATCH_FORGET = 7 * 24 * 3600  # a watch whose process is gone is spoken of this long: then the person gave it up
# Kiro reads these only as copies, never links (docs/kiro-ide.md): `task update` copies them again
KIRO_COPIES = {"kiro-hook": ("kiro/hooks/task-hub-events.json", ".kiro/hooks/task-hub-events.json"),
               "kiro-workflow": ("kiro/workflows/task-hub-events.workflow.json",
                                 ".kiro/workflows/task-hub-events.workflow.json")}
# [triggers] (docs/triggers.md): what they made a card for, so each CI run, Issue, and period gets one card
TRIGGERS = STATE / "triggers.json"
# several machines on one board ([machine], docs/architecture/designs/multi-machine.md)
MACHINE = STATE / "machine.json"  # this machine's own answer as it last wrote it (own_machine)
MACHINES = STATE / "machines.json"  # what it last read of the shared settings and the others' answers (known_machines)
MACHINE_LOCK = STATE / "machine.lock"  # held while either is changed: the watch, a command and a run all write
BEAT_SECONDS = 300  # an answer is written at least this often,
BEAT_CHANGE_SECONDS = float(os.environ.get("TASK_BEAT_CHANGE_SECONDS") or 60)  # and this long after the last when it changed
# checks of `task watch` in a row (about a minute each) that a machine's answer may stay the same before it counts as gone,
# when [machine] no_answer does not say. Checks, not a time: after a night's sleep this machine must not think the others
# were silent for hours. The machine that waits goes by the other's number, which its answer has (gone_after)
NO_ANSWER_CHECKS = int(os.environ.get("TASK_NO_ANSWER_CHECKS") or 15)
NO_ANSWER_MIN = 10  # [machine] no_answer, in minutes, at least: an answer is written every BEAT_SECONDS
# and how far apart two of them are at least, so a watch that restarts again and again does not count faster
COUNT_SECONDS = float(os.environ.get("TASK_COUNT_SECONDS") or 0.9 * WATCH_SECONDS)
# a machine that could not write its answer for this part of its no_answer stops starting cards and being the parent by
# itself, before the others count it as gone (answering)
SILENT_PART = 2 / 3
# how much memory one card takes, in MB, while fewer than CARD_MIN_RUNS runs of its repo were measured here: a guess, not
# a measurement. Then: the most of the last CARD_RUNS runs (card_sizes)
CARD_MB, CARD_MIN_RUNS, CARD_RUNS = 2000, 3, 10
ROOM_AGAIN_SECONDS = WATCH_SECONDS / 2  # no sooner after a measurement that failed: the next check does (measured_room)
ROOM_SECONDS = 300  # a run younger than this has not taken its memory yet: card_mb is kept free for it (own_room)
MEM_SECONDS = float(os.environ.get("TASK_MEM_SECONDS") or 60)  # how often a run's memory is measured (watch_memory)
AWAY = STATE / "away"  # <id>.json: what this machine took in of each open card (import_results)
AWAY_LOCK = STATE / "away.lock"  # held while it takes something in, so two task-hubs here never tell it twice
ASSIGN_LOCK = STATE / "assign.lock"  # held while the parent gives cards to machines (assign)
TRIGGERS_LOCK = STATE / "triggers.lock"  # held while TRIGGERS and the cards it notes are made (check_triggers, adopt)
UNOWNED = STATE / "unowned.json"  # {task id: UNIX time}: In progress cards of this machine it has no live run of (settled)
# how long such a card is left before it goes Blocked, with [machine] only: the machine whose card was given to this one
# by a hand on GitHub while it ran takes it back at its own next check (keep_running_card)
SETTLE_SECONDS = float(os.environ.get("TASK_SETTLE_SECONDS") or 2 * WATCH_SECONDS)
TRIGGER_SECONDS = float(os.environ.get("TASK_TRIGGER_SECONDS") or 300)  # `task watch` checks them at most this often
INSTALL_MANIFEST = STATE / "install-manifest.json"  # kiro/install.sh's record of the copies it owns
EXTENSION_SEEN = STATE / "kiro-extension-seen"  # Kiro has had the board extension: once gone, the person removed it
RUN_KEYS = ["repo", "title", "agent", "base", "branch", "started", "pid", "workspace", "tab", "worktree", "log", "pr",
            "research", "stage", "link", "link_project", "agent_pid", "agent_started", "head", "snap", "review_attempt",
            "interrupted", "resumes", "resumed", "resume_stage", "resumed_at", "session", "session_role", "budget",
            "paid_api", "over_budget", "limit_until", "limit_agent", "limit_waits", "resume_why", "comments_since",
            "undelivered", "drafts", "withheld", "display", "stopping", "cleanup", "held"]
# held: with several machines, set while the run is said in this machine's answer but not started yet (claim_run): the
# name of the machine that still works on the card, or "yes" while nobody knows. No run is on its way (alive)
# display: the Display the run's tab and workspace are ids of. Empty in the background, and in a record from before it
# was written: its ids are herdr's (display_named).
# stage: where the run is (docs/design.md); never on GitHub or in EVENTS.
# link: the team's Issue (`task share`) as launch read it, so finish adds its Closes without asking GitHub again.
# agent_pid, agent_started: the agent running now (its own process group, agent_process), so what is left of it can be
# stopped. head: HEAD before the agent's launch. snap: `<tree> <HEAD>` while a reviewer or replanner runs, so a run
# that dies before restore leaves the next launch something to restore. review_attempt: which review is running
# (0 to [runner] review_retries), and during a retry that retry's number (review_loop).
# interrupted: why the run or its agent last stopped (SIGHUP, SIGTERM, SIGINT, "the agent was killed (SIGKILL)",
# "silent" when the Watchdog stopped the agent, "the run process is gone"). resumes: how often this run was resumed
# (MAX_RESUMES), resumed: the stages it was resumed at, space-separated. resume_stage: where relaunch tells the next
# `_run` to go on from (it reads and empties it), resumed_at: when relaunch started it again. session: the {session}
# of the task's agent's last launch, session_role: that launch's stage (agent, retry), so a resume there goes on with
# its conversation. launch empties them all (RUN_FRESH).
# budget: the Goal's Budget limits as launch read them ({"tokens": 3000000, ...}), paid_api: the paid APIs it names,
# space-separated (check_balance). over_budget: the measures this run has had an `over budget` event for.
# limit_until: when the run, stopped at its agent's usage limit, goes on from its stage (an ISO time with its offset;
# empty once it is on its way again), limit_agent: the agent whose limit it was, limit_waits: how often this run
# waited for a limit (MAX_LIMIT_WAITS). resume_why: why the run was started again without counting it in resumes
# (limit_relaunch, or relaunch when its agent never ran), for the next `_run` to tell its log and its agent (read and
# emptied with resume_stage; empty: a counted resume, interrupted says why). comments_since: where launch began
# reading the people's comments for this run's prompt, so a start whose `_run` never began (never_ran) passes them on
# undelivered: files in REPORTS (names, space-separated) with an earlier run's report that never reached the Issue, set
# aside when this run started; drafts: those with a report of this run, set aside before its agent goes on and writes
# it again. The run's comments name them (undelivered_line)
# withheld: whose comments launch did not give this run (human_comments), {login: [links]}; the reports name them
# stopping: "yes" once a Ctrl-C (or `task stop`) stopped the run's agent or [setup], while the run still pushes what it
# did, so a second `task stop` does not cut that short. Empty again when another agent of the run (a replanner) or a
# conflict fix starts
# cleanup: why cleanup kept the task's worktree and branch (unsaved_work), or REMOVING once it began to remove them
RUN_FRESH = ("agent_pid", "agent_started", "head", "snap", "review_attempt", "interrupted", "resumes", "resumed",
             "resume_stage", "resumed_at", "session", "session_role", "over_budget", "limit_until", "limit_agent",
             "limit_waits", "resume_why", "undelivered", "drafts", "withheld", "stopping", "cleanup")
MAX_RESUMES = 1  # a run that stops unexpectedly is resumed this often, then Blocked (decision 7); no setting
RESUME_STAGES = ("preparing", "setup", "agent", "review", "retry", "finishing")  # the stages a run can go on from
LIMITS = STATE / "limits"  # <agent>.json: until when that agent's usage limit holds back its runs (note_limit)
LIMIT_MARGIN = 120  # seconds after the time the agent said its limit resets: a run goes on, or a card starts, then
MAX_LIMIT_WAITS = 3  # a run that hits a usage limit again after this many waits is Blocked for the human; no setting
LIMIT_TAIL = 10  # the agent's last lines of text that may say it hit its limit (usage_limit)
LIMIT_DAYS = 8  # a reset further off than this is a misreading: Blocked as before
# Claude Code: "You've hit your session limit · resets 7:40am (Asia/Tokyo)", "... · resets Oct 31, 9am (Asia/Tokyo)"
LIMIT_TEXT = re.compile(r"(?i)\blimit\b.{0,60}?\breset(?:s|s at| at)?\s+(?:(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|"
                        r"oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?:at\s+)?)?(?P<hour>\d{1,2})"
                        r"(?::(?P<minute>\d{2}))?\s*(?P<ampm>[ap]\.?m\.?)?\s*\((?P<zone>[A-Za-z][\w+-]*(?:/[\w+-]+)*)\)")
LIMIT_EPOCH = re.compile(r"(?i)\busage limit reached\|(\d{10})\b")  # older Claude Code: the reset as UNIX time
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
GH = os.environ.get("TASK_GH", "gh")
# the last open cards read from GitHub (raw items), so `task list` in every pane shares one read (docs/operations.md)
# and `task show` of an open card needs none.
# A board change task-hub makes stamps BOARD_STALE; a cache read before that stamp is never used
BOARD_CACHE = STATE / "board-cache.json"
BOARD_STALE = STATE / "board-cache.stale"
BOARD_FETCHING = STATE / "board-cache.fetching"  # held by the one `task list` reading GitHub for the others
# `task watch` writes the cache every WATCH_SECONDS plus a sync; at 60 a pane would miss just before it about once a minute
LIST_MAX_AGE = 90
BOARD_META = STATE / "board-meta.json"  # the Project's id and field ids from board(), kept for META_MAX_AGE
META_MAX_AGE = 3600
# task feedback: a new Issue on task-hub's own repository, from a form in .github/ISSUE_TEMPLATE (not the board)
FEEDBACK_FORMS = {"bug": "bug_report.yml", "feature": "feature_request.yml"}
WINDOWS = os.name == "nt"  # docs/windows.md: no ps, env, sh or osascript, and batch files cut arguments at line breaks
# a process that outlives the command starting it: its own session; on Windows its own process group and a console
# without a window, which the programs it starts (git, the agent) share instead of each opening one
DETACHED = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if WINDOWS \
    else {"start_new_session": True}
# the agent and what it starts, as one group the run can stop: its own session (a closed pane's SIGHUP and Ctrl-C reach
# only the run, which stops the group), on Windows its own process group in the run's console (taskkill /T stops it)
AGENT_GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
AGENT_STOP_SECONDS = 10  # how long a stopped agent has to exit before it is killed
# the watchdog (Watchdog, decision 19): an agent with no output for SILENT_SECONDS (claude's Bash may wait 30 minutes)
# whose descendants used no CPU since the last check gets those descendants stopped; still silent SILENT_GRACE
# later, the agent too. ps runs every SILENT_CHECK while it is that silent. Tests make them seconds
SILENT_SECONDS = float(os.environ.get("TASK_SILENT_SECONDS") or 45 * 60)
SILENT_GRACE = float(os.environ.get("TASK_SILENT_GRACE_SECONDS") or 10 * 60)
SILENT_CHECK = min(60.0, SILENT_SECONDS / 4)


# ---------- output (TOON) ----------

def q(v):
    if isinstance(v, int) and not isinstance(v, bool):  # a count is a number; a string that looks like one is quoted
        return str(v)
    s = "" if v is None else str(v)
    if s == "" or s != s.strip() or re.search(r'[,:"\\\[\]{}\n#]', s) or s in ("true", "false", "null") \
            or re.fullmatch(r"-?\d+(\.\d+)?", s):
        return json.dumps(s, ensure_ascii=False)
    return s


_unread = threading.Event()  # set once nobody reads stdout any more (`task list | head -1`)


def printed(text):
    """Print text; False when nobody reads it, now or at an earlier call."""
    if _unread.is_set():
        return False
    try:
        print(text, flush=True)
        return True
    except OSError as e:  # a write to a pipe without a reader: EINVAL on Windows, which has no SIGPIPE either
        if not (isinstance(e, BrokenPipeError) or WINDOWS and e.errno == errno.EINVAL):
            raise
    _unread.set()
    null = os.open(os.devnull, os.O_WRONLY)  # for what is still buffered: Python writes it once more as it exits
    os.dup2(null, sys.stdout.fileno())
    os.close(null)
    return False


def out(*lines):
    """Print the lines. The command ends here, quietly, when nobody reads them: that is no failure."""
    if not printed("\n".join(lines)):
        sys.exit(0)


def table(name, rows, cols):
    lines = [f"{name}[{len(rows)}]{{{','.join(cols)}}}:"]
    lines += ["  " + ",".join(q(r.get(c)) for c in cols) for r in rows]
    return lines


def fail(msg, help_=None, code=1):
    printed("\n".join([f"error: {msg}", *([f"help: {help_}"] if help_ else [])]))
    sys.exit(code)


def home(p):
    return str(p).replace(str(Path.home()), "~")


class NetTimeout(RuntimeError):
    """A gh or git call to GitHub that got no answer in time (NET_SECONDS). Its write may have reached GitHub all the same:
    a caller that would block a card for an error must leave the card as it is, and the next check reads the state."""


def call_name(cmd):
    """Which call this was, for an error: the program and its subcommand, never an argument that could hold a token
    or a body (`gh api` keeps its endpoint without the query string)."""
    argv = [str(c) for c in cmd]
    if argv[0] == "git" and argv[1:2] == ["-C"]:
        argv = [argv[0], *argv[3:]]
    elif argv[:2] == ["sudo", "-n"] and "--" in argv:  # [sandbox]: the agent's user runs it
        return call_name(argv[argv.index("--") + 1:])
    name = [Path(argv[0]).name]
    for a in argv[1:3]:
        if a.startswith("-") or "=" in a.split("?")[0] or a.startswith("query"):
            break
        name.append(a.split("?")[0])
    return " ".join(name)


def kill_as_agent(pgid, user):
    """Kill what [sandbox]'s user has in the process group: this user may not signal it, and SIGKILL is nothing sudo
    can pass on. Tried again for a moment while the group is not empty: a sudo that only just started has not become
    that user yet. The user comes from the call itself, not the config, which may have changed or be broken by now.
    Never raises for a kill that does not work, and never waits without a limit."""
    argv = ["sudo", "-n", "-u", user, "-D", "/", "--", "kill", "-s", "KILL", "--", f"-{pgid}"]
    end = time.monotonic() + 5
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        while True:
            # not run() or subprocess.run: both wait for a sudo that hangs, which this user may not be able to kill
            kill = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, **AGENT_GROUP)
            if kill.wait(timeout=5) == 0 or not group_left(pgid) or time.monotonic() > end:
                return
            time.sleep(0.1)


def kill_call(proc):
    """Kill the process and what it started (gh's helpers, git's transports), then let go of its pipes: a child that
    got away keeps them open, and reading them to the end would wait for it."""
    with contextlib.suppress(OSError):
        if WINDOWS:
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.args[:3] == ["sudo", "-n", "-u"]:  # as_agent
        kill_as_agent(proc.pid, proc.args[3])
    for pipe in filter(None, (proc.stdout, proc.stderr)):  # None: the call writes to files (call_there)
        with contextlib.suppress(OSError, ValueError):
            pipe.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


def call_failed(r):
    """The error of a command that failed (a CompletedProcess), with what git or gh said."""
    return RuntimeError(f"{' '.join(map(str, r.args[:3]))} failed: {git_said(r)}")


def run(*cmd, cwd=None, check=False, timeout=None, env=None):
    """timeout: seconds; past it the call and its children are stopped and it raises RuntimeError. Ctrl-C stops them
    too, and goes on as Ctrl-C. The write it was making may have reached the other side all the same: callers read
    the state again, never repeat it at once."""
    watch_step_mark(timeout or 0)
    argv = [str(c) for c in cmd]
    if timeout is None:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, env=env)
    else:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **AGENT_GROUP)
        try:
            out_, err_ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_call(proc)
            raise NetTimeout(f"{call_name(cmd)} timed out after {timeout:g}s") from None
        except BaseException:  # Ctrl-C reaches only task-hub, not the call's own session: it must not outlive us
            kill_call(proc)
            raise
        r = subprocess.CompletedProcess(argv, proc.returncode, out_, err_)
    # not text=True: its universal newlines split a line git redraws with \r, which git_said keeps whole
    r.stdout, r.stderr = (b.decode(errors="replace").replace("\r\n", "\n") for b in (r.stdout, r.stderr))
    if check and r.returncode != 0:
        raise call_failed(r)
    return r


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_now():
    """The time in the machine's own zone, for a person reading a pane (`task list --watch`)."""
    return datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def section(body, name):
    """Text under '## name' up to the next '## ' heading, or ''."""
    m = re.search(rf"(?m)^## {re.escape(name)}[ \t]*\n(.*?)(?=^## |\Z)", body, re.S)
    return m.group(1).strip() if m else ""


REPORT_SECTIONS = ("Blocked", "Report", "Please review")  # what an agent's report has (worker/PROMPT.md)
OWN_SECTIONS = ("Automated review", "Suggested instructions")  # what task-hub adds to its report comment
# a line that opens a fenced code block: after at most 3 spaces, or right after the mark of a list item
LIST_MARK = r"[ \t]*(?:[-*+]|\d+[.)])[ \t]"
FENCE_OPEN = r"( {0,3}|[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)+)(`{3,}(?=[^`]*$)|~{3,})"


def fences(lines):
    """[(first, last)] for the fenced code blocks of lines, by index; last is None for one that never closes, whose
    lines are not taken for code: a forgotten ``` must not hide the sections after it. Unlike without_fences, which
    reads a Goal's settings (rust/src/gate.rs reads them the same way), it knows the fences of list items: one opened
    on the list mark, whose end would else open another one, and one the end of the item ends."""
    found, i, item = [], 0, False  # item: line i is in a list item
    indent = lambda line: len(line) - len(line.lstrip())
    while i < len(lines):
        m = re.match(FENCE_OPEN, lines[i])
        last = None
        if re.match(LIST_MARK, lines[i]):
            item = True
        elif re.match(r"\S", lines[i]):
            item = False
        if m:
            inside = len(m[1]) if m[1].strip() else int(item)  # the least indent the list item goes on with; 0: no item
            for j in range(i + 1, len(lines)):
                if inside and lines[j].strip() and indent(lines[j]) < inside:  # the item ends, and its fence with it
                    last = j - 1
                    break
                mark = lines[j].strip()
                if len(mark) >= len(m[2]) and not mark.strip(m[2][0]) and indent(lines[j]) < len(m[1]) + 4:
                    last = j
                    break
            found.append((i, last))
        i = i + 1 if last is None else last + 1
    return found


def report_headings(lines, names):
    """(index, name) for each `## ` line of lines outside code: name is "" for one that starts no section, as it is
    not in names or the section is there already."""
    code = {n for first, last in fences(lines) if last is not None for n in range(first, last + 1)}
    seen, found = set(), []
    for n, line in enumerate(lines):
        if n not in code and line.startswith("## "):
            name = line[3:].strip()
            starts = name in names and name not in seen
            seen.add(name)
            found.append((n, name if starts else ""))
    return found


def report_parts(text, names=REPORT_SECTIONS + OWN_SECTIONS):
    """{name: text} for the sections of a report, an agent's or task-hub's comment; "" is what comes before the first.
    A `## ` heading that is none of names, or a second one of the same name, is text of the section it is in."""
    lines = text.split("\n")
    starts = [(-1, "")] + [(n, name) for n, name in report_headings(lines, names) if name]
    ends = [n for n, _ in starts[1:]] + [len(lines)]
    return {name: "\n".join(lines[n + 1:end]).strip() for (n, name), end in zip(starts, ends)}


def without_strays(text):
    """An agent's report with the `## ` headings that start none of its sections one level lower, so every reader of
    the comment (task-hub, the Kiro extension, task-gpui) finds the same sections in it again. Two levels when a `### `
    of that name is there: a reader that knows the name would show only one of them. One with the name of a section
    task-hub writes says whose it is. A report that keeps to the headings comes back as it is."""
    lines = text.split("\n")
    names = {line[4:].strip() for line in lines if line.startswith("### ")}
    for n, starts in report_headings(lines, REPORT_SECTIONS):
        if not starts:
            name = lines[n][3:].strip()
            name += " (written by the agent)" * (name in OWN_SECTIONS)
            lines[n] = f"{'####' if name in names else '###'} {name}"
            names.add(name)
    return "\n".join(lines)


def closed_fence(text):
    """text, with the code block it leaves open closed: it would take in the sections after it."""
    lines = text.split("\n")
    # one in a list item ends by itself, at the next line that is not indented: here "x"
    opened = next((mark for n, last in fences(lines) if last is None for mark in [re.match(FENCE_OPEN, lines[n])[2]]
                   if (n, len(lines) + 1) in fences([*lines, "x", mark])), "")
    return f"{text}\n{opened}" if opened else text


class StatusLifecycle:
    """Status policy for the task board lifecycle."""
    all = [BACKLOG, READY, IN_PROGRESS, IN_REVIEW, WAIT_FOR_MERGE, BLOCKED, DONE]
    optional = {WAIT_FOR_MERGE}
    startable_by_human = {BACKLOG, BLOCKED}
    startable_explicitly = {BACKLOG, BLOCKED, READY}
    sendable_back = {IN_REVIEW, WAIT_FOR_MERGE, BLOCKED}  # cmd_send_back: a result a human read and wants changed
    watched_for_merge = {IN_REVIEW, WAIT_FOR_MERGE}
    needs_user = {BACKLOG, IN_REVIEW, BLOCKED}
    to_decide = {IN_REVIEW, BLOCKED}  # decide_lines: Backlog can wait, and wait for merge is decided already
    # (from, to) of every move task-hub itself makes; None = not on the board yet. A human's drag on GitHub and
    # GitHub's workflows are not in it: task-hub never makes them. docs/design.md draws it; keep the two in step.
    transitions = {
        (None, BACKLOG),  # cmd_new
        *{(s, READY) for s in startable_explicitly},  # cmd_start; Ready -> Ready changes only the Agent field
        *{(s, READY) for s in sendable_back},  # cmd_send_back: the PR stays open, the re-run updates it
        (READY, IN_PROGRESS),  # launch
        (IN_PROGRESS, READY),  # claim_run: the card went to another machine while it started ([machine])
        (BLOCKED, IN_PROGRESS),  # sync: the usage limit a run stopped at reset (limit_relaunch)
        (READY, BLOCKED), (IN_PROGRESS, BLOCKED),  # sync: launch failed; cmd_run: setup failed, finish raised; pid gone
        (IN_PROGRESS, IN_REVIEW),  # finish
        (IN_REVIEW, WAIT_FOR_MERGE), (BLOCKED, WAIT_FOR_MERGE), (BLOCKED, IN_REVIEW),  # cmd_merge: approved
        (WAIT_FOR_MERGE, IN_REVIEW),  # cmd_merge --cancel
        (IN_REVIEW, BLOCKED), (WAIT_FOR_MERGE, BLOCKED),  # the merge queue: a conflict or a check it cannot get past
        *{(s, DONE) for s in watched_for_merge},  # sync: the PR was merged
        *{(s, DONE) for s in all if s != DONE},  # cmd_done
    }

    @classmethod
    def expected(cls, before, after):
        return (before, after) in cls.transitions

    @classmethod
    def required(cls):
        return [s for s in cls.all if s not in cls.optional]

    @classmethod
    def canonical(cls, status):
        return next((s for s in cls.all if s.lower() == (status or "").lower()), status or BACKLOG)

    @classmethod
    def missing_required_options(cls, options):
        return [f'Status option "{s}"' for s in cls.required() if s.lower() not in options]

    @classmethod
    def needs_merge_watch(cls, t):
        # every card, not only Base branch ones: GitHub's "Closes ..." left a merged default-branch PR's Issue open
        # (jyoka/tasks#81), and nothing else would have moved that card to Done
        return t.get("status") in cls.watched_for_merge and re.fullmatch(r"[\w.-]+/[\w.-]+", t.get("repo") or "")

    @classmethod
    def needs_user_count(cls, counts):
        return sum(counts[s] for s in cls.needs_user)


STATUSES = StatusLifecycle.all



class ReviewResult:
    """Automated review verdict and feedback. Please fix holds the blocking findings, Known issues the minor ones: a
    review with only minor ones passes, and they go into the PR as known issues.
    mode: [runner] review_mode it was made in; attempt: which review of the run it is (1: the first), for review_line.
    scope: what it read (review_scope, light_scope): full, the whole pull request, delta, the findings sent back and
    the change since, or light, the Goal and the diff of a PR of documents; scope_note: the Scope line its section says
    that with ("" for none)."""
    def __init__(self, markdown="", mode="agent", attempt=1):
        self.markdown = markdown or ""
        self.mode, self.attempt = mode, attempt
        self.scope, self.scope_note = "full", ""
        # models often decorate the word: **Pass**, `pass`, Pass.
        self.verdict = (section(self.markdown, "Verdict").splitlines() or [""])[0].strip(" *`_.").lower()
        self.review = section(self.markdown, "Review")
        self.fix = section(self.markdown, "Please fix")
        self.minor = section(self.markdown, "Known issues")
        if self.verdict == "needs changes" and not self.fix and self.minor:  # nothing blocking: what it lists can wait
            self.verdict = "pass"

    @property
    def passed(self):
        return self.verdict == "pass"

    @property
    def needs_changes(self):
        return self.verdict == "needs changes"

    @property
    def findings(self):
        """The blocking findings, one per top-level list item of Please fix (the whole section when it has no list)."""
        return list_items(self.fix)

    def repeated(self, sent):
        """The findings that were already sent back once: marked (again), as worker/REVIEW.md asks, or word for word."""
        earlier = {finding_key(f) for f in sent}
        return [f for f in self.findings if re.match(AGAIN, finding_text(f)) or finding_key(f) in earlier]

    def blocked_line(self, stop=""):
        """One line for the card's Blocked reason: what happened (stop: why sending back stopped) and the reviewer's
        own first line."""
        first = ((self.review or self.fix).splitlines() or ["no details"])[0]
        return f"{stop or 'automated review: ' + (self.verdict or 'no verdict')}: {first}"

    @property
    def field_verdict(self):
        """The verdict as the Review field and review_line give it: pass, needs changes, or blocked (also for a
        review without a verdict, which blocks the card as blocked does)."""
        return self.verdict if self.verdict in REVIEW_VERDICTS else "blocked"

    def review_line(self):
        """The one line a program reads the review from (digest): an HTML comment, which GitHub does not show."""
        return REVIEW_LINE + json.dumps({"verdict": self.field_verdict, "blocking": len(self.findings) if self.fix else 0,
                                         "minor": len(list_items(self.minor)), "mode": self.mode,
                                         "attempt": self.attempt, "scope": self.scope}) + " -->"

    def issue_section(self):
        verdict = self.verdict or "missing verdict"
        body = self.review or self.markdown.strip() or "reviewer produced no details"
        body += f"\n\n### Please fix\n\n{self.fix}" * bool(self.fix)
        body += f"\n\n### Known issues\n\nMinor findings, left for later: they did not stop the review.\n\n" \
                f"{self.minor}" * bool(self.minor)
        scope = f"{self.scope_note}\n" * bool(self.scope_note)
        return f"## Automated review\n\n{self.review_line()}\nVerdict: {verdict}\n{scope}\n{body}"

    def suggested_instructions(self, stop, sent):
        """The draft of the next run's instructions, for the human to check before moving the card to Ready again."""
        repeated = self.repeated(sent)
        again = " (it came back after a retry)"
        items = "\n".join(f"{n}. {re.sub(AGAIN, '', finding_text(f), count=1)}" + again * (f in repeated)
                          for n, f in enumerate(self.findings, 1))
        return "\n\n".join([
            "## Suggested instructions",
            "A draft for the next run, made from the automated review above. Check it, then move the card to Ready: "
            "the next run reads this report, these instructions included. To change them, edit this comment or add "
            "one of your own.",
            f"The automated review stopped sending the work back: {stop}.",
            "Fix these findings of the automated review, then check every acceptance criterion again:",
            items or self.fix,
            "Fix the cause, not only the cases the review names: where the review proposes a change, take it as a "
            "hint, and add a test for each case it names. A finding you think is wrong: leave the code as it is and "
            "say why in your report. The Known issues can wait."])


def combine_reviews(found):
    """One ReviewResult from each Goldfish auditor's ({name: ReviewResult}, in the order they ran): blocked when any
    is blocked or wrote no verdict, else needs changes when any has a blocking finding, else pass (minor findings
    only pass, as one reviewer's do). A finding more than one auditor made counts once: the same words (finding_key),
    or the same place (finding_place) from another auditor, whose words are kept below the first as "Also". A minor
    one that is also blocking counts as blocking."""
    fix, minor = [], []
    for kind in ("fix", "minor"):
        for name, r in found.items():
            for f in (r.findings if r.fix else []) if kind == "fix" else list_items(r.minor):
                key, place = finding_key(f), finding_place(f)
                same = next((e for e in fix + minor if e["key"] == key or place and e["place"] == place
                             and name not in e["by"]), None)
                if same is None:
                    (fix if kind == "fix" else minor).append({"key": key, "place": place, "by": [name],
                                                              "text": finding_text(f), "also": []})
                elif same["key"] != key and name not in same["by"]:
                    same["by"].append(name)
                    same["also"].append(f"Also {name}: " + finding_text(f).replace("\n", "\n    "))
    shown = lambda items: "\n".join("- " + e["text"] + "".join(f"\n  - {a}" for a in e["also"]) for e in items)
    first = lambda r: ((r.review or r.fix).splitlines() or ["no details"])[0]
    stuck = [(n, r) for n, r in found.items() if r.verdict not in ("pass", "needs changes")]
    needs = [(n, r) for n, r in found.items() if r.needs_changes]
    if stuck:
        verdict, lead = "blocked", "; ".join(
            f"{n}: {first(r)}" if r.verdict == "blocked" else f"{n} wrote no verdict pass, needs changes or blocked "
            f"(it wrote {r.verdict or 'none'})" for n, r in stuck)
    elif needs:
        verdict, lead = "needs changes", "; ".join(f"{n}: {first(r)}" for n, r in needs)
    else:
        verdict, lead = "pass", f"{' and '.join(found)} passed it."
    about = (f"Goldfish review: {plural(len(found), 'auditor', 'auditors')}, each in a fresh context, read the Goal "
             "and the code, not the agent's report.")
    parts = [f"## Verdict\n\n{verdict}", f"## Review\n\n{lead}\n\n{about}",
             *(f"### {n}: {r.verdict or 'no verdict'}\n\n{r.review or 'no details'}" for n, r in found.items())]
    parts += ["## Please fix\n\n" + shown(fix)] * bool(fix)
    parts += ["## Known issues\n\n" + shown(minor)] * bool(minor)
    return ReviewResult("\n\n".join(parts), mode="goldfish")


AGAIN = r"(?i)\(again\)\s*"


def list_items(text):
    """One string per top-level list item of text (the whole text when it has no list)."""
    items = []
    for line in text.splitlines():
        if re.match(r"([-*+]|\d+[.)])\s+", line):
            items.append(line)
        elif items and line.strip():
            items[-1] += "\n" + line
        elif line.strip():
            items.append(line)
    return [i.strip() for i in items]


def finding_text(finding):
    return re.sub(r"^([-*+]|\d+[.)])\s+", "", finding.strip())


def finding_place(finding):
    """Where a finding says it is, when it starts with it as worker/REVIEW.md asks (`path:line`, maybe bold), or ""."""
    m = re.match(r"[*_]*`([^`\s]+:\d+)", finding_text(finding))
    return m[1] if m else ""


def finding_key(finding):
    """A finding as review_loop compares it with the ones sent back: without its list mark, (again), markdown
    decoration, case and spacing."""
    return " ".join(re.sub(r"[*`_]", "", re.sub(AGAIN, "", finding_text(finding), count=1)).lower().split())


CHOICES_MAX, CHOICE_TEXT, CHOICE_QUESTION = 3, 100, 240  # a phone's buttons are 3 at most (design memo)
RECOMMENDED = " (recommended)"


def choices_of(text):
    """(question, [option, ...], recommended number or 0) from a report's `## Blocked` text: a one-line question, then
    2 or 3 options numbered from 1 (a more indented line goes on with the option above), then maybe a
    `Recommended: <number>` line. Anything else, in doubt too, is ("", [], 0): the Blocked is then a plain one and the
    human answers in words. Never raises."""
    lines = [l.rstrip() for l in (text or "").splitlines() if l.strip()]
    if len(lines) < 3 or re.match(r"\s*(\d+[.)]|[-*+])\s|Recommended:", lines[0]) or lines[0][:1].isspace() \
            or len(lines[0].strip()) > CHOICE_QUESTION:
        return "", [], 0
    options, recommended = [], 0
    for line in lines[1:]:
        m = re.fullmatch(r"(\d+)\.[ \t]+(\S.*)", line)
        r = re.match(r"Recommended:[ \t]*(\d+)\b", line)
        if m and not recommended:
            if int(m[1]) != len(options) + 1:
                return "", [], 0
            options.append(m[2].strip())
        elif line[:1].isspace() and options and not recommended:
            options[-1] += " " + line.strip()
        elif r and options and not recommended:
            recommended = int(r[1])
        else:
            return "", [], 0
    if not 2 <= len(options) <= CHOICES_MAX or any(len(o) > CHOICE_TEXT for o in options):
        return "", [], 0
    return lines[0].strip(), options, recommended if 1 <= recommended <= len(options) else 0


def choice_lines(text):
    """The option lines of a Blocked text as the digest keeps them ("1. Block it (recommended)"), or []."""
    _, options, rec = choices_of(text)
    return [f"{n}. {o}{RECOMMENDED * (n == rec)}" for n, o in enumerate(options, 1)]


class AgentReport:
    """Agent report parsing and rendering."""
    def __init__(self, markdown="", *, blocked=None, report=None, review=None, auto_review=None):
        self.markdown = markdown or ""
        self.blocked_text = ""  # the agent's whole `## Blocked`, for the Issue and the PR; `blocked` is its first line
        if blocked is None and report is None and review is None:
            parts = report_parts(without_strays(self.markdown), REPORT_SECTIONS)
            self.blocked_text, self.report, self.review = (closed_fence(parts.get(n, "")) for n in REPORT_SECTIONS)
            self._blocked = (self.blocked_text.splitlines() or [""])[0]
            if parts[""]:  # what the agent wrote before the first section is kept too
                before = closed_fence(parts[""])
                self.report = f"{self.report}\n\n### Before the report's sections\n\n{before}" if self.report else before
            self.auto_review = auto_review or ""  # only task-hub's reviewer writes this, never the agent's report
        else:
            self._blocked = blocked or ""
            self.report = report or ""
            self.review = review or ""
            self.auto_review = auto_review or ""

    @property
    def blocked(self):
        return self._blocked

    @blocked.setter
    def blocked(self, value):  # task-hub's own reason replaces the agent's text: nothing of it stays
        self._blocked, self.blocked_text = value, ""

    def blocked_shown(self):
        """What the Issue and the PR say under `## Blocked`: the agent's whole text when it wrote one."""
        return self.blocked_text if self.blocked_text.startswith(self._blocked) else self._blocked

    def issue_comment(self, pr="", resumed="", said=""):
        """resumed: run_lines', for a run that was resumed or that set a report aside. said: run_line's."""
        parts = [REPORT_MARK + said]
        parts += [f"## Blocked\n\n{self.blocked_shown()}"] * bool(self.blocked)
        parts += [f"## Report\n\n{self.report}"] * bool(self.report)
        parts += [f"## Please review\n\n{self.review}"] * bool(self.review)
        parts += [self.auto_review] * bool(self.auto_review)
        parts += [resumed] * bool(resumed)
        parts += [f"PR: {pr}"] * bool(pr)
        return "\n\n".join(parts)

    def pr_body(self, t):
        return "\n\n".join([f"## Blocked\n\n{self.blocked_shown()}"] * bool(self.blocked) +
                           [f"## Report\n\n{self.report}", f"## Please review\n\n{self.review}"] +
                           ([self.auto_review] if self.auto_review else []) +
                           [f"Closes {board()['issues']}#{t['id']}"] +
                           ([f"Closes {t['link']}"] if t.get("link") else []) +
                           [f"<sub>task-hub | agent: {t['agent']}</sub>"])


def keep_report(t, text):
    """Write a report's whole text on this machine and return the file. Named by its content: the same report is the
    same file (a resumed finish), and another one never replaces it."""
    import hashlib
    path = REPORTS / f"{t['id']}-{hashlib.sha256(text.encode()).hexdigest()[:10]}.md"
    write_atomic(path, text)
    return path


def set_aside_report(t, field, say=None):
    """Before a report that is not on the Issue goes from the worktree (or from where hide_report put it): keep the
    whole of it in REPORTS, say where in the run's log, and note the file in t[field] (undelivered, drafts), for the caller to
    save: launch must not save a new Base branch before the old worktree is gone."""
    if say is None:  # outside a run: its log only
        def say(line):
            LOGS.mkdir(parents=True, exist_ok=True)
            with (LOGS / f"{t['id']}.log").open("a") as f:
                f.write(line + "\n")
    report, held = Path(t.get("worktree") or "/nonexistent") / REPORT_FILE, held_report_file(t)
    for text in (agent_file(report) or "", held.read_text() if held.exists() else ""):
        if text.strip():
            kept = keep_report(t, text)
            t[field] = " ".join(dict.fromkeys([*(t.get(field) or "").split(), kept.name]))
            say(f"== a report that is not on the Issue is kept in {home(kept)}")
    shared_unlink(report)
    held.unlink(missing_ok=True)


def undelivered_line(t, report):
    """A comment's line on the reports set aside (set_aside_report), "" for none. report: the one the comment has; it
    replaces the run's drafts."""
    names = [*(t.get("undelivered") or "").split(), *([] if report.strip() else (t.get("drafts") or "").split())]
    files = ", ".join(home(REPORTS / name) for name in dict.fromkeys(names))
    return f"An earlier report is not on this Issue. The whole of it is in {files} on the machine that ran the task." \
        if files else ""


def fit_report(t, parsed, render):
    """(render(parsed), None), or, when that is longer than a GitHub text may be, (it with its longest sections cut and
    a line there saying where the whole report is, that file). The other sections stay whole: Please review comes after
    a long Report."""
    text = render(parsed)
    if len(text) <= GITHUB_MAX:
        return text, None
    path = keep_report(t, parsed.issue_comment())
    note = f"\n\n... (cut here: too long for GitHub. The whole report is in {home(path)} on the machine that ran the task)"
    fields = ("blocked_text", "report", "review", "auto_review")
    sizes = sorted(len(getattr(parsed, f)) for f in fields)
    left = COMMENT_MAX - (len(text) - sum(sizes))
    for n, size in enumerate(sizes):
        most = left // (len(sizes) - n)  # each longer section's share
        if size > most:
            break
        left -= size
    cut = AgentReport(blocked=parsed.blocked[:1000])
    for f in fields:
        whole = getattr(parsed, f)
        if len(whole) > most:
            head = whole[:max(0, most - len(note) - 100)]  # 100: the end of a fence
            whole = closed_fence(head.rpartition("\n")[0] or head) + note
        setattr(cut, f, whole)
    return render(cut), path


DIGEST_KEYS = ["verdict", "findings", "reason", "doing", "choices", "report", "check", "review", "decision", "question", "answer", "goal_change", "pr"]
DIGEST_ITEM, DIGEST_TEXT, DIGEST_REVIEW_ITEMS = 120, 240, 3  # the caps keep one digest under ~1000 chars


def clip(text, limit):
    """One line of at most limit chars: what a human needs to decide, not the whole text."""
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


def subsection(body, name):
    """The first paragraph under '### name', or '' (what follows it in a replan comment is task-hub's own advice)."""
    m = re.search(rf"(?m)^### {re.escape(name)}[ \t]*\n(.*?)(?=^##|\Z)", body, re.S)
    return m.group(1).strip().split("\n\n")[0] if m else ""


def summary(report):
    """The head of a Report: the bullets under its first '### ' heading (worker/PROMPT.md asks for '### Summary'),
    or, in a report without one, everything before its first '### ' heading. Bullet marks dropped, one line."""
    m = re.match(r"\s*### [^\n]*\n(.*?)(?=^### |\Z)", report, re.S | re.M)
    head = m.group(1) if m else re.split(r"(?m)^### ", report)[0]
    return " ".join(re.sub(r"^\s*([-*+]|\d+[.)])\s+", "", l).strip() for l in head.splitlines() if l.strip())


CHECK_HEADING = "How to check it yourself"  # worker/PROMPT.md asks for it right after the Summary; task-gpui reads it


def first_step(report):
    """The first step under the Report's '### How to check it yourself', marks dropped, one line; '' without one.
    A section that is one line (why no such check is possible) is that line."""
    m = re.search(rf"(?m)^### {re.escape(CHECK_HEADING)}[ \t]*\n(.*?)(?=^#|\Z)", report, re.S)
    text = m.group(1).strip() if m else ""
    items = re.split(r"(?m)^(?=(?:[-*+]|\d+[.)])\s)", text)
    first = next((i for i in items if re.match(r"([-*+]|\d+[.)])\s", i)), text.split("\n\n")[0])
    return " ".join(re.sub(r"^([-*+]|\d+[.)])\s+", "", first.strip().split("\n\n")[0]).split())


REPORT_PR = re.compile(r"\n\nPR: (\S+)\s*\Z")  # only the last line task-hub appends, not the agent's text


def digest(report="", replan=""):
    """The short summary a human decides from, built from the report and replan comments task-hub writes on the
    Issue. The run builds it from the text it is about to post, so writing an event reads nothing from GitHub."""
    d = {}
    if report:
        m = REPORT_PR.search(report)
        pr, report = (m.group(1), report[:m.start()]) if m else ("", report)
        parts = report_parts(report)
        auto = parts.get("Automated review", "")
        read = parse_review_line(auto)  # a report written before the line: its Verdict line only
        d["verdict"] = clip(read.get("verdict") or (re.findall(r"(?m)^Verdict: (.+)$", auto) or [""])[0], 40)
        if read.get("blocking") or read.get("minor"):  # a clean pass needs no line of its own
            d["findings"] = f"{read['blocking']} blocking, {read['minor']} minor ({read['mode']}, attempt {read['attempt']})"
        blocked = parts.get("Blocked", "")
        d["reason"] = clip((blocked.splitlines() or [""])[0], DIGEST_TEXT)  # the first line, as the Issue used to show
        d["choices"] = choice_lines(blocked)
        lines = [l for l in parts.get("Please review", "").splitlines() if l.strip()]
        items = [l.strip() for l in lines if re.match(r"([-*+]|\d+[.)])\s", l)] or [l.strip() for l in lines]
        d["review"] = [clip(re.sub(r"^([-*+]|\d+[.)])\s+", "", l), DIGEST_ITEM) for l in items[:DIGEST_REVIEW_ITEMS]]
        if len(items) > DIGEST_REVIEW_ITEMS:
            d["review"].append(f"(+{len(items) - DIGEST_REVIEW_ITEMS} more)")
        d["pr"] = pr
        if not pr and not d["reason"]:  # In review without a PR is a research task: its report is the result
            d["report"] = clip(summary(parts.get("Report", "")), DIGEST_TEXT)
        d["check"] = clip(first_step(parts.get("Report", "")), DIGEST_TEXT)
    if replan:
        d["decision"] = clip((re.findall(r"(?m)^Decision: (.+)$", replan) or [""])[0], 40)
        d["question"] = clip(subsection(replan, "Question for you"), DIGEST_TEXT)
        d["answer"] = clip(subsection(replan, "Answer"), DIGEST_TEXT)
        d["goal_change"] = clip(subsection(replan, "Proposed goal change"), DIGEST_TEXT)
    return {k: d[k] for k in DIGEST_KEYS if d.get(k)}


def parse_review_line(text):
    """{verdict, blocking, minor, mode, attempt} from the last review line (ReviewResult.review_line) in text, or {}
    when there is none or it does not read."""
    found = re.findall(rf"(?m)^{re.escape(REVIEW_LINE)}(\{{.*\}}) -->[ \t]*$", text)
    try:
        read = json.loads(found[-1]) if found else {}
    except ValueError:
        return {}
    ok = isinstance(read, dict) and read.get("verdict") in REVIEW_VERDICTS and read.get("mode") in REVIEW_MODES \
        and all(isinstance(read.get(k), int) for k in ("blocking", "minor", "attempt"))
    return {k: read[k] for k in ("verdict", "blocking", "minor", "mode", "attempt")} if ok else {}


def run_line(status, reason="", pr="", sha="", limit_until=""):
    """The line that tells the other machines what a comment did to its card (the Status it gets, why, and what is
    reviewed), to put right behind the comment's mark, where no agent's text can come; "" without [machine]."""
    m = machine_config()
    if not m:
        return ""
    said = {"machine": m["name"], "status": status, "reason": reason[:RUN_REASON], "pr": pr, "sha": sha,
            "limit_until": limit_until}
    text = json.dumps({k: v for k, v in said.items() if v}, ensure_ascii=False)
    text = text.replace("<", "\\u003c").replace(">", "\\u003e")  # a reason must not end the comment
    return f"\n{RUN_LINE}{text} -->"


RUN_LINE_AT = rf"\A(<!-- task-hub (?:report|merge) -->)\n{RUN_LINE}(\{{[^\n]*\}}) -->(?=\n|\Z)"


def without_run_line(body):
    """A comment as people, agents and a team's copy get it: without the line that is for the other machines."""
    return re.sub(RUN_LINE_AT, r"\1", body)


def read_run_line(body):
    """{machine, status, reason, pr, sha, limit_until}, each a text, from a comment's run_line; {} without one that reads."""
    m = re.match(RUN_LINE_AT, body)
    try:
        read = json.loads(m[2]) if m else {}
    except ValueError:
        return {}
    read = {k: read[k] if isinstance(read.get(k), str) else "" for k in ("machine", "status", "reason", "pr", "sha", "limit_until")}
    return read if read["machine"] and read["status"] in STATUSES else {}


def digest_lines(d, skip=()):
    """The digest as indented `key: value` lines, one per Please review item."""
    return [f"  {k}: {q(v)}" for k in DIGEST_KEYS if k not in skip
            for v in (d.get(k) if isinstance(d.get(k), list) else [d.get(k)]) if v]


# ---------- config ----------

@cache
def config():
    c = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
    # no reviewer here: left out, it is DEFAULT_REVIEWER (helper_agent), and review_default_notice tells it apart
    c.read_dict({"runner": {"agent": "claude", "replanner": "", "pass_env": "",
                            "parallel": str(PARALLEL), "review_retries": str(REVIEW_RETRIES),
                            "review_stop_blocking": str(REVIEW_STOP_BLOCKING), **dict.fromkeys(READINESS_KEYS, ""),
                            "checker": "", "review_mode": "agent", "re_review": "delta",
                            "light_review": "docs", "limit_resume": "on", "fallback": "", "keep_awake": "off"},
                 "agents": DEFAULT_AGENTS, "check": {}, "board": {}, "share": {},
                 "merge": {"queue": "off", "prefix": "off", "checks": "all", "ci_minutes": str(CI_MINUTES),
                           "rerun": str(MERGE_RERUNS)},
                 "ide": {"open": ""}, "notify": {"events": NOTIFY_EVENTS, "ntfy": "", "ntfy_token": ""},
                 "sandbox": {"mode": "off", "user": ""}, "autopilot": {"repos": ""}, "digest": {"at": ""},
                 "comments": {}})
    try:
        c.read(CONFIG, encoding="utf-8-sig")  # Windows: Notepad may save it with a BOM
    except UnicodeDecodeError:
        fail(f"{home(CONFIG)} is not saved as UTF-8",
             "open it in Notepad and save it with Encoding: UTF-8 (PowerShell's > and Out-File write UTF-16)")
    except configparser.Error as e:  # a section or a name given twice, a line with no `=`
        why = str(e).splitlines()[0]
        if isinstance(e, configparser.MissingSectionHeaderError):
            why = f"line {e.lineno} comes before any [section]"
        elif isinstance(e, configparser.ParsingError) and getattr(e, "errors", None):  # its first line names no line
            why = f"line {e.errors[0][0]} is not `name = value`"
        fail(f"{home(CONFIG)} cannot be read: {why}",
             "fix that line: each [section] once, each name once in it, and every line `name = value`")
    return c


def comments_from(repo, strict=False):
    """The people besides you whose comments a card of repo passes on to its agent and reviewer: [comments] from, and
    <repo>.from, as lower-case logins (GitHub's ignore case).
    strict: a name or a login that does not read stops, whatever its repo (sync and the commands that start a card,
    before anything changes); elsewhere it hears no one, so a config broken meanwhile never ends a run."""
    heard = set()
    for key, value in config()["comments"].items():  # configparser gives the names in lower case
        m = re.fullmatch(r"(?:([\w.-]+/[\w.-]+)\.)?from", key)
        if not m:
            if not strict:
                continue
            fail(f"[comments] takes from and <owner>/<repo>.from; got {key!r}",
                 f"fix it in {home(CONFIG)} (see docs/task-format.md)")
        for login in filter(None, re.split(r"[,\s]+", value)):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", login):  # _: the logins a company manages
                if not strict:
                    continue
                fail(f"[comments] {key} takes GitHub logins (alice, bob); got {login!r}",
                     f"fix it in {home(CONFIG)} (see docs/task-format.md)")
            if m[1] in (None, (repo or "").lower()):
                heard.add(login.lower())
    return heard


def machine_config(strict=False):
    """[machine] as {name}, in lower case, or None without the section: a single machine, as before. Its other settings:
    machine_settings.
    strict: a name that does not read stops; elsewhere the name this machine last had counts, so a config broken
    meanwhile never ends a run and never turns this machine into another one."""
    c = config()
    if not c.has_section("machine"):
        return None
    name = c["machine"].get("name", "").strip().lower()
    if not re.fullmatch(MACHINE_NAME, name):
        if strict:
            fail(f"[machine] name takes letters, digits and hyphens (and not `any`); got "
                 f"{c['machine'].get('name', '').strip()!r}", f"fix it in {home(CONFIG)} (see docs/setup.md)")
        name = str(read_json(MACHINE).get("name") or "")
    return {"name": name}


def minutes(text):
    """A period like 15m, 3h or 2d in minutes, or None when it does not read."""
    m = re.fullmatch(r"(\d{1,6})\s*([mhd])", text.strip().lower())
    return int(m[1]) * {"m": 1, "h": 60, "d": 1440}[m[2]] if m else None


def machine_settings(strict=False):
    """What [machine] says besides the name: {repos, agents: names in lower case, [] for all; no_answer: checks of
    `task watch`, about a minute each; card_mb: 0 when it is worked out (card_sizes)}.
    strict: a value that does not read stops (sync, before anything changes); elsewhere it counts as left out."""
    c = config()
    s = c["machine"] if c.has_section("machine") else {}

    def bad(key, takes):
        if strict:
            fail(f"[machine] {key} takes {takes}; got {s.get(key, '').strip()!r}",
                 f"fix it in {home(CONFIG)} (see docs/setup.md)")
    repos, agents = ([x.lower() for x in re.split(r"[,\s]+", s.get(key, "")) if x] for key in ("repos", "agents"))
    if not all(re.fullmatch(r"[\w.-]+/[\w.-]+", x) for x in repos):
        bad("repos", "repositories as owner/name, with commas")
    if not all(c.has_option("agents", x) for x in agents):
        bad("agents", f"names of [agents] ({', '.join(c['agents'])}), with commas")
    no_answer, card_mb = NO_ANSWER_CHECKS, 0
    if s.get("no_answer", "").strip():
        said = minutes(s["no_answer"])
        if said is None or said < NO_ANSWER_MIN:
            bad("no_answer", f"a period like 15m or 1h, {NO_ANSWER_MIN}m or more")
        else:
            no_answer = said
    if said := s.get("card_mb", "").strip():
        if not re.fullmatch(r"[1-9]\d{0,6}", said):
            bad("card_mb", "a whole number of megabytes, like 3000")
        else:
            card_mb = int(said)
    return {"repos": repos, "agents": agents, "no_answer": no_answer, "card_mb": card_mb}


def mine(t):
    """Whether this machine runs the card: the one place that decides it. A card that names no machine ("") is
    nobody's until the parent writes a name (assign); on a Project without the field (None), every card is
    this machine's, as with one machine."""
    m, on = machine_config(), t.get("runs_on")
    return not m or on is None or on != "" and on.lower() == m["name"]


def ours(t):
    """Whether the card takes one of this machine's slots while In progress: its own, or its run still goes here."""
    return mine(t) or bool(t.get("running"))


def leading():
    """Whether this machine is the parent now, the one that does what is done once per board (merges, triggers, ...):
    the one place that decides it. True without [machine]. Read from this machine's own record, so it is asked again
    just before each such write to GitHub: the parent claimed it and saw nobody else claim it (machine_check), and
    wrote its answer lately enough that nobody else may take over yet (answering)."""
    m = machine_config()
    if not m:
        return True
    me = read_json(MACHINE)
    return me.get("parent") is True and me.get("name") == m["name"] and answering(me)


def must_lead():
    """Stop a write that only the parent makes, when this machine stopped being it since the check began."""
    if not leading():
        raise RuntimeError("this machine is not the parent any more, so it left this to the one that is")


def handed():
    """Whether this machine is the parent and its files say what the last parent knew: which merge queue is paused, what
    the triggers made, what a person took back (take_handover). Only then it merges, runs the triggers, goes on with
    [autopilot] and sends the digest; a parent without it only gives cards to machines."""
    return leading() and (not machine_config() or read_json(MACHINE).get("handed") is True)


def parent_here():
    """Whether this machine was the parent when it last wrote its answer, also while it is not leading (its watch is
    stopped, say): its files have the merge queue."""
    m = machine_config()
    me = read_json(MACHINE) if m else {}
    return not m or me.get("leading") is True and me.get("name") == m["name"]


def trusted(login):
    """Whether this machine believes what login wrote about the machines (their answers, the shared settings): the
    one place that decides it. Only you, as gh is signed in here."""
    if not _signed_in:
        _signed_in.append(signed_in())
    return (login or "").lower() == _signed_in[0].lower()


_signed_in = []  # the login, asked once per process


def several_machines():
    """Whether the board is one that machines share: [machine] is set and the Project has the field."""
    return bool(machine_config() and board().get("runs_on"))


def this_machine():
    """machine_config(), once it agrees with the Project; stops before anything starts or changes when it does not. A
    Project with the Runs on field has several machines: one without [machine] would take the others' cards for its
    own and block them. The Project's ids are read again only when they may be behind (the field or this machine's
    option made meanwhile). [machine] without the field is a board of this machine alone (machine_check stops it when
    there are others)."""
    m = machine_config(strict=True)
    if m:
        machine_settings(strict=True)
    b = board()
    if m and m["name"] not in (b.get("runs_on") or {}).get("options", {}) or \
            not b.get("runs_on") and (read_json(BOARD_META).get("board") or {}).get("runs_on"):
        forget_board()
        b = board()
    field = b.get("runs_on")
    if field and not m:
        fail(f'the Project has the field "{field["name"]}", so several machines use it, but {home(CONFIG)} has no [machine]',
             f"add:  [machine]  name = <one of: {', '.join(field['options'])}>  (see docs/setup.md); with one machine "
             "only, delete or rename that field")
    if m and field and m["name"] not in field["options"]:
        fail(f'the Project\'s "{field["name"]}" field has no option "{m["name"]}" ([machine] name)',
             f"add it in the Project's settings ({b.get('url', '')}), or fix the name in {home(CONFIG)}; "
             f"options: {', '.join(field['options']) or 'none'}")
    return m


def machine_options(*names):
    """The options of the Project's Runs on field: {machine in lower case: option id}, {} without the field. `task watch`
    keeps board() for as long as it runs, so the Project is read again when one of names is not there: it may have been
    added meanwhile. At most once per check (machine_check), so a name that is really missing costs one read, not one
    per card."""
    options = lambda: (board().get("runs_on") or {}).get("options") or {}
    if not _options_read and any(n.lower() not in options() for n in names if n):
        _options_read.append(True)
        forget_board()
    return options()


_options_read = []  # machine_options read the Project again since the check began


def named_machine(name):
    """A --machine value as an option of the Runs on field ("" for `any`), or stop: before anything changes."""
    if not this_machine() or not board().get("runs_on"):
        fail(f"--machine needs [machine] and the Project's {MACHINE_FIELD} field, which this board does not have",
             "they are for several machines on one board (see docs/setup.md)")
    options = board()["runs_on"]["options"]
    if name.strip().lower() == "any":
        return ""
    if name.strip().lower() not in options:
        fail(f"--machine {name}: the Project's {MACHINE_FIELD} field has no such option",
             f"options: {', '.join(options)}, or any (the parent chooses)", 2)
    return name.strip().lower()


def board_config():
    b = config()["board"]
    project, issues = b.get("project", ""), b.get("issues", "")
    if not re.fullmatch(r"[\w.-]+/\d+", project) or not re.fullmatch(r"[\w.-]+/[\w.-]+", issues):
        fail(f"the board is not configured in {home(CONFIG)}",
             "add:  [board]  project = <owner>/<project number>  issues = <owner>/<issues repo>  (see docs/setup.md)")
    owner, number = project.split("/")
    return owner, number, issues


def agent_command(name, prompt, resume=False, session=""):
    """The agent's command line, with prompt for {prompt} and session for {session}, each as one argument.
    resume: the resume command when there is one (it goes on with the agent's own saved conversation), else
    [agents] <name>, a new session that has only the prompt to go on from."""
    c = config()
    if not c.has_option("agents", name):
        fail(f"unknown agent {name!r}", f"agents: {', '.join(c['agents'])} (add more in {home(CONFIG)})", 2)
    command = resume_command(name) if resume else None
    section = "resume" if command else "agents"
    try:
        parts = shlex.split(command or c["agents"][name])
    except ValueError as e:  # a quote left open, or cut by a ; or # that starts a comment
        raise RuntimeError(f"[{section}] {name} in {home(CONFIG)} cannot be read: {e}") from None
    if sandbox_mode() != "off" and str(PI_GROUPS) in parts:  # its user cannot read this clone (command_groups_env)
        i = parts.index(str(PI_GROUPS))
        if i and parts[i - 1] in ("-e", "--extension"):
            del parts[i - 1:i + 1]
    return [{"{prompt}": prompt, "{session}": session}.get(part, part) for part in parts]


def resume_command(name):
    """[resume] <name> (empty: none), else the built-in one (DEFAULT_RESUME) while [agents] <name> is the built-in one
    too: an agent command of your own goes on in a new session unless [resume] names how it goes on. None: none."""
    c = config()
    if c.has_option("resume", name):
        return c["resume"][name].strip() or None
    if name in DEFAULT_RESUME and c["agents"].get(name) == DEFAULT_AGENTS[name]:
        return DEFAULT_RESUME[name]
    return None


def has_resume_command(name):
    return resume_command(name) is not None


def new_session():
    import uuid
    return str(uuid.uuid4())


def windows_command(argv):
    """argv and the variables to add, as Windows can run them: a leading `env NAME=value ...` (as in the built-in
    claude) becomes variables, and an npm .cmd shim runs its script with node, since a batch file cuts its
    arguments at the first line break and the prompt has many. Elsewhere argv is returned as it is."""
    env = {}
    if not WINDOWS:
        return argv, env
    if argv and argv[0] == "env":
        argv = argv[1:]
        while argv and re.fullmatch(r"\w+=.*", argv[0], re.S):
            k, v = argv.pop(0).split("=", 1)
            env[k] = v
    path = shutil.which(argv[0]) if argv else None
    if not path:
        return argv, env
    if path.lower().endswith((".cmd", ".bat")):
        script = re.search(r'"%~?dp0%?\\([^"]+)"\s+%\*', Path(path).read_text(errors="replace"))
        if not script:
            raise RuntimeError(f"{path} is a batch file, which cannot take a prompt of several lines: "
                               "point [agents] at the program it runs (an .exe, or node with its script)")
        target = Path(path).parent / script[1]
        if target.suffix.lower() == ".exe":
            return [str(target), *argv[1:]], env
        if target.suffix.lower() not in (".js", ".cjs", ".mjs"):
            raise RuntimeError(f"{path} runs {target.name}, which task-hub cannot start without it: "
                               "point [agents] at the program it runs")
        node = Path(path).parent / "node.exe"
        return [str(node) if node.exists() else shutil.which("node") or "node", str(target), *argv[1:]], env
    return [path, *argv[1:]], env


def helper_agent(t, key):
    """The agent for [runner] reviewer or replanner: "" = none (off, or written empty), "agent" = the task's own agent,
    else that name. A reviewer left out of the config is DEFAULT_REVIEWER: the review is on unless turned off."""
    name = config()["runner"].get(key, DEFAULT_REVIEWER if key == "reviewer" else "").strip()
    return "" if name.lower() == "off" else t["agent"] if name == "agent" else name


def parallel(strict=True):
    """[runner] parallel: how many tasks may be In progress at once; fewer on a PC short of memory. A value that does not
    read stops; 0 instead when not strict."""
    value = config()["runner"].get("parallel", "").strip() or str(PARALLEL)
    if not re.fullmatch(r"\d+", value) or int(value) < 1:
        if not strict:
            return 0
        fail(f"[runner] parallel must be a whole number, 1 or more; got {value!r}",
             f"set  [runner]  parallel = <number>  in {home(CONFIG)} (default {PARALLEL}; 1 or 2 on a slow PC)")
    return int(value)


def review_retries():
    """[runner] review_retries: how many times a "needs changes" review sends the work back to the agent (0: never)."""
    value = config()["runner"].get("review_retries", "").strip() or str(REVIEW_RETRIES)
    if not re.fullmatch(r"\d+", value):
        raise RuntimeError(f"[runner] review_retries in {home(CONFIG)} must be a whole number, 0 or more; "
                           f"got {value!r}")
    return int(value)


def review_stop_blocking():
    """[runner] review_stop_blocking: after a retry, a "needs changes" review with this many blocking findings or fewer
    goes to a person instead of back to the agent (review_stop; 0: never)."""
    value = config()["runner"].get("review_stop_blocking", "").strip() or str(REVIEW_STOP_BLOCKING)
    if not re.fullmatch(r"\d+", value):
        raise RuntimeError(f"[runner] review_stop_blocking in {home(CONFIG)} must be a whole number, 0 or more; "
                           f"got {value!r}")
    return int(value)


def review_mode():
    """[runner] review_mode: agent (the default: one reviewer reads the Goal, the agent's report, and the diff) or
    goldfish (each auditor of worker/REVIEW.md reads the Goal and the code only, never the report)."""
    mode = config()["runner"].get("review_mode", "").strip().lower() or "agent"
    if mode not in REVIEW_MODES:
        raise RuntimeError(f"[runner] review_mode in {home(CONFIG)} must be agent or goldfish; got {mode!r}")
    return mode


def without_fences(text):
    """text without its fenced code blocks (a pasted example is no setting), as CommonMark reads them: a fence is 3 or
    more ` or ~ after at most 3 spaces (a ` fence's info has no `), closed by at least as many of the same character
    alone on a line, or by the end of the text."""
    kept, fence = [], ""
    for line in text.split("\n"):
        m = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = ""
        elif m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = m.group(1)
        else:
            kept.append(line)
    return "\n".join(kept)


def goal_setting(body, key, values):
    """The value of the Goal's `<key>: <value>` line for one of values, lowercased; "" when it has none. A value not
    in values counts as no line: the card follows [runner], as it did before the line was written. The line matches
    within one line, so a body without it has none outside its code blocks either: most bodies skip the regex and
    without_fences, which `task list` would otherwise run twice for every card (docs/benchmark.md)."""
    pattern = GOAL_SETTING.format(key=key, values="|".join(values))
    body = body or ""
    # the regex ignores case as re does, which also matches these 4 letters to ASCII ones that lower() keeps apart
    absent = key not in body.lower() and not any(c in body for c in "\u0130\u0131\u017f\u212a")
    if absent or not re.search(pattern, body):
        return ""
    found = re.search(pattern, without_fences(body))
    return found.group(1).lower() if found else ""


def re_review():
    """[runner] re_review: delta (the default: a review after a retry reads only the findings it was sent back with and
    the change since, unless that change is big: review_scope) or full (it reads the whole pull request again)."""
    value = config()["runner"].get("re_review", "").strip().lower() or "delta"
    if value not in RE_REVIEWS:
        raise RuntimeError(f"[runner] re_review in {home(CONFIG)} must be delta or full; got {value!r}")
    return value


def light_review():
    """[runner] light_review: docs (the default: a pull request that changes documents alone, is_doc, gets one
    reviewer that reads the Goal and the diff: light_scope) or off (it is reviewed in full, as any other)."""
    value = config()["runner"].get("light_review", "").strip().lower() or "docs"
    if value not in LIGHT_REVIEWS:
        raise RuntimeError(f"[runner] light_review in {home(CONFIG)} must be docs or off; got {value!r}")
    return value


def pass_env():
    """[runner] pass_env: names of variables (API keys and the like) a run in a herdr pane gets too."""
    return [n for n in re.split(r"[\s,]+", config()["runner"].get("pass_env", "")) if n]


# secrets by their shape: a URL's user part, a header, the value of a name (`api_key=...`, `API key provided: ...`,
# `--token ...`), and the usual prefixes
SECRET_SHAPES = (
    (r"(://)[^/\s@]+@", r"\1***@"),
    (r"(?i)\b(authorization[\"']?\s*[:=]\s*[\"']?(?:\w+\s+)?|bearer\s+(?=\S*\d))[^\s\"',]{8,}", r"\1***"),
    (r"(?i)(\b[\w-]*(?:key|token|secret|password|passwd)(?:\s+\w+)?[\"']?\s*[=:]\s*[\"']?)[^\s\"'&,;]{8,}", r"\1***"),
    (r"(?i)(--[\w-]*(?:key|token|secret|password)\s+[\"']?)[^\s\"'&,;]{8,}", r"\1***"),
    (r"\b(?:sk|pk|rk)[-_][\w-]{12,}|\bgh[a-z]_\w{16,}|\bgithub_pat_\w{16,}|\bAIza[\w-]{16,}|\bAKIA[A-Z0-9]{12,}"
     r"|\bxox[a-z]-[\w-]{8,}", "***"),
)


def without_secrets(text):
    """text without the values of [runner] pass_env, and without what looks like a key (SECRET_SHAPES). A key of any
    other shape stays, so this is for the log and for what git said. What a command that uses a key printed ([check],
    [balance]) never goes to an Issue, an event or a notification, not even through here."""
    for k in pass_env():
        if len(os.environ.get(k, "")) >= 8:  # a short one is a setting, not a key
            text = text.replace(os.environ[k], "***")
    for shape, shown in SECRET_SHAPES:
        text = re.sub(shape, shown, text)
    return text


# what a [check] prints when its agent is logged out: its reason then says so, in task-hub's own words (LOGGED_OUT)
SAYS_LOGGED_OUT = re.compile(r'not (?:logged|signed) in|logged out|log ?in|sign in|"?loggedIn"?: ?false|not authenticated', re.I)


def check_ready(name):
    """Run [check] <name>, if set (exit 0 = ready); raise when the agent cannot be used now. The reason goes to the
    Issue and the events, so it has neither the command nor what it printed: either may hold a key."""
    cmd = config()["check"].get(name, "").strip()
    if not cmd:
        return
    try:
        argv, env = windows_command(shlex.split(cmd))
        r = subprocess.run(as_agent(argv, keep=pass_env()), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                           env={**os.environ, **env})
        if r.returncode == 0:
            return
        result = f"exited {r.returncode}" + (": not logged in" if SAYS_LOGGED_OUT.search(r.stdout + r.stderr) else "")
    except subprocess.TimeoutExpired:
        result = "did not finish in 60 seconds"
    except (OSError, ValueError, RuntimeError) as e:  # not the text of e: it may quote the command
        result = "could not run" + (f" ({e.strerror})" if isinstance(e, OSError) and e.strerror else "")
    raise RuntimeError(f'agent "{name}" is not ready: `[check] {name}` {result}; run that command yourself to see why')


def fallback_agents():
    """[runner] fallback: the agents, in order, a run goes to when the card's own agent is not ready ([check])."""
    names = [n for n in re.split(r"[\s,]+", config()["runner"].get("fallback", "")) if n]
    for name in names:
        if not config().has_option("agents", name):
            raise RuntimeError(f'unknown agent "{name}" in [runner] fallback in {home(CONFIG)}')
    return names


def ready_agent(name):
    """(agent, why): name when its [check] passes (why = ""), else the first [runner] fallback agent whose check
    passes, with why = name's own failure. None ready: raise name's failure, the fallbacks tried named after it."""
    others = fallback_agents()  # a typo is told on every start, not only on the day name is logged out
    try:
        check_ready(name)
        return name, ""
    except RuntimeError as e:
        why = str(e)
    tried = []
    for other in others:
        if other == name:
            continue
        try:
            check_ready(other)
            return other, why
        except RuntimeError:
            tried.append(other)
    raise RuntimeError(why + (f"; [runner] fallback {', '.join(tried)}: not ready either" if tried else ""))


def tell_fallback(t, wanted, why):
    """Say on the Issue and in EVENTS that the run went to t["agent"] in place of the card's agent. The card keeps its
    agent: the next run tries it first again. A failing comment never costs the run."""
    reason = f'{wanted} is not ready, so {t["agent"]} runs it ([runner] fallback): {why}'
    with contextlib.suppress(RuntimeError, OSError):
        comment(t, f"{AGENT_MARK}\n\n## Agent\n\n{reason}\n\nThe card keeps agent {wanted}: the next run tries it "
                   f"first. Log {wanted} in again, or set the card's agent to {t['agent']}.\n")
    emit(t, "agent fallback", reason=reason)


def sandbox_mode():
    """[sandbox] mode: "off" (the default) or "user" (Linux: the agent runs as another user, docs/sandbox.md)."""
    mode = config()["sandbox"].get("mode", "").strip().lower() or "off"
    if mode not in ("off", "user"):
        raise RuntimeError(f"[sandbox] mode must be off or user; got {mode!r} in {home(CONFIG)}")
    return mode


def sandbox_user():
    return config()["sandbox"].get("user", "").strip() or SANDBOX_USER


def agent_acl(d):
    """True when folder d has an ACL entry, access or default, for the sandbox user or group (Linux only)."""
    if not hasattr(os, "getxattr"):
        return False
    import grp, pwd  # Unix only
    try:
        uid = pwd.getpwnam(sandbox_user()).pw_uid
    except KeyError:
        uid = None
    gids = set()
    for name in (SANDBOX_GROUP, sandbox_user()):
        try:
            gids.add(grp.getgrnam(name).gr_gid)
        except KeyError:
            pass
    for attr in ("system.posix_acl_access", "system.posix_acl_default"):
        try:
            data = os.getxattr(d, attr)
        except OSError:  # no such folder, no ACL of that kind, or a file system without ACLs
            continue
        # a 4-byte version, then 8-byte entries: tag (2 = a named user, 8 = a named group), permissions, id
        for i in range(4, len(data) - 7, 8):
            tag, id_ = int.from_bytes(data[i:i + 2], "little"), int.from_bytes(data[i + 4:i + 8], "little")
            if (tag == 2 and id_ == uid) or (tag == 8 and id_ in gids):
                return True
    return False


def mark_sandbox_used():
    if not SANDBOX_USED.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        SANDBOX_USED.touch()


def refuse_after_user():
    """Raise when mode = off would run your git on clones or worktrees the agent's user wrote: its core.fsmonitor or
    hooks would run as you. That is while it still has an ACL on them (the setup of mode = user is not undone), and,
    after mode = user ran here, until both folders are deleted: undoing the setup, or emptying them, leaves what the
    agent planted or lets it write what comes next. Only reads: check_sandbox writes and clears the marker."""
    dirs, user = (DATA / "repos", DATA / "worktrees"), sandbox_user()
    steps = "then stop its processes, save work, delete repos and worktrees (not just empty them): docs/sandbox.md"
    for d in dirs:
        if agent_acl(d):
            raise RuntimeError(f"[sandbox] mode = off, but {user} still has an ACL on {home(d)}: your git would run "
                               "what it planted. For you, not task-hub: sudo scripts/setup_agent_user.sh "
                               f"uninstall, {steps}")
    if SANDBOX_USED.exists():
        for d in dirs:
            if os.path.lexists(d):
                raise RuntimeError(f"[sandbox] mode = off, but {home(d)} is still there after mode = user ran here: "
                                   f"your git would run what {user} planted. For you, not task-hub: {steps}")


def check_sandbox():
    """Raise when [sandbox] asks for a sandbox this machine cannot give: at launch, before any credit is spent."""
    if sandbox_mode() == "off":
        if any(agent_acl(d) for d in (DATA / "repos", DATA / "worktrees")):
            mark_sandbox_used()  # mode = user ran here, maybe before the marker existed: it outlives the ACLs
        refuse_after_user()
        SANDBOX_USED.unlink(missing_ok=True)  # both folders gone, no ACL: what off mode makes there next is yours
        return
    if not sys.platform.startswith("linux"):
        raise RuntimeError(f"[sandbox] mode = user works on Linux only; set mode = off in {home(CONFIG)}")
    import pwd  # Unix only
    user = sandbox_user()
    try:
        if pwd.getpwnam(user).pw_uid == os.getuid():
            raise RuntimeError(f"[sandbox] user {user} is you; it must be a user of its own (docs/sandbox.md)")
    except KeyError:
        raise RuntimeError(f"[sandbox] user {user} does not exist on this machine; create it (docs/sandbox.md)") from None
    mark_sandbox_used()  # before anything runs as that user: going back to off then needs both folders deleted
    for d in (DATA / "repos", DATA / "worktrees"):
        r = run(*as_agent(["test", "-d", d, "-a", "-w", d]))
        if r.returncode != 0:  # no NOPASSWD rule (sudo asks for a password, -n refuses), or no shared folder
            raise RuntimeError(f"[sandbox] cannot use folder {home(d)} as user {user}: "
                               f"{(r.stderr.strip() or 'it is missing or not writable for that user')[-200:]} "
                               "(docs/sandbox.md)")


def as_agent(argv, cwd="/", keep=()):
    """argv as [sandbox] runs it: unchanged when off; else as the sandbox user, in cwd, with its own HOME (its own
    sign-ins and git config) and of this environment only the variables named in keep."""
    if sandbox_mode() == "off":
        return argv
    return ["sudo", "-n", "-u", sandbox_user(), "-H", "-D", str(cwd),
            *([f"--preserve-env={','.join(keep)}"] if keep else []), "--", *map(str, argv)]


GIT_NETWORK = ("fetch", "push", "ls-remote", "pull", "clone")


def git_wait(args):
    """How long a git call may take: the ones that talk to GitHub get NET_SECONDS (a clone, 5 times that), the
    local ones no limit."""
    sub = next((a for a in map(str, args) if not a.startswith("-")), "")
    return NET_SECONDS * (5 if sub == "clone" else 1) if sub in GIT_NETWORK else None


def git_shared(d, *args, check=False, env=None):
    """git on one of task-hub's clones or worktrees. With [sandbox] on, the agent can write those, config and hooks
    included, so git runs as the agent's user: what it set up runs with no more rights than the agent had.
    env: variables to set for it, on top of what it gets anyway."""
    wait = git_wait(args)
    if sandbox_mode() == "off":
        refuse_after_user()
        return run("git", "-C", d, *args, check=check, timeout=wait, env={**os.environ, **env} if env else None)
    given = ["env", *(f"{k}={v}" for k, v in env.items())] if env else []  # sudo passes none of ours on
    return run(*as_agent([*given, "git", "-C", d, *args]), check=check, timeout=wait)


# `git config --remove-section` names the file but not why; every other write ends in why: a refusal for another reason
# (Permission denied, a full disk) must not wait
CONFIG_LOCKED = r"(?m)could not lock config file .*(: File exists|config)$"


def git_config(d, *args, check=False):
    """git_shared for a call that writes the clone's .git/config: a new branch's upstream, a deleted branch's section.
    All worktrees of a clone share that file, and git does not wait for its lock: when another git is writing it (another
    card's run, an agent, a person in a worktree) it refuses at once. So this one, and only this refusal, is tried
    again for CONFIG_LOCK_SECONDS. The lock is never deleted: it may be another git's. args must be safe to run again
    after they were refused. LANGUAGE=C: git and the system name the refusal in English, whatever the person's language."""
    end, pause = time.monotonic() + CONFIG_LOCK_SECONDS, 0.05
    while True:
        r = git_shared(d, *args, env={"LANGUAGE": "C"})
        left = end - time.monotonic()
        if r.returncode == 0 or left <= 0 or not re.search(CONFIG_LOCKED, r.stderr):
            break
        time.sleep(min(pause, left))
        pause = min(pause * 2, 0.5)
    if r.returncode != 0:  # its hint (set the upstream by hand) could push the reason itself out of git_said
        r.stderr = "\n".join(line for line in r.stderr.split("\n") if not line.startswith("hint:"))
        if check:
            raise call_failed(r)
    return r


def shared_read(path):
    """A file of a clone or worktree as bytes, or None when there is none. With [sandbox] on, read as the agent's
    user: a link the agent put there leads only to what it could read itself."""
    if sandbox_mode() == "off":
        refuse_after_user()
        return path.read_bytes() if path.is_file() else None
    r = subprocess.run(as_agent(["sh", "-c", 'test -f "$1" && exec cat -- "$1"', "sh", path]), capture_output=True)
    return r.stdout if r.returncode == 0 else None


def shared_write(path, text):
    """Write a file of a clone or worktree (made anew, with its folders). With [sandbox] on, as the agent's user: a
    link the agent put there never makes task-hub write over one of your files."""
    if sandbox_mode() == "off":
        refuse_after_user()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)  # an earlier run's copy of a read-only file cannot be written over
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        return
    run_input(as_agent(["sh", "-c", 'mkdir -p -- "$(dirname -- "$1")" && rm -f -- "$1" && cat > "$1"', "sh", path]),
              text.encode() if isinstance(text, str) else text)


def shared_unlink(path):
    if sandbox_mode() == "off":
        refuse_after_user()
        path.unlink(missing_ok=True)
    else:
        run(*as_agent(["rm", "-f", "--", path]), check=True)


def run_input(argv, data):
    r = subprocess.run(argv, input=data, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[-3:])} failed: {r.stderr.decode(errors='replace').strip()[-300:]}")


def check_agent(name):
    if name and not config().has_option("agents", name):
        fail(f"unknown agent {name!r}", f"agents: {', '.join(config()['agents'])} (add more in {home(CONFIG)})", 2)


# ---------- the board: a GitHub Project of Issues ----------

BOARD_CHANGES = {("project", "item-edit"), ("project", "item-add"), ("project", "item-delete"),
                 ("project", "item-archive"), ("issue", "create"), ("issue", "edit"), ("issue", "close"),
                 ("issue", "reopen"), ("issue", "delete")}


def gh(*args, timeout=None):
    try:
        r = run(GH, *args, timeout=timeout or NET_SECONDS)
    except FileNotFoundError:
        raise RuntimeError(f"gh not found ({GH})") from None
    finally:  # every board change goes through here; stamped even on a failure, which may have changed it anyway
        if tuple(args[:2]) in BOARD_CHANGES or (tuple(args[:2]) == ("api", "graphql") and len(args) > 3
                                                 and str(args[3]).startswith("query=mutation")):
            write_cache(BOARD_STALE, str(max(time.time(), read_json_number(BOARD_STALE))))  # never backwards
    if r.returncode != 0:
        raise RuntimeError(((r.stderr or r.stdout).strip().splitlines() or ["gh failed"])[-1])
    return r.stdout


def gh_json(*args, **kw):
    return json.loads(gh(*args, **kw) or "null")


ADD_BLOCKED_BY = """mutation($issue: ID!, $blocker: ID!) {
  addBlockedBy(input: {issueId: $issue, blockingIssueId: $blocker}) { issue { number } } }"""
ARCHIVE_ITEM = """mutation($project: ID!, $item: ID!) {
  archiveProjectV2Item(input: {projectId: $project, itemId: $item}) { item { id } } }"""
# no afterId: the first place, so the top of the card's column in a board view that is not sorted by a field
MOVE_TO_TOP = """mutation($project: ID!, $item: ID!) {
  updateProjectV2ItemPosition(input: {projectId: $project, itemId: $item}) { clientMutationId } }"""
# the Project's id, url, and fields in one call (1 point), whether a user or an organization owns it;
# `gh project view` cost 2 points (the owner's type, then the Project) and a fields query 1 more
PROJECT_QUERY = """query($owner: String!, $number: Int!) { repositoryOwner(login: $owner) { ... on ProjectV2Owner {
  projectV2(number: $number) { id url fields(first: 50) { nodes {
    ... on ProjectV2FieldCommon { id name dataType } ... on ProjectV2SingleSelectField { options { id name } } } } } } } }"""
# the card of a team's Issue (`task share`) on each Project, with the Project's single-select fields and the card's
# values: which column it is in now, so an unchanged column costs no mutation (1 point)
TEAM_CARD_QUERY = """query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) {
  issue(number: $number) { projectItems(first: 20) { nodes { id
    project { id url fields(first: 50) { nodes { ... on ProjectV2SingleSelectField { id name options { id name } } } } }
    fieldValues(first: 50) { nodes { ... on ProjectV2ItemFieldSingleSelectValue {
      name field { ... on ProjectV2FieldCommon { id } } } } } } } } } }"""
# "@<field>" is replaced by the field's name as spelled on the board (we match names without regard to case)
ITEMS_QUERY = """query($id: ID!, $q: String!, $after: String) { node(id: $id) { ... on ProjectV2 {
  items(first: 100, after: $after, query: $q) { pageInfo { hasNextPage endCursor } nodes { id updatedAt
    content { ... on Issue { number title url body state@touched repository { nameWithOwner }
      blockedBy(first: 50) { nodes { number title state stateReason repository { nameWithOwner } } } } }
    status: fieldValueByName(name: "@Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
    repo: fieldValueByName(name: "@Target repo") { ... on ProjectV2ItemFieldTextValue { text } }
    agent: fieldValueByName(name: "@Agent") { ... on ProjectV2ItemFieldTextValue { text } }
    base: fieldValueByName(name: "@Base branch") { ... on ProjectV2ItemFieldTextValue { text } }@review@runs_on } } } } }"""
# the optional Review field, in ITEMS_QUERY only when the Project has it
ITEMS_REVIEW = """
    review: fieldValueByName(name: "@Review") { ... on ProjectV2ItemFieldSingleSelectValue { name } }"""
# the Runs on field of a board several machines use, likewise
ITEMS_RUNS_ON = """
    runs_on: fieldValueByName(name: "@Runs on") { ... on ProjectV2ItemFieldSingleSelectValue { name } }"""
# one card by its id, as it is right after a write (card_now); the list of ITEMS_QUERY may be a moment behind
CARD_QUERY = """query($id: ID!) { node(id: $id) { ... on ProjectV2Item { isArchived
    status: fieldValueByName(name: "@Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }@runs_on } } }"""


def graphql(query, **variables):
    # -F sends an int as a number (an Int! variable); -f sends a string as it is
    return gh_json("api", "graphql", "-f", f"query={query}",
                   *(a for k, v in variables.items() for a in ("-F" if isinstance(v, int) else "-f", f"{k}={v}")))["data"]


_board = {}


def board(saved_ok=False):
    """Project id and the ids of the Status options and the text fields (checked once per command).

    saved_ok: BOARD_META will do (read-only `task list`). A command that moves cards reads the Project again, so an
    option remade on the board since then can never send a card to the wrong column; its read refreshes BOARD_META."""
    owner, number, issues = board_config()
    if _board and (_board.get("owner"), _board.get("number"), _board.get("issues")) == (owner, number, issues):
        return _board
    _board.clear()  # `task watch` reads the config again at every check: [board] may name another Project now
    saved = read_json(BOARD_META) if saved_ok else {}
    at = saved.get("at")
    if saved.get("key") == [owner, number, issues] and isinstance(at, (int, float)) \
            and 0 <= time.time() - at < META_MAX_AGE and isinstance(saved.get("board"), dict):
        _board.update(saved["board"])
        return _board
    try:
        project = (graphql(PROJECT_QUERY, owner=owner, number=int(number))["repositoryOwner"] or {}).get("projectV2")
        if not project:  # no user or organization of that login (gh errors on a missing number itself)
            raise RuntimeError("unknown owner type")  # what `gh project view` said
        fields = project["fields"]["nodes"]
    except RuntimeError as e:  # raised, not fail(): a finishing run must still keep its report and block the card
        raise RuntimeError(f"cannot read GitHub Project {owner}/{number}: {e}")
    by_name = {f["name"].lower(): f for f in fields if f}
    status = by_name.get("status", {})
    options = {o["name"].lower(): o["id"] for o in status.get("options", [])}
    missing = StatusLifecycle.missing_required_options(options)
    missing += [f'text field "{n}"' + (f" (it is {by_name[n.lower()]['dataType']}, make it TEXT)"
                                        if n.lower() in by_name else "")
                for n in TEXT_FIELDS if by_name.get(n.lower(), {}).get("dataType") != "TEXT"]
    if missing:
        fail(f"the Project is missing: {', '.join(missing)}",
             f"add them in the Project's settings ({project.get('url', '')}); see docs/setup.md")
    # optional: `task check` makes Pre-start check when neither of its names is there, a run's review Review
    selects = {"readiness": by_name.get(READINESS_FIELD_OLD.lower()) or by_name.get(READINESS_FIELD.lower()),
               "review": by_name.get(REVIEW_FIELD.lower()),
               "runs_on": by_name.get(MACHINE_FIELD.lower())}
    if (selects["runs_on"] or {}).get("dataType") != "SINGLE_SELECT":  # a text field of that name is something else
        selects["runs_on"] = None
    _board.update(owner=owner, number=number, issues=issues, id=project["id"], url=project.get("url", ""),
                  status_field=status["id"], status_options=options,
                  text_fields={n: by_name[n.lower()]["id"] for n in TEXT_FIELDS},
                  names={n: by_name[n.lower()]["name"] for n in ["Status", *TEXT_FIELDS]},
                  **{key: {"id": f["id"], "type": f.get("dataType", ""), "name": f["name"],
                           "options": {o["name"].lower(): o["id"] for o in f.get("options") or []}}
                     if f else None for key, f in selects.items()})
    write_cache(BOARD_META, json.dumps({"key": [owner, number, issues], "at": time.time(), "board": _board}))
    return _board


def write_cache(path, text):
    """A cache that cannot be written is only a cache: never the reason a command or a run fails."""
    with contextlib.suppress(OSError):
        write_atomic(path, text)


def forget_board():
    """After a GitHub call that used board()'s ids failed: they may be stale (a field renamed, an option remade)."""
    _board.clear()
    with contextlib.suppress(OSError):  # Windows: a pane may have it open for a moment
        BOARD_META.unlink(missing_ok=True)


def read_json(path):
    """A cache file as a dict; missing, half-written by an older version, or unreadable reads as {}."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cached_items(max_age):
    """The raw open items of BOARD_CACHE and when they were read from GitHub, when that was less than max_age seconds
    ago and after the last board change, else None. An item tasks() cannot read is left out (readable_item): only here,
    for what reads, since sync would take a card left out for one that is off the board, and clean up after it."""
    data, stale = read_json(BOARD_CACHE), read_json_number(BOARD_STALE)
    at = data.get("fetched_at")
    if data.get("key") != list(board_config()) or not isinstance(at, (int, float)) or not isinstance(
            data.get("items"), list) or at <= stale or not 0 <= time.time() - at < max_age:
        return None
    return list(filter(readable_item, data["items"])), at


def readable_item(item):
    """Whether an item of BOARD_CACHE has the shape tasks() reads. One without a number (a draft card) has: tasks()
    passes over it."""
    def texts(d, *keys):
        return isinstance(d, dict) and all(isinstance(d.get(k) or "", str) for k in keys)

    def issue_of(d):
        return texts(d, "title", "state", "stateReason") and re.fullmatch(r"[0-9]+", str(d.get("number"))) \
            and isinstance(d.get("repository"), dict) and isinstance(d["repository"].get("nameWithOwner"), str)

    content = (item.get("content") or {}) if isinstance(item, dict) else None
    if not isinstance(content, dict):
        return False
    if "number" not in content:
        return True
    blocked_by = content.get("blockedBy") or {}
    blockers = (blocked_by.get("nodes") or []) if isinstance(blocked_by, dict) else None
    return bool(isinstance(item.get("id"), str) and texts(item, "updatedAt") and issue_of(content)
                and texts(content, "updatedAt", "url", "body")
                and all(texts(item.get(k) or {}, "name", "text")
                        for k in ("status", "repo", "agent", "base", "review", "runs_on"))
                and isinstance(blockers, list) and all(issue_of(n) for n in blockers if n))


def read_json_number(path):
    try:
        return float(path.read_text())
    except (OSError, ValueError):
        return 0.0


def runs_on_query(b):
    return ITEMS_RUNS_ON.replace('"@Runs on"', json.dumps(b["runs_on"]["name"])) if b.get("runs_on") else ""


def card_now(t):
    """The card's Status and machine as GitHub has them now, read by its id: {status, runs_on (None: the Project has no
    such field)}, or {} when it is off the board."""
    b = board()
    query = CARD_QUERY.replace('"@Status"', json.dumps(b["names"]["Status"])).replace("@runs_on", runs_on_query(b))
    node = graphql(query, id=t["item"])["node"]
    if not node or node.get("isArchived"):
        return {}
    return {"status": canonical((node.get("status") or {}).get("name")),
            "runs_on": (node.get("runs_on") or {}).get("name") or "" if b.get("runs_on") else None}


def fetch_items(include_done, saved_ok=False):
    """The raw items from GitHub and when the read began; the open ones are kept in BOARD_CACHE for `task list` in
    other panes."""
    b = board(saved_ok)
    query = ITEMS_QUERY
    for n, spelled in b["names"].items():
        query = query.replace(f'"@{n}"', json.dumps(spelled))
    query = query.replace("@review", ITEMS_REVIEW.replace('"@Review"', json.dumps(b["review"]["name"]))
                          if b.get("review") else "")  # a Project without the field is asked nothing of it
    # with several machines: a comment moves it, so a new report shows without reading the Issue (import_results)
    query = query.replace("@runs_on", runs_on_query(b)).replace("@touched", " updatedAt" if b.get("runs_on") else "")
    fetched_at = time.time()  # before the read: a board change during it makes this read stale
    items, after = [], None
    try:
        while True:
            page = graphql(query, id=b["id"], q="" if include_done else "-status:Done",
                           **({"after": after} if after else {}))["node"]["items"]
            items += page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    except (RuntimeError, TypeError):  # TypeError: the node is null, e.g. the Project was deleted
        forget_board()
        raise
    if not include_done and fetched_at > read_json_number(BOARD_STALE):  # else readers would never use it
        write_cache(BOARD_CACHE, json.dumps({"key": list(board_config()), "fetched_at": fetched_at, "items": items}))
    return items, fetched_at


def shared_items(max_age):
    """The open items for `task list`, and when they were read: from BOARD_CACHE when fresh. Otherwise one pane reads GitHub while the
    others wait for it, at most 15 seconds; a lock left by a killed process is ignored after 30."""
    items = cached_items(max_age)
    if items is not None:
        return items
    for attempt in range(2):
        try:
            os.close(os.open(BOARD_FETCHING, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - BOARD_FETCHING.stat().st_mtime >= 30:  # its pane was killed (no finally runs then)
                    BOARD_FETCHING.unlink()
                    continue
                for _ in range(75):
                    time.sleep(0.2)
                    if not BOARD_FETCHING.exists():
                        break
            except OSError:  # gone meanwhile, or Windows would not remove it
                pass
            items = cached_items(max_age)
            return items if items is not None else fetch_items(include_done=False, saved_ok=True)
        except OSError:  # no STATE yet: nobody else is reading either
            return fetch_items(include_done=False, saved_ok=True)
    else:
        return fetch_items(include_done=False, saved_ok=True)
    try:
        return fetch_items(include_done=False, saved_ok=True)
    finally:
        with contextlib.suppress(OSError):
            BOARD_FETCHING.unlink(missing_ok=True)


def tasks(include_done=False, max_age=0, read_only=False):
    """The Issues from the issues repo that are on the Project, as task dicts, the card changed last first.

    Projects are GraphQL-only and GitHub limits GraphQL to 5000 points per hour. `gh project item-list`
    costs 101 points a call (it asks for 100 field values of every card), which a watch asking every
    minute exceeds; ITEMS_QUERY asks for just our fields and costs 1 point per 100 cards.
    max_age: open cards from BOARD_CACHE when it is fresher, for read-only `task list` and `task show` only; never
    before a change.
    What this machine knows (runs, stages, waits_for) is worked out again each time.
    Each card's "fetched" is when its board snapshot was read from GitHub (UNIX time).
    read_only: for a caller that neither moves nor starts a card by "running". Without ps that is None then (unknown);
    for every other caller it is an error (NoPs).
    """
    items, fetched = shared_items(max_age) if max_age and not include_done else fetch_items(include_done)
    issues = board_config()[2]
    result = []
    for item in items:
        content = item.get("content") or {}
        if "number" not in content or content["repository"]["nameWithOwner"].lower() != issues.lower():
            continue  # a draft card or a PR, or an Issue from another repo
        value = lambda k: ((item.get(k) or {}).get("name") or (item.get(k) or {}).get("text") or "").strip()
        t = {"id": str(content["number"]), "title": content.get("title", ""), "item": item["id"],
             "updated": item.get("updatedAt") or "",  # the card's last change on the Project, e.g. its last move
             "touched": content.get("updatedAt") or "",  # the Issue's last change, only with several machines
             "fetched": fetched,
             "closed": content.get("state") == "CLOSED",
             "status": canonical(value("status")), "repo": value("repo"), "agent": value("agent"),
             "base": value("base"), "review": value("review"), "url": content.get("url", ""),
             "runs_on": value("runs_on") if "runs_on" in item else None,  # None: the Project has no such field (mine)
             "blockers": [{"ref": f"#{n['number']}" if n["repository"]["nameWithOwner"].lower() == issues.lower()
                           else f"{n['repository']['nameWithOwner']}#{n['number']}",
                           "number": str(n["number"]), "title": n.get("title", ""), "state": n.get("state", ""),
                           "reason": n.get("stateReason") or ""}
                          for n in (content.get("blockedBy") or {}).get("nodes") or [] if n]}
        t["mentioned"] = mentioned_blockers(content.get("body") or "")
        t["autopilot_off"] = bool(re.search(AUTOPILOT_OFF, content.get("body") or ""))
        t["review_mode"] = goal_setting(content.get("body"), "review", REVIEW_MODES)  # over [runner] review_mode
        t["readiness_mode"] = goal_readiness(content.get("body"))  # only stricter (card_readiness)
        t["goal_hash"] = goal_hash(content.get("body") or "")  # a readiness verdict counts for this Goal only
        result.append({**with_away(load_run(t["id"]), t), **t})
    statuses = {t["id"]: t["status"] for t in result}
    for t in result:
        try:
            t["running"] = alive(t)
        except NoPs:
            if not read_only:
                raise
            t["running"] = None
        # its own run is still going whatever the Status says (a replanner after Blocked, a late herdr start):
        # never start a second run in the same worktree
        own = [f"its last run, still running ({t.get('stage') or 'starting'})"] \
            if t["running"] and t["status"] != IN_PROGRESS else []
        linked = {x["number"] for x in t["blockers"] if x["ref"].startswith("#")}
        # written in the body but never linked (the Issue was made with `gh issue create` or another skill):
        # never enough to start, so an open one holds the task back like a link until someone links it
        unlinked = [n for n in t.pop("mentioned") if n not in linked and n != t["id"] and n in statuses]
        t["waits_for"] = ", ".join([f"{x['ref']} ({why})" for x, why in
                                    ((x, waiting_reason(x, statuses)) for x in t["blockers"]) if why]
                                   + [f"#{n} ({statuses[n]}, only in the body: link it)" for n in unlinked] + own)
    # a Ready card of an agent at its usage limit would only stop at it (note_limit): it waits like one held back
    held = held_limits() if any(t["status"] == READY for t in result) and limit_resume() else {}
    for t in result:
        agent = t["agent"] or config()["runner"]["agent"] if t["status"] == READY else ""
        if held and mine(t) and (limit := limit_on(agent, held)):  # another machine has its own limits
            until, on = limit
            t["limit_wait"] = f"{limit_of(agent, on)} (until {shown_time(until)})"  # the parent may move it (assign)
            t["waits_for"] = ", ".join(filter(None, [t["waits_for"], t["limit_wait"]]))
    # the card changed last first, as on the board: what just moved is at the top of its column
    return sorted(result, key=lambda t: (t["updated"], int(t["id"])), reverse=True)


def move_to_top(t):
    """Put the card first on the Project, so the top of its column is the card that moved last."""
    with contextlib.suppress(RuntimeError):  # only its place on the board: never worth failing the move itself
        graphql(MOVE_TO_TOP, project=board()["id"], item=t["item"])


def archive_overflow():
    """Over MAX_CARDS cards on the board: archive the Done ones moved longest ago until MAX_CARDS are left.
    Only Done cards of closed Issues: an open card, or a card dragged to Done with its Issue still open, is work still
    owed, and an archived card no longer shows in task-hub. The Project's "Archived items" restores a card.
    Returns the ids archived; a GitHub failure names the ones archived before it."""
    cards = tasks(include_done=True)
    done = sorted((t for t in cards if t["status"] == DONE and t["closed"]), key=lambda t: (t["updated"], int(t["id"])))
    archived = []
    for t in done[:max(len(cards) - MAX_CARDS, 0)]:
        try:
            must_lead()
            graphql(ARCHIVE_ITEM, project=board()["id"], item=t["item"])  # 1 point: `gh project item-archive` costs more
        except RuntimeError as e:
            raise RuntimeError(f"{e} (archived before it: {', '.join('#' + i for i in archived) or 'none'})")
        archived.append(t["id"])
    return archived


def archive_lines(archived):
    return [f"archived: {len(archived)} Done card(s), the board keeps the newest {MAX_CARDS} cards: "
            + ", ".join(f"#{i}" for i in archived)] if archived else []


def mentioned_blockers(body):
    """Task numbers under a "Blocked by" or "Ready conditions" heading of the Issue body, in order."""
    found, inside = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("#") and not re.match(r"\s*#\d", line):  # a heading, not "#12 ..."
            inside = bool(re.match(r"\s*#+\s*(blocked by|ready conditions)\b", line, re.I))
        elif inside:
            found += [n for n in re.findall(r"(?<![\w/])#(\d+)\b", line) if n not in found]
    return found


def waiting_reason(blocker, statuses):
    """Why this blocker still holds its task back, or "" when it is done.

    Done means closed as completed (a merged PR, `task done`). Closed as not planned or as a duplicate means
    the prerequisite was dropped, not delivered: the task keeps waiting until a human removes the link.
    """
    if blocker["state"] == "CLOSED":
        reason = blocker["reason"]
        return f"closed as {reason.lower().replace('_', ' ')}" if reason in ("NOT_PLANNED", "DUPLICATE") else ""
    if blocker["ref"].startswith("#"):
        return statuses.get(blocker["number"]) or "open, not on the board"
    return "open"


def shown_status(t):
    """The Status, with the stage of the run that is still going: "In progress › review", or, of a run stopped at a
    usage limit (limit_stop), when it goes on: "Blocked › usage limit, until 07:42 JST"."""
    if t["status"] == BLOCKED and t.get("limit_until") and not t.get("running") and limit_resume():
        with contextlib.suppress(ValueError):
            return f"{t['status']} › usage limit, until {shown_time(datetime.datetime.fromisoformat(t['limit_until']))}"
    return f"{t['status']} › {t['stage']}" if t.get("running") and t.get("stage") else t["status"]


def canonical(status):
    """The board's column name in our spelling ("In Progress" on GitHub is IN_PROGRESS here)."""
    return StatusLifecycle.canonical(status)


def get(tid, max_age=0):
    """The card as GitHub has it now, a Done one too. max_age: an open card from BOARD_CACHE will do when it is fresher
    (tasks), for read-only `task show` only; never before a change."""
    if str(tid).isdecimal():
        for read in ([{"max_age": max_age}] if max_age else []) + [{"include_done": True}]:
            for t in tasks(**read, read_only=bool(max_age)):
                if int(t["id"]) == int(tid):
                    return t
    fail(f"task {tid} not found on the board", "run `task` to see the board")


def set_status(t, status, reason="", digest_=None, sha=""):
    """digest_: the event's digest; a Blocked without one gets its reason as the digest.
    sha: the PR's head commit the run just pushed, for the phone's buttons on the In review notification."""
    if not t.get("item"):  # the card was removed from the Project; nothing to move
        return
    # a t without "status" came from somewhere that does not know it: unchecked, rather than another GitHub call
    if "status" in t and not StatusLifecycle.expected(t["status"], status):
        # stderr, never EVENTS: an event wakes /chief, and that costs tokens
        print(f"warning: task {t['id']} moved {t['status'] or '(new)'} -> {status}, "
              "not in StatusLifecycle.transitions", file=sys.stderr, flush=True)
    b = board()
    try:
        gh("project", "item-edit", "--id", t["item"], "--project-id", b["id"], "--field-id", b["status_field"],
           "--single-select-option-id", b["status_options"][status.lower()])
    except RuntimeError:
        forget_board()
        raise
    t["status"] = status
    if digest_ is None and status == BLOCKED and reason:
        digest_ = {"reason": clip(reason, DIGEST_TEXT)}
    emit(t, status, reason=reason, pr=t.get("pr", ""), digest=digest_, sha=sha)
    move_to_top(t)  # after the event: whoever sees the new Status finds its event already written
    # the team's copy (`task share`) last: a slow or failing team's GitHub never holds back the event
    to_team(t, f"the Status {status}", lambda team, n: team.move(n, status, share_config(team.repo)))


def emit(t, event, quiet=False, **extra):
    """Note what just happened in EVENTS, one JSON line, so a watcher learns of it without polling GitHub,
    and show it as a notification: the human learns of it without an agent (and its tokens) watching.
    quiet: only noted. What happened on another machine (import_card) has `machine`, and its own `time`."""
    e = {"time": now(), "id": t["id"], "title": t.get("title", ""), "repo": t.get("repo", ""),
         "event": event, **{k: v for k, v in extra.items() if v}}
    append_jsonl(EVENTS, e)
    if not quiet:
        notify(e)


def slow_advice(tid):
    """What a person can do about a run that takes long; Windows has no `task stop`."""
    return f"`task log {tid}` shows what it is doing" if WINDOWS else f"stop it with `task stop {tid}`, if you want"


def notification(e):
    """An event's notification (title, body), built from the event and its digest: no LLM, no GitHub."""
    if e["event"] == "update":  # task-hub's own new release, not a task's event
        return f"task-hub {e['version']}", e["reason"]
    if e["event"] == "handover":  # the parent machine's, not a task's either
        return "task-hub: nothing is merged", e["reason"]
    if e["event"] == "keep awake":  # this machine's
        return f"task-hub: {(machine_config() or {}).get('name') or 'this machine'} may sleep", e["reason"]
    d = {**{k: e[k] for k in ("reason", "decision", "pr") if e.get(k)}, **(e.get("digest") or {})}
    body = [f"{k}: {v}" for k in DIGEST_KEYS if k != "pr" for v in (d.get(k) if isinstance(d.get(k), list) else [d.get(k)])
            if v]
    if e["event"] == "slow":  # the notification may be all the human sees of it
        body.append(f"{slow_advice(e['id'])}; task-hub never stops it")
    return f"#{e['id']} {e['event']}: {e.get('title', '')}", "\n".join(body + ([d["pr"]] if d.get("pr") else []))


WINDOWS_TOAST = """$m = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$x = $m::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
[void]$t.Item(0).AppendChild($x.CreateTextNode($env:TASK_HUB_TITLE))
[void]$t.Item(1).AppendChild($x.CreateTextNode($env:TASK_HUB_BODY))
$m::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show(
    [Windows.UI.Notifications.ToastNotification]::new($x))"""


def notify(e):
    """Show the event if [notify] events lists it: on this machine (herdr, else macOS, Windows or notify-send; none
    of them when the run's own display shows it), and on the phone too when [notify] ntfy is set (phone_tells).
    Fire and forget: a missing or hanging notifier must never cost the run or the command that wrote the event."""
    try:
        wanted = {x.strip().lower() for x in config()["notify"].get("events", "").split(",") if x.strip()}
    except configparser.Error:
        return
    if e["event"].lower() not in wanted and e["event"] not in ALWAYS_NOTIFY:
        return
    title, body = notification(e)
    if herdr_available():
        sound = "request" if e["event"] in (BLOCKED, "replan", "slow", "reminder", "checks failed", "conflict",
                                            *ALWAYS_NOTIFY) else "done"
        cmd = ["herdr", "notification", "show", title, "--body", body, "--sound", sound]
    elif shutil.which("osascript"):  # arguments, not a script built from the text: no quoting to get wrong
        cmd = ["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
               "-e", "end run", title, body]
    elif WINDOWS:  # a toast from Windows PowerShell (5.1, which loads WinRT types); the text goes in as variables
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_TOAST]
    elif shutil.which("notify-send"):  # Linux without herdr
        cmd = ["notify-send", "--app-name=task-hub", "--urgency",
               "critical" if e["event"] in (BLOCKED, "replan", *ALWAYS_NOTIFY) else "normal", title, body]
    else:
        cmd = None
    if cmd and not told_in_display(e):
        detach(cmd, {"TASK_HUB_TITLE": title, "TASK_HUB_BODY": body})
    # in addition to this machine's: the phone is for when nobody is here
    if phone_tells(e) and (post := ntfy_post(e, title, body)):
        ntfy_send(post)


# what each of several machines notes for itself, whichever it happened on (import_results, UpdateCheck)
KNOWN_TO_ALL = {*STATUSES, "replan", "update"}


def phone_tells(e):
    """Whether this machine sends the event to the phone. With several machines what each of them knows is sent by one
    (phone_here); any other event is known only where it happened, so that machine sends it."""
    return e["event"] not in KNOWN_TO_ALL or phone_here()


def phone_machines(known):
    """The machines that have [notify] ntfy, the one that comes first in `parents` first; also one that does not answer
    now: the phone's messages and buttons do not move to another machine by themselves."""
    me, order = machine_config()["name"], known["parents"]
    have = {x["answer"]["name"] for x in known["seen"].values() if x["answer"].get("ntfy") is True} - {me} \
        | ({me} if ntfy_target() else set())
    return sorted(have, key=lambda n: (order.index(n) if n in order else len(order), n))


def phone_machine():
    """The one machine that tells the phone and listens to it: `phone` in the shared settings, else the first that has
    [notify] ntfy; "" when none has. From what this machine last read (known_machines)."""
    known = known_machines()
    return known["phone"] or next(iter(phone_machines(known)), "")


def phone_here():
    return not machine_config() or phone_machine() == machine_config()["name"]


def phone_lines(known):
    """What a person should put right about who tells the phone, once while it stays the same."""
    have, said = phone_machines(known), ""
    if known["phone"]:
        silent = known["phone"] not in have and (known["phone"] == machine_config()["name"] or any(
            x["answer"]["name"] == known["phone"] and x["answer"].get("ntfy") is False for x in known["seen"].values()))
        said = f"error: machine: phone = {known['phone']} in the shared settings, but {known['phone']} has no [notify] " \
               "ntfy: nothing reaches the phone" if silent else ""
    elif len(have) > 1:
        said = f"note: machine: {' and '.join(have)} have [notify] ntfy; {have[0]} tells the phone and listens to it. " \
               f"Write `phone = {have[0]}` (or another) in the shared settings, so that it stays so (`task machine`)"
    before, known["phone_said"] = known.get("phone_said"), said
    return [said] if said and said != before else []


def detach(argv, env):
    """Start argv in its own session and never wait for it; a program that is not there is no error."""
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env={**os.environ, **env}, **DETACHED)
    except OSError:
        pass


def ntfy_send(post):
    detach([sys.executable, "-I", "-c", NTFY_POST], {"TASK_HUB_NTFY": json.dumps(post)})


# a detached `python -I -c`, so a down or hanging server costs only this process, never the command that wrote the event
NTFY_POST = """import json, os, urllib.request
p = json.loads(os.environ["TASK_HUB_NTFY"])
urllib.request.urlopen(urllib.request.Request(p["url"], data=json.dumps(p["json"]).encode(), headers=p["headers"],
                                              method="POST"), timeout=p["timeout"]).close()"""
NTFY_TIMEOUT = 10  # seconds, for the whole request in its own process


def ntfy_post(e, title, body):
    """[notify] ntfy: the phone's copy of the notification, as ntfy's JSON publish (url, json, headers), or None
    when it is off. JSON, not the Title/Click headers: a title in Japanese is not a valid HTTP header."""
    try:
        issues = config()["board"].get("issues", "")
    except configparser.Error:
        return None
    pr = e.get("pr") or (e.get("digest") or {}).get("pr")
    click = pr or (f"https://github.com/{issues}/issues/{e['id']}"
                   if e.get("id") and re.fullmatch(r"[\w.-]+/[\w.-]+", issues) else "")
    priority = 5 if e["event"] == "reverted" else 4 if e["event"] in (BLOCKED, "replan", "base-unchecked") else 3
    post = ntfy_message(title, body, priority, click)
    if post and e["event"] == IN_REVIEW and pr and e.get("sha") and e.get("id"):
        try:
            actions = review_actions(e["id"], pr, e["sha"])
        except OSError:  # no key file to sign with: the notification still goes, without buttons
            actions = []
        if actions:
            post["json"]["actions"] = actions
    return post


def ntfy_target():
    """[notify] ntfy and ntfy_token as (server URL, topic, token), or None when it is off."""
    try:
        n = config()["notify"]
        url, token = n.get("ntfy", "").strip(), n.get("ntfy_token", "").strip()
    except configparser.Error:
        return None
    m = re.fullmatch(r"(https?://[^/?#\s]+(?:/[^?#\s]*)?)/([\w-]{1,64})", url.rstrip("/"))
    return (m[1], m[2], token) if m else None  # empty: off. Not `<server>/<topic>`: nothing to send to


def ntfy_message(title, body, priority=3, click=""):
    """A publish to [notify] ntfy's topic for NTFY_POST, or None when it is off."""
    if not (target := ntfy_target()):
        return None
    server, topic, token = target
    msg = {"topic": topic, "title": title, "message": body or title, "priority": priority, "tags": ["task-hub"],
           **({"click": click} if click else {})}
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    return {"url": server, "json": msg, "headers": headers, "timeout": NTFY_TIMEOUT}


def set_text(t, field, value):
    b = board()
    try:
        gh("project", "item-edit", "--id", t["item"], "--project-id", b["id"], "--field-id", b["text_fields"][field],
           "--text", value)
    except RuntimeError:
        forget_board()
        raise
    t[field.lower()] = value


def set_runs_on(t, name):
    """Give the card to the machine of that name; "" clears the field. The human makes the field and its options:
    writing the options replaces them all, and could lose the values the cards have (multi-machine.md)."""
    option = machine_options(name).get(name.lower())
    b = board()
    field = b.get("runs_on") or {}
    if not field or name and not option:
        raise RuntimeError(f'the Project\'s "{MACHINE_FIELD}" field has no option "{name}"')
    try:
        gh("project", "item-edit", "--id", t["item"], "--project-id", b["id"], "--field-id", field["id"],
           *(["--single-select-option-id", option] if name else ["--clear"]))
    except RuntimeError:
        forget_board()
        raise
    t["runs_on"] = name


def comment(t, body):
    f = DATA / f"comment-{t['id']}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body)
    gh("issue", "comment", t["id"], "--repo", board()["issues"], "--body-file", f)
    f.unlink(missing_ok=True)
    if body.startswith((REPORT_MARK, REPLAN_MARK)):  # task-hub's report and triage go to the team; nothing else
        to_team(t, "task-hub's comment", lambda team, n: team.comment(n, without_run_line(body)))


def report_comment(t, blocked="", report="", review="", pr="", auto_review="", reason=""):
    """The comment of a card that goes to Blocked without a finished run, in the one format task-hub writes on an Issue;
    the last one is the task's current report. report: an agent's whole report file, as it is. reason: the Status
    event's, when it is not blocked's text. Returns the file that has all of it when the comment does not, else None."""
    parsed = AgentReport(blocked=blocked, report=without_strays(report), review=review, auto_review=auto_review)
    said = run_line(BLOCKED, reason or blocked, pr, limit_until=t.get("limit_until") or "")
    body, kept = fit_report(t, parsed, lambda p: p.issue_comment(pr, run_lines(t, report), said))
    comment(t, body)
    return kept


RESUMED_LINE = r"\n\nResumed once at [^\n]*"
WITHHELD_LINE = r"\n\nComments not passed on: [^\n]*"
WITHHELD_SHOWN = 10  # people, and links of each, that the line names: anyone may comment on a public PR


def interrupted_text(why):
    """`interrupted` as people and agents read it: "silent" (the Watchdog) says nothing on its own."""
    return "the watchdog stopped the agent (no output and no CPU used)" if why == "silent" else why


def resumed_line(t):
    """The report's line on where the run was resumed (decision 11: the Issue's report and the `resumed` event,
    no notification of its own); "" for a run never resumed."""
    stages = (t.get("resumed") or "").split()
    why = interrupted_text(t.get("interrupted") or "the run process is gone")
    waits = int(t.get("limit_waits") or 0)
    return " ".join([f"Resumed once at {', '.join(stages)}: {why}."] * bool(stages)
                    + [f"Waited for the usage limit of {t.get('limit_agent')} {'once' if waits == 1 else f'{waits} times'}."]
                    * bool(waits and not t.get("limit_until")))


def withheld_line(t):
    """The report's line on the comments this run was not given (human_comments), "" for none. The logins are in
    backticks: a bare @name would notify them."""
    withheld = t.get("withheld") or {}
    if not withheld:
        return ""
    people = [f"{f'`@{who}`' if who else 'a deleted account'}, {len(links)} comment{'s' * (len(links) != 1)} "
              f"({' '.join(links[:WITHHELD_SHOWN])}{' ...' * (len(links) > WITHHELD_SHOWN)})"
              for who, links in list(withheld.items())[:WITHHELD_SHOWN]]
    more = len(withheld) - len(people)
    return (f"Comments not passed on: {'; '.join(people)}{f'; and {more} more people' if more else ''}. To use one: "
            f"`task send-back {t['id']} \"Apply this: <link>\"`. To always hear someone: `[comments] from` in the config.")


def run_lines(t, report):
    """What a report comment says of the run after the report: resumed_line, undelivered_line, and withheld_line."""
    return "\n\n".join(filter(None, [resumed_line(t), undelivered_line(t, report), withheld_line(t)]))


def issue(t):
    """Body, labels, and task-hub comments of the task's Issue."""
    data = gh_json("issue", "view", t["id"], "--repo", board_config()[2], "--json", "body,state,comments,labels")
    # the next prompt carries the report and the replan: one that anyone else wrote, with task-hub's marker on it, is
    # none. Someone of [comments] from may run task-hub on this board too
    heard = comments_from(t.get("repo"))
    own = [c for c in data.get("comments", []) if c.get("viewerDidAuthor") is True
           or ((c.get("author") or {}).get("login") or "").lower() in heard]
    reports = [c["body"] for c in own if c["body"].startswith(REPORT_MARK)]
    replans = [c["body"] for c in own if c["body"].startswith(REPLAN_MARK)]
    # A public comment is not permission to edit or close another Issue with this account's credentials.
    links = [(m[1], c["body"]) for c in data.get("comments", [])
             if c["body"].startswith(LINK_MARK) and c.get("viewerDidAuthor") is True
             for m in [re.search(r"([\w.-]+/[\w.-]+#\d+)", c["body"])] if m]
    project = re.search(r"(?m)^Project: ([\w.-]+/\d+)\s*$", links[-1][1]) if links else None
    reported = [c.get("createdAt") or "" for c in own if c["body"].startswith(REPORT_MARK)]
    return {"body": data.get("body") or "", "state": data.get("state", ""),
            "report": without_run_line(reports[-1]) if reports else "",
            "reported": reported[-1] if reported else "", "replans": replans, "link": links[-1][0] if links else "",
            "link_project": project[1] if project else "",
            "own_comments": [without_run_line(c["body"]) for c in own if c["body"].startswith((REPORT_MARK, REPLAN_MARK))],
            "comments": [{"author": (c.get("author") or {}).get("login") or "", "createdAt": c.get("createdAt") or "",
                          "body": without_run_line(c.get("body") or "")} for c in data.get("comments") or []],
            "readiness": latest_readiness(data.get("comments") or []),
            "readiness_comment": latest_readiness_comment(data.get("comments") or []),
            "research": any(label.get("name", "").lower() == RESEARCH_LABEL for label in data.get("labels") or [])}


def signed_in():
    """The login gh is signed in with. RuntimeError when it cannot be read: guessing would drop your own comments, or
    pass on a stranger's."""
    try:
        login = (gh_json("api", "user") or {}).get("login")
    except NetTimeout:  # no answer, not a refusal: the next check starts the card (sync)
        raise
    except (RuntimeError, ValueError) as e:
        raise RuntimeError(f"cannot tell whose comments to pass on: `gh api user` failed: {e}") from None
    if not login:
        raise RuntimeError("cannot tell whose comments to pass on: `gh api user` gave no login")
    return login


def human_comments(t, since):
    """(what the people the card listens to wrote on the task's Issue and on its PR from `since` (the earlier run's
    start) on, oldest first; what anyone else wrote there, as {login: [links]}, "" for a deleted account).
    Issue comments, and the PR's conversation comments, review bodies, and line comments (with their place).
    The card listens to you (signed_in, asked only when there is a comment) and to [comments] from: on a public repo
    anyone can comment, and a comment is an instruction to the agent. task-hub's own comments (they start with
    "<!-- task-hub") and bots' are left out of both. REST, like pr_merged: the first 100 of each kind changed since
    then is plenty for one re-run."""
    def human(c, at):
        user, body = c.get("user") or {}, (c.get("body") or "").strip()
        return bool(at) and at >= since and body \
            and user.get("type") != "Bot" and not (user.get("login") or "").endswith("[bot]")

    def login(c):
        return (c.get("user") or {}).get("login") or ""

    def marked(c):
        return c["body"].strip().startswith("<!-- task-hub")

    def place(c):
        line, first, old = c.get("line"), c.get("start_line"), ""
        if line is None and c.get("original_line") is not None:  # the line changed since: where it was
            line, first, old = c["original_line"], c.get("original_start_line"), " (outdated: an earlier version)"
        span = f"lines {first}-{line}" if first and first != line else f"line {line}" if line else "the whole file"
        return f" on `{c.get('path')}` {span}{old}"

    found = [("Issue comment", c, c.get("created_at"))
             for c in gh_json("api", f"repos/{board()['issues']}/issues/{t['id']}/comments?since={since}&per_page=100")]
    m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", t.get("pr") or "")
    if m:
        pulls = f"repos/{m[1]}/pulls/{m[2]}"
        found += [("PR comment", c, c.get("created_at"))
                  for c in gh_json("api", f"repos/{m[1]}/issues/{m[2]}/comments?since={since}&per_page=100")]
        found += [(f"PR review ({r.get('state', '').lower().replace('_', ' ')})", r, r.get("submitted_at"))
                  for r in gh_json("api", f"{pulls}/reviews?per_page=100") if r.get("state") != "PENDING"]
        found += [("PR line comment" + place(c), c, c.get("created_at"))
                  for c in gh_json("api", f"{pulls}/comments?since={since}&per_page=100")]
    found = sorted((x for x in found if human(x[1], x[2])), key=lambda x: x[2])
    # only task-hub's own reports, as after most runs: nobody to tell apart. A second writer among them forged one
    if all(marked(c) for _, c, _ in found) and len({login(c) for _, c, _ in found}) < 2:
        return [], {}
    heard = {signed_in().lower()} | comments_from(t.get("repo"))
    withheld = {}
    for _, c, _ in found:
        if login(c).lower() not in heard:
            withheld.setdefault(login(c), []).append(c.get("html_url") or "no link")
    return [[kind, login(c), at, c["body"].strip()] for kind, c, at in found
            if login(c).lower() in heard and not marked(c)], withheld


def comments_text(comments):
    """The comments as the agent and the reviewer read them, numbered so a report can answer each."""
    return "\n\n".join(f"## Comment {n}: {kind}, by @{who} at {at}\n\n" + "\n".join(f"> {line}".rstrip()
                                                                                 for line in body.splitlines())
                       for n, (kind, who, at, body) in enumerate(comments, 1))


# ---------- run state on this machine ----------

def load_run(tid):
    """This machine's record of the task's run; {} when there is none. A record a crash or a full disk left cut
    short, or one another task-hub removed meanwhile, counts as none: one bad file must not stop every command."""
    try:
        data = json.loads((RUNS / f"{tid}.json").read_text())
    except (OSError, ValueError):
        return {}
    return {**data, "id": str(tid)} if isinstance(data, dict) else {}  # the id lives in the file name


def with_away(run_, t):
    """run_ (load_run) of a card as GitHub has it (t), with what other machines' comments said of it (AWAY): the PR of
    the newer of the two runs, and until when a run on another machine waits for its agent's usage limit."""
    if t.get("runs_on") is None or not machine_config():
        return run_
    away = read_json(AWAY / f"{t['id']}.json")
    theirs = away.get("ran") and away["ran"] != machine_config()["name"] and away.get("at", "") > str(run_.get("started") or "")
    found = {"pr": away["pr"]} if away.get("pr") and (theirs or not run_.get("pr")) else {}
    if not mine(t):
        # only while the card is on the machine whose run waits: given to another one, it goes on nowhere (let_go)
        until = (away.get("limit_until") or "") if away.get("ran") == t["runs_on"].lower() else ""
        with contextlib.suppress(ValueError, TypeError):  # long over, and still Blocked: the person has to know (tell_waiting)
            if until and (clock() - datetime.datetime.fromisoformat(until)).total_seconds() > REMIND_FIRST:
                until = ""
        found["limit_until"] = until
    return {**run_, **found}


def save_run(t):
    write_atomic(RUNS / f"{t['id']}.json", json.dumps({k: t.get(k, "") for k in RUN_KEYS}, indent=1))


def read_agent_file(path):
    """A file an agent wrote (its report, review or replan): UTF-8, with a BOM or not, or UTF-16 with its BOM, as
    PowerShell 5.1's `>` and Out-File write it on Windows. A byte that is neither becomes U+FFFD, never an error."""
    return agent_text(path.read_bytes())


def agent_file(path):
    """A file an agent wrote in its worktree, as read_agent_file reads it (through shared_read), or None."""
    data = shared_read(path)
    return None if data is None else agent_text(data)


def agent_text(data):
    text = data.decode("utf-16", errors="replace") if data.startswith((b"\xff\xfe", b"\xfe\xff")) \
        else data.decode("utf-8-sig", errors="replace")
    return text.replace("\r\n", "\n")


def write_atomic(path, text):
    """Readers in other processes see the complete old or new file, never a half-written one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / f".{path.name}.{os.getpid()}.tmp"  # the runner, watcher and panes write from different processes
    try:
        temp.write_text(text)
        for attempt in range(50):
            try:
                temp.replace(path)
                break
            except PermissionError:  # Windows: a reader has the file open for a moment
                if not WINDOWS or attempt == 49:
                    raise
                time.sleep(0.02)
    finally:
        temp.unlink(missing_ok=True)


def launch_lock(tid):
    """Held by the one process starting this task's run: `task start` and the watch can both see the card Ready.
    Yields False while another process holds it. The system lets go of it when its holder exits or is killed."""
    return file_lock(RUNS / f"{tid}.lock")


@contextlib.contextmanager
def file_lock(path, wait=False):
    """An OS file lock on path (POSIX flock, Windows msvcrt.locking); yields False when another process holds it,
    else the open file: a child given its descriptor (pass_fds) holds the lock on, until it ends too.
    wait: wait for it (on Windows at most about 10 seconds) instead of giving up at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        try:
            if WINDOWS:
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield f


def set_stage(t, stage):
    t["stage"] = stage
    save_run(t)


def record_run(record, say=None):
    """Append one run's outcome to METRICS."""
    append_jsonl(METRICS, record, say)


def append_jsonl(path, record, say=None):
    """A failure to note something must never cost the run or the command itself."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as e:
        if say:
            say(f"== could not write {home(path)}: {e}")


def seconds_since(stamp):
    started = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    return (datetime.datetime.now(datetime.timezone.utc) - started).total_seconds()


def age(stamp):
    """Seconds since stamp, or None when it is no time as now() writes it (a file edited by hand, or damaged)."""
    try:
        return seconds_since(stamp)
    except (TypeError, ValueError):
        return None


class NoPs(RuntimeError):
    """ps cannot be run, so nobody can tell whether a process still goes on. Never to be taken for "it ended": a caller
    would block the card of a live run, or start a second one in its worktree."""


def ps_command(pid):
    """The command line of the process as ps gives it, "" when there is none (POSIX)."""
    try:
        r = run("ps", "-p", pid, "-o", "command=")
    except (FileNotFoundError, PermissionError) as e:
        raise NoPs(f"cannot tell whether a run still goes on: ps cannot be run ({e.strerror})") from None
    return r.stdout if r.returncode == 0 else ""


def alive(t):
    """Whether the task's run on this machine goes on. NoPs when that cannot be told."""
    if t.get("held"):
        return False  # not started yet: another machine may still work on the card (claim_run)
    if not t.get("pid"):
        if not t.get("started"):
            return False  # no run of this task on this machine
        # launched (or resumed, relaunch) but `_run` has not recorded itself yet; give it two minutes
        since = age(t.get("resumed_at") or t["started"])
        return since is not None and since < 120  # None: a damaged record, of no run that is on its way
    # this task's own run (or its conflict fix, `_fix <id> <base>`): pids are handed out again (soon on Windows; and
    # the run files outlive a restart), to another task's run too, and an agent's prompt can say _run
    own = rf"\s_(run\s+{t['id']}|fix\s+{t['id']}\s+\S+)\s*$"
    if WINDOWS:
        return bool(re.search(own, windows_command_line(int(t["pid"]))))
    return bool(re.search(own, ps_command(t["pid"])))


def windows_command_line(pid):
    """The command line of a running process on Windows, which has no ps; "" when there is none.
    Asked of the system directly: a PowerShell per card would cost a second on every sync."""
    import ctypes
    from ctypes import wintypes

    class UnicodeString(ctypes.Structure):
        _fields_ = [("length", wintypes.USHORT), ("maximum", wintypes.USHORT), ("buffer", ctypes.c_void_p)]

    kernel32, ntdll = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                ctypes.POINTER(wintypes.ULONG)]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        code, size = wintypes.DWORD(), wintypes.ULONG()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return ""
        ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(size))  # ProcessCommandLineInformation
        buf = ctypes.create_string_buffer(size.value)
        if not size.value or ntdll.NtQueryInformationProcess(handle, 60, buf, size, ctypes.byref(size)) != 0:
            return ""
        s = UnicodeString.from_buffer(buf)
        return ctypes.wstring_at(s.buffer, s.length // 2)
    finally:
        kernel32.CloseHandle(handle)


def slow_threshold(agent):
    """How long a run of this agent may take before it counts as slow, and its usual time (None: too few runs)."""
    seconds = []
    # errors="replace": sync runs every minute and may read a line that is still being written
    for line in (METRICS.read_text(errors="replace").splitlines() if METRICS.exists() else []):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("agent") == agent and r.get("blocked_by") not in AGENT_NEVER_RAN:
            seconds.append(r.get("seconds") or 0)
    usual = median(seconds) if len(seconds) >= SLOW_MIN_RUNS else None
    limit = SLOW_DEFAULT if usual is None else max(SLOW_TIMES * usual, SLOW_FLOOR)
    if os.environ.get("TASK_SLOW_SECONDS"):  # tests: a live run can be slow within seconds
        limit = int(os.environ["TASK_SLOW_SECONDS"])
    return limit, usual


def event_lines_of(text):
    """The lines of EVENTS, split at \\n only: json.dumps leaves U+2028, U+2029 and U+0085 in a title as they are,
    and str.splitlines() would break a line there. A last line still being written is left out."""
    return text[:text.rfind("\n") + 1].split("\n")[:-1]


def read_event(line):
    """The event on a line of EVENTS, or None for a line that is none: cut short by a crash, or without the id and the
    name that emit() gives every event. A digest that is no dict is left out of it, and the event counts without."""
    try:
        e = json.loads(line)
    except ValueError:
        return None
    if not isinstance(e, dict) or not isinstance(e.get("id"), (str, int)) or not isinstance(e.get("event"), str) \
            or not e["event"]:
        return None
    if not isinstance(e.get("digest", {}), dict):
        del e["digest"]
    return e


def events_named(name):
    """The events called `name` in EVENTS, oldest first."""
    return [e for e in all_events() if e["event"] == name]


def doing(t):
    """What the agent of a live run is at, from the end of its log: the tool of its newest step, or, while that is a
    subagent's work, the subagent's; and how long ago the log last moved. "" without a step. Names only, never a
    command: this goes into notifications and to the phone, and a command may hold a key."""
    log = LOGS / f"{t['id']}.log"
    try:
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 64 * 1024))
            lines = f.read().decode(errors="replace").splitlines()
        quiet = time.time() - log.stat().st_mtime
    except OSError:
        return ""
    # tool_step's form only: the agent's own text may begin with "· " too
    step = next(filter(None, (re.match(r"( *)· ([\w.-]{1,60})(?::|$)", line) for line in reversed(lines))), None)
    if not step:
        return ""
    return ("waits for its subagent, whose last step was " if step[1] else "its last step was ") \
        + f"{step[2]}, {waited(quiet)} ago"


def check_slow(t):
    """Emit `slow` for a live run that takes longer than usual, and again (`again`: how many came before) each time it
    has become twice as long, with what its agent does; the human decides whether to stop it.

    What was told is read from EVENTS, never written to RUNS: the run's own `_run` process writes that file.
    Returns the event's lines when it emitted one.
    """
    elapsed = age(t.get("started"))
    if elapsed is None:
        return ""
    agent = load_run(t["id"]).get("agent") or t.get("agent") or config()["runner"]["agent"]
    limit, usual = slow_threshold(agent)
    if elapsed < limit:
        return ""
    told = [e for e in events_named("slow") if e.get("id") == t["id"] and e.get("time", "") >= t["started"]]
    if told:
        ago = event_age(told[-1]) or 0
        if ago < max(SLOW_AGAIN, elapsed - ago):  # elapsed - ago: how long it had run at the last one
            return ""
    reason = f"running {round(elapsed / 60)} min, " + (f"usually {round(usual / 60)} min for {agent}" if usual is not None
                                                       else f"no usual time for {agent} yet (under {SLOW_MIN_RUNS} "
                                                            f"finished runs, so {SLOW_DEFAULT // 60} min)")
    now_ = doing(t)
    emit(t, "slow", reason=reason, digest={"doing": now_} if now_ else None, again=len(told))
    return reason + (f"; doing: {now_}" if now_ else "")


# ---------- what waits for a person, or for nobody ----------

def event_age(e):
    """Seconds since the event, or None when its time does not read (a line edited by hand)."""
    return age(e.get("time"))


def event_digest(e):
    return e["digest"] if isinstance(e.get("digest"), dict) else {}


def since_status(t, events):
    """The event that brought the card to the column it is in, and the card's events after it; None and all of its events
    when this machine did not bring it there. By the place in the file, not the time: two events may share a second."""
    mine = [e for e in events if e.get("id") == t["id"]]
    at = next((n for n in reversed(range(len(mine))) if mine[n]["event"] in StatusLifecycle.all), None)
    return (None, mine) if at is None or mine[at]["event"] != t["status"] else (mine[at], mine[at + 1:])


def tell_waiting(t, pull, events, lost=False):
    """The events about a card that waits for a person: its PR's checks first, then the reminder, which names them.
    pull: the merge watch's own REST read of its PR, or None. events: all_events(), read once for the whole check.
    lost: this check of the card ended in an error."""
    lines, came = [], since_status(t, events)[0]
    for due in (checks_due(t, pull, events), lambda now_: reminder_due(t, pull, now_, lost)):
        if not due(events):
            continue
        with file_lock(TELL_LOCK, wait=True):  # another task-hub on this machine may have told it since that read
            events = all_events()
            if since_status(t, events)[0] != came:  # it was moved on meanwhile (`task send-back`)
                return lines
            if found := due(events):
                event, fields = found
                emit(t, event, **fields)
                if fields.get("reason"):
                    lines.append(f"{event.split()[0]}: task {t['id']} {fields['reason']}")
                    events = all_events()  # the reminder reads what was just told of the checks
    return lines


def reminder_due(t, pull, events, lost=False):
    """("reminder", its fields) for a card that has waited for a person since REMIND_FIRST ago, then every REMIND_AGAIN,
    with what it waits for; None when none is due, or when its wait is not known here (as in decide_lines)."""
    came, since = since_status(t, events)
    wait = event_age(came) if came else None
    # told: when this machine heard of what happened on another one, maybe hours later after a sleep
    if wait is None or wait < REMIND_FIRST or came.get("told") and (event_age({"time": came["told"]}) or 0) < REMIND_FIRST:
        return None
    # red checks told a moment ago are a word to the same person about the same card
    if any(e["event"] == name and (event_age(e) or 0) < quiet for e in since
           for name, quiet in (("reminder", REMIND_AGAIN), ("checks failed", REMIND_FIRST))):
        return None
    d, pr, tid = event_digest(came), t.get("pr") or came.get("pr") or "", t["id"]
    if t["status"] == BLOCKED:
        question = next((event_digest(e).get("question") for e in reversed(since) if e["event"] == "replan"), "")
        reason = str(came.get("reason") or d.get("reason") or "")
        what = str(question or next_step(reason) or reason or f"`task show {tid} --digest` says why it stopped")
    elif not pr:
        what = f"read its report, then `task done {tid}` or send it back"
    elif pull and pull.get("state") == "closed":
        what = f"its PR was closed without a merge: `task done {tid}` or send it back"
    elif red := failed_checks(t, events):
        what = f"its checks are red ({red.get('checks')}): send it back with what to fix, or run them again"
    elif lost:
        what = "task-hub cannot follow its PR: `task` says why under github_errors"
    elif pull and pull.get("mergeable_state") == "dirty":
        what = "its PR conflicts with its base: have that resolved before you merge it"
    else:
        what = "read the result, then merge it or send it back" + (f" (review: {d['verdict']})" if d.get("verdict") else "")
    return "reminder", {"reason": f"waiting for you {waited(wait)}: {clip(what, DIGEST_TEXT)}", "pr": pr,
                        "digest": {k: d[k] for k in ("choices", "check") if d.get(k)}}


CHECKS_READ = {}  # {PR: when this process last read its checks (time.monotonic)}


def checks_due(t, pull, events):
    """A function of all_events() that gives ("checks failed", its fields), once per commit, when the checks of an In
    review PR are red: the run ended, and its review with it, before they did, so nobody would learn of it;
    ("checks passed", ...) once they are green after that; else None. A queued PR is the merge queue's. pull says for
    nothing whether all is green; only while it is not, `gh pr checks` is asked here, every CHECKS_EVERY."""
    nothing = lambda _events: None
    sha = ((pull or {}).get("head") or {}).get("sha") or ""
    if t["status"] != IN_REVIEW or not sha or pull.get("state") == "closed":
        return nothing
    passed = lambda now_: ("checks passed", {"pr": t["pr"], "sha": sha}) if failed_checks(t, now_) else None
    if pull.get("mergeable_state") in ("clean", "has_hooks"):
        return passed
    read = CHECKS_READ.get(t["pr"])
    if read is not None and time.monotonic() - read < CHECKS_EVERY:
        return nothing
    CHECKS_READ[t["pr"]] = time.monotonic()
    checks = pr_checks(t["pr"], False)
    named = lambda bucket, says: [f"{c.get('name')} {says}" for c in checks if c.get("bucket") == bucket]
    red, pending = named("fail", "failed") + named("cancel", "was cancelled"), named("pending", "has not ended")
    came = since_status(t, events)[0]
    if pending and (not red or came and (event_age(came) or 0) < CHECKS_PENDING):
        return nothing  # the rest may still fail: one word about all of them
    if not red:
        return passed if checks else nothing
    what = clip(", ".join(red + pending), DIGEST_ITEM)
    fields = {"pr": t["pr"], "sha": sha, "checks": what,
              "reason": f"{what} on {sha[:7]} after the run ended; nobody is on it: `task send-back {t['id']}` with what "
                        "to fix, or run them again"}
    return lambda now_: None if (failed_checks(t, now_) or {}).get("sha") == sha else ("checks failed", fields)


def failed_checks(t, events):
    """The card's `checks failed` event that still holds: none came after it that says they passed, and the card has
    not left its column since (all of its events, when this machine did not bring it there). None without one."""
    last = next((e for e in reversed(since_status(t, events)[1]) if e["event"] in ("checks failed", "checks passed")), {})
    return last if last.get("event") == "checks failed" else None


# ---------- displays: where you watch the runs ----------

def herdr(*args):
    return run("herdr", *args)


def herdr_available():
    if os.environ.get("TASK_HERDR") == "0" or not shutil.which("herdr"):
        return False
    return "status: running" in herdr("status", "server").stdout


def herdr_json(*args):
    r = herdr(*args)
    try:
        return json.loads(r.stdout)["result"] if r.returncode == 0 else None
    except (ValueError, KeyError):
        return None


def remember_where_asked(t, keep=False):
    """When a task is registered or started inside a display (/task, /chief in an agent's pane), note that place for its
    tab. keep: a start does not replace the place the task was registered in, only one that display_for found."""
    noted = read_asked(t)
    if keep and noted and not noted.get("found"):  # a broken file is no workspace to keep
        return
    asked = next(filter(None, (d.here() for d in DISPLAYS)), None)
    if asked and noted.get("found"):
        close_display(load_run(t["id"]))  # the last run's tab: only the record that goes now leads to its server
    if asked:  # written whole or not at all: a cut-off write must not leave an empty file behind (#47)
        write_atomic(ASKED / f"{t['id']}.json", json.dumps(asked))


def read_asked(t):
    """The task's asked/<id>.json as {"workspace", "label"} (remember_where_asked), or {} when there is none. One with
    no `display` is herdr's (display_named).
    A file that is empty, cut short, or of another shape counts as none and is removed: one bad file must not
    block every start of the card (#47)."""
    f = ASKED / f"{t['id']}.json"
    try:
        data = json.loads(f.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and all(isinstance(data.get(k), str) for k in ("workspace", "label")):
        return data
    with contextlib.suppress(OSError):  # Windows: a pane may have it open for a moment
        f.unlink(missing_ok=True)
    return {}


def task_workspace(t):
    """The workspace for this task's tab: where it was asked for, else one with a pane in a checkout of its repo.

    "" when there is none: the task then gets a workspace of its own.
    """
    workspaces = {w["workspace_id"]: w for w in (herdr_json("workspace", "list") or {}).get("workspaces", [])}
    asked = read_asked(t)
    if asked.get("workspace") in workspaces and workspaces[asked["workspace"]]["label"] == asked.get("label"):
        return asked["workspace"]
    checked = set()
    for pane in (herdr_json("pane", "list") or {}).get("panes", []):
        cwd = pane.get("cwd") or ""
        if not cwd or cwd in checked or Path(cwd).resolve().is_relative_to(DATA.resolve()):  # not task-hub's own clones
            continue
        checked.add(cwd)
        url = run("git", "-C", cwd, "remote", "get-url", "origin").stdout.strip()
        if re.search(rf"github\.com[:/]{re.escape(t['repo'])}(\.git)?/?$", url, re.I) and pane["workspace_id"] in workspaces:
            return pane["workspace_id"]
    return ""


class Display:
    """Where you watch the runs: the program a run's tab is opened in. herdr and Rex are two; another is another class
    with the same methods, in DISPLAYS. The run flow (start_run, run_task, cleanup, sync) only calls these and names
    none. (docs/architecture/designs/rex-migration.md)"""

    name = ""  # in runs/<id>.json and asked/<id>.json as `display`
    scrub = ()  # what it sets in its panes that no run or agent gets, in this display or another (run_env)
    stays_in_review = False  # whether the run's place stays open at In review, until the card is Done or runs again

    def here(self):
        """The asked/<id>.json record of the place this process runs in, or None when that is not in this display."""
        raise NotImplementedError

    def anywhere(self):
        """A record like here()'s for a card asked for in no display (on a phone, by a trigger, on GitHub, or approved
        on the board), or None: the next display is asked, and at last herdr, which finds a place itself."""
        return None

    def available(self, t, asked):
        """Whether t's tab can be opened now. asked: the task's record (read_asked), {} when there is none."""
        raise NotImplementedError

    def open(self, t, asked, cwd, cmd):
        """Open a place for the task's run and put its ids in t["tab"] and t["workspace"]. Returns what starts cmd in
        it (start_run calls it once the run record is saved), or None when the run goes in the background. With no
        ids in t, nothing was opened."""
        raise NotImplementedError

    def close(self, t, asked):
        """Close the place `open` made for t, only if it is still this task's: ids get reused."""
        raise NotImplementedError

    def told(self, t, asked, e):
        """Whether this display itself has just notified the person of the event e of t's run: notify then does not."""
        return False

    def where(self, t):
        """The place of t's run, in words."""
        return f"{self.name} tab {t['tab']}" if t["tab"] else f"{self.name} workspace {t['workspace']}"


class HerdrDisplay(Display):
    """The run itself goes in the tab, so closing the tab ends it."""

    name = "herdr"

    def here(self):
        """Only HERDR_WORKSPACE_ID counts: outside herdr, `herdr pane current` answers with whatever pane has the focus.
        The label is kept too, because herdr can hand the same id to another workspace after a restart."""
        ws = os.environ.get("HERDR_WORKSPACE_ID", "") if os.environ.get("HERDR_ENV") == "1" else ""
        info = herdr_json("workspace", "get", ws) if ws and herdr_available() else None
        return {"workspace": ws, "label": info["workspace"]["label"]} if info else None

    def available(self, t, asked):
        return herdr_available()

    def open(self, t, asked, cwd, cmd):
        home_ws = task_workspace(t)
        if home_ws:  # a tab next to where you work on this repo
            r = herdr("tab", "create", "--workspace", home_ws, "--cwd", cwd, "--label",
                      f"#{t['id']} {t['title']}"[:40], "--no-focus")
        else:
            r = herdr("workspace", "create", "--cwd", cwd, "--label",
                      f"task {t['id']} · {t['repo'].split('/')[-1]}: {t['title']}"[:60], "--no-focus")
        if r.returncode != 0:
            raise RuntimeError(f"herdr could not open a {'tab' if home_ws else 'workspace'}: {r.stderr.strip()[-200:]}")
        res = json.loads(r.stdout)["result"]
        t["workspace"] = res["root_pane"]["workspace_id"]
        t["tab"] = res["tab"]["tab_id"] if home_ws else ""
        return lambda: self.start(t, res["root_pane"]["pane_id"], cmd)

    def start(self, t, pane, cmd):
        """Type cmd into the pane through a launcher, and see that it began."""
        # the pane's shell starts with the herdr server's environment, not ours: a small launcher
        # carries over what the run depends on (config/data under HOME, agents on PATH, settings, [runner] pass_env)
        names = ("HOME", "PATH", *pass_env())
        keep = {k: v for k, v in run_env().items()
                if k in names or k.startswith(("TASK_", "GIT_AUTHOR_", "GIT_COMMITTER_"))}
        launcher = DATA / "run" / f"{t['id']}.sh"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.touch(mode=0o600)
        launcher.chmod(0o600)  # it may hold API keys
        # it may hold API keys: gone once read. Already gone: task-hub gave up on this start, so it must not run
        launcher.write_text("#!/bin/sh\nrm " + shlex.quote(str(launcher)) + " || exit 1\n"
                            # the herdr server may have been started in another display's pane
                            f"unset {' '.join(scrubbed())}\n"
                            "exec " + shlex.join(["env", *(f"{k}={v}" for k, v in keep.items()), *cmd]) + "\n")
        herdr("pane", "run", pane, shlex.join(["sh", str(launcher)]))
        # the run has begun once the launcher removed itself: a file, not the pane's screen, where a redraw or a
        # flood of output can hide the run's first line (#43). A brand-new shell can swallow the Enter while it is
        # still starting up: one more Enter, then give up
        for retry in (False, True):
            if retry:
                herdr("pane", "send-keys", pane, "enter")
            end = time.time() + HERDR_START_SECONDS
            while launcher.exists() and time.time() < end:
                time.sleep(0.2)
            if not launcher.exists():
                break
        else:
            # whoever removes the launcher first decides: the run, which then goes on, or this, after which it never can
            with contextlib.suppress(FileNotFoundError):
                launcher.unlink()
                raise RuntimeError(f"the run did not start in {self.where(t)}")

    def close(self, t, asked):
        """The task's tab, or its own workspace. Only if it still carries this task's label."""
        if not herdr_available():
            return
        if t.get("tab"):
            info = herdr_json("tab", "get", t["tab"])
            if info and info["tab"]["label"].startswith(f"#{t['id']} "):
                herdr("tab", "close", t["tab"])
        else:
            info = herdr_json("workspace", "get", t["workspace"])
            if info and info["workspace"]["label"].startswith(f"task {t['id']} "):
                herdr("workspace", "close", t["workspace"])


class RexDisplay(Display):
    """The run goes in the background, and the tab only follows its log (`task _view`), which tells Rex the card's
    state: closing the tab, or restarting the Rex server, leaves the run going. Whatever fails here costs the tab,
    never the run."""

    name = "rex"
    stays_in_review = True  # Rex takes its mark and its notification back once the tab closes
    scrub = ("REX_BLOCK", "REX_SESSION", "OSC7577_TOKEN")  # with these an agent could act as the pane's own program

    def on(self):
        return os.environ.get("TASK_REX") != "0" and not WINDOWS  # Rex on Windows is untried

    def rex(self, program, server, *args):
        """Rex's answer as (JSON or None, why there is none). Every call goes through here: it never starts a server
        that is not running (launchd's watch would, right after login), and one that hangs does not hold up the watch.
        server: always named but for `whoami`. Rex goes to its default server when REX_SERVER does not answer."""
        try:
            r = run(program, "--autostart=false", "--timeout", "5s", *(["-S", server] if server else []), *args,
                    timeout=REX_SECONDS)
        except (RuntimeError, OSError) as e:  # too slow, or no such program
            return None, " ".join(str(e).split())[-200:]
        if r.returncode != 0:
            return None, " ".join(r.stderr.split()).removeprefix("Error: ")[:200] or f"it exited {r.returncode}"
        try:
            return json.loads(r.stdout), ""
        except ValueError:
            return None, "its answer was not JSON"

    def session(self, asked):
        """The recorded session as Rex has it now, or None and why."""
        found, why = self.rex(asked["bin"], asked["server"], "ls", "--json")
        try:
            return next(s for s in found["sessions"] if s["session_id"] == asked["workspace"]), ""
        except (TypeError, KeyError, StopIteration):
            return None, why or f"its session \"{asked['label']}\" is gone"

    def here(self):
        """REX_BIN_DIR, not PATH: Rex is not on it, and the watch that opens the tab has neither."""
        folder = os.environ.get("REX_BIN_DIR")
        program = shutil.which("rex", path=folder) if folder and os.environ.get("REX_BLOCK") and self.on() else None
        if not program:
            return None
        me, _ = self.rex(program, "", "whoami", "--json")
        if not isinstance(me, dict) or not (me.get("session_id") and me.get("endpoint")):
            return None
        asked = {"display": self.name, "workspace": me["session_id"], "label": "", "bin": program,
                 "server": me["endpoint"]}
        session, _ = self.session(asked)  # whoami has no name of the session
        return {**asked, "label": session.get("label") or ""} if session else None

    def anywhere(self):
        """The session Rex.app has open, or else Rex's first. No Rex, or none running, is no failure: nobody asked for
        a tab there, so nothing is said."""
        program = shutil.which("rex", path=os.environ.get("REX_BIN_DIR") or str(REX_BIN)) if self.on() else None
        me, _ = self.rex(program, "", "whoami", "--json") if program else (None, "")
        with contextlib.suppress(TypeError, KeyError, AttributeError, ValueError):  # no answer, no session, another shape
            server = me["endpoint"]
            sessions = self.rex(program, server, "ls", "--json")[0]["sessions"]
            clients, _ = self.rex(program, server, "client", "ls", "--json")
            shown = {s for c in (clients or {}).get("clients") or [] if c.get("connection_state") == "connected"
                     and (c.get("info") or {}).get("kind") == "app" for s in c.get("session_ids") or []}
            session = min(sessions, key=lambda s: s["session_id"] not in shown)
            found = {"display": self.name, "workspace": session["session_id"], "label": session.get("label") or "",
                     "bin": program, "server": server}
            return found if all(isinstance(v, str) for v in found.values()) else None  # as read_asked wants it
        return None

    def known(self, asked):
        """Whether asked is a whole record of here(): the file may be of another display, or edited."""
        return asked.get("display") == self.name and all(isinstance(asked.get(k), str) for k in ("bin", "server"))

    def available(self, t, asked):
        if not self.on():
            return False
        if not self.known(asked):
            why = "the record of its session is broken"
        else:
            session, why = self.session(asked)
            if session:
                return True
        self.warn(t, why)
        return False

    def warn(self, t, why):
        print(f"warning: task {t['id']}: no tab in Rex, so it runs in the background only (`task log {t['id']}`): {why}",
              file=sys.stderr, flush=True)

    def open(self, t, asked, cwd, cmd):
        """--keep-open: `task _view` ends at In review, and its `done` stays with the tab."""
        made, why = self.rex(asked["bin"], asked["server"], "window", "new", "-s", asked["workspace"],
                             f"#{t['id']} {t['title']}"[:40], "--focus=false", "--shell=none", "--keep-open", "-c", cwd,
                             "--json", "--", sys.executable, str(BIN), "_view", t["id"])
        try:
            t["tab"], t["workspace"] = made["block_ids"][0], asked["workspace"]
        except (TypeError, KeyError, IndexError):
            self.warn(t, why or "its answer named no tab")

    def close(self, t, asked):
        """Only the block `open` made, and only while its window still carries this task's label."""
        if not (self.on() and self.known(asked) and t.get("tab")):
            return
        found, _ = self.rex(asked["bin"], asked["server"], "session", "inspect", t["workspace"], "--json")
        with contextlib.suppress(TypeError, KeyError, AttributeError):  # no answer, or of another shape: the tab stays
            for window in found["windows"]:
                if window["label"].startswith(f"#{t['id']} ") and any(
                        b["block_id"] == t["tab"] for layer in window["layers"] for b in layer["blocks"]):
                    self.rex(asked["bin"], asked["server"], "block", "close", t["tab"])

    def told(self, t, asked, e):
        """Rex.app shows a notification of its own for a tab's `blocked` or `done` (`task _view`). Asked of Rex, never
        assumed: the app is connected on a Mac, and Rex has the state of this very event from the tab. The view
        reports a moment after the event is written, so it is waited for, briefly. A second Blocked in a row changes
        no state, so Rex shows nothing for it: what it has is then older than the event. Not for Done, which the view
        reports as `done` too: the tab closes right after it, and Rex takes its notification back."""
        if e["event"] not in (BLOCKED, IN_REVIEW) or not (self.on() and self.known(asked) and t.get("tab")):
            return False
        state = VIEW_STATES[e["event"]]
        at = lambda stamp: datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", stamp).replace("Z", "+00:00"))  # seconds
        end = time.monotonic() + REX_TOLD_SECONDS
        with contextlib.suppress(TypeError, KeyError, AttributeError, ValueError):  # no answer, or of another shape
            clients, _ = self.rex(asked["bin"], asked["server"], "client", "ls", "--json")
            apps = [c for c in clients["clients"] if (c.get("info") or {}).get("kind") == "app"]
            if not any(c["info"].get("platform") == "macos" and c.get("connection_state") == "connected" for c in apps):
                return False
            while True:
                said, _ = self.rex(asked["bin"], asked["server"], "block", "call", "-b", t["tab"], "program_status")
                if any(r.get("app") == VIEW_APP and r["state"] == state and at(r["updated_at"]) >= at(e["time"])
                       for r in said["records"]):
                    return True
                if time.monotonic() >= end:
                    break
                time.sleep(0.1)
        return False

    def where(self, t):
        return f"rex tab \"#{t['id']}\" ({home(t['log'])})"


DISPLAYS = (HerdrDisplay(), RexDisplay())  # in the order they are asked `here`: you look at herdr when it runs in Rex


def scrubbed():
    return [name for d in DISPLAYS for name in d.scrub]


def run_env(**more):
    """The environment for a run or an agent: this one without what marks a display's pane (Display.scrub)."""
    return {**{k: v for k, v in os.environ.items() if k not in scrubbed()}, **more}


def display_named(name):
    """The display of a record's `display`, or None for one this task-hub does not know. A record without a name is
    herdr's: it was the only one when the name was not written."""
    return next((d for d in DISPLAYS if d.name == (name or HerdrDisplay.name)), None)


def display_for(t):
    """The display to open the task's run in: the one it was asked for in, or, when that was noted nowhere, the first
    with a place for it (Display.anywhere), then herdr. None when it cannot be used now: the run then goes in the
    background. A place found here is noted as `found`, for close_display, and looked for again at the next start."""
    asked = read_asked(t)
    if not asked or asked.get("found"):
        asked = next(filter(None, (d.anywhere() for d in DISPLAYS)), {})
        if asked:
            write_atomic(ASKED / f"{t['id']}.json", json.dumps({**asked, "found": True}))
            return display_named(asked["display"])
    display = display_named(asked.get("display"))
    return display if display and display.available(t, asked) else None


def close_display(t):
    """Close what t's run was opened in (t: its run record), if anything."""
    if t.get("tab") or t.get("workspace"):
        display = display_named(t.get("display"))
        if display:
            display.close(t, read_asked(t))


def told_in_display(e):
    """Whether the display of the event's run has notified the person of it itself (Display.told)."""
    t = load_run(e.get("id")) if not e.get("machine") else {}  # not another machine's run
    display = display_named(t.get("display")) if t.get("tab") else None
    return bool(display and display.told(t, read_asked(t), e))


def run_place(t):
    """Where to watch the run just started: its tab or workspace, else its log."""
    return display_named(t["display"]).where(t) if t["workspace"] else home(t["log"])


# ---------- starting a run ----------

def clone_dir(repo):
    return DATA / "repos" / repo


def ensure_clone(repo):
    if sandbox_mode() == "off":
        refuse_after_user()
    d = clone_dir(repo)
    if not (d / ".git").exists():
        url = os.environ.get("TASK_CLONE_URL")  # tests: a local bare repo, e.g. file:///tmp/{repo}.git
        if sandbox_mode() != "off":  # the agent's user makes it, and signs in with its own gh (docs/sandbox.md)
            run(*as_agent(["mkdir", "-p", "--", d.parent]), check=True)
            run(*as_agent(["git", "clone", "-q", url.format(repo=repo) if url else f"https://github.com/{repo}.git",
                           d], cwd=d.parent), check=True, timeout=git_wait(["clone"]))
        elif url:
            d.parent.mkdir(parents=True, exist_ok=True)
            run("git", "clone", "-q", url.format(repo=repo), d, check=True, timeout=git_wait(["clone"]))
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            # HTTPS authenticated by gh, set on this clone only: works without SSH keys and
            # leaves the user's global git config alone
            run("git", "clone", "-q", "-c", "credential.helper=", "-c", f"credential.helper=!{GH} auth git-credential",
                f"https://github.com/{repo}.git", d, check=True, timeout=git_wait(["clone"]))
    if sys.platform == "darwin" and git_shared(d, "config", "--get", "core.precomposeunicode").stdout.strip() != "false":
        # git on macOS reads the names on disk as NFC (git clone sets this): a file the repo tracks under its NFD name
        # then looks untracked, and `add -A` adds it once more under its NFC name. Set on every clone, old ones too
        git_config(d, "config", "core.precomposeunicode", "false", check=True)
    git_shared(d, "fetch", "-q", "--prune", "origin", check=True)
    git_shared(d, "remote", "set-head", "origin", "--auto")
    return d


def stage_all(t, wt):
    """git add -A in a worktree; the paths left out again (lld.md, Unicode names on macOS). macOS takes a name in NFC
    and the same name in NFD as one file, so a new path that differs from one the index already has only in that
    form is never a file the agent made: it is that file again (precomposeunicode on, or a file deleted and made anew
    under the other form). It is taken out of the index; the tracked name keeps the file's content.
    New since the PR left its base, so a double the agent committed itself goes too; then new since HEAD, for a file
    the PR itself adds, whose first name only HEAD has."""
    git_shared(wt, "add", "-A", check=True)
    if sys.platform != "darwin":
        return []
    raw = ("-c", "core.precomposeunicode=false")  # names as the index has them, and argv not turned into NFC
    left_out = []
    for since in dict.fromkeys((fork_point(t, wt), "HEAD")):
        added = [p for p in git_shared(wt, *raw, "diff", "--cached", "--name-only", "--diff-filter=A", "--no-renames",
                                       "-z", since, "--").stdout.split("\0") if p and not p.isascii()]
        if not added:
            continue
        new = set(added)
        tracked = {unicodedata.normalize("NFC", p) for p in git_shared(wt, *raw, "ls-files", "-z").stdout.split("\0")
                   if p and not p.isascii() and p not in new}
        twins = [p for p in added if unicodedata.normalize("NFC", p) in tracked]
        if twins:
            git_shared(wt, *raw, "update-index", "--force-remove", "--", *twins, check=True)
            left_out += twins
    return left_out


def check_base(base):
    """Why a Base branch value is unusable, or "" when it is fine."""
    if base.startswith("origin/"):
        return f"Base branch is a branch name without origin/, e.g. {base[len('origin/'):]}"
    if base == "HEAD" or run("git", "check-ref-format", f"refs/heads/{base}").returncode != 0:
        return f"Base branch {base!r} is not a valid branch name"
    return ""


def base_ref(t, git_dir):
    """What the task branches from and its PR goes into: the card's Base branch, else the default branch."""
    if t.get("base"):
        return f"origin/{t['base']}"
    return git_shared(git_dir, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").stdout.strip() \
        or "origin/main"


def fork_point(t, wt):
    """The commit where the branch left its base: what the whole PR is compared with."""
    return git_shared(wt, "merge-base", base_ref(t, wt), "HEAD").stdout.strip() or "HEAD"


def exclude_file(wt):
    exclude = Path(git_shared(wt, "rev-parse", "--git-common-dir").stdout.strip())
    return (exclude if exclude.is_absolute() else wt / exclude) / "info" / "exclude"


def ensure_internal_excludes(wt, extra=()):
    exclude = exclude_file(wt)
    existing_exclude = (shared_read(exclude) or b"").decode(errors="replace")
    missing_excludes = [name for name in [*NEVER_COMMIT, *extra] if name not in existing_exclude.splitlines()]
    if missing_excludes:
        shared_write(exclude, existing_exclude + "\n" + "\n".join(missing_excludes) + "\n")


def env_files(repo):
    """(source, destination in the worktree) for each file [env] in the config copies into this repo's worktrees.

    An entry is "source" (lands at the worktree root under its own name) or "source -> path/in/worktree".
    """
    c = config()
    value = c.get("env", repo, fallback="") if c.has_section("env") else ""  # keys are matched without regard to case
    pairs = []
    for entry in (e.strip() for e in value.split(",")):
        if entry:
            src, _, dest = (s.strip() for s in entry.partition("->"))
            pairs.append((Path(src).expanduser(), dest or Path(src).name))
    return pairs


def copy_env_files(t, wt):
    """Copy, never link: the agent may change its copy, not your checkout's. Never committed."""
    copies = {}
    for src, dest in env_files(t["repo"]):
        if not src.is_file():
            raise RuntimeError(f"env file {src} for {t['repo']} is missing; fix [env] in {home(CONFIG)}")
        target = (wt / dest).resolve()
        if Path(dest).is_absolute() or not target.is_relative_to(wt.resolve()) or target == wt.resolve():
            raise RuntimeError(f"env destination {dest} is outside the worktree; fix [env] in {home(CONFIG)}")
        # the path as git spells it: ./voice/.env, voice//.env and voice\.env (Windows) are all voice/.env, and an
        # exclude line spelled any other way matches nothing, so the secret would be committed
        rel = target.relative_to(wt.resolve()).as_posix()
        if rel in copies:
            raise RuntimeError(f"env destination {dest} is given twice; fix [env] in {home(CONFIG)}")
        copies[rel] = src
        if git_shared(wt, "ls-files", "--error-unmatch", rel).returncode == 0:
            raise RuntimeError(f"env file {rel} is tracked in {t['repo']}; copying it would change the PR")
    for rel, src in copies.items():
        if sandbox_mode() != "off":  # written by the agent's user: a link it left there leads nowhere of yours
            shared_write(wt / rel, src.read_bytes())
            continue
        (wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (wt / rel).unlink(missing_ok=True)  # an earlier run's copy of a read-only file cannot be written over
        shutil.copy2(src, wt / rel)
    # anchored: this path only; a wildcard character in a file name is matched as itself
    ensure_internal_excludes(wt, ["/" + re.sub(r"([*?\[\\])", r"\\\1", rel) for rel in copies])


def split_rules(text):
    """`Bash(npm test *), WebFetch` -> the two rules: commas inside parentheses stay in their rule."""
    rules, depth, current = [], 0, ""
    for ch in text:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth <= 0:
            rules.append(current)
            current = ""
        else:
            current += ch
    return [r.strip().strip("`").strip() for r in [*rules, current] if r.strip().strip("`").strip()]


def goal_rules(body):
    """The Goal's "Rules" heading as Claude Code permissions: lines `can: ...`, `ask: ...` and `never: ...`
    become allow, ask and deny. Lines without such a word (prose) are left to the agent, which reads the Goal."""
    rules, inside = {}, False
    for line in body.splitlines():
        if line.lstrip().startswith("#") and not re.match(r"\s*#\d", line):
            inside = bool(re.match(r"\s*#+\s*rules\s*$", line, re.I))
        elif inside:
            m = re.match(r"\s*(?:[-*]\s+)?(\w+)\s*:\s*(.*)", line)
            if not m:
                continue
            if m[1].lower() not in RULE_LEVELS:
                raise RuntimeError(f'the Goal\'s Rules has a line starting "{m[1]}:"; '
                                   "each rule line starts with can:, ask: or never: (docs/task-format.md)")
            rules.setdefault(RULE_LEVELS[m[1].lower()], []).extend(split_rules(m[2]))
    return {k: rules[k] for k in ("allow", "ask", "deny") if rules.get(k)}


def write_rules(t, wt, body):
    """The Goal's Rules into the worktree's Claude Code local settings (merged with the repository's own
    .claude/settings.json; a deny holds even with --dangerously-skip-permissions). Never committed. Other agents
    get the Rules as part of the Goal in their prompt."""
    rules = goal_rules(body)
    if git_shared(wt, "ls-files", "--error-unmatch", RULES_FILE).returncode == 0:
        if rules:
            raise RuntimeError(f"{RULES_FILE} is tracked in {t['repo']}; the Goal's Rules cannot be written to it")
        return
    target = wt / RULES_FILE
    if not rules:  # Rules taken out of the Goal since the last run: remove our copy, never a file of anyone else
        if "/" + RULES_FILE in (shared_read(exclude_file(wt)) or b"").decode(errors="replace").splitlines():
            shared_unlink(target)
        return
    ensure_internal_excludes(wt, ["/" + RULES_FILE])
    shared_write(target, json.dumps({"permissions": rules}, indent=2) + "\n")


# one limit of the Goal's Budget: `2h`, `90m`, `3M tokens`, `$5`, `30 credits`; a bare `M` is millions, not minutes,
# so `3M` does not read and fails
BUDGET_ITEM = (r"(?i)^(?:\$\s*(?P<cost>\d+(?:\.\d+)?)|(?P<time>\d+(?:\.\d+)?)\s*(?P<unit>h|hours?|(?-i:m)|min|minutes?|s|sec|seconds?)"
               r"|(?P<tokens>\d+(?:\.\d+)?)\s*(?P<scale>[km]?)\s*tokens?|(?P<credits>\d+(?:\.\d+)?)\s*credits?)$")
# `paid api: openai`, also `**paid api**: openai`, `paid apis:` or `有料 API：openai`; any other line naming a paid API
# fails, as a miss would start the agent without a balance check
PAID_API = r"(?i)[*_`]*(?:paid[ _-]?apis?|有料\s*api)[*_`]*\s*[:：][*_`]*\s*(.*)"
PAID_API_WORDS = r"(?i)paid[ _-]?apis?|有料\s*api"
# the Budget heading: `Budget` or `予算`, with an optional colon and a note in brackets (`## Budget (予算)`)
BUDGET_HEADING = r"(?i)(?:budget|予算)[*_`]*\s*[:：]?\s*(?:[(（][^)）]*[)）])?"
# a line under Budget that looks meant as a limit (`tokens: 3M`, `2h まで`, `$5`, `500円`, `300万トークン`): if it does not read, it fails
BUDGET_HINT = (r"(?i)[$¥￥]\s*\d|\d\s*[万千百億]?\s*(?:k|tokens?|credits?|h|hours?|m|min|minutes?|s|sec|seconds?|トークン|クレジット"
               r"|時間|分|秒|ドル|円)(?![a-z])|(?:tokens?|credits?|cost|time|トークン|クレジット|時間|費用)\s*[:：]\s*\d")
LIST_COMMA = r"[,、，]"


def goal_budget(body):
    """The Goal's "Budget" heading as (limits, paid APIs): a line like `2h, 3M tokens, $5, 30 credits` gives the run's
    limits in place of the usual ones (over_budget), and `paid api: openai` names what must have a balance before
    the agent starts ([balance], check_balance). The heading may be `予算`, and the words `有料 API`. Lines with none
    of these are prose, left to the agent; a line with one of them, or with a number and a unit (BUDGET_HINT), that
    does not read fails, as a Rules line does: a mistyped limit would quietly be no limit, and so does a line naming a
    paid API, or a heading starting with Budget, that does not read. A `paid api:` line under any other heading fails
    too, as it would start the agent unchecked. Lines in a code block are neither headings nor limits."""
    limits, paid, inside, fenced = {}, [], False, False
    for line in body.splitlines():
        if re.match(r"\s*(```|~~~)", line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if re.match(r"\s*#+\s", line):  # a heading; `#12` (an Issue) or `#tag` is text
            title = line.strip().lstrip("#").strip().lstrip("*_`")
            inside = bool(re.fullmatch(BUDGET_HEADING, title))
            if not inside and title.lower().startswith(("budget", "予算")):
                raise RuntimeError(f"the Goal has the heading {line.strip()!r}; write the Budget heading as `## Budget` "
                                   "or `## 予算`, with the limits on the lines under it (docs/task-format.md)")
            continue
        text = re.sub(r"^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+)?", "", line).strip().strip("*_`").strip()
        if not text:
            continue
        if not inside:
            if re.fullmatch(PAID_API, text):
                raise RuntimeError(f"the Goal has {text!r} outside the Budget heading; put the paid APIs under "
                                   "`## Budget` (docs/task-format.md)")
            continue
        if m := re.fullmatch(PAID_API, text):
            names = [n.strip().strip("*_`").strip().lower() for n in re.split(LIST_COMMA, m[1])]
            names = [n for n in names if n]
            if not names or any(not re.fullmatch(r"[\w.-]+", n) for n in names):
                raise RuntimeError(f"the Goal's Budget has {text!r}; write the paid APIs as names, like "
                                   "`paid api: openai, anthropic` (docs/task-format.md)")
            paid += [n for n in names if n not in paid]
            continue
        if re.search(PAID_API_WORDS, text):
            raise RuntimeError(f"the Goal's Budget has {text!r}; write the paid APIs on their own line, like "
                               "`paid api: openai, anthropic` (docs/task-format.md)")
        items = [i.strip().strip("*_`").strip() for i in re.split(LIST_COMMA, text)]
        found = [re.fullmatch(BUDGET_ITEM, i) for i in items]
        # prose, for the agent; one in ASCII starting with a number or $, or with a number and a unit, was meant as
        # limits (`3M tokns`, `2 hrs`, `tokens: 3M`, `2h まで`)
        if not any(found) and not re.fullmatch(r"[\d$][\x20-\x7e]*", text) and not re.search(BUDGET_HINT, text):
            continue
        if not all(found):
            raise RuntimeError(f"the Goal's Budget has {text!r}; each limit is like 2h, 90m, 3M tokens, $5 "
                               "or 30 credits, separated by commas (docs/task-format.md)")
        for m in found:
            if m["cost"]:
                limits["cost"] = float(m["cost"])
            elif m["time"]:
                limits["seconds"] = round(float(m["time"]) * {"h": 3600, "m": 60, "s": 1}[m["unit"][0].lower()])
            elif m["tokens"]:
                limits["tokens"] = round(float(m["tokens"]) * {"": 1, "k": 1e3, "m": 1e6}[m["scale"].lower()])
            else:
                limits["credits"] = float(m["credits"])
    return limits, paid


def balance_command(name):
    """The [balance] command that tells whether the paid API `name` has enough balance (exit 0), or ""."""
    c = config()
    return (c.get("balance", name, fallback="") if c.has_section("balance") else "").strip()


def shell_command(cmd):
    """cmd as the shell runs it, ending at the first failing command. Windows has no sh: PowerShell, stopping at
    a failing cmdlet, ending with the last program's exit code."""
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}; $ErrorActionPreference = 'Stop'\n" + cmd
            + "\nif ($LASTEXITCODE) { exit $LASTEXITCODE }"] if WINDOWS else ["sh", "-c", "set -e\n" + cmd]


def check_balance(t, wt, say):
    """Run the [balance] command of each paid API the Goal's Budget names, in the worktree, before the agent.
    Returns why the run cannot start (a check that failed, timed out, or is not there), or "".
    Exit 0 means enough; anything else, not enough. What it printed says why, in the log only (without_secrets): it
    talks to the API with the key, and an error may quote it."""
    for name in (t.get("paid_api") or "").split():
        cmd = balance_command(name)
        if not cmd:  # launch checks it too: the config may have changed since
            return f"the Goal's Budget names the paid API {name}, but [balance] has no {name} command to check it"
        say(f"== balance: {name}: {without_secrets(cmd)}")
        # with [sandbox] on, as the agent's user, like [setup]: it reads the repository's own files (.env)
        proc = subprocess.Popen(as_agent(shell_command(cmd), wt, pass_env()), cwd=wt, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                **AGENT_GROUP)
        t["agent_running"] = True  # never saved: a Ctrl-C or SIGHUP now raises Interrupted, so the check is stopped
        output = None
        try:
            output, _ = proc.communicate(timeout=BALANCE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        finally:
            t["agent_running"] = False
            if proc.poll() is None:  # its whole group, as an agent's (sudo's with [sandbox]): a curl it started too
                stop_agent(proc)
        if output is None:
            with contextlib.suppress(subprocess.TimeoutExpired, ValueError):
                proc.communicate(timeout=AGENT_STOP_SECONDS)
            return f"the [balance] {name} check did not finish in {BALANCE_SECONDS} seconds; the agent was not started"
        for line in output.splitlines():
            if line.strip():
                say(without_secrets(line.rstrip()))
        if proc.returncode != 0:
            return (f"not enough balance on {name} ([balance] {name} exited {proc.returncode}, see `task log {t['id']}`); "
                    "add credit, then move the card to Ready again")
        say(f"== balance: {name}: enough")
    return ""


def setup_command(repo):
    """The [setup] command for this repo's worktrees (for example creating its virtualenv), or ""."""
    c = config()
    return (c.get("setup", repo, fallback="") if c.has_section("setup") else "").strip()


def run_setup(t, wt, say):
    """Run [setup] in the worktree before the agent. Returns why the run cannot go on, or "".

    It must leave nothing git would commit: a virtualenv the repository does not ignore, or a lockfile it rewrote,
    would land in the PR.
    """
    cmd = setup_command(t["repo"])
    if not cmd:
        return ""
    set_stage(t, "setup")
    say(f"== setup: {without_secrets(cmd)}")
    before = set(git_shared(wt, "ls-files", "--others", "--exclude-standard").stdout.split("\n"))
    changed_before = set(git_shared(wt, "diff", "--name-only", "HEAD").stdout.split("\n"))
    proc = None
    t["agent_running"] = True  # never saved: a SIGHUP or SIGTERM now raises Interrupted, so the command is stopped
    try:
        # with [sandbox] on, as the agent's user: it runs on files an earlier run's agent may have rewritten
        proc = subprocess.Popen(as_agent(shell_command(cmd), wt, pass_env()), cwd=wt, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                **AGENT_GROUP)
        for line in proc.stdout:
            say(without_secrets(line.rstrip("\n")))
        code = proc.wait()
    except (KeyboardInterrupt, Interrupted) as e:  # `task stop` signals only this process: stop the whole group here
        if isinstance(e, KeyboardInterrupt):  # as in agent_process, before the wait for it to end
            t["stopping"] = "yes"
            with contextlib.suppress(OSError):
                save_run(t)
        if proc:
            stop_agent(proc)
        raise  # cmd_run ends the run
    finally:
        t["agent_running"] = False
    if code != 0:
        return f"setup failed (exit {code}), see `task log {t['id']}`"
    new = sorted(set(git_shared(wt, "ls-files", "--others", "--exclude-standard").stdout.split("\n")) - before)
    if [f for f in new if f]:
        shown = ", ".join(f for f in new if f)[:200]
        return f"setup left files git would commit ({shown}); ignore them in the repository or change [setup]"
    # a file of the repository it rewrote (npm install and package-lock.json) would be committed as the agent's work
    changed = sorted(set(git_shared(wt, "diff", "--name-only", "HEAD").stdout.split("\n")) - changed_before)
    if [f for f in changed if f]:
        shown = ", ".join(f for f in changed if f)[:200]
        return (f"setup changed files of the repository ({shown}); change [setup] so it leaves them as they are "
                "(for example npm ci instead of npm install)")
    return ""


def branch_pull(t):
    """The newest PR of the task's branch when this account opened it and it closes this card, as REST gives it, else
    None: another machine's run of the card made that branch, so a run here may go on from it."""
    prs = gh_json("api", f"repos/{t['repo']}/pulls?head={t['repo'].split('/')[0]}:{t['branch']}&state=all&sort=created"
                         "&direction=desc&per_page=1")
    pull = prs[0] if prs else {}
    return pull if trusted((pull.get("user") or {}).get("login")) and re.search(
        rf"(?i)\bcloses {re.escape(board()['issues'])}#{t['id']}\b", pull.get("body") or "") else None


def ensure_worktree(t):
    """The task's worktree on branch task/<number>; a re-run continues where the last run pushed."""
    first = load_run(t["id"])
    if first.get("repo") and first["repo"].lower() != t["repo"].lower():
        raise RuntimeError(f"Target repo was changed after the first run (was {first['repo']}); "
                           "set it back, or create a new task for the other repository")
    repo_dir = clone_dir(t["repo"])
    wt = DATA / "worktrees" / t["id"]
    if (wt / ".git").exists():
        common = git_shared(wt, "rev-parse", "--git-common-dir", check=True).stdout.strip()
        if not (repo_dir / ".git").exists() or not (wt / common).samefile(repo_dir / ".git"):
            raise RuntimeError("existing worktree belongs to another repository; restore its Target repo, "
                               "or create a new task for the other repository")
        if not first:  # recover legacy ownership before fetch, base checks, or env setup can fail
            t["worktree"] = str(wt)
            save_run(t)
        if first.get("snap"):  # the last run died while a reviewer or replanner had the worktree: undo its edits
            restore(wt, first["snap"].split())
            save_run({**first, "snap": ""})
    repo_dir = ensure_clone(t["repo"])
    if first.get("branch") and first.get("base", "") != t.get("base", ""):
        if git_shared(repo_dir, "rev-parse", "--verify", "-q", f"origin/task/{t['id']}").returncode == 0:
            # the pushed task branch and its PR were made from the first base: continuing on another would mix them up
            raise RuntimeError(f"Base branch was changed after the first run (was {first.get('base') or 'empty'}); "
                               f"set it back, or close the PR and delete branch task/{t['id']} to start over")
        if (wt / ".git").exists():  # nothing on GitHub yet: start over from the new base
            t["worktree"] = str(wt)
            set_aside_report(t, "undelivered")
            git_shared(repo_dir, "worktree", "remove", "--force", wt, check=True)
    if t.get("base"):
        if check_base(t["base"]):
            raise RuntimeError(check_base(t["base"]))
        if git_shared(repo_dir, "rev-parse", "--verify", "-q", f"origin/{t['base']}").returncode != 0:
            raise RuntimeError(f"branch {t['base']} is not on GitHub in {t['repo']}; "
                               "push it, then move the card to Ready again")
    if (wt / ".git").exists():
        ensure_internal_excludes(wt)
        # what a human pushed to the task branch since (the PR's "Update branch", a fix by hand): the agent starts
        # from it, and the push at the end is not refused for being behind
        remote = f"origin/{t['branch']}"
        if git_shared(wt, "rev-parse", "--verify", "-q", remote).returncode == 0 and \
                git_shared(wt, "merge", "--ff-only", "-q", remote).returncode != 0:
            raise RuntimeError(f"branch {t['branch']} on GitHub and this machine's worktree {home(wt)} have both "
                               f"changed; merge {remote} in that worktree (or delete it to start from GitHub's), "
                               "then move the card to Ready again")
        return wt
    git_shared(repo_dir, "worktree", "prune")
    branch = t["branch"]
    if git_shared(repo_dir, "rev-parse", "--verify", "-q", f"origin/{branch}").returncode == 0:
        # continue only a branch this task's own earlier run pushed; anything else is not ours to touch
        # (with several machines: or one that another machine's run of this card pushed, as its PR says)
        if not load_run(t["id"]).get("branch") and not (machine_config() and branch_pull(t)):
            raise RuntimeError(f"branch {branch} already exists in {t['repo']} but was not made by this task; "
                               "delete or rename it, then move the card to Ready again")
        base = f"origin/{branch}"
    else:
        base = base_ref(t, repo_dir)
    git_config(repo_dir, "worktree", "add", "-q", "-B", branch, wt, base, check=True)
    t["worktree"] = str(wt)
    save_run(t)  # env files, Issue reads, or herdr may fail next: keep ownership for retries and cleanup
    ensure_internal_excludes(wt)
    return wt


def launch(t, claimed=False):
    """Start `task _run <number>` in the task's display, or as a background process (start_run); returns what start_run
    does. claimed: the card is In progress and this machine's already (go_on_held): only the run is left to start."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", t.get("repo") or ""):
        raise RuntimeError('the card has no valid "Target repo" (owner/name)')
    t["branch"] = t.get("branch") or f"task/{t['id']}"
    t["agent"] = t.get("agent") or config()["runner"]["agent"]
    t.update(dict.fromkeys(RUN_FRESH, ""))  # of the last run (tasks() reads them in), which is over
    t["held"] = "yes" if claimed else ""  # until the run is on its way it stays in this machine's answer
    if not config().has_option("agents", t["agent"]):  # a typo on one card must not stop the others
        raise RuntimeError(f'unknown agent "{t["agent"]}" on the card')
    for key in ("reviewer", "replanner"):  # found now, not after the agent's work
        name = helper_agent(t, key)
        if name and not config().has_option("agents", name):
            raise RuntimeError(f'unknown {key} "{name}" in the config')
    if helper_agent(t, "reviewer"):
        review_retries()
        review_stop_blocking()
        review_mode()
        re_review()
        light_review()
    check_sandbox()
    wanted = t["agent"]  # before the worktree and before any credit is spent; a reviewer of "agent" follows it
    t["agent"], passed_over = ready_agent(wanted)
    for name in dict.fromkeys([helper_agent(t, "reviewer"), helper_agent(t, "replanner")]):
        if name and name != t["agent"]:
            check_ready(name)
    wt = ensure_worktree(t)
    copy_env_files(t, wt)
    LOGS.mkdir(parents=True, exist_ok=True)
    earlier = load_run(t["id"])  # what this machine last ran of the task: the comments since then are new
    t["worktree"], t["log"], t["started"], t["pid"] = str(wt), str(LOGS / f"{t['id']}.log"), now(), ""
    t["stage"] = "preparing"
    prompt_file(t).parent.mkdir(parents=True, exist_ok=True)
    i = issue(t)
    # a re-run: since this machine's last start, or the last report (the run was on another machine); a first run, none.
    # A start whose `_run` never began (its move to In progress timed out) told no one: from where that start read
    since = (earlier.get("comments_since", "") if never_ran(earlier) else earlier.get("started")) or i["reported"]
    t["comments_since"] = since
    pr = earlier.get("pr", "")
    if machine_config() and i["reported"]:  # another machine may have opened the PR: its review is in the prompt too
        pr = t["pr"] = (branch_pull(t) or {}).get("html_url") or pr
    heard, withheld = human_comments({**t, "pr": pr}, since) if since else ([], {})
    comments, t["withheld"] = comments_text(heard), withheld or ""
    t["research"] = "yes" if i["research"] else ""
    write_rules(t, wt, i["body"])
    limits, paid = goal_budget(i["body"])
    for name in paid:  # found now, not after [setup]: the human adds the check, or takes the API out of the Goal
        if not balance_command(name):
            raise RuntimeError(f"the Goal's Budget names the paid API {name}, but [balance] has no {name} command "
                               "to check its balance (docs/operations.md)")
    t["budget"], t["paid_api"] = limits or "", " ".join(paid)
    t["link"] = i["link"]
    t["link_project"] = i["link_project"]
    # the Goal as it is now (an answer added before Ready again too), whatever the team changed in the copy
    to_team(t, "the title and Goal", lambda team, n: team.edit(n, share_config(team.repo)["title"] + t["title"],
                                                               share_body(i["body"])))
    prompt_file(t).write_text(build_prompt(t, i, comments))  # kept, so you can always see what the agent was told
    if comments:
        comments_file(t).write_text(comments + "\n")
    else:
        comments_file(t).unlink(missing_ok=True)
    # the last run's: a resume reads them only from this run
    for f in (retry_file(t), review_state_file(t), finish_file(t)):  # a report left there: run_task sets it aside
        f.unlink(missing_ok=True)
    if passed_over:
        tell_fallback(t, wanted, passed_over)
    return start_run(t, "" if claimed else IN_PROGRESS)


def start_run(t, status=""):
    """Start `task _run <number>` in the task's display (in place of the run's last tab there), or as a background
    process: for launch, and for relaunch when a run is resumed. status: the card's new Status, set once the run
    record is saved and before the run begins (launch); the card of a resumed run stays where it is.
    Returns "" once it is on its way. With several machines, a card that another one still works on is moved but not
    started: its name (claim_run); Elsewhere when the card is not this machine's to start."""
    cmd = [sys.executable, str(BIN), "_run", t["id"]]  # alive() and task-rs know a run by this command
    wt = Path(t["worktree"])
    # with [sandbox] on, your shell, its prompt, and the run itself stay out of the worktree: a git-aware prompt (or
    # gh) there would run git as you on the config the agent can write
    here = wt if sandbox_mode() == "off" else DATA
    before = t.get("status")
    if status and machine_config():  # the board was read a while ago
        try:
            card = card_now(t)
        except RuntimeError as e:
            raise NetTimeout(f"cannot tell whether it is still this machine's: {e}") from None
        if why := not_here(card, before):
            raise Elsewhere(why)
    close_display(load_run(t["id"]))  # a re-run replaces this task's old tab or workspace, never anyone else's
    t["display"], t["workspace"], t["tab"] = "", "", ""
    display, begin = display_for(t), None  # begin stays None in a display that only shows the log
    if display:
        begin = display.open(t, read_asked(t), here, cmd)
        t["display"] = display.name if t["workspace"] else ""
    if not status:
        t["held"] = ""
    save_run(t)  # saved before the run starts: the run reads it, then records its pid
    if status:
        set_status(t, status)
        if machine_config():
            if on := claim_run(t, before):
                close_display(t)  # opened again when it really starts
                t["display"] = t["workspace"] = t["tab"] = ""
                save_run(t)
                return on
            save_run(t)
    if begin:
        begin()
    else:
        start_logged(cmd, here, t["log"])
    return ""


def start_logged(cmd, cwd, log_path, keep=()):
    """Start a run in the background, its output appended to its log, outliving the command that starts it. keep: the
    open file descriptors it gets too (a lock it goes on holding)."""
    with open(log_path, "ab") as log:
        start = lambda flags: subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log,
                                               stderr=subprocess.STDOUT, env=run_env(TASK_RUN_LOGGED="1"),
                                               pass_fds=keep, **flags)
        try:  # Windows: out of the watch's Task Scheduler job, so stopping the watch leaves the run going
            return start({"creationflags": DETACHED["creationflags"] | subprocess.CREATE_BREAKAWAY_FROM_JOB}
                         if WINDOWS else DETACHED)
        except PermissionError:  # the job does not allow it
            return start(DETACHED)


# ---------- resuming a run that stopped unexpectedly (docs/architecture/designs/durable-runs.md) ----------

def resumable(t, counted=True):
    """Why the run (In progress on the board, its `_run` gone) cannot be resumed; "" when it can. relaunch then
    starts it again from its stage; anything else is Blocked, as before (decision 7).
    counted: False for a run stopped at a usage limit (limit_relaunch), whose waits are no resumes (MAX_RESUMES)."""
    stage, wt = t.get("stage") or "", Path(t.get("worktree") or "/nonexistent")
    if stage not in RESUME_STAGES:
        return f"a run does not go on from its stage {stage}" if stage else "the run had ended"
    if t.get("interrupted") == "SIGINT":
        return "it was stopped with Ctrl-C"
    if counted and int(t.get("resumes") or 0) >= MAX_RESUMES:
        return f"it was resumed {MAX_RESUMES} time(s) already"
    if not (wt / ".git").exists():
        return f"its worktree {home(wt)} is gone"
    # finishing commits itself; during review, a commit is the reviewer's, which its snapshot takes back
    if t.get("head") and stage not in ("review", "finishing") and \
            git_shared(wt, "rev-parse", "HEAD").stdout.strip() != t["head"]:
        return "the worktree's HEAD moved since its agent started (a commit by someone else)"
    if stage == "review" and not t.get("snap"):  # nothing to undo the reviewer's edits with
        return "it stopped during review with no snapshot of the worktree to go back to"
    if stage == "preparing" and not prompt_file(t).exists():
        return "its prompt is gone"
    if stage == "retry" and not retry_file(t).exists():
        return "the prompt of its retry after review is gone"
    if stage == "finishing" and not finish_file(t).exists():
        return "what it was finishing with is gone"
    return ""


def stopped_reason(t, why):
    """The Blocked reason of a run that stopped unexpectedly and was not resumed. why: what kept it from resuming."""
    if not t.get("stage"):  # it had ended, but could not move the card (GitHub was unreachable); resumed or not
        return "the run stopped unexpectedly"
    if int(t.get("resumes") or 0) >= MAX_RESUMES:
        return f"the run stopped unexpectedly again, after resuming once at {t.get('resumed') or 'some stage'}"
    return f"the run stopped unexpectedly; {why}"


def never_ran(t):
    """A run record whose `_run` never began: launched, its pid never recorded, and not resumed yet. Its start timed
    out on GitHub (sync), so its agent never ran: starting it again is no resume (MAX_RESUMES), and its people's
    comments are still to be told (launch)."""
    return t.get("stage") == "preparing" and not t.get("pid") and not t.get("resumed_at")


def relaunch(t, counted=True):
    """Start a run that stopped unexpectedly again from its stage, once (MAX_RESUMES). The caller holds launch_lock and
    has checked that the run is not alive, as for launch and launch_fix: then no one else writes its record.
    counted: False for a run whose agent never ran (never_ran), which keeps its one resume."""
    stop_left_agent(t)
    why = t.get("interrupted") or "the run process is gone"
    if counted:
        note_resume(t, t["stage"], why)
    else:
        t["interrupted"] = why
    # resume_why: only a counted resume is "once" in the run's log (run_task). Emptied for one: the `_run` of an
    # earlier uncounted resume may have died before it read it
    t.update(resume_stage=t["stage"], resume_why="" if counted else "its agent never ran (not counted)",
             resumed_at=now(), pid="")
    save_run(t)
    emit(t, "resumed", stage=t["stage"], reason=why)
    try:
        start_run(t)
    except BaseException:  # the card is Blocked next (sync): no run is on its way, for alive() to wait two minutes for
        t.update(resume_stage="", resume_why="", resumed_at="")
        save_run(t)
        raise


def note_resume(t, stage, why):
    """Count one resume of the run, at stage, and why it was cut short (both stay for its report and metrics)."""
    t["resumes"] = str(int(t.get("resumes") or 0) + 1)
    t["resumed"] = " ".join([*(t.get("resumed") or "").split(), stage])
    t["interrupted"] = why
    save_run(t)


# ---------- usage limits: a run stopped at its agent's usage limit goes on once it resets (docs/operations.md) ----------

class UsageLimit(Exception):
    """The run's agent said it hit its usage limit (usage_limit): the run stops at its stage (limit_stop)."""

    def __init__(self, agent, reset, said):
        super().__init__(said)
        self.agent, self.reset, self.said = agent, reset, said


def clock():
    """Now, as an aware UTC time, for the usage limits. TASK_NOW (an ISO time) sets it, for the tests."""
    given = os.environ.get("TASK_NOW")
    if given:
        return datetime.datetime.fromisoformat(given.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
    return datetime.datetime.now(datetime.timezone.utc)


def limit_resume(strict=False):
    """[runner] limit_resume: on (the default) or off, when a usage limit is an agent's failure like any other.
    strict: a bad value stops (sync, before anything changes); elsewhere it counts as on, as sync started the run."""
    value = config()["runner"].get("limit_resume", "").strip().lower() or "on"
    if strict and value not in ("on", "off"):
        fail(f"[runner] limit_resume must be on or off; got {value!r}",
             f"set  [runner]  limit_resume = on  (or off) in {home(CONFIG)}")
    return value != "off"


def limit_reset(text, seen):
    """When text says the usage limit resets, as an aware time, or None when it says no such thing in a form read
    here (LIMIT_TEXT, LIMIT_EPOCH), names a zone not known here (Windows has no zone data of its own), or a time
    over LIMIT_DAYS off. seen: when it was said. A time of day is its next one, but for one under an hour ago."""
    m = LIMIT_EPOCH.search(text)
    if m:
        at = datetime.datetime.fromtimestamp(int(m[1]), datetime.timezone.utc)
        return at if at - seen < datetime.timedelta(days=LIMIT_DAYS) else None
    m = LIMIT_TEXT.search(text)
    if not m:
        return None
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(m["zone"])
    except Exception:  # ZoneInfoNotFoundError, or a name that is no zone's
        return None
    hour, minute, ampm = int(m["hour"]), int(m["minute"] or 0), (m["ampm"] or "").lower().replace(".", "")
    if (ampm and not 1 <= hour <= 12) or hour > 23 or minute > 59:
        return None
    if ampm:
        hour = hour % 12 + 12 * (ampm == "pm")
    local = seen.astimezone(zone)
    try:
        at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if m["month"]:
            at = at.replace(month=MONTHS.index(m["month"][:3].lower()) + 1, day=int(m["day"]))
            if at < local - datetime.timedelta(days=1):  # said in December, of a reset in January
                at = at.replace(year=at.year + 1)
        elif at < local - datetime.timedelta(hours=1):
            at += datetime.timedelta(days=1)
    except ValueError:  # Feb 30
        return None
    return at if at - seen < datetime.timedelta(days=LIMIT_DAYS) else None


def usage_limit(lines, failed, seen=None):
    """(the reset, the line that says it) when the agent ended failing and one of its last lines of text (LIMIT_TAIL,
    never a tool step) says it hit its usage limit; None otherwise. A launch that ends well is never one: an agent
    may well quote such a line in its work."""
    if not failed:
        return None
    for line in reversed(lines):
        reset = limit_reset(line, seen or clock())
        if reset:
            return reset, cut(line.strip())
    return None


def shown_time(at):
    """A time as a person here reads it: in this machine's zone, with the date when it is not today."""
    local = at.astimezone()
    return local.strftime("%H:%M %Z" if local.date() == clock().astimezone().date() else "%Y-%m-%d %H:%M %Z")


def limit_reason(agent, until):
    return f"usage limit of {agent}; task-hub resumes it at {shown_time(until)}"


def note_limit(agent, until, said):
    """Hold back the new runs of the agent until then (agent_limits); a later time already noted stays."""
    if not re.fullmatch(r"[\w.-]+", agent):  # no file name: only the run that hit it waits
        return
    held = agent_limits().get(agent)
    if not held or held < until:
        write_atomic(LIMITS / f"{agent}.json", json.dumps({"until": until.isoformat(), "said": said}))


def agent_limits():
    """{agent: until} of the usage limits that still hold (note_limit), each an aware time."""
    held = {}
    for f in LIMITS.glob("*.json") if LIMITS.exists() else []:
        try:
            until = datetime.datetime.fromisoformat(json.loads(f.read_text())["until"])
        except (OSError, ValueError, KeyError, TypeError):  # cut short, or written by hand: holds nothing
            continue
        if until > clock():
            held[f.stem] = until
    return held


def answer_limits(answer):
    """{agent: until} of the usage limits that still hold, as a machine's answer says; what does not read holds nothing."""
    held = {}
    for agent, said in (answer["limits"] if isinstance(answer.get("limits"), dict) else {}).items():
        with contextlib.suppress(ValueError, TypeError):
            until = datetime.datetime.fromisoformat(said)
            if until > clock():
                held[agent] = until
    return held


def shared_limits(known=None):
    """{agent: (until, machine)}: for each agent whose account the machines share (the shared setting `shared_limits`),
    the latest usage limit that holds now on this machine or on another one that answers. {} without [machine] or the
    setting: then each machine has only its own limits. Nothing is asked of GitHub (known_machines)."""
    if not machine_config():
        return {}
    known = known or known_machines()
    found, names = {}, known.get("shared_limits") or []
    own = agent_limits() if names and limit_resume() else {}
    for name, limits in [(machine_config()["name"], own), *((a["name"], answer_limits(a)) for a in others(known))]:
        for agent, until in limits.items():
            agent = agent.lower()
            if agent in names and (agent not in found or found[agent][0] < until):
                found[agent] = until, name
    return found


def held_limits():
    """{agent: (until, machine)} of the usage limits that hold runs back on this machine: its own (machine: ""), and the
    shared ones (shared_limits), which name the machine that hit them."""
    shared = shared_limits()
    return {**{agent: (until, "") for agent, until in agent_limits().items() if agent.lower() not in shared}, **shared}


def limit_on(agent, held):
    """(until, machine) of what holds the agent back in held (held_limits), or None."""
    return held.get(agent) or (held.get((agent or "").lower()) if machine_config() else None)


def limit_of(agent, on=""):
    return f"usage limit of {agent}" + (f" on {on}" if on else "")


def limit_lines():
    """What `task` and `task list` say of the usage limits that hold now."""
    if not limit_resume():
        return []
    return [f"limit: the {limit_of(agent, on)} holds until {shown_time(until)}; its Ready cards wait, and the runs it "
            "stopped go on then" for agent, (until, on) in sorted(held_limits().items())]


def limit_stop(t, limit, say, record, began):
    """The run's agent hit its usage limit: the run ends here with its card Blocked, its stage kept, and the first
    check of the board after the reset (sync) starts it again from that stage (limit_relaunch). After MAX_LIMIT_WAITS
    waits, or at a stage no run goes on from, the card is Blocked for the human instead."""
    stage, until, waits = t.get("stage") or "", max(limit.reset, clock()) + datetime.timedelta(seconds=LIMIT_MARGIN), \
        int(t.get("limit_waits") or 0)
    note_limit(limit.agent, until, limit.said)
    goes_on = stage in RESUME_STAGES and waits < MAX_LIMIT_WAITS
    if goes_on:
        reason = limit_reason(limit.agent, until)
        t.update(limit_until=until.isoformat(), limit_agent=limit.agent, limit_waits=str(waits + 1))
        save_run(t)
    else:
        reason = (f"usage limit of {limit.agent} (until {shown_time(until)}), after waiting for it "
                  f"{plural(waits, 'time', 'times')}: not resumed")
    say(f"== {limit.agent}: {limit.said}")
    say(f"== {reason}")
    emit(t, "limit", agent=limit.agent, stage=stage, until=until.isoformat(), reason=limit.said)
    try:
        if take_own_card(t, say):
            report_comment(t, blocked=reason)
            set_status(t, BLOCKED, reason=reason)
    except RuntimeError as e:  # the card stays In progress, and the next check of the board blocks it (sync)
        say(f"== could not report it: {e}")
    if not goes_on:
        set_stage(t, "")
    record_run({**record, **resume_record(t), "finished": now(), "seconds": round(time.time() - began),
                "status": BLOCKED, "blocked_by": "limit"}, say)
    say(f"== task {t['id']} is now {BLOCKED}" + (f"; it goes on at {shown_time(until)}." if goes_on else
                                                 f". This pane stays open; `task done {t['id']}` closes it."))


def limit_due(t):
    """Whether the run stopped at a usage limit (limit_stop) may go on now: its time has come, and no later limit of
    that agent holds (another run may have hit one since, a weekly one say, or another machine on the same account)."""
    try:
        due = datetime.datetime.fromisoformat(t["limit_until"]) <= clock()
    except (KeyError, ValueError, TypeError):  # written by hand: now
        due = True
    return due and not limit_on(t.get("limit_agent") or t.get("agent"), held_limits())


def limit_relaunch(t):
    """Start a run stopped at its agent's usage limit again, from its stage, once the limit reset; its card goes back
    to In progress. The caller holds launch_lock and has checked that the run is not alive, as for relaunch."""
    stop_left_agent(t)
    why = f"it hit the usage limit of {t.get('limit_agent') or t.get('agent')}, which has reset"
    t.update(resume_stage=t["stage"], resume_why=why, resumed_at=now(), pid="", limit_until="")
    save_run(t)
    emit(t, "resumed", stage=t["stage"], reason=why)
    try:
        return start_run(t, IN_PROGRESS if t.get("status") != IN_PROGRESS else "")
    except BaseException:  # sync blocks it for the human: limit_until is gone, so it is not tried again
        if not t.get("held"):  # else the next check starts it (go_on_held)
            t.update(resume_stage="", resume_why="", resumed_at="")
        save_run(t)
        raise


def limit_resumed(t):
    """sync's part for a run stopped at a usage limit that has reset: limit_relaunch, or Blocked for the human when
    the run cannot go on from its stage (resumable). Its lines for the output; t["status"] is the card's new one."""
    with launch_lock(t["id"]) as mine:
        run_ = {**t, **load_run(t["id"])}
        # another task-hub on this machine is starting it, or it moved on since the board was read: the next check
        if not mine or alive(run_) or run_.get("limit_until") != t.get("limit_until"):
            return []
        agent = run_.get("limit_agent") or run_.get("agent")
        why = resumable(run_, counted=False)
        if not why:
            try:
                if t["status"] == IN_PROGRESS and (on := still_on(t["id"]) or claim_run(run_)):
                    return [f"machine: task {t['id']} goes on here once {on} is done with it"]
                on = limit_relaunch(run_)
                t["status"] = IN_PROGRESS
                if on:
                    return [f"machine: task {t['id']} goes on here once {on} is done with it"]
                return [f"resumed: task {t['id']} at {run_['stage']} (the usage limit of {agent} reset)"]
            except Elsewhere as e:
                return [f"skipped: task {t['id']} {e}"]
            except (RuntimeError, OSError, ValueError) as e:  # blocked below, as a failed start
                if isinstance(e, NetTimeout) and machine_config():  # nobody knows whose card it is: the next check
                    if not run_.get("held"):
                        save_run({**run_, "limit_until": t["limit_until"], "pid": t.get("pid", "")})  # as it was before
                    return [f"error: task {t['id']} not resumed, no answer from GitHub: {e}"]
                why = f"could not resume it: {str(e)[:300]}"
        run_.update(limit_until="", stage="")
        save_run(run_)
    reason = f"the usage limit of {agent} reset, but the run does not go on: {why}"
    report_comment({**t, "limit_until": ""}, blocked=f"{reason}, see `task log {t['id']}`", reason=reason)
    if t["status"] == BLOCKED:
        emit(t, BLOCKED, reason=reason)  # Blocked still, now for the human
    else:
        set_status(t, BLOCKED, reason=reason)
    return [f"error: task {t['id']}: {reason}"]


def stop_left_agent(t):
    """Stop what is left of the run's agent (agent_pid's process group): two agents must never write the same
    worktree. A process now holding that pid is another one if it started at another time than agent_started
    (pids are handed out again); none at all, and what the agent left in its group is stopped, since no process
    gets a group's id while the group has anyone left in it (POSIX). RuntimeError when it does not stop."""
    pid = int(t.get("agent_pid") or 0)
    if not pid:
        return
    if WINDOWS:  # no ps; the command line names the task, its prompt being one of the arguments
        if f"Task {t['id']}:" in windows_command_line(pid):
            run("taskkill", "/T", "/F", "/PID", str(pid))
        return
    r = run("ps", "-p", str(pid), "-o", "etime=")
    if r.returncode == 0 and r.stdout.strip():
        started = time.time() - elapsed_seconds(r.stdout.strip())
        if not t.get("agent_started") or abs(started - epoch(t["agent_started"])) > 5:
            return  # another process got the pid: the agent's group is long gone
    if not stop_group(pid, (signal.SIGTERM, signal.SIGKILL)):
        raise RuntimeError(f"the agent left from the run (process group {pid}) does not stop")


def stop_group(pgid, signals):
    """Send each signal in turn to the process group until nothing is left in it, giving each AGENT_STOP_SECONDS;
    whether it is empty now (POSIX)."""
    for sig in signals:
        signal_agent(pgid, sig)
        end = time.time() + AGENT_STOP_SECONDS
        while group_left(pgid) and time.time() < end:
            time.sleep(0.1)
        if not group_left(pgid):
            return True
    return False


def group_left(pgid):
    """Whether any process is left in the process group (zombies, which only wait for their parent, are not)."""
    r = run("ps", "-A", "-o", "pgid=,stat=")
    return any(len(f) == 2 and f[0] == str(pgid) and not f[1].startswith("Z") for f in map(str.split, r.stdout.splitlines()))


def elapsed_seconds(etime):
    """`ps -o etime` ([[dd-]hh:]mm:ss) in seconds."""
    days, _, rest = etime.rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(days or 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def resume_prompt(prompt, stage, why, notes=""):
    """The prompt of an agent started again after it was cut short: all of its first prompt, then # Resumed
    (worker/PROMPT.md), enough to work from without the conversation, which the agent may not have kept, then its
    own notes (read_notes) if it left any."""
    return "\n".join([prompt.rstrip("\n"), "", instruction_parts(WORKER_PROMPT)[2], "",
                      f"It stopped during: {stage} ({interrupted_text(why)})", "", *notes_section(notes)])


def read_notes(t):
    """The agent's working notes (NOTES_FILE) for a prompt: "" when there are none, they are empty, or unreadable;
    read as the agent's user ([sandbox] on) like its report; control characters dropped, cut at NOTES_LIMIT."""
    try:
        text = agent_file(Path(t["worktree"]) / NOTES_FILE) or ""
    except OSError:
        return ""
    text = "".join(c for c in text if c in "\n\t" or c >= " ").strip()
    return text if len(text) <= NOTES_LIMIT else text[:NOTES_LIMIT].rstrip() + f"\n(cut at {NOTES_LIMIT} characters)"


def notes_section(notes):
    """The lines that give an agent its own earlier notes ([] for none)."""
    if not notes:
        return []
    return ["# Your notes from before", "",
            f"You wrote these in {NOTES_FILE} before the run stopped. If they disagree with `git diff` or the files,"
            " the files are right.", "", notes, ""]


def held_notes_file(t):
    """The agent's notes while a reviewer runs (hide_notes): out of the worktree the reviewer inspects."""
    return DATA / "prompts" / f"{t['id']}-notes.md"


def hide_notes(t):
    """Move the notes out of the worktree until unhide_notes: a reviewer must not be led by the agent's thinking, and
    would find the file with one `ls -a`. The bytes are kept as they are."""
    wt = Path(t["worktree"])
    data = shared_read(wt / NOTES_FILE)
    if data is not None:
        held_notes_file(t).parent.mkdir(parents=True, exist_ok=True)
        held_notes_file(t).write_bytes(data)
        shared_unlink(wt / NOTES_FILE)


def unhide_notes(t):
    """Put back the notes hide_notes moved out; also those a run cut short during a review left there."""
    held = held_notes_file(t)
    if held.exists():
        shared_write(Path(t["worktree"]) / NOTES_FILE, held.read_bytes())
        held.unlink()


def prompt_file(t):
    return DATA / "prompts" / f"{t['id']}.md"


def retry_file(t):
    """The prompt of the agent's retry after review (review_loop), for a run resumed during it."""
    return DATA / "prompts" / f"{t['id']}-retry.md"


def review_state_file(t):
    """What review_loop knows of its earlier rounds (the findings it sent back, the size of each retry's change), for a
    run resumed during review or retry."""
    return DATA / "prompts" / f"{t['id']}-review.json"


def finish_file(t):
    """What finish is given besides the report (review_loop's outcome, the agent's exit code), for a run resumed
    during finishing: it was only in the memory of the run that stopped."""
    return DATA / "prompts" / f"{t['id']}-finish.json"


def held_report_file(t):
    """The agent's report while a Goldfish auditor runs (hide_report): out of the worktree the auditor inspects."""
    return DATA / "prompts" / f"{t['id']}-report.md"


def hide_report(t):
    """Move the agent's report out of the worktree until unhide_report: a Goldfish auditor judges the Goal and the
    code, a light reviewer the Goal and the diff, and a re-reviewer the findings and the code, never the report, and
    would find the report there with one `ls -a`."""
    wt = Path(t["worktree"])
    text = agent_file(wt / REPORT_FILE)
    if text is not None:
        write_atomic(held_report_file(t), text)
        shared_unlink(wt / REPORT_FILE)


def unhide_report(t):
    """Put back the report hide_report moved out; also one a run cut short during a Goldfish review left there."""
    held = held_report_file(t)
    if held.exists():
        shared_write(Path(t["worktree"]) / REPORT_FILE, held.read_text())
        held.unlink()


def comments_file(t):
    """The comments the run's prompt gave the agent (human_comments), for its reviewer; none, no file."""
    return DATA / "prompts" / f"{t['id']}-comments.md"


def instruction_parts(path, count=3):
    """A worker/*.md file without its header: the instructions, then the part sent only with comments, then the
    part sent only to a resumed agent (worker/PROMPT.md; "" for those a file does not have). worker/READINESS.md has
    count=4 parts: the rules and one per stage of `task check` (readiness_parts)."""
    return [*(part.strip() for part in path.read_text().split("\n---\n")[1:]), *[""] * count][:count]


def build_prompt(t, i, comments=""):
    instructions, about_comments, _ = instruction_parts(WORKER_PROMPT)
    lines = [instructions, "", "# Your task", "", f"Task {t['id']}: {t['title']}", f"Repository: {t['repo']}",
             f"Branch: {t['branch']} (already checked out in the current directory)",
             *([f"Based on: {t['base']} (the work continues that branch; the PR goes into it)"] if t.get("base") else []),
             *([f"Came after: {', '.join(x['ref'] + ' ' + x['title'] for x in t['blockers'])} "
                "(finished before this run started)"] if t.get("blockers") else []),
             *(["Kind: research. Your report is the deliverable: put the answer in its Report's Summary and the findings "
                "under its Details. Change files only if the Goal asks for a file."] if t.get("research") else []),
             "", i["body"].strip()]
    if i["report"]:
        lines += ["", "# Earlier run", "", "An earlier run of this task stopped. Its report:", "",
                  re.sub(WITHHELD_LINE, "", i["report"]).replace(REPORT_MARK, "").strip()]
        if report_parts(i["report"]).get("Suggested instructions"):
            lines += ["", "Its Suggested instructions were there for the human to check before moving the card to "
                          "Ready again: follow them, unless the Goal or a comment since says otherwise."]
    answered = [r for r in i["replans"] if "\nDecision: answered\n" in r]
    if answered:
        lines += ["", "# Replanner notes", "",
                  "Another agent answered what the earlier run was blocked on, from the repository. "
                  "Check its evidence before you rely on it:", "", answered[-1].replace(REPLAN_MARK, "").strip()]
    if comments:
        lines += ["", about_comments, "", comments]
    return "\n".join(lines) + "\n"


def staged_diff(t):
    """The whole PR as it will be pushed: all files, new ones included, from where the branch left its base."""
    wt = t["worktree"]
    stage_all(t, wt)
    return git_shared(wt, "diff", "--cached", fork_point(t, wt), "--").stdout


def pr_files(t):
    """The paths the whole PR changes (staged_diff): added, changed, deleted, and both sides of a rename."""
    wt = t["worktree"]
    stage_all(t, wt)
    return [p for p in git_shared(wt, "diff", "--cached", "--name-only", "--no-renames", "-z", fork_point(t, wt), "--")
            .stdout.split("\0") if p]


def is_doc(path):
    """Whether path is a document people read (DOC_SUFFIXES), not instructions an agent or a program reads."""
    *dirs, name = path.lower().split("/")
    return name.endswith(DOC_SUFFIXES) and name not in NOT_DOC_NAMES and \
        not any(d.startswith(".") or d in NOT_DOC_DIRS for d in dirs)


def pr_size(t, wt):
    """(files, lines added, lines removed) of the whole branch since it left its base: what the PR asks you to review."""
    if sandbox_mode() != "off":  # as GitHub has it: the agent's user pushed it
        files = (branch_compare(t, base_ref(t, wt)) or {}).get("files") or []
        return {"files": len(files), "added": sum(int(f.get("additions") or 0) for f in files),
                "removed": sum(int(f.get("deletions") or 0) for f in files)}
    fork = git_shared(wt, "merge-base", base_ref(t, wt), "HEAD").stdout.strip()
    files = added = removed = 0
    for line in git_shared(wt, "diff", "--numstat", fork, "HEAD").stdout.splitlines() if fork else []:
        plus, minus, _ = line.split("\t", 2)
        files += 1
        added += int(plus) if plus.isdigit() else 0  # "-" for a binary file
        removed += int(minus) if minus.isdigit() else 0
    return {"files": files, "added": added, "removed": removed}


def branch_compare(t, base):
    """GitHub's comparison of the task branch with its base (ahead_by, files with additions and deletions), or None
    when the branch is not on GitHub."""
    try:
        return gh_json("api", f"repos/{t['repo']}/compare/{quote(base.split('/', 1)[-1])}...{quote(t['branch'])}")
    except RuntimeError as e:
        if "404" in str(e) or "Not Found" in str(e):
            return None
        raise


def snapshot(t, wt):
    """Everything in the worktree, staged, as (tree, HEAD): what a read-only helper must leave as it found it."""
    stage_all(t, wt)
    return (git_shared(wt, "write-tree", check=True).stdout.strip(),
            git_shared(wt, "rev-parse", "HEAD", check=True).stdout.strip())


def hold_snapshot(t):
    """snapshot of the run's worktree, also kept in its record until release_snapshot: if the run dies before then,
    the next launch restores it (ensure_worktree)."""
    t["snap"] = " ".join(snapshot(t, Path(t["worktree"])))
    save_run(t)
    return t["snap"].split()


def release_snapshot(t, snap):
    """restore, then forget the snapshot; True if the helper had changed the worktree."""
    edited = restore(Path(t["worktree"]), snap)
    t["snap"] = ""
    save_run(t)
    return edited


def restore(wt, snap):
    """Put the worktree back to `snap`; True if a read-only helper had changed it (reviewer, replanner).

    A change is anything that reached the PR's files: edited, staged, deleted, a new staged file, or a commit.
    New files it never staged are leftovers of test runs: removed, but not an offence. Ignored files stay.
    """
    tree, head = snap
    moved = git_shared(wt, "rev-parse", "HEAD").stdout.strip() != head
    edited = moved or git_shared(wt, "write-tree").stdout.strip() != tree \
        or git_shared(wt, "diff", "--quiet").returncode != 0
    if edited:
        if moved:
            git_shared(wt, "reset", "-q", "--soft", head, check=True)  # its commit never reaches the PR
        git_shared(wt, "read-tree", tree, check=True)
        git_shared(wt, "checkout-index", "-a", "-f", check=True)
    git_shared(wt, "clean", "-fdq", check=True)  # also removes new files it had staged
    if sys.platform == "darwin":
        # and a tracked file whose name on disk is in the other Unicode form (stage_all left that name out): put back
        git_shared(wt, "checkout-index", "-a", "-f", check=True)
    return edited


def claude_projects():
    """Where Claude Code keeps its transcripts: one JSON line per message, with the API usage on assistant lines."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else Path.home() / ".claude") / "projects"


USAGE_KEYS = {"input": "input_tokens", "cache_creation": "cache_creation_input_tokens",
              "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


def transcript_call(line, dirs, began, ended):
    """(message id, call) for an assistant line written in `dirs` between began and ended, else None."""
    try:
        d = json.loads(line)
        if not isinstance(d, dict) or d.get("type") != "assistant":
            return None
        cwd = d.get("cwd") or ""
        if not any(cwd == w or cwd.startswith(w.rstrip("/") + "/") for w in dirs):
            return None
        at = datetime.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
        if not began <= at <= ended:
            return None
        m, model = d["message"], d["message"].get("model") or ""
        if model == "<synthetic>":  # Claude Code's own placeholder messages: no API call behind them
            return None
        call = {k: int(m["usage"].get(v) or 0) for k, v in USAGE_KEYS.items()}
        call.update(model=model, subagent=d.get("isSidechain") is True)
        return m.get("id") or d.get("uuid"), call
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):  # a broken line or a changed format
        return None


def agent_usage(wt, began, ended):
    """What the agent CLIs' own records say one launch in `wt` used, or None when there are none.

    Read from outside, never asked of the agent. Every reader is tried on every launch, whatever the agent's name:
    Claude Code's transcripts (tokens), pi's sessions (tokens and cost) and kiro-cli's two session stores (credits);
    other agents simply have none.
    A record counts if its directory is the worktree and its time falls within the launch: the agent, the reviewer,
    and the replanner run one after another in the same worktree, so the time tells them apart.
    """
    dirs = {str(wt), os.path.realpath(wt)}  # the agent may see the real path (/private/var on macOS)
    used = {}
    for found in (read(dirs, began, ended) for read in (claude_usage, pi_usage, kiro_db_usage, kiro_session_usage)):
        for k, v in (found or {}).items():
            used[k] = sorted(set(used.get(k, [])) | set(v)) if k == "models" else used.get(k, 0) + v
    if "credits" in used:
        used["credits"] = round(used["credits"], 2)  # Kiro meters to the second decimal point
    if "cost" in used:
        used["cost"] = round(used["cost"], 6)  # USD, as pi works it out from the model's prices
    return used or None


def claude_usage(dirs, began, ended):
    """Claude Code's calls: one API call is written as one line per content block, so they are counted by message.id.

    Files not written since the launch began are never opened, and lines without the worktree's path never parsed:
    the user's own long conversations are in the same folders.
    """
    needles = dirs | {json.dumps(w)[1:-1] for w in dirs}
    calls, root = {}, claude_projects()
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            try:
                if not name.endswith(".jsonl") or os.path.getmtime(path) < began:
                    continue
                subagents = "subagents" in Path(path).relative_to(root).parts
                with open(path, errors="replace") as f:
                    for line in f:
                        found = any(n in line for n in needles) and transcript_call(line, dirs, began, ended)
                        if found:
                            key, call = found
                            call["subagent"] = call["subagent"] or subagents or calls.get(key, {}).get("subagent", False)
                            calls[key] = call  # the last line of a call has its final usage
            except OSError:  # removed or unreadable meanwhile
                continue
    if not calls:
        return None
    used = {k: sum(c[k] for c in calls.values()) for k in USAGE_KEYS}
    return {"calls": len(calls), **used, "subagent_calls": sum(c["subagent"] for c in calls.values()),
            "models": sorted({c["model"] for c in calls.values() if c["model"]})}


def pi_sessions():
    """Where pi keeps its sessions: one JSON line per entry, the first one the session's header with its cwd
    (pi 1.4.0's docs/session-format.md). Its own settings.json sessionDir is not read: set the variable instead."""
    if base := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
        return Path(base).expanduser()
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent").expanduser() / "sessions"


# pi's usage field -> ours; its cost is in USD, under cost.total
PI_USAGE_KEYS = {"input": "input", "cache_creation": "cacheWrite", "cache_read": "cacheRead", "output": "output"}


def pi_usage(dirs, began, ended):
    """pi's calls in the worktree during the launch: its assistant messages and its other entries with a usage
    (compaction, branch summaries, cache warming), each one call. Checked on pi 1.4.0's `-p --mode json`.

    A session counts when its header's cwd is the worktree; `--session-id` goes on with the same file on a resume,
    so the entry's own time tells this launch's calls from the earlier ones. Files not written since the launch
    began are never opened.
    """
    calls = {k: 0 for k in PI_USAGE_KEYS} | {"calls": 0, "cost": 0.0}
    models = set()
    for path in pi_sessions().glob("*/*.jsonl"):
        try:
            if path.stat().st_mtime < began:
                continue
            with open(path, errors="replace") as f:
                header = json.loads(f.readline())
                cwd = (header.get("cwd") or "") if header.get("type") == "session" else ""
                if not any(cwd == w or cwd.startswith(w.rstrip("/") + "/") for w in dirs):
                    continue
                for line in f:
                    found = pi_call(line, began, ended)
                    if found:
                        call, model = found
                        for k in calls:
                            calls[k] += call[k]
                        models |= {model} if model else set()
        except (OSError, ValueError, AttributeError):  # gone, unreadable, or a header of another format
            continue
    if not calls["calls"]:
        return None
    return {**calls, "models": sorted(models)}


def pi_call(line, began, ended):
    """(call, model) for one entry of a pi session with a usage, written between began and ended, else None."""
    try:
        d = json.loads(line)
        m = d.get("message") if d.get("type") == "message" else None
        if m is not None and m.get("role") != "assistant":
            return None
        u = (m or d).get("usage")
        if not isinstance(u, dict) or not began <= epoch(d["timestamp"]) <= ended:
            return None
        call = {k: int(u.get(v) or 0) for k, v in PI_USAGE_KEYS.items()}
        cost = u.get("cost")
        total = float((cost.get("total") if isinstance(cost, dict) else 0) or 0)
        call.update(calls=1, cost=total if total == total and abs(total) != float("inf") else 0.0)  # not NaN
        model = (m or d).get("model")
        return call, model if isinstance(model, str) else ""
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):  # a broken line or a changed format
        return None


def kiro_db():
    """kiro-cli's v1 session store: a SQLite database, one row per (directory, conversation)."""
    base = Path.home() / "Library/Application Support" if sys.platform == "darwin" \
        else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "kiro-cli" / "data.sqlite3"


def kiro_sessions():
    """kiro-cli's v2 session store: one <uuid>.json per session, next to its conversation (<uuid>.jsonl)."""
    return Path.home() / ".kiro" / "sessions" / "cli"


def credits(usage):
    """The credits in kiro-cli's [{"value": 0.12, "unit": "credit"}, ...]; kiro-cli keeps no token counts."""
    return sum(float(u["value"]) for u in usage or [] if u.get("unit") == "credit")


def kiro_db_usage(dirs, began, ended):
    """Conversations kiro-cli 2.2.0's --no-interactive wrote in the worktree during the launch (v1, checked on it).

    Opened read-only; missing, locked, or of another shape, it simply has nothing to say.
    """
    import sqlite3
    path = kiro_db()
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            rows = db.execute(f"SELECT value FROM conversations_v2 WHERE key IN ({','.join('?' * len(dirs))}) "
                              "AND created_at <= ? AND updated_at >= ?",
                              (*dirs, int(ended * 1000), int(began * 1000))).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    used = {"calls": 0, "credits": 0.0, "models": set()}
    for (value,) in rows:
        try:
            d = json.loads(value)
            turn = d["user_turn_metadata"]
            requests = turn.get("requests") or []
            spent = credits(turn.get("usage_info"))
            models = {r.get("model_id") for r in requests} | {(d.get("model_info") or {}).get("model_id")}
        except (ValueError, KeyError, TypeError, AttributeError):  # a value of a format we do not know
            continue
        used["calls"] += len(requests)
        used["credits"] += spent
        used["models"] |= {m for m in models if m and isinstance(m, str)}
    return {**used, "models": sorted(used["models"])} if used["calls"] or used["credits"] else None


def kiro_session_usage(dirs, began, ended):
    """User turns kiro-cli's v2 sessions (newer versions) ended in the worktree during the launch.

    Their input/output token counts are always 0, so only the credits are read. Files not written since the launch
    began are never opened.
    """
    used = {"calls": 0, "credits": 0.0, "models": set()}
    for path in kiro_sessions().glob("*.json"):
        try:
            if path.stat().st_mtime < began:
                continue
            d = json.loads(path.read_text(errors="replace"))
            cwd = d.get("cwd") or ""
            if not any(cwd == w or cwd.startswith(w.rstrip("/") + "/") for w in dirs):
                continue
            state = d["session_state"]
            turns = [t for t in state["conversation_metadata"]["user_turn_metadatas"]
                     if began <= epoch(t.get("end_timestamp") or d.get("updated_at")) <= ended]
            spent = sum(credits(t.get("metering_usage")) for t in turns)
            calls = sum(int(t.get("total_request_count") or 0) for t in turns)
            model = ((state.get("rts_model_state") or {}).get("model_info") or {}).get("model_id")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):  # gone, or another format
            continue
        if turns:
            used["calls"] += calls
            used["credits"] += spent
            used["models"] |= {model} if model and isinstance(model, str) else set()
    return {**used, "models": sorted(used["models"])} if used["calls"] or used["credits"] else None


def epoch(at):
    """Seconds since 1970 from an ISO 8601 time or a number (milliseconds when that large)."""
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        return at / 1000 if at > 1e11 else at
    return datetime.datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


def tokens(u):
    return sum(u.get(k) or 0 for k in USAGE_KEYS)


def short(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e4 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)


def run_agent_process(agent, prompt, wt, say, label, usage=None, t=None, resume=False, session=None):
    """Run one agent launch; its role, agent, seconds, and what it used (when readable) go into the `usage` list.
    t: the run, whose record notes the agent's pid while it runs. resume: with [resume] <agent> (agent_command).
    session: its {session}; None, a new one."""
    say(f"== {label}: {agent}" + (" ([resume])" if resume and has_resume_command(agent) else ""))
    began = time.time()
    code = agent_process(agent, prompt, wt, say, t, resume, session)
    if usage is not None:
        ended = time.time()
        entry = {"role": label, "agent": agent, "seconds": round(ended - began)}
        try:
            used = agent_usage(wt, began, ended)
        except Exception as e:  # like append_jsonl: measuring must never cost the run
            say(f"== could not read what the {label} used: {e}")
            used = None
        if used:
            entry.update(used)
            said = [f"{used['calls']} calls"]
            if "output" in used:
                said.append(f"{short(tokens(used))} tokens ({short(used['output'])} out)")
            if "subagent_calls" in used:
                said.append(f"{used['subagent_calls']} subagent calls")
            if "cost" in used:
                said.append(f"${used['cost']:.4f}")
            if "credits" in used:
                said.append(f"{used['credits']:.2f} credits")
            say(f"== {label} used {', '.join(said)}, models {', '.join(used['models']) or 'unknown'}")
        usage.append(entry)
        if t is not None:
            try:
                over_budget(t, usage, say)
            except Exception as e:  # like the measuring itself: the budget must never cost the run, for now
                say(f"== could not check the budget: {e}")
    if t is not None and t.get("agent_limit") and limit_resume():
        reset, said = t.pop("agent_limit")
        raise UsageLimit(agent, reset, said)
    return code


def run_used(usage):
    """What a run's launches used so far, per budget measure; a measure no launch has a record of is left out."""
    used = {"seconds": sum(u.get("seconds") or 0 for u in usage)}
    if any("output" in u for u in usage):
        used["tokens"] = sum(tokens(u) for u in usage if "output" in u)
    for k in ("cost", "credits"):
        if any(k in u for u in usage):
            used[k] = round(sum(u.get(k) or 0 for u in usage), 6)
    return used


def budget_limits(agent, goal=None):
    """The run's limit for each budget measure, with where it comes from: the Goal's Budget, else BUDGET_TIMES the
    median of the agent's finished runs (at least BUDGET_FLOOR), else BUDGET_DEFAULT."""
    totals = {k: [] for k in BUDGET_TIMES}
    for line in (METRICS.read_text(errors="replace").splitlines() if METRICS.exists() else []):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict) and r.get("agent") == agent and r.get("blocked_by") not in AGENT_NEVER_RAN:
            for k, v in run_used(r.get("usage") or [{"seconds": r.get("seconds") or 0}]).items():
                totals[k].append(v)
    limits = {}
    for k, values in totals.items():
        if k in (goal or {}):
            limits[k] = (goal[k], "the Goal's Budget")
        elif len(values) >= BUDGET_MIN_RUNS:
            limits[k] = (max(BUDGET_TIMES[k] * median(values), BUDGET_FLOOR[k]),
                         f"{BUDGET_TIMES[k]} x the median of {len(values)} runs of {agent}")
        else:
            limits[k] = (BUDGET_DEFAULT[k], f"the default, under {BUDGET_MIN_RUNS} runs of {agent} measured")
    return limits


def budget_text(k, n):
    return {"seconds": lambda: f"{n / 3600:.1f}h" if n >= 3600 else f"{round(n / 60)}m",
            "tokens": lambda: f"{short(round(n))} tokens", "cost": lambda: f"${n:.2f}",
            "credits": lambda: f"{n:.2f} credits"}[k]()


def over_budget(t, usage, say, save=True, what=""):
    """An `over budget` event for each measure the run just went past its limit in, once per measure and run.
    Only the event, for now: the run goes on (docs/design.md, decision 18).
    save: False for what is no run (`task check`): what it told is kept in t only. what: the reason's first words."""
    told = (t.get("over_budget") or "").split()
    limits = budget_limits(t.get("agent") or "", t.get("budget") or None)
    over = [(k, n) for k, n in run_used(usage).items() if k not in told and n > limits[k][0]]
    if not over:
        return
    reason = what + "; ".join(f"used {budget_text(k, n)}, over {budget_text(k, limits[k][0])} ({limits[k][1]})"
                              for k, n in over)
    say(f"== over budget: {reason}")
    t["over_budget"] = " ".join(told + [k for k, _ in over])
    if save:
        save_run(t)
    emit(t, "over budget", reason=reason)


HELPERS = set()  # the agents running without a run (t=None: `task check`'s Goldfish), for Ctrl-C to stop
HELPERS_LOCK = threading.Lock()


def agent_process(agent, prompt, wt, say, t=None, resume=False, session=None):
    import queue
    proc = None
    if t is not None:
        t["agent_running"] = True  # never saved: tells cmd_run's signal handler there is an agent to stop
        # never saved either: whether task-hub itself stopped it (Ctrl-C) or the Watchdog did, and how many tool calls
        # it showed
        t["agent_stopped"], t["agent_silenced"], t["agent_steps"], t["agent_group"] = False, False, 0, 0
        t["agent_limit"] = None  # never saved either: the usage limit it said it hit (usage_limit)
        t["stopping"] = ""  # this one can be stopped again
    tail = collections.deque(maxlen=LIMIT_TAIL)  # its last lines of text, never its tool steps
    try:
        if t is not None:
            stop_left_commands(t, say)  # never two writers in one worktree: a cut-short agent's long test, say
        argv, env = windows_command(agent_command(agent, prompt, resume, session or new_session()))
        env.update(command_groups_env(t))
        argv = as_agent(argv, wt, [*pass_env(), *env])
        proc = subprocess.Popen(argv, cwd=wt, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", env=run_env(**env),
                                **AGENT_GROUP)
        if t is not None:
            t["agent_pid"], t["agent_started"] = str(proc.pid), now()
            t["agent_group"] = proc.pid  # never saved: kept after it ends, for what it left in its group (run_worker)
            save_run(t)
        else:
            with HELPERS_LOCK:
                HELPERS.add(proc)
        steps = STEPS.get(step_format(agent), Steps)(wt)
        lines = queue.Queue()  # read in a thread, so the watchdog runs while the agent is silent

        def read():
            try:
                for line in proc.stdout:
                    lines.put(line)
            finally:
                lines.put(None)
        threading.Thread(target=read, daemon=True).start()
        dog = Watchdog(proc, say)
        while True:
            try:
                line = lines.get(timeout=min(1.0, SILENT_CHECK))
            except queue.Empty:
                line = ""
            if line is None:
                break
            if line:
                if not is_heartbeat(line):
                    dog.heard()
                for shown in steps.read(line.rstrip("\n")):
                    say(shown)
                    if shown.lstrip().startswith("· "):  # tool_step's form (indented: a subagent's)
                        if t is not None and shown.startswith("· "):
                            t["agent_steps"] += 1
                    else:
                        tail.append(shown)
            if dog.watch():  # it stopped the agent: what left its group may hold the output open, so not read on
                if t is not None:
                    t["interrupted"], t["agent_silenced"] = "silent", True
                    save_run(t)
                break
        for shown in steps.close():
            say(shown)
            tail.append(shown)
        if dog.stopped is not None:
            return dog.stopped
        code = proc.wait()
        code = 1 if code == 0 and steps.failed else code
        if t is not None:  # claude -p may end an error result with exit 0: its result line says so
            t["agent_limit"] = usage_limit(tail, code != 0 or any(s.startswith("== claude ended with") for s in tail))
        return code
    except (KeyboardInterrupt, Interrupted) as e:  # Ctrl-C in the pane, or `task stop`; still push what it did
        if t is not None and isinstance(e, KeyboardInterrupt):  # before the wait for the agent to end
            t["stopping"] = "yes"
            with contextlib.suppress(OSError):  # a full disk must not leave the agent running
                save_run(t)
        code = stop_agent(proc) if proc else 130
        if t is not None:
            t["agent_stopped"] = True
        if isinstance(e, Interrupted):  # SIGHUP, SIGTERM: the whole run stops (cmd_run)
            raise
        say("== stopped with Ctrl-C")
        return code
    except OSError as e:
        if getattr(e, "winerror", None) == 206:  # Windows: the command line is over 32,767 characters, which
            # Python reports as FileNotFoundError: not "agent not found", which would send the human to the wrong fix
            say(f"agent cannot run: its command line is over Windows' 32,767 characters (a long goal or report): {e}")
        else:
            say(f"agent {'not found' if isinstance(e, FileNotFoundError) else 'cannot run'}: {e}")
        return 127
    except RuntimeError as e:  # windows_command: a batch file it cannot run
        say(f"agent cannot run: {e}")
        return 127
    finally:
        with HELPERS_LOCK:
            HELPERS.discard(proc)
        if t is not None:
            t["agent_running"] = False
            if t.get("agent_pid") and (proc is None or proc.returncode is not None):
                t["agent_pid"] = t["agent_started"] = ""  # nothing of it left to stop
                save_run(t)


def commands_dir(t):
    """runs/<id>.groups: a file for each process group the task's agents ran a tool command in, named after it and
    holding its leader's start time (worker/group-shell). It outlives the command, until the next stop_left_commands."""
    return RUNS / f"{t['id']}.groups"


def command_groups_env(t):
    """The variables that have worker/group-shell note the agent's tool commands, so that what a cut-short agent
    left running can be stopped (stop_left_commands): the folder for the notes; group-shell for pi's bash tool
    (pi/task-groups.ts, which the built-in [agents] pi loads); and group-shell as Claude Code's
    CLAUDE_CODE_SHELL_PREFIX, unless you set one or its path has " -" (where Claude Code would cut it).
    Agents with no such hook (codex, kiro) note nothing. None without a task, on Windows (no group-shell), and with
    [sandbox] mode = user (its user cannot write the notes here)."""
    if t is None or WINDOWS or sandbox_mode() != "off" or not os.access(GROUP_SHELL, os.X_OK):
        return {}  # never a shell the agent's commands cannot run in
    env = {"TASK_HUB_GROUPS": str(commands_dir(t)), "TASK_HUB_GROUP_SHELL": str(GROUP_SHELL)}
    if "CLAUDE_CODE_SHELL_PREFIX" not in os.environ and " -" not in str(GROUP_SHELL):
        env["CLAUDE_CODE_SHELL_PREFIX"] = str(GROUP_SHELL)
    return env


def stop_left_commands(t, say):
    """Stop what tool commands an earlier agent of the task left running, before another one starts. pi and Claude Code
    start each command in a process group of its own, which stopping the agent's group does not reach (lld.md 7): a
    long test cut short with its agent went on beside the resumed one. group-shell noted each group with its leader's
    start time, and the note outlives the command: a group is stopped only while that leader still lives, so neither
    an ended command nor a process the id went to since. The notes go. RuntimeError when a group does not stop."""
    d = commands_dir(t)
    if WINDOWS or not d.is_dir():
        return
    leaders = None
    for f in sorted(d.iterdir()):
        if not f.name.isdigit():  # a note being written (.<pid>)
            continue
        noted = ""
        with contextlib.suppress(OSError):
            noted = " ".join(f.read_text().split())
        if leaders is None:
            leaders = group_leaders()
        pgid = int(f.name)
        if not noted or leaders.get(pgid) != noted:
            continue
        if not stop_group(pgid, (signal.SIGTERM, signal.SIGKILL)):
            raise RuntimeError(f"a command an earlier agent left running (process group {pgid}) does not stop")
        say(f"== stopped process group {pgid}: a command an earlier agent left running")
    shutil.rmtree(d, ignore_errors=True)


def group_leaders():
    """{pgid: its leader's start time (ps lstart)} of the processes that lead their own process group; none when ps
    cannot run (then nothing is stopped: it cannot be told apart)."""
    try:
        r = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,lstart="], capture_output=True, text=True,
                           env={**os.environ, "LC_ALL": "C"})
    except OSError:
        return {}
    leaders = {}
    for fields in map(str.split, r.stdout.splitlines()):
        if len(fields) > 2 and fields[0] == fields[1] and fields[0].isdigit():
            leaders[int(fields[0])] = " ".join(fields[2:])
    return leaders


class Interrupted(BaseException):
    """SIGHUP or SIGTERM reached `_run` (its pane closed, a shutdown, kill) while an agent runs: agent_process stops
    the agent, and cmd_run ends. A BaseException, as KeyboardInterrupt: no `except Exception` stops it."""


def signal_agent(pid, sig):
    """Send sig to the agent's process group. With [sandbox] mode = user its processes are another user's, which
    this one may not signal: that user sends it too (sudo, the group's leader, is ours and passes it on)."""
    with contextlib.suppress(OSError):
        os.killpg(pid, sig)
    if sandbox_mode() != "off":
        with contextlib.suppress(OSError, RuntimeError):
            run(*as_agent(["kill", "-s", sig.name[3:], "--", f"-{pid}"]))


def stop_agent(proc):
    """Stop the agent and everything it started (AGENT_GROUP); its exit code. SIGTERM first, then after
    AGENT_STOP_SECONDS SIGKILL, also for what it started and left behind. Never waits without a limit."""
    if WINDOWS:
        run("taskkill", "/T", "/F", "/PID", str(proc.pid))
    else:
        signal_agent(proc.pid, signal.SIGTERM)
        try:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=AGENT_STOP_SECONDS)
        finally:  # a second Ctrl-C while it waits too
            # what it left behind: a group's id is never given out again while anything is left in it (POSIX)
            signal_agent(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=AGENT_STOP_SECONDS)
    return proc.returncode if proc.returncode is not None else -9


class Watchdog:
    """Stops what a silent agent waits on (decision 19). A log that is only quiet is no hang (docs/lessons.md): it
    acts only when the agent printed nothing for SILENT_SECONDS and its descendants used no CPU since the last check
    (ps), so a long test or build that works without printing is left alone. Then the descendants, never the agent
    itself, get SIGTERM and AGENT_STOP_SECONDS later SIGKILL; the agent sees its command fail and goes on. Still
    silent, and its descendants still idle, SILENT_GRACE after that (after SILENT_SECONDS when there was nothing to
    stop), the agent's whole group is stopped (stop_agent). Without ps (Windows) whether the descendants use CPU is
    unknown, so the watchdog stops nothing: silence alone is no hang."""

    def __init__(self, proc, say):
        self.proc, self.say = proc, say
        self.stopped = None  # the agent's exit code, once the watchdog stopped it
        self.kill, self.kill_at = {}, 0.0  # descendants sent SIGTERM, to get SIGKILL at kill_at if still there
        self.heard()

    def heard(self):
        """The agent printed a line: it is not silent."""
        self.last, self.checked, self.before, self.cut_at = time.monotonic(), 0.0, None, None

    def watch(self):
        """Called after each line and each second without one. True once it stopped the agent itself."""
        at = time.monotonic()
        if self.kill and at >= self.kill_at:
            left = [pid for pid in self.kill if pid in (agent_descendants(self.proc.pid) or {})]
            signal_pids(left, signal.SIGKILL)
            self.kill = {}
        silent = at - self.last
        # ps starts one check early, so the first decision at SILENT_SECONDS has a check before it to compare with
        if silent < SILENT_SECONDS - SILENT_CHECK or at - self.checked < SILENT_CHECK:
            return False
        self.checked = at
        before, self.before = self.before, agent_descendants(self.proc.pid)
        seen = self.before
        idle = seen is not None and seen == before  # the same processes, none with more CPU time
        if silent < SILENT_SECONDS:
            return False
        if idle and seen and self.cut_at is None:
            self.cut_at = at
            self.kill, self.kill_at = seen, at + AGENT_STOP_SECONDS
            shown = ", ".join(f"{pid} {name}" for pid, (_cpu, name) in sorted(seen.items()))
            self.say(f"== watchdog: no output for {span(silent)} and no CPU used by what the agent started: "
                     f"stopping it ({shown})")
            signal_pids(seen, signal.SIGTERM)
        elif idle and at - (self.last + SILENT_SECONDS if self.cut_at is None else self.cut_at) >= SILENT_GRACE:
            self.say(f"== watchdog: no output for {span(silent)}: stopping the agent")
            self.stopped = stop_agent(self.proc)
            return True
        return False


def span(seconds):
    return f"{seconds / 60:.0f} min" if seconds >= 120 else f"{seconds:.0f} s"


def agent_descendants(pid):
    """{pid: (CPU seconds, command name)} of what the agent started and what is left in its group (AGENT_GROUP),
    the agent itself left out, from `ps -o time`; None when ps cannot be run (Windows). With [sandbox] mode = user
    the agent is under sudo: each sudo with one child is passed through to it."""
    if WINDOWS:
        return None
    try:
        r = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat=", "-o", "time=",
                            "-o", "comm="],
                           capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    table = {}
    for line in r.stdout.splitlines():
        with contextlib.suppress(ValueError):
            p, parent, group, stat, cpu, name = line.split(None, 5)
            if not stat.startswith("Z"):  # exited, only its status left for its parent: nothing to stop
                table[int(p)] = (int(parent), int(group), cpu_seconds(cpu), Path(name.strip()).name)
    children = {}
    for p, (parent, *_rest) in table.items():
        children.setdefault(parent, []).append(p)
    agent = [pid]
    while agent[-1] in table and table[agent[-1]][3] == "sudo" and len(children.get(agent[-1], [])) == 1:
        agent.append(children[agent[-1]][0])
    found, todo = set(), list(children.get(agent[-1], [])) + [p for p, v in table.items() if v[1] == pid]
    while todo:
        p = todo.pop()
        if p not in found and p not in agent and p != os.getpid():
            found.add(p)
            todo += children.get(p, [])
    return {p: (table[p][2], table[p][3]) for p in found}


def cpu_seconds(s):
    """ps's `time`: [[dd-]hh:]mm:ss, with hundredths on macOS (0:01.25)."""
    days, _, clock = s.rpartition("-")
    seconds = sum(float(x) * 60 ** i for i, x in enumerate(reversed(clock.split(":"))))
    return (int(days) if days else 0) * 86400 + seconds


def signal_pids(pids, sig):
    """Send sig to these processes. With [sandbox] mode = user they may be another user's: that user sends it too."""
    for pid in pids:
        with contextlib.suppress(OSError):
            os.kill(pid, sig)
    if pids and sandbox_mode() != "off":
        with contextlib.suppress(OSError, RuntimeError):
            run(*as_agent(["kill", "-s", sig.name[3:], "--", *map(str, pids)]))


def step_format(name):
    """Which CLI's JSON events the agent's command asks for, as the built-in commands do: "claude" or "kiro" for
    --output-format stream-json (kiro when the command runs kiro-cli), "codex" for `codex exec --json`, "pi" for
    `pi --mode json`, or None for text. Only the command is looked at, never the prompt: a goal may well mention
    these flags."""
    parts = shlex.split(config()["agents"].get(name, ""))
    programs = {re.sub(r"\.(exe|cmd)$", "", Path(p).name, flags=re.I) for p in parts}
    given = lambda flag, value: f"{flag}={value}" in parts or any(
        a == flag and b == value for a, b in zip(parts, parts[1:]))
    if given("--output-format", "stream-json"):
        return "kiro" if programs & {"kiro-cli", "kiro-cli-chat"} else "claude"
    if "codex" in programs and "exec" in parts and "--json" in parts:
        return "codex"
    if "pi" in programs and given("--mode", "json"):
        return "pi"
    return None


def cut(s):
    """One step as one log line of at most LOG_LINE_MAX characters."""
    return s if len(s) <= LOG_LINE_MAX else s[:LOG_LINE_MAX - 3] + "..."


def first_line(text):
    return next((t.strip() for t in text.splitlines() if t.strip()), "")


class Steps:
    """An agent's output as log lines: as it came, for a command that prints text. The subclasses read one CLI's
    JSON events (step_format) into a line per tool call (`· <tool>: <target>`, tool_step) and per text (its first
    line), the final answer in full, and nothing for tool results, thinking, or bookkeeping. There, a line that is
    not JSON stays as it is, and JSON of a type or shape we do not know is kept, cut to LOG_LINE_MAX."""
    failed = False  # the events said the run failed, which the CLI's exit code may not (pi --mode json exits 0)

    def __init__(self, wt):
        self.wt = wt

    def lines(self, line):
        return [line]

    def end(self):
        """What is still held back when the output ends."""
        return []

    # What agent_process calls. Showing the output must never cost the run, whatever a CLI prints: a reader that
    # breaks (any exception, on a shape we do not know) keeps the line as it came, and the run goes on.
    def read(self, line):
        try:
            return self.lines(line)
        except Exception:
            return [cut(line)]

    def close(self):
        try:
            return self.end()
        except Exception as e:
            return [cut(f"== cannot show the end of the agent's output ({type(e).__name__}: {e})")]


class ClaudeSteps(Steps):
    def lines(self, line):
        return stream_json_lines(line, self.wt)


class JsonSteps(Steps):
    def lines(self, line):
        try:
            d = json.loads(line)
        except ValueError:
            return [line]
        if not isinstance(d, dict) or "type" not in d:
            return [line]
        try:
            shown = self.event(d)
        except (KeyError, TypeError, AttributeError, IndexError):  # a shape we do not know
            shown = None
        return [cut(line)] if shown is None else shown

    def event(self, d):
        """The log lines for one event, or None for a type we do not know."""
        return None


class CodexSteps(JsonSteps):
    """`codex exec --json` (checked on codex-cli 0.160.0): items that start and complete. A tool call is shown when
    it starts. A message is held until the next item: then its first line is shown, or, when the turn ends, all of
    it, as `codex exec` prints its last message."""
    NAMES = {"command_execution": "shell", "file_change": "apply_patch", "todo_list": "update_plan"}

    def __init__(self, wt):
        super().__init__(wt)
        self.said, self.started, self.error = "", set(), None

    def held(self):
        first, self.said = first_line(self.said), ""
        return [cut(first)] if first else []

    def end(self):
        said, self.said = self.said, ""
        return said.splitlines()

    def event(self, d):
        kind = d["type"]
        if kind in ("thread.started", "turn.started", "item.updated"):
            return []
        if kind == "turn.completed":
            return self.end()
        if kind in ("error", "turn.failed"):
            message = str((d["error"] if kind == "turn.failed" else d)["message"])
            if message == self.error:  # codex says it twice: the error, then the failed turn
                return []
            self.error = message
            return self.held() + f"ERROR: {message}".splitlines()
        if kind not in ("item.started", "item.completed"):
            return None
        item = d["item"]
        if item["type"] == "agent_message":
            shown, self.said = self.held(), str(item.get("text") or "")
            return shown
        if item["type"] == "reasoning":
            return []
        if item["type"] == "error":  # a warning: the turn goes on
            return self.held() + [cut(f"warning: {item['message']}")]
        if item["id"] in self.started:
            return []
        self.started.add(item["id"])
        return self.held() + [cut(f"· {self.step(item)}")]

    def step(self, item):
        kind = item["type"]
        if kind == "command_execution":
            return tool_step("shell", {"command": unwrapped(item["command"])}, self.wt)
        if kind == "file_change":
            paths = ", ".join(shown_path(c["path"], self.wt) for c in item.get("changes") or [])
            return f"apply_patch: {paths}" if paths else "apply_patch"
        if kind == "mcp_tool_call":
            return tool_step(f"{item['server']}.{item['tool']}", item.get("arguments"), self.wt)
        if kind == "web_search":
            return tool_step("web_search", {"query": item.get("query")}, self.wt)
        return self.NAMES.get(kind, kind)


def unwrapped(command):
    """`/bin/zsh -lc 'cargo test'`, as codex reports the commands it runs: `cargo test`."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return command
    if len(parts) == 3 and Path(parts[0]).name in ("sh", "bash", "zsh") and parts[1] in ("-c", "-lc"):
        return parts[2]
    return command


class PiSteps(JsonSteps):
    """`pi -p --mode json` (checked on pi 1.1.0 and 1.4.0). A tool call is shown when it starts to run, and the text
    of a message that calls tools by its first line. The last message of a run is held: pi may compact its context and go
    on (after a context overflow or an answer cut short), and then it is shown by its first line. When pi settles, or
    the output ends, the held one is shown in full, as `pi -p` prints it, or why it failed: `pi -p` then exits 1,
    but pi --mode json exits 0, so `failed` is set."""
    QUIET = {"session", "turn_start", "turn_end", "message_start", "message_update", "tool_execution_update",
             "tool_execution_end", "queue_update", "entry_appended", "session_info_changed", "thinking_level_changed",
             "compaction_end", "auto_retry_end"}

    def __init__(self, wt):
        super().__init__(wt)
        self.last = None

    def end(self):
        last, self.last = self.last, None
        if last is None:
            return []
        self.failed = last.get("stopReason") in ("error", "aborted")
        if self.failed:
            return f"== pi ended with {last['stopReason']}: {last.get('errorMessage') or 'no message'}".splitlines()
        return self.text(last).splitlines()

    @staticmethod
    def text(message):
        return "\n".join(b["text"] for b in message["content"] if b.get("type") == "text")

    def event(self, d):
        kind = d["type"]
        if kind in self.QUIET:
            return []
        indent = "  " if d.get("parentToolCallId") else ""  # a subagent's step
        if kind == "tool_execution_start":
            return [cut(f"{indent}· {tool_step(d.get('toolName') or 'tool', d.get('args'), self.wt)}")]
        if kind == "message_end":
            m = d["message"]
            if m.get("role") != "assistant" or not any(b.get("type") == "toolCall" for b in m["content"]):
                return []  # the last message is shown whole at the end
            first = first_line(self.text(m))
            return [cut(indent + first)] if first else []
        if kind == "agent_start":  # pi goes on after compacting: the held message was not the last
            last, self.last = self.last, None
            first = "" if indent or last is None or last.get("stopReason") == "error" else first_line(self.text(last))
            return [cut(first)] if first else []
        if kind == "agent_end":
            last = (d.get("messages") or [{}])[-1]
            if not indent and not d.get("willRetry") and last.get("role") == "assistant":
                self.last = last
            return []
        if kind == "agent_settled":
            return [] if indent else self.end()
        if kind == "auto_retry_start":
            return [cut(f"== pi retries ({d.get('attempt')}/{d.get('maxAttempts')}): {d.get('errorMessage')}")]
        if kind == "compaction_start":
            return [f"== pi compacts its context ({d.get('reason')})"]
        return None


class KiroSteps(JsonSteps):
    """kiro-cli's --output-format stream-json (checked on kiro-cli 2.28.0): ACP session updates. The text comes in
    chunks. What came before a tool call is shown by its first line, and what came after the last one, the final
    answer, in full when the run finishes."""
    QUIET = {"tool_call_update", "agent_thought_chunk", "user_message_chunk", "plan", "available_commands_update",
             "current_mode_update"}

    def __init__(self, wt):
        super().__init__(wt)
        self.text = ""

    def end(self):
        text, self.text = self.text, ""
        return text.splitlines()

    def event(self, d):
        kind = d["type"]
        if kind in ("runStarted", "metadata"):
            return []
        if kind == "runFinished":
            data = d["data"]
            ended = [] if data.get("status") == "success" else [
                f"== kiro ended with {data.get('status')} ({data.get('stopReason')})"]
            return self.end() + ended
        if kind == "runError":
            self.failed = True
            return self.end() + f"== kiro ended with an error: {d['data'].get('message')}".splitlines()
        if kind != "sessionUpdate":
            return None
        update = d["data"]["update"]
        what = update["sessionUpdate"]
        if what == "agent_message_chunk":
            self.text += update["content"].get("text") or ""
            return []
        if what == "tool_call":
            first, self.text = first_line(self.text), ""
            return ([cut(first)] if first else []) + [cut(f"· {self.step(update)}")]
        return [] if what in self.QUIET else None

    def step(self, update):
        """`shell: cargo test`, `read: src/x.rs`: kiro-cli's name for the tool, and its command or file."""
        name = ((update.get("_meta") or {}).get("kiro") or {}).get("toolName") or update.get("kind") or "tool"
        args = dict(update["rawInput"]) if isinstance(update.get("rawInput"), dict) else {}
        if update.get("kind") != "execute":
            args.pop("command", None)  # write's "create" or "strReplace", not a command
        if not isinstance(args.get("path"), str) and update.get("locations"):
            args["path"] = update["locations"][0].get("path")
        return tool_step(name, args, self.wt)


STEPS = {"claude": ClaudeSteps, "codex": CodexSteps, "pi": PiSteps, "kiro": KiroSteps}


def stream_json_lines(line, wt):
    """The log lines for one line of Claude Code's stream-json: one per tool call and per text (its first line), the
    final result in full, and nothing for the rest (tool results, hooks, system). A line that is not JSON stays as
    it is. No tool result and no input beyond the one shown reaches the log, and no step is over LOG_LINE_MAX.
    JSON of another type or shape (a newer Claude Code) is kept, cut to LOG_LINE_MAX."""
    try:
        d = json.loads(line)
    except ValueError:
        return [line]
    if not isinstance(d, dict) or "type" not in d:
        return [line]
    # hooks, tool results, partial messages, that a tool still runs
    if d["type"] in ("system", "user", "rate_limit_event", "stream_event", "tool_progress"):
        return []
    try:
        if d["type"] == "result":
            text = d.get("result") if isinstance(d.get("result"), str) else ""
            ended = [f"== claude ended with {d.get('subtype') or 'an error'}"] if d.get("is_error") else []
            return text.splitlines() + ended
        if d["type"] != "assistant":
            return [cut(line)]
        indent = "  " if d.get("parent_tool_use_id") else ""  # a subagent's step
        shown = []
        for block in d["message"]["content"]:
            if block.get("type") == "tool_use":
                shown.append(f"{indent}· {tool_step(block.get('name') or 'tool', block.get('input'), wt)}")
            elif block.get("type") == "text":
                first = first_line(block["text"])
                shown += [indent + first] if first else []
        return [cut(s) for s in shown]
    except (KeyError, TypeError, AttributeError):  # a shape we do not know
        return [cut(line)]


def is_heartbeat(line):
    """Whether it is Claude Code's word, every 30 seconds, that a tool still runs. It comes just the same while the tool
    hangs, so it is no sign of work to the Watchdog."""
    if '"heartbeat"' not in line:
        return False
    try:
        d = json.loads(line)
    except ValueError:
        return False
    return isinstance(d, dict) and d.get("type") == "tool_progress" and d.get("heartbeat") is True


def tool_step(name, args, wt):
    """`Bash: cargo test`, `Edit: src/x.rs`, `Grep: "pattern"`: the tool and the one input that says what it does."""
    if not isinstance(args, dict):  # no input, or one of a shape we do not know: only the name
        return name
    for key in ("command", "file_path", "notebook_path", "pattern", "url", "query", "description", "skill", "path"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            break
    else:
        return name
    lines = value.strip().splitlines()
    value = lines[0] + " ..." * (len(lines) > 1)
    if key in ("file_path", "notebook_path", "path"):
        value = shown_path(value, wt)
    return f'{name}: "{value}"' if key == "pattern" else f"{name}: {value}"


def shown_path(path, wt):
    """The path from the worktree when it is in it. The agents give the real path (/private/var on macOS)."""
    for base in (os.path.realpath(wt), str(wt)):
        try:
            return Path(path).relative_to(base).as_posix()
        except ValueError:
            continue
    return path


def build_review_prompt(t, goal, report, diff, sent=(), comments="", auditor=None, readiness="", instructions=""):
    """sent: the findings earlier reviews of this run sent the agent back with. comments: what people wrote since the
    earlier run (comments_file). auditor: (name, what each auditor is told, its persona) for one Goldfish auditor
    ([runner] review_mode = goldfish), which gets readiness (`task check`'s comment on the Goal, if any) and never the
    agent's report; None: the one reviewer, which gets the report. instructions: in place of worker/REVIEW.md's
    first part (`task review --instructions-file`, a trial only)."""
    own, about_comments, about_sent, _ = instruction_parts(WORKER_REVIEW, 4)
    instructions = instructions.strip() or own
    limit, diff = clip_diff(diff)
    if auditor:
        name, about, persona = auditor
        head = [instructions, "", f"# Goldfish review: {name}", "", about, "", persona]
        given = ["", "# Readiness check of the Goal", "",
                 clip_text(readiness.replace(READINESS_MARK, "").strip(), limit // 2)] if readiness else []
    else:
        head, given = [instructions], ["", "# Agent report", "", report.strip() or "(no report)"]
    return "\n".join([*head, "", "# Task", "", f"Task {t['id']}: {t['title']}",
                      f"Repository: {t['repo']}", f"Branch: {t['branch']}", "", "## Goal", "",
                      goal.strip(), *(["", about_comments, "", comments] if comments else []),
                      *(["", about_sent, "", *sent] if sent else []),
                      *given, "", "# Diff", "", "```diff", diff, "```", ""])


def clip_diff(diff):
    """(the prompt's limit of a diff, the diff cut to it)."""
    limit = 12000 if WINDOWS else 20000  # Windows: the whole prompt goes on a command line of 32,767 characters
    return limit, diff[:limit] + "\n... (diff truncated)\n" if len(diff) > limit else diff


def build_re_review_prompt(t, goal, diff, tree, sent, minor=(), comments=""):
    """The prompt of a review after a retry that reads only the findings the last review sent the work back with
    (sent; minor: its Known issues) and diff, the change since the worktree it saw (tree, review_scope):
    worker/REVIEW.md's fifth and sixth parts in place of its first. No report, in either [runner] review_mode: the
    re-review jyoka/tasks#404 measured had none, and it runs the tests itself (task-hub has no result of its own to
    give: the log keeps the steps, not their output, and the CI runs once the PR is open)."""
    _, about_comments, about_sent, _, instructions, about_no_report = instruction_parts(WORKER_REVIEW, 6)
    _, diff = clip_diff(diff)  # cut: the re-reviewer can run the git diff itself
    return "\n".join([instructions, "", about_no_report, "", "# Task", "",
                      f"Task {t['id']}: {t['title']}", f"Repository: {t['repo']}", f"Branch: {t['branch']}", "",
                      "## Goal", "", goal.strip(), *(["", about_comments, "", comments] if comments else []),
                      "", about_sent, "", *sent,
                      *(["", "## Known issues of the earlier review", "", *minor] if minor else []),
                      "", "# Diff since the earlier review", "",
                      f"The earlier review saw the git tree {tree}: `git diff {tree}` shows this change in full.", "",
                      "```diff",
                      diff if diff.strip() else "(no change since the earlier review)", "```", ""])


def build_light_review_prompt(t, goal, diff, sent=(), comments=""):
    """The prompt of a light review (light_scope): worker/REVIEW.md's seventh part in place of its first, then the
    task, the comments and the findings sent back as build_review_prompt has them, and the diff. No report: the
    review jyoka/tasks#404 measured read the Goal and the diff only."""
    _, about_comments, about_sent, _, _, _, instructions = instruction_parts(WORKER_REVIEW, 7)
    _, diff = clip_diff(diff)  # cut: the light reviewer may read the changed files for the rest
    return "\n".join([instructions, "", "# Task", "", f"Task {t['id']}: {t['title']}", f"Repository: {t['repo']}",
                      f"Branch: {t['branch']}", "", "## Goal", "", goal.strip(),
                      *(["", about_comments, "", comments] if comments else []),
                      *(["", about_sent, "", *sent] if sent else []), "", "# Diff", "", "```diff", diff, "```", ""])


def light_scope(t):
    """The Scope line of a light review when the next review reading the whole PR is one ([runner] light_review =
    docs, not a research task, and every file the PR changes is a document: is_doc), else ""."""
    if t.get("research") or light_review() == "off":
        return ""
    files = pr_files(t)
    if not files or not all(map(is_doc, files)):
        return ""
    return f"Scope: a light review of the Goal and the diff: every changed file is a document " \
           f"({plural(len(files), 'file', 'files')})"


def review_scope(t, state):
    """What the next review reads ([runner] re_review): ("delta", note, diff) only the findings sent back and diff, the
    change since the review that sent them (state["tree"], the worktree it saw), when the work was sent back, it is
    not a research task (its report is the deliverable), and that change is within RE_REVIEW_LINES and
    RE_REVIEW_FILES; else ("full", note, ""), the whole pull request. note: the Scope line of the review's section,
    "" when there is nothing to tell (a first review, re_review = full)."""
    if not state.get("sent") or not state.get("tree") or t.get("research") or re_review() == "full":
        return "full", "", ""
    wt = t["worktree"]
    size = change_size(t, wt, state["tree"])
    diff = git_shared(wt, "diff", "--cached", state["tree"], "--") if size else None  # staged by change_size
    if not diff or diff.returncode:  # the tree is gone (a git gc during a long wait): the change cannot be told
        return "full", "Scope: the whole pull request: the change since the earlier review cannot be read", ""
    lines, files = size
    size = f"{lines} changed line{'s' * (lines != 1)} in {files} file{'s' * (files != 1)}"
    if lines > RE_REVIEW_LINES or files > RE_REVIEW_FILES:
        return "full", (f"Scope: the whole pull request: the change since the earlier review ({size}) is past the "
                        f"line of a re-review (more than {RE_REVIEW_LINES} changed lines or {RE_REVIEW_FILES} files)"), ""
    return "delta", f"Scope: the findings sent back and the change since the earlier review ({size}), not the whole " \
                    "pull request", diff.stdout


def review_auditors():
    """worker/REVIEW.md's Goldfish part as (what each auditor is told, {auditor: its persona})."""
    part = instruction_parts(WORKER_REVIEW, 4)[3]
    about, _, personas = part.partition("\n## ")
    named = dict((n.strip(), text.strip()) for n, text in re.findall(r"(?ms)^## ([^\n]+)\n(.*?)(?=^## |\Z)",
                                                                     "## " + personas))
    if not personas or not named:
        raise RuntimeError(f"{home(WORKER_REVIEW)} names no Goldfish auditor (a `## ` heading in its fourth part)")
    return about.strip(), named


def run_review(t, report, say, usage=None, state=None):
    """The reviewer's verdict on the PR, or None when no reviewer is set or there is nothing to review.
    state: review_loop's (state["sent"]: the findings earlier reviews of this run sent the agent back with); after a
    retry, the review reads only those and the change since, or the whole PR again (review_scope). A review of the
    whole PR when it changes documents alone is a light one, of the Goal and the diff (light_scope)."""
    state = state or {}
    reviewer = helper_agent(t, "reviewer")  # "agent": the task's own agent, in a fresh context
    if not reviewer:
        return None
    if not config().has_option("agents", reviewer):
        raise RuntimeError(f'unknown reviewer "{reviewer}" in the config')
    wt = Path(t["worktree"])
    diff = staged_diff(t)
    if not diff.strip():
        if not t.get("research"):
            return None  # finish() blocks it as "changed no files"
        diff = "(no file changes: this is a research task, and the agent's report above is the deliverable)"
    set_stage(t, "review")
    i = issue(t)
    comments = comments_file(t).read_text().strip() if comments_file(t).exists() else ""
    # a research task's report is its deliverable: a review without it would have nothing to judge. Otherwise the
    # Goal's `Review:` line, as the Goal reads now, over [runner] review_mode
    mode = "agent" if t.get("research") else goal_setting(i["body"], "review", REVIEW_MODES) or review_mode()

    def launch(prompt, label, hide=mode == "goldfish"):
        shared_unlink(wt / REVIEW_FILE)
        hide_notes(t)  # in every review mode
        if hide:  # out of the prompt, and out of the worktree the auditor (light reviewer, re-reviewer) inspects
            hide_report(t)
        try:
            snap = hold_snapshot(t)
            code = run_agent_process(reviewer, prompt, wt, say, label, usage, t)
            return review_result(label, code, release_snapshot(t, snap), agent_file(wt / REVIEW_FILE))
        finally:
            unhide_report(t)
            unhide_notes(t)
    sent = state.get("sent", [])
    scope, note, since = review_scope(t, state)
    light = light_scope(t) if scope == "full" else ""
    if light:
        scope, note = "light", light
    if note:
        say(f"== {note}")
    if scope == "light":  # one reviewer, in either mode, of the Goal and the diff: the review jyoka/tasks#404 measured
        result = launch(build_light_review_prompt(t, i["body"], diff, sent, comments), "light reviewer", hide=True)
        result.mode = mode
    elif scope == "delta":  # one reviewer, in either mode, without the report: the re-review jyoka/tasks#404
        # measured. It checks the last review's findings (state["fixes"]): the earlier ones that review found fixed
        # are not in its change since
        result = launch(build_re_review_prompt(t, i["body"], since, state["tree"], state.get("fixes") or sent,
                                               state.get("minor", []), comments), "re-reviewer", hide=True)
        result.mode = mode
    else:
        result = review_by(mode, launch, t, i["body"], report, diff, sent, comments, i.get("readiness_comment", ""),
                           say)
    result.scope, result.scope_note = scope, note
    return result


def review_by(mode, launch, t, goal, report, diff, sent=(), comments="", readiness="", say=print, instructions=""):
    """The review in mode: one reviewer given the agent's report (agent), or each Goldfish auditor of worker/REVIEW.md
    in a fresh context of its own, one after another, never given the report, and their results combined (goldfish).
    launch(prompt, label): one reviewer launch's ReviewResult (review_result). instructions: build_review_prompt's."""
    if mode == "agent":
        result = launch(build_review_prompt(t, goal, report, diff, sent, comments, instructions=instructions),
                        "reviewer")
    else:
        about, auditors = review_auditors()
        found = {}
        for name, persona in auditors.items():  # in turn: the worktree, [setup] and the usage measured are the run's
            found[name] = launch(build_review_prompt(t, goal, "", diff, sent, comments, (name, about, persona),
                                                     readiness, instructions), name)
            say(f"== {name}: {found[name].verdict or 'missing'}")
        result = combine_reviews(found)
    result.mode = mode
    return result


def review_result(label, code, edited, text):
    """One reviewer launch's ReviewResult: blocked when it changed files (edited) or wrote no REVIEW_FILE (text None)."""
    who = label[:1].upper() + label[1:]
    if edited:
        return ReviewResult(f"## Verdict\n\nblocked\n\n## Review\n\n{who} changed files; its edits were undone. "
                            "Reviewers must only inspect the worktree.")
    if text is None:
        return ReviewResult(f"## Verdict\n\nblocked\n\n## Review\n\n{who} exited {code} without writing {REVIEW_FILE}.")
    return ReviewResult(text)


RETRY_ASK = "Revise the work once, update .task-report.md, and stop."


def review_loop(t, report, code, say, record, resume_at="", why=""):
    """Review before the PR; on "needs changes", send the work back to the agent, up to [runner] review_retries times.
    Returns (report, code, review section, blocked).

    Sending back stops early when it is not getting anywhere (review_stop): a finding comes back after the retry it
    was sent back with, or the retries' changes are not getting smaller; and after a retry, a review with few blocking
    findings left goes to a person ([runner] review_stop_blocking). A review that stops it blocks the card, and its
    section ends with Suggested instructions for the next run.
    Each verdict goes into record["reviews"] (what it read into record["review_scopes"]), record["retries"] counts
    the retries (record["retried"]: any), and record["review_stop"] says why the last "needs changes" was not sent
    back. Each launch is measured into record["usage"].
    resume_at, why: a resumed run (relaunch) goes on from its review ("review": review_attempt says which) or from
    its retry ("retry", with the retry's prompt as it was saved, then the next review), cut short for why.
    """
    wt = Path(t["worktree"])
    attempt = int(t.get("review_attempt") or 0) if resume_at in ("review", "retry") else 0
    state = {"sent": [], "sizes": [], "tree": "", "fixes": [], "minor": []}
    if attempt and review_state_file(t).exists():
        state.update(json.loads(review_state_file(t).read_text()))
    record["retries"], record["retried"] = attempt, attempt > 0
    if resume_at == "retry":
        feedback = retry_file(t).read_text()
        section = feedback.rpartition("\n# Automated review feedback\n\n")[2].rpartition(f"\n\n{RETRY_ASK}")[0]
        code, report = review_retry(t, feedback, state, say, record, why)
        if not report.strip() or AgentReport(report).blocked:
            return report, code, section, ""
    elif not report.strip() or AgentReport(report).blocked:  # finish() blocks these anyway
        return report, code, "", ""
    while True:
        t["review_attempt"] = str(attempt)
        review = run_review(t, report, say, record["usage"], state)
        if review is None:
            return report, code, "", ""
        review.attempt = attempt + 1
        say(f"== reviewer verdict: {review.verdict or 'missing'}")
        record["reviews"].append(review.verdict or "missing")
        record["review_scopes"].append(review.scope)
        record["review_mode"], record["review_verdict"] = review.mode, review.field_verdict
        if review.passed:
            return report, code, review.issue_section(), ""
        if not review.needs_changes:
            return report, code, review.issue_section(), review.blocked_line()
        stop, record["review_stop"] = review_stop(review, state, attempt)
        if stop:
            say(f"== {stop}")
            return (report, code, review.issue_section() + "\n\n" + review.suggested_instructions(stop, state["sent"]),
                    review.blocked_line(stop))
        feedback = "\n".join([prompt_file(t).read_text(), "", "# Automated review feedback", "",
                              review.issue_section(), "", RETRY_ASK, ""])
        attempt += 1
        record["retries"], record["retried"] = attempt, True
        retry_file(t).write_text(feedback)  # before the stage: a run resumed during the retry reads it
        set_aside_report(t, "drafts", say)  # a retry that dies must not pass for the first run's report
        save_run(t)
        t["head"] = git_shared(wt, "rev-parse", "HEAD").stdout.strip()
        state = {"sent": state["sent"] + review.findings, "sizes": state["sizes"], "tree": staged_tree(t, wt),
                 "fixes": review.findings, "minor": list_items(review.minor)}
        write_atomic(review_state_file(t), json.dumps(state))
        t["review_attempt"] = str(attempt)  # the retry's number, then the next review's
        set_stage(t, "retry")
        code, report = review_retry(t, feedback, state, say, record)
        if not report.strip() or AgentReport(report).blocked:
            return report, code, review.issue_section(), ""


def review_retry(t, feedback, state, say, record, why=""):
    """The agent's retry after a "needs changes" review: (its exit code, its report). The size of its change (the
    lines it added and removed since state["tree"], the worktree before it) goes into state, for review_stop."""
    wt = Path(t["worktree"])
    code = run_worker(t, feedback, "retry", "agent retry after review", say, record, why)
    if state["tree"]:  # none: a run resumed in a retry it started before task-hub kept the tree
        state["sizes"].append(changed_lines(t, wt, state["tree"]))
        write_atomic(review_state_file(t), json.dumps(state))
    return code, agent_file(wt / REPORT_FILE) or ""


def review_stop(review, state, retries):
    """Why a "needs changes" review is not sent back again ("" to send it back), and the word for record["review_stop"]:
    the limit ([runner] review_retries) is reached, the retries are not getting anywhere (a finding came back after
    the retry it was sent back with, the last retry changed nothing, or it changed as much as the one before it or
    more: the change is not converging), or a retry brought the blocking findings down to [runner]
    review_stop_blocking or fewer, which a person decides. docs/task-format.md defines these, in this order."""
    limit, sizes, done = review_retries(), state["sizes"], f"after {plural(retries, 'retry', 'retries')}"
    few, blocking = review_stop_blocking(), len(review.findings)
    if retries and review.repeated(state["sent"]):
        return f"automated review stopped {done}: a finding came back after the retry it was sent back with", "repeated"
    if retries and sizes and sizes[-1] == 0:
        return f"automated review stopped {done}: the last retry changed no files", "no change"
    if len(sizes) > 1 and sizes[-1] >= sizes[-2]:
        return (f"automated review stopped {done}: the retries' changes are not getting smaller "
                f"({' then '.join(map(str, sizes[-2:]))} changed lines)", "not converging")
    if retries and blocking <= few:
        return (f"automated review stopped {done}: {plural(blocking, 'blocking finding', 'blocking findings')} left, "
                f"[runner] review_stop_blocking = {few} or fewer go to a person"), "few blocking"
    if retries >= limit:
        return (f"automated review did not pass {done}" if limit else
                "automated review: needs changes ([runner] review_retries = 0: it is never sent back)"), "limit"
    return "", ""


def plural(n, one, many):
    return f"{'one' if n == 1 else n} {one if n == 1 else many}"


def staged_tree(t, wt):
    """The worktree as git would commit it now: a tree object, to measure what the next agent changes in it."""
    stage_all(t, wt)
    return git_shared(wt, "write-tree", check=True).stdout.strip()


def changed_lines(t, wt, tree):
    """Lines added and removed in the worktree since tree (staged_tree); a binary file counts as one."""
    return (change_size(t, wt, tree) or (0, 0))[0]


def change_size(t, wt, tree):
    """(changed_lines, the number of files changed) in the worktree since tree; None when git cannot tell."""
    stage_all(t, wt)
    numstat = git_shared(wt, "diff", "--cached", "--numstat", tree, "--")
    if numstat.returncode:
        return None
    rows = [line.split("\t") for line in numstat.stdout.splitlines() if line.count("\t") >= 2]
    return sum(int(a) + int(r) if a.isdigit() and r.isdigit() else 1 for a, r, *_ in rows), len(rows)


def run_worker(t, prompt, stage, label, say, record, resumed_why=""):
    """The task's agent at stage (agent, retry); its exit code. Killed by something other than task-hub (POSIX: a
    negative code; never Ctrl-C) or stopped by the Watchdog, it is started again in place, once (MAX_RESUMES) for
    the whole run.
    resumed_why: this `_run` was itself started again (relaunch) to go on with it, cut short for that reason."""
    if resumed_why:
        return run_resumed_worker(t, prompt, stage, label, say, record, resumed_why)
    first = prompt  # a resume goes on from the prompt without these notes: it reads the notes as they are then
    if stage == "agent":  # notes already there are an earlier run's that ended without a report
        first = "\n".join([prompt.rstrip("\n"), "", *notes_section(read_notes(t))])
    code = run_agent_process(t["agent"], first, Path(t["worktree"]), say, label, record["usage"], t,
                             session=start_session(t, stage))
    # Windows: an exit code never says a signal ended it
    if WINDOWS or code >= 0 or t.get("agent_stopped") or int(t.get("resumes") or 0) >= MAX_RESUMES:
        return code
    why = "silent" if t.get("agent_silenced") else f"the agent was killed ({signal_name(-code)})"
    said = interrupted_text(why)
    # what the killed agent started (a test run, a subagent) may still write the worktree: never two agents at once
    if t.get("agent_group") and not stop_group(t["agent_group"], (signal.SIGKILL,)):
        say(f"== {said} during {stage}; what it left in process group {t['agent_group']} does not stop, "
            "so it is not resumed")
        return code
    say(f"== {said} during {stage}; resuming it once")
    note_resume(t, stage, why)
    emit(t, "resumed", stage=stage, reason=why)
    return run_resumed_worker(t, prompt, stage, label, say, record, why)


def run_resumed_worker(t, prompt, stage, label, say, record, why):
    """The agent started again after it was cut short: [resume] <agent> if there is one, with # Resumed after its
    prompt. A [resume] command that did nothing (no tool call, no report, a failing exit: it found no conversation
    to go on with) gets one more go as [agents] <agent>, a new session, within the same resume.
    The resume command gets the {session} of the launch cut short at stage (none recorded: a new one); [agents]
    <agent>, a new session, always a new one: claude's --session-id refuses one in use."""
    wt = Path(t["worktree"])
    text = resume_prompt(prompt, stage, why, read_notes(t))
    session = t.get("session") if t.get("session_role") == stage and has_resume_command(t["agent"]) else ""
    code = run_agent_process(t["agent"], text, wt, say, f"{label}, resumed", record["usage"], t, resume=True,
                             session=session or start_session(t, stage))
    if has_resume_command(t["agent"]) and code != 0 and not t.get("agent_stopped") and not t.get("agent_steps") \
            and agent_file(wt / REPORT_FILE) is None:
        say("== the [resume] command did nothing; starting the agent again in a new session")
        code = run_agent_process(t["agent"], text, wt, say, f"{label}, resumed in a new session", record["usage"], t,
                                 session=start_session(t, stage))
    return code


def start_session(t, stage):
    """A new {session} for the task's agent at stage (agent, retry), saved before the launch for a resume to read."""
    t["session"], t["session_role"] = new_session(), stage
    save_run(t)
    return t["session"]


def signal_name(signum):
    try:
        return signal.Signals(signum).name
    except ValueError:
        return f"signal {signum}"


def unverified_evidence(wt, evidence):
    """The evidence lines that do not check out. Each must be `path:line` plus a `quote` that is on that line.

    The path must be one git tracks: a file the replanner wrote itself where git does not look (an ignored folder,
    which restore leaves) proves nothing. A quote of under 3 characters is on almost any line."""
    items = [line.strip() for line in evidence.splitlines() if line.strip()]
    bad = []
    for item in items:
        m = re.search(r"([^\s`:]+):(\d+)\D.*?`([^`]+)`", item)
        ok = False
        if m and len(m.group(3).strip()) >= 3:
            path = (wt / m.group(1)).resolve()
            data = shared_read(path) if path.is_relative_to(wt.resolve()) else None
            if data is not None and git_shared(
                    wt, "ls-files", "--error-unmatch", "--", path.relative_to(wt.resolve())).returncode == 0:
                lines = data.decode(errors="replace").splitlines()
                n = int(m.group(2))
                ok = 1 <= n <= len(lines) and m.group(3).strip() in lines[n - 1]
        if not ok:
            bad.append(item)
    return bad if items else ["no evidence given"]


def build_replan_prompt(t, report):
    instructions = WORKER_REPLAN.read_text().split("\n---\n", 1)[-1].strip()
    return "\n".join([instructions, "", "# Task", "", f"Task {t['id']}: {t['title']}", f"Repository: {t['repo']}",
                      "", "## Goal", "", issue(t)["body"].strip(), "", "# The agent's report", "", report.strip(), ""])


def run_replan(t, report, say, usage=None):
    """Triage the agent's own Blocked: answer it from the repository, or sharpen the question for the human.

    It only comments; the card stays Blocked and the human decides whether to move it to Ready.
    Returns the decision, "skipped", "ignored" (no usable result), or "" when it did not run.
    """
    name, blocked = helper_agent(t, "replanner"), AgentReport(report).blocked
    if not name or not blocked:
        return ""
    replans = issue(t)["replans"]
    if sum("\nDecision: answered\n" in r for r in replans) >= MAX_REPLAN_ANSWERS:
        say(f"== replanner: skipped, it already answered {MAX_REPLAN_ANSWERS} times")
        return "skipped"
    if replans and f"\nBlocked: {blocked}\n" in replans[-1]:
        say("== replanner: skipped, blocked for the same reason as last time")
        return "skipped"
    wt = Path(t["worktree"])
    shared_unlink(wt / REPLAN_FILE)
    set_stage(t, "replanning")
    snap = hold_snapshot(t)
    code = run_agent_process(name, build_replan_prompt(t, report), wt, say, "replanner", usage, t)
    if release_snapshot(t, snap):
        say("== replanner changed files; its edits were undone and its result is ignored")
        return "ignored"
    text = agent_file(wt / REPLAN_FILE)
    if text is None:
        say(f"== replanner exited {code} without writing {REPLAN_FILE}")
        return "ignored"
    decision = (section(text, "Decision").splitlines() or [""])[0].strip(" *`_.").lower()
    note = ""
    if decision == "answered":
        bad = unverified_evidence(wt, section(text, "Evidence"))
        if bad:  # an answer we cannot check is exactly the invented kind; the human gets the question instead
            decision = "human"
            note = f"The replanner's answer was not used: its evidence could not be verified ({'; '.join(bad)[:300]})."
    if decision == "answered":
        details = [f"### Answer\n\n{section(text, 'Answer')}", f"### Evidence\n\n{section(text, 'Evidence')}",
                   "Move the card to Ready to re-run with this answer (the next run gets it as Replanner notes). "
                   "If it is wrong, answer in the Goal instead."]
    elif decision == "human":
        question = (section(text, "For the human").splitlines() or [""])[0] or blocked
        details = [note] * bool(note) + [f"### Question for you\n\n{question}",
                                          "Answer with `task send-back <id> \"text\"`, or in the Goal and then move the card to Ready."]
    elif decision == "goal-conflict":
        details = [f"### Proposed goal change\n\n{section(text, 'Proposed goal change')}",
                   "Edit the Goal if you agree, then move the card to Ready."]
    else:
        say(f"== replanner wrote an unknown decision {decision!r}")
        return "ignored"
    body = "\n\n".join([f"{REPLAN_MARK}\n\n## Replanner\n\nBlocked: {blocked}\nDecision: {decision}", *details])
    comment(t, body)
    say(f"== replanner decision: {decision}")
    emit(t, "replan", decision=decision, digest=digest(replan=body))
    return decision


# ---------- the pre-start check: `task check`, the Goldfish's GO / NO-GO on a Goal (docs/task-format.md) ----------

def goal_hash(body):
    """The Goal a readiness verdict was given for: 16 hex characters of the SHA-256 of the Issue body, its line ends
    and outer blank space aside. Any other edit of the Goal makes the verdict stale."""
    import hashlib
    return hashlib.sha256(body.replace("\r\n", "\n").strip().encode()).hexdigest()[:16]


NONE_WORDS = {"", "-", "none", "n/a", "na", "nothing", "none found", "no findings", "nothing blocking", "none blocking",
              "no blocking findings", "no minor findings", "nothing to add", "no additions", "なし", "特になし"}


def none_text(text):
    """A section's text, or "" when the agent wrote that there is nothing: `none`, `n/a`, `-`, also as the one item
    of a list (`- None.`, `- n/a`) and with a few words more (`Nothing blocking.`). The Readiness verdict counts what
    is left as findings, so a GO with `- None` under Blocking must not become a NO-GO."""
    items = list_items(text.strip())
    if len(items) > 1:
        return text.strip()
    return "" if not items or " ".join(finding_text(items[0]).strip(".*_`。 ").lower().split()) in NONE_WORDS \
        else text.strip()


class ReadinessResult:
    """The Goldfish's verdict on a Goal: GO, NO-GO, or blocked (a Goldfish edited files or wrote no result: why says
    which). Blocking and Minor are sorted as ReviewResult sorts Please fix and Known issues: a NO-GO with only minor
    findings is a GO, and a GO that still lists a blocking finding is a NO-GO."""
    def __init__(self, markdown="", blocked=""):
        self.markdown = markdown or ""
        # models decorate the word as they do a review's: **GO**, `NO-GO`, No go.
        said = re.sub(r"[\s_-]+", "-", (section(self.markdown, "Verdict").splitlines() or [""])[0].strip(" *`_.").upper())
        said = "NO-GO" if said == "NOGO" else said
        self.summary = none_text(section(self.markdown, "Summary"))
        self.blocking = list_items(none_text(section(self.markdown, "Blocking")))
        self.minor = list_items(none_text(section(self.markdown, "Minor")))
        self.additions = none_text(section(self.markdown, "Goal additions"))
        self.why = blocked
        if not blocked and said not in READINESS_VERDICTS:
            self.why = f"the last Goldfish wrote no verdict GO or NO-GO (it wrote {said or 'none'})"
        if self.why:
            self.verdict = "blocked"
        elif said == "NO-GO" and not self.blocking and self.minor:  # nothing blocking: what it lists can wait
            self.verdict = "GO"
        elif said == "GO" and self.blocking:
            self.verdict = "NO-GO"
        else:
            self.verdict = said

    def comment(self, tid, hash_, about, comprehension=""):
        """The Issue comment: READINESS_MARK, then the two lines task-hub reads back (parse_readiness), then the rest."""
        parts = [f"{READINESS_MARK}\nVerdict: {self.verdict}\nGoal: {hash_}", f"## {READINESS_FIELD}", about]
        if self.why:
            return "\n\n".join(parts + [f"Blocked: {self.why}.", f"Fix that, then run `task check {tid}` again."])
        parts += [self.summary] * bool(self.summary)
        parts += ["### Blocking\n\n" + ("\n".join(self.blocking) or "none"),
                  "### Minor\n\n" + ("\n".join(self.minor) or "none")]
        if self.verdict == "NO-GO":
            parts += ["### Suggested Goal additions\n\n" + (self.additions or "none proposed"),
                      f"Add what the blocking findings need to the Goal, then run `task check {tid}` again. task-hub "
                      "does not move the card: whether it goes back to Backlog is yours to decide."]
        else:
            parts += ["This GO counts for the Goal as it is now: an edit of the Goal makes it stale."]
        if comprehension:
            parts += [f"<details><summary>Comprehension Check</summary>\n\n{clip_text(comprehension, 20000)}\n\n"
                      "</details>"]
        return clip_text("\n\n".join(parts), COMMENT_MAX)


GITHUB_MAX = 65536  # characters: GitHub refuses a longer comment or PR body
COMMENT_MAX = 60000  # what task-hub cuts a longer one to


def clip_text(text, limit):
    """text, cut to limit characters with a note when it is longer (its head, where the verdict is, stays)."""
    return text if len(text) <= limit else text[:limit] + "\n\n... (cut: too long for one comment)"


def parse_readiness(body):
    """{verdict, hash} from the head of a READINESS_MARK comment (above its first heading), or {}."""
    head = body.split("\n## ", 1)[0]
    verdict = re.search(r"(?m)^Verdict: (GO|NO-GO|blocked)[ \t]*$", head)
    hash_ = re.search(r"(?m)^Goal: ([0-9a-f]{16})[ \t]*$", head)
    return {"verdict": verdict[1], "hash": hash_[1]} if verdict and hash_ else {}


def latest_readiness(comments):
    """The verdict of the newest READINESS_MARK comment this account wrote, or {}: a comment anyone else wrote is no
    verdict, whatever it says, and a newest one that does not read is none (never the one before it)."""
    body = latest_readiness_comment(comments)
    return parse_readiness(body) if body else {}


def latest_readiness_comment(comments):
    """The newest READINESS_MARK comment this account wrote, or "" (latest_readiness)."""
    return next((c["body"] for c in reversed(comments)
                 if (c.get("body") or "").startswith(READINESS_MARK) and c.get("viewerDidAuthor") is True), "")


def readiness_mode():
    """[runner] pre_start_check, or its earlier name readiness: off, warn (READINESS_DEFAULT), or require."""
    set_ = {key: config()["runner"].get(key, "").strip().lower() for key in READINESS_KEYS}
    key = next((k for k in READINESS_KEYS if set_[k]), READINESS_KEYS[0])
    mode = set_[key] or READINESS_DEFAULT
    if mode not in READINESS_MODES:
        fail(f"[runner] {key} must be off, warn or require; got {mode!r}",
             f"fix it in {home(CONFIG)} (see docs/task-format.md)")
    return mode


def goal_readiness(body):
    """The mode a Goal asks for itself: its `Pre-start check:` line or, under the earlier name, its `Readiness:` line,
    the stricter of the two when it has both; "" with neither."""
    return max(("", *(goal_setting(body, key, READINESS_MODES) for key in READINESS_LINES)),
               key=("", *READINESS_MODES).index)


def readiness_cards():
    """READINESS's cards: {id: {read, research, verdict, hash}}, {} when it is another board's or unreadable."""
    data = read_json(READINESS)
    cards = data.get("cards")
    return cards if data.get("key") == list(board_config()) and isinstance(cards, dict) else {}


def note_readiness(tid, entry):
    with file_lock(STATE / "readiness.lock", wait=True):
        cards = readiness_cards()
        cards[tid] = entry
        write_cache(READINESS, json.dumps({"key": list(board_config()), "cards": cards}))


READINESS_WHY = {"NO-GO": "its Goal got NO-GO", "blocked": "its last check was blocked",
                 "stale": "its Goal changed since its last check", "none": "its Goal was never checked",
                 "unknown": "its pre-start check was not read on this machine yet"}
READINESS_SHOWN = {"none": "not checked", "stale": "goal changed"}  # `task list`'s words for readiness_of; others as is


def readiness_of(t, entry):
    """What a card's readiness is for the gate: "GO" (given to its Goal as it is now), "research" (not gated),
    "NO-GO", "blocked", "stale" (the last verdict was given to an earlier Goal), "none" (never checked), or "unknown"
    (not read on this machine yet)."""
    if not entry:
        return "unknown"
    if entry.get("research"):
        return "research"
    if not entry.get("verdict"):
        return "none"
    return entry["verdict"] if entry.get("hash") == t["goal_hash"] else "stale"


def readiness_gate(board_, mode, repos=(), read=True, errors=None):
    """[runner] pre_start_check on the board just read. Each Ready card's readiness goes into t["readiness"], and that of
    the Backlog cards of autopilot's repos: with require, a card without a GO for its current Goal then waits, the
    reason in its waits_for as a blocker's would be, so it is neither started nor moved to Ready.
    read: the Issue's comments and labels are read (one call) when the card's Goal or the card itself changed since
    the last read (`task`, `task watch`); False for the read-only `task list`, which shows what was last read.
    A card's own line (t["readiness_mode"]) can only make [runner] pre_start_check stricter (card_readiness).
    Off: nothing is read, and nothing changes. task-hub never moves a card for its readiness."""
    if all(card_readiness(t, mode) == "off" for t in board_):
        return
    cards = readiness_cards()
    for t in board_:
        if t["status"] != READY and not (t["status"] == BACKLOG and (t.get("repo") or "").lower() in repos):
            continue
        if card_readiness(t, mode) == "off":
            continue
        key = f"{t['goal_hash']} {t.get('updated') or ''}"  # a field set by `task check` elsewhere moves updatedAt
        entry = cards.get(t["id"])
        if read and (not entry or entry.get("read") != key):
            try:
                i = issue(t)
            except RuntimeError as e:  # unknown until the next check reads it: never a GO meanwhile
                if errors is not None:
                    errors.append({"id": t["id"], "error": f"pre-start check: {e}"})
            else:
                entry = {"read": key, "research": i["research"], "verdict": i["readiness"].get("verdict", ""),
                         "hash": i["readiness"].get("hash", "")}
                note_readiness(t["id"], entry)
        t["readiness"] = readiness_of(t, entry)
        if card_readiness(t, mode) == "require" and t["readiness"] not in ("GO", "research"):
            why = f"pre-start check: {READINESS_WHY[t['readiness']]} (`task check {t['id']}`)"
            t["waits_for"] = ", ".join(filter(None, [t["waits_for"], why]))


def card_readiness(t, mode):
    """The card's readiness mode: the stricter of its Goal's line (goal_readiness) and mode ([runner]
    pre_start_check). A line only tightens the gate: anyone who can edit the Issue could otherwise take a card past
    `require` (decision 44)."""
    return max(t.get("readiness_mode") or mode, mode, key=READINESS_MODES.index)


def set_readiness(t, verdict):
    """The card's Pre-start check field (Readiness on a Project that has that one): GO or NO-GO, cleared for a
    blocked check."""
    set_select(t, "readiness", READINESS_FIELD, READINESS_VERDICTS, verdict)


def set_review(t, verdict):
    """The card's Review field: the verdict of its run's last automated review (pass, needs changes, blocked), cleared
    for a run without one. A Project without the field gets it with the first verdict; none to clear: no call."""
    if t.get("item") and (verdict or board().get("review")):
        set_select(t, "review", REVIEW_FIELD, REVIEW_VERDICTS, verdict)


def set_select(t, key, name, options, value):
    """The card's single-select field name (board()[key]): value, or cleared for one not in options. The field is
    made, with all options, when the Project has none; one of another type, or without the option, is the human's
    to fix."""
    b = board()
    if not b.get(key):  # read again: `task check` read the Project minutes ago, and another machine may have made it
        forget_board()
        b = board()
    if not b.get(key):
        gh("project", "field-create", b["number"], "--owner", b["owner"], "--name", name,
           "--data-type", "SINGLE_SELECT", "--single-select-options", ",".join(options))
        forget_board()
        b = board()
    field = b.get(key) or {}
    name = field.get("name") or name
    if field.get("type") != "SINGLE_SELECT":
        raise RuntimeError(f'the Project\'s "{name}" field is {field.get("type") or "missing"}, not a '
                           f"single select with the options {', '.join(options)}")
    if value in options:
        option = field["options"].get(value.lower())
        if not option:
            raise RuntimeError(f'the Project\'s "{name}" field has no option "{value}"; add it in the '
                               f"Project's settings ({b.get('url', '')})")
        value = ["--single-select-option-id", option]
    else:
        value = ["--clear"]
    try:
        gh("project", "item-edit", "--id", t["item"], "--project-id", b["id"], "--field-id", field["id"], *value)
    except RuntimeError:
        forget_board()
        raise


def checker(t):
    """The agent each Goldfish of `task check` runs: [runner] checker ("agent": the card's own), else the card's."""
    own = t.get("agent") or config()["runner"]["agent"]
    name = config()["runner"].get("checker", "").strip()
    name = own if name in ("", "agent") else name
    if not config().has_option("agents", name):
        raise RuntimeError(f'unknown agent "{name}" for `task check` ([runner] checker, or the card\'s Agent)')
    return name


def readiness_parts():
    """worker/READINESS.md as (rules, comprehension, {critic: its persona}, the critics' output format, readiness)."""
    rules, comprehension, critics, readiness = instruction_parts(WORKER_READINESS, 4)
    personas, _, output = critics.partition(f"\n## `{READINESS_FILE}`\n")
    named = dict((n.strip(), text.strip()) for n, text in re.findall(r"(?ms)^## ([^\n]+)\n(.*?)(?=^## |\Z)", personas))
    if not named:
        raise RuntimeError(f"{home(WORKER_READINESS)} names no critic (a `## ` heading in its third part)")
    return rules, comprehension, named, f"## `{READINESS_FILE}`\n{output}", readiness


GOLDFISH_TEXT = 12000 if WINDOWS else 40000  # what the readiness agent gets of each earlier Goldfish's file
# the critics' threads make and remove their worktrees of one clone in turn: a `git worktree add` reads the files of
# every worktree in .git/worktrees, and fails ("failed to read .../commondir") when another add or remove is halfway
# through writing or deleting them. Seen under load (-j 4 on CI's macOS); the Goldfish themselves still run at once
GOLDFISH_WORKTREES = threading.Lock()


def goldfish_prompt(rules, part, t, goal, extra=()):
    return "\n".join([rules, "", part, "", "# The task", "", f"Task {t['id']}: {t['title']}", f"Repository: {t['repo']}",
                      "", "## Goal", "", goal.strip(), *extra, ""])


def goldfish(agent, role, prompt, repo_dir, ref, t, say, usage):
    """One Goldfish, in a detached worktree of ref of its own, made for it and removed after: its role's own
    worktree tells its usage apart from the others' running at the same time. (its file's text, or None and why the
    check is blocked.) An edit is undone (restore) before the worktree goes."""
    wt = DATA / "worktrees" / f"{t['id']}-check-{re.sub(r'[^a-z0-9]+', '-', role.lower()).strip('-')}"
    with GOLDFISH_WORKTREES:
        if wt.exists():  # left by a check that was killed
            git_shared(repo_dir, "worktree", "remove", "--force", wt)
            shutil.rmtree(wt, ignore_errors=True)
        git_shared(repo_dir, "worktree", "prune")
        git_shared(repo_dir, "worktree", "add", "-q", "--detach", wt, ref, check=True)
    try:
        with GOLDFISH_WORKTREES:  # the clone's info/exclude, which all its worktrees share
            ensure_internal_excludes(wt)
        snap = snapshot(t, wt)
        code = run_agent_process(agent, prompt, wt, say, role, usage)
        if restore(wt, snap):
            return None, f"the {role} changed files; its edits were undone. A Goldfish must only read the code"
        text = agent_file(wt / READINESS_FILE)
        if not (text or "").strip():
            return None, f"the {role} exited {code} without writing {READINESS_FILE}"
        return text, ""
    finally:
        with GOLDFISH_WORKTREES:
            git_shared(repo_dir, "worktree", "remove", "--force", wt)


def at_once(jobs):
    """Run each job (a no-argument function) in a thread of its own and wait for all: their results, in order.
    Ctrl-C reaches only this thread: it stops every Goldfish still running (HELPERS), then goes on as Ctrl-C."""
    results = [None] * len(jobs)

    def work(n, job):
        try:
            results[n] = job()
        except Exception as e:  # a git or agent failure of one Goldfish blocks the check, with why
            results[n] = (None, f"{type(e).__name__}: {e}")
    threads = [threading.Thread(target=work, args=(n, job), daemon=True) for n, job in enumerate(jobs)]
    for th in threads:
        th.start()
    try:
        while any(th.is_alive() for th in threads):
            for th in threads:
                th.join(0.2)
    except KeyboardInterrupt:
        with HELPERS_LOCK:
            procs = list(HELPERS)
        for proc in procs:
            stop_agent(proc)
        for th in threads:
            th.join(AGENT_STOP_SECONDS)
        raise
    return results


def readiness_check(t, goal, agent, repo_dir, ref, say, usage):
    """The three stages of `task check`, each by Goldfish in fresh contexts: the Comprehension Check, then every
    critic of worker/READINESS.md at once, then Implementation Readiness. (ReadinessResult, the Comprehension Check's
    text.) A stage that is blocked ends the check there: its verdict is blocked."""
    rules, comprehension, critics, critic_output, readiness = readiness_parts()
    probe = {"id": t["id"], "title": t["title"], "repo": t["repo"], "agent": agent}  # over_budget's; never saved

    def stage(jobs):
        found = at_once(jobs)
        over_budget(probe, usage, say, save=False, what="task check: ")
        return found
    say("== stage 1: Comprehension Check")
    (understood, why), = stage([lambda: goldfish(agent, "comprehension", goldfish_prompt(rules, comprehension, t, goal),
                                                 repo_dir, ref, t, say, usage)])
    if why:
        return ReadinessResult(blocked=why), ""
    say(f"== stage 2: adversarial review by {', '.join(critics)}, at once")
    found = stage([lambda name=name, persona=persona: goldfish(
        agent, name, goldfish_prompt(rules, f"# Adversarial review: {name}\n\n{persona}\n\n{critic_output}", t, goal),
        repo_dir, ref, t, say, usage) for name, persona in critics.items()])
    blocked = [why for _, why in found if why]
    if blocked:
        return ReadinessResult(blocked="; ".join(blocked)), understood.strip()
    clipped = lambda text: text.strip() if len(text) <= GOLDFISH_TEXT else text[:GOLDFISH_TEXT] + "\n... (cut)"
    extra = ["", "# Comprehension Check", "", clipped(understood)]
    for name, (text, _) in zip(critics, found):
        extra += ["", f"# Critic: {name}", "", clipped(text)]
    say("== stage 3: Implementation Readiness")
    (text, why), = stage([lambda: goldfish(agent, "readiness", goldfish_prompt(rules, readiness, t, goal, extra),
                                           repo_dir, ref, t, say, usage)])
    return (ReadinessResult(blocked=why) if why else ReadinessResult(text)), understood.strip()


def cmd_check(a):
    """`task check <id>`: Goldfish read only the card's Goal and its repository's base branch, and say GO or NO-GO.
    The verdict goes on the Issue (READINESS_MARK) and in the Project's Pre-start check field; --no-write prints
    it and writes nothing (any card: past cards for a trial, with --ref at the commit before their change)."""
    t = get(a["id"])
    write = not a["no_write"]
    if (a["goal_file"] or a["ref"]) and write:  # a verdict on the Issue is for its Goal at the base branch only
        fail("--ref and --goal-file are for trials: they go with --no-write only")
    if write and t["status"] not in (BACKLOG, READY):
        fail(f"task {t['id']} is {t['status']}; `task check` judges Backlog and Ready cards",
             f"`task check {t['id']} --no-write` prints a verdict on any card and writes nothing")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", t.get("repo") or ""):
        fail('the card has no valid "Target repo" (owner/name)')
    if t.get("base") and check_base(t["base"]):
        fail(check_base(t["base"]))
    readiness_mode()  # a bad config stops before any credit is spent
    agent = checker(t)
    check_sandbox()
    check_ready(agent)
    i = issue(t)
    if a["goal_file"]:  # a trial: the Goal as it was before an earlier run (the Issue's edit history)
        try:
            i["body"] = read_agent_file(Path(a["goal_file"]))
        except OSError as e:
            fail(f"cannot read --goal-file {a['goal_file']}: {e.strerror or e}", code=2)
    if not i["body"].strip():
        fail(f"task {t['id']} has no Goal to check", "write the Goal in the Issue body first")
    repo_dir = ensure_clone(t["repo"])
    ref = a["ref"] or base_ref(t, repo_dir)
    commit = git_shared(repo_dir, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").stdout.strip()
    if not commit:
        fail(f"{ref} is not in {t['repo']}", "push the Base branch, or give --ref a commit or branch of the repo")
    LOGS.mkdir(parents=True, exist_ok=True)
    log, lock = LOGS / f"{t['id']}-check.log", threading.Lock()

    def say(line):  # the whole of it in the log; the stages and what they come to here too
        with lock, log.open("a") as f:
            f.write(line + "\n")
            if line.startswith("== "):
                print(line, file=sys.stderr, flush=True)
    for s in INTERRUPTS:  # a closed pane or kill stops the Goldfish too, as Ctrl-C does
        signal.signal(s, signal.default_int_handler)
    began, usage = time.time(), []
    with file_lock(RUNS / f"{t['id']}.check.lock") as mine:
        if not mine:
            fail(f"another `task check {t['id']}` is running")
        say(f"== task check {t['id']}: {t['title']} | {t['repo']} at {ref} ({commit[:12]}) | agent {agent} | {now()}")
        try:
            result, understood = readiness_check(t, i["body"], agent, repo_dir, ref, say, usage)
        finally:  # stopped (Ctrl-C), a Goldfish's thread may not have removed its worktree yet
            for wt in DATA.joinpath("worktrees").glob(f"{t['id']}-check-*"):
                git_shared(repo_dir, "worktree", "remove", "--force", wt)
    used = run_used(usage)
    spent = ", ".join([span(round(time.time() - began))] +  # the wall clock: the critics run at once
                      [budget_text(k, used[k]) for k in ("tokens", "cost", "credits") if k in used])
    hash_ = goal_hash(i["body"])
    about = (f"Checked {now()} by {plural(len(usage), 'Goldfish', 'Goldfish')} ({agent}) that read only this Goal and "
             f"{t['repo']} at " + (commit[:12] if commit.startswith(ref) else f"{ref.removeprefix('origin/')} "
                                   f"({commit[:12]})") + f": {spent}.")
    body = result.comment(t["id"], hash_, about, understood)
    append_jsonl(CHECKS, {"id": t["id"], "title": t["title"], "repo": t["repo"], "agent": agent, "ref": ref,
                          "commit": commit, "goal": hash_, "started": datetime.datetime.fromtimestamp(
                              began, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "finished": now(),
                          "seconds": round(time.time() - began), "verdict": result.verdict,
                          "blocking": len(result.blocking), "minor": len(result.minor), "written": write,
                          "usage": usage}, say)
    say(f"== verdict: {result.verdict}")
    if write:
        comment(t, body)
        # before the field: when setting it fails, the gate must not go on with the verdict this comment replaced
        note_readiness(t["id"], {"read": "", "research": i["research"], "verdict": result.verdict, "hash": hash_})
        set_readiness(t, result.verdict)
        emit(t, "readiness", decision=result.verdict, reason=clip(result.why or result.summary, DIGEST_TEXT))
    out("check:", f"  id: {t['id']}", f"  verdict: {result.verdict}", f"  goal: {hash_}",
        f"  blocking: {len(result.blocking)}", f"  minor: {len(result.minor)}", f"  used: {q(spent)}",
        f"  log: {home(log)}", *([f"  why: {q(result.why)}"] if result.why else []),
        "  written: " + (f"comment on the Issue, {board()['readiness']['name']} field" if write else
                         "nothing (--no-write)"),
        *(["comment:", body] if not write else []),
        "help[1]:", "  " + ("NO-GO: add what the blocking findings need to the Goal, then check again; moving the card "
                            "is yours to decide" if result.verdict == "NO-GO" else
                            "GO: it counts for the Goal as it is now; an edit of the Goal makes it stale"
                            if result.verdict == "GO" else "blocked: fix the cause, then check again"))


def cmd_review(a):
    """`task review <id> --no-write --ref <commit>`: a trial of the automated review on a card's code at a commit (a
    past PR's), in [runner] review_mode or --mode, as a run would review it: prints the verdict and what it used, and
    writes nothing to GitHub. For comparing the modes on past cards (docs/lessons.md), and ways to review for less:
    --instructions-file in place of worker/REVIEW.md's first part, --sent-file as the findings an earlier review sent
    the work back with (with --base at the commit it saw: only the change since), --setup with [env] and [setup]."""
    usage_ = f"usage: {COMMANDS['review'][3].split('  #')[0]}"
    if not a["no_write"] or not a["ref"]:
        fail("`task review` is a trial only: give --no-write and --ref (a run reviews its own work)", usage_, 2)
    if a["mode"] and a["mode"] not in REVIEW_MODES:
        fail(f"--mode must be agent or goldfish; got {a['mode']!r}", usage_, 2)
    t = get(a["id"])
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", t.get("repo") or ""):
        fail('the card has no valid "Target repo" (owner/name)')
    try:
        mode = a["mode"] or t.get("review_mode") or review_mode()
    except RuntimeError as e:
        fail(str(e))
    if mode == "agent" and not a["report_file"]:
        fail("--mode agent gives the reviewer the agent's report: give it with --report-file", usage_, 2)
    t = {**t, "agent": t.get("agent") or config()["runner"]["agent"], "branch": f"task/{t['id']}"}
    reviewer = helper_agent(t, "reviewer")
    if not reviewer or not config().has_option("agents", reviewer):
        fail(f'no reviewer: [runner] reviewer is {config()["runner"].get("reviewer", "").strip() or "empty"}',
             f"set it in {home(CONFIG)}, or leave it out (agent: the card's own agent)")
    check_sandbox()
    check_ready(reviewer)
    i = issue(t)
    texts = {}
    for key in ("goal_file", "report_file", "instructions_file", "sent_file"):
        try:
            texts[key] = read_agent_file(Path(a[key])) if a[key] else ""
        except OSError as e:
            fail(f"cannot read --{key.replace('_', '-')} {a[key]}: {e.strerror or e}", code=2)
    goal = texts["goal_file"] or i["body"]
    sent = list_items(texts["sent_file"]) if texts["sent_file"].strip() else []
    repo_dir = ensure_clone(t["repo"])
    commit = git_shared(repo_dir, "rev-parse", "--verify", "-q", f"{a['ref']}^{{commit}}").stdout.strip()
    base = a["base"] or git_shared(repo_dir, "merge-base", base_ref(t, repo_dir), commit or "HEAD").stdout.strip()
    base = git_shared(repo_dir, "rev-parse", "--verify", "-q", f"{base}^{{commit}}").stdout.strip() if base else ""
    if not commit or not base:
        fail(f"{a['ref'] if not commit else a['base']} is not in {t['repo']}",
             "give --ref (and --base) a commit or branch of the repo")
    diff = git_shared(repo_dir, "diff", base, commit, "--").stdout
    if not diff.strip():
        fail(f"no change between {base[:12]} and {commit[:12]}")
    LOGS.mkdir(parents=True, exist_ok=True)
    log, wt = LOGS / f"{t['id']}-review-trial.log", DATA / "worktrees" / f"{t['id']}-review-trial"

    def say(line):
        with log.open("a") as f:
            f.write(line + "\n")
        if line.startswith("== "):
            print(line, file=sys.stderr, flush=True)

    def launch(prompt, label):
        shared_unlink(wt / REVIEW_FILE)
        snap = snapshot(t, wt)
        code = run_agent_process(reviewer, prompt, wt, say, label, usage)
        return review_result(label, code, restore(wt, snap), agent_file(wt / REVIEW_FILE))
    for s in INTERRUPTS:  # a closed pane or kill stops the reviewer too, as Ctrl-C does
        signal.signal(s, signal.default_int_handler)
    began, usage = time.time(), []
    with file_lock(RUNS / f"{t['id']}.review-trial.lock") as mine:
        if not mine:
            fail(f"another `task review {t['id']}` is running")
        if wt.exists():  # left by a trial that was killed
            git_shared(repo_dir, "worktree", "remove", "--force", wt)
            shutil.rmtree(wt, ignore_errors=True)
        git_shared(repo_dir, "worktree", "prune")
        git_shared(repo_dir, "worktree", "add", "-q", "--detach", wt, commit, check=True)
        say(f"== task review {t['id']}: {t['title']} | {t['repo']} {base[:12]}..{commit[:12]} | {mode} | "
            f"reviewer {reviewer} | {now()}")
        try:
            ensure_internal_excludes(wt)
            if a["setup"]:
                trial_setup(t, wt, say)
            result = review_by(mode, launch, t, goal, texts["report_file"], diff, sent,
                               readiness=i.get("readiness_comment", ""), say=say,
                               instructions=texts["instructions_file"])
        finally:
            git_shared(repo_dir, "worktree", "remove", "--force", wt)
    used = run_used(usage)
    spent = ", ".join([span(round(time.time() - began))] +
                      [budget_text(k, used[k]) for k in ("tokens", "cost", "credits") if k in used])
    blocking, minor = len(result.findings) if result.fix else 0, len(list_items(result.minor))
    append_jsonl(REVIEW_TRIALS, {"id": t["id"], "title": t["title"], "repo": t["repo"], "reviewer": reviewer,
                                 "mode": mode, "base": base, "commit": commit, "finished": now(),
                                 "seconds": round(time.time() - began), "verdict": result.field_verdict,
                                 "blocking": blocking, "minor": minor, "usage": usage,
                                 "instructions": a["instructions_file"] or "", "sent": len(sent),
                                 "setup": bool(a["setup"])}, say)
    say(f"== verdict: {result.verdict or 'missing'}")
    out("review:", f"  id: {t['id']}", f"  mode: {mode}", f"  verdict: {result.field_verdict}",
        f"  blocking: {blocking}", f"  minor: {minor}", f"  used: {q(spent)}", f"  log: {home(log)}",
        "  written: nothing (--no-write)", "comment:", result.issue_section())


def trial_setup(t, wt, say):
    """[env] and [setup] in a `task review --setup` worktree, as a run gets them before its agent: the reviewer can
    run the repo's tests. Fails the trial when they cannot."""
    try:
        copy_env_files(t, wt)
    except RuntimeError as e:
        fail(str(e))
    cmd = setup_command(t["repo"])
    if not cmd:
        return
    say(f"== setup: {without_secrets(cmd)}")
    proc = subprocess.Popen(as_agent(shell_command(cmd), wt, pass_env()), cwd=wt, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    for line in proc.stdout:
        say(without_secrets(line.rstrip("\n")))
    if proc.wait() != 0:
        fail(f"setup failed (exit {proc.returncode}), see {home(LOGS / (t['id'] + '-review-trial.log'))}")


# ---------- keeping this machine awake ([runner] keep_awake, docs/operations.md) ----------

AWAKE_TOLD = STATE / "keep-awake.json"  # {why, time}: the last reason a person was told it does not work (awake_told)
AWAKE_SETTLED = 2  # seconds after which the system's command, still there, counts as holding


def awake_commands():
    """The commands that keep this machine from sleeping by itself, the best first; the next one is for a system that
    refuses it. None lights the screen (no -d), changes a power setting, or needs sudo. Each ends by itself when this
    process is gone, even by SIGKILL: caffeinate waits for its pid, and systemd-inhibit for a `cat` of a pipe only this
    process holds open. [] where there is none (Windows). TASK_AWAKE_PLATFORM stands for sys.platform, for the tests."""
    system = os.environ.get("TASK_AWAKE_PLATFORM") or sys.platform
    if system == "darwin":
        return [["caffeinate", "-i", "-w", str(os.getpid())]]
    if system.startswith("linux"):
        # sleep: a desktop that suspends by its own clock does not look at the idle lock. But only a logged-in session
        # may take it: a service without one is refused, and logind's own IdleAction heeds the idle lock alone too
        return [["systemd-inhibit", f"--what={what}", "--who=task-hub", "--why=a task is running ([runner] keep_awake)",
                 "--mode=block", "cat"] for what in ("sleep:idle", "idle")]
    return []


class Awake:
    """Keeps this machine from sleeping by itself while this process lives, when [runner] keep_awake is one of `when`.
    Each run has its own (and `task watch`, with always), so one that ends never lets go of another's. It never costs
    the run anything: what goes wrong is said once, and the run goes on as with off. off starts nothing."""

    def __init__(self, value, when, say):
        self.value, self.say = value, say
        self.proc, self.over, self.lock = None, False, threading.Lock()
        if value not in KEEP_AWAKE:
            self.tell(f"[runner] keep_awake must be off, runs or always; got {value!r}")
        elif value in when:
            threading.Thread(target=self.hold, daemon=True).start()

    def hold(self):
        why, commands = "keep_awake works on macOS and Linux only", awake_commands()
        for argv in commands:
            why, refused = self.attempt(argv, weaker=argv is not commands[0])
            if self.over:
                return
            if not refused:
                break
        self.tell(why)

    def attempt(self, argv, weaker):
        """Run the command until it ends; (why it ended, whether the system refused the lock)."""
        with self.lock:
            if self.over:
                return "", False
            try:  # in its own session: a Ctrl-C or a closed pane must not end it while the run still stops its agent
                self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.PIPE, **DETACHED)
            except OSError as e:
                return f"{argv[0]} cannot be run ({e.strerror or e})", False
        try:
            self.proc.wait(timeout=AWAKE_SETTLED)
        except subprocess.TimeoutExpired:
            awake_told("")  # it works: should it fail later, that is news again
            if weaker:
                self.say("keep_awake: the system allows only the idle lock here; a desktop may still suspend by itself")
            self.proc.wait()
        self.proc.stdin.close()  # the `cat` ends too, so reading what was said does not wait for it
        said = self.proc.stderr.read().decode(errors="replace").strip()
        self.proc.stderr.close()
        code = self.proc.returncode
        ended = f"stopped by signal {-code}" if code < 0 else f"exit {code}"
        return f"{argv[0]} ended ({clip(said.splitlines()[-1], 200) if said else ended})", "Failed to inhibit" in said

    def tell(self, why):
        line = f"{why}; this machine may sleep by itself while a task runs"
        self.say(f"keep_awake: {line}")
        if awake_told(why):
            notify({"event": "keep awake", "reason": f"{line} (docs/operations.md)"})

    def stop(self):
        with self.lock:
            self.over = True
            if self.proc:
                self.proc.terminate()  # systemd-inhibit takes its `cat` with it


def awake_told(why):
    """Note why the machine is not kept awake ("": it is); whether that is news a person was not told yet. Runs that
    fail at once for the same reason tell it once between them."""
    try:
        with file_lock(AWAKE_TOLD.with_suffix(".lock"), wait=True):
            if (read_json(AWAKE_TOLD).get("why") or "") == why:
                return False
            write_cache(AWAKE_TOLD, json.dumps({"why": why, "time": now()}))
    except OSError:  # nowhere to note it: say it
        pass
    return bool(why)


def keep_awake(when, say, last=None):
    """Follow [runner] keep_awake: the Awake to give back at the next call. While the value stays the same, it is last:
    one that failed is neither tried nor told again."""
    value = config()["runner"].get("keep_awake", "").strip().lower() or "off"
    if last and last.value == value:
        return last
    if last:
        last.stop()
    return Awake(value, when, say)


# ---------- one run (called in the herdr pane or background process) ----------

INTERRUPTS = [s for s in (getattr(signal, "SIGHUP", None), signal.SIGTERM) if s]  # Windows has no SIGHUP


def cmd_run(a):
    t = {"id": a["id"], **load_run(a["id"])}
    # started from a shell without job control (`task watch &` in a script), it would ignore SIGINT: `task stop` sends it
    signal.signal(signal.SIGINT, signal.default_int_handler)
    t["pid"] = str(os.getpid())
    save_run(t)
    log = None if os.environ.get("TASK_RUN_LOGGED") else open(t["log"], "a")

    def say(line):
        with contextlib.suppress(OSError):  # its pane is gone (SIGHUP): the log goes on
            print(line, flush=True)
        if log:
            log.write(line + "\n")
            log.flush()

    def stopped(name):
        t["interrupted"] = name
        save_run(t)
        # straight to the files, not through say: in the signal handler, print or log.write may be the very call
        # the signal cut into, and writing to its buffer again raises "reentrant call" instead of ending the run
        line = f"== stopped with Ctrl-C during {t['stage']}; the next check of the board blocks it\n" \
            if name == "SIGINT" else f"== stopped by {name} during {t['stage']}; the next check of the board takes it from there\n"
        for fd in (1, *([log.fileno()] if log else [])):
            with contextlib.suppress(OSError):  # its pane is gone (SIGHUP): the log goes on
                os.write(fd, line.encode())
        os._exit(128 + signal.Signals[name])

    def interrupted(signum, _frame):
        if not t.get("stage"):  # the run is over (its tab closing ends it): nothing was cut short
            os._exit(128 + signum)
        for s in (*INTERRUPTS, signal.SIGINT):  # once: stopping the agent must not be cut short
            signal.signal(s, signal.SIG_IGN)
        if t.get("agent_running"):
            raise Interrupted(signal.Signals(signum).name)
        # in git or a GitHub call: end at once, as without this handler, and never kill a git that is writing
        stopped(signal.Signals(signum).name)

    for s in INTERRUPTS:
        signal.signal(s, interrupted)
    watch_memory(t)
    try:
        keep_awake(("runs", "always"), lambda line: say(f"== {line}"))
        run_task(t, say)
        tell_machines()
    except Interrupted as e:
        stopped(e.args[0])
    except KeyboardInterrupt:  # Ctrl-C outside the agent (agent_process has its own): never resumed
        if t.get("stage"):
            stopped("SIGINT")
        raise


def run_task(t, say):
    """The run of cmd_run, from the setup to the card's new Status; a resumed one (relaunch), from its stage."""
    wt = Path(t["worktree"])
    if sandbox_mode() != "off":
        os.chdir(DATA)  # nothing of task-hub's own (gh, a display's CLI) runs in the folder the agent writes
    stage, why = t.get("resume_stage") or "", t.get("resume_why") or t.get("interrupted") or "the run process is gone"
    uncounted = bool(t.get("resume_why"))  # after a usage limit, or its agent never ran: no resume of MAX_RESUMES
    if stage:  # read once: whatever starts `_run` again next must say so again
        t["resume_stage"] = t["resume_why"] = ""
        save_run(t)
    # a resume makes no worktree: the task-hub that started the run may not have excluded all the names this one does
    ensure_internal_excludes(wt)
    for name in (REVIEW_FILE, REPLAN_FILE):
        shared_unlink(wt / name)
    unhide_notes(t)  # a run cut short during a review had moved them out
    if stage in ("review", "finishing"):
        unhide_report(t)  # a run cut short while a Goldfish auditor or a light reviewer ran had moved it out
    say(f"== task {t['id']}: {t['title']} | agent {t['agent']} | {now()}")
    if stage not in ("review", "finishing"):  # there, the report is the agent's. Else its agent writes it anew
        set_aside_report(t, "drafts" if stage in ("agent", "retry") else "undelivered", say)
        save_run(t)
    if sandbox_mode() != "off":
        say(f"== sandbox: user {sandbox_user()} (the agent and git run as that user, see docs/sandbox.md)")
    if stage:
        say(f"== resumed at {stage}: {why}" if uncounted else f"== resumed at {stage}, once: it was cut short there ({why})")
    began = time.time()
    record = {"id": t["id"], "title": t["title"], "repo": t["repo"], "agent": t["agent"],
              "reviewer": helper_agent(t, "reviewer"), "started": now(), "reviews": [], "review_scopes": [],
              "retried": False, "retries": 0, "review_stop": "", "review_mode": "", "review_verdict": "",
              "blocked_by": "", "replan": "", "usage": []}
    if stage in ("", "preparing", "setup"):  # from the start: [setup] gives the same result each time it runs
        stage = ""
        stop, by = run_setup(t, wt, say), "setup"
        if not stop:  # after [setup]: a check may use what it installs
            stop, by = check_balance(t, wt, say), "balance"
        # the agent never starts: nothing of this run can be trusted without its environment, and a paid API without
        # balance only fails halfway through (a 429), after the agent spent its own tokens
        if stop:
            say(f"== {stop}")
            try:
                if take_own_card(t, say):
                    report_comment(t, blocked=stop)
                    set_status(t, BLOCKED, reason=stop)
            except RuntimeError as e:
                say(f"== could not report it: {e}")
            set_stage(t, "")
            record_run({**record, **resume_record(t), "finished": now(), "seconds": round(time.time() - began),
                        "status": BLOCKED, "blocked_by": by}, say)
            say(f"== task {t['id']} is now {BLOCKED}. This pane stays open; `task done {t['id']}` closes it.")
            return
        t["head"] = git_shared(wt, "rev-parse", "HEAD").stdout.strip()
        set_stage(t, "agent")
    if stage in ("", "agent"):
        try:
            code = run_worker(t, prompt_file(t).read_text(), "agent", "agent", say, record, why if stage else "")
        except UsageLimit as e:
            return limit_stop(t, e, say, record, began)
        say(f"== agent exited with code {code}")
    else:  # the agent's exit code is gone with the run that was cut short: its report is what counts
        code = 0
        if stage == "review" and t.get("snap"):  # the reviewer may have changed the worktree before it was cut short
            if release_snapshot(t, t["snap"].split()):
                say("== the reviewer had changed files; its edits were undone")
    report = agent_file(wt / REPORT_FILE) or ""
    review, review_blocked = "", ""
    try:
        if stage == "finishing":  # what review_loop gave the run that was cut short
            kept = json.loads(finish_file(t).read_text())
            code, review, review_blocked = kept["code"], kept["review"], kept["blocked"]
            record["review_verdict"] = kept.get("verdict") or ""
        else:
            resume_at = stage if stage in ("review", "retry") else ""
            try:
                report, code, review, review_blocked = review_loop(t, report, code, say, record, resume_at, why)
            except UsageLimit as e:  # a reviewer, a Goldfish auditor, or the agent's retry
                return limit_stop(t, e, say, record, began)
            if not review:  # a review cut short by the agent's own Blocked, or none: no verdict for the field
                record["review_verdict"] = ""
            write_atomic(finish_file(t), json.dumps({"code": code, "review": review, "blocked": review_blocked,
                                                     "verdict": record["review_verdict"]}))
        set_stage(t, "finishing")
        try:
            own = take_own_card(t, say)
        except RuntimeError as e:
            if not machine_config():
                raise
            # nobody knows whose card it is, so nothing is said of it: the stage stays, and the machine whose card it
            # is goes on from there at its next check (relaunch), or lets it go (let_go)
            say(f"== cannot tell whether the card is still this machine's: {e}; the next check of the board goes on from here")
            record_run({**record, **resume_record(t), "finished": now(), "seconds": round(time.time() - began),
                        "status": "cut short"}, say)
            return
        if not own:
            set_stage(t, "")
            record_run({**record, **resume_record(t), "finished": now(), "seconds": round(time.time() - began),
                        "status": "given away"}, say)
            return
        status = finish(t, report, code, say, auto_review=review, blocked_override=review_blocked,
                        again=stage == "finishing", review_verdict=record["review_verdict"])
        record.update(pr_size(t, wt))
        shared_unlink(wt / REPORT_FILE)  # only once it is safely on GitHub
        if report.strip():  # a run that ended without a report keeps its notes for the next start
            shared_unlink(wt / NOTES_FILE)
        if status == BLOCKED:
            record["blocked_by"] = ("no report" if not report.strip() else "review" if review_blocked
                                    else "agent" if AgentReport(report).blocked else "no changes")
        if status == BLOCKED and not review_blocked:  # the agent's own Blocked, not one task-hub gave
            try:
                if why := claim_beside(t):
                    record["replan"] = "skipped"
                    say(f"== replanner: skipped, {why}")
                else:
                    record["replan"] = run_replan(t, report, say, record["usage"])
            except RuntimeError as e:  # the run itself is already on GitHub
                record["replan"] = "failed"
                say(f"== replanner failed: {e}")
            except UsageLimit as e:  # the card is Blocked for the human already: only its new runs wait
                record["replan"] = "limit"
                if t.get("snap"):  # what it changed before it stopped
                    release_snapshot(t, t["snap"].split())
                until = max(e.reset, clock()) + datetime.timedelta(seconds=LIMIT_MARGIN)
                note_limit(e.agent, until, e.said)
                say(f"== replanner: {e.agent}: {e.said}; not triaged")
                emit(t, "limit", agent=e.agent, stage="replanning", until=until.isoformat(), reason=e.said)
    except RuntimeError as e:
        status = BLOCKED
        record["blocked_by"] = "finish error"
        say(f"== could not finish: {e}")
        try:
            kept = report_comment(t, blocked=f"task-hub could not finish the run: {str(e)[:300]}", report=report.strip())
            if kept:
                say(f"== the report is too long for a comment: cut there, the whole of it is in {home(kept)}")
            shared_unlink(wt / REPORT_FILE)
            set_status(t, BLOCKED, reason=f"task-hub could not finish the run: {str(e)[:300]}")
        except RuntimeError:  # GitHub unreachable too: the next sync sees the dead run and blocks the card
            say(f"== the agent's report is kept in {home(wt / REPORT_FILE)}")
    set_stage(t, "")  # the pid stays: once this process is gone, `alive` knows the run has ended
    record_run({**record, **resume_record(t), "finished": now(), "seconds": round(time.time() - began),
                "status": status}, say)
    stays = getattr(display_named(t.get("display")), "stays_in_review", False)
    if status == IN_REVIEW and (t.get("tab") or t.get("workspace")) and not stays:  # `task log` keeps what it showed
        say(f"== task {t['id']} is now {status}. Closing this tab; `task log {t['id']}` has the output.")
        closing = dict(t)
        t["display"] = t["tab"] = t["workspace"] = ""
        save_run(t)  # forget the ids first: they may be given to someone else's tab later
        close_display(closing)  # this process may end with its tab
        return
    say(f"== task {t['id']} is now {status}. This pane stays open; `task done {t['id']}` closes it.")


def resume_record(t):
    """The run's resumes and its memory (watch_memory), for METRICS: the stages it was resumed at, and why it was last
    cut short. A resumed run's record has only the reviews and usage since it was resumed: the rest was in the memory of
    the one cut short."""
    return {"resumed": (t.get("resumed") or "").split(), "interrupted": t.get("interrupted") or "",
            **({"mem_mb": t["mem_mb"]} if t.get("mem_mb") else {})}


def run_memory(pid):
    """MB of memory (resident) that a process, all it started, and what is in their process groups use together; None
    when ps cannot tell (Windows). A page that several of them share counts for each."""
    if WINDOWS:
        return None
    try:
        r = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,rss="], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    table, children = {}, {}
    for fields in map(str.split, r.stdout.splitlines()):
        if len(fields) == 4 and all(x.isdigit() for x in fields):
            p, parent, group, kb = map(int, fields)
            table[p] = group, kb
            children.setdefault(parent, []).append(p)
    found, todo = set(), [pid]
    while todo:
        p = todo.pop()
        if p in table and p not in found:
            found.add(p)
            todo += children.get(p, [])
            if p == table[p][0] and p != pid:  # it leads a group (the agent, its commands): what lost its parent there too
                todo += [x for x, (group, _) in table.items() if group == p]
    return round(sum(table[p][1] for p in found) / 1024) if found else None


def watch_memory(t):
    """Measure what this run uses, in a thread, soon and then every MEM_SECONDS, and keep the most in t["mem_mb"]
    (never saved) for METRICS: how much room a card of this repo needs (card_sizes)."""
    def measure():
        wait = min(MEM_SECONDS, 10)
        while True:
            time.sleep(wait)
            wait = MEM_SECONDS
            if mb := run_memory(os.getpid()):
                t["mem_mb"] = max(mb, t.get("mem_mb") or 0)
    threading.Thread(target=measure, daemon=True).start()


def take_card(t):
    """The card's item and Status, from the one board read the run makes anyway: the run file has neither.
    read_only: who runs is not asked here, and a missing ps must not block the card of a run that did its work."""
    item = next((x for x in tasks(read_only=True) if x["id"] == t["id"]), None)
    t["item"] = item["item"] if item else ""
    if item:
        t["status"], t["runs_on"] = item["status"], item["runs_on"]


def take_own_card(t, say):
    """take_card for a run about to push, report and move its card: False when the card went to another machine
    meanwhile. Then this run does none of that, and its work stays in its worktree; the Issue says where, once. A card
    that left the open columns, or names no machine any more, went to no machine: its work is delivered, as with one
    machine. But after this machine was silent too long (was_silent), another may have taken the card over, and even
    finished it."""
    take_card(t)
    silent = machine_config() is not None and was_silent(t)
    if silent and not t["item"]:
        done = next((x for x in tasks(include_done=True, read_only=True) if x["id"] == t["id"]), None)
        if done and done["runs_on"] and not mine(done):
            t.update(item=done["item"], status=done["status"], runs_on=done["runs_on"])
    if not t["item"] or mine(t) or not t["runs_on"] and not (silent and t["status"] != IN_PROGRESS):
        return True
    me, wt, to = machine_config()["name"], home(t["worktree"]), t["runs_on"] or "another machine"
    say(f"== the card runs on {to} now, not on {me}: nothing is pushed, and the card stays as it is")
    say(f"== what this run did is kept in {wt}")
    try:
        comment(t, f"{RUNS_ON_MARK}\n\n## {MACHINE_FIELD}\n\nThe run on {me} ended after the card went to "
                   f"{to}. It pushed nothing and did not move the card. What it did is "
                   f"kept in {wt} on {me}.")
    except RuntimeError as e:  # never raised: the caller would block the other machine's card for it
        say(f"== could not say so on the Issue: {e}")
    return False


def finish(t, report, code, say, auto_review="", blocked_override="", again=False, review_verdict=""):
    """Commit and push the agent's work, open or update the PR, report on the Issue, move the card.
    again: the run was cut short in finish and resumed. All of it gives the same result once more, but the report:
    it is not written again when the Issue's last report is the same (but for the line on the resume).
    review_verdict: the run's last automated review for the Review field (set_review; "": none, cleared)."""
    parsed = AgentReport(report, auto_review=auto_review)
    wt = t["worktree"]
    twins = stage_all(t, wt)
    if twins:
        say(f"== left out {', '.join(twins)}: each is a file the repo tracks, under its other Unicode form (NFC/NFD)")
    if git_shared(wt, "diff", "--cached", "--quiet").returncode != 0:
        git_shared(wt, "commit", "-q", "-m", f"task {t['id']}: {t['title']}", check=True)
    base = base_ref(t, wt)
    ahead = git_shared(wt, "rev-list", "--count", f"{base}..HEAD").stdout.strip() not in ("", "0")
    if ahead and sandbox_mode() != "off":
        # the agent's user pushes with its own GitHub sign-in; what reached GitHub is then read from GitHub, never
        # from the git the agent could have set up (decision 28)
        push_branch(wt, t["branch"], say)
        ahead = (branch_compare(t, base) or {}).get("ahead_by", 0) > 0

    # the Watchdog stopped the last agent, after its one resume (run_worker); `interrupted` stays "silent" after a
    # resume, so it would also name a resumed agent that ended on its own
    if not report.strip() and t.get("agent_silenced"):
        # how long it was silent is in the log: a descendant may have used CPU for a while before it hung
        parsed.blocked = f"the watchdog stopped the agent: no output and no CPU used, see `task log {t['id']}`"
    elif not report.strip():
        parsed.blocked = f"agent exited without a report (exit {code}), see `task log {t['id']}`"
    elif blocked_override:
        parsed.blocked = blocked_override
    elif not parsed.blocked and not ahead and not t.get("research"):  # a research task's report is its result
        parsed.blocked = "agent wrote a report but changed no files"
    if parsed.blocked_text.strip() != parsed.blocked and not choice_lines(parsed.blocked_text) \
            and re.search(r"(?m)^\d+\.\s", parsed.blocked_text):
        say("== the numbered options under `## Blocked` do not read as 2 or 3 choices: shown as text, no choice to answer")
    head = ""
    if ahead:
        if sandbox_mode() == "off":
            push_branch(wt, t["branch"], say)
        head = git_shared(wt, "rev-parse", "HEAD").stdout.strip()
        body, kept_pr = fit_report(t, parsed, lambda p: p.pr_body(t))
        if kept_pr:
            say(f"== the report is too long for the PR: cut there, the whole of it is in {home(kept_pr)}")
        t["pr"] = upsert_pr(t, body, bool(parsed.blocked), base.split("/", 1)[-1])
        say(f"== PR: {t['pr']}")
    status = BLOCKED if parsed.blocked else IN_REVIEW
    said = run_line(status, parsed.blocked, t.get("pr", "") if ahead else "", head if status == IN_REVIEW else "")
    body, kept = fit_report(t, parsed, lambda p: p.issue_comment(t.get("pr", "") if ahead else "", run_lines(t, report), said))
    if kept:
        say(f"== the report is too long for a comment: cut there, the whole of it is in {home(kept)}")
    if again and re.sub(RESUMED_LINE, "", issue(t)["report"]) == re.sub(RESUMED_LINE, "", without_run_line(body)):
        say("== the report is on the Issue already")
    else:
        comment(t, body)
    try:  # before the Status: the card must never move with the verdict of an earlier review on it
        set_review(t, review_verdict)
    except RuntimeError as e:  # the verdict is in the report anyway: the field must never cost the run
        say(f"== could not set the Project's {REVIEW_FIELD} field: {e}")
    set_status(t, status, reason=parsed.blocked, digest_=digest(report=body), sha=head if status == IN_REVIEW else "")
    return status


def push_branch(wt, branch, say):
    """Push the worktree's HEAD to the task's branch and make that its upstream, for a person's `git push` and `git
    status` there. Not `git push -u`: it writes the clone's config each time, and when another git has it locked it
    exits 0 with the old upstream (the base). Here only the write is tried again, not the push, and only when needed."""
    git_shared(wt, "push", "-q", "origin", f"HEAD:{branch}", check=True)
    if git_shared(wt, "rev-parse", "--symbolic-full-name", "@{u}").stdout.strip() == f"refs/remotes/origin/{branch}" \
            or git_shared(wt, "symbolic-ref", "-q", "HEAD").returncode != 0:  # on no branch: nothing to set, as push -u
        return
    r = git_config(wt, "branch", "-q", f"--set-upstream-to=origin/{branch}")
    if r.returncode != 0:  # what the card asked for is pushed: it goes on
        say(f"== pushed, but could not set origin/{branch} as the branch's upstream: {git_said(r)}")


def upsert_pr(t, body, draft, base):
    pr = find_pr(t)
    body_file = DATA / f"pr-body-{t['id']}.md"
    body_file.write_text(body)
    if pr is None or pr["state"] != "OPEN":
        out_ = gh("pr", "create", "--repo", t["repo"], "--head", t["branch"], "--base", base,
                  "--title", t["title"], "--body-file", body_file, *(["--draft"] if draft else []))
        url = out_.strip().splitlines()[-1]
    else:
        url = pr["url"]
        gh("pr", "edit", url, "--body-file", body_file)
        if pr["isDraft"] != draft:
            gh("pr", "ready", url, *(["--undo"] if draft else []))
    body_file.unlink(missing_ok=True)
    return url


def pr_merged(t):
    """Whether the task's PR was merged, and the PR as REST gives it (None when it was found by its branch): the merge
    queue reads whether it conflicts from the same call. REST, not GraphQL: the watch asks every minute, and GraphQL
    has the tighter hourly limit. Without this machine's run file (the task ran elsewhere), the PR is
    found by its branch, as is a PR this machine's run did not open (made by hand after a run without changes).
    Only the newest PR of that branch counts, only if it closes this task's Issue, and not if it was merged before
    this machine's last run started: an older merged PR of a reused branch name never closes a card worked on again."""
    m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", t.get("pr") or "")
    if m:
        pull = gh_json("api", f"repos/{m[1]}/pulls/{m[2]}")
        if pull.get("merged") is True or mine(t) or pull.get("state") == "open":
            return pull.get("merged") is True, pull
        # closed, and another machine's card: that machine may have opened a newer one, found by its branch below
        t["pr"] = ""  # for the rest of this check too (delete_merged_branch)
    owner = t["repo"].split("/")[0]
    prs = gh_json("api", f"repos/{t['repo']}/pulls?head={owner}:task/{t['id']}&state=all&sort=created"
                         "&direction=desc&per_page=1")
    if not prs or not prs[0].get("merged_at") or prs[0]["merged_at"] < (load_run(t["id"]).get("started") or ""):
        return False, None
    return bool(re.search(rf"(?i)\bcloses {re.escape(board()['issues'])}#{t['id']}\b", prs[0].get("body") or "")), None


def find_pr(t):
    prs = gh_json("pr", "list", "--repo", t["repo"], "--head", t["branch"], "--state", "all",
                  "--limit", "1", "--json", "url,state,isDraft")
    return prs[0] if prs else None


def merged_pull(t):
    """The task's PR as REST gives it, to see whether its branch on GitHub can go: this machine's run's, else the
    newest of the task's branch; None without one."""
    m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", t.get("pr") or "")
    if m:
        return gh_json("api", f"repos/{m[1]}/pulls/{m[2]}")
    owner = t["repo"].split("/")[0]
    prs = gh_json("api", f"repos/{t['repo']}/pulls?head={owner}:task/{t['id']}&state=all&sort=created"
                         "&direction=desc&per_page=1")
    return prs[0] if prs else None


def delete_merged_branch(t, pull=None):
    """Delete the task's branch on GitHub once its PR is merged: GitHub does it only when the repo's "Automatically
    delete head branches" is on. Only task/<id>, only while it is at the merged PR's head commit (a commit pushed since
    stays), and not while an open PR is based on it (deleting it would close that PR). pull: the merged PR as REST
    gives it ({merged, head: {ref, sha}}); None reads it. Never raises: the merge stands whatever happens here, and
    why the branch stayed goes in the events (`branch`). Returns what it did, as one line ("" for nothing)."""
    branch, repo = f"task/{t['id']}", t.get("repo") or ""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return ""
    try:
        if pull is None:
            pull = merged_pull(t)
        head = (pull or {}).get("head") or {}
        if not (pull or {}).get("merged") and not (pull or {}).get("merged_at"):
            return ""  # open, or closed without merging: the branch is still someone's work
        if head.get("ref") != branch or not head.get("sha") or \
                ((head.get("repo") or {}).get("full_name") or repo).lower() != repo.lower():  # a fork's is not ours
            return ""
        try:
            tip = gh_json("api", f"repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
        except RuntimeError as e:
            if re.search(r"\b404\b|Not Found", str(e)):
                return ""  # gone already: GitHub's setting, or someone deleted it
            raise
        why = (f"it is at {tip[:7]}, not at the merged PR's {head['sha'][:7]}" if tip != head["sha"] else
               "an open PR is based on it" if gh_json(
                   "api", f"repos/{repo}/pulls?base={quote(branch, safe='/')}&state=open&per_page=1") else "")
        if why:
            reason = f"kept {branch} on GitHub: {why}"
            emit(t, "branch", action="kept", pr=t.get("pr", ""), reason=reason)
            return reason
        gh("api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{branch}")
    except (RuntimeError, ValueError, KeyError, TypeError) as e:  # no permission, a rule of the branch, GitHub down
        reason = f"could not delete {branch} on GitHub: {e}"
        emit(t, "branch", action="failed", pr=t.get("pr", ""), reason=reason)
        return reason
    reason = f"deleted {branch} on GitHub: its PR was merged"
    emit(t, "branch", action="deleted", pr=t.get("pr", ""), reason=reason)
    return reason


REPO_SETTINGS = STATE / "repo-settings.json"  # {repo: [delete_branch_on_merge, when asked]}: each repo once a day
REPO_SETTINGS_MAX_AGE = 24 * 3600


def repo_setting_lines(repos):
    """One line for each repo whose GitHub keeps merged branches ("Automatically delete head branches" off). Each repo
    is asked once a day (REPO_SETTINGS), so the line comes once a day too. task-hub deletes task/<id> itself
    (delete_merged_branch); the setting covers branches merged in other ways. Never raises: it is only advice."""
    cache_ = read_json(REPO_SETTINGS)
    lines, asked = [], False
    for repo in sorted(repos):
        cached = cache_.get(repo)
        if isinstance(cached, list) and len(cached) == 2 and isinstance(cached[1], (int, float)) \
                and 0 <= time.time() - cached[1] < REPO_SETTINGS_MAX_AGE:
            continue
        try:
            value = (gh_json("api", f"repos/{repo}") or {}).get("delete_branch_on_merge")
        except (RuntimeError, ValueError, AttributeError):  # asked again tomorrow, not at every check
            value = None
        cache_[repo], asked = [value, time.time()], True
        if value is False:  # None: not said (GitHub shows it only to who may change it)
            lines.append(f'settings: {repo} keeps merged branches (GitHub\'s "Automatically delete head branches" is '
                         f"off); task-hub deletes task/<id> itself, but turn it on: https://github.com/{repo}/settings")
    if asked:
        with contextlib.suppress(OSError):
            write_atomic(REPO_SETTINGS, json.dumps(cache_, indent=1))
    return lines


REMOVING = "removing"  # run record's `cleanup`: what was in the worktree was looked at, and a removal of it has begun


def uncommitted(wt):
    """The files of a worktree that no commit has: changed, deleted or new, not those git ignores. None when git cannot
    read the worktree."""
    if not (wt / ".git").exists():  # git would answer for a repository around it, e.g. of the home folder
        return None
    r = git_shared(wt, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=normal")
    if r.returncode != 0:
        return None
    entries = [(line[:2], line[3:]) for line in r.stdout.split("\0") if line]
    if sys.platform == "darwin" and any(state == "??" and not path.isascii() for state, path in entries):
        # a tracked file's name in its other Unicode form is that same file, which stage_all leaves out of every commit
        tracked = {unicodedata.normalize("NFC", p) for p in git_shared(wt, "ls-files", "-z").stdout.split("\0") if p}
        entries = [(state, path) for state, path in entries
                   if state != "??" or unicodedata.normalize("NFC", path) not in tracked]
    return [path for _, path in entries]


def unpushed(t, repo, tips, branch):
    """How many commits of tips would go with the task's worktree and its local branch ("" when that stays): on no other
    branch of the clone, none of origin's, and not on GitHub. GitHub is asked last, only about commits this clone knows from nowhere else: a PR
    merged as one new commit, its branch deleted, leaves such, and GitHub keeps them. Raises RuntimeError when that
    cannot be told."""
    count = 0
    for tip in dict.fromkeys(tips):
        r = git_shared(repo, "rev-list", "--count", tip, "--not", "--remotes",
                       *([f"--exclude={branch}"] if branch else []), "--branches", check=True)
        if int(r.stdout) > count:
            try:
                gh_json("api", f"repos/{t['repo']}/commits/{tip}")
            except RuntimeError as e:
                if not re.search(r"\b(404|422)\b", str(e)):
                    raise RuntimeError(f"could not ask GitHub whether it has commit {tip[:7]}: {clip(str(e), 200)}")
                count = int(r.stdout)
    return count


def unsaved_work(t, repo, wt, branch):
    """What a cleanup would lose for good, and what the human can do about it, as one line; "" for nothing. repo: the
    task's clone; wt, branch: the worktree (or None) and the local branch (or "") it is about to remove."""
    git = ("" if sandbox_mode() == "off" else f"sudo -u {sandbox_user()} -H ") + f"git -C {shlex.quote(str(repo))}"
    drop, tips, files = [], [], []
    if wt:
        drop.append(f"{git} worktree remove --force {shlex.quote(str(wt))}")
        files = uncommitted(wt)
        if files is None:
            return f"kept {home(wt)}: git cannot read it; look for work of yours in it, then delete the folder"
        tips.append(git_shared(wt, "rev-parse", "--verify", "-q", "HEAD").stdout.strip())
    if branch:
        tips.append(git_shared(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").stdout.strip())
        if tips[-1]:
            drop.append(f"{git} branch -D {branch}")
    where = home(wt) if wt else f"branch {branch} in {home(repo)}"
    try:
        commits = unpushed(t, repo, [tip for tip in tips if tip], branch)
    except (RuntimeError, ValueError) as e:
        return f"kept {where}: {e}"
    names = ", ".join(files[:3]) + (", ..." if len(files) > 3 else "")
    what = [*([f"{plural(len(files), 'file', 'files')} not committed ({names})"] if files else []),
            *([f"{plural(commits, 'commit', 'commits')} not pushed"] if commits else [])]
    if not what:
        return ""
    return (f"kept {where}: {' and '.join(what)}, only on this machine. Commit and push to task/{t['id']}, or throw it "
            f"away with `{'; '.join(drop)}`")


def cleanup(t):
    """Close this task's tab or workspace, remove its worktree and its local branch (only ones task-hub made).

    The branch on GitHub is the PR's: delete_merged_branch deletes it when the card is Done because its PR was
    merged, before this. The local one would only pile up in task-hub's clone.
    Work that is only on this machine (unsaved_work) is never removed: everything then stays as it is, so the card can
    also be put back and run again, and the event `cleanup` says why, once.
    Returns "" when done, else what is left: the run record then stays, so the next check tries again.
    """
    saved = load_run(t["id"])
    t = {**t, **saved}  # remove the saved run's resources, even if the card's settings changed
    with contextlib.suppress(RuntimeError):  # what a cut-short agent left running must not write on in its worktree
        stop_left_commands(t, lambda _line: None)
    if sandbox_mode() == "off":
        try:
            refuse_after_user()
        except RuntimeError as e:  # left for the human to delete, as the message says
            close_display(t)
            return str(e)
    wt = Path(t.get("worktree") or "")
    repo = clone_dir(t["repo"]) if t.get("repo") else None
    has_worktree = bool(t.get("worktree")) and (DATA / "worktrees") in wt.parents and wt.exists()
    has_branch = bool(repo) and t.get("branch") == f"task/{t['id']}" and (repo / ".git").exists()
    if (has_worktree or has_branch) and t.get("cleanup") != REMOVING:  # a removal cut short: git can no longer read it
        kept = unsaved_work(t, repo, wt if has_worktree else None, t["branch"] if has_branch else "")
        if saved and (kept or REMOVING) != t.get("cleanup"):
            save_run({**t, "cleanup": kept or REMOVING})
        if kept:
            if kept != t.get("cleanup"):
                emit(t, "cleanup", action="kept", pr=t.get("pr", ""), reason=kept)
            return kept
    close_display(t)
    if saved:
        set_aside_report(t, "undelivered")  # a run stopped at a usage limit, say, and its card then Done
    if has_worktree:
        git_shared(repo, "worktree", "remove", "--force", wt)
        if wt.exists():  # a failed removal unregisters it but leaves the folder, which git then refuses to touch
            if sandbox_mode() == "off":
                shutil.rmtree(wt, ignore_errors=True)
            else:  # the agent's user made what is in it
                run(*as_agent(["rm", "-rf", "--", wt]))
            git_shared(repo, "worktree", "prune")
        if wt.exists():
            return f"worktree {home(wt)} could not be removed"
    if has_branch:
        git_shared(repo, "branch", "-D", t["branch"])
        if git_shared(repo, "rev-parse", "--verify", "-q", f"refs/heads/{t['branch']}").returncode == 0:
            return f"branch {t['branch']} could not be deleted"
        # git deletes the branch and exits 0 even when the config was locked: then its section is still there
        if git_shared(repo, "config", "--get-regexp", rf"^branch\.{t['branch']}\.").returncode == 0:
            git_config(repo, "config", "--remove-section", f"branch.{t['branch']}")
    (ASKED / f"{t['id']}.json").unlink(missing_ok=True)
    shutil.rmtree(commands_dir(t), ignore_errors=True)
    (RUNS / f"{t['id']}.json").unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        (RUNS / f"{t['id']}.lock").unlink(missing_ok=True)
    return ""


# ---------- sharing: a task's copy on a team's board ----------

def share_config(repo):
    """[share] for one place to share to: its team Project, the title prefix, the single-select fields to set, and
    the Status table (`status.<column>`, for every place; `<repo>.status.<column>`, for this one). Names are matched
    without regard to case, as configparser lowers them."""
    s, key = config()["share"], repo.lower()
    project = s.get(key, "").strip()
    if project and not re.fullmatch(r"[\w.-]+/\d+", project):
        raise RuntimeError(f"[share] {repo} must be a Project as <owner>/<number>, got {project!r}")
    prefix = s.get(f"{key}.title", "")
    if len(prefix) >= 2 and prefix[0] == prefix[-1] == '"':  # quoted: a space at its end stays
        prefix = prefix[1:-1]
    named = lambda start: {k[len(start):]: v.strip() for k, v in s.items() if k.startswith(start) and k != start}
    return {"project": project, "title": prefix, "fields": named(f"{key}.field."),
            "status": {**named("status."), **named(f"{key}.status.")}}


def share_body(goal):
    """The team's Issue body: the notice that task-hub overwrites it, then the Goal as it is."""
    return f"{SHARED_MARK}\n{SHARE_NOTICE}\n\n{goal.strip()}\n"


def share_column(status, settings, columns, project):
    """The team's column (an option of columns, by lowered name) for a personal Status: [share], then a column of the
    same name, then SHARE_STATUS; None when the team has none of them. One that [share] names but the team lacks raises."""
    wanted = settings["status"].get(status.lower())
    if wanted and wanted.lower() not in columns:
        raise RuntimeError(f'the team\'s Project {project} has no column "{wanted}" (status.{status})')
    return columns.get((wanted or status).lower()) or columns.get(SHARE_STATUS.get(status, "").lower())


class TeamGitHub:
    """The connector for a team's GitHub: an Issue in its repo, and a card on its Project. Another kind of place to
    share to (Jira, ...) is another connector with the same methods; `task share` and `set_status` stay as they are.
    (docs/architecture/designs/team-sync.md)"""

    def __init__(self, repo, project=""):
        self.repo, self.project, self.card = repo, project, None

    def ref(self, number):
        return f"{self.repo}#{number}"

    def prepare(self, status, settings):
        """Read the team's Project and work out the card's values before anything is written: a column, a field or a
        value it does not have stops the share with nothing made. Returns the team's column for status, or ""."""
        if not self.project:
            return ""
        owner, number = self.project.split("/")
        where = f"[share] in {home(CONFIG)}"
        try:
            project = (graphql(PROJECT_QUERY, owner=owner, number=int(number))["repositoryOwner"] or {}).get("projectV2")
            if not project:
                raise RuntimeError(f"no user or organization {owner}")
        except RuntimeError as e:
            fail(f"cannot read the team's Project {self.project}: {e}",
                 f"run `gh auth refresh -s project`, and check --project or {where}")
        by_name = {f["name"].lower(): f for f in project["fields"]["nodes"] if f}
        options = lambda f: {o["name"].lower(): o for o in f.get("options") or []}
        values, column = [], ""
        if "status" in by_name:
            columns = options(by_name["status"])
            try:
                found = share_column(status, settings, columns, self.project)
            except RuntimeError as e:
                fail(str(e), f"columns: {', '.join(o['name'] for o in columns.values())}; fix {where}")
            if found:
                values.append((by_name["status"]["id"], found["id"]))
                column = found["name"]
        for name, value in settings["fields"].items():
            field = by_name.get(name)
            if not field or field.get("dataType") != "SINGLE_SELECT":
                fail(f'the team\'s Project {self.project} has no single-select field "{name}"', f"fix {where}")
            if value.lower() not in options(field):
                fail(f'the field "{field["name"]}" of the team\'s Project {self.project} has no option "{value}"',
                     f"options: {', '.join(o['name'] for o in options(field).values())}; fix {where}")
            values.append((field["id"], options(field)[value.lower()]["id"]))
        self.card = {"id": project["id"], "owner": owner, "number": number, "values": values}
        return column

    def create_issue(self, title, body):
        """The team's Issue, assigned to you. Returns its number and url."""
        f = DATA / "share-issue.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
        try:
            url = gh("issue", "create", "--repo", self.repo, "--title", title, "--body-file", f,
                     "--assignee", "@me").strip().splitlines()[-1]
        finally:
            f.unlink(missing_ok=True)
        return url.rstrip("/").rsplit("/", 1)[-1], url

    def body_file(self, kind, number, text):
        f = DATA / f"share-{kind}-{self.repo.replace('/', '-')}-{number}.md"  # two runs may write at once
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def comment(self, number, body):
        f = self.body_file("comment", number, body)
        try:
            gh("issue", "comment", number, "--repo", self.repo, "--body-file", f)
        finally:
            f.unlink(missing_ok=True)

    def edit(self, number, title, body):
        """Write the title and body again: task-hub's copy, whatever the team changed in it (its notice says so)."""
        f = self.body_file("body", number, body)
        try:
            gh("issue", "edit", number, "--repo", self.repo, "--title", title, "--body-file", f)
        finally:
            f.unlink(missing_ok=True)

    def close(self, number):
        gh("issue", "close", number, "--repo", self.repo)

    def move(self, number, status, settings):
        """Put the Issue's card on the team's Project in the column for status. One read finds the card, the Project's
        columns, and the card's column now: the mutation only when the column changes. Returns the column, or "" when
        the Issue has no card or the Project no column for it."""
        owner, name = self.repo.split("/")
        items = ((graphql(TEAM_CARD_QUERY, owner=owner, name=name, number=int(number))["repository"] or {})
                 .get("issue") or {}).get("projectItems", {}).get("nodes") or []
        items = [x for x in items if x and x.get("project")]
        project = self.project or settings["project"]  # the saved choice, then [share]; legacy links may name none
        at = f"/{project.split('/')[0]}/projects/{project.split('/')[-1]}".lower() if project else ""
        item = next((x for x in items if x["project"].get("url", "").lower().endswith(at)), None) if at else \
            (items[0] if items else None)
        if not item:
            return ""
        field = next((f for f in item["project"]["fields"]["nodes"] if f and f.get("name", "").lower() == "status"),
                     None)
        if not field:
            return ""
        found = share_column(status, settings, {o["name"].lower(): o for o in field.get("options") or []},
                             item["project"].get("url", project))
        if not found:
            return ""
        now_ = next((v.get("name") for v in item["fieldValues"]["nodes"]
                     if v and (v.get("field") or {}).get("id") == field["id"]), None)
        if now_ != found["name"]:
            gh("project", "item-edit", "--id", item["id"], "--project-id", item["project"]["id"],
               "--field-id", field["id"], "--single-select-option-id", found["id"])
        return found["name"]

    def add_card(self, url):
        """Put the Issue on the team's Project with the values prepare() worked out (no Project: nothing)."""
        if not self.card:
            return
        c = self.card
        item = gh_json("project", "item-add", c["number"], "--owner", c["owner"], "--url", url, "--format", "json")["id"]
        for field, option in c["values"]:
            gh("project", "item-edit", "--id", item, "--project-id", c["id"], "--field-id", field,
               "--single-select-option-id", option)


def to_team(t, what, change):
    """Copy a change to the task's team Issue (`task share`): change(connector, number). Only for a task with a link
    (t["link"]: launch's issue() read, kept in the run file, or the command's own issue() read): no GitHub call is added
    to find it. A failure stops nothing: one line on stderr, as a failed notification or cache (lld.md 8)."""
    m = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", t.get("link") or "")
    if not m:
        return
    try:
        change(TeamGitHub(m[1], t.get("link_project") or ""), m[2])
    except (RuntimeError, OSError, ValueError, LookupError, TypeError, AttributeError) as e:
        print(f"warning: task {t['id']}: could not copy {what} to {m[0]}: {e}", file=sys.stderr, flush=True)


def add_closes(url, ref):
    """`Closes <ref>` in an open PR's body, after its other Closes lines. False when it is closed or has it already."""
    pr = gh_json("pr", "view", url, "--json", "body,state")
    body = pr.get("body") or ""
    if pr.get("state") != "OPEN" or re.search(rf"(?im)^closes {re.escape(ref)}\s*$", body):
        return False
    closes = list(re.finditer(r"(?im)^closes \S+[ \t]*$", body))
    at = closes[-1].end() if closes else len(body.rstrip())
    f = DATA / f"pr-body-{ref.replace('/', '-').replace('#', '-')}.md"
    f.write_text(body[:at] + f"\n\nCloses {ref}" + body[at:])
    try:
        gh("pr", "edit", url, "--body-file", f)
    finally:
        f.unlink(missing_ok=True)
    return True


def share_pr(t, ref):
    """The lines about the task's PR once it is shared: its PR closes the team's Issue too. A run still going
    rewrites its PR's body when it finishes, from what it read when it began."""
    if t.get("running"):
        return [f"help: its run began before it was shared, so that run's PR closes only #{t['id']}: run this again "
                "once the run ends (later runs add it themselves)"]
    if t.get("pr") and add_closes(t["pr"], ref):
        return [f"  pr: {t['pr']} (closes {ref} too now)"]
    return []


# ---------- merge queue: approved PRs kept up to date and merged one at a time (docs/operations.md) ----------

MERGE_QUEUE = STATE / "merge-queue.json"  # {"queue": [...]}: the approved PRs, oldest approval first
MERGE_QUEUE_LOCK = STATE / "merge-queue.lock"  # held for each read-change-write of MERGE_QUEUE (`task merge`, sync)
MERGE_WORK_LOCK = STATE / "merge-queue.work.lock"  # held by the one task-hub working the queue (`task watch`, `task`)
# after a push, how long "no checks" may only mean GitHub has not started them yet (tests: 0)
CHECKS_GRACE = float(os.environ.get("TASK_CHECKS_GRACE_SECONDS") or 120)
MERGE_READY = {"CLEAN", "HAS_HOOKS"}  # mergeStateStatus values GitHub merges at once
MERGE_WAIT = {"BLOCKED", "UNKNOWN", ""}  # may still change by itself (GitHub recomputing): waited for up to ci_minutes
MERGE_STATES = {"BLOCKED": "a required review or a rule of the branch is missing",
                "UNSTABLE": "a check that is not required failed or has not finished",
                "DRAFT": "the PR is a draft"}
CONFLICT_MARKER = r"(?m)^(<{7}|>{7})( |$)"


def merge_config():
    """[merge]: queue (off by default), prefix (fix In review PRs that conflict before anyone approves them), checks
    (all, or only the required ones), ci_minutes (how long to wait for them), rerun (run a commit's failed checks again
    once before blocking, or not), revert (watch the base's CI after each merge, on by default), resume (when a paused
    queue goes on: green, or only ack), local (local_ci_config). A bad value stops before anything changes."""
    m = config()["merge"]

    def switch(key, default="off"):
        value = m.get(key, "").strip().lower() or default
        if value not in ("on", "off"):
            fail(f"[merge] {key} must be on or off; got {value!r}", f"set  [merge]  {key} = on  in {home(CONFIG)} "
                                                                    f"({default} by default)")
        return value == "on"
    resume = m.get("resume", "").strip().lower() or "green"
    if resume not in ("green", "ack"):
        fail(f"[merge] resume must be green or ack; got {resume!r}", f"fix it in {home(CONFIG)} (default green)")
    checks = m.get("checks", "").strip().lower() or "all"
    if checks not in ("all", "required"):
        fail(f"[merge] checks must be all or required; got {checks!r}", f"fix it in {home(CONFIG)} (default all)")
    minutes = m.get("ci_minutes", "").strip() or str(CI_MINUTES)
    if not re.fullmatch(r"\d+", minutes) or int(minutes) < 1:
        fail(f"[merge] ci_minutes must be a whole number, 1 or more; got {minutes!r}",
             f"fix it in {home(CONFIG)} (default {CI_MINUTES})")
    rerun = m.get("rerun", "").strip() or str(MERGE_RERUNS)
    if rerun not in ("0", "1"):
        fail(f"[merge] rerun must be 0 or 1; got {rerun!r}",
             f"fix it in {home(CONFIG)} (default {MERGE_RERUNS}: run a commit's failed checks again once; 0: never)")
    return {"queue": switch("queue"), "prefix": switch("prefix"), "required": checks == "required",
            "ci_seconds": int(minutes) * 60, "rerun": int(rerun), "revert": switch("revert", "on"), "resume": resume,
            "local": local_ci_config(m)}


def local_ci_config(m):
    """{repo, in lower case: {command, workflow, check, seconds}} for the repos whose PRs this machine may test itself
    when GitHub has no runner for them: [merge] <repo>.local_ci (the command), <repo>.local_ci_check (the one check it
    stands in for, as workflow/check: two workflows often have a check of the same name) and local_ci_minutes."""
    found = {}
    for key, command in m.items():  # configparser gives the names in lower case
        if not key.endswith(".local_ci") or not command.strip():
            continue
        repo = key.removesuffix(".local_ci")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            fail(f"[merge] takes <owner>/<repo>.local_ci; got {key!r}", f"fix it in {home(CONFIG)} (docs/operations.md)")
        workflow, _, check = (x.strip() for x in m.get(f"{repo}.local_ci_check", "").partition("/"))
        if not workflow or not check:
            fail(f"[merge] {repo}.local_ci needs {repo}.local_ci_check: the check it stands in for",
                 f"set  [merge]  {repo}.local_ci_check = <workflow>/<check>  in {home(CONFIG)}, for example macos/test")
        found[repo] = {"command": command.strip(), "workflow": workflow, "check": check}
    minutes = m.get("local_ci_minutes", "").strip() or str(LOCAL_CI_MINUTES)
    if not re.fullmatch(r"\d+", minutes) or int(minutes) < 1:
        fail(f"[merge] local_ci_minutes must be a whole number, 1 or more; got {minutes!r}",
             f"fix it in {home(CONFIG)} (default {LOCAL_CI_MINUTES})")
    if found and (WINDOWS or sandbox_mode() != "off"):
        fail("[merge] <repo>.local_ci works on macOS and Linux only, with [sandbox] mode = off",
             f"take the .local_ci lines out of {home(CONFIG)}: the queue then waits for GitHub alone")
    return {repo: {**x, "seconds": LOCAL_CI_SECONDS or int(minutes) * 60} for repo, x in found.items()}


def read_queue():
    """The queue's entries: {id, repo, pr, queued, step, since, fixed, ci_wait, rerun, no_runner, local_ci}; none when the file
    is missing. rerun: {sha, checks: [{name, link}]}, the commit whose failed checks the queue ran again, and those
    checks. no_runner: the cancelled checks that never got a runner (no_runner_of). local_ci: this machine's own test
    of a commit (local_ci)."""
    q = read_json(MERGE_QUEUE).get("queue")
    return [e for e in q if isinstance(e, dict) and e.get("id") and e.get("pr")] if isinstance(q, list) else []


def read_merge_state():
    """The whole MERGE_QUEUE file: queue, watch (merges whose base CI is still to be seen), paused ({repo: why})."""
    data = read_json(MERGE_QUEUE)
    watch, paused = data.get("watch"), data.get("paused")
    return {"queue": read_queue(),
            "watch": [w for w in watch if isinstance(w, dict) and w.get("id") and w.get("repo")]
            if isinstance(watch, list) else [],
            "paused": {k: v for k, v in paused.items() if isinstance(v, dict)} if isinstance(paused, dict) else {}}


def change_merge_state(change):
    """Run change(state) on the whole file and write it back, under its lock: `task merge` and the sync both change it."""
    with file_lock(MERGE_QUEUE_LOCK, wait=True) as mine:
        if not mine:
            raise RuntimeError(f"another task-hub holds {home(MERGE_QUEUE_LOCK)}; try again")
        state = read_merge_state()
        result = change(state)
        write_atomic(MERGE_QUEUE, json.dumps(state, indent=1))
        return result


def change_queue(change):
    """Run change(entries) on the queue and write it back, under its lock."""
    return change_merge_state(lambda state: change(state["queue"]))


def queue_drop(tid):
    change_queue(lambda q: q.__setitem__(slice(None), [e for e in q if e["id"] != tid]))


def queue_set(e, **changes):
    e.update(changes)
    change_queue(lambda q: [x.update(changes) for x in q if x["id"] == e["id"]])


def queue_column():
    """Where an approved card waits: the optional wait for merge column when the board has it, else In review."""
    return WAIT_FOR_MERGE if WAIT_FOR_MERGE.lower() in board()["status_options"] else IN_REVIEW


def queue_entry(t):
    """The card's queue entry, with its open PR (this machine's run, else found by the task's branch); None without."""
    pr = (t.get("pr") or "") if mine(t) else ""  # another machine's: it may have opened a newer one than is known here
    if not pr and re.fullmatch(r"[\w.-]+/[\w.-]+", t.get("repo") or ""):
        found = find_pr({**t, "branch": t.get("branch") or f"task/{t['id']}"})
        pr = found["url"] if found and found["state"] == "OPEN" else ""
    m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/\d+", pr)
    return {"id": t["id"], "repo": m[1], "pr": pr, "queued": now(), "step": "update"} if m else None


def position(q, e):
    return [x["repo"].lower() for x in q].count(e["repo"].lower())


def pr_view(url):
    return gh_json("pr", "view", url, "--json",
                   "url,state,isDraft,headRefName,baseRefName,headRefOid,mergeable,mergeStateStatus")


def pr_checks(url, required, workflow=False):
    """The PR's checks as [{name, bucket, link}] (bucket: pass, fail, pending, skipping or cancel); [] when it has none.
    workflow: each one's workflow too."""
    try:
        r = run(GH, "pr", "checks", url, *(["--required"] if required else []), "--json",
                "name,bucket,link" + (",workflow" if workflow else ""), timeout=NET_SECONDS)
    except FileNotFoundError:
        raise RuntimeError(f"gh not found ({GH})") from None
    if r.stdout.strip():  # it exits 8 while one is pending and 1 when one failed: the JSON says which
        with contextlib.suppress(ValueError):
            checks = json.loads(r.stdout)
            if isinstance(checks, list):
                return checks
    if re.search(r"no (required )?checks reported", r.stderr + r.stdout):
        return []
    raise RuntimeError(((r.stderr or r.stdout).strip().splitlines() or ["gh pr checks failed"])[-1])


def git_out(wt, *args):
    return git_shared(wt, *args).stdout.strip()


def unmerged(wt):
    return git_out(wt, "diff", "--name-only", "--diff-filter=U").splitlines()


def merge_worktree(t, head):
    """The task's worktree on the PR's branch, as the branch is on GitHub: where its base is merged into it."""
    repo_dir = ensure_clone(t["repo"])  # fetches: the base as it is now
    wt = Path(t.get("worktree") or DATA / "worktrees" / t["id"])
    if not (wt / ".git").exists():  # the task ran on another machine, or its worktree was removed
        git_shared(repo_dir, "worktree", "prune")
        git_config(repo_dir, "worktree", "add", "-q", "-B", head, wt, f"origin/{head}", check=True)
        t.update(worktree=str(wt), branch=head)
        save_run(t)  # cleanup removes it with the card
        ensure_internal_excludes(wt)
        return wt
    if git_out(wt, "rev-parse", "--abbrev-ref", "HEAD") != head:
        raise RuntimeError(f"the worktree {home(wt)} is not on the PR's branch {head}")
    if git_out(wt, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError(f"the worktree {home(wt)} has changes nobody committed; commit or undo them")
    if git_shared(wt, "merge", "--ff-only", "-q", f"origin/{head}").returncode != 0:
        raise RuntimeError(f"branch {head} on GitHub and the worktree {home(wt)} have both changed; "
                           f"merge origin/{head} in that worktree (or delete it to start from GitHub's)")
    return wt


def merge_block(t, e, reason):
    """The queue stops for this card: why, on the Issue and the card. The next PR of its repo goes on."""
    if gone := approval_gone(t, e):  # sent back meanwhile, say: another machine may run it already
        return gone
    must_lead()
    comment(t, f"{MERGE_MARK}{run_line(BLOCKED, f'merge queue: {reason}', e['pr'])}\n\n## Merge queue\n\nBlocked: {reason}"
               f"\n\nPR: {e['pr']}\n\n"
               f"Fix it, then run `task merge {t['id']}` to queue it again.")
    set_status(t, BLOCKED, reason=f"merge queue: {reason}")
    queue_drop(t["id"])  # last: a GitHub failure above leaves it queued, to try again at the next check
    return f"blocked: {reason}"


def close_merged(t, pull=None):
    """Its PR was merged: close the Issue (GitHub's "Closes ..." works only for PRs into the default branch, and can
    miss even those), move the card to Done, delete its branch on GitHub, clean up. pull: the merged PR (REST's
    shape), when the caller has it."""
    must_lead()
    gh("issue", "close", t["id"], "--repo", board()["issues"])
    to_team(t, "the close", lambda team, n: team.close(n))  # GitHub did not close it either
    set_status(t, DONE)
    delete_merged_branch(t, pull)
    cleanup(t)


def merge_queue(open_, settings, lines, changed, errors):
    """[merge] queue: cards a human moved to wait for merge join the queue, and the first PR of each repo takes its next
    step. Only one PR per repo moves at a time: each merge changes the base the next one is merged with."""
    cards = {t["id"]: t for t in open_}
    try:
        column = queue_column()
        queued = {e["id"] for e in read_queue()}
        # dragged to wait for merge on GitHub: approved like `task merge`, in the order the cards were moved
        for t in sorted((t for t in open_ if t["status"] == WAIT_FOR_MERGE and t["id"] not in queued),
                        key=lambda t: t["updated"]):
            e = queue_entry(t)
            if not e:
                lines.append(f"merge: task {t['id']} is in {WAIT_FOR_MERGE} but has no open PR")
                continue
            n = change_queue(lambda q: q.append(e) or position(q, e))
            emit(t, "queued", pr=e["pr"], reason=f"position {n} in the merge queue of {e['repo']}")
            lines.append(f"merge: task {t['id']} joined the queue of {e['repo']} (position {n})")
    except RuntimeError as err:
        errors.append({"id": "", "error": f"merge queue: {err}"})
        return
    with file_lock(MERGE_WORK_LOCK) as mine:
        if not mine:
            lines.append("merge: another task-hub is working the queue")
            return
        revert_watch(settings, lines, errors)  # before the merges below: a merge made now is first looked at next time
        state = read_merge_state()
        local_ci_sweep(state["queue"])
        heads = {}
        for e in state["queue"]:
            heads.setdefault(e["repo"].lower(), e)
        for e in heads.values():
            if p := state["paused"].get(e["repo"].lower()):
                lines.append(f"merge: the queue of {e['repo']} is paused: {p.get('reason', '')} "
                             f"(`task merge --resume {e['repo']}`)")
                continue
            t = cards.get(e["id"])
            before = t["status"] if t else ""
            try:
                line = merge_step(t, e, column, settings)
            except (RuntimeError, OSError) as err:  # GitHub or git: the same step again at the next check
                errors.append({"id": e["id"], "error": f"merge queue: {err}"})
                continue
            if line:
                lines.append(f"merge: task {e['id']}: {line}")
            if t and t["status"] != before:
                changed.append({"id": t["id"], "title": t["title"], "now": t["status"]})


def queued_after(e, fetched):
    """Whether the entry was queued after the board was read at fetched (UNIX time). `queued` has whole seconds:
    queued within the second the read began counts as after, so the entry waits one check rather than leaving."""
    try:
        queued = datetime.datetime.strptime(e.get("queued") or "", "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return queued.replace(tzinfo=datetime.timezone.utc).timestamp() >= int(fetched)


def merge_step(t, e, column, settings):
    """One step of the first PR of a repo's queue; returns what it did, as one line."""
    if t and t["status"] != column and queued_after(e, t["fetched"]):
        return None  # queued since the board was read (`task merge` moved it meanwhile): the next check sees it
    if not t or t["status"] != column:  # a human moved it (or `task done`): no longer approved
        queue_drop(e["id"])
        return f"left the queue ({t['status'] if t else 'no longer open'})"
    if t["running"]:
        return f"waiting for its run ({t.get('stage') or 'starting'})"
    if on := still_on(t["id"]):  # moved to wait for merge on GitHub while another machine runs it
        return f"waiting for its run on {on}"
    pr = pr_view(e["pr"])
    if pr["state"] == "MERGED":  # merged by hand: the merge watch moves the card to Done
        queue_drop(e["id"])
        return "its PR was merged elsewhere"
    if pr["state"] != "OPEN":
        return merge_block(t, e, f"its PR was closed without merging: {e['pr']}")
    if pr.get("isDraft"):
        return merge_block(t, e, f"its PR is a draft: {e['pr']}")
    t["pr"] = e["pr"]
    line = merge_ci(t, e, pr, settings) if e.get("step") == "ci" else merge_update(t, e, pr, settings)
    local = local_ci_of(e, pr["headRefOid"])
    if local.get("state") == "running":
        line += f"; testing {local['sha'][:7]} on this machine meanwhile ({local_ci_minutes(local)} min)"
    if t.get("local_ci_error"):
        line += f"; its test on this machine: {t['local_ci_error']}"
    return line


def approval_gone(t, e):
    """With several machines, just before the queue changes the PR or the card: whether the card left wait for merge since this
    check read the board (`task merge --cancel` or `task send-back` on another machine, which cannot reach the queue
    here). Then the PR leaves the queue; returns the line that says so, else "". RuntimeError when nobody can tell."""
    if not several_machines():
        return ""
    card = card_now(t)
    if card.get("status") == WAIT_FOR_MERGE:
        return ""
    queue_drop(e["id"])
    t["status"] = card.get("status") or t["status"]
    return f"left the queue ({card.get('status') or 'off the board'})"


def merge_update(t, e, pr, settings):
    """Merge the PR's base into its branch, a real merge commit; push it, or start the conflict fix."""
    if gone := approval_gone(t, e):
        return gone
    head, base = pr["headRefName"], pr["baseRefName"]
    wt = merge_worktree(t, head)
    base_sha = git_out(wt, "rev-parse", f"origin/{base}")
    r = git_shared(wt, "merge", "--no-edit", "-q", f"origin/{base}")
    if r.returncode == 0:
        # against GitHub's branch, not the worktree's: a merge an earlier push failed to send is still to push
        if git_out(wt, "rev-parse", "HEAD") == git_out(wt, "rev-parse", f"origin/{head}"):
            queue_set(e, step="ci", since=now())  # up to date already: its checks are the ones to wait for
            return merge_ci(t, e, pr, settings)
        must_lead()
        failed = push_failed(wt, head)
        if failed:  # the merge commit stays in the worktree, never reset away: queued again, it is pushed then
            return merge_block(t, e, failed)
        queue_set(e, step="ci", since=now())
        emit(t, "updated", pr=e["pr"], reason=f"merged {base} into {head}")
        return f"merged {base} into {head} and pushed; its checks come next"
    conflicted = unmerged(wt)
    git_shared(wt, "merge", "--abort")
    if not conflicted:
        raise RuntimeError(f"git merge origin/{base} failed: {git_said(r)}")
    files = ", ".join(conflicted)
    if e.get("fixed") == base_sha:  # the fix ran for this very base and the conflict is still there
        return merge_block(t, e, f"the conflict fix did not resolve the conflicts with {base} ({files})")
    with launch_lock(t["id"]) as mine:
        if not mine or alive(load_run(t["id"])):
            return "its run is starting in another task-hub"
        if why := launch_fix(t, base, head):
            return f"{files} conflict with {base}; no conflict fix yet: {why}"
    queue_set(e, step="update", fixed=base_sha)
    emit(t, "conflict-fix", pr=e["pr"], reason=f"{files} conflict with {base}; {t['agent']} is resolving them")
    return f"{files} conflict with {base}; started the conflict fix (`task log {t['id']}`)"


def push_failed(wt, head):
    """Push the worktree's HEAD to the PR's branch: "" when it got there, else why not (the commit stays local)."""
    r = git_shared(wt, "push", "-q", "origin", f"HEAD:{head}")
    if r.returncode == 0:
        return ""
    return f"pushing {head} failed, the merge commit is kept in {home(wt)}: {git_said(r)}"


TERMINAL_ESCAPE = r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Za-z0-9]|\x1b[=>]"


def git_said(r, limit=300):
    """What a failed git command said, for a reason: one clean line per message, at most about `limit` characters.
    The reason goes to GitHub, and a hook that looks for secrets prints what it found: without_secrets.
    Sideband output (`remote: `, a hook's message) comes padded with spaces or ANSI clear-line codes and
    redrawn with \\r, more so on macOS; only the last drawing of each line is kept. Cut to size by whole lines,
    the `remote:` ones first, then a ref's `! [rejected]`: they say why, where `To <url>` and `error: failed to
    push` only say where."""
    lines = []
    for line in (r.stderr or r.stdout or "").split("\n"):  # not splitlines(): that splits at \r too
        drawn = [d.strip() for d in re.sub(TERMINAL_ESCAPE, "", line).split("\r")]
        if last := next((d for d in reversed(drawn) if d not in ("", "remote:")), ""):
            lines.append(without_secrets(last)[:limit])
    text = "\n".join(lines)
    if len(text) <= limit:
        return text
    order = sorted(reversed(range(len(lines))), key=lambda i: 0 if lines[i].startswith("remote:") else
                   1 if lines[i].startswith("! ") else 2)
    kept, size = set(), 0
    for i in order:  # the first one always fits: every line is at most `limit`, and \n only goes between lines
        need = len(lines[i]) + (1 if kept else 0)
        if size + need > limit:
            continue
        kept.add(i)
        size += need
    return "\n".join(lines[i] for i in sorted(kept))


def merge_ci(t, e, pr, settings):
    """Wait for the PR's checks, then merge it when GitHub says it can."""
    mine, here, tested = settings["local"].get(e["repo"].lower()), "", False
    checks = pr_checks(e["pr"], settings["required"], workflow=bool(mine))
    waited, limit = seconds_since(e.get("since") or now()), settings["ci_seconds"]
    state = pr.get("mergeStateStatus") or ""
    if mine:
        try:
            here = local_ci(t, e, pr, mine, checks, waited < limit)
        except (RuntimeError, OSError) as err:  # GitHub's own CI goes on whatever happens here
            t["local_ci_error"] = str(err)
        if here == "update":
            return f"{pr['baseRefName']} moved on; merging it in at the next check"
        if here == "passed" and state != "BLOCKED":  # BLOCKED: a rule of the branch may want GitHub's own check
            tested = any(local_ci_check(mine, c) and c.get("bucket") != "pass" for c in checks)
            checks = [{**c, "bucket": "pass"} if local_ci_check(mine, c) else c for c in checks]
    elif e.get("local_ci"):  # taken out of the config: its process stops by itself
        queue_set(e, local_ci={})
    in_time = waited < limit or here == "running"  # the test here has a time limit of its own
    failed = [c for c in checks if c.get("bucket") in ("fail", "cancel")]
    pending = [c.get("name") or "?" for c in checks if c.get("bucket") == "pending"]
    if failed:
        return ci_failed(t, e, pr, settings, failed, checks, in_time)
    pushed = git_shared(clone_dir(t["repo"]), "log", "-1", "--format=%ct", pr["headRefOid"]).stdout.strip()
    if not checks and pushed.isdigit() and time.time() - int(pushed) < CHECKS_GRACE:
        pending = ["(none reported yet)"]  # just pushed: GitHub may not have started them
    if pending:
        if not in_time:
            return merge_block(t, e, f"its checks did not finish in {limit // 60} min: {', '.join(pending)}"
                               + local_ci_said(e, pr["headRefOid"]))
        ci_wait(t, e, pr, f"waiting for {', '.join(pending)}")
        return f"waiting for its checks: {', '.join(pending)}"
    if checks and rerun_of(e).get("sha") == pr["headRefOid"]:  # none failed or runs: the ones run again passed
        rerun_result(t, e, "passed")
    if pr.get("mergeable") == "CONFLICTING" or state in ("DIRTY", "BEHIND"):  # the base moved on meanwhile
        queue_set(e, step="update")
        return f"{pr['baseRefName']} moved on; merging it in at the next check"
    # [merge] checks = required: the required ones all passed above, so the ones still running or failed are not
    # required, and GitHub merges an UNSTABLE PR. tested: every check passed but the one tested on this machine
    if state in MERGE_READY or (state == "UNSTABLE" and (settings["required"] or tested)):
        # only the commit whose checks passed: a push since then waits for its own
        if gone := approval_gone(t, e):
            return gone
        must_lead()
        try:
            gh("pr", "merge", e["pr"], "--merge", "--match-head-commit", pr["headRefOid"])
        except RuntimeError as err:
            # no answer, or GitHub is down: the same step again. A refusal is never worked around: GitHub's CI decides
            if not tested or isinstance(err, NetTimeout) or re.search(r"HTTP 5\d\d", str(err)):
                raise
            local_ci_set(e, state="refused", why=f"GitHub refused the merge: {err}")
            return f"GitHub refused the merge of a commit tested on this machine ({err}); waiting for its own CI"
        queue_drop(t["id"])
        if settings["revert"]:
            watch_merge(t, e, pr)
        share_handover()  # now: whoever is the parent next has to watch it too, whatever happens to this machine
        emit(t, "merged", pr=e["pr"], reason=f"merged into {pr['baseRefName']} by the merge queue"
             + (f"; {mine['workflow']}/{mine['check']} was tested on this machine" if tested else ""))
        close_merged(t, {"merged": True, "head": {"ref": pr["headRefName"], "sha": pr["headRefOid"]}})
        return f"merged {e['pr']}"
    if state == "UNSTABLE" and waited < limit:
        # none of the checks read above (after the PR) failed or is running: GitHub has not yet counted the one that
        # finished last (it lags seconds behind), so wait like for a running one; one that failed blocks above
        ci_wait(t, e, pr, "waiting for GitHub to count its finished checks")
        return "waiting for GitHub to count its finished checks (UNSTABLE)"
    if state in MERGE_WAIT and waited < limit:
        return f"waiting for GitHub to allow the merge ({state or 'UNKNOWN'})"
    return merge_block(t, e, f"GitHub does not allow the merge ({state or 'UNKNOWN'}: "
                             f"{MERGE_STATES.get(state, 'see the PR')}): {e['pr']}")


def rerun_of(e):
    """The entry's record of its failed checks run again ({sha, checks}); {} before any (or a hand-edited file)."""
    return e["rerun"] if isinstance(e.get("rerun"), dict) else {}


def no_runner_of(x):
    """What a queue entry or a watched merge knows of the checks no runner took: {read: {key: whether it got no runner},
    rerun: [the keys run again], runs: {run id: how often}}. key: a PR check's link, or a base run's id/attempt."""
    kept = x["no_runner"] if isinstance(x.get("no_runner"), dict) else {}
    return {"read": {}, "rerun": [], "runs": {}, **kept}


def got_no_runner(x, key, read, in_time, save):
    """Whether what key names never ran, for want of a runner: read() asks GitHub, once per key. While GitHub does
    not answer, the caller's step is done again at the next check; past its time, it counts as the failure it looks
    like."""
    known = no_runner_of(x)
    if key not in known["read"]:
        try:
            answer = bool(read())
        except RuntimeError:
            if in_time:
                raise
            return False
        save(no_runner={**known, "read": {**known["read"], key: answer}})
    return no_runner_of(x)["read"][key]


def ran_again(x, keys, ids):
    """x's no_runner once the runs ids, which keys name, were run again; and how often that makes, at most."""
    known = no_runner_of(x)
    runs = {**known["runs"], **{i: known["runs"].get(i, 0) + 1 for i in ids}}
    return {**known, "rerun": known["rerun"] + keys, "runs": runs}, max(runs[i] for i in ids)


def merge_rerun(repo, ids):
    """Run the failed (and cancelled) jobs of these Actions runs again; "" when GitHub took them all, else why not."""
    must_lead()
    for run_id in ids:
        try:
            r = run(GH, "run", "rerun", run_id, "--failed", "--repo", repo, timeout=NET_SECONDS)
        except FileNotFoundError:
            raise RuntimeError(f"gh not found ({GH})") from None
        if r.returncode != 0:  # no permission, a run too old
            return f"rerun failed: {git_said(r)}"
    return ""


ACTIONS_RUN = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/(\d+)")
ACTIONS_JOB = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/\d+/jobs?/(\d+)")
# a failed test's line in a job's log: tests/run.py's `failed: <id>`, unittest's `FAIL: name (id)` (ERROR too),
# pytest's `FAILED <id> - ...` (not unittest's closing `FAILED (failures=1)`), cargo test's `test <name> ... FAILED`,
# go test's `--- FAIL: <name>`
FAILED_TEST = re.compile(r"failed: (\S*[A-Za-z_]\S*)$|(?:FAIL|ERROR): (\w+) \(([\w.]+)\)|FAILED ([^\s(]\S*)"
                         r"|test (\S+) \.\.\. FAILED$|--- FAIL: (\S+)")
LOG_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")  # GitHub's time at the start of each line of a job's log
FAILED_TESTS_KEPT = 20  # per rerun: more failed at once is a broken change, not a flaky test


def no_runner_check(e, c, in_time):
    """Whether a PR's cancelled check never got a runner. GitHub's annotation says so; its job alone does not: one a
    newer run cancelled while it was queued (`concurrency`) has no steps and no runner either."""
    link = c.get("link") or ""
    if c.get("bucket") != "cancel" or not (m := ACTIONS_JOB.match(link)):
        return False
    return got_no_runner(e, link, lambda: any(
        "not acquired by Runner" in (a.get("message") or "")
        for a in gh_json("api", f"repos/{e['repo']}/check-runs/{m[1]}/annotations") or []),
        in_time, lambda **changes: queue_set(e, **changes))


def rerun_waits(t, e, pr, settings, ids, checks, in_time, said):
    """What the queue does now when the runs ids cannot be run again yet: GitHub refuses while one of a run's jobs
    still runs. None when they can. checks: all that merge_ci read."""
    if settings["required"]:  # the jobs that are not required run in the same runs: read them too
        checks = pr_checks(e["pr"], False)
    pending = [c.get("name") or "?" for c in checks if c.get("bucket") == "pending"
               and (m := ACTIONS_RUN.match(c.get("link") or "")) and m[1] in ids]
    if not pending:
        return None
    if not in_time:
        return merge_block(t, e, f"its checks did not finish in {settings['ci_seconds'] // 60} min: "
                                 f"{', '.join(pending)}; {said}")
    ci_wait(t, e, pr, f"waiting for {', '.join(pending)}")
    return f"waiting for {', '.join(pending)} before running the failed checks again"


def ci_no_runner(t, e, pr, settings, stalled, checks, in_time):
    """Checks no runner took: they say nothing about the PR, so run them again whatever [merge] rerun says, up to
    NO_RUNNER_RERUNS times per run; then block, for the human to look at GitHub's runners."""
    known, sha = no_runner_of(e), pr["headRefOid"]
    here = local_ci_of(e, sha).get("state")
    running = here == "running"
    names = ", ".join(c.get("name") or "?" for c in stalled)
    links = ", ".join(c["link"] for c in stalled[:3])
    fresh = [c["link"] for c in stalled if c["link"] not in known["rerun"]]
    if not fresh:  # GitHub still lists the results that were run again
        if in_time:
            return "waiting for its checks to run again (GitHub had no runner)"
        return merge_block(t, e, f"GitHub had no runner for {names}, and it did not run again in "
                                 f"{settings['ci_seconds'] // 60} min: {links}{local_ci_said(e, sha)}")
    ids = list(dict.fromkeys(ACTIONS_RUN.match(link)[1] for link in fresh))
    if any(known["runs"].get(i, 0) >= NO_RUNNER_RERUNS for i in ids):
        # the test on this machine can still pass, or did, and GitHub may only want the checks still running
        if running or in_time and (here == "waiting" or here == "passed" and any(
                c.get("bucket") == "pending" for c in checks)):
            return f"GitHub had no runner for {names}, {NO_RUNNER_RERUNS} reruns included; waiting for " + (
                "the other checks" if here == "passed" else "the test on this machine")
        return merge_block(t, e, f"GitHub had no runner for {names}, {NO_RUNNER_RERUNS} reruns included; "
                                 f"it never ran: {links}{local_ci_said(e, sha)}")
    said = f"GitHub had no runner for {names}: {links}"
    if waits := rerun_waits(t, e, pr, settings, ids, checks, in_time, said):
        return waits
    if why := merge_rerun(e["repo"], ids):
        if running:  # asked again at the next check: the test on this machine can pass meanwhile
            return f"GitHub had no runner for {names}, and {why}; waiting for the test on this machine"
        return merge_block(t, e, f"{said}; {why}{local_ci_said(e, sha)}")
    known, times = ran_again(e, fresh, ids)
    queue_set(e, no_runner=known, since=now())  # the new attempt gets its own ci_minutes
    again = f"running it again ({times} of {NO_RUNNER_RERUNS})"
    emit(t, "no-runner", pr=e["pr"], sha=sha, reason=f"GitHub had no runner for {names} on {sha[:7]}; {again}")
    return f"GitHub had no runner for {names}; {again}"


def ci_failed(t, e, pr, settings, failed, checks, in_time):
    """Some of the PR's checks failed. The first time on a commit ([merge] rerun = 1), run the failed jobs of their
    GitHub Actions runs again and keep waiting: a flaky test should not stop the queue. Failed on that commit
    again, or not rerunnable: block. A cancelled check that never got a runner is no failure (ci_no_runner); a real
    one next to it is handled first. checks: all that merge_ci read, failed among them."""
    stalled = [c for c in failed if no_runner_check(e, c, in_time)]
    failed = [c for c in failed if c not in stalled]
    if not failed:
        return ci_no_runner(t, e, pr, settings, stalled, checks, in_time)
    sha, rerun = pr["headRefOid"], rerun_of(e)
    said = lambda twice=(): "; ".join(f"check {c.get('name') or '?'} failed{' twice' if c.get('name') in twice else ''}"
                                      f": {c.get('link') or e['pr']}" for c in failed[:3])
    if rerun.get("sha") == sha:
        before = rerun.get("checks") or []
        if {c.get("link") for c in failed} <= {c.get("link") for c in before}:
            # GitHub still lists the results that were run again: the new attempt has not shown up yet
            if in_time:
                return "waiting for its failed checks to run again"
            return merge_block(t, e, f"its failed checks did not run again in {settings['ci_seconds'] // 60} min: "
                                     + said())
        twice = {c.get("name") for c in before} & {c.get("name") for c in failed}
        # the result of the rerun only when one run again failed: same name in the same run (an attempt keeps the
        # run's id); a check of the same name in another run (another OS) failing for the first time says nothing
        run_of = lambda c: (c.get("name"), (ACTIONS_RUN.match(c.get("link") or "") or [None, None])[1])
        if {run_of(c) for c in before} & {run_of(c) for c in failed}:
            rerun_result(t, e, "failed again")
        return merge_block(t, e, said(twice) + (" (ran again once on the same commit)" if twice else ""))
    if not settings["rerun"]:
        return merge_block(t, e, said())
    runs = [ACTIONS_RUN.match(c.get("link") or "") for c in failed]
    if not all(runs):  # a check from outside GitHub Actions: nothing the queue can run again
        return merge_block(t, e, said())
    ids = list(dict.fromkeys(m[1] for m in runs))
    if waits := rerun_waits(t, e, pr, settings, ids, checks, in_time, said()):
        return waits
    if why := merge_rerun(e["repo"], ids):  # blocked, as without rerun
        return merge_block(t, e, f"{said()}; {why}")
    queue_set(e, rerun={"sha": sha, "checks": [{"name": c.get("name"), "link": c.get("link")} for c in failed]},
              since=now())  # the new attempt gets its own ci_minutes
    names = ", ".join(c.get("name") or "?" for c in failed)
    tests = failed_tests(e["repo"], failed)
    which = f" ({', '.join(tests[:3])}{f' and {len(tests) - 3} more' if len(tests) > 3 else ''})" if tests else ""
    emit(t, "ci-rerun", pr=e["pr"], sha=sha, tests=tests,
         reason=f"{names} failed on {sha[:7]}{which}; running the failed jobs again once")
    return f"{names} failed; running the failed jobs again once (`gh run rerun --failed`)"


def failed_tests(repo, failed):
    """The tests that failed in the failed checks' GitHub Actions jobs, by name, read from each job's log: one REST
    call per failed job, made only when a check failed. [] when no log names one or none could be read (the logs
    expired, a check from outside Actions): the rerun goes on all the same."""
    names = []
    for c in failed:
        if not (m := ACTIONS_JOB.match(c.get("link") or "")):
            continue
        url = f"repos/{repo}/actions/jobs/{m[1]}/logs"
        try:
            # gh 2.101 refuses a log with terminal escape sequences (exit 1) unless told otherwise; test_names strips
            # them. A gh that does not know the flag fails the same way, so ask again without it.
            r = run(GH, "api", url, "--allow-escape-sequences", timeout=NET_SECONDS)
            if r.returncode != 0 and "--allow-escape-sequences" in (r.stderr or ""):
                r = run(GH, "api", url, timeout=NET_SECONDS)
        except FileNotFoundError:
            break
        except RuntimeError:  # no answer: the rerun goes on without the names
            continue
        if r.returncode == 0:
            names += test_names(r.stdout)
    return list(dict.fromkeys(names))[:FAILED_TESTS_KEPT]


def test_names(log):
    """The failed tests a job's log names (FAILED_TEST), in the order it names them, each once."""
    names = []
    for line in log.split("\n"):
        line = LOG_STAMP.sub("", re.sub(TERMINAL_ESCAPE, "", line), 1).strip()
        if not (m := FAILED_TEST.match(line.removeprefix("##[error]"))):  # an annotation's prefix
            continue
        if m[2]:  # unittest: `test_x (module.Class.test_x)` from Python 3.11 on, `test_x (module.Class)` before
            names.append(m[3] if m[3].endswith(f".{m[2]}") else f"{m[3]}.{m[2]}")
        else:
            names.append(next(g for g in m.groups() if g))
    return list(dict.fromkeys(names))


def rerun_result(t, e, result):
    """Note once how the failed checks run again on the PR's commit came out: "passed" or "failed again", for the
    flaky tests of `task stats` (which joins it to the commit's `ci-rerun` and the tests named there)."""
    rerun = rerun_of(e)
    if not rerun.get("sha") or rerun.get("result"):
        return
    queue_set(e, rerun={**rerun, "result": result})
    emit(t, "ci-rerun-result", pr=e["pr"], sha=rerun["sha"], result=result,
         reason=f"the failed checks {'passed' if result == 'passed' else 'failed again'} when run again on "
                f"{rerun['sha'][:7]}")


def ci_wait(t, e, pr, reason):
    """Tell that the queue waits for the PR's checks: once per commit of the PR."""
    if e.get("ci_wait") != pr["headRefOid"]:
        queue_set(e, ci_wait=pr["headRefOid"])
        emit(t, "ci-wait", pr=e["pr"], reason=reason)


# ---------- local CI: the first PR tested on this machine when GitHub had no runner for it (designs/local-ci.md) ----------

LOCAL_CI = STATE / "local-ci"  # <key>.json: one test here, and its result
LOCAL_CI_LOCK = STATE / "local-ci.lock"  # held by the one `task _local-ci` of this machine; its key is in it
LOCAL_CI_SECONDS = float(os.environ.get("TASK_LOCAL_CI_SECONDS") or 0)  # tests: a time limit of seconds
LOCAL_CI_STARTS = 2  # a test whose process is gone without a result (a restart of the machine) starts again once
LOCAL_CI_COMMENTS = 5  # checks in a row that could not write the result on the PR: then the result does not count
LOCAL_CI_MARK = "TASK_HUB_LOCAL_CI"  # in the environment of the tests and of all they start: a new value each time
# what the tests get of the environment, by name: a token is left out whatever it is called
LOCAL_CI_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TZ", "LANG", "LANGUAGE", "DEVELOPER_DIR",
                "SDKROOT", "CARGO_HOME", "RUSTUP_HOME", "__CF_USER_TEXT_ENCODING")
# a change of these changes what CI checks: only GitHub's CI, which has the workflow's own steps, can say it is right
LOCAL_CI_NEVER = (".github/", "tests/ci/")
# the last such line of the output has the counts: tests/ci/local.py's, and pytest's
LOCAL_CI_COUNT = re.compile(r"\b(\d+) (passed|failed|skipped)\b")


def local_ci_of(e, sha):
    """The entry's record of this machine's test of the commit sha: {sha, base, key, state, starts, started, why};
    {} without one. state: waiting (another test runs here), running, passed, failed, or why it does not count: off
    (a PR that is not tested here), github (GitHub ran the check), moved (the base went on), refused (the merge)."""
    known = e.get("local_ci")
    return known if isinstance(known, dict) and known.get("sha") == sha else {}


def local_ci_set(e, **changes):
    queue_set(e, local_ci={**(e.get("local_ci") or {}), **changes})


def local_ci_check(mine, c):
    """Whether the check c is the one this machine's test stands in for."""
    return (c.get("workflow"), c.get("name")) == (mine["workflow"], mine["check"])


def local_ci_minutes(known):
    return int(seconds_since(known.get("started") or now()) // 60)


def local_ci(t, e, pr, mine, checks, in_time):
    """This machine's own test of the PR's commit, beside GitHub's reruns: starts it once GitHub had no runner for the
    check it stands in for, and reads how it came out. "passed": that check counts as passed; "running"; "update": the
    base went on, so it is merged in first; "": nothing to go by here, GitHub decides."""
    sha, base = pr["headRefOid"], pr["baseRefName"]
    known = local_ci_of(e, sha)
    if e.get("local_ci") and not known:  # a new commit: what was tested is not what would be merged
        queue_set(e, local_ci={})
    stalled = [c for c in checks if local_ci_check(mine, c) and no_runner_check(e, c, in_time)]
    if any(local_ci_check(mine, c) and c.get("bucket") != "pending" and c not in stalled for c in checks):
        if known and known.get("state") != "github":  # it ran there: passed or failed, that is the check's result
            local_ci_set(e, state="github", why="the check ran on GitHub")
        return ""
    if not known and not stalled or known.get("state") in ("off", "failed", "github", "refused"):
        return ""
    # it did run on this commit and failed, before the rerun that got no runner (ci_failed): that failure stands
    failed = {(c.get("name"), (ACTIONS_RUN.match(c.get("link") or "") or [None, None])[1])
              for c in rerun_of(e).get("checks") or [] if rerun_of(e).get("sha") == sha}
    if not known and any((c.get("name"), ACTIONS_RUN.match(c["link"])[1]) in failed for c in stalled):
        return ""
    if known.get("state") in ("running", "passed") and local_ci_tip(e["repo"], base) != known.get("base"):
        local_ci_set(e, state="moved", why=f"{base} moved on")
    # cancelled just now, not one GitHub still lists after its rerun began: nothing of this commit runs there
    fresh = any(c["link"] not in no_runner_of(e)["rerun"] for c in stalled)
    state = local_ci_of(e, sha).get("state")
    if state == "running":
        state = local_ci_result(t, e, pr, mine)
    if state in (None, "waiting", "again"):
        if any(c.get("bucket") in ("fail", "cancel") and not no_runner_check(e, c, in_time) for c in checks):
            return ""  # another check did fail: that one first
        state = local_ci_start(t, e, pr, mine)
    if state == "moved" and fresh:
        queue_set(e, step="update", local_ci={})
        return "update"
    return state if state in ("passed", "running") else ""


def local_ci_tip(repo, base):
    """The base's newest commit on GitHub now."""
    return gh_json("api", f"repos/{repo}/git/ref/heads/{quote(base, safe='/')}")["object"]["sha"]


def local_ci_start(t, e, pr, mine):
    """Start the test of the PR's commit, when it may run here; the entry's new state."""
    sha, base, known = pr["headRefOid"], pr["baseRefName"], local_ci_of(e, pr["headRefOid"])

    def settle(state, why):
        if (known.get("state"), known.get("why")) != (state, why):
            queue_set(e, local_ci={"sha": sha, "starts": known.get("starts", 0), "state": state, "why": why})
        return state

    with file_lock(LOCAL_CI_LOCK) as lock:
        if not lock:
            return settle("waiting", "another PR is being tested on this machine")
        if why := local_ci_refused(t, e, pr):
            return settle("off", why)
        repo_dir = ensure_clone(t["repo"])  # fetches: the commit, and the base as it is now
        tip = git_shared(repo_dir, "rev-parse", f"origin/{base}", check=True).stdout.strip()
        r = git_shared(repo_dir, "merge-base", "--is-ancestor", tip, sha)
        if r.returncode == 1:
            return settle("moved", f"{base} moved on")
        if r.returncode:
            raise RuntimeError(f"cannot read {sha[:7]} in {home(repo_dir)}: {git_said(r)}")
        # both sides of a rename: a file moved out of .github/ changes it too
        changed = git_shared(repo_dir, "diff", "--name-only", "--no-renames", "-z", tip, sha, check=True).stdout
        if touched := next((f for f in changed.split("\0") if f.lower().startswith(LOCAL_CI_NEVER)), ""):
            return settle("off", f"it changes {touched}, which says what CI runs")
        key = f"{t['id']}-{sha[:12]}-{os.urandom(4).hex()}"
        wt = DATA / "worktrees" / f"local-ci-{key}"
        if re.search(r"\s", str(wt)):
            return settle("off", f"there is a space in the path of its folder ({home(wt)}), which tests often cannot take")
        log = LOGS / f"local-ci-{t['id']}.log"
        for d in (LOCAL_CI, LOGS):
            d.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")  # one log per card: the last test's
        write_atomic(LOCAL_CI / f"{key}.json", json.dumps({
            "key": key, "mark": os.urandom(16).hex(), "id": t["id"], "repo": t["repo"], "pr": e["pr"], "sha": sha,
            "base": tip, "command": mine["command"], "seconds": mine["seconds"], "worktree": str(wt), "log": str(log),
            "started": now()}, indent=1))
        starts = known.get("starts", 0) + 1
        queue_set(e, local_ci={"sha": sha, "base": tip, "key": key, "state": "running", "starts": starts,
                               "started": now()})  # before it starts: it stops when the queue does not name it
        lock.truncate(0)
        lock.write(key)
        lock.flush()
        # it gets the lock with its descriptor: no moment between this process and that one without its holder
        start_logged([sys.executable, str(BIN), "_local-ci", key], DATA, log, keep=(lock.fileno(),))
    if starts == 1:
        emit(t, "local-ci-start", pr=e["pr"], sha=sha, reason=f"GitHub had no runner for {mine['workflow']}/"
             f"{mine['check']} on {sha[:7]}; testing it on this machine")
    return "running"


def local_ci_refused(t, e, pr):
    """Why the PR is not tested here; "" when it may be. It runs the PR's code as you: only a card's own branch, in the
    repository itself, in a PR you opened. What GitHub does not say counts against it."""
    pull = gh_json("api", f"repos/{e['repo']}/pulls/{e['pr'].rsplit('/', 1)[1]}") or {}
    head = pull.get("head") or {}
    if ((head.get("repo") or {}).get("full_name") or "").lower() != e["repo"].lower() \
            or (t.get("repo") or "").lower() != e["repo"].lower():
        return "its branch is not in the repository itself (a fork)"
    if head.get("ref") != f"task/{t['id']}" or pr["headRefName"] != head["ref"]:
        return f"its branch is not task/{t['id']}, the card's own"
    if not (author := (pull.get("user") or {}).get("login")) or author.lower() != signed_in().lower():
        return "someone else opened it"
    return ""


def local_ci_alive(key):
    """Whether the test of this key still runs: its process holds the lock, and no other one's key is in it."""
    with file_lock(LOCAL_CI_LOCK) as lock:
        return not lock and LOCAL_CI_LOCK.read_text() == key


def local_ci_result(t, e, pr, mine):
    """How the entry's test came out, once it has: written on the PR, in the events and in the entry, each once.
    "running" while it is not known (or not written yet), "again" when its process went without a result."""
    known = local_ci_of(e, pr["headRefOid"])
    path = LOCAL_CI / f"{known['key']}.json"
    rec = read_json(path)
    if not rec.get("result"):
        if local_ci_alive(known["key"]):
            return "running"
        rec = read_json(path)  # it may have written its result and ended in between
    if not rec.get("result"):
        if rec:
            local_ci_clean(rec)
        if known.get("starts", 0) < LOCAL_CI_STARTS:
            return "again"
        rec = {**rec, "sha": known["sha"], "command": mine["command"], "result": "failed",
               "why": "its process was gone before it finished, twice"}
    try:
        local_ci_comment(e, rec, mine, known.get("started") or now())
    except RuntimeError as err:  # GitHub's own CI goes on meanwhile: never an error that stops this check
        tries = known.get("comments", 0) + 1
        if tries < LOCAL_CI_COMMENTS:
            local_ci_set(e, comments=tries, why=f"could not write the result on the PR yet: {err}")
            return "running"
        local_ci_set(e, state="off", why=f"could not write the result on the PR: {err}")
        return "off"
    said = local_ci_summary(rec)
    local_ci_set(e, state=rec["result"], why=said)
    emit(t, f"local-ci-{rec['result']}", pr=e["pr"], sha=rec["sha"], tests=rec.get("tests"),
         reason=f"{rec['sha'][:7]} {rec['result']} on this machine: {said}"
                + ("" if rec["result"] == "passed" else "; waiting for GitHub's own CI"))
    return rec["result"]


def local_ci_counts(rec):
    counts = rec.get("counts") or {}
    return ", ".join(f"{counts[k]} {k}" for k in ("passed", "failed", "skipped") if k in counts)


def local_ci_summary(rec):
    """The result in one line: why it failed or the failed tests, the counts, the time."""
    tests = rec.get("tests") or []
    which = f" ({', '.join(tests[:3])}{f' and {len(tests) - 3} more' if len(tests) > 3 else ''})" if tests else ""
    said = local_ci_counts(rec) or "it did not say how many tests ran"
    return f"{rec['why'] + '; ' if rec.get('why') else ''}{said}{which}, in {span(rec.get('took') or 0)}"


def local_ci_said(e, sha):
    """What this machine's own test says of a commit the queue blocks for want of GitHub's: the end of the reason."""
    known = local_ci_of(e, sha)
    return {"failed": f"; tested on this machine meanwhile, it failed: {known.get('why')}",
            "passed": "; it passed on this machine, but GitHub does not allow the merge without its own check",
            "refused": f"; it passed on this machine, but {known.get('why')}"}.get(known.get("state"), "")


def local_ci_public(text):
    """text for the PR: without your home folder, and without the value of any variable the command sets."""
    for p in {str(Path.home()), str(Path.home().resolve())}:
        text = text.replace(p, "~")
    text = re.sub(r"(://)[^/\s@]+@", r"\1***@", text)
    return re.sub(r"""(?<![\w-])([A-Za-z_]\w*)=(?:"[^"]*"|'[^']*'|[^\s"';&|]+)+""", r"\1=***", text)


def local_ci_comment(e, rec, mine, since):
    """Write the result on the PR, once: a comment this commit's same result has already is left as it is."""
    passed, check = rec["result"] == "passed", f"`{mine['workflow']}/{mine['check']}`"
    mark = f"<!-- task-hub local-ci {rec['sha']} {rec['result']} -->"
    if any((c.get("body") or "").startswith(mark) for c in
           gh_json("api", f"repos/{e['repo']}/issues/{e['pr'].rsplit('/', 1)[1]}/comments?since={since}"
                          "&per_page=100") or []):
        return
    tests = [local_ci_public(x).replace("`", "'") for x in rec.get("tests") or []]
    f = DATA / f"local-ci-{rec['sha'][:12]}.md"
    f.write_text("\n".join([
        mark, "", "## Tested outside GitHub's CI", "",
        f"GitHub had no runner for {check}, so task-hub ran the tests on the machine it runs on, "
        + ("in place of GitHub's CI for this one check. Every other check still has to pass on GitHub." if passed else
           "as well. They failed there, which may be the machine: this result counts for nothing, and the merge queue "
           "waits for GitHub's CI."), "",
        f"- Result: {rec['result']}{' (' + local_ci_public(rec['why']) + ')' if rec.get('why') else ''}",
        f"- Commit: {rec['sha']}",
        f"- Command: `{local_ci_public(rec['command']).replace('`', chr(39))}`",
        f"- Tests: {local_ci_counts(rec) or 'the command did not say how many'}",
        f"- Time: {span(rec.get('took') or 0)}",
        *(["", "Failed:", "", *(f"- `{x}`" for x in tests)] if tests else []), ""]))
    try:
        gh("pr", "comment", e["pr"], "--body-file", f)
    finally:
        f.unlink(missing_ok=True)


def local_ci_lines(queue):
    """`task merge`: the queue's tests on this machine; nothing when there are none."""
    rows = [{"id": e["id"], "commit": str(x.get("sha") or "")[:7], "state": x["state"], "why": x.get("why") or "",
             "minutes": local_ci_minutes(x) if x["state"] == "running" else ""}
            for e in queue if isinstance(x := e.get("local_ci"), dict) and x.get("state")]
    return table("local_ci", rows, ["id", "commit", "state", "minutes", "why"]) if rows else []


def local_ci_sweep(queue):
    """Clear what tests no entry waits for left here: their records, and the processes and the worktree of one that was
    killed itself. One that still runs is stopping by itself (local_ci_wanted)."""
    records = list(LOCAL_CI.glob("*.json")) if LOCAL_CI.is_dir() else []
    kept = {x.get("key") for e in queue if isinstance(x := e.get("local_ci"), dict) and x.get("state") == "running"}
    for f in records:
        if f.stem in kept or local_ci_alive(f.stem):
            continue
        with contextlib.suppress(RuntimeError, OSError):  # again at the next check
            local_ci_clean(read_json(f))
            f.unlink(missing_ok=True)


def local_ci_clean(rec):
    """Stop what is left of a test whose own process is gone, and remove its worktree. RuntimeError when it stays."""
    if rec.get("mark") and not local_ci_stop(rec, {}):
        raise RuntimeError(f"the tests of {rec.get('key')} left on this machine do not stop")
    wt = Path(rec.get("worktree") or "")
    if wt.parent == DATA / "worktrees" and wt.name.startswith("local-ci-"):  # never any other folder
        repo_dir = clone_dir(rec["repo"])
        if (repo_dir / ".git").exists():
            git_shared(repo_dir, "worktree", "remove", "--force", wt)
        shutil.rmtree(wt, ignore_errors=True)
        if (repo_dir / ".git").exists():
            git_shared(repo_dir, "worktree", "prune")


def local_ci_env(rec):
    """The environment of the tests: only what LOCAL_CI_ENV names, no token of yours; the base to compare with."""
    env = {k: v for k, v in os.environ.items() if k in LOCAL_CI_ENV or k.startswith("LC_")}
    if sys.platform == "darwin" and not env.get("TMPDIR"):  # a watch may lack it: tests/run.py's lock is in there
        with contextlib.suppress(OSError, ValueError):
            env["TMPDIR"] = os.confstr(65537) or "/tmp"  # _CS_DARWIN_USER_TEMP_DIR
    return {**env, LOCAL_CI_MARK: rec["mark"], "TASK_LOCAL_CI_BASE": rec["base"]}


def local_ci_wanted(rec):
    """Whether the queue still waits for this test: not once the card left it (merged, `task merge --cancel`), GitHub's
    CI was first, or the PR or its base moved on."""
    return any(isinstance(x := e.get("local_ci"), dict) and x.get("key") == rec["key"] and x.get("state") == "running"
               for e in read_queue())


def cmd_local_ci(a):
    """One test of the merge queue's first PR on this machine (local_ci_start), in a worktree of its own: it writes its
    result in its record, and ends early, without one, once the queue does not wait for it any more. It never asks
    GitHub anything, and goes on when `task watch` restarts."""
    path = LOCAL_CI / f"{a['key']}.json"
    rec = read_json(path)
    if not rec or rec.get("result") or not local_ci_wanted(rec):
        return

    def note(**changes):
        rec.update(changes)
        write_atomic(path, json.dumps(rec, indent=1))

    def interrupted(signum, _frame):
        for s in (*INTERRUPTS, signal.SIGINT):  # once: the cleaning up must not be cut short
            signal.signal(s, signal.SIG_IGN)
        raise Interrupted(signal.Signals(signum).name)

    for s in (*INTERRUPTS, signal.SIGINT):
        signal.signal(s, interrupted)
    say = lambda line: print(line, flush=True)
    say(f"== local CI of task {rec['id']}: {rec['pr']} at {rec['sha']} | {rec['command']} | {now()}")
    wt, began, proc, seen, outcome = Path(rec["worktree"]), time.monotonic(), None, {}, None
    try:
        git_shared(clone_dir(rec["repo"]), "worktree", "add", "-q", "--detach", wt, rec["sha"], check=True)
        proc = subprocess.Popen(["nice", "-n", "10", *shell_command(rec["command"])], cwd=wt, env=local_ci_env(rec),
                                stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, **AGENT_GROUP)
        note(pgid=proc.pid, leader=group_leaders().get(proc.pid, ""))
        looked = 0.0
        while proc.poll() is None:
            if not local_ci_wanted(rec):
                say("== the queue does not wait for this test any more")
                break
            if time.monotonic() - began >= rec["seconds"]:
                outcome = {"result": "failed", "why": f"it did not finish in {span(rec['seconds'])}"}
                break
            if time.monotonic() - looked >= 5:
                seen, looked = local_ci_left(rec, seen) or seen, time.monotonic()
            time.sleep(0.5)
        else:
            outcome = {"result": "passed" if proc.returncode == 0 else "failed",
                       "why": "" if proc.returncode == 0 else f"exit {proc.returncode}"}
    except Interrupted as err:  # a shutdown, or a kill: no result, so the queue starts it again
        say(f"== stopped by {err.args[0]}")
    except (RuntimeError, OSError) as err:
        outcome = {"result": "failed", "why": f"could not run it: {err}"}
    if not local_ci_stop(rec, seen):
        say("== some of its processes do not stop")
    if proc:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
    if outcome:
        counts, tests = local_ci_read(rec["log"])
        if counts.get("failed") and outcome["result"] == "passed":
            outcome = {"result": "failed", "why": "exit 0, but tests failed"}
        note(**outcome, counts=counts, tests=tests, took=round(time.monotonic() - began))
        say(f"== {outcome['result']}: {local_ci_summary(rec)}")
    with contextlib.suppress(RuntimeError, OSError):  # what stays, the next check of the queue removes
        local_ci_clean(rec)


def local_ci_read(log):
    """({passed, failed, skipped}, the failed tests' names) from the output: its last line with such counts."""
    with contextlib.suppress(OSError):
        text = re.sub(TERMINAL_ESCAPE, "", Path(log).read_bytes().decode(errors="replace"))
        found = (dict((k, int(n)) for n, k in LOCAL_CI_COUNT.findall(line)) for line in reversed(text.splitlines()))
        return next((c for c in found if "passed" in c or "failed" in c), {}), test_names(text)[:FAILED_TESTS_KEPT]
    return {}, []


def local_ci_left(rec, seen):
    """{pid: start time} of what the test started and that still lives; None when ps cannot be run. Tests start
    processes in sessions of their own that outlive their parent, so the process group is not enough: also those with
    the mark in their environment, those seen before (a system program's environment does not show on macOS), and all
    they started. Never one that is only named alike: the mark is random, and a pid counts with its start time."""
    mark = f"{LOCAL_CI_MARK}={rec['mark']}"
    try:
        r = subprocess.run(["ps", "-A", *(["-E"] if sys.platform == "darwin" else []), "-ww", "-o", "pid=,ppid=,pgid=,"
                            "stat=,lstart=,command="], capture_output=True, text=True, errors="replace", timeout=10,
                           env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    table, ours = {}, set()
    for line in r.stdout.splitlines():
        f = line.split(None, 9)
        if len(f) < 9 or not f[0].isdigit() or f[3].startswith("Z") or int(f[0]) == os.getpid():
            continue
        pid, start = int(f[0]), " ".join(f[4:9])
        table[pid] = (int(f[1]), int(f[2]), start)
        said = f[9] if len(f) > 9 else ""
        if sys.platform != "darwin":
            with contextlib.suppress(OSError):
                said = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
        if mark in said or seen.get(pid) == start:
            ours.add(pid)
    group = int(rec.get("pgid") or 0)
    # another process that got the group's pid since leads another group
    if group and (group not in table or table[group][2] == rec.get("leader")):
        ours |= {pid for pid, (_parent, pgid, _start) in table.items() if pgid == group}
    while more := {pid for pid, (parent, pgid, _start) in table.items() if pid not in ours
                   and (parent in ours or pgid in ours)}:
        ours |= more
    return {pid: table[pid][2] for pid in ours}


def local_ci_stop(rec, seen):
    """Stop all the test started (local_ci_left): SIGTERM, and AGENT_STOP_SECONDS later SIGKILL; whether nothing is
    left. What it starts while it is being stopped is stopped too."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        told, end = set(), time.monotonic() + AGENT_STOP_SECONDS
        while True:
            left = local_ci_left(rec, seen)
            if left is None:
                return False
            if not left:
                return True
            seen = {**seen, **left}
            for pid in left.keys() - told:
                with contextlib.suppress(OSError):
                    os.kill(pid, sig)
            told |= left.keys()
            if time.monotonic() >= end:
                break
            time.sleep(0.2)
    return False


# ---------- revert: the base's CI after a merge the queue made; a revert PR when that merge turned it red ----------

def watch_merge(t, e, pr):
    """Note the merge just made, to read its base's CI from the next check on. The merge commit is asked for now;
    a GitHub failure here leaves it to the watch."""
    try:
        sha = ((gh_json("pr", "view", e["pr"], "--json", "mergeCommit") or {}).get("mergeCommit") or {}).get("oid") or ""
    except RuntimeError:
        sha = ""
    w = {"id": t["id"], "title": t.get("title", ""), "repo": e["repo"], "pr": e["pr"], "base": pr["baseRefName"],
         "sha": sha, "since": now()}
    change_merge_state(lambda state: state["watch"].append(w))


def commit_runs(repo, sha):
    """The GitHub Actions runs of one commit, newest first."""
    return gh_json("run", "list", "--repo", repo, "--commit", sha, "--limit", "50",
                   "--json", "databaseId,attempt,workflowName,status,conclusion,url,headSha") or []


def run_key(r):
    return f"{r.get('databaseId')}/{r.get('attempt') or 1}"


def workflow_names(runs):
    return ", ".join(r.get("workflowName") or "?" for r in runs)


def watch_set(w, **changes):
    w.update(changes)
    change_merge_state(lambda s: [x.update(changes) for x in s["watch"]
                                  if x["id"] == w["id"] and x.get("since") == w.get("since")])


def no_runner_run(w, r, in_time):
    """Whether a run that looks failed only failed to get a runner: GitHub then calls the run a `failure` and its job
    `cancelled`, with no steps and no runner. (A run that `concurrency` cancelled is itself `cancelled`, so it is
    never asked about.) A job that did run and fail makes the run a real failure."""
    def read():
        jobs = (gh_json("api", f"repos/{w['repo']}/actions/runs/{run_key(r).replace('/', '/attempts/')}/jobs?per_page=100")
                or {}).get("jobs") or []
        return any(j.get("conclusion") == "cancelled" and not j.get("steps") and not j.get("runner_name")
                   for j in jobs) and not any(j.get("conclusion") in CI_FAILED for j in jobs)
    return r.get("conclusion") == "failure" and got_no_runner(w, run_key(r), read, in_time,
                                                              lambda **changes: watch_set(w, **changes))


def ci_verdict(runs):
    """(green, red, pending or unknown, the runs that say so) from one commit's runs, newest first: only the newest run
    of each workflow counts (a re-run replaces the one before). Green only when every workflow passed (or was skipped)
    and one at least succeeded; a cancelled one leaves it unknown, never green."""
    latest = {}
    for r in runs:
        latest.setdefault(r.get("workflowName") or "?", r)
    red = [r for r in latest.values() if r.get("status") == "completed" and r.get("conclusion") in CI_FAILED]
    if red:
        return "red", red
    pending = [r for r in latest.values() if r.get("status") != "completed"]
    if pending or not latest:
        return "pending", pending
    unsure = [r for r in latest.values() if r.get("conclusion") not in CI_PASSED | {"skipped"}]
    if unsure or not any(r.get("conclusion") in CI_PASSED for r in latest.values()):
        return "unknown", unsure or list(latest.values())
    return "green", list(latest.values())


def new_failures(red, history, no_runner=lambda r: False):
    """(the red workflows that were not already failing before the merge, those still to be seen there).
    history: the runs of each commit before the merge, newest first, the nearest commit first; read only as far as
    needed. Each workflow is compared with the nearest commit where it passed or failed: one where it did not run,
    was cancelled or skipped tells nothing, so the commit before that one is read. A workflow that never passed or
    failed in history counts as not failing. no_runner(run): whether a failed run there only got no runner, which
    tells nothing either."""
    commits, seen = iter(history), []

    def latest_at(i):
        while len(seen) <= i:
            runs = next(commits, None)
            if runs is None:
                return None
            latest = {}
            for r in runs:
                latest.setdefault(r.get("workflowName") or "?", r)
            seen.append(latest)
        return seen[i]

    new, unknown = [], []
    for r in red:
        i = 0
        while (latest := latest_at(i)) is not None:
            old = latest.get(r.get("workflowName") or "?")
            if old and old.get("status") != "completed":
                unknown.append(r)
                break
            if old and old.get("conclusion") in CI_FAILED and not no_runner(old):
                break
            if old and old.get("conclusion") in CI_PASSED:
                new.append(r)
                break
            i += 1
        else:
            new.append(r)
    return new, unknown


def watch_drop(w):
    change_merge_state(lambda state: state.__setitem__("watch", [x for x in state["watch"] if x is not w and not (
        x["id"] == w["id"] and x.get("since") == w.get("since"))]))


def revert_watch(settings, lines, errors):
    """One look at the base's CI of each merge the queue made, and at each paused repo's base."""
    state = read_merge_state()
    for w in state["watch"]:
        try:
            line = watch_step(w, settings)
        except (RuntimeError, OSError) as err:  # GitHub or git: the same look again at the next check
            errors.append({"id": w["id"], "error": f"merge queue: {w['base']} CI after #{w['id']}: {err}"})
            continue
        if line:
            lines.append(f"merge: task {w['id']}: {line}")
    if settings["resume"] != "green":
        return
    for repo, p in state["paused"].items():
        try:
            green = base_green(p.get("repo") or repo, p.get("base") or "main", p.get("sha") or "")
        except RuntimeError as err:
            errors.append({"id": p.get("id", ""), "error": f"merge queue: the CI of {p.get('base')}: {err}"})
            continue
        if green:
            change_merge_state(lambda s: s["paused"].pop(repo, None))
            lines.append(f"merge: {p.get('base')} of {p.get('repo') or repo} is green again ({green[:12]}); "
                         "its queue goes on")


def base_green(repo, base, bad):
    """The newest commit of base with Actions runs, when they all passed and it is not the reverted merge itself;
    else ""."""
    runs = gh_json("run", "list", "--repo", repo, "--branch", base, "--limit", "20",
                   "--json", "databaseId,workflowName,status,conclusion,url,headSha") or []
    if not runs or runs[0].get("headSha") in ("", None, bad):
        return ""
    sha = runs[0]["headSha"]
    verdict, _ = ci_verdict([r for r in runs if r.get("headSha") == sha])
    return sha if verdict == "green" else ""


def watch_step(w, settings):
    """Look at the CI of one merge commit on its base: nothing to do yet, done (green, or already red before it),
    a rerun (no runner took it), or a revert."""
    waited, limit = seconds_since(w.get("rerun_at") or w.get("since") or now()), settings["ci_seconds"]
    if not w.get("sha"):
        sha = ((gh_json("pr", "view", w["pr"], "--json", "mergeCommit") or {}).get("mergeCommit") or {}).get("oid")
        if not sha:
            if waited >= limit:
                watch_drop(w)
                return f"GitHub did not name the merge commit of {w['pr']}; its {w['base']} CI is not watched"
            return f"waiting for GitHub to name the merge commit of {w['pr']}"
        watch_set(w, sha=sha)
    every = commit_runs(w["repo"], w["sha"])
    verdict, runs = ci_verdict(every)
    if verdict == "pending":
        if not runs and waited >= CHECKS_GRACE:  # none at all by now: the base has no CI to watch
            watch_drop(w)
            return f"no CI ran on {w['base']} for its merge {w['sha'][:12]}; not watched"
        if waited >= limit:
            watch_drop(w)
            return f"the {w['base']} CI of its merge did not finish in {limit // 60} min; no longer watched"
        return f"waiting for the {w['base']} CI of its merge: {', '.join(r.get('workflowName') or '?' for r in runs) or '(none reported yet)'}"
    if verdict == "green":
        watch_drop(w)
        return f"the {w['base']} CI of its merge passed"
    if verdict == "unknown":  # cancelled, most often by a newer run on the base: that run's own watch judges it
        watch_drop(w)
        said = ", ".join(f"{r.get('workflowName') or '?'}: {r.get('conclusion')}" for r in runs)
        return f"the {w['base']} CI of its merge did not pass or fail ({said}); not judged"
    no_runner = lambda r: no_runner_run(w, r, waited < limit)
    stalled = [r for r in runs if no_runner(r)]
    if len(stalled) == len(runs):
        return base_no_runner(w, stalled, every, waited < limit)
    runs = [r for r in runs if r not in stalled]  # those that did fail are judged first
    # the base before the merge, nearest first
    before = git_out(ensure_clone(w["repo"]), "rev-list", "--first-parent", f"--max-count={CI_LOOKBACK}",
                     f"{w['sha']}^1").split()
    new, unknown = new_failures(runs, (commit_runs(w["repo"], c) for c in before), no_runner)
    if unknown and waited < limit:
        return f"{w['base']} CI failed after its merge; waiting for the same workflows on the commit before it"
    new += unknown
    if not new and stalled:
        return base_no_runner(w, stalled, every, waited < limit)
    if not new:
        watch_drop(w)
        return (f"{w['base']} CI failed after its merge, but {workflow_names(runs)} "
                "failed before it too: not reverted")
    return revert_merge(w, new)


def base_no_runner(w, stalled, every, in_time):
    """The base's CI of a merge got no runner: run it again, up to NO_RUNNER_RERUNS times per run; then tell the human
    that nothing checked the merge. Never a revert or a pause: the merge is not what is wrong."""
    known, base, names = no_runner_of(w), w["base"], workflow_names(stalled)
    fresh = [r for r in stalled if run_key(r) not in known["rerun"]]
    ids = [str(r.get("databaseId")) for r in fresh]
    t = {"id": w["id"], "title": w.get("title", ""), "repo": w["repo"]}
    why = f"{NO_RUNNER_RERUNS} reruns included"
    if not fresh:  # GitHub still lists the attempt that was run again
        if in_time:
            return f"waiting for the {base} CI of its merge to run again: {names}"
        why = "and it did not run again"
    elif all(known["runs"].get(i, 0) < NO_RUNNER_RERUNS for i in ids):
        if git_out(ensure_clone(w["repo"]), "rev-parse", f"origin/{base}") != w["sha"]:
            # the newer commit's CI covers this merge too; in a `concurrency` group a rerun here would cancel it
            watch_drop(w)
            return f"GitHub had no runner for the {base} CI of its merge ({names}), and {base} has moved on; not judged"
        why = merge_rerun(w["repo"], ids)
        if not why:
            known, times = ran_again(w, [run_key(r) for r in fresh], ids)
            watch_set(w, no_runner=known, rerun_at=now())  # the new attempt gets its own ci_minutes
            again = f"running it again ({times} of {NO_RUNNER_RERUNS})"
            emit(t, "no-runner", pr=w["pr"], sha=w["sha"],
                 reason=f"GitHub had no runner for the {base} CI ({names}) after merging {w['pr']}; {again}")
            return f"GitHub had no runner for the {base} CI of its merge ({names}); {again}"
    gone = {r.get("workflowName") for r in stalled}
    rest = [r for r in every if r.get("workflowName") not in gone]
    if rest and in_time and ci_verdict(rest)[0] == "pending":  # another workflow can still fail: judge that one first
        return f"waiting for the other {base} CI of its merge: {workflow_names(ci_verdict(rest)[1])}"
    reason = (f"GitHub had no runner for the {base} CI ({names}) after merging {w['pr']}, {why}: "
              f"{', '.join(r.get('url') or '?' for r in stalled)}; not reverted, and {base} is not checked")
    watch_drop(w)
    emit(t, "base-unchecked", pr=w["pr"], sha=w["sha"], reason=reason)
    return reason


def revert_merge(w, failed):
    """Open the one revert PR of a merge that turned its base red (`git revert -m 1` on a new branch: the base itself
    is never pushed to), note it on the task's Issue, pause the repo's queue, and tell the human. A step that fails
    is done again at the next check: the PR is found by its branch, never opened twice."""
    repo, base, sha = w["repo"], w["base"], w["sha"]
    branch = f"task-hub/revert-{sha[:12]}"
    runs = "\n".join(f"- {r.get('workflowName') or 'workflow'}: {r.get('url') or '?'} ({r.get('conclusion')})"
                     for r in failed)
    title = f"Revert \"{w.get('title') or w['pr']}\""
    found = gh_json("pr", "list", "--repo", repo, "--head", branch, "--state", "all", "--limit", "1", "--json", "url")
    revert_pr, why = (found[0]["url"], "") if found else ("", "")
    if not revert_pr:
        repo_dir = ensure_clone(repo)  # fetches
        must_lead()
        if run("git", "-C", repo_dir, "rev-parse", "-q", "--verify", f"origin/{branch}").returncode != 0:
            why = push_revert(repo_dir, base, sha, branch)
        if not why:
            body = DATA / f"revert-{sha[:12]}.md"
            body.parent.mkdir(parents=True, exist_ok=True)
            body.write_text(f"Reverts {w['pr']} (merge commit {sha}), merged by task-hub's merge queue.\n\n"
                            f"The CI of `{base}` failed after that merge, and had not failed before it:\n\n"
                            f"{runs}\n\nMade with `git revert -m 1 {sha}`. Merge this PR to undo the merge, or close it "
                            f"and fix `{base}` another way. Task: {board()['issues']}#{w['id']}\n")
            revert_pr = gh("pr", "create", "--repo", repo, "--head", branch, "--base", base, "--title", title,
                           "--body-file", body).strip().splitlines()[-1]
            body.unlink(missing_ok=True)
    t = {"id": w["id"], "title": w.get("title", ""), "repo": repo}
    done = f"Opened the revert PR {revert_pr}." if revert_pr else f"Could not open a revert PR: {why}. Revert it by hand."
    must_lead()
    comment(t, f"{MERGE_MARK}\n\n## Merge queue\n\nThe CI of `{base}` failed after the queue merged {w['pr']} "
               f"(merge commit {sha}), and had not failed before it:\n\n{runs}\n\n{done}\n\n"
               f"The merge queue of {repo} is paused until `{base}` is green again or you run "
               f"`task merge --resume {repo}`.")
    reason = f"{base} CI failed after merging {w['pr']}: " + ", ".join(r.get("url") or "?" for r in failed)
    paused = {"id": w["id"], "repo": repo, "base": base, "sha": sha, "pr": w["pr"], "revert": revert_pr,
              "since": now(), "reason": f"{base} went red after #{w['id']} ({revert_pr or 'no revert PR: ' + why})"}

    def record(state):
        state["paused"][repo.lower()] = paused
        state["watch"][:] = [x for x in state["watch"] if not (x["id"] == w["id"] and x.get("since") == w.get("since"))]
    change_merge_state(record)
    share_handover()
    emit(t, "reverted", pr=revert_pr, reason=reason if revert_pr else f"{reason}; no revert PR: {why}")
    return f"{reason}; " + (f"opened the revert PR {revert_pr}" if revert_pr else f"no revert PR: {why}") + \
        f"; the queue of {repo} is paused"


def push_revert(repo_dir, base, sha, branch):
    """`git revert -m 1 <merge>` on top of the base as it is now, pushed as a new branch; "" when done, else why not."""
    wt = DATA / "worktrees" / f"revert-{sha[:12]}"
    run("git", "-C", repo_dir, "worktree", "remove", "--force", wt)
    run("git", "-C", repo_dir, "worktree", "prune")
    try:
        run("git", "-C", repo_dir, "worktree", "add", "-q", "--detach", wt, f"origin/{base}", check=True)
        r = run("git", "-C", wt, "revert", "-m", "1", "--no-edit", sha)
        if r.returncode != 0:
            run("git", "-C", wt, "revert", "--abort")
            return f"git revert -m 1 {sha[:12]} failed: {git_said(r)}"
        r = run("git", "-C", wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", timeout=NET_SECONDS)  # a new branch, never the base
        return "" if r.returncode == 0 else f"pushing {branch} failed: {git_said(r)}"
    finally:
        run("git", "-C", repo_dir, "worktree", "remove", "--force", wt)


def watch_conflict(t, pull, settings):
    """An In review PR nobody approved yet that conflicts with its base now: told once per commit of the PR, and with
    [merge] prefix = on fixed (never merged) before the human looks at it. pull: the merge watch's own REST read."""
    sha = (pull.get("head") or {}).get("sha") or ""
    if t["status"] != IN_REVIEW or pull.get("mergeable_state") != "dirty" or t["running"] or not sha:
        return []
    base, head = (pull.get("base") or {}).get("ref") or "", (pull.get("head") or {}).get("ref") or ""
    told = lambda name: any(x.get("id") == t["id"] and x.get("sha") == sha for x in events_named(name))
    lines = []
    if not told("conflict"):
        emit(t, "conflict", pr=t["pr"], sha=sha, reason=f"its PR conflicts with {base} now"
             + ("" if settings["prefix"] else f"; `task merge {t['id']}` queues it, and the queue resolves it"))
        lines.append(f"merge: task {t['id']}: its PR conflicts with {base} now")
    if settings["prefix"] and base and head and not told("conflict-fix"):
        with launch_lock(t["id"]) as mine:
            if not mine or alive(load_run(t["id"])):
                return lines
            if why := launch_fix(t, base, head):
                return [*lines, f"merge: task {t['id']}: no conflict fix yet: {why}"]
        emit(t, "conflict-fix", pr=t["pr"], sha=sha, reason=f"{t['agent']} is resolving the conflicts with {base}")
        lines.append(f"merge: task {t['id']}: started the conflict fix (`task log {t['id']}`)")
    return lines


def launch_fix(t, base, head):
    """Start `task _fix <number> <base>` in the background: the agent resolves the conflicts of base with the PR's
    branch in the task's worktree. The card stays where it is; `task list` shows the run's stage. Returns "", or why
    another machine's work on the card keeps it from starting."""
    must_lead()
    t["agent"] = t.get("agent") or config()["runner"]["agent"]
    if not config().has_option("agents", t["agent"]):
        raise RuntimeError(f'unknown agent "{t["agent"]}" on the card')
    wanted = t["agent"]
    t["agent"], passed_over = ready_agent(wanted)
    if passed_over:
        tell_fallback(t, wanted, passed_over)
    wt = merge_worktree(t, head)
    LOGS.mkdir(parents=True, exist_ok=True)
    # `started` stays the last run's: a re-run's prompt gets the comments since then, the review of the PR included
    t.update(worktree=str(wt), branch=head, log=str(LOGS / f"{t['id']}.log"), pid="", stage="conflict-fix",
             stopping="",  # "yes" from a run stopped earlier: `task stop` would take the fix as stopping already
             held="yes" if machine_config() else "")
    save_run(t)  # before it starts: the run reads it
    try:
        why = claim_beside(t)
        t["held"] = ""
    finally:
        if t["held"] or why:  # not told apart, or not to be: no fix is on its way
            t.update(held="", stage="")
            save_run(t)
    if why:
        tell_machines()
        return why
    t["pid"] = str(start_logged([sys.executable, str(BIN), "_fix", t["id"], base],
                                   wt if sandbox_mode() == "off" else DATA, t["log"]).pid)
    save_run(t)  # alive() at once (the fix writes the same pid when it begins)
    return ""


def build_fix_prompt(t, base, conflicted):
    instructions = WORKER_CONFLICT.read_text().split("\n---\n", 1)[-1].strip()
    return "\n".join([instructions, "", "# Task", "", f"Task {t['id']}: {t['title']}", f"Repository: {t['repo']}",
                      f"Branch: {t['branch']} (the PR's branch, already checked out, in the middle of merging {base})",
                      f"Base branch: {base}", "", "## Goal", "", issue(t)["body"].strip(), "", "# Conflicted files", "",
                      *(f"- {f}" for f in conflicted), ""])


def cmd_fix(a):
    """One conflict fix (launch_fix): merge the base into the PR's own branch, let the agent resolve the conflicts,
    make the merge commit (two parents) and push it. One that cannot be finished is undone, and the card is Blocked."""
    t = {"id": a["id"], **load_run(a["id"])}
    # started from a shell without job control (`task watch &` in a script), it would ignore SIGINT: `task stop` sends it
    signal.signal(signal.SIGINT, signal.default_int_handler)
    t.update(pid=str(os.getpid()), held="")
    save_run(t)
    log = None if os.environ.get("TASK_RUN_LOGGED") else open(t["log"], "a")

    def say(line):
        print(line, flush=True)
        if log:
            log.write(line + "\n")
            log.flush()

    wt, base = Path(t["worktree"]), f"origin/{a['base']}"
    t["undelivered"] = t["drafts"] = ""  # the last run's: its own comments named them
    set_aside_report(t, "undelivered", say)
    say(f"== task {t['id']}: conflict fix of {t['branch']} with {base} | agent {t['agent']} | {now()}")
    keep_awake(("runs", "always"), lambda line: say(f"== {line}"))
    start = git_out(wt, "rev-parse", "HEAD")
    try:
        reason, report, conflicted, keep = fix_conflicts(t, wt, base, say)
    except RuntimeError as e:
        # the agent may have written its report before the merge commit failed (a hook of the repo)
        reason, report, conflicted, keep = f"the conflict fix failed: {e}", agent_file(wt / REPORT_FILE) or "", [], False
    except KeyboardInterrupt:  # `task stop` outside the agent (git, a hook, the push): undone like any other
        reason, report, conflicted, keep = "the conflict fix was stopped with Ctrl-C", agent_file(wt / REPORT_FILE) or "", [], False
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a stop from here on must not cut short the undoing and the report
    if reason and not keep:  # nothing of it reaches the PR
        say(f"== {reason}")
        git_shared(wt, "merge", "--abort")
        git_shared(wt, "reset", "-q", "--hard", start)
        git_shared(wt, "clean", "-fdq")
    parsed = AgentReport(report)
    render = lambda p: "\n\n".join([
        MERGE_MARK + (run_line(BLOCKED, f"merge queue: {reason}", t.get("pr", "")) if reason and not yields else "")
        + "\n\n## Merge queue",
        f"{'Stopped' if yields else 'Blocked'}: {reason}" if reason else
        f"Resolved the conflicts of {t['branch']} with {base}"
        + (f" ({', '.join(conflicted)})" if conflicted else "") + " and pushed the merge commit.",
        *([f"### Blocked\n\n{p.blocked_text}"] if p.blocked_text != p.blocked else []),  # one line is in reason
        *([f"### Report\n\n{p.report}"] if p.report else []),
        *([f"### Please review\n\n{p.review}"] if p.review else []),
        *filter(None, [undelivered_line(t, report)]),
        *([f"PR: {t['pr']}"] if t.get("pr") else [])])
    posted = yields = False
    try:
        take_card(t)
        # not to be moved: another machine is the parent, or the card was sent back meanwhile and its machine redoes it
        yields = not leading() or not mine(t) and t.get("status") in (READY, IN_PROGRESS)
        body, kept = fit_report(t, parsed, render)
        if kept:
            say(f"== the report is too long for a comment: cut there, the whole of it is in {home(kept)}")
        comment(t, body)
        posted = True
        if reason and yields:
            say(f"== the card stays {t.get('status')}")
        elif reason:
            set_status(t, BLOCKED, reason=f"merge queue: {reason}")
        else:
            emit(t, "updated", pr=t.get("pr", ""), reason=f"merged {a['base']} into {t['branch']}"
                 + (f"; {t['agent']} resolved the conflicts in {', '.join(conflicted)}" if conflicted else ""))
    except RuntimeError as e:  # the push is done; a card left where it was is fixed by the queue's next check
        say(f"== could not report it: {e}")
        if report.strip() and not posted:
            say(f"== the agent's report is kept in {home(keep_report(t, parsed.issue_comment()))}")
    shared_unlink(wt / REPORT_FILE)
    set_stage(t, "")
    tell_machines()
    say(f"== task {t['id']}: conflict fix {'blocked' if reason else 'pushed'}.")


def lost_lead():
    """Why a conflict fix must push nothing: this machine is not the parent any more, and the one that is may be fixing
    the same branch. Asked just before the push, since a fix takes minutes. "" when it still is."""
    machine_check()
    return "" if leading() else "this machine is not the parent any more, or cannot tell"


def fix_conflicts(t, wt, base, say):
    """(why it cannot be merged or "", the agent's report, the conflicted files, whether the merge commit is kept:
    made but not pushed, so it is never undone)."""
    r = git_shared(wt, "merge", "--no-ff", "--no-commit", base)
    conflicted = unmerged(wt)
    merging = lambda: git_shared(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0
    if r.returncode != 0 and not conflicted:
        return f"git merge {base} failed: {git_said(r)}", "", [], False
    if not merging():  # up to date: nothing to fix
        say(f"== {t['branch']} already has {base}")
        return "", "", [], False
    report = ""
    if conflicted:
        say(f"== conflicts: {', '.join(conflicted)}")
        code = run_agent_process(t["agent"], build_fix_prompt(t, base, conflicted), wt, say, "conflict fixer")
        say(f"== agent exited with code {code}")
        report = agent_file(wt / REPORT_FILE) or ""
        if not report.strip():
            return f"the conflict fixer exited without a report (exit {code}), see `task log {t['id']}`", "", conflicted, False
        if AgentReport(report).blocked:
            return f"the conflict fixer could not resolve them: {AgentReport(report).blocked}", report, conflicted, False
        if not merging():
            return "the conflict fixer ended the merge itself (a commit, an abort or a reset); task-hub makes the " \
                   "merge commit", report, conflicted, False
        stage_all(t, wt)
        left = unmerged(wt) + [f for f in conflicted
                               if re.search(CONFLICT_MARKER, (shared_read(wt / f) or b"").decode(errors="replace"))]
        if left:
            return f"conflict markers are left in {', '.join(dict.fromkeys(left))}", report, conflicted, False
    if lost := lost_lead():
        return lost, report, conflicted, False
    git_shared(wt, "commit", "-q", "--no-edit", check=True)  # MERGE_HEAD: a commit with both parents
    failed = push_failed(wt, t["branch"])
    if failed:
        return failed, report, conflicted, True
    say(f"== pushed the merge of {base} into {t['branch']}")
    return "", report, conflicted, False


# ---------- several machines on one board (docs/architecture/designs/multi-machine.md) ----------
#
# `Runs on` says which machine may try to start a card (mine); the machines' answers say whether it may really go on:
# each machine writes the cards it works on into its answer and then reads the others', so of two that start one card
# at the same moment at least one sees the other (claim_run). The parent is claimed the same way (machine_check).

MACHINES_BODY = """Several machines run cards of one task-hub board. This Issue is where they find each other: please keep it.

The shared settings, for all of them:

```ini
parents = {name}
paused =
take_over = ask
phone =
shared_limits =
```

- `parents`: one machine at a time, the parent, does what is done once per board (merges, triggers, giving cards to \
machines, ...): the first of these that answers. When it stops answering, the next one takes over by itself; a machine \
that is not named here never does. Read at every check (`task machine parent <name>` puts a name first).
- `paused`: the machines that start no new card, with commas. What runs there goes on. Read at every check \
(`task machine pause <name>`, `task machine resume <name>`).
- `take_over`: what becomes of a card whose machine stopped answering while it ran. `ask`: you are told, and decide. A \
time, such as `3h`: the parent starts it on another machine after that, once per card. Read at every check.
- `phone`: the one machine that sends notifications to the phone (`[notify] ntfy`) and listens to it (`task intake`). \
Empty: the first of `parents` that has `ntfy`. Read at every check.
- `shared_limits`: the agents that are signed in to the same account on every machine, with commas, such as `claude`. \
When one machine hits the usage limit of such an agent, no machine starts a card with it until the limit resets. An agent \
that is not named here counts as another account on each machine. Read at every check.

Each comment below is one machine's answer, which it rewrites itself; one more is what the parent leaves for the next one.
"""


class NotWritten(RuntimeError):
    """This machine's answer could not be written, so the others do not know what it was about to do."""


# one shared setting in the Issue's body
SHARED_LINE = r"(\s*(parents|paused|take_over|phone|shared_limits)\s*=)([^;#]*)([;#].*)?"


def shared_settings(body):
    """The shared settings of the machines' Issue: {parents: [names], paused: [names], take_over: minutes, 0 for ask,
    phone: a name or "", shared_limits: [agents], whether anyone has them or not (read_settings)}.
    ValueError says what does not read. A key this version does not know is a newer one's: left alone."""
    found = {"parents": [], "paused": [], "take_over": [], "phone": [], "shared_limits": []}
    for line in body.splitlines():
        if m := re.fullmatch(SHARED_LINE, line):
            found[m[2]].append(m[3].strip())
    if len(found["parents"]) != 1:
        raise ValueError(f"it needs one line `parents = <name>, <name>`, and has {len(found['parents'])}")
    for key in ("paused", "take_over", "phone", "shared_limits"):
        if len(found[key]) > 1:
            raise ValueError(f"it has {len(found[key])} lines `{key} = ...`")
    names = {}
    for key in ("parents", "paused"):
        said = (found[key] or [""])[0]
        names[key] = [x for x in re.split(r"[,\s]+", said.lower()) if x]
        if any(not re.fullmatch(MACHINE_NAME, x) for x in names[key]) or len(set(names[key])) < len(names[key]) \
                or key == "parents" and not names[key]:
            raise ValueError(f"{key} takes machine names, each once, with commas; got {said!r}")
    said = (found["take_over"] or [""])[0].lower() or "ask"
    take_over = 0 if said == "ask" else minutes(said)
    if take_over is None or said != "ask" and not take_over:
        raise ValueError(f"take_over takes `ask` or a period like 3h; got {said!r}")
    phone = (found["phone"] or [""])[0].lower()
    if phone and not re.fullmatch(MACHINE_NAME, phone):
        raise ValueError(f"phone takes one machine's name; got {phone!r}")
    shared = [x for x in re.split(r"[,\s]+", (found["shared_limits"] or [""])[0].lower()) if x]
    return {**names, "take_over": take_over, "phone": phone, "shared_limits": list(dict.fromkeys(shared))}


def with_setting(body, key, value):
    """The Issue's body with one shared setting changed: its line when there is one (what a person wrote behind it
    stays), else a new one below `parents`."""
    lines = body.splitlines()
    for wanted in (key, "parents"):
        for n, line in enumerate(lines):
            m = re.fullmatch(SHARED_LINE, line)
            if m and m[2] == wanted:
                if wanted == key:
                    lines[n] = f"{m[1]} {value}".rstrip() + (f"  {m[4]}" if m[4] else "")
                else:
                    lines.insert(n + 1, f"{key} = {value}".rstrip())
                return "\n".join(lines) + "\n"
    raise ValueError("it has no line `parents = ...`")


def own_machine():
    """This machine's record of its own answer (MACHINE): {id, name, beat, beat_at, back_at, no_answer, short, leading,
    parent, handed, issue, comment, published}. id: made once, so two machines with the same name in a copied config are told apart.
    beat: raised with every write, so an idle machine's answer changes too. beat_at: when the last one was written, as
    this machine's clock says; back_at: when it answered again after it had been silent too long (was_silent).
    no_answer: what the last one said. stopped: since when its config does not read (keep_answering).
    short: {id: since when} of its Ready cards it has no room for (note_short).
    leading: what the answer claims; parent: that it claimed it and then saw no one else claim it; handed: that its files
    have what the last parent knew (handed()). issue: the machines' Issue its comment is on. published: the rest
    of what the answer says now, {} when that is not known."""
    me, name = read_json(MACHINE), machine_config()["name"]
    if not me.get("id"):
        import uuid
        me = {"id": uuid.uuid4().hex, "beat": 0}
    if me.get("name") != name:  # renamed: it has to claim anew under the new name
        me.update(name=name, parent=False, handed=False, published={})
    return me


def save_machine(me):
    write_atomic(MACHINE, json.dumps(me, indent=1))


def silent_after(me):
    """After how many seconds without writing its answer this machine stops by itself: SILENT_PART of the no_answer it
    said there, or of the one in the config now when that is shorter."""
    said = me.get("no_answer")
    checks = min(said if isinstance(said, int) and said > 0 else NO_ANSWER_CHECKS, machine_settings()["no_answer"])
    return SILENT_PART * checks * WATCH_SECONDS


def answering(me):
    """Whether this machine's last answer is young enough that no other machine may count it as gone yet."""
    at = me.get("beat_at")
    return isinstance(at, (int, float)) and 0 <= time.time() - at < silent_after(me)


def was_silent(t):
    """Whether this machine was silent so long while its run of the card went on that another may have taken the card
    over. Also when only its watch stopped and the run did not."""
    me = read_json(MACHINE)
    return not answering(me) or str(me.get("back_at") or "") > (t.get("started") or "")


def known_machines():
    """What this machine last read (MACHINES): {repo, issue, parents, paused, take_over, phone, shared_limits, settings_error,
    phone_said, seen, read_at, absent, counted_at, told, chosen, waiting, gone_told, taken, handover, decided, left,
    adopted, parent_said, made}. seen: {id: {answer, same, steady}}, each other machine's answer, how many checks in a row it
    stayed the same, and over how many it has gone on answering (note_answers); read_at: when they were read; absent: {name: checks} of the field's names
    nobody answers under.
    told: the cards that name no machine and that the person was told of. The parent's: chosen: {id: names} it gave
    each card to itself, [name], or [the last one, the new one] while it is not known whether GitHub took the new one
    (any other name on a card is a person's choice); waiting: {id: why} no machine can take it now;
    gone_told: {id: machine} the person was told is gone; taken: the cards it took over once (take_over).
    handover: {comment, data, error}, what the parent leaves for the next one, as last read or written; decided and left:
    what this machine took over of it (handover_data); adopted: chosen as it was then (adopt); parent_said:
    what was said last of why nobody is the parent; made: {number, url, at, closed}, the machines' Issue this machine
    made, when, and whether it closed it for an older one; only at when it first found another's (machine_issue)."""
    known, repo = read_json(MACHINES), board_config()[2]
    if known.get("repo") != repo:
        known = {"repo": repo}
    for key, empty in (("parents", list), ("paused", list), ("shared_limits", list), ("seen", dict), ("absent", dict),
                       ("told", list),
                       ("chosen", dict), ("waiting", dict), ("gone_told", dict), ("taken", list), ("take_over", int),
                       ("phone", str), ("handover", dict), ("decided", dict), ("left", list), ("adopted", dict),
                       ("made", dict)):
        if not isinstance(known.get(key), empty):
            known[key] = empty()
    known["chosen"] = {i: names for i, names in known["chosen"].items() if isinstance(names, list) and names}
    return known


def keep_known(**changes):
    """Change what the parent keeps in MACHINES, beside what another task-hub here wrote there meanwhile."""
    with file_lock(MACHINE_LOCK, wait=True):
        write_cache(MACHINES, json.dumps({**known_machines(), **changes}, indent=1))


def note_choice(tid, names, was=""):
    """Change what the parent chose for one card (chosen; [] forgets it), whatever another task-hub here changed there
    meanwhile. was: only while the machine the card is on is still the parent's choice. Returns whether it did."""
    with file_lock(MACHINE_LOCK, wait=True):
        known = known_machines()
        if was and was not in known["chosen"].get(tid, []):
            return False
        chosen = {i: x for i, x in known["chosen"].items() if i != tid}
        write_cache(MACHINES, json.dumps({**known, "chosen": {**chosen, tid: names} if names else chosen}, indent=1))
        return True


def gone_after(answer):
    """After how many checks without a new answer the machine counts as gone: what it said itself, since it stops by
    itself before that (answering)."""
    said = answer.get("no_answer")
    return said if isinstance(said, int) and not isinstance(said, bool) and said > 0 else NO_ANSWER_CHECKS


def others(known):
    """The other machines that answer, as their answers say: the ones that count."""
    return [x["answer"] for x in known["seen"].values() if x["same"] < gone_after(x["answer"])]


def gone_for(name, known):
    """How many checks ago the machine of that name began to count as gone (0: at this one); None while it answers, for
    this machine, and for one that never answered while this machine has not looked for it long enough."""
    if name == machine_config()["name"]:
        return None
    found = [x["same"] - gone_after(x["answer"]) for x in known["seen"].values() if x["answer"]["name"] == name] \
        or [known["absent"].get(name, 0) - NO_ANSWER_CHECKS]
    return min(found) if min(found) >= 0 else None


def settling(known):
    """Whether this machine made or first found the machines' Issue so lately that GitHub may not list an older one yet."""
    return 0 <= time.time() - known["made"].get("at", 0) < LISTED_WITHIN


def machine_issue(known, search=False, make=True):
    """The number of the machines' Issue, made by the first machine that looks for it. Of two made at the same moment
    the older one counts, for both machines. GitHub lists a new Issue some seconds late, and maybe not in order: the one
    this machine made is kept in known["made"], so that the next check makes no other, and settle_parent looks again
    while settling(). The caller holds MACHINE_LOCK when make is set."""
    if known.get("issue") and not search:
        return known["issue"]
    repo = known["repo"]

    def found():
        return sorted(i["number"] for i in gh_json(
            "api", f"repos/{repo}/issues?labels={MACHINE_LABEL}&state=all&per_page=100")
            if "pull_request" not in i and trusted((i.get("user") or {}).get("login")))
    numbers, made = found(), known["made"]
    if not numbers and settling(known) and known.get("issue"):
        return known["issue"]
    if not numbers and not (settling(known) and made.get("number")):
        if not make:
            raise RuntimeError(f"no machine has made the machines' Issue in {repo} yet; the first `task watch` does")
        gh("label", "create", MACHINE_LABEL, "--repo", repo, "--force", "--description",
           "task-hub: the machines that share the board", "--color", "BFD4F2")
        f = DATA / f"new-issue-{os.getpid()}.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(MACHINES_BODY.format(name=machine_config()["name"]))
        try:
            url = gh("issue", "create", "--repo", repo, "--title", "task-hub: the machines of this board",
                     "--body-file", f, "--label", MACHINE_LABEL).strip().splitlines()[-1]
        finally:
            f.unlink(missing_ok=True)
        made = known["made"] = {"number": int(url.rstrip("/").rsplit("/", 1)[-1]), "url": url, "at": time.time()}
        write_cache(MACHINES, json.dumps({**known_machines(), "made": made}, indent=1))  # not every caller saves known
        numbers = found()
    if not numbers:
        raise RuntimeError(f"made the machines' Issue {made['url']}, but GitHub does not list it yet")
    if make and made.get("number", 0) > numbers[0] and not made.get("closed"):
        made["closed"] = True  # tried once: only tidying up, and someone may have deleted it
        with contextlib.suppress(RuntimeError):
            gh("issue", "close", made["number"], "--repo", repo, "--comment", f"Another machine made #{numbers[0]} just before.")
    if not known.get("issue") and not settling(known):
        known["made"] = {"at": time.time()}
    # one it has seen exists, whatever this list leaves out; a deleted one was dropped by its 404 (read_answers)
    known["issue"] = min(numbers[0], known.get("issue") or numbers[0]) if settling(known) else numbers[0]
    return known["issue"]


def read_settings(known, make=True, search=True):
    """Read the shared settings into known; returns the lines about it. What does not read leaves the last ones that
    did, and is said once (with search each time). RuntimeError when there never were any: then nobody knows who the parent is.
    search: look for the Issue by its label again; not at every check."""
    try:
        i = gh_json("api", f"repos/{known['repo']}/issues/{machine_issue(known, search=search, make=make)}")
        read = shared_settings(i.get("body") or "")
        for key, names in (("paused", read["paused"]), ("phone", [read["phone"]] * bool(read["phone"]))):
            options = machine_options(*names)
            if options and (bad := [n for n in names if n not in options]):
                raise ValueError(f"{key} names {', '.join(bad)}, which the Project's {MACHINE_FIELD} field does not have")
        # not refused, as those are: the machine may be gone for good, and the others in the line go on
        told, options = known.get("settings_error"), (board().get("runs_on") or {}).get("options") or {}
        if options and set(read["parents"]) - set(options) - set(known["parents"]):  # a new one: maybe added meanwhile
            options = machine_options(*read["parents"])
        bad = [n for n in read["parents"] if options and n not in options]
        if len(bad) == len(read["parents"]):  # nobody would be the parent
            raise ValueError(f"parents names {', '.join(bad)}, which the Project's {MACHINE_FIELD} field does not have")
        # kept in the list all the same: it may be the agent of a machine that has not answered yet
        agents = [list(config()["agents"]), *(x["answer"].get("agents") for x in known["seen"].values())]
        nobodys = [x for x in read["shared_limits"] if not any(x in names for names in agents if isinstance(names, list))]
        known.update(read, settings_error="; ".join(
            [f"parents names {', '.join(bad)}, which the Project's {MACHINE_FIELD} field does not have; passed over"] * bool(bad)
            + [f"shared_limits names {', '.join(nobodys)}, an agent no machine has; passed over"] * bool(nobodys)))
        return [f"error: machine: the shared settings: {known['settings_error']}"] \
            if known["settings_error"] and (search or told != known["settings_error"]) else []
    except (RuntimeError, ValueError) as e:
        where = f"the shared settings (the body of {known['repo']}#{known.get('issue', '?')}) do not read: {e}"
        if not known["parents"]:
            raise RuntimeError(where) from None
        told, known["settings_error"] = known.get("settings_error"), str(e)
        return [f"error: machine: {where}; going on with parents = {', '.join(known['parents'])}, paused = "
                f"{', '.join(known['paused'])}, take_over = {period(known['take_over'])}, phone = {known['phone']}, "
                f"shared_limits = {', '.join(known['shared_limits'])}"] if search or told != str(e) else []


def period(n):
    """take_over as the shared settings write it."""
    return "ask" if not n else f"{n // 60}h" if n % 60 == 0 else f"{n}m"


def read_answers(known):
    """Every machine's answer on the machines' Issue: {id: {..., comment: the comment's id}}; and into known what the
    parent left there for the next one (read_handover). Only what a trusted login wrote counts."""
    rows, page = [], 1
    try:
        while True:
            got = gh_json("api", f"repos/{known['repo']}/issues/{machine_issue(known)}/comments?per_page=100&page={page}")
            rows += got
            if len(got) < 100:
                break
            page += 1
    except RuntimeError as e:
        if re.search(r"\b(404|410)\b|Not Found", str(e)):
            known.pop("issue", None)  # deleted: the next check looks for it again
            known["made"] = {}
        raise
    known["handover"] = read_handover([c for c in rows if (c.get("body") or "").startswith(HANDOVER_MARK)
                                       and trusted((c.get("user") or {}).get("login"))])
    found = {}
    for c in rows:
        m = re.match(re.escape(MACHINE_MARK) + r"\s*(?:```json\s*)?(\{.*\})", c.get("body") or "", re.S)
        if not m or not trusted((c.get("user") or {}).get("login")):
            continue
        with contextlib.suppress(ValueError):
            a = json.loads(m[1])
            if all(isinstance(a.get(k), str) and a[k] for k in ("id", "name")) and isinstance(a.get("beat"), int):
                runs = a.get("runs") if isinstance(a.get("runs"), list) else []
                parents = a.get("parents") if isinstance(a.get("parents"), list) else []
                kinds = a.get("prepared") if isinstance(a.get("prepared"), dict) else {}
                a.update(agent=a["agent"] if isinstance(a.get("agent"), str) else "", prepared={
                    repo: [k for k in v if isinstance(k, str)] for repo, v in kinds.items() if isinstance(v, list)})
                found[a["id"]] = {**a, "name": a["name"].lower(), "comment": c.get("id"), "parents": parents,
                                  "runs": [r for r in runs if isinstance(r, dict) and r.get("id")]}
    return found


def note_answers(known, answers, me, count=False):
    """Keep the others' answers just read. count: this is a check of `task watch`, so an answer that stayed the same
    is one check nearer to counting as gone. steady: the checks from when it was first seen, or was back, to its last new
    answer: not to now, or one answer of a machine that then goes away would look like a machine that stays."""
    since = time.time() - (known.get("counted_at") or 0)
    count = count and not 0 <= since < COUNT_SECONDS
    seen = {}
    for id_, a in answers.items():
        if id_ == me["id"]:
            continue
        last = known["seen"].get(id_)
        if last and last["answer"].get("beat") == a["beat"]:
            seen[id_] = {**last, "answer": a, "same": last["same"] + count}
            continue
        # back_at only says that it was away meanwhile, by its own clock: never compared with this one's
        stayed = last and last["same"] < gone_after(last["answer"]) and last["answer"].get("back_at") == a.get("back_at")
        seen[id_] = {"answer": a, "same": 0, "steady": last.get("steady", 0) + last["same"] + count if stayed else 0}
    known["seen"], known["read_at"] = seen, time.time()
    if count:
        known["counted_at"] = time.time()
        there = {me["name"], *(x["answer"]["name"] for x in seen.values())}
        known["absent"] = {n: known["absent"].get(n, 0) + 1 for n in (board().get("runs_on") or {}).get("options") or {}
                           if n not in there}


def own_runs():
    """The cards this machine works on, for its answer: runs, conflict fixes and replanners, from its run records.
    waits: the run has not begun, since another machine still works on the card (go_on_held). claims: this machine is
    still finding out whether it may begin (claim_run), or the run has no process yet and may never get one."""
    runs = []
    for f in sorted(RUNS.glob("*.json")) if RUNS.exists() else []:
        r = load_run(f.stem)
        if r.get("stage") and (r.get("held") or alive(r)):
            runs.append({"id": f.stem, "stage": r["stage"], "started": r.get("started", ""),
                         **({"waits": True} if r.get("held") not in (None, "", "yes") else
                            {"claims": True} if r.get("held") or not r.get("pid") else {})})
    return runs


def runs_said(runs):
    """What of own_runs makes a new answer worth writing when it changes."""
    return [[r["id"], r["stage"], bool(r.get("waits")), bool(r.get("claims"))] for r in runs]


def write_answer(me, known, leads):
    """Write this machine's answer; NotWritten when GitHub did not take it. leads: whether it claims to be the parent.
    Returns whether it had been silent too long before, or was by the time GitHub had this one.
    The caller holds MACHINE_LOCK. A machine that was silent too long (answering) may have been replaced meanwhile: it
    is not the parent any more until machine_check says so again, and it looks first whether its comment is still its
    own."""
    back = bool(me.get("beat_at")) and not answering(me)
    try:
        if not answering(me):
            me.update(parent=False, handed=False)
            save_machine(me)
            note_answers(known, answers := read_answers(known), me)
            if same_name(known):
                raise RuntimeError(f"another machine is named {me['name']} too")
            me["comment"] = (answers.get(me["id"]) or next(
                (x["answer"] for x in known["seen"].values() if x["answer"]["name"] == me["name"]), {})).get("comment")
        elif not leads and me.get("parent"):
            me.update(parent=False, handed=False)
            save_machine(me)  # before the answer says so: leading() here ends before another machine may begin
        runs, about = own_runs(), about_machine(me)
        me["beat"] = int(me.get("beat") or 0) + 1
        at = time.time()  # before it is sent: the others see it later than this, never earlier
        answer = {"name": me["name"], "id": me["id"], "leading": leads, "parents": known["parents"],
                  "protocol": PROTOCOL, "beat": me["beat"], **about, "room": own_room(), "runs": runs,
                  "back_at": now() if back else me.get("back_at") or ""}
        me["published"], before = {}, dict(me)  # until GitHub said yes
        save_machine(me)
        body = f"{MACHINE_MARK}\n```json\n{json.dumps(answer)}\n```"
        repo, made = f"repos/{known['repo']}/issues", None
        if me.get("comment"):
            try:
                made = gh_json("api", f"{repo}/comments/{me['comment']}", "-X", "PATCH", "-f", f"body={body}")
            except RuntimeError as e:
                if not re.search(r"\b404\b|Not Found", str(e)):
                    raise
        if made is None:  # its first one, or someone deleted it
            made = gh_json("api", f"{repo}/{machine_issue(known)}/comments", "-X", "POST", "-f", f"body={body}")
    except (RuntimeError, OSError, ValueError) as e:
        raise NotWritten(f"this machine's answer could not be written: {e}") from None
    me.update(comment=made["id"], beat_at=at, leading=leads, no_answer=about["no_answer"],
              published={"parents": known["parents"], "runs": runs_said(runs), "about": about})
    if back:
        me["back_at"] = answer["back_at"]
    if late := not answering(before):  # it took so long that another machine may have become the parent before it came
        me.update(parent=False, handed=False)
    save_machine(me)
    return back or late


def still_claims(me):
    """Whether an answer written outside machine_check goes on claiming to be the parent: not after a silence, since
    only machine_check looks afterwards who else claims it."""
    return bool(me.get("leading")) and answering(me)


def answer_due(me, known, leads):
    """Whether the answer has to be written: it says something else than it should, or it is time for the next one."""
    age = time.time() - (me.get("beat_at") or 0)
    said = {"parents": known["parents"], "runs": runs_said(own_runs()), "about": about_machine(me)}
    return not answering(me) or leads != bool(me.get("leading")) or age >= min(BEAT_SECONDS, silent_after(me) / 2) \
        or said["parents"] != (me.get("published") or {}).get("parents") \
        or said != me.get("published") and age >= BEAT_CHANGE_SECONDS


def same_name(known):
    """Another machine that answers under this machine's name (a copied config), or None."""
    return next((a for a in others(known) if a["name"] == machine_config()["name"]), None)


def comes_first(name, parents, other):
    """Of two machines that both claim to be the parent, whether the one named name keeps it: the first in the shared
    settings; by name when they read different ones, so both decide the same."""
    if parents == other["parents"] and {name, other["name"]} <= set(parents):
        return parents.index(name) < parents.index(other["name"])
    return name < other["name"]


def machine_check(watching=False, restarted=False):
    """With several machines, at the start of every check: read the others' answers, write this one's when it is due,
    and settle who the parent is. Returns (why this machine must start, resume and block nothing now, or "", the lines
    for the output). watching: a check of `task watch`; restarted: its first one, which looks for the machines' Issue again.

    The parent is the first of `parents` that answers (should_lead). It claims it (leading: true in its answer), reads the
    answers again, and begins only when no other machine that answers claims it too. When one does, the later of the two
    in `parents` steps down, and the earlier waits until it has. A machine that stopped answering is not waited for,
    though its comment still says `leading: true`: it stopped by itself before anyone could count it as gone (leading).
    A parent that steps down leaves what it knows for the next one first (hand_over), and the next one begins with that
    (take_handover)."""
    if not machine_config():
        return "", []
    _options_read.clear()
    with file_lock(MACHINE_LOCK, wait=True) as held:
        if not held:
            return "another task-hub on this machine is writing its answer", []
        me, known = own_machine(), known_machines()
        me.pop("stopped", None)  # the config reads again (keep_answering)
        try:
            why, lines = settle_parent(me, known, watching, restarted)
            lines += phone_lines(known)
        except (RuntimeError, OSError) as e:  # what it knew still counts, for as long as leading() says
            why, lines = f"the other machines cannot be asked: {e}", []
        save_machine(me)
        write_cache(MACHINES, json.dumps(known, indent=1))
    return why, lines + ([f"error: machine: {why}; no card is started or resumed here meanwhile"] if why else [])


def claimers(known):
    """The other machines that answer and say that they are the parent."""
    return [a for a in others(known) if a.get("leading") is True]


def can_lead(a):
    """Whether the machine of answer a takes its turn in `parents`. Not one whose config does not read (keep_answering):
    it answers, but would never claim it."""
    return a.get("protocol") == PROTOCOL and not a.get("stopped") and a["name"] in a["parents"]


def should_lead(me, known, rivals):
    """Whether this machine claims to be the parent, or goes on claiming it. It begins to when no machine before it in
    `parents` answers and nobody claims it. It stops when one before it has gone on answering for as long as a silent one
    is waited for (steady): one that comes back for a moment changes nothing. rivals: claimers(known)."""
    name, order = me["name"], known["parents"]
    if name not in order:
        return False
    ahead = [x for x in known["seen"].values() if x["same"] < gone_after(x["answer"]) and can_lead(x["answer"])
             and not comes_first(name, order, x["answer"])]
    if me.get("leading") and answering(me):
        return not any(x.get("steady", 0) >= gone_after(x["answer"]) for x in ahead) \
            and all(comes_first(name, order, a) for a in rivals)
    # one that never answered is waited for as long as one that stopped: it may only not have started yet
    options, there = (board().get("runs_on") or {}).get("options") or {}, {x["answer"]["name"] for x in known["seen"].values()}
    return not rivals and not ahead and all(known["absent"].get(n, 0) >= NO_ANSWER_CHECKS for n in order[:order.index(name)]
                                            if n in options and n not in there)


def settle_parent(me, known, watching, restarted):
    """machine_check under its lock. Changes me and known; RuntimeError when GitHub cannot be asked."""
    name, lines = me["name"], []
    search = restarted or not known["parents"]
    if not search and settling(known):
        with contextlib.suppress(RuntimeError):  # the one it knows goes on
            machine_issue(known, search=True)
    lines += read_settings(known, search=search)
    if me.get("issue") != known.get("issue"):  # another one, or not known which: its answer goes there
        me.update(issue=known.get("issue"), comment=None, published={})
    answers = read_answers(known)
    if (answers.get(me["id"]) or {}).get("beat", 0) > int(me.get("beat") or 0):
        # someone else writes this machine's answer: its files were copied to another machine, the id with them. A new
        # id makes them two machines with one name, which same_name stops
        import uuid
        me.update(id=uuid.uuid4().hex, beat=0, beat_at=0, parent=False, handed=False, published={}, comment=None)
    note_answers(known, answers, me, count=watching)
    own = answers.get(me["id"]) or {}
    me["comment"] = own.get("comment") or me.get("comment")
    if me.get("leading") and own.get("leading") is not True:  # someone removed its comment: nobody sees its claim
        me["leading"] = False
    rivals = claimers(known)
    why = ""
    if same_name(known):  # it does not answer either: the one that was there first goes on
        why = f"another machine is named {name} too ([machine] name in {home(CONFIG)}); give each its own name. After " \
              f"{home(MACHINE)} was removed, it is this machine's own earlier answer: wait {gone_after(same_name(known))} checks"
    elif not board().get("runs_on") and (set(known["parents"]) - {name} or others(known)):
        why = f'several machines share this board, but the Project has no single-select field "{MACHINE_FIELD}": add ' \
              "it, with one option per machine"
    if why:
        me.update(parent=False, handed=False)
        return why, lines
    # whether it has been the parent all along: whoever claims it meanwhile sees that, and waits
    went_on = me.get("parent") is True and bool(me.get("leading")) and answering(me)
    leads = should_lead(me, known, rivals)
    if went_on and not leads:
        if until := hand_over(me, known):
            leads = True
            lines.append(f"machine: {name} goes on as the parent until {until}")
        else:
            lines.append(f"machine: {name} is not the parent any more (parents: {', '.join(known['parents'])})")
    if me.get("leading") and not went_on and not leads and not known["handover"]:
        # it was the last parent, before there were handovers: whoever leads now waits for one (take_handover)
        write_handover(me, known)
    if answer_due(me, known, leads):
        claimed = leads and bool(me.get("leading")) and answering(me)
        back = write_answer(me, known, leads)
        went_on = went_on and claimed and not back
        if leads and (back or not claimed):  # write, then read: of two that claim it at once, at least one sees the other
            note_answers(known, read_answers(known), me)
            rivals = claimers(known)
    me["parent"] = leads and (went_on or not rivals) and not same_name(known)
    if me["parent"]:
        if not went_on:
            lines.append(f"machine: {name} is the parent now")
            known["adopted"] = dict(known["chosen"])
        lines += take_handover(me, known, went_on and me.get("handed") is True)
    else:
        me["handed"] = False
        if rivals and read_queue():  # from an earlier time as the parent: the one there now has its own, from the column
            change_queue(lambda q: q.clear())
        if leads:
            lines.append(f"machine: {rivals[0]['name']} says that it is the parent too; {name} waits until it has stepped down")
    lines += nobody_leads(me, known, leads, rivals, restarted)
    parent = rivals[0] if rivals else None
    if parent and not me["parent"] and parent.get("protocol") != PROTOCOL:
        why = f"{parent['name']}, the parent, runs a task-hub that reads the cards differently (protocol " \
              f"{parent.get('protocol')}, here {PROTOCOL}): `task update` on both"
    return why, lines


def nobody_leads(me, known, leads, rivals, again):
    """Why nobody is the parent, once while it stays so (again: once more): nobody merges, runs the triggers or gives
    cards away then."""
    name, order, said = me["name"], known["parents"], ""
    if not leads and not rivals and not any(can_lead(a) and a["name"] in order for a in others(known)):
        there = {x["answer"]["name"] for x in known["seen"].values()}
        missing = [n for n in order if n != name and n not in there]
        said = f"error: machine: nobody is the parent: {', '.join(order)} {'does' if len(order) == 1 else 'do'} not answer; " \
               f"start `task watch` there, or put another machine first (`task machine parent {name}`)" if name not in order \
            else f"note: machine: nobody is the parent yet: {', '.join(missing)} never answered; {name} takes its place " \
                 f"after {NO_ANSWER_CHECKS} checks without it" if missing else ""
    before, known["parent_said"] = known.get("parent_said"), said
    return [said] if said and (again or said != before) else []


def parent_name(known):
    """The machine that is the parent, as far as this one knows; "" when nobody is."""
    return machine_config()["name"] if leading() else next((a["name"] for a in claimers(known)), "")


def parent_jobs():
    """What this machine's config asks for that only the parent does, as names of the config."""
    c = config()
    return [name for name, there in (("[triggers]", c.has_section("triggers") and any(v.strip() for v in c["triggers"].values())),
                                     ("[merge] queue", c["merge"].get("queue", "").strip().lower() == "on"),
                                     ("[autopilot]", bool(autopilot_repos())),
                                     ("[digest]", bool(c["digest"].get("at", "").strip()))) if there]


def parent_lines():
    """`task list`: what waits because of who the parent is, from what this machine last read. A job that only another
    machine's config has goes on once that one is the parent; and nothing is merged while the handover does not read."""
    if not machine_config():
        return []
    known, name = known_machines(), machine_config()["name"]
    lines = [f"error: machine: nothing is merged and no trigger runs: {known['handover']['error']}"] \
        if known["handover"].get("error") and leading() and not handed() else []
    jobs = {name: parent_jobs()}
    for a in (x["answer"] for x in known["seen"].values()):
        if isinstance(a.get("jobs"), list) and a["name"] in known["parents"]:
            jobs[a["name"]] = [j for j in a["jobs"] if isinstance(j, str)]
    parent = parent_name(known)
    for job in dict.fromkeys(j for n in sorted(jobs) for j in jobs[n] if parent in jobs and j not in jobs[parent]):
        who = [n for n in jobs if job in jobs[n]]
        lines.append(f"machine: {job} waits: only the parent does it, and that is {parent} now; it is set on {', '.join(who)}")
    return lines


# ---------- several machines: what the parent leaves for the next one ----------

HANDOVER_MAX = COMMENT_MAX  # characters of its JSON; GitHub takes GITHUB_MAX in a comment
HANDOVER_PARTS = {"name": str, "id": str, "n": int, "chosen": dict, "taken": list, "paused": dict, "watch": list,
                  "triggers": list, "decided": dict, "left": list, "digest": str}
PAUSED_KEYS = ("id", "repo", "base", "sha", "pr", "revert", "since", "reason")
WATCH_KEYS = ("id", "repo", "pr", "base", "sha", "since", "rerun_at", "no_runner")


def misread(data):
    """The parts of a handover that are not as handover_data makes them; [] when the next parent can go on from it."""
    texts = lambda x: isinstance(x, list) and all(isinstance(i, str) for i in x)

    def row(x, *needs):  # a merge that is watched, or a paused queue
        return isinstance(x, dict) and all(isinstance(v, dict if k == "no_runner" else str) for k, v in x.items()) \
            and all(x.get(k) for k in needs) and x["id"].isdigit() and re.fullmatch(r"[\w.-]+/[\w.-]+", x["repo"])
    return [k for k, kind in HANDOVER_PARTS.items() if not isinstance(data.get(k), kind)] or [
        k for k in ("taken", "triggers", "left") if not texts(data[k])] or [
        k for k in ("chosen", "decided") if not all(map(texts, data[k].values()))] or [
        k for k, there in (("paused", all(row(x, "id", "repo") for x in data["paused"].values())),
                           # sha is "" until GitHub names the merge commit (watch_merge): watch_step asks for it
                           ("watch", all(row(x, "id", "repo", "pr", "base") and "sha" in x for x in data["watch"]))) if not there]


def read_handover(comments):
    """The handover among the machines' Issue's comments: {comment: its id, data, error: why it does not read}, {} when
    there is none yet. One that does not read is never passed over for another: it may be the newer one."""
    found = []
    for c in comments:
        try:
            m = re.search(r"```json\s*(\{.*\})\s*```", c["body"], re.S)
            data = json.loads(m[1]) if m else {}
            if bad := misread(data):
                raise ValueError(f"no {', '.join(bad)} in it")
        except ValueError as e:
            return {"comment": c.get("id"), "data": {}, "error": f"what the last parent left (a comment on the machines' "
                                                                 f"Issue) does not read: {e}"}
        found.append({"comment": c.get("id"), "data": data, "error": ""})
    return max(found, key=lambda x: (x["data"]["n"], x["comment"] or 0), default={})


def cached_statuses():
    """{card: Status} of the open cards as this machine last read the board; {} when it did not."""
    data = read_json(BOARD_CACHE)
    items = data.get("items") if data.get("key") == list(board_config()) and isinstance(data.get("items"), list) else []
    return {str(i["content"]["number"]): canonical((i.get("status") or {}).get("name") or "") for i in items
            if readable_item(i) and (i.get("content") or {}).get("number")}


def autopilot_decided():
    """{card: [commits]}: the reviewed commits whose merge was decided here: [autopilot] or a person queued it (and may have
    taken it out again), or [autopilot] left it to the person. By commit, since two machines' clocks are never compared."""
    commit, found = {}, {}
    for e in all_events():
        if e["event"] == IN_REVIEW and e.get("sha"):
            commit[e.get("id")] = e["sha"]
        elif e["event"] == "queued" or e["event"] == "autopilot" and e.get("action") in ("merge", "skip"):
            if (sha := commit.get(e.get("id"))) and sha not in found.setdefault(e["id"], []):
                found[e["id"]].append(sha)
    return {i: shas for i, shas in found.items() if shas}


def handover_data(me, known, statuses):
    """What the next parent needs of this one, without its number: {chosen, taken: as in known_machines; paused, watch: as in
    MERGE_QUEUE, not its queue, which the wait for merge column has; triggers: the keys of TRIGGERS, the oldest first;
    decided: autopilot_decided; left: the open cards that ever left Backlog; digest: the day of the last one}. Only
    the keys named above: no secret, no path, no Goal and no title. statuses: {card: Status} of the open cards."""
    merge = read_merge_state()
    said = lambda text: clip(without_secrets(str(text)).replace(str(Path.home()), "~"), 500)
    decided = {i: list(shas) for i, shas in known["decided"].items()}
    for i, shas in autopilot_decided().items():
        decided[i] = [*decided.get(i, []), *(x for x in shas if x not in decided.get(i, []))]
    is_in = lambda i, *where: not statuses or statuses.get(i) in (where or statuses.values())
    moved = {i for i, status in statuses.items() if status and status != BACKLOG}  # back in Backlog, it is the person's
    sent = read_json(DIGEST_SENT).get("sent")
    seen = read_json(TRIGGERS).get("seen")
    return {"name": me["name"], "id": me["id"], "chosen": known["chosen"], "taken": known["taken"],
            "paused": {repo: {k: said(p[k]) if k == "reason" else p[k] for k in PAUSED_KEYS if k in p}
                       for repo, p in ((repo, {"repo": repo, **p}) for repo, p in merge["paused"].items())},
            "watch": [{k: w[k] for k in WATCH_KEYS if k in w} for w in merge["watch"]],
            "triggers": list(seen) if isinstance(seen, dict) else [],
            "decided": {i: shas for i, shas in decided.items() if is_in(i, IN_REVIEW, WAIT_FOR_MERGE)},
            "left": sorted(i for i in {*left_backlog(), *known["left"], *moved} if i and is_in(i)),
            "digest": sent if isinstance(sent, str) else ""}


def open_issues(repo):
    """The numbers of repo's open Issues; none when the repo is not there any more."""
    found, page = set(), 1
    try:
        while True:
            got = gh_json("api", f"repos/{repo}/issues?state=open&per_page=100&page={page}")
            found |= {i["number"] for i in got}
            if len(got) < 100:
                return found
            page += 1
    except RuntimeError as e:
        if re.search(r"\b(404|410)\b|Not Found", str(e)):
            return set()
        raise


def fit_handover(data, known):
    """data, short enough for a comment: what the triggers made longest ago goes first. An `issue:` key goes last, and only
    once its Issue is closed: while it is open, its card would be made a second time (known["closed"]: those seen closed)."""
    left = len(json.dumps(data)) - HANDOVER_MAX
    keys, closed = data["triggers"], set(known.get("closed") or [])

    def drop(key):
        nonlocal left
        left -= len(json.dumps(key)) + 2
        gone.add(key)
    gone = set()
    for kind in ("every:", "ci:"):  # a past period never comes again; a run may still be its workflow's last one
        for key in keys:
            if left > 0 and key.startswith(kind):
                drop(key)
    issues = {k: m[1] for k in keys if (m := re.fullmatch(r"issue:([\w.-]+/[\w.-]+)#\d+", k))}
    for repo in ("", *dict.fromkeys(issues.values())):  # first those already seen closed: asked for once
        if repo and left > 0:
            there = open_issues(repo)
            closed |= {k for k, r in issues.items() if r == repo and int(k.rpartition("#")[2]) not in there}
        for key in issues:
            if left > 0 and key in closed and key not in gone:
                drop(key)
    known["closed"] = sorted(closed & gone)
    if left > 0:
        raise RuntimeError("what the next parent needs is too long for a comment")
    return {**data, "triggers": [k for k in keys if k not in gone]}


def write_handover(me, known, statuses=None):
    """Write what the next parent needs on the machines' Issue, when it changed. The caller holds MACHINE_LOCK, is the
    parent, and has just read what was there (known["handover"]). RuntimeError, and what was there stays, when the next
    parent could not read it."""
    last = known["handover"]
    data = fit_handover(handover_data(me, known, cached_statuses() if statuses is None else statuses), known)
    known["left"] = data["left"]  # also what only the board said: this machine has no event of it
    before = last.get("data") or {}
    if {k: v for k, v in before.items() if k != "n"} == data:
        return
    data["n"] = int(before.get("n") or 0) + 1
    if bad := misread(data):  # a file of this machine is broken
        raise RuntimeError(f"the next parent could not read it: no {', '.join(bad)} in it, from the files in {home(STATE)}")
    body = f"{HANDOVER_MARK}\nWhat the next parent needs to go on. The parent rewrites it; please leave it as it is.\n\n" \
           f"```json\n{json.dumps(data)}\n```"
    where = f"repos/{known['repo']}/issues"
    made = gh_json("api", f"{where}/comments/{last['comment']}", "-X", "PATCH", "-f", f"body={body}") if last.get("comment") \
        else gh_json("api", f"{where}/{machine_issue(known)}/comments", "-X", "POST", "-f", f"body={body}")
    known["handover"] = {"comment": made["id"], "data": data, "error": ""}


def share_handover(statuses=None):
    """The parent's, after it changed something the next one needs: write it now (write_handover). Never raises; the
    next check writes what did not get there. Returns the lines about it."""
    if not machine_config() or not handed():
        return []
    try:
        with file_lock(MACHINE_LOCK, wait=True) as held:
            if held and handed():  # it may have stepped down while this waited
                known = known_machines()
                write_handover(own_machine(), known, statuses)
                write_cache(MACHINES, json.dumps(known, indent=1))
    except (RuntimeError, OSError) as e:
        return [f"error: machine: what the next parent needs could not be written: {e}; trying again at the next check"]
    return []


def hand_over(me, known):
    """This machine stops being the parent: first by its own record, so that no task-hub here changes anything more, then
    what the next one needs goes to GitHub. Its answer says so after this. Returns "", or until when it goes on:
    nothing that only the parent does is cut short, and nobody else begins before its answer says so."""
    if fixes := [r["id"] for r in own_runs() if r["stage"] == "conflict-fix"]:
        return f"its conflict fix of task {', '.join(fixes)} has ended"
    with file_lock(MERGE_WORK_LOCK) as merges, file_lock(ASSIGN_LOCK) as assigns, file_lock(TRIGGERS_LOCK) as triggers:
        if not (merges and assigns and triggers):
            return "another task-hub on this machine has done its part"
        had = me.get("handed") is True
        me.update(parent=False, handed=False)
        save_machine(me)
        try:
            if had or not known["handover"]:  # else what is there is another machine's, or does not read
                write_handover(me, known)
        except (RuntimeError, OSError) as e:
            me.update(parent=True, handed=had)
            save_machine(me)
            return f"what the next one needs is written ({e})"
        change_queue(lambda q: q.clear())  # a test of it on this machine stops with it (local_ci_wanted)
    return ""


def take_handover(me, known, went_on):
    """This machine is the parent: see that its files say what the parent before it knew, then that the handover is its
    own, and only then let it merge and run the triggers (me["handed"]). Its own handover: nobody was the parent since, so
    its files are right. Another machine's: its files are from an earlier time, and are replaced, never added to. None
    yet: this machine is the first one, and its files are what there is. One that does not read: a person has to look.
    went_on: it was the parent with the right files all along, whatever the comment says now. Returns the lines."""
    last = known["handover"]
    theirs = not last or last.get("error") or last["data"]["id"] != me["id"]
    if went_on and not theirs:
        return []
    lines, where = [], f"https://github.com/{known['repo']}/issues/{known.get('issue')}"
    bad, fix = last.get("error"), "Correct that comment, or delete it: then {0} goes on from its own records"
    old = [x["answer"]["name"] for x in known["seen"].values() if x["answer"].get("leading") is True
           and x["answer"].get("protocol") != PROTOCOL]
    if not last and old:
        bad = f"{old[0]}, the last parent, left nothing: its task-hub is of another version"
        fix = f"`task update` and `task watch` there: then it leaves what it knows. If {old[0]} is gone for good, delete its " \
              "comment: then {0} goes on from its own records"
    if bad and not went_on:
        me["handed"] = False
        why = f"{bad}. {me['name']}, the parent now, gives cards to machines, but merges nothing and runs no " \
              f"trigger. {fix.format(me['name'])} ({where})"
        if known.get("handover_told") != bad:
            known["handover_told"] = bad
            notify({"event": "handover", "reason": why})
        return [f"error: machine: {why}"]
    known["handover_told"] = ""
    try:
        if last and not went_on and theirs:
            adopt(last["data"], known)
            lines.append(f"machine: {me['name']} goes on from what {last['data']['name']} left")
        write_handover(me, known)
    except (RuntimeError, OSError) as e:
        me["handed"] = went_on
        return [f"error: machine: {me['name']} merges nothing and runs no trigger yet: {e}"]
    me["handed"] = True
    return lines


def adopt(data, known):
    """Put what another parent left in place of what this machine's files say."""
    titles = {i: e.get("title", "") for i, e in newest_status_events().items()}
    began = now()  # by this machine's clock: how long a merge's CI may take is counted anew
    watch = [{**w, "title": titles.get(w["id"], ""), "since": began, **({"rerun_at": began} if w.get("rerun_at") else {})}
             for w in data["watch"]]
    change_merge_state(lambda state: state.update(queue=[], watch=watch, paused=dict(data["paused"])))
    with file_lock(TRIGGERS_LOCK) as held:
        if not held:  # not waited for: it may be waiting for MACHINE_LOCK, which is held here
            raise RuntimeError("another task-hub on this machine runs the triggers")
        state = read_json(TRIGGERS)
        if data["triggers"] or state:
            seen = state.get("seen") if isinstance(state.get("seen"), dict) else {}
            state.update(seen={k: seen.get(k) or {"at": "", "issue": ""} for k in data["triggers"]}, checked_at=0)
            write_atomic(TRIGGERS, json.dumps(state))
    if data["digest"] or DIGEST_SENT.exists():
        write_atomic(DIGEST_SENT, json.dumps({"sent": data["digest"], "time": began}))
    # what this machine gave away since it is the parent stays its choice (it does that without these records)
    since = {i: names for i, names in known["chosen"].items() if known["adopted"].get(i) != names}
    known.update(chosen={**data["chosen"], **since}, adopted=dict(data["chosen"]),
                 taken=list(data["taken"]), decided=dict(data["decided"]), left=list(data["left"]),
                 waiting={}, gone_told={}, told=[])


# ---------- which machine takes a card: room, the parent's choice, machines that stopped answering ----------

def own_agents():
    """[machine] agents, else the names of [agents] whose program is on this machine's PATH."""
    named, found = machine_settings()["agents"], []
    for name, command in config()["agents"].items():
        with contextlib.suppress(ValueError):  # a quote left open: a start says so
            parts = shlex.split(command)
            if parts and parts[0] == "env":
                parts = parts[1:]
                while parts and re.fullmatch(r"\w+=.*", parts[0], re.S):
                    parts = parts[1:]
            if parts and shutil.which(parts[0]):
                found.append(name)
    return named or found


def prepared_repos():
    """{repo: ["env", "setup"]}: what this machine's config prepares in a worktree of each repo. Only the names."""
    c, found = config(), {}
    for kind in ("env", "setup"):
        for repo, value in c[kind].items() if c.has_section(kind) else ():
            if value.strip() and re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                found.setdefault(repo, []).append(kind)
    return found


def card_sizes():
    """How many MB a card is expected to take here: {repo in lower case: MB, "": any other}. [machine] card_mb, else the
    most of the repo's last CARD_RUNS runs on this machine, once there are CARD_MIN_RUNS of them (METRICS, watch_memory)."""
    if fixed := machine_settings()["card_mb"]:
        return {"": fixed}
    used = {}
    for r in jsonl(METRICS):
        if isinstance(r.get("mem_mb"), int) and r.get("blocked_by") not in AGENT_NEVER_RAN:
            used.setdefault(str(r.get("repo") or "").lower(), []).append(r["mem_mb"])
    return {"": CARD_MB, **{repo: max(mb[-CARD_RUNS:]) for repo, mb in used.items() if repo and len(mb) >= CARD_MIN_RUNS}}


def size_of(t, sizes):
    mb = sizes.get((t.get("repo") or "").lower(), sizes.get("")) if isinstance(sizes, dict) else None
    return mb if isinstance(mb, (int, float)) else CARD_MB


def free_memory(text, mac):
    """MB a new process can have, from what `memory_pressure -Q` (mac) or /proc/meminfo says; None when it does not."""
    if mac:
        total, free = re.search(r"system has (\d+)", text), re.search(r"free percentage:\s*(\d+)%", text)
        return int(total[1]) * int(free[1]) // 100 // 1024 ** 2 if total and free else None
    free = re.search(r"(?m)^MemAvailable:\s*(\d+) kB", text)
    return int(free[1]) // 1024 if free else None


def measured_room():
    """This machine's room now: {mem_mb: free memory, load: the load of the last 5 minutes per core}; {} where there is
    no way to measure it (Windows); {failed: why} where there is one, but it did not work just now: memory may be so
    short that the command hangs or cannot start, so that is no room (no_measure). TASK_ROOM ("16000 0.2", "none 0",
    "failed 0") sets it, for the tests."""
    if given := os.environ.get("TASK_ROOM"):
        mb, load = given.split()
        return {} if mb == "none" else {"failed": "TASK_ROOM"} if mb == "failed" else {"mem_mb": int(mb), "load": float(load)}
    if _room_failed and 0 <= time.monotonic() - _room_failed[0] < ROOM_AGAIN_SECONDS:  # else 10 seconds for each Ready card
        return {"failed": _room_failed[1]}
    _room_failed.clear()
    mac, why = sys.platform == "darwin", ""
    try:
        if mac:
            r = run("memory_pressure", "-Q", timeout=10)
            text, why = r.stdout, f"memory_pressure ended with exit code {r.returncode}" if r.returncode else ""
        else:
            text = Path("/proc/meminfo").read_text()
        free = free_memory(text, mac)
        if free is None and not mac and "MemTotal:" in text:  # a kernel that never says it (WSL 1)
            return {}
        if free is None and not why:
            why = f"{'memory_pressure' if mac else '/proc/meminfo'} says nothing that task-hub can read"
    except (FileNotFoundError, PermissionError):
        return {}
    except (OSError, RuntimeError) as e:  # timed out, or no memory left to start it
        why = clip(str(e), 200)
    if why:
        _room_failed[:] = [time.monotonic(), why]
        return {"failed": why}
    try:
        load = os.getloadavg()[1]
    except (OSError, AttributeError):
        return {}
    return {"mem_mb": free, "load": round(load / (os.cpu_count() or 1), 2)}


_room_failed = []  # [when, why] of the last measurement in this process that did not work


def no_measure(room):
    """Why the room of a machine's answer (or of this machine) counts as too little without a number: its memory could
    not be measured just now. "" when it was, and where there is no way to."""
    return f"its memory could not be measured ({clip(str(room['failed']), 200)})" if room.get("failed") else ""


def own_room():
    """measured_room() less what the runs that began just now will still take: their memory does not show yet, and
    several cards that start in one check would each find the same room."""
    room = measured_room()
    if "mem_mb" in room:
        sizes = card_sizes()
        for r in own_runs():
            saved = load_run(r["id"])
            began = max(saved.get("resumed_at") or "", saved.get("started") or "")
            if r["stage"] in RESUME_STAGES and began and seconds_since(began) < ROOM_SECONDS:
                room["mem_mb"] -= size_of(saved, sizes)
        room["mem_mb"] = max(room["mem_mb"], 0)
    return room


def about_machine(me):
    """What this machine's answer says for the parent's choice, but for its room, which changes all the time."""
    m = machine_settings()
    return {"no_answer": m["no_answer"], "parallel": 0 if me.get("stopped") else parallel(strict=False),
            "stopped": bool(me.get("stopped")), "jobs": parent_jobs(),
            "agent": config()["runner"]["agent"].strip().lower(),
            "agents": own_agents(), "repos": m["repos"], "prepared": prepared_repos(),
            "share": any(v.strip() for v in config()["share"].values()), "ntfy": ntfy_target() is not None,
            "card_mb": card_sizes(), "version": VERSION,
            "limits": {a: until.isoformat() for a, until in agent_limits().items()} if limit_resume() else {},
            "short": sorted(me.get("short") or {})}


def candidates(known):
    """The machines a card can go to now, as their answers say: this one, measured now, and the others that answer and
    read cards as this one does."""
    return [{**about_machine({}), "name": machine_config()["name"], "room": own_room(), "runs": own_runs()},
            *(a for a in others(known) if a.get("protocol") == PROTOCOL)]


def runs_there(t, a):
    return (t.get("runs_on") or "").lower() == a["name"]


def takes_slot(t):
    return t["status"] == IN_PROGRESS or t["status"] == READY and not t["waits_for"]


def cannot_take(a, t, known, link=""):
    """Why the machine of answer a must not get the card, however much room it has; "" when it may. link: the team's
    Issue the card is shared with."""
    listed = lambda key: a.get(key) if isinstance(a.get(key), list) else []
    repo, agent = (t.get("repo") or "").lower(), (t.get("agent") or a.get("agent") or "").lower()
    if a["name"] in known["paused"]:
        return "paused"
    if listed("repos") and repo not in listed("repos"):
        return f"{repo} is not in its repos"
    if agent not in listed("agents"):
        return f"no agent {agent}"
    shared, own = shared_limits(known), answer_limits(a)
    if agent in shared or agent in own:  # on the same account one machine's limit is every machine's
        until, on = shared.get(agent) or (own[agent], "")
        return f"{limit_of(agent, on)} until {shown_time(until)}"
    # what any machine prepares for the repo, one that does not answer now too: without it the run fails halfway
    kinds = lambda x: set(((x.get("prepared") if isinstance(x.get("prepared"), dict) else {}).get(repo)) or [])
    seen = [about_machine({}), *(x["answer"] for x in known["seen"].values())]
    if missing := set().union(*map(kinds, seen)) - kinds(a):
        has = sorted({x.get("name") or machine_config()["name"] for x in seen if kinds(x) & missing})
        return f"no {' or '.join(f'[{k}]' for k in sorted(missing))} for {repo}, which {', '.join(has)} has"
    if link and not a.get("share") and any(x.get("share") for x in seen):
        return "no [share] for its team's copy"
    return ""


def free_slot(a, t, board_):
    """Whether the machine has a slot for the card: its parallel less the cards it runs or is about to start."""
    n = a.get("parallel") if isinstance(a.get("parallel"), int) else 0
    return n > sum(takes_slot(x) and runs_there(x, a) for x in board_ if x["id"] != t["id"])


def room_after(a, t, board_):
    """MB left on the machine for the card: its room less its cards that its answer does not name yet (it is up to
    BEAT_SECONDS old). None when it cannot measure it."""
    room = a.get("room") if isinstance(a.get("room"), dict) else {}
    if not isinstance(room.get("mem_mb"), (int, float)):
        return None
    said = {str(r["id"]) for r in a["runs"]}
    return room["mem_mb"] - sum(size_of(x, a.get("card_mb")) for x in board_ if takes_slot(x) and runs_there(x, a)
                                and x["id"] != t["id"] and x["id"] not in said)


def too_little(left, load, need):
    """Why that is no room for a card, or "" when it is."""
    return f"{max(int(left), 0)} MB of memory free, a card takes {need}" if left < need else \
        f"its CPU is busy, load {load} per core" if isinstance(load, (int, float)) and load > 1 else ""


def no_room(a, t, board_):
    """Why the card has too little room on the machine, or "" when it has enough or there is no way to measure it there."""
    if why := no_measure(a["room"] if isinstance(a.get("room"), dict) else {}):
        return why
    if t["id"] in (a.get("short") if isinstance(a.get("short"), list) else []):
        return "it says it has too little room"
    left = room_after(a, t, board_)
    return "" if left is None else too_little(left, a["room"].get("load"), size_of(t, a.get("card_mb")))


def assign(board_, errors):
    """The parent gives each Ready card that waits for nothing to a machine: writes its name into Runs on. A card with a
    name on it that the parent did not write is a person's choice and stays. One the parent gave away moves on only
    when that machine cannot take it any more. Among the machines that can take it now: the one that had it before,
    else the one with the most room. A card nobody can take stays Ready, with why in its waits_for.
    When no machine has room and none runs anything, one card goes to the one with the most: other programs may be all
    that takes the memory. Changes the cards of board_; returns the lines for the output."""
    if not several_machines() or not leading():
        return []
    with file_lock(ASSIGN_LOCK) as held:
        return choose_machines(board_, errors) if held else []


def choose_machines(board_, errors):
    known, lines, waiting = known_machines(), [], {}
    machines, order = candidates(known), {n: i for i, n in enumerate(known["parents"])}
    cards = {t["id"]: t for t in board_}
    chosen = {}
    for i, names in known["chosen"].items():
        on = (cards[i].get("runs_on") or names[-1]).lower() if i in cards else ""
        if on and on not in names:  # a person's choice, or another task-hub here gave it away since the board was read
            try:
                cards[i]["runs_on"] = card_now(cards[i]).get("runs_on", cards[i]["runs_on"])
            except RuntimeError as e:
                errors.append({"id": i, "error": f"{MACHINE_FIELD}: {e}"})
                chosen[i] = [*names, on]  # nobody can tell now: the next check does
                continue
            on = (cards[i]["runs_on"] or names[-1]).lower()
        if on in names:
            chosen[i] = names
        else:  # chosen by a person, or the card left the open columns
            note_choice(i, [])
    shares = any(x.get("share") for x in [*machines, *(x["answer"] for x in known["seen"].values())])
    for t in sorted((t for t in board_ if t["status"] == READY), key=lambda t: int(t["id"])):
        on = (t["runs_on"] or "").lower()
        if t["waits_for"] and t["waits_for"] != t.get("limit_wait"):
            continue
        if on and on not in chosen.get(t["id"], []):  # a person's choice
            if on in known["paused"] or gone_for(on, known) is not None:
                waiting[t["id"]] = t["waits_for"] = f"{on}, which is paused" if on in known["paused"] else \
                    f"{on}, which does not answer"
            continue
        try:
            link = issue(t)["link"] if shares else ""  # asked only when some machine has a [share]
            why = {a["name"]: cannot_take(a, t, known, link) for a in machines}
            able = [a for a in machines if not why[a["name"]]]
            stays = on in {a["name"] for a in able}  # it starts there once it has a slot and room
            for a in able:
                why[a["name"]] = "" if free_slot(a, t, board_) else f"all {a.get('parallel') or 0} slots busy"
            able = [a for a in able if not why[a["name"]]]
            for a in able:
                why[a["name"]] = no_room(a, t, board_)
            fit = [a for a in able if not why[a["name"]]]
            if not fit and able and not any(a["runs"] or any(takes_slot(x) and runs_there(x, a) for x in board_
                                                             if x["id"] != t["id"]) for a in machines):
                fit = able
            before = on or chosen.get(t["id"], [""])[-1] or (machine_config()["name"] if t.get("branch") else "")
            if not fit:
                gone = [f"{x['answer']['name']}: does not answer" for x in known["seen"].values()
                        if gone_for(x["answer"]["name"], known) is not None]
                if not stays:
                    waiting[t["id"]] = t["waits_for"] = "a machine (" + "; ".join(
                        [f"{n}: {w}" for n, w in why.items()] + gone) + ")"
                continue
            left = {a["name"]: room_after(a, t, board_) for a in fit}  # None, not to be measured, comes last
            to = before if before in left else min(left, key=lambda n: (
                left[n] is None, -(left[n] or 0), order.get(n, len(order)), n))
            if to == on:
                continue
            card = card_now(t)
            if card.get("status") != READY or (card.get("runs_on") or "").lower() != on:
                # a person moved it, or chose a machine, since the board was read
                lines.append(f"skipped: task {t['id']} " + (f"runs on {card['runs_on']} now" if card and card["runs_on"] else
                                                            f"is {card['status']} now" if card else "is off the board"))
                continue
            must_lead()
            # first: a name on the card that is not in it would count as a person's
            if not note_choice(t["id"], [on, to] if on else [to], was=on):
                continue  # a person chose the machine it is on just now (forget_choice)
            set_runs_on(t, to)
            note_choice(t["id"], [to], was=to)
        except RuntimeError as e:  # the next check tries again
            errors.append({"id": t["id"], "error": f"{MACHINE_FIELD}: {e}"})
            continue
        t["waits_for"] = ""
        lines.append(f"machine: task {t['id']} goes to {to}"
                     + (f"; {on}: {why.get(on) or 'does not answer'}" if on else ""))
    if waiting != known["waiting"]:
        keep_known(waiting=waiting)
    return lines


def forget_choice(t):
    """A person chose the card's machine here: from now on the parent does not move it, even when it had chosen the
    same one."""
    if machine_config():
        note_choice(t["id"], [])


def short_here(t, board_, short):
    """Just before a card starts here: why this machine has too little room for it now, or "" to start it. One that
    runs nothing starts one card all the same, so a card never waits for ever for a machine whose memory other
    programs took; but while another machine seems to have room, the parent first gets SETTLE_SECONDS to move the card
    there. short: {id: since when} of the last check."""
    a = {**about_machine({}), "name": machine_config()["name"], "room": own_room(), "runs": own_runs()}
    left = a["room"].get("mem_mb")
    why = no_measure(a["room"]) or (
        "" if left is None else too_little(left, a["room"].get("load"), size_of(t, a["card_mb"])))
    if not why or a["runs"] or any(x["status"] == IN_PROGRESS and ours(x) for x in board_):
        return why
    known, since = known_machines(), short.get(t["id"])
    elsewhere = not leading() and any(  # the parent itself would have moved it just now (assign)
        not cannot_take(x, t, known) and free_slot(x, t, board_) and not no_room(x, t, board_)
        for x in others(known) if x.get("protocol") == PROTOCOL)
    waited = isinstance(since, (int, float)) and since <= time.time() and time.time() - since >= SETTLE_SECONDS
    return why if elsewhere and not waited else ""


def note_short(short):
    """Keep which Ready cards this machine has no room for (short_here), and say it at once when there is a new one: the
    parent moves those it chose this machine for."""
    with file_lock(MACHINE_LOCK, wait=True):
        me = own_machine()
        before = me.get("short") or {}
        if before == short:
            return
        save_machine({**me, "short": short})
    if set(short) - set(before) and not leading():
        tell_machines()


def mind_gone(open_, changed):
    """The parent's part for the cards whose machine stopped answering. Ready: one the parent gave it moves on by
    itself (assign); a person's choice is only told, once. In progress: told once, since the run may well go on there;
    with a time in the shared settings (take_over), given to another machine after that, once per card. Returns lines."""
    if not several_machines() or not leading():
        return []
    known, me, lines = known_machines(), machine_config()["name"], []
    told, taken = {}, [i for i in known["taken"] if i in {t["id"] for t in open_}]
    for t in open_:
        on = (t.get("runs_on") or "").lower()
        if not on or t["status"] not in (READY, IN_PROGRESS) or t["running"] or (n := gone_for(on, known)) is None \
                or still_on(t["id"]):  # a slip of a hand: the machine that runs it puts its name back
            continue
        given = t["status"] == READY and on in known["chosen"].get(t["id"], [])
        if given and not known["waiting"].get(t["id"]):  # assign moves it, or finds that no machine can take it
            continue
        silent = next((gone_after(x["answer"]) for x in known["seen"].values() if x["answer"]["name"] == on), NO_ANSWER_CHECKS)
        if t["status"] == IN_PROGRESS and known["take_over"] and n >= known["take_over"] and t["id"] not in taken and handed():
            back = still_on(t["id"], ask_machines())  # read again: this check may have taken long
            card = card_now(t)
            if back or gone_for(on, known_machines()) is None or card.get("status") != IN_PROGRESS \
                    or (card.get("runs_on") or "").lower() != on:
                continue
            must_lead()
            taken.append(t["id"])
            keep_known(taken=taken)  # first: once per card, whatever fails after it
            share_handover()
            set_runs_on(t, "")
            set_status(t, READY, reason=f"{on} has not answered for {silent + n} min; another machine takes it over")
            changed.append({"id": t["id"], "title": t["title"], "now": READY})
            lines.append(f"machine: task {t['id']} is taken over from {on}, which has not answered for {silent + n} min")
            continue
        told[t["id"]] = on
        if known["gone_told"].get(t["id"]) == on:
            continue
        there = f"`task start {t['id']} --machine {me}`"
        reason = f"{on} has not answered for {silent} min while running it. It goes on when {on} is back; to run it here " \
                 f"instead: {there}" + (
                     "" if not known["take_over"] else
                     ". It was taken over once already, so this is yours to decide" if t["id"] in taken else
                     f". Taken over by itself after {period(known['take_over'])} more") \
            if t["status"] == IN_PROGRESS else \
            f"{on} has not answered for {silent} min, and it waits for {known['waiting'][t['id']]}. It starts once one of " \
            f"them can take it" if given else \
            f"{on}, chosen for it, has not answered for {silent} min. It starts when {on} is back; to run it here " \
            f"instead: {there}"
        emit(t, "runs on", reason=reason)
        lines.append(f"machine: task {t['id']}: {reason}")
    if told != known["gone_told"] or taken != known["taken"]:
        keep_known(gone_told=told, taken=taken)
    return lines


def give_way(t):
    """The run of a card that is another machine's now stops here: this machine had been silent, or the other one began
    the card already. SIGTERM, not `task stop`'s SIGINT: the run ends without pushing or reporting. Its worktree stays,
    the Issue says where, once, and the run is over for good: never resumed. Returns its lines."""
    me, wt = machine_config()["name"], home(t.get("worktree") or "")
    if WINDOWS:  # nothing there ends a run in order: it keeps its work to itself at its end (take_own_card)
        return []
    with launch_lock(t["id"]) as held:
        saved = load_run(t["id"])
        if not held or not saved.get("pid") or saved.get("stage") not in WORKING_STAGES or not alive(saved):
            return []
        card = card_now(t)
        if not card or mine(card) or not card["runs_on"] and card["status"] != READY:
            return []  # it came back since the board was read
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(saved["pid"]), signal.SIGTERM)
        end = time.time() + 3 * AGENT_STOP_SECONDS
        while alive(saved) and time.time() < end:
            time.sleep(0.1)
        if alive(saved):
            return [f"error: machine: task {t['id']}: its run here (pid {saved['pid']}) does not stop; trying again at the next check"]
        saved = load_run(t["id"])
        stop_left_agent(saved)
        stop_left_commands(t, lambda _line: None)
        to = card["runs_on"] or "another machine"
        save_run({**saved, "stage": "", "limit_until": "", "held": "", "interrupted": f"the card went to {to}"})
    t.update(running=False, stage="", limit_until="", held="")
    reason = f"its run on {me} was stopped: the card went to {to} while {me} did not answer"
    emit(t, "runs on", reason=reason)
    with contextlib.suppress(RuntimeError):
        comment(t, f"{RUNS_ON_MARK}\n\n## {MACHINE_FIELD}\n\nThe run on {me} was stopped: the card went to {to} while {me} did "
                   f"not answer. It pushed nothing and did not move the card. What it did is kept in {wt} on {me}.")
    return [f"machine: task {t['id']}: {reason}; what it did is kept in {wt}"]


def gone_with(t):
    """The machine that runs the In progress card, when it stopped answering, so the card may be started elsewhere
    (`task start --machine`); "" otherwise. The others' answers are read from GitHub first."""
    if not machine_config() or t["status"] != IN_PROGRESS or not t["runs_on"] or ours(t) or still_on(t["id"], ask_machines()):
        return ""
    return t["runs_on"].lower() if gone_for(t["runs_on"].lower(), known_machines()) is not None else ""


def still_on(tid, machines=None, begun=False, claims=True):
    """`linux (review)` when another machine that answers says it works on the card, else ""; from what this machine
    last read, or from machines (ask_machines). begun: not when it only waits to (own_runs); claims=False: nor when it
    still finds out whether it may."""
    if not machine_config():
        return ""
    return next((f"{a['name']} ({r.get('stage') or 'starting'})" for a in (
        others(known_machines()) if machines is None else machines) for r in a["runs"]
                 if str(r["id"]) == str(tid) and not (begun and r.get("waits")) and (claims or not r.get("claims"))), "")


def ask_machines(write=False):
    """The other machines that answer, read from GitHub now. write: this machine's own answer first, with the cards it
    works on as its run records are now (NotWritten when it cannot be): write, then read."""
    with file_lock(MACHINE_LOCK, wait=True) as held:
        if not held:
            raise NotWritten("another task-hub on this machine is writing its answer")
        me, known = own_machine(), known_machines()
        if write:
            write_answer(me, known, still_claims(me))
        note_answers(known, read_answers(known), me)
        write_cache(MACHINES, json.dumps(known, indent=1))
        if same_name(known):
            raise RuntimeError(f"another machine is named {me['name']} too")
        return others(known)


def keep_answering():
    """After a check of `task watch` that a config which does not read stopped: this machine answers all the same, with no
    slot (stopped), so nobody gives it a card and nobody takes its runs over. The parent steps down when that lasts as long
    as a silence of its own may (silent_after): it does nothing of a parent meanwhile. Never raises."""
    with contextlib.suppress(RuntimeError, OSError, SystemExit):
        if machine_config():
            with file_lock(MACHINE_LOCK, wait=True) as held:
                if held:
                    me, known = own_machine(), known_machines()
                    since = me.get("stopped")
                    me["stopped"] = since if isinstance(since, (int, float)) and since > 1 else time.time()
                    save_machine(me)
                    leads = still_claims(me)
                    if leads and time.time() - me["stopped"] >= silent_after(me):
                        leads = bool(me.get("parent") and hand_over(me, known))  # what it says it waits for
                    if known["parents"] and answer_due(me, known, leads):
                        write_answer(me, known, leads)
                    write_cache(MACHINES, json.dumps(known, indent=1))


def tell_machines():
    """Write this machine's answer now, when a run or a conflict fix ended or gave way: the next machine to work on
    the card need not wait for the next check here. Never raises: that check writes it otherwise."""
    if machine_config():
        with contextlib.suppress(RuntimeError, OSError), file_lock(MACHINE_LOCK, wait=True) as held:
            if held:
                write_answer(me := own_machine(), known_machines(), still_claims(me))


class Elsewhere(Exception):
    """The card is not this machine's to start: it was moved, or given to another machine, since the board was read."""


def claim_run(t, back=""):
    """With several machines, just before a run of the card starts here: say so in this machine's answer, then read
    the card and the others' answers. Whoever else starts it does the same, so at least one of the two sees the other,
    whatever people change on the board meanwhile (multi-machine.md has the model). Returns "" to go on, or who still
    works on the card: then the run stays said here, and the next check asks again (go_on_held).
    Raises Elsewhere when the card is not this machine's any more, and NetTimeout when nobody can tell; no agent
    starts then. back: the Status the card had, to give it back where nobody else runs it; "" leaves the Status."""
    if not machine_config():
        return ""
    t["held"] = t.get("held") or "yes"
    save_run(t)
    try:
        machines = ask_machines(write=True)
        card = card_now(t)
    except NotWritten as e:  # the others do not know of it: as if it never began
        why = str(e)
        if back:
            try:
                set_status(t, back, reason=f"not started: {why}")
            except RuntimeError as x:  # still said here (held): the next check asks again
                raise NetTimeout(f"{why}; {x}") from None
        drop_start(t, new=bool(back))
        raise NetTimeout(why) from None
    except RuntimeError as e:
        if not back:
            drop_start(t, new=False)
        raise NetTimeout(f"cannot tell whether another machine works on it: {e}") from None
    on = still_on(t["id"], machines)
    why = not_here(card, READY, IN_PROGRESS)
    if not why:
        t["held"] = on
        if on:
            save_run(t) if back else drop_start(t, new=False)
        return on
    drop_start(t, new=bool(back))
    tell_machines()  # first: the machine it went to finds it free
    if back and card and card["status"] == IN_PROGRESS and not on:
        try:
            set_status(t, back, reason=f"it {why}: not started here")
        except RuntimeError as e:
            why += f" (it could not be put back to {back}: {e})"
    raise Elsewhere(why)


def drop_start(t, new):
    """The run that was about to start here does not. new: its start made its record anew. Then no `started` is left:
    alive() would take it for a run on its way (one that waited for a usage limit keeps it: it began long ago). The
    stage stays, so the next start here still passes on the comments this one read (never_ran)."""
    t["held"] = ""
    if new:
        close_display(t)
        t.update(resumed_at="", pid="", display="", workspace="", tab="", **({} if t.get("resume_stage") else {"started": ""}))
    save_run(t)


def claim_beside(t):
    """claim_run for what works on a card that is not In progress: the merge queue's conflict fix and the replanner.
    Returns why it must not begin, or "". Its record already names it (stage), so it is in this machine's answer; the
    card must not be about to run, nor another machine be on it. RuntimeError when nobody can tell."""
    if not machine_config():
        return ""
    on = still_on(t["id"], ask_machines(write=True))
    card = card_now(t) if t.get("item") else {}
    return f"{on} works on the card" if on else f"the card is {card['status']} again" \
        if card.get("status") in (READY, IN_PROGRESS) else ""


def gone_elsewhere(t):
    """Why a card whose start failed here must be left alone: another machine's now, or nobody can tell (the next check
    reads it). "" when it is still this machine's, and always with one machine."""
    if not machine_config():
        return ""
    try:
        card = card_now(t)
    except RuntimeError as e:
        return f"cannot tell whether it is still this machine's: {e}"
    return f"it runs on {card['runs_on'] or 'no machine'} now" if card and not mine(card) else ""


def go_on_held(t):
    """The run of an In progress card that another machine still worked on when it was to start here (claim_run): ask
    again, and start it now when that machine is done. Returns its lines."""
    with launch_lock(t["id"]) as lock:
        run_ = {**t, **load_run(t["id"])}
        if not lock or not run_.get("held"):
            return []  # another task-hub on this machine is starting it
        limit = bool(run_.get("resume_stage"))  # it was to go on after a usage limit
        if t["status"] != IN_PROGRESS or not limit and run_.get("stage") != "preparing":
            t["held"] = ""
            drop_start(run_, new=limit or run_.get("stage") == "preparing")  # someone moved the card, or a resume was cut short right here: as without the start
            return []
        try:
            if on := claim_run(run_, BLOCKED if limit else READY):
                return [f"machine: task {t['id']} starts here once {on} is done with it"]
            if limit:
                run_["resumed_at"] = now()
                start_run(run_)
            else:  # anew: the branch, the Goal and the comments may have changed since
                launch(run_, claimed=True)
        except Elsewhere as e:
            t["status"] = run_["status"]
            return [f"skipped: task {t['id']} {e}"]
        except NetTimeout as e:
            t["status"] = run_["status"]
            if limit and not run_.get("held"):  # back in Blocked: the limit has reset, so the next check tries again
                save_run({**run_, "limit_until": clock().isoformat(), "resume_stage": "", "resume_why": ""})
            return [f"error: task {t['id']} not started, no answer from GitHub: {e}"]
        except (RuntimeError, OSError, ValueError) as e:
            drop_start(run_, new=True)
            if gone := gone_elsewhere(t):  # while it was prepared here: not this machine's to block
                return [f"error: task {t['id']} could not start here: {e} ({gone})"]
            report_comment(t, blocked=f"could not start: {str(e)[:300]}")
            set_status(t, BLOCKED, reason=f"could not start: {str(e)[:300]}")
            return [f"error: task {t['id']} could not start: {e}"]
    return [f"machine: task {t['id']} started here: no other machine works on it any more"]


def not_here(card, *statuses):
    """Why a card as card_now read it is not this machine's to start (it has to be in one of statuses); "" when it is."""
    return "is off the board" if not card else f"runs on {card['runs_on']} now" if card["runs_on"] and not mine(card) \
        else f"is {card['status']} now" if card["status"] not in statuses else \
        "" if mine(card) else "names no machine now"


def name_own_run(t):
    """An In progress card that names no machine, but whose run is this machine's (it began before the field was there,
    or a person cleared the field): the card says so from now on. The same for one that waits for a usage limit here.
    Not one whose run here is over (no stage): someone else moved it to In progress since."""
    if t.get("runs_on") != "" or not (t["running"] or t.get("stage")) or still_on(t["id"]) or not (
            t["status"] == IN_PROGRESS or t["status"] == BLOCKED and t.get("limit_until")):
        return []
    card = card_now(t)
    if card.get("runs_on") != "" or card["status"] != t["status"]:
        return []
    set_runs_on(t, machine_config()["name"])
    return [f"machine: task {t['id']} runs on {t['runs_on']}: its run is here"]


# where a run's card is In progress because of that run: not a replanner or a conflict fix, whose card is elsewhere, and
# not finishing, which looks at the card's machine itself (take_own_card)
WORKING_STAGES = ("preparing", "setup", "agent", "review", "retry")


def keep_running_card(t):
    """With several machines, what GitHub says of a card whose run is alive here, put right. Ready: someone moved it, or
    a machine that lost the start to this one put it back; In progress again. Begun on another one, or
    given to it to start after this machine was silent: the run stops here (give_way). Given to another machine while it runs: a
    run cannot move, so the card is taken back, once per run; a second change stands, and the run then keeps its work
    to itself (take_own_card) while the other machine waits for it to end (claim_run). Returns its lines."""
    if not machine_config() or not t["running"] or t.get("stage") not in WORKING_STAGES:
        return []
    if not mine(t) and (t["runs_on"] or t["status"] == READY) and (
            still_on(t["id"], begun=True, claims=False)
            # it did not answer for a while. In progress there with nobody on it: only the name was changed, taken back below
            or was_silent(t) and (t["status"] != IN_PROGRESS or still_on(t["id"], ask_machines()))):
        return give_way(t)
    if t["status"] not in (READY, IN_PROGRESS) or still_on(t["id"], begun=True):
        return []
    me, lines = machine_config()["name"], []
    if not mine(t):
        if any(e.get("id") == t["id"] and e.get("time", "") >= t["started"] for e in events_named("runs on")):
            return []
        given = t["runs_on"] or "no machine"
        set_runs_on(t, me)
        reason = f"it was given to {given} while {me} runs it; a run cannot move, so it is {me}'s again"
        emit(t, "runs on", reason=reason)
        with contextlib.suppress(RuntimeError):  # the person may look at another machine
            comment(t, f"{RUNS_ON_MARK}\n\n## {MACHINE_FIELD}\n\nThis card was given to {given} while {me} is running it. A "
                       f"run cannot move to another machine, so the card is {me}'s again. To run it elsewhere, wait for the "
                       f"run to end (or stop it with `task stop {t['id']}` on {me}), then choose the machine and move the "
                       f"card to {READY}.")
        lines.append(f"machine: task {t['id']}: {reason}")
    if t["status"] == READY:
        with launch_lock(t["id"]) as held:  # another task-hub here may be starting it: the board read is behind then
            if held and alive(load_run(t["id"])) and card_now(t).get("status") == READY:
                set_status(t, IN_PROGRESS, reason=f"its run on {me} is still going")
                lines.append(f"machine: task {t['id']} is {IN_PROGRESS} again: its run here is still going")
    return lines


def let_go(t):
    """The card is another machine's, In progress or Blocked: an earlier run of it here must never go on from its
    stage, not even when the card comes back. Returns its lines: a run that waited for a usage limit goes on nowhere
    now, though the Issue says it would."""
    saved = load_run(t["id"])  # not t, which has the limit that the other machine's run waits for (with_away)
    if not t.get("runs_on") or not saved.get("stage") and not saved.get("limit_until"):
        return []
    with launch_lock(t["id"]) as held:
        saved = load_run(t["id"])
        if not held or not saved or alive(saved):
            return []
        save_run({**saved, "stage": "", "limit_until": "", "held": ""})
    waited, t["stage"], t["limit_until"] = saved.get("limit_until"), "", ""
    return [f"machine: task {t['id']} runs on {t['runs_on']} now: its run here does not go on after the "
            f"usage limit; move it to {READY} to start it there"] if waited and t["status"] == BLOCKED else []


def tell_unassigned(open_):
    """The parent's word on the In progress cards that name no machine and that no machine works on, once each: no
    machine blocks them, since the one that runs it may only not answer."""
    if not several_machines() or not leading():
        return []
    known = known_machines()
    lost = [t for t in open_ if t["status"] == IN_PROGRESS and t.get("runs_on") == "" and not t["running"]
            and not still_on(t["id"])]
    told = [t["id"] for t in lost]
    for t in lost:
        if t["id"] not in known["told"]:
            emit(t, "runs on", reason=f"it is {IN_PROGRESS}, but names no machine and none says it runs it; choose its "
                                      f"machine, or move it to {READY} to start it again")
    if told != known["told"]:
        with file_lock(MACHINE_LOCK, wait=True):
            write_cache(MACHINES, json.dumps({**known_machines(), "told": told}, indent=1))
    return [f"machine: task {t['id']} is {IN_PROGRESS}, but names no machine and none says it runs it"
            for t in lost if t["id"] not in known["told"]]


class Unowned:
    """The In progress cards of this machine that it has no live run of, and since when (UNOWNED). With several machines
    such a card is blocked only once two checks in a row saw it so, SETTLE_SECONDS apart, and no other machine says it
    works on it: the machine that runs it may be about to take it back (keep_running_card). With one machine, at once,
    as before."""

    def __init__(self):
        self.several = machine_config() is not None
        self.before, self.now = read_json(UNOWNED) if self.several else {}, {}

    def settled(self, t, lines):
        if not self.several:
            return True
        if still_on(t["id"]):
            return False
        since = self.before.get(t["id"])
        known = isinstance(since, (int, float)) and since <= time.time()
        self.now[t["id"]] = since if known else time.time()
        if not known:
            lines.append(f"machine: task {t['id']} is {IN_PROGRESS} here without a run; {BLOCKED} soon unless another "
                         "machine takes it back")
        return known and time.time() - since >= SETTLE_SECONDS

    def save(self):
        if self.now != self.before:
            write_cache(UNOWNED, json.dumps(self.now))


def change_shared(what, name):
    """`task machine parent|pause|resume <name>`: the machine first in `parents`, or in or out of `paused`, in the shared
    settings, which every machine reads at its next check. Returns what changed as one line."""
    options = (board().get("runs_on") or {}).get("options") or {}
    name = name.strip().lower()
    if name not in options:
        fail(f"{name}: the Project's {MACHINE_FIELD} field has no such machine", f"machines: {', '.join(options) or 'none'}", 2)
    known = known_machines()
    where = f"repos/{known['repo']}/issues/{machine_issue(known, search=True, make=False)}"
    body = gh_json("api", where).get("body") or ""
    key = "parents" if what == "parent" else "paused"
    try:
        names = shared_settings(body)[key]
        if what == "parent" and names[0] == name:
            return f"{name} comes first in parents already (no-op)"
        if what != "parent" and (name in names) == (what == "pause"):
            return f"{name} is {'paused already' if what == 'pause' else 'not paused'} (no-op)"
        rest = [x for x in names if x != name]
        body = with_setting(body, key, ", ".join([name, *rest] if what == "parent" else [*rest, name] if what == "pause" else rest))
    except ValueError as e:
        fail(f"the shared settings do not read: {e}", f"correct the body of https://github.com/{known['repo']}/issues/"
                                                      f"{known['issue']} first; nothing was changed")
    gh("api", where, "-X", "PATCH", "-f", f"body={body}")
    return {"parent": f"{name} comes first in parents now: it becomes the parent within a few checks, once it has answered for a "
                      "while and the parent now has stepped down",
            "pause": f"{name} starts no new card from its next check on; what runs there goes on",
            "resume": f"{name} starts cards again from its next check on"}[what]


def cmd_machine(a):
    """The machines that share the board, as their answers say now; with parent, pause or resume and a name, that first.
    With check and a name: only how far this machine gets on its way to that one (check_machine)."""
    what, name = a.get("what"), a.get("name")
    if what and (what not in ("parent", "pause", "resume", "check") or not name):
        fail("task machine takes parent, pause, resume or check, and a machine's name", f"usage: {COMMANDS['machine'][3]}", 2)
    if what == "check":
        return answer_for(a["for"], lambda: "ok") if a.get("for") is not None else check_machine(name.strip().lower())
    if not this_machine():
        fail("this machine has no [machine]", f"it is for several machines on one board: see docs/setup.md, then set "
                                              f"[machine] name in {home(CONFIG)}")
    did = change_shared(what, name) if what else ""
    with file_lock(MACHINE_LOCK, wait=True):
        me, known = own_machine(), known_machines()
        lines = read_settings(known, make=False)
        answers = read_answers(known)
        note_answers(known, answers, me)
        write_cache(MACHINES, json.dumps(known, indent=1))
    rows = []
    for id_, x in sorted(answers.items(), key=lambda x: x[1]["name"]):
        ok = answering(me) if id_ == me["id"] else known["seen"][id_]["same"] < gone_after(x)
        room = x.get("room") if isinstance(x.get("room"), dict) else {}
        rows.append({"name": x["name"] + (" (this one)" if id_ == me["id"] else ""), "answers": "yes" if ok else "no",
                     "parent": "yes" if ok and x.get("leading") else "no",
                     "runs": " ".join(f"#{r['id']}" for r in x["runs"]) or "-",
                     "paused": "yes" if x["name"] in known["paused"] else "no",
                     "room_mb": room.get("mem_mb", "-"), "load": room.get("load", "-"), "version": said_version(x)})
    out(*([f"machine: {did}"] if did else []),
        *(table("machines", rows, ["name", "answers", "parent", "runs", "paused", "room_mb", "load", "version"]) if rows else
          ["machines: none has answered yet: start `task watch`"]),
        f"parents: {', '.join(known['parents'])}", f"take_over: {period(known['take_over'])}",
        f"phone: {phone_machine() or 'none has [notify] ntfy'}",
        *([f"shared_limits: {', '.join(known['shared_limits'])}"] if known["shared_limits"] else []),
        f"settings: https://github.com/{known['repo']}/issues/{known['issue']}", *lines, *parent_lines())


# ---------- several machines: what this one shows of the others, and its way to them ([machines]) ----------

def machines_shown():
    """Whether `task list` and `task show` say which machine has a card: only when there is more than one."""
    return bool(machine_config()) and len((board(saved_ok=True).get("runs_on") or {}).get("options") or {}) > 1


def said_version(answer):
    """The task-hub of a machine's answer: its version, and its protocol when it is not the one here."""
    version = clip_cells(answer["version"], 40) if isinstance(answer.get("version"), str) else ""
    version = version or "unknown"
    return version if answer.get("protocol") == PROTOCOL else f"{version} (protocol {answer.get('protocol')}, here {PROTOCOL})"


def machine_state(name, known):
    """What this machine knows of the one named name, in one line: whether it answers, what it runs, its room and its
    version. Of another one, only as last read (known_machines): nothing is asked of GitHub."""
    me = read_json(MACHINE)
    if name == machine_config()["name"]:
        said = ["this one", *["no answer from it lately: is `task watch` running here?"] * (not answering(me))]
        a, there = {"version": VERSION, "protocol": PROTOCOL, "room": own_room(), "runs": own_runs()}, True
    else:
        x = min((x for x in known["seen"].values() if x["answer"]["name"] == name), key=lambda x: x["same"], default=None)
        if not x:
            return "has not answered yet"
        a, there = x["answer"], x["same"] < gone_after(x["answer"])
        said = ["answers" if there else f"no answer for {x['same']} checks, about a minute each"]
        with contextlib.suppress(TypeError):
            if (old := time.time() - known.get("read_at")) > BEAT_SECONDS:
                said[0] += f" (as read {waited(old)} ago)"
    said += ["parent"] * (parent_name(known) == name) + ["paused"] * (name in known["paused"])
    said += ["its config does not read"] * bool(a.get("stopped"))
    if a["runs"]:
        said.append(("runs " if there else "it ran ") + " ".join(f"#{r['id']} ({r.get('stage') or 'starting'})" for r in a["runs"]))
    room = a.get("room") if isinstance(a.get("room"), dict) else {}
    if there and no_measure(room):
        said.append(no_measure(room))
    if there and "mem_mb" in room:
        said.append(f"{room['mem_mb']} MB free, load {room.get('load', '-')}")
    # one line without control characters, whatever that machine's answer has in it
    return clip_cells(", ".join([*said, f"version {said_version(a)}"]), 1000)


def machine_lines():
    """`task list`: one line per machine of the board. They begin with `machine <name>:`, and none with two spaces: the
    mod and the Kiro extension read such a line as a card."""
    if not machines_shown():
        return []
    known, names = known_machines(), board(saved_ok=True)["runs_on"]["options"]
    return [f"machine {n}: {machine_state(n, known)}" for n in names]


OTHER_TASK = "~/.local/bin/task"  # [machines] <name>.task by default: `task` need not be on the PATH there
SSH_EXAMPLE = "ssh -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
HERE = "here: "  # what `task ... --for` prints first and last, each with one JSON object (answer_for)
REACHED = "task-hub-reached"  # what check_machine has the other machine say
# what ssh says on stderr when the machine is there but does not let this one in
NOT_LET_IN = r"(?i)permission denied|host key verification failed|authentication fail|tailscale ssh requires"


class Refused(RuntimeError):
    """The other machine's task-hub answered and did nothing, or it was never started: args are why, what to do, and the
    step of check_machine that this is about when it is not `task`."""


class Unanswered(RuntimeError):
    """Nobody can tell whether the other machine did what it was asked: args are why, and what to do."""


def machine_way(name):
    """How this machine runs a command on the one named name: ([machines] <name>.command, <name>.task), both as
    arguments; the first is [] when it is not set. Read when it is used, so a mistake there stops nothing else."""
    s = config()["machines"] if config().has_section("machines") else {}
    way = []
    for key, default in ((f"{name}.command", ""), (f"{name}.task", OTHER_TASK)):
        try:
            words = shlex.split(s.get(key, "").strip() or default)
        except ValueError as e:  # a quote left open
            fail(f"[machines] {key} in {home(CONFIG)} cannot be read: {e}", "check its quotes (see docs/setup.md)")
        # only the program here: a ~ of <name>.task is the other machine's
        way.append([os.path.expanduser(words[0]), *words[1:]] if words and not default else words)
    return way


def no_way(name):
    """What to do without [machines] <name>.command."""
    return f"set  [machines]  {name}.command = {SSH_EXAMPLE} {name}  in {home(CONFIG)} (see docs/setup.md)"


def call_there(argv, seconds):
    """Run one command of [machines]: (its exit code, None when it had to be stopped after seconds; its stdout; the
    lines it wrote to stderr). Never asks anything: it has no stdin and no terminal. Its output goes to files, not pipes: an
    ssh that stays behind to share its connection (ControlPersist) would keep a pipe open, and what a call said
    before it was stopped is still there. It is in a session of its own, so it is stopped here too when a signal ends
    this command (a closed tab): nothing else would end one that hangs."""
    import tempfile

    def ended(number, _):
        raise SystemExit(128 + number)
    before = {}
    with tempfile.TemporaryFile() as out_, tempfile.TemporaryFile() as err_:
        try:
            for number in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
                if number and signal.getsignal(number) == signal.SIG_DFL:  # not one that nohup has ignored
                    before[number] = signal.signal(number, ended)
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out_, stderr=err_, **AGENT_GROUP)
            try:
                code = proc.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                kill_call(proc)
                code = None
            except BaseException:
                kill_call(proc)
                raise
        except OSError as e:
            return 127, "", [f"{argv[0]}: {e.strerror or e}"]
        finally:
            for number, handler in before.items():
                signal.signal(number, handler)
        said = []
        for f in (out_, err_):
            f.seek(0)
            said.append(without_controls(f.read().decode(errors="replace")))
    return code, said[0], [line.strip() for line in said[1].splitlines() if line.strip()]


def answer_for(name, act):
    """`--for <name>`: another machine asks this one, which it takes for the one named name (ask_there). The first line
    says that a task-hub is here, before anything can fail; the last one what act() did. Without the last one the other
    side knows that it cannot tell. Only what is on this machine counts: nothing is sent on, and GitHub is not asked."""
    out(HERE + json.dumps({"protocol": PROTOCOL, "version": VERSION}))
    own = (machine_config() or {}).get("name")
    if own != name.strip().lower():
        fail(f"this is {own or 'a machine without [machine] in its config'}, not {name}",
             f"correct [machines] {name}.command on the machine that asked, or [machine] name on this one")
    out(HERE + json.dumps({"result": act()}))


def heard(text):
    """What came back of a `task ... --for`: (its first line's {protocol, version}, or None; the lines between; its last
    line's result, or ""). Whatever a login prints before is left out."""
    lines, marks = text.splitlines(), []
    for n, line in enumerate(lines):
        if line.startswith(HERE):
            with contextlib.suppress(ValueError):
                said = json.loads(line[len(HERE):])
                if isinstance(said, dict):
                    marks.append((n, said))
    if not marks or "protocol" not in marks[0][1]:
        return None, lines, ""
    first, (last, end) = marks[0], marks[-1]
    done = len(marks) > 1 and isinstance(end.get("result"), str)
    return first[1], lines[first[0] + 1:last if done else None], end["result"] if done else ""


def ask_there(name, args, results, seconds=0):
    """Run `task <args>` on the machine named name: (its hello, what it printed, its result, one of results), or Refused or
    Unanswered.
    Only what that task-hub itself says counts, never an exit code alone: a command that is no ssh may end with 0 whatever
    happened. seconds: MACHINE_SECONDS when left out."""
    command, task_ = machine_way(name)
    if not command:
        raise Refused(f"[machines] {name}.command is not set here", f"on {name}: `task {' '.join(args)}`; or {no_way(name)}")
    seconds = seconds or MACHINE_SECONDS
    code, text, errors = call_there([*command, *task_, *args, "--for", name], seconds)
    why = clip(errors[-1], 300) if errors else ""
    hello, lines, result = heard(text)
    says = lambda key: next((x[len(key):].strip() for x in lines if x.startswith(key)), "")
    look = f"`task machine check {name}` shows how far this machine gets"
    # a log may hold a line like the last one, so a log that was cut there must not count as whole
    if result in results and (code == 0 or args[0] != "log"):
        return hello, lines, result
    if result and result not in results:
        raise Unanswered(f"{name} answered {result!r}, which this task-hub does not know", "`task update` on both")
    if code is None:
        raise Unanswered(f"no answer from {name} in {seconds:g}s{f' ({why})' if why else ''}", look)
    if hello and lines and lines[0].startswith("error:"):  # only there: a log has such lines of its own
        raise Refused(f"{name} says: {lines[0][len('error:'):].strip()}", says("help:") or look, "name")
    if hello:
        raise Unanswered(f"the connection to {name} ended halfway (exit {code}{f', {why}' if why else ''})", look)
    if re.match(r"unknown (command|flag)", says("error:")):
        raise Refused(f"the task-hub on {name} is older and does not know this", f"run `task update` on {name}", "protocol")
    if code == 127 and not shutil.which(command[0]):
        raise Refused(f"{command[0]} was not found on this machine", f"correct [machines] {name}.command in {home(CONFIG)}")
    if code == 127:
        raise Refused(f"no {task_[0]} on {name} ({why or 'exit 127'})",
                      f"set  [machines]  {name}.task  to where `task` is on {name}, in {home(CONFIG)}")
    if code == 0:
        raise Unanswered(f"[machines] {name}.command gave back nothing of `task` on {name}",
                         f"it has to run what is put behind it there and print its output here, as ssh does; {look}")
    raise Unanswered(f"cannot reach `task` on {name}: {why or says('error:') or f'the command ended with {code}'}", look)


def runs_elsewhere(tid, what):
    """The other machines `task log` or `task stop` (what) of the card may be about, the likeliest first; [] for this one.
    A run that goes on here counts before all. Then the machine that says it works on the card: a person may have
    changed its Runs on since, and a conflict fix or a replanner runs where the card is not. Then, for a log, the one
    that ran it last (AWAY); then the card's machine; for a stop also one that said so before it stopped answering."""
    if not machine_config() or not re.fullmatch(r"[0-9]+", tid):
        return []
    run_ = load_run(tid)
    if run_.get("stage") and alive(run_):
        return []
    if what == "stop":  # as it is now: "not running" must not come from what this machine read long ago
        with contextlib.suppress(RuntimeError):
            ask_machines()
    says_so = lambda answers: [a["name"] for a in answers for r in a["runs"] if str(r["id"]) == tid and not r.get("waits")]
    known = known_machines()
    found = says_so(others(known))
    try:  # what another task-hub read lately will do for a log, not for a stop: the card may have just started
        t = next((t for t in tasks(max_age=LIST_MAX_AGE if what == "log" else 0, read_only=what == "log")
                  if t["id"] == tid), {})
    except RuntimeError as e:
        if found or what == "log" and run_.get("log"):
            return found
        raise RuntimeError(f"cannot tell which machine runs task {tid}: {e}") from None
    own, on, running = machine_config()["name"], (t.get("runs_on") or "").lower(), t.get("status") == IN_PROGRESS
    if t and what == "log" and not running:
        last = read_json(AWAY / f"{tid}.json")
        if last.get("ran") and last.get("mark") == f"{t['updated']} {t['touched']}":
            on = last["ran"]
    found.append(on)
    if running and what == "stop":
        found += says_so([x["answer"] for x in known["seen"].values()])
        if t.get("runs_on") == "" and not any(found):
            fail(f"unknown which machine runs task {tid}: it is {IN_PROGRESS}, but names none, and none says that it runs it",
                 "look at `task machine`, and ask again after the next check of each machine")
    return [n for n in dict.fromkeys(found) if n and n != own]


def log_there(name, a):
    """`task log` of a card another machine ran. This machine may have a log of the task too: an earlier run, or the
    parent's conflict fix. It is shown when there is no way to the other one, and named otherwise."""
    tid, old = a["id"], load_run(a["id"]).get("log")
    old = old if old and Path(old).exists() else ""
    if old and not machine_way(name)[0]:
        out(f"note: task {tid} is on {name}; below is what ran on this machine",
            f"help: on {name}: `task log {tid}`; or {no_way(name)}")
        return log_here(a)
    try:
        _, lines, result = ask_there(name, ["log", tid, *["--full"] * a["full"]], ("log", "none"), NET_SECONDS if a["full"] else 0)
    except (Refused, Unanswered) as e:
        fail(f"no log of task {tid}, which is on {name}: {e.args[0]}",
             e.args[1] + (f". What ran on this machine: {home(old)}" if old else ""))
    if result == "none":
        out(f"log: task {tid} has not run on {name}", *(["note: below is what ran on this machine"] if old else []))
        return log_here(a) if old else None
    out(f"machine: {name}", *lines, *([f"note: what ran on this machine: {home(old)}"] if old else []))


def stop_there(names, tid):
    """`task stop` of a run on another machine, the first of names that has one. Three ends, never mixed up: it has the
    signal (and still has to stop), none of them runs it, or nobody can tell, which is an error. Nothing is started
    anywhere because of any of them."""
    for name in names:
        try:
            _, lines, result = ask_there(name, ["stop", tid], ("stopping", "not running"))
        except Refused as e:
            fail(f"task {tid} was not stopped: {e.args[0]}", e.args[1])
        except Unanswered as e:
            fail(f"unknown whether the run of task {tid} on {name} got the stop: {e.args[0]}",
                 f"{e.args[1]}; then `task log {tid}` shows whether it still runs, and `task stop {tid}` may be sent again: a "
                 "second one changes nothing")
        if result == "stopping":
            out(f"machine: {name}", *lines, f"note: {name} has the signal, and the run is still stopping: the card goes "
                                            f"{BLOCKED} once it has stopped (`task list`)")
            return
    out(f"task: #{tid} is not running on {' or '.join(names)} (no-op)")


def check_machine(name):
    """`task machine check <name>`: the way to another machine, one step after the other. Says where it ends and what to do."""
    if not re.fullmatch(MACHINE_NAME, name):
        fail(f"{name!r} is no machine's name", f"usage: {COMMANDS['machine'][3]}", 2)
    if name == (machine_config() or {}).get("name"):
        fail(f"{name} is this machine", "check it from another one", 2)
    command, task_ = machine_way(name)
    if not command:
        fail(f"[machines] {name}.command is not set here", no_way(name))
    steps = dict.fromkeys(("reach", "log_in", "task", "protocol", "name"), "not checked")

    def show(*more):
        out(f"check: {name}", *(f"  {k}: {v}" for k, v in steps.items()), *more)

    def stop_at(step, why, help_):
        steps[step] = "failed"
        show()
        fail(f"{name}, {step}: {why}", help_)
    if not shutil.which(command[0]):
        stop_at("reach", f"{command[0]} cannot be run on this machine", f"correct [machines] {name}.command in {home(CONFIG)}")
    code, text, errors = call_there([*command, "echo", REACHED], MACHINE_SECONDS)
    why = clip(errors[-1], 300) if errors else ""
    if REACHED not in text.split():
        if re.search(NOT_LET_IN, "\n".join(errors)):  # any of them: Tailscale's last line is the address to open
            steps["reach"] = "ok"
            stop_at("log_in", why, f"open the address, if that names one; else let this machine in on {name} (its key in ~/.ssh/authorized_keys, or Tailscale SSH), "
                                   "without a password: nobody can type one here (docs/rex.md)")
        stop_at("reach", why or (f"no answer in {MACHINE_SECONDS:g}s" if code is None else "the command gave back nothing of what "
                                 f"ran there (exit {code})"),
                f"is {name} awake and on the network? Try it by hand: {shlex.join(command)} echo hello")
    steps.update(reach="ok", log_in="ok")
    try:
        hello, _, _ = ask_there(name, ["machine", "check", name], ("ok",))
    except (Refused, Unanswered) as e:
        why, help_, step = (*e.args, "task")[:3]
        steps.update({k: "ok" for k in ("task", "protocol")[:("task", "protocol", "name").index(step)]})
        stop_at(step, why, help_)
    steps["task"] = f"ok ({clip_cells(str(hello.get('version')), 40)})"
    if hello["protocol"] != PROTOCOL:
        stop_at("protocol", f"{clip_cells(str(hello['protocol']), 40)} there, {PROTOCOL} here", "`task update` on both")
    steps.update(protocol=f"ok ({PROTOCOL})", name="ok")
    show(f"`task log` and `task stop` here reach the runs on {name}")


# ---------- several machines: what happened on another one, taken in here ----------

def read_results(t):
    """What task-hub's comments on the card's Issue say: (the last one with a run_line: {machine, status, reason, pr,
    sha, limit_until, at, key, digest}, the replanner's after it: {at, key, digest, decision}), each {} without one.
    Only what you wrote yourself counts (trusted): anyone can comment on a public Issue. key names the comment, so it
    is taken in once."""
    result, replan = {}, {}
    data = gh_json("issue", "view", t["id"], "--repo", board_config()[2], "--json", "comments")
    for c in data.get("comments") or []:
        body, at = c.get("body") or "", c.get("createdAt") or ""
        said = read_run_line(body)
        if not said and not body.startswith(REPLAN_MARK) or not trusted((c.get("author") or {}).get("login")):
            continue
        came = {"at": at, "key": c.get("url") or at}
        if not said:
            decision = re.search(r"(?m)^Decision: (.+)$", body)
            replan = {**came, "digest": digest(replan=body), "decision": decision[1].strip() if decision else ""}
            continue
        replan = {}  # it was about an earlier Blocked
        # the merge queue's comment, or a cancel's, is no report: never a verdict from it
        result = {**said, **came, "digest": digest(report=without_run_line(body)) if body.startswith(REPORT_MARK) else
                  {"reason": clip(said["reason"], DIGEST_TEXT)} if said["reason"] else {}}
    return result, replan


def github_time(stamp):
    """stamp when it reads as GitHub's time, else now."""
    try:
        seconds_since(stamp)
        return stamp
    except (TypeError, ValueError):
        return now()


def import_card(t, last, quiet=False):
    """Note in EVENTS what happened to one open card on another machine (or by hand on GitHub) since this one looked,
    and keep the rest in AWAY. last: the card's newest Status event here, read before the board. The Issue is read only
    for a card that waits for a person, and only when it or its card changed. Returns how many events it noted.

    A report counts once, by its comment, and only for the Status it gave: not one from before the card was last seen
    in Backlog, Ready or the merge queue, nor from before this machine's own last word on the card. A card moved back
    to In review by hand so gets an event without a verdict, which nothing merges on."""
    path, me = AWAY / f"{t['id']}.json", machine_config()["name"]
    saved = read_json(path)
    here, mark = last.get("event") == t["status"], f"{t['updated']} {t['touched']}"
    if here and saved.get("mark") == mark or t["status"] not in StatusLifecycle.all:  # a column of the person's own
        return 0
    result, replan = read_results(t) if t["status"] in StatusLifecycle.to_decide else ({}, {})
    events = all_events()  # after GitHub: a command on this machine may have moved the card meanwhile
    if newest_status_events(events).get(t["id"], {}) != last:
        return 0  # the next check looks again
    taken = {e["report"] for e in events if e.get("report")}
    after = max(saved.get("old") or "", "" if last.get("told") else str(last.get("time") or ""))
    fresh = lambda x: bool(x) and x["key"] not in taken and x["at"] > after
    current = result.get("status") == t["status"]
    known, noted = saved.get("report") == result.get("key"), 0
    if current and result["machine"] != me and not known and fresh(result):
        emit(t, t["status"], quiet, machine=result["machine"], time=github_time(result["at"]), told=now(),
             reason=result["reason"], pr=result["pr"], sha=result["sha"], digest=result["digest"], report=result["key"])
        noted += 1
    elif not here and (last or t["status"] in StatusLifecycle.to_decide):
        emit(t, t["status"], quiet, machine="" if mine(t) else t["runs_on"], time=github_time(t["updated"]), told=now(),
             pr=result.get("pr") or t.get("pr") or "")
        noted += 1
    if current and t["status"] == BLOCKED and result["machine"] != me and replan and replan["key"] not in taken \
            and replan["at"] > after:
        emit(t, "replan", quiet, machine=result["machine"], time=github_time(replan["at"]), told=now(),
             decision=replan["decision"], digest=replan["digest"], report=replan["key"])
        noted += 1
    keep = {"machine": t["runs_on"] or "", "status": t["status"], "mark": mark,
            "old": t["updated"] if t["status"] in (BACKLOG, READY, WAIT_FOR_MERGE) else saved.get("old") or "",
            "pr": result.get("pr") or saved.get("pr") or "", "sha": result.get("sha") or "",
            "limit_until": result["limit_until"] if current else "",
            "ran": result.get("machine") or saved.get("ran") or "", "at": result.get("at") or saved.get("at") or "",
            "report": result.get("key") or saved.get("report") or ""}
    if keep != saved:
        write_atomic(path, json.dumps(keep, indent=1))
    t.update({k: v for k, v in with_away(load_run(t["id"]), t).items() if k in ("pr", "limit_until")})
    return noted


def import_results(open_, told, every_card, errors):
    """With several machines, on each of them: what the others did since the last check, as events here, so the
    notifications, `task list`'s head and [autopilot] know every card wherever it ran. told: newest_status_events()
    from before the board was read. The first time, what is there already is noted without notifications."""
    if not several_machines():
        return []
    with file_lock(AWAY_LOCK) as held:
        if not held:  # another task-hub on this machine does it now
            return []
        first, noted = not AWAY.is_dir(), 0
        AWAY.mkdir(parents=True, exist_ok=True)
        for t in open_:
            if t["running"]:  # its own run says it here
                continue
            try:
                noted += import_card(t, told.get(t["id"], {}), quiet=first)
            except RuntimeError as e:  # nothing is kept of it: the next check reads it again
                errors.append({"id": t["id"], "error": f"what another machine did: {e}"})
        ids = {t["id"] for t in open_}
        for f in AWAY.glob("*.json"):
            if f.stem in ids:
                continue
            if newest_status_events().get(f.stem, {}).get("event") != DONE:
                if (cards := every_card(f.stem)) is False:
                    continue
                card = cards.get(f.stem)
                if card and card["status"] != DONE:  # back on the board since the open cards were read
                    continue
                if card and newest_status_events().get(f.stem, {}).get("event") != DONE:
                    emit(card, DONE, machine="" if mine(card) else card["runs_on"], time=github_time(card["updated"]),
                         told=now(), pr=card.get("pr") or "")
            f.unlink(missing_ok=True)
    return [f"machine: noted what other machines did before this check, without notifications, the first time: {noted} "
            f"event{'s' * (noted != 1)}"] if first and noted else []


# ---------- sync: board and runs in, new runs out ----------

def sync(started_here=False):
    """started_here: someone ran `task` or `task start` by hand, so the tasks it starts belong where they are.
    Not for `task watch`: it starts whatever becomes Ready, wherever it happens to run.
    With several machines ([machine]), each one starts, resumes and blocks only its own cards (mine), and what is done
    once per board is the parent's alone (leading)."""
    slots = parallel()  # a bad value stops before anything changes
    readiness = readiness_mode()
    limits = limit_resume(strict=True)
    comments_from("", strict=True)
    this_machine()  # last: it reads the Project
    halted, lines = machine_check(watching=bool(_watching))
    parent, whole = leading(), handed()
    merge = merge_config() if whole else {"queue": False}
    autopilot = autopilot_config() if whole else set()
    if merge["queue"] and several_machines() and queue_column() == IN_REVIEW:
        # an approved card would look like any In review card: a cancel or a send-back on another machine could not
        # reach the queue, and the PR would be merged all the same
        merge = {**merge, "queue": False}
        lines.append(f"error: machine: [merge] queue needs the Status {WAIT_FOR_MERGE} when several machines share the "
                     "board; nothing is merged until the Project has it")
    changed, errors = [], []
    # before the board: what this machine moves meanwhile is in the events, never taken for another one's (import_card)
    told = newest_status_events() if several_machines() else {}
    open_ = tasks()
    if several_machines():  # a person chose a machine added meanwhile: from the next check on it is looked for (absent)
        machine_options(*(t["runs_on"] for t in open_))
    if whole and not merge["queue"] and several_machines():  # `task merge` on another machine cannot know
        lines += [f"merge: task {t['id']} is in {WAIT_FOR_MERGE}, but [merge] queue is not on here, on the parent"
                  for t in open_ if t["status"] == WAIT_FOR_MERGE]
    queued = {e["id"] for e in read_queue()} if merge["queue"] else set()
    # a card that left the open columns (GitHub moves it to Done when its Issue closes, e.g. the PR
    # was merged) no longer needs its worktree or tab: clean up from local state only
    all_ = []

    def every_card(tid):
        """Every card, Done ones too: read once, and only when a card (tid) left the open columns; False when GitHub
        did not give them."""
        if not all_:
            try:
                all_.append({x["id"]: x for x in tasks(include_done=True)})
            except RuntimeError as e:  # keep the run files: the next check reads again and may still owe the Done
                errors.append({"id": tid, "error": str(e)})
                all_.append(False)
        return all_[0]
    for f in RUNS.glob("*.json") if RUNS.exists() else []:
        t = {"id": f.stem, **load_run(f.stem)}
        if t["id"] not in {x["id"] for x in open_} and not alive(t):
            if (cards := every_card(t["id"])) is False:
                continue
            card = cards.get(t["id"])
            if card and card["status"] != DONE:  # moved out of Done after the open cards were read: not over
                continue
            # GitHub moved it to Done (its "Item closed" workflow, about a second after the Issue closed), so no
            # set_status wrote the event. Once per run, as check_slow does: `task done` or the merge watch may have
            # written it already
            if card and card["status"] == DONE and not any(
                    e.get("id") == t["id"] and e.get("time", "") >= str(t.get("started") or "")
                    for e in events_named(DONE)):
                here = leading() or mine(card)  # GitHub is told by the parent and the machine that ran it
                if here:
                    move_to_top(card)
                    to_team(t, f"the Status {DONE}", lambda team, n: team.move(n, DONE, share_config(team.repo)))
                emit(t, DONE, pr=t.get("pr", ""))
                if here:
                    delete_merged_branch(t)  # only when its PR was merged (its "Closes ..." closed the Issue)
            left = cleanup(t)
            if left and (started_here or left != t.get("cleanup")):  # what it kept: a watch says it once
                lines.append(f"cleanup: task {t['id']}: {left}; trying again at the next check")
            elif not left:
                changed.append({"id": t["id"], "title": t.get("title", ""),
                                "now": f"cleaned up (card is {DONE if card else 'off the board'})"})
    lines += import_results(open_, told, every_card, errors)
    busy = sum(t["status"] == IN_PROGRESS and ours(t) for t in open_)
    unowned = Unowned()
    noted = all_events() if any(t["status"] in StatusLifecycle.to_decide for t in open_) else []
    for t in open_:
        before, pull = t["status"], None
        try:
            if not halted:
                lines += name_own_run(t)
                lines += keep_running_card(t)
            if (halted or not mine(t)) and before in (IN_PROGRESS, BLOCKED) and not t["running"]:
                # the machine that runs it resumes or blocks it; one that names none is blocked by nobody
                lines += [] if halted else let_go(t)
            elif t.get("held") and not halted:
                lines += go_on_held(t)
            elif mine(t) and limits and t.get("limit_until") and before in (BLOCKED, IN_PROGRESS) and not alive(t):
                # stopped at its agent's usage limit (limit_stop): from its stage once it reset, in a free slot
                if limit_due(t) and (busy < slots or before == IN_PROGRESS):
                    lines += limit_resumed(t)
                    busy += t["status"] == IN_PROGRESS and before == BLOCKED
                elif before == IN_PROGRESS:  # it could not move its card when it stopped (GitHub was unreachable)
                    reason = limit_reason(t.get("limit_agent") or t["agent"],
                                          datetime.datetime.fromisoformat(t["limit_until"]))
                    report_comment(t, blocked=reason)
                    set_status(t, BLOCKED, reason=reason)
            elif mine(t) and t["status"] == IN_PROGRESS and not alive(t):
                why = resumable(t, counted=not never_ran(t)) if t.get("started") else "no run here"
                why, failed = why and f"not resumed: {why}", False
                if not why and (on := still_on(t["id"])):  # said without a claim, which would say each time it runs here
                    lines.append(f"machine: task {t['id']} goes on here once {on} is done with it")
                    continue
                if not why:  # once (MAX_RESUMES): it goes on from its stage, and the card stays In progress
                    with launch_lock(t["id"]) as held:
                        run_ = {**t, **load_run(t["id"])}
                        # another task-hub on this machine is resuming or starting it, or the run moved on since the
                        # board was read (it finished, or another task-hub resumed it): the next check decides
                        if not held or alive(run_) or any(run_.get(k) != t.get(k) for k in ("stage", "resumes", "pid")):
                            continue
                        why = resumable(run_, counted=not never_ran(run_))  # again, now that no one else can start it
                        why = why and f"not resumed: {why}"
                        if not why:
                            counted = not never_ran(run_)  # read before relaunch, which sets resumed_at
                            try:  # before the one resume is counted: another machine may have run it meanwhile
                                if on := claim_run(run_):
                                    lines.append(f"machine: task {t['id']} goes on here once {on} is done with it")
                                    continue
                            except (Elsewhere, NetTimeout) as e:
                                lines.append(f"skipped: task {t['id']} not resumed: it {e}" if isinstance(e, Elsewhere)
                                             else f"error: task {t['id']} not resumed, no answer from GitHub: {e}")
                                continue
                            try:
                                relaunch(run_, counted=counted)
                                lines.append(f"resumed: task {t['id']} at {run_['resume_stage']} ({run_['interrupted']}), "
                                             + ("once" if counted else "not counted: its agent never ran"))
                                continue
                            except (RuntimeError, OSError, ValueError) as e:  # blocked below, as a failed start
                                why, failed = f"could not resume it: {str(e)[:300]}", True  # and its one resume is spent
                if not failed and not unowned.settled(t, lines):
                    continue
                # a report the run could not deliver (GitHub was unreachable) is posted now
                kept, held = Path(t.get("worktree") or "/nonexistent") / REPORT_FILE, held_report_file(t)
                report = agent_file(kept) or (held.read_text() if held.exists() else "")  # held: died in a review
                reason = stopped_reason(t, why) if t.get("started") else "no run here"
                whole = report_comment(t, blocked=f"{reason}, see `task log {t['id']}`"
                                       if t.get("started") else "no run of this task on this machine",
                                       report=report.strip(), reason=reason)
                if whole:
                    lines.append(f"report: task {t['id']}'s is too long for a comment, the whole of it is in {home(whole)}")
                shared_unlink(kept)
                held.unlink(missing_ok=True)
                set_status(t, BLOCKED, reason=reason)
            elif before == IN_PROGRESS:  # alive: tell if it runs much longer than usual
                slow = check_slow(t)
                if slow:
                    lines.append(f"slow: task {t['id']} {slow} ({slow_advice(t['id'])})")
            elif leading() and StatusLifecycle.needs_merge_watch(t):
                merged, pull = pr_merged(t)
                if merged:
                    close_merged(t, pull)  # None (found by its branch): read again by the branch
                elif merge["queue"] and pull and t["id"] not in queued:
                    lines += watch_conflict(t, pull, merge)
        except RuntimeError as e:
            errors.append({"id": t["id"], "error": str(e)})
        lost = bool(errors) and errors[-1]["id"] == t["id"]
        # last: what the checks above moved on, a PR merged meanwhile say, waits for nobody any more
        if leading() and before in StatusLifecycle.to_decide and t["status"] == before and t["id"] not in queued \
                and not (limits and t.get("limit_until")) and not alive(t):
            try:
                lines += tell_waiting(t, pull, noted, lost)
            except RuntimeError as e:
                errors.append({"id": t["id"], "error": str(e)})
        if lost:
            continue
        if t["status"] != before:
            changed.append({"id": t["id"], "title": t["title"], "now": t["status"]})
    unowned.save()
    lines += tell_unassigned(open_)
    try:
        lines += mind_gone(open_, changed)
    except RuntimeError as e:
        errors.append({"id": "", "error": f"cards of a machine that does not answer: {e}"})
    # the repos whose PRs task-hub merges or watches for a merge: does their GitHub delete merged branches too?
    merging = {r.lower(): r for r in autopilot} | {t["repo"].lower(): t["repo"] for t in open_
                                                    if StatusLifecycle.needs_merge_watch(t)}
    if parent:
        lines += repo_setting_lines(set(merging.values()))
    if autopilot and merge["queue"]:
        autopilot_merge(open_, autopilot, lines, changed, errors)
    if merge["queue"]:
        merge_queue(open_, merge, lines, changed, errors)
    if leading() and any(c["now"] in (DONE, "cleaned up (card is Done)") for c in changed):
        try:
            lines += archive_lines(archive_overflow())
        except RuntimeError as e:  # the next card that gets Done tries again
            errors.append({"id": "", "error": f"archiving old Done cards: {e}"})
    board_ = tasks() if changed else open_
    # what this machine looks at before a start; the parent the ones that name no machine too, which it gives away (assign)
    parent = leading()
    own = [] if halted else [t for t in board_ if mine(t) or parent and not t["runs_on"]]
    for t in own:
        if t["status"] == READY and (on := still_on(t["id"])):  # a conflict fix, a replanner, its last run
            t["waits_for"] = ", ".join(filter(None, [t["waits_for"], f"{on}, which still works on it"]))
    readiness_gate(board_ if parent else own, readiness, autopilot, errors=errors)  # before autopilot: require holds its Backlog cards too
    if autopilot:  # before the starts: what it approves starts in this same check
        # not another machine's: whether it ran before is known only there, and a card back in Backlog is the human's
        autopilot_ready(own, autopilot, lines, errors)
    several = several_machines()
    if several and not halted:
        lines += assign(board_, errors)
        own = [t for t in board_ if mine(t)]
        if machine_config()["name"] in known_machines()["paused"]:
            for t in own:
                if t["status"] == READY:
                    paused = f"{t['runs_on'].lower()}, which is paused"
                    others_ = "" if t["waits_for"] == paused else t["waits_for"]  # assign said it already, on the parent
                    t["waits_for"] = ", ".join(filter(None, [others_, f"{paused} (`task machine resume {t['runs_on']}`)"]))
    if changed:
        lines += table("updated", changed, ["id", "title", "now"])
    if errors:
        lines += table("github_errors", errors, ["id", "error"])
    free = slots - sum(t["status"] == IN_PROGRESS and ours(t) for t in board_)
    waiting = [t for t in (board_ if several and parent else own) if t["status"] == READY and t["waits_for"]]
    if waiting:  # never started, so they take no slot; each starts once what it waits for is done
        lines += table("waiting", waiting, ["id", "title", "waits_for"])
    lines += limit_lines()
    # started in the order they were made, whatever order the board is shown in
    ready = sorted((t for t in own if t["status"] == READY and not t["waits_for"] and mine(t)), key=lambda t: int(t["id"]))
    if ready and free <= 0:
        lines.append(f"queue: {len(ready)} Ready task(s) waiting, all {slots} slots busy")
    started, tries, short, was_short = [], 0, {}, (own_machine().get("short") or {}) if several and not halted else {}
    for t in ready:
        if tries >= free:
            break
        if several and (why := short_here(t, board_, was_short)):
            short[t["id"]] = was_short.get(t["id"]) or time.time()
            t["waits_for"] = f"room on {t['runs_on']} ({why})"
            lines.append(f"machine: task {t['id']} waits: too little room here ({why})")
            continue
        tries += 1
        with launch_lock(t["id"]) as held:
            # the board was read before another task-hub on this machine started it: a second start would
            # close the first one's tab and share its worktree (#43)
            if not held or alive(load_run(t["id"])):
                lines.append(f"skipped: task {t['id']} is already starting in another task-hub "
                             "(`task watch` or `task start`)")
                continue
            try:
                if started_here:  # Issues made without `task new` (gh, GitHub, other skills) have no workspace yet
                    remember_where_asked(t, keep=True)
                if on := launch(t):
                    lines.append(f"machine: task {t['id']} starts here once {on} is done with it")
                    continue
            # still holding the lock: no other start sees the card Ready in between. OSError and ValueError too (a
            # file in the way, a read-only copy): the card is blocked with why, instead of ending a watch that would
            # fail on it again after every restart, and start no other card
            except Elsewhere as e:  # nothing of it is wrong: it starts where it belongs now
                lines.append(f"skipped: task {t['id']} {e}")
                continue
            except NetTimeout as e:  # no answer, not a refusal: the card may have moved already; the next check reads it
                lines.append(f"error: task {t['id']} not started, no answer from GitHub: {e}")
                continue
            except (RuntimeError, OSError, ValueError) as e:
                if gone := gone_elsewhere(t):  # while it was prepared here: not this machine's to block
                    lines.append(f"error: task {t['id']} could not start here: {e} ({gone})")
                    continue
                record_run({"id": t["id"], "title": t["title"], "repo": t.get("repo", ""),
                            "agent": t.get("agent", ""), "started": now(), "finished": now(), "seconds": 0,
                            "status": BLOCKED, "blocked_by": "start", "reviews": [], "retried": False, "retries": 0,
                            "review_stop": "", "replan": ""})
                report_comment(t, blocked=f"could not start: {str(e)[:300]}")
                set_status(t, BLOCKED, reason=f"could not start: {str(e)[:300]}")
                lines.append(f"error: task {t['id']} could not start: {e}")
                continue
        started.append({"id": t["id"], "agent": t["agent"], "where": run_place(t)})
        if card_readiness(t, readiness) == "warn" and t.get("readiness") not in ("GO", "research"):  # only said
            why = f"started without a GO for its current Goal: {READINESS_WHY[t.get('readiness') or 'unknown']}"
            emit(t, "readiness", reason=why)
            lines.append(f"pre-start check: task {t['id']} {why} (`task check {t['id']}`)")
    if several and not halted:
        note_short(short)
    if started:
        lines += table("started", started, ["id", "agent", "where"])
        lines += review_default_notice()
    lines += share_handover({t["id"]: t["status"] for t in board_})
    return lines, board_


def review_default_notice():
    """Once per machine, at the first start that the default reviewer reviews (no [runner] reviewer in the config):
    up to 0.15.0 a config without it had no automated review, so the human hears why runs take longer now."""
    if config().has_option("runner", "reviewer") or read_update().get("review_default_noted"):
        return []
    write_update(review_default_noted=now())
    return ["note: the automated review is on by default now: [runner] reviewer is not set, so each run is reviewed "
            "by the card's own agent in a fresh context before its PR. To turn it off, set  [runner]  reviewer = off  "
            f"in {home(CONFIG)} (shown once; see docs/setup.md)"]


# ---------- autopilot: the human's two decisions, made by task-hub for the listed repos (docs/autopilot.md) ----------

def autopilot_config():
    """[autopilot] repos as a set of lower-case owner/name; empty when unset. It merges through the merge queue after
    the automated review, so it needs both: a bad value or a missing one stops before anything changes."""
    repos = autopilot_repos()
    for r in sorted(repos):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", r):
            fail(f"[autopilot] repos takes repos written owner/name; got {r!r}",
                 f"fix it in {home(CONFIG)} (see docs/autopilot.md)")
    if repos and not merge_config()["queue"]:
        fail("[autopilot] merges through the merge queue, which is off",
             f"set  [merge]  queue = on  in {home(CONFIG)} (see docs/autopilot.md)")
    if repos and not helper_agent({"agent": config()["runner"]["agent"]}, "reviewer"):
        fail("[autopilot] merges only what the automated review passed, and no reviewer is set "
             f"([runner] reviewer is {config()['runner'].get('reviewer', '').strip() or 'empty'})",
             f"remove that line from {home(CONFIG)} (the default reviews with the card's own agent), "
             "or set  [runner]  reviewer = agent  (see docs/autopilot.md)")
    return repos


def autopilot_repos():
    """[autopilot] repos as written, lower case, unchecked (autopilot_config checks them)."""
    return {r.strip().lower() for r in re.split(r"[,\s]+", config()["autopilot"].get("repos", "")) if r.strip()}


def all_events():
    """Every event in EVENTS, oldest first, from one read; a line that is not an event is left out."""
    events = []
    for line in (event_lines_of(EVENTS.read_text(errors="replace")) if EVENTS.exists() else []):
        if e := read_event(line):
            events.append(e)
    return events


def asked(tid):
    """The question the card waits on: its newest Status event when that is a Blocked with choices (the agent's
    `## Blocked`, read by choices_of), else None. Any later Status, or another reason for Blocked, ends it."""
    last = next((e for e in reversed(all_events()) if e.get("id") == tid and e["event"] in StatusLifecycle.all), None)
    d = (last or {}).get("digest") or {}
    if not last or last["event"] != BLOCKED or not isinstance(d.get("choices"), list) or len(d["choices"]) < 2:
        return None
    return {"time": last["time"], "question": d.get("reason") or last.get("reason") or "", "choices": d["choices"]}


def check_question(t, question):
    """Before `--choice` answers question (asked(), None for none): stop, with nothing written, unless the card's newest
    report on GitHub asks the same. EVENTS may be behind when another machine ran the card (import_results), and the
    number would pick an option of an earlier question. One read, and only with several machines: a single one has
    written every report itself."""
    if not several_machines():
        return
    words = f'answer in words: task send-back {t["id"]} "text"'
    try:
        report = issue(t)["report"]
        if not report:
            raise RuntimeError("its Issue has no report")
    except (RuntimeError, ValueError) as e:
        fail(f"cannot tell what task {t['id']} asks now: its newest report does not read ({e}); nothing was sent", words)
    d = digest(report=report)
    choices = d.get("choices") or []
    if (question["question"], question["choices"]) == (d.get("reason"), choices) if question else not choices:
        return
    if not choices:
        fail(f"task {t['id']} has no question with choices any more; nothing was sent"
             + (f"\nblocked: {d['reason']}" if d.get("reason") else ""), words)
    fail("\n".join([f"task {t['id']} asks something else now than this machine knows; nothing was sent",
                    f"question: {d.get('reason', '')}", *(f"  {c}" for c in choices)]),
         f"{words}. Or run `task` first: it takes in what other machines did, and --choice answers this question then")


def answer_text(question, choice, extra=""):
    """The comment that answers `question` with option `choice` (1-based, as asked() lists them) plus a note."""
    picked = re.sub(r"^\d+\.\s+", "", question["choices"][choice - 1])
    picked = picked[:-len(RECOMMENDED)] if picked.endswith(RECOMMENDED) else picked
    return "\n\n".join([f"Answer: {choice}. {picked}", f"Question: {question['question']}"] + [extra] * bool(extra))


def left_backlog():
    """The ids of the cards task-hub ever moved out of Backlog (its Status events)."""
    return {e.get("id") for e in all_events() if e["event"] in StatusLifecycle.all and e["event"] != BACKLOG}


def autopilot_ready(board_, repos, lines, errors):
    """Move the listed repos' Backlog cards to Ready, as the human would, when nothing it waits for is open and its
    Goal does not say `Autopilot: off`. Only cards that never left Backlog: one that ran before, or that the human
    started or moved back to Backlog, stays with the human."""
    candidates = [t for t in board_ if t["status"] == BACKLOG and (t.get("repo") or "").lower() in repos
                  and not t["waits_for"] and not t["running"] and not t.get("autopilot_off") and not t["closed"]
                  and not (RUNS / f"{t['id']}.json").exists()]
    left = left_backlog() | set(known_machines()["left"] if machine_config() else ()) if candidates else set()
    for t in sorted(candidates, key=lambda t: int(t["id"])):
        if t["id"] in left:
            continue
        try:
            must_lead()
            set_status(t, READY)
            emit(t, "autopilot", action="ready", reason=f"moved to Ready: [autopilot] repos lists {t['repo']}")
        except RuntimeError as e:  # the next check tries again
            errors.append({"id": t["id"], "error": f"autopilot: {e}"})
            continue
        lines.append(f"autopilot: task {t['id']} moved to Ready")


def autopilot_merge(open_, repos, lines, changed, errors):
    """Queue the PR of each listed repo's In review card whose last run's automated review passed, as `task merge`
    would, unless its Goal says `Autopilot: off`. Only what was reviewed: the card's newest Status event is that In
    review, and the PR is the one the run opened, still at the commit the run pushed and not a draft. A run of another
    machine counts as one here: its report came in with its verdict, PR and commit (import_results). Once per review:
    a PR that was in the queue since (queued by anyone, then taken out) or that autopilot skipped is the human's."""
    cards = [t for t in open_ if t["status"] == IN_REVIEW and (t.get("repo") or "").lower() in repos
             and not t.get("autopilot_off")]
    if not cards:
        return
    statuses, done = {}, set()
    for e in all_events():  # by their place, not their time: another machine's has GitHub's (import_card)
        if e["event"] in StatusLifecycle.all:
            statuses[e.get("id")] = e  # the newest last
            done.discard(e.get("id"))
        elif e.get("event") == "queued" or (e.get("event") == "autopilot" and e.get("action") in ("merge", "skip")):
            done.add(e.get("id"))
    before = known_machines()["decided"] if machine_config() else {}  # what the parents before this one decided
    for t in cards:
        last = statuses.get(t["id"]) or {}
        d = last.get("digest") or {}
        # an In review without a digest (a cancelled merge) has no verdict; no PR: a research task's report
        if last.get("event") != IN_REVIEW or d.get("verdict", "").lower() != "pass" or not d.get("pr"):
            continue
        if t["id"] in done or last.get("sha") in before.get(t["id"], []):
            continue
        # its own run, or a conflict fix this check just started ([merge] prefix): t["running"] predates it
        if t["running"] or alive(load_run(t["id"])):
            continue
        try:
            pr = pr_view(d["pr"])
            why = ("its PR is not the one the review passed" if (t.get("pr") or d["pr"]) != d["pr"] else
                   "its PR is a draft" if pr.get("isDraft") else
                   "its PR is not open" if pr.get("state") != "OPEN" else
                   "its PR changed since its review" if not last.get("sha") or pr.get("headRefOid") != last["sha"]
                   else "")
            if why:
                emit(t, "autopilot", action="skip", pr=d["pr"], reason=f"{why}; it waits for you (`task merge "
                                                                          f"{t['id']}` queues it)")
                lines.append(f"autopilot: task {t['id']} left to you: {why}")
                continue
            must_lead()
            e, n = enqueue(t)
        except ValueError:  # its PR is gone or its run is back: the next check looks again
            continue
        except RuntimeError as err:
            errors.append({"id": t["id"], "error": f"autopilot: {err}"})
            continue
        emit(t, "autopilot", action="merge", pr=e["pr"],
             reason=f"queued for merge: the automated review passed (position {n} in the queue of {e['repo']})")
        lines.append(f"autopilot: task {t['id']} queued for merge")
        if t["status"] != IN_REVIEW:
            changed.append({"id": t["id"], "title": t["title"], "now": t["status"]})


# ---------- triggers: cards task-hub makes on its own (docs/triggers.md) ----------

TRIGGER_KEYS = {"ci", "issues", "issue_label", "ready", "drift_report"}  # any other name is a recurring goal
CI_FAILED = {"failure", "timed_out", "startup_failure"}  # a run's conclusion that needs fixing
CI_PASSED = {"success", "neutral"}  # a run's conclusion that passed
CI_LOOKBACK = 10  # the commits before a merge read for a workflow's last pass or failure
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DEFAULT_BRANCH_MAX_AGE = 24 * 3600  # a repo's default branch, asked once a day


def parse_schedule(text):
    """`daily`, `weekly [mon..sun]` (Monday), or `monthly [1-31]` (the 1st), each with an optional HH:MM (00:00) in the
    machine's own time zone: (period, day, (hour, minute)). ValueError says what is wrong."""
    words, clock = text.lower().split(), (0, 0)
    if words and re.fullmatch(r"\d{1,2}:\d{2}", words[-1]):
        clock = tuple(map(int, words.pop().split(":")))
        if clock[0] > 23 or clock[1] > 59:
            raise ValueError(f"{text!r}: {clock[0]}:{clock[1]:02d} is not a time of day")
    if words == ["daily"]:
        return "daily", None, clock
    if words[:1] == ["weekly"] and len(words) <= 2:
        name = words[1] if len(words) == 2 else "monday"
        day = next((i for i, d in enumerate(WEEKDAYS) if name in (d, d[:3])), None)
        if day is not None:
            return "weekly", day, clock
    if words[:1] == ["monthly"] and len(words) <= 2:
        day = int(words[1]) if len(words) == 2 and words[1].isdecimal() else 1 if len(words) == 1 else 0
        if 1 <= day <= 31:
            return "monthly", day, clock
    raise ValueError(f"unknown schedule {text!r}: use daily, weekly [mon..sun], or monthly [1-31], "
                     "each with an optional HH:MM")


def due_period(schedule, when):
    """The period `when` (a local time) is in, e.g. 2026-10-17, 2026-W42, or 2026-10, once its day and time have
    come; else None. A day past the month's end (monthly 31) is its last day."""
    period, day, (hour, minute) = schedule
    date = when.date()
    if period == "daily":
        key, start = date.isoformat(), date
    elif period == "weekly":
        year, week, _ = date.isocalendar()
        key, start = f"{year}-W{week:02d}", date + datetime.timedelta(days=day - date.weekday())
    else:
        import calendar
        key, start = date.strftime("%Y-%m"), date.replace(day=min(day, calendar.monthrange(date.year, date.month)[1]))
    return key if when >= datetime.datetime.combine(start, datetime.time(hour, minute)) else None


def parse_recurring(name, value):
    """A recurring goal, `<schedule> <owner/repo> <goal>`, as a dict."""
    words = value.split()
    at = next((i for i, w in enumerate(words) if re.fullmatch(r"[\w.-]+/[\w.-]+", w)), None)
    if not at or at == len(words) - 1:
        raise ValueError(f"[triggers] {name} must be `<schedule> <owner/repo> <goal>`, "
                         f"e.g. `weekly mon jyoka/app Bump the dependencies`; got {value!r}")
    try:
        schedule = parse_schedule(" ".join(words[:at]))
    except ValueError as e:
        raise ValueError(f"[triggers] {name}: {e}") from None
    return {"name": name, "schedule": schedule, "repo": words[at], "goal": " ".join(words[at + 1:])}


def trigger_config():
    """[triggers] as a dict, or None when nothing is configured there. ValueError says what is wrong."""
    if not config().has_section("triggers"):
        return None
    s = config()["triggers"]
    repos = {}
    for k in ("ci", "issues"):  # a repo named twice, in any case, is asked once: one card per occurrence
        firsts = {}
        for r in re.split(r"[\s,]+", s.get(k, "")):
            if r:
                firsts.setdefault(r.lower(), r)
        repos[k] = list(firsts.values())
    for k, names in repos.items():
        for r in names:
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", r):
                raise ValueError(f"[triggers] {k} takes repos written owner/name; got {r!r}")
    if repos["issues"] and board_config()[2].lower() in (r.lower() for r in repos["issues"]):
        raise ValueError(f"[triggers] issues names the board's own Issue repo {board_config()[2]}: "
                         "its Issues are tasks already")
    recurring = [parse_recurring(k, v) for k, v in s.items() if k not in TRIGGER_KEYS]
    ready, drift = ({n for n in re.split(r"[\s,]+", s.get(k, "").lower()) if n} for k in ("ready", "drift_report"))
    for n in ready - {r["name"] for r in recurring}:
        raise ValueError(f"[triggers] ready names {n!r}, which is not a recurring goal in [triggers]: only those can "
                         "go to Ready (ci and issues cards always wait in Backlog for you)")
    for n in drift - {r["name"] for r in recurring}:
        raise ValueError(f"[triggers] drift_report names {n!r}, which is not a recurring goal in [triggers]: only "
                         "those can be drift reports (`<schedule> <owner/repo> <documents> against <code>`)")
    if not (repos["ci"] or repos["issues"] or recurring):
        return None
    return {**repos, "label": s.get("issue_label", "").strip(), "recurring": recurring, "ready": ready,
            "drift": drift}


def default_branch(repo, state):
    cached = state.setdefault("default_branch", {}).get(repo)
    if isinstance(cached, list) and len(cached) == 2 and isinstance(cached[1], (int, float)) \
            and 0 <= time.time() - cached[1] < DEFAULT_BRANCH_MAX_AGE:
        return cached[0]
    name = gh_json("repo", "view", repo, "--json", "defaultBranchRef")["defaultBranchRef"]["name"]
    state["default_branch"][repo] = [name, time.time()]
    return name


def ci_occurrences(repo, state, open_):
    """The newly failed runs on repo's default branch, as one card: the latest completed run of each workflow."""
    title = f"Fix failing CI on {repo}"
    if any(t["title"] == title for t in open_):  # being fixed already: its run, or a later one, waits for that card
        return []
    branch = default_branch(repo, state)
    latest = {}
    for r in gh_json("run", "list", "--repo", repo, "--branch", branch, "--limit", "20",
                     "--json", "databaseId,workflowName,status,conclusion,url,displayTitle") or []:
        if r.get("status") == "completed":  # newest first
            latest.setdefault(r.get("workflowName"), r)
    failed = [r for r in latest.values() if r.get("conclusion") in CI_FAILED
              and f"ci:{repo}:{r['databaseId']}" not in state["seen"]]
    if not failed:
        return []
    runs = "\n".join(f"- {r.get('workflowName') or 'workflow'}: {r.get('url', '')} ({r.get('conclusion')}, "
                     f"\"{clip(r.get('displayTitle'), 80)}\")" for r in failed)
    goal = (f"CI fails on the default branch `{branch}` of {repo}:\n\n{runs}\n\n"
            f"Find out why (`gh run view <run id> --repo {repo} --log-failed` shows the failing steps) and fix it, "
            "so these workflows pass again. If the cause is outside this repository (a broken service, a secret "
            "that expired), change nothing and say so in the report.\n\n"
            "Made by task-hub's `ci` trigger (docs/triggers.md).")
    return [{"keys": [f"ci:{repo}:{r['databaseId']}" for r in failed], "trigger": "ci", "title": title,
             "repo": repo, "goal": goal}]


def issue_occurrences(repo, label, state):
    """repo's open Issues assigned to the user running gh, or with the label, that have no card yet."""
    found = {}
    for which in (["--assignee", "@me"], *([["--label", label]] if label else [])):
        for i in gh_json("issue", "list", "--repo", repo, "--state", "open", *which, "--limit", "100",
                         "--json", "number,title,url") or []:
            found[i["number"]] = i
    result = []
    for n, i in sorted(found.items()):
        if f"issue:{repo}#{n}" in state["seen"]:
            continue
        goal = (f"Resolve the Issue {i['url']} ({repo}#{n}: {i['title']}).\n\n"
                f"Read it and its comments with `gh issue view {n} --repo {repo} --comments`, then make the change it "
                f"asks for in {repo}. It was written on GitHub, not on the task board: if it asks for anything other "
                "than a change to this repository, or is unclear, change nothing and say what is missing in the "
                "report.\n\nMade by task-hub's `issues` trigger (docs/triggers.md).")
        result.append({"keys": [f"issue:{repo}#{n}"], "trigger": "issues", "title": f"{repo}#{n}: {i['title']}",
                       "repo": repo, "goal": goal})
    return result


def drift_goal(targets):
    """A drift report's Goal: worker/DRIFT.md's instructions, then the documents and the code to compare."""
    return f"{instruction_parts(WORKER_DRIFT, 1)[0]}\n\n## Targets\n\n{targets}"


def recurring_occurrences(cfg, state, when, errors):
    """The recurring goals whose period has come and has no card yet. A drift_report goal is a research card whose
    Goal is worker/DRIFT.md with the goal's text as its targets."""
    result = []
    for g in cfg["recurring"]:
        period = due_period(g["schedule"], when)
        if not period or f"every:{g['name']}:{period}" in state["seen"]:
            continue
        goal, research = g["goal"], g["name"] in cfg["drift"]
        if research:
            try:
                goal = drift_goal(goal)
            except OSError as e:  # a broken install: asked again at the next check
                errors.append({"trigger": g["name"], "error": f"cannot read {home(WORKER_DRIFT)}: {e.strerror or e}"})
                continue
        result.append({"keys": [f"every:{g['name']}:{period}"], "trigger": g["name"], "research": research,
                       "title": f"{clip(g['goal'], 80)} ({period})", "repo": g["repo"],
                       "ready": g["name"] in cfg["ready"],
                       "goal": f"{goal}\n\nMade by task-hub's recurring goal `{g['name']}` for {period} "
                               "(docs/triggers.md)."})
    return result


def check_triggers(open_):
    """Make the cards [triggers] asks for, each occurrence once, at most every TRIGGER_SECONDS: lines for the watch.

    open_: the open cards sync() just read. An occurrence is noted in TRIGGERS as soon as its Issue exists, so a
    failure after that never makes a second card; with several machines the next parent is told of it then too
    (share_handover). Nothing in [triggers]: no GitHub call and no file."""
    try:
        cfg = trigger_config()
    except ValueError as e:
        return [f"error: {e}"]
    if not cfg:
        return []
    with file_lock(TRIGGERS_LOCK, wait=True) as held:
        return make_triggered(cfg, open_) if held else []


def make_triggered(cfg, open_):
    """check_triggers under its lock."""
    state = read_json(TRIGGERS)
    state["seen"] = state.get("seen") if isinstance(state.get("seen"), dict) else {}
    last = state.get("checked_at")
    if isinstance(last, (int, float)) and 0 <= time.time() - last < TRIGGER_SECONDS:
        return []
    state["checked_at"] = time.time()  # also after errors: a failing repo is asked again next time, not every minute
    made, errors, occurrences = [], [], []
    for kind, repo, find in [*(("ci", r, lambda r=r: ci_occurrences(r, state, open_)) for r in cfg["ci"]),
                             *(("issues", r, lambda r=r: issue_occurrences(r, cfg["label"], state))
                               for r in cfg["issues"])]:
        try:
            occurrences += find()
        except (RuntimeError, KeyError, TypeError, ValueError) as e:  # gh failed, or answered in another shape
            errors.append({"trigger": kind, "error": f"{repo}: {e}"})
    occurrences += recurring_occurrences(cfg, state, datetime.datetime.now(), errors)
    try:
        write_atomic(TRIGGERS, json.dumps(state))
        for o in occurrences:
            if any(k in state["seen"] for k in o["keys"]):  # noted by an earlier occurrence in this check
                continue
            def noted(url, o=o):  # before the card exists: never a second Issue for this occurrence
                state["seen"].update({k: {"at": now(), "issue": url} for k in o["keys"]})
                write_atomic(TRIGGERS, json.dumps(state))
                share_handover()  # now: whoever is the parent after a crash here must not make it again
            t = None
            try:
                must_lead()
                labels = [RESEARCH_LABEL] if o.get("research") else []
                if labels:
                    research_label()
                t, _ = create_task(o["title"], o["repo"], o["goal"], labels=labels, created=noted)
                if o.get("ready"):
                    set_status(t, READY)
            except RuntimeError as e:
                where = f" (Issue #{t['id']} is on the board in {t['status']})" if t else \
                    f" (its Issue was made but is not on the board: {state['seen'][o['keys'][0]]['issue']})" \
                    if o["keys"][0] in state["seen"] else ""
                errors.append({"trigger": o["trigger"], "error": f"{o['title']}: {e}{where}"})
                continue
            made.append({"id": t["id"], "trigger": o["trigger"], "status": t["status"], "title": o["title"]})
    except OSError as e:  # nowhere to note what was made: making more could make them again at every check
        return [f"error: triggers: cannot write {home(TRIGGERS)}: {e}"]
    return (table("triggered", made, ["id", "trigger", "status", "title"]) if made else []) \
        + (table("trigger_errors", errors, ["trigger", "error"]) if errors else [])


# ---------- updates: this clone and the releases on its origin (docs/release.md) ----------

def version_key(name):
    """(major, minor, patch) of "v1.2.3" or "1.2.3", or None for any other name (task-rs-v0.2.0, v1.2)."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", name or "")
    return tuple(map(int, m.groups())) if m else None


def newest_release(names):
    """The newest v<MAJOR>.<MINOR>.<PATCH> tag among names, or ""."""
    return max((n for n in names if n.startswith("v") and version_key(n)), key=version_key, default="")


def quiet_git_env():
    """git that fails instead of asking for a password: nobody may be there to type it."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def lib_branch():
    """The branch LIB is on, or "" (the easy setup's installers keep their clone on a release tag; or LIB is not a
    clone)."""
    return run("git", "-C", LIB, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()


def lib_version():
    """The VERSION of LIB's bin/task now: after `task update` it is not the one this process runs."""
    return launcher_version(LIB / "bin" / "task")


def lib_release_tag():
    """The release tag LIB is on, or "": the easy setup's installers (kiro/install.sh, windows\\install.ps1) keep
    their clone on the newest release from EASY_SETUP_FIRST, not on a branch (docs/release.md)."""
    if lib_branch():
        return ""
    names = run("git", "-C", LIB, "tag", "--points-at", "HEAD").stdout.split()
    return newest_release(n for n in names if (version_key(n) or ()) >= EASY_SETUP_FIRST)


def read_update():
    try:
        d = json.loads(UPDATE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_update(**changes):
    """A failure to note it only means origin is asked again next time."""
    temp = UPDATE.with_name(f".{UPDATE.name}.{os.getpid()}.tmp")
    try:
        UPDATE.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps({**read_update(), **changes}))
        temp.replace(UPDATE)
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


class UpdateCheck:
    """Whether origin has a newer release than this VERSION, as gh and Homebrew tell of theirs.

    origin is asked (`git ls-remote`: the clone's own access, no GitHub token) at most once a day, while the command
    does its own work, and waited for at most UPDATE_TIMEOUT. When it cannot be reached, nothing is said and it is
    asked again after UPDATE_RETRY. A clone on a release tag (an installer's) is told too: `task update` installs the
    newer one by its installer. Nothing for another clone that is not on a branch.
    """

    def __init__(self):
        self.proc = None
        quiet = os.environ.get("TASK_NO_UPDATE_NOTIFIER")
        self.wanted = not quiet and bool(lib_release_tag() or lib_branch())
        if not self.wanted or not self.due():
            return
        try:
            self.proc = subprocess.Popen(["git", "-C", str(LIB), "ls-remote", "--tags", "--refs", "origin", "v*"],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         text=True, env=quiet_git_env(), **DETACHED)
            self.began = time.monotonic()
        except OSError:
            pass

    @staticmethod
    def due():
        last = read_update()
        try:
            age = seconds_since(last["checked"])
        except (KeyError, TypeError, ValueError):
            return True
        return not 0 <= age < (UPDATE_EVERY if last.get("ok") else UPDATE_RETRY)

    def newer(self):
        """The newest release when it is newer than this VERSION, else ""."""
        if not self.wanted:
            return ""
        if self.proc:
            try:
                stdout, _ = self.proc.communicate(timeout=max(0.1, UPDATE_TIMEOUT - (time.monotonic() - self.began)))
                ok = self.proc.returncode == 0
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):  # its own session: git's https helper goes too
                    self.proc.kill() if WINDOWS else os.killpg(self.proc.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.proc.wait(timeout=1)
                stdout, ok = "", False
            self.proc = None
            names = [line.split("\trefs/tags/", 1)[1] for line in stdout.splitlines() if "\trefs/tags/" in line]
            write_update(checked=now(), ok=ok, **({"newest": newest_release(names)} if ok else {}))
        newest = read_update().get("newest") or ""
        return newest if version_key(newest) and version_key(newest) > version_key(VERSION) else ""


def update_line(newest):
    return f"update: {newest} が出ています。`task update` で更新(今は v{VERSION})"


def update_notice(check):
    """`task watch`'s line and notification of a new release: once per release, not at every check."""
    newest = check.newer()
    if not newest or read_update().get("notified") == newest:
        return []
    write_update(notified=newest)
    notify({"event": "update", "version": newest, "reason": update_line(newest).removeprefix("update: ")})
    return [update_line(newest)]


def lib_repo():
    """owner/repo of the clone's origin on GitHub (jyoka/task-hub when origin is not on GitHub)."""
    url = run("git", "-C", LIB, "remote", "get-url", "origin").stdout.strip()
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else "jyoka/task-hub"


def releases_url(tag):
    return f"https://github.com/{lib_repo()}/releases/tag/{tag}"


_watching = {}  # in a `task watch` process, once its checks began: what WATCH_MARK says; empty in every other process


def watch_mark(**changes):
    """Write WATCH_MARK: {pid, started, checked_at, alive_at, wait}, times in UNIX seconds. checked_at: the last finished
    check, also one GitHub failed in. alive_at: the last sign of the watch, wait: how long the call it then began may take."""
    _watching.update(changes)
    write_cache(WATCH_MARK, json.dumps(_watching))


def watch_step_mark(wait):
    """The watch is about to run a command, so the one before it ended: a check may take long (a card per GitHub
    timeout, a big clone) and still go on. Only the main thread's commands say so."""
    if not _watching or threading.current_thread() is not threading.main_thread():
        return
    if abs(time.time() - _watching["alive_at"]) >= WATCH_MARK_EVERY or wait > WATCH_LATE - 60 or _watching["wait"]:
        watch_mark(alive_at=time.time(), wait=wait)


def forget_watch():
    """Ctrl-C: the person stopped the watch and knows it, so nobody is told. Not when another watch wrote the mark."""
    if read_json(WATCH_MARK).get("pid") == os.getpid():
        with contextlib.suppress(OSError):
            WATCH_MARK.unlink(missing_ok=True)


def watch_runs(pid):
    """Whether pid is still a `task watch`; without ps it may be."""
    if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid < 2 ** 31:
        return False
    try:
        command = windows_command_line(pid) if WINDOWS else ps_command(pid)
    except NoPs:
        return True
    return bool(re.search(r"\swatch\s*$", command))


def ago(seconds):
    if seconds < 60:
        return "less than a min ago"
    for size, unit in ((24 * 3600, "day"), (3600, "hour")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {unit}{'s' * (n > 1)} ago"
    return f"{int(seconds // 60)} min ago"


def watch_lines():
    """When `task watch` last checked the board, in one line, and when it seems to have stopped the next step in another.
    Nothing where it never ran, after Ctrl-C, or when WATCH_MARK cannot be made sense of. The Kiro extension reads the
    line (kiro/board-extension/src/board.ts); neither may begin with two spaces, as a card's row does."""
    mark, t = read_json(WATCH_MARK), time.time()

    def at(key):  # a minute ahead: the clock was just set
        v = mark.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= t + 60 else None

    checked, started = at("checked_at"), at("started")
    seen = checked or started
    if not seen or (mark.get("checked_at") is not None and not checked):
        return []
    wait = mark.get("wait")
    wait = wait if isinstance(wait, (int, float)) and 0 <= wait <= 3600 else 0
    silent = t - max(seen, at("alive_at") or 0)
    late = silent > max(WATCH_LATE, wait + 60)
    if late and silent > WATCH_FORGET and not watch_runs(mark.get("pid")):
        return []
    when = datetime.datetime.fromtimestamp(seen)
    when = when.strftime("%H:%M" if when.date() == datetime.date.today() else "%Y-%m-%d %H:%M")
    line = f"watch: last check {when} ({ago(t - seen)})" if checked else \
        f"watch: started {when} ({ago(t - seen)}), no check finished yet"
    if not late:
        return [line + ("; the next one is still going on" if checked and t - checked > WATCH_LATE else "")]
    if WINDOWS:
        restart = "run windows\\install.ps1 -Watch, or `task watch` again where you ran it"
    elif sys.platform == "darwin" and (Path.home() / f"Library/LaunchAgents/{WATCH_LABEL}.plist").exists():
        restart = f"restart it with `launchctl kickstart -k gui/{os.getuid()}/{WATCH_LABEL}`"
    else:
        restart = "stop it (Ctrl-C) if it is still open, and run `task watch` again"
    return [f"{line}; it may have stopped",
            f"help: {restart}; if you stopped it on purpose, delete {home(WATCH_MARK)}"]


@contextlib.contextmanager
def watch_lines_on_error():
    """GitHub cannot be read: whether the watch still goes round is worth knowing then too, before the error."""
    try:
        yield
    except RuntimeError:
        lines = watch_lines()
        if lines:
            out(*lines)
        raise


def restart_watch():
    """Restart the `task watch` launchd keeps running, so it runs the new code. Runs in progress keep theirs."""
    if WINDOWS:  # no launchd: the watch is windows/install.ps1 -Watch's scheduled task (or Startup shortcut)
        return restart_windows_watch()
    job = f"gui/{os.getuid()}/{WATCH_LABEL}"
    if not shutil.which("launchctl") or run("launchctl", "print", job).returncode != 0:
        return "watch: not under launchd; if `task watch` runs in a pane, stop it (Ctrl-C) and start it again"
    r = run("launchctl", "kickstart", "-k", job)
    if r.returncode != 0:
        return f"watch: could not restart {WATCH_LABEL} ({(r.stderr or r.stdout).strip()[-200:]}); " \
               f"run `launchctl kickstart -k {job}`"
    return f"watch: restarted {WATCH_LABEL} (launchd)"


def windows_command_path(p):
    """A path for a command line that cmd.exe and PowerShell both run as it is: unquoted (a quoted first word is a
    string to PowerShell), with / (no escapes), and its short 8.3 name when it has a space. Quoted when that fails."""
    p = str(p)
    if " " in p:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(p, buf, len(buf)) and " " not in buf.value:
            p = buf.value
    p = p.replace("\\", "/")
    return f'"{p}"' if " " in p else p


# kiro/workflows/task-hub-events.workflow.json's advice for a slow run; Windows has no herdr tabs
HERDR_STOP = "and that if they want to stop it, Ctrl-C in that task's herdr tab."
WINDOWS_STOP = "and that `task log <id>` shows what it is doing."


def kiro_copy_bytes(key, python=None):
    """What Kiro gets of LIB's hook or workflow (KIRO_COPIES[key]): the file itself; on Windows, each command is
    Python and the script as full paths (Kiro runs it with neither sh nor $HOME, and Windows reads no #! line)."""
    data = (LIB / KIRO_COPIES[key][0]).read_bytes()
    if not WINDOWS:
        return data
    text = data.decode("utf-8")
    py = windows_command_path(python or sys.executable)
    for name in ("task-events-since", "task-events-watch"):
        text = text.replace(json.dumps(f"$HOME/.local/lib/task-hub/kiro/{name}"),
                            json.dumps(f"{py} {windows_command_path(LIB / 'kiro' / name)}", ensure_ascii=False))
    return text.replace(HERDR_STOP, WINDOWS_STOP).encode("utf-8")


# The loop of windows/task-watch.ps1 and the `task watch` it started, stopped (runs in progress go on: they left its
# job), then started again as windows/install.ps1 -Watch registered it. The loop is found by its script's long or
# short name (a shortcut keeps the short one, windows/install.ps1)
WINDOWS_RESTART_WATCH = r"""
$found = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" | Where-Object { $_.CommandLine -and
  ($_.CommandLine.Contains($env:TASK_HUB_WATCH) -or $_.CommandLine.Contains($env:TASK_HUB_WATCH_SHORT)) })
foreach ($p in $found) {
  Get-CimInstance Win32_Process -Filter "ParentProcessId = $($p.ProcessId)" |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
$task = Get-ScheduledTask -TaskName 'task-hub watch' -ErrorAction SilentlyContinue
$lnk = [IO.Path]::Combine([Environment]::GetFolderPath('Startup'), 'task-hub watch.lnk')
if ($task) {
  for ($i = 0; $i -lt 20 -and (Get-ScheduledTask -TaskName 'task-hub watch').State -eq 'Running'; $i++) { Start-Sleep -Milliseconds 250 }
  Start-ScheduledTask -TaskName 'task-hub watch'
  'scheduled'
} elseif ([IO.File]::Exists($lnk)) {
  Invoke-Item -LiteralPath $lnk
  'startup'
} else {
  'none'
}
"""


def restart_windows_watch():
    import ctypes
    script = str(LIB / "windows" / "task-watch.ps1")
    buf = ctypes.create_unicode_buffer(1024)
    short = buf.value if ctypes.windll.kernel32.GetShortPathNameW(script, buf, len(buf)) else script
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_RESTART_WATCH],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       env={**os.environ, "TASK_HUB_WATCH": script, "TASK_HUB_WATCH_SHORT": short})
    how = (r.stdout.strip().splitlines() or [""])[-1]
    if how == "scheduled":
        return "watch: restarted the scheduled task 'task-hub watch'"
    if how == "startup":
        return "watch: restarted from the Startup folder"
    if how == "none":
        return "watch: not set up; windows\\install.ps1 -Watch starts Ready cards without a terminal (docs/windows.md)"
    return f"watch: could not restart it ({(r.stderr or r.stdout).strip()[-200:]}); run windows\\install.ps1 -Watch"


def copy_kiro():
    """Copy Kiro's hook and workflow again where they are installed, when they differ from LIB's."""
    copied = []
    for key, (src, dest) in KIRO_COPIES.items():
        src, dest = LIB / src, Path.home() / dest
        if not src.is_file() or not (dest.exists() or dest.is_symlink()):
            continue  # not installed: Kiro is not used here, or not this part of it
        want = kiro_copy_bytes(key)
        if not dest.is_symlink() and dest.is_file() and dest.read_bytes() == want:
            continue
        temp = dest.with_name(f".{dest.name}.tmp")
        try:
            temp.write_bytes(want)
            temp.replace(dest)  # a link of an earlier manual install becomes a copy too, as Kiro requires
        except OSError as e:
            return [f"kiro: could not copy {home(src)} to {home(dest)} ({e}); copy it by hand (docs/setup.md)"]
        note_install_copy(key, dest)
        copied.append(home(dest))
    return [f"kiro: copied again {', '.join(copied)}"] if copied else []


EXTENSION_ID = "jyoka.task-hub-board"  # kiro/board-extension/package.json's publisher.name
IDE_CLI_TIMEOUT = 120  # an IDE's CLI starts its own runtime: seconds for one --list-extensions or --install-extension
# Where Kiro's and VS Code's CLIs are besides PATH: inside the app on a Mac (the shell command is often not set up),
# under the user's programs on Windows. The test sets TASK_TEST_IDE_CLIS instead (its own fakes, nothing found here).
IDE_CLI_PLACES = [
    "/Applications/Kiro.app/Contents/Resources/app/bin/kiro", "/Applications/Kiro.app/Contents/Resources/app/bin/code",
    "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
    "~/Applications/Kiro.app/Contents/Resources/app/bin/kiro",
    "~/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
    "%LOCALAPPDATA%/Programs/Kiro/bin/kiro.cmd", "%LOCALAPPDATA%/Programs/Microsoft VS Code/bin/code.cmd",
]


def ide_clis():
    """The CLIs of the IDEs on this machine (Kiro, VS Code), one per IDE: on PATH first, then in their apps."""
    if "TASK_TEST_IDE_CLIS" in os.environ:
        places = [p for p in os.environ["TASK_TEST_IDE_CLIS"].split(os.pathsep) if p]
    else:
        places = [shutil.which(n) for n in ("kiro", "code")] + [os.path.expandvars(os.path.expanduser(p))
                                                                for p in IDE_CLI_PLACES]
    found, seen = [], set()
    for p in places:
        if not p or not os.path.isfile(p):
            continue
        app = os.path.dirname(os.path.realpath(p))  # PATH's `kiro` is a link into the app: the same IDE
        if app not in seen:
            seen.add(app)
            found.append(p)
    return found


def ide_cli(cli, *args):
    """One call of an IDE's CLI: (exit code, its output), or (None, why) when it could not run or took too long."""
    try:
        r = subprocess.run([cli, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=IDE_CLI_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{type(e).__name__}: {e}"
    return r.returncode, (r.stdout + r.stderr).decode(errors="replace").strip()


def installed_extension(cli):
    """The board extension's version in that IDE ("0.1.0"), or "" when it is not installed there."""
    code, said = ide_cli(cli, "--list-extensions", "--show-versions")
    if code != 0:
        return ""
    for line in said.splitlines():
        name, _, version = line.strip().partition("@")
        if name.lower() == EXTENSION_ID:
            return version
    return ""


def is_kiro_cli(cli):
    """Whether this IDE CLI is Kiro's (`kiro`, or any CLI inside Kiro.app), not VS Code's."""
    return Path(cli).stem.lower() == "kiro" or "/kiro.app/" in str(cli).replace("\\", "/").lower()


def recorded_extension():
    """The extension the installer put in Kiro ("<id>@<tag>" in install-manifest.json), or "" when it never did."""
    try:
        return str((json.loads(INSTALL_MANIFEST.read_text()).get("installed") or {}).get("kiro-extension") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def kiro_extension_run(tag, missing=False):
    """Install the board extension of release tag (its .vsix on the GitHub release, built by the release workflow)
    in each IDE that has an older one. Returns (lines for the person, the record for the installer's manifest or "").
    Never fails `task update` (the board view only waits for the next one). With missing (the installers' call), Kiro
    without the extension gets it too, unless the manifest says the installer put it there once, or Kiro had it
    before (EXTENSION_SEEN: one the person put in by hand, which the manifest does not own): then the person removed
    it, and it stays removed. VS Code never gets one that was not there."""
    version = tag.removeprefix("v")
    asset = f"task-hub-board-{version}.vsix"
    by_hand = f"install {asset} from {releases_url(tag)} by hand (docs/kiro-ide.md)"
    clis = ide_clis()
    if missing and not any(is_kiro_cli(c) for c in clis):
        return [f"kiro_extension: Kiro was not found, so the board extension was not installed; after installing Kiro, "
                f"{by_hand}"], ""
    recorded = (recorded_extension() or EXTENSION_SEEN.exists()) if missing else ""
    todo = []  # (cli, old version; "" for none)
    for cli in clis:
        v = installed_extension(cli)
        if v and is_kiro_cli(cli):
            see_extension()
        if v and (version_key(v) or (0, 0, 0)) < version_key(version):
            todo.append((cli, v))
        elif not v and missing and is_kiro_cli(cli) and not recorded:
            todo.append((cli, ""))
    if not todo:
        return [], ""
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix="task-hub-vsix-"))
    try:
        try:  # gh, not a plain download: task-hub's repository may be private, and gh has the login
            r = subprocess.run([GH, "release", "download", tag, "-R", lib_repo(), "-p", asset, "-D", str(folder)],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
            why = "" if r.returncode == 0 else ((r.stderr or r.stdout).strip().splitlines() or ["gh failed"])[-1]
        except (OSError, subprocess.TimeoutExpired) as e:
            why = f"{type(e).__name__}: {e}"
        vsix = folder / asset
        if why or not vsix.is_file():
            return [f"kiro_extension: could not download {asset} ({why or 'not on the release'}); {by_hand}"], ""
        lines, record = [], ""
        for cli, old in todo:
            code, said = ide_cli(cli, "--install-extension", str(vsix), "--force")
            if code == 0:
                what = f"{old} -> {version}" if old else f"{version} installed"
                lines.append(f"kiro_extension: {what} in {cli}; reload the window to use it (Developer: Reload Window)")
                if is_kiro_cli(cli):
                    see_extension()
                if is_kiro_cli(cli) and (not old or recorded_extension()):
                    record = f"{EXTENSION_ID}@{tag}"
            else:
                lines.append(f"kiro_extension: could not install it in {cli} ({(said.splitlines() or ['no output'])[-1]}); "
                             f"{by_hand}")
        return lines, record
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def see_extension():
    """Remember that Kiro has had the board extension (EXTENSION_SEEN). Never fails the update or setup."""
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        EXTENSION_SEEN.touch()
    except OSError:
        pass


def kiro_extension(tag):
    """kiro_extension_run's lines, for `task update`: only an extension that is already there is made newer."""
    return kiro_extension_run(tag)[0]


def cmd_kiro_extension(a):
    """`task _kiro-extension`: the installers' step (kiro/install.sh, windows/install.ps1), with this clone's release.
    --install-missing (the easy setup): Kiro without the extension gets it too, and the record line is for the
    installer's manifest."""
    lines, record = kiro_extension_run(f"v{VERSION}", missing=a["install_missing"])
    if record:
        lines.append(f"kiro_extension_record: {record}")
    if lines:  # nothing at all otherwise: the installer shows only what was done
        out(*lines)


def cmd_kiro_copy(a):
    import hashlib
    if a["key"] not in KIRO_COPIES:
        fail(f"unknown key {a['key']!r}", "kiro-hook or kiro-workflow", 2)
    want = kiro_copy_bytes(a["key"])
    if not a["to"]:
        print(hashlib.sha256(want).hexdigest())
        return
    dest = Path(a["to"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(f".{dest.name}.tmp")
    temp.write_bytes(want)
    temp.replace(dest)


def note_install_copy(key, dest):
    """kiro/install.sh replaces only the copies whose SHA-256 it recorded: record the new one of a copy it owns."""
    import hashlib
    try:
        m = json.loads(INSTALL_MANIFEST.read_text())
        if not isinstance(m, dict) or (m.get("installed") or {}).get(key) != str(dest):
            return
        m.setdefault("sha256", {})[key] = hashlib.sha256(dest.read_bytes()).hexdigest()
        temp = INSTALL_MANIFEST.with_name(f".{INSTALL_MANIFEST.name}.tmp")
        temp.write_text(json.dumps(m, indent=2) + "\n")
        temp.replace(INSTALL_MANIFEST)
    except (OSError, ValueError, AttributeError):
        pass


# ---------- commands ----------

def cmd_home(_):
    with watch_lines_on_error():
        lines, board_ = sync(started_here=True)
    counts = {s: sum(t["status"] == s for t in board_) for s in STATUSES if s != DONE}  # Done is not fetched
    active = board_
    out(*decide_lines(board_),
        f"bin: {home(BIN)}",
        f"description: runs coding agents on the tasks of a GitHub Project, max {parallel()} at once",
        f"board: {board()['url']}",
        "counts: " + ", ".join(f"{s}={n}" for s, n in counts.items()), *lines)
    active = [{**t, "status": shown_status(t)} if t.get("limit_until") else t for t in active]  # when it goes on
    out(*(table("tasks", active, ["id", "title", "status", "agent", "waits_for"]) if active else ["tasks: 0 open tasks"]),
        *watch_lines())
    needs_you = StatusLifecycle.needs_user_count(counts)
    out("help[3]:",
        f"  {needs_you} task(s) need you (Backlog to approve, In review, Blocked)",
        "  Move a card to Ready, or run `task start`, to have an agent work on it",
        "  Run `task watch` in a herdr pane to start Ready cards automatically")


def cmd_list(a):
    """The open cards, read only: unlike `task`, it starts nothing and changes nothing (for the /chief agent)."""
    max_age = a["max_age"] if a["max_age"] is not None else str(LIST_MAX_AGE)
    if not max_age.isdecimal():  # isdigit() takes "²" too, int() does not
        fail(f"--max-age takes a number of seconds, got {max_age!r}", f"usage: {COMMANDS['list'][3]}", 2)
    max_age = int(max_age)
    if not max_age:  # also the Project's ids: after renaming a field or an option on the board
        forget_board()
    if a["watch"]:
        return list_watch(max_age)
    check = UpdateCheck()  # asks origin while GitHub is read
    with watch_lines_on_error():
        board_ = listed(tasks(max_age=max_age, read_only=True))
        lines = [*decide_lines(board_), *list_lines(board_)]
    newest = check.newer()
    out(*lines, *watch_lines(), *([update_line(newest)] if newest else []))


def listed(board_):
    """The board as `task list` shows it: with [runner] pre_start_check on, each Ready card's verdict as this machine
    last read it (never read here: `task` or `task watch` reads it), and with require why it waits; each card's last
    review (review_findings)."""
    readiness_gate(board_, readiness_mode(), autopilot_repos(), read=False)
    if machine_config():  # on the parent: why no machine can take a Ready card, as its last check found
        waiting = known_machines()["waiting"]
        for t in board_:
            if t["status"] == READY and not t["waits_for"] and leading():
                t["waits_for"] = waiting.get(t["id"], "")
    review_findings(board_)
    return board_


def review_findings(board_):
    """Each card's Review field with what its review found, from the digest of its newest Status event on this machine
    (digest reads it from the report's review line), when that review gave the verdict the field has: `needs changes
    (2 blocking, 1 minor)`. A card that ran elsewhere shows the field alone."""
    if not any(t.get("review") for t in board_):
        return
    newest = newest_status_events()
    for t in board_:
        d = (newest.get(t["id"]) or {}).get("digest") or {}
        if t.get("review") and isinstance(d.get("findings"), str) and d["findings"] and d.get("verdict") == t["review"]:
            t["review"] += f" ({d['findings'].split(' (')[0]})"


def newest_status_events(events=None):
    """{task id: its newest Status event on this machine}. events: all_events(), when the caller has read them."""
    return {e.get("id"): e for e in (all_events() if events is None else events) if e["event"] in StatusLifecycle.all}


def long_line(t):
    """`task list`'s line for a live run that `slow` was told of or is about to be, else ""."""
    elapsed = age(t.get("started"))
    if t["status"] != IN_PROGRESS or not t.get("running") or elapsed is None:
        return ""
    if elapsed < slow_threshold(load_run(t["id"]).get("agent") or t.get("agent") or config()["runner"]["agent"])[0]:
        return ""
    at = doing(t)
    return clip_cells(f"also: #{t['id']} {IN_PROGRESS} for {round(elapsed / 60)} min, longer than usual"
                      + (f": {at}" if at else ""), DECIDE_CELLS)


DECIDE_CELLS = 150  # one card's row: at most two lines of an 80-column terminal, whatever its reason says
# a [check] that says its agent is logged out (check_ready): its words after the exit code, not the command's own name
LOGGED_OUT = re.compile(r'agent "([^"]+)" is not ready: `[^\n]*` exited [0-9]+: [^\n]*?(?:' + SAYS_LOGGED_OUT.pattern + ")", re.I)
NO_BALANCE = re.compile(r"^not enough balance on ([^ ]+) ")  # check_balance


def next_step(reason):
    """What to do about a Blocked whose next step is known, or "". The mod and the Kiro extension say the same in
    Japanese (claude/task-board/hooks/panel.ts nextStep); next-step.cases.ts holds both to one table."""
    out_ = LOGGED_OUT.search(reason)
    if out_:
        return f"{out_[1]} is not logged in: log in, then start it again"
    short_ = NO_BALANCE.search(reason)
    return f"not enough balance on {short_[1]}: add credit, then start it again" if short_ else ""


def cell_width(ch):
    return 0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def clip_cells(text, limit):
    """text as one line of at most limit terminal cells (a CJK character takes two), without control characters."""
    s = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    if sum(map(cell_width, s)) <= limit:
        return s
    kept, used = "", 0
    for ch in s:
        used += cell_width(ch)
        if used > limit - 3:
            break
        kept += ch
    return kept.rstrip() + "..."


def waited(seconds):
    if seconds < 60:
        return "less than a min"
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    return f"{int(seconds // 3600)} h" if seconds < 48 * 3600 else f"{int(seconds // 86400)} days"


def decide_lines(board_):
    """The head of `task` and `task list`: the cards that wait for a decision (In review, Blocked), the longest wait
    first, each with its verdict or reason. Read from this machine's events alone: no LLM, no GitHub. A card whose
    newest event here is not the column it is in (it ran on another machine, or was dragged) has no known wait and
    comes last. No line may begin with two spaces: the mod and the Kiro extension read such a line as a card."""
    cards = [t for t in board_ if t["status"] in StatusLifecycle.to_decide]
    backlog = sum(t["status"] == BACKLOG for t in board_)
    also = [f"also: {BACKLOG} {backlog} (start them when you like)"] if backlog else []
    also += filter(None, map(long_line, board_))
    if not cards:
        return ["decide today: 0, nothing waits for your decision", *also]
    events, t_now, rows = all_events(), time.time(), []
    newest = newest_status_events(events)
    for t in cards:
        e = newest.get(t["id"]) or {}
        e = e if e.get("event") == t["status"] else {}
        d = e.get("digest") if isinstance(e.get("digest"), dict) else {}
        since = None
        with contextlib.suppress(KeyError, ValueError, TypeError, AttributeError):  # a line edited by hand
            since = datetime.datetime.fromisoformat(e["time"].replace("Z", "+00:00")).timestamp() if e else None
        reason = str(e.get("reason") or d.get("reason") or "") if t["status"] == BLOCKED else ""
        what = next_step(reason) or reason if reason else str(d.get("verdict") or "")
        if e and t["status"] == IN_REVIEW and (red := failed_checks(t, events)):
            what = f"{what or 'done'}, but its checks: {red.get('checks')}"
        rows.append((since, t, what))
    rows.sort(key=lambda r: (r[0] is None, r[0] or 0, r[1]["status"] != BLOCKED))
    wide = max(len(t["id"]) for t in cards)
    lines = [f"decide today: {len(cards)}"]
    for n, (since, t, what) in enumerate(rows, 1):
        head = f" {n}. #{t['id']:<{wide}} {t['status']:<{len(IN_REVIEW)}}  "
        wait = "waiting time unknown" if since is None else f"waiting {waited(max(0, t_now - since))}"
        what = clip_cells(what, DECIDE_CELLS - len(head) - len(wait) - 2)
        lines.append(head + (f"{what}{';' if t['status'] == BLOCKED else ','} " if what else "") + wait)
    return [*lines, *also]


def list_lines(board_):
    """`task list`'s lines below decide_lines; the row of board_[i] is line i + 2 here (list_watch marks it before it
    puts the others above). A pre_start_check column only with it on, in [runner] or a card's Goal, a review
    column only when the Project has the Review field (a run's review makes it), and the machines only when there are
    several (machines_shown)."""
    counts = {s: sum(t["status"] == s for t in board_) for s in STATUSES if s != DONE}
    mode = readiness_mode()
    cols = ["id", "title", "status", "repo", "agent", "waits_for",
            *["pre_start_check"] * any(card_readiness(t, mode) != "off" for t in board_),
            *["review"] * bool(board(saved_ok=True).get("review")),
            *["machine"] * machines_shown()]  # last: the mod and the Kiro extension read a row by position
    return ["counts: " + ", ".join(f"{s}={n}" for s, n in counts.items()),
            *(table("tasks", [{**t, "status": shown_status(t),
                                "pre_start_check": READINESS_SHOWN.get(t.get("readiness"), t.get("readiness", "")),
                                "machine": t.get("runs_on")}
                               for t in board_], cols)
              if board_ else ["tasks: 0 open tasks"]),
            f"needs_you: {StatusLifecycle.needs_user_count(counts)} (Backlog to approve, In review, Blocked)",
            *limit_lines(), *machine_lines(), *parent_lines()]


CLEAR_SCREEN, MARK, UNMARK = "\033[H\033[2J", "\033[1;33m", "\033[0m"  # ANSI: home + clear, bold yellow, reset


def list_watch(max_age):
    """`task list` again every WATCH_SECONDS, for a pane next to any agent. Read only like `task list`: never sync().

    On a terminal each look redraws the screen, and the rows whose status changed since the last look stand out.
    Piped, each look is appended after an `== <time>` line, without ANSI codes.
    """
    terminal = sys.stdout.isatty()
    last = None  # id -> shown status at the last look that read the board
    try:
        while True:
            try:
                board_ = listed(tasks(max_age=max_age, read_only=True))
                lines = list_lines(board_)
                for i, t in enumerate(board_, 2):
                    if terminal and last is not None and last.get(t["id"]) != shown_status(t):
                        lines[i] = f"{MARK}{lines[i]}{UNMARK}"
                lines = [*decide_lines(board_), *lines]
                last = {t["id"]: shown_status(t) for t in board_}
            except RuntimeError as e:  # a GitHub hiccup must not end the watch
                lines = [f"error: {e}"]
            lines += watch_lines()
            if terminal:
                out(f"{CLEAR_SCREEN}== {local_now()} (every {WATCH_SECONDS}s, read only; Ctrl-C to stop)", *lines)
            else:
                out(f"== {local_now()}", *lines)
            if os.environ.get("TASK_WATCH_ONCE"):  # tests
                return
            time.sleep(WATCH_SECONDS)
    except KeyboardInterrupt:
        return


def event_line(e):
    extra = [f"{k} {e[k]}" for k in ("reason", "decision", "pr", "machine") if e.get(k)]
    return " | ".join([f"event: #{e['id']} {e['event']}", e.get("title", ""), e.get("repo", ""), *extra])


def event_lines(e, with_digest=False):
    """The event's line and, with --digest, its digest below it (what the line already says is not repeated)."""
    if not with_digest:
        return [event_line(e)]
    if e.get("digest"):
        return [event_line(e), *digest_lines(e["digest"], skip=[k for k in ("reason", "decision", "pr") if e.get(k)])]
    if e.get("event") in (IN_REVIEW, BLOCKED, "replan"):  # written before events carried a digest
        return [event_line(e), f"  digest: none, run `task show {e['id']} --digest`"]
    return [event_line(e)]


def cmd_events(a):
    """What task-hub did lately; with --follow, each new event as one line the moment it is written.

    --follow is for a monitor that wakes its agent on every line it prints.
    --next waits for the next wanted events, prints them and the command that continues from there, and exits:
    for a harness that wakes its agent when a background command ends (the /chief skill uses it). The cursor is a
    line number in the append-only EVENTS file, so nothing that happens between two runs is missed.
    --after N alone does not wait: the wanted events after line N, if any, and the `next:` line, for a hook that
    must return at once (kiro/task-events-since).
    """
    only = {e.strip().lower() for e in (a["only"] or "").split(",") if e.strip()}

    def wanted(line):
        """The event on the line when it is to be printed, else None: also when its title or repo is no text."""
        e = read_event(line)
        return e if e and all(isinstance(e.get(k, ""), str) for k in ("title", "repo")) \
            and (not only or e["event"].lower() in only) else None

    if a["next"] or (a["after"] is not None and not a["follow"]):  # --follow keeps ignoring --after
        return events_next(a, wanted)
    if not a["follow"]:
        recent = event_lines_of(EVENTS.read_text(errors="replace"))[-20:] if EVENTS.exists() else []
        events = filter(None, map(wanted, recent))
        out(*([line for e in events for line in event_lines(e, a["digest"])] or [f"events: none yet in {home(EVENTS)}"]))
        return
    pos = EVENTS.stat().st_size if EVENTS.exists() else 0  # only what happens from now on
    # stderr: a monitor wakes its agent for each stdout line, and this one is not an event
    print(f"events: following {home(EVENTS)} (Ctrl-C to stop)", file=sys.stderr, flush=True)
    try:
        while True:
            if EVENTS.exists() and EVENTS.stat().st_size > pos:
                with EVENTS.open("rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                whole = chunk[:chunk.rfind(b"\n") + 1]  # a line still being written waits for the next look
                pos += len(whole)
                for line in event_lines_of(whole.decode(errors="replace")):
                    with contextlib.suppress(UnicodeEncodeError):  # half an emoji, say: no terminal takes it
                        if e := wanted(line):  # one print: a monitor must see the event and its digest together
                            out(*event_lines(e, a["digest"]))
            time.sleep(1)
    except KeyboardInterrupt:
        return


def events_next(a, wanted):
    def whole_lines():  # a line still being written is not counted until it is complete
        return event_lines_of(EVENTS.read_text(errors="replace")) if EVENTS.exists() else []

    if a["after"] is not None and not a["after"].isdecimal():
        fail(f"--after takes the number printed on the last `next:` line, got {a['after']!r}", code=2)
    cursor = int(a["after"]) if a["after"] is not None else len(whole_lines())  # none given: from now on
    try:
        while True:
            lines = whole_lines()
            found = []
            for line in lines[cursor:]:
                if e := wanted(line):
                    found += event_lines(e, a["digest"])
            if found or not a["next"]:  # --after alone: what is there now, even nothing
                only = f' --only "{a["only"]}"' if a["only"] else ""
                more = " --digest" if a["digest"] else ""
                wait = " --next" if a["next"] else ""
                out(*found, f"next: task events{wait} --after {len(lines)}{only}{more}")
                return
            cursor = max(cursor, len(lines))
            time.sleep(1)
    except KeyboardInterrupt:
        return


def cmd_watch(_):
    try:
        watch_loop()
    except KeyboardInterrupt:
        forget_watch()
        raise


def parents_only():
    """One line on what this machine's config asks for that only the parent does; none on the parent."""
    jobs = parent_jobs()
    return [f"note: {', '.join(jobs)} in {home(CONFIG)} works only while this machine is the parent"] \
        if jobs and not parent_here() else []


def watch_loop():
    m = this_machine()
    parallel(), comments_from("", strict=True)  # fail fast on a bad config
    said = machine_check(restarted=True)[1]
    if parent_here() or m and m["name"] in known_machines()["parents"]:  # its turn may come while the watch runs
        autopilot_config(), digest_at()
        if m:
            merge_config()
        try:
            trigger_config()
        except ValueError as e:
            fail(str(e), f"fix [triggers] in {home(CONFIG)} (see docs/triggers.md)")
    out(f"watch: checking {board()['url']} every {WATCH_SECONDS}s (Ctrl-C to stop)")
    if m:
        known = known_machines()
        out(f"machine: {m['name']}, starts the cards whose {MACHINE_FIELD} is {m['name']}; the parent is "
            f"{parent_name(known) or 'not known yet'} (parents: {', '.join(known['parents'])})", *said, *parents_only())
    if watch_lines():  # the last check stays: a watch that dies before its first check, again and again, must not look alive
        mark = {k: v for k, v in read_json(WATCH_MARK).items() if k in ("started", "checked_at")}
    else:
        mark = {"started": time.time()}
        write_cache(WATCH_MARK, json.dumps({**mark, "pid": os.getpid()}))
    if leading():
        try:  # afterwards, each card that gets Done checks again
            out(*archive_lines(archive_overflow()))
        except RuntimeError as e:
            out(f"error: archiving old Done cards: {e}")
    _watching.update({**mark, "pid": os.getpid(), "alive_at": 0, "wait": 0})
    awake = None
    while True:
        config.cache_clear()  # pick up edits between checks, while each check uses one configuration
        check, readable = UpdateCheck(), True
        try:
            awake = keep_awake(("always",), out, awake)
            lines, board_ = sync()
            if handed():
                lines += check_triggers(board_)  # after the starts: a Ready card made now starts at the next check
        except RuntimeError as e:  # a GitHub hiccup must not end the watch
            lines = [f"error: {e}"]
        except SystemExit:  # a config edited into a bad state meanwhile: fail() said why; the next check reads it again
            lines, readable = [], False
            keep_answering()
        except Exception as e:  # a bug must not end it either: under launchd it would fail the same way at every start
            import traceback
            lines = [f"error: unexpected {type(e).__name__}: {e} (please report it with this log)"]
            traceback.print_exc()
        lines += update_notice(check)
        try:
            # readable: with a typo in [machine] this machine would take itself for the only one, so for the parent
            lines += daily_digest() if readable and handed() else []
        except SystemExit:  # [digest] at edited into a bad value: fail() said why; the next check reads it again
            pass
        except Exception as e:  # a digest that cannot be built must not end the watch; today's is not retried
            import traceback
            lines += [f"digest: error: unexpected {type(e).__name__}: {e} (please report it with this log)"]
            traceback.print_exc()
        if lines:
            out(f"== {now()}", *lines)
        watch_mark(checked_at=time.time(), alive_at=time.time(), wait=0)
        if os.environ.get("TASK_WATCH_ONCE"):  # tests
            return
        try:
            time.sleep(WATCH_SECONDS)
        except KeyboardInterrupt:
            forget_watch()
            return


# ---------- intake: cards from the phone (docs/operations.md) ----------

INTAKE_STATE = STATE / "intake.json"  # the last ntfy message handled, so a restart goes on after it
INTAKE_READ_TIMEOUT = 120  # seconds with nothing read: ntfy sends a keepalive every 45, so the connection is gone
INTAKE_RETRY = (5, 300)  # seconds before connecting again: the first, doubled after each failure in a row up to the second
INTAKE_SECRET_MIN = 16  # characters; a short secret can be guessed by anyone who can write to the topic
INTAKE_TITLE_MAX = 72


def intake_config():
    """[intake] as (server, topic, token, secret, default repo), or fail(): the topic is on [notify] ntfy's server."""
    target = ntfy_target()
    i = config()["intake"] if config().has_section("intake") else {}
    topic, secret, repo = (i.get(k, "").strip() for k in ("topic", "secret", "repo"))
    if not target:
        fail(f"task intake needs [notify] ntfy in {home(CONFIG)}: it replies there",
             "add:  [notify]  ntfy = https://ntfy.sh/<topic for notifications>  (see docs/operations.md)")
    if not re.fullmatch(r"[\w-]{1,64}", topic) or topic == target[1]:
        fail(f"[intake] topic must be a topic name other than [notify] ntfy's; got {topic!r}",
             "add:  [intake]  topic = <another hard-to-guess topic>  (see docs/operations.md)")
    if len(secret) < INTAKE_SECRET_MIN or re.search(r"\s", secret):
        fail(f"[intake] secret must be at least {INTAKE_SECRET_MIN} characters without spaces",
             "make one with:  python3 -c \"import secrets; print(secrets.token_urlsafe(16))\"")
    if repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        fail(f"[intake] repo must look like owner/name, got {repo!r}")
    return target[0], topic, target[2], secret, repo


def parse_intake(m, secret, default_repo):
    """An ntfy message as (card, reason): card is {title, repo, goal}, or None with why it is not one.
    The message is `<secret> [owner/name:] goal`; the ntfy title, if any, is the card's title.
    reason starts with "ignored" when the secret is missing or wrong: nothing is said back to such a message."""
    import hmac
    word, rest = (re.split(r"\s+", (m.get("message") or "").strip(), maxsplit=1) + [""])[:2]
    if not hmac.compare_digest(word.encode(), secret.encode()):
        return None, "ignored: no secret" if not word else "ignored: wrong secret"
    repo, goal = default_repo, rest.strip()
    if r := re.match(r"([\w.-]+/[\w.-]+):\s*", goal):
        repo, goal = r[1], goal[r.end():].strip()
    if not goal:
        return None, "rejected: the goal is empty"
    if not repo:
        return None, "rejected: no repo (start the goal with `owner/name:`, or set [intake] repo)"
    title = " ".join((m.get("title") or "").split()) or " ".join(goal.splitlines()[0].split())
    if len(title) > INTAKE_TITLE_MAX:
        title = title[:INTAKE_TITLE_MAX - 3].rsplit(" ", 1)[0].rstrip(" ,.;:") + "..."
    sent = datetime.datetime.fromtimestamp(m["time"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") \
        if isinstance(m.get("time"), int) else now()
    return {"title": title, "repo": repo,
            "goal": f"{goal}\n\n---\nFrom the phone (`task intake`, ntfy message {m.get('id', '?')}, {sent})."}, ""


def intake_message(m, secret, default_repo):
    """Handle one ntfy message: a Backlog card and a reply with its link, or a log line saying why not."""
    if (m.get("message") or "").lstrip().startswith(ACTION_WORD):  # a button of an In review notification
        return action_message(m)
    card, reason = parse_intake(m, secret, default_repo)
    mid = m.get("id", "?")
    if reason.startswith("ignored"):  # anyone who knows the topic can write to it: say nothing back
        return [f"intake: {reason} (message {mid}, {len(m.get('message') or '')} chars)"]
    if not card:
        post = ntfy_message("task intake: not registered", reason.removeprefix("rejected: "), 4)
        line = f"intake: {reason} (message {mid})"
    else:
        try:
            t, url = create_task(card["title"], card["repo"], card["goal"], asked=remember_where_asked)
        except (RuntimeError, SystemExit) as e:  # GitHub failed, or fail() wrote why to the log
            post = ntfy_message("task intake: not registered", f"GitHub: {e}" if isinstance(e, RuntimeError)
                                else "see the intake log on the machine", 4)
            line = f"intake: error: message {mid}: {e}"
        else:
            post = ntfy_message(f"#{t['id']} {BACKLOG}: {card['title']}",
                                f"repo: {card['repo']}\nApprove it on the board or with `task start {t['id']}`\n{url}",
                                3, url)
            line = f"intake: #{t['id']} {BACKLOG} in {card['repo']}: {q(card['title'])} {url} (message {mid})"
    if post:
        ntfy_send(post)
    return [line]


# ---------- the phone's buttons: Merge and Reject on an In review notification (docs/operations.md) ----------

ACTION_KEY = STATE / "action.key"  # the local secret the buttons' tokens are signed with; never leaves this machine
ACTIONS_USED = STATE / "intake-actions.json"  # {"used": {token: time}}: the tokens already acted on, newest last
ACTIONS_USED_MAX = 2000
ACTION_WORD = "task-hub "  # a button's message starts with it; no [intake] secret can (16 characters at least)
ACTION_MESSAGE = r"task-hub (merge|reject) (\d+) ([\w.-]+/[\w.-]+)#(\d+) ([0-9a-f]{40}) ([0-9a-f]{32})"
PR_URL = r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)"


def action_target():
    """Where the buttons post: [intake] topic on [notify] ntfy's server, as (server, topic, token), or None when
    `task intake` is not set up (the notification then has no buttons)."""
    target = ntfy_target()
    try:
        i = config()["intake"] if config().has_section("intake") else {}
        topic, secret = (i.get(k, "").strip() for k in ("topic", "secret"))
    except configparser.Error:
        return None
    if not target or not re.fullmatch(r"[\w-]{1,64}", topic) or topic == target[1] or len(secret) < INTAKE_SECRET_MIN:
        return None
    return target[0], topic, target[2]


def action_key():
    """The key the tokens are signed with: made once, readable only by this user. Linked into place, so two
    processes making it at once both end up with the one that won."""
    with contextlib.suppress(FileNotFoundError):
        if key := ACTION_KEY.read_text().strip():
            return key.encode()
    import secrets
    ACTION_KEY.parent.mkdir(parents=True, exist_ok=True)
    temp = ACTION_KEY.parent / f".{ACTION_KEY.name}.{os.getpid()}.tmp"
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
        with contextlib.suppress(FileExistsError):
            os.link(temp, ACTION_KEY)
    finally:
        temp.unlink(missing_ok=True)
    return ACTION_KEY.read_text().strip().encode()


def action_token(action, tid, repo, number, sha):
    """One button's token: an HMAC of what it does, to which card, PR and head commit. A new push changes the head,
    so a button from before it no longer matches."""
    import hashlib
    import hmac
    signed = "\n".join(["task-hub action 1", action, str(tid), repo.lower(), str(number), sha.lower()])
    return hmac.new(action_key(), signed.encode(), hashlib.sha256).hexdigest()[:32]


def review_actions(tid, pr, sha):
    """The In review notification's ntfy buttons: Merge (when [merge] queue = on), Reject and View PR; none without
    `task intake`. Merge and Reject post `task-hub <action> <id> <owner/name>#<n> <sha> <token>` to [intake] topic."""
    m = re.fullmatch(PR_URL, pr)
    if not m or not re.fullmatch(r"[0-9a-f]{40}", sha) or not (target := action_target()):
        return []
    server, topic, token = target

    def button(action, label):
        return {"action": "http", "label": label, "url": f"{server}/{topic}", "method": "POST",
                "headers": {"Authorization": f"Bearer {token}"} if token else {}, "clear": True,
                "body": f"task-hub {action} {tid} {m[1]}#{m[2]} {sha} {action_token(action, tid, m[1], m[2], sha)}"}
    merge = config()["merge"].get("queue", "").strip().lower() == "on"
    return [*([button("merge", "Merge")] if merge else []), button("reject", "Reject"),
            {"action": "view", "label": "View PR", "url": pr, "clear": False}]


def action_message(m):
    """Handle one button: check its token, then queue or reject the PR and say so on [notify] ntfy; a log line."""
    import hmac
    mid = m.get("id", "?")
    a = re.fullmatch(ACTION_MESSAGE, (m.get("message") or "").strip())
    if not a:  # anyone who knows the topic can write to it: say nothing back
        return [f"intake: refused: not a button's message (message {mid}, {len(m.get('message') or '')} chars)"]
    action, tid, repo, number, sha, token = a.groups()
    what = f"{action} #{tid} ({repo}#{number} at {sha[:7]}, message {mid})"
    if not hmac.compare_digest(token, action_token(action, tid, repo, number, sha)):
        return [f"intake: refused: forged token: {what}"]  # nothing said back, as to a wrong secret
    url = f"https://github.com/{repo}/pull/{number}"

    def reply(title, body, priority=3):
        if post := ntfy_message(f"#{tid} {title}", body, priority, url):
            detach([sys.executable, "-I", "-c", NTFY_POST], {"TASK_HUB_NTFY": json.dumps(post)})

    def refuse(why, kind="refused"):
        reply(f"{action} refused", f"{why}\n{url}", 4)
        return [f"intake: {kind}: {why}: {what}"]
    used = read_json(ACTIONS_USED).get("used")
    used = used if isinstance(used, dict) else {}
    if token in used:
        return refuse(f"this button was already used ({used[token]})")
    try:
        if action == "merge" and handed() and not merge_config()["queue"]:
            return refuse("the merge queue is off ([merge] queue = on)")
        t = next((x for x in tasks() if x["id"] == tid), None)
        if not t:
            return refuse("the card is not on the board, or is Done")
        pr = pr_view(url)
        if pr.get("state") != "OPEN":
            return refuse(f"the PR is {(pr.get('state') or 'gone').lower()}")
        if pr.get("headRefOid") != sha:
            return refuse("stale: the PR has new commits since this notification; use the newest one")
        e = queue_entry(t)
        if not e or e["pr"].lower() != url.lower():
            return refuse(f"the card's PR is {e['pr'] if e else 'none'}, not this one")
        queued = next((x for x in read_queue() if x["id"] == tid), None)
        if action == "merge":
            if not handed():  # the parent queues it from its column
                hand_to_queue(t)
                done = f"moved to {WAIT_FOR_MERGE} for the parent's merge queue"
                reply(f"PR approved: {t['title']}", f"the parent machine queues it at its next check\n{url}")
            elif queued:
                done = None
                reply(f"already queued: {t['title']}", f"step {queued.get('step') or 'update'}\n{url}")
            else:
                e, n = enqueue(t)
                done = f"queued {e['pr']} at position {n}"
                reply(f"PR queued: {t['title']}", f"position {n} in the merge queue of {e['repo']}\n{url}")
        else:
            if t["status"] not in (IN_REVIEW, WAIT_FOR_MERGE, BLOCKED) or t["running"]:
                return refuse(f"the card is {t['status']}{' and running' if t['running'] else ''}")
            if machine_config() and (on := still_on(tid, ask_machines())):
                return refuse(f"the card is still running on {on}")
            gh("pr", "close", url, "--comment", f"Rejected from the phone (task-hub, task {board()['issues']}#{tid}).")
            if queued:
                queue_drop(tid)
            why = "rejected from the phone: the PR was closed"
            comment(t, f"{MERGE_MARK}{run_line(BLOCKED, why, url)}\n\n## Rejected\n\n"
                       f"The PR {url} was rejected from the phone (`task intake`) "
                       f"and closed.\n\nRun the task again with what to change (it opens a new PR), or "
                       f"`task done {tid}` to drop it.")
            set_status(t, BLOCKED, reason=why)
            done = f"closed {url}, the card is {BLOCKED}"
            reply(f"rejected: {t['title']}", f"the PR was closed and the card is {BLOCKED}\n{url}")
    except ValueError as x:  # enqueue: it cannot be queued
        return refuse(x.args[0])
    except (RuntimeError, SystemExit) as x:  # GitHub failed, or fail() wrote why to the log
        return refuse(f"GitHub: {x}" if isinstance(x, RuntimeError) else "see the intake log on the machine", "error")
    if done:  # acted on: the same button never acts again
        used[token] = now()
        write_atomic(ACTIONS_USED, json.dumps({"used": dict(list(used.items())[-ACTIONS_USED_MAX:])}))
        return [f"intake: {done}: {what}"]
    return [f"intake: already queued: {what}"]


def intake_stream(server, topic, token, since):
    """The messages ntfy sends on topic from since (a message id or a Unix time), as they come."""
    import urllib.request
    url = f"{server}/{topic}/json?{urlencode({'since': since})}"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=INTAKE_READ_TIMEOUT) as r:
        for line in r:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict) and m.get("event") == "message":
                yield m


def cmd_intake(_):
    """With several machines only one listens (phone_here), or each would make a card of the same message; the others
    wait here, and one of them goes on when `phone` names it."""
    import http.client
    server, topic, token, secret, repo = intake_config()
    board()  # fail fast on a bad config
    since = (read_json(INTAKE_STATE) or {}).get("since") or str(int(time.time()))  # the first start: from now on
    out(f"intake: listening on {server}/{topic} for new cards (Ctrl-C to stop)")
    delay, waits = INTAKE_RETRY[0], ""
    while True:
        if not phone_here():
            line = f"intake: {phone_machine()} listens to the phone, not this machine; waiting (`phone` in the shared " \
                   "settings, `task machine`)"
            if line != waits:
                out(line)
            waits, since = line, str(int(time.time()))  # what comes meanwhile is the other machine's
            write_atomic(INTAKE_STATE, json.dumps({"since": since}))
            if os.environ.get("TASK_WATCH_ONCE"):  # tests
                return
            try:
                time.sleep(WATCH_SECONDS)
            except KeyboardInterrupt:
                return
            continue
        waits, why = "", "the server closed the connection"
        try:
            for m in intake_stream(server, topic, token, since):
                if not phone_here():  # it moved while this one listened
                    why = "another machine listens now"
                    break
                delay = INTAKE_RETRY[0]
                since = str(m.get("id") or since)
                write_atomic(INTAKE_STATE, json.dumps({"since": since}))  # before the card: never two of one message
                out(*intake_message(m, secret, repo))
        except (OSError, http.client.HTTPException) as e:  # down, no network, a wrong token (HTTPError), a timeout
            why = f"{type(e).__name__}: {e}"
        except KeyboardInterrupt:
            return
        if os.environ.get("TASK_WATCH_ONCE"):  # tests
            return out(f"intake: {why}")
        out(f"intake: {why}; connecting again in {delay}s")
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            return
        delay = min(delay * 2, INTAKE_RETRY[1])


def cmd_update(_):
    """Bring LIB to origin's newest release, then do what an update needs (docs/setup.md): restart the launchd
    `task watch`, copy Kiro's hook and workflow again, and install the release's board extension in the IDEs that have
    an older one. Changes nothing when the clone has changes of its own."""
    lib = home(LIB)
    if run("git", "-C", LIB, "rev-parse", "--show-prefix").stdout.strip() or not (LIB / ".git").exists():
        fail(f"{lib} is not a git clone of task-hub; nothing changed", "install it as docs/setup.md says")
    branch = lib_branch()
    if not branch:
        current = lib_release_tag()
        if not current:
            fail(f"{lib} is not on a branch or on a release tag from v{'.'.join(map(str, EASY_SETUP_FIRST))}; "
                 "nothing changed",
                 f"see `git -C {lib} status`, or install it again as docs/setup.md says")
        return update_by_installer(current)
    dirty = run("git", "-C", LIB, "status", "--porcelain", "--untracked-files=no").stdout.splitlines()
    if dirty:
        fail(f"{lib} has uncommitted changes ({', '.join(line[3:] for line in dirty[:5])}); nothing changed",
             f"see them with `git -C {lib} status`; commit them or `git -C {lib} stash` them, "
             "then run `task update` again")
    fetch_lib()
    newest = newest_release(run("git", "-C", LIB, "tag", "-l", "v*").stdout.split())
    if not newest:
        fail("origin has no v<MAJOR>.<MINOR>.<PATCH> tag yet; nothing changed", "releases: docs/release.md")
    write_update(checked=now(), ok=True, newest=newest)
    target = run("git", "-C", LIB, "rev-parse", f"refs/tags/{newest}^{{commit}}").stdout.strip()
    contains = lambda a, b: run("git", "-C", LIB, "merge-base", "--is-ancestor", a, b).returncode == 0
    before = lib_version()
    if contains(target, "HEAD"):  # at the release, or past it on main
        lines = [f"up_to_date: {before} (newest release {newest})"]
    elif contains("HEAD", target):
        r = run("git", "-C", LIB, "merge", "--ff-only", "-q", target)
        if r.returncode != 0:
            fail(f"could not move {branch} to {newest}: {(r.stderr or r.stdout).strip()[-300:]}; nothing changed",
                 f"see `git -C {lib} status`")
        lines = [f"updated: {before} -> {lib_version()} ({newest})", restart_watch()]
    else:
        base = run("git", "-C", LIB, "merge-base", "HEAD", target).stdout.strip()
        own = run("git", "-C", LIB, "log", "--format=%h %s", f"{target}..HEAD").stdout.splitlines()
        fail(f"{lib} has {len(own)} commit(s) of its own that {newest} does not have "
             f"({'; '.join(own[:3])}{'; ...' if len(own) > 3 else ''}); nothing changed",
             f"keep them on a branch and take {branch} back to where it left the releases, then run `task update` "
             f"again: git -C {lib} branch local-changes && git -C {lib} reset -q --hard {base[:12]}")
    out(*lines, *copy_kiro(), *kiro_extension(newest), f"release_notes: {releases_url(newest)}")


def fetch_lib():
    """origin's commits and tags into LIB, or fail: nothing is changed then."""
    lib = home(LIB)
    try:
        r = subprocess.run(["git", "-C", str(LIB), "fetch", "-q", "--tags", "origin"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, env=quiet_git_env(), timeout=120)
        why = "" if r.returncode == 0 else ((r.stderr or r.stdout).strip().splitlines() or ["git fetch failed"])[-1]
    except subprocess.TimeoutExpired:
        why = "timed out"
    if why:
        fail(f"could not fetch from origin: {why}; nothing changed",
             f"check the network (VPN, proxy) and that `git -C {lib} fetch` works, then run `task update` again")


def update_by_installer(current):
    """An installer's clone (on the release tag current): the newest release's own installer does the update,
    as 「セットアップして」 again would. It runs from a copy of that release (a shared clone of LIB, nothing
    downloaded), not from LIB, which it changes while it runs. The watch is kept as it was (the installer starts it
    again with the new code), and the board extension is that installer's to install too. Its lines are the person's
    to read; it says itself what to do when it stops."""
    lib = home(LIB)
    fetch_lib()
    newest = newest_release(run("git", "-C", LIB, "tag", "-l", "v*").stdout.split()) or current
    write_update(checked=now(), ok=True, newest=newest)
    if version_key(newest) <= version_key(current):
        out(f"up_to_date: {current} (newest release {newest})", *kiro_extension(current))
        return
    try:
        installed = json.loads(INSTALL_MANIFEST.read_text()).get("installed") or {}
    except (OSError, ValueError, AttributeError):
        installed = {}
    import tempfile
    snapshot = Path(tempfile.mkdtemp(prefix="task-hub-update-"))
    try:
        copy = snapshot / "task-hub"
        for args in (["clone", "-q", "--shared", "--no-checkout", str(LIB), str(copy)],
                     ["-C", str(copy), "checkout", "-q", "--detach", f"refs/tags/{newest}"]):
            r = run("git", *args)
            if r.returncode:
                fail(f"could not take {newest} out of {lib}: {(r.stderr or r.stdout).strip()[-300:]}; nothing changed",
                     "run `task update` again; if it goes on, say 「セットアップして」 in Kiro's chat")
        if WINDOWS:
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                   str(copy / "windows" / "install.ps1"), *(["-Watch"] if installed.get("watch") else [])]
        else:
            cmd = ["sh", str(copy / "kiro" / "install.sh"),
                   *(["--with-launchd", "--start-launchd"] if installed.get("launchd") else [])]
        print(f"update: {current} -> {newest}, by {newest}'s installer", flush=True)
        code = subprocess.run(cmd, stdin=subprocess.DEVNULL).returncode
    finally:
        shutil.rmtree(snapshot, onerror=lambda f, path, _: (os.chmod(path, 0o700), f(path)) if WINDOWS else None)
    after = lib_release_tag() or lib_version()
    if code:
        fail(f"{newest}'s installer stopped (exit {code}); {lib} is at {after}",
             "do what its 次にすること line says, then run `task update` again")
    lines = [f"updated: {current} -> {after} ({newest})"]
    if not WINDOWS and installed.get("launchd"):  # the plist may be unchanged, but the code it runs is not
        lines.append(restart_watch())
    out(*lines)


def cmd_show(a):
    if sum(bool(a[k]) for k in ("full", "digest", "json")) > 1:
        fail("--full, --digest and --json do not go together",
             "usage: task show <id> [--full | --digest | --json [--files]]", 2)
    if a["files"] and not a["json"]:
        fail("--files goes with --json", "usage: task show <id> --json --files", 2)
    t = get(a["id"], max_age=LIST_MAX_AGE)  # read only: an open card needs no more of GitHub than its Issue
    i, files = issue_and_pr_diff(t) if a["files"] else (issue(t), None)
    if a["digest"]:
        return show_digest(t, i)
    if a["json"]:
        return show_json(t, i, files)
    lines = ["task:"] + [f"  {k}: {q(shown_status(t) if k == 'status' else t.get(k))}"
                         for k in ("id", "title", "status", "repo", "base", "agent", "url", "pr") if t.get(k)] \
        + ([f"  waits_for: {q(t['waits_for'])}"] if t.get("waits_for") else [])
    if t.get("runs_on") and machines_shown():
        lines += [f"  machine: {q(t['runs_on'])}", f"  machine_state: {q(machine_state(t['runs_on'].lower(), known_machines()))}"]
    body = i["body"].strip() + ("\n\n" + i["report"].replace(REPORT_MARK, "").strip() if i["report"] else "") \
        + ("\n\n" + i["replans"][-1].replace(REPLAN_MARK, "").strip() if i["replans"] else "")
    if len(body) > 1500 and not a["full"]:
        lines += ["body: |", *("  " + l for l in body[:1500].splitlines()),
                  f"  ... (truncated, {len(body)} chars total)",
                  f"help: Run `task show {t['id']} --full` for the full text"]
    else:
        lines += ["body: |", *("  " + l for l in body.splitlines())]
    out(*lines)


def pr_diff(url):
    """How big the PR is and which files it changes, for `task show --json --files`. Never raises: a PR that cannot be
    read, or gives no answer in PR_SECONDS, is no reason not to show the card, so "error" says why and the rest stays
    empty."""
    found = {"pr": url, "additions": 0, "deletions": 0, "changed": 0, "files": [], "truncated": False, "error": ""}
    try:
        d = gh_json("pr", "view", url, "--json", "files,additions,deletions,changedFiles", timeout=PR_SECONDS)
        files = [{k: f[k] for k in ("path", "additions", "deletions")} for f in d["files"] or []]
        return {**found, "additions": d["additions"], "deletions": d["deletions"], "changed": d["changedFiles"],
                "files": files, "truncated": d["changedFiles"] > len(files)}  # gh gives the first 100 files only
    except RuntimeError as e:
        return {**found, "error": str(e)}
    except Exception as e:  # not the JSON asked for
        return {**found, "error": f"cannot read what `gh pr view` gave: {type(e).__name__}: {e}"}


def issue_and_pr_diff(t):
    """(issue(t), pr_diff of the card's PR or None without one). Both are read at once when the card names its PR;
    otherwise (its run was on another machine) the last line of the report does, once the Issue is read."""
    is_pr = lambda url: re.fullmatch(PR_URL, url)  # a report without a PR may end in the agent's own "PR: ..."
    found = []
    reader = None
    if is_pr(t.get("pr") or ""):
        reader = threading.Thread(target=lambda: found.append(pr_diff(t["pr"])), daemon=True)
        reader.start()
    i = issue(t)  # in this thread: its failure is the command's, and does not wait for the PR
    if reader:
        reader.join()
    elif (m := REPORT_PR.search(i["report"])) and is_pr(m[1]):
        found.append(pr_diff(m[1]))
    return i, found[0] if found else None


def show_json(t, i, files=None):
    """What a program reads to show a card to decide on (the Kiro extension's decision view): the card, the Issue's
    body, the latest task-hub report exactly as on the Issue and when it was written, and all its comments, oldest
    first. From the one Issue read `task show` makes; nothing more is asked of GitHub, except with --files (files:
    pr_diff's answer, None without a PR)."""
    card = {k: shown_status(t) if k == "status" else t.get(k) or "" for k in
            ("id", "title", "status", "repo", "base", "agent", "url", "pr", "waits_for")}
    out(json.dumps({"task": card, "body": i["body"], "report": i["report"], "reported": i["reported"],
                    "comments": i["comments"], **({"pr_files": files} if files else {})}, ensure_ascii=False))


def show_digest(t, i):
    """The same digest the events carry, rebuilt from the Issue: for events written without one, or to check later."""
    report = i["report"]
    blocked = report_parts(report).get("Blocked", "").split("\n")[0].strip()
    replan = i["replans"][-1] if i["replans"] else ""
    if not blocked or f"\nBlocked: {blocked}\n" not in replan:  # a replan of an earlier block is out of date
        replan = ""
    d = digest(report=report, replan=replan)
    out("task:", *[f"  {k}: {q(t.get(k))}" for k in ("id", "title", "status", "repo") if t.get(k)],
        *(["digest:", *digest_lines(d)] if d else ["digest: none, no report on the Issue yet"]))


def cmd_log(a):
    """The output of the task's run: on this machine, or on the one that runs the card ([machines])."""
    if a.get("for") is not None:
        return answer_for(a["for"], lambda: log_here(a))
    if on := runs_elsewhere(a["id"], "log"):
        return log_there(on[0], a)
    log_here(a)


def log_here(a):
    """Print the log on this machine; returns "log", or "none" when the task has not run here."""
    t = {"id": a["id"], **load_run(a["id"])}
    if not t.get("log") or not Path(t["log"]).exists():
        out(f"log: task {t['id']} has not run on this machine")
        return "none"
    lines = Path(t["log"]).read_text(errors="replace").splitlines()
    shown = lines if a["full"] else lines[-40:]
    out(f"log: {home(t['log'])} ({len(lines)} lines)", *shown,
        *([f"help: Run `task log {t['id']} --full` for all lines"] if len(lines) > len(shown) else []))
    return "log"


VIEW_APP = "task-hub"
# the card's Status as a state of the Program Status Protocol (OSC 7501); any other Status: idle, no run and no question
VIEW_STATES = {IN_PROGRESS: "working", BLOCKED: "blocked", IN_REVIEW: "done", WAIT_FOR_MERGE: "done", DONE: "done"}
VIEW_LINES = 200  # of the log so far, when the view begins
VIEW_SECONDS = 0.25  # between two looks at the log and the events
VIEW_ALIVE_SECONDS = 2  # between two looks at the run's process (ps)
VIEW_MSG = 300  # chars; the protocol takes 2,048 bytes
# a terminal's control sequence: a string one (OSC, DCS, SOS, PM, APC) up to its end or the line's, CSI, any other
CONTROL_SEQUENCE = (r"(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f])[^\x07\x1b\x9c\n]*(?:\x07|\x1b\\|\x9c)?"
                    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?|\x1b[ -/]*[0-~]?")


class Followed:
    """A file that grows: lines() gives the whole lines added since the last look, from the start when it was made
    anew or cut, and none while it is not there."""

    def __init__(self, path):
        self.path, self.pos, self.inode = path, 0, None

    def lines(self):
        try:
            with open(self.path, "rb") as f:
                now_ = os.fstat(f.fileno())
                if now_.st_ino != self.inode or now_.st_size < self.pos:
                    self.pos, self.inode = 0, now_.st_ino
                f.seek(self.pos)
                chunk = f.read()
        except OSError:
            return []
        whole = chunk[:chunk.rfind(b"\n") + 1]  # a line still being written waits for the next look
        self.pos += len(whole)
        return whole.decode(errors="replace").split("\n")[:-1]


def without_controls(text):
    """text without anything a terminal obeys: an agent's output must not set the tab's state (OSC 7501), its title
    or the clipboard. Only newlines and tabs stay; colours go too."""
    text = re.sub(CONTROL_SEQUENCE, "", re.sub(r"\r+\n?", "\n", text))
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)


def program_status(state, msg):
    """The report of the Program Status Protocol (OSC 7501, superlogical.com/rex/docs/build/program-status): msg is
    base64, and a terminal refuses one with a control character in it."""
    from base64 import b64encode
    line = clip("".join(c if c.isprintable() else " " for c in msg), VIEW_MSG)
    kind = ":kind=question" if state == "blocked" else ""
    return f"\x1b]7501;state={state}{kind}:app={VIEW_APP}:msg={b64encode(line.encode()).decode()}\x1b\\"


def view_record(tid):
    """The run to show. start_run opens the tab a moment before it saves the run's record: one that is missing, or of
    a run that is over, may be the last run's, so the new one gets a moment to come."""
    end = time.monotonic() + 2
    while True:
        t = load_run(tid)
        if t.get("stage") and alive(t) or time.monotonic() >= end:
            return t
        time.sleep(0.05)


def view_status(t, e, gone):
    """(state, msg) of a run for program_status. e: its card's newest Status event, {} before the first; gone: its
    process is. The number comes first in msg: Rex shows msg in place of the tab's name while the state is blocked."""
    state = VIEW_STATES.get(e.get("event") or IN_PROGRESS, "idle")
    if state == "working" and gone and not t.get("limit_until"):  # the next check of the board resumes or blocks it
        return "error", f"#{t['id']} the run stopped before it finished ({t.get('interrupted') or 'its process is gone'})"
    if state == "blocked":
        return state, f"#{t['id']} {e.get('reason') or t.get('title', '')}"
    return state, f"#{t['id']} {e.get('event') or IN_PROGRESS}: {t.get('title', '')}"


def cmd_view(a):
    """The tab of a run that goes in the background (RexDisplay.open): its log as it grows, without control sequences,
    and the card's state for the terminal (program_status) each time that changes. Read from this machine's files
    alone: nothing is asked of GitHub. It goes on while the card is Blocked, since a terminal drops `blocked` once the
    program ends, and ends after In review, whose `done` stays."""
    if WINDOWS:
        fail("`task _view` does not work on Windows", f"`task log {a['id']}` shows the run's output")
    t = view_record(a["id"])
    if not t.get("log"):
        out(f"view: task {a['id']} has not run on this machine")
        return

    def show(text):  # bytes: in a pane without a locale, print would refuse Japanese
        sys.stdout.buffer.write(text.encode(errors="replace"))
        sys.stdout.buffer.flush()

    log, events, since = Followed(t["log"]), Followed(EVENTS), t.get("resumed_at") or t.get("started") or ""
    lines, newest, told, looked = log.lines()[-VIEW_LINES:], {}, "", None
    while True:
        if looked is None or time.monotonic() - looked >= VIEW_ALIVE_SECONDS:
            t, looked = load_run(t["id"]) or t, time.monotonic()
            gone = not alive(t)  # before the events: a run writes its last one before it ends
        if lines:
            show(without_controls("\n".join(lines) + "\n"))
        for line in events.lines():
            if f'"{t["id"]}"' in line:
                with contextlib.suppress(ValueError, AttributeError):  # a line a crash cut short
                    e = json.loads(line)
                    if e.get("id") == t["id"] and e.get("event") in StatusLifecycle.all and e.get("time", "") >= since:
                        newest = e
        state, msg = view_status(t, newest, gone)
        if state != told:
            show(program_status(state, msg))
            told = state
        lines = log.lines()
        if state == "done" and gone and not lines:
            return
        time.sleep(VIEW_SECONDS)


def cmd_stop(a):
    """Stop the task's run: on this machine, or on the one that runs the card ([machines])."""
    if a.get("for") is not None:
        return answer_for(a["for"], lambda: stop_here(a))
    if on := runs_elsewhere(a["id"], "stop"):
        return stop_there(on, a["id"])
    stop_here(a)


def stop_here(a):
    """Stop the task's run (or its conflict fix) on this machine as Ctrl-C in its pane does: SIGINT to `_run` alone,
    which stops its agent itself. Reads and writes nothing on GitHub: the run moves its card. Returns "stopping" once
    the run has the signal (it has not stopped yet), or "not running"."""
    t = {"id": a["id"], **load_run(a["id"])}
    tid = t["id"]
    # no stage: the run is over and its process only ends (a record with no pid yet is of a run on its way)
    if not t.get("stage") or not alive(t):
        out(f"task: #{tid} is not running on this machine (no-op)")
        return "not running"
    # it has a console of its own there (DETACHED), out of reach of a Ctrl-C from here; killed, it would push nothing
    # and be resumed
    if WINDOWS:
        fail(f"`task stop` does not work on Windows; the run of task {tid} goes on",
             f"`task log {tid}` shows what it is doing")
    if t.get("stopping"):
        out(f"task: #{tid} is already stopping (no-op)")
        return "stopping"
    if not t.get("pid"):
        fail(f"task {tid} is only starting: it has no process to stop yet", f"run `task stop {tid}` again in a few seconds")
    try:
        os.kill(int(t["pid"]), signal.SIGINT)
    except ProcessLookupError:  # it ended since alive()
        out(f"task: #{tid} is not running on this machine (no-op)")
        return "not running"
    if t["stage"] == "conflict-fix":
        then = "its merge is undone, nothing is pushed, and the card goes Blocked"
    elif t.get("agent_pid"):
        then = "what it did so far is pushed, and the card goes Blocked"
    else:  # cmd_run ends at once there (stopped)
        then = "no agent is running, so nothing more is pushed; the next check of the board makes the card Blocked"
    out(f"stopping: task {tid} (pid {t['pid']}, {t['stage']})", f"  as with Ctrl-C: {then}")
    return "stopping"


def cmd_open(a):
    """Open this task's worktree in the IDE named by [ide] open, or, if none is set, print its path."""
    t = {"id": a["id"], **load_run(a["id"])}
    wt = t.get("worktree")
    if not wt:
        fail(f"task {t['id']} has no worktree on this machine (it has not run here)",
             f"run it here with `task start {t['id']}`, or open it on the machine that ran it")
    if not Path(wt).exists():
        fail(f"the worktree for task {t['id']} is gone: {home(wt)}",
             "it was cleaned up after the task finished; re-run the task to recreate it")
    template = config()["ide"].get("open", "").strip()
    if not template:
        out(home(wt), f"help: set  [ide]  open = code {{path}}  in {home(CONFIG)} to open it in your IDE")
        return
    try:
        cmd = [wt if part == "{path}" else part for part in shlex.split(template)]
    except ValueError as e:  # a quote left open
        fail(f"[ide] open in {home(CONFIG)} cannot be read: {e}", "check the quotes in  [ide]  open")
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **DETACHED)
    except OSError as e:
        fail(f"could not run [ide] open ({cmd[0]}): {e}", f"check  [ide]  open  in {home(CONFIG)}")
    out(f"opening {home(wt)} with: {template}")


def os_description():
    """This machine for a bug report: the OS, its version and CPU, and the Python that runs task."""
    import platform
    if sys.platform == "darwin":
        name = f"macOS {platform.mac_ver()[0]}"
    elif WINDOWS:
        name = f"Windows {platform.release()} ({platform.version()})"
    else:
        name = f"{platform.system()} {platform.release()}"
    return f"{name} {platform.machine()}, Python {platform.python_version()}"


def open_in_browser(url):
    """Open the URL in the default browser; False when this machine has nothing to open it with."""
    try:
        if WINDOWS:
            os.startfile(url)  # not `cmd /c start`: cmd would cut the URL at its first &
            return True
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        if not shutil.which(opener):
            return False
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **DETACHED)
        return True
    except OSError:
        return False


def cmd_feedback(a):
    """Open the form for a bug report (or, with --feature, a feature request) on task-hub's own repository, with
    the version and OS filled in. The URL is always printed: an opener can fail after it starts (no display)."""
    kind = "feature" if a["feature"] else "bug"
    fields = {"template": FEEDBACK_FORMS[kind]}
    if kind == "bug":  # each name is an id in the form; GitHub fills those fields from the URL
        fields.update(version=VERSION, os=os_description())
    url = f"https://github.com/{lib_repo()}/issues/new?{urlencode(fields, quote_via=quote)}"
    opened = open_in_browser(url)
    out("feedback:", f"  form: {kind}", f"  url: {url}", f"  opened: {'true' if opened else 'false'}",
        *([] if opened else ["help: open the url in your browser to write the report"]))


def cmd_stats(a):
    """What the runs on this machine came to: outcomes, reviews, retries, why cards blocked, replanner decisions,
    and what each agent launch used; and the merge queue's CI reruns, with the tests that failed in them."""
    days = a["flaky_days"] or str(FLAKY_DAYS)
    if not days.isdecimal():
        fail(f"--flaky-days takes a whole number of days, got {days!r}", f"usage: {COMMANDS['stats'][3]}", 2)
    flaky = flaky_lines(int(days))
    runs = []
    for line in (METRICS.read_text().splitlines() if METRICS.exists() else []):
        try:
            runs.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    slow = f"slow: {sum(not e.get('again') for e in events_named('slow'))} run(s) got a `slow` event (ran much longer than usual for their agent)"
    budget = f"over budget: {len(events_named('over budget'))} `over budget` event(s) (a run used more than its " \
             "Goal's Budget, or than usual for its agent; one event per measure and run)"
    checks = checks_line()
    if not runs:  # the first run can be slow before any run has finished
        out(f"stats: 0 runs recorded yet in {home(METRICS)} (task-hub records each run from 0.6 on)", slow, budget,
            *checks, *flaky)
        return

    def counts(name, key, values):
        seen = {}
        for v in values:
            seen[v] = seen.get(v, 0) + 1
        return table(name, [{key: k, "runs": n} for k, n in sorted(seen.items(), key=lambda kv: -kv[1])], [key, "runs"])

    reviewed = [r for r in runs if r.get("reviews")]
    retried = [r for r in reviewed if r.get("retried")]
    by_agent = {}
    for r in runs:
        by_agent.setdefault(r.get("agent") or "?", []).append(r)
    agents = [{"agent": name, "runs": len(rs), "in_review": sum(r["status"] == IN_REVIEW for r in rs),
               "median_seconds": median(r.get("seconds", 0) for r in rs)}
              for name, rs in sorted(by_agent.items())]
    sized = sorted((r for r in runs if r.get("files")), key=lambda r: -(r["added"] + r["removed"]))
    largest = [{"id": r["id"], "title": r["title"], "lines": r["added"] + r["removed"], "files": r["files"]}
               for r in sized[:3]]
    sizes = sorted(r["added"] + r["removed"] for r in sized)
    # usage: one entry per agent launch; token fields only where the agent CLI's records have them (Claude Code's),
    # credits only where they have those (Kiro's): a Kiro launch is not a launch of 0 tokens
    measured = [{"id": r["id"], "title": r["title"], "tokens": sum(tokens(u) for u in r["usage"]),
                 "calls": sum(u.get("calls", 0) for u in r["usage"] if "output" in u),
                 "subagent_calls": sum(u.get("subagent_calls", 0) for u in r["usage"])}
                for r in runs if any("output" in u for u in r.get("usage") or [])]
    credited = [round(sum(u["credits"] for u in r["usage"] if "credits" in u), 2)
                for r in runs if any("credits" in u for u in r.get("usage") or [])]
    costed = [round(sum(u["cost"] for u in r["usage"] if "cost" in u), 4)
              for r in runs if any("cost" in u for u in r.get("usage") or [])]
    by_role = {}
    for u in (u for r in runs for u in r.get("usage") or []):
        by_role.setdefault(u.get("role") or "?", []).append(u)
    roles = [{"role": role, "launches": len(us), "measured": sum("output" in u for u in us),
              "median_seconds": median(u.get("seconds", 0) for u in us),
              "median_tokens": median(tokens(u) for u in us if "output" in u)}
             for role, us in sorted(by_role.items(), key=lambda kv: -len(kv[1]))]
    heaviest = sorted(measured, key=lambda r: -r["tokens"])[:3]
    unmeasured = f"{len(runs) - len(measured)} runs without usage in tokens: recorded before it was, or by an " \
                 f"agent whose records have none (Claude Code's and pi's have them; Kiro's have credits)"
    out(f"stats: {len(runs)} runs since {runs[0]['started'][:10]} ({home(METRICS)})",
        *counts("outcomes", "status", [r["status"] for r in runs]),
        *table("agents", agents, ["agent", "runs", "in_review", "median_seconds"]),
        f"reviews: {len(reviewed)} reviewed runs, {len(retried)} sent back "
        f"({plural(sum(r.get('retries') or 1 for r in retried), 'retry', 'retries')} in all), "
        f"{sum(r['reviews'][-1] == 'pass' for r in retried)} of those passed after being sent back",
        *(counts("first_verdicts", "verdict", [r["reviews"][0] for r in reviewed]) if reviewed else []),
        *counts("review_stops", "why", [r["review_stop"] for r in reviewed if r.get("review_stop")]),
        *counts("blocked_by", "reason", [r["blocked_by"] for r in runs if r["status"] == BLOCKED]),
        *counts("replanner", "decision", [r["replan"] for r in runs if r.get("replan")]),
        slow,
        budget,
        *checks,
        *flaky,
        *([f"size: median {sizes[len(sizes) // 2]} changed lines per PR over {len(sizes)} runs "
           f"(a PR you can review in 10 to 15 minutes is a few hundred lines)",
           *table("largest", largest, ["id", "title", "lines", "files"])] if sized else []),
        f"tokens: {len(measured)} of {len(runs)} runs measured"
        + (f", median {median(r['tokens'] for r in measured)} tokens and {median(r['calls'] for r in measured)} "
           f"calls per run" if measured else "") + (f" ({unmeasured})" if len(runs) > len(measured) else ""),
        *([f"credits: {len(credited)} of {len(runs)} runs measured, median {median(credited):.2f} credits per run"]
          if credited else []),
        *([f"cost: {len(costed)} of {len(runs)} runs measured, median ${median(costed):.4f} per run (as pi "
           "works it out from the model's prices)"] if costed else []),
        *(table("roles", roles, ["role", "launches", "measured", "median_seconds", "median_tokens"]) if roles else []),
        *(table("heaviest", heaviest, ["id", "title", "tokens", "calls", "subagent_calls"]) if heaviest else []))


FLAKY_DAYS = 30  # how far back `task stats` looks for flaky tests by default; docs/usage.md says why
FLAKY_SHOWN = 10


def flaky_lines(days):
    """`task stats`' lines of the merge queue's CI reruns in the last `days` days (`ci-rerun` events), and the tests
    their failed jobs named, the most failed first; none before the first rerun. A rerun passed when the next
    `ci-rerun-result` of its card and commit says so (a card queued again after it blocked can run the same commit's
    checks again: each result goes to the rerun just before it)."""
    reruns, latest = [], {}
    for line in (event_lines_of(EVENTS.read_text(errors="replace")) if EVENTS.exists() else []):
        with contextlib.suppress(ValueError):
            e = json.loads(line)
            if not isinstance(e, dict) or not isinstance(e.get("time"), str):
                continue
            key = (e.get("id"), e.get("sha"))
            if e.get("event") == "ci-rerun" and isinstance(key[1], str):
                reruns.append({**e, "passed": False})
                latest[key] = reruns[-1]
            elif e.get("event") == "ci-rerun-result" and isinstance(key[1], str) and key in latest:
                latest.pop(key)["passed"] = e.get("result") == "passed"
    if not reruns:
        return []
    since = "" if days > 36500 else (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")  # past a century: all of them (timedelta's own limit is near)
    reruns = [e for e in reruns if e["time"] > since]
    tests = {}
    for e in reruns:
        repo = e["repo"] if isinstance(e.get("repo"), str) and e["repo"] else "?"
        for name in {n for n in e["tests"] if isinstance(n, str)} if isinstance(e.get("tests"), list) else ():
            x = tests.setdefault((name, repo), {"test": name, "repo": repo, "failed": 0, "passed_again": 0, "last": ""})
            x["failed"] += 1
            x["passed_again"] += e["passed"]
            x["last"] = max(x["last"], e["time"][:10])
    rows = sorted(sorted(tests.values(), key=lambda x: x["last"], reverse=True), key=lambda x: -x["failed"])
    return [f"ci_reruns: {len(reruns)} in the last {plural(days, 'day', 'days')} (`--flaky-days`), "
            f"{sum(e['passed'] for e in reruns)} passed when run again, "
            f"{sum(not e.get('tests') for e in reruns)} named no failed test",
            *table("flaky_tests", rows[:FLAKY_SHOWN], ["test", "repo", "failed", "passed_again", "last"])]


def checks_line():
    """`task check`'s line of `task stats`, from CHECKS; none before the first check."""
    checks = []
    for line in (CHECKS.read_text(errors="replace").splitlines() if CHECKS.exists() else []):
        with contextlib.suppress(ValueError):
            r = json.loads(line)
            if isinstance(r, dict) and r.get("verdict"):
                checks.append(r)
    if not checks:
        return []
    verdicts = {v: sum(r["verdict"] == v for r in checks) for v in (*READINESS_VERDICTS, "blocked")}
    measured = [sum(tokens(u) for u in r.get("usage") or [] if "output" in u)
                for r in checks if any("output" in u for u in r.get("usage") or [])]
    return [f"checks: {len(checks)} `task check` runs ({', '.join(f'{v} {n}' for v, n in verdicts.items())}), "
            f"median {span(median(r.get('seconds') or 0 for r in checks))}"
            + (f" and {short(median(measured))} tokens" if measured else "") + f" each ({home(CHECKS)})"]


def median(values):
    """The middle value (the upper one of an even count), or "" when there are none."""
    values = sorted(values)
    return values[len(values) // 2] if values else ""


DIGEST_GROUPS = [(DONE, "done"), (IN_REVIEW, "in_review"), (BLOCKED, "blocked"), (IN_PROGRESS, "running")]
DIGEST_GROUP_MAX = 10  # lines per group; the rest is counted
DIGEST_SECONDS = 24 * 3600  # the period of `task digest` without --since, and of the daily one
DIGEST_SINCE_MAX = 36500 * 86400  # 100 years: a longer --since would go before year 1 or overflow
NTFY_MESSAGE_MAX = 4096  # UTF-8 bytes: ntfy.sh turns a longer message into an attachment


def jsonl(path):
    """The records of a JSON Lines file this machine writes; a line a crash cut short is left out."""
    records = []
    for line in event_lines_of(path.read_text(errors="replace")) if path.exists() else []:
        with contextlib.suppress(ValueError):
            if isinstance(r := json.loads(line), dict):
                records.append(r)
    return records


def since_seconds(text):
    m = re.fullmatch(r"(\d+)([mhd])", (text or "").strip().lower())
    seconds = int(m[1]) * {"m": 60, "h": 3600, "d": 86400}[m[2]] if m else 0
    if not 0 < seconds <= DIGEST_SINCE_MAX:
        fail(f"--since takes a period like 90m, 24h or 7d, got {text!r}", "usage: task digest [--since 24h]", 2)
    return seconds


def digest_groups(events, since):
    """Each task's latest Status event, grouped: Done only when it came after since, the others (what awaits the
    human, and what still runs) whenever it came, since they still stand. Built from EVENTS alone, newest first."""
    last, replans = {}, {}
    for e in events:
        tid = e.get("id")
        if not tid:
            continue
        if e.get("event") in STATUSES:
            last[tid] = e
            replans.pop(tid, None)  # a replan is about the Blocked it came after
        elif e.get("event") == "replan":
            replans[tid] = e
    groups = {status: [] for status, _ in DIGEST_GROUPS}
    for tid, e in last.items():
        if e["event"] in groups and (e["event"] != DONE or e.get("time", "") >= since):
            groups[e["event"]].append({**e, "replan": replans.get(tid) or {}})
    return {status: sorted(g, key=lambda e: e.get("time", ""), reverse=True) for status, g in groups.items()}


def digest_item(e):
    """One task's line: its PR, or for Blocked the question to answer (the replanner's, else the reason)."""
    d, r = e.get("digest") or {}, e["replan"].get("digest") or {}
    if e["event"] == BLOCKED:
        reason = e.get("reason") or d.get("reason")
        what = [f"question: {r['question']}" if r.get("question") else f"reason: {reason}" if reason else "",
                e.get("pr") or d.get("pr") or ""]
    elif e["event"] == IN_PROGRESS:
        what = [f"since {e.get('time', '')}"]
    else:
        what = [e.get("pr") or d.get("pr") or (f"report: {d['report']}" if d.get("report") else "")]
    return " | ".join([f"#{e['id']} {e.get('title', '')}", *(w for w in what if w)])


def run_totals(runs):
    """The runs that finished in the period, summed as `task stats` counts them (tokens, credits, seconds)."""
    if not runs:
        return "runs: none finished"
    outcomes = {}
    for r in runs:
        outcomes[r.get("status") or "?"] = outcomes.get(r.get("status") or "?", 0) + 1
    usage = [u for r in runs for u in r.get("usage") or []]
    measured = [u for u in usage if "output" in u]
    credits_ = [u["credits"] for u in usage if "credits" in u]
    seconds = sum(r.get("seconds") or 0 for r in runs)
    return (f"runs: {len(runs)} finished ({', '.join(f'{n} {s}' for s, n in outcomes.items())}), "
            + (f"{short(sum(tokens(u) for u in measured))} tokens, " if measured else "")
            + (f"{sum(credits_):.2f} credits, " if credits_ else "")
            + f"{seconds // 3600}h{seconds % 3600 // 60:02d}m")


def digest_report(seconds):
    """(headline, lines) of what task-hub did in the last `seconds`, from EVENTS and METRICS: no LLM, no GitHub."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds)
             ).strftime("%Y-%m-%dT%H:%M:%SZ")
    groups = digest_groups(jsonl(EVENTS), since)
    lines = []
    for status, name in DIGEST_GROUPS:
        g = groups[status]
        lines.append(f"{name}[{len(g)}]:" if g else f"{name}: none")
        lines += [f"  {digest_item(e)}" for e in g[:DIGEST_GROUP_MAX]]
        if len(g) > DIGEST_GROUP_MAX:
            lines.append(f"  (+{len(g) - DIGEST_GROUP_MAX} more)")
    lines.append(run_totals([r for r in jsonl(METRICS) if (r.get("finished") or r.get("started") or "") >= since]))
    headline = ", ".join(f"{len(groups[status])} {name.replace('_', ' ')}" for status, name in DIGEST_GROUPS)
    return since, headline, lines


def board_url():
    """The Project's URL from the board this command already read, else from the last read saved: no GitHub."""
    return _board.get("url") or (read_json(BOARD_META).get("board") or {}).get("url", "")


def cmd_digest(a):
    """What task-hub did lately, grouped as a human reviews it: Done, In review, Blocked, Running, and the totals."""
    since, headline, lines = digest_report(since_seconds(a["since"] or "24h"))
    url = board_url()
    out(f"digest: since {since} ({headline})", *lines, *([f"board: {url}"] if url else []))


def digest_at():
    """[digest] at as (hour, minute) on this machine's clock, or None when it is not set."""
    at = config()["digest"].get("at", "").strip()
    if not at:
        return None
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", at)
    if not m:
        fail(f"[digest] at must be a time like 08:00, got {at!r}", f"fix it in {home(CONFIG)}")
    return int(m[1]), int(m[2])


def digest_due(at, local, sent):
    """Whether the daily digest is due at the local time: at is past today, and it was not sent today yet."""
    return at is not None and (local.hour, local.minute) >= at and sent != local.date().isoformat()


def daily_digest():
    """`task watch`'s daily digest through ntfy, at [digest] at. The day is noted before it is sent, so a watch that
    restarts, or a send that fails, never sends a second one that day; a day the note cannot be written sends none."""
    local = datetime.datetime.now().astimezone()
    if not digest_due(digest_at(), local, read_json(DIGEST_SENT).get("sent")):
        return []
    try:
        write_atomic(DIGEST_SENT, json.dumps({"sent": local.date().isoformat(), "time": now()}))
    except OSError as e:
        return [f"digest: not sent, could not write {home(DIGEST_SENT)}: {e}"]
    share_handover()  # before it is sent: the next parent never sends it again
    _, headline, lines = digest_report(DIGEST_SECONDS)
    title = f"task-hub digest: {headline}"
    post = ntfy_message(title, clip_lines(lines, NTFY_MESSAGE_MAX), 3, board_url())
    if not post:
        return [f"digest: {headline} (not sent: [notify] ntfy is not set)"]
    ntfy_send(post)
    return [f"digest: sent to ntfy ({headline})"]


def clip_lines(lines, limit):
    """Whole lines, as many as fit in limit UTF-8 bytes (not chars: a Japanese title takes 3 per char), with "..."
    in the last line when some were cut."""
    if len((text := "\n".join(lines)).encode()) <= limit:
        return text
    kept = []
    for line in lines:
        if len("\n".join([*kept, line, "..."]).encode()) > limit:
            break
        kept.append(line)
    return "\n".join([*kept, "..."])


def cmd_new(a):
    if not a["title"] or not a["repo"]:
        fail("--title and --repo are required",
             'task new --title "..." --repo owner/name [--base branch] [--agent name] [--research] [--blocked-by 12,14] (--goal "..." | --goal-file path)', 2)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a["repo"]):
        fail(f"--repo must look like owner/name, got {a['repo']!r}", code=2)
    if a["base"] and check_base(a["base"]):
        fail(check_base(a["base"]), code=2)
    check_agent(a["agent"])
    machine = named_machine(a["machine"]) if a["machine"] is not None else ""
    blockers = [x.strip().lstrip("#") for x in (a["blocked_by"] or "").split(",") if x.strip()]
    if not all(x.isdecimal() for x in blockers):
        fail(f"--blocked-by takes task numbers, e.g. 12 or 12,14; got {a['blocked_by']!r}", code=2)
    try:  # a goal written with PowerShell 5.1's `>` is UTF-16
        goal = read_agent_file(Path(a["goal_file"])) if a["goal_file"] else (a["goal"] or "")
    except OSError as e:
        fail(f"cannot read --goal-file {a['goal_file']}: {e.strerror or e}", code=2)
    if not goal.strip():
        fail("goal is empty", "pass --goal \"...\" or --goal-file path", 2)
    b = board()
    blocker_ids = {}
    for n in blockers:  # checked before the Issue exists: a typo must not leave a task that waits for nothing
        try:
            blocker_ids[n] = gh_json("issue", "view", n, "--repo", b["issues"], "--json", "id")["id"]
        except RuntimeError:
            fail(f"--blocked-by {n}: no Issue #{n} in {b['issues']}")
    if a["research"]:
        research_label()
    t, url = create_task(a["title"], a["repo"], goal, base=a["base"], agent=a["agent"],
                         labels=[RESEARCH_LABEL] if a["research"] else [], blocker_ids=blocker_ids,
                         asked=remember_where_asked, machine=machine)
    out("task:", f"  id: {t['id']}", f"  status: {BACKLOG}", f"  url: {url}",
        *([f"  runs_on: {machine}"] if machine else []),
        *([f"  blocked_by: {', '.join('#' + n for n in blockers)} (it starts only after they are done)"] if blockers else []),
        "help[1]:", "  Move the card to Ready, or run `task start`, when you want an agent to pick it up")


def research_label():
    """Make sure the board's Issue repo has the research label (`--force`: the same call when it is there)."""
    gh("label", "create", RESEARCH_LABEL, "--repo", board()["issues"], "--force",
       "--description", "task-hub: the deliverable is the agent's report", "--color", "0E8A16")


def create_task(title, repo, goal, base="", agent="", labels=(), blocker_ids=None, asked=None, created=None, machine=""):
    """Make the Issue, put it on the Project in Backlog, and fill its fields: `task new` and the triggers.

    asked(t): just after the card exists (where it was asked for); created(url): just after the Issue exists, before
    anything else can fail, so a trigger notes its occurrence even when the card is not complete."""
    b = board()
    f = DATA / f"new-issue-{os.getpid()}.md"  # `task new` and the watch's triggers may make one at the same time
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(goal.strip() + "\n")
    try:
        url = gh("issue", "create", "--repo", b["issues"], "--title", title, "--body-file", f,
                 *(a for label in labels for a in ("--label", label))).strip().splitlines()[-1]
    finally:
        f.unlink(missing_ok=True)
    if created:
        created(url)
    item = gh_json("project", "item-add", b["number"], "--owner", b["owner"], "--url", url, "--format", "json")
    t = {"id": url.rstrip("/").rsplit("/", 1)[-1], "item": item["id"], "title": title, "repo": repo, "status": None}
    if asked:
        asked(t)
    if blocker_ids:
        this = gh_json("issue", "view", t["id"], "--repo", b["issues"], "--json", "id")["id"]
        for blocker in blocker_ids.values():
            graphql(ADD_BLOCKED_BY, issue=this, blocker=blocker)
    if machine:  # before its column and repo: the parent's autopilot must not take it for a card of its own
        set_runs_on(t, machine)
    set_status(t, BACKLOG)
    set_text(t, "Target repo", repo)
    if base:
        set_text(t, "Base branch", base)
    if agent:
        set_text(t, "Agent", agent)
    return t, url


def pick(candidates):
    """Let the human choose a task in the terminal: fzf if installed, else a numbered menu."""
    if shutil.which("fzf"):
        lines = "\n".join(f"{t['id']}\t{t['status']:<8}\t{t['title']}\t{t['repo']}" for t in candidates)
        r = subprocess.run(["fzf", "--height", "40%", "--reverse", "--prompt", "start task> ",
                            "--delimiter", "\t", "--with-nth", "2.."], input=lines, stdout=subprocess.PIPE, text=True)
        return r.stdout.split("\t", 1)[0].strip() or None
    for n, t in enumerate(candidates, 1):
        print(f"  {n}) #{t['id']} [{t['status']}] {t['title']} ({t['repo']})")
    try:
        choice = input("start which? (number, empty to cancel): ").strip()
    except EOFError:  # Ctrl-D
        return None
    return candidates[int(choice) - 1]["id"] if choice.isdigit() and 0 < int(choice) <= len(candidates) else None


def refuse_running_elsewhere(t, then):
    """Stop when another machine works on the card (a run, a conflict fix, a replanner): two machines must never work
    on one card. Asked of GitHub now, with several machines only."""
    if not machine_config():
        return
    on = still_on(t["id"], ask_machines())
    if on or t["status"] == IN_PROGRESS and t["runs_on"] and not ours(t):
        fail(f"task {t['id']} is running on {on or t['runs_on']}", then)


def give_to_machine(t, name):
    """`task start --machine`: the card's machine first, then the Status read again, so a start on the machine it had
    is seen here or there (claim_run). name "": none, for the parent to choose."""
    had = t["runs_on"] or ""
    if name:
        forget_choice(t)
    if had.lower() == name:
        return
    if t["running"]:  # a replanner after Blocked, a conflict fix
        fail(f"task {t['id']} is still running here ({t.get('stage') or 'starting'})", "give it away once it has finished")
    set_runs_on(t, name)
    if card_now(t).get("status") == IN_PROGRESS:
        set_runs_on(t, had)
        fail(f"task {t['id']} just started on {had or 'the parent machine'}", "it goes on there; nothing was changed")


def take_over_from(t, gone, name):
    """`task start --machine` for a card that a machine which stopped answering was running: the person decides that it
    starts again elsewhere. That machine sees it when it is back, and stops its run (give_way)."""
    card = card_now(t)
    if card.get("status") != IN_PROGRESS or (card.get("runs_on") or "").lower() != gone:
        fail(f"task {t['id']} changed just now ({card.get('status') or 'off the board'})", "look at it again; nothing was changed")
    if name:
        forget_choice(t)
    set_runs_on(t, name)


def starts_elsewhere(t):
    """The output line of a card that `task start` or `task send-back` moved to Ready for another machine."""
    if t["status"] != READY or mine(t) or not t["runs_on"] and leading():
        return []
    return [f"  runs_on: {t['runs_on']} (it starts there at that machine's next check, not here)" if t["runs_on"] else
            "  runs_on: none yet (the parent machine gives it to one at its next check)"]


def cmd_start(a):
    check_agent(a["agent"])
    this_machine()
    machine = named_machine(a["machine"]) if a["machine"] is not None else None
    tid = a.get("id")
    if tid is None:
        candidates = [t for t in tasks() if t["status"] in StatusLifecycle.startable_by_human]
        if not candidates:
            out("start: 0 Backlog or Blocked tasks to start")
            return
        if len(candidates) == 1:
            tid = candidates[0]["id"]
        elif sys.stdin.isatty() and sys.stdout.isatty():
            tid = pick(candidates)
            if not tid:
                out("start: cancelled")
                return
        else:
            out(*table("candidates", candidates, ["id", "title", "status"]))
            fail("several tasks can be started; say which", "task start <id>", 2)
    t = get(tid)
    gone = gone_with(t) if machine is not None else ""
    if gone and gone == machine:
        fail(f"{gone} does not answer, and task {t['id']} runs there", "choose another machine, or any")
    if not gone:
        refuse_running_elsewhere(t, f"wait for that run to end, or stop it with `task stop {t['id']}`; two machines never "
                                    "run one card. If that machine is gone: once `task machine` here says it does not answer, "
                                    f"`task start {t['id']} --machine <name or any>` starts it elsewhere")
    if not gone and t["status"] in (READY, IN_PROGRESS) and not a["agent"] and machine in (None, (t["runs_on"] or "").lower()):
        if machine:  # the machine the parent had chosen: from now on it is the person's choice
            forget_choice(t)
        out(f"task: #{t['id']} already {t['status']} (no-op)", *starts_elsewhere(t))
        return
    if not gone and t["status"] not in StatusLifecycle.startable_explicitly:
        fail(f"task {t['id']} is {t['status']}; only Backlog or Blocked tasks can be started")
    parallel(), comments_from("", strict=True)  # a bad config stops before the card moves
    if gone:
        take_over_from(t, gone, machine)
    elif machine is not None:
        give_to_machine(t, machine)
    if a["agent"]:
        set_text(t, "Agent", a["agent"])
    set_status(t, READY)
    lines, board_ = sync(started_here=True)
    t = next((card for card in board_ if card["id"] == t["id"]), t)
    out("task:", f"  id: {t['id']}", f"  title: {q(t['title'])}", f"  status: {t['status']}", *starts_elsewhere(t),
        *([f"  waits_for: {t['waits_for']} (it starts by itself once they are done)"] if t["waits_for"] else []), *lines)


def comment_text(a, name, optional=False):
    """The text of `task comment` and `task send-back` (optional: "" when none is given, for `--choice`): the argument, `--file path`, or `-` (or `--file -`) for
    stdin; UTF-8 (or UTF-16 with its BOM, as PowerShell 5.1 writes it). Empty is an error, before anything changes."""
    if a["file"] is not None and a.get("text") is not None:
        fail("give the text or --file, not both", f"usage: {COMMANDS[name][3]}", 2)
    src = a["file"] if a["file"] is not None else a.get("text")
    if src is None and optional:
        return ""
    if src is None:
        fail("the comment text is missing", f"usage: {COMMANDS[name][3]}", 2)
    if src == "-":
        text = agent_text(sys.stdin.buffer.read())
    elif a["file"] is not None:
        try:
            text = read_agent_file(Path(src))
        except OSError as e:
            fail(f"cannot read --file {src}: {e.strerror or e}", code=2)
    else:
        text = src
    text = text.strip()
    if not text:
        fail("the comment is empty", f"usage: {COMMANDS[name][3]}", 2)
    if text.startswith("<!-- task-hub"):  # human_comments() would take it for task-hub's own and never pass it on
        fail('a comment must not start with "<!-- task-hub" (task-hub\'s own comments do)', code=2)
    return text


def human_comment(t, text):
    """Post text on the task's Issue as the person signed in to gh, with no task-hub marker: human_comments() gives it
    to the next run. Returns the comment's URL as gh prints it ("" when it prints none)."""
    f = DATA / f"human-comment-{t['id']}-{os.getpid()}.md"  # never comment()'s file: a run may be reporting right now
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text + "\n", encoding="utf-8")
    try:
        printed = gh("issue", "comment", t["id"], "--repo", board()["issues"], "--body-file", f)
    finally:
        f.unlink(missing_ok=True)
    return next((line.strip() for line in reversed(printed.splitlines()) if line.strip().startswith("http")), "")


def cmd_comment(a):
    """A note on the task's Issue, recorded as yours; nothing else changes."""
    text = comment_text(a, "comment")
    t = get(a["id"])
    url = human_comment(t, text)
    out("comment:", f"  id: {t['id']}", f"  status: {t['status']}", *([f"  url: {url}"] if url else []),
        f"  lines: {len(text.splitlines())}")


def cmd_send_back(a):
    """The comment, then the card runs again with it on the same branch and PR: from In review, wait for merge, or
    Blocked. A PR in the merge queue leaves it first."""
    choice = a.get("choice")
    if choice is not None and not re.fullmatch(r"[1-9]\d{0,2}", choice):
        fail(f"--choice needs the number of an option, got {choice!r}", f"usage: {COMMANDS['send-back'][3]}", 2)
    text = comment_text(a, "send-back", optional=choice is not None)
    this_machine()
    t = get(a["id"])
    if choice is not None:  # before anything is written: only the latest question of a Blocked card is answered
        if t["status"] != BLOCKED:
            fail(f"task {t['id']} is {t['status']}, not Blocked: --choice answers a Blocked task's question",
                 "send it back with a text instead, or `task show` it")
        question = asked(t["id"])
        check_question(t, question)
        if not question:
            fail(f"task {t['id']} has no question with choices to answer",
                 "answer in words: task send-back <id> \"text\"")
        if int(choice) > len(question["choices"]):
            fail(f"--choice {choice}: the question has {len(question['choices'])} options",
                 "\n".join(question["choices"]))
        text = answer_text(question, int(choice), text)
    if t["status"] not in StatusLifecycle.sendable_back:
        why = {BACKLOG: "it has not run yet: `task start` it", READY: "it is about to start already",
               IN_PROGRESS: "its run is still going: comment with `task comment`, then send it back once it ends",
               DONE: "it is closed: make a new task with `task new`"}.get(t["status"], "")
        fail(f"task {t['id']} is {t['status']}; only In review, {WAIT_FOR_MERGE} or Blocked tasks can be sent back",
             why or None)
    if t["running"]:  # a replanner after Blocked, or the merge queue's conflict fix in its worktree
        fail(f"task {t['id']} is still running ({t.get('stage') or 'starting'})", "send it back once it has finished")
    refuse_running_elsewhere(t, "send it back once that has finished")
    parallel(), comments_from("", strict=True)  # a bad config stops before anything changes
    before = t["status"]
    url = human_comment(t, text)  # first: the comment is on the Issue whatever fails next
    queued = any(e["id"] == t["id"] for e in read_queue())
    if queued:
        queue_drop(t["id"])  # as `task merge --cancel`: the merge queue must never merge what is being redone
    set_status(t, READY)
    lines, board_ = sync(started_here=True)
    t = next((card for card in board_ if card["id"] == t["id"]), t)
    out("send-back:", f"  id: {t['id']}", f"  title: {q(t['title'])}", f"  from: {before}", f"  status: {t['status']}",
        *([f"  answer: {choice}"] if choice is not None else []),
        *([f"  url: {url}"] if url else []), f"  left_queue: {'yes' if queued else 'no'}", *starts_elsewhere(t),
        *([f"  pr: {t['pr']}"] if t.get("pr") else []),
        *([f"  waits_for: {t['waits_for']} (it starts by itself once they are done)"] if t["waits_for"] else []), *lines)


def cmd_done(a):
    this_machine()
    t = get(a["id"])
    if t["status"] == DONE:
        out(f"task: #{t['id']} already Done (no-op)")
        return
    refuse_running_elsewhere(t, f"stop it with `task stop {t['id']}` first; if that machine is gone for good, close "
                                "the Issue on GitHub")
    # the lock: a sync may be resuming the run (its pane was closed) right now
    with launch_lock(t["id"]) as mine:
        if t["running"] or not mine or alive(load_run(t["id"])):  # whatever the Status: a replanner runs after Blocked
            fail(f"task {t['id']} is still running ({t.get('stage') or 'starting'})",
                 "stop the agent in its herdr workspace first, then retry")
        left = cleanup(t)
    i = issue(t)
    t["link"] = i["link"]  # read anyway: closing the team's copy too costs no other read
    t["link_project"] = i["link_project"]
    if i["state"] != "CLOSED":
        gh("issue", "close", t["id"], "--repo", board()["issues"])
    to_team(t, "the close", lambda team, n: team.close(n))
    status = t["status"]
    set_status(t, DONE)
    # merged on GitHub before the merge watch saw it: its branch there goes, as the watch's close would delete it
    branch = delete_merged_branch(t) if StatusLifecycle.needs_merge_watch({**t, "status": status}) or \
        status == BLOCKED else ""
    try:
        archived = archive_lines(archive_overflow()) if leading() else []
    except RuntimeError as e:  # the next card that gets Done tries again
        archived = [f"error: archiving old Done cards: {e}"]
    out("task:", f"  id: {t['id']}", f"  status: {DONE}", *([f"  branch: {branch}"] if branch else []),
        *([f"cleanup: {left}; `task` or `task watch` tries again"] if left else []), *archived)


def enqueue(t):
    """`task merge <id>` and the phone's Merge button: the card's PR joins the merge queue, as (entry, position).
    Raises ValueError as mergeable_entry; the caller has made sure it is not queued yet."""
    if several_machines() and queue_column() == IN_REVIEW:  # sync says why
        raise ValueError(f"the merge queue needs the Status {WAIT_FOR_MERGE} when several machines share the board",
                         "add it to the Project's Status field (docs/setup.md)")
    e = mergeable_entry(t)
    n = change_queue(lambda q: q.append(e) or position(q, e))
    column = queue_column()
    if t["status"] != column:
        set_status(t, column)
    emit(t, "queued", pr=e["pr"], reason=f"position {n} in the merge queue of {e['repo']}")
    return e, n


def mergeable_entry(t):
    """The queue entry of a card that may join the merge queue; ValueError(why, what to do) when it may not."""
    if t["status"] not in (IN_REVIEW, WAIT_FOR_MERGE, BLOCKED):
        raise ValueError(f"task {t['id']} is {t['status']}; only In review, {WAIT_FOR_MERGE} or Blocked tasks with a PR "
                         "can be queued")
    if t["running"]:
        raise ValueError(f"task {t['id']} is still running ({t.get('stage') or 'starting'})",
                         "queue it once it has finished")
    if machine_config() and (on := still_on(t["id"], ask_machines())):
        raise ValueError(f"task {t['id']} is still running on {on}", "queue it once it has finished")
    e = queue_entry(t)
    if not e:
        raise ValueError(f"task {t['id']} has no open PR to merge",
                         "a research task's report has nothing to merge: `task done` it")
    return e


def cmd_merge(a):
    """Approve a PR for the merge queue (or, with --cancel, take it out); no id: the queue as it is. The queue is the
    parent's: on another machine the card's column says it, and the parent reads that at its next check."""
    if machine_config() and not leading() and parent_here():  # its watch is stopped, say: it may still be the parent
        this_machine(), machine_check()
    if not handed() and a.get("id") is not None:
        return merge_from_here(a)
    if leading() and not handed():
        fail("this machine is the parent, but does not know yet what the last one left", "see `task machine`")
    if not parent_here():
        fail("the merge queue is on the parent machine, and this is another one", "run it there; `task merge <id>` "
             "and `task merge <id> --cancel` work here too")
    if not merge_config()["queue"]:
        fail("the merge queue is off", f"set  [merge]  queue = on  in {home(CONFIG)} (docs/operations.md)")
    if a.get("resume"):
        repo = a["resume"]
        p = change_merge_state(lambda state: state["paused"].pop(repo.lower(), None))
        share_handover()  # the next parent goes on with it too
        out(f"merge: the queue of {repo} " + (f"goes on (it was paused: {p.get('reason', '')})" if p else
                                              "is not paused (no-op)"))
        return
    if a.get("id") is None:
        state = read_merge_state()
        q = state["queue"]
        # rerun: the commit whose failed checks the queue ran again (once per commit)
        out(*(table("queue", [{**e, "position": position(q[:n + 1], e),
                               "rerun": str(rerun_of(e).get("sha") or "")[:7]} for n, e in enumerate(q)],
                    ["position", "id", "repo", "step", "rerun", "pr"]) if q else ["queue: empty"]),
            *local_ci_lines(q),
            *(table("paused", [{"repo": p.get("repo") or r, **p} for r, p in state["paused"].items()],
                    ["repo", "id", "revert", "reason"]) if state["paused"] else []))
        return
    this_machine()
    t = get(a["id"])
    queued = next((e for e in read_queue() if e["id"] == t["id"]), None)
    if a["cancel"]:
        if not queued:
            out(f"merge: #{t['id']} is not queued (no-op)")
            return
        queue_drop(t["id"])  # a test of it on this machine sees that and stops (local_ci_wanted)
        if t["status"] in (WAIT_FOR_MERGE, IN_REVIEW):
            tell_cancel(t)
        if t["status"] == WAIT_FOR_MERGE:
            set_status(t, IN_REVIEW)
        testing = (queued.get("local_ci") or {}).get("state") == "running"
        out("merge:", f"  id: {t['id']}", "  queued: no", f"  status: {t['status']}",
            *(["  local_ci: stopping"] if testing else []))
        return
    if queued:
        out(f"merge: #{t['id']} already queued, step {queued.get('step') or 'update'} (no-op)")
        return
    try:
        e, n = enqueue(t)
    except ValueError as x:
        fail(*x.args)
    out("merge:", f"  id: {t['id']}", f"  pr: {e['pr']}", f"  status: {t['status']}", f"  position: {n}",
        "help[1]:", f"  `task watch` keeps it up to date with its base and merges it once its checks pass; "
                    f"`task merge {t['id']} --cancel` takes it out")


def tell_cancel(t):
    """Say on the Issue that a person took the card's approval back, before the card moves. A machine that looked
    neither at the approval nor at the cancel sees In review before and after, and [autopilot] on it, now or once it is
    the parent, must not take the approval back up (autopilot_merge). A machine alone has nobody to tell."""
    if several_machines():
        comment(t, f"{MERGE_MARK}{run_line(IN_REVIEW, pr=t.get('pr') or '')}\n\n## Merge queue\n\nTaken out of the queue "
                   f"on {machine_config()['name']} (`task merge {t['id']} --cancel`): it waits for you.")


def merge_from_here(a):
    """`task merge <id>` and its --cancel while this machine is not the parent: only the card's column changes."""
    this_machine()
    t = get(a["id"])
    if a["cancel"]:
        if any(e["id"] == t["id"] for e in read_queue()):  # the parent itself, with its watch stopped
            queue_drop(t["id"])
        if t["status"] != WAIT_FOR_MERGE:
            out(f"merge: #{t['id']} is not in {WAIT_FOR_MERGE} (no-op)")
            return
        tell_cancel(t)
        set_status(t, IN_REVIEW)
        out("merge:", f"  id: {t['id']}", "  queued: no (the parent takes it out before it is merged)",
            f"  status: {t['status']}")
        return
    if t["status"] == WAIT_FOR_MERGE:
        out(f"merge: #{t['id']} is in {WAIT_FOR_MERGE} already (no-op)")
        return
    try:
        e = hand_to_queue(t)
    except ValueError as x:
        fail(*x.args)
    out("merge:", f"  id: {t['id']}", f"  pr: {e['pr']}", f"  status: {t['status']}",
        "  position: the parent machine queues it at its next check")


def hand_to_queue(t):
    """Approve the card's PR on a machine that is not the parent: the card moves to wait for merge, from where the
    parent's merge queue takes it, once (merge_queue). ValueError when it cannot, as enqueue."""
    if queue_column() != WAIT_FOR_MERGE:
        raise ValueError(f"the merge queue needs the Status {WAIT_FOR_MERGE} when several machines share the board",
                         "add it to the Project's Status field (docs/setup.md)")
    e = mergeable_entry(t)
    set_status(t, WAIT_FOR_MERGE)
    return e


def cmd_share(a):
    to, project = a["to"] or "", a["project"] or ""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", to):
        fail(f"--to must be the team's repo as owner/name, got {to!r}", f"usage: {COMMANDS['share'][3]}", 2)
    if project and not re.fullmatch(r"[\w.-]+/\d+", project):
        fail(f"--project must look like owner/number, got {project!r}", f"usage: {COMMANDS['share'][3]}", 2)
    this_machine()
    t = get(a["id"])
    refuse_running_elsewhere(t, "share it once that run has ended: a shared card runs on the machine that shared it, "
                                "whose [share] its copy needs")
    i = issue(t)
    if i["link"]:  # the same share again changes nothing; one task has one copy
        out(f"share: #{t['id']} already shared as {i['link']} (no-op)",
            f"  issue: https://github.com/{i['link'].replace('#', '/issues/')}", *share_pr(t, i["link"]))
        return
    try:
        settings = share_config(to)
    except RuntimeError as e:
        fail(str(e), f"fix it in {home(CONFIG)}")
    team = TeamGitHub(to, project or settings["project"])
    column = team.prepare(t["status"], settings)
    try:
        number, url = team.create_issue(settings["title"] + t["title"], share_body(i["body"]))
    except RuntimeError as e:
        fail(f"cannot create an Issue in {to}: {e}",
             f"check that `gh auth status` shows an account that can open Issues in {to}; nothing was changed")
    ref = team.ref(number)
    try:  # first: from now on `task share` finds the copy, whatever fails after it
        comment(t, f"{LINK_MARK}\nShared to {ref}: {url}\n" +
                (f"Project: {team.project}\n" if team.project else ""))
    except RuntimeError as e:
        fail(f"made {url}, but could not note it on #{t['id']}: {e}",
             f"close {url} and run this again, or comment `{LINK_MARK} {ref}` on #{t['id']} by hand")
    try:
        forget_choice(t)
        if not mine(t):  # its later moves and reports are copied by the machine that makes them, with this one's [share]
            set_runs_on(t, machine_config()["name"])
        for body in i["own_comments"]:
            team.comment(number, body)
        team.add_card(url)
        lines = share_pr(t, ref)
    except RuntimeError as e:
        fail(f"made and linked {url}, but then: {e}",
             "add the rest by hand on GitHub (task-hub's reports, the card on the Project); "
             "`task share` will not make another Issue")
    out("share:", f"  id: {t['id']}", f"  issue: {url}", f"  comments: {len(i['own_comments'])}",
        *([f"  project: {team.project}", f"  status: {column or '(none)'}"] if team.card else []), *lines,
        *([f"help: the team's Project has no column for {t['status']}: set  [share]  status.{t['status']} = <column>"]
          if team.card and not column else []))


COMMANDS = {
    # name: (handler, positional args (optional ones end with ?), flags(name -> takes_value), help)
    "start": (cmd_start, ["id?"], {"agent": True, "machine": True},
              "task start [<id>] [--agent name] [--machine name]  # approve a Backlog task or re-run a Blocked one; no "
              "id = pick one; --machine: on that machine (or any), when several share the board ([machine])"),
    "watch": (cmd_watch, [], {}, f"task watch  # start Ready cards automatically (checks every {WATCH_SECONDS}s)"),
    "intake": (cmd_intake, [], {}, "task intake  # turn messages on the [intake] ntfy topic into Backlog cards (from "
               "the phone)"),
    "show": (cmd_show, ["id"], {"full": False, "digest": False, "json": False, "files": False},
             "task show <id> [--full | --digest | --json [--files]]  # the Issue and its latest report; --digest: only "
             "what to decide from; --json: the card, the Issue's body, its latest report and its comments as one JSON "
             "object; --files: also the size of its PR and the files it changes"),
    # --for: internal, how another machine asks this one (answer_for)
    "log": (cmd_log, ["id"], {"full": False, "for": True}, "task log <id> [--full]  # the run's output, from the machine "
            "that runs the card ([machines] <name>.command) when several share the board"),
    "stop": (cmd_stop, ["id"], {"for": True},
             "task stop <id>  # stop the task's run, on the machine that runs the card, as Ctrl-C in its tab: what it "
             "did so far is pushed and the card goes Blocked (not on Windows)"),
    "open": (cmd_open, ["id"], {},
             "task open <id>  # open the task's worktree in your IDE ([ide] open), or print its path"),
    "new": (cmd_new, [], {"title": True, "repo": True, "base": True, "agent": True, "goal": True, "goal-file": True,
                          "research": False, "blocked-by": True, "machine": True},
            'task new --title "..." --repo owner/name [--base branch] [--agent name] [--research] [--blocked-by 12,14] '
            '[--machine name] (--goal "..." | --goal-file path)'),
    "comment": (cmd_comment, ["id", "text?"], {"file": True},
                'task comment <id> ("text" | --file path | -)  # a comment on the task\'s Issue, as you: the next run '
                "reads it; nothing else changes"),
    "send-back": (cmd_send_back, ["id", "text?"], {"file": True, "choice": True},
                  'task send-back <id> ("text" | --file path | - | --choice <number> ["note"])  # the same comment, '
                  "then the card runs again with it "
                  f"(from In review, {WAIT_FOR_MERGE} or Blocked): same branch, same PR; a queued PR leaves the merge "
                  "queue first"),
    "done": (cmd_done, ["id"], {}, "task done <id>  # close or cancel by hand (a merged PR closes it automatically)"),
    "merge": (cmd_merge, ["id?"], {"cancel": False, "resume": True},
              "task merge [<id>] [--cancel] [--resume <owner/name>]  # approve the task's PR for the merge queue "
              "([merge] queue = on): `task watch` merges its base into it (an agent fixes conflicts), waits for its checks "
              "and merges it, one PR per repo at a time; --cancel takes it out; --resume: go on after a revert paused "
              "the repo's queue; no id: the queue"),
    "share": (cmd_share, ["id"], {"to": True, "project": True},
              "task share <id> --to owner/name [--project owner/number]  # copy a task to a team's GitHub: an Issue "
              "with its Goal and task-hub's reports, and a card on the team's Project ([share] in the config); "
              "its PR then closes both"),
    "check": (cmd_check, ["id"], {"no-write": False, "ref": True, "goal-file": True},
              "task check <id> [--no-write [--ref commit] [--goal-file path]]  # Goldfish agents read only the card's "
              "Goal and its repo's base branch and say GO or NO-GO: on the Issue and in the Project's Pre-start check field "
              "([runner] pre_start_check gates starting on it); --no-write prints the verdict and writes nothing (any card), "
              "--ref checks against that commit of the repo, --goal-file checks that text as the Goal (a past card's "
              "Goal before it was edited)"),
    "review": (cmd_review, ["id"], {"no-write": False, "ref": True, "base": True, "mode": True, "goal-file": True,
                                    "report-file": True, "instructions-file": True, "sent-file": True,
                                    "setup": False},
               "task review <id> --no-write --ref <commit> [--base <commit>] [--mode agent|goldfish] [--report-file path] "
               "[--goal-file path] [--instructions-file path] [--sent-file path] [--setup]  # a trial of the automated "
               "review of a card's code at --ref (from --base, else where it left the base branch), in [runner] "
               "review_mode or --mode: prints the verdict and writes nothing; --mode agent needs the agent's report as "
               "--report-file; --instructions-file replaces worker/REVIEW.md's reviewer instructions, --sent-file gives "
               "the findings an earlier review sent the work back with, --setup runs [env] and [setup] first"),
    "list": (cmd_list, [], {"watch": False, "max-age": True},
             "task list [--watch] [--max-age seconds]  # the open cards, read only: starts nothing (use `task` to start "
             f"Ready cards); --watch redraws them every {WATCH_SECONDS}s; the board read by any task-hub command in the "
             f"last --max-age seconds (default {LIST_MAX_AGE}) is shown without asking GitHub, 0 always asks"),
    "machine": (cmd_machine, ["what?", "name?"], {"for": True}, "task machine [parent <name> | pause <name> | resume <name> | "
                "check <name>]  # the machines that "
                "share the board ([machine]), which one is the parent, and the room each has; parent: that machine becomes the parent; pause: that machine starts no "
                "new card, and what runs there goes on; check: whether `task log` and `task stop` here reach that machine, step by step"),
    "events": (cmd_events, [], {"follow": False, "next": False, "after": True, "only": True, "digest": False},
               "task events [--follow | --next [--after N] | --after N] [--only \"In review,Blocked\"] [--digest]  # what "
               "task-hub did lately; --follow prints each new event as it happens, --next waits for the next ones and "
               "exits, --after N alone prints those after line N without waiting, "
               "--digest adds each event's digest below it"),
    "stats": (cmd_stats, [], {"flaky-days": True},
              "task stats [--flaky-days N]  # outcomes of the runs on this machine: reviews, retries, blocks, "
              "replanner, tokens; and the tests that failed when the merge queue ran CI again, the most failed "
              f"first, over the last N days (default {FLAKY_DAYS})"),
    "digest": (cmd_digest, [], {"since": True},
               "task digest [--since 24h]  # what task-hub did lately: Done, In review (PRs), Blocked (questions), "
               "Running, and the runs' totals; [digest] at sends it to ntfy once a day from `task watch`"),
    "update": (cmd_update, [], {}, "task update  # update task-hub to its newest release (an installer's clone: by "
               "that release's installer), restart the launchd "
               "`task watch`, copy Kiro's hook and workflow again, install the new board extension where it is "
               "installed"),
    "feedback": (cmd_feedback, [], {"feature": False},
                 "task feedback [--feature]  # report a bug (or ask for a feature) on task-hub's GitHub: opens the "
                 "form with the version and OS filled in, or prints its URL"),
    "_run": (cmd_run, ["id"], {}, "task _run <id>  # internal: one agent run, started by task-hub"),
    "_view": (cmd_view, ["id"], {}, "task _view <id>  # internal: the run's log and the card's state (OSC 7501), in the "
              "Rex tab task-hub opens (not on Windows)"),
    "_fix": (cmd_fix, ["id", "base"], {}, "task _fix <id> <base>  # internal: one conflict fix, started by the merge queue"),
    "_local-ci": (cmd_local_ci, ["key"], {}, "task _local-ci <key>  # internal: one test of the merge queue's first PR on "
                  "this machine, started by the merge queue when GitHub had no runner"),
    "_kiro-copy": (cmd_kiro_copy, ["key"], {"to": True},
                   "task _kiro-copy kiro-hook|kiro-workflow [--to FILE]  # internal, for windows/install.ps1 and "
                   "doctor.ps1: writes Kiro's hook or workflow as Kiro on this OS runs it, or without --to prints the "
                   "SHA-256 of that"),
    "_kiro-extension": (cmd_kiro_extension, [], {"install-missing": False},
                        "task _kiro-extension [--install-missing]  # internal, for kiro/install.sh and "
                        "windows/install.ps1: installs this release's board extension in the IDEs that have an older "
                        "one (with --install-missing, in Kiro without it too, unless the installer's record says the "
                        "person removed it)"),
    "_home": (cmd_home, [], {}, "task  # sync with the board, start Ready tasks, show what needs you"),
}

# `task help`: the only commands a person needs at first, without flags; `task help --all` prints all of COMMANDS.
# At most 15 lines of 80 columns
SHORT_HELP = """\
In Kiro or Claude Code, just say it in the chat, for example:
  "make this a task", "start #12", "what needs me?"

commands to know first:
  task list            # see what is running and what needs you
  task show <id>       # read a task and its report before you decide
  task start <id>      # approve a Backlog task, or run a Blocked one again
  task merge <id>      # approve a finished PR (only with [merge] queue = on)
  task send-back <id>  # ask for changes: say what to fix, and it runs again

every command: task help --all
one command's flags: task <command> --help"""


def main(argv):
    if argv in (["-v"], ["-V"], ["--version"]):
        print(VERSION)
        return
    if not argv:
        argv = ["_home"]
    if argv[0] in ("-h", "--help", "help"):
        if "--all" not in argv[1:]:
            out(SHORT_HELP)
            return
        out("commands:", "  task  # sync with the board, start Ready tasks, show what needs you",
            *("  " + c[3] for n, c in COMMANDS.items() if not n.startswith("_")))
        return
    name, rest = argv[0], argv[1:]
    if name not in COMMANDS:
        # "unknown command" and "commands: " stay: windows/install.ps1 and doctor.ps1 tell an older task-hub by them
        fail(f"unknown command {name!r}", "run `task help`; commands: " +
             ", ".join(n for n in COMMANDS if not n.startswith("_")), 2)
    handler, positional, flags, usage = COMMANDS[name]
    if "--help" in rest:
        out(f"usage: {usage}")
        return
    a = {f.replace("-", "_"): (None if takes else False) for f, takes in flags.items()}
    pos = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok.startswith("--"):
            f = tok[2:]
            if f not in flags:
                fail(f"unknown flag {tok} for `{name}`", f"usage: {usage}", 2)
            if flags[f]:
                if i + 1 >= len(rest):
                    fail(f"{tok} needs a value", f"usage: {usage}", 2)
                a[f.replace("-", "_")] = rest[i + 1]
                i += 1
            else:
                a[f.replace("-", "_")] = True
        else:
            pos.append(tok)
        i += 1
    required = [p for p in positional if not p.endswith("?")]
    if not len(required) <= len(pos) <= len(positional):
        fail(f"`{name}` takes {len(positional)} argument(s), got {len(pos)}", f"usage: {usage}", 2)
    a.update(zip((p.rstrip("?") for p in positional), pos))
    try:
        handler(a)
    except RuntimeError as e:  # GitHub or git failed: say what, never a traceback
        fail(str(e), hint(e))
    except KeyboardInterrupt:  # Ctrl-C: the person knows why it stopped
        sys.exit(130)


def hint(e):
    """The help line for a failure, when there is a known next step."""
    if isinstance(e, NoPs):
        return "put ps on PATH (/bin on macOS; on Linux the package procps) and run it again; until then no card is " \
               "moved or started"
    if "gh not found (" in str(e):  # also inside "cannot read GitHub Project ...": not a permissions problem
        return "install GitHub CLI (https://cli.github.com, docs/setup.md), then run `gh auth login`"
    if "rate limit" in str(e).lower():  # not a permissions problem: waiting fixes it
        return "GitHub limits GraphQL calls per hour; wait for the limit to reset and run again"
    if str(e).startswith("cannot read GitHub Project"):
        return "run `gh auth refresh -s project` and check [board] project in the config"
