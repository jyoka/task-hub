//! The decision view's actions: Approve, Approve (Ready), Send back and Note. Each runs the installed `task` CLI as a
//! subprocess; all the logic stays in bin/task, the app only calls it and shows what it printed.
//!
//! Plain Rust, no GPUI: `run` blocks, so the view calls it on the background executor (see `Board::start_action`),
//! and the tests below call it with a fake `task` program. The text goes to `task` on stdin (`-`), never through a
//! shell, so quotes, newlines and Japanese arrive as typed.

use crate::data;
use std::env;
use std::ffi::OsStr;
use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    /// `task merge <id>`: the PR joins the merge queue.
    Approve,
    /// `task start <id>` on a Backlog card: the card moves to Ready, then the same command checks the board and
    /// starts it on this machine when a slot is free and it waits for no other card (bin/task_hub.py `cmd_start`,
    /// then `sync`); otherwise `task watch` or the next `task` starts it later.
    Start,
    /// `task send-back <id> -`: the comment, then the card runs again with it.
    SendBack,
    /// `task comment <id> -`: the comment on the Issue; nothing else changes.
    Note,
}

/// The longest a `task` command may take (a send-back syncs the board) before it is stopped and reported.
pub const DEADLINE: Duration = Duration::from_secs(300);

impl Action {
    pub fn label(self) -> &'static str {
        match self {
            Action::Approve => "Approve",
            Action::Start => "Approve (Ready)",
            Action::SendBack => "Send back",
            Action::Note => "Note",
        }
    }

    /// The key that starts it in the decision view. Approve and Approve (Ready) share `a`: no card takes both
    /// (`approval`).
    pub fn key(self) -> &'static str {
        match self {
            Action::Approve | Action::Start => "a",
            Action::SendBack => "s",
            Action::Note => "m",
        }
    }

    /// Approve, Approve (Ready) and Send back change the card, so they ask first; a Note only adds a comment.
    pub fn confirms(self) -> bool {
        !matches!(self, Action::Note)
    }

    /// Whether it takes the comment box's text (then the text must not be empty).
    pub fn takes_text(self) -> bool {
        !matches!(self, Action::Approve | Action::Start)
    }

    /// The arguments after the program. The text, when there is one, goes on stdin (`-`).
    pub fn args(self, id: &str) -> Vec<String> {
        let a: &[&str] = match self {
            Action::Approve => &["merge", id],
            Action::Start => &["start", id],
            Action::SendBack => &["send-back", id, "-"],
            Action::Note => &["comment", id, "-"],
        };
        a.iter().map(|s| s.to_string()).collect()
    }

    /// Whether the action applies to a card in this status: Approve on In review or Blocked with a PR (a research
    /// card has nothing to merge; wait for merge is approved already); Approve (Ready) on Backlog only (`task start`
    /// also re-runs a Blocked card, which Send back does here); Send back on In review, wait for merge and Blocked (as
    /// `task send-back` accepts); Note on any card.
    pub fn applies(self, status: &str, has_pr: bool) -> bool {
        match self {
            Action::Approve => has_pr && matches!(status, "In review" | "Blocked"),
            Action::Start => status == "Backlog",
            Action::SendBack => matches!(status, "In review" | "wait for merge" | "Blocked"),
            Action::Note => true,
        }
    }

    /// The approval a card in this status asks for, behind `a` and the first button: Approve (Ready) for a Backlog
    /// card, Approve (merge) for the rest.
    pub fn approval(status: &str) -> Action {
        if status == "Backlog" { Action::Start } else { Action::Approve }
    }

    /// What the view shows while it runs and in the confirmation: the command as you would type it.
    pub fn command_line(self, program: &str, id: &str) -> String {
        let mut s = format!("{} {}", program_name(program), self.args(id).join(" "));
        if self.takes_text() {
            s.push_str(" < the comment box");
        }
        s
    }
}

