//! The decision view's actions, and the question asked before one runs. An action is the `task` CLI run as a child
//! process: all the logic, and every write to GitHub, stays in bin/task. The design is
//! docs/architecture/designs/task-rs-decision-view.md.
//!
//! The child has a process group of its own, so that closing the terminal does not stop it half way, and writes to a
//! file rather than a pipe, so that it can still print once task-rs is gone. The comment it reads is in such a file too:
//! all of it is there before the child starts, however long it is.

use ratatui::crossterm::event::KeyCode;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::process::{self, Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};
use std::{env, thread};

/// The longest a `task` command may take before it is stopped (`task start` syncs the board).
pub const DEADLINE: Duration = Duration::from_secs(300);
/// What a stopped command gets to end by itself, between the TERM and the KILL.
const GRACE: Duration = Duration::from_secs(2);
/// Keys this close to a question, or to each other after it, are the rest of a paste, not an answer (rex/init.lua).
pub const QUIET: Duration = Duration::from_millis(300);

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Action {
    /// `task merge <id>`: the PR joins the merge queue.
    Approve,
    /// `task start <id>` on a Backlog card: it moves to Ready, and starts here when a slot is free.
    Start,
    /// `task send-back <id> -`: the text goes on the Issue, and the agent runs again with it.
    SendBack,
    /// `task comment <id> -`: the text goes on the Issue, and nothing else changes.
    Note,
}

impl Action {
    /// What approving a card in this status is.
    pub fn approval(status: &str) -> Action {
        if status == "Backlog" { Action::Start } else { Action::Approve }
    }

    pub fn label(self) -> &'static str {
        match self {
            Action::Approve => "Approve",
            Action::Start => "Approve (Ready)",
            Action::SendBack => "Send back",
            Action::Note => "Note",
        }
    }

    /// What it does, for the question.
    pub fn effect(self) -> &'static str {
        match self {
            Action::Approve => "The PR joins the merge queue: it is merged once its checks pass.",
            Action::Start => "The card moves to Ready: an agent starts on it when a slot is free.",
            Action::SendBack => "The text goes on the Issue, and the agent runs again with it.",
            Action::Note => "The text goes on the Issue as your comment. Nothing else changes.",
        }
    }

    /// It sends what is in the comment box.
    pub fn takes_text(self) -> bool {
        matches!(self, Action::SendBack | Action::Note)
    }

    fn name(self) -> &'static str {
        match self {
            Action::Approve => "merge",
            Action::Start => "start",
            Action::SendBack => "send-back",
            Action::Note => "comment",
        }
    }

    /// What the screen calls it: the command, without the "-" that has `task` read the text from its stdin.
    pub fn command(self, id: &str) -> String {
        format!("task {} {id}", self.name())
    }

    /// Why it does not apply to a card in this status; None when it does.
    pub fn refusal(self, status: &str, has_pr: bool) -> Option<String> {
        match (self, status) {
            (Action::Start, "Backlog") => None,
            (Action::Approve, "In review" | "Blocked") if has_pr => None,
            (Action::Approve, "In review" | "Blocked") => Some("has no PR to merge".into()),
            (Action::SendBack, "In review" | "Blocked" | "wait for merge") | (Action::Note, _) => None,
            (Action::SendBack, _) => Some(format!("is {status}: nothing to send back")),
            (_, "wait for merge") => Some("is wait for merge: approved already".into()),
            _ => Some(format!("is {status}: nothing to approve")),
        }
    }
}

/// The question before an action. What `y` runs is fixed here: a reload of the board does not change it.
pub struct Ask {
    pub action: Action,
    pub id: String,
    pub title: String,
    pub status: String,
    pub text: String, // what a send-back or a note sends; "" for the others
    pub fits: bool, // the last draw showed the whole number and title
    pub from_box: bool, // asked while writing: a no goes back into the comment box
    ready: Instant,
}

#[derive(Debug, PartialEq)]
pub enum Answer {
    Yes,
    No,
    TooFast,
    TooSmall,
    Nothing,
}

impl Ask {
    pub fn new(action: Action, id: String, title: String, status: String, text: String, now: Instant) -> Ask {
        Ask { action, id, title, status, text, fits: false, from_box: false, ready: now + QUIET }
    }

