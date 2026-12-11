//! `task-rs tui`: a live, read-only view of the local board, the runs on this machine, and the events.
//! Two screens: the board, to choose a task, and the reader, its Issue, diff or log over the whole terminal.
//! It reads only local files and redraws when they change. GitHub is read only when the user presses `f`, and for the
//! comments of an Issue opened in the reader.
//! `g` lends the terminal to Lazygit in the selected task's worktree: Lazygit is not read only, the board is.
//! Under task-hub's [sandbox] (docs/sandbox.md) neither the diff nor `g` runs git as you in a task's worktree.

use super::{alive, ago, board_config, config_section, epoch, fail, fetch, fetch_comments, fetched_line, home_dir, load_local, now,
            read_json, saved_comments, shown_status, state, tasks, text, tilde, try_board_config, Task};
use ratatui::crossterm::event::{self, DisableBracketedPaste, DisableFocusChange, DisableMouseCapture, EnableMouseCapture, Event,
                                KeyCode, KeyEventKind, KeyModifiers, MouseEventKind};
use ratatui::crossterm::terminal::{enable_raw_mode, Clear as ClearScreen, ClearType, EnterAlternateScreen};
use ratatui::crossterm::execute;
use ratatui::layout::{Constraint, Layout, Rect};
use ratatui::style::{Color, Modifier, Style, Stylize};
use ratatui::text::{Line, Span, Text};
use ratatui::widgets::{Block, Clear, List, ListItem, ListState, Paragraph, Wrap};
use ratatui::backend::CrosstermBackend;
use ratatui::{DefaultTerminal, Frame, Terminal};
use serde_json::Value;
use std::collections::HashMap;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, SystemTime};
use std::{env, fs, thread};
use unicode_width::UnicodeWidthStr;

/// Columns in the order a person acts on them: what needs you first.
const ORDER: [&str; 7] = ["In review", "Blocked", "In progress", "Ready", "wait for merge", "Backlog", "Done"];
const KEYS: &str = "↑↓ jk task  ⏎ issue  d diff  l log  PgUp/PgDn details  b browser  o open  g lazygit  f fetch  q quit";
const LOG_TAIL: u64 = 1 << 20; // the log's last 1 MB, when the reader opens it and while it follows new output
const LOG_MAX: u64 = 4 << 20; // the most it grows to while the reader stays on older output
const WHEEL: isize = 3; // rows per notch of the mouse wheel
const SIDEWAYS: usize = 8; // columns per ← or → in the diff
const TEXT_MAX: u16 = 100; // the Issue's widest rows, so that its lines stay easy to read in a wide terminal

fn color(status: &str) -> Color {
    match status {
        "In review" => Color::Green,
        "Blocked" => Color::Red,
        "In progress" => Color::Yellow,
        "Ready" => Color::Cyan,
        "wait for merge" => Color::Magenta,
        _ => Color::Gray,
    }
}

/// A short tag for the board's narrow status column; a running task shows its stage and time instead.
fn tag(t: &Task) -> String {
    if t.running {
        let stage = if t.stage.is_empty() { "starting" } else { &t.stage };
        return match epoch(&t.started) {
            Some(at) => format!("{stage} {}", ago(now() - at)),
            None => stage.to_string(),
        };
    }
    match t.status.as_str() {
        "In review" => "review",
        "Blocked" => "blocked",
        "In progress" => "running",
        "wait for merge" => "merge",
        other => return other.to_lowercase(),
    }.to_string()
}

fn mtime(path: &PathBuf) -> Option<SystemTime> {
    fs::metadata(path).and_then(|m| m.modified()).ok()
}

/// The machine's offset from UTC in seconds, asked once (`date +%z`): std has no time zones.
fn utc_offset() -> i64 {
    let out = Command::new("date").arg("+%z").output().ok();
    let z = out.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
    let (sign, digits) = match z.split_at_checked(1) {
        Some(("-", d)) => (-1, d),
        Some((_, d)) => (1, d),
        None => return 0,
    };
    let n = |r: std::ops::Range<usize>| digits.get(r).and_then(|d| d.parse::<i64>().ok()).unwrap_or(0);
    sign * (n(0..2) * 3600 + n(2..4) * 60)
}

/// "13:09" today, "10-09 13:09" before, in local time.
fn local_time(stamp: &str, offset: i64) -> String {
    epoch(stamp).map_or(String::new(), |at| local_at(at, offset, false))
}

/// Seconds since 1970 in local time: "13:09" today and "10-09 13:09" before, or, with `year`, "2026-10-09 13:09".
fn local_at(at: f64, offset: i64, year: bool) -> String {
    let local = |t: f64| t as i64 + offset;
    let (day, today) = (local(at).div_euclid(86400), local(now()).div_euclid(86400));
    let secs = local(at).rem_euclid(86400);
    let hm = format!("{:02}:{:02}", secs / 3600, secs % 3600 / 60);
    if day == today && !year {
        return hm;
    }
    // civil from days (Howard Hinnant's algorithm)
    let z = day + 719468;
    let (era, doe) = (z.div_euclid(146097), z.rem_euclid(146097));
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let (d, m) = (doy - (153 * mp + 2) / 5 + 1, if mp < 10 { mp + 3 } else { mp - 9 });
    if !year {
        return format!("{m:02}-{d:02} {hm}");
    }
    format!("{}-{m:02}-{d:02} {hm}", yoe + era * 400 + (m <= 2) as i64)
}

/// The log's size and time: the reader reads it again when they change.
fn log_stamp(path: &str) -> Option<(u64, Option<SystemTime>)> {
    fs::metadata(path).ok().map(|m| (m.len(), m.modified().ok()))
}

/// A run's log from byte `from` to its end, without the terminal's color codes; from its last LOG_TAIL bytes when
/// `from` is None or no longer fits. Returns the lines and where they start: a reader kept on older output reads
/// from the same place again, so that new output only adds lines at the bottom.
fn log_lines(path: &str, from: Option<u64>) -> (Vec<String>, u64) {
    let Ok(mut f) = fs::File::open(path) else { return (vec![format!("no log at {path}")], 0) };
    let len = f.metadata().map(|m| m.len()).unwrap_or(0);
    let start = match from {
        Some(at) if at <= len && len - at <= LOG_MAX => at,
        _ => len.saturating_sub(LOG_TAIL),
    };
    let _ = f.seek(SeekFrom::Start(start));
    let mut bytes = vec![];
    let _ = f.read_to_end(&mut bytes);
    let mut clean = String::new();
    let mut chars = String::from_utf8_lossy(&bytes).into_owned().chars().collect::<Vec<_>>().into_iter().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\x1b' => { // CSI: ESC [ ... final letter; other escapes: drop the next char
                if chars.peek() == Some(&'[') {
                    chars.next();
                    while let Some(c) = chars.next() {
                        if c.is_ascii_alphabetic() || c == '~' {
                            break;
                        }
                    }
                } else {
                    chars.next();
                }
            }
            '\r' => {}
            '\t' => clean.push_str("    "),
            c if c.is_control() && c != '\n' => {}
            c => clean.push(c),
        }
    }
    // a start in the middle of the file cuts its first line
    let text = match clean.split_once('\n') {
        Some((_, rest)) if start > 0 && !rest.is_empty() => rest,
        _ => &clean, // unless it is all there is
    };
    (text.lines().map(str::to_string).collect(), start)
}

fn open_url(url: &str) -> String {
    if url.is_empty() {
        return "nothing to open".into();
    }
    let mut cmd = if cfg!(target_os = "macos") {
        Command::new("open")
    } else if cfg!(windows) {
        let mut c = Command::new("cmd");
        c.args(["/C", "start", ""]);
        c
    } else {
        Command::new("xdg-open")
    };
    match cmd.arg(url).stdout(Stdio::null()).stderr(Stdio::null()).spawn() {
        Ok(_) => format!("opened {url}"),
        Err(e) => format!("cannot open {url}: {e}"),
    }
}

/// What the reader shows of its task, over the whole screen.
#[derive(Clone, Copy, PartialEq)]
enum View {
    Issue,
    Diff,
    Log,
}

impl View {
    fn name(self) -> &'static str {
        match self {
            View::Issue => "Issue",
            View::Diff => "Diff",
            View::Log => "Log",
        }
    }

    /// The diff keeps its columns (←→ scroll it); the Issue and the log wrap.
    fn wraps(self) -> bool {
        self != View::Diff
    }
}

/// Where the reader is in a view: its top row on screen, its first column (the diff), and whether it follows new
/// output (the log, while it is at the bottom).
#[derive(Clone, Copy, Default)]
struct Pos {
    top: usize,
    left: usize,
    follow: bool,
    width: u16, // the width `top` was counted at
}