/// The `task` program to run: TASK_GPUI_TASK (a fake one in a test, or a checkout's `bin/task`), else the one on
/// `data::child_path()` (PATH, then `~/.local/bin`), as a full path.
pub fn program() -> String {
    if let Some(p) = env::var("TASK_GPUI_TASK").ok().filter(|s| !s.is_empty()) {
        return p;
    }
    let windows = cfg!(windows);
    find_task(&data::child_path(), windows).unwrap_or_else(|| task_file(windows).into())
}

/// `task.cmd` on Windows (what windows/install.ps1 writes; Rust finds only a `.exe` by its bare name), `task` elsewhere.
fn task_file(windows: bool) -> &'static str {
    if windows { "task.cmd" } else { "task" }
}

/// The first `task` on that PATH, as a full path.
pub fn find_task(path: &OsStr, windows: bool) -> Option<String> {
    env::split_paths(path).map(|d| d.join(task_file(windows))).find(|p| p.is_file())
        .map(|p| p.to_string_lossy().into_owned())
}

fn program_name(program: &str) -> &str {
    let file = program.rsplit(['/', '\\']).next().unwrap_or(program);
    if file == "task" || file.eq_ignore_ascii_case("task.cmd") { "task" } else { program }
}

/// The text as `task` gets it: trimmed (as `task comment` does), and an error when nothing is left, so an empty box
/// never starts a command.
pub fn text_for(action: Action, text: &str) -> Result<String, String> {
    if !action.takes_text() {
        return Ok(String::new());
    }
    let t = text.trim();
    if t.is_empty() {
        return Err("write the comment in the box first (e, or click it)".into());
    }
    Ok(t.to_string())
}