    /// Keys (or a paste) that are no answer: the quiet time starts again.
    pub fn disturb(&mut self, now: Instant) {
        self.ready = now + QUIET;
    }

    /// What a key answers. `more`: another key came with it. Only a `y` after the quiet time is a yes; Enter never is.
    pub fn answer(&mut self, code: KeyCode, more: bool, now: Instant) -> Answer {
        let yes = code == KeyCode::Char('y');
        if more || now < self.ready {
            self.disturb(now);
            return if yes { Answer::TooFast } else { Answer::Nothing };
        }
        match code {
            KeyCode::Char('n') | KeyCode::Esc => Answer::No,
            _ if yes && self.fits => Answer::Yes,
            _ => {
                self.disturb(now);
                if yes { Answer::TooSmall } else { Answer::Nothing }
            }
        }
    }
}

/// The next card that needs a decision, below the current one and then from the top; never the current one.
pub fn next_to_decide(needs: &[bool], current: Option<usize>) -> Option<usize> {
    let start = current.map_or(0, |c| c + 1);
    (0..needs.len()).map(|i| (start + i) % needs.len()).find(|&i| needs[i] && Some(i) != current)
}

/// The `task` to run: TASK_RS_TASK (a test's fake, or a clone's bin/task), else the one on PATH.
pub fn program() -> String {
    env::var("TASK_RS_TASK").ok().filter(|p| !p.is_empty()).unwrap_or_else(|| "task".into())
}

/// Runs the action and waits for it, at most `deadline`. `text`: what a send-back or a note says, on its stdin. Ok: a
/// line that says what it did. Err: the lines that say why not, `task`'s own `error:` and `help:` when it printed
/// them.
pub fn run(program: &str, action: Action, id: &str, text: &str, deadline: Duration) -> Result<String, Vec<String>> {
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_digit()) {
        return Err(vec![format!("error: {id:?} is not a card's number")]);
    }
    if action.takes_text() && text.trim().is_empty() {
        return Err(vec!["error: the comment is empty".into()]);
    }
    let cannot = |e: io::Error| vec![format!("error: cannot run {program}: {e}"),
                                     "help: put `task` on PATH, or set TASK_RS_TASK to its path".to_string()];
    let (to, mut from) = unnamed_file().map_err(|e| vec![format!("error: no file for the output of {program}: {e}")])?;
    let mut command = Command::new(program);
    command.args([action.name(), id]).stdin(Stdio::null());
    if action.takes_text() {
        let comment = unnamed_file().and_then(|(mut to, from)| to.write_all(text.as_bytes()).map(|_| from))
            .map_err(|e| vec![format!("error: no file for the comment: {e}")])?;
        command.arg("-").stdin(comment);
    }
    command.stdout(to.try_clone().map_err(cannot)?).stderr(to);
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    let mut child = command.spawn().map_err(cannot)?;
    let ended = wait(&mut child, deadline);
    let mut bytes = vec![];
    let _ = from.read_to_end(&mut bytes);
    let printed = String::from_utf8_lossy(&bytes);
    let lines: Vec<String> = printed.lines().map(|l| l.trim().chars().filter(|c| !c.is_control()).collect::<String>())
        .filter(|l| !l.is_empty()).collect();
    let status = match ended {
        Ok(Some(status)) => status,
        Ok(None) => return Err(vec![format!("error: stopped after {} s with no end. It may have taken effect: check the card",
                                            deadline.as_secs())]),
        Err(e) => return Err(vec![format!("error: lost {program}: {e}. It may have taken effect: check the card")]),
    };
    if status.success() {
        return Ok(done(&lines));
    }
    let mut said: Vec<String> = lines.iter().filter(|l| l.starts_with("error:") || l.starts_with("help:")).cloned().collect();
    if said.iter().any(|l| l.contains("unknown command")) {
        said.push(format!("help: `task {}` came with task-hub 0.16.0: run `task update`", action.name()));
    }
    Err(match (said.is_empty(), lines.is_empty()) {
        (false, _) => said,
        (_, false) => lines[lines.len().saturating_sub(3)..].to_vec(),
        _ => vec![format!("error: it failed and printed nothing ({status})")],
    })
}

