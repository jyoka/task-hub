//! `task-rs tui`: a live view of the local board, the runs on this machine, and the events.
//! Two screens: the board, to choose a task, and the reader, its decision view (decision.rs), Issue, diff or log over
//! the whole terminal. It reads only local files and redraws when they change. GitHub is read only when the user
//! presses `f`, and for the comments of a card opened in the reader and the size of its PR.
//! It changes nothing itself: the reader's actions run the `task` CLI (actions.rs), after a `y`.
//! `g` lends the terminal to Lazygit in the selected task's worktree: Lazygit is not read only, the board is.
//! With `--frames` the same App runs without a terminal, for another program to draw (tui/frames.rs).

use super::actions::{self, next_to_decide, Action, Answer, Ask};
use super::decision::{decides, opens_decision, Decide};
use super::gate::Gate;
use super::markdown::{heading_line, in_table, link_span, markdown_lines, url_of, QUOTE};
use super::text_box::TextBox;
use super::{alive, ago, board_config, children, config_path, epoch, events_text, fail, fetch, fetch_comments, fetched_line,
            load_local, note, now, read_json, saved_comments, shown_status, state, tasks, text, tilde, try_board_config, Task};
use ratatui::crossterm::event::{self, DisableBracketedPaste, DisableFocusChange, DisableMouseCapture, EnableBracketedPaste,
                                EnableMouseCapture, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers,
                                MouseButton, MouseEvent, MouseEventKind};
use ratatui::crossterm::cursor::Show;
use ratatui::crossterm::terminal::{disable_raw_mode, enable_raw_mode, Clear as ClearScreen, ClearType, EnterAlternateScreen,
                                   LeaveAlternateScreen};
use ratatui::crossterm::execute;
use ratatui::layout::{Constraint, Layout, Position, Rect};
use ratatui::style::{Color, Modifier, Style, Stylize};
use ratatui::text::{Line, Span, Text};
use ratatui::widgets::{Block, BorderType, Clear, List, ListItem, ListState, Padding, Paragraph, Wrap};
use ratatui::backend::CrosstermBackend;
use ratatui::{DefaultTerminal, Frame, Terminal};
use serde_json::Value;
use std::collections::HashMap;
use std::io::{Read, Seek, SeekFrom};
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant, SystemTime};
use std::{env, fs, thread};
use unicode_width::UnicodeWidthStr;

mod frames;
mod signals;

/// Columns in the order a person acts on them: what needs you first.
const ORDER: [&str; 7] = ["In review", "Blocked", "In progress", "Ready", "wait for merge", "Backlog", "Done"];
const KEYS: &str = "↑↓ jk task  ⏎ issue  d diff  l log  PgUp/PgDn details  b browser  o open  g lazygit  f fetch  q quit";
const LOG_TAIL: u64 = 1 << 20; // the log's last 1 MB, when the reader opens it and while it follows new output
const LOG_MAX: u64 = 4 << 20; // the most it grows to while the reader stays on older output
const LAZYGIT_GRACE: Duration = Duration::from_millis(500); // to end by itself when task-rs has to
const EXCERPT: usize = 4; // the most rows of the text the question shows
const WHEEL: isize = 3; // rows per notch of the mouse wheel
const SIDEWAYS: usize = 8; // columns per ← or → in the diff
const TEXT_MAX: u16 = 100; // the Issue's widest rows, so that its lines stay easy to read in a wide terminal

