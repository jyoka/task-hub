//! The reader's decision view (View::Decide): what a person needs to decide on a card, in the order and the look of
//! task-gpui's (gpui/src/main.rs, `decision_view`), as close as a terminal's 16 colors allow. The design is
//! docs/architecture/designs/task-rs-decision-view.md. Its actions are in actions.rs. Read only here: the ticks are kept in task-rs's own file, and the
//! only GitHub call from here is `gh pr view` (super::fetch_pr_diff).
//!
//! Every row is made here at the width of the screen (frames and the cursor's bar need it), so a line is a row. Each
//! row remembers the section and the line of text it came from: the reader's place survives a reload and a resize.

use super::markdown::{in_table, markdown_lines};
use super::report::{self, FileChange, Kind, PrDiff, Report, Verdict};
use super::tui::{clip, clip_spans, color, cols, comments_note, local_at, wrap_line, Comments, Spot};
use super::{epoch, fetch_pr_diff, Task};
use ratatui::style::{Color, Modifier, Style, Stylize};
use ratatui::text::{Line, Span};
use std::collections::{BTreeSet, HashSet};
use std::ops::Range;
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::thread;

/// The margin every row starts with; the cursor's bar is drawn in it.
const MARGIN: &str = "  ";
const BAR: &str = "▌ ";

/// The statuses that wait for a decision on a run's result (task-gpui's `data::decides`).
pub fn decides(status: &str) -> bool {
    matches!(status, "In review" | "Blocked" | "wait for merge")
}

/// The statuses whose Enter opens the decision view: those, and Backlog, whose Goal is what there is to approve.
pub fn opens_decision(status: &str) -> bool {
    decides(status) || status == "Backlog"
}

/// The text when it is a PR's URL, else "". It comes from a comment and is given to `gh` and to the browser, so
/// nothing else gets there: not an option, not a file.
fn pr_url(url: &str) -> &str {
    let is_pr = url.starts_with("https://") && !url.contains(char::is_whitespace)
        && url.rsplit_once("/pull/").is_some_and(|(_, n)| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()));
    if is_pr { url } else { "" }
}

/// The PR's size: the last one read, and the read under way or why it failed.
#[derive(Default)]
struct Size {
    pr: String, // the PR it is of; "" when the card has none
    read: Option<PrDiff>,
    reading: Option<Receiver<Result<PrDiff, String>>>,
    error: String,
}

#[derive(Clone, PartialEq)]
enum What {
    Item(String), // a Please review item: its text, which is its tick
    Fold,
}

/// Something the cursor stops at, a checklist item or a folded section's title, and the rows it takes.
struct Stop {
    key: Rc<str>,
    line: usize,
    rows: usize,
    what: What,
}

/// Where a row came from: its section, and the line of text in it.
type Origin = (Rc<str>, usize);

/// The decision view's state in a reader. It lasts as long as the reader does, whatever view is shown.
pub struct Decide {
    pub issues: String, // the board's Issues repository: the comments' and the ticks' key
    pub run_pr: String, // the PR this machine's run recorded, for a report that names none
    pub left: usize,    // how many other cards wait for a decision
    pr: String,         // the PR shown: the report's, else run_pr; "" for none
    size: Size,
    checks: PathBuf,
    report: String, // the time of the report that `checked` is of
    checked: BTreeSet<String>,
    unsaved: bool, // a tick could not be saved: said once
    opened: HashSet<Rc<str>>,
    stops: Vec<Stop>,
    pub spots: Vec<(usize, Range<usize>, Spot)>, // what a click acts on: its row, its columns
    at: Option<usize>, // the stop under the cursor
    picked: bool,      // the person put it there: it stays while on screen
    from: Vec<Origin>, // each row's; empty while another view's lines are shown
    place: Option<(Origin, usize, usize)>, // the top row's origin, how far into its rows, and of how many
}

impl Default for Decide {
    fn default() -> Self {
        Decide { issues: String::new(), run_pr: String::new(), left: 0, pr: String::new(), size: Size::default(),
                 checks: report::checks_path(), report: String::new(), checked: BTreeSet::new(), unsaved: false,
                 opened: HashSet::new(), stops: vec![], spots: vec![], at: None, picked: false, from: vec![], place: None }
    }
}

impl Decide {
    /// The rows of the view, for a screen `width` columns wide. Reads the PR's size when the PR is a new one.
    pub fn lines(&mut self, t: &Task, comments: Option<&Comments>, offset: i64, width: usize) -> Vec<Line<'static>> {
        let read = comments.and_then(|c| report::comments_from(&c.saved, &self.issues, t.num));
        let latest = read.as_ref().and_then(report::Comments::latest_report);
        let r = latest.map(|c| report::parse(&c.body));
        // a newer report starts with its own ticks; those made here stay while it is the same one
        let at = latest.map_or("", |c| c.created_at.as_str());
        if at != self.report {
            self.report = at.to_string();
            self.checked = report::load_checks(&self.checks, &self.issues, &t.id, at);
        }
        let named = r.as_ref().map_or("", |r| pr_url(&r.pr));
        self.pr = if named.is_empty() { pr_url(&self.run_pr) } else { named }.to_string();
        if self.pr != self.size.pr {
            self.size = Size { pr: self.pr.clone(), ..Size::default() };
            self.read_size();
        }

