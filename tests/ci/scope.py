#!/usr/bin/env python3
"""What a change needs from CI (CONTRIBUTING.md, テスト): all the tests, only the docs tests, or only task-rs's.

python3 tests/ci/scope.py <base>        docs_only=true when every file changed since the merge base with <base> is
                                        docs (is_doc), else docs_only=false; and rust_only=true after it when the
                                        rest is all task-rs (is_rust). Also appended to $GITHUB_OUTPUT when it is set.
                                        No <base> (a push to main, a run by hand) or no change is neither.
python3 tests/ci/scope.py --tests       the tests that read the docs, one per line, for tests/run.py
python3 tests/ci/scope.py --tests rust  the tests for a rust-only change: task-rs's and the docs tests

The first step of each job in .github/workflows: a docs-only or rust-only change runs only its tests, in the same
jobs, so the checks the merge queue and the branch rules wait for (test, standard-user) report either way.
"""
import os
import subprocess
import sys

# docs: everything in these, and Markdown at the top of the repository (README.md, CONTRIBUTING.md, ...). Not the
# Markdown elsewhere: worker/, skills/, claude/, kiro/, .claude/ and .kiro/ hold the prompts and the instructions
# task-hub and its agents run on, and the tests read them as such
DOCS_DIRS = ("docs/", "site/", "assets/")

# the tests that read the docs, as tests/run.py names (each keeps the test ids that contain it). A new test that reads
# README, docs/, site/ or assets/ goes here too: a docs-only PR runs only these
DOCS_TESTS = (
    "test_brand.",
    "test_site.",
    "test_media.",
    "test_docs.",
    "test_task.TaskTest.test_readme_lists_every_command",
    "test_task.TaskTest.test_design_diagram_matches_the_transitions",
    "test_task.TaskTest.test_the_drift_report_example_in_docs_triggers_is_read_as_documented",
    "test_task.ArchitectureBriefTest.",
)

# task-rs: its code, and the one test file that reads it. A new test that reads rust/ goes into RUST_TESTS, or a
# rust-only PR does not run it; its file does not count as task-rs until it is in is_rust
RUST_DIR = "rust/"
RUST_TEST_FILE = "tests/test_task_rs.py"

# with the docs tests: a rust-only change may change docs too. No dot after test_task_rs: a file that cannot be
# imported is one failing test, unittest.loader._FailedTest.test_task_rs, and "test_task_rs." would leave it out. The
# test in test_ci fails when the file has no tests left
RUST_TESTS = ("test_task_rs", "test_ci.ScopeTest.test_the_task_rs_tests_are_all_there") + DOCS_TESTS


def is_doc(path):
    return path.startswith(DOCS_DIRS) or "/" not in path and path.endswith(".md")


def is_rust(path):
    return path.startswith(RUST_DIR) or path == RUST_TEST_FILE


def changed(base):
    """The files changed on HEAD's side since its merge base with base: added, changed, deleted, both sides of a
    rename."""
    r = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD"],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        sys.exit(f"git diff {base}...HEAD failed: {r.stderr.strip()}")
    return [p for p in r.stdout.split("\0") if p]


def decide(base):
    """(what to run: "docs", "rust" or "all", why)"""
    if not base:
        return "all", "no base to compare with (a push to main or a run by hand): all the tests"
    files = changed(base)
    if not files:
        return "all", f"no change since {base}: all the tests"
    code = [p for p in files if not is_doc(p)]
    if not code:
        return "docs", f"{len(files)} file(s) changed, all docs: only the docs tests"
    # the test file gone: its name would match no test, and only the docs tests would run
    if all(is_rust(p) for p in code) and os.path.exists(RUST_TEST_FILE):
        return "rust", f"{len(files)} file(s) changed, all task-rs or docs: only the task-rs and docs tests"
    more = f" and {len(code) - 5} more" if len(code) > 5 else ""
    return "all", f"{len(files)} file(s) changed, not only docs ({', '.join(code[:5])}{more}): all the tests"


def main(argv):
    if argv == ["--tests"]:
        print("\n".join(DOCS_TESTS))
        return 0
    if argv == ["--tests", "rust"]:
        print("\n".join(RUST_TESTS))
        return 0
    if len(argv) > 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    scope, why = decide(argv[0] if argv else "")
    # rust_only only when true: a step that finds no rust_only runs, as on any other change
    lines = [f"docs_only={'true' if scope == 'docs' else 'false'}"] + ["rust_only=true"] * (scope == "rust")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8", newline="\n") as out:  # no \r on Windows
            out.write("\n".join(lines) + "\n")
    print(f"{' '.join(lines)}  # {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
