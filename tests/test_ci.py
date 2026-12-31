"""What CI runs for a change (tests/ci/scope.py, CONTRIBUTING.md テスト): only the docs tests for docs alone, only
task-rs's and the docs tests for task-rs alone.

- A change of docs alone (Markdown at the top, docs/, site/, assets/) is docs only; one more file of code, tests,
  workflows, or Markdown the agents run on (worker/, skills/, ...) makes it a change for all the tests.
- A change of rust/ and tests/test_task_rs.py, with or without docs, is rust only; one more file makes it a change for
  all the tests, and so does a file moved out of rust/ (but to docs) or tests/test_task_rs.py deleted.
- A tests/test_task_rs.py that cannot be imported, or has no tests left, fails the rust-only run.
- No base (a push to main, a run by hand) and no change run all the tests.
- The docs tests and the task-rs tests named for tests/run.py are all there.
- tests/ci/local.py, what the merge queue runs on your machine when GitHub has no Mac, runs what the job `test` of
  macos.yml does, in its order, and never passes without a tool it needs.
- The release workflow attaches the board extension's VSIX and the Mac task-gpui binary to each published release
  (docs/release.md), with its actions pinned to a commit, as a workflow that can write should.
- The task-rs-linux workflow tests the static Linux binary of task-rs and attaches it to a published task-rs-v*
  pre-release only, under the name rust/README.md downloads (test_task_rs.ReadmeTest reads that file).
- The workflows keep the jobs the branch rules and the merge queue wait for (macos test, windows test and
  standard-user): never skipped as a whole, never left out by a path filter, and each step runs on the changes STEPS
  says.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCOPE = ROOT / "tests" / "ci" / "scope.py"
WORKFLOWS = ROOT / ".github" / "workflows"
sys.path.insert(0, str(SCOPE.parent))
import local  # noqa: E402
import scope  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})


def jobs(workflow):
    """{job name: its lines} of a workflow, read by indentation (no YAML parser in the standard library)."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    found, name = {}, None
    for line in text.splitlines():
        if m := re.match(r"^  ([\w-]+):\s*(#.*)?$", line):
            name = m[1]
            found[name] = []
        elif name:
            found[name].append(line)
    return found