/// Rows on screen of each line at this width: a wrapped line wider than the screen takes more than one.
fn screen_rows(lines: &[Line<'static>], width: u16, wrap: bool) -> Vec<usize> {
    lines.iter().map(|l| if !wrap || l.width() <= width as usize { 1 } else { wrap_line(l, width as usize).len() })
        .collect()
}

/// Characters a row never starts with ("、", "。", closing brackets), and characters it never ends with (opening ones).
const NO_START: &str = "、。，．・：；？！ー」』）】〕〉》］｝”’,.:;!?)]}";
const NO_END: &str = "「『（【〔〈《［｛“‘([{";

/// Columns a list item's text starts at: its indent and its mark ("  • ", "    1. "), or the indent alone.
fn hang(text: &str) -> usize {
    let item = text.trim_start_matches(' ');
    let digits = item.len() - item.trim_start_matches(|c: char| c.is_ascii_digit()).len();
    let mark = ["• ☐ ", "• ☑ ", "• ", "■ ", "▸ ", "▾ "].iter().find(|m| item.starts_with(**m)).map(|m| cols(m))
        .or_else(|| (digits > 0 && item[digits..].starts_with(". ")).then_some(digits + 2));
    text.len() - item.len() + mark.unwrap_or(0)
}

/// A line cut into rows of at most `width` columns, for reading. Wide (Japanese) characters can end a row anywhere,
/// words of letters and digits only at a space, unless one is wider than a row. No row starts with "、", "。" or a
/// closing bracket. The rows after the first start under the text: past the line's indent and list mark.
fn wrap_line(line: &Line<'static>, width: usize) -> Vec<Line<'static>> {
    if width == 0 || line.width() <= width {
        return vec![line.clone()];
    }
    let cells: Vec<(&str, usize, Style)> = line.spans.iter().flat_map(|s| s.styled_graphemes(Style::default()))
        .map(|g| (g.symbol, UnicodeWidthStr::width(g.symbol), g.style)).collect();
    let indent = hang(&line.spans.iter().map(|s| s.content.as_ref()).collect::<String>());
    let indent = if indent * 2 > width { 0 } else { indent };
    let has = |set: &str, s: &str| s.chars().next().is_some_and(|c| set.contains(c));
    let breaks = |(a, aw, _): &(&str, usize, Style), (b, bw, _): &(&str, usize, Style)| {
        if *b == " " || has(NO_START, b) || has(NO_END, a) {
            false
        } else {
            *a == " " || *aw > 1 || *bw > 1
        }
    };
    // pieces that stay on one row: a word with the spaces after it, or a wide character with what sticks to it
    let mut pieces: Vec<&[(&str, usize, Style)]> = vec![];
    let mut start = 0;
    for i in 1..=cells.len() {
        if i == cells.len() || breaks(&cells[i - 1], &cells[i]) {
            pieces.push(&cells[start..i]);
            start = i;
        }
    }
    let mut rows: Vec<Vec<(&str, usize, Style)>> = vec![vec![]];
    let mut used = 0;
    for piece in pieces {
        let room = if rows.len() == 1 { width } else { width - indent };
        let shown: usize = piece.iter().rposition(|c| c.0 != " ").map_or(0, |end| piece[..=end].iter().map(|c| c.1).sum());
        // to the next row when it fits there; a word wider than a row is cut where it is
        if used > 0 && used + shown > room && shown <= width - indent {
            rows.push(vec![]);
            used = 0;
        }
        for &cell in piece {
            let room = if rows.len() == 1 { width } else { width - indent };
            if used > 0 && used + cell.1 > room {
                if cell.0 == " " {
                    continue; // spaces past the end of a row are not shown
                }
                rows.push(vec![]);
                used = 0;
            }
            rows.last_mut().unwrap().push(cell);
            used += cell.1;
        }
    }
    let last = rows.len() - 1;
    rows.into_iter().enumerate().map(|(i, mut row)| {
        if i < last {
            while row.len() > 1 && row.last().is_some_and(|c| c.0 == " ") {
                row.pop();
            }
        }
        let mut spans: Vec<Span<'static>> = vec![];
        for (symbol, _, style) in row {
            match spans.last_mut() {
                Some(s) if s.style == style => s.content.to_mut().push_str(symbol),
                _ => spans.push(Span::styled(symbol.to_string(), style)),
            }
        }
        if i > 0 && indent > 0 {
            spans.insert(0, Span::raw(" ".repeat(indent)));
        }
        let mut row = Line::from(spans).style(line.style);
        row.alignment = line.alignment;
        row
    }).collect()
}

/// The line that holds screen row `top`, and how many of its rows are above it.
fn locate(rows: &[usize], top: usize) -> (usize, usize) {
    let (mut line, mut skip) = (0, top);
    while line < rows.len() && skip >= rows[line] {
        skip -= rows[line];
        line += 1;
    }
    (line, skip)
}

/// The same place in lines wrapped at another width: the line that was at the top, as far into it.
fn same_place(old: &[usize], new: &[usize], top: usize) -> usize {
    let (line, skip) = locate(old, top);
    let within = match (old.get(line), new.get(line)) {
        (Some(&o), Some(&n)) => (skip * n / o.max(1)).min(n.saturating_sub(1)),
        _ => 0,
    };
    new.iter().take(line).sum::<usize>() + within
}

/// Draws the lines that fit in area from screen row `top` and, unwrapped, from column `left`, line `mark` reversed.
/// Only those lines are laid out (wrap_line), from the line that holds the top row.
fn draw_rows(f: &mut Frame, area: Rect, lines: &[Line<'static>], rows: &[usize], wrap: bool, top: usize, left: usize,
             mark: Option<usize>) {
    let (first, skip) = locate(rows, top);
    let mut shown = vec![];
    for (i, l) in lines.iter().enumerate().skip(first) {
        if shown.len() >= skip + area.height as usize {
            break;
        }
        let l = if mark == Some(i) { l.clone().reversed() } else { l.clone() };
        if wrap {
            shown.extend(wrap_line(&l, area.width as usize));
        } else {
            shown.push(l);
        }
    }
    let p = Paragraph::new(Text::from(shown.split_off(skip.min(shown.len()))));
    let at = |n: usize| n.min(u16::MAX as usize) as u16;
    f.render_widget(if wrap { p } else { p.scroll((0, at(left))) }, area);
}

/// How task-hub's [sandbox] lets task-rs run git in a task's worktree, which the agent may control: its git config,
/// hooks and attributes would run with the rights of whoever runs git there (docs/sandbox.md).
enum Sandbox {
    Off,            // no sandbox: git as you, as before
    User(String),   // mode = user: git only as that user, through `task _git`
    Refuse(String), // "off after user", or task-hub could not say: no git there at all (why)
}

/// The task CLI: ~/.local/bin/task, where the installer puts it (the Kiro extension runs that one too), else `task`.
fn task_cli() -> PathBuf {
    let installed = PathBuf::from(home_dir()).join(".local/bin/task");
    if installed.is_file() { installed } else { PathBuf::from("task") }
}

/// Asks `task _sandbox`, which reads [sandbox] as bin/task does: the policy stays in one place. When task-hub cannot
/// be asked, git runs as you only if config.ini sets no sandbox mode and mode = user never ran here (bin/task's
/// sandbox-used marker); otherwise none runs.
fn sandbox() -> Sandbox {
    if cfg!(windows) {
        return Sandbox::Off; // mode = user is for Linux only (bin/task refuses it elsewhere)
    }
    let why = match Command::new(task_cli()).arg("_sandbox").stdin(Stdio::null()).output() {
        Ok(o) if o.status.success() => {
            let said = String::from_utf8_lossy(&o.stdout).lines().next().unwrap_or("").trim().to_string();
            match said.split_once(' ').unwrap_or((said.as_str(), "")) {
                ("off", "") => return Sandbox::Off,
                ("user", user) if !user.trim().is_empty() => return Sandbox::User(user.trim().to_string()),
                ("refuse", why) => return Sandbox::Refuse(why.trim().to_string()),
                _ => format!("task _sandbox said {said:?}"),
            }
        }
        Ok(o) => {
            let err = String::from_utf8_lossy(if o.stderr.is_empty() { &o.stdout } else { &o.stderr }).to_string();
            format!("task _sandbox failed: {}", err.trim().lines().last().unwrap_or(""))
        }
        Err(e) => format!("cannot run task: {e}"),
    };
    let mode = config_section("sandbox").get("mode").map(|m| m.to_lowercase()).unwrap_or_default();
    let used = PathBuf::from(home_dir()).join(".local/share/task-hub/sandbox-used").exists();
    if (mode.is_empty() || mode == "off") && !used {
        return Sandbox::Off;
    }
    Sandbox::Refuse(format!("task-hub could not say how [sandbox] lets git run here ({why})"))
}

/// Who runs git in a task's worktree: you, with no sandbox (`git -C <worktree>`), or the sandbox user, through
/// `task _git <id>`, which runs it as bin/task's as_agent does, on a copy of the index that user makes.
enum Git<'a> {
    Mine(&'a str),  // the worktree
    Agent(&'a str), // the task id
}

impl Git<'_> {
    /// git with args (as you, on another index file when one is given); its output, or why it failed.
    fn run(&self, args: &[&str], index: Option<&Path>) -> Result<String, String> {
        let mut cmd = match self {
            Git::Mine(wt) => {
                let mut c = Command::new("git");
                c.arg("-C").arg(wt);
                if let Some(index) = index {
                    c.env("GIT_INDEX_FILE", index);
                }
                c
            }
            Git::Agent(id) => {
                let mut c = Command::new(task_cli());
                c.args(["_git", id]);
                c
            }
        };
        let o = cmd.args(args).stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
        if o.status.success() {
            return Ok(String::from_utf8_lossy(&o.stdout).into_owned());
        }
        let err = String::from_utf8_lossy(&o.stderr).to_string();
        Err(err.trim().lines().last().unwrap_or("git failed").to_string())
    }

    fn text(&self, args: &[&str]) -> String {
        self.run(args, None).unwrap_or_default()
    }
}

/// git as you in the worktree: only where no sandbox is (sandbox() is Off).
fn git(wt: &str, args: &[&str]) -> String {
    Git::Mine(wt).text(args)
}

/// A copy of an index file in the temporary directory, made as a new file: never through a link someone left there.
fn index_copy(index: &Path) -> Option<PathBuf> {
    let mut from = fs::File::open(index).ok()?;
    let nanos = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map_or(0, |d| d.subsec_nanos());
    let copy = std::env::temp_dir().join(format!("task-rs-{}-{nanos}.index", std::process::id()));
    let mut to = fs::OpenOptions::new().write(true).create_new(true).open(&copy).ok()?;
    if std::io::copy(&mut from, &mut to).is_err() {
        let _ = fs::remove_file(&copy);
        return None;
    }
    Some(copy)
}

/// What the agent changed in the task's worktree since it left its base, committed or not. Reads only: unlike
/// bin/task's staged_diff, it never runs `git add`. Under [sandbox], git runs only as the sandbox user, or not at all
/// and the diff comes from the PR.
fn diff_lines(t: &Task) -> Vec<Line<'static>> {
    if t.worktree.is_empty() || !PathBuf::from(&t.worktree).is_dir() {
        return vec![Line::from("no worktree for this task on this machine"), Line::default(),
                    Line::from("task-hub makes one when the task runs here and removes it when the task is Done.").dim()];
    }
    let wt = t.worktree.as_str();
    let (git, user) = match sandbox() {
        Sandbox::Off => (Git::Mine(wt), String::new()),
        Sandbox::User(user) => (Git::Agent(&t.id), user),
        Sandbox::Refuse(why) => return pr_diff_lines(t, &why),
    };
    if !user.is_empty() {
        if let Err(e) = git.run(&["rev-parse", "--git-dir"], None) {
            return vec![Line::from(format!("cannot run git as {user} in {}: {e}", tilde(&PathBuf::from(wt)))).red(),
                        Line::default(),
                        Line::from(format!("[sandbox] mode = user: task-rs runs git there only as {user} (task _git, \
                                            docs/sandbox.md)")).dim()];
        }
    }
    let base = if t.base.is_empty() {
        Some(git.text(&["symbolic-ref", "--short", "refs/remotes/origin/HEAD"]).trim().to_string())
            .filter(|b| !b.is_empty()).unwrap_or_else(|| "origin/main".into())
    } else {
        format!("origin/{}", t.base)
    };
    let fork = Some(git.text(&["merge-base", &base, "HEAD"]).trim().to_string())
        .filter(|f| !f.is_empty()).unwrap_or_else(|| "HEAD".into());
    let short: String = fork.chars().take(7).collect();
    // git diff refreshes the file times in the index and writes it back, under index.lock, where a running agent's
    // own git add or commit could fail: it reads a copy of the index (the index itself when no copy can be made).
    // task _git makes its own copy, as the sandbox user.
    let copy = match git {
        Git::Mine(_) => index_copy(Path::new(git.text(&["rev-parse", "--path-format=absolute", "--git-path", "index"])
                                             .trim())),
        Git::Agent(_) => None,
    };
    let copied = copy.as_deref();
    let read = |args: &[&str]| match copied {
        Some(_) => git.run(args, copied).or_else(|_| git.run(args, None)).unwrap_or_default(),
        None => git.text(args),
    };
    // before the path, so a long worktree path never pushes who ran git off the screen
    let by = if user.is_empty() { String::new() } else { format!(", git run as {user},") };
    let mut lines = vec![Line::from(format!("changes since {base} ({short}){by} in {}", tilde(&PathBuf::from(wt)))).dim()];
    lines.extend(read(&["diff", "--stat", &fork, "--"]).lines().map(|l| Line::from(l.to_string())));
    let untracked = read(&["ls-files", "--others", "--exclude-standard"]);
    let new: Vec<&str> = untracked.lines().filter(|f| !f.starts_with(".task-")).collect();
    lines.extend(new.iter().map(|f| Line::from(format!(" new, not added yet: {f}")).yellow()));
    lines.push(Line::default());
    let diff = read(&["diff", &fork, "--"]);
    if let Some(copy) = copied {
        let _ = fs::remove_file(copy);
    }
    if diff.trim().is_empty() && new.is_empty() {
        lines.push(Line::from("no changes").dim());
    }
    lines.extend(diff.lines().map(diff_line));
    lines
}

/// The task PR's diff from GitHub, where git must not run in the worktree at all ("off after user": the sandbox
/// user's setup may be undone, and what it left there would run as you). gh reads it from the API, outside the
/// worktree. It shows what was pushed, not the worktree's uncommitted work.
fn pr_diff_lines(t: &Task, why: &str) -> Vec<Line<'static>> {
    let mut lines = vec![Line::from("the PR's diff from GitHub: task-rs runs no git in this task's worktree").dim(),
                         Line::from(why.to_string()).dim(), Line::default()];
    let run = read_json(&state(&format!("runs/{}.json", t.id)));
    let branch = Some(text(&run, "branch")).filter(|b| !b.is_empty()).unwrap_or_else(|| format!("task/{}", t.id));
    let mut args = vec!["pr".to_string(), "diff".into()];
    if !t.pr.is_empty() {
        args.push(t.pr.clone());
    } else if !t.repo.is_empty() {
        args.extend([branch, "--repo".into(), t.repo.clone()]);
    } else {
        lines.push(Line::from("no PR and no repo known for this task: nothing to show").yellow());
        return lines;
    }
    args.extend(["--color".into(), "never".into()]);
    let gh = env::var("TASK_GH").unwrap_or_else(|_| "gh".into());
    match Command::new(gh).args(&args).current_dir(env::temp_dir()).stdin(Stdio::null()).output() {
        Ok(o) if o.status.success() => {
            let diff = String::from_utf8_lossy(&o.stdout).to_string();
            if diff.trim().is_empty() {
                lines.push(Line::from("no changes in the PR").dim());
            }
            lines.extend(diff.lines().map(diff_line));
        }
        Ok(o) => {
            let err = String::from_utf8_lossy(if o.stderr.is_empty() { &o.stdout } else { &o.stderr }).to_string();
            lines.push(Line::from(format!("cannot read the PR's diff: {}", err.trim().lines().last().unwrap_or("")))
                .yellow());
        }
        Err(e) => lines.push(Line::from(format!("cannot run gh: {e}")).yellow()),
    }
    lines
}

/// One line of a diff, colored by what it is.
fn diff_line(l: &str) -> Line<'static> {
    let style = if l.starts_with("diff --git") {
        Style::new().yellow().bold()
    } else if l.starts_with("@@") {
        Style::new().cyan()
    } else if l.starts_with("+++") || l.starts_with("---") || l.starts_with("index ") {
        Style::new().dim()
    } else if l.starts_with('+') {
        Style::new().green()
    } else if l.starts_with('-') {
        Style::new().red()
    } else {
        Style::new()
    };
    Line::styled(l.replace('\t', "    "), style)
}

/// Where `g` would open Lazygit: the worktree that task-hub recorded for the task, read again from runs/<id>.json.
struct Target {
    id: String,
    repo: String,
    branch: String,
    worktree: PathBuf,
    running: Option<String>, // the stage of the agent running in it, if one is
}