/// What a command that worked says in one line: where the card is now, or its only sentence ("... (no-op)").
fn done(lines: &[String]) -> String {
    let mut parts: Vec<&str> = lines.iter().map(String::as_str)
        .filter(|l| ["status: ", "position: ", "waits_for: "].iter().any(|k| l.starts_with(k))).collect();
    if parts.is_empty() {
        parts.extend(lines.first().map(String::as_str).filter(|l| !l.ends_with(':')));
    }
    ["done"].into_iter().chain(parts).collect::<Vec<_>>().join(" · ")
}

/// A new file only this process and its child have open: one end to append to, one to read. It has no name any more
/// (on Unix), so nothing is left behind.
fn unnamed_file() -> io::Result<(File, File)> {
    static COUNT: AtomicU32 = AtomicU32::new(0);
    let name = format!("task-rs-{}-{}.out", process::id(), COUNT.fetch_add(1, Ordering::Relaxed));
    let path = env::temp_dir().join(name);
    let _ = fs::remove_file(&path); // left by a process that had this id and died
    let mut options = OpenOptions::new();
    options.append(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let to = options.open(&path)?;
    let from = File::open(&path);
    let _ = fs::remove_file(&path);
    Ok((to, from?))
}

/// The child's exit, or None when it was stopped at the deadline.
fn wait(child: &mut Child, deadline: Duration) -> io::Result<Option<ExitStatus>> {
    let started = Instant::now();
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status));
        }
        if started.elapsed() >= deadline {
            stop(child);
            return Ok(None);
        }
        thread::sleep(Duration::from_millis(50));
    }
}

/// Stops the child and what it started: TERM to its group, then KILL to what is left of it. The child is waited for
/// only after both, so its number cannot have become another group's.
fn stop(child: &mut Child) {
    if cfg!(unix) {
        let group = format!("-{}", child.id());
        let kill = |signal: &str| {
            // `--`: without it, Linux's kill (procps-ng 4.0.2 to 4.0.4) reads -123 as -1, all the user's processes
            let _ = Command::new("/bin/kill").args([signal, "--", &group]).stdin(Stdio::null()).stdout(Stdio::null())
                .stderr(Stdio::null()).status();
        };
        kill("-TERM");
        thread::sleep(GRACE);
        kill("-KILL");
    }
    let _ = child.kill();
    let _ = child.wait();
}