class ScopeTest(unittest.TestCase):

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        git(self.repo, "init", "-q", "-b", "main")
        self.write("README.md", "app\n", "docs/setup.md", "setup\n", "bin/task_hub.py", "print()\n",
                   "skills/task/SKILL.md", "skill\n")
        git(self.repo, "checkout", "-q", "-b", "task/1")

    def write(self, *pairs, message="change"):
        for path, text in zip(pairs[::2], pairs[1::2]):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)

    def scope(self, *args, output=None):
        env = {**os.environ, "GITHUB_OUTPUT": str(output or "")}
        r = subprocess.run([sys.executable, str(SCOPE), *args], cwd=self.repo, capture_output=True, text=True,
                           encoding="utf-8", env=env)
        return r.returncode, r.stdout, r.stderr

    def test_docs_alone_run_only_the_docs_tests(self):
        self.write("README.md", "app, better\n", "docs/日本語.md", "新しい\n", "site/index.html", "<p>\n",
                   "assets/media/a.png", "png", "CONTRIBUTING.md", "c\n")
        output = self.repo.parent / f"{self.repo.name}-output"
        self.addCleanup(output.unlink, missing_ok=True)
        output.write_text("before=1\n")
        self.assertEqual(self.scope("main", output=output),
                         (0, "docs_only=true  # 5 file(s) changed, all docs: only the docs tests\n", ""))
        self.assertEqual(output.read_bytes(), b"before=1\ndocs_only=true\n")  # for steps.scope.outputs, no \r

    def test_one_file_besides_the_docs_runs_all_the_tests(self):
        for path in ("bin/task_hub.py", "tests/test_x.py", ".github/workflows/macos.yml", "skills/task/SKILL.md",
                     "worker/PROMPT.md", ".kiro/steering/setup.md", "kiro/board-extension/README.md", "LICENSE"):
            with self.subTest(path):
                git(self.repo, "reset", "-q", "--hard", "main")
                self.write("README.md", "app, better\n", path, "changed\n")
                code, out, _ = self.scope("main")
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("docs_only=false  # 2 file(s) changed, not only docs "
                                               f"({path}): all the tests"), out)

    def test_a_file_moved_out_of_the_docs_or_deleted_counts_on_both_sides(self):
        git(self.repo, "mv", "docs/setup.md", "bin/setup.md")
        git(self.repo, "commit", "-qm", "moved")
        self.assertIn("docs_only=false  # 2 file(s) changed, not only docs (bin/setup.md)", self.scope("main")[1])
        git(self.repo, "reset", "-q", "--hard", "main")
        git(self.repo, "rm", "-q", "bin/task_hub.py")
        git(self.repo, "commit", "-qm", "deleted")
        self.assertIn("not only docs (bin/task_hub.py)", self.scope("main")[1])

    def test_only_the_branchs_own_changes_count_after_main_is_merged_in(self):
        # the merge queue merges main into the PR's branch: main's code changes are not the PR's
        self.write("docs/setup.md", "setup, better\n")
        git(self.repo, "checkout", "-q", "main")
        self.write("bin/task_hub.py", "print(1)\n", message="main moved")
        git(self.repo, "checkout", "-q", "task/1")
        git(self.repo, "merge", "-q", "--no-edit", "main")
        self.assertEqual(self.scope("main")[1], "docs_only=true  # 1 file(s) changed, all docs: only the docs tests\n")

    def test_no_base_or_no_change_runs_all_the_tests(self):
        self.assertEqual(self.scope("")[1], "docs_only=false  # no base to compare with (a push to main or a run by "
                                            "hand): all the tests\n")
        self.assertEqual(self.scope()[1].split("  # ")[0], "docs_only=false")
        self.assertEqual(self.scope("main")[1], "docs_only=false  # no change since main: all the tests\n")

    def with_task_rs(self):
        """main has task-rs and its tests, as this repository does."""
        git(self.repo, "checkout", "-q", "main")
        self.write("rust/src/tui.rs", "fn main() {}\n", "tests/test_task_rs.py", "import unittest\n", message="task-rs")
        git(self.repo, "checkout", "-q", "-B", "task/1")

    def test_task_rs_alone_or_with_docs_runs_only_its_tests_and_the_docs_tests(self):
        self.with_task_rs()
        output = self.repo.parent / f"{self.repo.name}-output"
        self.addCleanup(output.unlink, missing_ok=True)
        for paths in (("rust/src/tui.rs",), ("rust/src/new.rs", "rust/README.md", "rust/Cargo.lock"),
                      ("rust/src/tui.rs", "docs/setup.md", "README.md"), ("tests/test_task_rs.py",),
                      ("rust/src/tui.rs", "rust/README.md", "tests/test_task_rs.py", "docs/setup.md")):
            with self.subTest(paths):
                git(self.repo, "reset", "-q", "--hard", "main")
                self.write(*[x for path in paths for x in (path, "changed\n")])
                output.write_text("before=1\n")
                self.assertEqual(self.scope("main", output=output),
                                 (0, f"docs_only=false rust_only=true  # {len(paths)} file(s) changed, all task-rs or "
                                     "docs: only the task-rs and docs tests\n", ""))
                self.assertEqual(output.read_bytes(), b"before=1\ndocs_only=false\nrust_only=true\n")

    def test_one_file_besides_task_rs_runs_all_the_tests(self):
        self.with_task_rs()
        output = self.repo.parent / f"{self.repo.name}-output"
        self.addCleanup(output.unlink, missing_ok=True)
        for path in ("bin/task_hub.py", "tests/test_task.py", ".github/workflows/macos.yml", "tests/ci/scope.py",
                     "kiro/board-extension/src/page.ts", "claude/task-board/hooks/next-step.cases.ts",
                     "gpui/src/main.rs", "rust.md/x", "tests/test_task_rs.py.orig"):
            with self.subTest(path):
                git(self.repo, "reset", "-q", "--hard", "main")
                self.write("rust/src/tui.rs", "changed\n", "tests/test_task_rs.py", "changed\n", path, "changed\n")
                output.write_text("")
                code, out, _ = self.scope("main", output=output)
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("docs_only=false  # 3 file(s) changed, not only docs ("), out)
                self.assertTrue(out.endswith("): all the tests\n"), out)
                self.assertEqual(output.read_bytes(), b"docs_only=false\n")

    def test_a_file_moved_out_of_or_into_rust_runs_all_the_tests(self):
        self.with_task_rs()
        for source, target in (("rust/src/tui.rs", "bin/tui.rs"), ("bin/task_hub.py", "rust/task_hub.py")):
            with self.subTest(f"{source} -> {target}"):
                git(self.repo, "reset", "-q", "--hard", "main")
                git(self.repo, "mv", source, target)
                git(self.repo, "commit", "-qm", "moved")
                out = self.scope("main")[1]
                self.assertTrue(out.startswith("docs_only=false  # 2 file(s) changed, not only docs ("), out)

    def test_a_file_deleted_in_rust_is_rust_only_but_not_the_deleted_tests(self):
        self.with_task_rs()
        git(self.repo, "rm", "-q", "rust/src/tui.rs")
        git(self.repo, "commit", "-qm", "deleted")
        self.assertIn("rust_only=true  # 1 file(s) changed", self.scope("main")[1])
        # without its tests a rust-only run would pass on the docs tests alone
        git(self.repo, "rm", "-q", "tests/test_task_rs.py")
        git(self.repo, "commit", "-qm", "deleted too")
        self.assertTrue(self.scope("main")[1].startswith("docs_only=false  # 2 file(s) changed, not only docs ("))

    def test_a_base_git_cannot_read_fails_the_step(self):
        code, out, err = self.scope("origin/nothing")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("git diff origin/nothing...HEAD failed", err)

    def ids(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import run
        return list(run.ids(unittest.defaultTestLoader.discover(str(ROOT / "tests"))))

    def test_the_docs_tests_are_all_there(self):
        ids = self.ids()
        for name in scope.DOCS_TESTS:
            with self.subTest(name):
                self.assertTrue([i for i in ids if name in i])
        code, out, _ = self.scope("--tests")
        self.assertEqual((code, out.split()), (0, list(scope.DOCS_TESTS)))

    def test_the_task_rs_tests_are_all_there_with_the_docs_tests(self):
        ids = self.ids()
        for name in scope.RUST_TESTS:
            with self.subTest(name):
                self.assertTrue([i for i in ids if name in i])
        # the file's own tests: this file's names hold "test_task_rs" too. This test runs on a rust-only change as well
        self.assertTrue([i for i in ids if i.startswith("test_task_rs.")], "no test in tests/test_task_rs.py")
        self.assertLessEqual(set(scope.DOCS_TESTS), set(scope.RUST_TESTS))
        self.assertTrue((ROOT / scope.RUST_TEST_FILE).is_file())  # else no change is ever rust only
        self.assertTrue(scope.is_rust(scope.RUST_TEST_FILE))
        code, out, _ = self.scope("--tests", "rust")
        self.assertEqual((code, out.split()), (0, list(scope.RUST_TESTS)))

    def test_a_task_rs_test_file_that_cannot_be_imported_fails_the_rust_only_run(self):
        # unittest then has one test for the whole file, unittest.loader._FailedTest.test_task_rs: left out, the run
        # would pass on the docs tests alone
        tests = self.repo / "tests"
        tests.mkdir()
        shutil.copy(ROOT / "tests" / "run.py", tests)
        case = "import unittest\n\n\nclass ATest(unittest.TestCase):\n    def test_a(self):\n        pass\n"
        (tests / "test_docs.py").write_text(case, encoding="utf-8")
        for text, code, last in ((case, 0, "2 tests, 0 failed"),
                                 ("import no_such_module\n" + case, 1, "2 tests, 1 failed")):
            with self.subTest(last):
                (tests / "test_task_rs.py").write_text(text, encoding="utf-8")
                r = subprocess.run([sys.executable, str(tests / "run.py"), *scope.RUST_TESTS], cwd=self.repo,
                                   capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                self.assertIn(last, r.stdout)
                if code:
                    self.assertIn("failed: unittest.loader._FailedTest.test_task_rs\n", r.stdout)


class WorkflowTest(unittest.TestCase):
    """The checks the branch rules and `task merge` wait for report on every PR, docs only, rust only or not."""
    REQUIRED = {"macos.yml": ["test"], "windows.yml": ["test", "standard-user"]}
    # the `if:` of a step, and the changes it runs on (scope.py: docs only, rust only, all the tests)
    WHEN = {None: "docs rust all", "always()": "docs rust all",
            "steps.scope.outputs.docs_only == 'true'": "docs",
            "steps.scope.outputs.rust_only == 'true'": "rust",
            "steps.scope.outputs.docs_only != 'true'": "rust all",
            "steps.scope.outputs.docs_only != 'true' && steps.scope.outputs.rust_only != 'true'": "all"}
    # every step of the required jobs, in order: how it starts, and the changes it runs on
    STEPS = {
        ("macos.yml", "test"): [
            ("uses: actions/checkout", "docs rust all"),
            ("uses: actions/setup-python", "docs rust all"),
            ("name: What the change touches", "docs rust all"),
            ("uses: actions/setup-node", "all"),
            ("name: Rust toolchain", "rust all"),
            ("uses: actions/cache", "rust all"),
            ("name: Git identity", "docs rust all"),
            ("name: Rust tests and TUI binary", "rust all"),
            ("name: Durable runner", "all"),
            ("name: Full Python suite", "all"),
            ("name: Docs tests only", "docs"),
            ("name: Task-rs and docs tests only", "rust"),
            ("name: Kiro board extension", "all"),
            ("name: Python lint", "rust all"),
            ("name: Whitespace in the diff", "docs rust all"),
            ("name: Test evidence", "docs rust all")],
        ("windows.yml", "test"): [
            ("uses: actions/checkout", "docs rust all"),
            ("uses: actions/setup-python", "docs rust all"),
            ("name: What the change touches", "docs rust all"),
            ("run: |\n          git config", "all"),
            ("run: python -m unittest tests.test_windows", "all"),
            ("run: python -m unittest tests.test_run", "all"),
            ("run: python -m unittest tests.test_install.SteeringTest", "all"),
            ("uses: actions/setup-node", "all"),
            ("name: board extension", "all")],
        ("windows.yml", "standard-user"): [
            ("uses: actions/checkout", "docs rust all"),
            ("uses: actions/setup-python", "docs rust all"),
            ("name: What the change touches", "docs rust all"),
            ("name: the installer", "all"),
            ("name: a task at the user's own logon", "all")]}

    def test_no_path_filter_leaves_a_workflow_out(self):
        for workflow in self.REQUIRED:
            with self.subTest(workflow):
                on = (WORKFLOWS / workflow).read_text(encoding="utf-8").split("\njobs:\n", 1)[0]
                self.assertNotRegex(on, r"\bpaths(-ignore)?:")

    def test_the_required_jobs_decide_first_and_skip_only_steps(self):
        for workflow, names in self.REQUIRED.items():
            found = jobs(workflow)
            for name in names:
                with self.subTest(f"{workflow} {name}"):
                    lines = found[name]
                    # never the whole job: a job skipped by its `if:` or by a failed job it needs counts as passed
                    self.assertFalse([line for line in lines if re.match(r"^    (if|needs):", line)])
                    steps = "\n".join(lines).split("\n      - ")
                    first = next(i for i, s in enumerate(steps) if "id: scope" in s)
                    self.assertIn("tests/ci/scope.py \"$CI_DIFF_BASE\"", steps[first])
                    self.assertFalse([s for s in steps[:first] if "if:" in s or "run:" in s])

    def test_each_step_runs_on_the_changes_it_is_for(self):
        self.assertEqual([(w, n) for w, names in self.REQUIRED.items() for n in names], list(self.STEPS))
        for (workflow, name), expected in self.STEPS.items():
            steps = "\n".join(jobs(workflow)[name]).split("\n      - ")[1:]
            self.assertEqual(len(steps), len(expected), f"{workflow} {name}: a step without a line in STEPS")
            for step, (start, when) in zip(steps, expected):
                with self.subTest(f"{workflow} {name}: {start}"):
                    found = re.search(r"^(?:        )?if: (.*)$", step, re.M)
                    body = re.sub(r"\Aif: .*\n        ", "", step)  # a step without a name starts with its `if:`
                    self.assertTrue(body.startswith(start), body)
                    self.assertEqual(self.WHEN[found[1] if found else None], when)

    def test_the_docs_tests_step_runs_the_docs_tests(self):
        steps = "\n".join(jobs("macos.yml")["test"]).split("\n      - ")
        [docs] = [s for s in steps if "docs_only == 'true'" in s]
        self.assertIn("names=$(python3 tests/ci/scope.py --tests)", docs)
        self.assertIn("python3 tests/run.py -j 4 $names", docs)

    def test_the_task_rs_step_runs_the_task_rs_and_docs_tests(self):
        steps = "\n".join(jobs("macos.yml")["test"]).split("\n      - ")
        [rust] = [s for s in steps if "rust_only == 'true'" in s]
        self.assertIn("names=$(python3 tests/ci/scope.py --tests rust)", rust)
        self.assertIn("python3 tests/run.py -j 4 $names", rust)

    def test_a_push_to_main_and_a_run_by_hand_have_no_base(self):
        macos = "\n".join(jobs("macos.yml")["test"])
        self.assertIn("CI_DIFF_BASE: ${{ github.event.pull_request.base.sha }}\n", macos)  # empty on a push to main
        windows = jobs("windows.yml")
        for name in ("test", "standard-user"):
            with self.subTest(name):
                self.assertIn("CI_DIFF_BASE: ${{ github.event_name == 'push' && startsWith(github.ref, 'refs/heads/') "
                              "&& github.ref_name != github.event.repository.default_branch && "
                              "format('origin/{0}', github.event.repository.default_branch) || '' }}\n",
                              "\n".join(windows[name]))


@unittest.skipIf(os.name == "nt", "for the Mac's tests")
class LocalTest(unittest.TestCase):
    """tests/ci/local.py: macos.yml's tests on this machine ([merge] <repo>.local_ci)."""
    # the steps of macos.yml that test nothing: what they set up is there already, or local.py does it itself
    SETUP = ("uses: ", "name: What the change touches", "name: Rust toolchain", "name: Git identity", "name: Test evidence")

    def workflow_steps(self):
        """[(name, the changes it runs on, folder, commands)] of the steps that test, without what is only for GitHub:
        the logs it keeps, the CPUs it prints, ruff's installation, and how it finds the base."""
        found = []
        for step in "\n".join(jobs("macos.yml")["test"]).split("\n      - ")[1:]:
            if step.startswith(self.SETUP):
                continue
            step = re.sub(r"\n      #.*", "", step)  # the comment above the next step
            when = re.search(r"^        if: (.*)$", step, re.M)
            folder = re.search(r"^        working-directory: (.*)$", step, re.M)
            commands = re.search(r"^        run: (?:\|\n)?(.*)", step, re.M | re.S)[1]
            lines = [re.sub(r"( 2>&1)? \| tee (-a )?\S+$", "", line.strip()) for line in commands.strip().splitlines()]
            lines = [line for line in lines if not line.startswith(('echo "CPUs', "python3 -m pip install ruff"))]
            if 'base="$CI_DIFF_BASE"' in lines:
                lines = lines[lines.index("fi") + 1:]
            found.append((re.match("name: (.*)", step)[1], tuple(WorkflowTest.WHEN[when and when[1]].split()),
                          folder[1] if folder else ".", "\n".join(lines)))
        return found

    def test_it_runs_the_workflows_tests_in_the_same_order(self):
        self.assertEqual(list(local.STEPS), self.workflow_steps())

    def test_it_asks_for_every_tool_its_steps_run(self):
        for what, tools in local.TOOLS.items():
            with self.subTest(what):
                lines = [line for s in local.STEPS if what in s[1] for line in s[3].splitlines()]
                self.assertLessEqual({re.sub(r"^names=\$\(", "", line).split()[0] for line in lines}, set(tools))

    def repo(self, *changed, fail="", without=()):
        """A small repository with a change of those files, and a PATH where each tool only notes its call and exits 1
        when its line holds fail."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        repo, tools, calls = root / "repo", root / "tools", root / "calls"
        tools.mkdir()
        said = {"cargo": "test result: ok. 3 passed; 0 failed; 1 ignored; 0 measured",
                "npm": "# pass 2\n# fail 0\n# skipped 0", "ruff": "", "node": "",
                "python3": "10 tests, 0 failed, 2 skipped, 1s with 4 jobs"}
        for name, out in said.items():
            if name in without:
                continue
            (tools / name).write_text(f"""#!/bin/sh
echo "{name} $*" >> {calls}
case "$*" in *--tests*) echo test_docs.; exit;; esac
echo "{out}"
case "{name} $*" in *"{fail or 'nothing fails'}"*) exit 1;; esac
""")
            (tools / name).chmod(0o755)
        for name in ("git", "bash", "sh"):
            (tools / name).symlink_to(shutil.which(name))
        for path in ("tests/ci", "durable", "kiro/board-extension", "rust", "docs"):
            (repo / path).mkdir(parents=True)
        for name in ("local.py", "scope.py"):
            shutil.copy(SCOPE.parent / name, repo / "tests/ci")
        (repo / "tests/test_task_rs.py").write_text("")
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-qm", "init"), ("checkout", "-qb", "pr")):
            git(repo, *args)
        for path in changed:
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text("changed\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "change")
        r = subprocess.run([sys.executable, str(repo / "tests/ci/local.py"), "main"], capture_output=True, text=True,
                           encoding="utf-8", env={"PATH": str(tools), "HOME": str(root)}, timeout=60)
        return r.returncode, r.stdout + r.stderr, calls.read_text().splitlines() if calls.exists() else []

    def test_each_kind_of_change_runs_its_steps(self):
        docs, cargo = ["python3 tests/ci/scope.py --tests", "python3 tests/run.py -j 4 test_docs."], [
            "cargo test --manifest-path rust/Cargo.toml --locked", "cargo build --manifest-path rust/Cargo.toml --locked"]
        ruff = ["ruff check --select E9,F63,F7,F82 bin/task bin/task_hub.py tests"]
        for path, calls, counts in (
                ("docs/a.md", docs, "8 passed, 0 failed, 2 skipped"),
                ("rust/a.rs", [*cargo, docs[0] + " rust", docs[1], *ruff], "14 passed, 0 failed, 4 skipped"),
                ("bin/a.py", [*cargo, "npm ci --ignore-scripts", "npm test", "python3 tests/run.py -j 4", "npm test", *ruff],
                 "18 passed, 0 failed, 4 skipped")):
            with self.subTest(path):
                code, out, called = self.repo(path)
                self.assertEqual((code, called), (0, calls), out)
                self.assertEqual(out.splitlines()[-1], f"local-ci: {counts}")

    def test_a_missing_tool_fails_before_anything_runs(self):
        for tool in ("cargo", "node", "ruff"):
            with self.subTest(tool):
                code, out, called = self.repo("bin/a.py", without=(tool,))
                self.assertEqual((code, called), (1, []), out)
                self.assertIn(f"not on PATH: {tool}; nothing was tested\nfailed: missing-tool/{tool}\n", out)

    def test_it_stops_at_the_first_step_that_fails_and_names_it(self):
        code, out, called = self.repo("bin/a.py", fail="npm test")
        self.assertEqual((code, called[-1]), (1, "npm test"), out)
        self.assertNotIn("python3 tests/run.py -j 4", called)
        self.assertIn("failed: step/Durable-runner\n", out)


class ReleaseWorkflowTest(unittest.TestCase):
    """.github/workflows/release.yml: the VSIX `task update` and the installers download (docs/kiro-ide.md 10), and
    task-gpui for Apple Silicon Macs (gpui/README.md)."""
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")

    def job(self, name):
        jobs = re.split(r"\n  (?=[\w-]+:\n)", "\n" + self.text.split("\njobs:\n", 1)[1])[1:]
        [job] = [j for j in jobs if j.startswith(name + ":\n")]
        return job

    def steps(self, job="vsix"):
        return ("\n" + self.job(job).split("\n    steps:\n", 1)[1]).split("\n      - ")[1:]

    def test_it_runs_on_a_published_release_or_by_hand_with_a_tag_and_a_dry_run(self):
        on = self.text.split("\njobs:\n", 1)[0]
        self.assertRegex(on, r"\n  release:\n    types: \[published\]\n")
        self.assertIn("  workflow_dispatch:", on)
        self.assertRegex(on, r"dry_run:\n(.*\n)*?        type: boolean\n        default: false\n")
        for job in ("vsix", "gpui-mac"):
            with self.subTest(job):
                self.assertIn("TAG: ${{ github.event.release.tag_name || inputs.tag }}", self.job(job))
                self.assertIn("ref: ${{ env.TAG }}", self.job(job))  # built from the release's own commit

    def test_it_packages_the_tags_code_with_its_own_package_mjs(self):
        # an earlier tag's package.mjs did not version the VSIX after bin/task yet: this workflow's commit packages it
        [step] = [s for s in self.steps() if "package.mjs" in s and "git show" in s]
        self.assertIn('git show "$GITHUB_SHA:kiro/board-extension/scripts/package.mjs" > '
                      "kiro/board-extension/scripts/package.mjs", step)
        self.assertIn("fetch-depth: 0", self.text)
        order = [i for i, s in enumerate(self.steps()) if "git show" in s or "npm run package" in s]
        self.assertEqual(len(order), 2)  # before the build

    def test_a_release_tag_gets_task_hub_board_of_its_version(self):
        self.assertIn('want="task-hub-board-${TAG#v}.vsix"', self.text)  # what kiro_extension() downloads
        [attach] = [s for s in self.steps() if "gh release upload" in s]
        self.assertIn("if: env.DRY_RUN != 'true'", attach)
        self.assertIn('gh release upload "$TAG" "$VSIX" --clobber', attach)
        [guard] = [s for s in self.steps() if s.startswith("name: Only a release tag")]
        self.assertIn("if: env.DRY_RUN != 'true'", guard)
        self.assertIn("^v[0-9]+\\.[0-9]+\\.[0-9]+$", guard)
        self.assertRegex(self.text, r"permissions:\n  contents: read\n")  # write only for the job that uploads

    def test_a_dry_run_keeps_the_vsix_as_an_artifact_and_attaches_nothing(self):
        [keep] = [s for s in self.steps() if "upload-artifact" in s]
        self.assertIn("if: env.DRY_RUN == 'true'", keep)
        self.assertIn("path: ${{ env.VSIX }}", keep)
        for job in ("vsix", "gpui-mac"):  # a release: never dry
            with self.subTest(job):
                self.assertIn("DRY_RUN: ${{ inputs.dry_run && 'true' || 'false' }}", self.job(job))

    def test_its_actions_are_pinned_to_a_commit(self):
        uses = re.findall(r"uses: (\S+)", self.text)
        self.assertEqual(len(uses), 5)
        for u in uses:
            with self.subTest(u):
                self.assertRegex(u, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")

    def test_a_release_tag_gets_task_gpui_for_apple_silicon(self):
        job = self.job("gpui-mac")
        self.assertIn("runs-on: macos-latest", job)
        self.assertIn("BIN: task-gpui-aarch64-apple-darwin", job)  # the name gpui/README.md downloads
        [build] = [s for s in self.steps("gpui-mac") if "cargo build" in s]
        # no Metal Toolchain on the runner needed: gpui compiles its shaders when the app starts
        self.assertIn("--release --locked --features gpui/runtime_shaders", build)
        self.assertIn('[ "$(lipo -archs "$BIN")" = arm64 ]', build)
        [guard] = [s for s in self.steps("gpui-mac") if s.startswith("name: Only a release tag")]
        self.assertIn("if: env.DRY_RUN != 'true'", guard)
        self.assertIn("^v[0-9]+\\.[0-9]+\\.[0-9]+$", guard)
        [attach] = [s for s in self.steps("gpui-mac") if "gh release upload" in s]
        self.assertIn("if: env.SKIP != 'true' && env.DRY_RUN != 'true'", attach)
        self.assertIn('gh release upload "$TAG" "$BIN" --clobber', attach)
        [keep] = [s for s in self.steps("gpui-mac") if "upload-artifact" in s]
        self.assertIn("if: env.SKIP != 'true' && env.DRY_RUN == 'true'", keep)
        self.assertIn("contents: write", job)

    def test_a_tag_before_task_gpui_skips_it_instead_of_failing(self):
        # a run by hand for an earlier tag still attaches its VSIX: the Mac job must not turn the run red
        [skip] = [s for s in self.steps("gpui-mac") if "! -f gpui/Cargo.toml" in s]
        self.assertIn('echo "SKIP=true" >> "$GITHUB_ENV"', skip)
        for s in self.steps("gpui-mac"):
            if "cargo build" in s or "upload" in s:
                with self.subTest(s.split("\n", 1)[0]):
                    self.assertIn("env.SKIP != 'true'", s)


class TaskRsLinuxWorkflowTest(unittest.TestCase):
    """.github/workflows/task-rs-linux.yml: task-rs for Linux on its own pre-releases (rust/README.md, docs/release.md)."""
    text = (WORKFLOWS / "task-rs-linux.yml").read_text(encoding="utf-8")
    BIN = "task-rs-x86_64-unknown-linux-musl"

    def steps(self, job):
        return "\n".join(jobs("task-rs-linux.yml")[job]).split("\n      - ")[1:]

    def test_it_runs_on_a_task_rs_change_and_never_on_main(self):
        on = self.text.split("\njobs:\n", 1)[0]
        self.assertIn('paths: ["rust/**", "tests/test_task_rs.py", ".github/workflows/task-rs-linux.yml"]', on)
        self.assertNotIn("push:", on)
        # the merge queue reads main's runs: one by hand on main does nothing. Nor does a release of task-hub itself
        self.assertIn("    if: github.ref != 'refs/heads/main' && (github.event_name != 'release' || "
                      "startsWith(github.ref, 'refs/tags/task-rs-v'))", jobs("task-rs-linux.yml")["build"])

    def test_the_binary_is_static_and_is_the_one_the_tests_run(self):
        self.assertIn(f"  BIN: {self.BIN}\n", self.text)
        self.assertIn("  TARGET: x86_64-unknown-linux-musl\n", self.text)
        self.assertIn("RUSTFLAGS: -C target-feature=+crt-static", self.text)
        steps = self.steps("build")
        [build] = [i for i, s in enumerate(steps) if "cargo build" in s]
        [static] = [i for i, s in enumerate(steps) if "readelf" in s]
        [terminal] = [i for i, s in enumerate(steps) if "tests/run.py" in s]
        self.assertLess(build, static)
        self.assertLess(static, terminal)
        self.assertIn('TASK_RS_BIN="$PWD/$BIN" python3 tests/run.py -j 4 test_task_rs.', steps[terminal])

    def test_only_a_task_rs_tag_gets_it_after_the_tests(self):
        attach = jobs("task-rs-linux.yml")["attach"]
        self.assertTrue(any(line.startswith("    needs: build") for line in attach))
        self.assertIn("    if: startsWith(github.ref, 'refs/tags/task-rs-v')", attach)
        self.assertIn('gh release upload "$GITHUB_REF_NAME" "$BIN" --clobber', "\n".join(attach))
        self.assertRegex(self.text, r"\npermissions:\n  contents: read\n")  # write only for the job that uploads
        self.assertEqual(self.text.count("contents: write"), 1)
        self.assertIn("contents: write", "\n".join(attach))
        for u in re.findall(r"uses: (\S+)", self.text):
            with self.subTest(u):
                self.assertRegex(u, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