        let mut p = Page { width, ..Page::default() };
        self.head(&mut p, t, r.as_ref().and_then(|r| r.verdict.as_ref()));
        if let Some(size) = self.size.read.as_ref().filter(|s| !s.files.is_empty()) {
            let of = size.listed().map_or(String::new(), |l| format!(", {l}"));
            if p.fold("files", &format!("Files changed ({}{of})", size.changed_files), &self.opened) {
                p.files(&size.files);
            }
        }
        if t.status == "Backlog" {
            // no run yet: what there is to approve is the Goal
            p.titled("goal", "Goal");
            p.text(if t.body.trim().is_empty() { "no body" } else { &t.body });
        }
        if let Some(c) = comments {
            let (note, failed) = comments_note(c, offset);
            if failed || read.is_none() {
                p.section("note");
                p.gap();
                let note = if failed { note } else { format!("The report and the comments: {note}") };
                p.put(&Line::styled(note, if failed { Style::new().yellow() } else { Style::new().dim() }), &[], &[]);
            }
        }
        match &r {
            Some(r) => self.report(&mut p, r),
            None if read.is_some() && t.status != "Backlog" => {
                p.section("none");
                p.gap();
                p.put(&Line::from("No task-hub report on this Issue yet. The comments are below.").dim(), &[], &[]);
            }
            None => {}
        }
        if let Some(c) = &read {
            let of = if c.total as usize > c.list.len() { format!(", the last {} of {}", c.list.len(), c.total) } else { String::new() };
            if p.fold("comments", &format!("Comments ({}{of}), oldest first", c.list.len()), &self.opened) {
                for (i, comment) in c.list.iter().enumerate() {
                    p.section(&format!("comment {i}"));
                    if i > 0 {
                        p.gap();
                        p.put(&Line::from("─".repeat(p.room())).dim(), &[], &[]);
                    }
                    let (kind, of) = match comment.kind {
                        Kind::Report => ("task-hub report", Color::Magenta),
                        Kind::Replan => ("task-hub replan", Color::Yellow),
                        Kind::Human => ("comment", Color::Cyan),
                    };
                    let time = epoch(&comment.created_at).map_or(String::new(), |at| local_at(at, offset, true));
                    p.flow(vec![vec![badge(kind, of)], vec![comment.author.clone().bold()], vec![time.dim()]]);
                    p.gap();
                    p.text(&comment.body);
                }
            }
        }