/// The task's own worktree, or why Lazygit is not opened. Never another checkout: no fallback to the repository.
fn lazygit_target(id: &str) -> Result<Target, String> {
    let run = read_json(&state(&format!("runs/{id}.json")));
    let wt = text(&run, "worktree");
    if wt.is_empty() {
        return Err(format!("no worktree recorded for #{id} on this machine: Lazygit not opened"));
    }
    let worktree = PathBuf::from(&wt);
    if !worktree.is_dir() {
        return Err(format!("the worktree of #{id} is gone ({}): task-hub removes it when the task is Done. \
                            Lazygit not opened", tilde(&worktree)));
    }
    match sandbox() {
        Sandbox::Off => {}
        Sandbox::User(user) => {
            return Err(format!("[sandbox] mode = user: Lazygit would run git as you in #{id}'s worktree, which {user} \
                                controls. Not opened: d shows the diff, with git run as {user}"));
        }
        Sandbox::Refuse(_) => {
            return Err(format!("[sandbox]: task-rs runs no git in #{id}'s worktree (docs/sandbox.md). Lazygit not \
                                opened: d shows the PR's diff"));
        }
    }
    let top = git(&wt, &["rev-parse", "--show-toplevel"]);
    let same = |a: &Path, b: &Path| matches!((a.canonicalize(), b.canonicalize()), (Ok(a), Ok(b)) if a == b);
    if top.trim().is_empty() {
        return Err(format!("{} is not a Git worktree: Lazygit not opened", tilde(&worktree)));
    }
    if !same(Path::new(top.trim()), &worktree) {
        return Err(format!("{} is inside another checkout ({}), not the task's own worktree: Lazygit not opened",
                           tilde(&worktree), tilde(&PathBuf::from(top.trim()))));
    }
    // task-hub makes its worktrees with `git worktree add`: a main checkout (a clone) is never the task's
    let dirs = git(&wt, &["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"]);
    let dirs: Vec<&str> = dirs.lines().collect();
    if dirs.len() != 2 || same(Path::new(dirs[0]), Path::new(dirs[1])) {
        return Err(format!("{} is a main checkout, not a task worktree: Lazygit not opened", tilde(&worktree)));
    }
    let branch = git(&wt, &["rev-parse", "--abbrev-ref", "HEAD"]).trim().to_string();
    let stage = text(&run, "stage");
    let running = alive(id, &run).then(|| if stage.is_empty() { "starting".into() } else { stage });
    Ok(Target { id: id.into(), repo: text(&run, "repo"), branch, worktree, running })
}

/// `lazygit` on PATH, found before the screen is handed over. Only absolute directories: a relative one would be
/// looked up in the worktree, where the agent writes.
fn lazygit_path() -> Option<PathBuf> {
    let name = if cfg!(windows) { "lazygit.exe" } else { "lazygit" };
    std::env::split_paths(&std::env::var_os("PATH")?).filter(|d| d.is_absolute()).map(|d| d.join(name))
        .find(|p| executable(p))
}

#[cfg(unix)]
fn executable(p: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    fs::metadata(p).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}

#[cfg(not(unix))]
fn executable(p: &Path) -> bool {
    p.is_file()
}

/// The confirmation shown before Lazygit opens: which task, where, and what Lazygit can do there.
fn handoff_lines(t: &Target, title: &str) -> Vec<Line<'static>> {
    let field = |k: &str, v: String| Line::from(vec![Span::styled(format!("{k:<9}"), Style::new().dim()), v.into()]);
    let mut lines = vec![
        field("task", format!("#{} {title}", t.id)),
        field("repo", if t.repo.is_empty() { "-".into() } else { t.repo.clone() }),
        field("branch", if t.branch.is_empty() { "-".into() } else { t.branch.clone() }),
        field("worktree", tilde(&t.worktree)),
        Line::default(),
    ];
    if let Some(stage) = &t.running {
        lines.push(Line::from(format!("An agent is running in this worktree ({stage}). Inspect only: staging, committing, \
                                       reset, checkout and rebase can interfere with it.")).bold().yellow());
        lines.push(Line::default());
    }
    lines.extend([
        Line::from("The board stays read only. Lazygit is not: it can stage, commit, reset, check out, rebase and push. \
                    This note does not stop it."),
        Line::default(),
        Line::from("Lazygit lists uncommitted files only; d shows all the task changed since its base.").dim(),
        Line::default(),
        Line::from("Quit Lazygit to come back to the board."),
    ]);
    lines
}

/// An Issue's comments in the reader: the copy read last, and the read from GitHub under way or why it failed.
#[derive(Default)]
struct Comments {
    saved: Value, // {"fetched_at", "total", "comments"}, from GitHub or task-rs's own file; Null: none yet
    reading: Option<Receiver<Result<Value, String>>>,
    error: String,
}

/// A heading the reader's Issue opens and closes, a comment's or a section's in one: its line, the key that keeps it
/// open or closed across reloads, whether it is open, and whether it is a comment's (with a rule above it).
struct Head {
    line: usize,
    key: String,
    open: bool,
    rule: bool,
}

/// The Issue: its Goal from the local copy of the board, then its comments, oldest first, as last read from GitHub.
/// Each comment has a rule and a heading; the newest Report is open, the others are one line until opened (`opened`
/// says which the person opened or closed). An open comment shows its first section and the headings of the others,
/// each opened on its own. `width` is the text's width: rules and tables fit it. Returns the lines, the headings on
/// them, and every section of the open comments with whether it is open (some may be inside a closed one).
fn issue_lines(t: &Task, age: f64, comments: Option<&Comments>, offset: i64, width: usize,
               opened: &HashMap<String, bool>) -> (Vec<Line<'static>>, Vec<Head>, Vec<(String, bool)>) {
    let mut lines = vec![
        Line::from(format!("#{} {}", t.id, t.title)).bold(),
        Line::from(format!("{} (local copy from {} ago)", t.url, ago(age))).dim(),
        Line::default(),
    ];
    let (mut heads, mut folds) = (vec![], vec![]);
    if t.body.trim().is_empty() {
        lines.push(Line::from("no body").dim());
    }
    markdown_lines(&t.body, width, &mut lines);
    let Some(c) = comments else { return (lines, heads, folds) };
    let list = c.saved["comments"].as_array().map_or(&[][..], Vec::as_slice);
    let total = c.saved["total"].as_u64().map_or(list.len(), |n| n as usize);
    let at = c.saved["fetched_at"].as_f64().map(|at| local_at(at, offset, false));
    lines.push(Line::default());
    lines.push(Line::from(if at.is_some() { format!("Comments ({total})") } else { "Comments".into() }).bold().underlined());
    lines.push(match (c.reading.is_some(), c.error.as_str(), at.as_deref()) {
        (true, _, None) => Line::from("reading them from GitHub…").dim(),
        (true, _, Some(at)) => Line::from(format!("reading them from GitHub…; meanwhile the copy read at {at}")).dim(),
        (_, "", Some(at)) => Line::from(format!("read from GitHub at {at}; f reads them again")).dim(),
        (_, e, None) => Line::from(format!("could not read the comments: {e}")).yellow(),
        (_, e, Some(at)) => Line::from(format!("could not read the comments: {e}; the copy read at {at}")).yellow(),
    });
    if at.is_some() && total == 0 {
        lines.push(Line::from("no comments").dim());
    }
    if total > list.len() {
        lines.push(Line::from(format!("{} older comment(s) only on GitHub: b opens the Issue", total - list.len())).dim());
    }
    // task-hub's own comments start with a mark: <!-- task-hub report -->, <!-- task-hub replan -->
    let marked = |body: &str| -> Option<(String, String)> {
        let (kind, rest) = body.trim_start().strip_prefix("<!-- task-hub ")?.split_once("-->")?;
        Some((kind.trim().to_string(), rest.trim_start_matches(['\r', '\n']).to_string()))
    };
    let latest = list.iter().rposition(|c| marked(&text(c, "body")).is_some_and(|(kind, _)| kind == "report"));
    for (i, comment) in list.iter().enumerate() {
        let author = comment["author"]["login"].as_str().unwrap_or("ghost"); // GitHub's name for a deleted account
        let body = text(comment, "body");
        let (kind, body) = marked(&body).unwrap_or_else(|| (String::new(), body.clone()));
        let label = match kind.as_str() {
            "" => "Comment".bold().blue(),
            "report" => "Report".bold().green(),
            k => (k.get(..1).unwrap_or("").to_uppercase() + k.get(1..).unwrap_or("")).bold().yellow(),
        };
        let created = text(comment, "createdAt");
        let key = format!("{created} {author}");
        let open = opened.get(&key).copied().unwrap_or(Some(i) == latest);
        let name = label.content.to_string();
        let mut head = vec![Span::raw(if open { "▾ " } else { "▸ " }), label, Span::raw(" · "), author.to_string().bold(),
                            format!(" · {}", epoch(&created).map_or(String::new(), |at| local_at(at, offset, true))).dim()];
        if !open {
            // one line: the heading, then as much of the start of the body as fits
            let room = width.saturating_sub(Line::from(head.clone()).width() + 2);
            let start = summary(&body, &name);
            if room > 1 && !start.is_empty() {
                head.extend([Span::raw("  "), clip(&start, room).dim()]);
            }
        }
        lines.push(Line::default());
        lines.push(Line::from("─".repeat(width)).dim());
        heads.push(Head { line: lines.len(), key: key.clone(), open, rule: true });
        lines.push(Line::from(head));
        if open {
            lines.push(Line::default());
            section_lines(untitled(&body, &name), &key, width, opened, &mut lines, &mut heads, &mut folds);
        }
    }
    (lines, heads, folds)
}

/// An open comment's text, its sections closed: the text before its first heading, or the first section when there
/// is none, then the other sections' headings. A closed section hides the sections inside it too.
fn section_lines(markdown: &str, key: &str, width: usize, opened: &HashMap<String, bool>, lines: &mut Vec<Line<'static>>,
                 heads: &mut Vec<Head>, folds: &mut Vec<(String, bool)>) {
    let parts = sections(markdown);
    // no text before the first heading: the first section is open, with the sections inside it
    let first = parts.get(1).and_then(|p| p.0.as_ref()).map(|(l, _)| *l).filter(|_| parts[0].1.is_empty());
    let first_end = first.map_or(1, |l| {
        parts.iter().skip(2).position(|p| p.0.as_ref().is_some_and(|(level, _)| *level <= l)).map_or(parts.len(), |e| e + 2)
    });
    let mut hidden: Option<usize> = None; // the level of the closed section the next ones may be inside
    for (n, (head, text)) in parts.iter().enumerate() {
        let Some((level, title)) = head else {
            markdown_lines(text, width, lines);
            continue;
        };
        let skey = format!("{key} §{n}");
        let open = opened.get(&skey).copied().unwrap_or(n < first_end);
        folds.push((skey.clone(), open));
        if hidden.is_some_and(|l| *level > l) {
            continue;
        }
        // a blank row above, but not between the headings of closed sections: they stay one list
        let after_closed = heads.last().is_some_and(|h| !h.rule && !h.open && h.line + 1 == lines.len());
        if !after_closed && lines.last().is_some_and(|l| l.width() > 0) {
            lines.push(Line::default());
        }
        heads.push(Head { line: lines.len(), key: skey, open, rule: false });
        lines.push(heading_line(*level, title, if open { "▾" } else { "▸" }));
        hidden = (!open).then_some(*level);
        if open {
            markdown_lines(text, width, lines);
        }
    }
}

/// Markdown cut at its headings (outside code blocks): the text before the first one, then each heading's level and
/// title with the text up to the next heading. A section runs to the next heading of its level or above, so the
/// later parts of a deeper level are inside it. Blank lines at the end of each text are left out.
fn sections(markdown: &str) -> Vec<(Option<(usize, String)>, String)> {
    let mut parts: Vec<(Option<(usize, String)>, String)> = vec![(None, String::new())];
    let mut code = false;
    for l in markdown.lines() {
        let trimmed = l.trim_start();
        if trimmed.starts_with("```") {
            code = !code;
        }
        match (!code).then(|| heading_of(trimmed)).flatten() {
            Some((level, title)) => parts.push((Some((level, title.to_string())), String::new())),
            None => {
                let text = &mut parts.last_mut().unwrap().1;
                text.push_str(l);
                text.push('\n');
            }
        }
    }
    for (_, text) in &mut parts {
        text.truncate(text.trim_end().len());
    }
    parts
}

/// The start of a comment as plain words, for its line while it is closed; a heading that only repeats its kind
/// ("## Report") is left out.
fn summary(markdown: &str, kind: &str) -> String {
    let mut words = vec![];
    for l in markdown.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with("```") && !l.starts_with("<!--")) {
        if heading(l).is_some_and(|(_, title)| title.eq_ignore_ascii_case(kind)) {
            continue;
        }
        let l = l.trim_start_matches(['#', '>', '|']).trim_start();
        let l = l.strip_prefix("- ").or_else(|| l.strip_prefix("* ")).unwrap_or(l);
        words.push(l.replace("**", "").replace('`', ""));
        if words.iter().map(String::len).sum::<usize>() > 400 {
            break;
        }
    }
    words.join("  ")
}

/// Columns on screen of a text: a wide character (Japanese) takes two.
fn cols(s: &str) -> usize {
    Span::raw(s).width()
}

/// The text cut to `max` columns, with "…" where it was cut.
fn clip(s: &str, max: usize) -> String {
    if cols(s) <= max {
        return s.to_string();
    }
    let (mut out, mut used) = (String::new(), 0);
    let mut buf = [0u8; 4];
    for ch in s.chars() {
        let w = cols(ch.encode_utf8(&mut buf));
        if used + w + 1 > max {
            break;
        }
        out.push(ch);
        used += w;
    }
    out + "…"
}

