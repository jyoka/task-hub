//! Reading task-hub's local files: the same ones task-rs reads (config.ini, board-cache.json, runs/, events.jsonl).
//! A slimmed copy of rust/src/main.rs, kept separate so the task-rs experiment stays untouched. Read only.
//!
//! Nothing here knows about GPUI: it is plain Rust that runs on a background thread (see `Board::reload`).

use crate::markdown::{self, Block};
use serde_json::Value;
use std::sync::Arc;
use std::ffi::OsString;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};
use std::{env, fs};

pub const STATUSES: [&str; 7] = ["Backlog", "Ready", "In progress", "In review", "wait for merge", "Blocked", "Done"];
pub const NEEDS_USER: [&str; 3] = ["Backlog", "In review", "Blocked"];

/// The statuses that wait for your decision: Enter opens their decision view.
pub fn decides(status: &str) -> bool {
    matches!(status, "In review" | "Blocked" | "wait for merge")
}

/// The statuses whose Enter opens the decision view: those that wait for a decision, and Backlog, to approve (its
/// Goal shown in place of a report). Backlog is not one of `decides`: after an action, the view moves on only to the
/// cards that wait for a decision on a run's result. Any other card (Ready, In progress, Done) opens the same view
/// for a Note only: its Goal and comments, the comment box, and Note.
pub fn opens_decision(status: &str) -> bool {
    decides(status) || status == "Backlog"
}

/// After a decision on the card at `current`, the card to decide next: the first one after it, in the board's order,
/// that `needs` a decision, going round to the top after the last. None when no other card needs one. `current` is
/// None when the card is not on the board any more: then the first one from the top.
pub fn next_to_decide(needs: &[bool], current: Option<usize>) -> Option<usize> {
    let start = current.map_or(0, |c| c + 1);
    (0..needs.len()).map(|i| (start + i) % needs.len()).find(|&i| needs[i] && Some(i) != current)
}

/// Where the decision view goes after an action on its card.
#[derive(Debug, PartialEq, Eq)]
pub enum After {
    /// It failed: stay on the card, with what `task` printed and the text in the box. Or it was a Note on a card that
    /// is not one to decide (`opens_decision` is false): stay, so the note shows in the comments read again.
    Stay,
    /// It worked: the card at this index (in `needs`) is the next to decide.
    Open(usize),
    /// It worked, and no other card waits for a decision: back to the board.
    Board,
}

/// `decided`: the card opened as one to decide or approve (`opens_decision`), not for a Note only.
pub fn after_action(worked: bool, decided: bool, needs: &[bool], current: Option<usize>) -> After {
    if !worked || !decided {
        return After::Stay;
    }
    next_to_decide(needs, current).map_or(After::Board, After::Open)
}

#[derive(Clone, Debug)]
pub struct Task {
    pub id: String,
    pub num: u64,
    /// The [board] issues repo: the Issue is `issues#num` (where the decision view reads its comments).
    pub issues: String,
    pub title: String,
    pub status: String,
    pub stage: String,
    pub running: bool,
    pub repo: String,
    pub agent: String,
    pub base: String,
    pub url: String,
    /// The body parsed as markdown, here on the background thread. Arc: cloned into the UI without copying.
    pub doc: Arc<Vec<Block>>,
    pub pr: String,
    pub log: String,
    pub worktree: String,
    pub started: String,
    pub updated: String,
    pub waits_for: String,
}

impl Task {
    pub fn shown_status(&self) -> String {
        if self.running && !self.stage.is_empty() { format!("{} › {}", self.status, self.stage) } else { self.status.clone() }
    }
}

#[derive(Clone, Debug)]
pub struct Event {
    pub time: String,
    pub id: String,
    pub event: String,
    pub title: String,
    pub detail: String,
}

/// Everything one screen needs, read in one go. Cheap to clone into the UI thread.
#[derive(Clone, Debug, Default)]
pub struct Snapshot {
    pub tasks: Vec<Task>,
    pub events: Vec<Event>,
    pub fetched_at: f64,
    pub changed_since: bool,
    pub error: Option<String>,
}

/// The home folder, where task-hub keeps its files (`~/.local/state/task-hub`, `~/.config/task-hub`): the one
/// bin/task's `Path.home()` gives. On Windows that is USERPROFILE (Git Bash sets a HOME of its own, and Windows
/// itself sets none); elsewhere HOME.
pub fn home() -> String {
    home_from(env::var("HOME").ok(), env::var("USERPROFILE").ok(), cfg!(windows))
}