/// Runs `program args` with `text` on stdin and waits for it, at most `deadline`. Ok: what it printed. Err: what it
/// printed when it failed (task-hub prints its `error:` and `help:` lines on stdout), or why it could not run.
pub fn run(program: &str, action: Action, id: &str, text: &str, deadline: Duration) -> Result<String, String> {
    let mut child = Command::new(program)
        .args(action.args(id))
        .env("PATH", data::child_path()) // `task` runs gh and git: an app started from the Dock has no shell PATH
        .stdin(if action.takes_text() { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("cannot run {program}: {e}"))?;
    if let Some(mut stdin) = child.stdin.take() {
        let bytes = text.as_bytes().to_vec();
        // on a thread: a program that does not read stdin must not block us on a full pipe
        thread::spawn(move || {
            let _ = stdin.write_all(&bytes); // dropped at the end: EOF
        });
    }
    let drain = |pipe: Option<Box<dyn Read + Send>>| {
        thread::spawn(move || {
            let mut buf = Vec::new();
            if let Some(mut p) = pipe {
                let _ = p.read_to_end(&mut buf);
            }
            buf
        })
    };
    let out = drain(child.stdout.take().map(|p| Box::new(p) as Box<dyn Read + Send>));
    let err = drain(child.stderr.take().map(|p| Box::new(p) as Box<dyn Read + Send>));
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break Some(s),
            Ok(None) if started.elapsed() >= deadline => {
                let _ = child.kill();
                let _ = child.wait(); // killed: returns at once
                break None;
            }
            Ok(None) => thread::sleep(Duration::from_millis(50)),
            Err(e) => return Err(format!("{program}: {e}")),
        }
    };
    let printed = |h: thread::JoinHandle<Vec<u8>>| String::from_utf8_lossy(&h.join().unwrap_or_default()).trim().to_string();
    let (stdout, stderr) = (printed(out), printed(err));
    let both = [stdout, stderr].into_iter().filter(|s| !s.is_empty()).collect::<Vec<_>>().join("\n");
    match status {
        None => Err(format!("stopped after {}s with no answer{}", deadline.as_secs(),
                            if both.is_empty() { String::new() } else { format!("\n{both}") })),
        Some(s) if s.success() => Ok(if both.is_empty() { "done".into() } else { both }),
        Some(s) => Err(if both.is_empty() { format!("failed ({s})") } else { both }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::path::PathBuf;

    /// A fake `task` in its own temporary folder, removed when the test ends.
    struct Fake(PathBuf);

    impl Fake {
        fn new(name: &str, script: &str) -> Fake {
            let dir = std::env::temp_dir().join(format!("task-gpui-actions-{}-{name}", std::process::id()));
            let _ = fs::remove_dir_all(&dir);
            fs::create_dir_all(&dir).unwrap();
            let path = dir.join("task");
            fs::write(&path, script).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
            Fake(path)
        }

        fn to_str(&self) -> Option<&str> {
            self.0.to_str()
        }
    }

    impl Drop for Fake {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(self.0.parent().unwrap());
        }
    }

    /// A fake `task`: writes its arguments (one per line) and its stdin to files next to it, prints `out`, and
    /// exits with `code`.
    fn fake(name: &str, out: &str, code: i32) -> Fake {
        Fake::new(name, &format!(
            "#!/bin/sh\nd=$(dirname \"$0\")\nprintf '%s\\n' \"$@\" > \"$d/args\"\ncat > \"$d/stdin\"\nprintf '%s\\n' '{out}'\nexit {code}\n"
        ))
    }

    fn read(fake: &Fake, file: &str) -> String {
        fs::read_to_string(fake.0.parent().unwrap().join(file)).unwrap()
    }

    #[test]
    fn find_task_takes_the_first_on_the_path_and_task_cmd_on_windows() {
        let none = Fake::new("find-none", "");
        let dir = Fake::new("find-task", "#!/bin/sh\n");
        fs::write(dir.0.with_file_name("task.cmd"), "@echo off\r\n").unwrap();
        let empty = none.0.parent().unwrap().join("empty");
        fs::create_dir_all(&empty).unwrap();
        let path = std::env::join_paths([empty.as_path(), dir.0.parent().unwrap()]).unwrap();
        assert_eq!(find_task(&path, false).as_deref(), dir.to_str());
        assert_eq!(find_task(&path, true), Some(dir.0.with_file_name("task.cmd").to_string_lossy().into_owned()));
        assert_eq!(find_task(&std::env::join_paths([empty.as_path()]).unwrap(), false), None);
    }

    #[test]
    fn the_command_line_says_task_for_any_installed_task() {
        for p in ["task", "/Users/ana/.local/bin/task", r"C:\Users\ana\.local\bin\task.cmd", "TASK.CMD"] {
            assert_eq!(Action::Note.command_line(p, "37"), "task comment 37 - < the comment box", "{p}");
        }
        assert_eq!(Action::Approve.command_line("/src/task-hub/bin/tasks", "37"), "/src/task-hub/bin/tasks merge 37");
    }

    const TEXT: &str = "直してください: \"quotes\", 'single', $HOME and `backticks`\n\n2 行目も日本語です。";

    #[test]
    fn note_runs_task_comment_with_the_text_on_stdin() {
        let t = fake("note", "comment:\n  id: 37", 0);
        let r = run(t.to_str().unwrap(), Action::Note, "37", TEXT, Duration::from_secs(10));
        assert_eq!(r.unwrap(), "comment:\n  id: 37");
        assert_eq!(read(&t, "args"), "comment\n37\n-\n");
        assert_eq!(read(&t, "stdin"), TEXT); // multi-line, quotes, $ and Japanese, byte for byte
    }

    #[test]
    fn send_back_runs_task_send_back_with_the_text_on_stdin() {
        let t = fake("send-back", "send-back:\n  id: 12\n  status: Ready", 0);
        let r = run(t.to_str().unwrap(), Action::SendBack, "12", TEXT, Duration::from_secs(10));
        assert!(r.unwrap().contains("status: Ready"));
        assert_eq!(read(&t, "args"), "send-back\n12\n-\n");
        assert_eq!(read(&t, "stdin"), TEXT);
    }

    #[test]
    fn approve_runs_task_merge_without_text() {
        let t = fake("approve", "merge:\n  id: 5\n  position: 1", 0);
        let r = run(t.to_str().unwrap(), Action::Approve, "5", "", Duration::from_secs(10));
        assert!(r.unwrap().contains("position: 1"));
        assert_eq!(read(&t, "args"), "merge\n5\n");
        assert_eq!(read(&t, "stdin"), ""); // stdin is /dev/null
    }

    #[test]
    fn approve_ready_runs_task_start_without_text() {
        let t = fake("start", "task:\n  id: 8\n  status: Ready", 0);
        let r = run(t.to_str().unwrap(), Action::Start, "8", "ignored", Duration::from_secs(10));
        assert!(r.unwrap().contains("status: Ready"));
        assert_eq!(read(&t, "args"), "start\n8\n");
        assert_eq!(read(&t, "stdin"), ""); // stdin is /dev/null: no text goes to `task start`
        assert_eq!(Action::Start.command_line("/Users/ana/.local/bin/task", "8"), "task start 8");
    }

    #[test]
    fn a_failure_returns_what_task_printed() {
        let t = fake("fail", "error: the merge queue is off\nhelp: set  [merge]  queue = on", 1);
        let r = run(t.to_str().unwrap(), Action::Approve, "5", "", Duration::from_secs(10));
        assert_eq!(r.unwrap_err(), "error: the merge queue is off\nhelp: set  [merge]  queue = on");
    }

    #[test]
    fn a_missing_program_is_an_error_not_a_panic() {
        let r = run("/nonexistent/task", Action::Note, "1", "hi", Duration::from_secs(10));
        assert!(r.unwrap_err().starts_with("cannot run /nonexistent/task"));
    }

    #[test]
    fn a_hanging_program_is_stopped_at_the_deadline() {
        let script = Fake::new("hang", "#!/bin/sh\necho started\nexec sleep 30\n");
        let at = Instant::now();
        let r = run(script.to_str().unwrap(), Action::Approve, "1", "", Duration::from_millis(300));
        assert!(at.elapsed() < Duration::from_secs(5));
        let e = r.unwrap_err();
        assert!(e.starts_with("stopped after 0s"), "{e}");
        assert!(e.contains("started"));
    }

    #[test]
    fn empty_text_never_runs_a_command() {
        assert!(text_for(Action::Note, "  \n ").unwrap_err().contains("write the comment"));
        assert!(text_for(Action::SendBack, "").is_err());
        assert_eq!(text_for(Action::Approve, "").unwrap(), "");
        assert_eq!(text_for(Action::Note, "\n 日本語\n").unwrap(), "日本語");
    }

    #[test]
    fn which_actions_apply() {
        use Action::*;
        assert!(Approve.applies("In review", true));
        assert!(!Approve.applies("In review", false)); // a research card: no PR to merge
        assert!(!Approve.applies("Blocked", false));
        assert!(Approve.applies("Blocked", true));
        assert!(!Approve.applies("wait for merge", true));
        assert!(!Approve.applies("Backlog", true));
        // Approve (Ready): Backlog only, with or without a PR
        assert!(Start.applies("Backlog", false) && Start.applies("Backlog", true));
        for s in ["Ready", "In progress", "In review", "wait for merge", "Blocked", "Done", ""] {
            assert!(!Start.applies(s, false) && !Start.applies(s, true), "{s}");
        }
        assert_eq!(Action::approval("Backlog"), Start);
        for s in ["In review", "Blocked", "wait for merge", "Ready"] {
            assert_eq!(Action::approval(s), Approve, "{s}");
        }
        assert!(!SendBack.applies("Backlog", false));
        assert!(Note.applies("Backlog", false));
        for s in ["In review", "wait for merge", "Blocked"] {
            assert!(SendBack.applies(s, false));
        }
        assert!(!SendBack.applies("In progress", true));
        assert!(Note.applies("In progress", false));
        assert!(Approve.confirms() && Start.confirms() && SendBack.confirms() && !Note.confirms());
        assert!(!Start.takes_text() && Start.key() == "a" && Start.label() == "Approve (Ready)");
        assert_eq!(SendBack.command_line("/home/x/bin/task", "3"), "task send-back 3 - < the comment box");
    }
}