/// Spans cut to `max` columns ("…" where they were cut), then padded with spaces to `max` when `pad`.
fn clip_spans(spans: Vec<Span<'static>>, max: usize, pad: bool) -> Vec<Span<'static>> {
    let mut out = vec![];
    let mut used = 0;
    let total: usize = spans.iter().map(Span::width).sum();
    for s in spans {
        let w = s.width();
        if total <= max || used + w < max {
            used += w;
            out.push(s);
            continue;
        }
        let cut = clip(&s.content, max - used);
        used += cols(&cut);
        out.push(Span::styled(cut, s.style));
        break;
    }
    if pad && used < max {
        out.push(Span::raw(" ".repeat(max - used)));
    }
    out
}

/// `code`, paths and commands in a line of Markdown: quieter than the text around them (dimmed, never bold or
/// colored), so that they do not compete with headings. In bold text (a heading), the bold text's own style.
fn code_style(style: Style) -> Style {
    if style.add_modifier.contains(Modifier::BOLD) { style } else { style.add_modifier(Modifier::DIM) }
}

/// `**bold**` and `code` in a line of Markdown, over the line's own style.
fn inline_spans(text: &str, style: Style) -> Vec<Span<'static>> {
    let (mut spans, mut plain, mut rest) = (vec![], String::new(), text);
    let flush = |plain: &mut String, spans: &mut Vec<Span<'static>>| {
        if !plain.is_empty() {
            spans.push(Span::styled(std::mem::take(plain), style));
        }
    };
    while let Some(ch) = rest.chars().next() {
        if let Some((code, after)) = rest.strip_prefix('`').and_then(|r| r.split_once('`')) {
            flush(&mut plain, &mut spans);
            spans.push(Span::styled(code.to_string(), code_style(style)));
            rest = after;
        } else if let Some((bold, after)) = rest.strip_prefix("**").and_then(|r| r.split_once("**")).filter(|(b, _)| !b.is_empty()) {
            flush(&mut plain, &mut spans);
            spans.extend(inline_spans(bold, style.add_modifier(Modifier::BOLD)));
            rest = after;
        } else {
            plain.push(ch);
            rest = &rest[ch.len_utf8()..];
        }
    }
    flush(&mut plain, &mut spans);
    spans
}

/// The cells of a Markdown table's row: `| a | b |` -> ["a", "b"].
fn cells(row: &str) -> Vec<&str> {
    let row = row.trim();
    let row = row.strip_prefix('|').unwrap_or(row);
    let row = row.strip_suffix('|').unwrap_or(row);
    row.split('|').map(str::trim).collect()
}

/// A Markdown table with its columns lined up. When it is wider than `width`, the widest columns are cut ("…").
fn table_lines(rows: &[&str], width: usize, lines: &mut Vec<Line<'static>>) {
    let rule = |c: &&str| !c.is_empty() && c.chars().all(|ch| matches!(ch, '-' | ':' | ' '));
    let rows: Vec<Vec<&str>> = rows.iter().map(|r| cells(r)).collect();
    let n = rows.iter().map(Vec::len).max().unwrap_or(0);
    let mut widths = vec![0; n];
    for row in rows.iter().filter(|r| !r.iter().all(rule)) {
        for (w, c) in widths.iter_mut().zip(row) {
            *w = (*w).max(cols(&c.replace("**", "").replace('`', "")));
        }
    }
    let room = width.saturating_sub(3 * n.saturating_sub(1));
    while widths.iter().sum::<usize>() > room {
        let widest = (0..n).max_by_key(|&i| widths[i]).unwrap_or(0);
        if widths[widest] <= 3 {
            break; // too many columns to fit: the rows wrap
        }
        widths[widest] -= 1;
    }
    let header = rows.iter().any(|r| r.iter().all(rule));
    let mut above = true; // the rows above the |---| line are the header
    for row in &rows {
        if row.iter().all(rule) {
            above = false;
            lines.push(Line::from(widths.iter().map(|w| "─".repeat(*w)).collect::<Vec<_>>().join("─┼─")).dim());
            continue;
        }
        let style = if header && above { Style::new().bold() } else { Style::new() };
        let mut spans = vec![];
        for (i, w) in widths.iter().enumerate() {
            if i > 0 {
                spans.push(" │ ".dim());
            }
            spans.extend(clip_spans(inline_spans(row.get(i).copied().unwrap_or(""), style), *w, i + 1 < n));
        }
        lines.push(Line::from(spans));
    }
}

/// A heading as the reader draws it: a colored mark ("■", or "▸" and "▾" for a section that opens and closes), then
/// its title in bold, underlined at level 1. Its `code` stays in its bold.
fn heading_line(level: usize, title: &str, mark: &str) -> Line<'static> {
    let style = if level == 1 { Style::new().bold().underlined() } else { Style::new().bold() };
    let mark_style = if level <= 2 { Style::new().bold().cyan() } else { Style::new().cyan() };
    let mut spans = vec![Span::styled(format!("{mark} "), mark_style)];
    spans.extend(inline_spans(title, style));
    Line::from(spans)
}

/// Markdown drawn for reading: headings in bold with a mark, lists with even indents, `**bold**` and `code`, code
/// blocks in a frame, and tables with their columns lined up within `width`.
fn markdown_lines(markdown: &str, width: usize, lines: &mut Vec<Line<'static>>) {
    let source: Vec<String> = markdown.lines().map(|l| l.replace('\t', "    ")).collect();
    let mut code = false;
    let mut i = 0;
    while i < source.len() {
        let l = &source[i];
        let trimmed = l.trim_start();
        let indent = l.len() - trimmed.len();
        i += 1;
        if let Some(lang) = trimmed.strip_prefix("```") {
            code = !code;
            lines.push(if code { Line::from(format!("┌─ {}", lang.trim())).dim() } else { Line::from("└─").dim() });
        } else if code {
            lines.push(Line::from(vec!["│ ".dim(), Span::raw(l.clone())]));
        } else if trimmed.starts_with('|') {
            let start = i - 1;
            while i < source.len() && source[i].trim_start().starts_with('|') {
                i += 1;
            }
            let rows: Vec<&str> = source[start..i].iter().map(String::as_str).collect();
            table_lines(&rows, width, lines);
        } else if let Some((level, title)) = heading_of(trimmed) {
            if lines.last().is_some_and(|l| l.width() > 0) {
                lines.push(Line::default()); // a blank row above, so that the heading stands apart from the text
            }
            lines.push(heading_line(level, title, "■"));
        } else if let Some((mark, item)) = list_item(trimmed) {
            let mut spans = vec![Span::raw(format!("{}{mark} ", "  ".repeat(indent / 2 + 1)))];
            spans.extend(inline_spans(item, Style::new()));
            lines.push(Line::from(spans));
        } else {
            lines.push(Line::from(inline_spans(l, Style::new())));
        }
    }
}

/// A Markdown heading's level (1 to 6) and title: "## Report" -> (2, "Report").
fn heading(l: &str) -> Option<(usize, &str)> {
    let level = l.len() - l.trim_start_matches('#').len();
    let title = &l[level..];
    ((1..=6).contains(&level) && (title.is_empty() || title.starts_with(' '))).then(|| (level, title.trim()))
}

/// A heading as the reader takes it: a Markdown heading, or a line that is all bold (level 3).
fn heading_of(l: &str) -> Option<(usize, &str)> {
    heading(l).or_else(|| bold_heading(l).map(|t| (3, t)))
}

/// A line that is all bold, used as a heading: "**作ったもの**" -> "作ったもの".
fn bold_heading(l: &str) -> Option<&str> {
    let inner = l.trim_end().strip_prefix("**")?;
    let title = ["**", "**:", "**："].iter().find_map(|end| inner.strip_suffix(end))?;
    (!title.trim().is_empty() && !title.contains("**")).then_some(title)
}

/// A comment's text without the heading it starts with when that only repeats the comment's kind ("## Report"):
/// its own heading says it already.
fn untitled<'a>(markdown: &'a str, kind: &str) -> &'a str {
    let blank_lines = |mut s: &'a str| {
        while let Some((_, rest)) = s.split_once('\n').filter(|(l, _)| l.trim().is_empty()) {
            s = rest;
        }
        s
    };
    let rest = blank_lines(markdown);
    let (first, after) = rest.split_once('\n').unwrap_or((rest, ""));
    match heading(first.trim()) {
        Some((_, title)) if title.eq_ignore_ascii_case(kind) => blank_lines(after),
        _ => markdown,
    }
}

/// A list item's mark as shown, and its text: "- [x] done" -> ("• ☑", "done"), "2. two" -> ("2.", "two").
fn list_item(l: &str) -> Option<(String, &str)> {
    if let Some(item) = l.strip_prefix("- ").or_else(|| l.strip_prefix("* ")).or_else(|| l.strip_prefix("+ ")) {
        for (box_, shown) in [("[ ] ", "• ☐"), ("[x] ", "• ☑"), ("[X] ", "• ☑")] {
            if let Some(rest) = item.strip_prefix(box_) {
                return Some((shown.into(), rest));
            }
        }
        return Some(("•".into(), item));
    }
    let digits = l.len() - l.trim_start_matches(|c: char| c.is_ascii_digit()).len();
    let rest = &l[digits..];
    let item = rest.strip_prefix(". ").or_else(|| rest.strip_prefix(") "))?;
    (digits > 0 && digits < 10).then(|| (format!("{}.", &l[..digits]), item))
}

/// The full-screen reader: one task's Issue, diff or log. It stays on the task it opened on, by id: the arrows scroll
/// it, and a task that leaves the local board stays shown from its last copy, never replaced by another.
struct Reader {
    task: Task, // as last seen on the local board
    gone: bool, // the task is no longer on the local board
    view: View,
    pos: [Pos; 3], // each view's place, kept when switching between them, on reloads and across Lazygit
    lines: Vec<Line<'static>>,
    rows: Option<(u16, Vec<usize>, usize)>, // screen rows of each line at a width, and the widest line
    stale: bool,                            // the lines changed since: rows are of the ones before
    log_path: String,                       // the log file read last
    log_from: u64,                          // where its lines start in it
    log_seen: Option<(u64, Option<SystemTime>)>,
    page: usize,   // the body's height at the last draw
    bottom: usize, // the last top row that still fills the body, at the last draw
    right: usize,  // the last first column (the diff), at the last draw
    size: (u16, u16), // the body's width and height at the last draw
    comments: Option<Comments>, // the Issue's comments; None until the Issue is first shown
    offset: i64,
    age: f64,                       // the local board's age at the last fill
    heads: Vec<Head>,               // the Issue's comment and section headings, in its lines
    folds: Vec<(String, bool)>,     // every section of the open comments, and whether it is open: `a` acts on them
    cursor: Option<usize>,          // the heading on screen that Enter and `o` open or close, as an index in heads
    opened: HashMap<String, bool>,  // comments and sections opened or closed by hand, kept while the reader is open
    issue_width: u16,               // the width the Issue's lines were made for
}

impl Reader {
    fn new(task: Task, view: View, offset: i64) -> Self {
        let log = Pos { follow: true, ..Pos::default() }; // the log opens at its end
        Reader { task, gone: false, view, pos: [Pos::default(), Pos::default(), log], lines: vec![], rows: None, stale: true,
                 log_path: String::new(), log_from: 0, log_seen: None, page: 1, bottom: 0, right: 0, size: (0, 0),
                 comments: None, offset, age: 0.0, heads: vec![], folds: vec![], cursor: None, opened: HashMap::new(),
                 issue_width: TEXT_MAX }
    }