        // the cursor stays on what it was on, by its key
        let key = self.at.and_then(|i| self.stops.get(i)).map(|s| s.key.clone());
        self.at = key.and_then(|key| p.stops.iter().position(|s| s.key == key));
        (self.stops, self.spots, self.from) = (p.stops, p.spots, p.from);
        p.rows
    }

    /// The card's state and the PR: the badges, how many more to decide, the PR and its size.
    fn head(&self, p: &mut Page, t: &Task, verdict: Option<&Verdict>) {
        let mut parts = vec![vec![badge(&t.status, color(&t.status))]];
        parts.push(vec![match self.left {
            0 => "no other card to decide".dim(),
            n => format!("{n} more to decide").yellow(),
        }]);
        if let Some(v) = verdict {
            let of = match v.verdict.as_str() {
                "pass" => Color::Green,
                "needs changes" => Color::Yellow, // task-gpui's orange is not among the 16 colors
                "blocked" => Color::Red,
                _ => Color::Gray,
            };
            parts.push(vec![badge(&format!("review: {}", v.verdict), of)]);
            if let (Some(b), Some(m)) = (v.blocking, v.minor) {
                parts.push(vec![format!("{b} blocking · {m} minor").dim()]);
            }
        }
        parts.push(vec![if self.pr.is_empty() { "no PR".dim() } else { self.pr.clone().cyan().underlined() }]);
        p.section("head");
        p.flow(parts);
        // the PR's URL, the only underlined text here, on every row it takes
        for (row, line) in p.rows.iter().enumerate() {
            let mut x = 0;
            for s in &line.spans {
                if s.style.add_modifier.contains(Modifier::UNDERLINED) {
                    p.spots.push((row, x..x + s.width(), Spot::Pr));
                }
                x += s.width();
            }
        }
        p.section("size");
        let start = p.rows.len();
        if let Some(size) = &self.size.read {
            // "3 files, +120 −40", the counts in their colors
            let all = size.summary();
            let (files, counts) = all.split_once(", ").unwrap_or((&all, ""));
            let (added, deleted) = counts.split_once(' ').unwrap_or((counts, ""));
            p.put(&Line::from(vec![format!("{files}, ").into(), added.to_string().green(), " ".into(),
                                   deleted.to_string().red()]), &[], &[]);
            if !size.files.is_empty() {
                // a click on the size opens and closes the changed files, right under it
                p.spots.extend((start..p.rows.len()).map(|row| (row, 0..p.width, Spot::Stop("files".into()))));
            }
        }
        if !self.size.error.is_empty() {
            p.put(&Line::from(format!("could not read the PR's changes: {}", self.size.error)).yellow(), &[], &[]);
        } else if self.size.reading.is_some() && self.size.read.is_none() {
            p.put(&Line::from("reading the PR's changes…").dim(), &[], &[]);
        }
    }

    /// The latest report: what blocks it first, then what a person reads to decide, and the rest folded.
    fn report(&self, p: &mut Page, r: &Report) {
        if !r.blocked.is_empty() {
            p.framed("blocked", "Blocked: what it needs from you", &r.blocked, Color::Red);
        }
        if !r.summary.is_empty() {
            p.titled("summary", "Summary");
            p.text(&r.summary);
        }
        if !r.how_to_check.is_empty() {
            p.framed("check", "How to check it yourself", &r.how_to_check, Color::Cyan);
        }
        if !r.review.is_empty() {
            let done = r.review.iter().filter(|i| self.checked.contains(*i)).count();
            p.section("review");
            p.gap();
            p.put(&Line::from(vec![format!("PLEASE REVIEW · {done}/{}", r.review.len()).bold().dim(),
                                   " checked (this machine only)".dim()]), &[], &[]);
            for (i, item) in r.review.iter().enumerate() {
                p.item(i, item, self.checked.contains(item));
            }
        }
        if !(r.details.is_empty() && r.automated_review.is_empty()) && p.fold("details", "Details", &self.opened) {
            p.text(&r.details);
            if !r.automated_review.is_empty() {
                p.titled("automated", "Automated review");
                p.text(&r.automated_review);
            }
        }
        if !r.learning_route.is_empty() && p.fold("route", "Learning route", &self.opened) {
            p.text(&r.learning_route);
        }
    }

    // ---------- the PR's size ----------

    /// Reads the PR's size from GitHub in the background (one `gh pr view`), showing the one read last meanwhile.
    pub fn read_size(&mut self) {
        if self.size.pr.is_empty() || self.size.reading.is_some() {
            return;
        }
        let (tx, rx) = mpsc::channel();
        let pr = self.size.pr.clone();
        thread::spawn(move || {
            let _ = tx.send(fetch_pr_diff(&pr));
        });
        (self.size.reading, self.size.error) = (Some(rx), String::new());
    }

    /// Takes the size read from GitHub, or why it could not be, once the read is over. True when it is.
    pub fn size_read(&mut self) -> bool {
        let result = match self.size.reading.as_ref().map(Receiver::try_recv) {
            None | Some(Err(TryRecvError::Empty)) => return false,
            Some(Ok(result)) => result,
            Some(Err(TryRecvError::Disconnected)) => Err("the read stopped".into()),
        };
        match result {
            Ok(size) => self.size.read = Some(size),
            Err(e) => self.size.error = e,
        }
        self.size.reading = None;
        true
    }

    /// The PR shown, for the browser.
    pub fn pr(&self) -> Option<String> {
        Some(self.pr.clone()).filter(|p| !p.is_empty())
    }

    // ---------- the cursor ----------

    /// The cursor is on a folded section's title, which Enter and `o` open and close.
    pub fn on_fold(&self) -> bool {
        self.at.and_then(|i| self.stops.get(i)).is_some_and(|s| s.what == What::Fold)
    }

    /// Puts the cursor on the stop with this key, as a click does. False when there is none.
    pub fn point(&mut self, key: &str) -> bool {
        let at = self.stops.iter().position(|s| &*s.key == key);
        if at.is_some() {
            (self.at, self.picked) = (at, true);
        }
        at.is_some()
    }

    /// Opens or closes the section under the cursor; the caller makes the lines again.
    pub fn toggle(&mut self) {
        let Some(s) = self.at.and_then(|i| self.stops.get(i)).filter(|s| s.what == What::Fold) else { return };
        if !self.opened.remove(&s.key) {
            self.opened.insert(s.key.clone());
        }
        self.picked = true;
    }

    /// Ticks or unticks the item under the cursor and saves the card's ticks. None: the cursor is not on an item.
    /// The tick stays when it cannot be saved; the first time, the reason comes back.
    pub fn tick(&mut self, id: &str) -> Option<Result<(), String>> {
        let What::Item(item) = &self.at.and_then(|i| self.stops.get(i))?.what else { return None };
        if !self.checked.remove(item) {
            self.checked.insert(item.clone());
        }
        self.picked = true;
        let saved = report::save_checks(&self.checks, &self.issues, id, &self.report, &self.checked);
        Some(match saved {
            Err(e) if !std::mem::replace(&mut self.unsaved, true) => Err(format!("the ticks are not saved: {e}")),
            _ => Ok(()),
        })
    }

    /// Moves the cursor to the next (or previous) stop and returns the top row that shows it, moved no more than
    /// needed. With no cursor, to the first stop below the top row, or the last one above it.
    pub fn jump(&mut self, forward: bool, top: usize, height: usize) -> usize {
        let to = match self.at {
            Some(i) if forward => (i + 1 < self.stops.len()).then_some(i + 1),
            Some(i) => i.checked_sub(1),
            None if forward => self.stops.iter().position(|s| s.line >= top),
            None => self.stops.iter().rposition(|s| s.line < top),
        };
        let Some(i) = to else { return top };
        (self.at, self.picked) = (Some(i), true);
        let s = &self.stops[i];
        if s.line < top {
            s.line
        } else {
            top.max((s.line + s.rows).saturating_sub(height).min(s.line))
        }
    }

    /// The cursor at this place of the screen: where the person put it while that is on screen, else on the first
    /// checklist item there, else on the first section's title.
    pub fn look(&mut self, top: usize, height: usize) {
        let shown = |s: &Stop| s.line < top + height && s.line + s.rows > top;
        if self.picked && self.at.and_then(|i| self.stops.get(i)).is_some_and(shown) {
            return;
        }
        self.picked = false;
        self.at = self.stops.iter().position(|s| shown(s) && s.what != What::Fold)
            .or_else(|| self.stops.iter().position(shown));
    }

    /// The rows on screen, with the cursor's bar.
    pub fn rows(&self, lines: &[Line<'static>], top: usize, height: usize) -> Vec<Line<'static>> {
        let on = self.at.and_then(|i| self.stops.get(i)).map_or(0..0, |s| s.line..s.line + s.rows);
        lines.iter().enumerate().skip(top).take(height).map(|(i, l)| {
            let mut l = l.clone();
            if on.contains(&i) && !l.spans.is_empty() {
                l.spans[0] = BAR.cyan(); // in place of the margin
            }
            l
        }).collect()
    }

    // ---------- the place ----------

    /// Notes what the top row shows, before the lines are made again or another view's replace them.
    pub fn leave(&mut self, top: usize) {
        if self.from.is_empty() {
            return; // another view's lines: the place noted when they came stays
        }
        self.place = self.from.get(top).filter(|_| top > 0).map(|origin| {
            let first = self.from.iter().position(|o| o == origin).unwrap_or(top);
            (origin.clone(), top - first, self.from.iter().filter(|o| *o == origin).count())
        });
        self.from.clear();
    }

    /// The top row that shows the place noted last, in the lines as they are now; None to stay at the same row.
    pub fn back(&self) -> Option<usize> {
        let (origin, into, of) = self.place.as_ref()?;
        let first = self.from.iter().position(|o| o == origin)?;
        let now = self.from.iter().filter(|o| *o == origin).count();
        Some(first + (into * now / of).min(now - 1))
    }
}

fn badge(label: &str, of: Color) -> Span<'static> {
    // reversed, not a background: the text gets the terminal's own background color, readable in any theme
    Span::styled(format!(" {label} "), Style::new().fg(of).bold().reversed())
}