pub(super) fn color(status: &str) -> Color {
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
pub(super) fn local_at(at: f64, offset: i64, year: bool) -> String {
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
    // no stdin: with --frames it is where the keys come from
    match cmd.arg(url).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn() {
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
    Decide,
}

impl View {
    fn name(self) -> &'static str {
        match self {
            View::Issue => "Issue",
            View::Diff => "Diff",
            View::Log => "Log",
            View::Decide => "Decide",
        }
    }

    /// Made of the Issue's comments, in lines at most TEXT_MAX wide.
    fn has_comments(self) -> bool {
        matches!(self, View::Issue | View::Decide)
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
    let mark = ["• ☐ ", "• ☑ ", "• ", "◦ ☐ ", "◦ ☑ ", "◦ ", QUOTE, "■ ", "▸ ", "▾ "].iter()
        .find(|m| item.starts_with(**m)).map(|m| cols(m))
        .or_else(|| (digits > 0 && item[digits..].starts_with(". ")).then_some(digits + 2));
    text.len() - item.len() + mark.unwrap_or(0)
}

/// A line cut into rows of at most `width` columns, for reading. Wide (Japanese) characters can end a row anywhere,
/// words of letters and digits only at a space, unless one is wider than a row. No row starts with "、", "。" or a
/// closing bracket. The rows after the first start under the text: past the line's indent and list mark. A quote's
/// bar is on every row.
pub(super) fn wrap_line(line: &Line<'static>, width: usize) -> Vec<Line<'static>> {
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
            let bar = line.spans.first().filter(|s| s.content == QUOTE).cloned();
            spans.insert(0, bar.unwrap_or_else(|| Span::raw(" ".repeat(indent))));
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

/// The rows of each line, those of a table together: as many numbers at every width.
fn table_as_one(lines: &[Line], rows: &[usize]) -> Vec<usize> {
    let mut out: Vec<usize> = vec![];
    for (i, n) in rows.iter().enumerate() {
        match out.last_mut() {
            Some(last) if i > 0 && in_table(&lines[i]) && in_table(&lines[i - 1]) => *last += n,
            _ => out.push(*n),
        }
    }
    out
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

/// A key and what it does ("⏎ o open/close"), the key in color.
fn key_item(item: &str) -> Line<'static> {
    let is_key = |w: &str| w.chars().count() == 1 || w == "jk" || !w.is_ascii()
        || ["Ctrl-", "PgUp", "Home", "End", "Esc"].iter().any(|k| w.starts_with(k));
    let words: Vec<&str> = item.split(' ').collect();
    let (keys, does) = words.split_at(words.iter().take_while(|w| is_key(w)).count());
    let mut spans = vec![keys.join(" ").cyan().bold()];
    if !does.is_empty() {
        spans.push(format!(" {}", does.join(" ")).dim());
    }
    Line::from(spans)
}

/// The bottom rows, at most 3 so that the text above keeps its place: the keys, never broken inside one, then the
/// status, cut to the room they leave. A long error and its help are not cut: the keys make room for them.
fn foot_lines(keys: &str, status: &str, alert: bool, width: usize) -> Vec<Line<'static>> {
    let room = width.saturating_sub(1).max(1);
    let add = |rows: &mut Vec<Line<'static>>, item: Line<'static>| match rows.last_mut() {
        Some(row) if row.width() + 2 + item.width() <= room => {
            row.spans.push(Span::raw("  "));
            row.spans.extend(item.spans);
        }
        _ => rows.extend(wrap_line(&item, room)),
    };
    let mut rows = vec![];
    for item in keys.split("  ") {
        add(&mut rows, key_item(item));
    }
    if alert {
        let status = Line::from(status.to_string().yellow());
        rows.truncate(3 - wrap_line(&status, room).len().min(3));
        add(&mut rows, status);
    } else {
        rows.truncate(3);
        let left = room.saturating_sub(rows.last().map_or(0, Line::width) + 2);
        if rows.len() < 3 || left >= 10 {
            let status = clip(status, if rows.len() < 3 { room } else { left });
            add(&mut rows, Line::from(status.dim()));
        }
    }
    rows.truncate(3);
    rows.iter_mut().for_each(|row| row.spans.insert(0, Span::raw(" ")));
    rows
}

fn git(wt: &str, args: &[&str]) -> String {
    git_with(wt, args, None).unwrap_or_default()
}

/// git in the worktree, on another index file when one is given; None when it fails.
fn git_with(wt: &str, args: &[&str], index: Option<&Path>) -> Option<String> {
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(wt).args(args).stdin(Stdio::null());
    if let Some(index) = index {
        cmd.env("GIT_INDEX_FILE", index);
    }
    children::output(&mut cmd).ok().filter(|o| o.status.success()).map(|o| String::from_utf8_lossy(&o.stdout).into_owned())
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
/// bin/task's staged_diff, it never runs `git add`.
fn diff_lines(t: &Task) -> Vec<Line<'static>> {
    if t.worktree.is_empty() || !PathBuf::from(&t.worktree).is_dir() {
        return vec![Line::from("no worktree for this task on this machine"), Line::default(),
                    Line::from("task-hub makes one when the task runs here and removes it when the task is Done.").dim()];
    }
    let wt = t.worktree.as_str();
    let base = if t.base.is_empty() {
        Some(git(wt, &["symbolic-ref", "--short", "refs/remotes/origin/HEAD"]).trim().to_string())
            .filter(|b| !b.is_empty()).unwrap_or_else(|| "origin/main".into())
    } else {
        format!("origin/{}", t.base)
    };
    let fork = Some(git(wt, &["merge-base", &base, "HEAD"]).trim().to_string())
        .filter(|f| !f.is_empty()).unwrap_or_else(|| "HEAD".into());
    let short: String = fork.chars().take(7).collect();
    // git diff refreshes the file times in the index and writes it back, under index.lock, where a running agent's
    // own git add or commit could fail: it reads a copy of the index (the index itself when no copy can be made)
    let index = git(wt, &["rev-parse", "--path-format=absolute", "--git-path", "index"]);
    let copy = index_copy(Path::new(index.trim()));
    let copied = copy.as_deref();
    let read = |args: &[&str]| git_with(wt, args, copied).or_else(|| git_with(wt, args, None)).unwrap_or_default();
    let mut lines = vec![Line::from(format!("changes since {base} ({short}) in {}", tilde(&PathBuf::from(wt)))).dim()];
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
    for l in diff.lines() {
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
        lines.push(Line::styled(l.replace('\t', "    "), style));
    }
    lines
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
    let field = |k: &str, v: String| Line::from(vec![Span::styled(format!("{k:<10}"), Style::new().dim()), v.into()]);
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
pub(super) struct Comments {
    pub(super) saved: Value, // {"fetched_at", "total", "comments"}, from GitHub or task-rs's own file; Null: none yet
    pub(super) reading: Option<Receiver<Result<Value, String>>>,
    pub(super) error: String,
}

/// Where the comments shown came from, or why there are none, and whether that is a failure.
pub(super) fn comments_note(c: &Comments, offset: i64) -> (String, bool) {
    let at = c.saved["fetched_at"].as_f64().map(|at| local_at(at, offset, false));
    match (c.reading.is_some(), c.error.as_str(), at) {
        (true, _, None) => ("reading them from GitHub…".into(), false),
        (true, _, Some(at)) => (format!("reading them from GitHub…; meanwhile the copy read at {at}"), false),
        (_, "", Some(at)) => (format!("read from GitHub at {at}; f reads them again"), false),
        (_, e, None) => (format!("could not read the comments: {e}"), true),
        (_, e, Some(at)) => (format!("could not read the comments: {e}; the copy read at {at}"), true),
    }
}

/// A heading the reader's Issue opens and closes, a comment's or a section's in one: its line, the key that keeps it
/// open or closed across reloads, whether it is open, and whether it is a comment's (with a rule above it).
struct Head {
    line: usize,
    key: String,
    open: bool,
    rule: bool,
}

/// What a left click in the reader acts on. The actions (approve, send back, note) are not among them: only their
/// keys and `y` run them.
#[derive(Clone, Debug, PartialEq)]
pub(super) enum Spot {
    Head(String),  // a heading of the Issue, by its key: opened or closed
    Stop(Rc<str>), // an item or a folded section of the decision view, by its key: ticked, or opened or closed
    Pr,            // the PR's URL in the decision view: opened in the browser
    Link(String),  // a link in the text, by its URL: opened in the browser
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
        Line::from(vec![link_span(&t.url), format!(" (local copy from {} ago)", ago(age)).dim()]),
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
    let read = c.saved["fetched_at"].is_f64();
    lines.push(Line::default());
    lines.push(Line::from(if read { format!("Comments ({total})") } else { "Comments".into() }).bold().underlined());
    let (note, failed) = comments_note(c, offset);
    lines.push(if failed { Line::from(note).yellow() } else { Line::from(note).dim() });
    if read && total == 0 {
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
pub(super) fn cols(s: &str) -> usize {
    Span::raw(s).width()
}

/// The text cut to `max` columns, with "…" where it was cut.
pub(super) fn clip(s: &str, max: usize) -> String {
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
pub(super) fn clip_spans(spans: Vec<Span<'static>>, max: usize, pad: bool) -> Vec<Span<'static>> {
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

/// The full-screen reader: one task's decision view, Issue, diff or log.
/// It stays on the task it opened on, by id: the arrows scroll
/// it, and a task that leaves the local board stays shown from its last copy, never replaced by another.
struct Reader {
    task: Task, // as last seen on the local board
    gone: bool, // the task is no longer on the local board
    view: View,
    pos: [Pos; 4], // each view's place, kept when switching between them, on reloads and across Lazygit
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
    spots: Vec<(Rect, Spot)>, // where the last draw put what a click acts on; empty once the lines are made again
    comments: Option<Comments>, // the Issue's comments; None until the Issue or the decision view is first shown
    offset: i64,
    age: f64,                       // the local board's age at the last fill
    heads: Vec<Head>,               // the Issue's comment and section headings, in its lines
    folds: Vec<(String, bool)>,     // every section of the open comments, and whether it is open: `a` acts on them
    cursor: Option<usize>,          // the heading on screen that Enter and `o` open or close, as an index in heads
    opened: HashMap<String, bool>,  // comments and sections opened or closed by hand, kept while the reader is open
    issue_width: u16,               // the width the Issue's or the decision view's lines were made for
    decide: Decide,                 // the decision view's PR size, ticks, cursor and place
    decided: bool,                  // the decision view was shown: Esc goes back to it from the other views
    problem: Option<String>,        // for the status line
}

impl Reader {
    fn new(task: Task, view: View, offset: i64) -> Self {
        let log = Pos { follow: true, ..Pos::default() }; // the log opens at its end
        Reader { task, gone: false, view, pos: [Pos::default(), Pos::default(), log, Pos::default()],
                 lines: vec![], rows: None, stale: true, log_path: String::new(), log_from: 0, log_seen: None, page: 1, bottom: 0, right: 0, size: (0, 0),
                 spots: vec![], comments: None, offset, age: 0.0, heads: vec![], folds: vec![], cursor: None,
                 opened: HashMap::new(),
                 issue_width: TEXT_MAX, decide: Decide::default(), decided: false, problem: None }
    }

    /// Reads the Issue's comments from GitHub in the background (one call), showing the copy read last meanwhile.
    fn read_comments(&mut self) {
        let c = self.comments.get_or_insert_with(Comments::default);
        if c.reading.is_some() {
            return;
        }
        // an Err, not an end (board_config): that would leave the terminal in raw mode
        let issues = match try_board_config() {
            Ok((_, _, issues)) => issues,
            Err(e) => return c.error = e,
        };
        self.decide.issues = issues.clone();
        let number = self.task.num;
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
    /// log file. The Issue's comments are read from GitHub the first time it or the decision view is shown, and only then.
    fn fill(&mut self, age: f64) {
        if self.view.has_comments() && self.comments.is_none() {
            self.read_comments();
        }
        self.decide.leave(self.pos[View::Decide as usize].top);
        self.age = age;
        self.heads.clear();
        self.folds.clear();
        self.spots.clear();
        let t = &self.task;
        self.lines = match self.view {
            View::Issue => {
                let (lines, heads, folds) = issue_lines(t, age, self.comments.as_ref(), self.offset,
                                                        self.issue_width as usize, &self.opened);
                (self.heads, self.folds) = (heads, folds);
                lines
            }
            View::Decide => {
                self.decided = true;
                let lines = self.decide.lines(t, self.comments.as_ref(), self.offset, self.issue_width as usize);
                if let Some(top) = self.decide.back() {
                    self.pos[View::Decide as usize].top = top;
                }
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

    /// Enter and `o` have something to open or close: the cursor is on a heading of the Issue, or on a folded
    /// section of the decision view.
    fn on_head(&self) -> bool {
        match self.view {
            View::Issue => self.cursor.is_some_and(|i| i < self.heads.len()),
            View::Decide => self.decide.on_fold(),
            _ => false,
        }
    }

    /// Why the action does not apply to the card, now or since it left the board; None when it does.
    fn refusal(&self, action: Action) -> Option<String> {
        if self.gone && action != Action::Note {
            return Some("is no longer on the local board".into());
        }
        action.refusal(&self.task.status, self.decide.pr().is_some())
    }

    /// Where Enter goes, on the board and from the diff or the log.
    fn first_view(task: &Task) -> View {
        if opens_decision(&task.status) { View::Decide } else { View::Issue }
    }

    /// Ticks or unticks the checklist item under the cursor.
    fn tick(&mut self) {
        if self.view != View::Decide {
            return;
        }
        if let Some(saved) = self.decide.tick(&self.task.id) {
            self.problem = saved.err();
            self.fill(self.age);
        }
    }

    /// Opens or closes the comment or section under the cursor. Nothing above it changes, so it stays where it is on
    /// screen.
    fn toggle(&mut self) {
        if self.view == View::Decide {
            self.decide.toggle();
            return self.fill(self.age);
        }
        let Some(h) = self.cursor.and_then(|i| self.heads.get(i)).filter(|_| self.view == View::Issue) else { return };
        self.opened.insert(h.key.clone(), !h.open);
        self.fill(self.age);
    }

    /// A left click at this cell of the screen. A heading gets the cursor and opens or closes, an item gets it and is
    /// ticked or unticked; on the PR's URL, returns it for the browser. Anywhere else, nothing.
    fn click(&mut self, at: Position) -> Option<String> {
        match self.spots.iter().find(|(area, _)| area.contains(at))?.1.clone() {
            Spot::Head(key) => {
                self.cursor = self.heads.iter().position(|h| h.key == key);
                self.toggle();
            }
            Spot::Stop(key) => if self.decide.point(&key) {
                if self.decide.on_fold() { self.toggle() } else { self.tick() }
            },
            Spot::Pr => return self.decide.pr(),
            Spot::Link(url) => return Some(url),
        }
        None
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
        if self.view == View::Decide {
            let top = &mut self.pos[View::Decide as usize].top;
            *top = self.decide.jump(forward, *top, self.page);
            return;
        }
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
            KeyCode::Enter if self.view.has_comments() => {}
            KeyCode::Enter => self.switch(Self::first_view(&self.task), age),
            KeyCode::Char('i') => self.switch(View::Issue, age),
            KeyCode::Char('x') => self.tick(),
            KeyCode::Char('n') => self.jump(true),
            KeyCode::Char('p') => self.jump(false),
            KeyCode::Char('a') => self.toggle_all(),
            KeyCode::Char('d') => self.switch(View::Diff, age),
            KeyCode::Char('l') => self.switch(View::Log, age),
            _ => {}
        }
    }

    fn draw(&mut self, f: &mut Frame, head: Rect, body: Rect) {
        // the Issue and the decision view are at most TEXT_MAX wide; their rules and tables are made for that width
        let body = if self.view.has_comments() { Rect { width: body.width.min(TEXT_MAX), ..body } } else { body };
        // a new size keeps the reader at the end when it was there, else on the line it showed at the top
        let resized = (body.width, body.height) != self.size;
        let at_end = resized && self.bottom > 0 && self.pos[self.view as usize].top >= self.bottom;
        if self.view.has_comments() && self.issue_width != body.width {
            self.issue_width = body.width;
            self.fill(self.age);
        }
        let (width, height, wrap) = (body.width, body.height as usize, self.view.wraps());
        let p = &mut self.pos[self.view as usize];
        if self.stale || self.rows.as_ref().map_or(true, |(w, _, _)| *w != width) {
            let rows = screen_rows(&self.lines, width, wrap);
            if p.width != 0 && p.width != width && self.view != View::Decide { // it keeps its place itself: fill()
                // its rows at the width it was last shown at: kept, or counted again after a switch
                p.top = match &self.rows {
                    _ if self.view == View::Issue => { // its lines are made for a width: made again for the old one
                        let (old, _, _) = issue_lines(&self.task, self.age, self.comments.as_ref(), self.offset,
                                                      p.width as usize, &self.opened);
                        same_place(&table_as_one(&old, &screen_rows(&old, p.width, wrap)), &table_as_one(&self.lines, &rows), p.top)
                    }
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
        // where each thing to click is on the screen now: the part of its rows and columns inside the body
        let spot = |row: usize, columns: Range<usize>, spot: &Spot| {
            let y = row.checked_sub(p.top).filter(|y| *y < height)?;
            let area = Rect::new(body.x + columns.start as u16, body.y + y as u16, columns.len() as u16, 1);
            Some((area.intersection(body), spot.clone()))
        };
        self.spots = if self.view == View::Decide {
            self.decide.spots.iter().filter_map(|(row, columns, s)| spot(*row, columns.clone(), s)).collect()
        } else {
            self.heads.iter().flat_map(|h| {
                let first: usize = rows.iter().take(h.line).sum();
                (first..first + rows[h.line]).filter_map(|row| spot(row, 0..width as usize, &Spot::Head(h.key.clone())))
                    .collect::<Vec<_>>()
            }).collect()
        };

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
        let title = format!(" #{} {}", self.task.id, self.task.title);
        if let Some(c) = self.comments.as_ref().filter(|_| self.view == View::Decide) {
            // in the room the title leaves, or half the row; a failure is said in full in the text
            let (note, failed) = comments_note(c, self.offset);
            let taken = self.view.name().len() + 4 + right.iter().map(Span::width).sum::<usize>();
            let room = (head.width as usize).saturating_sub(taken + cols(&title).min(head.width as usize / 2));
            let note = clip(if failed { "could not read the comments" } else { &note }, room);
            if room >= 20 {
                right.insert(0, if failed { format!(" {note} ").yellow() } else { format!(" {note} ").dim() });
            }
        }
        let right = Line::from(right);
        let [left, right_area] = Layout::horizontal([Constraint::Min(0), Constraint::Length(right.width() as u16)])
            .areas(head);
        let name = format!(" {} ", self.view.name()).bold().reversed();
        f.render_widget(right, right_area);
        if self.view == View::Decide {
            f.render_widget(Line::from(vec![name.clone(), clip(&title, left.width as usize - name.width().min(left.width as usize))
                .bold().cyan()]), left);
            self.decide.look(p.top, height);
            f.render_widget(Paragraph::new(self.decide.rows(&self.lines, p.top, height)), body);
            self.find_links(f, body);
            return;
        }
        f.render_widget(Line::from(vec![name, title.bold()]), left);
        draw_rows(f, body, &self.lines, rows, wrap, p.top, p.left, mark);
        self.find_links(f, body);
    }

    /// Notes where the links are on the screen just drawn, before what else a click there acts on.
    fn find_links(&mut self, f: &mut Frame, body: Rect) {
        let buf = f.buffer_mut();
        let mut links = vec![];
        for at in body.intersection(buf.area).positions() {
            let cell = &mut buf[at];
            if let Some(url) = url_of(cell.underline_color) {
                links.push((Rect::new(at.x, at.y, cols(cell.symbol()).max(1) as u16, 1), Spot::Link(url)));
            }
            cell.underline_color = Color::Reset; // it was only the link's number
        }
        self.spots.splice(0..0, links);
    }
}

/// The action under way: one at a time.
struct Running {
    action: Action,
    id: String,
    status: String, // the card's when it was decided
    since: Instant,
    text: String, // what it sends: the card's box is emptied when it worked
    done: Receiver<Result<String, Vec<String>>>,
}

impl Running {
    fn wait(&self) -> String {
        format!("wait: {} is still running", self.action.command(&self.id))
    }

    fn line(&self) -> Span<'static> {
        format!("running: {} ({}s)", self.action.command(&self.id), self.since.elapsed().as_secs()).yellow()
    }
}

/// What the last action came to, in green or red.
struct Notice {
    lines: Vec<String>,
    ok: bool,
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
    seen: [Option<SystemTime>; 5],
    gate: Gate, // autopilot and the pre-start check, for the details
    loaded_at: f64,
    fetching: Option<Receiver<Result<(usize, bool), String>>>,
    after_action: bool, // that fetch follows an action: only its failure is said
    again: bool,        // an action ended during a fetch, which may have missed it: fetch once more
    ask: Option<Ask>,   // an action asks first
    running: Option<Running>,
    notice: Option<Notice>,
    decided: HashMap<String, String>, // cards decided here and their status then: not offered while the copy still has it
    drafts: HashMap<String, TextBox>, // each card's comment box, in memory only
    writing: bool,     // the keys go to the box of the reader's card
    quit_asked: bool,  // the last key was a `q` refused for a text not sent: another one quits
    confirm: Option<(Target, String, Instant)>, // `g` asks first: the target, the card's title, and since when
    launch: Option<String>,            // the task whose worktree main_loop hands the terminal to Lazygit in
    quit: bool,
}

impl App {
    fn new() -> Self {
        let mut app = App {
            board: vec![], age: 0.0, changed: false, error: String::new(), events: vec![],
            selected: ListState::default(), details: 0, details_page: 1, reader: None,
            status: "GitHub is read only when you press f".into(), alert: false,
            offset: utc_offset(), seen: [None; 5], gate: Gate::load(), loaded_at: 0.0, fetching: None,
            after_action: false, again: false, ask: None, running: None, notice: None, decided: HashMap::new(),
            drafts: HashMap::new(), writing: false, quit_asked: false, confirm: None, launch: None, quit: false,
        };
        app.reload();
        app
    }

    fn files() -> [Option<SystemTime>; 5] {
        [mtime(&state("board-cache.json")), mtime(&state("events.jsonl")), mtime(&state("runs")),
         mtime(&state("readiness.json")), mtime(&config_path())]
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
        let board = &self.board;
        self.decided.retain(|id, status| board.iter().any(|t| t.id == *id && t.status == *status));
        self.gate = Gate::load();
        let text_ = events_text();
        let lines: Vec<&str> = text_.lines().collect();
        self.events = lines[lines.len().saturating_sub(300)..].iter()
            .filter_map(|l| serde_json::from_str::<Value>(l).ok()).collect();
        let at = keep.and_then(|id| self.board.iter().position(|t| t.id == id))
            .or(if self.board.is_empty() { None } else { Some(0) });
        self.selected.select(at.map(|i| i.min(self.board.len().saturating_sub(1))));
        self.seen = Self::files();
        self.loaded_at = now();
        if let Some(mut r) = self.reader.take() {
            match self.board.iter().find(|t| t.id == r.task.id) {
                Some(t) => (r.task, r.gone) = (t.clone(), false),
                None => r.gone = true,
            }
            self.tell(&mut r);
            r.fill(self.age); // made again, from the worktree and the log as they are now
            self.reader = Some(r);
        }
    }

    /// The card waits for a decision, as far as the local copy knows: one decided here waits for no other.
    fn waits(&self, t: &Task) -> bool {
        decides(&t.status) && self.decided.get(&t.id) != Some(&t.status)
    }

    /// What the decision view shows of the rest of the board: how many other cards wait, and the PR of the run here.
    fn tell(&self, r: &mut Reader) {
        r.decide.left = self.board.iter().filter(|t| self.waits(t) && t.id != r.task.id).count();
        r.decide.run_pr = self.pr_of(&r.task).unwrap_or_default();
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
        self.action_ended();
        if let Some(rx) = &self.fetching {
            if let Ok(result) = rx.try_recv() {
                let after = std::mem::take(&mut self.after_action);
                if !after || result.is_err() {
                    self.status = fetched_line(&result);
                }
                self.fetching = None;
                if std::mem::take(&mut self.again) {
                    self.fetch(true);
                }
                self.reload();
                return;
            }
        }
        // files changed, or every 15s for the elapsed times and runs that ended
        if Self::files() != self.seen || now() - self.loaded_at >= 15.0 {
            self.reload();
        }
        // the log on screen, as soon as it grows; the Issue's comments and the PR's size, once read
        if let Some(r) = &mut self.reader {
            let (comments, size) = (r.comments_read(), r.decide.size_read());
            if (comments && r.view.has_comments()) || (size && r.view == View::Decide) {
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
        self.tell(&mut r);
        r.fill(self.age);
        self.reader = Some(r);
    }

    /// To this card on the board, or into it as Enter does: another program's word for it (frames.rs). Not while the
    /// person writes or is asked something, and not to a card that is not there.
    fn go(&mut self, id: &str, open: bool) {
        let at = self.board.iter().position(|t| t.id == id);
        if let Some(i) = at.filter(|_| !self.writing && self.ask.is_none()) {
            self.close();
            self.selected.select(Some(i));
            self.details = 0;
            if open {
                self.read(self.current().map_or(View::Issue, Reader::first_view));
            }
        }
    }

    /// Back to the overview, on the reader's card while it is on the board.
    fn close(&mut self) {
        self.writing = false;
        if let Some(r) = self.reader.take() {
            if let Some(i) = self.board.iter().position(|t| t.id == r.task.id) {
                self.selected.select(Some(i));
            }
        }
    }

    /// Reads the board from GitHub in the background. `after`: an action changed it.
    fn fetch(&mut self, after: bool) {
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let _ = tx.send(fetch());
        });
        (self.fetching, self.after_action) = (Some(rx), after);
    }

    /// The reader is on a view that has the comment box: the Issue or the decision view.
    fn has_box(&self) -> bool {
        self.reader.as_ref().is_some_and(|r| r.view.has_comments())
    }

    /// `a`, `s` and `m` in the reader, Ctrl-S and Ctrl-N in the comment box: asks whether to run the action on its card,
    /// or says why it cannot run. The box keeps the keys then, and gets them back when the answer is no.
    fn act_on(&mut self, action: Action) {
        let Some(r) = &self.reader else { return };
        let (t, text) = (&r.task, self.drafts.get(&r.task.id));
        let text = text.filter(|b| action.takes_text() && !b.is_blank()).map_or(String::new(), |b| b.text().to_string());
        let refusal = if let Some(run) = &self.running {
            Some(run.wait())
        } else if r.gone && action != Action::Note {
            Some(format!("#{} is no longer on the local board: nothing to {}", t.id,
                         if action == Action::SendBack { "send back" } else { "approve" }))
        } else if let Some(why) = action.refusal(&t.status, r.decide.pr().is_some()) {
            Some(format!("#{} {why}", t.id))
        } else {
            // only the box asks for it there: `s` is a key of the decision view
            (action == Action::SendBack && r.view != View::Decide)
                .then(|| format!("#{} is sent back from its decision view, not from its Issue", t.id))
        };
        if let Some(why) = refusal {
            return self.warn(why);
        }
        if action.takes_text() && text.is_empty() {
            if action == Action::Note {
                self.alert = self.writing; // Ctrl-N in the empty box: a reason, where `m` only opens the box
                self.write_text("write the note, then Esc and m");
            } else if self.writing {
                self.warn("a send-back needs a text: write what to change".into());
            } else {
                self.warn("a send-back needs a text: press e and write what to change".into());
            }
            return;
        }
        let mut ask = Ask::new(action, t.id.clone(), t.title.clone(), t.status.clone(), text, Instant::now());
        ask.from_box = std::mem::take(&mut self.writing);
        if ask.from_box {
            (self.status, self.alert) = (String::new(), false); // why an earlier try was refused
        }
        self.ask = Some(ask);
        self.notice = None;
    }

    /// The keys go to the comment box from here on, until Esc.
    fn write_text(&mut self, status: &str) {
        (self.writing, self.status) = (true, status.into());
    }

    /// A key while the comment box has them: all are text or move in it, but Esc, which leaves it. The text stays.
    fn write_key(&mut self, code: KeyCode) {
        let Some(id) = self.reader.as_ref().map(|r| r.task.id.clone()) else {
            self.writing = false;
            return;
        };
        if code != KeyCode::Esc {
            return self.drafts.entry(id).or_default().key(code);
        }
        self.writing = false;
        self.status = if self.drafts.get(&id).map_or(true, TextBox::is_blank) { "nothing written".into() }
            else { "not sent yet: the text stays here while task-rs runs".into() };
    }

    /// The cards with a text that was not sent, as "#5, #8".
    fn unsent(&self) -> String {
        let mut ids: Vec<&String> = self.drafts.iter().filter(|(_, b)| !b.is_blank()).map(|(id, _)| id).collect();
        ids.sort_by_key(|id| (id.len(), id.as_str()));
        ids.iter().map(|id| format!("#{id}")).collect::<Vec<_>>().join(", ")
    }

    /// `q`: not while an action runs, and only the second time in a row while a text would be lost. One that came
    /// with other keys, as in a paste, does not count.
    fn ask_to_quit(&mut self, asked: bool, more: bool) {
        let unsent = self.unsent();
        if let Some(run) = &self.running {
            self.warn(run.wait());
        } else if unsent.is_empty() || (asked && !more) {
            self.quit = true;
        } else {
            self.warn(format!("the text on {unsent} is not sent and would be lost: press q again to quit"));
            self.quit_asked = !more;
        }
    }

    /// A key while the question is up: only it gets them.
    fn answer(&mut self, mut ask: Ask, code: KeyCode, more: bool) {
        let command = ask.action.command(&ask.id);
        match ask.answer(code, more, Instant::now()) {
            Answer::Yes => return self.act(ask),
            Answer::No => {
                self.writing = ask.from_box;
                return self.status = format!("not done: {command}");
            }
            Answer::TooFast => self.warn("too fast after another key: wait a moment, then press y".into()),
            Answer::TooSmall => self.warn(format!("make the terminal larger to see what {command} is for")),
            Answer::Nothing => {}
        }
        self.ask = Some(ask);
    }

    /// Runs the action that was answered with yes, on a thread: the screen goes on meanwhile.
    fn act(&mut self, ask: Ask) {
        let (tx, rx) = mpsc::channel();
        let (action, id, text) = (ask.action, ask.id.clone(), ask.text.clone());
        thread::spawn(move || {
            let _ = tx.send(actions::run(&actions::program(), action, &id, &text, actions::DEADLINE));
        });
        self.status = String::new();
        self.running = Some(Running { action, id: ask.id, status: ask.status, since: Instant::now(), text: ask.text, done: rx });
    }

    /// Takes the action's end, once it is there. When it worked: the board is read again, the text it sent leaves the
    /// box, and a reader still on its card goes to the next one to decide, or to the board; not after a note, and not
    /// while the person writes: their next keys would act on another card. When it failed, the reader and the text
    /// stay. A reader that stays reads the comments again: the command wrote one, or may have done a part.
    fn action_ended(&mut self) {
        let Some(run) = &self.running else { return };
        let result = match run.done.try_recv() {
            Err(TryRecvError::Empty) => return,
            Ok(result) => result,
            Err(TryRecvError::Disconnected) => Err(vec!["error: the action stopped. Check the card".into()]),
        };
        let Some(run) = self.running.take() else { return };
        let command = run.action.command(&run.id);
        let here = self.reader.as_ref().is_some_and(|r| r.task.id == run.id);
        match result {
            Ok(line) => {
                self.notice = Some(Notice { lines: vec![format!("{command}: {line}")], ok: true });
                if run.action.takes_text() && self.drafts.get(&run.id).is_some_and(|b| b.text() == run.text) {
                    self.drafts.remove(&run.id); // unless more was written meanwhile
                }
                if run.action != Action::Note {
                    self.decided.insert(run.id.clone(), run.status);
                }
                match self.fetching {
                    Some(_) => self.again = true,
                    None => self.fetch(true),
                }
                if here && !self.writing && run.action != Action::Note {
                    return self.next_card(&run.id);
                }
            }
            Err(lines) => {
                let lines = std::iter::once(format!("{command} failed")).chain(lines).collect();
                self.notice = Some(Notice { lines, ok: false });
            }
        }
        if let Some(r) = self.reader.as_mut().filter(|r| here && r.comments.is_some()) {
            r.read_comments();
            r.fill(self.age);
        }
    }

    /// From a decided card to the next one to decide, in the board's order, or to the board when none is left.
    fn next_card(&mut self, id: &str) {
        let needs: Vec<bool> = self.board.iter().map(|t| self.waits(t)).collect();
        self.close();
        if let Some(i) = next_to_decide(&needs, self.board.iter().position(|t| t.id == id)) {
            self.selected.select(Some(i));
            self.details = 0;
            self.read(View::Decide);
        }
    }

    /// Text pasted into the terminal (bracketed paste): the comment box takes it while it has the keys. Elsewhere it is
    /// left out, and it is never keys.
    fn paste(&mut self, text: &str) {
        self.quit_asked = false;
        let id = self.reader.as_ref().filter(|_| self.writing).map(|r| r.task.id.clone());
        if let Some(id) = id {
            return self.drafts.entry(id).or_default().insert(text);
        }
        if let Some(ask) = &mut self.ask {
            ask.disturb(Instant::now());
        }
        let why = if self.has_box() && self.ask.is_none() { "press e to write" } else { "nothing here takes text" };
        self.warn(format!("paste ignored: {why}"));
    }

    /// What a person did, from a terminal or from the program that draws the screen (frames.rs).
    fn take(&mut self, event: Event, events: &mut impl Events) -> std::io::Result<()> {
        match event {
            Event::Key(k) if k.kind == KeyEventKind::Press => {
                let asked = self.ask.is_some();
                self.press(k, events.waiting()?);
                while !asked && self.ask.is_some() && events.waiting()? {
                    events.next()?; // typed or pasted before the question was on the screen
                }
            }
            Event::Paste(text) => self.paste(&text),
            Event::Mouse(m) => self.mouse(m),
            _ => {}
        }
        Ok(())
    }

    /// A failure in the status line, in yellow.
    fn warn(&mut self, message: String) {
        (self.status, self.alert) = (message, true);
    }

    /// A key as the terminal sends it. With Ctrl or Alt it is not the letter (Ctrl-D is not d) and does nothing, but for
    /// the comment box's own, Ctrl-S and Ctrl-N, which send its text, and Ctrl-C. A note has no Ctrl-M: a terminal sends
    /// that as Enter.
    fn press(&mut self, k: KeyEvent, more: bool) {
        match k.code {
            KeyCode::Char('c') if k.modifiers == KeyModifiers::CONTROL => self.interrupt(more),
            KeyCode::Char('s') if self.writing && k.modifiers == KeyModifiers::CONTROL => self.act_on(Action::SendBack),
            KeyCode::Char('n') if self.writing && k.modifiers == KeyModifiers::CONTROL => self.act_on(Action::Note),
            // a line break in a paste the terminal does not mark can come as Ctrl-J
            KeyCode::Char('j') if self.writing && k.modifiers == KeyModifiers::CONTROL => self.key(KeyCode::Enter, false),
            code if !k.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) => self.key(code, more),
            _ => {}
        }
    }

    /// Ctrl-C: out of the comment box as Esc, so that the text stays. Elsewhere it quits as `q` does, also from a
    /// question, which it leaves unanswered.
    fn interrupt(&mut self, more: bool) {
        if self.writing {
            return self.key(KeyCode::Esc, more);
        }
        (self.ask, self.confirm) = (None, None);
        self.key(KeyCode::Char('q'), more);
    }

    /// `more`: another key came with this one, as in a paste the terminal does not mark.
    fn key(&mut self, code: KeyCode, more: bool) {
        self.alert = false;
        let quit_asked = std::mem::take(&mut self.quit_asked);
        if self.writing {
            return self.write_key(code);
        }
        if let Some(ask) = self.ask.take() {
            return self.answer(ask, code, more);
        }
        if self.reader.is_none() || code == KeyCode::Esc {
            self.notice = None;
        }
        if let Some((t, _, since)) = self.confirm.take() {
            match code {
                KeyCode::Enter if more || since.elapsed() < actions::QUIET => {
                    self.warn("Lazygit not opened: Enter came right after g, as in a paste".into());
                }
                KeyCode::Char('g') | KeyCode::Enter => self.launch = Some(t.id),
                _ => self.status = "Lazygit not opened".into(),
            }
            return;
        }
        let deciding = self.reader.as_ref().is_some_and(|r| r.view == View::Decide);
        match code {
            KeyCode::Char('q') => self.ask_to_quit(quit_asked, more),
            KeyCode::Char('a') if deciding => {
                self.act_on(self.reader.as_ref().map_or(Action::Approve, |r| Action::approval(&r.task.status)));
            }
            KeyCode::Char('s') if deciding => self.act_on(Action::SendBack),
            KeyCode::Char('m') if self.has_box() => self.act_on(Action::Note),
            KeyCode::Char('e') if self.has_box() => self.write_text(""),
            KeyCode::Esc => match self.reader.as_mut().filter(|r| r.decided && r.view != View::Decide) {
                Some(r) => r.switch(View::Decide, self.age),
                None => self.close(),
            },
            KeyCode::Char('b') => {
                // the decision view opens the PR it names
                let shown = self.reader.as_ref().filter(|r| r.view == View::Decide).and_then(|r| r.decide.pr());
                let url = shown.or_else(|| self.focused().map(|t| self.pr_of(t).unwrap_or_else(|| t.url.clone()))).unwrap_or_default();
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
                    let mut open = Command::new(actions::program());
                    self.status = match children::output(open.args(["open", &id]).stdin(Stdio::null())) {
                        Ok(o) => String::from_utf8_lossy(&o.stdout).lines().find(|l| !l.trim().is_empty())
                            .unwrap_or("task open: no output").trim().to_string(),
                        Err(e) => format!("cannot run task open: {e}"),
                    };
                }
            }
            KeyCode::Char('g') => match self.focused().map(|t| (t.id.clone(), t.title.clone())) {
                None => self.warn("no card selected: Lazygit not opened".into()),
                Some((id, title)) => match lazygit_target(&id) {
                    Ok(t) => self.confirm = Some((t, title, Instant::now())),
                    Err(e) => self.warn(e),
                },
            },
            KeyCode::Char('f') if self.fetching.is_none() => {
                self.fetch(false);
                self.status = "fetching from GitHub (read only)…".into();
                // in the reader on an Issue, its comments too; on the decision view, also the PR's size
                if let Some(r) = self.reader.as_mut().filter(|r| r.view.has_comments()) {
                    r.read_comments();
                    if r.view == View::Decide {
                        r.decide.read_size();
                    }
                    r.fill(self.age);
                }
            }
            // in the reader, the other keys move in it and never change the task
            code if self.reader.is_some() => {
                let age = self.age;
                if let Some(r) = &mut self.reader {
                    r.key(code, age);
                    if let Some(problem) = r.problem.take() {
                        self.warn(problem);
                    }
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
            KeyCode::Enter => self.read(self.current().map_or(View::Issue, Reader::first_view)),
            KeyCode::Char('i') => self.read(View::Issue),
            KeyCode::Char('d') => self.read(View::Diff),
            KeyCode::Char('l') => self.read(View::Log),
            _ => {}
        }
    }

    /// The wheel scrolls the reader and a left click acts on what it is on (the terminal reports them only there), not
    /// behind a question. A click never runs an action of the card: those have keys only.
    fn mouse(&mut self, m: MouseEvent) {
        let Some(r) = self.reader.as_mut().filter(|_| self.confirm.is_none() && self.ask.is_none()) else { return };
        match m.kind {
            MouseEventKind::Down(MouseButton::Left) if m.modifiers.is_empty() => {
                (self.alert, self.quit_asked) = (false, false); // as after a key
                let url = r.click(Position::new(m.column, m.row));
                let problem = r.problem.take();
                if let Some(url) = url {
                    self.status = open_url(&url);
                }
                if let Some(problem) = problem {
                    self.warn(problem);
                }
            }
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
            // Enter on a card to decide opens the decision view
            None if self.current().is_some_and(|t| opens_decision(&t.status)) => KEYS.replace("⏎ issue", "⏎ decide  i issue"),
            None => KEYS.to_string(),
            // how to send the text comes first: a narrow terminal cuts off the keys that move
            Some(r) if self.writing => {
                let send = if r.view == View::Decide && r.refusal(Action::SendBack).is_none() {
                    "Ctrl-S sends the card back, Ctrl-N leaves a note (or Esc, then s or m)"
                } else {
                    "Ctrl-N leaves the text as a note (or Esc, then m)"
                };
                format!("{send}  ⏎ new line  ←→ ↑↓ Home End move")
            }
            Some(r) => {
                let sideways = if r.view == View::Diff { "←→ sideways  " } else { "" };
                let own = match r.view {
                    View::Issue => "n p comment/section  ⏎ o open/close  a all sections  e write  m note",
                    View::Decide => "n p item/section  x check  ⏎ o open/close  e write  i issue",
                    _ if Reader::first_view(&r.task) == View::Decide => "⏎ decide  i issue",
                    _ => "i issue",
                };
                format!("↑↓ jk scroll  {sideways}PgUp/PgDn/Space page  Home/End  {own}  d diff  l log  g lazygit  \
                         b browser  Esc back  q quit")
            }
        };
        let foot_rows = foot_lines(&keys, &status, self.alert || !self.error.is_empty(), f.area().width as usize);
        let [head, body, foot] = Layout::vertical([Constraint::Length(1), Constraint::Min(1),
                                                   Constraint::Length(foot_rows.len() as u16)]).areas(f.area());
        // under the text: what the last action came to, the comment box, then the decision view's actions. In a short
        // terminal the text and what happened give up their rows first, and while the person writes, all but the box
        let width = body.width.min(TEXT_MAX);
        let mut notice = self.notice_rows(body.width as usize);
        let shown = self.reader.as_ref().filter(|r| r.view.has_comments());
        let deciding = shown.is_some_and(|r| r.view == View::Decide);
        let buttons = match (shown, &self.running) {
            (Some(r), _) if deciding => Some(self.buttons(r)),
            (Some(_), Some(run)) => Some(Line::from(vec![Span::raw(" "), run.line()])),
            _ => None,
        };
        // on the Issue, the box is there once there is something in it
        let box_of = shown.map(|r| r.task.id.clone())
            .filter(|id| deciding || self.writing || self.drafts.get(id).is_some_and(|b| !b.is_blank()));
        let mut room = if self.writing { body.height } else { body.height / 2 };
        let mut take = |rows: u16| {
            let given = rows.min(room);
            room -= given;
            given
        };
        let tall = |id: &String| self.drafts.get(id).map_or(3, |b| b.height(width, body.height / 3));
        let (box_rows, button_rows);
        if self.writing {
            box_rows = take(box_of.as_ref().map_or(0, tall));
            button_rows = take(buttons.is_some() as u16);
        } else {
            button_rows = take(buttons.is_some() as u16);
            box_rows = Some(take(box_of.as_ref().map_or(0, tall))).filter(|rows| *rows >= 3).unwrap_or(0);
        }
        notice.truncate(take(notice.len() as u16) as usize);
        let [text, notice_area, box_area, button_area] = Layout::vertical([
            Constraint::Min(0), Constraint::Length(notice.len() as u16), Constraint::Length(box_rows),
            Constraint::Length(button_rows)]).areas(body);
        match &mut self.reader {
            Some(r) => r.draw(f, head, text),
            None => self.draw_overview(f, head, text),
        }
        f.render_widget(Paragraph::new(notice), notice_area);
        if let Some(line) = buttons {
            f.render_widget(line, button_area);
        }
        if let Some(id) = box_of.filter(|_| box_rows > 0) {
            let writing = self.writing;
            let title = format!("Comment on #{id}");
            let hint = match (writing, deciding) {
                (true, _) => "write here; nothing is sent before you confirm it",
                (_, true) => "e to write, then s sends the card back with it, m leaves it as a note",
                _ => "e to write, then m leaves it as a note",
            };
            let area = Rect { width, ..box_area };
            if let Some(at) = self.drafts.entry(id).or_default().draw(f, area, &title, hint, writing) {
                f.set_cursor_position(at); // where the terminal shows what an input method is converting
            }
        }
        if let Some(ask) = &mut self.ask {
            draw_ask(f, body, ask);
        }

        f.render_widget(Paragraph::new(foot_rows), foot);

        if let Some((t, title, _)) = &self.confirm {
            let area = f.area();
            let (w, h) = (area.width.saturating_sub(4).min(90), area.height.saturating_sub(2).min(22));
            let popup = Rect::new(area.x + (area.width - w) / 2, area.y + (area.height - h) / 2, w, h);
            f.render_widget(Clear, popup);
            let block = Block::bordered().title(" Open Lazygit? It can change Git ").border_style(Style::new().yellow())
                .title_bottom(Line::from(" g or ⏎ open Lazygit · any other key cancels ").bold());
            f.render_widget(Paragraph::new(handoff_lines(t, title)).block(block).wrap(Wrap { trim: false }), popup);
        }
    }

    /// The last action's outcome, wrapped: at most 8 rows.
    fn notice_rows(&self, width: usize) -> Vec<Line<'static>> {
        let Some(n) = &self.notice else { return vec![] };
        let style = Style::new().fg(if n.ok { Color::Green } else { Color::Red });
        n.lines.iter().flat_map(|l| wrap_line(&Line::styled(format!(" {l}"), style), width)).take(8).collect()
    }

    /// The decision view's actions, dimmed where they do not apply, then the one under way, or what `a` does.
    fn buttons(&self, r: &Reader) -> Line<'static> {
        let approve = Action::approval(&r.task.status);
        let mut spans = vec![Span::raw(" ")];
        for (key, action) in [('a', approve), ('s', Action::SendBack), ('m', Action::Note)] {
            let label = format!(" {key} {} ", action.label());
            let usable = r.refusal(action).is_none() && self.running.is_none();
            // one filled button, the one that moves the card on; the others look like the keys in the bottom row
            spans.extend(match key {
                _ if !usable => vec![label.dim()],
                'a' => vec![label.green().bold().reversed()],
                _ => vec![format!(" {key}").cyan().bold(), format!(" {} ", action.label()).bold()],
            });
            spans.push(Span::raw("  "));
        }
        spans.push(match (&self.running, r.refusal(approve)) {
            (Some(run), _) => run.line(),
            (None, Some(why)) => format!("#{} {why}", r.task.id).dim(),
            (None, None) => format!("a runs {}", approve.command(&r.task.id)).dim(),
        });
        Line::from(spans)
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
        // sixteen columns: "pre-start check" needs the gap after its fifteen
        let field = |k: &str, v: String| Line::from(vec![Span::styled(format!("{k:<16}"), Style::new().dim()), v.into()]);
        let mut lines = vec![
            Line::from(format!("#{} {}", t.id, t.title)).bold(),
            Line::default(),
            Line::from(vec![Span::styled(format!("{:<16}", "status"), Style::new().dim()),
                            Span::styled(shown_status(t), Style::new().fg(color(&t.status)))]),
            field("repo", t.repo.clone()),
            field("agent", if t.agent.is_empty() { "default".into() } else { t.agent.clone() }),
            field("autopilot", self.gate.autopilot(t)),
            field("pre-start check", self.gate.readiness(t)),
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
                if k == "reason" {
                    // the options of a Blocked question, right under it; each is already numbered
                    for item in d["choices"].as_array().into_iter().flatten() {
                        lines.push(Line::from(super::shown(item)));
                    }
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

/// The question before an action, in a yellow frame at the bottom of the area, with the start of the text it sends as
/// far as there is room. Without the room for the card's whole number and title it asks for a larger terminal instead,
/// and `y` does nothing (Ask::fits).
fn draw_ask(f: &mut Frame, area: Rect, ask: &mut Ask) {
    const KEYS: &str = " y yes · n or Esc no ";
    let width = area.width.min(TEXT_MAX);
    let inner = width.saturating_sub(4) as usize;
    let mut lines = wrap_line(&Line::from(format!("#{} {}", ask.id, ask.title)).bold(), inner);
    lines.push(Line::from(ask.action.command(&ask.id)).cyan());
    lines.extend(wrap_line(&Line::from(ask.action.effect()).dim(), inner));
    ask.fits = inner >= cols(KEYS) && lines.len() + 2 <= area.height as usize;
    let room = (area.height as usize).saturating_sub(lines.len() + 2);
    lines.extend(excerpt(&ask.text, inner, room.min(EXCERPT)));
    if !ask.fits {
        lines = wrap_line(&Line::from("make the terminal larger").yellow(), inner);
    }
    let height = (lines.len() as u16 + 2).min(area.height);
    let frame = Rect::new(area.x, area.bottom() - height, width, height);
    f.render_widget(Clear, frame);
    let block = Block::bordered().border_type(BorderType::Rounded).border_style(Style::new().yellow())
        .padding(Padding::horizontal(1)).title(format!(" {}? ", ask.action.label()).bold())
        .title_bottom(Line::from(if ask.fits { KEYS } else { " Esc no " }).bold());
    f.render_widget(Paragraph::new(lines).block(block), frame);
}

/// The first lines of a text, one row each behind a bar, and how many more there are: at most `rows` rows.
fn excerpt(text: &str, width: usize, rows: usize) -> Vec<Line<'static>> {
    let lines: Vec<&str> = text.trim().lines().collect();
    let shown = if lines.len() > rows { rows.saturating_sub(1) } else { lines.len() };
    let bar = |l: String| Line::from(vec![QUOTE.dim(), l.into()]);
    let mut out: Vec<Line> = lines[..shown].iter()
        .map(|l| bar(clip(&l.replace('\t', "    "), width.saturating_sub(cols(QUOTE))))).collect();
    if shown < lines.len() && rows > 0 {
        out.push(Line::from(format!("… {} more line(s)", lines.len() - shown)).dim());
    }
    out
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

/// Waits for Lazygit. A signal to end task-rs (signals.rs) ends Lazygit first: two programs would read the shell's keys.
fn wait_for(lazygit: &mut Child) -> std::io::Result<ExitStatus> {
    let mut told = None::<Instant>;
    loop {
        if let Some(status) = lazygit.try_wait()? {
            return Ok(status);
        }
        match told {
            None if signals::caught() => {
                // not waited for yet, so the number is still its own
                let _ = Command::new("/bin/kill").args(["-TERM", &lazygit.id().to_string()]).stdin(Stdio::null())
                    .stdout(Stdio::null()).stderr(Stdio::null()).status();
                told = Some(Instant::now());
            }
            Some(at) if at.elapsed() >= LAZYGIT_GRACE => {
                lazygit.kill()?;
                return lazygit.wait();
            }
            _ => thread::sleep(Duration::from_millis(20)),
        }
    }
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
    // the reader's wheel reports and the marks around a paste: Lazygit asks for its own
    execute!(std::io::stdout(), DisableMouseCapture, DisableBracketedPaste)?;
    ratatui::try_restore()?; // the normal screen, in cooked mode: Lazygit sets up the terminal its own way
    let mode = stty(&["-g"]); // that mode, put back even if Lazygit dies in raw mode
    println!("task-rs: Lazygit in #{id}, {wt}. Quit Lazygit to return to the board.");
    let result = Command::new(&program).current_dir(&t.worktree).spawn() // inherits stdin, stdout and stderr
        .and_then(|mut lazygit| wait_for(&mut lazygit));
    // take the terminal back even when Lazygit failed or left it in another state
    match mode.filter(|m| !m.is_empty()) {
        Some(mode) => stty(&[&mode]),
        None => stty(&["sane"]),
    };
    execute!(std::io::stdout(), DisableMouseCapture, DisableBracketedPaste, DisableFocusChange)?;
    if signals::caught() {
        return Ok(()); // main_loop ends, and run() leaves the screen Lazygit may have left open
    }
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

/// What comes after an event: the rest of a paste that is not marked as one, say.
trait Events {
    /// Another one is there already.
    fn waiting(&mut self) -> std::io::Result<bool>;
    fn next(&mut self) -> std::io::Result<Event>;
}

/// The terminal's own.
struct Keyboard;

impl Events for Keyboard {
    fn waiting(&mut self) -> std::io::Result<bool> {
        event::poll(Duration::ZERO)
    }

    fn next(&mut self) -> std::io::Result<Event> {
        event::read()
    }
}

fn main_loop(terminal: &mut DefaultTerminal) -> std::io::Result<()> {
    let mut app = App::new();
    // the terminal reports the wheel and clicks in the reader only: on the board it keeps its own mouse selection
    let mut mouse = false;
    // a paste comes as one event, marked by the terminal: its letters are not keys
    execute!(std::io::stdout(), EnableBracketedPaste)?;
    while !app.quit && !signals::caught() {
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
            app.take(event::read()?, &mut Keyboard)?;
        }
        if let Some(id) = app.launch.take() {
            lazygit(terminal, &mut app, &id)?;
            mouse = false; // lazygit() turned the reports off
            execute!(std::io::stdout(), EnableBracketedPaste)?;
        }
        app.tick();
    }
    Ok(())
}

/// The terminal as it was before the TUI: its mode, the normal screen, no reports of the mouse, no marks around a paste,
/// and the cursor. Without a word when it fails: the terminal may be gone, and a panic then would leave a core dump.
fn give_back() {
    let _ = disable_raw_mode();
    let _ = execute!(std::io::stdout(), LeaveAlternateScreen, DisableMouseCapture, DisableBracketedPaste, Show);
}

/// `frames`: for another program, without a terminal.
pub fn run(frames: bool) {
    if frames {
        return frames::run();
    }
    board_config(); // a missing config stops here, before the screen is taken over
    if open_in_herdr_pane() || open_in_rex_block() {
        return;
    }
    if let Some(why) = no_terminal() {
        fail(why, "run `task-rs tui` in a terminal, or `task-rs list` for plain output", 1);
    }
    let hook = std::panic::take_hook(); // ratatui's hook restores the screen, then this one turns the reports off
    std::panic::set_hook(Box::new(move |info| {
        let _ = execute!(std::io::stdout(), DisableMouseCapture, DisableBracketedPaste);
        hook(info);
    }));
    signals::watch(give_back);
    let mut terminal = ratatui::try_init().unwrap_or_else(|e| {
        ratatui::restore(); // raw mode may be on already
        fail(&format!("could not set up the terminal: {e}"), "run `task-rs tui` in a terminal, or `task-rs list` for plain output", 1)
    });
    let result = main_loop(&mut terminal);
    give_back();
    signals::die_if_caught();
    if let Err(e) = result {
        note(&format!("error: {e}"));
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
    herdr_out(&["pane", "run", &new, &format!("'{}' tui", this_binary().replace('\'', "'\\''"))]);
    super::out(&[format!("tui: opened in herdr pane {new}, to the right of {pane}")]);
    true
}

/// The same inside a Rex block: a new block to the right, in 40% of the width. herdr is asked first: a herdr pane inside
/// Rex has both variables, and herdr is what the person sees. TASK_REX=0 turns this off. It never starts a Rex server,
/// and `rex` itself gives up on one that does not answer (10 seconds).
fn open_in_rex_block() -> bool {
    let Some(block) = env::var("REX_BLOCK").ok().filter(|b| !b.is_empty()) else { return false };
    if env::var("TASK_REX").as_deref() == Ok("0") || no_terminal().is_none() {
        return false;
    }
    // with no REX_BIN_DIR, the `rex` on PATH
    let rex = Path::new(&env::var("REX_BIN_DIR").unwrap_or_default()).join("rex");
    let split = Command::new(&rex)
        .args(["--autostart=false", "split", "-b", &block, "--ratio", "40", "--", &this_binary(), "tui"])
        .stdin(Stdio::null()).output();
    let new = match split {
        Ok(o) if o.status.success() => String::from_utf8_lossy(&o.stdout).trim().to_string(),
        Ok(o) => fail(&format!("rex split failed: {}", String::from_utf8_lossy(&o.stderr).trim().trim_start_matches("Error: ")), "", 1),
        Err(e) => fail(&format!("could not run {}: {e}", rex.display()), "", 1),
    };
    super::out(&[format!("tui: opened in Rex {new}, to the right of {block}")]);
    true
}

/// The path of this binary, to run the same one in a new pane.
fn this_binary() -> String {
    env::current_exe().map(|p| p.to_string_lossy().into_owned()).unwrap_or_else(|_| "task-rs".into())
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
               repo: s(), agent: s(), stage: s(), running: false, research: false, waits_for: s(),
               readiness: s(), review: s() }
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
    fn every_row_of_a_long_quote_has_its_bar() {
        let quote = "引用の続きの行にも、どこまでが引用か分かるように左の線が付く。".repeat(2);
        let rows = markdown_rows(&format!("> {quote}\n\nafter"), 30);
        assert!(rows.len() > 4, "{rows:?}");
        assert!(rows[..rows.len() - 2].iter().all(|r| r.starts_with("▎ ") && cols(r) <= 30), "{rows:?}");
        assert_eq!(rows[..rows.len() - 2].iter().map(|r| &r["▎ ".len()..]).collect::<String>(), quote);
        // the third level's mark, with the text of its next rows under its own
        let rows = markdown_rows(&format!("- a\n  - b\n    - {quote}\n    - [ ] {quote}"), 30);
        assert!(rows[2].starts_with("      ◦ 引") && rows[3].starts_with("        ") && !rows[3].starts_with("         "), "{rows:?}");
        let open = rows.iter().position(|r| r.starts_with("      ◦ ☐ 引")).unwrap_or_else(|| panic!("{rows:?}"));
        assert!(rows[open + 1].starts_with("          ") && !rows[open + 1].starts_with("           "), "{rows:?}");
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
        assert_eq!(code, Style::new().magenta()); // a color, never the headings' bold
        assert_eq!(span(0, "cargo test"), title); // in a heading, the heading's own look
        assert_eq!(span(1, "bold"), Style::new().bold().magenta());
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
        let mut rows = screen(&buf);
        (rows.remove(0), rows)
    }

    /// The rows of a drawn screen, as text.
    fn screen(buf: &ratatui::buffer::Buffer) -> Vec<String> {
        (0..buf.area.height).map(|y| {
            let mut s = String::new();
            let mut x = 0;
            while x < buf.area.width {
                let sym = buf[(x, y)].symbol();
                s.push_str(sym);
                x += UnicodeWidthStr::width(sym).max(1) as u16;
            }
            s.trim_end().to_string()
        }).collect()
    }

    /// An app on this board, its first card selected, that has read no file.
    fn app(board: Vec<Task>) -> App {
        App {
            board, age: 0.0, changed: false, error: String::new(), events: vec![],
            selected: ListState::default().with_selected(Some(0)), details: 0, details_page: 1, reader: None,
            status: String::new(), alert: false, offset: 0, seen: [None; 5], gate: Gate::load(), loaded_at: 0.0,
            fetching: None, after_action: false, again: false, ask: None, running: None, notice: None,
            decided: HashMap::new(), drafts: HashMap::new(), writing: false, quit_asked: false, confirm: None, launch: None, quit: false,
        }
    }

    /// The rows of the details pane under its "digest of" line, for a card whose newest event has this digest.
    fn digest_rows(digest: Value, width: u16) -> Vec<String> {
        let mut app = app(vec![Task { status: "Blocked".into(), ..task("goal") }]);
        app.events = vec![serde_json::json!({"id": "5", "event": "Blocked", "time": "2026-12-27T05:30:00Z", "digest": digest})];
        let mut term = Terminal::new(TestBackend::new(width, 40)).unwrap();
        let buf = term.draw(|f| app.draw_details(f, f.area())).unwrap().buffer.clone();
        let rows: Vec<String> = screen(&buf).iter().map(|r| r.trim_matches('│').trim_end().to_string()).collect();
        let at = rows.iter().position(|r| r.starts_with("digest of Blocked")).unwrap_or_else(|| panic!("{rows:#?}"));
        rows[at + 1..rows.len() - 1].iter().filter(|r| !r.is_empty()).cloned().collect()
    }

    #[test]
    fn the_details_show_the_options_of_a_blocked_question_under_it() {
        let digest = serde_json::json!({
            "reason": "Should an empty name block saving?",
            "choices": ["1. Block it and show an error under the field (recommended)", "2. 名前を「無題」にして保存する"],
            "check": "Open the signup page", "review": ["the form"]});
        assert_eq!(digest_rows(digest.clone(), 80), [
            "reason          Should an empty name block saving?",
            "1. Block it and show an error under the field (recommended)",
            "2. 名前を「無題」にして保存する",
            "check           Open the signup page",
            "• the form"]);
        // in a narrow pane a long option goes on under its text
        let rows = digest_rows(digest, 42);
        let at = rows.iter().position(|r| r.starts_with("1. ")).unwrap_or_else(|| panic!("{rows:#?}"));
        assert_eq!(rows[at..at + 3], ["1. Block it and show an error under the", "   field (recommended)",
                                      "2. 名前を「無題」にして保存する"], "{rows:#?}");
    }

    #[test]
    fn the_details_of_a_digest_without_options_are_only_its_other_lines() {
        let digest = serde_json::json!({"verdict": "pass", "reason": "need a key", "check": "Open the page",
                                        "review": ["the form", "the key"]});
        assert_eq!(digest_rows(digest, 80), ["verdict         pass", "reason          need a key", "check           Open the page",
                                             "• the form", "• the key"]);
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

    /// A reader on the decision view of a card with this report, its comments read already and no PR (no gh).
    fn decision(status: &str, report: &str) -> Reader {
        let mut r = Reader::new(Task { status: status.into(), ..task("goal") }, View::Decide, 0);
        let mut c = comments(&["PERSON-TEXT", report]);
        c.saved["key"] = serde_json::json!(["o/r", 5]);
        (r.comments, r.decide.issues) = (Some(c), "o/r".into());
        r.fill(0.0);
        r
    }

    #[test]
    fn the_decision_view_keeps_its_place_across_a_resize_a_reload_and_another_view() {
        let long = "日本語の長い文が行の幅いっぱいまで埋まってから折り返される。".repeat(4);
        let summary: Vec<String> = (1..=20).map(|n| format!("- line {n:02} {long}")).collect();
        let report = format!("<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n{}\n\n## Please review\n\n- item A\n- item B\n",
                             summary.join("\n"));
        let mut r = decision("In review", &report);
        let mut term = Terminal::new(TestBackend::new(60, 14)).unwrap();
        let (header, body) = draw(&mut r, &mut term);
        assert!(header.starts_with(" Decide  #5 Alpha") && header.contains("read from GitHub at"), "{header}");
        assert!(body[0].starts_with("   In review   no other card to decide  no PR"), "{body:#?}");
        while !draw(&mut r, &mut term).1[0].contains("line 07") {
            r.key(KeyCode::Down, 0.0);
        }
        // the same line at the top: at another width, after a reload, and back from the diff
        let mut wide = Terminal::new(TestBackend::new(90, 14)).unwrap();
        assert!(draw(&mut r, &mut wide).1[0].contains("line 07"));
        r.fill(0.0);
        assert!(draw(&mut r, &mut wide).1[0].contains("line 07"));
        r.key(KeyCode::Char('d'), 0.0);
        draw(&mut r, &mut term);
        r.key(KeyCode::Enter, 0.0); // a card to decide: Enter goes to the decision view, not to the Issue
        assert!(r.view == View::Decide && draw(&mut r, &mut term).1[0].contains("line 07"));
        // n brings the first item on screen with the cursor on it, p from there has nowhere to go
        r.key(KeyCode::Char('n'), 0.0);
        let (_, body) = draw(&mut r, &mut term);
        assert!(body.last().unwrap().starts_with("▌ ☐ item A"), "{body:#?}");
        r.key(KeyCode::Char('p'), 0.0);
        assert_eq!(draw(&mut r, &mut term).1, body);
        r.key(KeyCode::End, 0.0);
        let (_, end) = draw(&mut r, &mut term);
        assert!(end.last().unwrap().starts_with("  ────"), "{end:#?}");
        assert!(draw(&mut r, &mut wide).1.last().unwrap().starts_with("  ────"), "it stays at the end");
    }

    #[test]
    fn enter_opens_the_decision_view_of_the_cards_to_decide_only() {
        for (status, view) in [("In review", View::Decide), ("Blocked", View::Decide), ("wait for merge", View::Decide),
                               ("Backlog", View::Decide), ("Ready", View::Issue), ("In progress", View::Issue), ("Done", View::Issue)] {
            assert!(Reader::first_view(&Task { status: status.into(), ..task("") }) == view, "{status}");
        }
    }

    fn card(id: u64, status: &str) -> Task {
        Task { id: id.to_string(), num: id, status: status.into(), ..task("goal") }
    }

    /// The app with its reader on the decision view of its first card (no gh), and a fetch that never ends.
    fn deciding(board: Vec<Task>) -> App {
        let mut app = app(board);
        let mut r = Reader::new(app.board[0].clone(), View::Decide, 0);
        r.comments = Some(comments(&["PERSON-TEXT"]));
        r.fill(0.0);
        app.reader = Some(r);
        app.fetching = Some(mpsc::channel().1);
        app
    }

    #[test]
    fn the_question_is_a_yellow_frame_with_the_whole_title_and_y_does_nothing_without_the_room_for_it() {
        let mut app = deciding(vec![Task { title: "日本語の長い題名".repeat(8), ..card(8, "Backlog") }]);
        let title = app.board[0].title.clone();
        let draw = |app: &mut App, w, h| {
            let mut term = Terminal::new(TestBackend::new(w, h)).unwrap();
            let buf = term.draw(|f| app.draw(f)).unwrap().buffer.clone();
            let rows = screen(&buf);
            (buf, rows)
        };
        let (buf, rows) = draw(&mut app, 80, 30);
        let y = rows.iter().position(|r| r.contains(" a Approve (Ready) ")).unwrap_or_else(|| panic!("{rows:#?}")) as u16;
        assert!(rows[y as usize].contains("task start 8") && buf[(2, y)].modifier.contains(Modifier::REVERSED));
        app.key(KeyCode::Char('a'), false);
        let (buf, rows) = draw(&mut app, 80, 30);
        let y = rows.iter().position(|r| r.starts_with("╭ Approve (Ready)? ")).unwrap_or_else(|| panic!("{rows:#?}"));
        assert_eq!(buf[(0, y as u16)].fg, Color::Yellow);
        let shown: String = rows[y + 1..].iter().take_while(|r| r.starts_with('│'))
            .map(|r| r.trim_matches(['│', ' '])).collect();
        assert!(shown.starts_with(&format!("#8 {title}task start 8The card moves to Ready")), "{shown}");
        assert!(rows.iter().any(|r| r.contains(" y yes · n or Esc no ")), "{rows:#?}");
        assert!(app.ask.as_ref().unwrap().fits);
        for (w, h) in [(80, 7), (20, 30), (3, 3), (1, 1)] {
            draw(&mut app, w, h);
            assert!(!app.ask.as_ref().unwrap().fits, "{w}x{h}");
        }
        assert!(draw(&mut app, 80, 7).1.iter().any(|r| r.contains("make the terminal larger")));
        app.key(KeyCode::Char('n'), false); // in the quiet time, so not an answer either
        assert!(app.ask.is_some() && app.running.is_none());
    }

    #[test]
    fn a_button_that_does_not_apply_is_dim_and_says_why() {
        for (status, why) in [("wait for merge", "#5 is wait for merge: approved already"), ("In review", "#5 has no PR to merge")] {
            let mut app = deciding(vec![card(5, status)]);
            let mut term = Terminal::new(TestBackend::new(100, 30)).unwrap();
            let buf = term.draw(|f| app.draw(f)).unwrap().buffer.clone();
            let rows = screen(&buf);
            let y = rows.iter().position(|r| r.contains(" a Approve ")).unwrap() as u16;
            assert!(rows[y as usize].contains(why), "{rows:#?}");
            assert!(buf[(4, y)].modifier.contains(Modifier::DIM) && !buf[(4, y)].modifier.contains(Modifier::REVERSED));
            app.key(KeyCode::Char('a'), false);
            assert!(app.ask.is_none() && app.status == why, "{}", app.status);
        }
    }

    /// The app's action ends with this result.
    fn end(app: &mut App, id: &str, status: &str, result: Result<String, Vec<String>>) {
        end_of(app, Action::Approve, "", id, status, result);
    }

    fn end_of(app: &mut App, action: Action, text: &str, id: &str, status: &str, result: Result<String, Vec<String>>) {
        let (tx, rx) = mpsc::channel();
        tx.send(result).unwrap();
        app.running = Some(Running { action, id: id.into(), status: status.into(), since: Instant::now(), text: text.into(), done: rx });
        app.action_ended();
    }

    fn type_in(app: &mut App, text: &str) {
        text.chars().for_each(|c| app.key(if c == '\n' { KeyCode::Enter } else { KeyCode::Char(c) }, false));
    }

    #[test]
    fn the_box_takes_every_key_and_the_terminals_cursor_is_where_the_next_one_goes() {
        let mut app = deciding(vec![card(5, "In review"), card(6, "Blocked")]);
        let mut term = Terminal::new(TestBackend::new(80, 30)).unwrap();
        let rows = screen(term.draw(|f| app.draw(f)).unwrap().buffer);
        let y = rows.iter().position(|r| r.starts_with("╭ Comment on #5 ──")).unwrap_or_else(|| panic!("{rows:#?}"));
        assert!(rows[y + 1].contains("e to write, then s sends the card back"), "{rows:#?}");
        assert!(rows[y + 2].starts_with('╰') && rows[y + 3].contains(" s Send back    m Note "), "{rows:#?}");
        assert!(!term.backend().cursor_visible());

        app.key(KeyCode::Char('e'), false);
        type_in(&mut app, "asqjy\n日本");
        assert!(app.writing && app.ask.is_none() && !app.quit && app.reader.is_some());
        assert_eq!(app.drafts["5"].text(), "asqjy\n日本");
        let buf = term.draw(|f| app.draw(f)).unwrap().buffer.clone();
        let rows = screen(&buf);
        let y = rows.iter().position(|r| r.starts_with("╭ Comment on #5 ")).unwrap() as u16;
        assert_eq!(buf[(0, y)].fg, Color::Cyan);
        assert!(rows[y as usize + 1].starts_with("│ asqjy") && rows[y as usize + 2].starts_with("│ 日本"), "{rows:#?}");
        assert!(term.backend().cursor_visible());
        assert_eq!(term.backend().cursor_position(), (6, y + 2).into()); // the frame, a space, two wide characters
        // in the shortest terminals the text being written stays in sight
        for h in 2..8 {
            let mut term = Terminal::new(TestBackend::new(80, h)).unwrap();
            let rows = screen(term.draw(|f| app.draw(f)).unwrap().buffer);
            assert!(rows.iter().any(|r| r.contains("日本")), "{h}: {rows:#?}");
        }

        // Esc leaves it: the keys act again, and the text is there on this card only
        app.key(KeyCode::Esc, false);
        assert!(!app.writing && app.reader.is_some());
        app.key(KeyCode::Char('j'), false);
        assert_eq!(app.drafts["5"].text(), "asqjy\n日本");
        assert!(!screen(term.draw(|f| app.draw(f)).unwrap().buffer).iter().any(|r| r.contains("e to write")));
        assert!(!term.backend().cursor_visible());
        app.close();
        app.selected.select(Some(1));
        assert_eq!(app.unsent(), "#5");
    }

    #[test]
    fn the_footer_has_its_keys_in_color_and_never_breaks_inside_one() {
        let keys = "↑↓ jk scroll  PgUp/PgDn/Space page  Home/End  n p item/section  ⏎ o open/close  a all sections  Esc back";
        let rows = foot_lines(keys, "a status", false, 40);
        let shown: Vec<String> = rows.iter().map(|r| r.to_string()).collect();
        assert_eq!(shown, [" ↑↓ jk scroll  PgUp/PgDn/Space page", " Home/End  n p item/section", " ⏎ o open/close  a all sections"]);
        assert!(foot_lines(keys, "a long status", false, 50).last().unwrap().to_string().ends_with("  a long status"));
        assert!(rows.iter().flat_map(|r| &r.spans).all(|s| !s.style.add_modifier.contains(Modifier::REVERSED)));
        let colored: Vec<&str> = rows.iter().flat_map(|r| &r.spans).filter(|s| s.style.fg == Some(Color::Cyan))
            .map(|s| s.content.as_ref()).collect();
        assert_eq!(colored, ["↑↓ jk", "PgUp/PgDn/Space", "Home/End", "n p", "⏎ o", "a"]);
        // an error is whole, and the keys give up their rows for it
        let error = "error: something long went wrong here and this is its help END";
        let rows = foot_lines(keys, error, true, 40);
        let shown = rows.iter().map(|r| r.to_string()).collect::<String>();
        assert!(rows.len() == 3 && shown.contains("↑↓ jk scroll") && shown.ends_with("END"), "{shown}");
        for width in 0..30 {
            assert!(foot_lines(keys, error, true, width).len() <= 3);
        }
    }

    #[test]
    fn a_new_width_keeps_the_line_at_the_top_though_a_table_above_it_takes_more_lines() {
        let cell = "語".repeat(60);
        let many = |name: &str, n| (0..n).map(|i| format!("{name}{i}\n\n")).collect::<String>();
        let body = format!("| A | B | C |\n|---|---|---|\n| x | {cell} | {cell} |\n| y | {cell} | {cell} |\n\n{}THE-LINE\n\n{}",
                           many("p", 20), many("q", 60));
        let top = |r: &mut Reader, w: u16| {
            let mut term = Terminal::new(TestBackend::new(w, 12)).unwrap();
            let buf = term.draw(|f| r.draw(f, Rect::new(0, 0, w, 1), Rect::new(0, 1, w, 11))).unwrap().buffer.clone();
            screen(&buf)[1].trim().to_string()
        };
        for (view, status) in [(View::Decide, "Backlog"), (View::Issue, "Ready")] {
            let mut r = Reader::new(Task { body: body.clone(), ..card(5, status) }, view, 0);
            r.comments = Some(comments(&[]));
            r.fill(0.0);
            top(&mut r, 100);
            r.scroll(r.lines.iter().position(|l| l.to_string().trim() == "THE-LINE").unwrap() as isize);
            for w in [100, 40, 70, 100] {
                assert_eq!(top(&mut r, w), "THE-LINE", "{} {w}", view.name());
            }
            // and when the width changes while another view is on the screen
            r.switch(View::Diff, 0.0);
            top(&mut r, 40);
            r.switch(view, 0.0);
            assert_eq!(top(&mut r, 40), "THE-LINE", "{} after another view", view.name());
        }
    }

    #[test]
    fn while_writing_the_footer_starts_with_how_to_send_the_text_and_names_only_what_the_card_allows() {
        const BOTH: &str = " Ctrl-S sends the card back, Ctrl-N leaves a note (or Esc, then s or m)";
        const NOTE: &str = " Ctrl-N leaves the text as a note (or Esc, then m)";
        // the rows under the box while a text is written, the first of them with the way to send it
        let foot = |app: &mut App, width: u16| {
            app.key(KeyCode::Char('e'), false);
            type_in(app, "sm");
            let mut term = Terminal::new(TestBackend::new(width, 30)).unwrap();
            let mut rows = screen(term.draw(|f| app.draw(f)).unwrap().buffer);
            assert!(rows.iter().any(|r| r.starts_with("│ sm")), "{rows:#?}");
            let at = rows.iter().position(|r| r.starts_with(" Ctrl-")).unwrap_or_else(|| panic!("{rows:#?}"));
            rows.split_off(at)
        };
        for (status, hint) in [("In review", BOTH), ("Blocked", BOTH), ("wait for merge", BOTH), ("Backlog", NOTE)] {
            let rows = foot(&mut deciding(vec![card(5, status)]), 80);
            assert!(rows[0].starts_with(hint), "{status}: {rows:#?}"); // whole, in one row of 80 columns
            assert!(rows.join(" ").contains("⏎ new line"), "{status}: {rows:#?}");
        }
        // on the Issue `s` does nothing, whatever the card
        for status in ["In review", "Ready"] {
            let mut app = deciding(vec![card(5, status)]);
            app.reader.as_mut().unwrap().switch(View::Issue, 0.0);
            let rows = foot(&mut app, 80);
            assert!(rows[0].starts_with(NOTE), "{status}: {rows:#?}");
        }
        // nor for a card that left the board
        let mut app = deciding(vec![card(5, "In review")]);
        app.reader.as_mut().unwrap().gone = true;
        assert!(foot(&mut app, 80)[0].starts_with(NOTE));
        // in a narrow terminal the keys that move are cut off first
        let rows = foot(&mut deciding(vec![card(5, "In review")]), 30);
        let shown = rows.join(" ").split_whitespace().collect::<Vec<_>>().join(" ");
        assert!(shown.starts_with(BOTH.trim()) && !shown.contains("Home End"), "{rows:#?}");
    }

    #[test]
    fn a_send_back_needs_a_text_and_the_question_shows_it_and_keeps_it() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.key(KeyCode::Char('s'), false);
        assert!(app.ask.is_none() && app.alert && app.status.contains("needs a text"), "{}", app.status);
        app.key(KeyCode::Char('m'), false); // a note with nothing in it: write it first
        assert!(app.ask.is_none() && app.writing);
        type_in(&mut app, "\none\ntwo\nthree\nfour\nfive");
        app.key(KeyCode::Esc, false);
        app.key(KeyCode::Char('s'), false);
        let ask = app.ask.as_ref().unwrap();
        assert_eq!((ask.action, ask.text.as_str()), (Action::SendBack, "\none\ntwo\nthree\nfour\nfive"));
        let mut term = Terminal::new(TestBackend::new(80, 30)).unwrap();
        let rows = screen(term.draw(|f| app.draw(f)).unwrap().buffer);
        let shown = rows.join("\n");
        assert!(shown.contains("╭ Send back? ") && shown.contains("task send-back 5"), "{shown}");
        assert!(shown.contains("▎ one") && shown.contains("▎ three") && shown.contains("… 2 more line(s)"), "{shown}");
        assert!(!shown.contains("▎ four") && app.ask.as_ref().unwrap().fits, "{shown}");
        // less room: less of the text, and still the whole number and title
        let mut term = Terminal::new(TestBackend::new(80, 10)).unwrap();
        let shown = screen(term.draw(|f| app.draw(f)).unwrap().buffer).join("\n");
        assert!(shown.contains("│ #5 Alpha ") && shown.contains("│ … 5 more line(s) ") && !shown.contains("▎") && app.ask.as_ref().unwrap().fits, "{shown}");
        // a card that cannot be sent back can still get a note
        let mut app = deciding(vec![card(8, "Backlog")]);
        app.drafts.entry("8".into()).or_default().insert("text");
        app.key(KeyCode::Char('s'), false);
        assert!(app.ask.is_none() && app.status == "#8 is Backlog: nothing to send back", "{}", app.status);
        app.key(KeyCode::Char('m'), false);
        assert_eq!(app.ask.as_ref().unwrap().action, Action::Note);
    }

    fn ctrl(app: &mut App, c: char) {
        app.press(KeyEvent::new(KeyCode::Char(c), KeyModifiers::CONTROL), false);
    }

    /// The question's quiet time is over, on a screen with room for it.
    fn let_answer(app: &mut App) {
        thread::sleep(actions::QUIET);
        app.ask.as_mut().unwrap().fits = true;
    }

    #[test]
    fn ctrl_s_and_ctrl_n_ask_from_the_box_and_a_no_goes_back_into_it() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.key(KeyCode::Char('e'), false);
        type_in(&mut app, "日本\n語x");
        app.key(KeyCode::Left, false);
        for (c, action, no) in [('s', Action::SendBack, KeyCode::Char('n')), ('n', Action::Note, KeyCode::Esc)] {
            ctrl(&mut app, c);
            let ask = app.ask.as_ref().unwrap();
            assert_eq!((ask.action, ask.text.as_str()), (action, "日本\n語x"));
            // behind the question the box has no cursor, takes no paste, and the row under it does not name its keys
            let mut term = Terminal::new(TestBackend::new(80, 30)).unwrap();
            let rows = screen(term.draw(|f| app.draw(f)).unwrap().buffer);
            assert!(!term.backend().cursor_visible() && !rows.iter().any(|r| r.contains("Ctrl-")), "{rows:#?}");
            app.paste("y");
            ctrl(&mut app, 's');
            let_answer(&mut app);
            app.key(no, false);
            assert!(app.ask.is_none() && app.running.is_none() && app.writing, "{action:?}");
            assert_eq!(app.drafts["5"].text(), "日本\n語x");
        }
        app.key(KeyCode::Char('!'), false);
        assert_eq!(app.drafts["5"].text(), "日本\n語!x"); // the cursor is where it was
        // asked with `s` or `m`, outside the box, a no stays outside
        app.key(KeyCode::Esc, false);
        app.key(KeyCode::Char('m'), false);
        let_answer(&mut app);
        app.key(KeyCode::Char('n'), false);
        assert!(app.ask.is_none() && !app.writing);
    }

    #[test]
    fn ctrl_s_and_ctrl_n_that_cannot_send_say_why_and_stay_in_the_box() {
        let refused = |app: &mut App, c: char, why: &str| {
            let text = app.drafts.get("5").map_or(String::new(), |b| b.text().to_string());
            ctrl(app, c);
            assert!(app.ask.is_none() && app.writing && app.alert && app.status == why, "{}", app.status);
            assert_eq!(app.drafts.get("5").map_or("", |b| b.text()), text);
        };
        let writing = |status: &str, text: &str| {
            let mut app = deciding(vec![card(5, status)]);
            app.key(KeyCode::Char('e'), false);
            type_in(&mut app, text);
            app
        };
        let mut app = writing("In review", " \n");
        refused(&mut app, 's', "a send-back needs a text: write what to change");
        refused(&mut app, 'n', "write the note, then Esc and m");
        type_in(&mut app, "text");
        ctrl(&mut app, 's');
        assert!(app.ask.is_some() && app.status.is_empty(), "the reason is gone: {}", app.status);

        refused(&mut writing("Backlog", "text"), 's', "#5 is Backlog: nothing to send back");
        let mut app = writing("In review", "text");
        app.reader.as_mut().unwrap().gone = true;
        refused(&mut app, 's', "#5 is no longer on the local board: nothing to send back");
        // from the Issue a card gets notes only, whatever its status
        let mut app = writing("In review", "text");
        app.reader.as_mut().unwrap().switch(View::Issue, 0.0);
        refused(&mut app, 's', "#5 is sent back from its decision view, not from its Issue");
        ctrl(&mut app, 'n');
        assert_eq!(app.ask.as_ref().unwrap().action, Action::Note);

        let mut app = writing("In review", "text");
        let (_tx, rx) = mpsc::channel();
        app.running = Some(Running { action: Action::Note, id: "5".into(), status: "In review".into(), since: Instant::now(), text: String::new(), done: rx });
        for c in ['s', 'n'] {
            refused(&mut app, c, "wait: task comment 5 is still running");
        }
    }

    #[test]
    fn a_key_with_ctrl_or_alt_is_nothing_but_the_boxs_own() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.drafts.entry("5".into()).or_default().insert("text");
        let all = |app: &mut App, but: &str| for c in ('a'..='z').filter(|c| !but.contains(*c)) {
            ctrl(app, c);
            app.press(KeyEvent::new(KeyCode::Char(c), KeyModifiers::ALT), false);
            app.press(KeyEvent::new(KeyCode::Char(c), KeyModifiers::CONTROL | KeyModifiers::ALT), false);
        };
        all(&mut app, "c"); // the decision view
        assert!(app.ask.is_none() && !app.writing && !app.quit && app.reader.is_some());
        app.key(KeyCode::Char('e'), false);
        all(&mut app, "cjns");
        assert!(app.writing && app.ask.is_none() && app.drafts["5"].text() == "text");
        ctrl(&mut app, 'j');
        assert_eq!(app.drafts["5"].text(), "text\n");
        app.key(KeyCode::Esc, false);
        app.close();
        all(&mut app, "c"); // the board
        assert!(app.ask.is_none() && app.reader.is_none() && !app.quit);
    }

    #[test]
    fn ctrl_c_is_esc_in_the_box_and_q_elsewhere_also_from_a_question() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.press(KeyEvent::new(KeyCode::Char('c'), KeyModifiers::ALT), false);
        assert!(!app.quit);
        app.key(KeyCode::Char('e'), false);
        type_in(&mut app, "text");
        ctrl(&mut app, 's');
        assert!(app.ask.is_some());
        ctrl(&mut app, 'c'); // the question is about a text that would be lost
        assert!(app.ask.is_none() && app.running.is_none() && !app.quit && app.status.contains("would be lost"), "{}", app.status);
        app.key(KeyCode::Char('e'), false);
        ctrl(&mut app, 'c');
        assert!(!app.writing && !app.quit && app.drafts["5"].text() == "text" && app.status.starts_with("not sent yet"));
        ctrl(&mut app, 'c');
        assert!(!app.quit && app.status.contains("would be lost"), "{}", app.status);
        ctrl(&mut app, 'c');
        assert!(app.quit);
        let mut app = deciding(vec![card(8, "Backlog")]);
        app.key(KeyCode::Char('a'), false);
        assert!(app.ask.is_some());
        ctrl(&mut app, 'c');
        assert!(app.quit && app.ask.is_none() && app.running.is_none());
    }

    #[test]
    fn a_sent_text_leaves_the_box_and_a_note_leaves_the_card_where_it_is() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.reader.as_mut().unwrap().comments = None; // no gh in this test
        app.drafts.entry("5".into()).or_default().insert("text");
        end_of(&mut app, Action::Note, "text", "5", "In review", Err(vec!["error: no network".into()]));
        assert_eq!(app.drafts["5"].text(), "text");
        end_of(&mut app, Action::Note, "text", "5", "In review", Ok("done".into()));
        assert!(app.reader.is_some() && app.unsent().is_empty() && app.decided.is_empty(), "still to decide");
        // written on while the text before it was sent: nothing of it is lost, and the card stays under the keys
        app.key(KeyCode::Char('e'), false);
        type_in(&mut app, "text and more");
        end_of(&mut app, Action::SendBack, "text", "5", "In review", Ok("done".into()));
        assert!(app.reader.is_some() && app.writing && app.drafts["5"].text() == "text and more");
        app.key(KeyCode::Esc, false);
        end_of(&mut app, Action::SendBack, "text and more", "5", "In review", Ok("done".into()));
        assert!(app.reader.is_none() && app.unsent().is_empty() && app.decided.contains_key("5"));
    }

    #[test]
    fn q_with_a_text_not_sent_quits_the_second_time_in_a_row() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.drafts.entry("5".into()).or_default().insert("text");
        app.drafts.entry("12".into()).or_default().insert(" \n");
        app.key(KeyCode::Char('q'), false);
        assert!(!app.quit && app.status.starts_with("the text on #5 is not sent"), "{}", app.status);
        app.key(KeyCode::Char('j'), false); // another key: from the start again
        app.key(KeyCode::Char('q'), true); // and one of a paste is no answer
        app.key(KeyCode::Char('q'), false);
        assert!(!app.quit);
        app.key(KeyCode::Char('q'), false);
        assert!(app.quit);
        let mut app = deciding(vec![card(5, "In review")]);
        app.drafts.entry("5".into()).or_default().insert(" \n"); // nothing to lose
        app.key(KeyCode::Char('q'), false);
        assert!(app.quit);
    }

    #[test]
    fn a_paste_is_text_in_the_box_and_nothing_elsewhere() {
        let mut app = deciding(vec![card(5, "In review")]);
        app.paste("s\ry");
        assert!(app.drafts.is_empty() && app.ask.is_none() && app.status == "paste ignored: press e to write");
        app.key(KeyCode::Char('e'), false);
        app.paste("s\ry\r");
        assert_eq!(app.drafts["5"].text(), "s\ny\n");
        app.key(KeyCode::Esc, false);
        app.key(KeyCode::Char('s'), false);
        app.paste("y");
        assert!(app.ask.is_some() && app.running.is_none() && app.drafts["5"].text() == "s\ny\n");
    }

    #[test]
    fn a_decided_card_is_not_offered_again_while_the_copy_is_old() {
        let mut app = deciding(vec![card(5, "In review"), card(6, "Ready"), card(7, "Blocked")]);
        let needs = |app: &App| app.board.iter().map(|t| app.waits(t)).collect::<Vec<_>>();
        assert_eq!(needs(&app), [true, false, true]);
        app.decided.insert("5".into(), "In review".into());
        assert_eq!(needs(&app), [false, false, true]);
        app.board[0].status = "Blocked".into(); // it came back: to decide again
        assert_eq!(needs(&app), [true, false, true]);
    }

    #[test]
    fn an_action_that_worked_leaves_the_last_card_for_the_board_and_a_failed_one_stays() {
        let mut app = deciding(vec![card(5, "In review"), card(6, "Ready")]);
        app.reader.as_mut().unwrap().comments = None; // no gh in this test
        end(&mut app, "5", "In review", Err(vec!["error: the queue is off".into(), "help: turn it on".into()]));
        assert!(app.reader.is_some() && app.decided.is_empty() && !app.again);
        let rows: Vec<String> = app.notice_rows(80).iter().map(|l| l.to_string()).collect();
        assert_eq!(rows, [" task merge 5 failed", " error: the queue is off", " help: turn it on"]);
        assert_eq!(app.notice_rows(80)[1].style.fg, Some(Color::Red));
        // another card is read meanwhile: it stays
        end(&mut app, "6", "In review", Ok("done".into()));
        assert!(app.reader.is_some());
        end(&mut app, "5", "In review", Ok("done".into()));
        assert!(app.reader.is_none() && app.again, "the fetch under way may have missed it");
        assert_eq!(app.notice_rows(80)[0].style.fg, Some(Color::Green));
    }

    #[test]
    fn q_and_a_wait_for_the_action_under_way() {
        let mut app = deciding(vec![card(8, "Backlog")]);
        let (_tx, rx) = mpsc::channel();
        app.running = Some(Running { action: Action::Start, id: "8".into(), status: "Backlog".into(), since: Instant::now(), text: String::new(), done: rx });
        for key in ['q', 'a', 's', 'm'] {
            app.status.clear();
            app.key(KeyCode::Char(key), false);
            assert_eq!(app.status, "wait: task start 8 is still running");
            assert!(!app.quit && app.ask.is_none());
        }
    }
    /// The screen as the app draws it, and a left click on the cell where `text` starts, `right` columns further.
    fn seen(app: &mut App, term: &mut Terminal<TestBackend>) -> Vec<String> {
        screen(&term.draw(|f| app.draw(f)).unwrap().buffer.clone())
    }

    fn place(rows: &[String], text: &str, right: u16) -> Position {
        let y = rows.iter().position(|r| r.contains(text)).unwrap_or_else(|| panic!("{text}: {rows:#?}"));
        Position::new(cols(&rows[y][..rows[y].find(text).unwrap()]) as u16 + right, y as u16)
    }

    fn click(app: &mut App, term: &mut Terminal<TestBackend>, text: &str, right: u16) -> Vec<String> {
        let at = place(&seen(app, term), text, right);
        press(app, at, MouseEventKind::Down(MouseButton::Left), KeyModifiers::NONE);
        press(app, at, MouseEventKind::Up(MouseButton::Left), KeyModifiers::NONE);
        seen(app, term)
    }

    fn press(app: &mut App, at: Position, kind: MouseEventKind, modifiers: KeyModifiers) {
        app.mouse(MouseEvent { kind, column: at.x, row: at.y, modifiers });
    }

    #[test]
    fn a_click_on_a_link_gives_its_url_on_every_row_it_takes_and_in_a_table() {
        let long = format!("https://a.b/{}", "long/".repeat(30));
        let body = format!("- 料金: {long}\n- [日本語の文](https://c.d/e)です\n\n| A | B |\n|---|---|\n| x | {} https://t.u/v |\n\n\
                            - [bad](file:///x.app)", "語".repeat(60));
        for (view, status) in [(View::Issue, "Ready"), (View::Decide, "Backlog")] {
            let mut app = app(vec![Task { body: body.clone(), ..card(5, status) }]);
            let mut r = Reader::new(app.board[0].clone(), view, 0);
            r.comments = Some(comments(&[]));
            r.fill(0.0);
            app.reader = Some(r);
            let mut term = Terminal::new(TestBackend::new(60, 50)).unwrap();
            let buf = term.draw(|f| app.draw(f)).unwrap().buffer.clone();
            assert!(buf.content.iter().all(|c| c.underline_color == Color::Reset)); // nothing of it reaches the terminal
            let rows = screen(&buf);
            let r = app.reader.as_mut().unwrap();
            let mut at = |text: &str, right| r.click(place(&rows, text, right));
            assert_eq!(at("https://a.b/", 0).as_deref(), Some(long.as_str()));
            let first = rows.iter().position(|r| r.contains("https://a.b/")).unwrap();
            let next = &rows[first + 1..];
            assert!(next[0].contains("long/"), "{rows:#?}");
            let mut below = place(next, "long/", 0);
            below.y += first as u16 + 1;
            assert_eq!(app.reader.as_mut().unwrap().click(below).as_deref(), Some(long.as_str()));
            let r = app.reader.as_mut().unwrap();
            let mut at = |text: &str, right| r.click(place(&rows, text, right));
            for (text, right, url) in [("日本語の文", 0, Some("https://c.d/e")), ("日本語の文", 9, Some("https://c.d/e")),
                                       ("です", 0, None), ("https://c.d/e", 0, Some("https://c.d/e")),
                                       ("https://t.u/v", 3, Some("https://t.u/v")), ("bad", 0, None), ("料金", 0, None)] {
                assert_eq!(at(text, right).as_deref(), url, "{text} {right}: {rows:#?}");
            }
        }
    }

    #[test]
    fn a_click_on_the_decision_view_finds_what_was_drawn_there() {
        use super::super::decision::tests::{decide, PR, REPORT};
        let long = "long words ".repeat(12);
        let mut app = app(vec![card(5, "In review")]);
        let mut r = Reader::new(app.board[0].clone(), View::Decide, 0);
        let mut c = comments(&[&REPORT.replace("second item", &format!("second item {long}SECOND-ROW"))]);
        c.saved["key"] = serde_json::json!(["o/r", 5]);
        (r.comments, r.decide) = (Some(c), decide("clicks"));
        r.fill(0.0);
        app.reader = Some(r);
        let mut term = Terminal::new(TestBackend::new(130, 50)).unwrap();
        let has = |rows: &[String], text: &str| rows.iter().any(|r| r.contains(text));

        // an item's box, then its text: ticked, and off again; the cursor goes there
        let rows = click(&mut app, &mut term, "☐ second item", 0);
        assert!(has(&rows, "▌ ☑ second item") && has(&rows, "☐ first item") && has(&rows, "· 1/2 checked"), "{rows:#?}");
        let rows = click(&mut app, &mut term, "☑ second item", 8);
        assert!(has(&rows, "▌ ☐ second item"), "{rows:#?}");
        // the size of the PR and the title of its files open and close them
        let rows = click(&mut app, &mut term, "3 files, +120", 0);
        assert!(has(&rows, "▾ Files changed (3)") && has(&rows, "src/a.rs"), "{rows:#?}");
        let rows = click(&mut app, &mut term, "▾ Files changed", 5);
        assert!(has(&rows, "▸ Files changed (3)") && !has(&rows, "src/a.rs"), "{rows:#?}");
        // the other sections too, and scrolled
        let rows = click(&mut app, &mut term, "▸ Details", 0);
        assert!(has(&rows, "▾ Details") && has(&rows, "DETAILS-TEXT"), "{rows:#?}");
        let mut small = Terminal::new(TestBackend::new(130, 20)).unwrap();
        seen(&mut app, &mut small);
        app.key(KeyCode::End, false);
        let rows = click(&mut app, &mut small, "▸ Learning route", 0);
        assert!(app.reader.as_ref().unwrap().pos[View::Decide as usize].top > 0 && has(&rows, "▾ Learning route"), "{rows:#?}");
        app.key(KeyCode::Home, false);

        // nothing on these: the text, an item's later rows, right of the text's 100 columns, the box, the actions
        let before = seen(&mut app, &mut term);
        for (text, right) in [("SUMMARY", 0), ("SECOND-ROW", 0), ("☐ first item", 110), ("In review", 0), ("3 more to decide", 0),
                              ("Comment on #5", 0), (" a Approve ", 1), (" s Send back ", 1), (" m Note ", 1), ("Esc back", 0)] {
            assert_eq!(click(&mut app, &mut term, text, right), before, "{text}");
            assert!(app.ask.is_none() && app.running.is_none() && !app.writing, "{text}");
        }
        // nor another button, a modifier, the release alone, or a click behind a question
        let at = place(&before, "☐ first item", 0);
        for (kind, modifiers) in [(MouseEventKind::Down(MouseButton::Right), KeyModifiers::NONE),
                                  (MouseEventKind::Down(MouseButton::Left), KeyModifiers::ALT),
                                  (MouseEventKind::Drag(MouseButton::Left), KeyModifiers::NONE),
                                  (MouseEventKind::Up(MouseButton::Left), KeyModifiers::NONE)] {
            press(&mut app, at, kind, modifiers);
            assert_eq!(seen(&mut app, &mut term), before, "{kind:?}");
        }
        app.key(KeyCode::Char('a'), false);
        assert!(app.ask.is_some());
        press(&mut app, at, MouseEventKind::Down(MouseButton::Left), KeyModifiers::NONE);
        assert!(app.ask.take().is_some());
        assert_eq!(seen(&mut app, &mut term), before);

        // the PR's URL, from its first column to its last, goes to the browser (not opened here)
        let r = app.reader.as_mut().unwrap();
        for (right, url) in [(0, Some(PR)), (cols(PR) as u16 - 1, Some(PR)), (cols(PR) as u16, None)] {
            assert_eq!(r.click(place(&before, PR, right)).as_deref(), url, "{right}");
        }
    }

    #[test]
    fn every_screen_can_be_drawn_at_any_size_for_another_program() {
        let screens: [(&str, fn(&mut App)); 6] = [ // what each shows, and how to get there
            (" Board ", |app| app.close()),
            (" Decide ", |_| {}),
            ("│ 二行目", |app| type_in(app, "e日本語の行\n二行目")),
            ("y yes · n or Esc no", |app| {
                type_in(app, "e日本語の行\n二行目");
                ctrl(app, 's');
            }),
            (" Issue ", |app| type_in(app, "i")),
            ("失敗した理由", |app| app.notice = Some(Notice { lines: vec!["error: 失敗した理由 ".repeat(9)], ok: false })),
        ];
        for (name, prepare) in screens {
            let mut app = deciding(vec![card(5, "In review"), card(6, "Blocked")]);
            prepare(&mut app);
            let mut screen = Terminal::new(TestBackend::new(80, 24)).unwrap();
            for (cols, rows) in (0..14).flat_map(|c| (0..14).map(move |r| (c, r))).chain([(300, 1), (1, 300), (80, 24)]) {
                let frame: Value = serde_json::from_str(&frames::draw(&mut app, &mut screen, (cols, rows))).unwrap();
                assert_eq!((frame["cols"].as_u64(), frame["rows"].as_u64()), (Some(cols.into()), Some(rows.into())));
                assert_eq!(frame["lines"].as_array().unwrap().len(), rows as usize, "{name} {cols}x{rows}");
                if let (Some(ask), true) = (&app.ask, cols < 14) {
                    assert!(!ask.fits, "{cols}x{rows}: a y would count for a question nobody can read");
                }
                if (cols, rows) == (80, 24) {
                    let text: String = frame["lines"].as_array().into_iter().flatten().flat_map(|l| l.as_array().unwrap())
                        .map(|span| span["text"].as_str().unwrap()).collect();
                    assert!(text.contains(name), "{name}: {text}");
                }
            }
        }
    }

    #[test]
    fn a_click_on_the_issue_opens_and_closes_the_heading_it_is_on() {
        let report = "<!-- task-hub report -->\n\n## Report\n\nSUMMARY\n\n## Details\n\nDETAILS-TEXT\n\n## Please review\n\nREVIEW-TEXT";
        let mut app = app(vec![Task { body: (1..=30).map(|n| format!("goal {n}\n\n")).collect(), ..card(5, "Ready") }]);
        let mut r = Reader::new(app.board[0].clone(), View::Issue, 0);
        r.comments = Some(comments(&[&format!("PERSON-START {}\n\nPERSON-END", "y ".repeat(60)), report]));
        r.fill(0.0);
        app.reader = Some(r);
        let mut term = Terminal::new(TestBackend::new(80, 24)).unwrap();
        let has = |rows: &[String], text: &str| rows.iter().any(|r| r.contains(text));
        seen(&mut app, &mut term);
        app.key(KeyCode::End, false);
        // not the first heading on screen, where the cursor is
        let rows = click(&mut app, &mut term, "▸ Please review", 3);
        assert!(has(&rows, "▾ Please review") && has(&rows, "▸ Details"), "{rows:#?}");
        app.key(KeyCode::End, false);
        assert!(has(&seen(&mut app, &mut term), "REVIEW-TEXT"));
        let rows = click(&mut app, &mut term, "▾ Please review", 3);
        assert!(has(&rows, "▸ Please review") && !has(&rows, "REVIEW-TEXT"), "{rows:#?}");
        // a comment, on its author; its rule and its text do nothing
        let rows = click(&mut app, &mut term, "▸ Comment · jyoka", 14);
        assert!(has(&rows, "▾ Comment · jyoka") && has(&rows, "PERSON-END"), "{rows:#?}");
        for text in ["PERSON-END", "────"] {
            assert_eq!(click(&mut app, &mut term, text, 0), rows, "{text}");
        }
        let rows = click(&mut app, &mut term, "▾ Comment · jyoka", 0);
        assert!(has(&rows, "▸ Comment · jyoka") && !has(&rows, "PERSON-END"), "{rows:#?}");
        // the diff has nothing to click, whatever was there on the Issue
        let at = place(&rows, "▸ Comment · jyoka", 0);
        app.key(KeyCode::Char('d'), false);
        let rows = seen(&mut app, &mut term);
        press(&mut app, at, MouseEventKind::Down(MouseButton::Left), KeyModifiers::NONE);
        assert_eq!(seen(&mut app, &mut term), rows);
    }
}