    /// Reads the Issue's comments from GitHub in the background (one call), showing the copy read last meanwhile.
    fn read_comments(&mut self) {
        let c = self.comments.get_or_insert_with(Comments::default);
        if c.reading.is_some() {
            return;
        }
        let (issues, number) = (board_config().2, self.task.num);
        if c.saved.is_null() {
            c.saved = saved_comments(&issues, number);
        }
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let _ = tx.send(fetch_comments(&issues, number));
        });
        (c.reading, c.error) = (Some(rx), String::new());
    }

    /// Takes the comments read from GitHub, or why they could not be, once the read is over. True when it is.
    fn comments_read(&mut self) -> bool {
        let Some(c) = self.comments.as_mut() else { return false };
        let result = match c.reading.as_ref().map(Receiver::try_recv) {
            None | Some(Err(TryRecvError::Empty)) => return false,
            Some(Ok(result)) => result,
            Some(Err(TryRecvError::Disconnected)) => Err("the read stopped".into()),
        };
        match result {
            Ok(saved) => c.saved = saved,
            Err(e) => c.error = e,
        }
        c.reading = None;
        true
    }

    /// Makes the view's lines again from the task as it is now: the local Issue and its comments, the worktree, the
    /// log file. The Issue's comments are read from GitHub the first time it is shown, and only then.
    fn fill(&mut self, age: f64) {
        if self.view == View::Issue && self.comments.is_none() {
            self.read_comments();
        }
        self.age = age;
        self.heads.clear();
        self.folds.clear();
        let t = &self.task;
        self.lines = match self.view {
            View::Issue => {
                let (lines, heads, folds) = issue_lines(t, age, self.comments.as_ref(), self.offset,
                                                        self.issue_width as usize, &self.opened);
                (self.heads, self.folds) = (heads, folds);
                lines
            }
            View::Diff => diff_lines(t),
            View::Log if t.log.is_empty() => vec![Line::from("no run of this task on this machine").dim()],
            View::Log => {
                // another log file than the one read last starts again from its end
                let from = (!self.pos[View::Log as usize].follow && self.log_path == t.log).then_some(self.log_from);
                let (lines, start) = log_lines(&t.log, from);
                if from.is_some_and(|at| at != start) {
                    // it grew past LOG_MAX, or was cut or replaced: what was on screen is not there, go to the end
                    self.pos[View::Log as usize].follow = true;
                }
                (self.log_path, self.log_from, self.log_seen) = (t.log.clone(), start, log_stamp(&t.log));
                lines.into_iter().map(Line::from).collect()
            }
        };
        self.stale = true;
    }

    fn switch(&mut self, view: View, age: f64) {
        if self.view != view {
            self.view = view;
            self.rows = None;
            self.fill(age);
        }
    }

    /// Moves `by` rows. The log follows new output while it is at the bottom, and only then.
    fn scroll(&mut self, by: isize) {
        let (bottom, log) = (self.bottom, self.view == View::Log);
        let p = &mut self.pos[self.view as usize];
        p.top = p.top.saturating_add_signed(by).min(bottom);
        p.follow = log && p.top >= bottom;
    }

    /// The Issue's comment heading under the cursor, if one is on screen.
    fn on_head(&self) -> bool {
        self.view == View::Issue && self.cursor.is_some_and(|i| i < self.heads.len())
    }

    /// Opens or closes the comment or section under the cursor. Nothing above it changes, so it stays where it is on
    /// screen.
    fn toggle(&mut self) {
        let Some(h) = self.cursor.and_then(|i| self.heads.get(i)).filter(|_| self.view == View::Issue) else { return };
        self.opened.insert(h.key.clone(), !h.open);
        self.fill(self.age);
    }

    /// Opens every section of the open comments, or closes them all when all are open. The heading under the cursor
    /// stays where it is on screen; with none on screen, the reader stays as far below the last heading above it,
    /// or goes to that heading when its section closed.
    fn toggle_all(&mut self) {
        if self.view != View::Issue || self.folds.is_empty() {
            return;
        }
        let open = self.folds.iter().any(|(_, o)| !o);
        let top = self.pos[View::Issue as usize].top;
        let row = |rows: &[usize], line: usize| rows.iter().take(line).sum::<usize>() as isize;
        let anchor = self.rows.as_ref().and_then(|(width, rows, _)| {
            let h = self.cursor.and_then(|i| self.heads.get(i))
                .or_else(|| self.heads.iter().rev().find(|h| row(rows, h.line) <= top as isize))?;
            Some((*width, h.key.clone(), h.open, top as isize - row(rows, h.line)))
        });
        for (key, _) in &self.folds {
            self.opened.insert(key.clone(), open);
        }
        self.fill(self.age);
        let Some((width, key, was, below)) = anchor else { return };
        let Some(i) = self.heads.iter().position(|h| h.key == key) else { return };
        let below = if below > 0 && self.heads[i].open != was { 0 } else { below };
        let rows = screen_rows(&self.lines, width, true);
        self.pos[View::Issue as usize].top = (row(&rows, self.heads[i].line) + below).max(0) as usize;
        self.cursor = Some(i);
    }

    /// Moves the cursor to the next (or previous) heading, a comment's or a section's, and scrolls it to the top: a
    /// comment's rule, a section's heading itself. With no cursor, to the first heading below the top row (or the last
    /// one above it).
    fn jump(&mut self, forward: bool) {
        let Some((_, rows, _)) = self.rows.as_ref().filter(|_| self.view == View::Issue) else { return };
        let row = |line: usize| rows.iter().take(line).sum::<usize>();
        let top = self.pos[View::Issue as usize].top;
        let to = match self.cursor.filter(|&i| i < self.heads.len()) {
            Some(i) if forward => (i + 1 < self.heads.len()).then_some(i + 1),
            Some(i) => i.checked_sub(1),
            None if forward => self.heads.iter().position(|h| row(h.line) > top),
            None => self.heads.iter().rposition(|h| row(h.line) < top),
        };
        if let Some(i) = to {
            let h = &self.heads[i];
            self.pos[View::Issue as usize].top = row(if h.rule { h.line.saturating_sub(1) } else { h.line });
            self.cursor = Some(i);
        }
    }

    fn sideways(&mut self, by: isize) {
        let right = self.right;
        let p = &mut self.pos[self.view as usize];
        p.left = p.left.saturating_add_signed(by).min(right);
    }

    fn key(&mut self, code: KeyCode, age: f64) {
        let page = self.page as isize;
        match code {
            KeyCode::Down | KeyCode::Char('j') => self.scroll(1),
            KeyCode::Up | KeyCode::Char('k') => self.scroll(-1),
            KeyCode::PageDown | KeyCode::Char(' ') => self.scroll(page),
            KeyCode::PageUp => self.scroll(-page),
            KeyCode::Home => {
                self.pos[self.view as usize].left = 0;
                self.scroll(isize::MIN);
            }
            KeyCode::End => self.scroll(isize::MAX),
            KeyCode::Right => self.sideways(SIDEWAYS as isize),
            KeyCode::Left => self.sideways(-(SIDEWAYS as isize)),
            KeyCode::Enter if self.on_head() => self.toggle(),
            KeyCode::Enter => self.switch(View::Issue, age),
            KeyCode::Char('n') => self.jump(true),
            KeyCode::Char('p') => self.jump(false),
            KeyCode::Char('a') => self.toggle_all(),
            KeyCode::Char('d') => self.switch(View::Diff, age),
            KeyCode::Char('l') => self.switch(View::Log, age),
            _ => {}
        }
    }

    fn draw(&mut self, f: &mut Frame, head: Rect, body: Rect) {
        // the Issue is at most TEXT_MAX wide; its rules and tables are made for the width it has
        let body = if self.view == View::Issue { Rect { width: body.width.min(TEXT_MAX), ..body } } else { body };
        if self.view == View::Issue && self.issue_width != body.width {
            self.issue_width = body.width;
            self.fill(self.age);
        }
        let (width, height, wrap) = (body.width, body.height as usize, self.view.wraps());
        let p = &mut self.pos[self.view as usize];
        // a new size keeps the reader at the end when it was there, else on the line it showed at the top
        let resized = (width, body.height) != self.size;
        let at_end = resized && self.bottom > 0 && p.top >= self.bottom;
        if self.stale || self.rows.as_ref().map_or(true, |(w, _, _)| *w != width) {
            let rows = screen_rows(&self.lines, width, wrap);
            if p.width != 0 && p.width != width {
                // its rows at the width it was last shown at: kept, or counted again after a switch
                p.top = match &self.rows {
                    Some((w, old, _)) if *w == p.width => same_place(old, &rows, p.top),
                    _ => same_place(&screen_rows(&self.lines, p.width, wrap), &rows, p.top),
                };
            }
            let widest = if wrap { 0 } else { self.lines.iter().map(Line::width).max().unwrap_or(0) };
            (self.rows, self.stale) = (Some((width, rows, widest)), false);
        }
        let Some((_, rows, widest)) = &self.rows else { return };
        let total: usize = rows.iter().sum();
        // kept within the text: it may have shrunk, or the terminal may have changed size
        (self.page, self.bottom) = (height.max(1), total.saturating_sub(height));
        self.right = widest.saturating_sub(width as usize);
        self.size = (width, body.height);
        p.top = if p.follow || at_end { self.bottom } else { p.top.min(self.bottom) };
        p.follow = self.view == View::Log && p.top >= self.bottom; // at the bottom, however it got there
        p.left = p.left.min(self.right);
        p.width = width;
        let p = *p;
        // the cursor stays on its heading while that is on screen, else goes to the first heading on screen
        let shown = |line: usize| (p.top..p.top + height).contains(&rows.iter().take(line).sum::<usize>());
        if !self.cursor.is_some_and(|i| self.heads.get(i).is_some_and(|h| shown(h.line))) {
            self.cursor = self.heads.iter().position(|h| shown(h.line));
        }
        let mark = self.cursor.and_then(|i| self.heads.get(i)).map(|h| h.line);

        let mut right = vec![];
        if self.gone {
            right.push(" no longer on the local board (Done?) ".bold().yellow());
        }
        right.push(match total {
            0 => " empty ".dim(),
            _ => format!(" {}-{} of {} ", p.top + 1, (p.top + height).min(total), total).dim(),
        });
        if self.view == View::Log {
            right.push(if p.follow { " following ".green() } else { " paused, End follows ".yellow() });
        }
        if self.right > 0 {
            right.push(format!(" col {} of {} ", p.left + 1, widest).dim());
        }
        let right = Line::from(right);
        let [left, right_area] = Layout::horizontal([Constraint::Min(0), Constraint::Length(right.width() as u16)])
            .areas(head);
        let title = format!(" #{} {}", self.task.id, self.task.title);
        f.render_widget(Line::from(vec![format!(" {} ", self.view.name()).bold().reversed(), title.bold()]), left);
        f.render_widget(right, right_area);
        draw_rows(f, body, &self.lines, rows, wrap, p.top, p.left, mark);
    }
}

struct App {
    board: Vec<Task>,
    age: f64,
    changed: bool,
    error: String,
    events: Vec<Value>,
    selected: ListState,
    details: usize,         // the details pane's top row
    details_page: usize,    // its height at the last draw
    reader: Option<Reader>, // None: the overview (the board, the details, the events)
    status: String,
    alert: bool, // the status is a Lazygit failure: shown in yellow until the next key
    offset: i64,
    seen: (Option<SystemTime>, Option<SystemTime>, Option<SystemTime>),
    loaded_at: f64,
    fetching: Option<Receiver<Result<(usize, bool), String>>>,
    confirm: Option<(Target, String)>, // `g` asks first: the target and the card's title
    launch: Option<String>,            // the task whose worktree main_loop hands the terminal to Lazygit in
    quit: bool,
}

impl App {
    fn new() -> Self {
        let mut app = App {
            board: vec![], age: 0.0, changed: false, error: String::new(), events: vec![],
            selected: ListState::default(), details: 0, details_page: 1, reader: None,
            status: "read only: GitHub is read only when you press f".into(), alert: false,
            offset: utc_offset(), seen: (None, None, None), loaded_at: 0.0, fetching: None, confirm: None, launch: None,
            quit: false,
        };
        app.reload();
        app
    }

    fn files() -> (Option<SystemTime>, Option<SystemTime>, Option<SystemTime>) {
        (mtime(&state("board-cache.json")), mtime(&state("events.jsonl")), mtime(&state("runs")))
    }

    /// Reads the board, the runs and the events again, keeping the selected card, and the reader's task and place.
    fn reload(&mut self) {
        let keep = self.current().map(|t| t.id.clone());
        // a config broken meanwhile is an error on the status line, as a broken local board is
        match try_board_config().and_then(|(_, _, issues)| Ok((load_local()?, issues))) {
            Ok(((items, age, changed), issues)) => {
                let mut board = tasks(&items, &issues);
                board.sort_by_key(|t| ORDER.iter().position(|s| *s == t.status).unwrap_or(ORDER.len()));
                (self.board, self.age, self.changed, self.error) = (board, age, changed, String::new());
            }
            Err(e) => self.error = e,
        }
        let text_ = fs::read_to_string(state("events.jsonl")).unwrap_or_default();
        let lines: Vec<&str> = text_.lines().collect();
        self.events = lines[lines.len().saturating_sub(300)..].iter()
            .filter_map(|l| serde_json::from_str::<Value>(l).ok()).collect();
        let at = keep.and_then(|id| self.board.iter().position(|t| t.id == id))
            .or(if self.board.is_empty() { None } else { Some(0) });
        self.selected.select(at.map(|i| i.min(self.board.len().saturating_sub(1))));
        self.seen = Self::files();
        self.loaded_at = now();
        if let Some(r) = &mut self.reader {
            match self.board.iter().find(|t| t.id == r.task.id) {
                Some(t) => (r.task, r.gone) = (t.clone(), false),
                None => r.gone = true,
            }
            r.fill(self.age); // made again, from the worktree and the log as they are now
        }
    }

    fn current(&self) -> Option<&Task> {
        self.selected.selected().and_then(|i| self.board.get(i))
    }

    /// The task the keys act on: the reader's, or the selected card.
    fn focused(&self) -> Option<&Task> {
        match &self.reader {
            Some(r) => Some(&r.task),
            None => self.current(),
        }
    }

    /// The newest event of a task, and its newest event that carries a digest.
    fn last_events(&self, id: &str) -> (Option<&Value>, Option<&Value>) {
        let mine = self.events.iter().rev().filter(|e| super::shown(&e["id"]) == id);
        let last = mine.clone().next();
        (last, mine.into_iter().find(|e| e["digest"].is_object()))
    }

    fn tick(&mut self) {
        if let Some(rx) = &self.fetching {
            if let Ok(result) = rx.try_recv() {
                self.status = fetched_line(&result);
                self.fetching = None;
                self.reload();
                return;
            }
        }
        // files changed, or every 15s for the elapsed times and runs that ended
        if Self::files() != self.seen || now() - self.loaded_at >= 15.0 {
            self.reload();
        }
        // the log on screen, as soon as it grows; the Issue's comments, once read
        if let Some(r) = &mut self.reader {
            if r.comments_read() && r.view == View::Issue {
                r.fill(self.age);
            }
            if r.view == View::Log && !r.task.log.is_empty() && log_stamp(&r.task.log) != r.log_seen {
                r.fill(self.age);
            }
        }
    }