/// A path cut at its start ("…") to `max` columns: its end says which file it is.
fn clip_start(path: &str, max: usize) -> String {
    if cols(path) <= max {
        return path.to_string();
    }
    let mut from = path.len();
    for (at, _) in path.char_indices().rev() {
        if cols(&path[at..]) + 1 > max {
            break;
        }
        from = at;
    }
    format!("…{}", &path[from..])
}

/// The rows as they are made, top to bottom.
#[derive(Default)]
struct Page {
    width: usize,
    rows: Vec<Line<'static>>,
    from: Vec<Origin>,
    stops: Vec<Stop>,
    spots: Vec<(usize, Range<usize>, Spot)>,
    key: Rc<str>, // the section being made
    line: usize,  // the lines of text put in it
}

impl Page {
    /// Columns for text, past the margin.
    fn room(&self) -> usize {
        self.width.saturating_sub(MARGIN.len()).max(1)
    }

    fn section(&mut self, key: &str) {
        (self.key, self.line) = (key.into(), 0);
    }

    fn row(&mut self, spans: Vec<Span<'static>>) {
        let mut all = vec![Span::raw(MARGIN)];
        all.extend(spans);
        self.rows.push(Line::from(all));
        self.from.push((self.key.clone(), self.line));
    }

    /// An empty row, unless there is one already or nothing is above.
    fn gap(&mut self) {
        if self.rows.last().is_some_and(|l| l.spans.iter().any(|s| !s.content.trim().is_empty())) {
            self.row(vec![]);
            self.line += 1;
        }
    }

    /// A line of text, wrapped, with `first` before its first row and `rest` before the others.
    fn put(&mut self, line: &Line<'static>, first: &[Span<'static>], rest: &[Span<'static>]) {
        let before: usize = first.iter().map(Span::width).sum();
        for (i, wrapped) in wrap_line(line, self.room().saturating_sub(before).max(1)).into_iter().enumerate() {
            let mut spans = if i == 0 { first } else { rest }.to_vec();
            spans.extend(plain(wrapped));
            self.row(spans);
        }
        self.line += 1;
    }

    /// Pieces that stay whole, two columns apart, on as many rows as they need.
    fn flow(&mut self, pieces: Vec<Vec<Span<'static>>>) {
        let mut row: Vec<Span<'static>> = vec![];
        for piece in pieces {
            let wide = |spans: &[Span]| spans.iter().map(Span::width).sum::<usize>();
            if !row.is_empty() && wide(&row) + 2 + wide(&piece) > self.room() {
                self.put(&Line::from(std::mem::take(&mut row)), &[], &[]);
            }
            if !row.is_empty() {
                row.push(Span::raw("  "));
            }
            row.extend(piece);
        }
        self.put(&Line::from(row), &[], &[]);
    }