pub fn home_from(home: Option<String>, profile: Option<String>, windows: bool) -> String {
    let set = |v: Option<String>| v.filter(|s| !s.is_empty());
    let (first, then) = if windows { (profile, home) } else { (home, profile) };
    set(first).or(set(then)).unwrap_or_default()
}

/// The PATH the programs this app runs (`task`, and `gh` for the comments) are looked up on and run with: this
/// process's, then where the installers put them (`~/.local/bin`: `task`, and on Windows `task.cmd` and `gh.exe`)
/// and, on a Mac, Homebrew's. An app started from the Dock, Login Items or a desktop launcher gets no login shell's
/// PATH, so without these `task` and `gh` would not be found there.
pub fn child_path() -> OsString {
    child_path_from(env::var_os("PATH"), &home(), cfg!(target_os = "macos"))
}

pub fn child_path_from(path: Option<OsString>, home: &str, macos: bool) -> OsString {
    let mut dirs: Vec<PathBuf> = path.as_deref().map(|p| env::split_paths(p).collect()).unwrap_or_default();
    let mut extra = Vec::new();
    if !home.is_empty() {
        extra.push(PathBuf::from(home).join(".local").join("bin"));
    }
    if macos {
        extra.extend([PathBuf::from("/opt/homebrew/bin"), PathBuf::from("/usr/local/bin")]);
    }
    for d in extra {
        if !dirs.contains(&d) {
            dirs.push(d);
        }
    }
    env::join_paths(dirs).unwrap_or_else(|_| path.unwrap_or_default())
}

pub fn state(name: &str) -> PathBuf {
    PathBuf::from(home()).join(".local/state/task-hub").join(name)
}

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

pub fn ago(seconds: f64) -> String {
    let s = seconds.max(0.0) as u64;
    match s {
        0..=59 => format!("{s}s"),
        60..=3599 => format!("{}m", s / 60),
        3600..=86399 => format!("{}h", s / 3600),
        _ => format!("{}d", s / 86400),
    }
}

/// A cheap fingerprint of the files a Snapshot depends on: their modification times. The watcher compares it every
/// second and reloads only when it changes.
pub fn signature() -> Vec<u128> {
    let mut paths = vec![state("board-cache.json"), state("board-cache.stale"), state("events.jsonl")];
    if let Ok(dir) = fs::read_dir(state("runs")) {
        let mut runs: Vec<PathBuf> = dir.flatten().map(|e| e.path())
            .filter(|p| p.extension().map_or(false, |x| x == "json")).collect();
        runs.sort();
        paths.extend(runs);
    }
    paths.iter().map(|p| fs::metadata(p).and_then(|m| m.modified()).ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map_or(0, |d| d.as_nanos())).collect()
}

fn read_json(path: &PathBuf) -> Value {
    fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).filter(Value::is_object).unwrap_or(Value::Null)
}