    /// Opens the reader on the selected card.
    fn read(&mut self, view: View) {
        let Some(t) = self.current().cloned() else {
            return self.warn("no card selected".into());
        };
        let mut r = Reader::new(t, view, self.offset);
        r.fill(self.age);
        self.reader = Some(r);
    }

    /// Back to the overview, on the reader's card while it is on the board.
    fn close(&mut self) {
        if let Some(r) = self.reader.take() {
            if let Some(i) = self.board.iter().position(|t| t.id == r.task.id) {
                self.selected.select(Some(i));
            }
        }
    }

    /// A failure in the status line, in yellow.
    fn warn(&mut self, message: String) {
        (self.status, self.alert) = (message, true);
    }

    fn key(&mut self, code: KeyCode) {
        self.alert = false;
        if let Some((t, _)) = self.confirm.take() {
            match code {
                KeyCode::Char('g') | KeyCode::Enter => self.launch = Some(t.id),
                _ => self.status = "Lazygit not opened".into(),
            }
            return;
        }
        match code {
            KeyCode::Char('q') => self.quit = true,
            KeyCode::Esc => self.close(),
            KeyCode::Char('b') => {
                let url = self.focused().map(|t| self.pr_of(t).unwrap_or_else(|| t.url.clone())).unwrap_or_default();
                self.status = open_url(&url);
            }
            // on a comment's heading in the reader's Issue, `o` opens or closes it (as Enter does)
            KeyCode::Char('o') if self.reader.as_ref().is_some_and(Reader::on_head) => {
                if let Some(r) = self.reader.as_mut() {
                    r.toggle();
                }
            }
            KeyCode::Char('o') => {
                if let Some(id) = self.focused().map(|t| t.id.clone()) {
                    self.status = match Command::new("task").args(["open", &id]).stdin(Stdio::null()).output() {
                        Ok(o) => String::from_utf8_lossy(&o.stdout).lines().find(|l| !l.trim().is_empty())
                            .unwrap_or("task open: no output").trim().to_string(),
                        Err(e) => format!("cannot run task open: {e}"),
                    };
                }
            }
            KeyCode::Char('g') => match self.focused().map(|t| (t.id.clone(), t.title.clone())) {
                None => self.warn("no card selected: Lazygit not opened".into()),
                Some((id, title)) => match lazygit_target(&id) {
                    Ok(t) => self.confirm = Some((t, title)),
                    Err(e) => self.warn(e),
                },
            },
            KeyCode::Char('f') if self.fetching.is_none() => {
                let (tx, rx) = mpsc::channel();
                thread::spawn(move || {
                    let _ = tx.send(fetch());
                });
                self.fetching = Some(rx);
                self.status = "fetching from GitHub (read only)…".into();
                // in the reader on an Issue, its comments too
                if let Some(r) = self.reader.as_mut().filter(|r| r.view == View::Issue) {
                    r.read_comments();
                    r.fill(self.age);
                }
            }
            // in the reader, the other keys move in it and never change the task
            code if self.reader.is_some() => {
                let age = self.age;
                if let Some(r) = &mut self.reader {
                    r.key(code, age);
                }
            }
            KeyCode::Down | KeyCode::Char('j') => {
                self.selected.select_next();
                self.details = 0;
            }
            KeyCode::Up | KeyCode::Char('k') => {
                self.selected.select_previous();
                self.details = 0;
            }
            KeyCode::PageDown | KeyCode::Char(' ') => self.details = self.details.saturating_add(self.details_page),
            KeyCode::PageUp => self.details = self.details.saturating_sub(self.details_page),
            KeyCode::Enter => self.read(View::Issue),
            KeyCode::Char('d') => self.read(View::Diff),
            KeyCode::Char('l') => self.read(View::Log),
            _ => {}
        }
    }

    /// The wheel scrolls the reader (the terminal reports it only there), not behind the Lazygit confirmation.
    fn mouse(&mut self, kind: MouseEventKind) {
        let Some(r) = self.reader.as_mut().filter(|_| self.confirm.is_none()) else { return };
        match kind {
            MouseEventKind::ScrollDown => r.scroll(WHEEL),
            MouseEventKind::ScrollUp => r.scroll(-WHEEL),
            MouseEventKind::ScrollRight => r.sideways(SIDEWAYS as isize),
            MouseEventKind::ScrollLeft => r.sideways(-(SIDEWAYS as isize)),
            _ => {}
        }
    }

    fn pr_of(&self, t: &Task) -> Option<String> {
        if !t.pr.is_empty() {
            return Some(t.pr.clone());
        }
        let (last, digest) = self.last_events(&t.id);
        [last, digest].into_iter().flatten().map(|e| text(e, "pr")).find(|p| !p.is_empty())
    }

    fn draw(&mut self, f: &mut Frame) {
        let status = if self.error.is_empty() { self.status.clone() } else { format!("error: {}", self.error) };
        let keys = match &self.reader {
            None => KEYS.to_string(),
            Some(r) => {
                let sideways = if r.view == View::Diff { "←→ sideways  " } else { "" };
                let issue = if r.view == View::Issue { "n p comment/section  ⏎ o open/close  a all sections" } else { "⏎ issue" };
                format!("↑↓ jk scroll  {sideways}PgUp/PgDn/Space page  Home/End  {issue}  d diff  l log  g lazygit  \
                         b browser  Esc back  q quit")
            }
        };
        // the keys, then the status; up to 3 lines, so that a long error and its help are not cut off
        let width = (keys.chars().count() + status.chars().count() + 4).max(1);
        let foot_rows = width.div_ceil((f.area().width as usize).saturating_sub(10).max(1)).clamp(1, 3) as u16;
        let [head, body, foot] = Layout::vertical([Constraint::Length(1), Constraint::Min(1), Constraint::Length(foot_rows)])
            .areas(f.area());
        match &mut self.reader {
            Some(r) => r.draw(f, head, body),
            None => self.draw_overview(f, head, body),
        }

        let status = if self.alert { format!("  {status}").yellow() } else { format!("  {status}").dim() };
        let foot_line = Line::from(vec![format!(" {keys} ").reversed(), status]);
        f.render_widget(Paragraph::new(foot_line).wrap(Wrap { trim: false }), foot);

        if let Some((t, title)) = &self.confirm {
            let area = f.area();
            let (w, h) = (area.width.saturating_sub(4).min(90), area.height.saturating_sub(2).min(22));
            let popup = Rect::new(area.x + (area.width - w) / 2, area.y + (area.height - h) / 2, w, h);
            f.render_widget(Clear, popup);
            let block = Block::bordered().title(" Open Lazygit? It can change Git ").border_style(Style::new().yellow())
                .title_bottom(Line::from(" g or ⏎ open Lazygit · any other key cancels ").bold());
            f.render_widget(Paragraph::new(handoff_lines(t, title)).block(block).wrap(Wrap { trim: false }), popup);
        }
    }

    /// The overview, for choosing a task: the board, the selected card's details, and the newest events.
    fn draw_overview(&mut self, f: &mut Frame, head: Rect, body: Rect) {
        // the events give up rows first in a short terminal
        let [body, feed] = Layout::vertical([Constraint::Min(6), Constraint::Length((f.area().height / 4).clamp(3, 9))])
            .areas(body);
        // side by side when wide, the details under the board in a narrow pane
        let [left, right] = if body.width >= 110 {
            Layout::horizontal([Constraint::Percentage(50), Constraint::Percentage(50)]).areas(body)
        } else {
            Layout::vertical([Constraint::Percentage(45), Constraint::Percentage(55)]).areas(body)
        };

        let needs = self.board.iter().filter(|t| ["Backlog", "In review", "Blocked"].contains(&t.status.as_str())).count();
        let running = self.board.iter().filter(|t| t.running).count();
        let mut head_spans = vec![
            " task-rs ".bold().reversed(),
            format!(" needs you {needs}").bold(),
            format!(" · {running} running · {} open · board {} ago", self.board.len(), ago(self.age)).into(),
        ];
        if self.changed {
            head_spans.push(" (changed: f)".yellow());
        }
        f.render_widget(Line::from(head_spans), head);

        self.draw_board(f, left);
        self.draw_details(f, right);
        self.draw_events(f, feed);
    }

    fn draw_board(&mut self, f: &mut Frame, area: Rect) {
        let items: Vec<ListItem> = self.board.iter().map(|t| {
            let mut spans = vec![
                Span::styled(format!("#{:<4}", t.id), Style::new().dim()),
                Span::styled(format!("{:<8} ", tag(t)), Style::new().fg(color(&t.status))),
                Span::raw(t.title.clone()),
            ];
            if !t.waits_for.is_empty() {
                spans.push(Span::styled("  ⏳", Style::new().dim()));
            }
            ListItem::new(Line::from(spans))
        }).collect();
        let list = List::new(items)
            .block(Block::bordered().title(" Board "))
            .highlight_style(Style::new().add_modifier(Modifier::REVERSED))
            .highlight_symbol("▶ ");
        f.render_stateful_widget(list, area, &mut self.selected);
        // today's picture at the bottom of the board, when the cards leave room for it and a blank row above
        let inner = Block::bordered().inner(area);
        let free = (inner.height as usize).saturating_sub(self.board.len()) as u16;
        let art = super::art::today(now(), self.offset);
        let rows = art.rows.len() as u16 / 2 + 1;
        if free > rows && inner.width as usize >= art.line.width().max(art.rows[0].len()) {
            draw_today(f, Rect::new(inner.x, inner.bottom() - rows, inner.width, rows), art);
        }
    }

    fn draw_details(&mut self, f: &mut Frame, area: Rect) {
        let Some(t) = self.current() else {
            f.render_widget(Paragraph::new("no open cards").block(Block::bordered().title(" Details ")), area);
            return;
        };
        let field = |k: &str, v: String| Line::from(vec![Span::styled(format!("{k:<9}"), Style::new().dim()), v.into()]);
        let mut lines = vec![
            Line::from(format!("#{} {}", t.id, t.title)).bold(),
            Line::default(),
            Line::from(vec![Span::styled(format!("{:<9}", "status"), Style::new().dim()),
                            Span::styled(shown_status(t), Style::new().fg(color(&t.status)))]),
            field("repo", t.repo.clone()),
            field("agent", if t.agent.is_empty() { "default".into() } else { t.agent.clone() }),
            field("issue", t.url.clone()),
        ];
        if let Some(pr) = self.pr_of(t) {
            lines.push(field("pr", pr));
        }
        if !t.waits_for.is_empty() {
            lines.push(field("waits for", t.waits_for.clone()));
        }
        let (last, digest) = self.last_events(&t.id);
        if let Some(e) = last {
            lines.push(field("last", format!("{} at {}", text(e, "event"), local_time(&text(e, "time"), self.offset))));
        }
        if let Some(e) = digest {
            lines.push(Line::default());
            lines.push(Line::from(format!("digest of {} at {}", text(e, "event"), local_time(&text(e, "time"), self.offset))).underlined());
            let d = &e["digest"];
            for k in ["verdict", "reason", "check", "decision", "question", "answer", "goal_change"] {
                let v = text(d, k);
                if !v.is_empty() {
                    lines.push(field(k, v));
                }
            }
            for item in d["review"].as_array().into_iter().flatten() {
                lines.push(Line::from(format!("• {}", super::shown(item))));
            }
            let report = text(d, "report");
            if !report.is_empty() {
                lines.push(Line::default());
                lines.extend(report.lines().map(|l| Line::from(l.to_string())));
            }
        }
        let block = Block::bordered().title(" Details ");
        let inner = block.inner(area);
        f.render_widget(block, area);
        // PgUp and PgDn scroll it, kept within the wrapped text
        let rows = screen_rows(&lines, inner.width, true);
        self.details_page = (inner.height as usize).max(1);
        self.details = self.details.min(rows.iter().sum::<usize>().saturating_sub(inner.height as usize));
        draw_rows(f, inner, &lines, &rows, true, self.details, 0, None);
    }

    fn draw_events(&self, f: &mut Frame, area: Rect) {
        let wanted: HashMap<&str, Color> = [("In review", Color::Green), ("Blocked", Color::Red), ("Done", Color::Blue),
                                            ("replan", Color::Magenta), ("slow", Color::Yellow)].into();
        let rows = area.height.saturating_sub(2) as usize;
        let shown: Vec<&Value> = self.events.iter().rev().take(rows).collect();
        let times: Vec<String> = shown.iter().map(|e| local_time(&text(e, "time"), self.offset)).collect();
        let width = times.iter().map(|t| t.len()).max().unwrap_or(5);
        let lines: Vec<Line> = shown.iter().zip(&times).map(|(e, time)| {
            let name = text(e, "event");
            let style = Style::new().fg(*wanted.get(name.as_str()).unwrap_or(&Color::Gray));
            Line::from(vec![
                Span::styled(format!("{time:>width$} "), Style::new().dim()),
                Span::styled(format!("#{:<4}", super::shown(&e["id"])), Style::new().dim()),
                Span::styled(format!("{name:<12} "), style),
                Span::raw(text(e, "title")),
            ])
        }).collect();
        f.render_widget(Paragraph::new(lines).block(Block::bordered().title(" Events ")), area);
    }
}