    fn text(&mut self, markdown: &str) {
        let mut lines = vec![];
        markdown_lines(markdown, self.room(), &mut lines);
        for (i, l) in lines.iter().enumerate() {
            self.put(l, &[], &[]);
            self.line -= goes_on(&lines, i) as usize;
        }
    }

    /// A section's title: small, gray and in capitals in task-gpui.
    fn titled(&mut self, key: &str, title: &str) {
        self.section(key);
        self.gap();
        self.put(&Line::from(title.to_uppercase()).bold().dim(), &[], &[]);
    }

    /// Markdown in a frame with round corners, its title on the top edge.
    fn framed(&mut self, key: &str, title: &str, markdown: &str, of: Color) {
        self.section(key);
        self.gap();
        let (inner, edge) = (self.room().saturating_sub(4).max(1), Style::new().fg(of));
        let title = clip(title, inner.saturating_sub(1));
        let rule = "─".repeat((inner + 1).saturating_sub(cols(&title) + 2));
        self.row(vec![Span::styled("╭─ ", edge), Span::styled(title, edge.bold()), Span::styled(format!(" {rule}╮"), edge)]);
        self.line += 1;
        let mut lines = vec![];
        markdown_lines(markdown, inner, &mut lines);
        for (i, l) in lines.iter().enumerate() {
            for wrapped in wrap_line(l, inner) {
                let mut spans = vec![Span::styled("│ ", edge)];
                spans.extend(clip_spans(plain(wrapped), inner, true));
                spans.push(Span::styled(" │", edge));
                self.row(spans);
            }
            self.line += !goes_on(&lines, i) as usize;
        }
        self.row(vec![Span::styled(format!("╰{}╯", "─".repeat(inner + 2)), edge)]);
        self.line += 1;
    }

    /// A checklist item: its box, then its text, dimmed once it is ticked.
    fn item(&mut self, n: usize, item: &str, done: bool) {
        self.section(&format!("item {n}"));
        let start = self.rows.len();
        let mut lines = vec![];
        markdown_lines(item, self.room().saturating_sub(2).max(1), &mut lines);
        if lines.get(1).is_some_and(|l| l.width() == 0) {
            lines.remove(1); // report::parse puts it between an item and its sub-items
        }
        let on: Vec<bool> = (0..lines.len()).map(|i| goes_on(&lines, i)).collect();
        for (i, l) in lines.into_iter().enumerate() {
            let l = if done { Line::from(plain(l).into_iter().map(Stylize::dim).collect::<Vec<_>>()) } else { l };
            let mark = match (i, done) {
                (0, true) => vec!["☑".green().bold(), Span::raw(" ")],
                (0, false) => vec![Span::raw("☐ ")],
                _ => vec![Span::raw("  ")],
            };
            self.put(&l, &mark, &[Span::raw("  ")]);
            self.line -= on[i] as usize;
        }
        self.stop(start, self.rows.len() - start, What::Item(item.to_string()));
    }

    /// A folded section's title with a rule under it. True when the section is open: its text comes next.
    fn fold(&mut self, key: &str, title: &str, opened: &HashSet<Rc<str>>) -> bool {
        self.section(key);
        // closed sections are one list: no empty row between them
        if !self.stops.last().is_some_and(|s| s.what == What::Fold && s.line + 2 == self.rows.len()) {
            self.gap();
        }
        let open = opened.contains(key);
        let (start, room) = (self.rows.len(), self.room());
        let mut spans = vec![if open { "▾ " } else { "▸ " }.cyan()];
        spans.extend(clip_spans(vec![title.to_string().bold()], room.saturating_sub(4), true));
        spans.push(" ⏎".dim());
        self.row(spans);
        self.line += 1;
        self.stop(start, 1, What::Fold);
        self.row(vec!["─".repeat(room).dim()]);
        self.line += 1;
        open
    }

    /// A click acts on its first row: an item's box, a section's title.
    fn stop(&mut self, line: usize, rows: usize, what: What) {
        self.spots.push((line, 0..self.width, Spot::Stop(self.key.clone())));
        self.stops.push(Stop { key: self.key.clone(), line, rows, what });
    }

    /// The PR's changed files: the paths on the left, the counts lined up on the right.
    fn files(&mut self, files: &[FileChange]) {
        let counts: Vec<(String, String)> = files.iter()
            .map(|f| (format!("+{}", f.additions), format!("\u{2212}{}", f.deletions))).collect();
        let added = counts.iter().map(|c| cols(&c.0)).max().unwrap_or(0);
        let deleted = counts.iter().map(|c| cols(&c.1)).max().unwrap_or(0);
        let room = self.room().saturating_sub(added + deleted + 3).max(1);
        for (f, (plus, minus)) in files.iter().zip(counts) {
            let path = clip_start(&f.path, room);
            let pad = " ".repeat(room.saturating_sub(cols(&path)));
            self.row(vec![Span::raw(path + &pad), format!("  {plus:>added$}").green(), format!(" {minus:>deleted$}").red()]);
            self.line += 1;
        }
    }
}