fn text(v: &Value, key: &str) -> String {
    v.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

fn shown(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

fn canonical(status: &str) -> String {
    STATUSES.iter().find(|s| s.eq_ignore_ascii_case(status)).map(|s| s.to_string())
        .unwrap_or_else(|| if status.is_empty() { "Backlog".into() } else { status.into() })
}

/// The [board] issues repo of config.ini: just enough of an INI reader for that one key.
fn issues_repo() -> Result<String, String> {
    let path = PathBuf::from(home()).join(".config/task-hub/config.ini");
    let text = fs::read_to_string(&path).map_err(|_| format!("no config at {}", path.display()))?;
    let mut section = String::new();
    for line in text.trim_start_matches('\u{feff}').lines().map(str::trim) {
        if line.starts_with('[') && line.ends_with(']') {
            section = line[1..line.len() - 1].trim().to_string();
        } else if section == "board" {
            if let Some((k, v)) = line.split_once(['=', ':']) {
                if k.trim().eq_ignore_ascii_case("issues") {
                    let v = v.split(" ;").next().unwrap_or("").split(" #").next().unwrap_or("").trim();
                    if v.contains('/') {
                        return Ok(v.to_string());
                    }
                }
            }
        }
    }
    Err("the board is not configured in ~/.config/task-hub/config.ini".into())
}

/// Linux: is the run's process still task-hub's `_run`? /proc is cheaper than starting `ps` every second.
fn alive(run: &Value) -> bool {
    let pid = shown(run.get("pid").unwrap_or(&Value::Null));
    if pid.is_empty() || pid == "0" {
        return false;
    }
    fs::read(format!("/proc/{pid}/cmdline")).map_or(false, |b| String::from_utf8_lossy(&b).contains("_run"))
}

fn tasks(items: &[Value], issues: &str) -> Vec<Task> {
    let mut result: Vec<Task> = vec![];
    for item in items {
        let content = &item["content"];
        let Some(num) = content.get("number").and_then(Value::as_u64) else { continue };
        if !content["repository"]["nameWithOwner"].as_str().unwrap_or("").eq_ignore_ascii_case(issues) {
            continue; // a PR, or an Issue from another repo
        }
        let field = |k: &str| {
            let f = &item[k];
            let name = text(f, "name");
            (if name.is_empty() { text(f, "text") } else { name }).trim().to_string()
        };
        let waits: Vec<String> = content["blockedBy"]["nodes"].as_array().map(|nodes| nodes.iter()
            .filter(|n| text(n, "state") != "CLOSED")
            .map(|n| format!("#{}", shown(&n["number"]))).collect()).unwrap_or_default();
        let id = num.to_string();
        let run = read_json(&state(&format!("runs/{id}.json")));
        result.push(Task {
            num,
            issues: issues.to_string(),
            title: text(content, "title"),
            status: canonical(&field("status")),
            stage: text(&run, "stage"),
            running: alive(&run),
            repo: field("repo"),
            agent: field("agent"),
            base: field("base"),
            url: text(content, "url"),
            doc: Arc::new(markdown::parse(content["body"].as_str().unwrap_or(""))),
            pr: text(&run, "pr"),
            log: text(&run, "log"),
            worktree: text(&run, "worktree").replace(&home(), "~"),
            started: text(&run, "started"),
            updated: text(item, "updatedAt"),
            waits_for: waits.join(", "),
            id,
        });
    }
    // what needs you first, then the card changed last, as task-rs's TUI
    let rank = |t: &Task| if NEEDS_USER.contains(&t.status.as_str()) { 0 } else { 1 };
    result.sort_by(|a, b| (rank(a), &b.updated, b.num).cmp(&(rank(b), &a.updated, a.num)));
    result
}

fn events(limit: usize) -> Vec<Event> {
    let all = fs::read_to_string(state("events.jsonl")).unwrap_or_default();
    let lines: Vec<&str> = all.lines().filter(|l| l.starts_with('{')).collect();
    lines[lines.len().saturating_sub(limit)..].iter().rev()
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .map(|e| {
            let detail = ["reason", "decision", "pr"].iter()
                .filter_map(|k| e.get(*k).map(shown).filter(|v| !v.is_empty() && v != "false"))
                .collect::<Vec<_>>().join(" · ");
            Event {
                time: text(&e, "time").replace('T', " ").trim_end_matches('Z').get(5..16).unwrap_or("").to_string(),
                id: shown(&e["id"]),
                event: shown(&e["event"]),
                title: text(&e, "title"),
                detail,
            }
        }).collect()
}

/// Read everything. Never panics: a problem becomes `error`, and the UI shows it.
pub fn load() -> Snapshot {
    let mut snap = Snapshot { events: events(50), ..Default::default() };
    let issues = match issues_repo() {
        Ok(i) => i,
        Err(e) => return Snapshot { error: Some(e), ..snap },
    };
    let mut data = read_json(&state("board-cache.json"));
    let Some(at) = data.get("fetched_at").and_then(Value::as_f64) else {
        return Snapshot { error: Some("no local board yet: run `task-rs fetch` or `task list`".into()), ..snap };
    };
    let stale: f64 = fs::read_to_string(state("board-cache.stale")).ok()
        .and_then(|s| s.trim().parse().ok()).unwrap_or(0.0);
    let items = match data["items"].take() {
        Value::Array(items) => items,
        _ => vec![],
    };
    snap.tasks = tasks(&items, &issues);
    snap.fetched_at = at;
    snap.changed_since = at <= stale;
    snap
}

/// The lines of a file for the reader. A log can be long; the reader shows it with a virtualized list, so all of it
/// is fine. Lines are capped in width so one huge line does not cost a huge text layout.
pub fn file_lines(path: &str) -> Vec<String> {
    let path = path.replacen('~', &home(), 1);
    match fs::read(&path) {
        Ok(bytes) => String::from_utf8_lossy(&bytes).lines()
            .map(|l| strip_ansi(l).chars().take(400).collect()).collect(),
        Err(e) => vec![format!("cannot read {path}: {e}")],
    }
}

/// Agent logs carry terminal colors; drop the escape sequences.
fn strip_ansi(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut chars = line.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            if chars.peek() == Some(&'[') {
                chars.next();
                while let Some(&n) = chars.peek() {
                    chars.next();
                    if n.is_ascii_alphabetic() {
                        break;
                    }
                }
            }
        } else if c != '\r' {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod next_tests {
    use super::*;

    #[test]
    fn the_next_card_to_decide_is_the_next_one_down_that_needs_a_decision() {
        // In review, Ready, Blocked, wait for merge: from the first, the Ready card is skipped
        let needs = [true, false, true, true];
        assert_eq!(next_to_decide(&needs, Some(0)), Some(2));
        assert_eq!(next_to_decide(&needs, Some(2)), Some(3));
    }

    #[test]
    fn after_the_last_it_goes_round_to_the_top() {
        let needs = [false, true, false, true, false];
        assert_eq!(next_to_decide(&needs, Some(3)), Some(1));
        assert_eq!(next_to_decide(&needs, Some(4)), Some(1));
    }

    #[test]
    fn none_when_no_other_card_needs_a_decision() {
        // the current card itself still needs one (an Approve leaves it in wait for merge): not offered again
        assert_eq!(next_to_decide(&[false, true, false], Some(1)), None);
        assert_eq!(next_to_decide(&[false, false], Some(0)), None);
        assert_eq!(next_to_decide(&[], None), None);
    }

    #[test]
    fn a_card_gone_from_the_board_starts_from_the_top() {
        assert_eq!(next_to_decide(&[false, true, true], None), Some(1));
    }

    #[test]
    fn a_failed_action_stays_and_one_that_worked_moves_on() {
        let needs = [true, false, true];
        assert_eq!(after_action(false, true, &needs, Some(0)), After::Stay);
        assert_eq!(after_action(true, true, &needs, Some(0)), After::Open(2));
        assert_eq!(after_action(true, true, &needs, Some(2)), After::Open(0));
        assert_eq!(after_action(true, true, &[true, false], Some(0)), After::Board);
    }

    #[test]
    fn a_note_on_a_card_not_to_decide_stays_on_it() {
        // an In progress card at 1, with others waiting: a Note that worked does not move on, so it shows there
        let needs = [true, false, true];
        assert_eq!(after_action(true, false, &needs, Some(1)), After::Stay);
        assert_eq!(after_action(false, false, &needs, Some(1)), After::Stay);
        assert_eq!(after_action(true, false, &[false], Some(0)), After::Stay);
    }

    #[test]
    fn which_statuses_wait_for_a_decision() {
        for s in ["In review", "Blocked", "wait for merge"] {
            assert!(decides(s), "{s}");
        }
        for s in ["Backlog", "Ready", "In progress", "Done", ""] {
            assert!(!decides(s), "{s}");
        }
        for s in ["Backlog", "In review", "Blocked", "wait for merge"] {
            assert!(opens_decision(s), "{s}");
        }
        for s in ["Ready", "In progress", "Done", ""] {
            assert!(!opens_decision(s), "{s}");
        }
    }
}

#[cfg(test)]
mod platform_tests {
    use super::*;

    fn s(v: &str) -> Option<String> {
        Some(v.to_string())
    }

    #[test]
    fn home_is_userprofile_on_windows_and_home_elsewhere() {
        // Windows: USERPROFILE, as bin/task's Path.home(), even when Git Bash set a HOME of its own
        assert_eq!(home_from(s("/c/Users/ana"), s(r"C:\Users\ana"), true), r"C:\Users\ana");
        assert_eq!(home_from(None, s(r"C:\Users\ana"), true), r"C:\Users\ana");
        assert_eq!(home_from(s("/home/ana"), s(""), true), "/home/ana");
        // Mac and Linux: HOME
        assert_eq!(home_from(s("/Users/ana"), s("/elsewhere"), false), "/Users/ana");
        assert_eq!(home_from(s(""), None, false), "");
    }

    #[test]
    fn child_path_adds_the_installers_folder_and_on_a_mac_homebrews_once() {
        let split = |p: OsString| env::split_paths(&p).map(|d| d.to_string_lossy().into_owned()).collect::<Vec<_>>();
        // launchd's PATH for an app from the Dock or Login Items
        let dock = Some(OsString::from("/usr/bin:/bin:/usr/sbin:/sbin"));
        assert_eq!(split(child_path_from(dock, "/Users/ana", true)),
                   ["/usr/bin", "/bin", "/usr/sbin", "/sbin", "/Users/ana/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"]);
        // already there: not twice, and the order the person chose is kept
        let shell = Some(OsString::from("/home/ana/.local/bin:/usr/bin"));
        assert_eq!(split(child_path_from(shell, "/home/ana", false)), ["/home/ana/.local/bin", "/usr/bin"]);
        assert_eq!(child_path_from(None, "", false), OsString::new());
    }
}