/// Today's picture with its line under it, in the middle of the area.
fn draw_today(f: &mut Frame, area: Rect, art: &super::art::Art) {
    let mut lines = super::art::lines(art);
    lines.push(Line::from(art.line).bold());
    f.render_widget(Paragraph::new(lines).centered(), area);
}

/// `stty` on the terminal (Unix): its output, or None when it fails.
fn stty(args: &[&str]) -> Option<String> {
    if !cfg!(unix) {
        return None;
    }
    let o = Command::new("stty").args(args).stdin(Stdio::inherit()).stderr(Stdio::null()).output().ok()?;
    o.status.success().then(|| String::from_utf8_lossy(&o.stdout).trim().to_string())
}

/// Lends the terminal to Lazygit in the task's worktree, waits for it, then takes the terminal back and reloads.
/// Checks the worktree again first: the run may have ended, or task watch removed it, since the confirmation.
/// Opening and quitting Lazygit change nothing: no task status, run file, fetch or Git command of task-rs.
fn lazygit(terminal: &mut DefaultTerminal, app: &mut App, id: &str) -> std::io::Result<()> {
    let t = match lazygit_target(id) {
        Ok(t) => t,
        Err(e) => {
            app.warn(e);
            return Ok(());
        }
    };
    let Some(program) = lazygit_path() else {
        app.warn("lazygit is not on PATH: install it (brew install lazygit, see rust/README.md). Nothing opened".into());
        return Ok(());
    };
    let wt = tilde(&t.worktree);
    terminal.show_cursor()?;
    execute!(std::io::stdout(), DisableMouseCapture)?; // the reader's wheel reports: Lazygit asks for its own
    ratatui::try_restore()?; // the normal screen, in cooked mode: Lazygit sets up the terminal its own way
    let mode = stty(&["-g"]); // that mode, put back even if Lazygit dies in raw mode
    println!("task-rs: Lazygit in #{id}, {wt}. Quit Lazygit to return to the board.");
    let result = Command::new(&program).current_dir(&t.worktree).status(); // inherits stdin, stdout and stderr
    // take the terminal back even when Lazygit failed or left it in another state
    match mode.filter(|m| !m.is_empty()) {
        Some(mode) => stty(&[&mode]),
        None => stty(&["sane"]),
    };
    execute!(std::io::stdout(), DisableMouseCapture, DisableBracketedPaste, DisableFocusChange)?;
    if matches!(&result, Ok(s) if !s.success()) {
        // keep what Lazygit printed (a config error, say) on the screen until it is read
        print!("task-rs: Lazygit did not end normally (see above). Press Enter to return to the board.");
        std::io::Write::flush(&mut std::io::stdout())?;
        std::io::stdin().read_line(&mut String::new())?;
    }
    enable_raw_mode()?;
    execute!(std::io::stdout(), EnterAlternateScreen, ClearScreen(ClearType::All))?;
    // a new Terminal draws everything again; terminal.clear() would ask the terminal where its cursor is
    *terminal = Terminal::new(CrosstermBackend::new(std::io::stdout()))?;
    while event::poll(Duration::ZERO)? {
        event::read()?; // keys meant for Lazygit, typed as it ended
    }
    app.reload(); // keeps the selected card by its id, and the reader where it was
    match result {
        Ok(s) if s.success() => app.status = format!("back from Lazygit in #{id}; board reloaded (read only)"),
        Ok(s) => app.warn(match s.code() {
            Some(code) => format!("Lazygit exited with code {code} in #{id} ({wt}); board reloaded"),
            None => format!("Lazygit was stopped by a signal in #{id} ({wt}); board reloaded"),
        }),
        Err(e) => app.warn(format!("cannot start Lazygit ({}) in {wt}: {e}", program.display())),
    }
    Ok(())
}

fn main_loop(terminal: &mut DefaultTerminal) -> std::io::Result<()> {
    let mut app = App::new();
    // the terminal reports the wheel in the reader only: on the board it keeps its own mouse selection
    let mut mouse = false;
    while !app.quit {
        if mouse != app.reader.is_some() {
            mouse = !mouse;
            if mouse {
                execute!(std::io::stdout(), EnableMouseCapture)?;
            } else {
                execute!(std::io::stdout(), DisableMouseCapture)?;
            }
        }
        terminal.draw(|f| app.draw(f))?;
        if event::poll(Duration::from_millis(500))? {
            match event::read()? {
                // Ctrl-D or Ctrl-L is not d or l
                Event::Key(k) if k.kind == KeyEventKind::Press
                    && !k.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) => app.key(k.code),
                Event::Mouse(m) => app.mouse(m.kind),
                _ => {}
            }
        }
        if let Some(id) = app.launch.take() {
            lazygit(terminal, &mut app, &id)?;
            mouse = false; // lazygit() turned the reports off
        }
        app.tick();
    }
    Ok(())
}

pub fn run() {
    board_config(); // a missing config stops here, before the screen is taken over
    if open_in_herdr_pane() {
        return;
    }
    if let Some(why) = no_terminal() {
        fail(why, "run `task-rs tui` in a terminal, or `task-rs list` for plain output", 1);
    }
    let hook = std::panic::take_hook(); // ratatui's hook restores the screen, then this one turns the wheel reports off
    std::panic::set_hook(Box::new(move |info| {
        let _ = execute!(std::io::stdout(), DisableMouseCapture);
        hook(info);
    }));
    let mut terminal = ratatui::try_init().unwrap_or_else(|e| {
        ratatui::restore(); // raw mode may be on already
        fail(&format!("could not set up the terminal: {e}"), "run `task-rs tui` in a terminal, or `task-rs list` for plain output", 1)
    });
    let result = main_loop(&mut terminal);
    ratatui::restore();
    let _ = execute!(std::io::stdout(), DisableMouseCapture); // ratatui does not turn the wheel reports off
    if let Err(e) = result {
        eprintln!("error: {e}");
        std::process::exit(1);
    }
}

/// Why there is no terminal for the TUI, if there is none: a screen to draw on (stdout) and keys to read, from stdin or else
/// /dev/tty as crossterm does. Output on a pane with stdin elsewhere and no controlling terminal (an agent) has no keys.
fn no_terminal() -> Option<&'static str> {
    use std::io::IsTerminal;
    if !std::io::stdout().is_terminal() {
        return Some("the TUI needs a terminal, and stdout is not one");
    }
    if cfg!(unix) && !std::io::stdin().is_terminal() && fs::OpenOptions::new().read(true).write(true).open("/dev/tty").is_err() {
        return Some("the TUI needs a terminal to read keys from, and neither stdin nor /dev/tty is one");
    }
    None
}