#[cfg(test)]
#[cfg(unix)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    use std::path::PathBuf;

    /// A fake `task` in a folder of its own, removed when the test ends.
    struct Fake(PathBuf);

    impl Fake {
        fn new(name: &str, script: &str) -> Fake {
            let dir = env::temp_dir().join(format!("task-rs-actions-{}-{name}", process::id()));
            let _ = fs::remove_dir_all(&dir);
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join("task"), format!("#!/bin/sh\nd=$(dirname \"$0\")\n{script}\n")).unwrap();
            fs::set_permissions(dir.join("task"), fs::Permissions::from_mode(0o755)).unwrap();
            Fake(dir)
        }

        fn run(&self, action: Action, id: &str, deadline: Duration) -> Result<String, Vec<String>> {
            self.send(action, id, "", deadline)
        }

        fn send(&self, action: Action, id: &str, text: &str, deadline: Duration) -> Result<String, Vec<String>> {
            run(self.0.join("task").to_str().unwrap(), action, id, text, deadline)
        }

        fn read(&self, file: &str) -> String {
            fs::read_to_string(self.0.join(file)).unwrap_or_default()
        }
    }

    impl Drop for Fake {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    const LONG: Duration = Duration::from_secs(30);

    #[test]
    fn each_action_runs_its_command_in_a_group_of_its_own_with_no_stdin() {
        let t = Fake::new("args", "echo \"$@\" >> $d/args\ncat > $d/stdin\necho $$ $(ps -o pgid= -p $$) > $d/group\n\
                                   printf 'merge:\\n  id: 5\\n  status: wait for merge\\n  position: 1\\n'");
        assert_eq!(t.run(Action::Approve, "5", LONG).unwrap(), "done · status: wait for merge · position: 1");
        assert_eq!(t.run(Action::Start, "8", LONG).unwrap(), "done · status: wait for merge · position: 1");
        assert_eq!(t.read("args"), "merge 5\nstart 8\n");
        assert_eq!(t.read("stdin"), "");
        let group = t.read("group");
        let (pid, pgid) = group.trim().split_once(' ').unwrap();
        assert_eq!(pid, pgid.trim());
        for bad in ["", "--all", "5 6", "5;ls", "５"] {
            assert!(t.run(Action::Start, bad, LONG).is_err(), "{bad}");
        }
        assert_eq!(t.read("args"), "merge 5\nstart 8\n", "a number that is not one never gets to task");
    }

    #[test]
    fn the_text_reaches_stdin_as_it_was_written_and_never_the_command_line() {
        let t = Fake::new("text", "echo \"$@\" >> $d/args\ncat > $d/stdin");
        let long = "長い行。".repeat(100_000); // more than a pipe holds
        for text in ["一行目\n二行目 \"quoted\" 'one' `ls` $HOME\n", "--all\n-", "\n\n  x\t\n", long.as_str()] {
            t.send(Action::SendBack, "5", text, LONG).unwrap();
            assert!(t.read("stdin") == text, "{:?}", &text[..text.len().min(40)]);
            t.send(Action::Note, "5", text, LONG).unwrap();
            assert!(t.read("stdin") == text);
        }
        assert_eq!(t.read("args"), "send-back 5 -\ncomment 5 -\n".repeat(4));
        for blank in ["", " \n\t\n　"] {
            assert_eq!(t.send(Action::SendBack, "5", blank, LONG).unwrap_err(), ["error: the comment is empty"]);
        }
        assert_eq!(t.read("args").lines().count(), 8, "a comment with nothing in it never gets to task");
        // a command that ends without reading it is not held up by it
        let t = Fake::new("unread", "echo \"error: unknown command 'send-back'\"\nexit 2");
        assert_eq!(t.send(Action::SendBack, "5", &long, LONG).unwrap_err(),
                   ["error: unknown command 'send-back'", "help: `task send-back` came with task-hub 0.16.0: run `task update`"]);
    }

    #[test]
    fn a_failure_is_tasks_error_and_help_or_the_end_of_what_it_printed() {
        let t = Fake::new("fail", "echo working\necho 'error: the merge queue is off'\necho 'help: set  [merge]  queue = on'\nexit 1");
        assert_eq!(t.run(Action::Approve, "5", LONG).unwrap_err(),
                   ["error: the merge queue is off", "help: set  [merge]  queue = on"]);
        let t = Fake::new("trace", "for n in 1 2 3 4; do echo line $n >&2; done; exit 2");
        assert_eq!(t.run(Action::Approve, "5", LONG).unwrap_err(), ["line 2", "line 3", "line 4"]);
        let t = Fake::new("mute", "exit 3");
        assert!(t.run(Action::Approve, "5", LONG).unwrap_err()[0].contains("printed nothing (exit status: 3)"));
        let none = run("/nonexistent/task", Action::Approve, "5", "", LONG).unwrap_err();
        assert!(none[0].starts_with("error: cannot run /nonexistent/task: ") && none[1].contains("TASK_RS_TASK"), "{none:?}");
    }

    #[test]
    fn a_command_with_no_end_is_stopped_with_all_it_started_even_what_ignores_term() {
        let t = Fake::new("hang", "[ -f $d/go ] || exit 0\n(trap '' TERM; echo in > $d/in; sleep 4; echo alive > $d/late) &\nsleep 60");
        // macOS checks a new script the first time it runs, more than a second on a busy machine: not in the deadline
        t.run(Action::Start, "8", LONG).unwrap();
        fs::write(t.0.join("go"), "").unwrap();
        let at = Instant::now();
        let e = t.run(Action::Start, "8", Duration::from_millis(700)).unwrap_err();
        assert!(e[0].contains("It may have taken effect: check the card"), "{e:?}");
        assert!(at.elapsed() < Duration::from_secs(20), "{:?}", at.elapsed());
        assert_eq!(t.read("in"), "in\n");
        thread::sleep(Duration::from_secs(3));
        assert_eq!(t.read("late"), "", "what it started went on");
    }

    #[test]
    fn what_a_command_leaves_running_does_not_hold_the_answer() {
        let t = Fake::new("left", "sleep 5 &\necho 'task: #8 already Ready (no-op)'");
        let at = Instant::now();
        assert_eq!(t.run(Action::Start, "8", LONG).unwrap(), "done · task: #8 already Ready (no-op)");
        assert!(at.elapsed() < Duration::from_secs(4));
    }

    #[test]
    fn approve_applies_to_a_pr_in_review_or_blocked_and_start_to_backlog() {
        let may = |status: &str, pr| Action::approval(status).refusal(status, pr).is_none();
        assert!(may("In review", true) && may("Blocked", true) && may("Backlog", false));
        assert!(!may("In review", false) && !may("Blocked", false));
        for status in ["wait for merge", "Ready", "In progress", "Done"] {
            assert!(!may(status, true), "{status}");
        }
        assert_eq!(Action::approval("Backlog"), Action::Start);
        assert_eq!(Action::Approve.refusal("wait for merge", true).unwrap(), "is wait for merge: approved already");
    }

    #[test]
    fn send_back_applies_to_a_run_that_ended_and_a_note_to_every_card() {
        for status in ["In review", "Blocked", "wait for merge", "Ready", "In progress", "Backlog", "Done"] {
            assert_eq!(Action::SendBack.refusal(status, false).is_none(), super::super::decision::decides(status), "{status}");
            assert_eq!(Action::Note.refusal(status, false), None);
        }
        assert_eq!(Action::SendBack.refusal("Backlog", false).unwrap(), "is Backlog: nothing to send back");
    }

    fn ask(now: Instant) -> Ask {
        Ask { fits: true, ..Ask::new(Action::Approve, "5".into(), "Alpha".into(), "In review".into(), String::new(), now) }
    }

    #[test]
    fn only_a_y_after_the_quiet_time_is_a_yes() {
        let (at, ms) = (Instant::now(), Duration::from_millis);
        let y = KeyCode::Char('y');
        assert_eq!(ask(at).answer(y, false, at + ms(299)), Answer::TooFast);
        assert_eq!(ask(at).answer(y, false, at + ms(300)), Answer::Yes);
        // keys that go on make it longer, in the quiet time and after it
        let mut a = ask(at);
        assert_eq!(a.answer(KeyCode::Enter, false, at + ms(200)), Answer::Nothing);
        assert_eq!(a.answer(y, false, at + ms(400)), Answer::TooFast);
        assert_eq!(a.answer(KeyCode::Char('x'), false, at + ms(800)), Answer::Nothing);
        assert_eq!(a.answer(y, false, at + ms(900)), Answer::TooFast);
        assert_eq!(a.answer(y, false, at + ms(1200)), Answer::Yes);
        // a y with more keys behind it is part of a paste, however late
        assert_eq!(ask(at).answer(y, true, at + ms(5000)), Answer::TooFast);
        for (code, answer) in [(KeyCode::Char('n'), Answer::No), (KeyCode::Esc, Answer::No), (KeyCode::Enter, Answer::Nothing),
                               (KeyCode::Char('Y'), Answer::Nothing), (KeyCode::Char('q'), Answer::Nothing)] {
            assert_eq!(ask(at).answer(code, false, at + ms(1000)), answer, "{code:?}");
        }
        let mut small = Ask { fits: false, ..ask(at) };
        assert_eq!(small.answer(y, false, at + ms(1000)), Answer::TooSmall);
    }

    #[test]
    fn the_next_card_is_below_then_from_the_top() {
        let needs = [true, false, true, true, false];
        assert_eq!(next_to_decide(&needs, Some(0)), Some(2));
        assert_eq!(next_to_decide(&needs, Some(3)), Some(0));
        assert_eq!(next_to_decide(&needs, None), Some(0));
        assert_eq!(next_to_decide(&[false, true], Some(1)), None);
        assert_eq!(next_to_decide(&[], None), None);
    }
}