/// Whether the table that line `i` is of goes on in the next line: to keep the place, they count as one line.
fn goes_on(lines: &[Line], i: usize) -> bool {
    in_table(&lines[i]) && lines.get(i + 1).is_some_and(in_table)
}

/// A line's spans, each with the line's own style under its own.
fn plain(line: Line<'static>) -> Vec<Span<'static>> {
    let style = line.style;
    line.spans.into_iter().map(|s| Span::styled(s.content, style.patch(s.style))).collect()
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use ratatui::backend::TestBackend;
    use ratatui::buffer::{Buffer, Cell};
    use ratatui::widgets::Paragraph;
    use ratatui::Terminal;
    use serde_json::json;
    use std::{env, fs, process};

    pub const REPORT: &str = "<!-- task-hub report -->\n\n## Blocked\n\nNeed the Stripe test key.\n\n## Report\n\n### Summary\n\n\
        - Decide: which key?\n\n### How to check it yourself\n\n1. Open the page: it says OK\n\n### Details\n\nDETAILS-TEXT\n\n\
        ## Please review\n\n- first `item`\n  - its sub-item\n- second item\n- Learning route:\n  - Question: ROUTE-TEXT\n\n\
        ## Automated review\n\n<!-- task-hub review: {\"verdict\": \"needs changes\", \"blocking\": 2, \"minor\": 1} -->\n\
        Verdict: needs changes\n\nPR: https://github.com/you/app/pull/41\n";
    pub const PR: &str = "https://github.com/you/app/pull/41";

    fn task(status: &str) -> Task {
        let s = String::new;
        Task { id: "5".into(), url: s(), body: "GOAL-TEXT".into(), base: s(), worktree: s(), pr: s(), log: s(), started: s(),
               num: 5, title: "Alpha".into(), updated: s(), status: status.into(), repo: s(), agent: s(), stage: s(),
               running: false, research: false, waits_for: s(), readiness: s(), review: s() }
    }

    fn comments(bodies: &[&str]) -> Comments {
        let list: Vec<_> = bodies.iter().enumerate().map(|(i, b)| json!({
            "author": {"login": "jyoka"}, "createdAt": format!("2026-10-1{i}T05:30:00Z"), "body": b})).collect();
        Comments { saved: json!({"key": ["o/r", 5], "fetched_at": 1.0, "total": list.len(), "comments": list}),
                   ..Comments::default() }
    }

    /// A view whose PR's size is read already (no gh), with its ticks in a file of this test only.
    pub fn decide(test: &str) -> Decide {
        let checks = env::temp_dir().join(format!("task-rs-decide-{test}-{}/checks.json", process::id()));
        let _ = fs::remove_dir_all(checks.parent().unwrap());
        let file = |path: &str, additions, deletions| FileChange { path: path.into(), additions, deletions };
        let read = PrDiff { changed_files: 3, additions: 120, deletions: 40,
                            files: vec![file("src/a.rs", 100, 30), file("README.md", 20, 0), file("old.txt", 0, 10)] };
        Decide { issues: "o/r".into(), left: 3, checks,
                 size: Size { pr: PR.into(), read: Some(read), ..Size::default() }, ..Decide::default() }
    }

    /// The whole view drawn, as its cells and as its rows of text.
    fn draw(d: &mut Decide, t: &Task, c: &Comments, width: u16) -> (Buffer, Vec<String>) {
        let lines = d.lines(t, Some(c), 0, width as usize);
        assert!(lines.iter().all(|l| l.width() <= width as usize), "a line is one row");
        d.look(0, lines.len());
        let mut term = Terminal::new(TestBackend::new(width, lines.len() as u16)).unwrap();
        let rows = d.rows(&lines, 0, lines.len());
        let buf = term.draw(|f| f.render_widget(Paragraph::new(rows), f.area())).unwrap().buffer.clone();
        (buf, lines.iter().map(|l| l.to_string()).collect())
    }

    fn row(rows: &[String], text: &str) -> usize {
        rows.iter().position(|r| r.contains(text)).unwrap_or_else(|| panic!("{text}: {rows:#?}"))
    }

    /// The cell where `text` starts.
    fn cell<'a>(buf: &'a Buffer, rows: &[String], text: &str) -> &'a Cell {
        let y = row(rows, text);
        let x = cols(&rows[y][..rows[y].find(text).unwrap()]);
        &buf[(x as u16, y as u16)]
    }

    fn cursor_row(buf: &Buffer) -> Vec<u16> {
        (0..buf.area.height).filter(|y| buf[(0, *y)].symbol() == "▌").collect()
    }

    #[test]
    fn each_element_has_its_color() {
        let (mut d, t) = (decide("colors"), task("Blocked"));
        let c = comments(&["PERSON-TEXT", "<!-- task-hub replan -->\n\nREPLAN-TEXT", REPORT]);
        d.checked = ["second item".to_string()].into();
        d.report = "2026-10-12T05:30:00Z".into();
        d.opened = ["files".into(), "comments".into()].into();
        let (buf, rows) = draw(&mut d, &t, &c, 100);
        let at = |text: &str| cell(&buf, &rows, text);

        // the badges: their color behind the text (reversed)
        for (label, of) in [(" Blocked ", Color::Red), (" review: needs changes ", Color::Yellow),
                            (" task-hub report ", Color::Magenta), (" task-hub replan ", Color::Yellow), (" comment ", Color::Cyan)] {
            assert_eq!(at(label).fg, of, "{label}");
            assert!(at(label).modifier.contains(Modifier::REVERSED), "{label}");
        }
        assert_eq!(at("3 more to decide").fg, Color::Yellow);
        assert!(at("2 blocking · 1 minor").modifier.contains(Modifier::DIM));
        assert_eq!(at(PR).fg, Color::Cyan);
        assert!(at(PR).modifier.contains(Modifier::UNDERLINED));
        assert!(rows[row(&rows, "3 files, ")].contains("3 files, +120 \u{2212}40"));
        assert_eq!((at("+120").fg, at("\u{2212}40").fg), (Color::Green, Color::Red));

        // the frames: Blocked in red above the Summary, How to check in cyan
        for (title, text, of) in [("╭─ Blocked: what it needs from you ─", "│ Need the Stripe test key.", Color::Red),
                                  ("╭─ How to check it yourself ─", "│   1. Open the page", Color::Cyan)] {
            assert_eq!((at(title).fg, at(text).fg), (of, of), "{title}");
            let (y, end) = (row(&rows, title) as u16, 99);
            assert_eq!((buf[(end, y)].symbol(), buf[(end, y)].fg), ("╮", of));
            assert_eq!((buf[(end, y + 1)].symbol(), buf[(end, y + 1)].fg), ("│", of));
            assert_eq!((buf[(2, y + 2)].symbol(), buf[(end, y + 2)].symbol(), buf[(2, y + 2)].fg), ("╰", "╯", of));
        }
        assert!(row(&rows, "Blocked: what") < row(&rows, "SUMMARY"));
        assert!(at("SUMMARY").modifier.contains(Modifier::BOLD | Modifier::DIM));

        // the checklist: the ticked item's box is green and its text dimmed; the bar is on the first item's rows
        assert!(rows.iter().any(|r| r.contains("PLEASE REVIEW · 1/2 checked (this machine only)")), "{rows:#?}");
        assert_eq!(at("☑ second").fg, Color::Green);
        assert!(at("second item").modifier.contains(Modifier::DIM));
        assert!(!at("first item").modifier.contains(Modifier::DIM));
        let first = row(&rows, "☐ first item") as u16;
        assert_eq!(cursor_row(&buf), (first..=row(&rows, "its sub-item") as u16).collect::<Vec<_>>());
        assert_eq!(buf[(0, first)].fg, Color::Cyan);

        // the folded sections, and the changed files with their counts lined up
        assert_eq!((at("▸ Details").fg, at("▾ Files changed (3)").fg), (Color::Cyan, Color::Cyan));
        assert!(at("Details").modifier.contains(Modifier::BOLD));
        assert_eq!((at("+100").fg, at("\u{2212}30").fg), (Color::Green, Color::Red));
        for (path, counts) in [("src/a.rs", "+100 \u{2212}30"), ("README.md", " +20  \u{2212}0"), ("old.txt", "  +0 \u{2212}10")] {
            assert!(rows[row(&rows, path)].ends_with(counts), "{rows:#?}");
        }
        for hidden in ["DETAILS-TEXT", "ROUTE-TEXT", "GOAL-TEXT"] {
            let above = &rows[..row(&rows, "▾ Comments (3)")]; // the report's own comment is open below
            assert!(!above.iter().any(|r| r.contains(hidden)), "{hidden}: {rows:#?}");
        }
        assert!(!rows.iter().any(|r| r.contains("<!--")), "{rows:#?}");
        for (verdict, of) in [("pass", Color::Green), ("blocked", Color::Red)] {
            let c = comments(&[&REPORT.replace("\"needs changes\"", &format!("\"{verdict}\""))]);
            let (buf, rows) = draw(&mut d, &t, &c, 100);
            assert_eq!(cell(&buf, &rows, &format!(" review: {verdict} ")).fg, of);
        }
        assert_eq!(cell(&draw(&mut d, &task("In review"), &c, 100).0, &rows, " Blocked ").fg, Color::Green);
    }

    #[test]
    fn the_cursor_ticks_items_and_opens_sections_and_the_ticks_are_kept_for_that_report() {
        let (mut d, t, c) = (decide("ticks"), task("In review"), comments(&[REPORT]));
        let (_, rows) = draw(&mut d, &t, &c, 80);
        let all = rows.len();
        assert_eq!(d.tick("5"), Some(Ok(())));
        d.jump(true, 0, all);
        assert_eq!(d.tick("5"), Some(Ok(())));
        assert_eq!(d.tick("5"), Some(Ok(()))); // and off again
        assert!(!d.on_fold());
        d.jump(true, 0, all);
        assert!(d.on_fold() && d.tick("5").is_none());
        d.toggle();
        let (buf, rows) = draw(&mut d, &t, &c, 80);
        assert!(rows.iter().any(|r| r.contains("DETAILS-TEXT")) && rows.iter().any(|r| r.contains("AUTOMATED REVIEW")));
        assert_eq!(cursor_row(&buf), [row(&rows, "▾ Details") as u16]);
        assert_eq!(row(&rows, "☑ first item") + 2, row(&rows, "☐ second item"));

        // opened again: the ticks are read back; a newer report starts with none
        let mut again = Decide { checks: d.checks.clone(), ..decide("ticks-other") };
        assert!(draw(&mut again, &t, &c, 80).1.iter().any(|r| r.contains("☑ first item")));
        let newer = comments(&[REPORT, REPORT]);
        assert!(!draw(&mut again, &t, &newer, 80).1.iter().any(|r| r.contains('☑')));

        // a file where the folder should be: the tick stays, and the reason is said once
        let folder = d.checks.parent().unwrap().to_path_buf();
        fs::remove_dir_all(&folder).unwrap();
        fs::write(&folder, "").unwrap();
        d.jump(false, 0, all);
        assert!(d.tick("5").unwrap().unwrap_err().starts_with("the ticks are not saved: "));
        assert!(draw(&mut d, &t, &c, 80).1.iter().any(|r| r.contains("☑ second item")));
        assert_eq!(d.tick("5"), Some(Ok(())));
        let _ = fs::remove_file(&folder);
    }

    #[test]
    fn a_long_prs_url_is_clicked_on_every_row_it_takes_and_only_there() {
        let mut d = decide("spots");
        let c = comments(&[REPORT]);
        for width in [100, 24] {
            let (_, rows) = draw(&mut d, &task("In review"), &c, width);
            let shown: Vec<String> = d.spots.iter().filter(|(_, _, s)| *s == Spot::Pr)
                .map(|(row, columns, _)| rows[*row][columns.clone()].to_string()).collect();
            assert_eq!(shown.concat(), PR, "{width}: {shown:?}");
            assert_eq!(shown.len() > 1, width == 24);
        }
        // without a list of files there is nothing for the size to open
        d.size.read.as_mut().unwrap().files.clear();
        draw(&mut d, &task("In review"), &c, 100);
        assert!(!d.spots.iter().any(|(_, _, s)| *s == Spot::Stop("files".into())));
    }

    #[test]
    fn a_backlog_card_shows_its_goal_and_a_card_without_a_report_says_so() {
        let mut d = decide("goal");
        let (_, rows) = draw(&mut d, &task("Backlog"), &comments(&[]), 80);
        assert!(row(&rows, "GOAL") < row(&rows, "GOAL-TEXT") && !rows.iter().any(|r| r.contains("No task-hub report")));
        assert!(rows[row(&rows, "Backlog")].contains("no PR"), "{rows:#?}");
        let (_, rows) = draw(&mut d, &task("Blocked"), &comments(&["PERSON-TEXT"]), 80);
        assert!(row(&rows, "No task-hub report on this Issue yet") < row(&rows, "▸ Comments (1), oldest first"));
        let failed = Comments { error: "offline".into(), ..Comments::default() };
        let (buf, rows) = draw(&mut d, &task("Blocked"), &failed, 80);
        assert_eq!(cell(&buf, &rows, "could not read the comments: offline").fg, Color::Yellow);
    }

    #[test]
    fn a_failed_read_of_the_size_is_one_line() {
        let mut d = decide("size");
        (d.size.read, d.size.error) = (None, "no such PR".into());
        let (buf, rows) = draw(&mut d, &task("In review"), &comments(&[REPORT]), 80);
        assert_eq!(cell(&buf, &rows, "could not read the PR's changes: no such PR").fg, Color::Yellow);
        assert!(rows.iter().any(|r| r.contains("SUMMARY")) && !rows.iter().any(|r| r.contains("Files changed")));
    }

    #[test]
    fn japanese_and_narrow_screens_keep_the_frame_and_every_row_in_the_width() {
        let long = "日本語の長い文が枠の中で折り返されて、右の線がずれないことを確かめる。".repeat(3);
        let report = REPORT.replace("Need the Stripe test key.", &long).replace("second item", &long);
        for width in [100, 41, 20, 5, 1] {
            let mut d = decide("narrow");
            d.opened = ["files", "details", "route", "comments"].map(Rc::from).into();
            let lines = d.lines(&task("Blocked"), Some(&comments(&[&report])), 0, width);
            if width < 20 {
                continue; // no room to be right in; it must only not panic
            }
            for l in &lines {
                let l = l.to_string();
                assert!(cols(&l) <= width, "{l}");
                assert!(!l.contains("│ ") || cols(&l) == width && l.ends_with('│'), "{l}");
            }
        }
        assert_eq!(clip_start("docs/設計/task-rs.md", 12), "…/task-rs.md");
        assert_eq!(clip_start("docs/設計/task-rs.md", 14), "…計/task-rs.md");
    }

    #[test]
    fn only_a_prs_url_goes_to_gh_and_the_browser() {
        assert_eq!(pr_url(PR), PR);
        for bad in ["", "--web", "file:///etc/passwd", "https://github.com/you/app", "https://x/pull/", "https://x/pull/1/files",
                    "http://x/pull/1", "https://x/ --web/pull/1"] {
            assert_eq!(pr_url(bad), "", "{bad}");
        }
    }
}