/// Started inside herdr but not on a terminal (by an agent, say): open a herdr pane to the right of this one and run
/// the TUI there, instead of failing with no screen. TASK_HERDR=0 turns this off, as for bin/task.
fn open_in_herdr_pane() -> bool {
    let Ok(pane) = env::var("HERDR_PANE_ID") else { return false };
    if env::var("TASK_HERDR").as_deref() == Ok("0") || no_terminal().is_none() {
        return false;
    }
    let herdr = env::var("HERDR_BIN_PATH").unwrap_or_else(|_| "herdr".into());
    let herdr_out = |args: &[&str]| match Command::new(&herdr).args(args).stdin(Stdio::null()).output() {
        Ok(o) if o.status.success() => String::from_utf8_lossy(&o.stdout).into_owned(),
        Ok(o) => fail(&format!("herdr {} failed: {}", args[..2].join(" "), String::from_utf8_lossy(&o.stderr).trim()), "", 1),
        Err(e) => fail(&format!("could not run {herdr}: {e}"), "", 1),
    };
    let cwd = env::current_dir().map(|d| d.to_string_lossy().into_owned()).unwrap_or_default();
    let split = herdr_out(&["pane", "split", "--pane", &pane, "--direction", "right", "--cwd", &cwd, "--focus"]);
    let new = serde_json::from_str::<Value>(&split).ok()
        .and_then(|v| v["result"]["pane"]["pane_id"].as_str().map(String::from))
        .unwrap_or_else(|| fail(&format!("herdr pane split gave no pane id: {}", split.trim()), "", 1));
    // the pane's shell has the herdr server's PATH, not ours: run this same binary by its path
    let exe = env::current_exe().map(|p| p.to_string_lossy().into_owned()).unwrap_or_else(|_| "task-rs".into());
    herdr_out(&["pane", "run", &new, &format!("'{}' tui", exe.replace('\'', "'\\''"))]);
    super::out(&[format!("tui: opened in herdr pane {new}, to the right of {pane}")]);
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::backend::TestBackend;

    fn rows(line: &str, width: usize) -> Vec<String> {
        wrap_line(&Line::from(line.to_string()), width).iter().map(|l| l.to_string()).collect()
    }

    fn task(body: &str) -> Task {
        let s = String::new;
        Task { id: "5".into(), url: "https://github.com/someone/tasks/issues/5".into(), body: body.into(), base: s(),
               worktree: s(), pr: s(), log: s(), started: s(), num: 5, title: "Alpha".into(), updated: s(), status: s(),
               repo: s(), agent: s(), stage: s(), running: false, waits_for: s() }
    }

    /// The Markdown's lines as text, each wrapped at `width`.
    fn markdown_rows(markdown: &str, width: usize) -> Vec<String> {
        let mut lines = vec![];
        markdown_lines(markdown, width, &mut lines);
        lines.iter().flat_map(|l| wrap_line(l, width)).map(|l| l.to_string()).collect()
    }

    #[test]
    fn japanese_fills_each_row_before_it_wraps() {
        let line = "`rust/src/tui.rs` のあと 日本語の長い文がスペースなしで続くので、その手前のスペースで改行されると短い行が残ってしまう";
        let rows = rows(line, 30);
        assert!(rows.len() > 2, "{rows:?}");
        for r in &rows[..rows.len() - 1] {
            assert!(cols(r) >= 29, "a short row before the end: {rows:?}");
        }
        assert!(rows.iter().all(|r| cols(r) <= 30), "{rows:?}");
        assert_eq!(rows.concat().replace(' ', ""), line.replace(' ', ""));
    }

    #[test]
    fn words_wrap_at_spaces_and_only_a_word_wider_than_a_row_is_cut() {
        assert_eq!(rows("alpha beta gamma delta", 11), ["alpha beta", "gamma delta"]);
        assert_eq!(rows("see some/very/long/path/name.rs here", 10), ["see some/v", "ery/long/p", "ath/name.r", "s here"]);
        // between Japanese and a word: a break before the word, never inside it
        assert_eq!(rows("あいうえおかきくけこLINEPoC", 22), ["あいうえおかきくけこ", "LINEPoC"]);
    }

    #[test]
    fn no_row_starts_with_a_comma_a_period_or_a_closing_bracket() {
        assert_eq!(rows("あいうえお。かきく", 10), ["あいうえ", "お。かきく"]);
        assert_eq!(rows("あいうえお、かきく", 10), ["あいうえ", "お、かきく"]);
        assert_eq!(rows("あいう「えお」かきく", 10), ["あいう「え", "お」かきく"]);
        assert_eq!(rows("あいうえ（C フォーム）", 10), ["あいうえ", "（C フォー", "ム）"]);
        for r in rows(&"日本語の文、閉じ括弧」と句点。".repeat(9), 17) {
            assert!(!r.starts_with(|c: char| NO_START.contains(c)), "{r:?}");
        }
    }

    #[test]
    fn list_items_wrap_under_their_text() {
        let long = "箇条書きの続きの行は、本文の開始位置にそろえて字下げされるので、どこまでが一つの項目か分かる";
        let md = format!("- {long}\n  - {long}\n1. {long}\n- [x] {long}");
        let rows = markdown_rows(&md, 40);
        // each item's first row, and the column its text starts at, which the rows after it start at too
        for (mark, text_at) in [("  • 箇", 4), ("    • 箇", 6), ("  1. 箇", 5), ("  • ☑ 箇", 6)] {
            let first = rows.iter().position(|r| r.starts_with(mark)).unwrap_or_else(|| panic!("{mark}: {rows:#?}"));
            let next = &rows[first + 1];
            assert_eq!(next.len() - next.trim_start().len(), text_at, "{mark}: {rows:#?}");
            assert!(!next.trim_start().starts_with(['•', '1']), "{rows:#?}");
            assert!(cols(&rows[first]) >= 39, "{rows:#?}");
        }
    }

    #[test]
    fn headings_stand_apart_with_a_blank_row_above() {
        let mut lines = vec![];
        markdown_lines("text\n## Big\n**作ったもの**\n- item\n**not** a heading", 80, &mut lines);
        let text: Vec<String> = lines.iter().map(|l| l.to_string()).collect();
        assert_eq!(text, ["text", "", "■ Big", "", "■ 作ったもの", "  • item", "not a heading"]);
        for i in [2, 4] {
            let (mark, title) = (lines[i].spans[0].style, lines[i].spans[1].style);
            assert!(mark.fg.is_some(), "{:?}", lines[i]);
            assert!(title.add_modifier.contains(Modifier::BOLD) && title.fg.is_none(), "{:?}", lines[i]);
        }
        assert_eq!(lines[6].spans[0].style.fg, None);
    }

    #[test]
    fn code_and_paths_are_quieter_than_headings() {
        let mut lines = vec![];
        markdown_lines("## Checked `cargo test`\nran `rust/src/tui.rs` and **`bold`**\n```\nmake\n```", 80, &mut lines);
        let span = |line: usize, text: &str| lines[line].spans.iter().find(|s| s.content == text).unwrap().style;
        let (title, code) = (span(0, "Checked "), span(1, "rust/src/tui.rs"));
        assert!(title.add_modifier.contains(Modifier::BOLD) && !title.add_modifier.contains(Modifier::DIM));
        assert!(code.add_modifier.contains(Modifier::DIM) && !code.add_modifier.contains(Modifier::BOLD), "{code:?}");
        assert_eq!(code.fg, None); // no color of its own: not the orange of before
        assert_eq!(span(0, "cargo test"), title); // in a heading, the heading's own look
        assert_eq!(span(1, "bold").add_modifier, Modifier::BOLD);
        assert_eq!(span(3, "make").fg, None);
        assert_eq!(span(1, "ran ").add_modifier, Modifier::empty());
    }

    #[test]
    fn sections_run_to_the_next_heading_of_their_level_and_skip_code() {
        let parts = sections("intro\n\n### A\na\n```\n## not one\n```\n#### A1\n\n**B**\nb\n\n\n");
        let heads: Vec<Option<(usize, String)>> = parts.iter().map(|p| p.0.clone()).collect();
        assert_eq!(heads, [None, Some((3, "A".into())), Some((4, "A1".into())), Some((3, "B".into()))]);
        assert_eq!(parts[0].1, "intro");
        assert_eq!(parts[1].1, "a\n```\n## not one\n```");
        assert_eq!(parts[3].1, "b");
        assert_eq!(sections("")[0], (None, String::new()));
    }

    fn comments(bodies: &[&str]) -> Comments {
        let list: Vec<Value> = bodies.iter().enumerate().map(|(i, b)| serde_json::json!({
            "author": {"login": "jyoka"}, "createdAt": format!("2026-10-1{i}T05:30:00Z"), "body": b})).collect();
        Comments { saved: serde_json::json!({"fetched_at": 0.0, "total": list.len(), "comments": list}), ..Comments::default() }
    }

    #[test]
    fn a_comment_does_not_repeat_its_own_heading() {
        let c = comments(&["<!-- task-hub report -->\n\n## Report\n\n**作ったもの**\n- a file\n\n## Please review\n\n- this"]);
        let (lines, heads, _) = issue_lines(&task("goal"), 0.0, Some(&c), 0, 80, &HashMap::new());
        let text: Vec<String> = lines.iter().map(|l| l.to_string()).collect();
        let head = heads[0].line;
        assert!(text[head].starts_with("▾ Report · jyoka"), "{text:#?}");
        // with no text before its first heading, the first section is open
        assert_eq!(text[head + 1..head + 4], ["", "▾ 作ったもの", "  • a file"]);
        assert!(!text.iter().any(|l| l.ends_with(" Report")), "{text:#?}");
        assert!(text.iter().any(|l| l == "▸ Please review"));
        assert!(!text.iter().any(|l| l.contains("this")), "{text:#?}");
        // the sections inside the first one are open with it, the ones after it closed
        let (mut lines, mut heads, mut folds) = (vec![], vec![], vec![]);
        section_lines("### A\na\n#### A1\nA1-TEXT\n### B\nB-TEXT", "k", 80, &HashMap::new(), &mut lines, &mut heads,
                      &mut folds);
        let text: Vec<String> = lines.iter().map(|l| l.to_string()).collect();
        assert_eq!(text, ["▾ A", "a", "", "▾ A1", "A1-TEXT", "", "▸ B"]);
        assert_eq!(folds.iter().map(|f| f.1).collect::<Vec<_>>(), [true, true, false]);
        // a heading with other words stays
        assert_eq!(untitled("## Blocked\n\nneed a key", "Report"), "## Blocked\n\nneed a key");
        assert_eq!(untitled("\n## report\n\n\nbody", "Report"), "body");
    }

    /// The reader's header and body rows, as text, after a draw: a header row, then the body.
    fn draw(r: &mut Reader, term: &mut Terminal<TestBackend>) -> (String, Vec<String>) {
        let buf = term.draw(|f| {
            let [head, body] = Layout::vertical([Constraint::Length(1), Constraint::Min(1)]).areas(f.area());
            r.draw(f, head, body);
        }).unwrap().buffer.clone();
        let row = |y: u16| {
            let mut s = String::new();
            let mut x = 0;
            while x < buf.area.width {
                let sym = buf[(x, y)].symbol();
                s.push_str(sym);
                x += UnicodeWidthStr::width(sym).max(1) as u16;
            }
            s.trim_end().to_string()
        };
        (row(0), (1..buf.area.height).map(row).collect())
    }

    #[test]
    fn scrolling_and_the_row_count_follow_the_new_wrapping() {
        let long = "日本語の長い文が行の幅いっぱいまで埋まってから折り返されることを、スクロールでも確かめる。".repeat(4);
        let goal = format!("first line\n- {long}\n{long}\nlast line");
        let others: Vec<String> = (1..=3).map(|n| format!("C{n}-BODY")).collect();
        let mut bodies: Vec<&str> = others.iter().map(String::as_str).collect();
        let report = format!("<!-- task-hub report -->\n\n## Report\n\n{long}\n\nREPORT-END");
        bodies.push(&report);
        let (w, h) = (40u16, 11u16); // a body of 10 rows
        let mut r = Reader::new(task(&goal), View::Issue, 0);
        r.issue_width = w;
        r.comments = Some(comments(&bodies));
        let (lines, heads, _) = issue_lines(&r.task, 0.0, r.comments.as_ref(), 0, w as usize, &r.opened);
        (r.lines, r.heads) = (lines, heads);
        let mut term = Terminal::new(TestBackend::new(w, h)).unwrap();
        let (header, body) = draw(&mut r, &mut term);
        let total: usize = r.lines.iter().map(|l| wrap_line(l, w as usize).len()).sum();
        assert!(header.ends_with(&format!(" 1-10 of {total}")), "{header}");
        assert_eq!(body.len(), 10);
        // every row on screen is a row of wrap_line, at the place screen_rows says
        let all: Vec<String> = r.lines.iter().flat_map(|l| wrap_line(l, w as usize)).map(|l| l.to_string().trim_end().to_string()).collect();
        assert_eq!(body, all[..10]);
        for (key, top) in [(KeyCode::Down, 1), (KeyCode::PageDown, 11), (KeyCode::PageUp, 1), (KeyCode::End, total - 10),
                           (KeyCode::Home, 0)] {
            r.key(key, 0.0);
            let (header, body) = draw(&mut r, &mut term);
            assert!(header.ends_with(&format!(" {}-{} of {total}", top + 1, top + 10)), "{key:?}: {header}");
            assert_eq!(body, all[top..top + 10], "{key:?}");
        }
        // n and p bring each comment's rule to the top row, its heading under it
        for (key, who) in [(KeyCode::Char('n'), "10-10 05:30"), (KeyCode::Char('n'), "10-11 05:30"),
                           (KeyCode::Char('p'), "10-10 05:30")] {
            r.key(key, 0.0);
            let (_, body) = draw(&mut r, &mut term);
            assert!(body[0].starts_with("────") && body[1].contains(who), "{key:?}: {body:#?}");
        }
        for _ in 0..3 {
            r.key(KeyCode::Char('n'), 0.0);
        }
        let (_, body) = draw(&mut r, &mut term);
        assert!(body[1].starts_with("▾ Report"), "{body:#?}");
        r.key(KeyCode::End, 0.0);
        let (_, body) = draw(&mut r, &mut term);
        assert_eq!(body[9], "REPORT-END");
    }

    /// The rows on screen are the Issue's rows from `top`, and the header counts them all.
    fn shows(r: &mut Reader, term: &mut Terminal<TestBackend>) -> (usize, Vec<String>) {
        let (header, body) = draw(r, term);
        let width = r.issue_width as usize;
        let all: Vec<String> = r.lines.iter().flat_map(|l| wrap_line(l, width)).map(|l| l.to_string().trim_end().to_string())
            .collect();
        let top = r.pos[View::Issue as usize].top;
        let end = (top + body.len()).min(all.len());
        assert!(header.ends_with(&format!(" {}-{end} of {}", top + 1, all.len())), "{header}");
        assert_eq!(body[..end - top], all[top..end]);
        (top, body)
    }

    #[test]
    fn a_reports_sections_open_and_close_one_by_one_or_all_at_once() {
        let report = "<!-- task-hub report -->\n\n## Report\n\nSUMMARY of the work\n\n**確かめたこと**\n\n- `cargo test` passed\n\n\
                      **やっていないこと**\n\n- NOT-DONE\n\n#### deeper\n\nDEEP-TEXT\n\n## Please review\n\n- REVIEW-ITEM";
        let goal = (1..=30).map(|n| format!("goal line {n}")).collect::<Vec<_>>().join("\n");
        let (w, h) = (60u16, 12u16); // a body of 11 rows
        let mut r = Reader::new(task(&goal), View::Issue, 0);
        r.issue_width = w;
        r.comments = Some(comments(&[report, "LATER 1", "LATER 2", "LATER 3", "LATER 4"]));
        r.fill(0.0);
        let mut term = Terminal::new(TestBackend::new(w, h)).unwrap();
        shows(&mut r, &mut term);
        // n stops at the comment's heading, then at each section's, which goes to the top row
        r.key(KeyCode::Char('n'), 0.0);
        let (_, body) = shows(&mut r, &mut term);
        assert!(body[0].starts_with("────") && body[1].starts_with("▾ Report"), "{body:#?}");
        // the summary and the other sections' headings, one list; what is in them is not shown
        assert_eq!(body[2..8], ["", "SUMMARY of the work", "", "▸ 確かめたこと", "▸ やっていないこと", "▸ Please review"],
                   "{body:#?}");
        for hidden in ["cargo test", "NOT-DONE", "deeper", "REVIEW-ITEM"] {
            assert!(!body.iter().any(|l| l.contains(hidden)), "{hidden}: {body:#?}");
        }
        r.key(KeyCode::Char('n'), 0.0);
        let (top, body) = shows(&mut r, &mut term);
        assert_eq!(body[0], "▸ 確かめたこと");
        // Enter opens it in place, and o (below) opens and closes too
        r.key(KeyCode::Enter, 0.0);
        let (top2, body) = shows(&mut r, &mut term);
        assert_eq!((top2, &body[..4]), (top, &["▾ 確かめたこと".to_string(), "".into(), "  • cargo test passed".into(),
                                              "".into()][..]), "{body:#?}");
        assert_eq!(body[4], "▸ やっていないこと");
        r.key(KeyCode::Char('n'), 0.0);
        let (_, body) = shows(&mut r, &mut term);
        assert_eq!(body[0], "▸ やっていないこと");
        r.toggle(); // o, which App sends here on a heading
        let (_, body) = shows(&mut r, &mut term);
        assert!(body.contains(&"  • NOT-DONE".into()) && body.contains(&"▸ deeper".into()), "{body:#?}");
        assert!(!body.iter().any(|l| l.contains("DEEP-TEXT")), "{body:#?}");
        r.key(KeyCode::Char('p'), 0.0);
        let (_, body) = shows(&mut r, &mut term);
        assert_eq!(body[0], "▾ 確かめたこと");
        r.toggle(); // o, which App sends here on a heading
        let (_, body) = shows(&mut r, &mut term);
        assert_eq!(body[..2], ["▸ 確かめたこと", "▾ やっていないこと"], "{body:#?}");
        // a opens every section, the one inside a closed section too, and keeps the cursor's heading in its row
        r.key(KeyCode::Char('a'), 0.0);
        let (_, body) = shows(&mut r, &mut term);
        assert_eq!(body[0], "▾ 確かめたこと");
        let text: Vec<String> = r.lines.iter().map(|l| l.to_string()).collect();
        for shown in ["  • cargo test passed", "  • NOT-DONE", "▾ deeper", "DEEP-TEXT", "▾ Please review", "  • REVIEW-ITEM"] {
            assert!(text.contains(&shown.to_string()), "{shown}: {text:#?}");
        }
        // and when all are open, closes them all
        r.key(KeyCode::Char('a'), 0.0);
        let (_, body) = shows(&mut r, &mut term);
        assert_eq!(body[0], "▸ 確かめたこと");
        assert!(!body.iter().any(|l| l.contains("REVIEW-ITEM") || l.contains("deeper")), "{body:#?}");
        // closing the comment hides its sections
        for _ in 0..3 {
            r.key(KeyCode::Char('p'), 0.0);
        }
        let (_, body) = shows(&mut r, &mut term);
        assert!(body[1].starts_with("▾ Report"), "{body:#?}");
        r.key(KeyCode::Enter, 0.0);
        let (_, body) = shows(&mut r, &mut term);
        assert!(body[1].starts_with("▸ Report") && !body.iter().any(|l| l.contains("確かめたこと")), "{body:#?}");
        assert!(r.heads.len() == 5 && r.folds.is_empty());
    }
}
